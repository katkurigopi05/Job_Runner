"""Serve the verified Qwen 27B model inside the authenticated Kaggle kernel.

Jupyter handles submissions and polls. Generation runs off the kernel thread
with a separate llama.cpp context for each active request and one set of weights.
"""

from __future__ import annotations

import ctypes
import json
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import ExitStack, closing
from threading import Event, Lock
from time import monotonic
from typing import Any
from uuid import UUID

MODEL = "unsloth/Qwen3.8-27B-GGUF:UD-Q6_K"
CONTEXT_TOKENS = 16384
MODEL_SHA256 = "c9c206812fbe4ac7b76a729e25928b63f2ae89d37f69da7a71c20aec763cd436"
REWRITE_SLOTS = 2
SCALE_DELAY = 1.0
MAX_REQUESTS = 32
RESULT_TTL = 60.0
REQUEST_TTL = 300.0


def _context_size(required: int) -> int:
    return max(1024, 1 << (required - 1).bit_length())


def _new_context(base: Any, tokens: int) -> Any:
    """Create a 0.3.36 llama.cpp context against the loader's existing model."""
    import llama_cpp
    import numpy as np
    from llama_cpp import _internals

    if llama_cpp.__version__ != "0.3.36":
        raise RuntimeError("Unsupported llama.cpp binding for shared model contexts")
    # Copy the high-level wrapper without invoking its pickle implementation,
    # which loads a new set of weights. Own all generation and cleanup state.
    slot = object.__new__(type(base))
    slot.__dict__.update(vars(base))
    slot._stack = ExitStack()
    with ExitStack() as resources:
        params = type(base.context_params).from_buffer_copy(base.context_params)
        params.n_ctx = tokens
        slot.context_params = params
        slot._ctx = resources.enter_context(
            closing(_internals.LlamaContext(model=base._model, params=params, verbose=True))
        )
        slot._batch = resources.enter_context(
            closing(_internals.LlamaBatch(n_tokens=base.n_batch, embd=0, n_seq_max=1, verbose=True))
        )
        slot._n_ctx = slot.n_ctx()
        slot.input_ids = np.empty(slot._n_ctx, dtype=np.intc)
        slot.scores = np.empty((slot.n_batch, slot._n_vocab), dtype=np.single)
        slot._candidates = _internals.LlamaTokenDataArray(n_vocab=slot._n_vocab)
        slot._mirostat_mu = ctypes.c_float(10.0)
        slot._sampler = None
        slot.cache = None
        slot.n_tokens = 0
        slot._requires_eval = True
        slot._stack = resources.pop_all()
    return slot


def _has_headroom(context_tokens: int) -> bool:
    import torch

    # Includes compute buffers and a 1 GiB reserve per device. The measured
    # 2K context cost 172/290 MiB on the two T4s with the chat context loaded.
    required_mib = 1024 + 384 + context_tokens // 16
    return all(torch.cuda.mem_get_info(i)[0] >= required_mib * 2**20 for i in range(2))


class Request:
    def __init__(self, role: str, tokens: list[int], budget: int, temperature: float) -> None:
        self.role = role
        self.tokens = tokens
        self.budget = budget
        self.temperature = temperature
        self.created = monotonic()
        self.cancelled = Event()
        self.future: Future | None = None
        self.response: dict | None = None
        self.finished: float | None = None

    @property
    def context_tokens(self) -> int:
        return _context_size(len(self.tokens) + self.budget)


class Slot:
    def __init__(self, engine: Any) -> None:
        self.engine = engine
        self.request: Request | None = None


def _result(status: str, **fields: Any) -> dict[str, Any]:
    return {"model": MODEL, "status": status, **fields}


def _stop_when(cancelled: Event) -> Any:
    """Stops generation once `cancelled` is set.

    llama.cpp's own list type in the notebook, where the binding is always
    installed (pinned above). Where it is not, as in the tests' stand-in
    engine, the bare callable it would wrap: generation only ever calls it.
    """

    def check(_ids: Any, _logits: Any) -> bool:
        return cancelled.is_set()

    try:
        from llama_cpp import StoppingCriteriaList
    except ImportError:
        return check
    return StoppingCriteriaList([check])


def _generate(engine: Any, request: Request) -> dict[str, Any]:
    started = monotonic()
    try:
        engine.reset()
        output = engine.create_completion(
            prompt=request.tokens,
            max_tokens=request.budget,
            temperature=request.temperature,
            top_p=0.8,
            top_k=20,
            repeat_penalty=1.0,
            seed=42,
            stop=["<|im_end|>", "<|endoftext|>"],
            stopping_criteria=_stop_when(request.cancelled),
            echo=False,
        )
        if request.cancelled.is_set():
            return _result("cancelled")
        choice = output["choices"][0]
        if choice["finish_reason"] == "length":
            return _result("truncated")
        text = choice["text"].strip()
        if not text:
            return _result("error")
        return _result(
            "ok",
            text=text,
            prompt_tokens=output["usage"]["prompt_tokens"],
            completion_tokens=output["usage"]["completion_tokens"],
            context_tokens=engine.n_ctx(),
            queue_ms=round((started - request.created) * 1000),
            generation_ms=round((monotonic() - started) * 1000),
        )
    except Exception:
        # The binding may put prompt text in a failure. Return a fixed status.
        return _result("error")
    finally:
        engine.reset()


class Agents:
    """All queue and slot state is changed by the single Jupyter shell thread."""

    def __init__(self, engine: Any, tokenizer: Any) -> None:
        self.chat = Slot(engine)
        self.chat_lock = Lock()
        self.tokenizer = tokenizer
        self.rewrites: list[Slot] = []
        self.requests: dict[str, Request] = {}
        self.pool = ThreadPoolExecutor(max_workers=1 + REWRITE_SLOTS)

    def _parse(self, payload: dict[str, Any], role: str) -> Request:
        budget, temperature = payload["max_tokens"], payload["temperature"]
        if (
            payload["model"] != MODEL
            or role not in {"assistant", "resume"}
            or type(budget) is not int
            or not 1 <= budget <= 1024
            or type(temperature) not in (int, float)
            or not 0 <= temperature <= 2
            or not isinstance(payload["system"], str)
            or not isinstance(payload["user"], str)
        ):
            raise ValueError("Invalid request")
        prompt = self.tokenizer.apply_chat_template(
            [
                {"role": "system", "content": payload["system"]},
                {"role": "user", "content": payload["user"]},
            ],
            tokenize=False,
            add_generation_prompt=True,
            enable_thinking=False,
        )
        tokens = self.chat.engine.tokenize(prompt.encode(), add_bos=False, special=True)
        return Request(role, tokens, budget, temperature)

    def _chat_answer(self, request: Request) -> dict[str, Any]:
        with self.chat_lock:
            return _generate(self.chat.engine, request)

    def complete(self, payload_json: str) -> str:
        """Keep existing direct callers compatible, using the same chat context lock."""
        try:
            request = self._parse(json.loads(payload_json), "assistant")
            if request.context_tokens > CONTEXT_TOKENS:
                return json.dumps(_result("too_long"))
            return json.dumps(self._chat_answer(request))
        except Exception:
            return json.dumps(_result("error"))

    def _start(self, slot: Slot, request: Request) -> None:
        slot.request = request
        if slot is self.chat:
            request.future = self.pool.submit(self._chat_answer, request)
        else:
            request.future = self.pool.submit(_generate, slot.engine, request)

    def _reap(self, now: float) -> None:
        for slot in (self.chat, *self.rewrites):
            request = slot.request
            if request is not None and request.future is not None and request.future.done():
                try:
                    request.response = request.future.result()
                except Exception:
                    request.response = _result("error")
                request.tokens.clear()
                request.finished = now
                slot.request = None
        for key, request in list(self.requests.items()):
            expired = request.finished is not None and now - request.finished > RESULT_TTL
            if expired or now - request.created > REQUEST_TTL:
                request.cancelled.set()
                del self.requests[key]

    def _rewrite_slot(self, request: Request, now: float) -> Slot | None:
        idle = [slot for slot in self.rewrites if slot.request is None]
        adequate = [slot for slot in idle if slot.engine.n_ctx() >= request.context_tokens]
        if adequate:
            return min(adequate, key=lambda slot: slot.engine.n_ctx())
        if (
            not idle
            and self.rewrites
            and (len(self.rewrites) >= REWRITE_SLOTS or now - request.created < SCALE_DELAY)
        ):
            return None
        if idle:
            # Release an idle smaller context before growing it.
            slot = idle[0]
            slot.engine.close()
            self.rewrites.remove(slot)
        if not _has_headroom(request.context_tokens):
            # An in-flight job can finish before a larger allocation is retried.
            if not any(slot.request is not None for slot in self.rewrites):
                request.response = _result("capacity")
                request.finished = now
            return None
        try:
            slot = Slot(_new_context(self.chat.engine, request.context_tokens))
        except Exception:
            request.response = _result("capacity")
            request.finished = now
            return None
        self.rewrites.append(slot)
        return slot

    def _run(self) -> None:
        now = monotonic()
        self._reap(now)
        pending = [
            request
            for request in self.requests.values()
            if request.future is None and request.response is None
        ]
        if self.chat.request is None:
            first_chat = next((request for request in pending if request.role == "assistant"), None)
            if first_chat is not None:
                self._start(self.chat, first_chat)
        for request in pending:
            if request.role == "resume":
                slot = self._rewrite_slot(request, now)
                if slot is None:
                    break
                self._start(slot, request)

    def submit(self, key: str, payload_json: str) -> str:
        try:
            UUID(key)
            self._reap(monotonic())
            if key in self.requests:
                return self.poll(key)
            if len(self.requests) >= MAX_REQUESTS:
                return json.dumps(_result("busy"))
            payload = json.loads(payload_json)
            request = self._parse(payload, payload["role"])
            if request.context_tokens > CONTEXT_TOKENS:
                return json.dumps(_result("too_long"))
            self.requests[key] = request
            return self.poll(key)
        except Exception:
            return json.dumps(_result("error"))

    def poll(self, key: str) -> str:
        self._run()
        request = self.requests.get(key)
        if request is None:
            return json.dumps(_result("expired"))
        if request.response is not None:
            del self.requests[key]
            return json.dumps(request.response)
        return json.dumps(_result("pending"))

    def cancel(self, key: str) -> str:
        request = self.requests.pop(key, None)
        if request is not None:
            request.cancelled.set()
        return json.dumps(_result("cancelled"))


def install(engine: Any, tokenizer: Any, identity: dict[str, Any]) -> Any:
    if (
        identity.get("model") != MODEL
        or type(identity.get("gpu_count")) is not int
        or identity["gpu_count"] != 2
        or identity.get("model_sha256") != MODEL_SHA256
        or engine.n_ctx() != CONTEXT_TOKENS
        or engine.metadata.get("general.name") != "Qwen3.8-27B"
        or not callable(getattr(tokenizer, "apply_chat_template", None))
    ):
        raise ValueError(
            f"Expected the pinned Q6 model on two GPUs with a {CONTEXT_TOKENS}-token context"
        )

    agents = Agents(engine, tokenizer)

    def complete(payload_json: str) -> str:
        return agents.complete(payload_json)

    def health() -> dict[str, Any]:
        return {
            "state": "ready" if engine.n_ctx() == CONTEXT_TOKENS else "model_not_ready",
            "protocol": 1,
            "model": MODEL,
            "context_tokens": CONTEXT_TOKENS,
            "gpu_count": 2,
            "thinking": False,
            "model_sha256": identity["model_sha256"],
            "agent_slots": 1 + REWRITE_SLOTS,
        }

    complete.jobrunner_health = health  # type: ignore[attr-defined]
    complete.submit = agents.submit  # type: ignore[attr-defined]
    complete.poll = agents.poll  # type: ignore[attr-defined]
    complete.cancel = agents.cancel  # type: ignore[attr-defined]
    return complete

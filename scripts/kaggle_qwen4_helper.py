"""Serve Qwen4 35B-A3B to Jobrunner from the llama-server in the Kaggle kernel.

Sent to the kernel as text (`packages/llm/kaggle_setup.qwen4_helper_cell`) and
run there in a namespace of its own, so its names cannot replace the 27B
helper's. The model runs in llama-server on the kernel machine's loopback,
started by `scripts/kaggle_qwen4_runtime.py`. This is the queue Jobrunner
submits to and polls, with the 27B helper's protocol. Standard library only.
"""

from __future__ import annotations

import json
import urllib.request
from collections.abc import Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import closing, suppress
from http.client import HTTPConnection
from socket import SHUT_RDWR, socket
from threading import Event, Lock
from time import monotonic
from typing import Any, Protocol
from uuid import UUID

MODEL = "unsloth/Qwen4-35B-A3B-GGUF:UD-IQ4_XS"
MODEL_FILE = "Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf"
#: Owner's choice on 2026-12-08, after the two T4s answered a 130,880-token
#: prompt in 176.4 s (32,768 before; a prompt over the context is refused by
#: llama-server, naming both counts). Must equal
#: `packages.llm.kaggle.CONTEXT_TOKENS` for Qwen4; this file cannot import it.
CONTEXT_TOKENS = 131072
MODEL_SHA256 = "9ac1d6d207656af457571f7acd06896f0af1a71c40cd14ea1c99d2c1d2bd1832"
#: The second file holds only the per-layer n-gram table ("engram").
ENGRAM_SHA256 = "419b93856e79a6f2338160d98d3b6b75042c57786af92c3010405b7b808dc4b4"
#: llama-server's `--parallel`, started with `--kv-unified`: up to four requests
#: generate at once and share one cache of CONTEXT_TOKENS, so any one of them may
#: still use the whole context. Owner's request of 2026-12-13, to shorten the queue
#: when several callers wait on the model. Must equal the runtime's PARALLEL_SLOTS.
SERVER_SLOTS = 4
HELPER_REVISION = 2
#: The longest answer one request may ask for. Must equal
#: `packages.llm.kaggle.MAX_ANSWER_TOKENS` for Qwen4.
MAX_ANSWER_TOKENS = 4096
MAX_REQUESTS = 32
RESULT_TTL = 60.0
REQUEST_TTL = 300.0
HTTP_TIMEOUT = 300.0
HEALTH_TIMEOUT = 5.0


class Cancellation(Event):
    """Interrupt blocking HTTP reads, including the wait for response headers."""

    def __init__(self) -> None:
        super().__init__()
        self._lock = Lock()
        self._socket: socket | None = None

    def set_socket(self, connection: socket | None) -> None:
        with self._lock:
            self._socket = connection
            if self.is_set():
                self._shutdown()

    def set(self) -> None:
        with self._lock:
            super().set()
            self._shutdown()

    def _shutdown(self) -> None:
        if self._socket is not None:
            # The peer or the stream may already have closed.
            with suppress(OSError):
                self._socket.shutdown(SHUT_RDWR)


class Server(Protocol):
    def get(self, path: str, timeout: float = ...) -> dict[str, Any]: ...

    def post(self, path: str, body: dict[str, Any], timeout: float = ...) -> dict[str, Any]: ...

    def stream(
        self, path: str, body: dict[str, Any], cancelled: Cancellation
    ) -> Iterator[dict[str, Any]]: ...


class LoopbackServer:
    """llama-server on 127.0.0.1 inside the kernel's machine."""

    def __init__(self, port: int) -> None:
        self.port = port
        self.base = f"http://127.0.0.1:{port}"

    def _request(self, path: str, body: dict[str, Any]) -> urllib.request.Request:
        return urllib.request.Request(
            self.base + path,
            data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json"},
        )

    def get(self, path: str, timeout: float = 10.0) -> dict[str, Any]:
        with urllib.request.urlopen(self.base + path, timeout=timeout) as response:
            data: dict[str, Any] = json.loads(response.read())
        return data

    def post(self, path: str, body: dict[str, Any], timeout: float = 60.0) -> dict[str, Any]:
        with urllib.request.urlopen(self._request(path, body), timeout=timeout) as response:
            data: dict[str, Any] = json.loads(response.read())
        return data

    def stream(
        self, path: str, body: dict[str, Any], cancelled: Cancellation
    ) -> Iterator[dict[str, Any]]:
        with closing(HTTPConnection("127.0.0.1", self.port, timeout=HTTP_TIMEOUT)) as connection:
            if cancelled.is_set():
                return
            connection.connect()
            cancelled.set_socket(connection.sock)
            try:
                if cancelled.is_set():
                    return
                connection.request(
                    "POST", path, json.dumps(body).encode(), {"Content-Type": "application/json"}
                )
                with connection.getresponse() as response:
                    if response.status != 200:
                        return
                    for raw in response:
                        if cancelled.is_set():
                            return
                        line = raw.decode("utf-8", errors="replace").strip()
                        if line.startswith("data: "):
                            yield json.loads(line[6:])
            finally:
                cancelled.set_socket(None)


class Request:
    def __init__(self, role: str, tokens: list[int], budget: int, temperature: float) -> None:
        self.role = role
        self.tokens = tokens
        self.prompt_tokens = len(tokens)
        self.budget = budget
        self.temperature = temperature
        self.created = monotonic()
        self.cancelled = Cancellation()
        self.future: Future[dict[str, Any]] | None = None
        self.response: dict[str, Any] | None = None
        self.finished: float | None = None


def _result(status: str, **fields: Any) -> dict[str, Any]:
    return {"model": MODEL, "status": status, **fields}


def _generate(server: Server, request: Request) -> dict[str, Any]:
    started = monotonic()
    body = {
        "prompt": request.tokens,
        "n_predict": request.budget,
        "temperature": request.temperature,
        "top_p": 0.8,
        "top_k": 20,
        "min_p": 0.0,
        "seed": 42,
        "stream": True,
        "cache_prompt": True,
    }
    try:
        pieces: list[str] = []
        last: dict[str, Any] | None = None
        for event in server.stream("/completion", body, request.cancelled):
            pieces.append(event.get("content") or "")
            last = event
        if request.cancelled.is_set():
            return _result("cancelled")
        if last is None or last.get("stop") is not True or last.get("truncated"):
            return _result("error")
        if last.get("stop_type") == "limit":
            return _result("truncated")
        text = "".join(pieces).strip()
        if not text:
            return _result("error")
        return _result(
            "ok",
            text=text,
            prompt_tokens=request.prompt_tokens,
            completion_tokens=int(last.get("tokens_predicted") or 0),
            context_tokens=CONTEXT_TOKENS,
            queue_ms=round((started - request.created) * 1000),
            generation_ms=round((monotonic() - started) * 1000),
        )
    except Exception:
        # A server error may quote the prompt. Return a fixed status.
        return _result("cancelled" if request.cancelled.is_set() else "error")


class Agents:
    """Queue state is changed only on the Jupyter shell thread.

    Up to SERVER_SLOTS requests generate at once. They share one cache, so a
    request starts only while every running prompt and answer budget, its own
    included, fits in CONTEXT_TOKENS; a request that does not fit waits at the
    head of the queue, and nothing behind it passes it.
    """

    def __init__(self, server: Server) -> None:
        self.server = server
        self.requests: dict[str, Request] = {}
        self.running: tuple[Request, ...] = ()
        self.pool = ThreadPoolExecutor(max_workers=SERVER_SLOTS)

    def _parse(self, payload: dict[str, Any], role: str) -> Request:
        budget, temperature = payload["max_tokens"], payload["temperature"]
        if (
            payload["model"] != MODEL
            or role not in {"assistant", "resume"}
            or type(budget) is not int
            or not 1 <= budget <= MAX_ANSWER_TOKENS
            or type(temperature) not in (int, float)
            or not 0 <= temperature <= 2
            or not isinstance(payload["system"], str)
            or not isinstance(payload["user"], str)
        ):
            raise ValueError("Invalid request")
        messages = [
            {"role": "system", "content": payload["system"]},
            {"role": "user", "content": payload["user"]},
        ]
        prompt = self.server.post(
            "/apply-template",
            {"messages": messages, "chat_template_kwargs": {"enable_thinking": False}},
        )["prompt"]
        tokens = self.server.post(
            "/tokenize", {"content": prompt, "add_special": False, "parse_special": True}
        )["tokens"]
        if not isinstance(tokens, list) or not all(type(token) is int for token in tokens):
            raise ValueError("Invalid tokens")
        return Request(role, tokens, budget, float(temperature))

    @staticmethod
    def _fits(request: Request) -> bool:
        return request.prompt_tokens + request.budget <= CONTEXT_TOKENS

    def complete(self, payload_json: str) -> str:
        """Direct callers wait for the answer; the queue is what the provider uses."""
        try:
            request = self._parse(json.loads(payload_json), "assistant")
            if not self._fits(request):
                return json.dumps(_result("too_long"))
            return json.dumps(_generate(self.server, request))
        except Exception:
            return json.dumps(_result("error"))

    @staticmethod
    def _collect(request: Request, now: float) -> None:
        assert request.future is not None
        try:
            request.response = request.future.result()
        except Exception:
            request.response = _result("error")
        request.tokens = []
        request.finished = now

    def _reap(self, now: float) -> None:
        done = tuple(r for r in self.running if r.future is not None and r.future.done())
        for request in done:
            self._collect(request, now)
        self.running = tuple(r for r in self.running if r not in done)
        for key, request in list(self.requests.items()):
            expired = request.finished is not None and now - request.finished > RESULT_TTL
            waited_too_long = request.future is None and now - request.created >= REQUEST_TTL
            if expired or waited_too_long:
                request.cancelled.set()
                del self.requests[key]

    def _run(self) -> None:
        self._reap(monotonic())
        pending = [
            request
            for request in self.requests.values()
            if request.future is None and request.response is None
        ]
        # Chat first, then the rest, each in the order it arrived.
        queue = [r for r in pending if r.role == "assistant"]
        queue += [r for r in pending if r.role != "assistant"]
        used = sum(r.prompt_tokens + r.budget for r in self.running)
        for upcoming in queue:
            needed = upcoming.prompt_tokens + upcoming.budget
            if len(self.running) >= SERVER_SLOTS or used + needed > CONTEXT_TOKENS:
                return
            used += needed
            self.running = (*self.running, upcoming)
            upcoming.future = self.pool.submit(_generate, self.server, upcoming)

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
            if not self._fits(request):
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

    def busy(self) -> bool:
        """Whether a request is queued, generating, or waiting to be collected."""
        self._reap(monotonic())
        return bool(self.requests) or bool(self.running)


def _identity_is_pinned(identity: dict[str, Any], props: dict[str, Any]) -> bool:
    settings = props.get("default_generation_settings") or {}
    return (
        identity.get("model") == MODEL
        and type(identity.get("gpu_count")) is int
        and identity["gpu_count"] == 2
        and identity.get("thinking") is False
        and identity.get("context_tokens") == CONTEXT_TOKENS
        and identity.get("model_sha256") == MODEL_SHA256
        and identity.get("engram_sha256") == ENGRAM_SHA256
        and settings.get("n_ctx") == CONTEXT_TOKENS
        and props.get("total_slots") == SERVER_SLOTS
        and str(props.get("model_path", "")).endswith("/" + MODEL_FILE)
    )


def install(identity: dict[str, Any], server: Server | None = None) -> Callable[[str], str]:
    server = server or LoopbackServer(int(identity["port"]))
    if not _identity_is_pinned(identity, server.get("/props")):
        raise ValueError(
            f"Expected the pinned Qwen4 files on two GPUs with a {CONTEXT_TOKENS}-token context"
        )
    agents = Agents(server)

    def complete(payload_json: str) -> str:
        return agents.complete(payload_json)

    def health() -> dict[str, Any]:
        try:
            alive = server.get("/health", timeout=HEALTH_TIMEOUT).get("status") == "ok"
        except Exception:
            alive = False
        return {
            "state": "ready" if alive else "model_not_ready",
            "protocol": 1,
            "model": MODEL,
            "context_tokens": CONTEXT_TOKENS,
            "gpu_count": 2,
            "thinking": False,
            "model_sha256": MODEL_SHA256,
            "engram_sha256": ENGRAM_SHA256,
            "agent_slots": SERVER_SLOTS,
            "helper_revision": HELPER_REVISION,
        }

    complete.jobrunner_health = health  # type: ignore[attr-defined]
    complete.submit = agents.submit  # type: ignore[attr-defined]
    complete.poll = agents.poll  # type: ignore[attr-defined]
    complete.cancel = agents.cancel  # type: ignore[attr-defined]
    complete.busy = agents.busy  # type: ignore[attr-defined]
    return complete

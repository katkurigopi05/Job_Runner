"""Serve Qwen4 35B-A3B to Jobrunner from the llama-server in the Kaggle kernel.

Sent to the kernel as text (`packages/llm/kaggle_setup.qwen4_helper_cell`) and
run there in a namespace of its own, so its names cannot replace the 27B
helper's. The model runs in llama-server on the kernel machine's loopback,
started by `scripts/kaggle_qwen4_runtime.py`. This is the queue Jobrunner
submits to and polls, with the 27B helper's protocol. Standard library only.
"""

from __future__ import annotations

import base64
import json
import urllib.request
from collections.abc import Callable, Iterable, Iterator, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import closing, contextmanager, suppress
from http.client import HTTPConnection, HTTPResponse
from socket import SHUT_RDWR, socket
from threading import Event, Lock
from time import monotonic, sleep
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
END_OF_TURN = "<|im_end|>\n"
HELPER_REVISION = 8
#: The slot kept for a live conversation, a request that has `turns`. llama-server
#: gives a new prompt the slot used longest ago, and between two answers that is the
#: conversation's own: its next reply then took 2.4 s to begin instead of 0.5 s
#: (2026-12-27), because everything said so far was read again.
TALK_SLOT = SERVER_SLOTS - 1
#: How long after its last request a conversation still has its slot. An answer may
#: take three minutes to say, but a pause in it sends a request too.
TALK_TTL = 90.0
#: The longest one look at an answer waits for new words. The notebook's only shell
#: thread is held meanwhile, so everyone else's looks wait too. The first word takes
#: about 0.25 s, and a look that comes back without it costs another 0.12 s.
LONGEST_LOOK = 0.4
#: The longest answer one request may ask for. Must equal
#: `packages.llm.kaggle.MAX_ANSWER_TOKENS` for Qwen4.
MAX_ANSWER_TOKENS = 4096
#: The coding agent (`packages/llm/kaggle_bridge.py`) sends its requests through
#: this same queue, so one count covers every caller. It may hold two of the four
#: slots and three quarters of the context at once; the rest stays free for the
#: owner's own questions, which the agent would otherwise keep waiting.
AGENT_SLOTS = 2
AGENT_CONTEXT_TOKENS = CONTEXT_TOKENS * 3 // 4
#: What is reserved for an agent's answer, and so the most it may write.
AGENT_ANSWER_TOKENS = 16384
MAX_AGENT_REPLY_BYTES = 8 * 1024 * 1024
MAX_REQUESTS = 32
RESULT_TTL = 60.0
#: A caller polls twice a second. One silent this long has crashed or its machine
#: is asleep, and what it asked for only keeps others waiting.
ABANDONED_TTL = 60.0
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

    def chat(self, body: bytes, cancelled: Cancellation) -> tuple[int, bytes]: ...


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

    @contextmanager
    def _open(
        self, path: str, data: bytes, cancelled: Cancellation
    ) -> Iterator[HTTPResponse | None]:
        """A response whose connection `cancelled` can close; None when it already has."""
        with closing(HTTPConnection("127.0.0.1", self.port, timeout=HTTP_TIMEOUT)) as connection:
            if cancelled.is_set():
                yield None
                return
            connection.connect()
            cancelled.set_socket(connection.sock)
            try:
                if cancelled.is_set():
                    yield None
                    return
                connection.request("POST", path, data, {"Content-Type": "application/json"})
                with connection.getresponse() as response:
                    yield response
            finally:
                cancelled.set_socket(None)

    def stream(
        self, path: str, body: dict[str, Any], cancelled: Cancellation
    ) -> Iterator[dict[str, Any]]:
        with self._open(path, json.dumps(body).encode(), cancelled) as response:
            if response is None or response.status != 200:
                return
            for raw in response:
                if cancelled.is_set():
                    return
                line = raw.decode("utf-8", errors="replace").strip()
                if line.startswith("data: "):
                    yield json.loads(line[6:])

    def chat(self, body: bytes, cancelled: Cancellation) -> tuple[int, bytes]:
        with self._open("/v1/chat/completions", body, cancelled) as response:
            if response is None:
                raise ConnectionError("cancelled")
            return response.status, response.read(MAX_AGENT_REPLY_BYTES + 1)


class Request:
    def __init__(
        self,
        role: str,
        tokens: list[int],
        budget: int,
        temperature: float,
        body: bytes | None = None,
        is_talk: bool = False,
    ) -> None:
        self.role = role
        self.is_talk = is_talk
        #: The llama-server slot it must use; None leaves the choice to llama-server.
        self.slot: int | None = None
        #: An agent's own chat request, sent on as it is; None for a plain prompt.
        self.body = body
        self.tokens = tokens
        self.prompt_tokens = len(tokens)
        self.budget = budget
        self.temperature = temperature
        self.created = self.last_polled = monotonic()
        self.cancelled = Cancellation()
        self.future: Future[dict[str, Any]] | None = None
        #: The answer so far, added to by the thread that reads it.
        self.pieces: list[str] = []
        self.response: dict[str, Any] | None = None
        self.finished: float | None = None


def _result(status: str, **fields: Any) -> dict[str, Any]:
    return {"model": MODEL, "status": status, **fields}


def _pinned(request: Request) -> dict[str, int]:
    return {} if request.slot is None else {"id_slot": request.slot}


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
        **_pinned(request),
    }
    try:
        last: dict[str, Any] | None = None
        for event in server.stream("/completion", body, request.cancelled):
            request.pieces.append(event.get("content") or "")
            last = event
        if request.cancelled.is_set():
            return _result("cancelled")
        if last is None or last.get("stop") is not True or last.get("truncated"):
            return _result("error")
        if last.get("stop_type") == "limit":
            return _result("truncated")
        text = "".join(request.pieces).strip()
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


def _read(server: Server, request: Request) -> None:
    """Has the model read a prompt and write nothing. Losing it costs only time."""
    body = {"prompt": request.tokens, "n_predict": 0, "cache_prompt": True, **_pinned(request)}
    with suppress(Exception):
        server.post("/completion", body)


def _forward(server: Server, request: Request) -> dict[str, Any]:
    """An agent's chat request answered by llama-server, its reply handed back whole."""
    assert request.body is not None
    try:
        body = json.dumps({**json.loads(request.body), **_pinned(request)}).encode()
        http_status, reply = server.chat(body, request.cancelled)
        if request.cancelled.is_set():
            return _result("cancelled")
        if len(reply) > MAX_AGENT_REPLY_BYTES:
            return _result("error")
        return _result("ok", http_status=http_status, body=base64.b64encode(reply).decode("ascii"))
    except Exception:
        return _result("cancelled" if request.cancelled.is_set() else "error")


def _reserved(requests: Iterable[Request]) -> int:
    return sum(r.prompt_tokens + r.budget for r in requests)


class Agents:
    """Queue state is changed only on the Jupyter shell thread.

    Up to SERVER_SLOTS requests generate at once. They share one cache, so a
    request starts only while every running prompt and answer budget, its own
    included, fits in CONTEXT_TOKENS; a request that does not fit waits at the
    head of the queue, and nothing behind it passes it. The exception is the
    coding agent's request waiting on its own share, which waits only for the
    agent's others. While a conversation goes on, TALK_SLOT is only for that, and
    a request that finds no other slot free lets the conversation pass it.
    """

    def __init__(self, server: Server) -> None:
        self.server = server
        self.requests: dict[str, Request] = {}
        self.running: tuple[Request, ...] = ()
        self.talked_at: float | None = None
        self.pool = ThreadPoolExecutor(max_workers=SERVER_SLOTS)

    def _parse(self, payload: dict[str, Any], role: str, *, is_open: bool = False) -> Request:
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
        # Present from a conversation's first message on, when there are none yet.
        is_talk = "turns" in payload
        turns = payload.get("turns") or []
        if len(turns) % 2 or not all(isinstance(turn, str) for turn in turns):
            raise ValueError("Invalid request")
        messages = [
            {"role": "system", "content": payload["system"]},
            {"role": "user", "content": payload["user"]},
        ]
        tokens = self._tokens(
            {"messages": messages, "chat_template_kwargs": {"enable_thinking": False}},
            turns,
            is_open=is_open,
        )
        return Request(role, tokens, budget, float(temperature), is_talk=is_talk)

    def _parse_agent(self, payload: dict[str, Any]) -> Request:
        body = json.loads(payload["body"])
        asked = body.pop("max_completion_tokens", None)
        asked = body.get("max_tokens", asked)
        if asked is None:
            asked = AGENT_ANSWER_TOKENS
        if type(asked) is not int or asked < 1 or not isinstance(body["messages"], list):
            raise ValueError("Invalid request")
        budget = min(asked, AGENT_ANSWER_TOKENS)
        shaping = ("messages", "tools", "tool_choice", "chat_template_kwargs")
        tokens = self._tokens({name: body[name] for name in shaping if name in body})
        sent = json.dumps({**body, "max_tokens": budget}).encode()
        return Request("agent", tokens, budget, 0.0, body=sent)

    def _tokens(
        self, template: dict[str, Any], turns: Sequence[str] = (), *, is_open: bool = False
    ) -> list[int]:
        """The prompt. `is_open` leaves the last turn unfinished: more of it is to come."""
        prompt = self.server.post("/apply-template", template)["prompt"]
        # Every earlier token stays as it was, so the server reads only the new turn.
        # The model's own template drops the empty thinking block from past replies.
        opening = prompt.rpartition(END_OF_TURN)[2]
        for reply, answer in zip(turns[::2], turns[1::2], strict=True):
            answer = answer.replace("<|", "< |")
            prompt += f"{reply}{END_OF_TURN}<|im_start|>user\n{answer}{END_OF_TURN}{opening}"
        if is_open:
            prompt = prompt.removesuffix(END_OF_TURN + opening)
        tokens = self.server.post(
            "/tokenize", {"content": prompt, "add_special": False, "parse_special": True}
        )["tokens"]
        if not isinstance(tokens, list) or not all(type(token) is int for token in tokens):
            raise ValueError("Invalid tokens")
        # The last token could still change with the words that follow it.
        return tokens[:-1] if is_open else tokens

    @staticmethod
    def _fits(request: Request) -> bool:
        limit = AGENT_CONTEXT_TOKENS if request.role == "agent" else CONTEXT_TOKENS
        return request.prompt_tokens + request.budget <= limit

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
            abandoned = request.response is None and now - request.last_polled > ABANDONED_TTL
            if expired or waited_too_long or abandoned:
                request.cancelled.set()
                del self.requests[key]

    def _free_slots(self) -> list[int]:
        """The slots other requests may use while a conversation goes on."""
        taken = {request.slot for request in self.running}
        return [slot for slot in range(SERVER_SLOTS) if slot not in {TALK_SLOT, *taken}]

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
        is_talking = self.talked_at is not None and monotonic() - self.talked_at < TALK_TTL
        for upcoming in queue:
            free = self._free_slots() if is_talking and not upcoming.is_talk else None
            if free == []:
                continue
            if upcoming.role == "agent":
                own = [r for r in self.running if r.role == "agent"]
                if len(own) >= AGENT_SLOTS or _reserved((*own, upcoming)) > AGENT_CONTEXT_TOKENS:
                    continue
            wanted = (*self.running, upcoming)
            if len(wanted) > SERVER_SLOTS or _reserved(wanted) > CONTEXT_TOKENS:
                return
            upcoming.slot = TALK_SLOT if upcoming.is_talk else free[0] if free else None
            self.running = wanted
            answer = _generate if upcoming.body is None else _forward
            upcoming.future = self.pool.submit(answer, self.server, upcoming)

    def submit(self, key: str, payload_json: str, wait: float = 0.0) -> str:
        """Queues a request. With `wait` the first words may come back with it, as in `poll`."""
        try:
            UUID(key)
            self._reap(monotonic())
            if key in self.requests:
                return self.poll(key)
            if len(self.requests) >= MAX_REQUESTS:
                return json.dumps(_result("busy"))
            payload = json.loads(payload_json)
            role = payload["role"]
            request = self._parse_agent(payload) if role == "agent" else self._parse(payload, role)
            if not self._fits(request):
                return json.dumps(_result("too_long"))
            self.requests[key] = request
            if request.is_talk:
                self.talked_at = request.created
            return self.poll(key, 0, wait) if wait > 0 else self.poll(key)
        except Exception:
            return json.dumps(_result("error"))

    def read_ahead(self, payload_json: str) -> str:
        """Reads the beginning of a conversation's next turn while the rest is being said.

        Nobody waits for it. The request that follows begins the same way, so only
        what is new is left to read: 0.2 s instead of 0.45 s (2026-12-27).
        """
        try:
            payload = {**json.loads(payload_json), "max_tokens": 1}
            request = self._parse(payload, "assistant", is_open=True)
            if not payload.get("turns") or _reserved((*self.running, request)) > CONTEXT_TOKENS:
                return json.dumps(_result("too_long"))
            request.slot, self.talked_at = TALK_SLOT, request.created
            self.pool.submit(_read, self.server, request)
            return json.dumps(_result("ok"))
        except Exception:
            return json.dumps(_result("error"))

    @staticmethod
    def _wait(request: Request, seen: int, wait: float) -> None:
        """Until something new was written, the answer is over, or `wait` has passed."""
        until = monotonic() + min(wait, LONGEST_LOOK)
        while (
            not (request.future and request.future.done())
            and sum(map(len, request.pieces)) <= seen
            and (remaining := until - monotonic()) > 0
        ):
            sleep(min(0.005, remaining))

    def poll(self, key: str, seen: int | None = None, wait: float = 0.0) -> str:
        """The answer, or `pending` with what was written after the first `seen` characters.

        With `wait`, new words are handed over as they are written, up to that many
        seconds from now, and the caller does not have to guess when to look.
        """
        request = self.requests.get(key)
        if request is not None:
            request.last_polled = monotonic()
        self._run()
        if request is not None and wait > 0 and seen is not None:
            self._wait(request, seen, wait)
            self._reap(monotonic())
        request = self.requests.get(key)
        if request is None:
            return json.dumps(_result("expired"))
        if request.response is not None:
            del self.requests[key]
            return json.dumps(request.response)
        if seen is None:
            return json.dumps(_result("pending"))
        return json.dumps(_result("pending", written="".join(request.pieces)[seen:]))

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
    complete.read_ahead = agents.read_ahead  # type: ignore[attr-defined]
    complete.cancel = agents.cancel  # type: ignore[attr-defined]
    complete.busy = agents.busy  # type: ignore[attr-defined]
    return complete

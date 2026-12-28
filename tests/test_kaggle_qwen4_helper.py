"""The Qwen4 notebook helper: identity, prompt budget, queue and cancellation.

Fake llama-server responses exercise the helper without loading a model.
"""

from __future__ import annotations

import base64
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from uuid import uuid4

import pytest

from packages.llm import kaggle
from packages.llm.kaggle_metrics_kernel import queue_snapshot
from scripts import kaggle_qwen4_helper as helper

IDENTITY = {
    "model": helper.MODEL,
    "gpu_count": 2,
    "thinking": False,
    "context_tokens": helper.CONTEXT_TOKENS,
    "model_sha256": helper.MODEL_SHA256,
    "engram_sha256": helper.ENGRAM_SHA256,
    "port": 18184,
}


class FakeServer:
    """Answers the four endpoints the helper uses, the way llama-server b13024 did."""

    def __init__(self, *, prompt_tokens: int = 40, answer: str = "42", stop_type: str = "eos"):
        self.prompt_tokens = prompt_tokens
        self.answer = answer
        self.stop_type = stop_type
        self.healthy = True
        self.n_ctx = helper.CONTEXT_TOKENS
        self.slots = helper.SERVER_SLOTS
        self.model_path = f"/kaggle/tmp/jobrunner-qwen4/{helper.MODEL_FILE}"
        self.templates: list[dict] = []
        self.completions: list[dict] = []
        self.chats: list[dict] = []
        self.chat_status = 200
        #: The first token of each prompt says which user text it came from.
        self.ids: dict[str, int] = {}
        self.release = threading.Event()
        self.release.set()
        #: A user text's own gate, held in place of `release`, and its own length.
        self.gates: dict[str, threading.Event] = {}
        self.sizes: dict[str, int] = {}
        self.started: list[str] = []
        self.lock = threading.Lock()

    def get(self, path: str, timeout: float = 10.0) -> dict:
        if path == "/health":
            if not self.healthy:
                raise OSError("connection refused")
            return {"status": "ok"}
        assert path == "/props"
        return {
            "default_generation_settings": {"n_ctx": self.n_ctx},
            "total_slots": self.slots,
            "model_path": self.model_path,
        }

    def post(self, path: str, body: dict, timeout: float = 60.0) -> dict:
        if path == "/apply-template":
            self.templates.append(body)
            return {"prompt": body["messages"][1]["content"]}
        assert path == "/tokenize"
        assert body["add_special"] is False and body["parse_special"] is True
        marker = self.ids.setdefault(body["content"], len(self.ids))
        size = self.sizes.get(body["content"], self.prompt_tokens)
        return {"tokens": [marker, *range(size - 1)]}

    def user_of(self, body: dict) -> str:
        return next(user for user, marker in self.ids.items() if marker == body["prompt"][0])

    def stream(self, path: str, body: dict, cancelled: threading.Event):
        assert path == "/completion"
        user = self.user_of(body)
        with self.lock:
            self.completions.append(body)
            self.started.append(user)
        self.gates.get(user, self.release).wait(timeout=5)
        if cancelled.is_set():
            return
        yield {"content": self.answer, "stop": False}
        yield {
            "content": "",
            "stop": True,
            "stop_type": self.stop_type,
            "tokens_predicted": 2,
            "tokens_evaluated": self.prompt_tokens,
            "truncated": False,
        }

    def chat(self, body: bytes, cancelled: threading.Event) -> tuple[int, bytes]:
        user = json.loads(body)["messages"][1]["content"]
        with self.lock:
            self.chats.append(json.loads(body))
            self.started.append(user)
        self.gates.get(user, self.release).wait(timeout=5)
        return self.chat_status, b'{"answer": "' + user.encode() + b'"}'


def payload(**changes) -> str:
    return json.dumps(
        {
            "model": helper.MODEL,
            "system": "system",
            "user": "user",
            "max_tokens": 64,
            "temperature": 0.3,
            "role": "assistant",
            **changes,
        }
    )


def wait_for(complete, key: str) -> dict:
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        result = json.loads(complete.poll(key))
        if result["status"] != "pending":
            return result
        time.sleep(0.01)
    pytest.fail("the helper never answered")


def test_helper_and_provider_agree_on_identity():
    """The helper is sent to the kernel as text, so it cannot import these."""
    assert helper.MODEL == kaggle.QWEN4_MODEL
    assert kaggle.CONTEXT_TOKENS[kaggle.QWEN4_MODEL] == helper.CONTEXT_TOKENS
    assert helper.MODEL_SHA256 == kaggle.QWEN4_SHA256
    assert helper.ENGRAM_SHA256 == kaggle.QWEN4_ENGRAM_SHA256


@pytest.mark.parametrize(
    ("identity", "server"),
    [
        ({"model_sha256": "wrong"}, {}),
        ({"engram_sha256": "wrong"}, {}),
        ({"gpu_count": 1}, {}),
        ({"thinking": True}, {}),
        ({"context_tokens": 4096}, {}),
        ({}, {"n_ctx": 4096}),
        ({}, {"slots": 2}),
        ({}, {"model_path": "/kaggle/tmp/other.gguf"}),
    ],
)
def test_install_refuses_anything_but_the_pinned_server(identity, server):
    fake = FakeServer()
    for name, value in server.items():
        setattr(fake, name, value)
    with pytest.raises(ValueError):
        helper.install({**IDENTITY, **identity}, server=fake)


def test_health_reports_identity_without_generating():
    fake = FakeServer()
    complete = helper.install(IDENTITY, server=fake)
    report = complete.jobrunner_health()
    assert report == {
        "state": "ready",
        "protocol": 1,
        "model": kaggle.QWEN4_MODEL,
        "context_tokens": helper.CONTEXT_TOKENS,
        "gpu_count": 2,
        "thinking": False,
        "model_sha256": kaggle.QWEN4_SHA256,
        "engram_sha256": kaggle.QWEN4_ENGRAM_SHA256,
        "agent_slots": helper.SERVER_SLOTS,
        "helper_revision": helper.HELPER_REVISION,
    }
    assert fake.completions == []
    fake.healthy = False
    assert complete.jobrunner_health()["state"] == "model_not_ready"


def test_submitted_request_is_answered_with_thinking_off():
    fake = FakeServer()
    complete = helper.install(IDENTITY, server=fake)
    key = str(uuid4())
    first = json.loads(complete.submit(key, payload()))
    assert first["status"] in {"pending", "ok"}
    result = wait_for(complete, key) if first["status"] == "pending" else first
    assert result["status"] == "ok" and result["text"] == "42"
    assert result["model"] == kaggle.QWEN4_MODEL
    assert result["prompt_tokens"] == 40 and result["completion_tokens"] == 2
    assert fake.templates[0]["chat_template_kwargs"] == {"enable_thinking": False}
    assert fake.completions[0]["n_predict"] == 64
    assert fake.completions[0]["temperature"] == 0.3


def test_a_prompt_that_cannot_fit_is_refused_before_generation():
    fake = FakeServer(prompt_tokens=helper.CONTEXT_TOKENS - 10)
    complete = helper.install(IDENTITY, server=fake)
    result = json.loads(complete.submit(str(uuid4()), payload(max_tokens=64)))
    assert result["status"] == "too_long"
    assert fake.completions == []


def test_a_prompt_longer_than_the_old_context_still_fits():
    """130,880 tokens answered at 131,072 on 2026-12-08; it has to reach the model."""
    fake = FakeServer(prompt_tokens=130_048)
    complete = helper.install(IDENTITY, server=fake)
    key = str(uuid4())
    complete.submit(key, payload(max_tokens=1024))
    assert wait_for(complete, key)["status"] == "ok"


def test_an_answer_cut_at_the_budget_is_not_returned():
    complete = helper.install(IDENTITY, server=FakeServer(stop_type="limit"))
    key = str(uuid4())
    complete.submit(key, payload())
    assert wait_for(complete, key) == {"model": kaggle.QWEN4_MODEL, "status": "truncated"}


def test_cancel_stops_the_stream_and_frees_the_queue():
    fake = FakeServer()
    fake.release.clear()
    complete = helper.install(IDENTITY, server=fake)
    key = str(uuid4())
    complete.submit(key, payload())
    assert complete.busy()
    assert json.loads(complete.cancel(key))["status"] == "cancelled"
    fake.release.set()
    assert json.loads(complete.poll(key))["status"] == "expired"
    deadline = time.monotonic() + 5
    while complete.busy() and time.monotonic() < deadline:
        complete.poll(str(uuid4()))
        time.sleep(0.01)
    assert not complete.busy()


def test_cancel_releases_context_before_first_http_byte():
    processing = threading.Event()
    disconnected = threading.Event()
    release = threading.Event()

    class CompletionHandler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if len(body["prompt"]) > 1:
                processing.set()
                self.connection.settimeout(0.05)
                while not release.is_set():
                    try:
                        if not self.connection.recv(1):
                            disconnected.set()
                            return
                    except TimeoutError:
                        continue
                return
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'data: {"content":"ok","stop":true}\n')

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), CompletionHandler) as http:
        thread = threading.Thread(target=http.serve_forever, daemon=True)
        thread.start()
        agents = helper.Agents(helper.LoopbackServer(http.server_port))
        first, second = str(uuid4()), str(uuid4())
        try:
            agents.requests[first] = helper.Request(
                "assistant", [0] * (helper.CONTEXT_TOKENS - 1), 1, 0
            )
            assert json.loads(agents.poll(first))["status"] == "pending"
            assert processing.wait(2)
            agents.requests[second] = helper.Request("assistant", [1], 1, 0)
            assert json.loads(agents.poll(second))["status"] == "pending"
            sensor = SimpleNamespace(submit=agents.submit)
            before = queue_snapshot(sensor)
            assert before["reserved_context_tokens"] == helper.CONTEXT_TOKENS

            started_at = time.monotonic()
            assert json.loads(agents.cancel(first))["status"] == "cancelled"
            after = None
            while time.monotonic() - started_at < 1:
                result = json.loads(agents.poll(second))["status"]
                if result == "ok":
                    after = queue_snapshot(sensor)
                    break
                time.sleep(0.01)
            elapsed = time.monotonic() - started_at
            current = queue_snapshot(sensor)
            print(f"cancel after {elapsed:.3f}s: {before} -> {current}; queued result: {result}")
            assert after is not None, f"queued request still {result} at {elapsed:.3f}s: {current}"
            assert after["reserved_context_tokens"] == 0
            assert disconnected.is_set()
        finally:
            release.set()
            agents.pool.shutdown()
            http.shutdown()
            thread.join()


def test_queue_ttl_expires_waiting_requests_but_keeps_running_requests():
    fake = FakeServer(prompt_tokens=helper.CONTEXT_TOKENS - 1)
    fake.release.clear()
    agents = helper.Agents(fake)
    first, second = str(uuid4()), str(uuid4())
    message = payload(max_tokens=1)
    try:
        assert json.loads(agents.submit(first, message))["status"] == "pending"
        assert json.loads(agents.submit(second, message))["status"] == "pending"
        running, waiting = agents.requests[first], agents.requests[second]
        running.created -= helper.REQUEST_TTL + 1
        waiting.created -= helper.REQUEST_TTL + 1

        assert json.loads(agents.poll(second))["status"] == "expired"
        assert waiting.future is None
        assert json.loads(agents.poll(first))["status"] == "pending"
        assert not running.cancelled.is_set()
        fake.release.set()
        assert wait_for(agents, first)["status"] == "ok"
    finally:
        fake.release.set()
        agents.pool.shutdown()


def started(fake: FakeServer, count: int) -> list[str]:
    """What has reached the model once `count` requests have, after a moment for strays."""
    deadline = time.monotonic() + 5
    while len(fake.started) < count and time.monotonic() < deadline:
        time.sleep(0.01)
    time.sleep(0.05)
    return list(fake.started)


def hold(fake: FakeServer, *users: str) -> None:
    for user in users:
        fake.gates[user] = threading.Event()


def test_requests_generate_in_every_slot_at_once():
    fake = FakeServer()
    fake.release.clear()
    complete = helper.install(IDENTITY, server=fake)
    keys = [str(uuid4()) for _ in range(helper.SERVER_SLOTS + 2)]
    for number, key in enumerate(keys):
        complete.submit(key, payload(user=f"q{number}"))
    assert sorted(started(fake, helper.SERVER_SLOTS)) == sorted(
        f"q{number}" for number in range(helper.SERVER_SLOTS)
    )
    fake.release.set()
    assert all(wait_for(complete, key)["status"] == "ok" for key in keys)
    assert len(fake.started) == len(keys)


def test_running_requests_share_one_context():
    """Two prompts that fit alone but not together run one after the other."""
    fake = FakeServer()
    half = helper.CONTEXT_TOKENS // 2
    fake.sizes = {"first": half, "second": half}
    hold(fake, "first")
    complete = helper.install(IDENTITY, server=fake)
    first, second = str(uuid4()), str(uuid4())
    complete.submit(first, payload(user="first", max_tokens=64))
    complete.submit(second, payload(user="second", max_tokens=64))
    assert started(fake, 1) == ["first"]
    complete.poll(second)
    assert started(fake, 1) == ["first"]
    fake.gates["first"].set()
    assert wait_for(complete, first)["status"] == "ok"
    assert wait_for(complete, second)["status"] == "ok"
    assert fake.started == ["first", "second"]


def test_a_request_that_does_not_fit_yet_is_not_passed():
    fake = FakeServer()
    # Fits alone (CONTEXT_TOKENS - 32 with its budget), not beside "small".
    fake.sizes = {"big": helper.CONTEXT_TOKENS - 1024 - 32}
    hold(fake, "small")
    complete = helper.install(IDENTITY, server=fake)
    small, big, later = (str(uuid4()) for _ in range(3))
    complete.submit(small, payload(role="resume", user="small"))
    complete.submit(big, payload(role="resume", user="big", max_tokens=1024))
    complete.submit(later, payload(role="resume", user="later"))
    complete.poll(later)
    assert started(fake, 1) == ["small"]
    fake.gates["small"].set()
    for key in (small, big, later):
        assert wait_for(complete, key)["status"] == "ok"
    assert fake.started == ["small", "big", "later"]


def test_chat_goes_before_queued_rewrites():
    fake = FakeServer()
    fillers = [f"filler{number}" for number in range(helper.SERVER_SLOTS)]
    hold(fake, *fillers)
    complete = helper.install(IDENTITY, server=fake)
    keys = {user: str(uuid4()) for user in [*fillers, "rewrite", "chat"]}
    for user in fillers:
        complete.submit(keys[user], payload(role="resume", user=user))
    complete.submit(keys["rewrite"], payload(role="resume", user="rewrite"))
    complete.submit(keys["chat"], payload(role="assistant", user="chat"))
    assert sorted(started(fake, len(fillers))) == sorted(fillers)
    fake.gates[fillers[0]].set()
    wait_for(complete, keys[fillers[0]])
    assert started(fake, len(fillers) + 1)[len(fillers) :] == ["chat"]
    for user in fillers[1:]:
        fake.gates[user].set()
    for key in keys.values():
        wait_for(complete, key)
    assert fake.started[len(fillers) :] == ["chat", "rewrite"]


@pytest.mark.parametrize(
    "changes",
    [
        {"model": kaggle.QWEN38_MODEL},
        {"max_tokens": 0},
        {"max_tokens": helper.MAX_ANSWER_TOKENS + 1},
        {"temperature": 3},
        {"role": "other"},
        {"user": 7},
    ],
)
def test_invalid_requests_get_a_fixed_error(changes):
    fake = FakeServer()
    complete = helper.install(IDENTITY, server=fake)
    result = json.loads(complete.submit(str(uuid4()), payload(**changes)))
    assert result == {"model": kaggle.QWEN4_MODEL, "status": "error"}
    assert fake.completions == []


def agent_payload(user: str, **body) -> str:
    messages = [{"role": "system", "content": "s"}, {"role": "user", "content": user}]
    return json.dumps({"role": "agent", "body": json.dumps({"messages": messages, **body})})


def submit(agents: helper.Agents, text: str) -> str:
    key = str(uuid4())
    assert json.loads(agents.submit(key, text))["status"] == "pending"
    return key


@pytest.fixture
def held():
    """A server that answers nothing until released, and the one queue before it."""
    fake = FakeServer()
    fake.release.clear()
    agents = helper.Agents(fake)
    yield fake, agents
    fake.release.set()
    agents.pool.shutdown()


def test_six_requests_from_both_callers_never_pass_four_slots(held):
    fake, agents = held
    keys = [submit(agents, agent_payload(f"agent {n}")) for n in range(3)]
    keys += [submit(agents, payload(user=f"chat {n}")) for n in range(3)]

    assert sorted(started(fake, 4)) == ["agent 0", "agent 1", "chat 0", "chat 1"]
    assert agents.busy()
    fake.release.set()
    assert {wait_for(agents, key)["status"] for key in keys} == {"ok"}
    assert len(fake.started) == 6


def test_the_agent_leaves_two_slots_for_the_assistant(held):
    fake, agents = held
    for n in range(4):
        submit(agents, agent_payload(f"agent {n}"))
    assert len(started(fake, 2)) == helper.AGENT_SLOTS == 2

    submit(agents, payload(user="chat"))
    assert started(fake, 3)[-1] == "chat"


def test_long_agent_prompts_leave_room_for_a_chat_question(held):
    fake, agents = held
    fake.sizes = {"agent 0": 60_000, "agent 1": 60_000, "chat": 30_000}
    submit(agents, agent_payload("agent 0"))
    submit(agents, agent_payload("agent 1"))
    submit(agents, payload(user="chat", role="resume"))
    assert started(fake, 2) == ["agent 0", "chat"]


def test_an_agent_reply_comes_back_whole_with_its_http_status():
    fake = FakeServer()
    fake.chat_status = 400
    agents = helper.Agents(fake)
    result = wait_for(agents, submit(agents, agent_payload("hi", tools=[{"type": "function"}])))
    assert (result["status"], result["http_status"]) == ("ok", 400)
    assert base64.b64decode(result["body"]) == b'{"answer": "hi"}'
    assert fake.chats[0]["tools"] == fake.templates[0]["tools"] == [{"type": "function"}]


@pytest.mark.parametrize(
    ("asked", "sent"),
    [({}, 16_384), ({"max_tokens": 50}, 50), ({"max_completion_tokens": 90_000}, 16_384)],
)
def test_an_agent_answer_is_no_longer_than_what_is_reserved(held, asked, sent):
    fake, agents = held
    submit(agents, agent_payload("hi", **asked))
    started(fake, 1)
    assert fake.chats[0]["max_tokens"] == sent
    assert agents.running[0].budget == sent


def test_an_agent_prompt_over_its_share_is_refused():
    fake = FakeServer(prompt_tokens=helper.AGENT_CONTEXT_TOKENS)
    agents = helper.Agents(fake)
    assert json.loads(agents.submit(str(uuid4()), agent_payload("hi")))["status"] == "too_long"
    assert fake.chats == []


@pytest.mark.parametrize("body", ["[]", "not json", '{"messages": "hi"}', '{"max_tokens": true}'])
def test_a_malformed_agent_request_gets_a_fixed_error(body):
    agents = helper.Agents(FakeServer())
    result = json.loads(agents.submit(str(uuid4()), json.dumps({"role": "agent", "body": body})))
    assert result == {"model": helper.MODEL, "status": "error"}


def test_cancelling_an_agent_request_closes_its_connection_and_frees_the_slot():
    processing, disconnected = threading.Event(), threading.Event()

    class ChatHandler(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            assert self.path == "/v1/chat/completions"
            processing.set()
            self.connection.settimeout(5)
            if not self.connection.recv(1):
                disconnected.set()

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), ChatHandler) as http:
        thread = threading.Thread(target=http.serve_forever, daemon=True)
        thread.start()
        agents = helper.Agents(helper.LoopbackServer(http.server_port))
        key = str(uuid4())
        agents.requests[key] = helper.Request("agent", [1], 1, 0, body=b"{}")
        try:
            assert json.loads(agents.poll(key))["status"] == "pending"
            assert processing.wait(2)
            agents.cancel(key)
            assert disconnected.wait(2)
            deadline = time.monotonic() + 2
            while agents.busy() and time.monotonic() < deadline:
                time.sleep(0.01)
            assert not agents.busy()
        finally:
            agents.pool.shutdown()
            http.shutdown()
            thread.join()


def test_a_request_nobody_asks_about_any_more_gives_its_slot_back(held):
    """A caller that slept or crashed never cancels; the next caller must not wait for it."""
    fake, agents = held
    left = submit(agents, payload(user="left behind"))
    kept = submit(agents, payload(user="kept"))
    started(fake, 2)
    abandoned = agents.requests[left]
    abandoned.last_polled -= helper.ABANDONED_TTL + 1

    assert json.loads(agents.poll(kept))["status"] == "pending"
    assert abandoned.cancelled.is_set()
    assert not agents.requests[kept].cancelled.is_set()
    assert json.loads(agents.poll(left))["status"] == "expired"


def slots_of(fake: FakeServer) -> dict[str, int | None]:
    return {fake.user_of(body): body.get("id_slot") for body in fake.completions}


def test_without_a_conversation_llama_server_chooses_every_slot(held):
    fake, agents = held
    for number in range(helper.SERVER_SLOTS):
        agents.submit(str(uuid4()), payload(user=f"q{number}"))

    started(fake, helper.SERVER_SLOTS)

    assert set(slots_of(fake).values()) == {None}


def test_a_conversation_keeps_its_slot_and_other_work_uses_the_rest(held):
    fake, agents = held
    agents.submit(str(uuid4()), payload(user="hello", turns=[]))
    fake.gates.setdefault("hello", threading.Event()).set()
    for number in range(helper.SERVER_SLOTS):
        agents.submit(str(uuid4()), payload(user=f"job{number}"))

    others = helper.SERVER_SLOTS - 1
    assert len(started(fake, 1 + others)) == 1 + others
    pinned = slots_of(fake)
    assert pinned.pop("hello") == helper.TALK_SLOT
    assert sorted(pinned.values()) == [
        s for s in range(helper.SERVER_SLOTS) if s != helper.TALK_SLOT
    ]


def test_a_conversation_passes_work_that_waits_for_another_slot(held):
    fake, agents = held
    fake.gates["hello"] = threading.Event()
    fake.gates["hello"].set()
    first = str(uuid4())
    agents.submit(first, payload(user="hello", turns=[]))
    wait_for(agents, first)
    for number in range(helper.SERVER_SLOTS):
        agents.submit(str(uuid4()), payload(user=f"job{number}"))
    agents.submit(str(uuid4()), payload(user="again", turns=[]))

    assert "again" in started(fake, 1 + helper.SERVER_SLOTS)
    assert slots_of(fake)["again"] == helper.TALK_SLOT


def test_the_slot_is_given_back_once_nobody_has_talked_for_a_while(held, monkeypatch):
    fake, agents = held
    agents.submit(str(uuid4()), payload(user="hello", turns=[]))
    monkeypatch.setattr(helper, "TALK_TTL", 0.0)
    for number in range(helper.SERVER_SLOTS - 1):
        agents.submit(str(uuid4()), payload(user=f"q{number}"))

    started(fake, helper.SERVER_SLOTS)

    pinned = slots_of(fake)
    assert pinned.pop("hello") == helper.TALK_SLOT
    assert set(pinned.values()) == {None}


def test_the_coding_agent_leaves_the_conversation_its_slot(held):
    fake, agents = held
    agents.submit(str(uuid4()), payload(user="hello", turns=[]))
    submit(agents, agent_payload("agent work"))

    started(fake, 2)

    assert fake.chats[0]["id_slot"] != helper.TALK_SLOT


class PrefixServer(FakeServer):
    """Tokenizes one character at a time so the two prompts can be compared."""

    def post(self, path, body, timeout=60.0):
        if path == "/completion":
            self.completions.append(body)
            return {}
        if path == "/tokenize":
            return {"tokens": list(map(ord, body["content"]))}
        return super().post(path, body, timeout)

    def user_of(self, body):
        return "".join(map(chr, body["prompt"]))


def test_read_ahead_caches_only_a_prefix_in_the_conversation_slot():
    server = PrefixServer()
    agents = helper.Agents(server)
    notes = "[Round notes]\n\nTheir answer:\n"
    with agents.pool:
        result = json.loads(agents.read_ahead(payload(turns=["What broke?", notes])))
        assert result["status"] == "ok"
        assert not agents.requests
        started_key = str(uuid4())
        agents.submit(started_key, payload(turns=["What broke?", notes + "The doors stuck."]))
        assert wait_for(agents, started_key)["status"] == "ok"

    read, answer = sorted(server.completions, key=lambda body: body["n_predict"])
    assert read["n_predict"] == 0
    assert read["cache_prompt"] is True
    assert read["id_slot"] == answer["id_slot"] == helper.TALK_SLOT
    assert read["prompt"] == answer["prompt"][: len(read["prompt"])]
    assert server.user_of(read).endswith(notes[:-1])


@pytest.mark.parametrize(
    ("turns", "prompt_tokens"),
    [(None, 40), ([], 40), (["Question?", "Notes"], helper.CONTEXT_TOKENS + 2)],
)
def test_read_ahead_skips_missing_turns_and_oversized_prompts(turns, prompt_tokens):
    server = FakeServer(prompt_tokens=prompt_tokens)
    agents = helper.Agents(server)
    with agents.pool:
        result = json.loads(agents.read_ahead(payload(turns=turns)))
        assert result["status"] != "ok"
    assert not server.completions
    assert not agents.requests


def test_read_ahead_absorbs_a_completion_error(monkeypatch):
    server = PrefixServer()
    agents = helper.Agents(server)
    post = server.post
    submit_read = agents.pool.submit
    reads = []

    def broken(path, body, timeout=60.0):
        if path == "/completion":
            server.completions.append(body)
            raise OSError("the model stopped answering")
        return post(path, body, timeout)

    def track(*args, **kwargs):
        future = submit_read(*args, **kwargs)
        reads.append(future)
        return future

    monkeypatch.setattr(server, "post", broken)
    monkeypatch.setattr(agents.pool, "submit", track)
    with agents.pool:
        result = json.loads(agents.read_ahead(payload(turns=["Question?", "Notes"])))
        assert result["status"] == "ok"
        assert len(reads) == 1
        assert reads[0].result(timeout=2) is None
    assert len(server.completions) == 1
    assert not agents.requests


def test_poll_returns_only_the_new_piece_as_soon_as_written(held, monkeypatch):
    _, agents = held
    key = submit(agents, payload())
    request = agents.requests[key]
    request.pieces.append("The")
    waits = []

    def write(seconds):
        waits.append(seconds)
        request.pieces.append(" doors")

    monkeypatch.setattr(helper, "sleep", write)
    result = json.loads(agents.poll(key, seen=3, wait=helper.LONGEST_LOOK))

    assert result["status"] == "pending"
    assert result["written"] == " doors"
    assert len(waits) == 1


def test_poll_caps_a_long_wait_at_the_notebook_limit(held, monkeypatch):
    _, agents = held
    elapsed = 0.0
    monkeypatch.setattr(helper, "LONGEST_LOOK", 0.012)

    def advance(seconds):
        nonlocal elapsed
        elapsed += seconds

    monkeypatch.setattr(helper, "monotonic", lambda: elapsed)
    monkeypatch.setattr(helper, "sleep", advance)
    key = submit(agents, payload())

    result = json.loads(agents.poll(key, seen=0, wait=60))

    assert result["status"] == "pending"
    assert result["written"] == ""
    assert elapsed == pytest.approx(helper.LONGEST_LOOK)


def test_poll_returns_a_finished_answer_without_waiting(held, monkeypatch):
    server, agents = held
    key = submit(agents, payload())
    future = agents.requests[key].future
    assert future is not None
    server.release.set()
    future.result(timeout=2)
    monkeypatch.setattr(helper, "sleep", lambda _: pytest.fail("finished poll waited"))

    result = json.loads(agents.poll(key, seen=len(server.answer), wait=60))

    assert result["status"] == "ok"
    assert result["text"] == server.answer


def test_poll_with_zero_wait_keeps_the_previous_behavior(held, monkeypatch):
    _, agents = held
    key = submit(agents, payload())
    agents.requests[key].pieces.append("The doors")
    monkeypatch.setattr(helper, "sleep", lambda _: pytest.fail("zero-wait poll waited"))

    assert agents.poll(key, seen=3, wait=0) == agents.poll(key, seen=3)
    assert json.loads(agents.poll(key, seen=3, wait=0))["written"] == " doors"

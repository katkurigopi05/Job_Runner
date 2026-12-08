"""The Qwen4 notebook helper: identity, prompt budget, queue and cancellation.

A fake llama-server stands in for the one on the kernel's loopback; nothing
here opens a socket or loads a model.
"""

from __future__ import annotations

import json
import threading
import time
from uuid import uuid4

import pytest

from packages.llm import kaggle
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
        self.slots = 1
        self.model_path = f"/kaggle/tmp/jobrunner-qwen4/{helper.MODEL_FILE}"
        self.templates: list[dict] = []
        self.completions: list[dict] = []
        #: The first token of each prompt says which user text it came from.
        self.ids: dict[str, int] = {}
        self.release = threading.Event()
        self.release.set()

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
        return {"tokens": [marker, *range(self.prompt_tokens - 1)]}

    def stream(self, path: str, body: dict, cancelled: threading.Event):
        assert path == "/completion"
        self.completions.append(body)
        self.release.wait(timeout=5)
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
        "agent_slots": 1,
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


def test_a_prompt_longer_than_the_test_server_context_still_fits():
    """15,554 tokens answered at 16,384 on 2026-12-07; it has to reach the model."""
    fake = FakeServer(prompt_tokens=15_000)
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


def test_chat_goes_before_queued_rewrites():
    fake = FakeServer()
    fake.release.clear()
    complete = helper.install(IDENTITY, server=fake)
    first, rewrite, chat = (str(uuid4()) for _ in range(3))
    complete.submit(first, payload(role="resume", user="first"))
    complete.submit(rewrite, payload(role="resume", user="rewrite"))
    complete.submit(chat, payload(role="assistant", user="chat"))
    fake.release.set()
    for key in (first, chat, rewrite):
        wait_for(complete, key)
    names = {marker: user for user, marker in fake.ids.items()}
    assert [names[body["prompt"][0]] for body in fake.completions] == ["first", "chat", "rewrite"]


@pytest.mark.parametrize(
    "changes",
    [
        {"model": kaggle.QWEN38_MODEL},
        {"max_tokens": 0},
        {"max_tokens": 1025},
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

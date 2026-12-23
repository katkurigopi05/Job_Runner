"""The loopback bridge with the Kaggle kernel replaced by a deterministic fake."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import stat
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from packages.llm import kaggle, kaggle_bridge
from scripts.kaggle_agent import _allowed

_MODEL = kaggle_bridge.MODEL
_PATH = "/v1/chat/completions"
_SESSION_URL = (
    "https://kkb-production.jupyter-proxy.kaggle.net/k/123/mock-credential-never-log/proxy"
)
_CALL = {
    "id": "call_fixture",
    "type": "function",
    "function": {"name": "read_file", "arguments": '{"path":"README.md"}'},
}
_USAGE = {"prompt_tokens": 17, "completion_tokens": 5, "total_tokens": 22}
_COMPLETION = {
    "id": "chatcmpl-fixture",
    "object": "chat.completion",
    "model": _MODEL,
    "choices": [
        {
            "index": 0,
            "message": {"role": "assistant", "tool_calls": [_CALL]},
            "finish_reason": "tool_calls",
        }
    ],
    "usage": _USAGE,
}
_REQUEST = {
    "model": _MODEL,
    "messages": [{"role": "user", "content": "synthetic prompt never log"}],
    "tools": [{"type": "function", "function": {"name": "read_file"}}],
    "tool_choice": "auto",
    "temperature": 0.2,
    "max_tokens": 123,
}


def _connection() -> kaggle.Connection:
    return kaggle.Connection.model_validate({"server_url": _SESSION_URL, "kernel_id": UUID(int=1)})


@dataclass
class Kernel:
    connection: kaggle.Connection = field(default_factory=_connection)
    reply: bytes = field(default_factory=lambda: json.dumps(_COMPLETION).encode())
    calls: list[str] = field(default_factory=list)
    active: int = 0
    peak: int = 0
    release: asyncio.Event | None = None
    started: asyncio.Event = field(default_factory=asyncio.Event)
    error: str | None = None

    async def chat(self, payload: str) -> kaggle_bridge.KernelReply:
        self.calls.append(payload)
        self.active += 1
        self.peak = max(self.peak, self.active)
        if self.active == 2:
            self.started.set()
        try:
            if self.error:
                raise RuntimeError(self.error)
            if self.release is not None:
                await self.release.wait()
            return kaggle_bridge.KernelReply(200, self.reply)
        finally:
            self.active -= 1


@pytest.fixture
def kernel(monkeypatch: pytest.MonkeyPatch) -> Kernel:
    fake = Kernel()

    async def open_kernel() -> Kernel:
        return fake

    monkeypatch.setattr(kaggle_bridge, "_open_kernel", open_kernel)
    return fake


@pytest.fixture
def bridge(tmp_path: Path) -> tuple[FastAPI, Path]:
    file = tmp_path / "kaggle-bridge.token"
    return kaggle_bridge.create_app(token_file=file, queue_timeout=0.05), file


@pytest.fixture
async def api(bridge: tuple[FastAPI, Path]):
    app, file = bridge
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://127.0.0.1:8790") as client,
    ):
        yield client, file.read_text().strip()


async def test_bearer_is_required_and_private(api, bridge, kernel):
    client, token = api
    _, file = bridge
    assert stat.S_IMODE(file.stat().st_mode) == 0o600
    assert file.stat().st_uid == os.getuid()
    assert (await client.get("/v1/models")).status_code == 401
    assert (
        await client.post(_PATH, json=_REQUEST, headers={"Authorization": "Bearer wrong"})
    ).status_code == 401
    response = await client.get("/v1/models", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 200
    assert response.json()["data"][0]["id"] == _MODEL
    assert kernel.calls == []


@pytest.mark.parametrize(
    "headers",
    [
        {"Host": "not-loopback.example:8790"},
        {"Host": "192.168.1.3:8790"},
        {"Host": "127.0.0.1@elsewhere.example"},
        {"Origin": "https://not-loopback.example"},
        {"X-Forwarded-Host": "not-loopback.example"},
    ],
)
async def test_non_loopback_host_and_origin_are_refused(api, kernel, headers):
    client, token = api
    response = await client.post(
        _PATH,
        json=_REQUEST,
        headers={
            **headers,
            "Authorization": f"Bearer {token}",
        },
    )
    assert response.status_code == 401
    assert kernel.calls == []


async def test_forwards_the_entire_body_and_keeps_llama_reply(api, kernel, caplog):
    client, token = api
    payload = json.dumps(_REQUEST, indent=4) + "\n"
    with caplog.at_level(logging.INFO, logger=kaggle_bridge.__name__):
        response = await client.post(
            _PATH, content=payload, headers={"Authorization": f"Bearer {token}"}
        )
    assert kernel.calls == [payload]
    assert response.content == kernel.reply and response.json() == _COMPLETION
    assert "prompt_tokens=17 completion_tokens=5" in caplog.text
    assert "synthetic prompt" not in caplog.text
    assert token not in caplog.text


async def test_forwards_stream_flag_and_replays_sse_chunks(api, kernel):
    client, token = api
    chunk = {
        "id": "chatcmpl-fixture",
        "object": "chat.completion.chunk",
        "choices": [{"index": 0, "delta": {"tool_calls": [{"index": 0, **_CALL}]}}],
    }
    kernel.reply = (
        f"data: {json.dumps(chunk)}\n\n"
        f"data: {json.dumps({'choices': [], 'usage': _USAGE})}\n\n"
        "data: [DONE]\n\n"
    ).encode()
    response = await client.post(
        _PATH,
        json={**_REQUEST, "stream": True},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.content == kernel.reply
    assert response.text.endswith("data: [DONE]\n\n")
    assert json.loads(kernel.calls[0]) == {**_REQUEST, "stream": True}


async def test_not_ready_uses_the_dashboard_message(api, monkeypatch):
    client, token = api
    monkeypatch.setattr(kaggle, "read_connection", lambda _: _connection())

    async def state(connection):
        assert connection == _connection()
        return kaggle.KaggleStatus(state="expired", detail="private detail")

    monkeypatch.setattr(kaggle_bridge.kaggle_connection, "saved_status", state)
    response = await client.post(_PATH, json=_REQUEST, headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 503
    assert response.json()["error"]["message"] == (
        "Kaggle model is not loaded: load it from the dashboard."
    )


async def test_two_slots_queue_excess_and_timeout(api, kernel):
    client, token = api
    kernel.release = asyncio.Event()

    async def complete():
        return await client.post(_PATH, json=_REQUEST, headers={"Authorization": f"Bearer {token}"})

    first = [asyncio.create_task(complete()) for _ in range(2)]
    try:
        await asyncio.wait_for(kernel.started.wait(), 1)
        third = await complete()
        assert third.status_code == 503
        assert "slots are busy" in third.json()["error"]["message"]
        assert kernel.peak == 2 and len(kernel.calls) == 2
    finally:
        kernel.release.set()
        replies = await asyncio.gather(*first)
    assert all(reply.status_code == 200 for reply in replies)
    assert (await complete()).status_code == 200


async def test_credentials_are_not_reflected_by_transport_errors_or_replies(api, kernel, caplog):
    client, token = api
    headers = {"Authorization": f"Bearer {token}"}
    kernel.error = f"{_SESSION_URL} {token}"
    with caplog.at_level(logging.INFO):
        failed = await client.post(_PATH, json=_REQUEST, headers=headers)
        kernel.error = None
        kernel.reply = json.dumps({"echo": f"{_SESSION_URL} {token}"}).encode()
        echoed = await client.post(_PATH, json=_REQUEST, headers=headers)
        tainted = await client.post(
            _PATH,
            json={**_REQUEST, "messages": [{"role": "user", "content": token}]},
            headers=headers,
        )
    assert failed.status_code == echoed.status_code == 502
    assert tainted.status_code == 400 and len(kernel.calls) == 2
    for output in (failed.text, echoed.text, tainted.text, caplog.text):
        assert _SESSION_URL not in output and token not in output


async def test_kernel_connection_uses_direct_async_job_and_preserves_reply(monkeypatch):
    bridge = kaggle_bridge.BridgeKernel(connection=_connection(), model=kaggle.QWEN4_MODEL)
    monkeypatch.setattr(bridge, "POLL_INTERVAL_S", 0)
    exchanges: list[tuple[str, dict[str, Any]]] = []
    payload = json.dumps(_REQUEST)
    raw = json.dumps(_COMPLETION).encode()

    async def exchange(expression, **options):
        exchanges.append((expression, options))
        if len(exchanges) == 1:
            assert "'submit'" in expression and repr(payload) in expression
            return {"state": "pending"}
        assert "'poll'" in expression and options["max_size"] > len(raw)
        return {"state": "done", "status": 200, "body": base64.b64encode(raw).decode()}

    monkeypatch.setattr(bridge, "_exchange", exchange)
    assert await bridge.chat(payload) == kaggle_bridge.KernelReply(200, raw)


@pytest.mark.parametrize(
    "argv",
    [
        ["git", "push"],
        ["git", "-C", "/private/tmp", "add", "."],
        ["curl", "http://127.0.0.1"],
        ["cat", "/private/tmp/outside"],
        ["sh", "-c", "git status"],
        ["npm", "install"],
    ],
)
def test_agent_command_allowlist_blocks_other_programs(tmp_path, argv):
    with pytest.raises(ValueError, match="allowlist"):
        _allowed(argv, tmp_path)

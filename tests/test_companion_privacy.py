"""Exercise Companion privacy with real routes, storage and a deterministic decoder."""

from __future__ import annotations

import base64
import socket
import tempfile
import uuid
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text

from apps.api.routers import interview_companion, interview_companion_audio
from packages.core.config import get_settings
from packages.interview.companion.contracts import CompanionContext
from packages.interview.companion.records import Records
from packages.interview.companion.registry import Registry
from tests import test_companion_audio as audio
from tests.test_companion_audio import decoder as decoder
from tests.test_companion_audio import desk as desk


@pytest.fixture
def outside_attempts(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Record blocked attempts even when the caller catches the socket error."""
    attempts: list[str] = []

    def check(host: object) -> None:
        if host != "127.0.0.1" and host != b"127.0.0.1":
            attempts.append(str(host))
            raise PermissionError("The Companion privacy test allows only 127.0.0.1")

    def check_address(address: Any) -> None:
        check(address[0] if isinstance(address, tuple) else address)

    def guard_connect(method: Any) -> Any:
        def guarded(sock: socket.socket, address: Any) -> Any:
            check_address(address)
            return method(sock, address)

        return guarded

    def guard_lookup(method: Any) -> Any:
        def guarded(host: Any, *args: Any, **kwargs: Any) -> Any:
            check(host)
            return method(host, *args, **kwargs)

        return guarded

    sendto = socket.socket.sendto
    sendmsg = socket.socket.sendmsg

    def guarded_sendto(sock: socket.socket, data: bytes, *args: Any) -> int:
        check_address(args[-1])
        return sendto(sock, data, *args)

    def guarded_sendmsg(
        sock: socket.socket, buffers: Any, ancdata: Any = (), flags: int = 0, address: Any = None
    ) -> int:
        if address is not None:
            check_address(address)
        return sendmsg(sock, buffers, ancdata, flags, address)

    for name in ("connect", "connect_ex"):
        monkeypatch.setattr(socket.socket, name, guard_connect(getattr(socket.socket, name)))
    for name in ("getaddrinfo", "gethostbyname", "gethostbyname_ex", "gethostbyaddr"):
        monkeypatch.setattr(socket, name, guard_lookup(getattr(socket, name)))
    monkeypatch.setattr(socket.socket, "sendto", guarded_sendto)
    monkeypatch.setattr(socket.socket, "sendmsg", guarded_sendmsg)
    return attempts


async def database_contains(desk: audio.Desk, markers: tuple[bytes, ...]) -> bool:
    async with desk.maker() as db:
        tables = await db.scalars(
            text("""
            SELECT format('%I.%I', schemaname, tablename)
            FROM pg_tables WHERE schemaname = 'public'
        """)
        )
        for table in tables:
            for marker in markers:
                # PostgreSQL quotes the identifiers above. The marker is a bound value.
                if await db.scalar(
                    text(
                        f"SELECT EXISTS(SELECT FROM {table} AS record_data "
                        "WHERE strpos(record_data::text, :marker) > 0)"
                    ),
                    {"marker": marker.decode("ascii")},
                ):
                    return True
    return False


def assert_no_file_contains(folder: Path, markers: tuple[bytes, ...]) -> None:
    overlap = max(map(len, markers)) - 1
    for path in folder.rglob("*"):
        if path.is_file() and not path.is_symlink():
            with path.open("rb") as stream:
                tail = b""
                while chunk := stream.read(64 * 1024):
                    data = tail + chunk
                    assert all(marker not in data for marker in markers), path
                    tail = data[-overlap:]


@pytest.mark.asyncio
@pytest.mark.parametrize("save", [True, False], ids=["save-then-delete", "leave-without-save"])
async def test_whole_session_stays_local_and_discard_leaves_no_trace(
    desk: audio.Desk,
    decoder: type[audio.Decoder],
    outside_attempts: list[str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
    save: bool,
) -> None:
    marker = f"Companion privacy {uuid.uuid4().hex}"
    marker_bytes = marker.encode("ascii")
    spoken = f"How did you test the pipeline? {marker}"
    monkeypatch.setattr(audio, "WORDS", spoken)
    storage, scratch = tmp_path / "storage", tmp_path / "tmp"
    storage.mkdir(exist_ok=True)
    scratch.mkdir()
    monkeypatch.setenv("STORAGE_ROOT", str(storage))
    monkeypatch.setattr(get_settings(), "storage_root", storage)
    monkeypatch.setenv("TMPDIR", str(scratch))
    monkeypatch.setattr(tempfile, "tempdir", str(scratch))

    # Tag a small part of a valid PCM chunk, so a raw, hex or base64 audio write is detectable.
    tag = marker_bytes + b" " * (len(marker_bytes) % 2)
    pcm = audio.SOUND[: -len(tag)] + tag
    audio_markers = (tag.hex().encode(), base64.b64encode(pcm))
    markers = (marker_bytes, *audio_markers)

    session_id = str((await audio.start(desk, (await audio.owner(desk)).application))["id"])
    url = f"{audio.BASE}/sessions/{session_id}"
    typed = await desk.client.put(
        f"{url}/questions/1", json={"text": f"Tell me about testing. {marker}"}
    )
    assert typed.status_code == 200
    assert typed.json()["suggestion"]
    heard = await audio.send(desk, session_id, uuid.uuid4(), pcm=pcm)
    assert heard.status_code == 200
    assert marker in heard.json()["text"]
    hint = await desk.client.put(
        f"{url}/questions/2", json={"text": heard.json()["text"], "origin": "audio"}
    )
    assert hint.status_code == 200
    assert hint.json()["suggestion"]
    assert audio.buffered() > 0
    assert not await database_contains(desk, markers)

    assert_no_file_contains(storage, markers)
    assert_no_file_contains(scratch, markers)

    if save:
        assert (await desk.client.post(f"{url}/stop")).status_code == 200
        assert audio.buffered() == 0
        saved = await desk.client.post(f"{url}/save")
        assert saved.status_code == 200
        assert marker in saved.text
        assert await database_contains(desk, (marker_bytes,))
        assert not await database_contains(desk, audio_markers)

    assert (await desk.client.delete(url)).status_code == 204
    assert (await desk.client.get(url)).status_code == 404
    assert audio.buffered() == 0
    assert not await database_contains(desk, markers)
    assert_no_file_contains(storage, markers)
    assert_no_file_contains(scratch, markers)
    output = capsys.readouterr()
    logs = (caplog.text + output.out + output.err).encode()
    assert all(needle not in logs for needle in markers)
    assert not outside_attempts


@pytest.mark.asyncio
async def test_an_audio_chunk_arriving_after_a_newer_chunk_is_ignored(
    decoder: type[audio.Decoder],
) -> None:
    registry = Registry()
    records = Records(
        context=CompanionContext(
            application_id=uuid.uuid4(), company="Example", role="Engineer", resume="", items=()
        ),
        backing=(),
        beside=(),
        requirements=(),
        ask=(),
        protected=(),
    )
    session_id = registry.start(records, "").id
    app = FastAPI()
    app.dependency_overrides[interview_companion.get_registry] = lambda: registry
    app.include_router(interview_companion.router)
    app.include_router(interview_companion_audio.router)
    url = f"{audio.BASE}/sessions/{session_id}"
    transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 12345))
    utterance_id = uuid.uuid4()
    client_audio = f"{url}/audio/{utterance_id}"
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
        try:
            first = await client.put(f"{client_audio}?seq=0", content=audio.SOUND)
            newer = await client.put(f"{client_audio}?seq=2", content=audio.SOUND)
            assert first.status_code == newer.status_code == 200
            assert newer.json()["seq"] == 2
            late = await client.put(f"{client_audio}?seq=1", content=audio.SOUND)
            assert late.status_code == 200
            assert late.json() == newer.json()

            typed = await client.put(f"{url}/questions/1", json={"text": "Tell me about testing."})
            assert typed.status_code == 200
            assert typed.json()["suggestion"]
        finally:
            await registry.released(session_id)

"""Upload routes enforce the request-body cap ahead of multipart parsing."""

from collections.abc import AsyncIterator

import httpx
import pytest
from fastapi import APIRouter, FastAPI
from starlette.formparsers import MultiPartParser

from apps.api.errors import register_error_handlers
from apps.api.routers import calendar, interview_coach
from packages.career.contracts import MAX_ICS_BYTES
from packages.interview.coach_media import MAX_MEDIA_BYTES


@pytest.mark.parametrize(
    ("router", "path", "cap", "limit_text"),
    [
        (calendar.router, "/calendar/upload", MAX_ICS_BYTES, "2 MB"),
        (
            interview_coach.router,
            "/interview-coach/analyze-media",
            MAX_MEDIA_BYTES,
            "80 MB",
        ),
    ],
)
@pytest.mark.parametrize("length", ["oversized", "understated", "absent"])
async def test_upload_limit_is_enforced_before_parsing_excess(
    monkeypatch: pytest.MonkeyPatch,
    router: APIRouter,
    path: str,
    cap: int,
    limit_text: str,
    length: str,
) -> None:
    app = FastAPI()
    register_error_handlers(app)
    app.include_router(router)

    parsed_bytes = 0
    original = MultiPartParser.on_part_data

    def record_bytes(self: MultiPartParser, data: bytes, start: int, end: int) -> None:
        nonlocal parsed_bytes
        parsed_bytes += end - start
        original(self, data, start, end)

    monkeypatch.setattr(MultiPartParser, "on_part_data", record_bytes)
    received = False

    async def content() -> AsyncIterator[bytes]:
        nonlocal received
        received = True
        yield (
            b'--test\r\nContent-Disposition: form-data; name="file"; filename="test"\r\n'
            b"Content-Type: application/octet-stream\r\n\r\n"
        )
        if length == "oversized":
            yield b"x\r\n--test--\r\n"
            return
        chunk = b"x" * (1024 * 1024)
        for _ in range(cap // len(chunk)):
            yield chunk
        pytest.fail("The route read beyond the chunk that exceeded the cap.")

    headers = {"Content-Type": "multipart/form-data; boundary=test"}
    if length != "absent":
        headers["Content-Length"] = str(cap + 1 if length == "oversized" else 128)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.post(path, headers=headers, content=content())

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_request"
    assert limit_text in response.json()["error"]["message"]
    assert parsed_bytes < cap
    if length == "oversized":
        assert not received
        assert parsed_bytes == 0

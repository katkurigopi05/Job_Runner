"""Careers fetch diagnostics identify the host without exposing the URL."""

import httpx
import pytest
from structlog.testing import capture_logs

from packages.crawler import fetch
from packages.crawler.find_boards import from_url

HOST = "careers.example.com"
URL = f"https://{HOST}/private-path?token=private-query"


@pytest.mark.parametrize("blocked", [False, True])
async def test_careers_diagnostics_omit_url(monkeypatch: pytest.MonkeyPatch, blocked: bool) -> None:
    monkeypatch.setattr(fetch, "MAX_BODY_BYTES", 4)

    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            if blocked:
                return httpx.Response(200, text="User-agent: *\nDisallow: /private-path\n")
            return httpx.Response(404)
        return httpx.Response(200, content=b"five!")

    exception = fetch.Blocked if blocked else fetch.TooLarge
    with capture_logs() as logs:
        async with fetch.PoliteFetcher(
            transport=httpx.MockTransport(respond), record_metrics=False
        ) as fetcher:
            with pytest.raises(exception) as failed:
                await fetcher.fetch(URL)
            await from_url(URL, fetcher, follow_guessed_paths=False)

    for diagnostic in (str(failed.value), str(logs)):
        assert HOST in diagnostic
        assert "private-path" not in diagnostic
        assert "private-query" not in diagnostic

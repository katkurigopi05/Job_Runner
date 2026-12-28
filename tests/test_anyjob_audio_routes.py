from importlib.machinery import ModuleSpec
from pathlib import Path
from types import SimpleNamespace
from typing import cast
from uuid import uuid4

import pytest
from starlette.requests import Request

from apps.api.errors import ApiError
from apps.api.routers import interview_anyjob as audio
from packages.interview.anyjob import speech
from packages.interview.anyjob.sessions import Session


@pytest.mark.asyncio
@pytest.mark.parametrize("missing", ["package", "model files"])
async def test_audio_routes_explain_missing_moonshine(
    missing: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    spec = None if missing == "package" else ModuleSpec("moonshine_voice", loader=None)
    monkeypatch.setattr(speech, "find_spec", lambda _name: spec)
    monkeypatch.setattr(speech, "moonshine_model_dir", lambda: tmp_path)
    session = cast(
        Session, SimpleNamespace(id=uuid4(), require_talking=lambda: None, keep_ready=lambda: None)
    )
    request = Request({"type": "http"})
    detail = rf"Moonshine {missing} (is|are) missing.*make interview-voices"
    with pytest.raises(ApiError, match=detail):
        await audio.hear(request, session, uuid4(), 0)
    with pytest.raises(ApiError, match=detail):
        await audio.heard_words(session, uuid4())

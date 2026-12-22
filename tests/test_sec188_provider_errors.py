"""Provider failures must not echo provider-controlled content."""

import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import NoReturn
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from structlog.testing import capture_logs

from apps.api import deps
from apps.api.errors import register_error_handlers
from apps.api.routers import chat, chat_stream, followups, interview_coding_review
from packages.interview.coding import design_prompts, problems, review
from packages.llm.audit import AuditUnavailable
from packages.llm.provider import LLMError, ModelMissing, PromptTooLong
from packages.llm.quota import QuotaExceeded

PRIVATE = "private-provider-echo"


@pytest.mark.parametrize(
    ("failure", "statuses"),
    [
        (LLMError(PRIVATE), [500, 500, 409, 409]),
        (ModelMissing(PRIVATE), [500, 500, 409, 409]),
        (PromptTooLong(PRIVATE), [400, 400, 400, 400]),
        (AuditUnavailable(), [500, 500, 409, 409]),
        (QuotaExceeded(PRIVATE, 2, 2), [429, 429, 429, 429]),
    ],
)
async def test_provider_errors_are_safe_across_routes(
    monkeypatch: pytest.MonkeyPatch, failure: Exception, statuses: list[int]
) -> None:
    fixtures = Path(__file__).parent / "fixtures"
    monkeypatch.setattr(problems, "PROBLEM_PATH", fixtures / "coding_problems.json")
    monkeypatch.setattr(design_prompts, "DESIGN_PROMPTS_PATH", fixtures / "design_prompts.json")
    app = FastAPI()
    register_error_handlers(app)
    app.include_router(chat.router)
    app.include_router(followups.router)
    app.include_router(interview_coding_review.router)
    app.dependency_overrides[deps.db_session] = lambda: None

    def fail(*args: object, **kwargs: object) -> NoReturn:
        raise failure

    prepared = Mock(
        spec=chat.Ready,
        selected="ollama",
        factual_answer=None,
        selection_evidence=None,
        graph_result=None,
    )
    monkeypatch.setattr(chat, "prepare", AsyncMock(return_value=prepared))
    monkeypatch.setattr(chat, "provider_for", fail)
    monkeypatch.setattr(followups, "draft_followup", AsyncMock(side_effect=fail))
    monkeypatch.setattr(review, "review_provider", fail)
    requests = [
        ("/chat", {"message": "Tell me about my applications"}),
        (f"/applications/{uuid4()}/followups", {}),
        (
            "/interview/coding/review",
            {
                "problem_id": "double-number",
                "language": "python",
                "code": "x",
                "provider": "kaggle",
                "acknowledged": True,
            },
        ),
        (
            "/interview/design/review",
            {"prompt_id": "design-cache", "scene": {}, "provider": "kaggle", "acknowledged": True},
        ),
    ]
    with capture_logs() as logs:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            responses = [await client.post(path, json=body) for path, body in requests]
    assert PRIVATE not in str(logs)
    assert [response.status_code for response in responses] == statuses
    failures = [entry for entry in logs if entry["event"] == "model_request_failed"]
    assert [entry["status"] for entry in failures] == statuses
    assert all(entry["error"] == type(failure).__name__ for entry in failures)
    for response in responses:
        assert response.json()["error"]["code"]
        assert PRIVATE not in response.json()["error"]["message"]


async def test_provider_error_is_safe_after_chat_stream_starts() -> None:
    async def pieces() -> AsyncIterator[str]:
        yield "second piece"
        raise LLMError(PRIVATE)

    ready = Mock(spec=chat.Ready, selected="ollama")
    with capture_logs() as logs:
        frames = [
            json.loads(frame)
            async for frame in chat_stream._written("first piece", pieces(), ready, None)
        ]
    assert [frame["type"] for frame in frames] == ["delta", "delta", "error"]
    assert PRIVATE not in frames[-1]["message"]
    assert PRIVATE not in str(logs)

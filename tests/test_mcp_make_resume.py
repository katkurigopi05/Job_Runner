"""`make_resume`: the résumé an application to a job would send, without applying.

Until 2026-12-30 no MCP tool made one, because what it made would belong to no
application. This one is kept under the key the apply pipeline looks for, so it
belongs to the application that comes later (`packages/tailor/for_posting.py`).
"""

from __future__ import annotations

import json
import uuid
from typing import Any

import pytest
from sqlalchemy import select

from apps.mcp import server as mcp_server
from apps.mcp.client import JobrunnerClient
from packages.core.config import get_settings
from packages.core.models import Application, Posting, Profile, Resume
from packages.llm import router as llm_router
from packages.llm.provider import AnswerCutOff, LLMError, StubProvider
from packages.tailor import for_posting

LINES = [
    "Payments Platform — Python, FastAPI",
    "• Built a payments API in Python serving 40 requests a second.",
    "Search Service — Python, Docker",
    "• Shipped a search service in Python with Docker and 12 tests.",
]
RESUME = {
    "contact": {"name": "Ada Fixture", "email": "ada@example.com", "links": []},
    "preamble": [],
    "sections": {"projects": LINES, "skills": ["Languages: Python, Docker, FastAPI"]},
    "raw_lines": ["Projects", *LINES, "Skills", "Languages: Python, Docker, FastAPI"],
}
TEXT = "We build with Python and Docker.\n\nRequirements\n- Experience with Kubernetes and Python\n"


class _Model(StubProvider):
    """Puts the second project first, and leaves every line alone."""

    def __init__(self, *, down: bool = False, runs_on: bool = False) -> None:
        super().__init__()
        self.down = down
        self.runs_on = runs_on

    async def complete(self, system: str, user: str, **kwargs: Any) -> str:
        self.calls.append((system, user))
        if self.down:
            raise LLMError("the session is not ready")
        if self.runs_on:
            raise AnswerCutOff("cut off at its token limit")
        return json.dumps([2, 1])


@pytest.fixture
def model(monkeypatch) -> _Model:
    model = _Model()
    monkeypatch.setattr(llm_router, "tailor_resume", lambda: model)
    monkeypatch.setattr(get_settings(), "tailor_mode", "targeted")
    monkeypatch.setattr(get_settings(), "tailor_project_order", True)
    return model


@pytest.fixture
async def owner(worker_session, complete_candidate) -> dict[str, str]:
    """The candidate with one base résumé that has two projects to put in order."""
    base = Resume(
        candidate_id=uuid.UUID(complete_candidate["candidate_id"]),
        version=7,
        storage_ref="r/base.pdf",
        parsed_json=RESUME,
        role="machine_learning_engineer",
    )
    worker_session.add(base)
    await worker_session.flush()
    profile = await worker_session.get(Profile, uuid.UUID(complete_candidate["profile_id"]))
    profile.base_resume_id = base.id
    await worker_session.commit()
    return complete_candidate


@pytest.fixture
def through_the_app(client, monkeypatch) -> None:
    class _InProcess(JobrunnerClient):
        async def request(self, method: str, path: str, **kwargs: Any) -> Any:
            kwargs.pop("timeout", None)
            answered = await client.request(method, path, **kwargs)
            if answered.is_error:
                from apps.mcp.client import ApiCallFailed

                error = answered.json()["error"]
                raise ApiCallFailed(error["code"], error["message"], answered.status_code)
            return answered.json()

    monkeypatch.setattr(mcp_server, "_client", _InProcess(base_url="http://test"))
    mcp_server.gate.reset()


async def _job(session: Any, *, text: str | None = TEXT) -> Posting:
    posting = Posting(
        url=f"https://jobs.example.test/{uuid.uuid4().hex}",
        title="Machine Learning Engineer",
        description_raw=text,
        content_hash=uuid.uuid4().hex,
    )
    session.add(posting)
    await session.commit()
    return posting


async def _make(profile_id: str, posting: Posting) -> Any:
    from mcp.client import Client

    async with Client(mcp_server.server) as client:
        return await client.call_tool(
            "make_resume", {"profile_id": profile_id, "posting_id": str(posting.id)}
        )


async def _made_for(session: Any, posting: Posting) -> list[Resume]:
    found = await session.scalars(
        select(Resume).where(Resume.tailored_for_posting_id == posting.id)
    )
    return list(found)


async def test_every_skill_the_job_asks_for_and_the_resume_lacks_is_named(
    through_the_app, worker_session, owner, model
) -> None:
    """Said "nothing missing" to four of the first ten jobs, and one asked for Airflow.

    It named only what the base résumé's choice counts, which leaves out a skill a
    job prefers. It has to say what the ATS check of this same document says.
    """
    posting = await _job(
        worker_session, text=f"{TEXT}\nPreferred\n- Experience with Airflow or Docker\n"
    )

    first = (await _make(owner["profile_id"], posting)).structured_content
    again = (await _make(owner["profile_id"], posting)).structured_content

    assert first["asked_for_and_not_on_it"] == ["Kubernetes", "Airflow"]
    assert again["reused"] and again["asked_for_and_not_on_it"] == ["Kubernetes", "Airflow"]


async def test_a_resume_is_kept_for_the_job_and_nothing_else_moves(
    through_the_app, worker_session, owner, model
) -> None:
    posting = await _job(worker_session)

    result = await _make(owner["profile_id"], posting)

    assert not result.is_error, result.content
    made = result.structured_content
    [stored] = await _made_for(worker_session, posting)
    assert made["resume_id"] == str(stored.id) and made["started_from_version"] == 7
    assert made["file"].endswith(".pdf") and "Machine-Learning-Engineer" in made["file"]
    assert made["asked_for_and_not_on_it"] == ["Kubernetes"]
    profile = await worker_session.get(Profile, uuid.UUID(owner["profile_id"]))
    await worker_session.refresh(profile)
    base = await worker_session.get(Resume, profile.base_resume_id)
    assert base.version == 7, "the owner's base is theirs to choose"
    assert not list(await worker_session.scalars(select(Application))), "nothing is applied for"


async def test_the_result_holds_no_contact_detail(
    through_the_app, worker_session, owner, model
) -> None:
    result = await _make(owner["profile_id"], await _job(worker_session))

    assert "ada@example.com" not in result.content[0].text


async def test_the_same_job_twice_is_one_resume_and_one_reading(
    through_the_app, worker_session, owner, model
) -> None:
    """It is under the key an application looks for, so that finds it as well."""
    posting = await _job(worker_session)

    first = (await _make(owner["profile_id"], posting)).structured_content
    asked = len(model.calls)
    second = (await _make(owner["profile_id"], posting)).structured_content

    assert (first["reused"], second["reused"]) == (False, True)
    assert first["resume_id"] == second["resume_id"]
    assert asked == len(model.calls) == 1
    [stored] = await _made_for(worker_session, posting)
    assert stored.tailored_key


async def test_a_job_with_no_stored_text_is_refused_before_a_model_is_asked(
    through_the_app, worker_session, owner, model
) -> None:
    posting = await _job(worker_session, text=None)

    result = await _make(owner["profile_id"], posting)

    assert result.is_error and "no description" in result.content[0].text
    assert model.calls == [] and await _made_for(worker_session, posting) == []


async def test_a_model_that_does_not_answer_leaves_nothing_behind(
    through_the_app, worker_session, owner, model
) -> None:
    model.down = True
    posting = await _job(worker_session)

    result = await _make(owner["profile_id"], posting)

    assert result.is_error and "did not answer" in result.content[0].text
    assert await _made_for(worker_session, posting) == []


async def test_a_model_that_never_gives_an_order_still_leaves_a_resume(
    through_the_app, worker_session, owner, model
) -> None:
    """One job was refused five times because Qwen4 wrote its reasoning first."""
    model.runs_on = True
    posting = await _job(worker_session)

    made = (await _make(owner["profile_id"], posting)).structured_content

    assert made["projects_first_to_last"] == []
    assert made["project_order_note"] == "the model did not list every project once"
    assert len(model.calls) == 2 and len(await _made_for(worker_session, posting)) == 1


async def test_a_pdf_that_lost_something_is_not_kept(
    through_the_app, worker_session, owner, model, monkeypatch
) -> None:
    from packages.tailor.dispatch import PdfVerdict

    monkeypatch.setattr(
        for_posting, "hold_to_pdf", lambda *_: PdfVerdict(ok=False, reason="a figure is missing")
    )
    posting = await _job(worker_session)

    result = await _make(owner["profile_id"], posting)

    assert result.is_error and "a figure is missing" in result.content[0].text
    assert await _made_for(worker_session, posting) == []


async def test_writing_waits_longer_than_a_read_does(monkeypatch) -> None:
    """A model on Kaggle takes most of a minute a line; 30 s would drop the résumé."""
    waited: dict[str, Any] = {}

    class _Slow(JobrunnerClient):
        async def request(self, method: str, path: str, **kwargs: Any) -> Any:
            waited.update(kwargs)
            return {}

    monkeypatch.setattr(mcp_server, "_client", _Slow(base_url="http://test"))

    await mcp_server._call("GET", "/x")
    assert "timeout" not in waited
    await mcp_server.make_resume("p-1", "job-1")
    assert waited["timeout"] >= 600

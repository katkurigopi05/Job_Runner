"""What the MCP tools hand to a model: short lists, and nothing the owner typed.

The model reading a tool's result is not on this machine. An application's
review record holds the values typed into the form, the owner's own answers and
the verification code; a profile holds the work-authorization and salary
answers. None of them may be in any tool's result (§2.2, §2.8).
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from apps.mcp import server as mcp_server
from apps.mcp.client import JobrunnerClient

SECRET = "TYPED-BY-THE-OWNER"

APPLICATION = {
    "id": "a-1",
    "candidate_id": "c-1",
    "profile_id": "p-1",
    "url": "https://boards.greenhouse.io/acme/jobs/1",
    "ats": "greenhouse",
    "status": "needs_review",
    "failure_reason": None,
    "tailored_resume_id": "r-2",
    "outcome": None,
    "outcome_at": None,
    "created_at": "2026-12-30T10:00:00Z",
    "updated_at": "2026-12-30T11:00:00Z",
    "review_fingerprint": "f" * 64,
    "match": {"title": "Data Engineer", "score": 0.07},
    "job": {"title": "Data Engineer", "company": "Acme"},
    "review": {
        "reason": "one question is open",
        "fill_rate": 0.9,
        "filled": [{"key": "auth", "label": "Work status", "kind": "text", "value": SECRET}],
        "skipped": [{"key": "site", "label": "Website", "reason": "optional"}],
        "unanswered": [
            {
                "key": "why",
                "question": "Why Acme?",
                "kind": "select",
                "options": [{"label": "The work", "value": "1"}],
                "required": True,
                "selector": "#why",
            }
        ],
        "owner_answers": {"salary": SECRET},
        "otp": SECRET,
        "approved_packet": {"answers": {"salary": SECRET}},
        "packet": {"answers": {"salary": SECRET}},
        "resume_diff": {"unified": "a long diff " * 200},
        "screening": {"knock_outs": [{"label": "Visa", "reason": SECRET}], "cautions": []},
        "readiness": {
            "score": 0.8,
            "ready": False,
            "summary": "strong",
            "blockers": [{"code": "unanswered", "detail": "Why Acme?"}],
            "components": ["a long part"] * 30,
        },
        "a_key_written_next_year": SECRET,
    },
}

PROFILE = {
    "id": "p-1",
    "candidate_id": "c-1",
    "label": "data",
    "base_resume_id": "r-1",
    "phone": SECRET,
    "location": SECRET,
    "work_auth": SECRET,
    "needs_sponsorship": True,
    "salary_expectation": SECRET,
    "citizenship_status": SECRET,
    "min_match_score": 0.05,
    "auto_submit": False,
    "target_seniority": None,
    "max_required_experience_years": None,
    "created_at": "2026-12-01T00:00:00Z",
}

RESUME_CONTACT = {"name": SECRET, "email": SECRET, "phone": SECRET, "links": [SECRET]}


class _Api(JobrunnerClient):
    """Answers each path with what it was given, and keeps what was sent."""

    def __init__(self, answers: dict[tuple[str, str], Any]) -> None:
        super().__init__(base_url="http://test")
        self.answers = answers
        self.sent: list[tuple[str, str, dict[str, Any]]] = []

    async def request(self, method: str, path: str, **kwargs: Any) -> Any:
        self.sent.append((method, path, kwargs))
        return json.loads(json.dumps(self.answers[(method, path)]))


@pytest.fixture
def api(monkeypatch):
    def install(answers: dict[tuple[str, str], Any]) -> _Api:
        fake = _Api(answers)
        monkeypatch.setattr(mcp_server, "_client", fake)
        return fake

    return install


async def result_of(name: str, *, typed: dict[str, Any] | None = None, **arguments: Any) -> Any:
    from mcp import types
    from mcp.client import Client

    async def owner(context: Any, params: Any) -> Any:
        return types.ElicitResult(action="accept", content=typed)

    async with Client(mcp_server.server, elicitation_callback=owner) as client:
        result = await client.call_tool(name, arguments)
    assert not result.is_error, result.content
    assert json.loads(result.content[0].text) == result.structured_content
    return result.structured_content


# --------------------------------------------------------------------------
# Nothing the owner typed
# --------------------------------------------------------------------------

_ONE = ("GET", "/applications/a-1")
_RETURNS_AN_APPLICATION: dict[str, tuple[dict[tuple[str, str], Any], dict[str, Any]]] = {
    "application_status": ({_ONE: APPLICATION}, {"application_id": "a-1"}),
    "list_applications": ({("GET", "/applications"): [APPLICATION]}, {"detail": "full"}),
    "apply_to_url": (
        {("POST", "/applications"): APPLICATION},
        {"candidate_id": "c-1", "profile_id": "p-1", "url": "https://x.test"},
    ),
    "approve_application": (
        {_ONE: APPLICATION, ("POST", "/applications/a-1/review"): APPLICATION},
        {"application_id": "a-1", "typed": {"q1": "The work", "owner_approval": True}},
    ),
    "reject_application": (
        {("POST", "/applications/a-1/review"): APPLICATION},
        {"application_id": "a-1"},
    ),
    "submit_otp": (
        {_ONE: APPLICATION, ("POST", "/applications/a-1/otp"): APPLICATION},
        {"application_id": "a-1", "typed": {"code": "123456"}},
    ),
    "review_queue": ({("GET", "/applications"): [APPLICATION]}, {}),
    "select_tailoring": (
        {("POST", "/applications/a-1/tailoring/select"): APPLICATION},
        {"application_id": "a-1", "resume_id": "r-2"},
    ),
}


@pytest.mark.parametrize("tool", sorted(_RETURNS_AN_APPLICATION))
async def test_no_tool_returns_what_was_typed_into_a_form(api, tool: str) -> None:
    answers, arguments = _RETURNS_AN_APPLICATION[tool]
    api(answers)

    result = await result_of(tool, **arguments)

    assert "a-1" in json.dumps(result), "the application itself has to come back"
    assert SECRET not in json.dumps(result)
    assert "123456" not in json.dumps(result)


async def test_an_applications_open_questions_keep_the_employers_wording(api) -> None:
    api({_ONE: APPLICATION})

    status = await result_of("application_status", application_id="a-1")

    [question] = status["review"]["unanswered"]
    assert question == {
        "key": "why",
        "question": "Why Acme?",
        "kind": "select",
        "options": ["The work"],
    }
    assert status["review"]["fields_filled"] == 1
    assert status["review"]["readiness"]["blockers"][0]["detail"] == "Why Acme?"
    assert "answers" in status["review"]["left_out"]


async def test_a_profile_comes_without_the_answers_stored_in_it(api) -> None:
    api({("GET", "/profiles"): [PROFILE]})

    [profile] = (await result_of("list_profiles"))["profiles"]

    assert SECRET not in json.dumps(profile)
    assert not {"work_auth", "needs_sponsorship", "salary_expectation", "phone"} & set(profile)
    assert profile["id"] == "p-1" and profile["base_resume_id"] == "r-1"


async def test_a_candidate_comes_without_an_address(api) -> None:
    api(
        {
            ("GET", "/candidates"): [
                {"id": "c-1", "name": "Ada", "email": SECRET, "managed_alias": SECRET}
            ]
        }
    )

    assert (await result_of("list_candidates"))["candidates"] == [{"id": "c-1", "name": "Ada"}]


async def test_a_resume_says_which_contact_details_it_has_and_not_what_they_are(api) -> None:
    parsed = {
        "id": "r-1",
        "version": 3,
        "contact": RESUME_CONTACT,
        "sections": {"skills": 1},
        "line_count": 3,
        "parsed": {
            "contact": RESUME_CONTACT,
            "preamble": [SECRET],
            "sections": {"skills": ["Python"]},
            "raw_lines": [SECRET, "Python"],
        },
    }
    api({("GET", "/resumes/r-1/parsed"): parsed})

    short = await result_of("inspect_resume", resume_id="r-1")
    full = await result_of("inspect_resume", resume_id="r-1", detail="full")

    assert SECRET not in json.dumps([short, full])
    assert short["contact_found"] == ["name", "email", "phone", "links"]
    assert short["sections"] == {"skills": 1} and "lines" not in short
    assert full["lines"] == {"skills": ["Python"]}


_ATTACHED = {
    "application_id": "a-1",
    "resume_id": "r-2",
    "version": 4,
    "is_tailored": False,
    "editable": True,
    "contact": RESUME_CONTACT,
    "sections": {"skills": ["Python"]},
}


async def test_the_attached_resume_keeps_its_contact_details_to_itself(api) -> None:
    api({("GET", "/applications/a-1/resume"): _ATTACHED})

    attached = await result_of("inspect_application_resume", application_id="a-1")

    assert SECRET not in json.dumps(attached)
    assert attached["contact_found"] == ["name", "email", "phone", "links"]
    assert attached["sections"] == {"skills": ["Python"]}


async def test_an_edit_keeps_every_contact_detail_it_was_not_given(api) -> None:
    """The model cannot see them, so leaving one out must not clear it: the
    employer would get a résumé with no name on it."""
    fake = api(
        {
            ("GET", "/applications/a-1/resume"): _ATTACHED,
            ("POST", "/applications/a-1/resume/edit"): APPLICATION,
        }
    )

    result = await result_of(
        "edit_application_resume",
        application_id="a-1",
        sections={"skills": ["Python"]},
        contact_phone="+1 555 0100",
        contact_links=[],
    )

    method, path, sent = fake.sent[-1]
    assert (method, path) == ("POST", "/applications/a-1/resume/edit")
    # Links were given as empty, which is the owner taking them off.
    assert sent["json"]["contact"] == {"phone": "+1 555 0100", "links": []}
    assert sent["json"]["keep_contact"] is True, "the API keeps the rest, in the same transaction"
    assert sent["json"]["guard"] is True
    assert SECRET not in json.dumps(result)


# --------------------------------------------------------------------------
# Short lists
# --------------------------------------------------------------------------


def _match(number: int) -> dict[str, Any]:
    return {
        "id": f"m-{number}",
        "posting_id": f"post-{number}",
        "title": f"Engineer {number}",
        "employer": "Acme",
        "company": None,
        "location": "San Francisco, CA",
        "url": f"https://example.test/{number}",
        "score": 0.07,
        "personalized_score": None,
        "decision": None,
        "closed": False,
        "first_seen_at": "2026-12-01T00:00:00Z",
        "last_seen_at": "2026-12-29T00:00:00Z",
        "matched_terms": ["python"] * 20,
        "missing_terms": ["go"] * 20,
        "excluded_by": [],
        "eligibility": {
            "sponsorship": "unstated",
            "citizenship": "unstated",
            "certain": False,
            "summary": "Unknown — verify with employer",
            "evidence": [],
        },
        "compensation": {
            "minimum": 105400.0,
            "maximum": 293200.0,
            "currency": "USD",
            "period": "year",
            "quote": "a long sentence about pay " * 10,
        },
        "rubric": {"dimensions": ["never sent"]},
    }


def _posting(number: int) -> dict[str, Any]:
    return {
        "id": f"post-{number}",
        "url": f"https://example.test/{number}",
        "title": f"Engineer {number}",
        "company": "Acme",
        "location": "Remote - US",
        "country_code": "US",
        "state_code": None,
        "is_remote": True,
        "locations_json": [{"raw": "Remote - US"}],
        "ats_type": "lever",
        "external_id": "x",
        "published_at": "2026-12-20T00:00:00Z",
        "first_seen_at": "2026-12-21T00:00:00Z",
        "closed_at": None,
    }


def _job(number: int) -> dict[str, Any]:
    return {
        "posting_id": f"post-{number}",
        "title": f"Engineer {number}",
        "company": "Acme",
        "location": "Remote - US",
        "url": f"https://example.test/{number}",
        "evidence": (
            f"Engineer {number} at Acme: Repository declaration (app) → Docker ← direct job "
            'requirement: "Docker in production"; Repository declaration (app) → Python ← '
            'direct job requirement: "Python"'
        ),
    }


def _application(number: int) -> dict[str, Any]:
    return {**APPLICATION, "id": f"a-{number}"}


#: tool -> (path, what the API answers for these rows, the list's key, a row's id)
_LISTS: dict[str, tuple[str, Any, str, str]] = {
    "my_matches": ("/matches", lambda n: [_match(i) for i in range(n)], "matches", "posting_id"),
    "search_postings": (
        "/postings",
        lambda n: {"results": [_posting(i) for i in range(n)], "total_indexed": 900, "note": None},
        "results",
        "id",
    ),
    "project_matches": (
        "/projects/job-matches",
        lambda n: {
            "scope": "every_open_job",
            "searched": 2321,
            "summary": "long words " * 50,
            "note": "Based on all 2321 open jobs.",
            "jobs": [_job(i) for i in range(n)],
        },
        "jobs",
        "posting_id",
    ),
    "list_applications": (
        "/applications",
        lambda n: [_application(i) for i in range(n)],
        "applications",
        "id",
    ),
}


def _rows(tool: str, count: int) -> dict[tuple[str, str], Any]:
    path, build, _, _ = _LISTS[tool]
    return {("GET", path): build(count)}


@pytest.mark.parametrize("tool", sorted(_LISTS))
async def test_a_list_is_short_and_says_so(api, tool: str) -> None:
    api(_rows(tool, 5))
    _, _, key, row_id = _LISTS[tool]

    short = await result_of(tool)
    full = await result_of(tool, detail="full")

    assert [row[row_id] for row in short[key]] == [row[row_id] for row in full[key]]
    assert len(json.dumps(short)) < 0.6 * len(json.dumps(full))
    assert short["detail"] == "short" and "ids=" in short["more"]
    # Four tools list jobs. Told only to "call again", a model asked another one.
    assert tool in short["more"]
    assert full["detail"] == "full"
    for row in short[key]:
        assert "Acme" in json.dumps(row), "a job has to name its employer"
        assert "Engineer" in json.dumps(row)
        # With no link in the row, a model wrote one of its own (2026-12-30).
        assert row["url"].startswith("https://")


@pytest.mark.parametrize("tool", sorted(_LISTS))
async def test_full_rows_can_be_asked_for_by_id(api, tool: str) -> None:
    fake = api(_rows(tool, 5))
    _, _, key, row_id = _LISTS[tool]
    listed = [row[row_id] for row in (await result_of(tool))[key]]

    some = await result_of(tool, ids=[listed[3], listed[1], "gone-1"])

    assert [row[row_id] for row in some[key]] == [listed[1], listed[3]], "the list's own order"
    assert some["detail"] == "full" and some[key][0].get("url")
    assert some["not_in_this_list"] == ["gone-1"]
    assert tool in some["hint"] and "listed" in some["hint"], "an id belongs to one list"
    assert fake.sent[0] == fake.sent[1], "the same question, so the same jobs"


async def test_too_many_ids_are_refused_before_anything_is_asked(api) -> None:
    from mcp.client import Client

    fake = api(_rows("my_matches", 5))
    async with Client(mcp_server.server) as client:
        result = await client.call_tool("my_matches", {"ids": [f"m-{i}" for i in range(11)]})

    assert result.is_error and "10" in result.content[0].text
    assert fake.sent == []


async def test_a_short_match_still_states_what_decides_it(api) -> None:
    api(_rows("my_matches", 1))

    [match] = (await result_of("my_matches"))["matches"]

    # An unknown is never a pass, so it is said and not left out.
    assert match["sponsorship"] == "unstated" and match["citizenship"] == "unstated"
    assert match["pay"] == "105400-293200 USD a year"
    assert match["last_seen_at"] == "2026-12-29"
    assert match["company"] == "Acme"
    assert "score" not in match and match["url"] == "https://example.test/0"


async def test_a_match_with_no_pay_says_nothing_about_pay(api) -> None:
    api({("GET", "/matches"): [{**_match(1), "compensation": None, "closed": True}]})

    [match] = (await result_of("my_matches"))["matches"]

    assert "pay" not in match
    assert match["closed"] is True


async def test_a_page_that_was_filled_is_not_the_whole_answer(api) -> None:
    """A model must not count a full page as every match there is."""
    api(_rows("my_matches", 5))

    assert (await result_of("my_matches", limit=5))["may_have_more"] is True
    assert (await result_of("my_matches", limit=6))["may_have_more"] is False


async def test_a_cut_list_of_applications_says_how_many_there_are(api) -> None:
    api(_rows("list_applications", 5))

    listed = await result_of("list_applications", limit=2)

    assert listed["count"] == 5 and listed["returned"] == 2
    assert len(listed["applications"]) == 2


async def test_a_list_of_applications_counts_them_by_status(api) -> None:
    """Counted here: a model given seven rows counted the failed ones wrong."""
    rows = [{**_application(i), "status": "failed" if i < 4 else "submitted"} for i in range(5)]
    api({("GET", "/applications"): rows})

    listed = await result_of("list_applications", limit=2)

    assert listed["by_status"] == {"failed": 4, "submitted": 1}, "of all of them, not the two shown"


async def test_an_id_past_the_limit_is_still_found_among_the_applications(api) -> None:
    api(_rows("list_applications", 5))

    listed = await result_of("list_applications", limit=2, ids=["a-4"])

    assert [row["id"] for row in listed["applications"]] == ["a-4"]


async def test_an_application_with_no_stored_job_is_known_by_its_link(api) -> None:
    api({("GET", "/applications"): [{**APPLICATION, "job": None, "match": None}]})

    [row] = (await result_of("list_applications"))["applications"]

    assert row["url"] == APPLICATION["url"]
    assert row["open_questions"] == 1


async def test_a_job_from_the_projects_names_the_shared_skills(api) -> None:
    api(_rows("project_matches", 1))

    result = await result_of("project_matches")
    assert (await result_of("project_matches", detail="full"))["summary"]

    assert result["jobs"][0]["skills"] == ["Docker", "Python"]
    assert result["note"] and result["searched"] == 2321
    assert "summary" not in result


# --------------------------------------------------------------------------
# Who a job is from, against the real API
# --------------------------------------------------------------------------


async def _stored_job(session: Any, url: str, *, company: str | None, title: str) -> Any:
    from packages.core.models import Company, Posting

    kept_under = None
    if company:
        kept_under = Company(name=company)
        session.add(kept_under)
        await session.flush()
    posting = Posting(
        title=title,
        url=url,
        location="San Francisco, CA",
        ats_type="lever",
        company_id=kept_under.id if kept_under else None,
    )
    session.add(posting)
    await session.flush()
    return posting


@pytest.fixture
def through_the_app(client, monkeypatch):
    from httpx import ASGITransport

    from apps.api.main import app

    bound = JobrunnerClient(
        base_url="http://localhost", transport=ASGITransport(app=app, client=("127.0.0.1", 1))
    )
    monkeypatch.setattr(mcp_server, "_client", bound)
    return client


async def test_every_list_names_the_employer_from_the_registry(
    through_the_app, worker_session, complete_candidate
) -> None:
    import uuid

    from packages.core.models import Match

    url = "https://jobs.lever.co/acme/1"
    posting = await _stored_job(worker_session, url, company="Acme Robotics", title="Data Engineer")
    worker_session.add(
        Match(
            profile_id=uuid.UUID(complete_candidate["profile_id"]),
            posting_id=posting.id,
            score=0.9,
            reasons_json={},
        )
    )
    await worker_session.commit()
    await result_of("apply_to_url", **complete_candidate, url=url)

    [match] = (await result_of("my_matches", include_applied=True))["matches"]
    [found] = (await result_of("search_postings", query="data"))["results"]
    [application] = (await result_of("list_applications"))["applications"]

    assert match["company"] == found["company"] == application["company"] == "Acme Robotics"
    assert match["posting_id"] == found["id"] == str(posting.id)
    assert application["title"] == "Data Engineer" and application["url"] == url
    # The card on the matches page shows only a company the owner typed.
    [card] = (await through_the_app.get("/matches", params={"include_applied": True})).json()
    assert card["company"] is None and card["employer"] == "Acme Robotics"


async def test_an_application_for_a_job_never_scored_is_still_named(
    through_the_app, worker_session, complete_candidate
) -> None:
    url = "https://jobs.lever.co/acme/2"
    await _stored_job(worker_session, url, company="Acme Robotics", title="Data Engineer")
    await worker_session.commit()
    await result_of("apply_to_url", **complete_candidate, url=url)

    [application] = (await result_of("list_applications"))["applications"]
    [raw] = (await through_the_app.get("/applications")).json()

    assert (application["title"], application["company"]) == ("Data Engineer", "Acme Robotics")
    assert raw["match"] is None, "a job with no score is not given one"


async def test_a_job_with_no_company_on_record_has_none_made_up(
    through_the_app, worker_session
) -> None:
    await _stored_job(worker_session, "https://x.test/3", company=None, title="Data Engineer")
    await worker_session.commit()

    [found] = (await result_of("search_postings", query="data"))["results"]

    assert "company" not in found

"""A contact detail inside ordinary text does not leave in a tool's result.

`tests/test_mcp_shapes.py` is about fields that are private. A review of that
change found the rest: a rejection's note, a cover letter's sign-off, a résumé
line, the line a refused edit quotes back.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import update

from apps.mcp import shapes
from apps.mcp.client import ApiCallFailed
from apps.mcp.contacts import Held, UnknownMark
from packages.core.models import Application, Match, PostingSourceRef
from tests.test_mcp_shapes import (  # noqa: F401
    _ATTACHED,
    APPLICATION,
    _stored_job,
    api,
    result_of,
    through_the_app,
)

EMAIL = "pat@example.test"
PHONE = "+1 (415) 555-0100"


# --------------------------------------------------------------------------
# The marks
# --------------------------------------------------------------------------


def test_a_detail_becomes_a_mark_and_the_same_one_keeps_its_mark() -> None:
    held = Held()

    hidden = held.hide({"a": f"Write to {EMAIL} or {PHONE}.", "b": [f"{EMAIL}, 415-555-0199"]})

    assert hidden == {
        "a": "Write to [email 1] or [phone 1].",
        "b": ["[email 1], [phone 2]"],
    }
    assert held.show(hidden["a"]) == f"Write to {EMAIL} or {PHONE}."


@pytest.mark.parametrize(
    "text",
    [
        "https://boards.greenhouse.io/acme/jobs/4155550100",
        "application 12345678-1234-1234-1234-123456789012 is failed",
        "2026-12-30T18:11:00.123456+00:00",
        "$120,000 - $150,000 a year",
        "2019 - 2021, 40% faster over 1,200 runs",
        "Ada @ Acme",
    ],
)
def test_digits_that_are_not_a_phone_number_are_left_alone(text: str) -> None:
    assert Held().hide(text) == text


def test_an_id_made_of_digits_is_left_alone() -> None:
    row = {"external_id": "4155550100", "posting_ids": ["4155550100"], "text": "4155550100"}

    assert Held().hide(row) == {**row, "text": "[phone 1]"}


def test_a_link_that_carries_an_address_is_held_whole() -> None:
    assert Held().hide("see https://x.test/?to=pat%40example.test now") == "see [email 1] now"
    assert Held().hide("at https://x.test/?phone=415-555-0100") == "at [phone 1]"


def test_a_mark_that_stands_for_nothing_is_refused() -> None:
    with pytest.raises(UnknownMark):
        Held().show("Call [phone 1]")


# --------------------------------------------------------------------------
# Every place the review found one
# --------------------------------------------------------------------------


def _application(**review) -> dict:
    return {**APPLICATION, "review": {**APPLICATION["review"], **review}}


async def test_a_cover_letters_sign_off_and_a_reason_hold_no_address(api) -> None:  # noqa: F811
    application = _application(
        cover_letter=f"I build pipelines.\n\nSincerely, {EMAIL}", reason=f"call {PHONE}"
    )
    api({("GET", "/applications/a-1"): application})

    review = (await result_of("application_status", application_id="a-1"))["review"]

    assert review["cover_letter"] == "I build pipelines.\n\nSincerely, [email 1]"
    assert PHONE not in json.dumps(review)


async def test_the_history_says_a_note_was_kept_and_not_what_it_says(api) -> None:  # noqa: F811
    events = [
        {
            "id": "e-1",
            "type": "transition",
            "at": "2026-12-30T10:00:00Z",
            "payload": {"from": "needs_review", "to": "failed", "note": "the code was 482913"},
        },
        {
            "id": "e-2",
            "type": "transition",
            "at": "2026-12-30T11:00:00Z",
            "payload": {"to": "submitted", "confirmation": "Thanks, Pat. Salary 125000."},
        },
    ]
    api({("GET", "/applications/a-1/events"): events})

    [rejected, sent] = (await result_of("application_history", application_id="a-1"))["events"]

    assert rejected["payload"] == {"from": "needs_review", "to": "failed"}
    assert rejected["also_recorded"] == ["note"]
    assert sent["payload"] == {"to": "submitted"} and sent["also_recorded"] == ["confirmation"]


async def test_readiness_does_not_say_what_the_profile_answered(api) -> None:  # noqa: F811
    told = "posting states it cannot sponsor and the profile needs sponsorship"
    blockers = [
        {"code": "hard_filter", "detail": f"excluded by a hard filter: {told}"},
        {"code": "knock_out", "detail": "likely disqualifying: Are you authorized to work?"},
        {"code": "incomplete_profile", "detail": "phone is not set"},
    ]
    readiness = {"score": 0.4, "ready": False, "blockers": blockers, "summary": told}
    api({("GET", "/applications/a-1"): _application(readiness=readiness)})

    review = (await result_of("application_status", application_id="a-1"))["review"]

    said = json.dumps(review["readiness"])
    assert "sponsor" not in said and "authorized to work" not in said
    assert [blocker["code"] for blocker in review["readiness"]["blockers"]] == [
        "hard_filter",
        "knock_out",
        "incomplete_profile",
    ]
    assert "phone is not set" in said


def test_a_matchs_filters_do_not_say_what_the_profile_answered() -> None:
    match = {
        "posting_id": "x",
        "excluded_by": [
            "posting states it cannot sponsor and the profile needs sponsorship",
            "posting is restricted to US citizens",
            "posting is closed",
        ],
    }

    for row in (shapes.match_short(match), shapes.match_full(match)):
        assert row["excluded_by"] == [
            "the posting's rules on work authorization",
            "posting is closed",
        ]


async def test_a_compared_line_and_a_task_hold_no_address(api) -> None:  # noqa: F811
    side = {
        "requested": "local",
        "resume_id": "r-2",
        "changes": [{"original": f"Built tools; {EMAIL}", "rewritten": "Built tools"}],
    }
    task = {"id": "t-1", "title": f"Call {PHONE}", "notes": EMAIL, "location": "Room 4"}
    api(
        {
            ("POST", "/applications/a-1/tailoring/compare"): _application(
                tailoring_comparison=[side]
            ),
            ("GET", "/applications/a-1/tracking"): {"contacts": [], "tasks": [task]},
        }
    )

    compared = await result_of("compare_tailoring", application_id="a-1")
    tracked = await result_of("application_tracking", application_id="a-1")

    assert compared["candidates"][0]["changes"][0]["original"] == "Built tools; [email 1]"
    assert tracked["tasks"] == [
        {"id": "t-1", "title": "Call [phone 1]", "notes": "[email 1]", "location": "Room 4"}
    ]


async def test_a_refused_edit_does_not_quote_an_address(api, monkeypatch) -> None:  # noqa: F811
    from mcp.client import Client

    from apps.mcp import server

    fake = api({})

    async def refuse(method, path, **kwargs):
        raise ApiCallFailed("invalid_request", f"unsupported: 'Saved $987,654; {EMAIL}'", 400)

    monkeypatch.setattr(fake, "request", refuse)
    async with Client(server.server) as client:
        refused = await client.call_tool(
            "edit_application_resume", {"application_id": "a-1", "sections": {"skills": ["x"]}}
        )

    text = refused.content[0].text
    assert refused.is_error and "$987,654" in text
    assert EMAIL not in text and "[email 1]" in text


# --------------------------------------------------------------------------
# A résumé read with marks and written back
# --------------------------------------------------------------------------

_LINES = {"experience": [f"Ran the {PHONE} help line", "Built tools"], "skills": ["Python"]}


async def test_an_edit_puts_back_what_a_mark_stands_for(api) -> None:  # noqa: F811
    fake = api(
        {
            ("GET", "/applications/a-1/resume"): {**_ATTACHED, "sections": _LINES},
            ("POST", "/applications/a-1/resume/edit"): APPLICATION,
        }
    )
    shown = (await result_of("inspect_application_resume", application_id="a-1"))["sections"]
    assert shown["experience"][0] == "Ran the [phone 1] help line"

    await result_of(
        "edit_application_resume",
        application_id="a-1",
        sections={**shown, "experience": [shown["experience"][0]]},
        resume_id="r-2",
    )

    sent = fake.sent[-1][2]["json"]
    assert sent["sections"] == {"experience": [_LINES["experience"][0]], "skills": ["Python"]}
    assert sent["built_on"] == "r-2"


@pytest.mark.parametrize(
    "asked",
    [
        # Which version the mark is from is not said.
        {"sections": {"skills": ["Call [phone 1]"]}},
        # From one no longer attached, where [phone 1] can be another number.
        {"sections": {"skills": ["Call [phone 1]"]}, "resume_id": "r-1"},
        # For nothing on this résumé.
        {"sections": {"skills": ["Call [phone 9]"]}, "resume_id": "r-2"},
        # As the name an employer would read.
        {"sections": {"skills": ["Python"]}, "contact_name": "[email 1]"},
        {"sections": {"skills": ["Python"]}, "contact_links": ["[email 1]"]},
    ],
)
async def test_a_mark_that_cannot_be_put_back_never_reaches_the_resume(
    api,  # noqa: F811
    asked,
) -> None:
    from mcp.client import Client

    from apps.mcp import server

    fake = api({("GET", "/applications/a-1/resume"): {**_ATTACHED, "sections": _LINES}})
    async with Client(server.server) as client:
        refused = await client.call_tool(
            "edit_application_resume", {"application_id": "a-1"} | asked
        )

    assert refused.is_error and "Nothing was changed" in refused.content[0].text
    assert "POST" not in [method for method, _, _ in fake.sent]


# --------------------------------------------------------------------------
# A search that was cut, and an answer to a form
# --------------------------------------------------------------------------


async def test_a_search_cut_at_the_routes_own_limit_says_there_may_be_more(api) -> None:  # noqa: F811
    rows = [{"id": f"p-{number}", "title": "Data Engineer"} for number in range(100)]
    fake = api({("GET", "/postings"): {"results": rows, "total_indexed": 101}})

    found = await result_of("search_postings", limit=101)

    assert found["may_have_more"] is True
    assert fake.sent[0][2]["params"]["limit"] == 100


async def test_answering_a_form_is_not_counted_as_another_call(api, monkeypatch) -> None:  # noqa: F811
    """The owner was asked. Refusing the answer would lose what they typed."""
    from apps.mcp import server
    from apps.mcp.rules import RULES, Effect, Rule

    once = {**RULES, "submit_otp": Rule(Effect.OWNER, 1)}
    monkeypatch.setattr("apps.mcp.rules.RULES", once)
    server.gate.reset()
    api(
        {
            ("GET", "/applications/a-1"): APPLICATION,
            ("POST", "/applications/a-1/otp"): APPLICATION,
        }
    )

    sent = await result_of("submit_otp", application_id="a-1", typed={"code": "123456"})

    assert sent["status"] == "needs_review"


# --------------------------------------------------------------------------
# Who a job is from
# --------------------------------------------------------------------------


async def test_a_dice_job_is_named_by_its_listing(through_the_app, worker_session) -> None:  # noqa: F811
    posting = await _stored_job(
        worker_session, "https://www.dice.com/job-detail/1", company=None, title="Data Engineer"
    )
    worker_session.add(
        PostingSourceRef(
            source="dice",
            external_id="1",
            posting_id=posting.id,
            detail_url=posting.url,
            detail_key="k",
            company_name="Acme Staffing",
        )
    )
    await worker_session.commit()

    [found] = (await result_of("search_postings", query="data"))["results"]

    assert found["company"] == "Acme Staffing"


async def test_one_link_on_two_boards_names_the_board_that_was_scored(
    through_the_app,  # noqa: F811
    worker_session,
    complete_candidate,
) -> None:
    url = "https://jobs.lever.co/acme/1"
    stored = [
        await _stored_job(worker_session, url, company=name, title=f"Engineer at {name}")
        for name in ("Alpha", "Beta")
    ]
    low, high = sorted(stored, key=lambda posting: posting.id)
    for posting, score in ((low, 0.2), (high, 0.9)):
        worker_session.add(
            Match(
                profile_id=uuid.UUID(complete_candidate["profile_id"]),
                posting_id=posting.id,
                score=score,
                reasons_json={},
            )
        )
    await worker_session.commit()
    await result_of("apply_to_url", **complete_candidate, url=url)
    # As one made before applications were linked to a stored job.
    await worker_session.execute(update(Application).values(posting_id=None))
    await worker_session.commit()

    [application] = (await through_the_app.get("/applications")).json()

    assert application["match"]["title"] == application["job"]["title"] == high.title
    assert application["job"]["company"] in high.title


async def test_a_scored_board_names_the_job_before_an_open_one_that_is_not(
    through_the_app,  # noqa: F811
    worker_session,
    complete_candidate,
) -> None:
    url = "https://jobs.lever.co/acme/2"
    await _stored_job(worker_session, url, company="Alpha", title="Open, never scored")
    scored = await _stored_job(worker_session, url, company="Beta", title="Closed, scored")
    scored.closed_at = datetime(2026, 1, 1, tzinfo=UTC)
    worker_session.add(
        Match(
            profile_id=uuid.UUID(complete_candidate["profile_id"]),
            posting_id=scored.id,
            score=0.9,
            reasons_json={},
        )
    )
    await worker_session.commit()
    await result_of("apply_to_url", **complete_candidate, url=url)
    await worker_session.execute(update(Application).values(posting_id=None))
    await worker_session.commit()

    [application] = (await through_the_app.get("/applications")).json()

    assert application["match"]["title"] == application["job"]["title"] == "Closed, scored"


async def test_a_long_list_of_jobs_is_one_parameter(worker_session) -> None:
    """The driver takes 32,767 parameters. An id each failed past that."""
    from packages.matching.employers import employers

    assert await employers(worker_session, [uuid.uuid4() for _ in range(33_000)]) == {}

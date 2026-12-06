"""Interview prep starts when an employer's invitation arrives.

Owner, 2026-12-06: "the interview preparation should start any companies send
ready for interview". The inbox starts a round and a local plan on the
interview task it already opens. Local only: no model, no web research, no
recruiter mail sent anywhere, and no date, time or topic read out of the
invitation's prose, because the owner confirms those (`plan.suggest`).
"""

from __future__ import annotations

from uuid import uuid4

import pytest
from sqlalchemy import func, select

from packages.core.enums import Classification
from packages.core.models import Application, QueueTask
from packages.core.models_interview import InterviewPlan, InterviewRound
from packages.core.models_tracking import ApplicationTask
from packages.inbox.alias import alias_for
from packages.inbox.classify import ClassificationResult
from packages.inbox.route import InboundEmail, route_message
from packages.interview import service
from scripts.seed_interview import BODY, seed

pytestmark = pytest.mark.asyncio

INTERVIEW = ClassificationResult(Classification.INTERVIEW, evidence="invite you to interview")


async def _application(session) -> Application:
    """The demo application, as a real one: no fixture research to queue."""
    app = await seed(session, invite=False)
    app.receipt_json = {**(app.receipt_json or {}), "interview_fixture": False}
    await session.commit()
    return app


async def _route(session, app: Application, *, message_id: str, result=INTERVIEW, body=BODY):
    routed = await route_message(
        session,
        InboundEmail(
            message_id=message_id,
            from_addr="recruiter@example.com",
            to_addr=alias_for("interview-candidate@example.com", app.id),
            subject="Interview invitation: Round 1",
            body=body,
        ),
        result=result,
    )
    await session.commit()
    return routed


async def _plans(session, app: Application) -> list[InterviewPlan]:
    return list(
        await session.scalars(
            select(InterviewPlan)
            .join(InterviewRound)
            .where(InterviewRound.application_id == app.id)
            .order_by(InterviewPlan.created_at)
            .execution_options(populate_existing=True)
        )
    )


async def test_an_interview_invitation_starts_a_local_prep_plan(worker_session) -> None:
    app = await _application(worker_session)

    await _route(worker_session, app, message_id="<invite-1@example.com>")

    [plan] = await _plans(worker_session, app)
    assert plan.status == "local"
    assert plan.progress["plan"] and plan.progress["evidence"]
    inputs = plan.inputs
    assert inputs["research"] is False and inputs["share_mail"] is False and inputs["urls"] == []
    assert inputs["details"]["date"] is None and inputs["details"]["topics"] == []
    assert inputs["resume_version"] == 2
    round_ = await worker_session.get(InterviewRound, plan.round_id)
    task = await worker_session.get(ApplicationTask, round_.task_id)
    assert task.kind == "interview" and task.completed_at is None and task.due_at is None
    queued = await worker_session.scalar(
        select(func.count()).select_from(QueueTask).where(QueueTask.kind == service.TASK_KIND)
    )
    assert queued == 0


async def test_the_same_invitation_delivered_again_starts_no_second_plan(worker_session) -> None:
    app = await _application(worker_session)

    await _route(worker_session, app, message_id="<invite-1@example.com>")
    await _route(worker_session, app, message_id="<invite-1@example.com>")
    await _route(worker_session, app, message_id="<invite-1-redelivered@example.com>")

    assert len(await _plans(worker_session, app)) == 1


async def test_a_reply_that_is_not_an_invitation_starts_nothing(worker_session) -> None:
    app = await _application(worker_session)
    ack = ClassificationResult(Classification.ACKNOWLEDGEMENT, evidence="received")

    await _route(worker_session, app, message_id="<ack@example.com>", result=ack, body="Thanks.")

    assert await _plans(worker_session, app) == []


async def test_confirming_the_invitation_adds_a_revision_to_the_started_round(
    client, worker_session
) -> None:
    """The owner's date and topics are never dropped for the plan started for them."""
    app = await _application(worker_session)
    await _route(worker_session, app, message_id="<invite-1@example.com>")
    [started] = await _plans(worker_session, app)
    path = f"/applications/{app.id}/interview"
    invitation = (await client.get(path)).json()["invitations"][0]
    assert invitation["round_id"] == str(started.round_id)

    response = await client.post(
        path,
        json={
            "request_id": str(uuid4()),
            "invitation_id": invitation["id"],
            "details": invitation["suggested"],
        },
    )

    assert response.status_code == 200, response.text
    confirmed = response.json()
    assert confirmed["id"] != str(started.id)
    assert confirmed["round_id"] == str(started.round_id)
    plans = await _plans(worker_session, app)
    assert [p.inputs["details"]["date"] for p in plans] == [None, "2026-12-03"]


async def test_prep_that_cannot_start_leaves_the_reply_recorded(
    worker_session, monkeypatch
) -> None:
    app = await _application(worker_session)

    async def broken(*_args, **_kwargs):
        raise RuntimeError("prep failed")

    monkeypatch.setattr(service, "confirm", broken)

    routed = await _route(worker_session, app, message_id="<invite-1@example.com>")

    assert routed.outcome_set == "interview"
    assert await _plans(worker_session, app) == []
    tasks = await worker_session.scalar(
        select(func.count())
        .select_from(ApplicationTask)
        .where(ApplicationTask.application_id == app.id, ApplicationTask.kind == "interview")
    )
    assert tasks == 1

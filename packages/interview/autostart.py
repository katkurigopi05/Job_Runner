"""Interview prep, started when an employer's invitation arrives.

Owner, 2026-12-06: "the interview preparation should start any companies send
ready for interview". The inbox already opens an interview task for an
invitation (`tracking.tasks.ensure_task_for_outcome`); this starts a round on
that task and its first plan, as if the owner had confirmed the invitation
with nothing chosen:

- **Local only.** No web research, no model, and the invitation's text is not
  shared with any provider. The plan is the local one (`plan.build_plan`):
  the posting's requirements against the résumé that was sent and the owner's
  projects, and what to practise. Research and Kaggle are the owner's to opt
  into when they confirm the round.
- **Nothing read out of the prose.** No date, time, time zone or topics: the
  owner confirms every suggestion (`plan.suggest`), and the task's due date
  stays theirs to enter (`inbox.route`). Their confirmation becomes the
  round's next revision (`service.confirm`).
- **The résumé on record**, or "unknown" where the application records none.

Starting prep never costs the reply its record. It runs in a savepoint, and a
failure is logged by kind and left for the owner to start from the tracker.
"""

from __future__ import annotations

from uuid import UUID

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from packages.core.models import Application
from packages.core.models_interview import InterviewPlan
from packages.interview import service
from packages.interview.schema import Confirm, Details

log = structlog.get_logger(__name__)


async def start_from_invitation(
    session: AsyncSession, application: Application, message_id: UUID
) -> InterviewPlan | None:
    """The plan started for this invitation, or None when it could not start."""
    body = Confirm(
        request_id=service.started_for(message_id),
        invitation_id=message_id,
        details=Details(),
        resume_unknown=not service.submitted_document(application),
    )
    try:
        async with session.begin_nested():
            plan = await service.confirm(session, application.id, body)
    except service.PrepInputError as exc:
        # Fixed wording, written for the owner: safe to log.
        log.warning(
            "interview_prep_not_started", application_id=str(application.id), reason=str(exc)
        )
        return None
    except Exception as exc:
        # By kind only: a database error carries its parameters, and those hold
        # the posting and the résumé (§10).
        log.warning(
            "interview_prep_not_started",
            application_id=str(application.id),
            error=type(exc).__name__,
        )
        return None
    log.info(
        "interview_prep_started",
        application_id=str(application.id),
        plan_id=str(plan.id),
        status=plan.status,
    )
    return plan

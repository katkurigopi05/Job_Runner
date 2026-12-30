"""`/interview/any-job/memory`: what earlier practices showed, and today's short one.

Worked out from the practices saved on this machine. Only the practice itself reaches
a model.
"""

from __future__ import annotations

import uuid
from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, status
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from apps.api.errors import ApiError
from packages.core.enums import ErrorCode
from packages.interview.anyjob import memory_view, practice_records
from packages.interview.anyjob.contracts import SessionView
from packages.interview.anyjob.daily import DailyPlan, daily_snapshot
from packages.interview.anyjob.memory import JobMemory, plan_today
from packages.interview.anyjob.memory_view import MemoryView
from packages.interview.anyjob.sessions import NotCurrent, Sessions, get_sessions
from packages.llm.provider import LLMError

router = APIRouter(prefix="/interview/any-job/memory", tags=["interview"])
SessionsDep = Annotated[Sessions, Depends(get_sessions)]
NO_STORE = {"Cache-Control": "no-store"}


class DailyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    job_key: str = Field(min_length=1, max_length=64)


class InterviewDate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    on: date | None


def _found(sessions: Sessions, key: str) -> JobMemory:
    memory = memory_view.find(sessions.storage, key)
    if memory is None:
        raise ApiError(ErrorCode.NOT_FOUND, "No practice is saved for this job.")
    return memory


@router.get("")
def read(sessions: SessionsDep, response: Response) -> MemoryView:
    response.headers.update(NO_STORE)
    return memory_view.memory_view(sessions.storage, memory_view.today())


@router.post("/daily", response_model=SessionView, status_code=status.HTTP_201_CREATED)
async def start_daily(asked: DailyRequest, sessions: SessionsDep) -> SessionView:
    memory = await run_in_threadpool(_found, sessions, asked.job_key)
    plan = DailyPlan(memory.key, plan_today(memory, memory_view.today()))
    if not plan.items:
        raise ApiError(ErrorCode.INVALID_STATE, "Practise this job once before a daily practice.")
    try:
        return (await sessions.start(daily_snapshot(memory.job), daily=plan)).view()
    except (NotCurrent, LLMError) as exc:
        raise ApiError(ErrorCode.INVALID_STATE, str(exc)) from None


@router.put("/jobs/{key}/interview-date", status_code=status.HTTP_204_NO_CONTENT)
def set_interview_date(key: str, asked: InterviewDate, sessions: SessionsDep) -> None:
    memory_view.set_interview_date(sessions.storage, _found(sessions, key).key, asked.on)


@router.delete("/jobs/{key}", status_code=status.HTTP_204_NO_CONTENT)
def forget_job(key: str, sessions: SessionsDep) -> None:
    memory_view.forget_job(sessions.storage, _found(sessions, key).key)


@router.delete("/practices/{practice_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_practice(practice_id: uuid.UUID, sessions: SessionsDep) -> None:
    practice_records.delete(sessions.storage, practice_id)


@router.get(
    "/export",
    response_class=Response,
    responses={200: {"content": {"application/json": {}}}},
)
def export(sessions: SessionsDep) -> Response:
    saved = memory_view.export_all(sessions.storage)
    name = f"practices-{saved.exported_at.date().isoformat()}.json"
    return Response(
        saved.model_dump_json(indent=2),
        media_type="application/json",
        headers={**NO_STORE, "Content-Disposition": f'attachment; filename="{name}"'},
    )

"""`/interview/any-job`: a spoken practice interview for the job the owner selected.

Practice only, spoken by Qwen4 on the owner's own notebook. The
page asks for a reply as soon as the candidate pauses and commits it once the
pause holds, so `replies` may be asked several times for one answer.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from atexit import register
from collections.abc import AsyncIterator
from contextlib import aclosing, asynccontextmanager
from typing import Annotated, Any

import structlog
from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    FastAPI,
    HTTPException,
    Query,
    Request,
    status,
)
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from apps.api.deps import SessionDep
from apps.api.errors import ApiError
from apps.api.routers.interview_live_audio import PCM_BODY, read_pcm
from packages.core.enums import ErrorCode
from packages.interview.anyjob import exam_records, speech
from packages.interview.anyjob.contracts import (
    MAX_ANSWER_CHARS,
    InterviewerTurn,
    JobChoice,
    SessionView,
)
from packages.interview.anyjob.exam_contracts import Fault, SealedExam
from packages.interview.anyjob.exam_run import ExamList, ExamRun, list_exams
from packages.interview.anyjob.example import EXAMPLE_PATH, Example, ExampleNotFound, load
from packages.interview.anyjob.export import export_practice
from packages.interview.anyjob.hearing import Hearing, HearingUnavailable, Words
from packages.interview.anyjob.judge import Report
from packages.interview.anyjob.memory_view import with_next
from packages.interview.anyjob.selection import NotFound, select
from packages.interview.anyjob.sessions import (
    NoSuchSession,
    NotCurrent,
    ResumeView,
    Session,
    Sessions,
    get_sessions,
)
from packages.interview.anyjob.tutor import LessonSummary
from packages.interview.live.speech import AudioBufferError
from packages.llm.provider import LLMError

_hearing = Hearing()


def _close_hearing() -> None:
    _hearing.close()


register(_close_hearing)


@asynccontextmanager
async def _hearing_lifespan(_app: FastAPI) -> AsyncIterator[None]:
    global _hearing
    try:
        yield
    finally:
        hearing = _hearing
        _hearing = Hearing()
        await run_in_threadpool(hearing.close)


logger = structlog.get_logger(__name__)
router = APIRouter(prefix="/interview/any-job", tags=["interview"], lifespan=_hearing_lifespan)
SessionsDep = Annotated[Sessions, Depends(get_sessions)]
STREAM_HEADERS = {"Cache-Control": "no-store, no-transform", "X-Accel-Buffering": "no"}


class ReplyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    seq: int = Field(ge=0)
    revision: int = Field(ge=0)
    text: str = Field(default="", max_length=MAX_ANSWER_CHARS)
    resume_revision: int | None = Field(default=None, ge=0)


class PauseRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Fault


class SpeechRequest(BaseModel):
    voice: str
    text: str = Field(min_length=1, max_length=400)


class VoiceView(BaseModel):
    id: str
    name: str
    about: str


class VoicesView(BaseModel):
    is_ready: bool
    detail: str | None
    default: str
    voices: list[VoiceView]


class HeardAnswer(BaseModel):
    seq: int
    text: str


async def _session(session_id: uuid.UUID, sessions: SessionsDep) -> Session:
    try:
        return sessions.get(session_id)
    except NoSuchSession:
        raise ApiError(ErrorCode.NOT_FOUND, "This practice has ended. Start a new one.") from None


FoundDep = Annotated[Session, Depends(_session)]


async def _with_next(
    session: Session, sessions: Sessions, result: Report | LessonSummary
) -> Report | LessonSummary:
    if not isinstance(result, LessonSummary):
        return result
    return await run_in_threadpool(
        with_next, sessions.storage, session.id, session.snapshot, result
    )


def _line(kind: str, **fields: Any) -> str:
    return json.dumps({"type": kind, **fields}, ensure_ascii=False) + "\n"


@router.post("/sessions", response_model=SessionView, status_code=status.HTTP_201_CREATED)
async def start(choice: JobChoice, db: SessionDep, sessions: SessionsDep) -> SessionView:
    try:
        if choice.repeat_of is not None:
            earlier = _sealed(sessions, choice.repeat_of)
            return (await sessions.start(earlier.spec.job, earlier=earlier)).view()
        return (await sessions.start(await select(db, choice))).view()
    except NotFound as exc:
        raise ApiError(ErrorCode.NOT_FOUND, str(exc)) from None
    except (NotCurrent, LLMError) as exc:
        raise ApiError(ErrorCode.INVALID_STATE, str(exc)) from None


def _sealed(sessions: Sessions, exam_id: uuid.UUID) -> SealedExam:
    try:
        return exam_records.read(sessions.storage, exam_id)
    except FileNotFoundError:
        raise ApiError(ErrorCode.NOT_FOUND, "This sealed exam could not be found.") from None
    except (ValueError, OSError, RecursionError):
        raise ApiError(ErrorCode.INVALID_STATE, "This sealed exam could not be read.") from None


@router.get("/exams")
def exams(sessions: SessionsDep) -> ExamList:
    return list_exams(sessions.storage)


@router.get("/exams/{exam_id}")
def sealed_exam(exam_id: uuid.UUID, sessions: SessionsDep) -> SealedExam:
    return _sealed(sessions, exam_id)


@router.delete("/exams/{exam_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_exam(exam_id: uuid.UUID, sessions: SessionsDep) -> None:
    exam_records.delete(sessions.storage, exam_id)


def _exam(session: FoundDep) -> ExamRun:
    if session.exam is None:
        raise ApiError(ErrorCode.INVALID_STATE, "This practice is not an exam.")
    return session.exam


ExamDep = Annotated[ExamRun, Depends(_exam)]


@router.post("/sessions/{session_id}/exam/start")
async def start_exam(session: FoundDep, exam: ExamDep) -> SessionView:
    try:
        exam.start(session)
    except NotCurrent as exc:
        raise ApiError(ErrorCode.INVALID_STATE, str(exc)) from None
    return session.view()


@router.post("/sessions/{session_id}/exam/pause")
async def pause_exam(session: FoundDep, exam: ExamDep, request: PauseRequest) -> SessionView:
    try:
        exam.pause(request.kind)
    except NotCurrent as exc:
        raise ApiError(ErrorCode.INVALID_STATE, str(exc)) from None
    return session.view()


@router.post("/sessions/{session_id}/exam/resume")
async def resume_exam(session: FoundDep, exam: ExamDep) -> SessionView:
    try:
        exam.resume()
    except NotCurrent as exc:
        raise ApiError(ErrorCode.INVALID_STATE, str(exc)) from None
    return session.view()


@router.get("/example", response_model=Example | None)
def example() -> Example | None:
    """None until one is recorded. That is no error: a 404 was logged on every visit."""
    try:
        return load(EXAMPLE_PATH)
    except ExampleNotFound:
        return None


@router.get("/voices")
def voices(background: BackgroundTasks) -> VoicesView:
    detail = speech.unavailable_detail()
    if detail is None:
        background.add_task(speech.warm)
    return VoicesView(
        is_ready=detail is None,
        detail=detail,
        default=speech.DEFAULT_VOICE,
        voices=[
            VoiceView(id=voice_id, name=voice.name, about=voice.about)
            for voice_id, voice in speech.VOICES.items()
        ],
    )


async def _page_left(request: Request) -> None:
    """Returns once the page drops the request.

    `request.is_disconnected()` looks once and gives up at once, and behind
    `BaseHTTPMiddleware` it never sees the page leave.
    """
    while (await request.receive())["type"] != "http.disconnect":
        pass


@router.post("/speech", response_class=Response, responses={200: {"content": {"audio/wav": {}}}})
async def speak(asked: SpeechRequest, request: Request) -> Response:
    if asked.voice not in speech.VOICES:
        raise HTTPException(status_code=400, detail="Unknown interviewer voice.")
    left = asyncio.create_task(_page_left(request))
    try:
        wav = await speech.render_in_turn(asked.text, asked.voice, left.done)
    except speech.SpeechUnavailable as exc:
        raise ApiError(ErrorCode.INVALID_STATE, str(exc)) from None
    finally:
        left.cancel()
    # Nobody reads an empty answer: the page dropped this clause before its turn came.
    return Response(wav or b"", media_type="audio/wav", headers={"Cache-Control": "no-store"})


@router.get("/sessions/{session_id}", response_model=ResumeView)
async def read(session: FoundDep, response: Response) -> ResumeView:
    response.headers["Cache-Control"] = "no-store"
    return session.resume_view()


@router.get(
    "/sessions/{session_id}/export",
    response_class=Response,
    responses={200: {"content": {"application/json": {}}}},
)
async def download_practice(session: FoundDep) -> Response:
    practice = export_practice(session)
    date = practice.started_at.date().isoformat()
    return Response(
        practice.model_dump_json(indent=2),
        media_type="application/json",
        headers={
            "Cache-Control": "no-store",
            "Content-Disposition": f'attachment; filename="practice-{date}.json"',
        },
    )


@router.post("/sessions/{session_id}/finish")
async def finish(
    session: FoundDep, sessions: SessionsDep, response: Response
) -> Report | LessonSummary:
    response.headers["Cache-Control"] = "no-store"
    try:
        result = sessions.finish(session)
    except NotCurrent as exc:
        raise ApiError(ErrorCode.INVALID_STATE, str(exc)) from None
    _hearing.discard(session.id)
    return await _with_next(session, sessions, result)


@router.get("/sessions/{session_id}/report")
async def report(
    session: FoundDep, sessions: SessionsDep, response: Response
) -> Report | LessonSummary:
    response.headers["Cache-Control"] = "no-store"
    if session.exam is not None:
        try:
            return session.exam.report_view(session)
        except NotCurrent as exc:
            raise ApiError(ErrorCode.INVALID_STATE, str(exc)) from None
    if session.report is None:
        raise ApiError(ErrorCode.INVALID_STATE, "Finish the practice before requesting a report.")
    return await _with_next(session, sessions, session.report)


@router.post("/sessions/{session_id}/report")
async def retry_report(
    session: FoundDep, sessions: SessionsDep, response: Response
) -> Report | LessonSummary:
    response.headers["Cache-Control"] = "no-store"
    try:
        result = sessions.retry_report(session)
    except NotCurrent as exc:
        raise ApiError(ErrorCode.INVALID_STATE, str(exc)) from None
    return await _with_next(session, sessions, result)


def _require_talking(session: Session) -> None:
    try:
        session.require_talking()
    except NotCurrent as exc:
        raise ApiError(ErrorCode.INVALID_STATE, str(exc)) from None


@router.delete("/sessions/{session_id}", status_code=status.HTTP_204_NO_CONTENT)
async def end(session_id: uuid.UUID, sessions: SessionsDep) -> None:
    await sessions.end(session_id)
    _hearing.discard(session_id)


async def _lines(session: Session, asked: ReplyRequest) -> AsyncIterator[str]:
    place = {"seq": asked.seq, "revision": asked.revision}
    words = session.reply(asked.seq, asked.revision, asked.text, asked.resume_revision)
    try:
        async with aclosing(words):
            async for piece in words:
                yield _line("words", **place, text=piece)
    except (NotCurrent, LLMError) as exc:
        # The kind of failure only: what was said stays out of the log.
        kind = type(exc).__name__
        logger.warning("any_job_reply_failed", kind=kind, state=getattr(exc, "state", None))
        yield _line("error", **place, message=str(exc))
        return
    turn = session.finished(asked.seq, asked.revision)
    if turn is not None:
        yield _line("done", **place, turn=turn.model_dump(mode="json"))


@router.post("/sessions/{session_id}/replies")
async def reply(session: FoundDep, asked: ReplyRequest) -> StreamingResponse:
    _require_talking(session)
    if asked.seq and not asked.text.strip():
        raise ApiError(ErrorCode.INVALID_REQUEST, "There is no answer to reply to yet.")
    return StreamingResponse(
        _lines(session, asked), media_type="application/x-ndjson", headers=STREAM_HEADERS
    )


@router.post(
    "/sessions/{session_id}/replies/{seq}/{revision}/commit", response_model=InterviewerTurn | None
)
async def commit(session: FoundDep, seq: int, revision: int) -> InterviewerTurn | None:
    try:
        return session.commit(seq, revision)
    except NotCurrent as exc:
        raise ApiError(ErrorCode.INVALID_STATE, str(exc)) from None


def _require_hearing() -> None:
    if detail := speech.hearing_unavailable_detail():
        raise ApiError(ErrorCode.INVALID_STATE, detail)


@router.put("/sessions/{session_id}/audio/{answer_id}", openapi_extra=PCM_BODY)
async def hear(
    request: Request,
    session: FoundDep,
    answer_id: uuid.UUID,
    seq: Annotated[int, Query(ge=0)],
) -> HeardAnswer:
    """Store PCM and return the latest available transcript."""
    _require_talking(session)
    _require_hearing()
    pcm = await read_pcm(request)
    _require_talking(session)
    session.keep_ready()
    try:
        heard = _hearing.append(session.id, answer_id, seq, pcm)
    except (AudioBufferError, HearingUnavailable) as exc:
        raise ApiError(ErrorCode.INVALID_STATE, str(exc)) from None
    return HeardAnswer(seq=heard.seq, text=heard.text)


@router.get("/sessions/{session_id}/audio/{answer_id}")
async def heard_words(
    session: FoundDep,
    answer_id: uuid.UUID,
    wait_ms: Annotated[int, Query(ge=0, le=5_000)] = 250,
) -> Words:
    """Wait for PCM already stored for this answer to be decoded."""
    _require_talking(session)
    session.keep_ready()
    _require_hearing()
    try:
        words = await run_in_threadpool(_hearing.words, session.id, answer_id, wait_ms / 1000)
    except HearingUnavailable as exc:
        raise ApiError(ErrorCode.INVALID_STATE, str(exc)) from None
    _require_talking(session)
    return words

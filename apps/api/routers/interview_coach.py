"""FastAPI routes for Jobrunner Interview Coach (14-category coached review & media signals)."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, cast
from uuid import UUID

from fastapi import APIRouter, File, Form, UploadFile
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from apps.api.deps import SessionDep
from apps.api.errors import ApiError
from apps.api.upload_limits import upload_route
from packages.core.enums import ErrorCode
from packages.core.models import Application, Company, Posting, Resume
from packages.core.models_interview import InterviewCoachAttempt, InterviewPlan, InterviewRound
from packages.interview import service
from packages.interview.coach import (
    CoachMode,
    evaluate_answer,
    kaggle_35b_configuration,
    question_key,
)
from packages.interview.coach_media import (
    MAX_MEDIA_BYTES,
    MediaAnalysisResult,
    MediaCapabilities,
    analyze_media,
    capabilities,
)
from packages.interview.coach_schema import (
    CoachGrade,
    CoachInput,
    CoachMetricsInput,
    CoachReport,
    GuardCheckSummary,
    PreviousAttemptInput,
    QuestionType,
    WordTiming,
)
from packages.tailor.parse import ParsedResume

router = APIRouter(prefix="/interview-coach", tags=["interview-coach"])


class CoachApplicationContext(BaseModel):
    id: UUID
    company: str
    role: str
    job_description: str
    submitted_resume_id: UUID | None = None
    questions: list[str] = Field(default_factory=list)


class CoachResumeContext(BaseModel):
    id: UUID
    version: int
    role: str | None = None
    is_default: bool = False
    summary_preview: str = ""


class KaggleModelStatus(BaseModel):
    model: str
    label: str
    ready: bool
    state: str
    detail: str


class CoachContextOut(BaseModel):
    kaggle_35b: KaggleModelStatus
    capabilities: MediaCapabilities
    applications: list[CoachApplicationContext]
    resumes: list[CoachResumeContext]


class CoachReviewIn(BaseModel):
    model_config = ConfigDict(extra="ignore")

    use_kaggle: bool = Field(default=False, strict=True)

    question: str = Field(default="Tell me about yourself.", min_length=1, max_length=600)
    question_type: QuestionType = "other"
    target_role: str | None = Field(default=None, max_length=200)
    job_description: str | None = Field(default=None, max_length=12000)
    candidate_profile: str | None = Field(default=None, max_length=12000)
    transcript: str = Field(default="", max_length=20000)
    words: list[WordTiming] | None = Field(default=None, max_length=4000)
    metrics: CoachMetricsInput | None = None
    previous_attempt: PreviousAttemptInput | None = None
    application_id: UUID | None = None
    plan_id: UUID | None = None
    resume_id: UUID | None = None


class CoachAttemptOut(BaseModel):
    id: UUID
    application_id: UUID | None
    plan_id: UUID | None
    question: str
    question_key: str
    question_type: QuestionType
    target_role: str | None
    grade: CoachGrade
    mode: CoachMode
    model: str | None = None
    kaggle_notice: str | None = None
    guard: GuardCheckSummary = Field(default_factory=GuardCheckSummary)
    metrics: dict[str, Any]
    report: CoachReport
    created_at: datetime


class CoachAttemptSummaryOut(BaseModel):
    id: UUID
    application_id: UUID | None
    plan_id: UUID | None
    question: str
    question_key: str
    question_type: str
    target_role: str | None
    grade: str
    mode: str
    headline: str
    wpm: float | None = None
    um_per_100: float | None = None
    duration_sec: float | None = None
    created_at: datetime


def _resume_text(parsed_json: dict[str, Any] | None) -> str:
    if not parsed_json:
        return ""
    try:
        return ParsedResume.model_validate(parsed_json).text.strip()
    except Exception:
        return ""


def _attempt_to_out(row: InterviewCoachAttempt) -> CoachAttemptOut:
    stored = dict(row.report or {})
    meta = stored.pop("_meta", {}) if isinstance(stored.get("_meta"), dict) else {}
    validated_report = CoachReport.model_validate(stored)
    qtype = (
        cast(QuestionType, row.question_type)
        if row.question_type
        in {"intro", "behavioral", "technical", "situational", "motivation", "other"}
        else "other"
    )
    mode = (
        cast(CoachMode, row.mode)
        if row.mode in {"kaggle_qwen4_35b", "offline_metrics", "stub"}
        else "offline_metrics"
    )
    guard_raw = meta.get("guard")
    guard = (
        GuardCheckSummary.model_validate(guard_raw)
        if isinstance(guard_raw, dict)
        else GuardCheckSummary()
    )
    return CoachAttemptOut(
        id=row.id,
        application_id=row.application_id,
        plan_id=row.plan_id,
        question=row.question,
        question_key=row.question_key,
        question_type=qtype,
        target_role=row.target_role,
        grade=validated_report.grade,
        mode=mode,
        model=meta.get("model"),
        kaggle_notice=meta.get("kaggle_notice"),
        guard=guard,
        metrics=dict(row.metrics or {}),
        report=validated_report,
        created_at=row.created_at,
    )


@router.get("/context", response_model=CoachContextOut)
async def get_coach_context(session: SessionDep) -> CoachContextOut:
    """Load Coach context and read Kaggle configuration locally."""
    kaggle_info = kaggle_35b_configuration()

    app_rows = (
        await session.execute(
            select(Application, Posting, Company)
            .outerjoin(Posting, Application.posting_id == Posting.id)
            .outerjoin(Company, Posting.company_id == Company.id)
            .order_by(Application.updated_at.desc())
            .limit(40)
        )
    ).all()

    plan_rows = (
        await session.execute(
            select(InterviewRound.application_id, InterviewPlan.progress, InterviewPlan.inputs)
            .join(InterviewPlan, InterviewPlan.round_id == InterviewRound.id)
            .order_by(InterviewPlan.created_at.desc())
        )
    ).all()
    questions_by_app: dict[UUID, list[str]] = {}
    jd_by_app: dict[UUID, str] = {}
    for app_id, progress, inputs in plan_rows:
        plan_data = (progress or {}).get("plan") if isinstance(progress, dict) else None
        if isinstance(plan_data, dict):
            qs = [
                *(plan_data.get("questions") or []),
                *(plan_data.get("model_questions") or []),
            ]
            bucket = questions_by_app.setdefault(app_id, [])
            for q in qs:
                if isinstance(q, str) and q.strip() and q.strip() not in bucket:
                    bucket.append(q.strip())
        if app_id not in jd_by_app and isinstance(inputs, dict):
            snap_desc = str(
                inputs.get("posting_description") or inputs.get("posting_text") or ""
            ).strip()
            if snap_desc:
                jd_by_app[app_id] = snap_desc

    apps_out: list[CoachApplicationContext] = []
    for app, posting, company in app_rows:
        sent = service.submitted_document(app)
        sent_id = UUID(str(sent["id"])) if sent and sent.get("id") else None
        jd = (
            posting.description_raw if posting and posting.description_raw else ""
        ) or jd_by_app.get(app.id, "")
        apps_out.append(
            CoachApplicationContext(
                id=app.id,
                company=company.name if company else "",
                role=(posting.title if posting and posting.title else "") or app.url,
                job_description=jd[:8000],
                submitted_resume_id=sent_id,
                questions=questions_by_app.get(app.id, [])[:12],
            )
        )

    resume_rows = list(
        (
            await session.scalars(
                select(Resume)
                .where(Resume.tailored_key.is_(None))
                .order_by(Resume.is_default.desc(), Resume.version.desc(), Resume.created_at.desc())
                .limit(20)
            )
        ).all()
    )
    resumes_out: list[CoachResumeContext] = []
    for res in resume_rows:
        text = _resume_text(res.parsed_json)
        preview = " ".join(text.split())[:180]
        resumes_out.append(
            CoachResumeContext(
                id=res.id,
                version=res.version,
                role=res.role,
                is_default=res.is_default,
                summary_preview=preview,
            )
        )

    return CoachContextOut(
        kaggle_35b=KaggleModelStatus.model_validate(kaggle_info),
        capabilities=capabilities(),
        applications=apps_out,
        resumes=resumes_out,
    )


async def analyze_coach_media(
    file: Annotated[UploadFile, File()],
    use_kaggle: Annotated[
        bool, Form(description="Reserved for review consent. Media processing always runs locally.")
    ] = False,
) -> MediaAnalysisResult:
    """Extract local media signals and discard raw audio and video."""
    payload = await file.read(MAX_MEDIA_BYTES + 1)
    if not payload:
        raise ApiError(ErrorCode.INVALID_REQUEST, "Uploaded recording is empty.")
    if len(payload) > MAX_MEDIA_BYTES:
        raise ApiError(ErrorCode.INVALID_REQUEST, "Recording exceeds the 80 MB limit.")
    try:
        return await analyze_media(payload, file.filename)
    except ValueError as exc:
        raise ApiError(ErrorCode.INVALID_REQUEST, str(exc)) from None


router.add_api_route(
    "/analyze-media",
    analyze_coach_media,
    methods=["POST"],
    response_model=MediaAnalysisResult,
    route_class_override=upload_route(MAX_MEDIA_BYTES, "Recording upload exceeds the 80 MB limit."),
)


@router.post("/review", response_model=CoachAttemptOut)
async def review_interview_answer(body: CoachReviewIn, session: SessionDep) -> CoachAttemptOut:
    """Score and coach one interview answer using deterministic signals + Qwen4 35B-A3B."""
    target_role = (body.target_role or "").strip() or None
    job_description = (body.job_description or "").strip() or None
    candidate_profile = (body.candidate_profile or "").strip() or None

    app: Application | None = None
    if body.application_id is not None:
        app = await session.get(Application, body.application_id)
        if app is None:
            raise ApiError(ErrorCode.NOT_FOUND, "Application not found.")
        posting = await session.get(Posting, app.posting_id) if app.posting_id else None
        if target_role is None and posting and posting.title:
            target_role = posting.title.strip()
        if job_description is None and posting and posting.description_raw:
            job_description = posting.description_raw.strip()[:12000]
        if candidate_profile is None:
            sent = service.submitted_document(app)
            if sent and isinstance(sent.get("parsed"), dict):
                candidate_profile = _resume_text(sent["parsed"])[:12000] or None

    if body.plan_id is not None:
        plan = await session.get(InterviewPlan, body.plan_id)
        if plan is None:
            raise ApiError(ErrorCode.NOT_FOUND, "Interview plan not found.")
        snap = plan.inputs or {}
        if target_role is None and snap.get("role"):
            target_role = str(snap["role"]).strip() or None
        if job_description is None:
            plan_jd = snap.get("posting_description") or snap.get("posting_text")
            if plan_jd:
                job_description = str(plan_jd).strip()[:12000] or None

    if candidate_profile is None:
        resume_row: Resume | None = None
        if body.resume_id is not None:
            resume_row = await session.get(Resume, body.resume_id)
            if resume_row is None:
                raise ApiError(ErrorCode.NOT_FOUND, "Résumé not found.")
        elif app is not None:
            resume_row = await session.scalar(
                select(Resume)
                .where(Resume.candidate_id == app.candidate_id)
                .order_by(Resume.is_default.desc(), Resume.version.desc())
                .limit(1)
            )
        else:
            resume_row = await session.scalar(
                select(Resume)
                .where(Resume.tailored_key.is_(None))
                .order_by(Resume.is_default.desc(), Resume.version.desc())
                .limit(1)
            )
        if resume_row is not None:
            candidate_profile = _resume_text(resume_row.parsed_json)[:12000] or None

    q_key = question_key(body.question, body.application_id)
    previous = body.previous_attempt
    if previous is None:
        prior_row = await session.scalar(
            select(InterviewCoachAttempt)
            .where(InterviewCoachAttempt.question_key == q_key)
            .order_by(InterviewCoachAttempt.created_at.desc())
            .limit(1)
        )
        if prior_row is not None and prior_row.grade in {"GOLD", "SILVER", "BRONZE", "NOT_PASSED"}:
            previous = PreviousAttemptInput(
                grade=cast(CoachGrade, prior_row.grade),
                metrics=dict(prior_row.metrics or {}),
            )

    coach_input = CoachInput(
        question=body.question,
        question_type=body.question_type,
        target_role=target_role,
        job_description=job_description,
        candidate_profile=candidate_profile,
        transcript=body.transcript,
        words=body.words,
        metrics=body.metrics,
        previous_attempt=previous,
    )

    try:
        outcome = await evaluate_answer(coach_input, use_kaggle=body.use_kaggle)
    except ValueError as exc:
        raise ApiError(ErrorCode.INVALID_REQUEST, str(exc)) from None

    metrics_payload = outcome.signals.to_prompt_metrics()
    report_payload = outcome.report.model_dump()
    report_payload["_meta"] = {
        "model": outcome.model,
        "kaggle_notice": outcome.kaggle_notice,
        "guard": outcome.guard.model_dump(),
    }

    attempt = InterviewCoachAttempt(
        application_id=body.application_id,
        plan_id=body.plan_id,
        question=body.question.strip(),
        question_key=q_key,
        question_type=body.question_type,
        target_role=target_role,
        grade=outcome.report.grade,
        mode=outcome.mode,
        metrics=metrics_payload,
        report=report_payload,
    )
    session.add(attempt)
    await session.commit()
    await session.refresh(attempt)
    return _attempt_to_out(attempt)


@router.get("/attempts", response_model=list[CoachAttemptSummaryOut])
async def list_coach_attempts(
    session: SessionDep,
    application_id: UUID | None = None,
    plan_id: UUID | None = None,
    question: str | None = None,
    limit: int = 25,
) -> list[CoachAttemptSummaryOut]:
    stmt = select(InterviewCoachAttempt).order_by(InterviewCoachAttempt.created_at.desc())
    if application_id is not None:
        stmt = stmt.where(InterviewCoachAttempt.application_id == application_id)
    if plan_id is not None:
        stmt = stmt.where(InterviewCoachAttempt.plan_id == plan_id)
    if question and question.strip():
        stmt = stmt.where(
            InterviewCoachAttempt.question_key == question_key(question, application_id)
        )
    rows = list((await session.scalars(stmt.limit(max(1, min(limit, 100))))).all())
    out: list[CoachAttemptSummaryOut] = []
    for row in rows:
        m = row.metrics or {}
        rep = row.report or {}
        out.append(
            CoachAttemptSummaryOut(
                id=row.id,
                application_id=row.application_id,
                plan_id=row.plan_id,
                question=row.question,
                question_key=row.question_key,
                question_type=row.question_type,
                target_role=row.target_role,
                grade=row.grade,
                mode=row.mode,
                headline=str(rep.get("headline") or ""),
                wpm=float(m["wpm"]) if isinstance(m.get("wpm"), (int, float)) else None,
                um_per_100=float(m["um_per_100"])
                if isinstance(m.get("um_per_100"), (int, float))
                else None,
                duration_sec=float(m["duration_sec"])
                if isinstance(m.get("duration_sec"), (int, float))
                else None,
                created_at=row.created_at,
            )
        )
    return out


@router.get("/attempts/{attempt_id}", response_model=CoachAttemptOut)
async def get_coach_attempt(attempt_id: UUID, session: SessionDep) -> CoachAttemptOut:
    row = await session.get(InterviewCoachAttempt, attempt_id)
    if row is None:
        raise ApiError(ErrorCode.NOT_FOUND, "Coach attempt not found.")
    return _attempt_to_out(row)

"""Read-only conversion and posting trends for the career dashboard."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from statistics import median
from uuid import UUID

from sqlalchemy import ARRAY, Date, String, any_, cast, func, literal, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased
from sqlalchemy.sql.elements import ColumnElement

from packages.analytics import cadence, funnel
from packages.career.contracts import (
    SMALL_SAMPLE,
    ConversionOut,
    ConversionRow,
    GroupBy,
    SalaryPoint,
    SkillPoint,
)
from packages.core.config import get_settings
from packages.core.enums import OUTCOME_FOR_CLASSIFICATION, ApplicationStatus, Outcome
from packages.core.models import Application, Company, InboundMessage, Posting, Profile, Resume
from packages.core.models_skill_links import PostingSkill, ResumeSkill
from packages.matching.locality import area_exclusion
from packages.matching.location_fields import office_facts
from packages.matching.roles import canonical
from packages.tailor.cache import MODE_STAMP
from packages.tailor.insights import REVIEW_BASIS_KEY

_TOP_SKILLS = 30
_SKILL_WEEKS = 26
_YEARLY_FACTOR = {"hour": 2080, "day": 260, "week": 52, "month": 12, "year": 1}
_REPLY_OUTCOME = {
    classification.value: outcome.value
    for classification, outcome in OUTCOME_FOR_CLASSIFICATION.items()
    if outcome.value in funnel.ANSWERED
}


def _role_family(title: str | None) -> str:
    return canonical(title or "") or "other"


async def _conversion_groups(session: AsyncSession, by: GroupBy) -> dict[str, list[Application]]:
    query = (
        select(Application, Posting.title, Posting.ats_type, Company.name)
        .select_from(Application)
        .outerjoin(Posting, Posting.id == Application.posting_id)
        .outerjoin(Company, Company.id == Posting.company_id)
        .where(Application.status == ApplicationStatus.SUBMITTED.value)
    )
    resume_versions = await _resume_versions(session) if by == "resume" else {}
    groups: dict[str, list[Application]] = defaultdict(list)
    for application, title, ats, company in (await session.execute(query)).tuples():
        if by == "resume":
            key = resume_versions.get(application.id, "Unknown")
        elif by == "role":
            key = _role_family(title)
        elif by == "company":
            key = company or "Unknown"
        else:
            key = application.ats or ats or "Unknown"
        groups[key].append(application)
    return groups


async def _resume_versions(session: AsyncSession) -> dict[UUID, str]:
    used = aliased(Resume)
    source = aliased(Resume)
    basis = used.parsed_json[REVIEW_BASIS_KEY]["source_resume_id"].astext
    recorded = Application.review_json["base_resume"]
    query = (
        select(
            Application.id,
            source.version,
            recorded["version"].astext,
            recorded["resume_id"].astext,
            used.version,
            used.tailored_for_posting_id,
            used.tailored_key,
            used.parsed_json[MODE_STAMP].astext,
            basis,
        )
        .select_from(Application)
        .outerjoin(used, used.id == Application.tailored_resume_id)
        .outerjoin(
            source,
            (cast(source.id, String) == func.coalesce(basis, recorded["resume_id"].astext))
            & (source.candidate_id == Application.candidate_id),
        )
        .where(Application.status == ApplicationStatus.SUBMITTED.value)
    )
    versions: dict[UUID, str] = {}
    for (
        app_id,
        source_version,
        recorded_version,
        recorded_id,
        used_version,
        posting_id,
        cache_key,
        mode,
        source_id,
    ) in (await session.execute(query)).tuples():
        if used_version is not None and all(
            marker is None for marker in (posting_id, cache_key, mode, source_id)
        ):
            versions[app_id] = f"v{used_version}"
        elif source_version is not None:
            versions[app_id] = f"v{source_version}"
        elif (
            recorded_version
            and recorded_version.isdecimal()
            and (source_id is None or source_id == recorded_id)
        ):
            versions[app_id] = f"v{recorded_version}"
    return versions


@dataclass(frozen=True)
class EmployerReply:
    """One answer from an employer, as the `Outcome` it means."""

    outcome: str
    at: datetime | None


async def employer_replies(session: AsyncSession) -> dict[UUID, list[EmployerReply]]:
    """Every answer each submitted application has had, whatever came after it.

    `Application.outcome` holds only the last word, so an interview that ended
    in a rejection is read from the stored mail. An automated receipt is not an
    answer (`funnel.ANSWERED`), and mail only guessed onto an application
    proves nothing. The analytics page and the assistant both count from here.
    """
    current = select(Application.id, Application.outcome, Application.outcome_at).where(
        Application.status == ApplicationStatus.SUBMITTED.value,
        Application.outcome.in_(funnel.ANSWERED),
    )
    mail = (
        select(
            InboundMessage.application_id,
            InboundMessage.classification,
            func.min(InboundMessage.at),
        )
        .join(Application, Application.id == InboundMessage.application_id)
        .where(
            Application.status == ApplicationStatus.SUBMITTED.value,
            InboundMessage.link_method == "alias",
            InboundMessage.classification.in_(_REPLY_OUTCOME),
        )
        .group_by(InboundMessage.application_id, InboundMessage.classification)
    )
    replies: dict[UUID, list[EmployerReply]] = defaultdict(list)
    for application_id, outcome, outcome_at in (await session.execute(current)).tuples():
        if outcome is not None:
            replies[application_id].append(EmployerReply(outcome, outcome_at))
    for app_id, classification, first_at in (await session.execute(mail)).tuples():
        if app_id is not None and classification is not None:
            replies[app_id].append(EmployerReply(_REPLY_OUTCOME[classification], first_at))
    return dict(replies)


async def conversion(session: AsyncSession, by: GroupBy) -> ConversionOut:
    groups = await _conversion_groups(session, by)
    replies = await employer_replies(session) if groups else {}
    rows: list[ConversionRow] = []
    for key, applications in groups.items():
        submitted = len(applications)
        replied = interviewing = offered = rejected = 0
        reply_days: list[int] = []
        for application in applications:
            answers = replies.get(application.id, [])
            reached = {answer.outcome for answer in answers}
            first_reply = min(
                (answer.at for answer in answers if answer.at is not None), default=None
            )
            replied += bool(answers)
            interviewing += Outcome.INTERVIEW.value in reached
            offered += Outcome.OFFER.value in reached
            rejected += Outcome.REJECTED.value in reached
            if first_reply is not None:
                reply_days.append(cadence._days_between(application.created_at, first_reply))
        rows.append(
            ConversionRow(
                key=key,
                submitted=submitted,
                replied=replied,
                interviewing=interviewing,
                offered=offered,
                rejected=rejected,
                median_days_to_reply=median(reply_days) if reply_days else None,
                small_sample=submitted < SMALL_SAMPLE,
            )
        )
    return ConversionOut(by=by, rows=sorted(rows, key=lambda row: (-row.submitted, row.key)))


async def _in_area_ids(session: AsyncSession, *criteria: ColumnElement[bool]) -> list[UUID]:
    query = select(
        Posting.id,
        Posting.title,
        Posting.location,
        Posting.country_code,
        Posting.state_code,
        Posting.is_remote,
        Posting.locations_json,
    ).where(Posting.closed_at.is_(None), *criteria)
    remote_outside = get_settings().search_remote_outside_california
    allow_unstated = get_settings().search_unstated_location
    return [
        posting_id
        for posting_id, title, location, country, state, remote, offices in (
            await session.execute(query)
        ).tuples()
        if area_exclusion(
            location,
            title=title,
            description=None,
            remote_outside_california=remote_outside,
            allow_unknown_location=allow_unstated,
            country_code=country,
            state_code=state,
            is_remote=remote,
            offices=office_facts(offices),
        )
        is None
    ]


def _eligible_posting(ids: list[UUID]) -> ColumnElement[bool]:
    # Bind one array even when the eligible corpus has thousands of postings.
    return Posting.id == any_(literal(ids, ARRAY(Posting.id.type)))


async def salary_trends(session: AsyncSession) -> list[SalaryPoint]:
    ids = await _in_area_ids(
        session,
        or_(Posting.salary_min.is_not(None), Posting.salary_max.is_not(None)),
        Posting.salary_period.in_(_YEARLY_FACTOR),
        or_(Posting.salary_currency == "USD", Posting.salary_currency.is_(None)),
    )
    if not ids:
        return []
    query = select(
        Posting.title,
        Posting.first_seen_at,
        Posting.salary_min,
        Posting.salary_max,
        Posting.salary_period,
    ).where(_eligible_posting(ids))
    bands: dict[tuple[str, str], list[tuple[float | None, float | None]]] = defaultdict(list)
    for title, seen, low, high, period in (await session.execute(query)).tuples():
        if period is None:
            continue
        factor = _YEARLY_FACTOR[period]
        key = (_role_family(title), seen.astimezone(UTC).strftime("%Y-%m"))
        bands[key].append(
            (low * factor if low is not None else None, high * factor if high is not None else None)
        )
    points = []
    for (family, month), amounts in sorted(bands.items()):
        lows = [low for low, _ in amounts if low is not None]
        highs = [high for _, high in amounts if high is not None]
        points.append(
            SalaryPoint(
                role_family=family,
                month=month,
                postings=len(amounts),
                median_min_yearly=median(lows) if lows else None,
                median_max_yearly=median(highs) if highs else None,
            )
        )
    return points


async def skill_trends(session: AsyncSession) -> list[SkillPoint]:
    now = datetime.now(UTC)
    monday = (now - timedelta(days=now.weekday())).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    start = monday - timedelta(weeks=_SKILL_WEEKS - 1)
    ids = await _in_area_ids(session, Posting.first_seen_at >= start, Posting.first_seen_at <= now)
    if not ids:
        return []

    week = cast(func.date_trunc("week", func.timezone("UTC", Posting.first_seen_at)), Date)
    weekly = (
        select(PostingSkill.skill, week.label("week"), func.count().label("postings"))
        .join(Posting, Posting.id == PostingSkill.posting_id)
        .where(_eligible_posting(ids))
        .group_by(PostingSkill.skill, week)
        .cte("weekly_skills")
    )
    top = (
        select(weekly.c.skill)
        .group_by(weekly.c.skill)
        .order_by(func.sum(weekly.c.postings).desc(), weekly.c.skill)
        .limit(_TOP_SKILLS)
        .cte("top_skills")
    )
    profile_bases = select(Profile.base_resume_id).where(Profile.base_resume_id.is_not(None))
    backed = (
        select(ResumeSkill.resume_id)
        .join(Resume, Resume.id == ResumeSkill.resume_id)
        .where(
            ResumeSkill.skill == weekly.c.skill,
            or_(
                ResumeSkill.resume_id.in_(profile_bases),
                Resume.is_default.is_(True) & ~profile_bases.exists(),
            ),
        )
        .exists()
    )
    query = (
        select(weekly.c.skill, weekly.c.week, weekly.c.postings, backed)
        .join(top, top.c.skill == weekly.c.skill)
        .order_by(weekly.c.skill, weekly.c.week)
    )
    return [
        SkillPoint(
            skill=skill,
            week=week_start.isoformat(),
            postings=count,
            backed_by_base_resume=is_backed,
        )
        for skill, week_start, count, is_backed in (await session.execute(query)).tuples()
    ]

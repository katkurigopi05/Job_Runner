"""The assistant.

A chat surface over the owner's own data. Three things about it are deliberate.

**The owner chooses the provider.** Chat
context carries application URLs, profile details, and recruiter
correspondence. This route used to refuse remote providers outright, on the
grounds that §2.8 permits exactly one third-party upload — the tailoring call —
and a chat window is not it.

`ChatRequest.provider` can select a remote model for a question. With no
selection, the assistant uses the Ollama default or the owner's explicit
`LLM_TASK_CHAT=kaggle` setting. A provider failure never changes the route.

Per request rather than per environment, so the choice is visible where it is
made instead of sitting in `.env` where a later reader would not connect it to
recruiter mail leaving the machine. The reply carries `local` and `model`, so
an answer that cost privacy never looks like one that did not.

**It will not answer for the profile.** §2.2 answers are copied verbatim and
never generated. Asked "what should I put for work authorization", the
assistant refuses and points at the profile — the same boundary the router
enforces for form filling, applied to the conversation.

**It is grounded, not freehand.** The model is given the actual counts and the
actual application, and told to say when it does not know. An assistant that
invents an application status is worse than no assistant.

**Questions about postings are answered from retrieved postings.** A question
that asks about jobs or names a company is searched against the open postings
on this machine (`packages/matching/retrieve.py`), and the matches go into the
context with labels the model cites. The reply reports which were cited, read
out of the text rather than taken on the model's word, and how much of the
corpus the search covered — "no Kafka roles" over a sixth of the postings is
not the same answer as over all of them.
"""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from functools import partial
from typing import Any

import structlog
from fastapi import APIRouter
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from apps.api import chat_history, chat_stats, chat_web
from apps.api.chat_applications import OwnCount, own_count_answer, read_own_count
from apps.api.chat_budget import BudgetReport, PromptBudget, pack
from apps.api.chat_facts import (
    ApplicationFact,
    CompanyApplications,
    OwnerFacts,
    asks_for_application_snapshot,
    asks_for_counts,
    count_facts,
    is_self_contained_count,
    render_count,
    render_postings,
    render_totals,
    totals_lines,
)
from apps.api.chat_figures import (
    asks_for_application_rates,
    asks_for_chart,
    chart_reply,
    rates_section,
)
from apps.api.chat_selection import (
    EvidenceItem,
    SelectionResult,
    constrain_selection,
    is_bare_selection,
    parse_selection,
    render_selection,
)
from apps.api.count_reading import needs_reading, read_with_model, sounds_like_a_count
from apps.api.deps import SessionDep
from apps.api.errors import ApiError
from apps.api.protected_questions import (  # noqa: F401
    asks_for_a_protected_answer,
    is_refused,
    names_a_protected_field,
)
from apps.api.provider_errors import (
    PROVIDER_FAILURES,
    ProviderFailure,
    SelectionInsteadOfProse,
    provider_error,
)
from apps.api.routers.chat_evidence import (
    compound_required_evidence,
    skill_lines,
    skills_asked_about,
    unsupported_citations,
)
from apps.worker.crawl_job import request_crawl
from packages.ats.registry import detect_ats
from packages.core import heartbeat
from packages.core.config import Settings, get_settings
from packages.core.enums import ErrorCode
from packages.core.heartbeat import WorkerState
from packages.core.models import Application, Company, InboundMessage, Posting, Profile
from packages.core.notify import ParkReason, asks, needs_owner
from packages.core.schemas import (
    ChatKind,
    ChatPostingShare,
    ChatRelatedRole,
    ChatReply,
    ChatRequest,
    ChatSource,
    WebSource,
)
from packages.core.schemas_graph import GapEvidenceOut
from packages.crawler.discover import slug_from_ats_url
from packages.llm import router as llm_router
from packages.llm.audit import is_local, stays_on_machine
from packages.llm.prompts import CHAT_SELECTION_SYSTEM, CHAT_SYSTEM
from packages.matching import chunk_search, crag
from packages.matching.answer_shape import asked_number, asks_for_words
from packages.matching.gaps import GapReport, asked_and_unmet, skill_label, target_gaps
from packages.matching.graph_questions import TopicUnavailable
from packages.matching.graph_rag import GraphResult, graph_intent, retrieve_graph
from packages.matching.level import LevelCount
from packages.matching.question_words import counts_other_things
from packages.matching.retrieve import (
    DEFAULT_LIMIT,
    Passage,
    Retrieval,
    asks_about_own_applications,
    retrieve,
)
from packages.matching.roles import display_name
from packages.matching.search_count import search_count
from packages.matching.sponsored import SponsorshipCount
from packages.matching.stat_plan import QuestionKind
from packages.matching.stat_question import parse_stat_question
from packages.matching.tiers import RELATED_PREFIX

router = APIRouter(prefix="/chat", tags=["chat"])
log = structlog.get_logger(__name__)

#: How many kinds of title the model is told about by name. A word in 222
#: titles has dozens of kinds; the largest few say what the list is made of.
_KINDS_IN_CONTEXT = 8

#: What answers when the request does not say. Still the local model: widening
#: the ceiling did not move the floor, and the common case must not cost
#: privacy by default.
LOCAL_PROVIDER = "ollama"

#: Providers the assistant accepts by name.
#:
#: `stub` is absent on purpose — canned text presented as an answer about the
#: owner's real applications is exactly the failure StubProvider's marker
#: exists to make visible.
#: `ollama_cloud` is here as a *separate name* from `ollama`, which is the
#: whole mechanism. The refusal below still fires when someone sets
#: `OLLAMA_MODEL` to a `:cloud` tag and asks for the local model, because that
#: is a remote answer wearing a local label. Choosing `ollama_cloud` in the
#: picker is the informed decision §14 asks for, and the reply's `local: false`
#: says so to the UI.
ALLOWED_PROVIDERS = (
    "ollama",
    "gemini",
    "anthropic",
    "openrouter",
    "tokenrouter",
    "ollama_cloud",
    "kaggle",
)

#: Defined in packages/llm/prompts.py — see the note there on versioning.
SYSTEM = CHAT_SYSTEM.text
#: The heading the chat page puts behind a button (`lib/reply-blocks.ts`).
SEARCH_DETAILS = "Search details:"
#: Sent only with an EVIDENCE_SELECTION message (`selected_reply`).
SELECTION_SYSTEM = CHAT_SELECTION_SYSTEM.text


def _one_line(text: object) -> str:
    """Somebody else's text, as one line of the context and never more.

    The context is lines, and some are the app's own: `APPLICATIONS BY
    STATUS:`, `WAITING ON YOU:`, `[P1] …`. A posting's title, a form's
    question and a reply's subject are written by an employer or a sender, and
    one that brings a line break with it writes lines of its own under those,
    in the same voice. The prompt tells the model the context is material and
    not instruction, which is advice. This is the part that is code: whatever
    such text says, it says inside the one line it was given.

    `str.split` with no argument splits on every whitespace character Unicode
    has, the line and paragraph separators among them.
    """
    return " ".join(str(text or "").split())


def _application_fact(application: Application, title: str | None = None) -> ApplicationFact:
    return ApplicationFact(
        title=_one_line(title or application.url),
        url=_one_line(application.url),
        status=application.status,
        failure_reason=application.failure_reason,
        created=application.created_at.isoformat(),
        updated=application.updated_at.isoformat(),
    )


async def _read_context(
    session: SessionDep, application_id: uuid.UUID | None, *, include_mail: bool
) -> OwnerFacts:
    """Facts the model is allowed to speak from.

    `include_mail` gates the recruiter correspondence — the only thing in here
    sourced from the owner's Gmail, and the most sensitive: it is other
    people's writing about the owner, and they did not choose a provider.
    Always true for the local model, and for a remote one only when the owner
    turned it on for that question.
    """
    # By reason as well as status: `failed: 4` cannot say that three of them
    # are blocked forms waiting to be finished by hand, and "what needs me?"
    # answered "1 needs review" on the owner's database while they were.
    rows = (
        await session.execute(
            select(Application.status, Application.failure_reason, func.count()).group_by(
                Application.status, Application.failure_reason
            )
        )
    ).all()
    counts: dict[str, int] = {}
    parked: dict[ParkReason, int] = {}
    for status, failure_reason, count in rows:
        counts[status] = counts.get(status, 0) + count
        if (reason := needs_owner(status, failure_reason)) is not None:
            parked[reason] = parked.get(reason, 0) + count
    tally = [f"  {status}: {count}" for status, count in sorted(counts.items())]
    waiting = [f"  {r.value}: {parked[r]} ({asks(r)})" for r in ParkReason if r in parked]
    lines = [
        "APPLICATIONS BY STATUS:",
        *(tally or ["  none yet"]),
        "WAITING ON YOU:",
        # The same applications, listed again by what they need. Handed both
        # lists bare, the local model answered "one needs your review.
        # Additionally, there is one in the review category": one application.
        *(
            ["  (already counted above: these say which of them need you, not more applications)"]
            if waiting
            else []
        ),
        *(waiting or ["  nothing"]),
    ]

    profiles = list((await session.scalars(select(Profile))).all())
    if profiles:
        lines.append("PROFILES:")
        for profile in profiles:
            lines.append(
                f"  {profile.label}: location={profile.location or 'unset'}, "
                f"auto_submit={profile.auto_submit}, min_match_score={profile.min_match_score}"
            )

    selected_application = None
    if application_id is not None:
        application = await session.get(Application, application_id)
        if application is None:
            raise ApiError(ErrorCode.NOT_FOUND, "application not found")
        selected_application = _application_fact(application)

        lines += [
            "THE APPLICATION BEING ASKED ABOUT:",
            f"  url: {_one_line(application.url)}",
            f"  status: {application.status}",
            f"  ats: {application.ats or 'unknown'}",
            f"  outcome: {application.outcome or 'nothing back yet'}",
        ]

        review = application.review_json or {}
        unanswered = review.get("unanswered") or []
        if unanswered:
            lines.append("  questions it is parked on:")
            lines += [f"    - {_one_line(q.get('question'))}" for q in unanswered]

        if include_mail:
            messages = list(
                (
                    await session.scalars(
                        select(InboundMessage)
                        .where(InboundMessage.application_id == application_id)
                        .order_by(InboundMessage.at.desc())
                        .limit(3)
                    )
                ).all()
            )
            if messages:
                lines.append("  recent replies:")
                lines += [
                    f"    - {_one_line(m.from_addr)}: {_one_line(m.subject) or '(no subject)'}"
                    for m in messages
                ]
        else:
            # Said rather than silently omitted. The model is told to answer
            # from what it was handed and to say when it does not know — an
            # absent section would read as "no replies have arrived", which is
            # a different and wrong answer.
            lines.append("  recent replies: withheld — not shared with a remote model")

    return OwnerFacts(
        context="\n".join(lines),
        statuses=tuple(sorted(counts.items())),
        waiting=tuple((reason, parked[reason]) for reason in ParkReason if reason in parked),
        application=selected_application,
    )


async def _context(
    session: SessionDep, application_id: uuid.UUID | None, *, include_mail: bool
) -> str:
    """Text projection retained for context inspection and callers."""
    return (await _read_context(session, application_id, include_mail=include_mail)).context


async def _company_application_facts(
    session: AsyncSession, companies: tuple[str, ...]
) -> tuple[CompanyApplications, ...]:
    """Application facts for named employers, including unlinked board URLs.

    A linked posting is authoritative. Only an application with no posting
    may fall back to its URL's ATS and exact registry board slug.
    """
    employers = list(
        (await session.scalars(select(Company).where(Company.name.in_(companies)))).all()
    )
    rows = (
        await session.execute(
            select(Application, Posting.title, Posting.company_id)
            .outerjoin(Posting, Application.posting_id == Posting.id)
            .where(
                or_(
                    Posting.company_id.in_([c.id for c in employers]),
                    Application.posting_id.is_(None),
                )
            )
            .order_by(Application.created_at, Application.id)
        )
    ).all()
    facts = []
    for company in employers:
        slug = company.slug or slug_from_ats_url((company.careers_url or "").rstrip("/") + "/")
        matched = [
            (application, title)
            for application, title, company_id in rows
            if company_id == company.id
            or (
                application.posting_id is None
                and slug is not None
                and detect_ats(application.url) == company.ats_type
                and (slug_from_ats_url(application.url) or "").casefold() == slug.casefold()
            )
        ]
        facts.append(
            CompanyApplications(
                name=_one_line(company.name),
                applications=tuple(
                    _application_fact(application, title) for application, title in matched
                ),
            )
        )
    return tuple(facts)


async def _company_applications(session: AsyncSession, companies: tuple[str, ...]) -> str:
    """Company-specific context from the same typed records as fixed answers."""
    return "\n".join(
        fact.context() for fact in await _company_application_facts(session, companies)
    )


#: Questions about what the owner is missing. Only these get the résumé-derived
#: section: elsewhere it is noise, and for a remote provider it is the owner's
#: skill list sent for no reason.
_ASKS_ABOUT_GAPS = re.compile(
    r"\b(?:lag(?:ging)?|lack(?:s|ing)?|missing|gaps?|weak(?:ness(?:es)?)?|improve|upskill"
    r"|learn|résumés?|resumes?|cv|skills?|strengths?|qualif\w*)\b",
    re.IGNORECASE,
)

#: What makes one of those words a question about the owner: the first
#: person, or their résumé. "me" is left out, as it is for protected answers
#: below, and for the same sentence: "show me".
_ABOUT_THE_OWNER = re.compile(
    r"\b(?:i|i'm|im|i've|ive|my|mine|myself|we|our|résumés?|resumes?|cv)\b", re.IGNORECASE
)

#: And what makes it one about postings instead.
_ABOUT_POSTINGS = re.compile(
    r"\b(?:jobs?|roles?|postings?|positions?|openings?|vacanc(?:y|ies)|listings?"
    r"|employers?|compan(?:y|ies))\b",
    re.IGNORECASE,
)

#: Enough of each list to answer from, not a dump of the vocabulary.
_GAPS_SHOWN = 12
_COVERED_SHOWN = 8


#: Politeness and filler a command may open with: "can you run the crawler?".
_POLITE = r"(?:(?:please|pls|hey|ok|okay|go|now|can you|could you|would you|will you)\s+)*"

#: An instruction to look for new postings, as the owner phrases it. Anchored to
#: the start and to an imperative verb, so a question *about* jobs ("Which new
#: jobs mention Kafka?") or about the crawler ("Did the crawler run?") is never
#: read as one — those are searched or answered, not acted on.
_CRAWL_COMMAND = re.compile(
    rf"^\s*{_POLITE}(?:"
    r"(?:run|start|kick\s*off|trigger|launch|begin)\s+(?:the\s+|a\s+|another\s+|new\s+)?"
    r"(?:job\s+)?crawl(?:er|ing)?\b"
    r"|crawl(?:er)?(?:\s+(?:now|again|jobs|postings|the\s+registry))*\s*[.!?]*\s*$"
    r"|(?:find|fetch|get|pull|grab|look\s+for|check\s+for|search\s+for|scan\s+for)\s+"
    r"(?:some\s+|any\s+|me\s+|the\s+)?(?:new|fresh|latest)\s+"
    r"(?:jobs?|postings?|roles?|openings?|listings?)\b"
    r"|(?:refresh|update|reload|sync)\s+(?:the\s+|my\s+)?"
    r"(?:jobs?|postings?|feed|listings?|job\s+board)\b"
    r")",
    re.IGNORECASE,
)


def asks_to_crawl(message: str) -> bool:
    return bool(_CRAWL_COMMAND.search(message))


async def _start_crawl(session: SessionDep) -> ChatReply:
    """Queue a crawl through `request_crawl` and say plainly what happens next.

    No model: a command is not a question, and nothing about it needs leaving
    the machine. Whether a worker is alive is in the reply, because a crawl
    queued with nobody to run it looks exactly like a registry with nothing new.
    """
    requested = await request_crawl(session, trigger="manual")
    await session.commit()
    alive = any(w.state is WorkerState.ALIVE for w in await heartbeat.workers(session))
    if requested.queued is None:
        reply = "A crawl is already queued or running, so I did not start another." + (
            " New postings reach your feed as the worker gets through the registry."
            if alive
            else " No worker is running to do it, though: start one with `make worker`."
        )
    elif alive:
        reply = (
            "Crawl started. The worker is running and polls each company's board within "
            "its rate limits, so new postings reach your feed over the next few minutes; "
            "matching runs when the sweep finishes."
        )
    else:
        reply = (
            "Crawl queued, but no worker is running, so nothing happens until you start "
            "one with `make worker`."
        )
    return ChatReply(reply=reply, provider="crawler", grounded=True, local=True, shared_mail=False)


def asks_about_gaps(question: str) -> bool:
    """Whether the owner is asking what they themselves are missing.

    One of the gap words, and the question is about the owner or about no
    posting at all. The words alone were the whole test, and "skills",
    "learn", "improve" and "missing" are in questions about postings too:
    "Which jobs require Python skills?" put the owner's résumé skills in the
    context, and sent them to a remote provider when one was picked, for a
    question that was not about the owner.
    """
    if not _ASKS_ABOUT_GAPS.search(question):
        return False
    return bool(_ABOUT_THE_OWNER.search(question)) or not _ABOUT_POSTINGS.search(question)


def _gaps_section(report: GapReport) -> str:
    """The owner's skills against what their top matches ask for.

    Skill names and counts only. The résumé text stays on this machine: this
    context can go to a remote provider, and §2.8 permits one résumé upload —
    tailoring — which a chat question is not.
    """
    if not report.resumes:
        return "SKILL GAPS: no résumé uploaded, so there is nothing to compare against"
    lines = ["YOUR RÉSUMÉS — the skills read from each (their text is not included):"]
    for resume in report.resumes:
        labels = sorted((skill_label(k) for k in resume.skills), key=str.lower)
        lines.append(f"  {resume.label}: {', '.join(labels) or 'no skills recognised'}")
    total = report.read + report.unread
    if not total:
        lines.append("SKILL GAPS: no open matches yet to compare against")
        return "\n".join(lines)
    # What it was counted over, in the heading, with the two larger numbers
    # it is not a count of. Handed "required by 12" under "searched 11,147
    # postings", a model said twelve of eleven thousand.
    lines.append(
        f"SKILL GAPS — what your top {total} open match{'' if total == 1 else 'es'} "
        f"ask{'s' if total == 1 else ''} for, read from each posting's requirements. "
        f"Counted over those {total} only: the best-scoring of the {report.matched} open "
        f"postings matched to you, not all {report.open_postings} open postings:"
    )
    if report.unread:
        lines.append(f"  {report.unread} have no requirements read yet and are not counted")
    lines.append("  not on any résumé:")
    lines += [
        f'    {d.label}: required by {d.required}, preferred by {d.preferred} — e.g. "{d.example}"'
        for d in report.missing[:_GAPS_SHOWN]
    ] or ["    nothing — every skill they ask for is on a résumé"]
    lines.append("  already on a résumé:")
    lines += [
        f"    {d.label}: required by {d.required}, preferred by {d.preferred}"
        f" — on {', '.join(d.on_resumes)}"
        for d in report.covered[:_COVERED_SHOWN]
    ] or ["    none of them"]
    return "\n".join(lines)


@dataclass(frozen=True)
class _PostingGaps:
    #: Per retrieved posting: what it asks for, and what no résumé lists.
    lines: dict[uuid.UUID, str]
    #: The same, counted across all of them, for the top of the section.
    across: str | None


async def _requirements_of(
    session: AsyncSession, found: Retrieval
) -> dict[uuid.UUID, dict[str, Any] | None]:
    """Current requirements for supplied postings, refreshed in memory when stale.

    Only stale or missing selected readings need their raw descriptions. The
    stored extraction stays unchanged; missing source text remains unknown.
    """
    if not found.passages:
        return {}

    from packages.matching.requirements import EXTRACTOR_VERSION, extract

    rows = await session.execute(
        select(Posting.id, Posting.requirements_json, Posting.requirements_version).where(
            Posting.id.in_([passage.posting_id for passage in found.passages])
        )
    )
    readings: dict[uuid.UUID, dict[str, Any] | None] = {}
    stale: list[uuid.UUID] = []
    for posting_id, requirements, version in rows.all():
        if requirements is not None and version == EXTRACTOR_VERSION:
            readings[posting_id] = requirements
        else:
            readings[posting_id] = None
            stale.append(posting_id)
    if stale:
        descriptions = await session.execute(
            select(Posting.id, Posting.description_raw).where(Posting.id.in_(stale))
        )
        for posting_id, description in descriptions.all():
            if description and description.strip():
                readings[posting_id] = extract(description).as_json()
    return readings


def _unmet_by_posting(
    found: Retrieval, report: GapReport, requirements_by_id: dict[uuid.UUID, dict[str, Any] | None]
) -> _PostingGaps:
    """What the retrieved postings ask for that no résumé lists, each and together.

    The together half exists because of a measured loss. Asked "What am I
    missing for Kafka jobs?" on 2026-10-04, a LangGraph agent searched and then
    built "Terraform: missing in the Faire, New Relic and Anthropic postings"
    itself, in three model calls; this route had every per-posting line in its
    context and answered from the feed-wide table. The summary is a count, so
    it is computed here and put first.
    """
    if not found.passages or not report.resumes:
        return _PostingGaps({}, None)
    have = frozenset().union(*(resume.skills for resume in report.resumes))
    lines: dict[uuid.UUID, str] = {}
    where: dict[str, list[str]] = {}
    for passage in found.passages:
        requirements = requirements_by_id.get(passage.posting_id)
        if requirements is None:
            lines[passage.posting_id] = "requirements: not read yet"
            continue
        asked, unmet = asked_and_unmet(requirements, have)
        lines[passage.posting_id] = (
            f"asks for: {', '.join(asked) or 'no skills it names as required or preferred'}\n"
            f"       not on your résumés: {', '.join(unmet) or 'nothing it asks for'}"
        )
        for label in unmet:
            where.setdefault(label, []).append(passage.label)
    ranked = sorted(where, key=lambda label: (-len(where[label]), label.lower()))
    across = "  across these postings, asked for and on none of your résumés: " + (
        ", ".join(f"{label} ({', '.join(where[label])})" for label in ranked)
        or "nothing — every skill they ask for is on a résumé"
    )
    return _PostingGaps(lines, across)


def _beyond_the_role_line(found: Retrieval, count: int) -> str:
    """How many of a role's postings say what else the question asked.

    They are listed first and the rest of the role after them (`tiers.py`),
    so the count is what keeps "614 software engineer postings" from being
    read as 614 in AI.
    """
    words = " ".join(f'"{word}"' for word in found.beyond_role)
    said = found.beyond_in_title + (found.beyond_mentioned or 0)
    where = (
        "in the title or the description"
        if found.beyond_mentioned is not None
        else ("in the title")
    )
    if not said:
        return (
            f"  asked for beyond the role: {words}. None of the {count} says it {where}, so "
            "below are the closest of the role. Say that none says it."
        )
    parts = [f"{found.beyond_in_title} have {words} in the title"]
    if found.beyond_mentioned:
        parts.append(f"{found.beyond_mentioned} more mention it in the description")
    return (
        f"  asked for beyond the role: {words}. Of the {count}, {' and '.join(parts)}; the "
        f"postings below are from these. The other {count - said} do not say it {where}, and "
        "the owner sees them listed after, closest first. Give both numbers, and do not count "
        f"the other {count - said} as having {words}."
    )


def _level_lines(count: LevelCount) -> list[str]:
    """How the postings found stand against the level asked, as the model is told it.

    The count of what was left out is the point. Half the titles in the
    owner's area name no level, so "23 senior data engineer postings" is true
    only beside "17 more name no level", and which of the two the owner sees
    listed is their setting (`CHAT_ALLOW_UNKNOWN_SENIORITY`). Either way the
    model is told that a title which does not say is not known to be that
    level: handed a list after a question about senior jobs, it will otherwise
    call them all senior.
    """
    total = count.at_level + count.unknown + count.other
    if not (count.unknown or count.other):
        return [f"  level asked for: {count.said}. All {total} found are at that level by title."]
    lines = [
        f"  level asked for: {count.said}. Of the {total} found, {count.at_level} at that "
        f"level by title, {count.unknown} naming no level, {count.other} naming another level.",
        "  A title that names another level is never listed.",
    ]
    if not count.unknown:
        return lines
    if count.unknown_listed:
        lines.append(
            "  The ones naming no level are listed after the ones at that level: "
            f"do not call one {count.said}, say its title names no level."
        )
    else:
        lines.append(
            "  The ones naming no level are not listed. Say how many there are: "
            f"a title that does not say is not known to be {count.said}."
        )
    return lines


def _sponsorship_lines(count: SponsorshipCount) -> list[str]:
    """What the postings asked about state on sponsorship, as the model is told it.

    All three numbers, because the true answer is often the short one: "one
    of four states that it sponsors, and one states that it does not". And the
    instruction that goes with them: a posting that does not say has not said
    yes (§16, §18), and a model handed a list of jobs after a question about
    sponsorship will otherwise call them all sponsoring.
    """

    def said(number: int, one: str, many: str) -> str:
        return f"{number} {one if number == 1 else many}"

    total = count.offered + count.refused + count.unstated
    quiet = (
        said(count.unstated, "mentions it without saying", "mention it without saying")
        if count.mentions_only
        else said(count.unstated, "does not say", "do not say")
    )
    lines = [
        f"  sponsorship: asked for. Of the {total} {count.over}, "
        + said(count.offered, "states that it sponsors", "state that they sponsor")
        + ", "
        + said(count.refused, "states that it does not", "state that they do not")
        + f", {quiet}.",
        "  Only the ones that state they sponsor are listed below. A posting that does not "
        "say may or may not sponsor: never present one as sponsoring.",
    ]
    if count.mentions_only:
        lines.append("  Every other open posting says nothing about sponsorship.")
    if not count.offered:
        lines.append("  None states that it sponsors: say so, and give the numbers above.")
    return lines


def _postings_section(
    found: Retrieval,
    gaps: _PostingGaps | None = None,
    evidence: dict[uuid.UUID, list[str]] | None = None,
    *,
    excerpt_labels: frozenset[str] | None = None,
) -> str:
    """The retrieved postings, labelled for citation, with the search's reach.

    Coverage comes first and is stated even when nothing was found, because
    the model is told to say how much was searched — it cannot say a number it
    was never given.

    A question that is not about postings says so rather than omitting the
    section, for the reason the withheld mail does: an absent section reads as
    "no postings matched", which is a different answer.
    """
    if not found.attempted:
        if found.totals is not None:
            # "How many jobs are there?" names nothing, and the number is known.
            lines = totals_lines(found)
            return "OPEN POSTINGS: " + lines[0] + "".join(f"\n  {line}" for line in lines[1:])
        if found.unnamed:
            # Nothing was looked for, which is not the same as nothing being
            # there. The owner can be told what to add.
            return (
                "POSTINGS: not searched — the question names no role, skill, company or "
                "place to look for. Say so if asked which jobs, and ask what to look for."
            )
        return "POSTINGS: not searched — the question does not ask about jobs or a company"
    total = found.searched + found.unsearchable
    lines = [f"POSTINGS: searched {found.searched} of {total} open postings"]
    if found.unsearchable:
        lines[0] += f" ({found.unsearchable} are not searchable yet)"
    if found.qwen_searched is not None and found.qwen_only:
        lines.append(
            f"  vector coverage — Qwen3-Embedding-4B only: {found.qwen_searched} open postings; "
            f"{found.qwen_uncovered} have no Qwen vectors yet, so keywords can find them "
            "but nothing ranked them by meaning"
        )
    elif found.qwen_searched is not None:
        lines.append(
            f"  vector coverage — Qwen3-Embedding-4B: {found.qwen_searched} open postings; "
            f"keyword matching: {found.lexical_fallback_searched} without Qwen vectors"
        )
    if fallback := chunk_search.notice(found.embedding_fallback):
        lines.append("  " + fallback + ". Repeat this search limitation in the answer.")
    if found.share is not None:
        share = found.share
        percent = (
            f"{share.percentage:.2f}%"
            if share.percentage is not None
            else "percentage undefined because there are no open postings"
        )
        lines.append(
            f"  computed posting share: {share.matching} of {share.open_total} open postings "
            f"in {share.scope} ({percent}). Repeat this computed share and its denominator; "
            "it is not a résumé match score."
        )
    elif found.share_requested:
        lines.append(
            "  percentage unavailable: this compound search has no complete matching total. "
            "Do not derive a percentage from the ranked sample or the unfiltered role count."
        )
    # Stated whenever it applies, and what it left out with it: "nothing at
    # Faculty" and "nothing at Faculty where you search" are different answers.
    if found.area:
        lines.append(
            f"  search area: {found.area}"
            + (
                f"; {found.outside_area} matching posting"
                f"{'' if found.outside_area == 1 else 's'} " + "outside it left out"
                if found.outside_area
                else ""
            )
        )
    elif found.area_waived:
        lines.append("  search area: not applied, the question names a place outside it")
    if found.place_total is not None:
        reach = "" if found.place_counts_complete else " among retrieved candidates"
        lines.append(
            f"  place filter applied — in {found.place_scope}: {found.place_total}{reach}; "
            f"{found.search_area_total} matching postings in your search area{reach} "
            "before this filter."
        )
        lines.append(
            f"  {found.remote_or_unplaced_not_listed} remote or unplaced roles "
            "in your search area are not listed "
            f"because they do not establish {found.place_office}{reach}."
        )
    if found.work_mode:
        lines.append(
            "Work mode filter: remote-work evidence is required; "
            "eligibility conditions still apply."
        )
    if found.required_skill is not None:
        lines.append(found.required_skill.in_words())
    # With a level asked, the totals below count the postings listed for it,
    # and the level line after them says how many were not.
    listed_at_level = (
        ""
        if found.level is None
        else (
            " and is listed for the level asked"
            if (found.role_total or found.title_total or 0) == 1
            else " and are listed for the level asked"
        )
    )
    if found.roles:
        # The model sees the closest few. Without the count it cannot say
        # there are more, and three shown out of sixty-one read as "three".
        count = found.role_total or 0
        breakdown = ", ".join(f"{number} {_one_line(kind)}" for kind, number in found.kinds)
        lines.append(
            f"  role asked for: {' or '.join(found.roles)}. {count} open posting"
            f"{'' if count == 1 else 's'} in the search area "
            f"{'has' if count == 1 else 'have'} such a title{listed_at_level}"
            + (f" ({breakdown})" if len(found.kinds) > 1 else "")
            + f"; the closest {len(found.passages)} are below and the owner sees the rest "
            "listed by kind under your answer. Say how many there are of each kind."
        )
        if found.beyond_role:
            lines.append(_beyond_the_role_line(found, count))
    if found.title_words:
        # Searched by title because every word asked for is in most
        # descriptions. The model sees five; the count is what stops "five"
        # being read as "all", and the kinds are what the list is sorted by.
        count = found.title_total or 0
        words = " and ".join(f'"{word}"' for word in found.title_words)
        shown = found.kinds[:_KINDS_IN_CONTEXT]
        breakdown = ", ".join(f"{number} {_one_line(kind)}" for kind, number in shown)
        if len(found.kinds) > len(shown):
            breakdown += f", and {len(found.kinds) - len(shown)} more kinds"
        lines.append(
            f"  titles searched: {count} open posting{'' if count == 1 else 's'} in the search "
            f"area {'has' if count == 1 else 'have'} {words} in the title{listed_at_level}"
            + (f" ({breakdown})" if len(found.kinds) > 1 else "")
            + f"; the closest {len(found.passages)} are below and the owner sees the rest "
            "listed by kind under your answer. Say how many there are and name the main kinds."
        )
        if found.related_total:
            # Listed after the titles with the word, and never handed over:
            # they do not say it, so nothing below may be cited for it.
            related = [
                f"{number} {_one_line(kind.removeprefix(RELATED_PREFIX))}"
                for kind, number in found.kinds
                if kind.startswith(RELATED_PREFIX)
            ]
            lines.append(
                f"  related: {found.related_total} more open posting"
                f"{'' if found.related_total == 1 else 's'} of a role named with {words} "
                f"({', '.join(related)}) do not have it in the title. The owner sees them "
                "listed after the others; none is below. Say they are listed, and do not count "
                f"them among the postings with {words} in the title."
            )
    if found.not_hiring:
        # The question says a word that is also a company's name, and that
        # company has nothing open. The word was searched for, in case a tool
        # was meant; the owner may have meant the employer, so this says so.
        one = len(found.not_hiring) == 1
        lines.append(
            f"  {', '.join(map(_one_line, found.not_hiring))} {'is' if one else 'are'} also "
            f"{'a company' if one else 'companies'} on the owner's list, with no open postings"
            f"{'' if one else ' each'}. What was searched for is the word, in every "
            "employer's postings."
        )
    if not found.passages:
        within = " in the search area" if found.outside_area else ""
        lines.append(
            f"  none in {found.place_scope}"
            if found.place_total is not None
            else (
                f"  no open postings at {', '.join(map(_one_line, found.companies))}{within}"
                if found.companies
                else (
                    "  none in the search area"
                    if found.outside_area
                    else "  none shared anything with this question"
                )
            )
        )
    if found.level is not None:
        lines += _level_lines(found.level)
    if found.sponsorship is not None:
        lines += _sponsorship_lines(found.sponsorship)
    if not (found.roles or found.title_words or found.sponsorship):
        # Totals use the same area rule as ranking. The displayed list stays
        # separate: experimental semantic candidates need not say the term.
        if found.match_total is not None:
            scope = (
                f"in {found.place_scope}"
                if found.place_total is not None
                else "in the search area"
                if found.area
                else "with search-area filtering not applied"
            )
            if found.matched_term is not None:
                lines.append(
                    f"  counted matches: {found.match_total} postings "
                    f"at {found.company_total} companies that say {_one_line(found.matched_term)} "
                    f"{scope}. These count mentions, not requirements."
                )
            else:
                employers = ", ".join(map(_one_line, found.companies))
                lines.append(
                    f"  counted matches: {employers}'s {found.match_total} open postings {scope}."
                )
            lines.append(
                f"  below: the closest {len(found.passages)} retrieved postings. "
                "Required/preferred evidence covers only these supplied postings; "
                "do not describe the whole count as requiring a skill."
            )
        elif found.passages:
            # Other searches still have a capped pool, never a known total.
            lines.append(
                f"  below: the closest {len(found.passages)} of those found. More may match, "
                "and how many do is not known: give no total."
            )
    if gaps is not None and gaps.across:
        lines.append(gaps.across)
    if found.job_total is not None and found.listing_total is not None:
        lines.append(
            f"  presentation: {found.job_total} jobs "
            f"({found.listing_total} listings) in the returned list."
        )
    for passage in found.passages:
        # An employer's words, each kept to the line it is given (`_one_line`).
        where = " — ".join(_one_line(part) for part in (passage.company, passage.location) if part)
        lines.append(
            f"  [{passage.label}] {_one_line(passage.title)}" + (f" — {where}" if where else "")
        )
        if passage.listing_count > 1:
            lines.append(
                f"       listed {passage.listing_count} times: "
                + "; ".join(map(_one_line, passage.locations))
            )
        if passage.application_status:
            lines.append(f"       you applied: {passage.application_status}")
        lines.append(
            f"       excerpt: {passage.excerpt}"
            if excerpt_labels is None or passage.label in excerpt_labels
            else "       excerpt: withheld to fit the context budget"
        )
        # Under the excerpt, which shows the word and not how it is asked for.
        lines += [
            f"       {_one_line(line)}" for line in (evidence or {}).get(passage.posting_id, [])
        ]
        if gaps is not None and passage.posting_id in gaps.lines:
            lines.append(f"       {gaps.lines[passage.posting_id]}")
    return "\n".join(lines)


def selection_prompt(
    question: str,
    found: Retrieval,
    evidence: tuple[EvidenceItem, ...],
    earlier: tuple[Passage, ...] = (),
    excerpt_labels: frozenset[str] | None = None,
    *,
    gaps: _PostingGaps | None = None,
    skills: dict[uuid.UUID, list[str]] | None = None,
) -> str:
    """What the model that selects evidence is sent, live and in a replay."""
    allowed = [item for item in evidence if excerpt_labels is None or item.id in excerpt_labels]
    context = _postings_section(found, gaps, skills, excerpt_labels=excerpt_labels)
    if earlier:
        context += "\n" + chat_history.postings_section(
            tuple(p for p in earlier if excerpt_labels is None or p.label in excerpt_labels)
        )
    return (
        "EVIDENCE_SELECTION\nCONTEXT:\n"
        + context
        + "\n"
        + json.dumps(
            {
                "question": question,
                "evidence": [
                    {"id": item.id, "source_label": item.source_label} for item in allowed
                ],
            },
            ensure_ascii=False,
        )
    )


#: Square brackets, and the lenticular 【】 some models cite with — Nemotron on
#: OpenRouter wrote 【P1】, and a citation the parser cannot see is shown as
#: one the answer did not use.
_BRACKETED = re.compile(r"\[([^\]]*)\]|【([^】]*)】")
#: A label opening a line, optionally as a list item or in bold, then a colon
#: or a dash: "- P1: Waymo …". Nemotron listed every RAG posting this way, with
#: a quote from each, and none of them counted.
_LIST_LABEL = re.compile(r"^[ \t]*(?:[-*•]|\d+[.)])?[ \t]*\**P(\d+)\**[ \t]*[:–—-]", re.MULTILINE)
#: Round brackets holding labels and nothing else: "(P1)", "(P2, P4)". Qwen3
#: 8B on this machine cites this way, and an answer resting on four postings
#: had all five filed under "not cited". Not "(the P2 band)": that is prose.
_ROUND = re.compile(r"\(\s*(P\d+(?:\s*,\s*P\d+)*)\s*\)")
_LABEL = re.compile(r"\bP(\d+)\b")


def cited_labels(reply: str) -> set[str]:
    """Labels the reply cites, in any of the shapes a model writes them.

    "[P1]", "[P1][P3]" and "[P1, P3]" all occur, "(P1)" from the local model,
    and "- P1: …" opening a list line. Otherwise a bare "P1" does not count:
    it can be a salary band or a priority, and reporting it as a citation
    would mark a source as evidence the answer never used.
    """
    bracketed = {
        f"P{number}"
        for groups in _BRACKETED.findall(reply)
        for group in groups
        for number in _LABEL.findall(group)
    }
    rounded = {f"P{number}" for group in _ROUND.findall(reply) for number in _LABEL.findall(group)}
    return bracketed | rounded | {f"P{number}" for number in _LIST_LABEL.findall(reply)}


# The assistant answers from context it was handed and is told to say
# when it does not know. Inventing an application status is the exact
# failure §14 names, so this is the low end deliberately.
ANSWER_TOKENS = 600
ANSWER_TEMPERATURE = 0.2

#: Postings Kaggle's model is shown with an excerpt, where every other model
#: is shown `retrieve.DEFAULT_LIMIT` (five). Five is the local model's window:
#: Ollama runs at OLLAMA_NUM_CTX=4096, and its prompt must not grow. Kaggle's
#: model reads 131,072 tokens, and on the assistant benchmark three of its
#: misses (#252, #253, #257) were postings ranked just past the five. Where
#: keywords decide (all 50 A1 questions), the ranking, the counts and the list
#: under the answer do not change: the same postings in the same order, ten
#: more of them shown and labelled, ten fewer listed after them
#: (`.claude/rules/assistant-search.md`, §22). Where vectors answer alone (no
#: distinguishing term), the limit is also the candidate window, so fifteen
#: candidates are read and counted there instead of five (codex-1, 2026-12-14).
KAGGLE_PASSAGES = 15


def passages_for(selected: str) -> int:
    """How many postings the model that answers is shown: fifteen for Kaggle, else five."""
    return KAGGLE_PASSAGES if selected == "kaggle" else DEFAULT_LIMIT


@dataclass(frozen=True)
class Ready:
    """A question with its context read. All that is left is to ask a model."""

    selected: str
    #: What actually went into the context, which is not always what was asked.
    include_mail: bool
    prompt: str
    found: Retrieval
    #: How many postings the skill-gap table was counted over, when there was one.
    gap_counted: int | None = None
    #: What of the conversation went with the question, and the postings its
    #: earlier answers cited, read again.
    remembered: chat_history.Remembered = chat_history.Remembered()
    earlier: tuple[Passage, ...] = ()
    #: Mail is only read for an application.
    mail_in_context: bool = False
    #: Only explicit evaluation callers opt into packing; live routes leave it off.
    budget: BudgetReport | None = None
    #: Rendered by code from scoped facts; no provider is needed for this answer.
    factual_answer: str | None = None
    #: A posting answer accepts only allowed source IDs, never model prose.
    selection_evidence: tuple[EvidenceItem, ...] | None = None
    selection_summary: str = ""
    #: The found jobs' own text by label, for the sentence written on each
    #: chosen one (`chat_prose.py`). Empty where no sentence is asked for.
    job_texts: Mapping[str, str] = field(default_factory=dict)
    question: str = ""
    #: Keep the same privacy-wrapped provider and pinned model across tool and answer rounds.
    selection_provider: Any | None = None
    selection_model: str | None = None
    graph_result: GraphResult | None = None
    prose_budget: PromptBudget | None = None
    web_sources: tuple[WebSource, ...] = ()
    web_notice: str | None = None


async def prepare(
    body: ChatRequest, session: AsyncSession, *, context_budget: PromptBudget | None = None
) -> ChatReply | Ready:
    """Prepare context and any live graph checks for both routes.

    The refusals and the crawl command answer here, with no model. Anything
    else comes back with its context built and nothing left to read from the
    database. Kaggle graph questions first use a bounded MCP tool-planning
    round; that same provider is retained for the final evidence selection.
    """
    question = body.message.strip()
    if not question:
        raise ApiError(ErrorCode.INVALID_REQUEST, "message is empty")

    # §2.2, applied to the conversation rather than to a form field. Refused
    # here rather than left to the system prompt, because a prompt is a request
    # and this is a rule.
    if is_refused(question):
        return ChatReply(
            reply=(
                "I do not draft answers for work authorization, sponsorship, employment "
                "history, or salary. Those are copied from your profile word for word, "
                "because a wrong answer on a real application has legal consequences. "
                "Set them on the profile page and the agent will use them exactly."
            ),
            provider="refused",
            grounded=False,
        )

    web_postings = chat_web.requests_web_postings(question)
    # "run crawler", "find new jobs": a command, acted on in code before any
    # provider is chosen, so it reaches no model whichever one is selected.
    if not web_postings and asks_to_crawl(question):
        return await _start_crawl(session)

    # "chart my applications by status": drawn from the database in code. A
    # model may repeat numbers and may derive none, so it is not asked to
    # draw any (`apps/api/chat_figures.py`).
    if not web_postings and asks_for_chart(question):
        return await chart_reply(session, question)

    settings = get_settings()
    selected = (body.provider or settings.llm_task_chat).strip().lower()
    lexical_only = settings.llm_task_chat == selected == "kaggle"
    if selected not in ALLOWED_PROVIDERS:
        raise ApiError(
            ErrorCode.INVALID_REQUEST,
            f"unknown chat provider {selected!r}; expected one of {', '.join(ALLOWED_PROVIDERS)}",
        )

    if access := chat_web.access_answer(question, selected, body.web_search):
        return ChatReply(reply=access, provider="facts", grounded=True, shared_mail=False)

    if web_postings:
        return await chat_web.posting_reply(session, question, selected, body.web_search)

    about_jobs = (
        body.application_id is None
        and not asks_about_own_applications(question)
        and not asks_for_application_rates(question)
    )
    posting_question = about_jobs and not asks_about_gaps(question)

    # The owner's own applications, whatever was talked about before.
    if body.application_id is None and (own_count := read_own_count(question)):
        return ChatReply(
            reply=await own_count_answer(session, own_count),
            provider="facts",
            grounded=True,
            shared_mail=False,
        )

    if (
        body.application_id is None
        and asks_about_own_applications(question)
        and not asks_for_application_rates(question)
        and sounds_like_a_count(question)
    ):
        read_by_model = await _count_read_by_model(session, body, question, selected, is_own=True)
        if read_by_model is not None:
            return read_by_model

    retrieval_question = question
    if body.application_id is not None:
        # An application is open beside the chat. A question that names its own
        # postings is still about the database; one that says "it" is not.
        plan = parse_stat_question(question)
        if plan and plan.kind not in (QuestionKind.UNCLEAR, QuestionKind.UNREAD):
            return await chat_stats.stat_reply(session, plan)
    if about_jobs:
        asked_before = [turn.question for turn in body.history]
        plan = parse_stat_question(question, asked_before)
        # "Of those" after a question the reader cannot count: the postings that
        # answer cited are still there, and they are what "those" means.
        about_cited = bool(
            plan and plan.kind is QuestionKind.UNCLEAR and body.history and body.history[-1].cited
        )
        # "one line each" is how to answer. Nobody asked for a number there, so
        # a count that cannot be read is not what stands in the way.
        wants_words = _writes_sentences(selected, question) and not asks_for_counts(question)
        unread = plan is None or plan.kind in (QuestionKind.UNCLEAR, QuestionKind.UNREAD)
        if about_cited or (wants_words and unread):
            plan = None
        by_rules = (
            about_cited
            or (wants_words and unread)
            or not posting_question
            or (plan is None and search_count(question, is_plain=True))
        )
        if not by_rules and (
            needs_reading(question, plan, asked_before)
            or await chat_stats.names_nothing_here(session, question, plan, asked_before)
        ):
            in_code = search_count(question)
            read_by_model = await _count_read_by_model(
                session,
                body,
                question,
                selected,
                has_answer=bool(plan and plan.requests)
                or bool(in_code and is_self_contained_count(in_code)),
            )
            if read_by_model is not None:
                return read_by_model
        # "top skills for data engineers" is about the jobs, not the owner's gaps.
        if plan and (posting_question or plan.kind is QuestionKind.SKILLS):
            plan = await chat_stats.respell(session, question, plan, asked_before)
            return await chat_stats.stat_reply(session, plan)
        # A skill or a benefit is counted by the search, in whatever words it was asked.
        retrieval_question = search_count(question) or question
    direct_count = posting_question and is_self_contained_count(retrieval_question)

    # Explicit personal relationship questions traverse current source facts.
    # The model selects only existing paths; local rendering restores project
    # attribution without uploading project names or résumé prose.
    try:
        intent = None
        if not direct_count:
            intent = (
                await graph_intent(question, session=session, lexical_only=True)
                if lexical_only
                else await graph_intent(question, session=session)
            )
    except TopicUnavailable as exc:
        raise ApiError(
            ErrorCode.INTERNAL_ERROR,
            "A topic in a project or skill-gap question is found with Qwen3-Embedding-4B on "
            f"this machine, and it could not embed this one: {exc} Nothing was searched, and "
            "no model was asked.",
        ) from exc
    if intent is not None and body.application_id is None:
        graph_provider, graph_model = None, None
        if selected == "kaggle":
            from apps.api.github_tools import live_projects_for_graph

            try:
                provider, model = provider_for(selected)
                live = await live_projects_for_graph(session, question, provider)
            except PROVIDER_FAILURES as exc:
                raise did_not_answer(selected, exc) from None
            graph = await retrieve_graph(session, intent, live_projects=live.projects)
            graph = replace(
                graph,
                summary=live.notice + "\n\n" + graph.summary,
                answer_note=graph.answer_note + " " + (live.brief or live.notice),
            )
            if live.model_used:
                graph_provider, graph_model = provider, getattr(provider, "model", model)
        else:
            graph = await retrieve_graph(session, intent)
        evidence = tuple(
            EvidenceItem(id=item.label, text=item.text, source_label=item.label)
            for item in graph.evidence
        )

        def render_graph(excerpt_labels: frozenset[str] | None = None) -> str:
            return graph.prompt(question, excerpt_labels)

        graph_budget = None
        if context_budget is None:
            prompt = render_graph()
        else:
            prompt, graph_budget = pack(
                system=SELECTION_SYSTEM,
                render=render_graph,
                labels=[p.label for p in graph.found.passages],
                budget=context_budget,
                answer_tokens=ANSWER_TOKENS,
            )
            removed = set(graph_budget.removed_excerpts)
            evidence = tuple(item for item in evidence if item.id not in removed)
        return Ready(
            selected=selected,
            include_mail=False,
            prompt=prompt,
            found=graph.found,
            factual_answer=(
                (graph.answer_summary or graph.summary) + "\n\n" + graph.answer_note
                if not evidence
                else None
            ),
            selection_evidence=evidence or None,
            selection_summary=graph.summary,
            question=question,
            budget=graph_budget,
            selection_provider=graph_provider,
            selection_model=graph_model,
            graph_result=graph,
            prose_budget=context_budget,
        )

    # Resolved before the context is built, because it decides what goes into
    # it. The local model always sees the mail — it is the owner's own machine
    # and there is nothing to withhold it from. A remote one sees it only if
    # the owner said so for this question, and the default is no: recruiter
    # correspondence is other people's writing, and they did not pick a
    # provider.
    #
    # Keyed on `selected` rather than on the resolved `local` flag on purpose.
    # The `is_local` check below refuses a cloud-served Ollama model outright,
    # so it can never reach the model with mail attached — and deciding this
    # after building the provider would put a network-dependent call between
    # the owner's choice and its effect.
    #
    # "Local" is where the call goes, not the provider's name: an Ollama at a
    # non-loopback address is another computer and gets the remote rule.
    include_mail = _mail_may_go(body, selected)

    try:
        # Only Kaggle's search is asked for more; every other provider's call
        # is today's, argument for argument.
        limit = passages_for(selected)
        search = retrieve if limit == DEFAULT_LIMIT else partial(retrieve, limit=limit)
        if lexical_only or direct_count:
            search = partial(search, lexical_only=True)
        elif chunk_search.qwen_enabled(settings):
            search = partial(search, free_embedder=selected == LOCAL_PROVIDER)
        found = await search(session, retrieval_question)
    except chunk_search.QwenSearchUnavailable as exc:
        raise qwen_search_unavailable(exc) from exc
    if direct_count:
        return Ready(
            selected=selected,
            include_mail=False,
            prompt="",
            found=found,
            factual_answer=render_count(retrieval_question, found),
            question=question,
        )

    owner_facts = await _read_context(session, body.application_id, include_mail=include_mail)
    context = owner_facts.context
    # A rate of the owner's applications is computed here and handed over. If
    # retrieval also took "what percentage" as a posting share it could not
    # count, its "percentage unavailable" line would contradict the rates.
    wants_rates = asks_for_application_rates(question)
    if wants_rates and found.share is None and found.share_requested:
        found = replace(found, share_requested=False)
    gaps = await target_gaps(session) if asks_about_gaps(question) else None
    named_skills = skills_asked_about(question)
    requirements = await _requirements_of(session, found) if (gaps or named_skills) else {}
    posting_gaps = _unmet_by_posting(found, gaps, requirements) if gaps else None
    company_facts = (
        await _company_application_facts(session, found.companies)
        if found.companies and asks_about_own_applications(question)
        else ()
    )
    sections = [
        context,
        *(["\n".join(fact.context() for fact in company_facts)] if company_facts else []),
        _postings_section(found, posting_gaps, skill_lines(found, named_skills, requirements)),
    ]
    postings_index = len(sections) - 1
    if gaps is not None:
        sections.append(_gaps_section(gaps))
    if wants_rates:
        sections.append(await rates_section(session))

    # The conversation so far. `include_mail` already says whether mail may go
    # to this model, and an earlier answer written with mail in hand is mail.
    remembered = chat_history.remember(body.history, question=question, mail_may_go=include_mail)
    earlier = await chat_history.earlier_postings(
        session, remembered.posting_ids, found_now=found.passages
    )
    if earlier:
        sections.append(chat_history.postings_section(earlier))
    said = chat_history.section(remembered)

    def render(excerpt_labels: frozenset[str] | None = None) -> str:
        rendered = list(sections)
        if excerpt_labels is not None:
            rendered[postings_index] = _postings_section(
                found,
                posting_gaps,
                skill_lines(found, named_skills, requirements),
                excerpt_labels=excerpt_labels,
            )
        return (
            "CONTEXT:\n"
            + "\n".join(rendered)
            + (f"\n\n{said}" if said else "")
            + f"\n\nQUESTION:\n{question}"
        )

    factual_answer = None
    if gaps is None and not wants_rates and not remembered.turns and not earlier:
        if company_facts and asks_for_application_snapshot(question):
            factual_answer = "\n".join(fact.answer() for fact in company_facts)
        elif (
            not found.attempted
            and body.application_id is None
            and asks_for_application_snapshot(question)
        ):
            factual_answer = owner_facts.answer()
        elif found.totals is not None:
            factual_answer = render_totals(found)
        elif found.attempted and (asks_for_counts(question) or found.required_skill is not None):
            factual_answer = render_postings(found, skill_lines(found, named_skills, requirements))
        elif (
            found.attempted
            and body.application_id is None
            and not asks_about_own_applications(question)
        ):
            direct = compound_required_evidence(question, found, requirements)
            if direct is not None:
                factual_answer = "\n\n".join(
                    (
                        render_postings(found, include_sources=False),
                        "Direct requirements established among the supplied postings follow. "
                        "Alternatives, preferences and stack mentions are excluded. "
                        "This sample does not establish an exhaustive required total."
                        if direct.items
                        else "No supplied posting establishes those direct requirements. "
                        "This does not establish that no matching jobs exist.",
                        render_selection(direct),
                    )
                ).rstrip()
            elif (
                found.roles
                and not found.beyond_role
                and not counts_other_things(question)
                and not (found.passages and _writes_sentences(selected, question))
            ):
                factual_answer = render_postings(
                    found, skill_lines(found, named_skills, requirements)
                )
    selection_evidence = None
    selection_summary = ""
    job_texts: dict[str, str] = {}
    selection_provider, selection_model = None, None
    if (
        factual_answer is None
        and found.attempted
        and gaps is None
        and not wants_rates
        and not asks_about_own_applications(question)
        and body.application_id is None
    ):
        # Only the posting search reaches here: refusals, commands, counts and
        # code-routed answers have returned or been rendered above. A follow-up
        # is left to main, because graded alone "which of those?" means nothing.
        if not remembered.turns and not earlier:
            searched = found
            found, selection_provider, selection_model = await corrective(
                session, question, found, selected, partial(search, session)
            )
            if named_skills and found is not searched:
                requirements = await _requirements_of(session, found)
        selection_evidence = tuple(
            EvidenceItem(id=p.label, text=p.excerpt or p.title, source_label=p.label)
            for p in (*found.passages, *earlier)
        )
        selection_summary = render_postings(found, include_sources=False)
        if _sentences_on(selected):
            job_texts = await _texts_of(session, (*found.passages, *earlier))
        if not selection_evidence:
            factual_answer = selection_summary

        render = partial(
            selection_prompt,
            question,
            found,
            selection_evidence,
            earlier,
            gaps=posting_gaps,
            skills=skill_lines(found, named_skills, requirements),
        )
        # The selection path supplies postings only, never mailbox,
        # application, resume or previous model-written context.
        include_mail = False
    web_sources: tuple[WebSource, ...] = ()
    web_notice = None
    if (
        selected == "kaggle"
        and body.web_search
        and factual_answer is None
        and selection_evidence is None
    ):
        web_sources, web_notice = await chat_web.lookup(session, question)
        if web_sources:
            sections.append(
                "Job_Runner searched the web for this question and supplied the results below. "
                "Cite the matching [W#] when using a web result.\n"
                + "\n".join(
                    f"[W{i}] {source.title} — {source.snippet}"
                    for i, source in enumerate(web_sources, 1)
                )
            )
        elif web_notice:
            sections.append(web_notice)
    budget_report = None
    if context_budget is None:
        prompt = render()
    else:
        prompt, budget_report = pack(
            system=SELECTION_SYSTEM if selection_evidence is not None else SYSTEM,
            render=render,
            labels=[p.label for p in (*found.passages, *earlier)],
            budget=context_budget,
            answer_tokens=ANSWER_TOKENS,
        )
        if selection_evidence is not None:
            removed = set(budget_report.removed_excerpts)
            selection_evidence = tuple(
                item for item in selection_evidence if item.id not in removed
            )
            if not selection_evidence:
                factual_answer = selection_summary
    if (
        chunk_search.qwen_enabled(get_settings())
        and factual_answer is None
        and selected == LOCAL_PROVIDER
        and found.qwen_searched is None
        and found.embedding_fallback is None
    ):
        await chunk_search.release_embedder()
    return Ready(
        selected=selected,
        include_mail=include_mail,
        prompt=prompt,
        found=found,
        web_sources=web_sources,
        web_notice=web_notice,
        gap_counted=(gaps.read + gaps.unread) if gaps is not None and gaps.resumes else None,
        remembered=remembered,
        earlier=earlier,
        mail_in_context=include_mail and body.application_id is not None,
        budget=budget_report,
        factual_answer=factual_answer,
        selection_evidence=selection_evidence,
        selection_summary=selection_summary,
        job_texts=job_texts,
        selection_provider=selection_provider,
        selection_model=selection_model,
        prose_budget=context_budget,
        question=question,
    )


def _sentences_on(selected: str) -> bool:
    return selected == "kaggle" and get_settings().chat_kaggle_prose


def _writes_sentences(selected: str, question: str) -> bool:
    """Whether the answer is a sentence on each job rather than a list in code."""
    return _sentences_on(selected) and asks_for_words(question)


async def _texts_of(session: AsyncSession, passages: Sequence[Passage]) -> dict[str, str]:
    """Each found job's stored text, by its label. One with none is left out."""
    rows = await session.execute(
        select(Posting.id, Posting.description_raw).where(
            Posting.id.in_({passage.posting_id for passage in passages})
        )
    )
    texts = {posting_id: (text or "").strip() for posting_id, text in rows}
    return {
        passage.label: texts[passage.posting_id]
        for passage in passages
        if texts.get(passage.posting_id)
    }


async def corrective(
    session: AsyncSession,
    question: str,
    found: Retrieval,
    selected: str,
    search: crag.Search,
) -> tuple[Retrieval, Any | None, str | None]:
    """Corrective RAG over a posting search (`CHAT_CRAG`), and the provider it asked.

    Kaggle only, and only the provider object `provider_for` returns, which the
    answer then reuses: local unless the owner chose Kaggle, and no fallback
    in either direction (CLAUDE.md §14). With the switch off, another provider
    selected, or nothing to grade, no provider is built and `found` comes back
    as it went in. The provider is returned only when it was asked something,
    so a reply rendered without a model still says the question went to Kaggle.
    """
    if not get_settings().chat_crag or selected != "kaggle" or not crag.applies(found):
        return found, None, None
    try:
        provider, model = provider_for(selected)
    except PROVIDER_FAILURES as exc:
        # The answer will build it again and say what went wrong, as on main.
        log.warning("crag.provider_unavailable", error=type(exc).__name__)
        return found, None, None
    try:
        outcome = await crag.correct(
            session, question, found, provider=provider, search=search, limit=passages_for(selected)
        )
    except PROVIDER_FAILURES as exc:
        raise did_not_answer(selected, exc) from None
    if outcome.trace is None:
        return found, None, None
    return outcome.found, provider, model


def _mail_may_go(body: ChatRequest, selected: str) -> bool:
    """Whether this provider may see recruiter mail: the local one, or by the owner's word."""
    return (selected == LOCAL_PROVIDER and stays_on_machine(selected)) or body.share_mail


async def _count_read_by_model(
    session: AsyncSession,
    body: ChatRequest,
    question: str,
    selected: str,
    *,
    is_own: bool = False,
    has_answer: bool = False,
) -> ChatReply | None:
    """A count whose wording the chat's own model put into a form, or None.

    `is_own` takes only a count of the owner's applications: anything else about them is
    answered from the fuller list of them. With `has_answer` code can count it already, so
    a model that could not read it changes nothing.

    The provider is the one the chat is set to, never another (CLAUDE.md §14), and
    it is sent the questions alone, without any the history rule holds back. With it
    unavailable the rules' reply stands.
    """
    mail_may_go = _mail_may_go(body, selected)
    kept = chat_history.remember(body.history, question=question, mail_may_go=mail_may_go)
    earlier = [turn.question for turn in kept.turns]
    try:
        provider, model = provider_for(selected)
    except (*PROVIDER_FAILURES, ApiError) as exc:
        log.warning("chat.count_form_unavailable", error=type(exc).__name__)
        return None
    plan = await read_with_model(provider, question, earlier, session)
    if isinstance(plan, OwnCount):
        counted = ChatReply(
            reply=await own_count_answer(session, plan),
            provider="facts",
            grounded=True,
            shared_mail=False,
        )
    elif plan is None or is_own or (plan.kind is QuestionKind.UNREAD and has_answer):
        return None
    else:
        counted = await chat_stats.stat_reply(session, plan)
    model = getattr(provider, "model", model)
    note = "The model only read the question. The numbers are counted in your database."
    return counted.model_copy(
        update={
            "reply": f"{counted.reply}\n{note}",
            "provider": selected,
            "model": model,
            "local": is_local(selected, model),
        }
    )


def provider_for(selected: str) -> tuple[Any, str | None]:
    """The provider that was asked for, refused if it is not what its name says."""
    provider = llm_router.build_provider(selected)
    model = getattr(provider, "model", None)
    # Kept even though remote providers are now permitted, because this
    # check was never only about where the answer came from — it is about
    # the label matching. Ollama serves cloud-hosted models over the same
    # localhost API: `kimi-k2.6:cloud` and `qwen3-coder:480b-cloud` are
    # both in this owner's model list, neither runs on this machine, and
    # nothing in the URL says so.
    #
    # Choosing Gemini is an informed decision and is allowed. Asking for
    # the local model and silently getting a third party is not a decision
    # at all, so that one still refuses.
    if selected == LOCAL_PROVIDER and not is_local(selected, model):
        raise ApiError(
            ErrorCode.INVALID_REQUEST,
            f"OLLAMA_MODEL is set to {model!r}, which Ollama serves from its own "
            "servers rather than this machine — so this would not be the local "
            "answer it claims to be. Set OLLAMA_MODEL to a model you have pulled "
            f"({Settings.model_fields['ollama_model'].default} is the default), "
            "or pick a cloud provider explicitly.",
        )
    return provider, model


def selection_instead_of_answer(selected: str, model: str | None) -> ApiError:
    """A model that answered an ordinary question with `{"ids": [...]}`.

    That is the evidence-selection shape, not an answer, and shown as one it
    read as a broken reply (2026-11-02). It is refused rather than displayed,
    and the dock keeps no turn for it, so it is not sent back as history.
    """
    return ApiError(
        ErrorCode.INTERNAL_ERROR,
        f"{model or selected} replied with an evidence selection instead of an answer. "
        "Nothing fell back to another model. Ask again, or start a new conversation.",
    )


def qwen_search_unavailable(exc: chunk_search.QwenSearchUnavailable) -> ApiError:
    """What the owner is told when the Qwen-only search cannot embed a question."""
    return ApiError(
        ErrorCode.INTERNAL_ERROR,
        f"The search is set to Qwen3-Embedding-4B only (CHAT_QWEN_ONLY), and it could "
        f"not embed this question: {exc} Nothing was searched with keyword matching, and no "
        "model was asked.",
    )


def did_not_answer(selected: str, exc: ProviderFailure) -> ApiError:
    """What the owner is told when the model they asked for fails."""
    return provider_error(exc, local=selected == LOCAL_PROVIDER)


def validate_prose_answer(answer: str) -> None:
    """Reject selection protocol data where the caller requested prose."""
    raw = answer.strip()
    if raw.startswith("```") and raw.endswith("```"):
        raw = raw.split("\n", 1)[-1].rsplit("```", 1)[0].strip()
    try:
        payload = json.loads(raw)
    except (ValueError, RecursionError):
        return
    if isinstance(payload, dict) and set(payload) == {"ids"}:
        raise SelectionInsteadOfProse


def prose_reply_for(ready: Ready, model: str | None, answer: str) -> ChatReply:
    validate_prose_answer(answer)
    return reply_for(ready, model, answer)


def reply_for(ready: Ready, model: str | None, answer: str) -> ChatReply:
    """The finished answer and everything the dock lists under it."""
    selected, include_mail, found = ready.selected, ready.include_mail, ready.found
    cited = cited_labels(answer)
    if fallback := chunk_search.notice(found.embedding_fallback):
        answer = fallback + "\n\n" + answer
    return ChatReply(
        reply=answer,
        web_sources=list(ready.web_sources),
        web_notice=ready.web_notice,
        postings_scope=(
            ready.graph_result.scope if ready.graph_result is not None else "open_postings"
        ),
        retrieval_method="graph" if ready.graph_result is not None else "standard",
        retrieval_details=(
            ready.graph_result.summary
            + "\n\n"
            + "\n\n".join(f"{item.label}: {item.text}" for item in ready.graph_result.evidence)
            if ready.graph_result is not None
            else None
        ),
        graph_gaps=list(ready.graph_result.gaps) if ready.graph_result is not None else [],
        count_facts=list(count_facts(found)),
        provider=selected,
        model=model,
        grounded=True,
        # What actually happened, not what was asked for — the two differ for
        # the local model, which always sees the mail whatever the toggle says.
        shared_mail=include_mail,
        # Computed, never assumed from the provider name: `stays_on_machine`
        # knows that a `:cloud` model or an Ollama on another host is not local.
        local=stays_on_machine(selected, model),
        sources=[
            ChatSource(
                label=passage.label,
                posting_id=passage.posting_id,
                title=passage.title,
                company=passage.company,
                location=passage.location,
                url=passage.url,
                cited=passage.label in cited,
                kind=passage.kind,
                listing_count=passage.listing_count,
                locations=list(passage.locations),
            )
            # What the search found for this question, and of the postings
            # carried over from earlier answers only the ones this one cites.
            for passage in (*found.passages, *ready.earlier)
            if passage in found.passages or passage.label in cited
        ],
        history_used=len(ready.remembered.turns),
        history_withheld=ready.remembered.withheld,
        mail_in_context=ready.mail_in_context,
        postings_work_mode="remote" if found.work_mode == "remote" else None,
        postings_searched=found.searched,
        postings_unsearchable=found.unsearchable,
        postings_reranked_by=found.reranked_by,
        more_sources=[
            ChatSource(
                label="",
                posting_id=listed.posting_id,
                title=listed.title,
                company=listed.company,
                location=listed.location,
                url=listed.url,
                kind=listed.kind,
                listing_count=listed.listing_count,
                locations=list(listed.locations),
            )
            for listed in found.more
        ],
        matched_kinds=[ChatKind(label=kind, count=number) for kind, number in found.kinds],
        related_roles=[
            ChatRelatedRole(label=display_name(key), filter=key) for key in found.related
        ],
        matched_role=" or ".join(found.roles) or None,
        postings_matched_total=(
            found.role_total
            if found.role_total is not None
            else found.title_total
            if found.title_total is not None
            else found.match_total
        ),
        companies_matched_total=found.company_total,
        postings_share=ChatPostingShare.model_validate(found.share) if found.share else None,
        matched_term=found.matched_term,
        matched_companies=list(found.companies) if found.match_total is not None else [],
        place_filter=found.place_name if found.place_total is not None else None,
        place_matched_total=found.place_total,
        place_counts_complete=found.place_counts_complete,
        search_area_matched_total=found.search_area_total,
        remote_or_unplaced_not_listed=found.remote_or_unplaced_not_listed,
        matched_title_words=list(found.title_words),
        postings_related_total=found.related_total,
        matched_role_filter=found.role_keys[0] if len(found.role_keys) == 1 else None,
        # A posting carried over from an earlier answer was supplied too, under
        # a label of its own (`chat_history.earlier_postings`), so citing it is
        # not inventing one. The check knew only what was found for this
        # question, and reported "the one from before [P6]" as made up.
        unsupported_citations=unsupported_citations(
            cited, (p.label for p in (*found.passages, *ready.earlier))
        ),
        postings_open=found.searched + found.unsearchable,
        postings_ranked=found.ranked,
        postings_reranked=found.reranked,
        postings_supplied=len(found.passages) + len(ready.earlier),
        gap_postings_counted=ready.gap_counted,
    )


def fixed_reply(ready: Ready) -> ChatReply | None:
    """Same source metadata as model answers, truthful local/provider labels."""
    if ready.factual_answer is None:
        return None
    if ready.selection_provider is not None:
        # An empty live check still sent a tool-planning prompt to Kaggle.
        # Keep that remote provenance even though the final explanation is factual.
        return reply_for(ready, ready.selection_model, ready.factual_answer)
    return reply_for(ready, None, ready.factual_answer).model_copy(
        update={
            "provider": "facts",
            "model": None,
            "local": True,
            "shared_mail": False,
            "mail_in_context": False,
        }
    )


async def selected_reply(ready: Ready) -> ChatReply:
    """Validate the complete selection before exposing any model-dependent text."""
    evidence = ready.selection_evidence
    assert evidence is not None
    try:
        if ready.selection_provider is not None:
            provider, model = ready.selection_provider, ready.selection_model
        else:
            provider, model = provider_for(ready.selected)
        raw = await provider.complete(
            SELECTION_SYSTEM, ready.prompt, max_tokens=180, temperature=0.0
        )
    except PROVIDER_FAILURES as exc:
        raise did_not_answer(ready.selected, exc) from None
    actual_model = getattr(provider, "model", model)
    reply = selection_reply_for(ready, actual_model, raw)
    # A graph's answer is written in code, from the owner's own skill links.
    if not _sentences_on(ready.selected) or ready.graph_result is not None:
        return reply
    selection, _ = _selection_for(ready, raw)
    if not selection.valid or not selection.items:
        return reply
    from apps.api.chat_prose import NOTE, ChosenJob, generate_prose

    found = {passage.label: passage for passage in (*ready.earlier, *ready.found.passages)}
    jobs = [
        ChosenJob(
            label=item.source_label,
            title=found[item.source_label].title or "Job",
            company=found[item.source_label].company,
            location=found[item.source_label].location,
            text=ready.job_texts.get(item.source_label) or item.text,
        )
        for item in selection.items
        if item.source_label in found
    ]
    prose = await generate_prose(provider, ready.question, jobs, budget=ready.prose_budget)
    if prose is None:
        return reply.model_copy(update={"reply": reply.reply + "\n\n" + NOTE})
    asked = asked_number(ready.question)
    read = len(ready.selection_evidence or ())
    found_jobs = f"{read} closest jobs found" if read > 1 else "one job found"
    scope = f"Picked from the {found_jobs}. There may be others."
    if asked is not None and len(jobs) < asked:
        scope = f"You asked for {asked}. Of the {found_jobs}, {len(jobs)} fit."
    summary = ready.selection_summary or render_postings(ready.found, include_sources=False)
    details = f"{SEARCH_DETAILS}\n```text\n{summary.replace('```', '')}\n```"
    answer = "\n\n".join([prose, scope, details, render_selection(selection)])
    return reply.model_copy(update={"reply": answer})


def _selection_for(ready: Ready, raw: str) -> tuple[SelectionResult, str | None]:
    """The postings chosen, and the title asked for when no job found has it.

    Asked for an exact title, the model cites a near one ("Senior Financial
    Analyst" for "Senior Financial Analyst, AI Transformation"): 33 of the 54
    wrong citations on the 500-question benchmark answered a question that
    names one. A posting whose title is not known is kept.
    """
    from packages.matching.asked_title import asked_title, has_title

    evidence = ready.selection_evidence
    assert evidence is not None
    selection = constrain_selection(parse_selection(raw, evidence), ready.question)
    asked = asked_number(ready.question)
    if asked is not None and selection.valid and ready.graph_result is None:
        selection = SelectionResult(items=selection.items[:asked])
    title = asked_title(ready.question) if ready.graph_result is None else None
    if title is None or not selection.valid:
        return selection, None

    known = {
        passage.label: passage.title
        for passage in (*ready.earlier, *ready.found.passages)
        if passage.title and passage.title.strip()
    }
    without = {label for label, name in known.items() if not has_title(title, name)}
    items = tuple(item for item in selection.items if item.source_label not in without)
    # A model that chose nothing says nothing about a job on the list that does
    # have the title, so its absence is claimed only from every title found.
    absent = all(item.source_label in without for item in evidence)
    return SelectionResult(items=items), title if absent else None


def selection_reply_for(ready: Ready, model: str | None, raw: str) -> ChatReply:
    """Render captured selections through the same validation as live replies."""
    evidence = ready.selection_evidence
    assert evidence is not None
    selection, title = _selection_for(ready, raw)
    # Nothing chosen: an abstention ("none of these answers it") or output that
    # did not validate. The closest excerpts are still shown, so the answer keeps
    # its coverage, but they are reference and none is cited. Marking them cited
    # turned "none of these" into eight citations of postings that do not
    # answer: 7 of main's 12 misses on the A1 benchmark (2026-12-14).
    chosen = selection.valid and bool(selection.items)
    if not chosen:
        lead = (
            f'No job found in this search has the title "{title}".'
            if title is not None
            else "No answer to the requested task was established by this selection."
        )
        lead += " Closest retrieved source excerpts follow."
        selection = SelectionResult(items=evidence[:8])
    else:
        lead = (
            "Selected source excerpts follow. They do not establish an exhaustive list "
            "or independently verify the requested task."
        )
    answer = (
        ready.graph_result.answer(selection.ids)
        if ready.graph_result is not None
        else "\n\n".join(
            (
                ready.selection_summary or render_postings(ready.found, include_sources=False),
                lead,
                render_selection(selection, cited=chosen),
            )
        )
    )
    reply = reply_for(ready, model, answer)
    # Citation-looking text inside a source quote is source material. Only
    # validated catalogue labels may supply the response citation metadata.
    # A graph's relationships are computed from the owner's skill graph, not
    # retrieved, and are shown and cited as before when none is chosen.
    labels = set(selection.source_labels) if chosen or ready.graph_result is not None else set()
    return reply.model_copy(
        update={
            "unsupported_citations": [],
            "sources": [
                source.model_copy(update={"cited": source.label in labels})
                for source in reply.sources
            ],
            "graph_gaps": _gaps_shown(reply, labels),
        }
    )


def _gaps_shown(reply: ChatReply, labels: set[str]) -> list[GapEvidenceOut]:
    """The drill-downs of the gaps the answer lists: those its selection cites."""
    return [gap for gap in reply.graph_gaps if gap.source_label in labels]


@router.get("/defaults")
async def chat_defaults() -> dict[str, str]:
    return {"provider": get_settings().llm_task_chat}


@router.post("", response_model=ChatReply)
async def chat(body: ChatRequest, session: SessionDep) -> ChatReply:
    """Answer a question about the owner's own job search."""
    ready = await prepare(body, session)
    if isinstance(ready, ChatReply):
        return ready
    fixed = fixed_reply(ready)
    if fixed is not None:
        return fixed
    if ready.selection_evidence is not None:
        return await selected_reply(ready)
    try:
        provider, model = provider_for(ready.selected)
        answer = await provider.complete(
            SYSTEM, ready.prompt, max_tokens=ANSWER_TOKENS, temperature=ANSWER_TEMPERATURE
        )
        validate_prose_answer(answer)
    except PROVIDER_FAILURES as exc:
        raise did_not_answer(ready.selected, exc) from None
    actual_model = getattr(provider, "model", model)
    if is_bare_selection(answer):
        raise selection_instead_of_answer(ready.selected, actual_model)
    return reply_for(ready, actual_model, answer)

"""Corrective RAG (CRAG) over the assistant's posting search.

Behind `Settings.chat_crag` (`CHAT_CRAG`, off as shipped). Run from the chat
route only (`apps/api/routers/chat.py::prepare`), after the search, for a
question Kaggle answers, with the provider object the owner picked: this module
never builds one. `retrieve()` and its other callers (MCP `search_postings`,
counts, the feed) are untouched.

Yan et al., 2024, adapted to a read-only local corpus. The original falls back
to a web search on "incorrect"; here nothing goes to the web.

1. One call grades what the model will be shown: correct, ambiguous or
   incorrect, the labels that match, and for the last two a rewritten query
   and BM25 terms.
2. correct: the confirmed postings first, then the rest in order. The same
   postings, the same list under them, the same counts.
   ambiguous: search again with the rewrite, run BM25 over open postings for
   the terms, and fuse both with the original by reciprocal rank; the
   confirmed postings stay first.
   incorrect: the same two searches without the original. A second call
   verifies the new list; with no match the answer declines, through the
   no-match reply main already gives, with nothing to cite.
3. A failed or malformed reply keeps the search as it was, and is logged.

Only the question and public posting fields (title, company, location,
excerpt) go to the model: never résumé text, recruiter mail, profile answers
or the owner's application status. Logs and the `RAG_TRACE_LOG` trace hold
grades, counts, tokens and timings, never posting text (CLAUDE.md §10).

Ported on 2026-12-15 from agy-1's prototype (a3f85e0), which hooked
`retrieve()` and graded the five postings it then showed.
"""

from __future__ import annotations

import json
import os
import re
import time
import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Literal, cast, get_args

import structlog
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from packages.core.models import Company, Posting
from packages.llm.provider import LLMError
from packages.matching import hybrid, retrieve
from packages.matching.retrieve import Listed, Passage, Retrieval

log = structlog.get_logger(__name__)

Grade = Literal["correct", "ambiguous", "incorrect"]
GRADES: frozenset[str] = frozenset(get_args(Grade))

#: A search for another wording of the question, with the chat route's own
#: limit and embedder: what `prepare` searched with, given a new query.
Search = Callable[[str], Awaitable[Retrieval]]

#: Output budgets. Fifteen labels, a 14-word rewrite and six terms take about
#: 150 tokens; a reply cut short is an LLMError, which keeps main's search.
GRADE_TOKENS = 320
VERIFY_TOKENS = 160
#: Characters of each posting's excerpt in a grading prompt.
GRADE_EXCERPT_CHARS = 340
#: The wide keyword scan: postings scored, terms used, postings kept for fusing.
BM25_POOL = 400
#: Pools' worth of rows the scan may read to fill its pool, newest first, when
#: rows outside the search area are skipped: the pool fills unless most matches
#: are out of the area, and the scan never reads the whole corpus. The row cap
#: is computed from `BM25_POOL` when the scan runs, so it follows the pool.
BM25_ROW_POOLS = 3
BM25_TERMS = 6
BM25_KEPT = 40
#: Characters of a description BM25 scores, after the title twice.
BM25_DESCRIPTION_CHARS = 2500
#: Set to a file path to append one line per graded question: calls, tokens,
#: timings. The cost measurement of 2026-12-14 was read from it.
TRACE_ENV = "RAG_TRACE_LOG"

_GRADE_SYSTEM = """You are a strict retrieval evaluator for a job-posting search engine (Corrective RAG).

Given a user's job search question and the retrieved job postings ([P1], [P2], ...), judge whether the retrieved postings answer the question.

Return ONLY one JSON object with these exact keys:
{
  "grade": "correct" | "ambiguous" | "incorrect",
  "relevant_ids": ["P1"],
  "rewrite": "short keyword-rich job search query",
  "bm25_terms": ["term1", "term2", "term3"]
}

Grading rules:
- "correct": at least one listed posting clearly matches the requested role/work, employer (if named), location/remote constraint (if stated), and required tool/skill (if named). Put ONLY matching labels in relevant_ids.
- "ambiguous": some postings are partially related or borderline, or key criteria are unclear; a wider query rewrite could surface a better match.
- "incorrect": NONE of the listed postings actually match the question (or 0 postings were retrieved). Set relevant_ids to [].

Rewriting rules (needed whenever grade is "ambiguous" or "incorrect"; leave "" when "correct"):
- Rewrite the question into a concise job-search query (6-14 words) using standard job titles, role synonyms, and concrete domain terms that job postings actually contain.
- ALWAYS include a job noun ("roles" or "jobs") so the search gate triggers.
- Preserve any explicit city, "remote", seniority level, or employer from the user's question. NEVER invent a company name.
- Provide 3-6 lowercase single-word domain terms in "bm25_terms" (no stopwords like roles/jobs/company/experience) for BM25 fallback matching.
- No markdown fences, no text outside the JSON object."""  # noqa: E501 (its line breaks are the prompt's)

_VERIFY_SYSTEM = """You verify whether a corrective job-search retrieval found any genuine match for the user's question.

Return ONLY one JSON object:
{"has_match": true | false, "relevant_ids": ["P1"]}

Rules:
- Set has_match to true ONLY if at least one listed posting genuinely matches the asked role/work, employer (if named), location/remote constraint (if stated), and tool/skill (if named).
- Near-topic word overlaps that do NOT match the actual job asked for (e.g., a "Pilot Support" role for a "commercial airline pilot", or an unrelated role when a nonexistent profession/tool is asked) MUST get {"has_match": false, "relevant_ids": []}.
- No markdown fences, no text outside the JSON object."""  # noqa: E501 (as above)

_TERM = re.compile(r"[a-z0-9+#.-]{2,}")


class Malformed(ValueError):
    """A reply that does not say what was asked. Its message is a fixed code, never text."""


@dataclass(frozen=True)
class Trace:
    """What Corrective did for one question, with no posting text in it."""

    grade: Grade | None
    relevant_ids: tuple[str, ...]
    model_calls: int
    prompt_tokens: int
    completion_tokens: int
    ms: int
    corrective_ran: bool = False
    abstained: bool = False
    #: A failed or malformed reply: the search was kept as it was.
    fell_back: bool = False


@dataclass(frozen=True)
class Outcome:
    found: Retrieval
    #: None when Corrective did not apply and no model was asked.
    trace: Trace | None


@dataclass(frozen=True)
class _Graded:
    grade: Grade
    relevant_ids: tuple[str, ...]
    rewrite: str
    terms: tuple[str, ...]


@dataclass(frozen=True)
class _Usage:
    prompt_tokens: int
    completion_tokens: int


def applies(found: Retrieval) -> bool:
    """A posting search with something to grade or to search again for.

    Not a question that searched nothing, an answer computed in code (a total,
    a share, a required-skill count), or a named company or place with nothing
    open: rewriting those would drop the constraint the owner typed.
    """
    if not found.attempted:
        return False
    if found.totals is not None or found.share is not None or found.required_skill is not None:
        return False
    return not ((found.companies or found.area_waived) and not found.passages)


async def correct(
    session: AsyncSession,
    question: str,
    found: Retrieval,
    *,
    provider: Any,
    search: Search,
    limit: int,
) -> Outcome:
    """Grade `found` with `provider`, and correct it when the grade says to.

    `limit` is how many postings the answering model is shown: every one of
    them is graded, and the corrected list shows as many.
    """
    if not applies(found):
        return Outcome(found, None)
    started = time.perf_counter()
    spent: list[_Usage] = []
    try:
        raw = await _ask(provider, _GRADE_SYSTEM, _prompt(question, found.passages), spent)
        graded = _read_grade(raw, found.passages)
    except (LLMError, Malformed) as exc:
        return _fell_back(found, "grade", exc, spent, started)

    if graded.grade == "correct":
        out = _promote(found, graded.relevant_ids, "crag:correct")
        return _finish(out, graded, spent, started)

    fused, known = await _widen(session, question, found, graded, search)
    if graded.grade == "ambiguous":
        confirmed = [p.posting_id for p in found.passages if p.label in graded.relevant_ids]
        try:
            out = await _rebuild(
                session,
                found,
                [*confirmed, *fused, *_ids(found)],
                question,
                limit=limit,
                reranked_by="crag:ambiguous",
                known=known,
            )
        except Exception as exc:
            return _fell_back(found, "rebuild", exc, spent, started, graded=graded)
        return _finish(out, graded, spent, started, corrective_ran=True)
    return await _verify(
        session, question, found, graded, fused, known, provider, limit, spent, started
    )


async def _widen(
    session: AsyncSession, question: str, found: Retrieval, graded: _Graded, search: Search
) -> tuple[list[uuid.UUID], dict[uuid.UUID, Passage | Listed]]:
    """The rewrite's search and BM25 fused (the original too when ambiguous), and every
    posting seen so far by id."""
    known = {item.posting_id: item for item in _items(found)}
    rewritten = await _search_rewrite(session, question, graded.rewrite, search)
    for item in rewritten:
        known.setdefault(item.posting_id, item)
    bm25_ids = await _search_terms(session, graded.terms, found)
    rankings = [
        ("initial", _ids(found) if graded.grade == "ambiguous" else []),
        ("rewrite", [item.posting_id for item in rewritten]),
        ("bm25", bm25_ids),
    ]
    return _fuse(rankings), known


async def _verify(
    session: AsyncSession,
    question: str,
    found: Retrieval,
    graded: _Graded,
    fused: list[uuid.UUID],
    known: dict[uuid.UUID, Passage | Listed],
    provider: Any,
    limit: int,
    spent: list[_Usage],
    started: float,
) -> Outcome:
    """An "incorrect" grade: the corrective list if a second call finds a match in it."""
    if not fused:
        return _finish(_declined(found), graded, spent, started, corrective_ran=True)
    try:
        candidate = await _rebuild(
            session,
            found,
            fused,
            question,
            limit=limit,
            reranked_by="crag:incorrect-corrected",
            known=known,
        )
    except Exception as exc:
        return _fell_back(found, "rebuild", exc, spent, started, graded=graded)
    try:
        prompt = _prompt(question, candidate.passages, heading="CORRECTIVE RETRIEVED POSTINGS")
        raw = await _ask(provider, _VERIFY_SYSTEM, prompt, spent, verify=True)
        verified = _read_verdict(raw, candidate.passages)
    except (LLMError, Malformed) as exc:
        return _fell_back(found, "verify", exc, spent, started, graded=graded)
    if not verified:
        return _finish(_declined(found), graded, spent, started, corrective_ran=True)
    out = _promote(candidate, verified, "crag:incorrect-corrected")
    return _finish(out, replace(graded, relevant_ids=verified), spent, started, corrective_ran=True)


# --- The model's two calls ----------------------------------------------------


def _prompt(
    question: str, passages: Sequence[Passage], *, heading: str = "RETRIEVED POSTINGS"
) -> str:
    """The question and each posting's public fields. Nothing of the owner's."""
    if not passages:
        listing = "(none retrieved)"
    else:
        listing = "\n".join(
            f"[{p.label}] {p.title} — {p.company or '(unknown company)'} "
            f"({p.location or '(location unstated)'})\n"
            f"  {' '.join((p.excerpt or '').split())[:GRADE_EXCERPT_CHARS]}"
            for p in passages
        )
    return f"QUESTION:\n{question}\n\n{heading}:\n{listing}"


async def _ask(
    provider: Any, system: str, user: str, spent: list[_Usage], *, verify: bool = False
) -> str:
    """One bounded completion, its tokens recorded whether it answered or not."""
    try:
        return str(
            await provider.complete(
                system,
                user,
                max_tokens=VERIFY_TOKENS if verify else GRADE_TOKENS,
                temperature=0.0,
            )
        )
    finally:
        usage = getattr(provider, "last_usage", None)
        usage = usage if isinstance(usage, dict) else {}
        spent.append(
            _Usage(
                prompt_tokens=int(usage.get("prompt_tokens", 0)),
                completion_tokens=int(usage.get("completion_tokens", 0)),
            )
        )


def _json_object(raw: str) -> dict[str, Any]:
    text = (raw or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        raise Malformed("unparseable")
    try:
        parsed = json.loads(text[start : end + 1])
    except ValueError:
        raise Malformed("unparseable") from None
    if not isinstance(parsed, dict):
        raise Malformed("unparseable")
    return parsed


def _labels(value: object, passages: Sequence[Passage]) -> tuple[str, ...]:
    """The labels a reply names, each one a posting it was shown."""
    if value is None:
        return ()
    if not isinstance(value, list) or not all(isinstance(label, str) for label in value):
        raise Malformed("bad_labels")
    shown = {p.label for p in passages}
    if any(label not in shown for label in value):
        raise Malformed("unknown_label")
    return tuple(dict.fromkeys(value))


def _read_grade(raw: str, passages: Sequence[Passage]) -> _Graded:
    parsed = _json_object(raw)
    grade = str(parsed.get("grade", "")).strip().lower()
    if grade not in GRADES:
        raise Malformed("unknown_grade")
    relevant = _labels(parsed.get("relevant_ids"), passages)
    if not passages:
        grade, relevant = "incorrect", ()
    if grade == "correct" and not relevant:
        # The prototype's rule: a match it cannot name is a borderline list.
        grade = "ambiguous"
    terms = parsed.get("bm25_terms") or []
    return _Graded(
        grade=cast(Grade, grade),
        relevant_ids=relevant,
        rewrite=" ".join(str(parsed.get("rewrite") or "").split()),
        terms=tuple(
            term.strip().lower() for term in terms if isinstance(term, str) and term.strip()
        )[:BM25_TERMS]
        if isinstance(terms, list)
        else (),
    )


def _read_verdict(raw: str, passages: Sequence[Passage]) -> tuple[str, ...]:
    """The labels verified to match, or () for "no match"."""
    parsed = _json_object(raw)
    has_match = parsed.get("has_match")
    if not isinstance(has_match, bool):
        raise Malformed("bad_verdict")
    relevant = _labels(parsed.get("relevant_ids"), passages)
    if not has_match:
        return ()
    if not relevant:
        raise Malformed("match_unnamed")
    return relevant


# --- Searching again ----------------------------------------------------------


def _ensure_posting_word(query: str) -> str:
    """The search gate needs a job word ("roles"), so one is added if missing."""
    words = {word.rstrip(".") for word in retrieve._RAW_WORD.findall(query.lower())}
    return query if words & retrieve._POSTING_WORDS else f"{query.strip()} roles"


async def _search_rewrite(
    session: AsyncSession, question: str, rewrite: str, search: Search
) -> tuple[Passage | Listed, ...]:
    """What the chat route's own search finds for the rewrite. Nothing if it fails."""
    if not rewrite or rewrite.casefold() == question.strip().casefold():
        return ()
    try:
        async with session.begin_nested():
            again = await search(_ensure_posting_word(rewrite))
    except Exception as exc:
        log.warning("crag.search_failed", stage="rewrite", error=type(exc).__name__)
        return ()
    return (*again.passages, *again.more)


async def _search_terms(
    session: AsyncSession, terms: tuple[str, ...], found: Retrieval
) -> list[uuid.UUID]:
    """BM25 over open postings for the grade's terms. Nothing if it fails."""
    if not terms:
        return []
    try:
        async with session.begin_nested():
            return await _bm25_candidates(
                session, terms, companies=found.companies, area_waived=found.area_waived
            )
    except Exception as exc:
        log.warning("crag.search_failed", stage="bm25", error=type(exc).__name__)
        return []


async def _bm25_candidates(
    session: AsyncSession,
    terms: tuple[str, ...],
    *,
    companies: tuple[str, ...],
    area_waived: bool,
) -> list[uuid.UUID]:
    """A relaxed keyword scan of open postings, ranked by BM25. Read-only.

    It keeps to the companies the question named, and to the search area
    unless the question waived it. The pool is the newest `BM25_POOL` matches
    (id breaks a tie) in the area, so a common term gets the same pool every
    time. The area rule (`locality.area_exclusion`) reads the location, title
    and description in Python, so it cannot go in the SQL; rows outside it
    are skipped before they take a slot, from up to `BM25_ROW_POOLS` pools read.
    """
    clean = [term for term in terms if _TERM.fullmatch(term)][:BM25_TERMS]
    if not clean:
        return []
    stmt = (
        select(Posting.id)
        .outerjoin(Company, Company.id == Posting.company_id)
        .where(
            Posting.closed_at.is_(None),
            Posting.description_raw.is_not(None),
            or_(
                *(
                    or_(
                        Posting.title.ilike(f"%{term}%"), Posting.description_raw.ilike(f"%{term}%")
                    )
                    for term in clean
                )
            ),
        )
        .order_by(Posting.first_seen_at.desc().nulls_last(), Posting.id)
        .limit(BM25_ROW_POOLS * BM25_POOL)
    )
    if companies:
        stmt = stmt.where(func.lower(Company.name).in_([name.lower() for name in companies]))
    ids = list((await session.execute(stmt)).scalars())
    pool: list[retrieve._Hit] = []
    for start in range(0, len(ids), BM25_POOL):
        page = ids[start : start + BM25_POOL]
        hits = await retrieve._hits_for(session, page)
        pool.extend(
            hit
            for pid in page
            if (hit := hits.get(pid)) is not None
            and (area_waived or not retrieve._outside_area(hit))
        )
        if len(pool) >= BM25_POOL:
            break
    docs = {
        str(hit.posting_id): f"{hit.title or ''} {hit.title or ''} "
        f"{(hit.description or '')[:BM25_DESCRIPTION_CHARS]}"
        for hit in pool[:BM25_POOL]
    }
    if not docs:
        return []
    scored = hybrid.BM25(list(docs.items())).scores(" ".join(clean))
    ranked = sorted(
        ((key, score) for key, score in scored if score > 0.0), key=lambda pair: (-pair[1], pair[0])
    )
    return [uuid.UUID(key) for key, _ in ranked[:BM25_KEPT]]


def _fuse(rankings: Sequence[tuple[str, list[uuid.UUID]]]) -> list[uuid.UUID]:
    """Reciprocal rank fusion of the rankings that found anything (`hybrid.fuse`)."""
    used = [
        hybrid.Ranking(name, {str(pid): rank for rank, pid in enumerate(ids, start=1)})
        for name, ids in rankings
        if ids
    ]
    if not used:
        return []
    fused = hybrid.fuse(used)
    return [uuid.UUID(key) for key, _ in sorted(fused.items(), key=lambda p: (-p[1], p[0]))]


# --- Building the corrected list ----------------------------------------------


def _items(found: Retrieval) -> list[Passage | Listed]:
    """What was shown and what was listed under it, in order."""
    return [*found.passages, *found.more]


def _ids(found: Retrieval) -> list[uuid.UUID]:
    return [item.posting_id for item in _items(found)]


def _relabel(passages: Sequence[Passage]) -> tuple[Passage, ...]:
    return tuple(replace(p, label=f"P{n}") for n, p in enumerate(passages, start=1))


def _promote(found: Retrieval, labels: tuple[str, ...], reranked_by: str) -> Retrieval:
    """The postings with these labels first, the rest after in order. Nothing else changes."""
    first = [p for p in found.passages if p.label in labels]
    rest = [p for p in found.passages if p.label not in labels]
    return replace(found, passages=_relabel([*first, *rest]), reranked_by=reranked_by)


def _declined(found: Retrieval) -> Retrieval:
    """Nothing shown and nothing listed: main's reply for a search that found nothing."""
    return _restated(found, [], [], reranked_by="crag:incorrect-abstain")


def _restated(
    base: Retrieval, passages: Sequence[Passage], more: Sequence[Listed], *, reranked_by: str
) -> Retrieval:
    """A list the original query's counts no longer describe, with none of them.

    Every count and filter result of the abandoned search goes (the matches, the
    role, title, place, level and sponsorship counts, the postings left out, the
    remote filter), so nothing in the reply describes this list by the old query.
    Kept is what is still true of it: how much of the corpus was read and how
    (`searched`, `unsearchable`, Qwen's coverage and any fallback notice), the
    search area and its waiver, which the rewrite search and the BM25 scan both
    applied, and the companies the question named, with those not hiring.
    """
    every: list[Passage | Listed] = [*passages, *more]
    return Retrieval(
        attempted=True,
        passages=_relabel(passages),
        more=tuple(more),
        job_total=len(every),
        listing_total=sum(item.listing_count for item in every),
        ranked=len(every),
        reranked_by=reranked_by,
        searched=base.searched,
        unsearchable=base.unsearchable,
        area=base.area,
        area_waived=base.area_waived,
        companies=base.companies,
        not_hiring=base.not_hiring,
        qwen_searched=base.qwen_searched,
        lexical_fallback_searched=base.lexical_fallback_searched,
        qwen_only=base.qwen_only,
        qwen_uncovered=base.qwen_uncovered,
        embedding_fallback=base.embedding_fallback,
    )


async def _rebuild(
    session: AsyncSession,
    base: Retrieval,
    ordered: Sequence[uuid.UUID],
    question: str,
    *,
    limit: int,
    reranked_by: str,
    known: dict[uuid.UUID, Passage | Listed],
) -> Retrieval:
    """A new list, `limit` shown and every other one listed, read inside a savepoint.

    It reads the database, so a failure there rolls back to the savepoint and
    is raised for the caller to fall back on main's search.
    """
    order = list(dict.fromkeys(ordered))
    shown_ids, more_ids = order[:limit], order[limit:]
    # A posting shown with an excerpt it does not have yet, or not seen at all.
    unread = [
        *(pid for pid in shown_ids if not isinstance(known.get(pid), Passage)),
        *(pid for pid in more_ids if pid not in known),
    ]
    async with session.begin_nested():
        hits = await retrieve._hits_for(session, unread) if unread else {}
        statuses = await retrieve._application_statuses(session, shown_ids)
    passages = [
        shown
        for pid in shown_ids
        if (shown := _as_shown(pid, known.get(pid), hits.get(pid), statuses.get(pid), question))
    ]
    more = [
        listed for pid in more_ids if (listed := _as_listed(pid, known.get(pid), hits.get(pid)))
    ]
    return _restated(base, passages, more, reranked_by=reranked_by)


def _as_shown(
    pid: uuid.UUID,
    prior: Passage | Listed | None,
    hit: retrieve._Hit | None,
    status: str | None,
    question: str,
) -> Passage | None:
    """A posting to show with an excerpt (labelled later), or None if nothing is known of it.

    The excerpt comes from the posting's row when it was read; what the list
    knew of it (kind, listing count, locations, tier) is carried over.
    """
    if isinstance(prior, Passage):
        return prior
    if hit is not None:
        title, company, location, url = (
            hit.title or "(untitled)",
            hit.company,
            hit.location,
            hit.url,
        )
        text = retrieve.excerpt(hit.description or "", question)
    elif prior is not None:
        title, company, location, url = prior.title, prior.company, prior.location, prior.url
        text = prior.excerpt or prior.title
    else:
        return None
    return Passage(
        label="",
        posting_id=pid,
        title=title,
        company=company,
        location=location,
        url=url,
        excerpt=text,
        application_status=status,
        kind=prior.kind if prior else None,
        listing_count=prior.listing_count if prior else 1,
        locations=prior.locations if prior else (),
        tier=prior.tier if prior else 0,
    )


def _as_listed(
    pid: uuid.UUID, prior: Passage | Listed | None, hit: retrieve._Hit | None
) -> Listed | None:
    """A posting to list under the answer, or None if nothing is known of it."""
    if isinstance(prior, Listed):
        return prior
    if isinstance(prior, Passage):
        return Listed(
            posting_id=pid,
            title=prior.title,
            company=prior.company,
            location=prior.location,
            url=prior.url,
            kind=prior.kind,
            listing_count=prior.listing_count,
            locations=prior.locations,
            tier=prior.tier,
            excerpt=prior.excerpt,
        )
    if hit is None:
        return None
    return Listed(
        posting_id=pid,
        title=hit.title or "(untitled)",
        company=hit.company,
        location=hit.location,
        url=hit.url,
    )


# --- Logs and the trace -------------------------------------------------------


def _trace(
    graded: _Graded | None,
    spent: list[_Usage],
    started: float,
    *,
    corrective_ran: bool,
    abstained: bool = False,
    fell_back: bool = False,
) -> Trace:
    return Trace(
        grade=graded.grade if graded else None,
        relevant_ids=graded.relevant_ids if graded else (),
        model_calls=len(spent),
        prompt_tokens=sum(u.prompt_tokens for u in spent),
        completion_tokens=sum(u.completion_tokens for u in spent),
        ms=round((time.perf_counter() - started) * 1000),
        corrective_ran=corrective_ran,
        abstained=abstained,
        fell_back=fell_back,
    )


def _finish(
    out: Retrieval,
    graded: _Graded,
    spent: list[_Usage],
    started: float,
    *,
    corrective_ran: bool = False,
) -> Outcome:
    abstained = out.reranked_by == "crag:incorrect-abstain"
    trace = _trace(graded, spent, started, corrective_ran=corrective_ran, abstained=abstained)
    log.info(
        "crag.graded",
        grade=trace.grade,
        relevant=len(trace.relevant_ids),
        shown=len(out.passages),
        listed=len(out.more),
        abstained=abstained,
        model_calls=trace.model_calls,
        ms=trace.ms,
    )
    _write_trace(trace)
    return Outcome(out, trace)


def _fell_back(
    found: Retrieval,
    stage: str,
    exc: Exception,
    spent: list[_Usage],
    started: float,
    *,
    graded: _Graded | None = None,
) -> Outcome:
    trace = _trace(graded, spent, started, fell_back=True, corrective_ran=graded is not None)
    reason = str(exc) if isinstance(exc, Malformed) else type(exc).__name__
    log.warning(
        "crag.fell_back", stage=stage, reason=reason, model_calls=trace.model_calls, ms=trace.ms
    )
    _write_trace(trace)
    return Outcome(found, trace)


def _write_trace(trace: Trace) -> None:
    path = os.environ.get(TRACE_ENV)
    if not path:
        return
    row = {
        "approach": "crag",
        "grade": trace.grade,
        "relevant_ids": list(trace.relevant_ids),
        "model_calls": trace.model_calls,
        "prompt_tokens": trace.prompt_tokens,
        "completion_tokens": trace.completion_tokens,
        "ms": trace.ms,
        "corrective_ran": trace.corrective_ran,
        "abstained": trace.abstained,
        "fell_back": trace.fell_back,
    }
    try:
        with Path(path).open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row) + "\n")
    except OSError as exc:
        log.warning("crag.trace_unwritable", error=type(exc).__name__)

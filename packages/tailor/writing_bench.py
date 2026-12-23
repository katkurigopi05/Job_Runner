"""Compare guarded rewriting paths on the fictional writing fixture."""

from __future__ import annotations

import asyncio
import json
import random
import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, fields, replace
from pathlib import Path
from statistics import median
from time import perf_counter
from typing import Literal

from pydantic import BaseModel

from packages.llm.provider import LLMProvider, StubProvider
from packages.llm.router import temperature_for
from packages.tailor import ats, facts, figures, recruiter, technologies
from packages.tailor.bullets import tailorable_lines
from packages.tailor.editorial import EditorialMode
from packages.tailor.guard import SourceCorpus
from packages.tailor.parse import Contact, ParsedResume, parse_text
from packages.tailor.publish import apply_rewrites
from packages.tailor.rewrite import _clean, guard_enforced, tailor_bullets
from packages.tailor.studio import RoleTrack, as_printed, synthesize
from packages.tailor.studio_sources import Source

FIXTURES = Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "writing_bench"
DEFAULT_CALL_LIMIT = 20
DEFAULT_SEED = 240
type Mode = Literal["ordinary", "targeted", "editorial"]
MODES: tuple[Mode, ...] = ("ordinary", "targeted", "editorial")

_TRACKS = {
    "data_ml": RoleTrack.DATA_ML,
    "cloud": RoleTrack.CLOUD_DEVOPS,
}


@dataclass(frozen=True)
class Job:
    id: str
    fit: str
    resume_id: str
    title: str
    company: str
    ad: str
    original: tuple[str, ...]
    backed: tuple[str, ...]
    not_backed: tuple[str, ...]
    project_only: tuple[str, ...]
    track: RoleTrack = RoleTrack.SWE
    #: Terms the ad asks for that the résumé backs in other words (Postgres for PostgreSQL).
    reworded: tuple[str, ...] = ()


def load_jobs(directory: Path = FIXTURES) -> tuple[Job, ...]:
    resumes = {
        row["id"]: row
        for row in json.loads((directory / "resumes.json").read_text(encoding="utf-8"))
    }
    jobs = json.loads((directory / "jobs.json").read_text(encoding="utf-8"))
    return tuple(
        Job(
            id=row["id"],
            fit=row["fit"],
            resume_id=row["resume"],
            title=row["title"],
            company=row["company"],
            ad=row["text"],
            original=tuple(resumes[row["resume"]]["lines"]),
            backed=tuple(row["backed"]),
            not_backed=tuple(row["not_backed"]),
            project_only=tuple(row["project_only"]),
            reworded=tuple(row["reworded"]),
            track=_TRACKS.get(resumes[row["resume"]]["kind"], RoleTrack.SWE),
        )
        for row in jobs
    )


@dataclass(frozen=True)
class Settings:
    provider: str
    model: str
    temperature: float
    call_limit: int
    guard: bool


@dataclass(frozen=True)
class Scores:
    ats_parse: float
    ats_keywords: float
    ats_skills: float
    recruiter_scan: float
    recruiter_qualification: float
    recruiter_credibility: float
    recruiter_technical: float


def _scores(resume: ParsedResume, ad: str) -> Scores:
    scanned = ats.score(resume, ad)
    read = recruiter.score(resume, ad)
    return Scores(
        scanned.parse,
        scanned.keywords,
        scanned.skills,
        read.scan,
        read.qualification,
        read.credibility,
        read.technical,
    )


@dataclass(frozen=True)
class Retention:
    figures_kept: int = 0
    figures_lost: int = 0
    figures_moved: int = 0
    tools_kept: int = 0
    tools_lost: int = 0
    facts_kept: int = 0
    facts_lost: int = 0
    project_only: int = 0
    not_backed: int = 0
    backed_gained: int = 0
    reworded_gained: int = 0


@dataclass(frozen=True)
class Lines:
    changed: int
    refused: int
    failed: int
    unchanged: int
    blocked: int


@dataclass(frozen=True)
class Result:
    job: Job
    mode: Mode
    output: str
    final: Retention
    proposals: Retention
    lines: Lines
    before: Scores
    after: Scores
    calls: int
    seconds: float

    @property
    def budget_exhausted(self) -> bool:
        return self.lines.blocked > 0


@dataclass(frozen=True)
class Comparison:
    settings: Settings
    rows: tuple[Result, ...]


@dataclass(frozen=True)
class _Proposal:
    original: str
    candidate: str
    employer: bool


def prompt_line(prompt: str) -> str:
    """Read the source line from the three rewrite prompts used by the harness."""
    # Ordinary puts its line at the end, after the untrusted ad. Targeted and
    # editorial start with the line. Repairs can repeat it in their feedback.
    if prompt.startswith(("Original bullet:\n", "Line:\n")):
        return prompt.split("\n", 2)[1]
    return prompt.rsplit("\n\nOriginal bullet:\n", 1)[1].split("\n", 1)[0]


class EchoStub(StubProvider):
    """Exercise the rewrite and guard paths without generating new prose."""

    model = "echo"

    async def complete(
        self, system: str, user: str, *, max_tokens: int = 1024, temperature: float = 0
    ) -> str:
        return prompt_line(user)


class _BudgetReached(Exception):
    pass


class _MeteredProvider:
    def __init__(
        self, provider: LLMProvider, settings: Settings, placed: Sequence[tuple[str, str]]
    ) -> None:
        self.provider = provider
        self.settings = settings
        self.name = settings.provider
        self.model = settings.model
        self.calls = 0
        self.blocked: set[str] = set()
        self.proposals: list[_Proposal] = []
        self.employers = {line.strip() for section, line in placed if section == "experience"}

    async def complete(
        self, system: str, user: str, *, max_tokens: int = 1024, temperature: float = 0
    ) -> str:
        original = prompt_line(user)
        if self.calls >= self.settings.call_limit:
            self.blocked.add(original)
            raise _BudgetReached
        self.calls += 1
        raw = await self.provider.complete(
            system, user, max_tokens=max_tokens, temperature=self.settings.temperature
        )
        candidate = _clean(raw, original)
        if user.startswith("Line:\n"):
            candidate = " ".join(candidate.split())
        self.proposals.append(_Proposal(original, candidate, original in self.employers))
        return raw

    async def complete_json[T: BaseModel](self, system: str, user: str, schema: type[T]) -> T:
        raise NotImplementedError("The three writing modes use text completions.")


def _mentions(text: str, term: str) -> bool:
    return bool(re.search(rf"(?<!\w){re.escape(term)}(?!\w)", text, re.IGNORECASE))


def _retention(
    pairs: Iterable[_Proposal], job: Job, listed: frozenset[str], *, document: str | None = None
) -> Retention:
    kept_figures = lost_figures = moved_figures = 0
    kept_tools = lost_tools = kept_facts = lost_facts = 0
    project_only = unsupported = gained = reworded = 0
    for pair in pairs:
        original, candidate = pair.original, pair.candidate
        loss = figures.lost(original, candidate)
        dropped = len(loss.dropped) if loss else 0
        moved = len(figures.moved(original, candidate) or ())
        kept_figures += len({figure.key for figure in figures.read(original)}) - dropped - moved
        lost_figures += dropped
        moved_figures += moved
        tools = len(technologies.dropped(original, candidate, listed))
        lost_tools += tools
        kept_tools += len(technologies.dropped(original, "", listed)) - tools
        missing_facts = len(facts.dropped(original, candidate))
        lost_facts += missing_facts
        kept_facts += len(facts.dropped(original, "")) - missing_facts
        if pair.employer:
            project_only += sum(_mentions(candidate, term) for term in job.project_only)
        if document is None:
            unsupported += sum(_mentions(candidate, term) for term in job.not_backed)
        gained += sum(
            _mentions(candidate, term) and not _mentions(original, term) for term in job.backed
        )
        reworded += sum(
            _mentions(candidate, term) and not _mentions(original, term) for term in job.reworded
        )
    if document is not None:
        unsupported = sum(_mentions(document, term) for term in job.not_backed)
    return Retention(
        figures_kept=kept_figures,
        figures_lost=lost_figures,
        figures_moved=moved_figures,
        tools_kept=kept_tools,
        tools_lost=lost_tools,
        facts_kept=kept_facts,
        facts_lost=lost_facts,
        project_only=project_only,
        not_backed=unsupported,
        backed_gained=gained,
        reworded_gained=reworded,
    )


async def _run(
    mode: Mode,
    job: Job,
    base: ParsedResume,
    before: Scores,
    provider: LLMProvider,
    settings: Settings,
) -> Result:
    placed = tailorable_lines(base)
    model = _MeteredProvider(provider, settings, placed)
    started = perf_counter()
    if mode == "ordinary":
        rewrites = await tailor_bullets(
            model,
            [line for _, line in placed],
            job.ad,
            SourceCorpus.from_resume(base),
            [section for section, _ in placed],
        )
        tailored = apply_rewrites(base, rewrites, posting_text=job.ad)
        lines = [
            (bullet.original, bullet.tailored, bullet.guard_refused, bullet.provider_failed)
            for bullet in rewrites.bullets
        ]
    else:
        draft = await synthesize(
            base,
            Source(base),
            job.ad,
            job.track,
            provider=model,
            editorial=EditorialMode(lambda: model) if mode == "editorial" else None,
        )
        tailored = draft.resume
        lines = [
            (
                bullet.original,
                bullet.tailored,
                bullet.status == "refused",
                bullet.status == "provider failed",
            )
            for bullet in draft.bullets
        ]
    elapsed = perf_counter() - started
    pairs = [
        _Proposal(original, candidate, section == "experience")
        for (section, _), (original, candidate, _, _) in zip(placed, lines, strict=True)
    ]
    changed = sum(pair.original != pair.candidate for pair in pairs)
    printed = as_printed(tailored)
    listed = technologies.inventory(base)
    return Result(
        job=job,
        mode=mode,
        output="\n".join(
            "\n".join((section.title(), *tailored.section(section))) for section in base.sections
        ),
        final=_retention(pairs, job, listed, document=printed.text),
        proposals=_retention(model.proposals, job, listed),
        lines=Lines(
            changed=changed,
            refused=sum(refused for _, _, refused, _ in lines),
            failed=sum(
                failed and original.strip() not in model.blocked for original, _, _, failed in lines
            ),
            unchanged=len(lines) - changed,
            blocked=len(model.blocked),
        ),
        before=before,
        after=_scores(printed, job.ad),
        calls=model.calls,
        seconds=elapsed,
    )


async def compare(
    jobs: Sequence[Job],
    provider: LLMProvider,
    *,
    call_limit: int,
    parallel: int = 1,
    finished: Callable[[Result], None] = lambda _: None,
) -> Comparison:
    """Every job in every mode, `parallel` at a time, in the order given.

    `finished` hears of each result as it lands, so a run that dies keeps what
    it had. Above 1, the seconds include waiting for the other runs.
    """
    if call_limit < 0:
        raise ValueError("The call limit must be nonnegative.")
    if parallel < 1:
        raise ValueError("Run at least one at a time.")
    if not guard_enforced():
        raise ValueError("Set TAILOR_FABRICATION_GUARD=true to run the benchmark.")
    settings = Settings(
        provider.name,
        str(getattr(provider, "model", provider.name)),
        temperature_for("tailor_resume"),
        call_limit,
        True,
    )
    slots = asyncio.Semaphore(parallel)

    async def one(mode: Mode, job: Job, base: ParsedResume, before: Scores) -> Result:
        async with slots:
            row = await _run(mode, job, base, before, provider, settings)
        finished(row)
        return row

    runs = []
    for job in jobs:
        # These fictional sources have no contact block. The text parser can
        # mistake the first heading for a name when there is no such block.
        base = parse_text("\n".join(job.original)).model_copy(update={"contact": Contact()})
        before = _scores(as_printed(base), job.ad)
        runs += [one(mode, job, base, before) for mode in MODES]
    rows = tuple(await asyncio.gather(*runs))
    # A hosted provider learns which model answers only once it has answered.
    model = str(getattr(provider, "model", None) or settings.model)
    return Comparison(replace(settings, model=model), rows)


def _totals(scores: Iterable[Retention]) -> Retention:
    entries = tuple(scores)
    return Retention(
        *(sum(getattr(row, field.name) for row in entries) for field in fields(Retention))
    )


def _counts(kept: Retention) -> str:
    return (
        f"{kept.figures_kept}/{kept.figures_lost}/{kept.figures_moved} | "
        f"{kept.tools_kept}/{kept.tools_lost} | {kept.facts_kept}/{kept.facts_lost} | "
        f"{kept.project_only} | {kept.not_backed} | {kept.backed_gained} | "
        f"{kept.reworded_gained}"
    )


def _table(headings: str, rows: Iterable[str]) -> list[str]:
    return [
        f"| {headings} |",
        "| " + " | ".join("---" for _ in headings.split("|")) + " |",
        *(f"| {row} |" for row in rows),
        "",
    ]


def render(comparison: Comparison) -> str:
    """A Markdown report with job-level call counts and no combined score."""
    settings = comparison.settings
    title = (
        "Stub provider run. This tests the harness and says nothing about writing quality."
        if settings.provider == "stub"
        else "Guarded comparison on fictional jobs using rule-based scores."
    )
    out = [
        title,
        "",
        f"Provider `{settings.provider}`, model `{settings.model}`, "
        f"temperature {settings.temperature:g}, guard on. "
        f"Limit {settings.call_limit} calls per job and mode, including retries.",
        "",
        "Unchanged includes refused, failed, blocked and untouched bullets. "
        "Figures count distinct values per bullet. Moved figures count both sides of a swap. "
        "Backed gains and project-only leaks count term mentions by bullet. "
        "Unsupported terms in final résumés count once per document.",
        "",
        "Times measure each mode through draft assembly. Studio modes include Studio's checks "
        "and preview rendering. Score columns show the median before → after across jobs.",
        "",
    ]
    count_headers = (
        "Figures kept/lost/moved | Tools kept/lost | Facts kept/lost | "
        "Project-only in employer bullets | Unsupported | Backed gained | Reworded gained"
    )
    for fit in ("All jobs", *sorted({row.job.fit for row in comparison.rows})):
        out.extend((f"## {fit}", ""))
        grouped = {
            mode: [
                row
                for row in comparison.rows
                if row.mode == mode and (fit == "All jobs" or row.job.fit == fit)
            ]
            for mode in MODES
        }
        final_rows, proposal_rows, score_rows = [], [], []
        for mode, rows in grouped.items():
            if not rows:
                continue
            lines = [row.lines for row in rows]
            changed = sum(line.changed for line in lines)
            refused = sum(line.refused for line in lines)
            failed = sum(line.failed for line in lines)
            unchanged = sum(line.unchanged for line in lines)
            limited = sum(row.budget_exhausted for row in rows)
            calls = [row.calls for row in rows]
            times = [row.seconds for row in rows]
            retention = _counts(_totals(row.final for row in rows))
            final_rows.append(
                f"{mode} | {len(rows)} | {changed} | {retention} | "
                f"{refused} | {failed} | {unchanged} | {limited} | "
                f"{median(calls):g} / {max(calls)} | {median(times):.4f} / {max(times):.4f}"
            )
            proposal_rows.append(
                f"{mode} | {changed} | {_counts(_totals(row.proposals for row in rows))}"
            )
            changes = []
            for field in fields(Scores):
                before = median(getattr(row.before, field.name) for row in rows)
                after = median(getattr(row.after, field.name) for row in rows)
                changes.append(f"{before:.3f} → {after:.3f}")
            score_rows.append(f"{mode} | " + " | ".join(changes))
        out.extend(
            _table(
                f"Mode | Jobs | Changed | {count_headers} | Refused | Failed | Unchanged | "
                "Jobs blocked by limit | Calls median/worst | Seconds median/worst",
                final_rows,
            )
        )
        out.extend(("Model proposals, including rejected proposals and retries", ""))
        out.extend(_table(f"Mode | Changed in final | {count_headers}", proposal_rows))
        out.extend(
            _table(
                "Mode | ATS parse | ATS keywords | ATS skills | Recruiter scan | "
                "Recruiter qualification | Recruiter credibility | Recruiter technical",
                score_rows,
            )
        )
    out.extend(("## Calls by job", ""))
    out.extend(
        _table(
            "Job | Résumé | Fit | Mode | Calls | Seconds | Completion",
            (
                f"{row.job.id} | {row.job.resume_id} | {row.job.fit} | {row.mode} | "
                f"{row.calls} | {row.seconds:.4f} | "
                + ("Incomplete at shared limit" if row.budget_exhausted else "Finished")
                for row in comparison.rows
            ),
        )
    )
    return "\n".join(out)


def write_packets(comparison: Comparison, directory: Path, *, seed: int = DEFAULT_SEED) -> None:
    """Write one review packet per job and the separate decoding key."""
    directory.mkdir(parents=True, exist_ok=True)
    groups: dict[str, list[Result]] = {}
    for row in comparison.rows:
        groups.setdefault(row.job.id, []).append(row)
    rng = random.Random(seed)
    key = {}
    for job_id, rows in sorted(groups.items()):
        job = rows[0].job
        shuffled = sorted(rows, key=lambda row: row.mode)
        rng.shuffle(shuffled)
        variants = dict(zip("ABC", shuffled, strict=True))
        key[job_id] = {letter: row.mode for letter, row in variants.items()}
        packet = [
            f"# {job.title} · {job.company}",
            "",
            "## Ad",
            "",
            job.ad,
            "",
            "## Original",
            "",
            "```text",
            *job.original,
            "```",
            "",
        ]
        for letter, row in variants.items():
            packet.extend((f"## {letter}", "", "```text", row.output, "```", ""))
        packet.extend(
            (
                "## Review",
                "",
                "Preferred version ______",
                "",
                "Facts lost or changed ______",
                "",
                "Unsupported claims ______",
                "",
                "Clarity and relevance notes ______",
                "",
                "Human review: pending",
                "",
            )
        )
        (directory / f"{job_id}.md").write_text("\n".join(packet), encoding="utf-8")
    (directory / "key.json").write_text(json.dumps(key, indent=2) + "\n", encoding="utf-8")

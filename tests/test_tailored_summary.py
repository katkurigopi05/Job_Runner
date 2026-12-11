"""The summary, tailored to one posting from the résumé's own facts.

Owner, 2026-12-10, from the résumé prompt nine friends were placed with: a
two-to-three line summary written for the posting. Asked for as "built only
from résumé facts, reviewed like any bullet" (`packages/tailor/summary.py`).

What a later change could quietly undo:

- **Built only from résumé facts, whatever the guard switch says.** A posting
  term the résumé does not back, a name no source has, and a raised claim
  are refused with the guard off too. The switch (§2.1, amended 2026-12-01)
  was given for bullets.
- **Joining facts is a summary's job.** With the guard off, a summary that
  sets two of the résumé's facts side by side is kept and listed as
  unverified on the review diff; with it on it is refused, like a bullet.
- **Nothing the summary states is lost**, and it grows by at most a tenth.
- **Off unless `TAILOR_SUMMARY` is on**, and then one call per posting.
"""

from __future__ import annotations

import uuid

import pytest

from packages.core.config import get_settings
from packages.llm.prompts import REGISTRY, TAILOR_SUMMARY_SYSTEM, identify
from packages.tailor.guard import SourceCorpus
from packages.tailor.parse import parse_text
from packages.tailor.rewrite import BulletRewrite, TailorResult
from packages.tailor.summary import (
    MAX_SUMMARY_GROWTH,
    summary_of,
    tailor_summary,
    vet_summary,
)

RESUME = parse_text(
    """\
Jane Doe
jane@example.com
SUMMARY
Data engineer with a B.S. in Computer Science who contributed to warehouse projects. \
Builds data pipelines and warehouses: star schemas on Snowflake, Redshift and BigQuery, \
Talend ETL, Hadoop, Spark, Pig and Hive pipelines.
SKILLS
Data: Snowflake, Redshift, BigQuery, Talend, Hadoop, Spark, Pig, Hive
PROJECTS
Warehouse — Cloud Data Warehouse   [GitHub]
Snowflake, Redshift, BigQuery
Modelled a star schema in Snowflake for 2 million order lines.
"""
)
ORIGINAL = RESUME.sections["summary"][0]
JOB = "Requirements: Spark, Hadoop and Hive; Kafka streaming. You will build data pipelines."
FORBIDDEN = ("Kafka", "streaming")
CORPUS = SourceCorpus.from_resume(RESUME)

#: The owner's own words, Spark's pipelines moved to the front.
REORDERED = (
    "Data engineer with a B.S. in Computer Science who contributed to warehouse projects. "
    "Builds data pipelines and warehouses: Spark, Hadoop, Pig and Hive pipelines, star "
    "schemas on Snowflake, Redshift and BigQuery, and Talend ETL."
)


def _with(old: str, new: str) -> str:
    assert old in ORIGINAL
    return ORIGINAL.replace(old, new)


# --------------------------------------------------------------------------
# What a summary may say
# --------------------------------------------------------------------------


def test_a_reordered_summary_is_kept_and_its_joins_are_listed_with_the_guard_off() -> None:
    accepted, reason, unverified = vet_summary(
        ORIGINAL, REORDERED, CORPUS, FORBIDDEN, enforced=False
    )

    assert accepted, reason
    assert unverified and all("combines" in note for note in unverified)


def test_with_the_guard_on_a_summary_that_joins_facts_is_refused_like_a_bullet() -> None:
    accepted, reason, _ = vet_summary(ORIGINAL, REORDERED, CORPUS, FORBIDDEN, enforced=True)

    assert not accepted
    assert reason is not None and "combines" in reason


@pytest.mark.parametrize(
    "candidate, refusal",
    [
        pytest.param(
            _with("Spark, Pig", "Spark, Kafka, Pig"), "from the posting", id="posting-term"
        ),
        pytest.param(
            _with("warehouse projects", "warehouse projects at Google"),
            "Google",
            id="no-source-has-it",
        ),
        pytest.param(_with("contributed to", "led"), "led", id="raised-claim"),
    ],
)
@pytest.mark.parametrize("enforced", [True, False], ids=["guard-on", "guard-off"])
def test_a_summary_is_built_only_from_resume_facts_whatever_the_switch(
    candidate: str, refusal: str, enforced: bool
) -> None:
    accepted, reason, unverified = vet_summary(
        ORIGINAL, candidate, CORPUS, FORBIDDEN, enforced=enforced
    )

    assert not accepted
    assert reason is not None and refusal in reason
    assert unverified == []


def test_a_summary_that_drops_what_it_stated_is_refused() -> None:
    candidate = _with("star schemas on Snowflake, Redshift and BigQuery, ", "")

    accepted, reason, _ = vet_summary(ORIGINAL, candidate, CORPUS, FORBIDDEN, enforced=False)

    assert not accepted
    assert reason is not None and "drops" in reason


def test_a_summary_may_grow_by_a_tenth_and_no_more() -> None:
    room = int(len(ORIGINAL) * (MAX_SUMMARY_GROWTH - 1))
    padded = ORIGINAL.replace("Data engineer", "Data engineer" + " data" * (room // 5 + 2), 1)

    accepted, reason, _ = vet_summary(ORIGINAL, padded, CORPUS, FORBIDDEN, enforced=False)

    assert len(padded) > len(ORIGINAL) * MAX_SUMMARY_GROWTH
    assert not accepted
    assert reason is not None and "longer" in reason


# --------------------------------------------------------------------------
# Asking for one
# --------------------------------------------------------------------------


class Scripted:
    name = "stub"
    model = None

    def __init__(self, answer: str | Exception) -> None:
        self.answer = answer
        self.calls: list[tuple[str, str]] = []

    async def complete(self, system: str, user: str, **_: object) -> str:
        self.calls.append((system, user))
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


async def test_the_model_is_asked_with_the_summary_prompt_and_the_terms() -> None:
    provider = Scripted(REORDERED)

    rewrite = await tailor_summary(provider, RESUME, JOB, CORPUS, enforced=False)

    assert rewrite is not None and rewrite.changed
    assert rewrite.tailored == REORDERED
    assert rewrite.unverified
    ((system, user),) = provider.calls
    assert system == TAILOR_SUMMARY_SYSTEM.text
    assert "SUPPORTED TERMS" in user and "Spark" in user
    assert "OFF-LIMITS TERMS" in user and "Kafka" in user
    assert ORIGINAL in user


async def test_with_the_guard_off_the_posting_terms_are_still_off_limits() -> None:
    provider = Scripted(REORDERED)

    await tailor_summary(provider, RESUME, JOB, CORPUS, enforced=False)

    ((_, user),) = provider.calls
    assert "OFF-LIMITS TERMS" in user
    assert "NOT ON THE RÉSUMÉ" not in user


async def test_a_refused_summary_keeps_the_owners() -> None:
    provider = Scripted(_with("Spark, Pig", "Spark, Kafka, Pig"))

    rewrite = await tailor_summary(provider, RESUME, JOB, CORPUS, enforced=False)

    assert rewrite is not None
    assert rewrite.tailored == ORIGINAL and not rewrite.changed
    assert rewrite.guard_refused


async def test_a_provider_that_never_answered_is_not_a_refusal() -> None:
    rewrite = await tailor_summary(Scripted(TimeoutError()), RESUME, JOB, CORPUS, enforced=False)

    assert rewrite is not None
    assert rewrite.provider_failed and not rewrite.guard_refused
    assert rewrite.tailored == ORIGINAL


async def test_no_summary_no_call() -> None:
    resume = parse_text("Jane Doe\njane@example.com\nSKILLS\nData: Spark\n")
    provider = Scripted(REORDERED)

    assert summary_of(resume) is None
    assert await tailor_summary(provider, resume, JOB, CORPUS, enforced=False) is None
    assert provider.calls == []


def test_the_summary_prompt_is_registered_for_the_audit_trail() -> None:
    assert TAILOR_SUMMARY_SYSTEM in REGISTRY
    assert identify(TAILOR_SUMMARY_SYSTEM.text) is TAILOR_SUMMARY_SYSTEM
    assert TAILOR_SUMMARY_SYSTEM.task == "tailor_resume"


# --------------------------------------------------------------------------
# On the page and on the review screen
# --------------------------------------------------------------------------


def _result(summary: BulletRewrite | None) -> TailorResult:
    return TailorResult(bullets=[], summary=summary)


def test_a_kept_summary_is_written_onto_the_resume() -> None:
    from packages.tailor.publish import apply_rewrites

    tailored = apply_rewrites(
        RESUME, _result(BulletRewrite(original=ORIGINAL, tailored=REORDERED, changed=True))
    )

    assert tailored.sections["summary"] == [REORDERED]
    assert RESUME.sections["summary"] == [ORIGINAL], "the source is not changed"
    assert tailored.raw_lines == RESUME.raw_lines


def test_a_refused_summary_leaves_the_resume_as_it_was() -> None:
    from packages.tailor.publish import apply_rewrites

    refused = BulletRewrite(original=ORIGINAL, tailored=ORIGINAL, rejected_reason="no")

    assert apply_rewrites(RESUME, _result(refused)).sections["summary"] == [ORIGINAL]


def test_the_review_diff_shows_the_summary_first_with_what_is_unverified() -> None:
    from packages.tailor.diff import summarize

    summary = BulletRewrite(
        original=ORIGINAL, tailored=REORDERED, changed=True, unverified=["combines x and y"]
    )
    bullet = BulletRewrite(original="Built a.", tailored="Built b.", changed=True)

    diff = summarize(TailorResult(bullets=[bullet], summary=summary))

    assert [change.tailored for change in diff.changes] == [REORDERED, "Built b."]
    assert diff.changes[0].unverified == ["combines x and y"]


# --------------------------------------------------------------------------
# The switch
# --------------------------------------------------------------------------


@pytest.fixture
def summary_on(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("TAILOR_SUMMARY", "true")
    get_settings.cache_clear()
    yield
    monkeypatch.undo()
    get_settings.cache_clear()


def test_the_summary_is_off_as_shipped() -> None:
    assert get_settings().tailor_summary is False


async def _tailored_with_summary():
    from packages.tailor.dispatch import tailor

    provider = Scripted(REORDERED)
    built: list[Scripted] = []

    def factory() -> Scripted:
        built.append(provider)
        return provider

    tailored = await tailor(factory, RESUME, JOB, mode="targeted")
    assert len(built) == 1, "one provider, built for the summary"
    assert any(system == TAILOR_SUMMARY_SYSTEM.text for system, _ in provider.calls)
    return tailored


async def test_targeted_tailoring_asks_for_the_summary_when_it_is_on(summary_on) -> None:
    """With nothing for a bullet to gain, targeted mode builds no provider;
    the summary is a call of its own and builds one. The suite runs with the
    guard on, so the join is refused and counted like a bullet's refusal."""
    from packages.tailor.dispatch import plan_needed_calls

    tailored = await _tailored_with_summary()

    summary = tailored.result.summary
    assert summary is not None and summary.guard_refused
    assert tailored.result.rejected >= 1
    assert summary.rejected_reason in tailored.refusals
    assert tailored.calls >= 1
    assert plan_needed_calls(RESUME, JOB, mode="targeted") >= 1


async def test_with_the_guard_off_the_joined_summary_is_kept_and_counted(
    summary_on, monkeypatch
) -> None:
    monkeypatch.setenv("TAILOR_FABRICATION_GUARD", "false")
    get_settings.cache_clear()

    tailored = await _tailored_with_summary()

    summary = tailored.result.summary
    assert summary is not None and summary.changed and summary.unverified
    assert tailored.result.unverified >= 1


async def test_with_it_off_no_summary_is_asked_for() -> None:
    from packages.tailor.dispatch import tailor

    built: list[object] = []

    def factory() -> Scripted:
        built.append(object())
        return Scripted(REORDERED)

    tailored = await tailor(factory, RESUME, "Requirements: Kafka.", mode="targeted")

    assert tailored.result.summary is None
    assert built == []


def _key() -> str | None:
    from packages.tailor.cache import tailoring_key

    return tailoring_key(
        source_resume_id=uuid.UUID(int=1),
        content_hash="posting-hash",
        projects=None,
        provider="stub",
        model=None,
    )


def test_a_tailoring_with_its_summary_is_not_served_without_it(monkeypatch) -> None:
    without = _key()
    monkeypatch.setenv("TAILOR_SUMMARY", "true")
    get_settings.cache_clear()
    try:
        with_summary = _key()
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()

    assert with_summary != without
    assert _key() == without

"""A refused rewrite is asked for once more, with the reason (brief 290)."""

from __future__ import annotations

import uuid

import pytest
import structlog

from packages.core.config import get_settings
from packages.core.models import Project
from packages.llm import audit, prompts
from packages.llm.prompts import Prompt, identify
from packages.tailor import repair
from packages.tailor.cache import tailoring_key
from packages.tailor.guard import SourceCorpus
from packages.tailor.keywords import analyze
from packages.tailor.project_rewrite import rewrite_projects
from packages.tailor.rewrite import BulletRewrite, tailor_bullet, tailor_bullets

LINE = "Built backend services in Python for 12 warehouse teams."
GOOD = "Developed backend services in Python for 12 warehouse teams."
INVENTS = "Built backend services in Python and Kafka for 12 warehouse teams."
INVENTS_TWO = "Built backend services in Python, Kafka and Terraform for 12 warehouse teams."
DROPS = "Built backend services in Python for warehouse teams."


class Scripted:
    """Answers in order. An exception in the script is raised."""

    name = "scripted"

    def __init__(self, *answers: str | Exception) -> None:
        self.answers = answers
        self.calls: list[tuple[str, str]] = []

    async def complete(self, system: str, user: str, **_: object) -> str:
        self.calls.append((system, user))
        answer = self.answers[len(self.calls) - 1]
        if isinstance(answer, Exception):
            raise answer
        return answer


@pytest.fixture
def guard_off(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("TAILOR_FABRICATION_GUARD", "false")
    get_settings.cache_clear()
    yield
    monkeypatch.undo()
    get_settings.cache_clear()


async def _tailor(model: Scripted, line: str = LINE) -> BulletRewrite:
    return await tailor_bullet(model, line, "Backend engineer", SourceCorpus.from_texts(line))


# --- the second try --------------------------------------------------------


async def test_a_refused_line_is_repaired_and_is_not_a_refusal() -> None:
    model = Scripted(INVENTS, GOOD)

    result = await tailor_bullets(model, [LINE], "Backend engineer", SourceCorpus.from_texts(LINE))

    row = result.bullets[0]
    assert (row.tailored, row.changed, row.attempts) == (GOOD, True, 2)
    assert row.rejected_reason is None and row.repair_refused_reason is None
    assert (result.rejected, result.provider_failures, result.unverified) == (0, 0, 0)


async def test_the_second_request_carries_the_first_the_line_and_the_reason() -> None:
    model = Scripted(DROPS, GOOD)

    await _tailor(model)

    (_, first), (system, second) = model.calls
    assert second.startswith(first)
    assert DROPS in second[len(first) :]
    assert "Keep '12'" in second[len(first) :]
    assert system == prompts.TAILOR_REPAIR_SYSTEM.text


async def test_a_good_first_answer_is_asked_for_once() -> None:
    model = Scripted(GOOD)

    row = await _tailor(model)

    assert (row.tailored, row.attempts, len(model.calls)) == (GOOD, 1, 1)


async def test_two_refusals_keep_the_first_result_and_both_reasons() -> None:
    model = Scripted(INVENTS, DROPS, GOOD)

    row = await _tailor(model)

    assert len(model.calls) == row.attempts == 2
    assert row.tailored == LINE and row.guard_refused and not row.changed
    assert row.rejected_reason and "Kafka" in row.rejected_reason
    assert row.repair_refused_reason and "12" in row.repair_refused_reason
    assert row.dropped_figures == [], "the first refusal dropped none"


async def test_the_second_try_meets_the_wider_claim_check_too() -> None:
    wider = LINE[:-1] + ", ensuring system reliability."
    model = Scripted(INVENTS, wider)

    row = await _tailor(model)

    assert row.tailored == LINE
    assert row.repair_refused_reason and "reliability" in row.repair_refused_reason


async def test_a_second_answer_that_returns_the_line_is_unchanged_not_refused() -> None:
    row = await _tailor(Scripted(INVENTS, LINE))

    assert (row.tailored, row.changed, row.rejected_reason, row.attempts) == (LINE, False, None, 2)


# --- when there is no second try -------------------------------------------


@pytest.mark.parametrize("answer", [RuntimeError("down"), "", "  ", LINE, LINE.rstrip(".")])
async def test_no_second_try(answer: str | Exception) -> None:
    model = Scripted(answer, GOOD)

    row = await _tailor(model)

    assert len(model.calls) == row.attempts == 1
    assert row.tailored == LINE


async def test_a_failure_on_the_second_try_leaves_the_first_refusal() -> None:
    row = await _tailor(Scripted(INVENTS, RuntimeError("down")))

    assert row.attempts == 2 and row.guard_refused and not row.provider_failed
    assert row.rejected_reason and "Kafka" in row.rejected_reason
    assert row.repair_refused_reason is None


# --- kept and marked (guard off) -------------------------------------------


async def test_a_marked_line_takes_a_second_answer_with_fewer_marks(guard_off: None) -> None:
    model = Scripted(INVENTS, GOOD)

    row = await _tailor(model)

    assert (row.tailored, row.unverified, row.attempts) == (GOOD, [], 2)
    assert model.calls[1][0] == prompts.TAILOR_UNGUARDED_REPAIR_SYSTEM.text


@pytest.mark.parametrize("second", [INVENTS_TWO, INVENTS, DROPS, LINE, "", RuntimeError("down")])
async def test_a_marked_line_stays_when_the_second_is_no_better(
    guard_off: None, second: str | Exception
) -> None:
    model = Scripted(INVENTS, second)

    row = await _tailor(model)

    assert len(model.calls) == row.attempts == 2
    assert row.tailored == INVENTS and row.changed and row.unverified
    assert row.rejected_reason is None and not row.provider_failed


async def test_the_job_terms_the_owner_asked_for_are_never_taken_out(guard_off: None) -> None:
    """With the guard off the posting's terms are offered on purpose (2026-12-01)."""
    corpus = SourceCorpus.from_texts(LINE)
    posting = "Backend engineer. Python, Kafka and Terraform."
    terms = analyze(posting, corpus)

    kept = Scripted(INVENTS, GOOD)
    row = await tailor_bullet(kept, LINE, posting, corpus, terms)
    assert (row.tailored, row.attempts, len(kept.calls)) == (INVENTS, 1, 1)
    assert row.unverified

    raised = INVENTS.replace("Built", "Led and built")
    model = Scripted(raised, GOOD)
    row = await tailor_bullet(model, LINE, posting, corpus, terms)
    assert row.tailored == raised and "'Kafka'" not in model.calls[-1][1].split("WHAT TO")[-1]


async def test_what_the_guard_off_still_refuses_is_refused_on_both_tries(guard_off: None) -> None:
    row = await _tailor(Scripted(DROPS, DROPS))

    assert row.tailored == LINE and row.guard_refused and row.dropped_figures == ["12"]


# --- the instruction -------------------------------------------------------


@pytest.mark.parametrize(
    ("reason", "expected"),
    [
        (
            "drops 'Pillow', 'Tkinter' — the résumé lists it and the rewrite does not mention it",
            "Keep 'Pillow', 'Tkinter'",
        ),
        (
            "drops the figure '40%' — the bullet states it and the rewrite does not",
            "Keep '40%'",
        ),
        ("changes the figure '40%': the rewrite says '45%'", "Keep '40%'"),
        ("adds 'ensuring', 'reliability', which your line does not say", "Leave out 'ensuring'"),
        ("adds 'designed' as a second thing you did", "Leave out 'designed'"),
        ("says 'enterprise', which is more than your line says", "Leave out 'enterprise'"),
        ("names 'kafka'; this entry does not", "Leave out 'kafka'"),
        (
            "takes 'payment' from the posting; the résumé does not support it",
            "Leave out 'payment'",
        ),
        (
            "2 unsupported: proper_noun 'Kafka': does not appear in x; "
            'noun "team\'s lead": does not appear in x',
            "Leave out 'Kafka', \"team's lead\"",
        ),
        ("leaves out 'helped', which says the work was shared", "Keep 'helped'"),
        (
            "keeps only 40% of the original's wording; that is a replacement, not a rewrite",
            "Stay closer to the original bullet",
        ),
        (
            "raises claim strength from 'building' to 'built'; the original bullet does not "
            "support that completion or ownership",
            "Keep 'building'",
        ),
        ("some check added later", "some check added later"),
    ],
)
def test_a_reason_becomes_an_instruction(reason: str, expected: str) -> None:
    told = repair.instruction(reason)
    assert told is not None and expected in told


@pytest.mark.parametrize("reason", sorted(repair.NOT_REPAIRABLE))
def test_a_reason_with_nothing_to_correct_gives_no_instruction(reason: str) -> None:
    assert repair.instruction(reason) is None
    assert repair.request("first", "line", (reason,)) is None


# --- prompt, cache key, audit, logs, counts --------------------------------


@pytest.mark.parametrize("enforced", [True, False])
def test_the_repair_prompt_is_registered_and_keeps_the_first_ones_rules(enforced: bool) -> None:
    found = identify(repair.system_prompt(enforced))
    base = prompts.TAILOR_SYSTEM if enforced else prompts.TAILOR_UNGUARDED_SYSTEM

    assert found is not None and found.task == "tailor_resume" and found.name != base.name
    assert found.text.startswith(base.text)


async def test_the_audit_line_names_the_repair_prompt(tmp_path, monkeypatch) -> None:
    from packages.llm.provider import StubProvider

    monkeypatch.setattr(audit, "audit_path", lambda: tmp_path / "trail.jsonl")
    await tailor_bullet(
        StubProvider({"Built": INVENTS}), LINE, "Backend", SourceCorpus.from_texts(LINE)
    )

    assert [entry.prompt_name for entry in audit.read_trail()] == ["tailor.system", "tailor.repair"]


def _key() -> str | None:
    return tailoring_key(
        source_resume_id=uuid.UUID(int=1),
        content_hash="abc",
        projects=None,
        provider="stub",
        model="m",
    )


def _changed(name: str) -> Prompt:
    return Prompt(name=name, version=99, text="other text", task="tailor_resume")


def test_a_changed_repair_prompt_changes_the_cache_key(monkeypatch) -> None:
    before = _key()
    monkeypatch.setattr("packages.tailor.cache.TAILOR_REPAIR_SYSTEM", _changed("tailor.repair"))
    assert _key() != before


@pytest.mark.parametrize("name", ["TAILOR_UNGUARDED_SYSTEM", "TAILOR_UNGUARDED_REPAIR_SYSTEM"])
def test_a_changed_guard_off_prompt_changes_the_guard_off_key(
    guard_off: None, monkeypatch, name: str
) -> None:
    before = _key()
    monkeypatch.setattr(f"packages.tailor.cache.{name}", _changed("x"))
    assert _key() != before


@pytest.mark.parametrize("second", [GOOD, DROPS, INVENTS, RuntimeError("Kafka")])
async def test_nothing_logged_quotes_the_line(second: str | Exception) -> None:
    with structlog.testing.capture_logs() as logs:
        await _tailor(Scripted(INVENTS, second))
        await _tailor(Scripted(LINE[:-1] + ", ensuring system reliability.", second))

    assert logs
    for word in ("Kafka", "Python", "warehouse", "reliability", "'12'"):
        assert word not in str(logs)


async def test_a_projects_second_try_is_counted_as_a_call() -> None:
    project = Project(id=uuid.uuid4(), name="Depot", description=LINE, is_fork=False)
    model = Scripted(INVENTS, GOOD)

    rows, calls = await rewrite_projects(model, [project], "Backend engineer")

    assert rows[0].tailored == GOOD
    assert calls == len(model.calls) == 2

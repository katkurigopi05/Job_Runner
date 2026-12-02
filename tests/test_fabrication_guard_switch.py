"""TAILOR_FABRICATION_GUARD (CLAUDE.md §2.1, amended 2026-12-01).

Off, the checks that refuse a rewrite for saying what the résumé does not
back are waived and recorded. The checks that refuse a rewrite for losing what
the résumé says still refuse. On, `vet` is what it was before the switch.
"""

import uuid

import pytest

from packages.core.config import get_settings
from packages.llm.prompts import TAILOR_SYSTEM, TAILOR_UNGUARDED_SYSTEM
from packages.llm.provider import StubProvider
from packages.tailor.cache import tailoring_key
from packages.tailor.diff import summarize
from packages.tailor.guard import SourceCorpus
from packages.tailor.keywords import TermReport
from packages.tailor.rewrite import TailorResult, tailor_bullet, vet

PYTHON_BULLET = "Built backend services in Python."


@pytest.fixture
def guard_off(monkeypatch: pytest.MonkeyPatch):
    """The owner's setting, read from the environment as `.env` would give it."""
    monkeypatch.setenv("TAILOR_FABRICATION_GUARD", "false")
    get_settings.cache_clear()
    yield
    monkeypatch.undo()
    get_settings.cache_clear()


# Each pair is refused by a different invention check when the guard enforces.
INVENTIONS = [
    pytest.param(
        "Built backend payment services in Python.",
        ("payment",),
        "from the posting",
        id="borrowed-posting-term",
    ),
    pytest.param(
        "Built backend services in Python and Kafka.",
        (),
        "unsupported",
        id="entity-no-source-has",
    ),
]


@pytest.mark.parametrize(("candidate", "forbidden", "reason_text"), INVENTIONS)
def test_an_enforcing_guard_refuses_invention(
    candidate: str, forbidden: tuple[str, ...], reason_text: str
) -> None:
    accepted, reason, _ = vet(
        PYTHON_BULLET, candidate, SourceCorpus.from_texts(PYTHON_BULLET), forbidden
    )

    assert not accepted
    assert reason and reason_text in reason


@pytest.mark.parametrize(("candidate", "forbidden", "reason_text"), INVENTIONS)
def test_guard_off_keeps_invention_and_records_it(
    candidate: str, forbidden: tuple[str, ...], reason_text: str
) -> None:
    accepted, reason, report = vet(
        PYTHON_BULLET,
        candidate,
        SourceCorpus.from_texts(PYTHON_BULLET),
        forbidden,
        fabrication_guard=False,
    )

    assert accepted
    assert reason is None
    assert any(reason_text in waived for waived in report.waived)


def test_guard_off_keeps_a_raised_claim_and_records_it() -> None:
    original = "Designing a search engine in Python."

    accepted, _, report = vet(
        original,
        "Built a search engine in Python.",
        SourceCorpus.from_texts(original),
        fabrication_guard=False,
    )

    assert accepted
    assert any("claim strength" in waived for waived in report.waived)


def test_guard_off_still_refuses_a_dropped_figure() -> None:
    original = "Cut API latency 40% in Python services."

    accepted, reason, _ = vet(
        original,
        "Cut API latency in Python services.",
        SourceCorpus.from_texts(original),
        fabrication_guard=False,
    )

    assert not accepted
    assert reason and "40%" in reason


def test_guard_off_still_refuses_a_replaced_bullet() -> None:
    accepted, reason, _ = vet(
        PYTHON_BULLET,
        "Managed quarterly vendor negotiations for regional offices.",
        SourceCorpus.from_texts(PYTHON_BULLET),
        fabrication_guard=False,
    )

    assert not accepted
    assert reason and "replacement" in reason


def test_a_clean_rewrite_waives_nothing() -> None:
    accepted, _, report = vet(
        PYTHON_BULLET,
        "Built Python backend services.",
        SourceCorpus.from_texts(PYTHON_BULLET),
        fabrication_guard=False,
    )

    assert accepted
    assert report.waived == ()


def test_the_suite_runs_with_the_guard_on() -> None:
    # tests/conftest.py pins it, so test_no_fabrication.py gates the guard
    # and not whatever the owner's .env says.
    assert get_settings().tailor_fabrication_guard is True


@pytest.mark.usefixtures("guard_off")
def test_vet_reads_the_setting_when_not_told() -> None:
    accepted, _, report = vet(
        PYTHON_BULLET,
        "Built backend services in Python and Kafka.",
        SourceCorpus.from_texts(PYTHON_BULLET),
    )

    assert accepted
    assert report.waived


@pytest.mark.usefixtures("guard_off")
async def test_a_kept_rewrite_carries_what_the_guard_found_to_review() -> None:
    candidate = "Built backend services in Python and Kafka."

    rewrite = await tailor_bullet(
        StubProvider({"Original bullet:": candidate}),
        PYTHON_BULLET,
        "Python and Kafka engineer",
        SourceCorpus.from_texts(PYTHON_BULLET),
    )
    summary = summarize(TailorResult(bullets=[rewrite]))

    assert rewrite.tailored == candidate
    assert not rewrite.guard_refused
    assert rewrite.unverified
    assert summary.unverified == 1
    assert summary.changes[0].unverified == rewrite.unverified


async def test_an_enforcing_guard_keeps_the_original_line() -> None:
    rewrite = await tailor_bullet(
        StubProvider({"Original bullet:": "Built backend services in Python and Kafka."}),
        PYTHON_BULLET,
        "Python and Kafka engineer",
        SourceCorpus.from_texts(PYTHON_BULLET),
    )

    assert rewrite.tailored == PYTHON_BULLET
    assert rewrite.guard_refused
    assert rewrite.unverified == []


KAFKA_TERMS = TermReport(supported=["Python"], missing=["Kafka"])


async def _prompt_sent() -> tuple[str, str]:
    provider = StubProvider({"Original bullet:": PYTHON_BULLET})
    await tailor_bullet(
        provider,
        PYTHON_BULLET,
        "Python and Kafka engineer",
        SourceCorpus.from_texts(PYTHON_BULLET),
        KAFKA_TERMS,
    )
    return provider.calls[-1]


async def test_an_enforcing_guard_tells_the_model_unbacked_terms_are_off_limits() -> None:
    system, user = await _prompt_sent()

    assert system == TAILOR_SYSTEM.text
    assert "OFF-LIMITS TERMS (never use):\nKafka" in user


@pytest.mark.usefixtures("guard_off")
async def test_guard_off_offers_the_model_unbacked_terms() -> None:
    system, user = await _prompt_sent()

    assert system == TAILOR_UNGUARDED_SYSTEM.text
    assert "OFF-LIMITS" not in user and "never use" not in system.lower()
    assert "POSTING TERMS NOT ON THE RÉSUMÉ" in user
    assert user.split("POSTING TERMS NOT ON THE RÉSUMÉ", 1)[1].splitlines()[1] == "Kafka"


def test_the_guard_off_prompt_still_asks_for_what_vet_still_refuses() -> None:
    text = " ".join(TAILOR_UNGUARDED_SYSTEM.text.split())

    assert "every tool, technology, number and name" in text
    assert "same work" in text and "same length" in text


def _key() -> str | None:
    return tailoring_key(
        source_resume_id=uuid.UUID(int=1),
        content_hash="posting-hash",
        projects=None,
        provider="stub",
        model=None,
    )


def test_a_tailoring_made_with_the_guard_off_is_not_served_with_it_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    enforced = _key()
    monkeypatch.setenv("TAILOR_FABRICATION_GUARD", "false")
    get_settings.cache_clear()
    try:
        waived = _key()
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()

    assert enforced is not None and waived is not None
    assert enforced != waived
    assert _key() == enforced

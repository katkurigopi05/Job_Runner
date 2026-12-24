"""Qwen4 beside the guard on a rewrite (`packages/tailor/second_opinion.py`)."""

from __future__ import annotations

import json
import uuid

import pytest
from pydantic import SecretStr

from packages.core.config import get_settings
from packages.llm import prompts
from packages.llm.cards import CARDS
from packages.llm.kaggle import HELPERS, Connection, KaggleProvider
from packages.llm.privacy import protect_provider
from packages.tailor.cache import tailoring_key
from packages.tailor.guard import SourceCorpus
from packages.tailor.publish import unanswered
from packages.tailor.rewrite import BulletRewrite, TailorResult, tailor_bullet

QWEN4 = next(card.id for card in CARDS.values() if card.checks_rewrites)
OTHER = next(card.id for card in CARDS.values() if not card.checks_rewrites)
LINE = "Checked the 14 event posters for typing errors before print."
REWORDED = "Proofread the 14 event posters for typing errors before print."
KEPT_BY_GUARD = "Before print, checked the 14 event posters for typing errors."


class Qwen:
    """Writes the scripted rewrites in order and gives the scripted opinions in order."""

    name = "kaggle"

    def __init__(self, rewrites: list[str], opinions: list[object], model: str = QWEN4) -> None:
        self.model = model
        self.rewrites = iter(rewrites)
        self.opinions = iter(opinions)
        self.asked: list[str] = []
        self.requests: list[str] = []

    async def complete(self, system: str, user: str, **_: object) -> str:
        if system != prompts.TAILOR_SECOND_OPINION.text:
            self.requests.append(user)
            return next(self.rewrites)
        self.asked.append(user)
        opinion = next(self.opinions)
        if isinstance(opinion, Exception):
            raise opinion
        if isinstance(opinion, str):
            return opinion
        said = "none" if opinion else "it names another event"
        return json.dumps({"difference": said, "same_facts": opinion})


async def _tailor(model: Qwen, line: str = LINE) -> BulletRewrite:
    return await tailor_bullet(model, line, "Print shop", SourceCorpus.from_texts(line))


async def test_it_keeps_a_wording_the_guard_refused_and_says_so() -> None:
    model = Qwen([REWORDED], [True])

    row = await _tailor(model)

    assert (row.tailored, row.changed, row.unverified) == (REWORDED, True, [])
    assert row.cleared_reason and "Proofread" in row.cleared_reason
    assert (row.attempts, row.opinions, len(model.asked)) == (1, 1, 1)


async def test_it_refuses_a_line_the_guard_kept_and_the_second_try_hears_why() -> None:
    model = Qwen([KEPT_BY_GUARD, KEPT_BY_GUARD], [False, False])

    row = await _tailor(model)

    assert row.tailored == LINE and row.guard_refused and not row.provider_failed
    assert row.rejected_reason and "it names another event" in row.rejected_reason
    assert "it names another event" in model.requests[1]
    assert (row.attempts, row.opinions) == (2, 2)


@pytest.mark.parametrize(
    "candidate",
    [
        "Checked the event posters for typing errors before print.",
        "Checked the 41 event posters for typing errors before print.",
        "Checked the 14 event posters for typing errors in Scribus before print.",
        "Checked the 14 event posters for typing errors in Python before print.",
        "Led checks of the 14 event posters for typing errors before print.",
        "Checked the 14 event posters for [company] before print.",
    ],
    ids=["lost figure", "changed figure", "new name", "known tool", "raised claim", "blank"],
)
async def test_these_are_never_its_call(candidate: str) -> None:
    model = Qwen([candidate, candidate], [True, True])

    row = await _tailor(model)

    assert row.tailored == LINE and row.guard_refused
    assert model.asked == [] and row.opinions == 0


@pytest.mark.parametrize(
    ("line", "candidate", "asked"),
    [
        ("Saved 9 maps as Portable Document Format files.", "Saved 9 maps as PDF files.", True),
        ("Wrote 5 general purpose user guides.", "Wrote 5 GPU guides.", True),
        # Initials cover the name and nothing else that went missing.
        ("Saved 9 maps as Portable Document Format files.", "Saved maps as PDF files.", False),
        # SQL is a tool, whatever words its letters could come from.
        ("Kept a sample quality log for 3 tanks.", "Kept a SQL for 3 tanks.", False),
        # These words are not in the line at all.
        ("Saved 9 maps as files.", "Saved 9 maps as PDF files.", False),
    ],
)
async def test_a_short_name_is_kept_only_when_it_agrees(
    line: str, candidate: str, asked: bool
) -> None:
    refused = await _tailor(Qwen([candidate, candidate], [False, False]), line)
    model = Qwen([candidate, candidate], [True, True])
    row = await _tailor(model, line)

    assert refused.tailored == line and refused.guard_refused
    assert (row.tailored == candidate, bool(model.asked)) == (asked, asked)


async def test_a_rank_another_line_holds_is_not_its_call_either() -> None:
    corpus = SourceCorpus.from_texts(LINE, "Led the print shop's safety walk.")
    candidate = "Led checks of the 14 event posters for typing errors before print."
    model = Qwen([candidate, candidate], [True, True])

    row = await tailor_bullet(model, LINE, "Print shop", corpus)

    assert row.tailored == LINE and model.asked == []


async def test_another_lines_work_is_not_its_call() -> None:
    # The guard refused the scanner because the owner's other line says it of
    # the tickets. That is a claim about the posters and not a wording.
    corpus = SourceCorpus.from_texts(LINE, "Sorted the raffle tickets with a barcode scanner.")
    candidate = (
        "Checked the 14 event posters for typing errors with a scanner before print."
    )
    model = Qwen([candidate, candidate], [True, True])

    row = await tailor_bullet(model, LINE, "Print shop", corpus)

    assert row.tailored == LINE and model.asked == []


@pytest.mark.parametrize("answer", [RuntimeError("down"), "I think so", '{"same_facts": "maybe"}'])
async def test_with_no_answer_the_guard_decides_alone(answer: object) -> None:
    kept = await _tailor(Qwen([KEPT_BY_GUARD], [answer]))
    refused = await _tailor(Qwen([REWORDED, REWORDED], [answer, answer]))

    assert kept.tailored == KEPT_BY_GUARD and kept.cleared_reason is None
    assert refused.tailored == LINE and refused.guard_refused
    # It may be sent and not reused: the next run asks again.
    assert [unanswered(TailorResult(bullets=[row])) for row in (kept, refused)] == [1, 1]


async def test_an_answered_line_may_be_reused() -> None:
    for opinion in (True, False):
        row = await _tailor(Qwen([KEPT_BY_GUARD, KEPT_BY_GUARD], [opinion, opinion]))
        assert unanswered(TailorResult(bullets=[row])) == 0


async def test_another_model_is_not_asked() -> None:
    model = Qwen([KEPT_BY_GUARD], [], model=OTHER)

    assert (await _tailor(model)).tailored == KEPT_BY_GUARD and model.asked == []


async def test_with_the_guard_off_it_is_not_asked(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TAILOR_FABRICATION_GUARD", "false")
    get_settings.cache_clear()
    try:
        model = Qwen([REWORDED, REWORDED], [])
        row = await _tailor(model)
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()

    assert row.tailored == REWORDED and row.unverified and model.asked == []


def test_a_changed_question_makes_only_its_own_stored_resumes_old(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def key(model: str) -> str | None:
        return tailoring_key(
            source_resume_id=uuid.UUID(int=1),
            content_hash="posting",
            projects=[],
            provider="kaggle",
            model=model,
        )

    before = key(QWEN4), key(OTHER)
    changed = prompts.Prompt(
        name="tailor.second_opinion", task="tailor_resume", version=2, text="Another question."
    )
    monkeypatch.setattr("packages.tailor.cache.TAILOR_SECOND_OPINION", changed)

    assert key(QWEN4) != before[0] and key(OTHER) == before[1]


@pytest.mark.parametrize("model", HELPERS)
def test_kaggle_names_its_model_before_the_first_call(model: str) -> None:
    # The stored résumé's key, and whether Qwen4 reads the lines, are settled
    # before a call is made. Unnamed, 27B's résumés and Qwen4's shared a key.
    url = "https://kkb-production.jupyter-proxy.kaggle.net/k/1/sample/proxy"
    connection = Connection(server_url=SecretStr(url), kernel_id=uuid.UUID(int=1))

    provider = protect_provider(KaggleProvider(connection=connection, model=model))

    assert (provider.name, provider.model) == ("kaggle", model)

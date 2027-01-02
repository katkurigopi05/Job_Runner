"""A posting's projects first: the model picks numbers and the lines move whole.

- Every line of the résumé is still there, word for word, after any answer.
- An answer that is not every number once is asked for again, then keeps the owner's order.
- Off unless `TAILOR_PROJECT_ORDER` is on, and then one call per posting, or two.
- The review shows the new order, and the cache keeps the two résumés apart.
"""

from __future__ import annotations

from typing import Any

import pytest

from packages.core.config import get_settings
from packages.llm.prompts import TAILOR_PROJECT_ORDER_SYSTEM
from packages.llm.provider import AnswerCutOff, LLMError
from packages.tailor.cache import tailoring_key
from packages.tailor.diff import render_html, summarize
from packages.tailor.dispatch import plan_needed_calls, tailor
from packages.tailor.parse import ParsedResume, parse_text
from packages.tailor.project_order import (
    blocks,
    order_projects,
    read_order,
    reordered,
    titles_shown,
    wanted,
)
from packages.tailor.publish import apply_rewrites
from packages.tailor.rewrite import BulletRewrite, TailorResult

RESUME = parse_text(
    """\
Jane Doe
jane@example.com
SKILLS
Python, Docker, Tableau
PROJECTS
Alpha Agent — Job Search Tool   [GitHub]
Python, Docker
Built a crawler that reads 40 job boards a night.
Kept each board to one request every 5 seconds.
Beta Study — Fire Forecasts   [GitHub]
Python, Tableau
Built a model that forecasts fire size from 12 years of records.
Gamma Shop — Order Site   [GitHub]
Python, Docker
Built an order page with a card reader.
"""
)
POSTING = "Requirements: forecasting and statistics. You will study fire records."
FORECASTS_FIRST = "[2, 1, 3]"


class Scripted:
    """Answers the project question with `answer`, and any bullet with itself."""

    name = "stub"

    def __init__(self, answer: str | Exception) -> None:
        self.answer = answer
        self.calls: list[tuple[str, str]] = []

    async def complete(self, system: str, user: str, **_: Any) -> str:
        self.calls.append((system, user))
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


@pytest.fixture
def order_on(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("TAILOR_PROJECT_ORDER", "true")
    get_settings.cache_clear()
    yield
    monkeypatch.undo()
    get_settings.cache_clear()


def _titles(resume: ParsedResume) -> list[str]:
    return [title.split(" — ")[0] for title in blocks(resume).titles]


def test_the_projects_are_read_with_their_own_lines() -> None:
    found = blocks(RESUME)

    assert _titles(RESUME) == ["Alpha Agent", "Beta Study", "Gamma Shop"]
    assert [len(project) for project in found.projects] == [4, 3, 3]
    assert found.lead == ()


def test_the_lines_move_whole_and_nothing_else_changes() -> None:
    before = RESUME.model_dump()

    after = reordered(RESUME, [1, 0, 2], RESUME)

    assert _titles(after) == ["Beta Study", "Alpha Agent", "Gamma Shop"]
    assert sorted(after.section("projects")) == sorted(RESUME.section("projects"))
    assert after.section("projects")[3:7] == RESUME.section("projects")[:4]
    assert after.section("skills") == RESUME.section("skills")
    assert after.raw_lines == RESUME.raw_lines
    assert RESUME.model_dump() == before


async def test_the_model_is_shown_the_projects_and_asked_only_for_numbers() -> None:
    provider = Scripted(FORECASTS_FIRST)

    chosen = await order_projects(provider, RESUME, POSTING)

    assert chosen.order == [1, 0, 2] and chosen.refused is None
    ((system, user),) = provider.calls
    assert system == TAILOR_PROJECT_ORDER_SYSTEM.text
    assert "2. Beta Study" in user and "forecasting and statistics" in user
    assert "jane@example.com" not in user


@pytest.mark.parametrize(
    "answer",
    [
        "Beta Study is the best fit.",
        "[2, 1]",
        "[2, 1, 3, 4]",
        "[2, 2, 3]",
        '["Beta Study", "Alpha Agent", "Gamma Shop"]',
        "",
    ],
)
async def test_an_answer_that_is_not_every_project_once_keeps_the_owners_order(
    answer: str,
) -> None:
    chosen = await order_projects(Scripted(answer), RESUME, POSTING)

    assert chosen.order == [] and not chosen.provider_failed
    assert chosen.refused == "the model did not list every project once"


class InTurn(Scripted):
    """Gives its answers one after another, and remembers how much room each had."""

    def __init__(self, *answers: str | Exception) -> None:
        super().__init__("")
        self.answers = list(answers)
        self.room: list[int] = []

    async def complete(self, system: str, user: str, **options: Any) -> str:
        self.room.append(options["max_tokens"])
        self.answer = self.answers.pop(0)
        return await super().complete(system, user)


async def test_a_model_that_reasons_first_is_read_to_its_answer() -> None:
    """Qwen4 wrote up to 1,492 characters before its list, and 120 tokens cut them off."""
    reasoned = (
        "## Reasoning\nProject [2] studies fire records, as in [1, 2].\n```json\n[2, 1, 3]\n```"
    )
    provider = InTurn(reasoned)

    chosen = await order_projects(provider, RESUME, POSTING)

    assert chosen.order == [1, 0, 2] and chosen.calls == 1
    assert provider.room[0] >= 800


@pytest.mark.parametrize(
    "first", ["🏆", "[2, 1]", AnswerCutOff("cut off at its token limit")], ids=str
)
async def test_an_unusable_answer_is_asked_for_once_more_in_plainer_words(
    first: str | Exception,
) -> None:
    provider = InTurn(first, FORECASTS_FIRST)

    chosen = await order_projects(provider, RESUME, POSTING)

    assert chosen.order == [1, 0, 2] and chosen.refused is None and chosen.calls == 2
    (_, asked), (_, again) = provider.calls
    assert again.startswith(asked) and "from 1 to 3 once" in again


async def test_two_unusable_answers_keep_the_owners_order_and_are_not_a_failure() -> None:
    """`make_resume` refused the whole résumé for this, five times for one job."""
    provider = InTurn(AnswerCutOff("cut off"), AnswerCutOff("cut off"))

    chosen = await order_projects(provider, RESUME, POSTING)

    assert chosen.order == [] and not chosen.provider_failed and chosen.calls == 2
    assert chosen.refused == "the model did not list every project once"


async def test_a_provider_that_is_down_is_not_asked_again() -> None:
    provider = InTurn(LLMError("no capacity"))

    chosen = await order_projects(provider, RESUME, POSTING)

    assert chosen.provider_failed and chosen.calls == 1


async def test_a_model_that_does_not_answer_keeps_the_owners_order() -> None:
    chosen = await order_projects(Scripted(TimeoutError("late")), RESUME, POSTING)

    assert chosen.order == [] and chosen.provider_failed


async def test_the_same_order_is_no_change() -> None:
    chosen = await order_projects(Scripted("[1, 2, 3]"), RESUME, POSTING)

    assert chosen.order == [] and chosen.refused is None


def test_an_order_for_another_resume_loses_no_project() -> None:
    assert reordered(RESUME, [1, 0], RESUME) == RESUME
    assert read_order("[1, 2, 3]", 2) is None


def test_a_rewritten_bullet_goes_with_its_own_project() -> None:
    bullets = [line for project in blocks(RESUME).projects for line in project]
    prose = [line for line in bullets if line.startswith(("Built", "Kept"))]
    result = TailorResult(
        bullets=[
            BulletRewrite(original=line, tailored=line.replace("Built", "Made"), changed=True)
            for line in prose
        ],
        project_order=[2, 1, 0],
    )

    after = blocks(apply_rewrites(RESUME, result)).projects

    assert [project[0].split(" — ")[0] for project in after] == [
        "Gamma Shop",
        "Beta Study",
        "Alpha Agent",
    ]
    assert after[0][2] == "Made an order page with a card reader."
    assert after[2][2:] == (
        "Made a crawler that reads 40 job boards a night.",
        "Kept each board to one request every 5 seconds.",
    )


def test_a_bullet_rewritten_to_look_like_a_title_stays_with_its_project() -> None:
    """The cuts are read from the source: "Forecast model" reads as a name."""
    prose = [
        line
        for project in blocks(RESUME).projects
        for line in project
        if line.startswith(("Built", "Kept"))
    ]
    result = TailorResult(
        bullets=[
            BulletRewrite(original=line, tailored="Forecast model", changed=True)
            if "forecasts" in line
            else BulletRewrite(original=line, tailored=line)
            for line in prose
        ],
        project_order=[2, 0, 1],
    )

    after = apply_rewrites(RESUME, result)
    summary = summarize(result, source=RESUME, tailored=after)

    assert after.section("projects")[-3:] == [
        "Beta Study — Fire Forecasts   [GitHub]",
        "Python, Tableau",
        "Forecast model",
    ]
    assert [title.split(" — ")[0] for title in summary.project_order] == [
        "Gamma Shop",
        "Alpha Agent",
        "Beta Study",
    ]


@pytest.mark.parametrize(
    "old, new",
    [
        pytest.param("Alpha Agent —", "Selected Work\nAlpha Agent —", id="heading-above"),
        pytest.param("Beta Study —", "• Beta Study —", id="title-with-a-bullet-mark"),
    ],
)
def test_projects_whose_boundaries_are_in_doubt_are_left_alone(
    order_on, old: str, new: str
) -> None:
    source = "\n".join(["PROJECTS", *RESUME.section("projects")]).replace(old, new)
    resume = parse_text(source)

    assert blocks(resume).projects == () and not wanted(resume)
    assert reordered(resume, [1, 0, 2], resume) == resume


def _with_addresses(resume: ParsedResume) -> ParsedResume:
    """`resume` with each project's address on its tools line, as the owner's has."""
    lines = [
        f"{line}  |  github.com/jane-doe/work-{index}" if line.startswith("Python, ") else line
        for index, line in enumerate(resume.section("projects"))
    ]
    return resume.model_copy(update={"sections": {**resume.sections, "projects": lines}})


async def test_an_address_on_the_tools_line_leaves_no_doubt(order_on) -> None:
    """2026-12-31: every one-page résumé got its addresses, and ordering stopped."""
    resume = _with_addresses(RESUME)
    assert [len(project) for project in blocks(resume).projects] == [
        len(project) for project in blocks(RESUME).projects
    ]

    tailored = await tailor(lambda: Scripted(FORECASTS_FIRST), resume, POSTING, mode="targeted")

    assert tailored.result.project_order == [1, 0, 2]
    moved = reordered(resume, [1, 0, 2], resume).section("projects")
    assert moved[:2] == [
        "Beta Study — Fire Forecasts   [GitHub]",
        "Python, Tableau  |  github.com/jane-doe/work-5",
    ]


def test_an_address_after_words_that_are_not_tools_is_still_in_doubt(order_on) -> None:
    lines = RESUME.section("projects")
    odd = [*lines[:3], "Delta Board — Chess Site | github.com/jane-doe/delta", *lines[3:]]
    resume = RESUME.model_copy(update={"sections": {**RESUME.sections, "projects": odd}})
    assert [title.split(" — ")[0] for title in blocks(resume).titles][:2] == [
        "Alpha Agent",
        "Delta Board",
    ]
    under_a_title = [lines[0], "Delta Board — Chess Site | github.com/jane-doe/delta", *lines[1:]]
    doubtful = RESUME.model_copy(
        update={"sections": {**RESUME.sections, "projects": under_a_title}}
    )
    assert not wanted(doubtful)


def test_the_order_told_is_the_one_on_the_page() -> None:
    """One page can leave a project off, and then it is not named."""
    after = reordered(RESUME, [1, 0, 2], RESUME)
    lines = after.section("projects")
    page = after.model_copy(update={"sections": {**after.sections, "projects": lines[:3]}})

    assert [title.split(" — ")[0] for title in titles_shown(RESUME, [1, 0, 2], page)] == [
        "Beta Study"
    ]
    assert titles_shown(RESUME, [], after) == []


def test_the_order_is_off_as_shipped() -> None:
    assert get_settings().tailor_project_order is False


async def test_with_it_off_no_order_is_asked_for() -> None:
    provider = Scripted(FORECASTS_FIRST)

    tailored = await tailor(lambda: provider, RESUME, POSTING, mode="targeted")

    assert tailored.result.project_order == []
    assert all(system != TAILOR_PROJECT_ORDER_SYSTEM.text for system, _ in provider.calls)


@pytest.mark.parametrize("guard", ["true", "false"])
async def test_a_targeted_run_with_no_bullet_to_change_still_orders_the_projects(
    order_on, monkeypatch, guard: str
) -> None:
    """The guard's switch does not matter: no word is written either way."""
    monkeypatch.setenv("TAILOR_FABRICATION_GUARD", guard)
    get_settings.cache_clear()
    provider = Scripted(FORECASTS_FIRST)

    tailored = await tailor(lambda: provider, RESUME, POSTING, mode="targeted")

    assert tailored.result.project_order == [1, 0, 2]
    assert tailored.result.changed_count == 0
    assert tailored.calls == len(provider.calls) == 1
    assert "posting's order" in tailored.message
    assert plan_needed_calls(RESUME, POSTING, mode="targeted") == 1


async def test_a_refused_order_is_told_and_is_not_a_refused_rewrite(order_on) -> None:
    tailored = await tailor(lambda: Scripted("no idea"), RESUME, POSTING, mode="targeted")

    assert any("projects kept in your order" in reason for reason in tailored.refusals)
    assert tailored.result.rejected == 0


def test_the_review_names_the_projects_in_their_new_order() -> None:
    result = TailorResult(project_order=[1, 0, 2])
    after = apply_rewrites(RESUME, result)

    summary = summarize(result, source=RESUME, tailored=after, job_description=POSTING)

    assert [title.split(" — ")[0] for title in summary.project_order] == _titles(after)
    assert not summary.is_empty and "Projects reordered" in render_html(summary)
    assert summarize(TailorResult(), source=RESUME, tailored=RESUME).project_order == []


def test_an_ordered_resume_is_not_served_for_an_unordered_one(order_on) -> None:
    def key() -> str | None:
        return tailoring_key(
            source_resume_id="00000000-0000-0000-0000-000000000001",
            content_hash="abc",
            projects=[],
            provider="stub",
            model=None,
        )

    ordered = key()
    get_settings().tailor_project_order = False

    assert ordered is not None and key() != ordered


# --- never worse than the owner's order --------------------------------------

ASKS_THREE = "Requirements:\nExperience with Python, Docker and Tableau is required."


async def test_an_order_that_shows_fewer_asked_skills_first_is_not_used() -> None:
    """Alpha and Beta show all three; Alpha and Gamma lose Tableau."""
    chosen = await order_projects(Scripted("[1, 3, 2]"), RESUME, ASKS_THREE)

    assert chosen.order == [] and not chosen.provider_failed
    assert chosen.refused is not None
    assert "shows 2 of the skills" in chosen.refused and "yours shows 3" in chosen.refused


async def test_an_order_that_shows_as_many_asked_skills_is_used() -> None:
    chosen = await order_projects(Scripted("[2, 1, 3]"), RESUME, ASKS_THREE)

    assert chosen.order == [1, 0, 2] and chosen.refused is None


async def test_the_skills_are_counted_on_the_resume_as_rewritten() -> None:
    """Once no line says Tableau, moving Beta down loses nothing."""
    lines = [line.replace(", Tableau", "") for line in RESUME.section("projects")]
    shown = RESUME.model_copy(update={"sections": {**RESUME.sections, "projects": lines}})

    chosen = await order_projects(Scripted("[1, 3, 2]"), RESUME, ASKS_THREE, shown=shown)

    assert chosen.order == [0, 2, 1]


async def test_a_worse_order_is_told_as_the_owners_own_kept(order_on) -> None:
    tailored = await tailor(lambda: Scripted("[1, 3, 2]"), RESUME, ASKS_THREE, mode="targeted")

    assert tailored.result.project_order == []
    assert tailored.order_note is not None and "yours shows 3" in tailored.order_note
    assert any("projects kept in your order" in reason for reason in tailored.refusals)


async def test_a_model_that_does_not_answer_is_told_in_plain_words(order_on) -> None:
    provider = Scripted(TimeoutError("late"))

    tailored = await tailor(lambda: provider, RESUME, POSTING, mode="targeted")

    assert tailored.order_note == "the model did not answer"

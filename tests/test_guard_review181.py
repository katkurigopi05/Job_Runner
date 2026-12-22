"""Review 181: each bullet is judged by its own section through every caller (§2.1).

Experience and Projects both hold the same line. Only the Projects entry's
linked repository backs "web services". Whichever section comes first in the
résumé, the Experience rewrite is refused (guard on) or kept unverified (off),
and the Projects rewrite is accepted cleanly.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from packages.core.config import get_settings
from packages.llm.provider import StubProvider
from packages.tailor import rewrite as rewrite_mod
from packages.tailor.bullets import tailorable_bullets, tailorable_lines
from packages.tailor.dispatch import tailor
from packages.tailor.evaluate import evaluate_golden
from packages.tailor.guard import SourceCorpus
from packages.tailor.parse import ParsedResume
from packages.tailor.rewrite import BulletRewrite, tailor_bullets

TERM = "web services"
LINE = "Built backend applications for the web."
BORROWED = "Built backend applications and web services for the web."
POSTING = "Requirements:\nWeb services. Build web services for customers."
LINKED = {"Widget": "Widget: Python web services for customers."}


def _resume(*, projects_first: bool) -> ParsedResume:
    experience = ["Acme Corp", LINE]
    projects = ["Widget", LINE]
    if projects_first:
        return ParsedResume(sections={"projects": projects, "experience": experience})
    return ParsedResume(sections={"experience": experience, "projects": projects})


@pytest.fixture
def guard_off(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("TAILOR_FABRICATION_GUARD", "false")
    get_settings.cache_clear()
    yield
    monkeypatch.undo()
    get_settings.cache_clear()


async def _tailor(parsed: ParsedResume) -> list[BulletRewrite]:
    provider = StubProvider({"Original bullet:": BORROWED})
    tailored = await tailor(lambda: provider, parsed, POSTING, mode="rewrite", linked=LINKED)
    return tailored.result.bullets


def _flags_term(rewrite: BulletRewrite) -> bool:
    return any(f"'{TERM}'" in reason for reason in rewrite.unverified)


def test_tailorable_lines_name_each_line_section() -> None:
    parsed = _resume(projects_first=True)

    assert tailorable_lines(parsed) == [("experience", LINE), ("projects", LINE)]
    assert tailorable_bullets(parsed) == ("experience", [LINE, LINE])


@pytest.mark.parametrize("projects_first", [True, False])
async def test_guard_on_refuses_experience_and_accepts_projects(projects_first: bool) -> None:
    experience, project = await _tailor(_resume(projects_first=projects_first))

    assert experience.guard_refused
    assert experience.tailored == LINE
    assert project.tailored == BORROWED
    assert project.rejected_reason is None
    assert not _flags_term(project)


@pytest.mark.parametrize("projects_first", [True, False])
@pytest.mark.usefixtures("guard_off")
async def test_guard_off_flags_experience_and_keeps_projects_clean(projects_first: bool) -> None:
    experience, project = await _tailor(_resume(projects_first=projects_first))

    assert experience.tailored == BORROWED
    assert _flags_term(experience)
    assert project.tailored == BORROWED
    assert not _flags_term(project)


async def test_tailor_bullets_refuses_sections_that_do_not_match_the_bullets() -> None:
    corpus = SourceCorpus.from_resume(_resume(projects_first=True))

    with pytest.raises(ValueError, match="one section per bullet"):
        await tailor_bullets(StubProvider({}), [LINE, LINE], POSTING, corpus, ["experience"])


async def test_evaluate_golden_passes_its_section_to_every_bullet(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[str | None] = []
    real = rewrite_mod.tailor_bullet

    async def spy(*args: object, section: str | None = None, **kwargs: object) -> BulletRewrite:
        seen.append(section)
        return await real(*args, section=section, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(rewrite_mod, "tailor_bullet", spy)
    postings = [{"company": "Co", "title": "Eng", "description": POSTING}]

    await evaluate_golden(
        StubProvider({"Original bullet:": BORROWED}),
        _resume(projects_first=False),
        postings,
        section="projects",
    )

    assert seen == ["projects", "projects"]

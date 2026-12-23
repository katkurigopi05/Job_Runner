"""A tool the bullet's own entry does not back is refused however it is spelled (§2.1).

The entity check reads a lowercase "kafka" as an ordinary word, so without a
posting that names it nothing refused it (2026-12-22).
"""

from __future__ import annotations

import pytest

from packages.matching.skill_vocab import SKILLS, find_skills
from packages.tailor.guard import SourceCorpus
from packages.tailor.parse import ParsedResume
from packages.tailor.rewrite import LOWERCASE_NAMES, vet

LINE = "Reduced deployment time by 40% with Python scripts"
OWN = {"Python", "SQL"}
NAMES = [
    name
    for skill in SKILLS
    if skill.label not in OWN
    for name in dict.fromkeys((skill.label, skill.label.lower()))
    if any(found.key == skill.key for found in find_skills(f"{LINE} and {name}"))
]


def corpus(project: str = "Built a parcel scan viewer.") -> SourceCorpus:
    return SourceCorpus.from_resume(
        ParsedResume.model_validate(
            {
                "contact": {"name": "Fixture Owner"},
                "sections": {
                    "experience": ["Engineer, Fictional Freight Co, 2022 - 2024", LINE],
                    "projects": ["Parcel Tracker", project],
                    "skills": ["Languages: Python, SQL"],
                },
            }
        )
    )


@pytest.mark.parametrize("name", NAMES)
def test_a_tool_the_resume_never_names_is_refused(name: str) -> None:
    accepted, reason, _ = vet(
        LINE, f"{LINE} and {name}", corpus(), fabrication_guard=True, section="experience"
    )
    assert not accepted, reason


@pytest.mark.parametrize("name", NAMES)
def test_a_tool_only_a_project_has_is_refused_on_an_employers_bullet(name: str) -> None:
    source = corpus(f"Built a parcel scan viewer with {name}.")
    accepted, reason, _ = vet(
        LINE, f"{LINE} and {name}", source, fabrication_guard=True, section="experience"
    )
    assert not accepted, reason


def test_a_tool_spelled_out_in_full_is_still_allowed() -> None:
    line = "Ran cicd services for the parcel team in Oakland"
    source = SourceCorpus.from_resume(
        ParsedResume.model_validate({"sections": {"experience": ["Engineer, Fictional Co", line]}})
    )
    spelled = line.replace("cicd", "continuous integration and continuous delivery")
    assert vet(line, spelled, source, fabrication_guard=True, section="experience")[0]


@pytest.mark.parametrize("name", sorted(LOWERCASE_NAMES))
def test_a_name_the_vocabulary_knows_only_capitalised_is_refused(name: str) -> None:
    for source in (corpus(), corpus(f"Built a parcel scan viewer with {name}.")):
        for wording in (f"{LINE} and {name}", f"{LINE} using {name}", f"{LINE}, {name}"):
            assert not vet(LINE, wording, source, fabrication_guard=True, section="experience")[0]


@pytest.mark.parametrize(
    ("line", "reworded"),
    [
        ("Set up CI and CD for the parcel team", "Set up CI/CD for the parcel team"),
        ("Wrote shell scripts for the parcel team", "Wrote shell scripting for the parcel team"),
        ("Ran git hooks for the parcel team", "Ran Git hooks for the parcel team"),
    ],
)
def test_a_tool_the_entry_words_differently_is_still_allowed(line: str, reworded: str) -> None:
    source = SourceCorpus.from_resume(
        ParsedResume.model_validate({"sections": {"experience": ["Engineer, Fictional Co", line]}})
    )
    accepted, reason, _ = vet(line, reworded, source, fabrication_guard=True, section="experience")
    assert accepted, reason


def test_a_skill_the_resume_shares_is_still_allowed() -> None:
    assert vet(LINE, f"{LINE} and sql", corpus(), fabrication_guard=True, section="experience")[0]


@pytest.mark.parametrize("name", ["kafka", "Kafka", "GitHub Actions", "Ruby on Rails", "airflow"])
def test_with_the_guard_off_it_is_kept_and_listed_once(name: str) -> None:
    accepted, _, report = vet(
        LINE, f"{LINE} and {name}", corpus(), fabrication_guard=False, section="experience"
    )
    assert accepted
    assert sum(name.split()[-1] in reason for reason in report.waived) == 1

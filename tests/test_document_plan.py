"""The plan shown before a résumé's words change: pure, offline, fictional data."""

from __future__ import annotations

import hashlib
import uuid

from packages.tailor import ats, recruiter
from packages.tailor.document_plan import MAX_LEAD_LINES, build_plan
from packages.tailor.guard import SourceCorpus
from packages.tailor.parse import ParsedResume
from packages.tailor.plan_contract import DocumentPlan
from packages.tailor.studio import RoleTrack
from packages.tailor.targeted import Status, classify

RESUME_ID = uuid.UUID("00000000-0000-4000-8000-000000000230")
EMPLOYER = "Data Engineer, Northwind Freight  Jan 2023 - May 2025"
PLAIN = "Built Python services that route freight bookings between depots."
FIGURE = "Cut Python batch run time by 40% for the nightly freight reports."
UNRELATED = "Wrote onboarding guides for the operations team at two depots."
PROJECT = "Parcel Stream"
PROJECT_LINE = "Built a Kafka consumer that replays parcel scans for local testing."
POSTING = """We build with Golang.
Requirements:
- Kafka required
- Python required
- Terraform required
- PostgreSQL required
Nice to have:
- React
"""


def resume(**sections: list[str]) -> ParsedResume:
    chosen = sections or {
        "experience": [EMPLOYER, UNRELATED, PLAIN, FIGURE],
        "projects": [PROJECT, PROJECT_LINE],
        "skills": ["Languages: Python, SQL"],
    }
    raw = [line for lines in chosen.values() for line in lines]
    return ParsedResume.model_validate(
        {"contact": {"name": "Fixture Owner"}, "sections": chosen, "raw_lines": raw}
    )


def plan(parsed: ParsedResume, posting: str = POSTING, **linked: str) -> DocumentPlan:
    return build_plan(
        parsed,
        SourceCorpus.from_resume(parsed, linked=linked),
        posting,
        classified=classify(parsed, posting, linked=linked),
        resume_id=RESUME_ID,
        track=RoleTrack.SWE,
    )


def test_required_needs_come_first_in_the_order_the_posting_asks() -> None:
    found = plan(resume())
    assert [need.term for need in found.top_needs] == ["Kafka", "Python", "Terraform"]
    assert all(need.required for need in found.top_needs)


def test_a_preferred_need_waits_for_every_required_one() -> None:
    posting = "Nice to have:\n- React\nRequirements:\n- Python required\n"
    assert [(n.term, n.required) for n in plan(resume(), posting).top_needs] == [
        ("Python", True),
        ("React", False),
    ]


def test_the_order_is_where_a_skill_is_asked_for_not_where_it_is_first_named() -> None:
    posting = "Our team loves Kafka.\nRequirements:\n- Python required\n- Kafka required\n"
    assert [need.term for need in plan(resume(), posting).top_needs] == ["Python", "Kafka"]


def test_kafka_only_under_a_project_is_not_an_employers_evidence() -> None:
    found = plan(resume())
    kafka = found.top_needs[0]
    assert [source.ref for source in kafka.sources] == ["projects:1"]
    assert kafka.sources[0].excerpt in PROJECT_LINE
    for line in found.lead_with:
        assert ("Kafka" in line.serves) == (line.section == "projects")


def test_a_linked_repository_backs_the_need_and_no_line() -> None:
    found = plan(resume(), "Requirements:\n- Terraform required\n", **{PROJECT: "Terraform"})
    need = found.top_needs[0]
    assert need.status is Status.SUPPORTED
    assert [(s.kind, s.ref) for s in need.sources] == [("project_metadata", PROJECT)]
    assert found.lead_with == () and found.gaps == ()


def test_an_internships_confirmed_tool_is_not_called_a_repository() -> None:
    parsed, verified = resume(), {PLAIN: "Terraform"}
    posting = "Requirements:\n- Terraform required\n"
    found = build_plan(
        parsed,
        SourceCorpus.from_resume(parsed, verified=verified),
        posting,
        classified=classify(parsed, posting, verified=verified),
        resume_id=RESUME_ID,
        track=RoleTrack.SWE,
    )
    assert [(s.kind, s.ref) for s in found.top_needs[0].sources] == [
        ("resume_entry", "experience:2")
    ]


def test_a_skill_only_listed_is_cited_from_the_section_that_lists_it() -> None:
    need = plan(resume(), "Requirements:\n- SQL required\n").top_needs[0]
    assert [(s.kind, s.ref) for s in need.sources] == [("shared_section", "skills")]


def test_a_need_has_no_source_exactly_when_it_is_a_gap() -> None:
    for need in plan(resume()).top_needs:
        assert (need.status is Status.GAP) == (need.sources == ())


def test_a_phrase_split_over_two_lines_is_not_evidence() -> None:
    parsed = resume(experience=[EMPLOYER, "Ran a course on the machine", "Learning desk opened."])
    need = plan(parsed, "Requirements:\n- machine learning required\n").top_needs[0]
    assert need.status is Status.GAP and need.sources == ()


def test_lead_lines_are_word_for_word_with_a_figure_first_among_equals() -> None:
    parsed = resume()
    found = plan(parsed)
    assert [line.text for line in found.lead_with] == [FIGURE, PLAIN, PROJECT_LINE]
    for line in found.lead_with:
        section, index = line.line_id.split(":")
        assert parsed.section(section)[int(index)] == line.text


def test_a_line_serving_more_needs_leads_and_there_are_never_more_than_five() -> None:
    both = "Moved Python jobs onto Kafka topics for the depot booking service."
    many = [f"Built Python tool number {n} for the depot booking desk staff." for n in range(1, 8)]
    found = plan(resume(experience=[EMPLOYER, *many, both]))
    assert found.lead_with[0].text == both
    assert found.lead_with[0].serves == ("Kafka", "Python")
    assert len(found.lead_with) == MAX_LEAD_LINES == 5


def test_gaps_are_stated_and_never_offered() -> None:
    found = plan(resume())
    assert any("Terraform" in gap for gap in found.gaps)
    assert not any("Python" in gap or "Kafka" in gap for gap in found.gaps)
    for gap in found.gaps:
        assert not {"add", "include", "consider", "mention it"} & set(gap.lower().split())


def test_one_of_several_choices_is_not_called_required() -> None:
    found = plan(resume(), "Requirements:\n- Experience with Python or Scala required\n")
    assert [gap for gap in found.gaps if "Scala" in gap] == [
        "The posting names Scala as one of several choices. Your résumé does not say it."
    ]


def test_a_posting_with_no_named_skills_invents_no_needs() -> None:
    found = plan(resume(), "We are a friendly team that values clear writing and good humour.\n")
    assert found.top_needs == () and found.lead_with == () and found.gaps == ()
    assert any("does not name" in unknown for unknown in found.unknowns)


def test_a_skill_named_without_being_asked_for_is_unknown_not_a_need() -> None:
    found = plan(resume())
    assert any("Go" in unknown.split() for unknown in found.unknowns)
    assert "Go" not in [need.term for need in found.top_needs]


def test_a_word_met_by_its_stem_is_still_cited() -> None:
    bullet = "Wrote the GitHub Action that checks every depot release build."
    posting = "Requirements:\n- GitHub Actions required\n"
    listed = plan(resume(experience=[EMPLOYER], skills=["Tools: GitHub Action"]), posting)
    assert listed.top_needs[0].sources[0].ref == "skills"
    found = plan(resume(experience=[EMPLOYER, bullet]), posting)
    assert [line.text for line in found.lead_with] == [bullet]


def test_the_same_input_gives_the_same_plan_and_changes_nothing() -> None:
    parsed = resume()
    before = parsed.model_dump()
    assert plan(parsed).model_dump_json() == plan(parsed).model_dump_json()
    assert parsed.model_dump() == before
    assert plan(parsed).posting_sha256 == hashlib.sha256(POSTING.strip().encode()).hexdigest()
    assert plan(parsed, f"\n{POSTING}  ") == plan(parsed)


def test_concerns_use_the_recruiters_wording() -> None:
    parsed = resume()
    findings = recruiter.score(parsed, POSTING).findings
    found = plan(parsed)
    assert findings and len(found.concerns) == len({str(f) for f in findings})
    assert all(any(concern.startswith(f.detail) for f in findings) for concern in found.concerns)


def test_every_named_skill_is_either_backed_or_a_gap() -> None:
    """A practice phrase can absorb a skill's word; the skill is still accounted for."""
    posting = "Requirements:\n- Unit testing with pytest required\n- CI/CD required\n"
    asks = ats.posting_skills(posting)
    found = plan(resume(), posting)
    assert len(found.top_needs) == min(3, len(asks))

"""Tests for packages/tailor/interview_prep.py"""

import uuid

from packages.tailor.insights import InsightSource
from packages.tailor.interview_prep import prepare
from packages.tailor.plan_contract import DocumentPlan, Need, PlacedLine
from packages.tailor.studio import RoleTrack
from packages.tailor.targeted import Status


def _make_plan():
    """A backed required need, a required gap and a backed preferred one, with two lines."""
    src_a = InsightSource(
        kind="resume_entry",
        ref="proj-1",
        excerpt="Built a REST API in Python handling 10k req/day",
    )
    src_b = InsightSource(
        kind="repo_evidence",
        ref="repo-2",
        excerpt="Deployed microservices on AWS ECS with Terraform",
    )
    needs = (
        Need(
            term="Python",
            required=True,
            status=Status.COVERED,
            sources=(src_a,),
        ),
        Need(
            term="Kubernetes",
            required=True,
            status=Status.GAP,
            sources=(),
        ),
        Need(
            term="AWS",
            required=False,
            status=Status.COVERED,
            sources=(src_b,),
        ),
    )
    lines = (
        PlacedLine(
            line_id="L1",
            section="Experience",
            text="Developed Python backend serving 10k requests per day",
            serves=("Python",),
        ),
        PlacedLine(
            line_id="L2",
            section="Projects",
            text="Deployed services on AWS using ECS",
            serves=("AWS",),
        ),
    )
    return DocumentPlan(
        resume_id=uuid.uuid4(),
        posting_sha256="a" * 64,
        track=RoleTrack.SWE,
        top_needs=needs,
        concerns=("No visible leadership experience",),
        lead_with=lines,
        gaps=("Kubernetes",),
        unknowns=("Team size not mentioned in posting",),
    )


def test_empty_plan():
    """An empty plan still returns three Prep, all empty."""
    plan = DocumentPlan(
        resume_id=uuid.uuid4(),
        posting_sha256="b" * 64,
        track=RoleTrack.FULLSTACK,
        top_needs=(),
    )
    result = prepare(plan)
    assert len(result) == 3
    assert result[0].audience == "Recruiter"
    assert result[1].audience == "Hiring manager"
    assert result[2].audience == "Engineer"
    for prep in result:
        assert prep.expect == ()
        assert prep.answer_with == ()


def test_recruiter():
    plan = _make_plan()
    result = prepare(plan)
    recruiter = result[0]
    assert recruiter.audience == "Recruiter"
    assert recruiter.expect == (
        "No visible leadership experience",
        "Team size not mentioned in posting",
    )
    assert recruiter.answer_with == ("Developed Python backend serving 10k requests per day",)


def test_hiring_manager():
    plan = _make_plan()
    result = prepare(plan)
    hm = result[1]
    assert hm.audience == "Hiring manager"
    assert hm.expect == (
        "How you have used Python",
        "Kubernetes: your résumé does not show it",
    )
    assert hm.answer_with == ("Developed Python backend serving 10k requests per day",)


def test_engineer():
    plan = _make_plan()
    result = prepare(plan)
    engineer = result[2]
    assert engineer.audience == "Engineer"
    assert engineer.expect == (
        "Python: the detail behind this",
        "AWS: the detail behind this",
    )
    assert engineer.answer_with == (
        "Built a REST API in Python handling 10k req/day",
        "Deployed microservices on AWS ECS with Terraform",
    )


def test_answer_with_strings_appear_in_plan():
    """Every string in answer_with is copied word-for-word from the plan."""
    plan = _make_plan()
    result = prepare(plan)
    all_texts = set()
    for line in plan.lead_with:
        all_texts.add(line.text)
    for need in plan.top_needs:
        for src in need.sources:
            all_texts.add(src.excerpt)

    for prep in result:
        for answer in prep.answer_with:
            assert answer in all_texts, f"answer_with string not found in plan: {answer}"


def test_a_line_serving_another_choice_answers_the_hiring_manager():
    """`serves` names the choice the line says, which may not be the need's own term."""
    plan = _make_plan()
    either = plan.top_needs[0].model_copy(update={"or_any": ("Go",)})
    line = plan.lead_with[0].model_copy(update={"text": "Wrote Go services", "serves": ("Go",)})
    manager = prepare(plan.model_copy(update={"top_needs": (either,), "lead_with": (line,)}))[1]
    assert manager.answer_with == ("Wrote Go services",)


def test_a_gap_with_choices_names_each_one():
    plan = _make_plan()
    gap = plan.top_needs[1].model_copy(update={"or_any": ("Nomad",)})
    manager = prepare(plan.model_copy(update={"top_needs": (gap,)}))[1]
    assert manager.expect == ("Kubernetes or Nomad: your résumé does not show it",)


def test_one_excerpt_behind_two_needs_is_given_once():
    plan = _make_plan()
    python, _, aws = plan.top_needs
    same = aws.model_copy(update={"sources": python.sources})
    engineer = prepare(plan.model_copy(update={"top_needs": (python, same)}))[2]
    assert len(engineer.expect) == 2 and len(engineer.answer_with) == 1

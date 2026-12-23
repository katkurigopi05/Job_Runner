"""`decision.md`: which posting, does it fit, what is next. Everyone here is made up."""

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

import pytest

from packages.core.models import Match, Posting
from packages.export.files import summary
from packages.export.fit import SavedMatch, posting_findings
from packages.export.job_folder import JobFolder, PrivateDetails, render, write
from packages.matching.filters import eligibility_of, experience_of
from packages.tailor.insights import InsightSource
from packages.tailor.plan_contract import DocumentPlan, Need, PlacedLine, RelevantProject
from packages.tailor.studio import RoleTrack
from packages.tailor.targeted import Status

POSTING = """Requirements:
- 5+ years of experience with Python.
- Kubernetes.
We are unable to sponsor visas for this role.
"""
REASONS = {
    "title_similarity": 0.61,
    "body_similarity": 0.205,
    "matched_terms": ["python"],
    "missing_terms": ["kubernetes"],
    "excluded_by": [],
    "rubric": {
        "overall": 3.1,
        "weakest": "skills_match",
        "dimensions": [
            {
                "name": "skills_match",
                "score": 2.0,
                "weight": 0.3,
                "finding": "1 of 2 emphasized terms evidenced; missing kubernetes",
            },
            {"name": "seniority", "score": 3.0, "weight": 0.0, "finding": "not scored here"},
        ],
    },
    "legitimacy": {"tier": "high_confidence", "signals": [], "advisories": []},
}
EXCLUDED = {
    **REASONS,
    "title_similarity": 0.0,
    "body_similarity": 0.0,
    "excluded_by": [
        "posting states it cannot sponsor and the profile needs sponsorship",
        "seniority mismatch for target 'senior'",
    ],
    "rubric": {
        "weakest": "eligibility",
        "dimensions": [
            {
                "name": "eligibility",
                "score": 1.0,
                "weight": 0.15,
                "finding": "posting states it cannot sponsor and the profile needs sponsorship",
            },
            {
                "name": "salary",
                "score": 1.5,
                "weight": 0.15,
                "finding": "tops out 12% below the bottom of what you asked for",
            },
        ],
    },
}


def plan_for(text: str) -> DocumentPlan:
    line = "Built a Python telemetry pipeline."
    return DocumentPlan(
        resume_id=UUID(int=1),
        posting_sha256=hashlib.sha256(text.strip().encode()).hexdigest(),
        track=RoleTrack.SWE,
        top_needs=(
            Need(
                term="Python",
                required=True,
                status=Status.COVERED,
                sources=(InsightSource(kind="resume_entry", ref="Experience", excerpt=line),),
            ),
            Need(term="Kubernetes", required=True, status=Status.GAP),
        ),
        lead_with=(PlacedLine(line_id="1", section="work", text=line, serves=("Python",)),),
        gaps=("The posting requires Kubernetes. Your résumé does not say it.",),
    )


def saved(reasons: dict = REASONS, *, score: float = 0.271, scored_on: str | None = "now"):
    return SavedMatch.of(
        Match(score=score, reasons_json=reasons, content_hash=scored_on),
        posting_hash="now",
        threshold=0.2,
    )


def example(**changes) -> JobFolder:
    posting = Posting(description_raw=POSTING, ats_type="greenhouse")
    values = {
        "title": "Platform Engineer",
        "company": "Imaginary Plants",
        "url": "https://jobs.example.test/1",
        "posting_text": POSTING,
        "read_at": datetime(2026, 12, 20, 9, tzinfo=UTC),
        "status": "needs_review",
        "next_action": "Review the application in Job Runner.",
        "plan": plan_for(POSTING),
        "match": saved(),
        "findings": posting_findings(posting),
    }
    return JobFolder(**{**values, **changes})


def decision(folder: JobFolder, **options) -> str:
    return render(folder, **options)["decision.md"].decode()


def section(text: str, heading: str) -> str:
    return text.split(f"## {heading}\n", 1)[1].split("\n## ", 1)[0]


def test_the_next_action_is_first() -> None:
    text = decision(example())
    assert text.startswith(
        "# Decision\n\n## Next action\n\nReview the application in Job Runner.\n"
    )


def test_it_names_the_posting_it_was_read_from() -> None:
    files = render(example())
    said = section(files["decision.md"].decode(), "The posting this was read from")
    digest = json.loads(files["sources.json"])["sha256"]["job.md"]
    assert "https://jobs.example.test/1" in said and "2026-12-20" in said
    assert digest == hashlib.sha256(files["job.md"]).hexdigest() and digest in said
    assert "changed" not in said


def test_a_posting_changed_since_the_plan_is_said() -> None:
    said = decision(example(plan=plan_for("An older text")))
    assert "The saved posting has changed since this plan was made" in said


def test_the_match_is_told_as_the_matches_page_tells_it() -> None:
    said = section(decision(example()), "Why it fits, or does not")
    for line in (
        "27% similar, above your threshold.",
        "it is not a grade out of 100",
        "Title match: 61%",
        "Body match: 21%",
        "Held back by: skills match",
        "skills match 2.0 out of 5: 1 of 2 emphasized terms evidenced; missing kubernetes",
        "Worth adding, if any of it is true of you: kubernetes",
    ):
        assert line in said
    assert "not scored here" not in said and "changed since" not in said


def test_the_matches_page_still_uses_these_words() -> None:
    page = Path(__file__).parents[1] / "apps/web/src/app/matches/page.tsx"
    source = " ".join(page.read_text().split())
    for words in (
        "% similar",
        "above your threshold",
        "It orders the feed; it is not a grade out of 100.",
        "Title match",
        "Body match",
        "Held back by",
        "Worth adding, if any of it is true of you",
        "Several ghost-job signals — worth checking before you spend time on it",
        "Mixed signals on whether this posting is live",
        "a hard filter, not a low score",
        "stated as preferred rather than required, so it is not filtered on",
    ):
        assert words in source, words


def test_a_score_from_an_older_text_says_so() -> None:
    old = decision(example(match=saved(scored_on="before")))
    assert "The posting has changed since it was scored" in old
    # Rows from before the hash was kept: not known, so nothing is claimed.
    assert "since it was scored" not in decision(example(match=saved(scored_on=None)))


def test_no_saved_match_is_said_and_no_verdict_is_made() -> None:
    files = render(example(match=None))
    said = section(files["decision.md"].decode(), "Why it fits, or does not")
    assert "No match is saved for this job" in said and "similar" not in said
    assert b"No match is saved for this job" in files["README.md"]


def test_a_ghost_job_signal_is_shown_only_when_there_is_one() -> None:
    signal = {"name": "reposted", "weight": "concerning", "finding": "seen 4 times"}
    quiet = {"name": "age", "weight": "positive", "finding": "posted this week"}
    doubtful = {"tier": "suspicious", "signals": [signal, quiet], "advisories": []}
    said = decision(example(match=saved({**REASONS, "legitimacy": doubtful})))
    assert "Several ghost-job signals" in said and "reposted: seen 4 times" in said
    assert "posted this week" not in said
    assert "ghost-job" not in decision(example())


def test_findings_quote_the_posting() -> None:
    said = section(decision(example()), "Why it fits, or does not")
    assert "Work authorization: states it does not sponsor" in said
    assert "“We are unable to sponsor visas for this role.”" in said
    assert "Experience: requires 5+ years" in said
    assert "- “5+ years of experience with Python.”" in said


def test_silence_is_unknown_and_never_permission() -> None:
    posting = Posting(description_raw="We build plants with Python.", ats_type="greenhouse")
    said = decision(example(findings=posting_findings(posting)))
    assert "Work authorization: Unknown — verify with employer" in said
    assert "Work authorization: Unknown" in section(said, "Unknowns")
    assert "Experience: the posting states no number of years." in said


def test_what_a_job_board_listed_is_not_quoted_as_the_posting() -> None:
    posting = Posting(description_raw="Python.", ats_type="dice", willing_to_sponsor=False)
    said = decision(example(findings=posting_findings(posting)))
    assert "Dice lists sponsorship as unavailable." in said
    assert "“Dice lists" not in said


def test_findings_are_the_ones_the_matches_page_reads() -> None:
    posting = Posting(description_raw=POSTING, ats_type="greenhouse")
    authorization, years = posting_findings(posting)
    assert authorization.said == eligibility_of(posting).summary()
    assert years.said == experience_of(posting).summary()


def test_needs_met_and_gaps_are_apart() -> None:
    text = decision(example())
    assert "Python (required, covered)" in section(text, "Needs met")
    assert "Kubernetes" not in section(text, "Needs met")
    assert "requires Kubernetes" in section(text, "Gaps")


def test_a_reason_that_tells_a_private_answer_stays_out_of_a_shared_copy() -> None:
    folder = example(match=saved(EXCLUDED, score=0.0))
    for name, content in render(folder).items():
        for told in (b"needs sponsorship", b"asked for", b"Held back by: eligibility"):
            assert told not in content, (name, told)
    shared = decision(folder)
    assert "seniority mismatch for target 'senior'" in shared
    private = decision(folder, include_private=True)
    assert "the profile needs sponsorship" in private and "what you asked for" in private


def test_a_shared_copy_never_shows_that_something_was_left_out() -> None:
    note = "This copy leaves out any reason that rests on your work authorization or pay answers"
    assert note in decision(example())
    assert note in decision(example(match=saved(EXCLUDED, score=0.0)))
    assert note not in decision(example(), include_private=True)


def test_new_text_is_redacted_like_the_rest() -> None:
    name = "Avery Fiction"
    reasons = {
        **REASONS,
        "missing_terms": [name],
        "excluded_by": [f"location {name!r} is outside the search area"],
        "rubric": {
            "weakest": name,
            "dimensions": [{"name": name, "score": 1, "weight": 1, "finding": name}],
        },
    }
    text = POSTING.replace("unable to sponsor", f"unable, says {name}, to sponsor")
    folder = example(
        match=saved(reasons),
        findings=posting_findings(Posting(description_raw=text + f"\n5+ years as {name}.\n")),
        url=f"https://jobs.example.test/{name}",
        private=PrivateDetails(name=name),
    )
    files = render(folder)
    assert name.encode() not in files["decision.md"] and name.encode() not in files["README.md"]
    assert name in decision(folder, include_private=True)


def test_the_summary_shows_the_fit_and_the_next_action(tmp_path: Path) -> None:
    write(example(), tmp_path / "export")
    said = summary(tmp_path / "export")
    assert "Next action: Review the application in Job Runner." in said
    assert "Fit: 27% similar, above your threshold." in said
    assert "Work authorization: states it does not sponsor" in said
    assert "Experience: requires 5+ years" in said


@pytest.mark.parametrize("reasons", [None, {}, {"rubric": None, "legitimacy": {}}])
def test_a_match_saved_with_few_reasons_still_reads(reasons) -> None:
    said = decision(example(match=saved(reasons)))
    assert "27% similar" in said and "Held back by" not in said


def test_the_role_and_the_projects_that_fit_are_named() -> None:
    source = plan_for(POSTING).top_needs[0].sources[0]
    project = RelevantProject(name="Greenhouse Map", serves=("Python", "Kafka"), source=source)
    plan = plan_for(POSTING).model_copy(update={"role": "data engineer", "projects": (project,)})
    said = decision(example(plan=plan))
    assert section(said, "Kind of role").strip() == "data engineer"
    assert "- Greenhouse Map: Python, Kafka" in section(said, "Your projects that fit")
    assert "names none" in section(decision(example()), "Kind of role")


def test_each_interviewer_gets_a_part_in_the_same_redaction() -> None:
    folder = example(private=PrivateDetails(name="Avery Fiction"))
    line = folder.plan.lead_with[0].model_copy(update={"text": "Avery Fiction built plants."})
    plan = folder.plan.model_copy(update={"lead_with": (line,), "concerns": ("One short job",)})
    said = section(decision(folder.model_copy(update={"plan": plan})), "Interview preparation")
    recruiter, manager, engineer = said.split("### ")[1:]
    assert recruiter.startswith("Recruiter") and "One short job" in recruiter
    assert "[redacted] built plants." in recruiter and "Avery" not in said
    assert "How you have used Python" in manager
    assert "Kubernetes: your résumé does not show it" in manager
    assert "Python: the detail behind this" in engineer
    assert "Built a Python telemetry pipeline." in engineer

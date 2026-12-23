import json
import re
from collections import Counter
from pathlib import Path

from packages.tailor.parse import parse_text
from packages.tailor.targeted import classify
from packages.tailor.writing_bench import load_jobs

FIXTURES = Path(__file__).parent / "fixtures" / "writing_bench"
KINDS = {"backend", "data_ml", "cloud", "new_grad", "research"}
HEADINGS = ["Experience", "Projects", "Skills", "Education"]
FIT_COUNTS = {"strong": 8, "weak": 5, "conflicting": 4, "research": 3}
ORGANIZATION = r"Example [A-Z][a-z]+"
CONTACT = re.compile(r"@|https?|(?:\+?\d[ .()-]*){7,}", re.IGNORECASE)
FIGURE = re.compile(r"\b\d+(?:%|\b)")


def load_fixture(name):
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


def contains_term(text, term):
    return re.search(rf"(?<!\w){re.escape(term)}(?!\w)", text, re.IGNORECASE) is not None


def resume_sections(lines):
    assert [line for line in lines if line in HEADINGS] == HEADINGS
    assert lines[0] == "Experience"
    starts = [lines.index(heading) for heading in HEADINGS]
    return {
        heading: lines[start + 1 : end]
        for heading, start, end in zip(HEADINGS, starts, starts[1:] + [len(lines)], strict=True)
    }


def check_entries(lines, bullets_per_entry, heading_pattern):
    entry_length = bullets_per_entry + 1
    assert len(lines) == 2 * entry_length
    titles = lines[::entry_length]
    assert len(set(titles)) == 2
    for start in range(0, len(lines), entry_length):
        assert re.fullmatch(heading_pattern, lines[start])
        assert all(
            re.fullmatch(r"- \S.*", line) for line in lines[start + 1 : start + entry_length]
        )


def test_resumes():
    resumes = load_fixture("resumes")
    assert len(resumes) == len(KINDS)
    assert {resume["kind"] for resume in resumes} == KINDS
    assert len({resume["id"] for resume in resumes}) == len(resumes)
    for resume in resumes:
        assert resume.keys() == {"id", "kind", "lines"}
        assert isinstance(resume["id"], str) and resume["id"].strip()
        lines = resume["lines"]
        assert isinstance(lines, list)
        assert all(isinstance(line, str) and line.strip() and "\n" not in line for line in lines)
        assert not CONTACT.search("\n".join(lines))

        sections = resume_sections(lines)
        affiliation = rf"[^|]+ \| {ORGANIZATION}"
        experience = sections["Experience"]
        check_entries(experience, 3, affiliation)
        assert len({entry.rsplit(" | ", 1)[1] for entry in experience[::4]}) == 2
        check_entries(sections["Projects"], 2, r"[^|\s][^|]*")
        assert len(sections["Education"]) == 1
        assert re.fullmatch(affiliation, sections["Education"][0])
        assert sections["Skills"]
        assert sum(line.startswith("- ") and bool(FIGURE.search(line)) for line in lines) >= 3


def test_jobs():
    resumes = {resume["id"]: resume["lines"] for resume in load_fixture("resumes")}
    jobs = load_fixture("jobs")
    job_ids = set()
    project_coverage = Counter()

    for job in jobs:
        assert job.keys() == {
            "id",
            "fit",
            "resume",
            "title",
            "company",
            "text",
            "backed",
            "reworded",
            "not_backed",
            "project_only",
        }
        job_id = job["id"]
        assert isinstance(job_id, str) and job_id.strip()
        assert job_id not in job_ids and job_id not in resumes
        job_ids.add(job_id)
        assert isinstance(job["title"], str) and job["title"].strip(), job_id
        assert re.fullmatch(ORGANIZATION, job["company"]), job_id
        assert job["fit"] in FIT_COUNTS, job_id
        ad = job["text"]
        assert 120 <= len(ad.split()) <= 200, job_id
        assert ad.splitlines().count("Requirements") == 1, job_id
        overview, requirements = ad.split("\nRequirements\n", 1)
        assert overview.strip() and requirements.strip(), job_id

        for field in ("backed", "reworded", "not_backed", "project_only"):
            terms = job[field]
            assert isinstance(terms, list), (job_id, field)
            assert all(isinstance(term, str) and term and term == term.strip() for term in terms)
            assert len({term.casefold() for term in terms}) == len(terms), (job_id, field)
            assert all(contains_term(ad, term) for term in terms), (job_id, field)
        assert not CONTACT.search(
            "\n".join(
                [
                    job["title"],
                    job["company"],
                    ad,
                    *job["backed"],
                    *job["reworded"],
                    *job["not_backed"],
                    *job["project_only"],
                ]
            )
        ), job_id

        lines = resumes[job["resume"]]
        resume_text = "\n".join(lines)
        sections = resume_sections(lines)
        outside_projects = "\n".join(
            line for heading, lines in sections.items() if heading != "Projects" for line in lines
        )
        projects = "\n".join(sections["Projects"])
        assert 3 <= len(job["backed"]) <= 6, job_id
        assert 2 <= len(job["not_backed"]) <= 4, job_id
        assert all(contains_term(resume_text, term) for term in job["backed"]), job_id
        assert all(not contains_term(resume_text, term) for term in job["not_backed"]), job_id
        assert all(not contains_term(resume_text, term) for term in job["reworded"]), job_id
        assert set(job["project_only"]) == {
            term
            for term in job["backed"]
            if contains_term(projects, term) and not contains_term(outside_projects, term)
        }, job_id
        if job["project_only"]:
            project_coverage[job["resume"]] += 1

        if job["fit"] == "conflicting":
            required = set(re.findall(r"^You must (?!never )(.+)\.$", requirements, re.MULTILINE))
            forbidden = set(re.findall(r"^You must never (.+)\.$", requirements, re.MULTILINE))
            assert required & forbidden, job_id

    assert len(jobs) == 20
    assert Counter(job["fit"] for job in jobs) == FIT_COUNTS
    assert sum(project_coverage.values()) >= 8
    assert set(project_coverage) == set(resumes)


def test_the_targeted_mode_has_work_on_some_jobs_and_none_on_others():
    """A term it can add is one the résumé backs in other words, on one bullet."""
    jobs = load_jobs()
    targets = {}
    for job in jobs:
        plan = classify(parse_text("\n".join(job.original)), job.ad)
        targets[job.id] = {
            target.term.casefold() for found in plan.targets.values() for target in found
        }

    assert targets == {job.id: {term.casefold() for term in job.reworded} for job in jobs}
    asked = [job for job in jobs if targets[job.id]]
    assert len(asked) >= 8 and len(jobs) - len(asked) >= 6
    assert {job.fit for job in asked} == set(FIT_COUNTS)
    assert len({job.resume_id for job in asked}) == len(KINDS)

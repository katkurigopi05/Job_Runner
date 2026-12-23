"""Every layout, and the Word and LaTeX files, read back and held to the résumé.

Three fictional résumés: one page, two pages, and a long skills list with
accents and links. `verify.check_pdf` answers for figures, tools and text that
is text; the rest here asks for every line, and for text outside the page.
"""

from __future__ import annotations

import io
import re
import uuid

import pytest
from docx import Document
from weasyprint import CSS, HTML

from packages.core.enums import ResumeFont, ResumeLayout
from packages.core.models import Project
from packages.tailor.assemble import assemble_html, render_resume
from packages.tailor.dates import trailing_date
from packages.tailor.docx_export import render_docx
from packages.tailor.latex_export import render_latex
from packages.tailor.parse import ParsedResume, extract_text
from packages.tailor.publish import render_cover_letter, studio_options
from packages.tailor.studio import as_printed
from packages.tailor.style import resume_css, uses_face
from packages.tailor.verify import check_pdf
from tests.latex_reader import latex_words

CONTACT = {
    "name": "Wren Fixture",
    "email": "wren@example.com",
    "phone": "(555) 010-0100",
    "links": ["linkedin.com/in/wren-fixture", "github.com/wren-fixture"],
}
JOBS = [
    ("Platform Engineer, Northwind Freight  Jan 2023 – May 2025", "Python, Kafka, PostgreSQL"),
    ("Software Engineer, Tern Analytics  Jun 2020 – Dec 2022", "Go, Redis, Docker"),
    ("Junior Developer, Plover Systems  Jul 2018 – May 2020", "TypeScript, React, Node.js"),
]
WORK = [
    "Built a parcel scanner in Python that reads {n}00 labels a minute at two depots.",
    "Reduced deployment time by {n}% with Docker images shared by three services — no downtime.",
    "Moved reporting from spreadsheets to PostgreSQL views used by {n} analysts.",
    "Wrote the on-call guide and ran {n} incident reviews with the operations team.",
]
EDUCATION = ["State University Hayward, CA  Aug 2014 – May 2018", "BSc in Computer Science"]
SKILLS = ["Languages: Python, Go, TypeScript, SQL", "Tools: Docker, Kafka, Redis, PostgreSQL"]


def _resume(contact: dict, **sections: list[str]) -> ParsedResume:
    return ParsedResume.model_validate({"contact": contact, "sections": sections})


def _experience(times: int) -> list[str]:
    lines: list[str] = []
    for number, (employer, stack) in enumerate(JOBS, start=1):
        work = [line.format(n=10 * number + turn) for turn in range(1, times + 1) for line in WORK]
        lines += [employer, stack, *work]
    return lines


RESUMES = {
    "one page": _resume(
        CONTACT,
        summary=["Engineer who builds data pipelines and the tools around them."],
        experience=_experience(1),
        skills=SKILLS,
        education=EDUCATION,
    ),
    "two pages": _resume(
        CONTACT,
        summary=["Engineer who builds data pipelines and the tools around them."],
        experience=_experience(4),
        projects=["Parcel Stream [GitHub]", "Built a Kafka consumer that replays 5,000 scans."],
        skills=SKILLS,
        education=EDUCATION,
        awards=["Dean's List 2017"],
    ),
    "long skills": _resume(
        {
            **CONTACT,
            "name": "Zoë Łukasz-Nuñez",
            "links": [
                *CONTACT["links"],
                "https://portfolio.example.com/zoe/case-studies/parcel_scanner?view=full&lang=fr#top",
            ],
        },
        summary=["Ingénieure who built tools for cafés in Málaga, Kraków and Besançon."],
        experience=_experience(1),
        skills=[
            *SKILLS,
            "Cloud: AWS, Azure, GCP, Terraform, Ansible, Kubernetes, Helm, Argo CD, Prometheus, "
            "Grafana, OpenTelemetry, Datadog, Vault, Consul, Nomad, Packer, Pulumi, CloudFormation",
            "Data: Spark, Flink, Airflow, dbt, Snowflake, BigQuery, Redshift, Iceberg, Parquet, "
            "Trino, Superset, Looker, pandas, NumPy, scikit-learn, PyTorch, MLflow, Ray, Dask",
            "Web: React, Next.js, Node.js, FastAPI, Django, Flask, GraphQL, gRPC, C#, C++, .NET",
        ],
        education=["École Polytechnique  Sep 2014 – Jun 2018", "BSc in Computer Science"],
        languages=["Français, Español, Polski"],
    ),
}
#: The same in each layout: a compact Studio draft is never cut to fit its one
#: page (`one_page.py` does that for a tailored résumé).
PAGES = {"one page": 1, "two pages": 2, "long skills": 1}
REPO = Project(
    id=uuid.UUID(int=1),
    candidate_id=uuid.UUID(int=2),
    source="github",
    name="depot_kit",
    url="https://github.com/wren-fixture/depot_kit",
    description="Helm charts for 12 small services",
    language="Python",
    topics_json=["kubernetes"],
    is_private=False,
)
TERMS = ("Kafka", "PostgreSQL", "Docker", "Go", "depot_kit")
_WORD = re.compile(r"\w+|[#+]")


def words(text: str) -> str:
    return " " + " ".join(_WORD.findall(text.casefold())) + " "


def missing(text: str, resume: ParsedResume) -> list[str]:
    """Lines of `resume` whose words are not in `text`, together and in order."""
    said = words(text)
    contact = resume.contact
    lines = [contact.name, contact.email, contact.phone, *contact.links]
    lines += [line for section in resume.sections.values() for line in section]
    # A link's marker is printed as nothing (`assemble._LINK_TAG_RE`).
    return [line for line in lines if line and words(line.replace("[GitHub]", "")) not in said]


def outside(resume: ParsedResume, layout: ResumeLayout) -> list[str]:
    """Text WeasyPrint placed past an edge of its page, at the size it was fitted to."""
    options = studio_options([REPO], layout)
    style = render_resume(resume, [REPO], options).style
    body = assemble_html(resume, [REPO], options)
    document = HTML(string=f"<body>{body}</body>").render(
        stylesheets=[CSS(string=resume_css(style))]
    )
    return [
        box.text
        for page in document.pages
        for box in page._page_box.descendants()
        if getattr(box, "text", None)
        and not (
            box.position_x >= 0
            and box.position_x + box.width <= page.width
            and box.position_y >= 0
            and box.position_y + box.height <= page.height
        )
    ]


@pytest.mark.parametrize("name", RESUMES)
@pytest.mark.parametrize("layout", ResumeLayout)
def test_the_pdf_holds_every_line(name: str, layout: ResumeLayout) -> None:
    resume = RESUMES[name]
    rendered = render_resume(resume, [REPO], studio_options([REPO], layout))
    pdf = rendered.pdf
    check = check_pdf(pdf, as_printed(resume, [REPO]), terms=TERMS)
    assert check.ok, check
    assert missing(extract_text(pdf, "resume.pdf"), resume) == []
    assert outside(resume, layout) == []
    assert check.pages == rendered.pages
    # Counted in the owner's faces. A machine without them sets wider type.
    face = ResumeFont.TIMES if layout is ResumeLayout.COMPACT else ResumeFont.HELVETICA
    if uses_face(pdf, face):
        assert check.pages == PAGES[name]


@pytest.mark.parametrize("font", ResumeFont)
def test_no_face_splits_a_word_in_two(font: ResumeFont) -> None:
    """`Te` set close read back as `T e` in DejaVu Sans, which a Linux machine
    sets every face it does not have in."""
    lines = ["Tools: TypeScript, Terraform, Trino, Vault, AWS", "Terraform and Tableau"]
    resume = _resume(CONTACT, summary=lines, experience=_experience(1))
    options = studio_options([], ResumeLayout.STANDARD)
    style = options.style.model_copy(update={"font": font})
    options = options.model_copy(update={"style": style})

    pdfs = [
        render_resume(resume, [], options).pdf,
        render_cover_letter("\n\n".join(lines), font=font),
    ]

    for pdf in pdfs:
        said = [line.strip() for line in extract_text(pdf, "printed.pdf").splitlines()]
        assert [line for line in lines if line not in said] == []


@pytest.mark.parametrize("name", RESUMES)
def test_compact_keeps_a_date_beside_its_entry(name: str) -> None:
    """Floated, every date was written before the page's first word."""
    text = extract_text(
        render_resume(RESUMES[name], [REPO], studio_options([REPO], ResumeLayout.COMPACT)).pdf,
        "resume.pdf",
    )
    dated = [line for line in RESUMES[name].section("experience") if trailing_date(line)]
    assert len(dated) == len(JOBS)
    for line in dated:
        assert any(words(line) in words(printed) for printed in text.splitlines()), line


@pytest.mark.parametrize("name", RESUMES)
@pytest.mark.parametrize("layout", ResumeLayout)
def test_the_latex_holds_every_line(name: str, layout: ResumeLayout) -> None:
    resume = RESUMES[name]
    said = latex_words(render_latex(resume, [REPO], studio_options([REPO], layout)))
    assert missing(said, resume) == []
    assert "depot_kit" in said and "Helm charts for 12 small services" in said


@pytest.mark.parametrize("name", RESUMES)
def test_the_word_file_holds_every_line(name: str) -> None:
    resume = RESUMES[name]
    document = Document(io.BytesIO(render_docx(resume, [REPO])))
    said = "\n".join(paragraph.text for paragraph in document.paragraphs)
    assert missing(said, resume) == []
    assert "depot_kit" in said and "Helm charts for 12 small services" in said


def test_a_dropped_line_would_be_seen() -> None:
    resume = RESUMES["one page"]
    [lost] = [line for line in resume.section("skills") if "Docker" in line]
    text = "\n".join(line for lines in resume.sections.values() for line in lines if line != lost)
    assert lost in missing(text, resume)

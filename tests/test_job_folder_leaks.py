"""Made-up private values, written every way a file might hold them."""

import pytest

from packages.export.job_folder import (
    ApprovedResume,
    JobFolder,
    PrivateContact,
    PrivateDetails,
    render,
)
from packages.export.redaction import RedactedFields, pattern_for

OWNER = PrivateDetails(
    name="José Fiction",
    email="jose@example.test",
    phone="555-010-4477",
    address="12 Elm St, Oakridge, CA 90000",
    profile_links=("https://github.com/jose-fic",),
    salary_answers=("120000",),
    other_values=("987654321", "Orion's clearance", "refs@example.test"),
    recruiter_mail=("Robin <robin@recruiter.test> wrote a fictional note",),
)
#: Written like this, the owner's details may not leave in any file.
ANYWHERE = {
    "phone, non-breaking hyphen": "555\u2011010\u20114477",
    "phone, minus sign": "555\u2212010\u22124477",
    "phone, Hebrew dash": "555\u05be010\u05be4477",
    "phone, Japanese dash": "555ー010ー4477",
    "phone, fullwidth digits": "５５５-０１０-４４７７",
    "phone, Arabic digits": "٥٥٥-٠١٠-٤٤٧٧",
    "phone, slashes": "555/010/4477",
    "phone, two lines": "555-010-\n4477",
    "phone, after a word": "Phone5550104477",
    "phone, zero-width space": "555\u200b0104477",
    "phone in a link": "tel:%2B1%2D555%2D010%2D4477",
    "email, tag": "jose+jobs@example.test",
    "email, capitals": "JOSE@EXAMPLE.TEST",
    "email, two lines": "jose@exam\nple.test",
    "email, hyphenated": "jose@exam-\nple.test",
    "email, spaces": "jose @ example.test",
    "email, spelled at": "jose [at] example.test",
    "email, entity": "jose&#64;example.test",
    "email, tag in a link": "https://x.test/?to=jose%2Bjobs%40example.test",
    "email, encoded twice": "jose%2540example.test",
    "email, partly encoded": "%6Aose@example.test",
    "name, capitals": "JOSÉ FICTION",
    "name, separate accent": "Jose\u0301 Fiction",
    "name, no accent": "Jose Fiction",
    "name, two lines": "José\nFiction",
    "name, reversed": "Fiction, José",
    "name, underscore": "José_Fiction_Resume.pdf",
    "name, ligature": "José ﬁction",
    "name in a link": "https://linkedin.test/in/jose-fiction-1",
    "street, spelled out": "12 Elm Street",
    "street, two lines": "12 Elm\nSt",
    "link, two lines": "github.com/jose-\nfic",
    "link inside a link": "https://x.test/?u=https%3A%2F%2Fgithub.com%2Fjose-fic",
    "link, at sign": "https://medium.test/@jose-fic",
    "link, subdomain": "https://jose-fic.github.io/work",
}
#: The posting may say these. The owner's own files may not.
OWNER_FILES = {
    "salary, cents": "$120,000.00",
    "salary, code": "USD120000",
    "salary, spaced": "120 000",
    "salary, K": "120 K",
    "salary, range": "120-150k",
    "number, grouped": "987-65-4321",
    "answer, curly quote": "Orion\u2019s clearance",
    "answer, tagged email": "refs+me@example.test",
    "recruiter address": "robin@recruiter.test",
    "ZIP code, state": "CA 90000",
    "ZIP code, city": "Oakridge 90000",
    "ZIP code, state spelled out": "Oakridge, California 90000",
    "ZIP code, label": "ZIP code: 90000",
}


def exported(line: str, private: PrivateDetails = OWNER) -> tuple[str, str]:
    folder = JobFolder(
        title="Engineer",
        url="https://jobs.example.test/1",
        posting_text=f"Start. {line} . End.",
        read_at=None,
        status="running",
        next_action="Wait",
        approved_resume=ApprovedResume(text=f"Start. {line} . End."),
        private=private,
    )
    files = render(folder)
    job = files["job.md"].decode().split("\n\n", 3)[-1].strip()
    return job, files["resume.txt"].decode()


@pytest.mark.parametrize("line", ANYWHERE.values(), ids=ANYWHERE)
def test_no_file_holds_an_owner_detail(line: str) -> None:
    for text in exported(line):
        assert line not in text and "[redacted]" in text
        assert text.startswith("Start. ") and text.endswith(" . End.")


def test_names_and_numbers_are_found_as_their_countries_write_them() -> None:
    chinese = PrivateDetails(name="王小明", phone="+44 20 7946 0958")
    for text in exported("我是王小明。020 7946 0958", chinese):
        assert "王小明" not in text and "7946" not in text


def test_ordinary_text_and_generated_ids_are_left_alone() -> None:
    private = PrivateDetails(name="Ada Fiction", salary_answers=("120000",))
    line = "120 engineers, 2026-12-22T00:00:00+00:00, 100% remote &amp; paid, Adaptive"
    assert exported(line, private) == (f"Start. {line} . End.",) * 2
    made = "3f2b9ada-1c4e-4a77-9ada-120000120000"
    assert RedactedFields("f", pattern_for(private, public=False)).text(made) == made


@pytest.mark.parametrize("line", OWNER_FILES.values(), ids=OWNER_FILES)
def test_the_owners_files_hold_no_answer(line: str) -> None:
    job, resume = exported(line)
    assert line in job
    assert line not in resume and "[redacted]" in resume


WILDER = PrivateDetails(
    name="Grace Wilder",
    email="cedar@owl.example",
    address="19 Fogbank Crescent, Seaport, ME 04001",
    profile_links=("https://www.linkedin.com/in/noisy-linnet",),
    additional_contacts=(PrivateContact(email="plum@reed.example"),),
    work_authorization_answers=("TN",),
    recruiter_mail=(" Mira <mira@dune.example> asks to call before dawn.",),
)


@pytest.mark.parametrize(
    "line",
    [
        "cedar (at) owl (dot) example",
        "cedar[at]owl[dot]example",
        "plum&#64reed.example",
        "plum&#x40reed.example",
        "19 Fogbank Cres",
        "https://linkedin.com/in/noisy_linnet",
        "G. Wilder",
        "G Wilder",
    ],
)
def test_other_spellings_leave_in_no_file(line: str) -> None:
    assert exported(line, WILDER) == ("Start. [redacted] . End.",) * 2


@pytest.mark.parametrize(
    ("saved", "written"),
    [("7 Moss Trl", "7 Moss Trail"), ("7 Park View Road", "7 Park View Rd")],
)
def test_a_street_ending_is_found_long_or_short(saved: str, written: str) -> None:
    private = PrivateDetails(address=f"{saved}, Seaport, ME 04001")
    assert exported(written, private) == ("Start. [redacted] . End.",) * 2


@pytest.mark.parametrize("line", ["TN", "asks to call before dawn"])
def test_short_answers_and_quoted_mail_leave_the_owners_files_only(line: str) -> None:
    assert exported(line, WILDER) == (f"Start. {line} . End.", "Start. [redacted] . End.")


def test_a_short_answer_is_not_an_ordinary_word_in_small_letters() -> None:
    private = PrivateDetails(work_authorization_answers=("OPT", "US", "No", "5"))
    line = "Contact us to opt in. NO 5"
    assert exported(line, private)[1] == f"Start. {line} . End."
    assert exported("OPT, US", private)[1] == "Start. [redacted], [redacted] . End."


KETTER = PrivateDetails(
    name="Grace Will Mark Ketter", address="19 Fogbank Crescent, Seaport, ME 08320"
)


@pytest.mark.parametrize(
    "line",
    [
        "Grace period",
        "Will provide",
        "Mark tasks done",
        "Use Grace Hopper GPUs",
        "Requisition 08320",
        "e.g. Will",
        "Grace. Will provide",
    ],
)
def test_ordinary_words_and_numbers_stay(line: str) -> None:
    assert exported(line, KETTER) == (f"Start. {line} . End.",) * 2


@pytest.mark.parametrize(
    "line",
    ["Grace Ketter", "Ketter, Grace", "Grace W. Ketter", "Grace W Ketter", "Grace K.", "Ketter"],
)
def test_an_ordinary_word_beside_the_rest_of_the_name_is_hidden(line: str) -> None:
    resume = exported(line, KETTER)[1]
    assert "[redacted]" in resume
    assert not any(part in resume for part in ("Grace", "Ketter"))


def test_an_initial_and_an_ordinary_last_name_need_the_full_stop() -> None:
    private = PrivateDetails(name="Ivan Will")
    assert exported("I will build", private) == ("Start. I will build . End.",) * 2
    assert exported("I. Will", private) == ("Start. [redacted] . End.",) * 2

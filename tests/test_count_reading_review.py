"""What the independent review of the count form found, each one a wrong number it gave."""

from __future__ import annotations

import time

import pytest

from apps.api.chat_stats import stat_reply
from apps.api.count_reading import read_with_model
from packages.core.models import Company, Posting
from packages.matching.form_check import names_left_out
from packages.matching.question_form import CountForm
from packages.matching.question_words import plain
from packages.matching.stat_plan import QuestionKind
from packages.matching.stat_question import parse_stat_question
from packages.matching.stats_schema import WorkMode
from packages.matching.title_spelling import title_corrections
from tests.test_count_reading import Answers, plan


def counts(**jobs):
    return {"asks": "count", "jobs": jobs}


@pytest.fixture
async def held(db_session):
    company = Company(name="Acorn")
    db_session.add(company)
    await db_session.flush()
    db_session.add_all(
        Posting(
            company_id=company.id, title=title, location="Oakland, CA", url=f"https://x.test/{at}"
        )
        for at, title in enumerate(["Welder", "C++ Engineer", "Engineer"])
    )
    await db_session.flush()
    return db_session


@pytest.mark.parametrize(
    ("question", "form"),
    [
        (
            "How many remote senior welder gigs at Acorn?",
            {**counts(title="welder"), "chatter": ["remote", "senior", "acorn"]},
        ),
        ("welder gigs, at Acorn, how many", {**counts(title="welder"), "chatter": ["at Acorn"]}),
        ("How many C++ engineer gigs do we have?", counts(title="engineer")),
        ("How many welder gigs require Kubernetes?", counts(title="welder")),
    ],
)
async def test_a_limit_is_never_lost_by_calling_it_chatter_or_leaving_it_out(held, question, form):
    read = await read_with_model(Answers(form), question, [], held)
    assert read.kind is QuestionKind.UNREAD
    assert not read.requests


async def test_a_skill_named_like_an_ordinary_word_is_not_a_limit(held):
    form = CountForm.model_validate(counts(title="welder"))
    assert await names_left_out(held, form, "how many welder jobs before they go") == ()


async def test_a_limit_put_in_other_words_is_asked_about_again():
    form = {**counts(title="welder"), "cannot_hold": ["salary"]}
    read = await plan("How many welder gigs pay six figures?", form)
    assert not read.requests
    model = Answers([form, {**counts(title="welder"), "cannot_hold": ["pay six figures"]}])
    read = await read_with_model(model, "How many welder gigs pay six figures?", [])
    assert read.unread == ("pay six figures",)
    assert 'never said "salary"' in model.sent[1]


@pytest.mark.parametrize(
    "question",
    [
        "How many of my applications for remote jobs were rejected?",
        "How many of my applications were not rejected?",
        "How many of my senior applications were rejected?",
    ],
)
async def test_a_narrower_count_of_applications_goes_to_their_list(question):
    assert await plan(question, {"asks": "applications", "status": "rejected"}) is None


@pytest.mark.parametrize("asks", ["percentage", "ratio"])
async def test_a_share_of_the_employers_is_not_a_share_of_their_jobs(asks):
    form = {"asks": asks, "unit": "employers", "jobs": {"work_mode": "remote"}, "compared_with": {}}
    read = await plan("What percent of employers are remote?", form)
    assert not read.requests


@pytest.mark.parametrize("by_model", [True, False])
async def test_employers_hiring_either_of_two_jobs_are_counted_as_employers(by_model):
    question = "How many employers are hiring welders or painters?"
    form = {**counts(title="welder", more_titles=["painter"]), "unit": "employers"}
    read = await plan(question, form) if by_model else parse_stat_question(question)
    assert read.companies and not read.either
    assert read.requests[0].any_titles == ("welder", "painter")


@pytest.mark.parametrize(
    ("question", "first", "second"),
    [
        ("remote painter jobs and how many on-site welder jobs", "remote", "not_remote"),
        ("painter jobs and remote welder jobs", "any", "remote"),
        ("remote painter jobs and welder jobs", "remote", "any"),
        ("painter and remote welder jobs", "any", "remote"),
        ("painter jobs are remote and how many welder jobs are on-site", "remote", "not_remote"),
    ],
)
def test_each_of_two_counts_keeps_its_own_limit(question, first, second):
    read = parse_stat_question(f"how many {question}")
    assert [request.title for request in read.requests] == ["painter", "welder"]
    assert [request.work_mode for request in read.requests] == [first, second]


def test_a_level_said_of_each_job_is_kept_for_each():
    read = parse_stat_question("how many senior painter and junior welder jobs")
    assert read.requests[0].ranks and not read.requests[0].level
    assert read.requests[1].level == "junior" and not read.requests[1].ranks


@pytest.mark.parametrize(
    "question", ["remote painter and welder jobs", "painter jobs and welder jobs at Acorn"]
)
def test_a_limit_said_once_is_of_both_jobs(question):
    read = parse_stat_question(f"how many {question}")
    assert read.requests[0].any_titles == ("painter", "welder")
    assert read.requests[0].work_mode == "remote" or read.requests[0].company == "acorn"


def test_two_places_are_not_counted_as_one():
    read = parse_stat_question("how many painter jobs in Oakland and welder jobs in San Diego")
    assert read is None or not read.requests


def test_remote_or_on_site_is_every_job_and_not_half_of_them():
    read = parse_stat_question("how many employers have remote or on-site jobs")
    assert read.companies
    assert read.requests[0].work_mode is WorkMode.ANY


def test_a_plus_in_a_name_is_not_the_word_and():
    assert parse_stat_question("how many C++ engineer jobs").requests[0].title == "c++ engineer"


async def test_spelling_is_read_from_words_counted_in_the_database(db_session):
    db_session.add_all(
        Posting(url=f"https://x.test/s/{at}", title=title)
        for at, title in enumerate(
            ["Prosthetist", "Prosthetist II", "Prosthetist, prosthetist", "X"]
        )
    )
    await db_session.flush()
    asked = parse_stat_question("how many prosthetst jobs")
    assert await title_corrections(db_session, asked.requests) == {"prosthetst": "prosthetist"}


@pytest.mark.parametrize(
    ("typed", "read_as"),
    [
        ("how many TPM (technical program manager) jobs", "technical program manager"),
        ("how many TPM (technical program manager) jobs (open)", "technical program manager"),
    ],
)
def test_a_name_and_its_first_letters_are_one_name(typed, read_as):
    assert read_as in plain(typed) and "tpm" not in plain(typed)


@pytest.mark.parametrize("ending", [", top 5", " top 10?", ",  the top 3 !"])
def test_how_many_to_show_is_not_part_of_the_question(ending):
    whole = parse_stat_question("which companies have the most welder jobs")
    assert parse_stat_question(f"which companies have the most welder jobs{ending}") == whole


@pytest.mark.parametrize("sign", ["!", "\t", "(", " (", ",", "of a", "a (", "is there more a "])
def test_a_long_run_of_one_sign_is_read_quickly(sign):
    started = time.perf_counter()
    parse_stat_question(("how many " + sign * 4000)[:4000] + " top x")
    assert time.perf_counter() - started < 2


@pytest.mark.parametrize(
    ("question", "first", "second"),
    [
        (
            "how many on-site painter jobs and how many remote welder jobs?",
            {"title": "painter", "work_mode": "not_remote"},
            {"title": "welder", "work_mode": "remote"},
        ),
        (
            "how many remote painter openings versus on-site welder openings?",
            {"title": "painter", "work_mode": "remote"},
            {"title": "welder", "work_mode": "not_remote"},
        ),
        (
            "how many remote painter gigs and on-site painter gigs?",
            {"title": "painter", "work_mode": "remote"},
            {"title": "painter", "work_mode": "not_remote"},
        ),
        (
            "how many senior painters and how many welders?",
            {"title": "painter", "ranks": ("senior",)},
            {"title": "welder", "ranks": ()},
        ),
        (
            "how many painter jobs except engineers and how many welder jobs?",
            {"title": "painter", "without_titles": ("engineer",)},
            {"title": "welder", "without_titles": ()},
        ),
        (
            "how many painter jobs and how many welder jobs in Boston?",
            {"title": "painter", "located": None},
            {"title": "welder", "located": "Boston"},
        ),
        (
            "how many painter jobs are remote and how many are on-site in Seattle?",
            {"title": "painter", "work_mode": "remote", "located": None},
            {"title": "painter", "work_mode": "not_remote", "located": "Seattle"},
        ),
        (
            "how many remote jobs and how many jobs?",
            {"title": None, "work_mode": "remote"},
            {"title": None, "work_mode": "any"},
        ),
    ],
)
def test_two_questions_in_one_are_two_counts(question, first, second):
    read = parse_stat_question(question)
    assert [
        {field: getattr(request, field) for field in side}
        for request, side in zip(read.requests, (first, second), strict=True)
    ] == [first, second]


async def test_two_counts_in_two_places_each_name_their_own(held):
    asked = "how many welder jobs in Oakland and how many engineer jobs in Boston?"
    reply = await stat_reply(held, parse_stat_question(asked))
    counted, other = [line for line in reply.reply.splitlines() if "open posting" in line][:2]
    assert counted.startswith("1 ") and "Oakland" in counted and "welder" in counted
    assert other.startswith("0 ") and "Boston" in other and "engineer" in other


@pytest.mark.parametrize(
    "question",
    [
        "how many employers have remote painter jobs or on-site welder jobs?",
        "how many employers hire painters and welders?",
        "how many employers hire painters and how many hire welders?",
        "break down the number of employers by title",
        "how many painter jobs, how many welder jobs and how many driver jobs?",
    ],
)
def test_what_is_not_counted_here_is_refused(question):
    read = parse_stat_question(question)
    assert read.kind is QuestionKind.UNREAD and read.settled


@pytest.mark.parametrize(
    ("question", "form"),
    [
        (
            "How many employers offer remote and on-site jobs?",
            {**counts(), "unit": "employers"},
        ),
        (
            "Of the employers, what percentage offer remote jobs?",
            {"asks": "percentage", "jobs": {"work_mode": "remote"}},
        ),
        ("How many welder gigs, Acorn only?", {**counts(title="welder"), "chatter": ["acorn"]}),
        ("How many engineer gigs need machine learning?", counts(title="engineer")),
    ],
)
async def test_a_form_that_leaves_a_limit_out_is_never_counted(held, question, form):
    read = await read_with_model(Answers(form), question, [], held)
    assert not read.requests


@pytest.mark.parametrize(
    "question",
    [
        "How many applications of mine were never rejected?",
        "How many of my applications for closed jobs were rejected?",
    ],
)
async def test_a_turned_round_count_of_applications_goes_to_their_list(question):
    assert await plan(question, {"asks": "applications", "status": "rejected"}) is None


def test_an_employers_letters_are_not_the_limit_beside_them():
    assert parse_stat_question("how many jobs at RO (remote only)").requests[0].company == "ro"

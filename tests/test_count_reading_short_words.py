"""Short words, slips and pointing back, in a counting question the model reads.

Each of these once gave a number for something else than what was asked.
"""

from __future__ import annotations

import pytest

from apps.api.chat_stats import answer_stat_question
from apps.api.count_reading import needs_reading, read_with_model
from packages.core.models import Company, Posting
from packages.matching.question_form import leans_back
from packages.matching.slips import abbreviates
from packages.matching.stat_plan import QuestionKind
from packages.matching.stat_question import parse_stat_question
from packages.matching.stats_schema import Place, WorkMode
from packages.matching.title_spelling import title_corrections, unknown_names
from tests.test_count_reading import Answers, plan

BEFORE = ("how many forklift driver jobs are in Fresno",)


def counts(**jobs):
    return {"asks": "count", "jobs": jobs}


@pytest.mark.parametrize(
    ("short", "full", "is_short_for"),
    [
        ("mktg", "marketing", True),
        ("biz", "business", True),
        ("snr", "senior", True),
        ("engr", "engineer", True),
        ("sw", "software", True),
        ("jr", "junior", True),
        ("c", "chemist", False),
        ("mgr", "engineer", False),
        ("marketin", "marketing", False),
        ("c++", "commercial", False),
    ],
)
def test_a_short_form_has_the_words_letters_in_order(short, full, is_short_for):
    assert abbreviates(short, full) is is_short_for


async def test_a_short_form_written_in_full_is_the_owners_word():
    read = await plan("mktg analyst gigs, the number", counts(title="marketing analyst"))
    assert read.requests[0].title == "marketing analyst"


async def test_it_is_never_short_for_a_job():
    form = counts(title="italian teacher")
    assert not (await plan("how many teacher jobs is it", form)).requests


def test_words_a_text_should_not_hold_are_never_searched_for_as_one_phrase():
    for question in (
        "how many descriptions mention Python but not Java",
        "how many descriptions mention Python or Java",
    ):
        asked = parse_stat_question(question)
        assert asked is None or all(request.mentions is None for request in asked.requests)


async def test_a_title_that_is_a_skill_is_believed_at_once(db_session):
    model = Answers(counts(title="tableau"))
    read = await read_with_model(model, "how many ads say Tableau in the title", [], db_session)
    assert read.requests[0].title == "tableau"
    assert len(model.sent) == 1


@pytest.mark.parametrize(
    ("question", "titles"),
    [
        ("how many jobs excluding welders and painters", ("welder", "painter")),
        ("how many jobs except research and development engineers", None),
    ],
)
def test_each_title_left_out_is_its_own(question, titles):
    left_out = parse_stat_question(question).requests[0].without_titles
    assert left_out == (titles or ("research and development engineer",))


def test_what_an_employer_posted_is_the_employers_date():
    request = parse_stat_question("how many welder jobs did Acorn post last week").requests[0]
    assert (request.company, request.published, request.first_seen) == ("acorn", "last week", None)


def test_at_least_names_no_employer():
    asked = parse_stat_question("how many welder jobs at least 3 weeks old")
    assert all(request.company is None for request in asked.requests)


def test_anywhere_in_a_place_is_that_place():
    asked = parse_stat_question("how many welder jobs anywhere in Fresno")
    assert all(request.place is not Place.EVERYWHERE for request in asked.requests)
    asked = parse_stat_question("how many welder jobs anywhere")
    assert asked.requests[0].place is Place.EVERYWHERE


@pytest.mark.parametrize(
    "question",
    [
        "ratio of remote to on-site welder jobs",
        "ratio of remote to office for welders",
        "how many remote and how many on-site welder jobs",
    ],
)
def test_a_job_named_last_is_the_job_of_both_sides(question):
    remote, on_site = parse_stat_question(question).requests
    assert remote.title == on_site.title == "welder"
    assert (remote.work_mode, on_site.work_mode) == (WorkMode.REMOTE, WorkMode.NOT_REMOTE)


def test_an_employer_named_last_is_the_employer_of_both_sides():
    welders, painters = parse_stat_question("ratio of welders to painters at Acorn").requests
    assert (welders.title, painters.title) == ("welder", "painter")
    assert welders.company == painters.company == "acorn"


async def test_two_employers_are_never_one_name(db_session):
    db_session.add_all([Company(name="Acorn"), Company(name="Birch and Sons")])
    await db_session.flush()
    either = parse_stat_question("how many jobs at Acorn or Birch")
    assert either is None or all(request.company is None for request in either.requests)
    both = parse_stat_question("how many jobs at Acorn and Birch")
    assert await unknown_names(db_session, both.requests) == ("acorn and birch",)
    one = parse_stat_question("how many jobs at Birch and Sons")
    assert await unknown_names(db_session, one.requests) == ()


async def test_two_titles_left_out_are_two_titles():
    form = counts(title="analyst", not_title="credit, risk")
    read = await plan("analyst ads but not credit and not risk, how many", form)
    assert read.requests[0].without_titles == ("credit", "risk")


async def test_a_level_inside_an_exact_title_is_part_of_it():
    form = counts(title="data analyst", exact_title=True, level="senior")
    read = await plan("ads titled exactly 'Senior Data Analyst', how many", form)
    assert read.requests[0].exact_title == "senior data analyst"
    assert read.requests[0].ranks == ()


@pytest.mark.parametrize(
    "question",
    [
        "welder jobs with no location filter, how many",
        "how many welder jobs without any place restriction",
        "how many welder jobs, no geographic limits at all",
    ],
)
def test_no_place_limit_is_every_place_and_not_a_missing_one(question):
    assert parse_stat_question(question).requests[0].place is Place.EVERYWHERE


async def test_titles_only_looks_in_the_title():
    form = {**counts(skills=["Python"]), "cannot_hold": ["titles only"]}
    read = await plan("titles only: how many say Python", form)
    assert read.requests[0].title == "python"
    assert read.requests[0].skills == ()


def test_r_before_open_is_a_verb_and_not_the_language():
    assert parse_stat_question("how many welder jobs r open").requests[0].skills == ()
    assert parse_stat_question("how many welder jobs need R").requests[0].skills == ("r",)


def test_something_open_is_any_job_and_not_the_one_asked_about_before():
    asked = parse_stat_question("the number of employers with something open", list(BEFORE))
    assert asked.companies
    assert asked.requests[0] == parse_stat_question("how many jobs are open").requests[0]


def test_from_home_is_remote():
    asked = parse_stat_question("how many welder jobs can i do from home")
    assert asked.requests[0].work_mode is WorkMode.REMOTE


@pytest.mark.parametrize(
    ("question", "leans"),
    [
        ("Only ads titled Welder. What is the count?", False),
        ("only the remote ones?", True),
        ("spread across how many employers?", True),
        ("everything except Acorn, how many", False),
        ("anything in Fresno? the number please", False),
        ("just the count of employers with anything open", False),
        ("as a share of everything open?", True),
        ("anything else in Fresno?", True),
        ("and anything remote?", True),
    ],
)
def test_what_only_opens_decides_whether_it_points_back(question, leans):
    assert leans_back(question) is leans


def test_another_job_after_a_count_is_that_count_again():
    assert needs_reading("ok try crane operator", None, list(BEFORE))
    assert not needs_reading("ok try crane operator", None, [])
    assert not needs_reading("show me crane operator jobs", None, list(BEFORE))
    assert not needs_reading("ok try crane operator", None, ["write a cover letter"])


@pytest.mark.parametrize(
    "question",
    [
        "how many jobs like that one",
        "number of jobs similar to it",
        "count of jobs resembling this",
    ],
)
@pytest.mark.parametrize("earlier", [(), BEFORE])
async def test_jobs_like_one_shown_are_never_every_job(question, earlier):
    read = await plan(question, {"asks": "count", "jobs": {}}, earlier)
    assert read.kind is QuestionKind.UNREAD
    assert not read.requests


@pytest.mark.parametrize("is_outright", [True, False])
async def test_a_refused_form_is_said_to_be_uncounted_when_a_number_was_asked(is_outright):
    question = "how many of the welder jobs, roughly" if is_outright else "welder jobs, any good"
    read = await read_with_model(Answers("no form here"), question, [])
    assert (read is not None) is is_outright
    if read is not None:
        answer = await answer_stat_question(None, read)
        assert answer.text.startswith("I did not count")
        assert "“”" not in answer.text


async def _posted(session, *titles):
    session.add_all(
        Posting(url=f"https://example.test/short/{at}", title=title)
        for at, title in enumerate(titles)
    )
    await session.flush()


async def test_a_word_only_begun_in_a_title_is_a_slip(db_session):
    await _posted(db_session, *["DevOps Engineer"] * 3)
    asked = parse_stat_question("how many devop engineer jobs")
    assert await title_corrections(db_session, asked.requests) == {"devop": "devops"}


@pytest.mark.parametrize(
    ("question", "form"),
    [
        ("welder jobs with the pay missing, how many", counts(description_says="pay missing")),
        ("how many welder jobs that are not welder", counts(title="welder", not_title="welder")),
        ("sr. welder positions, count", counts(title="welder")),
        (
            "welder jobs shut last week, how many",
            counts(title="welder", state="closed", added="last week"),
        ),
        ("ads that mention Python or Java, how many", counts(description_says="Python or Java")),
        (
            "welder jobs needing Python, not Java, how many",
            counts(skills=["python"], not_title="java"),
        ),
    ],
)
async def test_a_form_that_says_something_else_is_not_counted(db_session, question, form):
    await _posted(db_session, "Welder")
    read = await read_with_model(Answers(form), question, [], db_session)
    assert read.kind is QuestionKind.UNREAD


async def test_not_a_single_one_leaves_nothing_out(db_session):
    await _posted(db_session, "Welder")
    question = "so there is not a single welder job, right"
    read = await read_with_model(Answers(counts(title="welder")), question, [], db_session)
    assert read.kind is QuestionKind.COUNTS
    assert read.requests[0].title == "welder"

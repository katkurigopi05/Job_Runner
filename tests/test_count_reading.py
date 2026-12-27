"""A counting question the rules cannot read, put into a form by the chat's model.

The model is a stub here: what is tested is that its answer only ever chooses
filters the owner said, that code does the counting, and that a wrong, late or
missing answer changes nothing.
"""

from __future__ import annotations

import json

import pytest

from apps.api.count_reading import needs_reading, read_with_model, sounds_like_a_count
from packages.core.models import Posting
from packages.llm.provider import LLMError
from packages.matching.question_form import leans_back
from packages.matching.stat_plan import QuestionKind
from packages.matching.stat_question import parse_stat_question
from packages.matching.stats_schema import GroupBy, ListingState, Place, WorkMode
from tests.test_chat_company_applications import _setup as own_applications


class Answers:
    """A model that says one thing, and remembers what it was sent."""

    name = "kaggle"
    model = "stub-model"

    def __init__(self, answer: object) -> None:
        self.answer = answer
        self.sent: list[str] = []

    async def complete(self, system, user, *, max_tokens=1024, temperature=0.0):
        self.sent.append(user)
        answers = self.answer if isinstance(self.answer, list) else [self.answer]
        answer = answers[min(len(self.sent), len(answers)) - 1]
        if isinstance(answer, Exception):
            raise answer
        return answer if isinstance(answer, str) else json.dumps(answer)


async def plan(question, form, earlier=()):
    return await read_with_model(Answers(form), question, list(earlier))


async def test_the_form_becomes_the_plan_the_rules_would_make():
    form = {"asks": "count", "jobs": {"title": "data engineer", "work_mode": "remote"}}
    read = await plan("data engineer gigs, remote ones, what've we got", form)
    assert read == parse_stat_question("how many remote data engineer jobs")


async def test_every_filter_reaches_the_request():
    question = (
        "nurse gigs at acorn around sacramento put up in the last 7 days, shut ones too, "
        "no senior, python"
    )
    jobs = {
        "title": "nurse",
        "employer": "Acorn",
        "place": "Sacramento",
        "posted": "last 7 days",
        "state": "any",
        "not_level": "senior",
        "skills": ["python"],
    }
    request = (await plan(question, {"asks": "count", "jobs": jobs})).requests[0]
    assert request.title == "nurse"
    assert request.company == "acorn"
    assert request.located == "Sacramento"
    assert request.published == "7 days"
    assert request.state is ListingState.ANY
    assert request.without_ranks == ("senior",)
    assert request.skills == ("python",)


@pytest.mark.parametrize(
    "jobs",
    [
        {"title": "nurse", "employer": "Birch"},
        {"title": "nurse", "place": "Boston"},
        {"title": "surgeon"},
        {"title": "nurse", "skills": ["python"]},
    ],
)
async def test_a_value_the_owner_never_said_is_thrown_away(jobs):
    assert await plan("nurse gigs, whats the damage", {"asks": "count", "jobs": jobs}) is None


async def test_a_corrected_slip_is_still_the_owners_word():
    read = await plan("nurze gigs, how many", {"asks": "count", "jobs": {"title": "nurse"}})
    assert read.requests[0].title == "nurse"


async def test_a_limit_the_form_cannot_hold_stops_the_count():
    form = {
        "asks": "count",
        "jobs": {"title": "nurse"},
        "cannot_hold": ["with a pension", "for left handers"],
    }
    read = await plan("nurse gigs with a pension, how many", form)
    assert read.kind is QuestionKind.UNREAD
    # What the owner did not say is not shown back to them as their words.
    assert read.unread == ("with a pension",)


async def test_shares_ratios_and_rankings():
    part = {"title": "nurse", "work_mode": "remote"}
    share = await plan(
        "remote slice of the nurse pie",
        {"asks": "percentage", "jobs": part, "compared_with": {"title": "nurse"}},
    )
    assert share.kind is QuestionKind.SHARE
    assert [r.work_mode for r in share.requests] == [WorkMode.REMOTE, WorkMode.ANY]
    ratio = await plan(
        "nurses per driver",
        {"asks": "ratio", "jobs": {"title": "nurse"}, "compared_with": {"title": "driver"}},
    )
    assert [r.title for r in ratio.requests] == ["nurse", "driver"]
    most = await plan("which employer has most jobs", {"asks": "ranking", "by": "employer"})
    assert most.kind is QuestionKind.MOST
    assert most.requests[0].group_by is GroupBy.COMPANY
    split = await plan(
        "nurse gigs remote vs not",
        {"asks": "breakdown", "jobs": {"title": "nurse"}, "by": "work_mode"},
    )
    assert [r.work_mode for r in split.requests] == [WorkMode.REMOTE, WorkMode.NOT_REMOTE]
    firms = await plan("employer tally", {"asks": "count", "unit": "employers"})
    assert firms.companies


async def test_a_follow_up_is_sent_with_the_questions_before_it_and_nothing_else():
    model = Answers({"asks": "count", "jobs": {"title": "nurse", "place": "California"}})
    read = await read_with_model(model, "what about in california", ["how many nurse jobs"])
    assert read.requests[0].place is Place.CALIFORNIA
    assert read.requests[0].title == "nurse"
    assert model.sent == [
        "Earlier questions:\n- how many nurse jobs\n\nQuestion: what about in california"
    ]


@pytest.mark.parametrize(
    "answer",
    [
        "There are 12 nurse jobs.",
        "{",
        {"asks": "guess"},
        {"asks": "not_a_count"},
        {"asks": "count", "jobs": {"title": "nurse", "posted": "since the war"}},
        LLMError("the notebook is off"),
    ],
)
async def test_no_usable_answer_changes_nothing(answer):
    read = await plan("nurse gigs, whats the number", answer)
    assert read is None or read.kind is QuestionKind.UNREAD


def test_the_model_is_asked_only_when_the_rules_stop():
    read = "how many nurse jobs"
    assert not needs_reading(read, parse_stat_question(read), [])
    unread = "nurse gigs number"
    assert needs_reading(unread, None, [])
    assert not needs_reading("show me nurse jobs in Oakland", None, [])
    assert sounds_like_a_count("which employer has most jobs")
    assert not needs_reading("how many are waiting on me?", None, [])
    assert not needs_reading("any jobs with job types AI engineer", None, [])
    pointed = parse_stat_question("how many of them are remote?")
    assert not needs_reading("how many of them are remote?", pointed, [])


async def test_the_chat_counts_in_code_and_says_who_read_it(client, monkeypatch):
    from apps.api.routers import chat

    model = Answers({"asks": "count", "jobs": {"title": "nurse"}})
    monkeypatch.setattr(chat, "provider_for", lambda selected: (model, model.model))
    monkeypatch.setattr(chat, "parse_stat_question", lambda *args: None)
    response = await client.post(
        "/chat", json={"message": "nurse gigs number", "provider": "kaggle"}
    )
    reply = response.json()
    assert reply["reply"].startswith("0 open postings with “nurse” in the title")
    assert "The model only read the question." in reply["reply"]
    assert reply["provider"] == "kaggle" and reply["model"] == "stub-model"
    assert reply["local"] is False
    assert model.sent[0] == "Question: nurse gigs number"
    # Nothing here is called a nurse: asked once whether that was a short form, then believed.
    assert len(model.sent) == 2 and 'Nothing here is called "nurse"' in model.sent[1]


async def test_the_rules_reply_stands_when_the_model_is_off(client, monkeypatch):
    from apps.api.routers import chat

    off = Answers(LLMError("the notebook is off"))
    monkeypatch.setattr(chat, "provider_for", lambda selected: (off, off.model))
    response = await client.post(
        "/chat",
        json={"message": "how many nurse jobs with a pension", "provider": "kaggle"},
    )
    reply = response.json()
    assert reply["reply"].startswith("I did not count"), reply["reply"]
    assert reply["provider"] == "facts"


@pytest.fixture
async def acorn(db_session):
    """One employer with one driver posting, so both words are known here."""
    from packages.core.models import Company, Posting

    company = Company(name="Acorn")
    db_session.add(company)
    await db_session.flush()
    db_session.add(
        Posting(
            company_id=company.id,
            title="Delivery Driver",
            url="https://jobs.example.com/driver-1",
            location="Oakland, CA",
        )
    )
    await db_session.flush()
    return db_session


async def test_a_dropped_word_is_told_back_once_and_put_right(acorn):
    model = Answers(
        [
            {"asks": "count", "jobs": {"employer": "acorn"}},
            {"asks": "count", "jobs": {"employer": "acorn", "title": "driver"}},
        ]
    )
    read = await read_with_model(model, "acorn driver postings count", [], acorn)
    assert (read.requests[0].company, read.requests[0].title) == ("acorn", "driver")
    assert 'You left out "driver".' in model.sent[1]


async def test_a_word_dropped_twice_is_never_a_confident_number(acorn):
    model = Answers({"asks": "count", "jobs": {"employer": "acorn"}})
    read = await read_with_model(model, "acorn driver postings count", [], acorn)
    assert read.kind is QuestionKind.UNREAD and read.unread == ("driver",)
    assert len(model.sent) == 2


async def test_a_word_that_limits_nothing_may_be_called_chatter(acorn):
    form = {"asks": "count", "jobs": {"title": "driver"}}
    model = Answers([form, {**form, "chatter": ["Oakland"]}])
    read = await read_with_model(model, "driver gigs number, cheers from Oakland", [], acorn)
    assert read.requests[0].title == "driver"


@pytest.mark.parametrize(
    ("question", "missed"),
    [
        ("remote driver gigs number", "remote"),
        ("driver gigs minus acorn, number", "minus"),
    ],
)
async def test_a_limit_the_form_lost_is_named(acorn, question, missed):
    model = Answers({"asks": "count", "jobs": {"title": "driver"}})
    read = await read_with_model(model, question, [], acorn)
    assert read.kind is QuestionKind.UNREAD and missed in read.unread
    assert f'You left out "{missed}".' in model.sent[1]


@pytest.mark.parametrize(
    ("question", "field"),
    [
        ("driver gigs posted this week, number", "published"),
        ("driver gigs we found this week, number", "first_seen"),
    ],
)
@pytest.mark.parametrize("filled", ["added", "posted"])
async def test_the_owners_verb_says_which_date_is_meant(question, field, filled):
    read = await plan(question, {"asks": "count", "jobs": {"title": "driver", filled: "this week"}})
    kept = {name: getattr(read.requests[0], name) for name in ("published", "first_seen")}
    assert kept == {"published": None, "first_seen": None, field: "this week"}


async def test_an_earlier_question_held_back_from_a_remote_model_is_not_sent(client, monkeypatch):
    from apps.api.routers import chat

    model = Answers({"asks": "count", "jobs": {"title": "nurse"}})
    monkeypatch.setattr(chat, "provider_for", lambda selected: (model, model.model))
    monkeypatch.setattr(chat, "parse_stat_question", lambda *args: None)
    history = [
        {"question": "what did the recruiter say", "answer": "Hello", "mail_in_context": True},
        {"question": "how many driver jobs", "answer": "3", "mail_in_context": False},
    ]
    body = {"message": "what about nurse gigs", "provider": "kaggle", "history": history}
    await client.post("/chat", json=body)
    assert "how many driver jobs" in model.sent[0]
    assert "recruiter" not in model.sent[0]


async def test_a_choice_the_owner_never_made_is_dropped():
    jobs = {"title": "nurse", "state": "any", "exact_title": True, "work_mode": "remote"}
    read = await plan("nurse gigs that are open, number", {"asks": "count", "jobs": jobs})
    assert read == parse_stat_question("how many nurse jobs")


async def test_an_old_filter_never_narrows_a_question_that_names_its_own_jobs():
    model = Answers({"asks": "count", "jobs": {"title": "nurse"}})
    question = "nurse postings, whats the number"
    await read_with_model(model, question, ["how many remote driver jobs in Oakland"])
    assert model.sent == [f"Question: {question}"]


async def test_a_job_whose_name_ends_in_manager_is_one_title():
    jobs = {"title": "product marketing", "level": "manager"}
    read = await plan("product marketing manager gigs number", {"asks": "count", "jobs": jobs})
    assert read.requests[0].title == "product marketing manager"


async def test_a_limit_the_rules_do_read_is_kept_not_refused():
    form = {"asks": "count", "jobs": {"title": "nurse"}, "cannot_hold": ["ignoring my search area"]}
    read = await plan("ignoring my search area, nurse gigs number", form)
    assert read.requests[0].place is Place.EVERYWHERE


async def test_two_counts_in_one_question_are_both_run():
    form = {"asks": "count", "jobs": {"title": "nurse"}, "compared_with": {"title": "driver"}}
    read = await plan("nurse gigs number and driver gigs number", form)
    assert [request.title for request in read.requests] == ["nurse", "driver"]


def test_a_short_follow_up_after_a_count_is_read():
    assert needs_reading("only the remote ones", None, ["how many nurse jobs"])
    assert not needs_reading("only the remote ones", None, ["show me nurse jobs"])
    assert not needs_reading("show me nurse jobs", None, ["how many driver jobs"])


@pytest.mark.parametrize(
    ("question", "form", "same_as"),
    [
        (
            "last week, jobs added, number",
            {"asks": "count", "added": "last week"},
            "how many jobs were added last week",
        ),
        (
            "sec engineer gigs number",
            {"asks": "count", "jobs": {"title": "security engineer", "more_titles": ["security"]}},
            "how many security engineer jobs",
        ),
        (
            "verbatim title product manager, number",
            {
                "asks": "count",
                "jobs": {"title": "product manager", "exact_title": True},
                "cannot_hold": ["verbatim"],
            },
            "how many jobs with the exact title product manager",
        ),
        (
            "nurse gigs open now, number",
            {"asks": "count", "jobs": {"title": "nurse"}, "cannot_hold": ["open"]},
            "how many nurse jobs",
        ),
    ],
)
async def test_a_form_filled_a_little_wrong_is_still_read(acorn, question, form, same_as):
    read = await read_with_model(Answers(form), question, [], acorn)
    assert read.requests == parse_stat_question(same_as).requests


async def test_a_share_with_no_part_named_is_not_a_hundred_percent():
    read = await plan(
        "what share is that of all jobs",
        {"asks": "percentage", "compared_with": {}},
        ["nurse jobs"],
    )
    assert read is None


@pytest.mark.parametrize(
    ("question", "same_as"),
    [
        ("closed driver gigs number", "how many closed driver jobs"),
        ("driver gigs this week, number", "how many driver jobs this week"),
        ("driver gigs number, anywhere at all", "how many driver jobs anywhere"),
    ],
)
async def test_what_the_rules_read_for_certain_fills_what_the_form_lost(acorn, question, same_as):
    form = Answers({"asks": "count", "jobs": {"title": "driver"}})
    read = await read_with_model(form, question, [], acorn)
    assert read.requests == parse_stat_question(same_as).requests


async def test_a_limit_written_in_the_wrong_place_is_not_lost():
    form = {"asks": "count", "jobs": {"title": "nurse", "cannot_hold": ["with a pension"]}}
    read = await plan("nurse gigs with a pension, how many", form)
    assert read.kind is QuestionKind.UNREAD
    assert read.unread == ("with a pension",)
    unknown = {"asks": "count", "jobs": {"title": "nurse", "pension": True}}
    assert not (await plan("nurse gigs with a pension, how many", unknown)).requests


async def test_which_of_two_jobs_has_more_counts_both():
    form = {
        "asks": "ranking",
        "by": "title",
        "jobs": {"title": "nurse", "more_titles": ["driver"]},
    }
    question = "I could be a nurse or a driver. Which has more, with numbers?"
    read = await plan(question, form)
    assert [named.request.title for named in read.either] == ["nurse", "driver"]
    sides = {**form, "jobs": {"title": "nurse"}, "compared_with": {"title": "driver"}}
    assert [r.title for r in (await plan(question, sides)).requests] == ["nurse", "driver"]


@pytest.mark.parametrize(
    ("said", "title", "is_kept"),
    [
        ("DBA", "database administrator", True),
        ("TPM", "technical program manager", True),
        ("DBA", "database engineer", False),
        ("PM", "nurse", False),
    ],
)
async def test_a_short_form_may_be_written_in_full(said, title, is_kept):
    read = await plan(f"{said} openings, how many", {"asks": "count", "jobs": {"title": title}})
    assert bool(read.requests) is is_kept


@pytest.mark.parametrize(
    ("question", "is_exact"),
    [
        ("With 'Nurse' as the full job title, how many?", True),
        ("Titles that say nurse, no extra words. How many?", True),
        ("nurse gigs, tally please", False),
    ],
)
async def test_an_exact_title_needs_the_owners_word_for_it(question, is_exact):
    form = {"asks": "count", "jobs": {"title": "nurse", "exact_title": True}}
    assert bool((await plan(question, form)).requests[0].exact_title) is is_exact


@pytest.mark.parametrize(
    "question",
    [
        "Not drivers, I mean nurses: how many of those are open?",
        "I like nurse jobs. How many of them do we have?",
        "new in the database over the past week: how many?",
        "How big is the Oakland part of the list?",
    ],
)
async def test_those_can_mean_the_jobs_named_in_the_same_question(question):
    model = Answers({"asks": "count", "jobs": {}})
    await read_with_model(model, question, ["how many remote welder jobs"])
    assert model.sent == [f"Question: {question}"]


@pytest.mark.parametrize(
    "question",
    [
        "how many of those are nurses?",
        "what about nurses, how many of those?",
        "how many employers is that across?",
        "only the remote ones",
    ],
)
async def test_those_can_still_mean_the_question_before(question):
    model = Answers({"asks": "not_a_count"})
    await read_with_model(model, question, ["how many remote welder jobs"])
    assert model.sent[0].startswith("Earlier questions:")


async def test_a_name_nothing_here_has_is_asked_about_once_and_then_believed(acorn):
    short = {"asks": "count", "jobs": {"title": "ad"}}
    full = {"asks": "count", "jobs": {"title": "acorn driver"}}
    model = Answers([short, full])
    read = await read_with_model(model, "how many AD openings", [], acorn)
    assert "Nothing here is called" in model.sent[1]
    assert read.requests[0].title == "acorn driver"
    same = {"asks": "count", "jobs": {"title": "zookeeper"}}
    read = await read_with_model(Answers(same), "zookeeper openings, how many", [], acorn)
    assert read.requests[0].title == "zookeeper"


@pytest.mark.parametrize(
    ("question", "status", "said"),
    [
        (
            "My applications so far: how many actually went out?",
            "submitted",
            "1 application submitted",
        ),
        (
            "How many did you prepare that I still have to approve?",
            "waiting",
            "1 application waiting on you",
        ),
        (
            "Anything of mine still queued to be sent? How many applications?",
            "in progress",
            "0 appl",
        ),
    ],
)
async def test_the_owners_applications_are_counted_by_the_status_the_model_picks(
    client, worker_session, monkeypatch, question, status, said
):
    from apps.api.routers import chat

    await own_applications(worker_session)
    model = Answers({"asks": "applications", "status": status})
    monkeypatch.setattr(chat, "provider_for", lambda selected: (model, model.model))
    reply = (await client.post("/chat", json={"message": question, "provider": "kaggle"})).json()
    assert reply["reply"].startswith(said)
    assert model.sent == [f"Question: {question}"]


@pytest.mark.parametrize(
    "form",
    [
        {"asks": "applications", "status": "submitted", "jobs": {"employer": "Cloudflare"}},
        {"asks": "applications", "status": "submitted", "cannot_hold": ["to Cloudflare"]},
        {"asks": "applications", "status": "withdrawn"},
        {"asks": "applications"},
    ],
)
async def test_an_application_limit_the_count_cannot_apply_gives_no_number(form):
    assert await plan("how many of my applications went out to Cloudflare", form) is None


async def test_an_employer_the_form_left_out_gives_no_number_of_applications(worker_session):
    await own_applications(worker_session)
    question = "how many of my applications went out to Cloudflare"
    model = Answers({"asks": "applications", "status": "submitted"})
    assert await read_with_model(model, question, [], worker_session) is None


async def test_the_period_of_an_application_count_is_the_owners():
    form = {"asks": "applications", "status": "submitted"}
    read = await plan("how many of my applications actually went out last week", form)
    assert (read.counted, read.window) == ("submitted", "last week")


async def test_one_period_is_one_date():
    question = "What number of ads went live on the employer's own site last week?"
    read = await plan(question, {"asks": "count", "jobs": {"posted": "last week"}})
    assert (read.requests[0].published, read.requests[0].first_seen) == ("last week", None)


async def test_how_many_of_a_whole_is_a_number_and_not_a_share():
    form = {
        "asks": "count",
        "jobs": {"employer": "Acorn", "work_mode": "remote"},
        "compared_with": {"employer": "Acorn"},
    }
    read = await plan("Of everything at Acorn, how many are work-from-home?", form)
    assert read.kind is QuestionKind.COUNTS
    assert (read.requests[0].company, read.requests[0].work_mode) == ("acorn", WorkMode.REMOTE)
    share = await plan("What share of everything at Acorn is work-from-home?", form)
    assert len(share.requests) == 2


async def test_a_status_can_only_be_an_applications():
    form = {"asks": "count", "status": "submitted"}
    read = await plan("My applications so far: how many actually went out?", form)
    assert read.counted == "submitted"


async def test_the_owners_applications_are_never_counted_as_postings():
    question = "My applications so far: how many actually went out?"
    model = Answers([{"asks": "count"}, {"asks": "applications", "status": "submitted"}])
    assert (await read_with_model(model, question, [])).counted == "submitted"
    assert "own applications" in model.sent[1]
    assert await plan(question, {"asks": "count"}) is None


async def test_in_the_database_is_not_a_job_with_databases(client, worker_session, monkeypatch):
    from apps.api.routers import chat

    await own_applications(worker_session)
    worker_session.add(Posting(title="Database Administrator", url="https://example.com/dba"))
    await worker_session.commit()
    question = "How many dental hygienist jobs are in the database?"
    for answer in ({"asks": "count", "jobs": {"title": "dental hygienist"}}, "no form at all"):
        model = Answers(answer)
        monkeypatch.setattr(chat, "provider_for", lambda selected, model=model: (model, "stub"))
        body = {"message": question, "provider": "kaggle"}
        assert (await client.post("/chat", json=body)).json()["reply"].startswith("0 open")


async def test_how_many_with_no_percent_word_is_never_a_share():
    form = {
        "asks": "percentage",
        "jobs": {"employer": "Acorn", "work_mode": "remote"},
        "compared_with": {"employer": "Acorn"},
    }
    read = await plan("Of everything at Acorn, how many are work-from-home?", form)
    assert (read.kind, len(read.requests)) == (QuestionKind.COUNTS, 1)
    share = await plan("Of everything at Acorn, what percent is work-from-home?", form)
    assert len(share.requests) == 2


@pytest.mark.parametrize(
    ("question", "leans"),
    [
        ("Search the ad text for Tableau and tell me how many hits", False),
        ("What number of ads went live last week?", False),
        ("and how many ads mention Tableau", True),
        ("how many of those ads are remote", True),
        ("only the remote ones?", True),
    ],
)
def test_a_question_that_names_the_ads_is_its_own(question, leans):
    assert leans_back(question) is leans


def test_an_unclear_question_that_points_at_nothing_is_read_by_the_model():
    question = "how many firms are on the hunt"
    assert needs_reading(question, parse_stat_question(question), [])
    for question in ("How many of them?", "How many jobs like that one?"):
        assert not needs_reading(question, parse_stat_question(question), [])

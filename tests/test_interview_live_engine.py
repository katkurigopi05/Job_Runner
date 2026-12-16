"""The live interview's engine, without a database: the state machine, the clock,
the choice of next turn, follow-up rules, adaptive difficulty, notes and the report.

The routes, the database and the remote gate are in `test_interview_live_api.py`.
"""

from __future__ import annotations

import re
import uuid
from datetime import UTC, datetime, timedelta

import pytest

from packages.interview.live import engine, notes
from packages.interview.live.contracts import (
    CandidateTurn,
    DeliveryMetrics,
    EvaluationNote,
    InterviewerTurn,
    SessionAction,
    SessionState,
)
from packages.interview.live.questions import (
    BANK,
    CLOSING_KEY,
    LEVELS,
    PERSONAL_SOURCES,
    Question,
    plan_questions,
    project_questions,
    resume_questions,
)

T0 = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)

STORY = (
    "When I was at my last job, our team had a release that kept failing. "
    "My goal was to find out why before the next launch. I traced the build logs, "
    "I wrote a small script that compared runs, and I fixed a flaky test that raced "
    "on a shared folder. As a result, failed releases dropped by 80% over two months "
    "and the team shipped every week again."
)


def _clock(state: SessionState = "created", **kwargs: object) -> engine.Clock:
    values: dict[str, object] = {
        "elapsed_s": 0.0,
        "active_since": None,
        "started_at": None,
        "finished_at": None,
    }
    values.update(kwargs)
    return engine.Clock(state=state, **values)  # type: ignore[arg-type]


# --------------------------------------------------------------------------
# The state machine
# --------------------------------------------------------------------------

#: (state, action) -> the state it leads to, or None for invalid_state.
EDGE_TABLE: dict[tuple[SessionState, SessionAction], SessionState | None] = {
    ("created", "start"): "active",
    ("created", "pause"): None,
    ("created", "resume"): None,
    ("created", "finish"): None,
    ("active", "start"): "active",
    ("active", "pause"): "paused",
    ("active", "resume"): "active",
    ("active", "finish"): "completed",
    ("paused", "start"): None,
    ("paused", "pause"): "paused",
    ("paused", "resume"): "active",
    ("paused", "finish"): "completed",
    ("completed", "start"): None,
    ("completed", "pause"): None,
    ("completed", "resume"): None,
    ("completed", "finish"): "completed",
}


@pytest.mark.parametrize(("state", "action"), list(EDGE_TABLE))
def test_every_state_edge_good_and_bad(state: SessionState, action: SessionAction) -> None:
    clock = _clock(state, active_since=T0 if state == "active" else None)
    expected = EDGE_TABLE[(state, action)]

    if expected is None:
        with pytest.raises(engine.InvalidEdge):
            engine.act(clock, action, T0 + timedelta(seconds=5))
        return

    after = engine.act(clock, action, T0 + timedelta(seconds=5))
    assert after.state == expected
    if expected == state:
        assert after is clock, "an action on the same state returns the session unchanged"


def test_start_stamps_started_at_once() -> None:
    started = engine.act(_clock(), "start", T0)
    paused = engine.act(started, "pause", T0 + timedelta(seconds=10))
    resumed = engine.act(paused, "resume", T0 + timedelta(seconds=20))

    assert started.started_at == T0
    assert resumed.started_at == T0
    assert resumed.active_since == T0 + timedelta(seconds=20)


# --------------------------------------------------------------------------
# The clock: only active time counts
# --------------------------------------------------------------------------


def test_pause_and_resume_count_only_active_time() -> None:
    clock = engine.act(_clock(), "start", T0)
    assert engine.elapsed(clock, T0 + timedelta(seconds=60)) == 60

    clock = engine.act(clock, "pause", T0 + timedelta(seconds=60))
    assert clock.active_since is None
    assert engine.elapsed(clock, T0 + timedelta(hours=3)) == 60, "paused time is not counted"

    clock = engine.act(clock, "resume", T0 + timedelta(minutes=10))
    later = T0 + timedelta(minutes=10, seconds=30)
    assert engine.elapsed(clock, later) == 90
    assert engine.remaining(clock, 30, later) == 30 * 60 - 90


def test_finish_banks_the_running_time() -> None:
    clock = engine.act(_clock(), "start", T0)

    done = engine.act(clock, "finish", T0 + timedelta(seconds=42))

    assert done.elapsed_s == 42
    assert done.active_since is None
    assert done.finished_at == T0 + timedelta(seconds=42)


def test_expire_finishes_an_active_session_at_zero_and_caps_elapsed() -> None:
    clock = engine.act(_clock(), "start", T0)

    before = engine.expire(clock, 5, T0 + timedelta(seconds=299))
    after = engine.expire(clock, 5, T0 + timedelta(seconds=400))

    assert before is clock
    assert after.state == "completed"
    assert after.elapsed_s == 300
    assert engine.remaining(after, 5, T0 + timedelta(hours=1)) == 0


def test_a_paused_session_never_expires() -> None:
    clock = engine.act(engine.act(_clock(), "start", T0), "pause", T0 + timedelta(seconds=10))

    assert engine.expire(clock, 5, T0 + timedelta(days=2)) is clock


@pytest.mark.parametrize(
    ("difficulty", "level"),
    [("adaptive", "medium"), ("easy", "easy"), ("medium", "medium"), ("hard", "hard")],
)
def test_initial_level(difficulty: str, level: str) -> None:
    assert engine.initial_level(difficulty) == level  # type: ignore[arg-type]


# --------------------------------------------------------------------------
# Adaptive difficulty
# --------------------------------------------------------------------------


def test_two_strong_answers_step_up_and_two_weak_step_down() -> None:
    level, streak = engine.step_level("medium", ("neutral", 0), "strong")
    assert (level, streak) == ("medium", ("strong", 1))
    level, streak = engine.step_level(level, streak, "strong")
    assert (level, streak) == ("hard", ("neutral", 0))

    level, streak = engine.step_level("medium", ("neutral", 0), "weak")
    level, streak = engine.step_level(level, streak, "weak")
    assert level == "easy"


def test_difficulty_is_clamped_and_a_mixed_run_does_not_step() -> None:
    assert engine.step_level("hard", ("strong", 1), "strong")[0] == "hard"
    assert engine.step_level("easy", ("weak", 1), "weak")[0] == "easy"

    level, streak = engine.step_level("medium", ("strong", 1), "weak")
    assert (level, streak) == ("medium", ("weak", 1))
    level, streak = engine.step_level("medium", ("strong", 1), "neutral")
    assert (level, streak) == ("medium", ("neutral", 0))


def test_verdict_reads_strong_weak_and_neutral() -> None:
    question = "Tell me about a release that kept failing and how you fixed it."

    assert notes.verdict("story", question, STORY) == "strong"
    assert notes.verdict("story", question, "I fixed it.") == "weak"
    neutral = "We had a release problem and I fixed the failing test in the end. " * 2
    assert notes.verdict("story", question, neutral) == "neutral"


# --------------------------------------------------------------------------
# Follow-ups
# --------------------------------------------------------------------------


def test_a_short_answer_gets_a_followup_of_its_style() -> None:
    story = engine.followup_for("story", "I fixed the bug.")
    design = engine.followup_for("design", "Use a cache.")

    assert story is not None and story.reason == "short"
    assert design is not None and design.reason == "short"
    assert "alternative" in design.text


def test_a_story_without_a_result_gets_the_result_followup() -> None:
    no_result = (
        "When I was at my last job our deploys were slow. My goal was to speed them up, "
        "so I profiled the pipeline and I moved the test stage into parallel jobs on two runners."
    )

    followup = engine.followup_for("story", no_result)

    assert followup is not None and followup.reason == "result"


def test_a_story_without_actions_gets_the_star_followup() -> None:
    no_action = (
        "At my last job the team had a lot of flaky tests and releases were slow and painful, "
        "and the problem was that nobody owned the build, so it stayed that way for months."
    )

    followup = engine.followup_for("story", no_action)

    assert followup is not None and followup.reason == "star"


#: A design answer long enough not to be short, with no outcome in it.
NO_OUTCOME_DESIGN = (
    "I split the reader from the writer so each could scale alone, kept the schema in one "
    "place, put a queue between them and chose Postgres because the team already ran it "
    "and the load was modest for the first year."
)


def test_an_outcome_kind_outside_star_gets_the_result_followup() -> None:
    deep_dive = engine.asks_for_an_outcome("design", "project_deep_dive")
    system_design = engine.asks_for_an_outcome("design", "system_design")

    followup = engine.followup_for("design", NO_OUTCOME_DESIGN, asks_outcome=deep_dive)

    assert deep_dive and not system_design
    assert followup is not None and followup.reason == "result"
    assert engine.followup_for("design", NO_OUTCOME_DESIGN, asks_outcome=system_design) is None


@pytest.mark.parametrize("interview_type", ["behavioral", "project_deep_dive", "leadership"])
def test_every_outcome_kind_asks_for_one_but_not_of_an_opener(interview_type: str) -> None:
    assert engine.asks_for_an_outcome("concept", interview_type)  # type: ignore[arg-type]
    assert not engine.asks_for_an_outcome("intro", interview_type)  # type: ignore[arg-type]
    assert engine.asks_for_an_outcome("story", "technical")


def test_a_full_story_and_a_long_concept_answer_get_no_followup() -> None:
    concept = "I test behaviour at the boundaries first, " * 10

    assert engine.followup_for("story", STORY) is None
    assert engine.followup_for("concept", concept) is None


# --------------------------------------------------------------------------
# Choosing questions
# --------------------------------------------------------------------------

BEHAVIORAL = BANK["behavioral"]


def _choose(**kwargs: object) -> Question | None:
    values: dict[str, object] = {
        "personal": [],
        "bank": BEHAVIORAL,
        "asked": frozenset(),
        "recent": (),
        "level": "medium",
        "index": 0,
        "personal_first": False,
    }
    values.update(kwargs)
    choice = engine.choose_question(**values)  # type: ignore[arg-type]
    return choice.question if choice is not None else None


def _choice(**kwargs: object) -> engine.Choice | None:
    values: dict[str, object] = {
        "personal": [],
        "bank": BEHAVIORAL,
        "asked": frozenset(),
        "recent": (),
        "level": "medium",
        "index": 1,
        "personal_first": False,
    }
    values.update(kwargs)
    return engine.choose_question(**values)  # type: ignore[arg-type]


def test_the_first_question_is_an_opener() -> None:
    first = _choose()

    assert first is not None and first.style == "intro"


def test_questions_are_never_repeated_within_a_session() -> None:
    asked: set[str] = set()
    for index in range(len(BEHAVIORAL)):
        question = _choose(asked=frozenset(asked), index=index)
        assert question is not None
        assert question.key not in asked
        asked.add(question.key)

    assert _choose(asked=frozenset(asked), index=len(asked)) is None


def test_questions_from_recent_sessions_are_kept_out_until_nothing_else_is_left() -> None:
    recent = tuple(q.key for q in BEHAVIORAL[:-1])

    first = _choice(recent=recent, index=0)
    assert first is not None and first.question.key == BEHAVIORAL[-1].key
    assert first.repeat is False

    second = _choice(recent=recent, asked=frozenset({first.question.key}))
    assert second is not None and second.repeat is True, "falls back to repeats across sessions"
    assert second.question.key == BEHAVIORAL[-2].key, "the least recently asked comes first"


def test_a_spent_bank_reuses_the_least_recently_asked_question_first() -> None:
    newest_first = tuple(q.key for q in BEHAVIORAL)

    first = _choice(recent=newest_first)
    second = _choice(recent=newest_first, asked=frozenset({BEHAVIORAL[-1].key}))
    opener = _choice(recent=newest_first, index=0)

    assert first is not None and first.repeat and first.question.key == BEHAVIORAL[-1].key
    assert second is not None and second.repeat and second.question.key == BEHAVIORAL[-2].key
    assert opener is not None and opener.repeat and opener.question.style == "intro"


def test_a_spent_bank_is_marked_a_repeat_in_the_plan() -> None:
    planned = engine.plan_next(
        interview_type="behavioral",
        interviewer="neutral",
        history=[],
        memory={},
        remaining_s=900.0,
        level="medium",
        personal=[],
        recent=tuple(q.key for q in BEHAVIORAL),
    )

    assert planned is not None and planned.kind == "question" and planned.repeat is True


def test_questions_follow_the_level_and_leave_openers_for_last() -> None:
    hard = _choose(level="hard", index=1)
    easy = _choose(level="easy", index=1)

    assert hard is not None and hard.difficulty == "hard"
    assert easy is not None and easy.difficulty == "easy" and easy.style != "intro"


def test_personal_questions_alternate_with_the_bank() -> None:
    personal = resume_questions(["experience", "projects"])

    first = _choose(personal=personal, index=0)
    second = _choose(personal=personal, index=1)
    third = _choose(personal=personal, index=2)

    assert first is not None and first.source == "bank"
    assert second is not None and second.source == "resume"
    assert third is not None and third.source == "bank"


def test_project_deep_dive_asks_personal_questions_first() -> None:
    personal = project_questions([("p1", "jobrunner")])

    first = _choose(personal=personal, bank=BANK["project_deep_dive"], personal_first=True)

    assert first is not None and first.source == "project"


# --------------------------------------------------------------------------
# Planning the next turn
# --------------------------------------------------------------------------


def _asked(seq: int, key: str, answer: str | None, kind: str = "question") -> engine.AskedTurn:
    return engine.AskedTurn(
        seq=seq,
        kind=kind,
        question_key=key,
        topic="t",
        difficulty="medium",
        answer=answer,  # type: ignore[arg-type]
    )


def _plan(history: list[engine.AskedTurn], memory: dict, remaining_s: float = 900.0):
    return engine.plan_next(
        interview_type="behavioral",
        interviewer="neutral",
        history=history,
        memory=memory,
        remaining_s=remaining_s,
        level="medium",
        personal=[],
        recent=(),
    )


def _memory_for(question: Question, seq: int = 0) -> dict:
    return engine.remember_question({}, seq, question, question.style)


def test_a_followup_rule_fires_once_per_question() -> None:
    question = next(q for q in BEHAVIORAL if q.style == "story")
    memory = _memory_for(question)

    followup = _plan([_asked(0, question.key, "I did it.")], memory)
    assert followup is not None and followup.kind == "followup"
    assert followup.question_key == f"{question.key}:followup"
    assert followup.parent_question == question.text

    memory = engine.remember_turn(memory, 2, followup.style, followup.plain)
    after = _plan(
        [_asked(0, question.key, "I did it."), _asked(2, followup.question_key, "No.", "followup")],
        memory,
    )
    assert after is not None and after.kind == "question", "never a follow-up to a follow-up"
    assert after.question_key != question.key


def test_under_ninety_seconds_the_next_turn_is_the_closing() -> None:
    planned = _plan([], {}, remaining_s=89.0)

    assert planned is not None and planned.kind == "closing"
    assert planned.question_key == CLOSING_KEY


def test_nothing_follows_the_closing() -> None:
    assert _plan([_asked(4, CLOSING_KEY, "Thanks", "closing")], {}) is None


def test_an_exhausted_bank_closes_the_interview() -> None:
    memory = {"asked": [q.key for q in BEHAVIORAL]}

    planned = _plan([_asked(0, BEHAVIORAL[0].key, STORY)], memory)

    assert planned is not None and planned.kind == "closing"


def test_the_interviewer_changes_wording_never_the_question() -> None:
    planned = _plan([], {})
    assert planned is not None

    worded = {name: engine.spoken(planned, name) for name in ("friendly", "neutral", "challenging")}

    assert len(set(worded.values())) == 3
    assert all(text.endswith(planned.plain) for text in worded.values())


# --------------------------------------------------------------------------
# The question sources
# --------------------------------------------------------------------------


@pytest.mark.parametrize("interview_type", list(BANK))
def test_the_bank_has_six_questions_per_type_across_levels(interview_type: str) -> None:
    questions = BANK[interview_type]  # type: ignore[index]

    assert len(questions) >= 6
    assert {q.difficulty for q in questions} == set(LEVELS)
    assert all(q.topic and q.text[-1] in "?." for q in questions)


def test_question_keys_are_unique_and_stable() -> None:
    keys = [q.key for questions in BANK.values() for q in questions]

    assert len(keys) == len(set(keys))
    assert "beh-intro-01" in keys


def test_salary_practice_never_carries_a_figure_or_personal_material() -> None:
    texts = [q.text for q in BANK["salary_negotiation"]]

    assert PERSONAL_SOURCES["salary_negotiation"] == ()
    assert not any(re.search(r"\d|\$|€|£|salary of", text) for text in texts)


def test_resume_questions_name_only_section_headings() -> None:
    questions = resume_questions(["experience", "skills", "made-up-section"])

    assert [q.key for q in questions] == ["resume:experience", "resume:skills"]
    assert "Experience section" in questions[0].text
    assert all(q.source == "resume" for q in questions)


def test_project_questions_name_only_the_project() -> None:
    questions = project_questions([("11", "  pattern-search-rs "), ("12", "")])

    assert [q.key for q in questions] == ["project:11:walk", "project:11:rebuild"]
    assert all("pattern-search-rs" in q.text for q in questions)


def test_plan_questions_read_saved_and_model_questions_without_a_stand_in() -> None:
    progress = {
        "plan": {
            "questions": ["Tell me about a  Python service you built.", "x" * 400],
            "model_questions": ["Tell me about a Python service you built.", "Why Postgres?"],
        }
    }

    questions = plan_questions(progress)

    assert [q.text for q in questions] == [
        "Tell me about a Python service you built.",
        "Why Postgres?",
    ]
    assert questions[0].style == "story" and questions[1].style == "concept"
    assert plan_questions({"plan": {}}) == []
    assert plan_questions(None) == []


# --------------------------------------------------------------------------
# Notes
# --------------------------------------------------------------------------


def test_star_parts_and_relevance_are_read_from_the_text() -> None:
    parts = notes.star_parts(STORY)
    overlap = notes.relevance("Tell me about a failing release you fixed.", STORY)

    assert parts == {"situation": True, "task": True, "action": True, "result": True}
    assert overlap is not None and overlap[0] == 1.0
    assert notes.relevance("Tell me about it.", STORY) is None


def test_rule_notes_are_labelled_rules() -> None:
    story_notes = notes.rule_notes("story", "Tell me about a failing release.", STORY)
    concept_notes = notes.rule_notes("concept", "Why use a queue?", "Because.")

    assert [n.category for n in story_notes] == ["star", "relevance", "conciseness"]
    assert all(n.source == "rules" for n in (*story_notes, *concept_notes))
    assert {n.category: n.status for n in concept_notes}["conciseness"] == "flag"


def _metrics(**kwargs: object) -> DeliveryMetrics:
    values: dict[str, object] = {
        "duration_s": 90.0,
        "words": 210,
        "words_per_minute": 140.0,
        "filler_count": 6,
        "fillers": {"um": 1, "like": 5},
        "long_pauses": 0,
        "longest_pause_s": 1.2,
        "volume": "ok",
    }
    values.update(kwargs)
    return DeliveryMetrics.model_validate(values)


def test_measured_notes_use_the_coach_thresholds() -> None:
    good = {n.category: n.status for n in notes.measured_notes(_metrics(), "story")}
    fast = {
        n.category: n.status
        for n in notes.measured_notes(
            _metrics(words_per_minute=200.0, volume="too_quiet", long_pauses=3), "story"
        )
    }

    assert good == {
        "pace": "pass",
        "ums": "pass",
        "fillers": "pass",
        "pauses": "pass",
        "volume": "pass",
        "length": "pass",
        "repetition": "pass",
    }
    assert fast["pace"] == "flag"  # coach_metrics.pace_status: over 180
    assert fast["volume"] == "warn"  # coach_metrics.volume_status: too_quiet
    assert fast["pauses"] == "flag"  # coach_metrics.pause_status: three over 3 s


def test_a_typed_answer_is_not_measured() -> None:
    typed = notes.measured_notes(DeliveryMetrics(duration_s=0, words=40), "story")

    assert [(n.source, n.category, n.status) for n in typed] == [
        ("measured", "delivery", "not_measured")
    ]


# --------------------------------------------------------------------------
# The report
# --------------------------------------------------------------------------


def _question(seq: int, source: str = "bank") -> InterviewerTurn:
    return InterviewerTurn.model_validate(
        {
            "seq": seq,
            "kind": "question",
            "question_key": f"k{seq}",
            "text": f"Question {seq}?",
            "topic": "t",
            "difficulty": "medium",
            "source": source,
            "created_at": T0,
        }
    )


def _answer(seq: int, question_seq: int, metrics: DeliveryMetrics, *note: EvaluationNote):
    return CandidateTurn(
        seq=seq,
        answer_id=uuid.uuid4(),
        question_seq=question_seq,
        text="answer",
        metrics=metrics,
        notes=note,
        created_at=T0,
    )


def test_the_report_has_every_question_totals_and_next_steps() -> None:
    star_flag = EvaluationNote(source="rules", category="star", status="flag", detail="d")
    answers = {
        0: _answer(1, 0, _metrics(duration_s=60, words=150, filler_count=2), star_flag),
        2: _answer(3, 2, DeliveryMetrics(duration_s=0, words=30), star_flag),
    }

    report = notes.build_report(
        uuid.uuid4(), [(_question(0), ()), (_question(2), ()), (_question(4), ())], answers
    )

    assert [q.question_seq for q in report.questions] == [0, 2, 4]
    assert report.questions[2].answer is None
    assert report.totals is not None
    assert report.totals.words == 180
    assert report.totals.words_per_minute == 150.0, "pace only over spoken answers"
    assert report.next_steps[0].category == "star"
    assert report.next_steps[0].status == "flag"
    assert report.used_remote_ai is False


def test_a_report_without_answers_says_so_and_a_model_turn_is_declared() -> None:
    empty = notes.build_report(uuid.uuid4(), [(_question(0), ())], {})
    remote = notes.build_report(uuid.uuid4(), [(_question(0, source="model"), ())], {})

    assert empty.totals is None
    assert empty.next_steps[0].status == "not_measured"
    assert remote.used_remote_ai is True


# --------------------------------------------------------------------------
# What a remote follow-up may send and say (§2.2)
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "answer",
    [
        "I would need visa sponsorship.",
        "My compensation expectations are flexible.",
        "I'd want $140,000 or so.",
        "Around 150k, give or take.",
        "At my last job I wrote the parser.",
    ],
)
def test_a_protected_answer_stays_local(answer: str) -> None:
    assert engine.stays_local("behavioral", "Tell me about a hard bug.", answer)


def test_a_protected_question_or_salary_practice_stays_local() -> None:
    assert engine.stays_local("hr", "Are you authorized to work in this country?", "Yes.")
    assert engine.stays_local("salary_negotiation", "How would you open?", "Politely.")
    assert not engine.stays_local("behavioral", "Tell me about a hard bug.", "I fixed a race.")


def test_only_bank_and_resume_heading_questions_are_shared() -> None:
    assert engine.shareable_question("beh-conflict-01")
    assert engine.shareable_question("resume:experience")
    assert not engine.shareable_question("project:7:walk")
    assert not engine.shareable_question("plan:0123456789abcdef")


@pytest.mark.parametrize(
    "reply",
    [
        "Which puzzle did you solve most recently?",
        "What would you change about that design, and why?",
    ],
)
def test_one_plain_question_is_allowed(reply: str) -> None:
    assert engine.allowed_followup(reply)


@pytest.mark.parametrize(
    "reply",
    [
        "Tell me more about that.",
        "Nice. What did you learn?",
        "What did you build? Who used it?",
        "You have five years of Python, so which library is your favourite?",
        "Since you're a citizen, which team appeals to you?",
        "Do you need sponsorship to start?",
        "What salary are you hoping for?",
        "Which " + "part " * 60 + "mattered?",
        "",
    ],
)
def test_anything_but_one_plain_question_is_refused(reply: str) -> None:
    assert not engine.allowed_followup(reply)

"""Where a live interview's questions come from, and the interviewer's wording.

Four sources, all local, none a model:

- `BANK`: questions written for this feature, at least six per interview type
  across easy, medium and hard. Each has a stable key, so a question asked in
  one session can be kept out of the next few.
- the saved prep plan's practice questions (`plan_questions`);
- the résumé's section headings (`resume_questions`): the question names the
  heading and nothing under it;
- GitHub project names from the projects table (`project_questions`): the
  question names the project and nothing about it.

Salary negotiation is practice of the conversation only. Its questions never
carry a figure, and no source but the bank feeds it (CLAUDE.md §2.2).

The interviewer's personality changes wording (openers, transitions, the
follow-up preface, the closing) and never what is asked or how it is scored.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Literal, cast, get_args

from packages.interview.live.contracts import Interviewer, InterviewType

Level = Literal["easy", "medium", "hard"]
#: intro: an opener. story: a past experience, read for STAR and a stated
#: result. concept / design: technical reasoning. conversation: an exchange
#: with no story to tell (motivation, negotiation).
Style = Literal["intro", "story", "concept", "design", "conversation"]
Source = Literal["bank", "plan", "resume", "project", "posting", "company"]

LEVELS: tuple[Level, ...] = get_args(Level)


@dataclass(frozen=True)
class Question:
    key: str
    text: str
    topic: str
    difficulty: Level
    style: Style
    source: Source = "bank"


def _parse_table(table: str, source: Source = "bank") -> tuple[Question, ...]:
    """Questions from a table: a header line `key level style topic…`, then its text indented.

    A table keeps the bank readable at one or two lines a question; the
    formatter would spread a constructor call over seven.
    """
    entries: list[tuple[list[str], list[str]]] = []
    for line in table.splitlines():
        if not line.strip():
            continue
        if line.startswith(" "):
            entries[-1][1].append(line.strip())
        else:
            entries.append((line.split(), []))
    questions: list[Question] = []
    for header, text in entries:
        key, level, style, *topic = header
        if level not in LEVELS or style not in get_args(Style) or not topic or not text:
            raise ValueError(f"malformed question entry: {key}")
        questions.append(
            Question(
                key=key,
                text=" ".join(text),
                topic=" ".join(topic),
                difficulty=level,
                style=cast(Style, style),
                source=source,
            )
        )
    return tuple(questions)


_RECRUITER_SCREEN = """
rs-intro-01 easy intro background
    Give me a two-minute summary of your background and what brings you to this conversation.
rs-motivation-01 easy conversation motivation
    What drew you to apply for this role in particular?
rs-next-team-01 easy conversation motivation
    What are you looking for in your next team that you don't have today?
rs-fit-01 medium story fit
    Which part of your recent work is closest to what this role asks for? Give me one example.
rs-learning-01 medium story learning
    Tell me about a time you had to learn a new tool quickly to deliver something.
rs-workstyle-01 medium conversation work style
    How do you like to work day to day, and what helps you do your best work?
rs-growth-01 hard conversation self-awareness
    If I called your last manager, what would they say you should work on,
    and what are you doing about it?
rs-move-01 hard conversation motivation
    In one or two sentences, why are you looking to move on from where you are now?
"""

_HR = """
hr-intro-01 easy intro background
    Tell me a little about yourself and how you like to work with others.
hr-culture-01 easy conversation culture
    What does a healthy team culture look like to you?
hr-growth-01 easy conversation growth
    Where do you want to grow over the next two years?
hr-feedback-01 medium story feedback
    Tell me about a time you received critical feedback. What did you do with it?
hr-conflict-01 medium story conflict
    Describe a disagreement with a coworker and how the two of you resolved it.
hr-inclusion-01 medium story inclusion
    Give me an example of how you helped a teammate with a different working style feel included.
hr-ethics-01 hard story integrity
    Tell me about a time you were asked to do something you thought was wrong.
    How did you handle it?
hr-workload-01 hard story resilience
    Walk me through a stretch when your workload was too heavy. What did you change?
"""

_BEHAVIORAL = """
beh-intro-01 easy intro background
    Walk me through your path so far, focusing on the decisions you would make again.
beh-proud-01 easy story achievement
    Tell me about a piece of work you're proud of and the part you played in it.
beh-mistake-01 medium story mistakes
    Tell me about a mistake you made at work. How did you find it,
    and what did you change afterwards?
beh-deadline-01 medium story prioritization
    Describe a time you had to deliver under a tight deadline. What did you cut, and why?
beh-ambiguity-01 medium story ambiguity
    Tell me about a project where the requirements were unclear.
    How did you decide what to build?
beh-influence-01 hard story influence
    Describe a time you changed someone's mind without having authority over them.
beh-failure-01 hard story failure
    Tell me about something that failed despite your best effort.
    What would you do differently?
beh-conflicting-01 hard story stakeholders
    Tell me about a time two people wanted conflicting things from you. How did you choose?
"""

_TECHNICAL = """
tech-intro-01 easy intro toolkit
    Before we dig in, give me a quick tour of the languages and tools you reach for most, and why.
tech-review-01 easy concept code review
    What do you look for first when you review someone else's pull request?
tech-debug-01 easy story debugging
    Walk me through how you tracked down the hardest bug you've fixed recently.
tech-testing-01 medium concept testing
    How do you decide what to test in a new piece of code, and what do you leave untested?
tech-perf-01 medium story performance
    Tell me about a time you made something faster. How did you find the bottleneck,
    and how did you measure the gain?
tech-race-01 medium concept concurrency
    Explain a race condition you have seen or could imagine in a web service,
    and how you would prevent it.
tech-api-01 hard design api design
    How would you design an API for a resource that many clients update at the same time?
tech-storage-01 hard concept data storage
    When would you choose a relational database over a document store,
    and when the other way round?
"""

_HIRING_MANAGER = """
hm-intro-01 easy intro recent work
    Tell me what you've been working on most recently and what you've owned end to end.
hm-direction-01 easy conversation work style
    How do you like to receive direction and feedback from a manager?
hm-impact-01 medium story impact
    What is the most valuable thing you delivered in the last year,
    and how did you measure its value?
hm-ownership-01 medium story ownership
    Tell me about a time you took ownership of a problem nobody had assigned to you.
hm-quality-01 medium story trade-offs
    Describe a time you had to trade quality against speed. How did you make the call?
hm-ninety-01 hard conversation onboarding
    If you joined this team, what would you want to have achieved in your first ninety days?
hm-disagree-01 hard story managing up
    Tell me about a time you disagreed with your manager's direction. What did you do?
"""

_SYSTEM_DESIGN = """
sd-intro-01 easy intro experience
    Tell me about the largest system you've worked on: what it did and where you fit in it.
sd-links-01 easy design url shortener
    Design a service that turns long links into short ones.
    Start with the requirements you'd confirm.
sd-feed-01 medium design feeds
    How would you design a notification feed that shows each user their latest events?
sd-limiter-01 medium design rate limiting
    Design a rate limiter for a public API. Where does it run, and what does it store?
sd-queue-01 medium design job queues
    Design a background job queue that never runs the same job twice at once.
    What could go wrong?
sd-search-01 hard design search
    Design search over millions of documents that answers in under 200 milliseconds.
    What would you index, and how would you keep it fresh?
sd-surge-01 hard design scaling
    A service you own suddenly gets ten times its usual traffic.
    Walk me through what breaks first and how you'd respond.
sd-consistency-01 hard concept consistency
    How would you choose between strong and eventual consistency for a feature? Use an example.
"""

_PROJECT_DEEP_DIVE = """
pd-intro-01 easy intro overview
    Pick the project you know best and give me the two-minute version:
    the problem, the users and your role.
pd-team-01 easy story collaboration
    Who else worked on your most recent project, and how did you divide the work?
pd-architecture-01 medium story architecture
    Sketch the architecture of a project you built. Which component was hardest to get right?
pd-decision-01 medium story decisions
    Tell me about a technical decision in one of your projects that you'd defend
    in front of skeptics.
pd-verify-01 medium story verification
    How did you know a project of yours actually worked? What did you test or measure?
pd-rebuild-01 hard story hindsight
    What is one thing in a past project you would rebuild from scratch, and why?
pd-growth-01 hard design scaling
    If one of your projects had a hundred times the users tomorrow, what would break first?
"""

_LEADERSHIP = """
lead-intro-01 easy intro leadership
    Tell me about a time people looked to you for direction, formally or not.
lead-mentor-01 easy story mentoring
    Describe someone you helped grow. What did you do, and what changed for them?
lead-direction-01 medium story vision
    Tell me about a time you set a direction for a group. How did you get people on board?
lead-delivery-01 medium story accountability
    Tell me about a time a teammate wasn't delivering. How did you handle it?
lead-uncertain-01 medium story decision making
    Describe a decision you made with incomplete information. How did you limit the risk?
lead-friction-01 hard story conflict
    Tell me about two people on a team who couldn't work together, and what you did about it.
lead-unpopular-01 hard story conviction
    Tell me about an unpopular decision you made and stood by.
"""

_FINAL_ROUND = """
fr-intro-01 easy intro fit
    You've met a few of us today. In your own words, why are you the right person for this role?
fr-energy-01 easy conversation motivation
    What kind of work energizes you, and what drains you?
fr-impact-01 medium story impact
    Tell me about the work you'd most want us to know about before we decide.
fr-learning-01 medium story learning
    Tell me about the hardest thing you've had to learn, and how you went about it.
fr-decide-01 medium conversation decision
    What would you need to hear from us to know this is the right move for you?
fr-judgment-01 hard story judgment
    Describe a time you made a call your team disagreed with. How did it play out?
fr-concern-01 hard conversation concerns
    If you had one concern about joining us, what would it be,
    and how would you want it addressed?
"""

#: Practice of the conversation only: no figure is ever read, stated or asked for.
_SALARY_NEGOTIATION = """
sal-expect-01 easy conversation expectations
    Before we go further, what are your compensation expectations for this role?
sal-thanks-01 easy conversation closing the deal
    Once we agree, how would you thank us and confirm the terms?
sal-range-01 easy conversation budget
    Our range for this role is set. How would you respond if it's lower than you hoped?
sal-justify-01 medium conversation justification
    Walk me through how you would ask for more than our first offer,
    and what you'd base it on.
sal-package-01 medium conversation benefits
    Beyond base pay, which parts of an offer matter most to you, and how would you raise them?
sal-other-offer-01 medium conversation competing offers
    How would you mention another offer you're considering without it sounding like a threat?
sal-final-01 hard conversation pushback
    I've told you this is our best offer. What do you say next?
sal-deadline-01 hard conversation deadlines
    We need your answer by tomorrow. How do you respond if you need more time?
"""

BANK: Mapping[InterviewType, tuple[Question, ...]] = {
    "recruiter_screen": _parse_table(_RECRUITER_SCREEN),
    "hr": _parse_table(_HR),
    "behavioral": _parse_table(_BEHAVIORAL),
    "technical": _parse_table(_TECHNICAL),
    "hiring_manager": _parse_table(_HIRING_MANAGER),
    "system_design": _parse_table(_SYSTEM_DESIGN),
    "project_deep_dive": _parse_table(_PROJECT_DEEP_DIVE),
    "leadership": _parse_table(_LEADERSHIP),
    "final_round": _parse_table(_FINAL_ROUND),
    "salary_negotiation": _parse_table(_SALARY_NEGOTIATION),
}

#: Every bank question by key, with its interview type (Wave 2: the bank page, practice).
BANK_BY_KEY: Mapping[str, tuple[InterviewType, Question]] = {
    question.key: (interview_type, question)
    for interview_type, questions in BANK.items()
    for question in questions
}
assert len(BANK_BY_KEY) == sum(map(len, BANK.values())), "bank keys must be unique"

#: Which personal sources each type draws on, in the order they are tried.
#: Salary negotiation draws on none: it never reads the owner's material.
PERSONAL_SOURCES: Mapping[InterviewType, tuple[Source, ...]] = {
    "recruiter_screen": ("posting", "resume", "plan"),
    "hr": ("posting", "resume", "plan"),
    "behavioral": ("posting", "plan", "resume"),
    "technical": ("posting", "plan", "project"),
    "hiring_manager": ("posting", "plan", "resume", "project"),
    "system_design": ("posting", "plan"),
    "project_deep_dive": ("project", "resume", "plan", "posting"),
    "leadership": ("posting", "plan", "resume"),
    "final_round": ("posting", "plan", "resume", "project"),
    "salary_negotiation": (),
}

#: Types whose personal questions come before the bank's.
PERSONAL_FIRST: frozenset[InterviewType] = frozenset({"project_deep_dive"})

#: Keyed by canonical résumé section (`packages/tailor/parse.SECTION_PATTERNS`).
#: Each names the heading and nothing under it.
_RESUME_TABLE = """
summary easy intro résumé summary
    Talk me through the summary at the top of your résumé, in your own words.
experience easy story résumé experience
    Pick one role from the Experience section of your résumé
    and walk me through what you owned there.
projects medium story résumé projects
    Choose one entry from the Projects section of your résumé.
    What problem did it solve, and which part did you build yourself?
skills medium concept résumé skills
    Looking at the Skills section of your résumé, which one would you most like
    to be tested on, and why?
education easy story résumé education
    Your résumé has an Education section.
    How has what you studied shaped the way you work today?
certifications medium story résumé certifications
    Pick one certification on your résumé.
    What did preparing for it teach you that you've used since?
publications hard concept résumé publications
    Choose one publication listed on your résumé and explain its main finding
    to a non-specialist.
awards medium story résumé awards
    Pick one of the awards on your résumé. What did you do to earn it?
"""
_RESUME_TEMPLATES: Mapping[str, Question] = {
    q.key: q for q in _parse_table(_RESUME_TABLE, source="resume")
}

_STORY_OPENERS = ("tell me about", "describe a", "give me an example", "walk me through")

#: Plan questions longer than this are not spoken aloud; the plan view shows them.
MAX_PLAN_QUESTION_CHARS = 300
#: How many of the owner's projects a session may name.
MAX_PROJECTS = 6
#: A project name is spoken; one longer than this is cut.
MAX_PROJECT_NAME_CHARS = 120


def _digest(text: str, *, normalize: bool = True) -> str:
    if normalize:
        text = " ".join(text.lower().split())
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def plan_questions(progress: Mapping[str, Any] | None) -> list[Question]:
    """The saved plan's practice questions, read as `mock._saved_questions` reads them.

    Without its fallback: a plan with no questions contributes none, rather
    than a stand-in labelled as the plan's.
    """
    raw_plan = (progress or {}).get("plan")
    plan: Mapping[str, Any] = raw_plan if isinstance(raw_plan, Mapping) else {}
    texts = [*(plan.get("questions") or []), *(plan.get("model_questions") or [])]
    cleaned = dict.fromkeys(" ".join(t.split()) for t in texts if isinstance(t, str) and t.strip())
    return [
        Question(
            key=f"plan:{_digest(text)}",
            text=text,
            topic="prep plan",
            difficulty="medium",
            style="story" if text.lower().startswith(_STORY_OPENERS) else "concept",
            source="plan",
        )
        for text in cleaned
        if len(text) <= MAX_PLAN_QUESTION_CHARS
    ]


def posting_questions(
    texts: Iterable[str], *, source: Literal["posting", "company"] = "posting"
) -> list[Question]:
    """Locally rendered questions with stable keys across turns."""
    return [
        Question(
            key=f"{source}:{_digest(text, normalize=source == 'posting')}",
            text=text,
            topic="the job posting" if source == "posting" else "company skills",
            difficulty="medium",
            style="story" if text.lower().startswith(_STORY_OPENERS) else "concept",
            source=source,
        )
        for text in dict.fromkeys(" ".join(t.split()) for t in texts if t.strip())
    ]


def resume_questions(section_names: Iterable[str]) -> list[Question]:
    """One question per known section heading the résumé has."""
    present = set(section_names)
    return [
        Question(
            key=f"resume:{name}",
            text=template.text,
            topic=template.topic,
            difficulty=template.difficulty,
            style=template.style,
            source="resume",
        )
        for name, template in _RESUME_TEMPLATES.items()
        if name in present
    ]


def project_questions(projects: Iterable[tuple[str, str]]) -> list[Question]:
    """Two questions per (project id, project name), naming only the project."""
    questions: list[Question] = []
    for project_id, raw_name in list(projects)[:MAX_PROJECTS]:
        name = " ".join(raw_name.split())[:MAX_PROJECT_NAME_CHARS]
        if not name:
            continue
        walk = (
            f"Walk me through {name}. What problem does it solve, "
            "and which decisions did you make yourself?"
        )
        rebuild = f"If you rebuilt {name} today, what would you change, and why?"
        questions.extend(
            (
                Question(
                    f"project:{project_id}:walk", walk, "project", "medium", "story", "project"
                ),
                Question(
                    f"project:{project_id}:rebuild", rebuild, "project", "hard", "story", "project"
                ),
            )
        )
    return questions


# --------------------------------------------------------------------------
# The interviewer's wording
# --------------------------------------------------------------------------

_OPENERS: Mapping[Interviewer, str] = {
    "friendly": "Thanks for making the time today. Let's start with something easy.",
    "neutral": "Let's begin.",
    "challenging": "Let's get straight into it.",
}
_TRANSITIONS: Mapping[Interviewer, tuple[str, ...]] = {
    "friendly": ("Great, thank you.", "That's helpful, thanks.", "Nice. Let's try another one."),
    "neutral": ("Thank you. Next question.", "Okay.", "Let's move on."),
    "challenging": ("Let's move on.", "Next.", "Different topic."),
}
_FOLLOWUP_PREFACES: Mapping[Interviewer, str] = {
    "friendly": "I'd love to hear a bit more.",
    "neutral": "A follow-up.",
    "challenging": "Let me push on that.",
}
CLOSING_KEY = "closing"
_CLOSINGS: Mapping[Interviewer, str] = {
    "friendly": (
        "We're almost out of time, and I've enjoyed this. "
        "Is there anything you'd like to add, or anything you'd like to ask me?"
    ),
    "neutral": (
        "We're nearly out of time. Is there anything you'd like to add or ask before we finish?"
    ),
    "challenging": (
        "We're about out of time. "
        "Give me your closing pitch in under a minute: why should we move you forward?"
    ),
}


def phrase_question(interviewer: Interviewer, question_text: str, index: int) -> str:
    """The question as spoken: an opener for the first, a transition after."""
    if index == 0:
        lead = _OPENERS[interviewer]
    else:
        options = _TRANSITIONS[interviewer]
        lead = options[(index - 1) % len(options)]
    return f"{lead} {question_text}"


def phrase_followup(interviewer: Interviewer, followup_text: str) -> str:
    return f"{_FOLLOWUP_PREFACES[interviewer]} {followup_text}"


def closing_text(interviewer: Interviewer) -> str:
    return _CLOSINGS[interviewer]

"""A counting question as a fixed form, for wording the rules cannot read.

`question_words` reads most counts with no model. What it cannot read, the chat's
model may put into this form. The model never sees a posting or a number, and its
answer is only a reading: every value has to be in the owner's own words, and the
form then becomes the same `StatPlan` the rules make, counted by the same code.
"""

from __future__ import annotations

import re
from dataclasses import replace
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from packages.matching.question_vocab import (
    ALIKE,
    ANY_MODE,
    BACK,
    COMPANIES,
    FILLER,
    JOINING,
    NOT_REMOTE,
    OPEN,
    PERIOD,
    POSTED_VERB,
    RANKS,
    REMOTE,
    SEEN_VERB,
    SPELLINGS,
    STORED,
    TITLE_NOUNS,
)
from packages.matching.question_words import (
    Asks,
    Reading,
    period,
    plain,
    read,
    singular,
)
from packages.matching.roles import exact_role
from packages.matching.skill_vocab import find_skills, normalize_skill
from packages.matching.slips import abbreviates, one_edit_apart
from packages.matching.stat_plan import Named, QuestionKind, StatPlan, against, named_from, share
from packages.matching.stat_question import COMPANIES_SHOWN, grouped, together
from packages.matching.stats_schema import GroupBy, ListingState, WorkMode
from packages.matching.two_counts import two_counts

#: What the rules read the same way in any sentence.
_SURE = ("place", "cities", "state", "first_seen", "published")
_NOT_ONLY_OPEN = (
    r"closed|expired|archived|ever|not open|no longer open|open or not|taken down|filled|dead|gone"
    r"|shut|inactive|old"
)
_EXACT = (
    r"exact|exactly|precisely|literally|titled|called|word for word|verbatim|same title"
    r"|(?:full|whole|complete)(?: job)? title|(?:that )?title only|only that title|title alone"
    r"|(?:no|without) (?:extra|other|more|further) words?|nothing (?:else|more)|full stop"
)
#: What joins skills that are all wanted. Not "or", which wants any one of them.
_BESIDE_SKILLS = frozenset({"and", "with", "plus", "both", "together", "also", "as", "well", "|"})
_FAMILY = r"family|families|group|groups|related|wider|broader|whole field|similar"


class _Form(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore")


class Jobs(_Form):
    """The postings one side of a question is about."""

    # A filter under a name of its own would be dropped without a word.
    model_config = ConfigDict(frozen=True, extra="forbid")

    title: str | None = None
    exact_title: bool = False
    whole_family: bool = False
    more_titles: tuple[str, ...] = ()
    not_title: str | None = None
    level: str | None = None
    not_level: str | None = None
    work_mode: Literal["remote", "not_remote"] | None = None
    place: str | None = None
    not_place: str | None = None
    employer: str | None = None
    not_employer: str | None = None
    state: Literal["open", "closed", "any"] | None = None
    skills: tuple[str, ...] = ()
    description_says: str | None = None
    added: str | None = None
    posted: str | None = None


class CountForm(_Form):
    asks: Literal[
        "count", "percentage", "ratio", "ranking", "breakdown", "applications", "not_a_count"
    ]
    #: Which of the owner's own applications, by `Counted` (apps/api/chat_applications.py).
    status: str | None = None
    unit: Literal["jobs", "employers"] = "jobs"
    jobs: Jobs = Field(default_factory=Jobs)
    compared_with: Jobs | None = None
    by: Literal["employer", "title", "role", "work_mode"] | None = None
    cannot_hold: tuple[str, ...] = ()
    #: Words that set no limit, named only when asked why they were left out.
    chatter: tuple[str, ...] = ()

    @model_validator(mode="before")
    @classmethod
    def _filters_belong_to_jobs(cls, answer: Any) -> Any:
        """Each field at its own level: {"asks": "count", "added": "last week"} has none.

        "cannot_hold" written inside "jobs" matters most. Dropped, the limit it holds is lost.
        """
        if not isinstance(answer, dict):
            return answer
        kept = {name: value for name, value in answer.items() if name not in Jobs.model_fields}
        loose = {name: value for name, value in answer.items() if name in Jobs.model_fields}
        for side in ("jobs", "compared_with"):
            inside = answer.get(side)
            if not isinstance(inside, dict):
                continue
            for name in cls.model_fields.keys() & inside.keys():
                value = inside[name]
                if isinstance(value, list):
                    kept[name] = [*(kept.get(name) or ()), *value]
                else:
                    kept.setdefault(name, value)
            kept[side] = {k: v for k, v in inside.items() if k not in cls.model_fields}
        if loose:
            kept["jobs"] = {**loose, **(kept.get("jobs") or {})}
        if kept.get("status") and kept.get("asks") == "count":
            # Only an application has one: a posting is open or closed, which is "state".
            kept["asks"] = "applications"
        return kept


class NotRead(Exception):
    """The form holds something no count applies, or words the owner did not say."""

    def __init__(self, said: tuple[str, ...]) -> None:
        super().__init__("a counting question was not read")
        self.said = said


class Invented(NotRead):
    """A value the owner never said."""

    def __init__(self, values: list[str]) -> None:
        super().__init__(())
        self.values = tuple(values)


def _heard(question: str, earlier: list[str]) -> set[str]:
    """Every word the owner said, and what each short form stands for."""
    heard: set[str] = set()
    for text in (question, *earlier):
        for form in (plain(text), text.casefold()):
            heard |= set(re.findall(r"[a-z0-9+#.]+", form))
    for short, full in SPELLINGS:
        if short in heard:
            heard |= set(full.split())
        if set(full.split()) <= heard:
            heard.add(short)
    return heard | {singular(word) for word in heard}


def _shortens(short: str, said: list[str]) -> bool:
    """ "DBA" for "database administrator": each word's first letter, all in order."""

    def in_order(letters: str, whole: str) -> bool:
        rest = iter(whole)
        return all(letter in rest for letter in letters)

    firsts = "".join(word[0] for word in said)
    return (
        len(said) > 1
        and 2 <= len(short) <= 5
        and short[0] == firsts[0]
        and in_order(firsts, short)
        and in_order(short, "".join(said))
    )


def _is_grounded(value: str, heard: set[str]) -> bool:
    said = re.findall(r"[a-z0-9+#.]+", plain(value))
    telling = heard - FILLER - JOINING
    if "".join(said) in heard or any(_shortens(word, said) for word in telling):
        return True
    return all(
        word in heard
        or singular(word) in heard
        or word in FILLER | JOINING
        or (len(word) > 3 and any(one_edit_apart(word, known) for known in heard))
        or any(abbreviates(known, word) for known in telling)
        for word in said
    )


def _part(words: str, value: str, *fields: str) -> dict[str, object]:
    """One value read by the rules, in the plainest sentence that says it."""
    reading = read(words)
    found = {name: kept for name in fields if (kept := getattr(reading, name))}
    if not found or reading.rest:
        raise NotRead((value,))
    return found


def _window(value: str) -> str:
    text = plain(value)
    if not re.fullmatch(PERIOD, text):
        raise NotRead((value,))
    return period(text)


def _title(jobs: Jobs) -> dict[str, object]:
    if not jobs.title:
        return {}
    words = re.sub(r" (?:jobs?|roles?|positions?|openings?|postings?)$", "", plain(jobs.title))
    if jobs.exact_title:
        return {"exact_title": words}
    words = singular(words)
    if jobs.more_titles:
        several = (words, *(singular(plain(title)) for title in jobs.more_titles))
        return {"either": tuple((exact_role(name), name) for name in several)}
    if role := exact_role(words):
        return {"roles": (role,), "title": None if jobs.whole_family else words}
    levelled = read(f"{words} jobs")
    if levelled.ranks and not levelled.rest:
        return {"title": levelled.title, "roles": levelled.roles, "ranks": levelled.ranks}
    return {"title": words}


def dated_as_said(jobs: Jobs, question: str, earlier: list[str]) -> Jobs:
    """The window under the date the owner's own verb names: posted, or found by the app."""
    window = jobs.posted or jobs.added
    if window is None or (jobs.posted and jobs.added):
        return jobs
    for text in (question, *reversed(earlier)):
        said = plain(text)
        posted, added = (re.search(rf"\b{verb}\b", said) for verb in (POSTED_VERB, SEEN_VERB))
        if posted and not added:
            return jobs.model_copy(update={"posted": window, "added": None})
        if added and not posted:
            return jobs.model_copy(update={"added": window, "posted": None})
    return jobs


def _said(pattern: str, texts: list[str]) -> bool:
    return any(re.search(rf"\b(?:{pattern})\b", text) for text in texts)


def _with_said_choices(jobs: Jobs, texts: list[str]) -> Jobs:
    """The fixed choices the owner's words support. "Open jobs" never means closed ones."""
    texts = [re.sub(ANY_MODE, " ", text) for text in texts]
    kept: dict[str, object] = {}
    if jobs.state and not _said(_NOT_ONLY_OPEN, texts):
        kept["state"] = None
    if jobs.work_mode and not _said(f"{REMOTE}|{NOT_REMOTE}|hybrid|office", texts):
        kept["work_mode"] = None
    if jobs.exact_title and not _said(_EXACT, texts):
        kept["exact_title"] = False
    if jobs.whole_family and not _said(_FAMILY, texts):
        kept["whole_family"] = False
    return jobs.model_copy(update=kept)


def _with_level_in_title(jobs: Jobs, question: str) -> Jobs:
    """ "Product marketing manager": the last word is the job, not a rung.

    Nor is it one in an exact title: "exactly 'Senior Data Analyst'" is all of the title.
    """
    level = plain(jobs.level or "")
    if jobs.exact_title and jobs.title and level:
        for whole in (f"{level} {plain(jobs.title)}", f"{plain(jobs.title)} {level}"):
            if whole in plain(question):
                return jobs.model_copy(update={"title": whole, "level": None})
    if not jobs.title or not level or read(f"{level} jobs").level or level in RANKS:
        return jobs
    title = plain(jobs.title)
    whole = title if level in title.split() else f"{title} {level}"
    return jobs.model_copy(update={"title": whole, "level": None})


_TITLES_ONLY = (
    r"titles? (?:only|alone)|only (?:in |at )?(?:the )?(?:job )?titles?"
    r"|not (?:in |at |the )*descriptions?"
)


def _in_titles_only(jobs: Jobs, question: str) -> Jobs:
    """ "Titles only: how many say Tableau": the word is looked for in the title."""
    word = jobs.description_says or (jobs.skills[0] if len(jobs.skills) == 1 else None)
    if jobs.title or not word or not re.search(rf"\b(?:{_TITLES_ONLY})\b", plain(question)):
        return jobs
    return jobs.model_copy(update={"title": word, "skills": (), "description_says": None})


def _without_repeats(jobs: Jobs) -> Jobs:
    """ "Security engineer" and "security" are one job said once."""
    if not jobs.title or not jobs.more_titles:
        return jobs
    named = (jobs.title, *jobs.more_titles)
    said = [set(plain(title).split()) for title in named]
    kept = [
        title
        for index, title in enumerate(named)
        if not any(
            said[index] < other or (said[index] == other and before < index)
            for before, other in enumerate(said)
            if before != index
        )
    ]
    return jobs.model_copy(update={"title": kept[0], "more_titles": tuple(kept[1:])})


def _with_first_title(jobs: Jobs) -> Jobs:
    """A title listed only under "more_titles" is the title: nothing reads the list alone."""
    if jobs.title or not jobs.more_titles:
        return jobs
    first, *others = jobs.more_titles
    return jobs.model_copy(update={"title": first, "more_titles": tuple(others)})


def _without_said_skills(jobs: Jobs, question: str) -> Jobs:
    """ "Both Python and Docker": the two skills, not also those words side by side.

    The words side by side are meant when the owner puts them in quotes or says so, and
    "or" is a choice the skills do not make.
    """
    phrase = plain(jobs.description_says or "")
    if not jobs.skills or not phrase:
        return jobs
    quoted = (plain(said) for said in re.findall(r"[\"“]([^\"“”]+)[\"”]", question))
    if phrase in quoted or re.search(rf"\b(?:{_EXACT}|phrase|wording)\b", plain(question)):
        return jobs
    held = {normalize_skill(skill) for skill in jobs.skills}
    rest = phrase
    for skill in find_skills(phrase):
        if skill.key in held:
            rest = skill.pattern.sub(" ", rest)
    if set(rest.split()) <= _BESIDE_SKILLS:
        return jobs.model_copy(update={"description_says": None})
    return jobs


def _reading(jobs: Jobs) -> Reading:
    parts = _title(jobs)
    if jobs.level:
        parts |= _part(f"{jobs.level} jobs", jobs.level, "level", "ranks")
    if jobs.not_level:
        parts |= _part(f"jobs not {jobs.not_level}", jobs.not_level, "without_ranks")
    if jobs.not_title:
        out = re.split(r"\s*,\s*|\s+(?:and|or|nor)\s+", jobs.not_title.casefold())
        parts["without_titles"] = tuple(singular(plain(title)) for title in out if title)
    if jobs.place:
        inside = re.sub(r"^(?:in|near|at) ", "", plain(jobs.place))
        parts |= _part(f"jobs in {inside}", jobs.place, "place", "cities", "located")
    if jobs.not_place:
        parts |= _part(f"jobs not in {jobs.not_place}", jobs.not_place, "without_place")
    if jobs.skills:
        keys = tuple(normalize_skill(skill) for skill in jobs.skills)
        if not all(keys):
            raise NotRead(tuple(jobs.skills))
        parts["skills"] = keys
    if jobs.added:
        parts["first_seen"] = _window(jobs.added)
    if jobs.posted:
        parts["published"] = _window(jobs.posted)
    if jobs.state and jobs.state != "open":
        parts["state"] = ListingState(jobs.state)
    if jobs.work_mode:
        parts["work_mode"] = WorkMode(jobs.work_mode)
    for name, value in (
        ("company", jobs.employer),
        ("without_company", jobs.not_employer),
        ("mentions", jobs.description_says),
    ):
        if value:
            parts[name] = plain(value)
    return replace(Reading(asks=Asks.COUNT, postings=True), **parts)  # type: ignore[arg-type]


def _side(jobs: Jobs, by_rules: dict[str, object] | None = None) -> Named:
    reading = _reading(jobs)
    dated = {reading.first_seen, reading.published} - {None}
    # One period said once: the form has already put it under the date it belongs to.
    # A place the form names is the whole of it, and not to be mixed with another.
    placed = reading.place or reading.cities or reading.located
    sure = {
        name: value
        for name, value in (by_rules or {}).items()
        if not (name in ("first_seen", "published") and value in dated)
        and not (name in ("place", "cities") and placed)
    }
    found = named_from(replace(reading, **sure))  # type: ignore[arg-type]
    if found is None:
        raise NotRead(())
    return found


def values_of(jobs: Jobs | None) -> tuple[str, ...]:
    if jobs is None:
        return ()
    # The fixed choices ("remote", "closed") are the form's words, not the owner's.
    kept = jobs.model_dump(exclude={"work_mode", "state", "exact_title", "whole_family"})
    values: list[str] = []
    for value in kept.values():
        values.extend([value] if isinstance(value, str) else value or ())
    return tuple(values)


def _read_by_rules(form: CountForm, question: str) -> dict[str, object]:
    """What the rules read for certain in the question, whoever reads the rest of it.

    Only for one group of jobs: with two, a word may belong to either.
    """
    if form.compared_with is not None or form.by == "work_mode":
        return {}
    reading = read(question)
    return {name: kept for name in _SURE if (kept := getattr(reading, name))}


def _restates(phrase: str, form: CountForm) -> bool:
    """ "Can only work from home" beside "remote" says the same limit twice."""
    text = plain(phrase)
    if form.jobs.work_mode:
        text = re.sub(rf"\b(?:{REMOTE}|{NOT_REMOTE})\b", " ", text)
    held = {word for value in values_of(form.jobs) for word in plain(value).split()}
    return all(
        word in FILLER | JOINING | {"only"}
        or any(word == known or (len(word) > 4 and known.startswith(word)) for known in held)
        for word in text.split()
    )


def _cannot_hold(form: CountForm, heard: set[str]) -> tuple[tuple[str, ...], dict[str, object]]:
    """The limits no field holds, and those the rules do read after all."""
    left: list[str] = []
    found: dict[str, object] = {}
    made_up: list[str] = []
    for phrase in form.cannot_hold:
        if not _is_grounded(phrase, heard):
            made_up.append(phrase)
            continue
        if _restates(phrase, form):
            continue
        said = set(plain(phrase).split())
        if all(word.isdigit() or word in FILLER for word in said) or re.fullmatch(
            "|".join((OPEN, NOT_REMOTE, REMOTE, *STORED)), plain(phrase)
        ):
            continue
        if form.jobs.exact_title and re.search(rf"\b(?:{_EXACT})\b", plain(phrase)):
            continue
        if re.sub(rf"\b(?:{_TITLES_ONLY})\b|\|", " ", plain(phrase)).strip() == "":
            continue
        reading = read(f"jobs {phrase}")
        sure = {name: kept for name in _SURE if (kept := getattr(reading, name))}
        if sure and not reading.rest and not reading.title:
            found |= sure
        else:
            left.append(phrase)
    if made_up and not left:
        # "Salary", for "six figures": a limit was seen, in words that are not the owner's.
        raise Invented(made_up)
    return tuple(left), found


_GOES_ON = re.compile(r"(?:and|or|but|also|same|sorry|only|just|(?:what|how) about|i meant)\b")


def _pointers(text: str) -> list[int]:
    return [at.start() for part in BACK if (at := re.search(rf"\b(?:{part})\b", text))]


def points_back(question: str) -> bool:
    """ "How many of those", "jobs like that one": any word that may stand for something said."""
    return bool(
        re.search(r"\b(?:that|this|those|these|them|they|it|its|one|ones|same)\b", plain(question))
    )


#: "Everything except Acorn", "anything in Fresno": jobs of every kind, whatever came before.
_ANY_JOB = r"(?<!\bof )\b(?:everything|anything|something)\b(?! (?:else|like|similar))"


def leans_back(question: str) -> bool:
    """It means nothing without the question before it: "only the remote ones?"."""
    # "Is it worth checking for nurse jobs": this "it" stands for nothing said before.
    text = re.sub(
        r"\bis it (?=(?:worth|true|right|likely|possible|fair)\b)", "is ", plain(question)
    )
    # "Security guard, and how many of those": a job named before any pointer is its own.
    # So are the postings themselves: "search the ad text for Tableau".
    before = text[: min(_pointers(text), default=len(text))]
    is_asked_whole = re.match(r"(?:only|just) (?:the |a )?(?:number|count|total)\b", text)
    if (is_asked_whole or not _GOES_ON.match(text)) and (
        _names_a_job(before) or re.search(_ANY_JOB, before)
    ):
        return False
    if re.match(r"(?:only|just)\b", text) and _names_a_job(text) and asks_outright(question):
        # "Only ads titled Analyst. What is the count?" asks all of its own question.
        return False
    reading = read(question)
    return reading.refers_back or not reading.names_postings


def asks_outright(question: str) -> bool:
    return bool(re.search(r"\b(?:how many|count|number|total)\b", plain(question)))


def _names_a_job(text: str) -> bool:
    return any(singular(word) in TITLE_NOUNS or word in ("ad", "ads") for word in text.split())


_OTHER_REQUEST = re.compile(
    r"\b(?:show|list|find|which|who|why|when|where|explain|write|draft|compare|describe|tell"
    r"|open|apply|should|recommend|suggest|summari[sz]e|help|skills?|salary|pay)\b"
)


def swaps_the_job(question: str) -> bool:
    """ "Now do mechanical engineer": another job, for whatever was asked before it."""
    text = plain(question)
    return _names_a_job(text) and not _OTHER_REQUEST.search(text)


def _as_said(jobs: Jobs, question: str, earlier: list[str]) -> Jobs:
    texts = [plain(text) for text in (question, *earlier)]
    jobs = _with_said_choices(_with_first_title(jobs), texts)
    said = _with_level_in_title(dated_as_said(jobs, question, earlier), question)
    return _without_repeats(_without_said_skills(_in_titles_only(said, question), question))


def without_idle_whole(form: CountForm, question: str) -> CountForm:
    """ "Of everything at Acorn, how many are remote" asks for a number, not a share.

    The whole it is a part of adds no limit to the count, so it is left out.
    """
    text = plain(question)
    if form.asks not in ("count", "percentage") or form.compared_with is None:
        return form
    if not re.search(r"\bhow many\b", text) or re.search(
        r"\b(?:percent\w*|share|fraction|proportion|portion|ratio)\b", text
    ):
        return form
    whole = form.compared_with.model_dump(exclude_defaults=True)
    part = form.jobs.model_dump(exclude_defaults=True)
    if any(part.get(name) != value for name, value in whole.items()):
        return form
    return form.model_copy(update={"asks": "count", "compared_with": None})


_COUNTS_EMPLOYERS = (
    r"\b(?:how many"
    r"|(?:percent|percentage|share|fraction|proportion|portion|ratio|number|half) of|of)"
    rf"(?: (?:the|all|our|different|distinct|unique))* ({COMPANIES})\b"
)


def plan_of(form: CountForm, question: str, earlier: list[str]) -> StatPlan | None:
    """The counts to run, None when nothing is counted, or `NotRead`."""
    if form.asks == "not_a_count":
        return None
    heard = _heard(question, earlier)
    unread, sure = _cannot_hold(form, heard)
    if unread:
        raise NotRead(unread)
    alike = re.search(rf"\b{ALIKE}", plain(question))
    if alike and form.jobs == Jobs():
        # What makes two jobs alike is not a filter, and every job is not the answer.
        raise NotRead((alike[0],))
    invented = [
        value
        for value in (*values_of(form.jobs), *values_of(form.compared_with))
        if not _is_grounded(value, heard)
    ]
    if invented:
        raise Invented(invented)
    jobs = _as_said(form.jobs, question, earlier)
    other = form.compared_with and _as_said(form.compared_with, question, earlier)
    first = _side(jobs, sure | _read_by_rules(form, question))
    said = plain(question)
    of_employers = re.search(_COUNTS_EMPLOYERS, said)
    without = re.sub(rf"\b(?:{NOT_REMOTE})\b", " ", said)
    # "Employers with remote and on-site jobs" have both, which is not counted here.
    has_both = without != said and " and " in said and re.search(rf"\b(?:{REMOTE})\b", without)
    is_uncounted = form.asks in ("percentage", "ratio") or form.by == "work_mode" or has_both
    if of_employers and is_uncounted:
        # A share of the employers is not a share of their postings.
        raise NotRead((of_employers[1],))
    if form.asks == "percentage":
        plan = share(first, _side(other) if other else None)
    elif form.asks == "ratio" or (other and values_of(other)):
        plan = against(first, _side(other)) if other else None
    elif form.by == "work_mode":
        remote, on_site = (
            replace(first, request=first.request.model_copy(update={"work_mode": mode}))
            for mode in (WorkMode.REMOTE, WorkMode.NOT_REMOTE)
        )
        plan = against(remote, on_site)
    elif jobs.more_titles:
        # "A or B, which has more": each one's count, not a list of every title.
        own = None if of_employers else two_counts(plain(question))
        plan = own or together(replace(_reading(jobs), companies=bool(of_employers)), first)
    elif form.asks in ("ranking", "breakdown") or form.by:
        by = {"title": GroupBy.TITLE, "role": GroupBy.ROLE}.get(form.by or "", GroupBy.COMPANY)
        kind = QuestionKind.MOST if form.asks == "ranking" else QuestionKind.GROUP
        plan = grouped(first, by, kind=kind, top=COMPANIES_SHOWN)
    else:
        plan = StatPlan(
            QuestionKind.COUNTS,
            (first.request,),
            first.request,
            first.title,
            companies=form.unit == "employers",
        )
    # A share of itself is a part that was never named: "what share is that?".
    is_same = plan is not None and len(plan.requests) == 2 and len(set(plan.requests)) == 1
    if plan is None or is_same:
        raise NotRead(())
    return plan

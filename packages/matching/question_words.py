"""Take a question about postings apart into the parts that change its answer.

A question is read by its parts, not by its shape: what is counted, the title,
the place, the work mode, the level, the employer, the dates. Each part is taken
out of the text wherever it stands, so word order does not matter, and whatever
no part explains is kept in `Reading.rest`. A caller that counts with words left
in `rest` would be dropping a filter, so it must not.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from enum import StrEnum
from typing import cast

from packages.matching.level import asked_level
from packages.matching.locality import bay_area_city_names, explicit_place_name
from packages.matching.question_vocab import (
    ALIKE,
    ANY_MODE,
    ANY_STATE,
    BACK,
    CLOSED,
    CODES,
    COMPANIES,
    CONTROL,
    COUNT_OP,
    EVERY_KIND,
    EVERYWHERE,
    EXCEPT,
    FIELDS,
    FILLER,
    FOR_ME_TO_TAKE,
    GROUPED,
    GROUPS,
    HIRING,
    IN_TEXT,
    IN_TITLE,
    JOINING,
    MY_AREA,
    NOT_A_JOB,
    NOT_REMOTE,
    NOT_THE_LIST,
    OPEN,
    OPINION,
    OTHER_UNITS,
    OUTSIDE,
    PERIOD,
    POSTED_VERB,
    POSTINGS,
    RANK,
    RANKS,
    REMOTE,
    SEEN_VERB,
    SHORT_ROLES,
    SHORTHAND,
    SPELLINGS,
    STORED,
    STRUCTURE,
    TITLE_NOUNS,
    TOGETHER,
    UNSTATED,
    USES,
)
from packages.matching.roles import exact_role
from packages.matching.skill_vocab import normalize_skill
from packages.matching.slips import corrected_words, one_edit_apart
from packages.matching.stats_schema import GroupBy, Level, ListingState, Place, WorkMode


class Asks(StrEnum):
    COUNT = "count"
    #: "What percentage is that?"
    SHARE = "share"


@dataclass(frozen=True)
class Reading:
    """What a question names. A field left at None was not named."""

    asks: Asks | None = None
    #: The number asked for is of employers, not of postings.
    companies: bool = False
    postings: bool = False
    roles: tuple[str, ...] = ()
    #: The title as typed, singular: "ai engineer".
    title: str | None = None
    exact_title: str | None = None
    without_titles: tuple[str, ...] = ()
    mentions: str | None = None
    company: str | None = None
    without_company: str | None = None
    without_place: str | None = None
    place: Place | None = None
    cities: tuple[str, ...] = ()
    located: str | None = None
    work_mode: WorkMode | None = None
    level: Level | None = None
    ranks: tuple[str, ...] = ()
    without_ranks: tuple[str, ...] = ()
    skills: tuple[str, ...] = ()
    #: Two jobs or more asked for together: (role key or None, title words).
    either: tuple[tuple[str | None, str], ...] = ()
    #: The whole role was asked for in words: "the AI engineer family".
    family: bool = False
    state: ListingState | None = None
    first_seen: str | None = None
    published: str | None = None
    group_by: GroupBy | None = None
    #: It points at an earlier question: "of those", "what about", "and remote?".
    refers_back: bool = False
    rest: tuple[str, ...] = ()
    #: The question without its counting words, for a count the search answers.
    said: str = ""
    corrected: tuple[tuple[str, str], ...] = field(default=())

    @property
    def names_postings(self) -> bool:
        """It says which postings itself, so an earlier question is not needed."""
        return bool(self.postings or self.roles or self.title or self.exact_title or self.either)

    @property
    def narrows(self) -> bool:
        """It names something the retrieval path would not apply to a count."""
        return bool(
            self.exact_title
            or self.without_titles
            or self.mentions
            or self.located
            or self.state
            or self.first_seen
            or self.published
            or self.companies
            or self.ranks
            or self.without_ranks
            or self.either
            or self.company
            or self.without_company
            or self.without_place
            or self.level
            or self.work_mode
            or self.place
            or self.group_by
            or self.roles
            or self.title
        )


def plain(question: str) -> str:
    """Lower case, one space, contractions written out, a bar where a clause ends."""
    text = re.sub(r",\s*([A-Z]{2})\b", r" \1", question)
    text = text.casefold().replace("’", "'").replace("‘", "'")
    text = re.sub(r"(?<!\w)no\.? of\b", "number of", text)
    text = re.sub(r"[“”\"`]", " ", text)
    # "B.I." is BI, and "TPM (technical program manager)" says one thing twice.
    text = re.sub(r"\b([a-z])\.([a-z])\b\.?", r"\1\2", text)
    text = _said_once(text)
    text = re.sub(r"[()\[\]{}?!;:—–,…]|\.(?!\w)|\s-+\s", " | ", text)
    text = re.sub(r"(?<=\w)[-/](?=\w)|\s/\s", " ", text)
    for typed, meant in SHORTHAND:
        text = re.sub(rf"(?<![\w'])(?:{typed})(?![\w'])", meant, text)
    text = " ".join(text.split())
    how = re.search(r"(?<!\S)(?:how|hw|hwo|ho|hoe) (\S+)", text)
    if how and (how[1] == "many" or one_edit_apart(how[1], "many")):
        text = f"{text[: how.start()]}how many{text[how.end() :]}"
    return text.strip("| ")


def _said_once(text: str) -> str:
    """The words alone, when the brackets beside them hold only their first letters.

    Split at each bracket: a pattern for it slows down on a long run of signs.
    """
    said, *rest = text.split("(")
    for part in rest:
        inside, closed, after = part.partition(")")
        before, space, word = said.removesuffix(" ").rpartition(" ")
        words = _words_of(word, inside) if closed and said.endswith(" ") else None
        said = f"{before}{space}{words}{after}" if words else f"{said}({part}"
    return said


def _words_of(one: str, other: str) -> str | None:
    for short, long in ((one, other), (other, one)):
        first = "".join(word[0] for word in long.split())
        is_limit = re.search(rf"\b(?:only|{REMOTE}|{NOT_REMOTE})\b", long)
        if len(first) > 1 and short.rstrip("s") == first and not is_limit:
            return long
    return None


def spelled(question: str) -> str:
    """The question with its slips put right: "numbr of enginers"."""
    return corrected_words(plain(question))[0]


def _take(pattern: str, text: str) -> tuple[re.Match[str] | None, str]:
    """The first match as whole words, and the text with a bar where it stood."""
    match = re.search(rf"(?<!\S)(?:{pattern})(?!\S)", text)
    if match is None:
        return None, text
    return match, " ".join(f"{text[: match.start()]} | {text[match.end() :]}".split())


def _first(patterns: tuple[str, ...], text: str) -> tuple[re.Match[str] | None, str]:
    for pattern in patterns:
        match, rest = _take(pattern, text)
        if match is not None:
            return match, rest
    return None, text


def _segments(text: str) -> list[str]:
    """The runs of words left between the parts already taken."""
    return [run for part in text.split("|") if (run := " ".join(part.split()))]


def _bare(run: str, extra: frozenset[str] = frozenset()) -> str:
    """A run without the filler at its ends."""
    words = run.split()
    while words and words[0] in FILLER | JOINING | extra:
        words = words[1:]
    while words and words[-1] in FILLER | JOINING | extra:
        words = words[:-1]
    return " ".join(words)


def counts_other_things(question: str) -> bool:
    """ "How many years of experience" counts years, whatever jobs it also names."""
    return bool(OTHER_UNITS.search(plain(question)))


def singular(title: str) -> str:
    """ "AI engineers" and "AI engineering" name the job of an AI engineer."""
    head, _, last = title.rpartition(" ")
    last = re.sub(r"^engineering$", "engineer", last)
    if last.endswith("s") and (
        _names_a_job(last[:-1]) or last[:-1] in {"sde", "swe", "sre", "mle"}
    ):
        last = last[:-1]
    return f"{head} {last}".strip()


def spellings(title: str) -> tuple[str, ...]:
    """The title and the same words written the other way: ML, machine learning."""
    found = [title]
    for short, long in SPELLINGS:
        for left, right in ((short, long), (long, short)):
            other = re.sub(rf"\b{left}\b", right, title)
            if other != title and other not in found:
                found.append(other)
    return tuple(found)


def _names_a_job(word: str) -> bool:
    """A job noun, or a word formed like one ("hygienist", "welder") that is no skill."""
    if word in TITLE_NOUNS:
        return True
    return (
        len(word) > 4
        and bool(re.search(r"(?:ist|ian|er|or)$", word))
        and word not in NOT_A_JOB
        and normalize_skill(word) is None
    )


def is_title(words: str) -> bool:
    return bool(words) and _names_a_job(singular(words).split()[-1])


def _is_free_title(words: str) -> bool:
    """A title nobody listed: a job noun, few words, and none that hold a question together.
    "Director of Engineering" is the one shape that may say "of"."""
    said = words.split()
    if len(said) > 5:
        return False
    if len(said) > 2 and said[1] == "of" and _names_a_job(said[0]):
        return not set(said[2:]) & STRUCTURE
    return is_title(words) and not set(said) & (STRUCTURE | CONTROL)


def period(words: str) -> str:
    """The window as `StatsRequest` writes it: "7 days", "last week", "today"."""
    if words in {"today", "yesterday", "this week", "last week", "this month", "last month"}:
        return words
    if words.startswith("since "):
        return words
    if month := re.fullmatch(r"(?:in|during) (\w+)", words):
        return f"in {month[1]}"
    parts = words.split()
    for count, unit in zip(parts, parts[1:], strict=False):
        if count.isascii() and count.isdigit() and unit.startswith(("day", "week")):
            days = int(count) * (7 if unit.startswith("week") else 1)
            return f"{days} day{'' if days == 1 else 's'}"
    return {"week": "7 days", "month": "30 days", "hours": "1 day"}[parts[-1]]


def _place(words: str) -> tuple[Place | None, tuple[str, ...], str | None] | None:
    """A whole named place: the area rule's own, a Bay Area city, or one to find by name."""
    words = words.removeprefix("the ")
    if len(words) == 2 and words not in CODES | {"ca", "la", "sf", "uk"}:
        return None
    words = {"la": "los angeles", "uk": "united kingdom"}.get(words, words)
    if words in {"california", "ca", "calif"}:
        return Place.CALIFORNIA, (), None
    if words in {"bay area", "sf bay area", "san francisco bay area", "silicon valley"}:
        return Place.BAY_AREA, (), None
    known = explicit_place_name(words)
    if known in (None, "United States"):
        return None
    if len(cities := bay_area_city_names(known)) == 1:
        return Place.BAY_AREA, (cities[0],), None
    return None, (), known


def _with_next_city(cities: tuple[str, ...], after: str) -> tuple[tuple[str, ...], str]:
    """ "In Berkeley or Palo Alto": an office in either of two Bay Area cities."""
    joined = re.match(r" (?:or|and) (?:in )?([^|]+)", after)
    if not cities or joined is None:
        return cities, after
    said = joined[1].split()
    for size in range(min(len(said), 3), 0, -1):
        other = _place(" ".join(said[:size]))
        if other is not None and other[1] and other[1] != cities:
            rest = " ".join(said[size:])
            return (*cities, *other[1]), f" {rest}{after[joined.end() :]}"
    return cities, after


def _read_place(found: Reading, text: str) -> tuple[Reading, str]:
    for match in re.finditer(r"(?<!\S)(?:based |located |only )?(?:in|near|around) ", text):
        words = re.split(r" \||$", text[match.end() :], maxsplit=1)[0].split()
        for size in range(min(len(words), 5), 0, -1):
            name = " ".join(words[:size])
            if (place := _place(name)) is not None:
                after = re.sub(r"^ [a-z]{2}(?= \||$)", "", text[match.end() + len(name) :])
                cities, after = _with_next_city(place[1], after)
                left = f"{text[: match.start()]} | {after}"
                return replace(found, place=place[0], cities=cities, located=place[2]), left
    return found, text


def _read_title(found: Reading, text: str) -> tuple[Reading, str]:
    match, left = _take(
        r"(?:with |whose |having |have |has )?(?:the |an? )?"
        r"(?:exact|exactly(?: the)?|literal|precise|verbatim)(?: same)?(?: job)? titles?"
        r"(?: (?:is|of|being|equals|equal to|match(?:es|ing)?))?"
        r"|(?:job )?titles? (?:is |are )?exactly"
        r"|(?:titled|called|named) (?:exactly|precisely)|exactly (?:titled|called|named)",
        text,
    )
    if match is not None:
        after = left[left.index("|", match.start() - 1 if match.start() else 0) + 1 :]
        run = _bare(after.split("|")[0])
        run = re.sub(rf"^{POSTINGS} | {POSTINGS}$", "", run)
        if run:
            return replace(found, exact_title=run, postings=True), left.replace(run, "|", 1)
    match, left = _take(rf"(?:the )?exact(?:ly)? ([^|]+?) (?:job )?titles?(?: {POSTINGS})?", text)
    if match is not None:
        return replace(found, exact_title=_bare(match[1]), postings=True), left
    match, left = _take(
        r"(?:whose )?(?:job )?titles? (?:that |which )?(?:contain|include|say|have|mention|with)"
        r"(?:s|ing)? (?:the words? )?([^|]+)",
        text,
    )
    if match is not None and (run := _bare(match[1])):
        if run in RANKS:
            return replace(found, ranks=(run,), postings=True), left
        return replace(found, title=singular(run), postings=True), left
    match, left = _take(
        rf"(?:with|having|have|has|containing|contain|say|saying|whose) (?:the words? )?"
        rf"([^|]+?) {IN_TITLE}|(?:titled|called|named) (?:as )?([^|]+)",
        text,
    )
    if match is not None:
        run = _bare(match[1] or match[2])
        level = asked_level(run)
        if run and level is None:
            named = singular(run)
            role = exact_role(named)
            return (
                replace(found, title=named, roles=(role,) if role else (), postings=True),
                left,
            )
    return found, text


def _read_mention(found: Reading, text: str) -> tuple[Reading, str]:
    untitled, without = _take(
        r"(?:but |and )?not (?:in )?(?:the |its |their )?(?:job )?titles?", text
    )
    if untitled is not None:
        read_text, left = _read_mention(found, without)
        if read_text.mentions:
            return replace(read_text, without_titles=(read_text.mentions,)), left
        return found, text
    match, left = _first(
        (
            rf"(?:that |which )?(?:mention(?:s|ing|ed)?|with|having|have|say(?:s|ing)?|contain"
            rf"(?:s|ing)?|includ(?:e|es|ing)) (?:the words? )?([^|]+?) {IN_TEXT}",
            r"(?:whose |with )?(?:job )?descriptions? (?:that |which )?"
            r"(?:mention|say|contain|include)(?:s|ing)? (?:the words? )?([^|]+)",
            rf"([^|]+?) {IN_TEXT}",
        ),
        text,
    )
    if match is None:
        named, rest = _take(r"(?:that |which )?mention(?:s|ing|ed)? (?:the words? )?([^|]+)", text)
        if named is None or not is_title(_bare(named[1])):
            return found, text
        match, left = named, rest
    phrase = re.sub(rf"^.*\bhow many (?:{POSTINGS} )?", "", _bare(match[1]))
    if re.search(r"\b(?:or|nor|not|without|except|excluding|minus)\b", phrase):
        # "Excel but not SQL" is two conditions, and no description says those words.
        return found, text
    return replace(found, mentions=singular(phrase), postings=True), left


def _read_exclusion(found: Reading, text: str) -> tuple[Reading, str]:
    match, left = _take(
        rf"(?:{EXCEPT}|not|non|no) (?:the |any )?{RANK}(?: (?:titles?|{POSTINGS}))?", text
    )
    if match is not None:
        rank = "senior" if match[1] == "sr" else match[1]
        return replace(found, without_ranks=(rank,)), left
    match, left = _take(rf"(?:{EXCEPT}|not) (?:the )?remote(?: {POSTINGS}| ones)?", text)
    if match is not None:
        return replace(found, work_mode=WorkMode.NOT_REMOTE), left
    match, left = _take(rf"(?:{EXCEPT}|not) (?:the words? )?([^|]+?) {IN_TITLE}", text)
    if match is not None and (word := _bare(match[1])):
        if word in RANKS:
            return replace(found, without_ranks=(word,)), left
        return replace(found, without_titles=(singular(word),)), left
    match, left = _take(
        rf"(?:{EXCEPT}|not) (?:the ones |ones |{POSTINGS} )?(?:at|from|by|with) ([^|]+)", text
    )
    if match is not None and (name := _bare(match[1])):
        return replace(found, without_company=name), left
    match, left = _take(
        rf"(?:{EXCEPT}|not|outside(?: of)?) (?:the ones |ones |{POSTINGS} )?(?:in )?([^|]+)", text
    )
    if match is not None:
        name = _bare(match[1])
        if name in {"california", "ca"} or (_place(name) or (None, (), None))[2]:
            return replace(found, without_place=name), left
    match, left = _take(rf"{EXCEPT} ([^|]+)", text)
    if match is None or re.search(rf"\b(?:{NOT_REMOTE})\b", match[1]):
        # Without the on-site jobs are the remote ones and those that do not say.
        return found, text
    run = re.split(r" (?:in|at) ", match[1])[0]
    kept = match[1][len(run) :]
    run = _bare(re.sub(rf" {POSTINGS}$|^{POSTINGS} (?:for )?", "", run))
    titles = tuple(singular(_bare(part)) for part in re.split(r" (?:and|or|nor) ", run))
    is_a_choice = " or " in run and all(_is_left_out_title(words) for words in titles)
    if not is_a_choice and not all(exact_role(words) or is_title(words) for words in titles):
        # "Research and development engineers" is one title.
        titles = (singular(run),)
    if not all(_is_left_out_title(words) for words in titles):
        return found, text
    return replace(found, without_titles=titles), f"{left} {kept}"


def _is_left_out_title(words: str) -> bool:
    if re.search(rf"\b(?:{POSTINGS}|{EXCEPT})\b", words):
        return False  # "Managers or driver jobs excluding …" runs on into the next job.
    if not words or len(words.split()) > 4 or asked_level(words) or _place(words) or words in RANKS:
        return False
    named = exact_role(words) or is_title(words)
    return bool(named) or set(words.split()) <= FIELDS | {"frontend", "platform"}


def _read_window(found: Reading, text: str) -> tuple[Reading, str]:
    gap = r"(?: (?:by the app|by us|here|in|within|over|during))*"
    text = re.sub(
        rf"(?:did )?{COMPANIES} (?:post|publish|advertise|list|put up)(?:ed)?\b", "posted", text
    )
    # "What did Acorn post last week": the employer's date, and the name is still to be read.
    text = re.sub(
        rf"\bdid (?!we\b)([^|]+?) (?:post|publish|advertise|list|release|put up) (?={PERIOD})",
        r"did \1 have posted ",
        text,
    )
    for verb in (POSTED_VERB, SEEN_VERB):
        match, left = _take(
            rf"(?:that )?(?:were |was |are |have been )?{verb}{gap} ({PERIOD})", text
        )
        if match is None:
            verbs, without = _take(
                rf"(?:were |was |are |did we )?(?:{verb}|post|publish|add|find)", text
            )
            if verbs is None or not re.match(verb, verbs[0].split()[-1]):
                continue
            match, left = _take(rf"({PERIOD})", without)
        if match is None:
            continue
        window = period(match[1])
        if verb == POSTED_VERB:
            return replace(found, published=window), left
        return replace(found, first_seen=window), left
    match, left = _take(rf"({PERIOD})", text)
    if match is not None:
        return replace(found, first_seen=period(match[1])), left
    return found, text


def _read_company(found: Reading, text: str) -> tuple[Reading, str]:
    match, left = _first(
        (
            r"(?:does|is|has|did) ([^|]+?) (?:have|has|got|hiring|hire|posted|post|offer|list"
            r"|advertising|recruiting)(?: for)?",
            r"(?:posted |listed |offered |advertised |run )?(?:at(?! (?:least|most)\b)|from|by|@) "
            r"(?:the company )?([^|]+)",
            rf"([^| ]+(?: [^| ]+)?)'s?(?= (?:\| )?{POSTINGS})",
        ),
        text,
    )
    if match is None:
        return found, text
    words = re.split(r" (?:in|that|are|is|which|do|need|use) ", f"{match[1]} ")[0].strip()
    name = _bare(re.sub(rf" {POSTINGS}$", "", words))
    if not name or name in {"we", "you", "it", "employers", "companies"}:
        return found, text
    if re.search(rf"(?:^| ){COMPANIES}$", name):
        # "At publicly traded companies" describes employers and names none.
        return found, text
    two = rf" (?:or|nor|not|versus|vs|against|compared) | and {POSTINGS}\b| (?:combined|together)$"
    is_sum = " and " in name and re.search(r" (?:combined|together|altogether)$", words)
    if words.startswith("together "):
        name = f"together {name}"  # "Together AI": elsewhere the word adds two counts up.
    if re.search(two, name) or is_sum or name.startswith("same "):
        # "At Acorn or Birch" is two employers, and a count holds one.
        return found, text
    return replace(found, company=name), f"{left} {match[1][len(words) :]}"


def _read_ranks(found: Reading, text: str) -> tuple[Reading, str]:
    """Senior, staff, lead: the words a title has to say, or must not."""
    match, text = _take(
        rf"(?:are |is )?(?:not|non|no|excluding|except|without) (?:the )?{RANK}", text
    )
    if match is not None:
        found = replace(found, without_ranks=("senior" if match[1] == "sr" else match[1],))
    while (match := _take(rf"(?:or |and )?{RANK}(?: {POSTINGS}(?= \||$))?", text)[0]) is not None:
        rank = "senior" if match[1] == "sr" else match[1]
        found = replace(
            found,
            ranks=(*found.ranks, rank),
            postings=found.postings or match[0].split()[-1] not in {match[1], "level", "ones"},
        )
        text = f"{text[: match.start()]} {text[match.end() :]}"
    return found, " ".join(text.split())


def _jobs_in(words: str) -> tuple[tuple[str | None, str], ...]:
    """ "AI engineers and data analysts" as two jobs; empty unless every piece is one."""
    pieces = re.split(
        r" (?:and|or|plus|vs|versus|as well as|and also|compared (?:to|with)) ", words
    )
    pieces = [_bare(piece, TOGETHER) for piece in pieces]
    named = [singular(_bare(re.sub(rf"(?: {POSTINGS})+$", "", piece))) for piece in pieces]
    if len(named) < 2 or not all(exact_role(name) or _is_free_title(name) for name in named):
        return ()
    return tuple((exact_role(name), name) for name in named)


def _read_runs(found: Reading, text: str) -> Reading:
    """The title, the level and the place an adjective names; the rest is unread."""
    rest: list[str] = []
    for run in _segments(text):
        extra = HIRING if found.companies or found.company else frozenset()
        if jobs := _jobs_in(_bare(run, extra)):
            named_first = (
                ((found.roles[0] if found.roles else None, found.title),) if found.title else ()
            )
            found = replace(
                found, roles=(), title=None, either=(*found.either, *named_first, *jobs)
            )
            continue
        parts = re.split(rf"(?<!\S){POSTINGS}(?!\S)", run)
        for place_in_run, part in enumerate(parts):
            if part != run:
                found = replace(found, postings=True)
            words = _bare(part, extra)
            if not words:
                continue
            if found.level is None and (level := asked_level(words)) and len(level.levels) == 1:
                words = words.replace(level.said[0], "", 1)
                words = _bare(re.sub(r"^ ?levels?\b", "", words), extra)
                rung = cast(Level, level.levels[0])
                found = replace(found, level=rung, postings=found.postings or rung == "intern")
                if words in {"", "ship", "ships"}:
                    continue
            pair = words.split()
            for size in (3, 2, 1):
                name = " ".join(pair[:size])
                if found.place is None and found.located is None and (place := _place(name)):
                    found = replace(found, place=place[0], cities=place[1], located=place[2])
                    words = _bare(" ".join(pair[size:]), extra)
                    break
            if not words:
                continue
            named = singular(words)
            if (found.title is None and not found.roles) and (role := exact_role(named)):
                whole = found.family or named == "ai ml engineer"
                found = replace(found, roles=(role,), title=None if whole else named)
            elif named in SHORT_ROLES and not (found.title or found.roles):
                found = replace(found, roles=(SHORT_ROLES[named],), title=named)
            elif (
                (found.title or found.roles)
                and not re.match(r"(?:have|has|having|with|under|for|need|needs)\b", part.strip())
                and (exact_role(named) or _is_free_title(named))
            ):
                first = (found.roles[0] if found.roles else None, found.title or "")
                if not found.title:
                    rest.append(words)
                    continue
                jobs = (first, (exact_role(named), named))
                found = replace(found, roles=(), title=None, either=(*found.either, *jobs))
            elif (found.title is None and not found.roles) and _is_free_title(named):
                if held := _role_at_end(named):
                    rest.append(held[0])
                    found = replace(found, roles=(held[1],), title=held[2])
                else:
                    found = replace(found, title=named)
            elif place_in_run + 1 < len(parts) and _names_these_jobs(found, named):
                found = replace(found, title=named)
            else:
                rest.append(words)
    return _read_rest(found, rest)


def _points_within(text: str) -> bool:
    """ "Titanium welders: how many of those?" points at its own jobs, not at a question before."""
    if re.search(rf"\b{ALIKE}\b", text):
        return False
    starts = [at.start() for part in BACK if (at := re.search(rf"\b(?:{part})\b", text))]
    before = text[: min(starts)] if starts else ""
    if not before.strip(" |") or re.match(r"(?:and |but )?(?:what|how) about\b", text):
        return False
    named = read(before)
    return named.names_postings and not (named.refers_back or named.companies)


def _names_these_jobs(found: Reading, phrase: str) -> bool:
    """ "Security guard jobs": words right before "jobs" name them, whatever they are."""
    said = set(phrase.split())
    return (
        not (found.title or found.roles or found.either)
        and len(said) <= 4
        and not said & (CONTROL | STRUCTURE | OPINION)
        and all(normalize_skill(word) is None for word in (phrase, *said))
    )


def _read_rest(found: Reading, rest: list[str]) -> Reading:
    """A skill or a phrase beside other filters is one more filter, counted as written.

    On its own it stays unread, because the search counts those with the fuller answer.
    """
    if found.either:
        rest = [left for words in rest if (left := _bare(words, TOGETHER))]
    if found.narrows:
        # "Remote only": the filter has been read, and "only" adds nothing to it.
        rest = [words for words in rest if words != "only"]
    if not rest or not (found.narrows or found.refers_back):
        return replace(found, rest=tuple(rest))
    unread: list[str] = []
    for words in rest:
        phrase = _bare(re.sub(USES, "", f"{words} ").strip())
        said = set(phrase.split())
        if not phrase or said & CONTROL or set(words.split()) & CONTROL or _place(phrase):
            unread.append(words)
            continue
        skills = [normalize_skill(part) for part in re.split(r" and ", phrase)]
        if all(skills):
            known = (*found.skills, *(skill for skill in skills if skill))
            found = replace(found, skills=tuple(dict.fromkeys(known)))
        elif set(phrase.split()) <= FIELDS and not (found.title or found.roles or found.either):
            found = replace(found, title=phrase, postings=True)
        elif phrase != words and found.mentions is None:
            # Led to by "need", "with", "mention": words to look for, not chatter.
            found = replace(found, mentions=phrase)
        else:
            unread.append(words)
    return replace(found, rest=tuple(unread))


def _role_at_end(words: str) -> tuple[str, str, str] | None:
    """ "python data engineer" is a data engineer and a word nobody read yet."""
    parts = words.split()
    for start in range(1, len(parts)):
        if role := exact_role(" ".join(parts[start:])):
            before = " ".join(parts[:start])
            return (before, role, " ".join(parts[start:])) if start == 1 else None
    return None


def _employer_hiring(text: str) -> tuple[str, str] | None:
    """Match 'is/are <employer> hiring [for] <rest>' without backtracking."""
    if text.startswith("is "):
        rest = text[3:]
    elif text.startswith("are "):
        rest = text[4:]
    else:
        return None
    if re.match(r"^(?:there|any|we)\b", rest):
        return None
    head, sep, tail = rest.partition("|")
    found = re.search(r" hiring(?: for)? ", head)
    if found is None or found.start() == 0:
        return None
    after = f"{head[found.end() :]}{sep}{tail}"
    return (head[: found.start()], after) if after else None


def _employer_advertised(text: str) -> tuple[str, str, bool] | None:
    """Match '[count] what <employer> is/are/has ...' or 'what has/does <employer> got/have ...'."""
    rest = text.removeprefix("count ")
    if not rest.startswith("what "):
        return None
    head = rest[5:].partition("|")[0]
    if (found := re.search(r" (?:is|are|has)\b", head)) and found.start() > 0:
        return head[: found.start()], head[found.end() :], False
    for aux in ("has ", "does "):
        if head.startswith(aux):
            body = head[len(aux) :]
            if (found := re.search(r" (?:got|have)\b", body)) and found.start() > 0:
                return body[: found.start()], body[found.end() :], True
            break
    return None


def read(question: str) -> Reading:
    """Every part of a question, and the words none of them explains."""
    text, corrected = corrected_words(
        re.sub(rf"{NOT_THE_LIST}|{FOR_ME_TO_TAKE}", " | ", plain(question))
    )
    found = Reading(corrected=corrected)
    if OTHER_UNITS.search(text):
        return replace(found, rest=(text,))

    text = re.sub(ANY_MODE, " | ", re.sub(EVERY_KIND, "", text))
    text = re.sub(r"(\bmention\w* [^|]+?) anywhere\b", r"\1", text)
    match, text = _first(EVERYWHERE, text)
    if match is not None:
        found = replace(found, place=Place.EVERYWHERE)
        _, text = _first(EVERYWHERE, text)
    match, text = _first(STORED, text)
    if match is not None:
        # The whole list was named, so nothing asked before narrows it.
        found = replace(found, postings=True)
    match, text = _take(OUTSIDE, text)
    if match is not None:
        found = replace(found, place=Place.OUTSIDE)
    match, text = _take(UNSTATED, text)
    if match is not None:
        found = replace(found, place=Place.UNSTATED)
    match, text = _take(MY_AREA, text)
    if match is not None:
        found = replace(found, place=found.place or Place.SEARCH_AREA)
    text = re.sub(r"\bmember of technical staff\b", "mts", text)

    match, text = _take(
        r"(?:(?:counting |including |in )?(?:every|all|any)(?: \w+)? (?:in|of) )?"
        r"(?:(?:the|that|this|its) )?(?:whole |wider |entire )?(?:role |job )?"
        r"(?:family|group|category|bucket)"
        r"|(?:and |or )?(?:related|similar)(?: titles?| roles?| ones| jobs)?",
        text,
    )
    if match is not None:
        found = replace(found, family=True, postings=True)

    quoted = re.findall(r"[“\"]([^“”\"]+)[”\"]", question)
    if quoted and re.search(r"\b(?:exact(?:ly)?|precisely|literal(?:ly)?|verbatim)\b", text):
        phrase = plain(quoted[0])
        _, text = _take(
            rf"(?:with |whose |having |have |has )?(?:the |an? )?(?:exact(?:ly)?|precisely"
            rf"|literal(?:ly)?|verbatim)?(?: the)?(?: job)?(?: titles?)?(?: is| of)?"
            rf"(?: titled| called| named)? ?{re.escape(phrase)}(?: titles?)?",
            text,
        )
        _, text = _take(
            r"(?:job )?titles?|(?:exact(?:ly)?|precisely|literal(?:ly)?|verbatim)", text
        )
        found = replace(found, exact_title=phrase, postings=True)
    else:
        found, text = _read_title(found, text)
    if found.exact_title:
        _, text = _take(r"(?:and )?nothing (?:longer|else|more)|word for word|only", text)
    found, text = _read_mention(found, text)
    found, text = _read_exclusion(found, text)

    for patterns, state in (
        (ANY_STATE, ListingState.ANY),
        ((CLOSED,), ListingState.CLOSED),
    ):
        match, text = _first(patterns, text)
        if match is not None and found.state is None:
            found = replace(found, state=state)
    opened, text = _take(OPEN, text)
    if opened is None:
        found, text = _read_window(found, text)
    else:
        found, text = _read_window(found, text) if re.search(PERIOD, text) else (found, text)

    match, text = _take(GROUPED, text)
    if match is not None:
        found = replace(found, group_by=GROUPS[match[1]])
        _, text = _take(r"break down|breakdown(?: of)?|split(?: up)?|group|list|show", text)
    match, text = _take(
        r"what (?:percent(?:age)?|share|fraction|proportion) (?:is|are|does|do)"
        r" (?:that|those|it|they|this)"
        r"(?: (?:make up|represent|come to))?(?: of the (?:total|whole))?",
        text,
    )
    if match is not None:
        found = replace(found, asks=Asks.SHARE, refers_back=True)
    _, text = _take(r"(?:have |has |with )?at least (?:one|1|a|an)", text)
    match, text = _take(
        rf"(?:how many|(?:the )?(?:total )?number of|count(?: the| of)?) "
        rf"(?:(?:different|distinct|unique|separate) )?{COMPANIES}",
        text,
    )
    if match is not None:
        found = replace(found, asks=Asks.COUNT, companies=True, postings=True)
    if hiring := _employer_hiring(text):
        found = replace(found, asks=Asks.COUNT, company=_bare(hiring[0]), postings=True)
        text = hiring[1]
    if advertised := _employer_advertised(text):
        employer, tail, has_aux = advertised
        verbs = set(tail.split()) - FILLER
        is_hiring = verbs <= HIRING | {"open", "for", "on", "now", "up", "out"}
        if is_hiring and (verbs or has_aux):
            found = replace(found, asks=Asks.COUNT, company=_bare(employer), postings=True)
            text = "|"
    match, text = _take(COUNT_OP, text)
    if match is not None:
        _, text = _take(r"(?:if so )?how many", text)
        found = replace(found, asks=found.asks or Asks.COUNT)
        matched = match[0]
        if (
            len(matched) > len("does  have any")
            and matched.startswith("does ")
            and matched.endswith(" have any")
        ):
            employer = matched[len("does ") : -len(" have any")]
            found = replace(found, company=found.company or employer)
    found = replace(found, said=" ".join(text.replace("|", " ").split()))

    match, text = _first(
        (
            r"(?:and |but )?(?:what|how) about"
            r"|^(?:and|only|just)(?! (?:(?:the|a) )?(?:number|count|total|tell|give|how|show))",
            ALIKE,
            *BACK,
        ),
        text,
    )
    if match is not None:
        found = replace(found, refers_back=not _points_within(plain(question)))
        _, text = _first(BACK, text)

    for pattern, mode in ((NOT_REMOTE, WorkMode.NOT_REMOTE), (REMOTE, WorkMode.REMOTE)):
        match, text = _take(pattern, text)
        if match is not None and found.work_mode is None:
            found = replace(found, work_mode=mode)
    found, text = _read_ranks(found, text)
    if found.place is None:
        found, text = _read_place(found, text)
    if found.company is None:
        found, text = _read_company(found, text)
    return _read_runs(found, text)

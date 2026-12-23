"""Recognize explicit posting titles without narrowing general role searches."""

import re

from packages.matching.roles import exact_role

_WORD = re.compile(r"[^\W_]+[+#]*")
_HIRING = re.compile(r" hiring (?:an? )?", re.I)
_JOB_NOUN = re.compile(r" (?:jobs|roles|positions|openings)(?= (?:at|in) |$)", re.I)
_REQUEST_PREFIX = re.compile(
    r"(?:(?:looking for|are there(?: any)?|any) )?(?:remote )?(?:an? )?", re.I
)
_ABBREVIATIONS = {"sr": "senior", "jr": "junior", "mgr": "manager"}
_FILLER = {"a", "an", "and", "at", "for", "in", "of", "or", "the", "to"}
_SENIORITY = {"senior", "junior", "staff", "principal", "lead"}
_OCCUPATIONS = {
    "accountant",
    "administrator",
    "advisor",
    "analyst",
    "architect",
    "assistant",
    "associate",
    "banker",
    "clerk",
    "consultant",
    "controller",
    "coordinator",
    "counsel",
    "designer",
    "developer",
    "director",
    "engineer",
    "executive",
    "head",
    "lead",
    "manager",
    "mechanic",
    "nurse",
    "officer",
    "operator",
    "paralegal",
    "partner",
    "physician",
    "principal",
    "recruiter",
    "researcher",
    "scientist",
    "specialist",
    "staff",
    "strategist",
    "supervisor",
    "technician",
    "technologist",
    "writer",
}
_DESCRIPTION_WORDS = {"anyone", "people", "someone", "that", "which", "who", "whose", "with"}
_NON_TITLE_STARTS = {
    "are",
    "do",
    "does",
    "find",
    "how",
    "is",
    "list",
    "seeking",
    "show",
    "what",
    "when",
    "where",
    "which",
    "who",
}


def _words(text: str) -> list[str]:
    return [_ABBREVIATIONS.get(word, word) for word in _WORD.findall(text.casefold())]


def asked_title(question: str) -> str | None:
    """Return the requested title when the question gives one explicitly."""
    text = " ".join(question.split()).rstrip(" ?!.")
    hiring = _HIRING.search(text) if text.lower().startswith("is ") else None
    if hiring is not None and hiring.start() > 3:
        title = text[hiring.end() :]
    else:
        noun = _JOB_NOUN.search(text)
        if noun is None or len(text[noun.end() :].split()) > 7:
            return None
        start = _REQUEST_PREFIX.match(text)
        assert start is not None
        title = text[start.end() : noun.start()]

    title = title.strip(' "\u201c\u201d')
    words = _words(title)
    if not words or words[0] in _NON_TITLE_STARTS or _DESCRIPTION_WORDS.intersection(words):
        return None
    if " to " in title.casefold() or not _OCCUPATIONS.intersection(words):
        return None
    if exact_role(" ".join(words)) or exact_role(
        " ".join(word for word in words if word not in _SENIORITY)
    ):
        return None
    return title


def has_title(asked: str, title: str) -> bool:
    """Require every meaningful requested word, including level identifiers."""
    return set(_words(asked)).difference(_FILLER).issubset(_words(title))

"""The prose in a piece of code: its comments, docstrings and string literals.

§2.2 reads code for a person asking for, or stating, their own protected
answer. Identifiers never count: `salary = 0` is a variable, not a question,
and reading the whole source as one message refused it next to a loop index
`i`, which the rule reads as "I" (review 193). So only the prose is read, and
one clause at a time, so an "I" in one sentence and a "salary" in the next
do not add up to a question nobody asked.

Python is read with `tokenize`. JavaScript, and Python too broken to
tokenize, get a plain scan for comments and quoted strings: good enough to
find prose, and it errs toward reading too much rather than too little.
"""

from __future__ import annotations

import io
import re
import tokenize

from packages.interview.coding.contracts import Language

#: Token types whose text is prose. `FSTRING_MIDDLE` is the literal part of
#: an f-string (Python 3.12+); its `{expressions}` are code and are skipped.
_PY_PROSE_TOKENS = frozenset(
    {tokenize.COMMENT, tokenize.STRING}
    | {getattr(tokenize, name) for name in ("FSTRING_MIDDLE",) if hasattr(tokenize, name)}
)
_STRING_PREFIX = re.compile(r"^[A-Za-z]*")
#: Where one clause ends: sentence punctuation, a line break, or a `\n` escape.
_CLAUSE_END = re.compile(r"[.?!;\n]+|\\n")


def _python_prose(code: str) -> list[str]:
    """Raises `tokenize.TokenError` or `SyntaxError` for code it cannot read."""
    fragments: list[str] = []
    for token in tokenize.generate_tokens(io.StringIO(code).readline):
        if token.type not in _PY_PROSE_TOKENS:
            continue
        text = token.string
        if token.type == tokenize.COMMENT:
            fragments.append(text.lstrip("#"))
        elif token.type == tokenize.STRING:
            fragments.append(_STRING_PREFIX.sub("", text).strip("'\""))
        else:
            fragments.append(text)
    return fragments


def _quoted_end(code: str, start: int, quote: str) -> int:
    """The index just past the closing quote, or where an unclosed string stops."""
    i = start + 1
    while i < len(code):
        char = code[i]
        if char == "\\":
            i += 2
            continue
        if char == quote:
            return i + 1
        if char == "\n" and quote != "`":
            return i
        i += 1
    return len(code)


def _scan_prose(code: str, line_comment: str, block: tuple[str, str] | None) -> list[str]:
    """Comments and quoted strings, found by a plain left-to-right scan."""
    quotes = "\"'`" if block else "\"'"
    fragments: list[str] = []
    i = 0
    while i < len(code):
        if code.startswith(line_comment, i):
            end = code.find("\n", i)
            end = len(code) if end < 0 else end
            fragments.append(code[i + len(line_comment) : end])
        elif block and code.startswith(block[0], i):
            close = code.find(block[1], i + len(block[0]))
            end = len(code) if close < 0 else close + len(block[1])
            fragments.append(code[i + len(block[0]) : close if close >= 0 else end])
        elif code[i] in quotes:
            end = _quoted_end(code, i, code[i])
            fragments.append(code[i + 1 : end].rstrip(code[i]))
        else:
            end = i + 1
        i = end
    return fragments


def prose_fragments(code: str, language: Language) -> list[str]:
    """Each comment, docstring and string literal's text, in source order."""
    if language == "javascript":
        return _scan_prose(code, "//", ("/*", "*/"))
    try:
        return _python_prose(code)
    except (tokenize.TokenError, SyntaxError):
        return _scan_prose(code, "#", None)


def prose_clauses(code: str, language: Language) -> list[str]:
    """The prose split into clauses, blank ones dropped."""
    return [
        clause.strip()
        for fragment in prose_fragments(code, language)
        for clause in _CLAUSE_END.split(fragment)
        if clause.strip()
    ]

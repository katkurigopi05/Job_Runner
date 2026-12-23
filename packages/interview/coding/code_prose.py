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
from dataclasses import dataclass, field
from typing import NamedTuple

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
#: A template literal's text up to its closing backtick, a `${`, or the end.
#: Possessive, so it cannot backtrack.
_TEMPLATE_CHUNK = re.compile(r"(?:[^\\`$]|\\.|\$(?!\{))*+", re.DOTALL)


class _Syntax(NamedTuple):
    """What starts a comment or a string in one language."""

    line_comment: str
    block: tuple[str, str] | None
    #: Longest first, so a triple quote is not read as an empty string.
    quotes: tuple[str, ...]


_PYTHON = _Syntax("#", None, ('"""', "'''", '"', "'"))
#: Template literals are read by `_scan_javascript` itself.
_JAVASCRIPT = _Syntax("//", ("/*", "*/"), ('"', "'"))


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
    """The index just past the closing quote, or where an unclosed string stops.

    A one-character quote stops at the line's end; a triple quote does not.
    """
    i = start + len(quote)
    while i < len(code):
        if code[i] == "\\":
            i += 2
            continue
        if code.startswith(quote, i):
            return i + len(quote)
        if code[i] == "\n" and len(quote) == 1:
            return i
        i += 1
    return len(code)


def _fragment_at(code: str, i: int, syntax: _Syntax) -> tuple[int, str] | None:
    """The comment or quoted string starting at `i`: where it ends, and its text."""
    if code.startswith(syntax.line_comment, i):
        end = code.find("\n", i)
        end = len(code) if end < 0 else end
        return end, code[i + len(syntax.line_comment) : end]
    if syntax.block and code.startswith(syntax.block[0], i):
        opening, closing = syntax.block
        close = code.find(closing, i + len(opening))
        if close < 0:
            return len(code), code[i + len(opening) :]
        return close + len(closing), code[i + len(opening) : close]
    for quote in syntax.quotes:
        if code.startswith(quote, i):
            end = _quoted_end(code, i, quote)
            return end, code[i + len(quote) : end].rstrip(quote[0])
    return None


def _scan_python(code: str) -> list[str]:
    """Comments and quoted strings, found by a plain left-to-right scan."""
    fragments: list[str] = []
    i = 0
    while i < len(code):
        found = _fragment_at(code, i, _PYTHON)
        if found is None:
            i += 1
            continue
        i, text = found
        fragments.append(text)
    return fragments


@dataclass
class _Template:
    """A template literal being read: its literal text, and the braces open in `${...}`."""

    parts: list[str] = field(default_factory=list)
    depth: int = 0


def _scan_javascript(code: str) -> list[str]:
    """As `_scan_python`, with a template's `${...}` read as source, not prose.

    A template's literal parts stay one fragment, so "what is my ${x} salary"
    is still one question. Templates nest, so the open ones are kept on a
    stack rather than read by recursion, which deep nesting would exhaust.
    """
    fragments: list[str] = []
    templates: list[_Template] = []
    in_literal = False
    i = 0
    while i < len(code):
        if in_literal:
            chunk = _TEMPLATE_CHUNK.match(code, i)
            end = chunk.end() if chunk else i
            templates[-1].parts.append(code[i:end])
            in_literal = False
            if code.startswith("${", end):
                i = end + 2
                continue
            # The closing backtick, or the end of an unclosed template.
            fragments.append(" ".join(templates.pop().parts))
            i = end + 1
            continue
        found = _fragment_at(code, i, _JAVASCRIPT)
        if found is not None:
            i, text = found
            fragments.append(text)
            continue
        char = code[i]
        i += 1
        if char == "`":
            templates.append(_Template())
            in_literal = True
        elif templates and char == "{":
            templates[-1].depth += 1
        elif templates and char == "}":
            in_literal = templates[-1].depth == 0
            templates[-1].depth = max(0, templates[-1].depth - 1)
    return [*fragments, *(" ".join(template.parts) for template in templates)]


def prose_fragments(code: str, language: Language) -> list[str]:
    """Each comment, docstring and string literal's text."""
    if language == "javascript":
        return _scan_javascript(code)
    try:
        return _python_prose(code)
    except (tokenize.TokenError, SyntaxError):
        return _scan_python(code)


def prose_clauses(code: str, language: Language) -> list[str]:
    """The prose split into clauses, blank ones dropped."""
    return [
        clause.strip()
        for fragment in prose_fragments(code, language)
        for clause in _CLAUSE_END.split(fragment)
        if clause.strip()
    ]

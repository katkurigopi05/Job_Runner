"""The words a LaTeX file prints, for tests. It shares nothing with the writer.

It knows only the commands `latex_export` may write and raises on any other,
so a résumé that got a command of its own through is a failure and not text.
"""

from __future__ import annotations

import re

_CHARACTERS = {
    "textbackslash": "\\",
    "textasciicircum": "^",
    "textasciitilde": "~",
    "textasciigrave": "`",
    "textendash": "–",
    "textemdash": "—",
    "textbullet": "•",
    "textperiodcentered": "·",
    "textellipsis": "…",
    "textquoteleft": "‘",
    "textquoteright": "’",
    "textquotedblleft": "“",
    "textquotedblright": "”",
    "texteuro": "€",
    "texttrademark": "™",
    "textrightarrow": "→",
    "textleftarrow": "←",
    "leq": "≤",
    "geq": "≥",
    "approx": "≈",
}
_SILENT = frozenset(
    [
        "resumename",
        "contactline",
        "contactsep",
        "mbox",
        "letterpar",
        "bfseries",
        "itshape",
        "par",
        "section",
        "item",
        "entryline",
        "textbf",
        "ensuremath",
        "raggedright",
        "fontsize",
        "selectfont",
        "hfill",
    ]
)
_TOKEN = re.compile(r"\\([A-Za-z]+)\*?|\\(.)|([{}])|([$&#%_^~])|([^\\{}$&#%_^~]+)", re.DOTALL)


def body_of(source: str) -> str:
    return source.split(r"\begin{document}", 1)[1].split(r"\end{document}", 1)[0]


def latex_words(source: str) -> str:
    """The text of the document body. Raises on an unknown command or a bare special."""
    body = re.sub(r"\\(?:begin|end)\{itemize\}", "", body_of(source))
    body = re.sub(r"\\fontsize\{[\d.]+pt\}\{[\d.]+pt\}", "", body)
    body = re.sub(r"\\href\{(?:\\.|[^{}\\])*\}", "", body)
    # A letter's own line break, and the space under its header.
    body = re.sub(r"\\\\\n|\\vspace\{[\d.]+pt\}", " ", body)
    body = body.replace("}\n", "} \n")
    out: list[str] = []
    depth = 0
    for name, symbol, brace, special, text in _TOKEN.findall(body):
        if special:
            raise AssertionError(f"unescaped {special!r}")
        if name in _CHARACTERS:
            out.append(_CHARACTERS[name])
        elif name and name not in _SILENT:
            raise AssertionError(f"unexpected command \\{name}")
        elif name in ("par", "item"):
            out.append(" ")
        depth += {"{": 1, "}": -1}.get(brace, 0)
        assert depth >= 0, "a brace closes nothing"
        out.append(symbol or text)
    assert depth == 0, "a brace is left open"
    return " ".join("".join(out).split())

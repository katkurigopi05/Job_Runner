r"""A résumé as LaTeX source, for an owner who wants to edit it in Overleaf.

Read off the body the PDF is printed from (`assemble.assemble_html`), so the
two hold the same lines in the same order. Nothing here runs LaTeX: a file
given out as source has not been compiled, and it says so on its first line.
`latex_build.py` is what turns it into a PDF on this machine.

Only packages a small TinyTeX has are used. `enumitem` is not one of them, so
the bullet list is set here.

Every character of the résumé passes `escape`, which leaves no backslash,
brace or other active character as it was. A bullet that says
`\input{/etc/passwd}` prints those words and runs nothing.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from html.parser import HTMLParser
from string import Template
from urllib.parse import quote

from packages.core.enums import LatexLook
from packages.core.models import Project
from packages.tailor.assemble import AssemblyOptions, assemble_html
from packages.tailor.latex_cv import CV_DOCUMENT
from packages.tailor.parse import Contact, ParsedResume
from packages.tailor.projects import LINK_ICON
from packages.tailor.style import ResumeStyle

_ESCAPES = {
    "\\": r"\textbackslash{}",
    "{": r"\{",
    "}": r"\}",
    "$": r"\$",
    "&": r"\&",
    "#": r"\#",
    "%": r"\%",
    "_": r"\_",
    "^": r"\textasciicircum{}",
    "~": r"\textasciitilde{}",
    # Not special in a sentence, and an option when one follows `\item`.
    "[": "{[}",
    "]": "{]}",
    "`": r"\textasciigrave{}",
    "\N{EN DASH}": r"\textendash{}",
    "\N{EM DASH}": r"\textemdash{}",
    "\N{BULLET}": r"\textbullet{}",
    "\N{MIDDLE DOT}": r"\textperiodcentered{}",
    "\N{HORIZONTAL ELLIPSIS}": r"\textellipsis{}",
    "\N{LEFT SINGLE QUOTATION MARK}": r"\textquoteleft{}",
    "\N{RIGHT SINGLE QUOTATION MARK}": r"\textquoteright{}",
    "\N{LEFT DOUBLE QUOTATION MARK}": r"\textquotedblleft{}",
    "\N{RIGHT DOUBLE QUOTATION MARK}": r"\textquotedblright{}",
    "\N{EURO SIGN}": r"\texteuro{}",
    "\N{TRADE MARK SIGN}": r"\texttrademark{}",
    "\N{RIGHTWARDS ARROW}": r"\textrightarrow{}",
    "\N{LEFTWARDS ARROW}": r"\textleftarrow{}",
    "\N{NON-BREAKING HYPHEN}": "-",
    "\N{MINUS SIGN}": r"\ensuremath{-}",
    "\N{LESS-THAN OR EQUAL TO}": r"\ensuremath{\leq}",
    "\N{GREATER-THAN OR EQUAL TO}": r"\ensuremath{\geq}",
    "\N{ALMOST EQUAL TO}": r"\ensuremath{\approx}",
}
#: Pairs a LaTeX font joins into another character: `--` prints as a dash.
_JOINED = frozenset({"--", "''", ",,", "<<", ">>", "?`", "!`"})
#: Below this pdfLaTeX has the letter in its T1 fonts, but for the few after it.
_LATIN_END = 0x180
_NOT_IN_T1 = frozenset("ĦħĸĿŀŉŦŧſ")
#: What `\href` takes as it stands or with a backslash. The rest is percent-encoded.
_URL_SAFE = "/:?=&%#+,;@!()*'-._"
_URL_ESCAPED = re.compile(r"([%#&_])")


def _is_control(character: str) -> bool:
    return ord(character) < 0x20 or 0x7F <= ord(character) < 0xA0


def escape(text: str) -> str:
    """`text` so LaTeX prints it and reads none of it as a command."""
    out: list[str] = []
    before = ""
    for character in re.sub(r"\s+", " ", text):
        if _is_control(character):
            continue
        if before + character in _JOINED:
            out.append("{}")
        out.append(_ESCAPES.get(character, character))
        before = character
    return "".join(out)


def _outside_latin(text: str) -> tuple[str, ...]:
    """Characters pdfLaTeX's usual fonts do not have, as code points."""
    return tuple(
        f"U+{ord(character):04X}"
        for character in dict.fromkeys(text)
        if character not in _ESCAPES
        and character != LINK_ICON
        and (ord(character) >= _LATIN_END or character in _NOT_IN_T1)
    )


def _href(url: str) -> str:
    # `quote` leaves "~" alone, and to LaTeX it is a space.
    return _URL_ESCAPED.sub(r"\\\1", quote(url, safe=_URL_SAFE).replace("~", "%7E"))


_BLOCKS = frozenset({"h1", "h2", "p", "li", "div"})


class _Body(HTMLParser):
    """The résumé body, tag by tag, as LaTeX. It knows what `assemble_html` writes."""

    def __init__(self, style: ResumeStyle) -> None:
        super().__init__(convert_charrefs=True)
        self.lines: list[str] = []
        self._block: list[str] = []
        self._closers: list[str] = []
        self._kind = ""
        self._is_plain_list = False
        mark = "|" if style.plain else r"\textperiodcentered{}"
        self._separator = f" {mark} "
        # Between contact details: the same mark, gone where the line ends at it.
        self._contact_break = rf"\contactsep{{{mark}}}"
        self._before_date = r"\hfill " if style.dates_flush_right else self._separator

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {name: value or "" for name, value in attrs}
        kind = values.get("class", "")
        if tag == "ul":
            self._is_plain_list = kind == "plain"
            if not self._is_plain_list:
                self.lines.append(r"\begin{itemize}")
        elif tag in _BLOCKS:
            self._block, self._kind = [], kind
        elif tag == "a":
            self._open(rf"\href{{{_href(values.get('href', ''))}}}{{", "}")
        elif tag == "strong" or kind in ("entry-name", "project-name"):
            self._open(r"\textbf{", "}")
        elif tag == "span":
            before = {"entry-date": self._before_date, "entry-location": self._separator}
            self._open(before.get(kind, ""), "")

    def _open(self, opener: str, closer: str) -> None:
        self._block.append(opener)
        self._closers.append(closer)

    def handle_endtag(self, tag: str) -> None:
        if tag in ("a", "strong", "span"):
            self._block.append(self._closers.pop())
        elif tag == "ul":
            if not self._is_plain_list:
                self.lines.append(r"\end{itemize}")
        elif tag in _BLOCKS:
            text = "".join(self._block).strip()
            self._block = []
            if text:
                self.lines.append(self._line(tag, text))

    def _line(self, tag: str, text: str) -> str:
        if tag == "h1":
            return rf"\resumename{{{text}}}"
        if tag == "h2":
            return rf"\section*{{{text}}}"
        if tag == "li" and not self._is_plain_list:
            return rf"\item {text}"
        if self._kind == "contact":
            items = [rf"\mbox{{{item}}}" for item in text.split(self._separator)]
            return rf"\contactline{{{self._contact_break.join(items)}}}"
        if self._kind == "entry":
            return rf"\entryline{{{text}}}"
        if self._kind == "entry-meta":
            return rf"{{\itshape {text}\par}}"
        return rf"{text}\par"

    def handle_data(self, data: str) -> None:
        self._block.append(escape(data.replace(f"{LINK_ICON} ", "")))


_DOCUMENT = Template(
    r"""% Written by JobRunner and not compiled there: check the PDF you make from it.
$note\documentclass[10pt,letterpaper]{article}
\usepackage{iftex}
\ifPDFTeX
  \usepackage{cmap}
  \usepackage[T1]{fontenc}
  \usepackage[utf8]{inputenc}
  \usepackage{textcomp}
  \usepackage{lmodern}
\else
  \usepackage{fontspec}
\fi
\usepackage[$margins]{geometry}
\usepackage{titlesec}
\usepackage{xcolor}
\definecolor{accent}{RGB}{38,92,153}
\usepackage[$links]{hyperref}
\pagestyle{empty}
\setlength{\parindent}{0pt}
\setlength{\parskip}{0pt}
\renewenvironment{itemize}{\begin{list}{\textbullet}{%
  \setlength{\leftmargin}{11pt}\setlength{\labelwidth}{6pt}\setlength{\labelsep}{5pt}%
  \setlength{\topsep}{1pt}\setlength{\partopsep}{0pt}\setlength{\parsep}{0pt}%
  \setlength{\itemsep}{${item}pt}}}{\end{list}}
$look
\titlespacing*{\section}{0pt}{${gap}pt}{4pt}
\newcommand{\entryline}[1]{\par\vspace{3pt}#1\par\nopagebreak}
\newcommand{\contactsep}[1]{\discretionary{}{}{\hbox{ #1 }}}
\newcommand{\letterpar}[1]{#1\par\vspace{9pt}}
\begin{document}
\fontsize{${size}pt}{${leading}pt}\selectfont
\raggedright
$body
\end{document}
"""
)


#: What differs between the looks: the font, the name, the contact line and a heading.
_LOOKS: dict[LatexLook, str] = {
    LatexLook.PLAIN: r"""\newcommand{\resumename}[1]{{\LARGE\bfseries #1\par}}
\newcommand{\contactline}[1]{{#1\par}}
\titleformat{\section}{\bfseries}{}{0pt}{$case}[\titlerule]""",
    LatexLook.BLUE: r"""\renewcommand{\familydefault}{\sfdefault}
\newcommand{\resumename}[1]{{\centering\huge\bfseries\color{accent}#1\par}\vspace{3pt}}
\newcommand{\contactline}[1]{{\centering #1\par}}
\titleformat{\section}{\large\bfseries\color{accent}}{}{0pt}{$case}[\titlerule]""",
}
#: The looks that are the `moderncv` template, with the class's name for the color.
_CV_COLORS = {LatexLook.CV_BLUE: "blue", LatexLook.CV_PLAIN: "black"}
_LINKS = {
    LatexLook.PLAIN: "hidelinks",
    LatexLook.BLUE: "colorlinks=true,urlcolor=accent,linkcolor=accent",
}


def _read(body: str, style: ResumeStyle) -> list[str]:
    reader = _Body(style)
    reader.feed(body)
    reader.close()
    return reader.lines


def _document(
    lines: Sequence[str], said: str, name: str, style: ResumeStyle, look: LatexLook
) -> str:
    """`lines` as a whole LaTeX file. `said` is their text, for the letters a font may lack."""
    beyond = _outside_latin(re.sub(r"\s+", " ", said))
    side = f"{style.margin_in}in"
    top = f"{style.margin_top_bottom_in or style.margin_in}in"
    shared = {
        "note": (
            f"% It has characters pdfLaTeX's fonts lack ({', '.join(beyond)}): in Overleaf choose\n"
            "% XeLaTeX or LuaLaTeX, and set a main font that has them.\n"
            if beyond
            else ""
        ),
        "margins": f"left={side},right={side},top={top},bottom={top}",
        "item": style.item_gap_pt,
        "size": style.body_pt,
        "leading": round(style.body_pt * style.line_height, 2),
        "body": "\n".join(lines),
    }
    # The ATS layout leaves a heading as it is typed.
    case = "" if style.plain else r"\MakeUppercase"
    if color := _CV_COLORS.get(look):
        return CV_DOCUMENT.substitute(shared, color=color, name=escape(name), case=case)
    return _DOCUMENT.substitute(
        shared,
        gap=style.section_gap_pt,
        links=_LINKS[look],
        look=_LOOKS[look].replace("$case", case),
    )


def render_latex(
    resume: ParsedResume,
    projects: Sequence[Project] = (),
    options: AssemblyOptions | None = None,
    look: LatexLook = LatexLook.PLAIN,
) -> str:
    """The LaTeX source of what `options` would print. Not compiled here."""
    opts = options or AssemblyOptions()
    body = assemble_html(resume, list(projects), opts)
    return _document(_read(body, opts.style), body, resume.contact.name or "", opts.style, look)


#: A letter is prose: larger type and wider margins than a résumé's.
LETTER_STYLE = ResumeStyle(body_pt=11.0, line_height=1.3, margin_in=1.0)


def letter_blocks(text: str) -> list[list[str]]:
    """A letter's paragraphs, each as the lines it was written on."""
    blocks = re.split(r"\n\s*\n", text)
    return [lines for block in blocks if (lines := [ln for ln in block.splitlines() if ln.strip()])]


def render_letter(
    text: str,
    contact: Contact,
    look: LatexLook = LatexLook.PLAIN,
    style: ResumeStyle = LETTER_STYLE,
) -> str:
    """A letter as LaTeX: the résumé's name and contact line, then the letter as written."""
    header = assemble_html(ParsedResume(contact=contact), [], AssemblyOptions(phone_first=True))
    paragraphs = [
        rf"\letterpar{{{(chr(92) * 2 + chr(10)).join(escape(line.strip()) for line in block)}}}"
        for block in letter_blocks(text)
    ]
    lines = [*_read(header, style), r"\vspace{18pt}", *paragraphs]
    return _document(lines, f"{header} {text}", contact.name or "", style, look)


__all__ = ["LETTER_STYLE", "escape", "letter_blocks", "render_latex", "render_letter"]

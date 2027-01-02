r"""The `moderncv` CV template of AI Job Search, patched for this app.

The owner asked for it on 2027-01-01. It is the banking style of the
`moderncv` class (LPPL), with fixes taken from `cv/main_example.tex` of
`MadsLorentzen/ai-job-search` (MIT, copyright (c) 2026 Mads Lorentzen and
ai-job-search contributors):

- the name and the headings take the color, which that style leaves black;
- a bullet is a text bullet. The class draws an icon a résumé parser reads as
  an emoji;
- entries fill the line they are on, where its own overran the margin.

Changed for this app: US letter paper, one contact line of plain text in
place of icons, headings in capitals, the sizes and margins of the résumé's
own layout (its page was two A4 sheets), and no address to fill in.
"""

from __future__ import annotations

from string import Template

CV_DOCUMENT = Template(
    r"""% Written by JobRunner and not compiled there: check the PDF you make from it.
% The moderncv banking style, with fixes from MadsLorentzen/ai-job-search (MIT).
$note\documentclass[10pt,letterpaper,sans]{moderncv}
\moderncvstyle{banking}
\moderncvcolor{$color}
\renewcommand*{\familydefault}{\sfdefault}
\usepackage[$margins]{geometry}
% The class wants a name for the file's title. The page prints its own below.
\name{$name}{}
\AtEndPreamble{\hypersetup{colorlinks=true,urlcolor=color1,linkcolor=color1,
  pdfpagemode=UseNone,pdftitle={$name},pdfauthor={$name},pdfsubject={},pdfkeywords={}}}
\renewcommand*{\namefont}{\fontsize{24}{27}\bfseries\upshape}
\renewcommand*{\sectionfont}{\large\bfseries\upshape}
\renewcommand*{\sectionstyle}[1]{{\sectionfont\color{color1}$case{#1}}}
\pagestyle{empty}
\setlength{\parindent}{0pt}
\setlength{\parskip}{0pt}
\renewenvironment{itemize}{\begin{list}{\textcolor{color1}{\rmfamily\textbullet}}{%
  \setlength{\leftmargin}{11pt}\setlength{\labelwidth}{6pt}\setlength{\labelsep}{5pt}%
  \setlength{\topsep}{1pt}\setlength{\partopsep}{0pt}\setlength{\parsep}{0pt}%
  \setlength{\itemsep}{${item}pt}}}{\end{list}}
\newcommand{\resumename}[1]{{\centering\namefont\color{color1}#1\par}\vspace{3pt}}
\newcommand{\contactline}[1]{{\centering #1\par}}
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

__all__ = ["CV_DOCUMENT"]

"""Whether a job site's reader would still find the owner in the finished PDF.

`verify.check_pdf` asks for the terms and figures a revision put in a résumé.
This asks for what an employer needs before any of that: the email, the phone
and every section, read from the text of the file that is sent. Said to the
owner on the review screen; nothing is blocked by it.
"""

from __future__ import annotations

import re

from packages.tailor.layout import LayoutFinding
from packages.tailor.parse import ParsedResume, ParseError, extract_text, parse_text
from packages.tailor.verify import _GARBLED


def readback_findings(pdf: bytes, resume: ParsedResume) -> list[LayoutFinding]:
    """Findings about what a reader would lose from this PDF."""
    try:
        text = extract_text(pdf, "resume.pdf")
    except ParseError:
        return [LayoutFinding(code="no_text", page=1, detail="The file has no readable text.")]

    findings: list[LayoutFinding] = []

    if any(mark in text for mark in _GARBLED):
        findings.append(
            LayoutFinding(code="text_garbled", page=1, detail="The text has unreadable characters.")
        )

    if resume.contact.email:
        email_lower = resume.contact.email.lower()
        email_in_text = re.sub(r"\s+", "", email_lower) in re.sub(r"\s+", "", text.lower())
        if not email_in_text:
            findings.append(
                LayoutFinding(
                    code="contact_unread",
                    page=1,
                    detail="The email address is not readable in the file.",
                )
            )

    if resume.contact.phone:
        phone_digits = re.sub(r"\D", "", resume.contact.phone)
        text_digits = re.sub(r"\D", "", text)
        if phone_digits and phone_digits not in text_digits:
            findings.append(
                LayoutFinding(
                    code="contact_unread",
                    page=1,
                    detail="The phone number is not readable in the file.",
                )
            )

    reread = parse_text(text)
    for section_name, lines in resume.sections.items():
        if not lines:
            continue
        if section_name not in reread.sections:
            findings.append(
                LayoutFinding(
                    code="section_unread",
                    page=1,
                    detail=f"The {section_name} section is not readable in the file.",
                )
            )

    return findings


__all__ = ["readback_findings"]

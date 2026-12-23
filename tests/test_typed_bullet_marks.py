"""A résumé saved as plain text types its own list marks. Print one, not two."""

from __future__ import annotations

import io

import pytest
from docx import Document
from pypdf import PdfReader

from packages.tailor.assemble import assemble_pdf
from packages.tailor.bullets import without_mark
from packages.tailor.docx_export import render_docx
from packages.tailor.parse import parse_text
from packages.tailor.verify import check_pdf

BULLET = "Built a parcel scanner in Python."
ENTRY = "Platform Engineer, Northwind Freight  Jan 2023 - May 2025"
MARKS = ("-", "*", "•", "●", "◦", "‣", "▪", "·", "–", "—")


@pytest.mark.parametrize("mark", MARKS)
def test_a_typed_mark_is_not_printed_beside_the_documents_own(mark: str) -> None:
    resume = parse_text(f"Wren Fixture\nwren@example.com\n\nExperience\n{ENTRY}\n{mark} {BULLET}\n")

    pdf = assemble_pdf(resume)
    printed = PdfReader(io.BytesIO(pdf)).pages[0].extract_text()
    word = [p.text for p in Document(io.BytesIO(render_docx(resume))).paragraphs]

    assert BULLET in printed and f"{mark} {BULLET}" not in printed.replace("• " + BULLET, BULLET)
    assert BULLET in word
    assert check_pdf(pdf, resume).ok


@pytest.mark.parametrize("line", ["-40% batch time after the rewrite", "A - B testing", BULLET])
def test_a_line_that_types_no_mark_is_left_alone(line: str) -> None:
    assert without_mark(line) == line


def test_a_certificate_keeps_a_first_character_that_is_not_a_mark() -> None:
    names = ["*nix Administration", "- Cloud Practitioner"]
    resume = parse_text("Wren Fixture\n\nCertifications\n" + "\n".join(names) + "\n")

    printed = PdfReader(io.BytesIO(assemble_pdf(resume))).pages[0].extract_text()
    assert "*nix Administration" in printed
    assert "Cloud Practitioner" in printed and "- Cloud" not in printed

"""Owner-sourced facts and the only fields a proposed bullet may supply.

IDs refer to source positions, before any project reordering or page fitting.
A model cannot supply a company, dates, title, source text or linked evidence
in a TailoredBullet. Rebuild the ledger from the chosen base for every result.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Annotated, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from packages.tailor.bullets import LineKind, classify, tailorable_sections
from packages.tailor.guard import SourceCorpus
from packages.tailor.parse import ParsedResume
from packages.tailor.summary import summary_of

_Identifier = Annotated[str, Field(pattern=r"^\S+$")]


class _Frozen(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class FactEntry(_Frozen):
    fact_id: _Identifier
    role_id: _Identifier
    text: str = Field(pattern=r"\S")
    # Approved structured repository data for this source line only.
    evidence: str = ""


class ProfileLedger(_Frozen):
    facts: tuple[FactEntry, ...]

    @model_validator(mode="after")
    def unique_ids(self) -> Self:
        if len({fact.fact_id for fact in self.facts}) != len(self.facts):
            raise ValueError("Source fact IDs must be unique")
        return self


class TailoredBullet(_Frozen):
    role_id: _Identifier
    source_fact_ids: tuple[_Identifier, ...]
    text: str = Field(pattern=r"\S")


Fact = FactEntry
Ledger = ProfileLedger


def build_ledger(parsed: ParsedResume, *, linked: Mapping[str, str] | None = None) -> ProfileLedger:
    """Index the exact lines publish.apply_rewrites consumes, in that order."""
    facts: list[FactEntry] = []
    evidence: dict[int, str] = {}
    if linked:
        # A CorpusItem can span multiple lines with typed bullet marks.
        # Locate by position, never by text shared between two projects.
        corpus = SourceCorpus.from_resume(parsed, linked=linked)
        position = 0
        for item in corpus.items:
            if item.section == "projects":
                for _ in item.text.split("\n"):
                    evidence[position] = item.usable_evidence_text
                    position += 1

    for section in tailorable_sections(parsed):
        role = ""
        for index, line in enumerate(parsed.section(section)):
            ref = f"{section}:{index}"
            kind = classify(line)
            if kind == LineKind.ENTRY and line.strip():
                role = ref
            if kind == LineKind.BULLET:
                facts.append(
                    FactEntry(
                        fact_id=ref,
                        role_id=role or ref,
                        text=line,
                        evidence=evidence.get(index, "") if section == "projects" else "",
                    )
                )
    if summary := summary_of(parsed):
        facts.append(FactEntry(fact_id="summary:0", role_id="summary", text=summary))
    return ProfileLedger(facts=tuple(facts))

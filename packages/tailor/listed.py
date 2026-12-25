"""A product only the Skills section lists says nothing about one project.

§2.1 lets a rewrite use what a shared section backs, so "Snowflake" in Skills
could go on any line. On ten real postings it went onto two projects, and
neither had used it. Owner, 2026-12-24: a
product may be added to a project's or a job's line only when that entry, or
the repository linked to it, names it. "Machine learning" and "REST" are
fields and ways of working, and stay as they were (`skill_vocab.GENERAL`).
"""

from __future__ import annotations

import re

from packages.matching.skill_vocab import GENERAL, find_skills, normalize_skill
from packages.tailor.aliases import equivalents, phrase_groups
from packages.tailor.guard import CorpusItem, SourceCorpus, _index, normalize, singular
from packages.tailor.names import written_as_names
from packages.tailor.scope import content_words


def entry_text(corpus: SourceCorpus, scope: CorpusItem) -> str:
    """Every line of the entry `scope` is part of, and what its repository shows."""
    items = [
        item
        for item in corpus.items
        if item is scope
        or (scope.entry and (item.section, item.entry) == (scope.section, scope.entry))
    ]
    shown = [item.usable_evidence_text for item in items]
    return "\n".join([item.text for item in items] + [text for text in shown if text])


def is_only_listed(name: str, corpus: SourceCorpus, scope: CorpusItem | None) -> bool:
    """Whether `name` is a known product that the line's own entry never names."""
    if scope is None or not scope.entry:
        return False
    whole = normalize_skill(name)
    products = {skill.key for skill in find_skills(name)} | ({whole} if whole else set())
    products -= GENERAL
    if not products:
        return False
    return not products <= {skill.key for skill in find_skills(entry_text(corpus, scope))}


def unknown_products(
    original: str, candidate: str, corpus: SourceCorpus, scope: CorpusItem | None
) -> tuple[str, ...]:
    """Names the candidate adds that the résumé lists, its entry does not, and no list knows.

    Told by how it is written: a capital inside the line. Letters alone in
    capitals ("ETL", "AI") are as often a field as a product, and are left to
    the other checks.
    """
    if scope is None or not scope.entry:
        return ()
    known = {
        word
        for skill in find_skills(candidate)
        if (found := skill.pattern.search(candidate))
        for word in content_words(found.group(0))
    }
    source = f"{original}\n{entry_text(corpus, scope)}"
    said = _index(source)
    normalized_source = f" {normalize(source)} "
    # A supported alias is one name. Skip its components only within
    # that spelling, so the same words in other products are still checked.
    for phrase, forms in phrase_groups():
        if any(f" {normalize(form)} " in normalized_source for form in forms):
            spelling = r"\s+".join(re.escape(word) for word in phrase.split())
            candidate = re.sub(
                rf"(?<!\w){spelling}(?!\w)",
                lambda match: match.group().lower(),
                candidate,
                flags=re.IGNORECASE,
            )
    return tuple(
        name
        for name in written_as_names(candidate)
        if name.lower() not in known
        and not name.isupper()
        and normalize(name) in corpus.technologies
        and not {normalize(name), singular(normalize(name))} & said
        and not equivalents(normalize(name)) & said
    )

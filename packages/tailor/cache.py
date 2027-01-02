"""Reuse a tailored résumé instead of paying for it twice.

CLAUDE.md §15 recorded this gap and predicted when it would matter: "Every
apply re-tailors from scratch. Harmless today because tailoring is cheap and
local; it becomes a cost the moment a remote provider is used for it." That
moment has arrived — `LLM_PROVIDER=gemini` with a key set, and the audit trail
holds 308 uploads totalling 1,005,518 characters. On 2026-08-21 it recorded 204
uploads against a ceiling of 200, and §7 has the quota *refuse* rather than
downgrade, so re-tailoring does not merely cost money: past the ceiling it
stops tailoring working at all.

The cost that matters most is not the money. Every re-tailor re-uploads résumé
text to a third party, and §2.8 permits that upload while asking that it be
auditable and minimal. A cache hit sends nothing.

## The key is the whole design

A cache keyed on too little is worse than no cache: it serves a résumé tailored
for a different posting, or one written by a prompt that has since been
rewritten, and nothing looks wrong. So the key covers everything that changes
the output —

- **the source résumé**, by id — different base, different bullets;
- **the posting**, by `content_hash`, which `posting_hash` computes over
  external id, title, location and description, so an edited description is a
  different key;
- **the prompts**, by digest: the first request's and the second try's, in the
  versions the guard switch selects — editing one invalidates every entry
  written under it without anyone remembering to. The summary's and the
  project order's are there only while their setting is on;
- **the projects attached**, by ordered id — `project_selection.py` chooses
  these per posting, and a GitHub sync that adds a repository changes the
  document;
- **the provider and model**, because the same inputs through a different model
  are not the same résumé.

Anything omitted here becomes a wrong answer served confidently. Anything added
that does not affect output only costs a miss, which is why the key leans
toward over-specifying.
"""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Sequence
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from packages.core.config import get_settings
from packages.core.enums import ResumeLayout, TailorMode
from packages.core.models import Project, Resume
from packages.llm.prompts import (
    TAILOR_PROJECT_ORDER_SYSTEM,
    TAILOR_REPAIR_SYSTEM,
    TAILOR_SECOND_OPINION,
    TAILOR_SUMMARY_SYSTEM,
    TAILOR_SYSTEM,
    TAILOR_TARGETED_SYSTEM,
    TAILOR_UNGUARDED_REPAIR_SYSTEM,
    TAILOR_UNGUARDED_SYSTEM,
)
from packages.tailor import ats, guard_switch, pdf_style, practices
from packages.tailor.second_opinion import gives_opinions

#: Separator that cannot occur in an id, a hash, or a model name, so two
#: different component lists cannot flatten to the same string.
_SEP = "\x1f"

# Earlier output may drop facts stated only inside a bullet, or turn work in
# progress into "developed" or "implemented" (2026-10-25). Keep it available
# for review, but require both tailoring modes to pass the current guard.
# Saved requirement coverage also changes project order; an unordered key from
# before this ranking must not serve a PDF in the previous order.
TAILORING_REVISION = "verified-facts-v7"
#: In the key of a tailoring vetted with the fabrication guard off, so it is
#: never served once the guard is back on. Absent while it enforces, which
#: keeps every key from before the switch existed.
GUARD_OFF_MARKER = "fabrication-guard-off"
#: In the key of a tailoring set in the compact layout, which leaves projects
#: and Skills rows off the stored résumé to fit one page. A document set in
#: the template is not served once compact is on, or the reverse. Absent in
#: the standard layout, which keeps every key from before compact existed.
COMPACT_LAYOUT_MARKER = "layout-compact"
#: The same for the ATS layout.
ATS_LAYOUT_MARKER = "layout-ats"
_LAYOUT_MARKERS = {
    ResumeLayout.COMPACT: COMPACT_LAYOUT_MARKER,
    ResumeLayout.ATS: ATS_LAYOUT_MARKER,
}
#: In the key of a tailoring made in a LaTeX look (`pdf_style.py`), with the
#: look's name. Absent in the standard style, which keeps every older key.
PDF_STYLE_MARKER = "pdf-style-"
#: In the key of a tailoring whose summary was rewritten for the posting
#: (`TAILOR_SUMMARY`), with its prompt's digest. Absent while it is off, which
#: keeps every older key.
SUMMARY_MARKER = "summary-tailored"
#: The same for a résumé whose projects were ordered (`TAILOR_PROJECT_ORDER`).
PROJECT_ORDER_MARKER = "projects-ordered"


def tailoring_key(
    *,
    source_resume_id: uuid.UUID,
    content_hash: str | None,
    projects: list[Project] | None,
    provider: str,
    model: str | None,
    mode: str = "rewrite",
    evidence: str = "",
    rewrites_only: bool = False,
) -> str | None:
    """The cache key for one tailoring, or None when it must not be cached.

    Takes the hash rather than a posting on purpose. Two different things in
    this codebase are called `posting`: the `Posting` row, which has a
    `content_hash`, and `ats.base.ParsedPosting`, which the adapter reads off
    the page and which has no such field. A parameter typed for one silently
    accepts the other at runtime — asking for the hash makes the caller resolve
    that question where it can be answered.

    None rather than a fabricated key when there is no hash: it is what makes
    two postings the same posting, and without it the only honest options are
    to key on something weaker or not to cache. Guessing serves one posting's
    résumé for another.

    `evidence` is `evidence.evidence_digest` of the repositories linked to the
    résumé's projects: a link changes what a rewrite may say. Empty leaves the
    key exactly as it was before links existed.

    `rewrites_only` is for a caller that never asks for a summary or a project
    order, whatever the settings say: its document is the one those settings
    would give while off, and is keyed as that.
    """
    content_hash = (content_hash or "").strip()
    if not content_hash:
        return None

    settings = get_settings()
    layout_marker = _LAYOUT_MARKERS.get(settings.resume_layout)
    project_ids = [str(project.id) for project in (projects or [])]
    # A targeted document must never be served as an ordinary one, or the
    # reverse, so the two modes are written under different prompts and the
    # targeted key carries the mode and the practices table: a row there
    # decides what may be written, and a document written without it has to
    # miss.
    if TailorMode(mode) is TailorMode.TARGETED:
        policy = [
            TAILOR_TARGETED_SYSTEM.digest,
            practices.practices_digest(),
            TailorMode.TARGETED,
            # `targeted.classify` sorts `ats.requirement_terms`: a different
            # list is a different plan for the same posting and résumé.
            ats.TERMS_REVISION,
        ]
    elif guard_switch.is_on():
        policy = [TAILOR_SYSTEM.digest, TAILOR_REPAIR_SYSTEM.digest]
        if gives_opinions(provider, model):
            policy = [*policy, TAILOR_SECOND_OPINION.digest]
    else:
        policy = [TAILOR_UNGUARDED_SYSTEM.digest, TAILOR_UNGUARDED_REPAIR_SYSTEM.digest]
    material = _SEP.join(
        [
            str(source_resume_id),
            content_hash,
            *policy,
            TAILORING_REVISION,
            provider,
            model or "",
            ",".join(project_ids),
            *([evidence] if evidence else []),
            *([] if guard_switch.is_on() else [GUARD_OFF_MARKER]),
            *([layout_marker] if layout_marker else []),
            *([f"{PDF_STYLE_MARKER}{look}"] if (look := pdf_style.chosen().look) else []),
            *(
                [SUMMARY_MARKER, TAILOR_SUMMARY_SYSTEM.digest]
                if settings.tailor_summary and not rewrites_only
                else []
            ),
            *(
                [PROJECT_ORDER_MARKER, TAILOR_PROJECT_ORDER_SYSTEM.digest]
                if settings.tailor_project_order and not rewrites_only
                else []
            ),
        ]
    )
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


#: The key a published résumé's stored JSON carries its tailoring mode under.
MODE_STAMP = "tailor_mode"
UNVERIFIED_STAMP = "tailor_unverified"
#: What the project order did (`project_order.py`). Beside the mode, so that a
#: run which reuses the document can tell what the run that wrote it did.
ORDER_STAMP = "tailor_project_order"


def order_stamp(titles: Sequence[str], note: str | None) -> dict[str, Any]:
    """The entry to store for a résumé's project order. Nothing when none was made or refused."""
    if not titles and note is None:
        return {}
    return {ORDER_STAMP: {"project_order": list(titles), "project_order_note": note}}


def order_told(resume: Resume) -> dict[str, Any]:
    """The review payload's project-order fields, off a stored résumé. Empty when it has none."""
    return dict((resume.parsed_json or {}).get(ORDER_STAMP) or {})


def mode_of(resume: Resume) -> TailorMode:
    """The mode a stored résumé was tailored under.

    A row written before there were two modes has no stamp, and it was a
    rewrite.
    """
    stamp = (resume.parsed_json or {}).get(MODE_STAMP)
    return TailorMode(stamp) if stamp in set(TailorMode) else TailorMode.REWRITE


async def find_cached(
    session: AsyncSession, *, candidate_id: uuid.UUID, key: str | None
) -> Resume | None:
    """A résumé already tailored for exactly this, if one exists.

    Scoped to the candidate as well as the key. The key already contains the
    source résumé's id, so a collision across people is not reachable — but a
    cache that reads another candidate's rows is the kind of thing that should
    be impossible by construction rather than by argument, and §1 has one owner
    only because that is today's shape, not a guarantee.

    Newest first: a re-render after a template change writes a second row with
    the same key, and the later one is the one that matches what would be
    produced now.
    """
    if key is None:
        return None
    return (
        await session.scalars(
            select(Resume)
            .where(
                Resume.candidate_id == candidate_id,
                Resume.tailored_key == key,
            )
            .order_by(Resume.created_at.desc())
            .limit(1)
        )
    ).first()

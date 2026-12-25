"""What a hard filter's refusal depends on, so a recorded refusal can expire with it.

`score_and_store` records a `MatchCheck` when a hard filter refuses a posting, and
`postings_needing_scoring` passes over a posting whose check still holds. A check
holds while three things are as they were:

- the profile fields and setting the filters read (`FILTER_INPUTS`,
  `search_remote_outside_california`), and the seniority actually applied;
- the filters' own code: the source of every module they reach (`FILTER_MODULES`),
  so a new place in `locality.py`'s lists reaches the postings it refused;
- the posting: its `content_hash`, and the location columns compared beside it.

Each of the first two is folded into one digest. Without the expiry the jam this
fixes would face the other way: edit a profile field, flip the area setting, or
let a description arrive, and a posting stays refused under a reading nobody holds.
"""

from __future__ import annotations

from hashlib import sha256
from pathlib import Path

from packages.core.config import get_settings
from packages.core.models import Profile

#: Bumped when what the digest covers changes, not when the filters do.
DIGEST_VERSION = "1"

#: Every `profile.<field>` that `filters.py` reads. A source scan holds this to the
#: file (`tests/test_scoring_backlog.py`), so a filter on a new field cannot be
#: left out and keep postings refused after that field is edited.
FILTER_INPUTS = (
    "location",
    "needs_sponsorship",
    "citizenship_status",
    "target_seniority",
    "max_required_experience_years",
)

#: Every `packages.matching` module the hard filters reach, `filters.py` included.
#: Held to the imports by a test, for the same reason.
FILTER_MODULES = (
    "filters",
    "eligibility",
    "experience",
    "locality",
    "location_fields",
    "loosen",
    "pattern_set",
    "us_mentions",
)

_MATCHING = Path(__file__).parent


def _source_digest() -> str:
    digest = sha256()
    for name in FILTER_MODULES:
        digest.update(name.encode())
        digest.update((_MATCHING / f"{name}.py").read_bytes())
    return digest.hexdigest()


#: The filters' code as this process loaded it. Read once: an edit takes effect,
#: like the code itself, when the process restarts.
_SOURCE_DIGEST = _source_digest()


def filters_digest(profile: Profile, *, target_seniority: str | None = None) -> str:
    """What the hard filters decide by, for `profile`, as one sha256.

    `target_seniority` is the override `apply_filters` takes; without one the
    profile's own rung applies, as it does there.
    """
    values = {name: getattr(profile, name) for name in FILTER_INPUTS}
    if target_seniority is not None:
        values["target_seniority"] = target_seniority
    parts = [
        DIGEST_VERSION,
        _SOURCE_DIGEST,
        *(f"{name}={values[name]!r}" for name in FILTER_INPUTS),
        f"remote_outside_california={get_settings().search_remote_outside_california!r}",
        f"unstated_location={get_settings().search_unstated_location!r}",
    ]
    return sha256("\x1f".join(parts).encode()).hexdigest()

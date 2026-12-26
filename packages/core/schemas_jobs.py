"""API shapes for a posting's sources and version history."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

from pydantic import AfterValidator, BaseModel, BeforeValidator, Field, StringConstraints

_PRIVATE_SUFFIXES = (".localhost", ".local", ".internal")


def _cleaned(value: object) -> object:
    """Trimmed before the length is checked, without NUL, which PostgreSQL text cannot hold."""
    return value.replace("\x00", "").strip() if isinstance(value, str) else value


def _web_link(value: str) -> str:
    """A public http(s) address. Checked by reading it; it is never opened."""
    problem = "enter a full web address that starts with http:// or https://"
    if any(char.isspace() or not char.isprintable() or char == "\\" for char in value):
        raise ValueError(problem)
    try:
        parts = urlsplit(value)
        host = (parts.hostname or "").rstrip(".")
        _ = parts.port  # raises ValueError when it is not a number
    except ValueError:
        raise ValueError(problem) from None
    ending = host.rpartition(".")[2]
    if (
        parts.scheme not in {"http", "https"}
        or parts.username is not None
        or "." not in host
        or not (ending.isalpha() or ending.startswith("xn--"))
        or host.endswith(_PRIVATE_SUFFIXES)
    ):
        raise ValueError(problem)
    return value


def _required(max_length: int) -> StringConstraints:
    return StringConstraints(min_length=1, max_length=max_length)


class ManualPostingIn(BaseModel):
    """A job the owner typed in."""

    title: Annotated[str, BeforeValidator(_cleaned), _required(300)]
    company: Annotated[str, BeforeValidator(_cleaned), _required(200)]
    location: Annotated[str, BeforeValidator(_cleaned), _required(300)]
    url: Annotated[str, BeforeValidator(_cleaned), _required(2048), AfterValidator(_web_link)]
    description: Annotated[str, BeforeValidator(_cleaned), _required(100_000)]


ManualDisposition = Literal["created", "filled", "same_link", "same_text"]


class ManualPostingOut(BaseModel):
    posting_id: uuid.UUID
    #: The stored title, which is not the typed one when the job was already here.
    title: str | None
    disposition: ManualDisposition
    closed: bool
    in_search_area: bool
    #: Why the search area leaves it out of the feed; None when it does not.
    outside_reason: str | None
    message: str


class VersionChangeOut(BaseModel):
    field: str
    before: Any = None
    after: Any = None


class PostingVersionOut(BaseModel):
    version: int
    captured_at: datetime
    pay: str
    #: Changes from the previous version. Empty for the first.
    changes: list[VersionChangeOut] = Field(default_factory=list)


class PostingSourceOut(BaseModel):
    """One listing of the requisition — every one kept, none hidden."""

    posting_id: uuid.UUID
    url: str
    ats_type: str | None
    source: str
    title: str | None
    location: str | None
    closed: bool
    #: Match decisions recorded on this listing, by any profile.
    decisions: list[str] = Field(default_factory=list)
    #: Statuses of applications made through this listing.
    application_statuses: list[str] = Field(default_factory=list)
    #: Why the grouping attached it, when it was attached rather than the first.
    evidence: str | None = None
    #: The same post under another link (`PostingCopy`): not a posting of its
    #: own, so `posting_id` is the one it is a copy of, and it cannot be split.
    is_copy: bool = False


class PostingHistoryOut(BaseModel):
    posting_id: uuid.UUID
    title: str | None
    #: The company the owner typed when adding the job by hand; None otherwise.
    company: str | None = None
    canonical_job_id: uuid.UUID | None
    #: The owner split this listing out; it will not be grouped again.
    locked: bool
    #: When its board last listed it. None when no board was ever read for it.
    last_seen_at: datetime | None = None
    sources: list[PostingSourceOut]
    versions: list[PostingVersionOut]


__all__ = [
    "ManualDisposition",
    "ManualPostingIn",
    "ManualPostingOut",
    "PostingHistoryOut",
    "PostingSourceOut",
    "PostingVersionOut",
    "VersionChangeOut",
]

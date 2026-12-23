"""File citations captured during the existing linked-project technology sync."""

from __future__ import annotations

import os
import uuid
from datetime import UTC, datetime
from tempfile import NamedTemporaryFile

from pydantic import BaseModel, TypeAdapter, ValidationError

from packages.core.storage import get_storage


class TechnologyEvidence(BaseModel):
    technology: str
    path: str
    line: int | None = None
    excerpt: str


_EVIDENCE = TypeAdapter(list[TechnologyEvidence])


def _key(project_id: uuid.UUID, pushed_at: datetime | None) -> str:
    stamp = (
        pushed_at.astimezone(UTC).strftime("%Y%m%dT%H%M%S%f")
        if pushed_at is not None
        else "unknown"
    )
    return f"github-technology-evidence/{project_id}/{stamp}.json"


def write_technology_evidence(
    project_id: uuid.UUID,
    pushed_at: datetime | None,
    citations: list[TechnologyEvidence],
) -> None:
    target = get_storage().path_for(_key(project_id, pushed_at))
    target.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=target.parent, delete=False) as temporary:
        try:
            temporary.write(_EVIDENCE.dump_json(citations))
            temporary.flush()
            os.replace(temporary.name, target)
        finally:
            if os.path.exists(temporary.name):
                os.unlink(temporary.name)


def read_technology_evidence(
    project_id: uuid.UUID,
    pushed_at: datetime | None,
) -> list[TechnologyEvidence]:
    try:
        data = get_storage().get(_key(project_id, pushed_at))
    except FileNotFoundError:
        return []
    try:
        return _EVIDENCE.validate_json(data)
    except ValidationError:
        return []

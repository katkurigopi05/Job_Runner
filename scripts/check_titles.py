"""Queue pending IT titles for review, or merge completed verdicts."""

from __future__ import annotations

import argparse
import asyncio
import fcntl
import json
import re
from datetime import UTC, datetime
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Annotated

from pydantic import BaseModel, StrictBool, StringConstraints, TypeAdapter

from packages.core import db as core_db
from packages.matching.chunk_vectors import OWNER_AREA, TitleFilter, pending
from packages.matching.it_titles import is_it_role
from packages.matching.title_watch import key, reason_to_read

TITLE_CHECKS = Path("storage/title_checks")
_Key = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]
_Why = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
#: Where a posting starts on the work itself, the plainest heading first. Most
#: open with the company's own story.
_DUTIES = tuple(
    re.compile(rf"(?:{heading})[\s:*#–—-]*", re.I)
    for heading in (
        r"\bwhat\s+you(?:['’]ll|\s+will)\s+(?:be\s+)?do(?:ing)?\b",
        r"\b(?:key |primary |essential |job )?(?:responsibilities|duties)\b(?=\s*[:\n*#])",
        r"\b(?:about|in) (?:the|this) (?:role|position|job)\b|\bthe role\b(?=\s*[:\n*#])",
        r"\b(?:job|position|role) (?:summary|overview|description)\b",
        r"\byou(?:['’]ll|\s+will)\b",
    )
)


class Decision(BaseModel):
    for_us: StrictBool
    why: _Why


class _Filled(Decision):
    key: _Key


_FILLED = TypeAdapter(list[_Filled])
_DECISIONS = TypeAdapter(dict[_Key, Decision])


def _load_decisions() -> dict[str, Decision]:
    try:
        content = (TITLE_CHECKS / "decisions.json").read_bytes()
    except FileNotFoundError:
        return {}
    return _DECISIONS.validate_json(content)


def title_filter() -> TitleFilter:
    decisions = _load_decisions()

    def verdict(title: str | None, description: str | None) -> bool | None:
        saved = decisions.get(key(title, description))
        if saved is not None:
            return saved.for_us
        if reason_to_read(title, description) is not None:
            return None
        return is_it_role(title)

    return verdict


def _write_json(path: Path, data: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", delete=False) as handle:
        temp = Path(handle.name)
        try:
            json.dump(data, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.close()
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)


def _merge(path: Path) -> int:
    filled = _FILLED.validate_json(path.read_bytes())
    updates = {row.key: row.model_dump(exclude={"key"}) for row in filled}
    if len(updates) != len(filled):
        raise ValueError("the filled file contains duplicate keys")
    TITLE_CHECKS.mkdir(parents=True, exist_ok=True)
    with (TITLE_CHECKS / ".decisions.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        decisions = {entry: verdict.model_dump() for entry, verdict in _load_decisions().items()}
        decisions.update(updates)
        _write_json(TITLE_CHECKS / "decisions.json", decisions)
    return len(updates)


def _extract(description: str | None) -> str:
    body = description or ""
    heading = next((found for pattern in _DUTIES if (found := pattern.search(body))), None)
    return (body[heading.end() :] if heading else body).lstrip()[:700]


async def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--decide", type=Path, help="merge verdicts from a completed review file")
    args = parser.parse_args(argv)
    try:
        if args.decide is not None:
            print(f"merged {_merge(args.decide):,} title verdicts")
            return
        gate = title_filter()
    except (OSError, ValueError) as error:
        parser.exit(1, f"Title checks: {error}\n")

    async with core_db.get_sessionmaker()() as session:
        _, report = await pending(session, scope=OWNER_AREA, title_filter=gate)
        await session.rollback()
    rows = [
        {
            "key": key(title, description),
            "title": title,
            "reason": reason_to_read(title, description),
            "extract": _extract(description),
            "for_us": None,
            "why": "",
        }
        for title, description in report.needs_review
    ]
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    path = TITLE_CHECKS / f"{stamp}.json"
    _write_json(path, rows)
    print(f"{len(rows):,} postings need reading, {report.postings:,} are ready to export")
    print(f"wrote {path}")


if __name__ == "__main__":
    asyncio.run(main())

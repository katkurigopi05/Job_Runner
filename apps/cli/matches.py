"""`shortlist` and `explain`: the scored feed, and why one posting is where it is."""

from __future__ import annotations

import argparse
from typing import Any

from apps.cli import api
from apps.cli.output import CommandError, Result, bullets

#: The feed's own filters, opened, so a posting they hide can still be explained.
_UNFILTERED: dict[str, Any] = {
    "include_closed": True,
    "us_only": False,
    "remote_outside_california": False,
    "allow_unknown_seniority": True,
    "limit": 1,
}


async def shortlist(args: argparse.Namespace) -> Result:
    # Only what was given: the feed's defaults are the owner's standing choices.
    asked = {
        "limit": args.limit,
        # As the Matches page asks: what is left, not what was applied to.
        "include_applied": False,
        **({"profile_id": (await api.profile(args.profile))["id"]} if args.profile else {}),
        **({"role": args.role} if args.role else {}),
        **({"keywords": args.keywords} if args.keywords else {}),
        **({"undecided_only": True} if args.undecided else {}),
    }
    found = await api.call(api.Route.MATCHES, params=asked)
    lines = [
        f"{rank:>3}. {match['score']:.3f}  {match['title'] or 'untitled'}"
        f"  ({match['location'] or 'location not stated'})\n     {match['posting_id']}"
        for rank, match in enumerate(found, start=1)
    ]
    text = "\n".join(lines) or "Nothing matches. The feed may be empty, or the filters too narrow."
    return Result({"matches": found, "count": len(found)}, text)


def _explained(match: dict[str, Any]) -> str:
    stated = match.get("eligibility") or {}
    pay = match.get("compensation") or {}
    real = match.get("legitimacy") or {}
    lines = [
        f"{match['title'] or 'untitled'}  ({match['location'] or 'location not stated'})",
        match["url"],
        "",
        f"Score {match['score']:.3f}: title {match['title_similarity']:.3f}, "
        f"text {match['body_similarity']:.3f}. It ranks postings and is not a percentage.",
        f"Work authorization: {stated.get('summary') or 'not stated'}",
        f"Pay: {'stated, see --json' if pay else 'not stated'}",
        *([f"Posting check: {real['tier']}"] if real.get("tier") else []),
        *(["This posting is closed."] if match["closed"] else []),
        *bullets("Asked for, and in your profile", match["matched_terms"]),
        *bullets("Asked for, and not in your profile", match["missing_terms"]),
        *bullets("Ruled out by", match["excluded_by"]),
    ]
    return "\n".join(lines)


async def explain(args: argparse.Namespace) -> Result:
    profile = await api.profile(args.profile)
    found = await api.call(
        api.Route.MATCHES,
        params={**_UNFILTERED, "profile_id": profile["id"], "posting_id": str(args.posting)},
    )
    if not found:
        raise CommandError(
            f"There is no score for posting {args.posting} under profile {profile['label']}. "
            "It may not be scored yet, or the id may be wrong."
        )
    return Result(found[0], _explained(found[0]))

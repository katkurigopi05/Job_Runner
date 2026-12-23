"""`plan` and `propose`: what to lead with, and one line reworded. Neither saves."""

from __future__ import annotations

import argparse
import sys
from typing import Any

from apps.cli import api
from apps.cli.output import CommandError, ExitCode, Result, bullets

#: `RoleTrack` and the two limits of the API's request, written here because
#: importing them loads the whole tailoring package. `tests/test_cli.py`
#: compares them.
TRACKS = ("swe", "fullstack", "data_ml", "ai_agentic", "cloud_devops", "fde_harness")
MAX_INSTRUCTION = 300
MAX_DESCRIPTION = 25_000
#: A model call and one repair. A local model can take minutes.
PROPOSE_TIMEOUT_S = 600.0
PREVIEW_TIMEOUT_S = 120.0


async def _draft(args: argparse.Namespace, track: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """What was asked, and the draft it gave. No model and no live lookup."""
    profile = await api.profile(args.profile)
    posting = await api.call(api.Route.DESCRIPTION, posting_id=args.posting)
    description = (posting["description"] or "").strip()
    if not description:
        raise CommandError(f"Posting {args.posting} has no stored text to read.")
    if len(description) > MAX_DESCRIPTION:
        print(f"Only the first {MAX_DESCRIPTION} characters are read.", file=sys.stderr)
    asked = {
        "candidate_id": profile["candidate_id"],
        "profile_id": profile["id"],
        "job_description": description[:MAX_DESCRIPTION],
    }
    switches = dict.fromkeys(("use_model", "editorial", "live_projects", "live_code"), False)
    draft = await api.call(
        api.Route.PREVIEW_DRAFT,
        # As the Studio opens: chosen repositories stand in for the résumé's own Projects.
        json={
            **asked,
            "job_title": posting["title"],
            "role_track": track,
            "replace_source_projects": True,
            **switches,
        },
        timeout=PREVIEW_TIMEOUT_S,
    )
    return asked, draft


def _changeable(draft: dict[str, Any]) -> list[dict[str, str]]:
    return [
        {"line_id": line["line_id"], "text": line["text"]}
        for lines in draft["lines"].values()
        for line in lines
        if line["line_id"]
    ]


def _need(need: dict[str, Any]) -> str:
    wanted = " or ".join([need["term"], *need["or_any"]])
    return f"{wanted} ({'required' if need['required'] else 'preferred'}): {need['status']}"


def _project(project: dict[str, Any]) -> str:
    return f"{project['name']}: {', '.join(project['serves'])}"


async def plan(args: argparse.Namespace) -> Result:
    _, draft = await _draft(args, args.track)
    found = draft["plan"]
    if found is None:
        raise CommandError("The API made no plan for this posting.")
    lines = _changeable(draft)
    text = [
        f"Plan from résumé version {draft['base_version']}. Nothing was changed or sent.",
        f"Kind of role: {found['role'] or 'the title does not name one Jobrunner knows'}",
        *bullets("It asks for", [_need(need) for need in found["top_needs"]]),
        *bullets("Lead with", [f"[{x['line_id']}] {x['text']}" for x in found["lead_with"]]),
        *bullets("Your projects that fit", [_project(p) for p in found["projects"]]),
        *bullets("Not in your résumé", found["gaps"]),
        *bullets("May be questioned", found["concerns"]),
        *bullets("Not stated", found["unknowns"]),
        *bullets("Lines `propose` can change", [f"[{x['line_id']}] {x['text']}" for x in lines]),
    ]
    data = {
        "posting_id": str(args.posting),
        "base_resume_id": draft["base_resume_id"],
        "base_version": draft["base_version"],
        "plan": found,
        "lines": lines,
    }
    return Result(data, "\n".join(text))


async def _destination(agreed: bool) -> str:
    """Where the text would go. Stops unless it stays here or the owner agreed."""
    where = await api.call(api.Route.TAILORING_PROVIDER)
    # Anything but a plain yes counts as leaving this computer.
    stays = where.get("local") is True
    name = ":".join(part for part in (where.get("provider"), where.get("model")) if part)
    name = name or "an unnamed provider"
    if not stays and not agreed:
        raise CommandError(
            f"Nothing was sent. This line, your instruction and the related job terms would go to "
            f"{name}, which is not on this computer. Add --yes to send them.",
            ExitCode.WAITING,
        )
    then = f", then to {where['fallback']} if that fails" if where.get("fallback") else ""
    place = "on this computer" if stays else "not on this computer"
    return f"{name} ({place}){then}"


async def propose(args: argparse.Namespace) -> Result:
    destination = await _destination(args.yes)
    asked, draft = await _draft(args, TRACKS[0])
    current = next((x["text"] for x in _changeable(draft) if x["line_id"] == args.line), None)
    if current is None:
        raise CommandError(
            f"There is no line {args.line} to change. `jobrunner plan {args.posting}` lists them."
        )
    print(f"Sending one line to {destination}.", file=sys.stderr, flush=True)
    found = await api.call(
        api.Route.PROPOSE_LINE,
        json={
            **asked,
            "base_resume_id": draft["base_resume_id"],
            "ask": {
                "line_id": args.line,
                "current": current,
                "instruction": args.instruction,
                "action": "custom",
            },
        },
        timeout=PROPOSE_TIMEOUT_S,
    )
    proposed = found["proposed"]
    text = [
        f"Now:      {found['current']}",
        f"Proposed: {proposed or 'no change'}",
        f"Why:      {found['reason'] or 'no reason given'}",
        f"Sent to:  {', '.join(found['sent_to']) or 'nobody'}",
        "Nothing was saved. Accept a change in the dashboard's résumé studio.",
    ]
    return Result(found, "\n".join(text), ExitCode.DONE if proposed else ExitCode.FAILED)

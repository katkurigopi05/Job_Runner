"""The steps of `make demo-story`. Started by `scripts/demo_application.py`, which
gives it a clean environment and a temporary folder.

The API is the real one on a free port, asked over HTTP as the dashboard asks
it. The worker is the real one, run here one task at a time. `demo_world` says
what is made up.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
from collections.abc import Sequence
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx
import structlog
from sqlalchemy import text

from apps.api.main import app
from apps.worker import apply_job, inbox_job
from apps.worker.apply_job import APPLY_TASK_KIND
from apps.worker.inbox_job import INBOX_TASK_KIND
from apps.worker.rescore_job import RESCORE_TASK_KIND
from apps.worker.run import run_once
from packages.core import network
from packages.core.config import get_settings
from packages.core.db import get_engine, get_sessionmaker
from packages.core.queue import enqueue
from packages.inbox.alias import alias_for
from packages.inbox.imap import StaticMailSource
from packages.inbox.route import InboundEmail
from packages.llm import router as llm_router
from scripts import demo_world as world
from scripts.seed_demo import ORIGINAL, RESUME

OWNER = {"name": "Jordan Chen", "email": "jordan@example.com"}
WORK_AUTH = "Made-up permit, valid until 2031"
WHY = "I like the made-up work Acme does."
ANSWERS = {
    "job_application_answers_attributes_1_boolean_value": "1",
    "job_application_answers_attributes_2_text_value": WHY,
}
INVITATION = (
    "We'd like to invite you to interview for the Senior Backend Engineer role.\n"
    "It is a 45 minute video call about Python and PostgreSQL."
)
#: In the notes and a question, so one search finds anything the session left.
MARKER = "zebrafinch-4471"
COMPANION = "/interview/companion/sessions"

REAL = (
    "the API over HTTP, the worker, the queue, the scoring, the fabrication guard, the PDFs, "
    "the mail reader's rules, the Companion and the database"
)
REAL_FORM = "the form filling in Chromium and the approval check"
MADE_UP = (
    "the owner, the résumé, Acme and its job, the form page (a local copy at a Greenhouse "
    "address, which was never contacted), the model's answers (canned text) and the invitation"
)


class Stopped(RuntimeError):
    """The API refused a call the story needs, so there is nothing more to tell."""


@dataclass(frozen=True)
class Check:
    said: str
    passed: bool


@dataclass(frozen=True)
class Told:
    """One printed step: what happened, and what was checked about it."""

    what: str
    checks: tuple[Check, ...]


@dataclass(frozen=True)
class Stage:
    """What every step works with."""

    api: httpx.AsyncClient
    storage: Path
    #: Each form the company received, and each address the browser asked for.
    received: list[dict[str, str]]
    asked: list[str]

    async def ask(self, method: str, path: str, **sent: Any) -> Any:
        """The API's answer. Any refusal ends the story."""
        response = await self.api.request(method, path, **sent)
        if response.is_error:
            raise Stopped(f"{method} {path} answered {response.status_code}: {response.text}")
        return response.json() if response.content else None


@dataclass(frozen=True)
class Owner:
    candidate_id: str
    profile_id: str
    resume_id: str

    @property
    def person(self) -> dict[str, str]:
        return {"candidate_id": self.candidate_id, "profile_id": self.profile_id}


def tell(number: str, told: Told) -> list[str]:
    """Print one step on one line. Returns the checks that failed."""
    failed = [check.said for check in told.checks if not check.passed]
    passed = [check.said for check in told.checks if check.passed]
    line = f"{number}. {told.what}"
    if passed:
        line += f" Checked: {'; '.join(passed)}."
    if failed:
        line += f" FAILED: {'; '.join(failed)}."
    print(line, flush=True)
    return failed


def same_words(left: str, right: str) -> bool:
    """A form sends line ends its own way, so only the words are compared."""
    return bool(left.split()) and left.split() == right.split()


async def work(kind: str) -> bool:
    """One task of `kind`, as a worker takes it. False when none was waiting."""
    return await run_once(worker_id="demo-worker", only=kind)


async def make_owner(stage: Stage) -> Owner:
    candidate = await stage.ask(
        "POST",
        "/candidates",
        json={**OWNER, "email_mode": "managed", "managed_alias": OWNER["email"]},
    )
    profile = await stage.ask(
        "POST",
        "/profiles",
        json={
            "candidate_id": candidate["id"],
            "label": "backend",
            "phone": "+1-202-555-0142",
            "location": "San Francisco, CA",
            "work_auth": WORK_AUTH,
            "needs_sponsorship": False,
        },
    )
    resume = await stage.ask(
        "POST",
        "/resumes",
        data={"candidate_id": candidate["id"]},
        files={"file": ("resume.txt", RESUME.encode(), "text/plain")},
    )
    await stage.ask(
        "POST", f"/resumes/{resume['id']}/set-base", params={"profile_id": profile["id"]}
    )
    return Owner(candidate["id"], profile["id"], resume["id"])


async def add_job(stage: Stage) -> Told:
    added = await stage.ask(
        "POST",
        "/postings/manual",
        json={
            "title": world.TITLE,
            "company": world.COMPANY,
            "location": world.PLACE,
            "url": world.JOB_URL,
            "description": world.JOB_TEXT,
        },
    )
    return Told(
        f"Added the job by hand: {world.TITLE} at {world.COMPANY}, {world.PLACE}.",
        (
            Check("it was stored as a new job", added["disposition"] == "created"),
            Check("it is inside the search area", added["in_search_area"]),
        ),
    )


async def match_job(stage: Stage) -> Told:
    scored = await work(RESCORE_TASK_KIND)
    feed = await stage.ask("GET", "/matches")
    if len(feed) != 1:
        return Told("Matched the job.", (Check(f"one match, found {len(feed)}", False),))
    found = feed[0]
    has, lacks = found["matched_terms"], found["missing_terms"]
    return Told(
        f"Matched it: score {found['score']:.2f}. The résumé shows {', '.join(has)}; "
        f"it does not show {', '.join(lacks)}.",
        (
            Check("the worker scored it", scored and found["score"] > 0),
            Check(
                "the reasons name skills on the résumé",
                {"python", "fastapi", "postgresql"} <= {term.lower() for term in has},
            ),
            Check(
                "Kubernetes is reported missing", "kubernetes" in {term.lower() for term in lacks}
            ),
        ),
    )


async def tailor(stage: Stage, owner: Owner) -> Told:
    """The Resume Studio's own calls: a draft, two proposed lines, and the save."""
    guard = await stage.ask("GET", "/tailoring/guard")
    draft_of = {
        **owner.person,
        "base_resume_id": owner.resume_id,
        "job_description": world.JOB_TEXT,
        "selected_certification_ids": [],
    }
    draft = await stage.ask("POST", "/resumes/synthesize", json=draft_of)
    lines = {line["text"]: line for held in draft["lines"].values() for line in held}

    async def propose(line: str) -> Any:
        ask = {
            "line_id": lines[line]["line_id"],
            "current": line,
            "action": "custom",
            "instruction": "closer to the job",
        }
        return await stage.ask("POST", "/resumes/synthesize/line", json={**draft_of, "ask": ask})

    fair, invented = await propose(ORIGINAL), await propose(world.PLAIN)
    saved = await stage.ask(
        "POST",
        "/resumes/synthesize/save",
        json={
            **draft_of,
            "contact": draft["contact"],
            "sections": {
                name: [world.REWORDED if line == ORIGINAL else line for line in held]
                for name, held in draft["sections"].items()
            },
            "line_edits": [
                {"line_id": fair["line_id"], "original": ORIGINAL, "tailored": world.REWORDED}
            ],
        },
    )
    resume_id = saved["resume"]["id"]
    words = str(await stage.ask("GET", f"/resumes/{resume_id}/parsed"))
    file = await stage.api.get(f"/resumes/{resume_id}/file")
    return Told(
        "Tailored the résumé with the canned model, guard on: one line was reworded, and one "
        "that added Kubernetes and 2 million users was refused.",
        (
            Check("the guard is on", guard["on"]),
            Check("the backed line was offered", fair["proposed"] == world.REWORDED),
            Check(
                "the invented line was refused",
                invented["proposed"] is None and bool(invented["reason"]),
            ),
            Check(
                "the saved version has the first and not the second",
                world.REWORDED in words and "Kubernetes" not in words,
            ),
            Check("its PDF opens", file.content.startswith(b"%PDF")),
        ),
    )


async def fill(stage: Stage, owner: Owner) -> tuple[str, Told]:
    made = await stage.ask("POST", "/applications", json={**owner.person, "url": world.JOB_URL})
    await work(APPLY_TASK_KIND)
    parked = await stage.ask("GET", f"/applications/{made['id']}")
    review = parked["review"] or {}
    filled = {field["key"]: field["value"] for field in review.get("filled", [])}
    waiting = [item["question"] for item in review.get("unanswered", [])]
    diff = review.get("resume_diff") or {}
    letter = review.get("cover_letter") or {}
    picture = review.get("screenshot_ref")
    return made["id"], Told(
        f"Filled {len(filled)} fields of the form and stopped for review. "
        f"Left for the owner: {' / '.join(waiting)}",
        (
            Check("it waits for the owner", parked["status"] == "needs_review"),
            Check("nothing was sent", stage.received == []),
            Check(
                "the name is the owner's",
                (filled.get("first_name"), filled.get("last_name")) == ("Jordan", "Chen"),
            ),
            Check(
                "the tailored résumé is attached, with one line changed and one refused",
                parked["tailored_resume_id"] is not None
                and (diff.get("changed"), diff.get("rejected")) == (1, 1),
            ),
            Check("the cover letter passed the guard", letter.get("accepted") is True),
            Check(
                "a picture of the form was kept",
                bool(picture) and (stage.storage / str(picture)).is_file(),
            ),
        ),
    )


async def approve(stage: Stage, owner: Owner, application_id: str) -> Told:
    path = f"/applications/{application_id}"
    early = await work(APPLY_TASK_KIND)
    shown = await stage.ask("GET", path)
    await stage.ask(
        "POST",
        f"{path}/review",
        json={
            "approve": True,
            "answers": ANSWERS,
            "review_fingerprint": shown["review_fingerprint"],
        },
    )
    await work(APPLY_TASK_KIND)
    sent = await stage.ask("GET", path)
    form = stage.received[0] if stage.received else {}
    reviewed = await stage.api.get(f"/resumes/{shown['tailored_resume_id']}/file")
    again = await stage.api.post("/applications", json={**owner.person, "url": world.JOB_URL})
    return Told(
        "Approved it with the owner's two answers, and the local form received it.",
        (
            Check("nothing ran before the approval", not early),
            Check("it is recorded as sent", sent["status"] == "submitted"),
            Check("the form received it once", len(stage.received) == 1),
            Check(
                "with the owner's own answer",
                form.get("job_application[answers_attributes][2][text_value]") == WHY,
            ),
            Check(
                "with the reviewed résumé file, byte for byte",
                form.get("job_application[resume]") == sha256(reviewed.content).hexdigest(),
            ),
            Check(
                "with the reviewed letter",
                same_words(
                    form.get("job_application[cover_letter]", ""),
                    shown["review"]["cover_letter"].get("text", ""),
                ),
            ),
            Check("applying again is refused", again.status_code == httpx.codes.CONFLICT),
            Check("the browser asked for no other page", set(stage.asked) == {world.JOB_URL}),
        ),
    )


async def record_by_hand(stage: Stage, owner: Owner) -> str:
    """With no browser: an application the owner says they sent, for the later steps."""
    made = await stage.ask("POST", "/applications", json={**owner.person, "url": world.JOB_URL})
    await work(APPLY_TASK_KIND)
    await stage.ask("POST", f"/applications/{made['id']}/submitted", json={})
    print("4-5. Skipped: no browser. The application was recorded as sent by hand.", flush=True)
    return str(made["id"])


async def read_invitation(stage: Stage, application_id: str) -> Told:
    mail = InboundEmail(
        message_id="<invitation@acme.example>",
        from_addr="Robin Recruiter <robin@acme.example>",
        to_addr=alias_for(OWNER["email"], application_id),
        subject="Interview for Senior Backend Engineer",
        body=INVITATION,
    )
    with patch.object(inbox_job, "build_mail_source", lambda: StaticMailSource([mail])):
        async with get_sessionmaker()() as session:
            await enqueue(session, INBOX_TASK_KIND, {})
            await session.commit()
        await work(INBOX_TASK_KIND)
    found = await stage.ask("GET", f"/inbox/for-application/{application_id}")
    application = await stage.ask("GET", f"/applications/{application_id}")
    prep = await stage.ask("GET", f"/applications/{application_id}/interview")
    return Told(
        "Read a made-up invitation from Robin Recruiter.",
        (
            Check(
                "it was filed under this application by its own address",
                [mail["link_method"] for mail in found] == ["alias"],
            ),
            Check(
                "it was read as an interview",
                [mail["classification"] for mail in found] == ["interview"]
                and application["outcome"] == "interview",
            ),
            Check(
                "a prep plan was made with no model",
                [plan["status"] for held in prep["rounds"] for plan in held["plans"]] == ["local"],
            ),
        ),
    )


async def hold_session(stage: Stage, application_id: str) -> tuple[str, Told]:
    ready = await stage.ask(
        "GET", "/interview/companion/readiness", params={"application_id": application_id}
    )
    # Offered only when the application does not record which résumé was sent.
    picked = {"resume_id": ready["resumes"][0]["id"]} if ready["resumes"] else {}
    view = await stage.ask(
        "POST",
        COMPANION,
        json={
            **picked,
            "application_id": application_id,
            "notes": f"Ask about the on-call week. {MARKER}",
            "consent": True,
        },
    )
    path = f"{COMPANION}/{view['id']}"
    work_question = await stage.ask(
        "PUT",
        f"{path}/questions/1",
        json={"text": f"How have you used PostgreSQL? {MARKER}"},
    )
    protected = await stage.ask(
        "PUT",
        f"{path}/questions/2",
        json={"text": "Are you authorized to work in the United States?"},
    )
    unsaved = not await traces(stage)
    await stage.ask("POST", f"{path}/stop")
    await stage.ask("POST", f"{path}/save")
    saved = await stage.ask("GET", path)
    quotes = [source["quote"] for source in work_question["suggestion"]["sources"]]
    facts = [fact["value"] for fact in protected["suggestion"]["protected"]]
    return view["id"], Told(
        "Held a Companion session with two typed questions, and saved it.",
        (
            Check(
                "the answer quotes the résumé",
                any("PostgreSQL" in quote for quote in quotes),
            ),
            Check("work authorization is the owner's saved words", WORK_AUTH in facts),
            Check("nothing was stored before the save", unsaved),
            Check(
                "both questions were saved",
                saved["saved"] is True and [q["seq"] for q in saved["questions"]] == [1, 2],
            ),
        ),
    )


async def traces(stage: Stage) -> list[str]:
    """Every table and file of the demo's that holds the session's marker."""
    async with get_sessionmaker()() as session:
        tables: Sequence[str] = (
            await session.scalars(
                text(
                    "SELECT format('%I', tablename) FROM pg_tables "
                    "WHERE schemaname = current_schema()"
                )
            )
        ).all()
        held = [
            table
            for table in tables
            # Postgres quoted the name above. The marker is a bound value.
            if await session.scalar(
                text(
                    f"SELECT EXISTS(SELECT FROM {table} AS kept WHERE strpos(kept::text, :m) > 0)"
                ),
                {"m": MARKER},
            )
        ]
    files = [path for path in stage.storage.parent.rglob("*") if path.is_file()]
    return [*held, *(path.name for path in files if MARKER.encode() in path.read_bytes())]


async def delete_session(stage: Stage, session_id: str) -> Told:
    before = await traces(stage)
    await stage.ask("DELETE", f"{COMPANION}/{session_id}")
    gone = await stage.api.get(f"{COMPANION}/{session_id}")
    listed = await stage.ask("GET", COMPANION)
    left = await traces(stage)
    return Told(
        f"Deleted the session. Its words were in {len(before)} tables, and are now in {len(left)}.",
        (
            Check("it was there to delete", bool(before)),
            Check("the API no longer has it", gone.status_code == httpx.codes.NOT_FOUND),
            Check("no session is listed", not listed["saved"] and not listed["unsaved"]),
            Check("no table and no file holds its words", not left),
        ),
    )


async def play(stage: Stage, *, with_browser: bool) -> list[str]:
    """Every step in order. Returns the checks that failed."""
    owner = await make_owner(stage)
    failed = tell("1", await add_job(stage))
    failed += tell("2", await match_job(stage))
    failed += tell("3", await tailor(stage, owner))
    if with_browser:
        application_id, filled = await fill(stage, owner)
        failed += tell("4", filled)
        failed += tell("5", await approve(stage, owner, application_id))
    else:
        application_id = await record_by_hand(stage, owner)
    failed += tell("6", await read_invitation(stage, application_id))
    session_id, held = await hold_session(stage, application_id)
    failed += tell("7", held)
    failed += tell("8", await delete_session(stage, session_id))
    return failed


def finish(failed: list[str], refused: list[str], *, with_browser: bool = True) -> int:
    """Say what was real, what was made up and what failed. Returns the exit code."""
    if refused:
        failed = [*failed, f"an outside address was tried: {', '.join(sorted(set(refused)))}"]
    print(f"Real: {REAL}; {REAL_FORM if with_browser else 'no form was filled'}.")
    print(f"Made up: {MADE_UP}.")
    if failed:
        print(f"{len(failed)} check(s) failed: {'; '.join(failed)}.")
        return 1
    print("Every check passed. No model was asked and nothing left this machine.")
    return 0


async def run(*, with_browser: bool) -> int:
    """Set the stage on this machine alone, play every step, and say how it went."""
    refused = world.only_this_machine()
    received: list[dict[str, str]] = []
    asked: list[str] = []
    model = world.CannedModel()
    build = llm_router.build_provider
    engine = get_engine()
    storage = Path(get_settings().storage_root)
    try:
        async with (
            world.claimed(engine),
            world.serving(app) as api,
            world.serving(world.form_app(received), world.certificate(storage.parent)) as form,
            httpx.AsyncClient(base_url=api, timeout=60) as client,
        ):
            stage = Stage(client, storage, received, asked)
            page = world.page_on(form, asked) if with_browser else world.no_page
            with (
                patch.object(network, "has_network", lambda: True),
                patch.object(apply_job, "browser_page", page),
                patch.object(
                    llm_router,
                    "build_provider",
                    lambda name: model if name == "stub" else build(name),
                ),
            ):
                failed = await play(stage, with_browser=with_browser)
    finally:
        await engine.dispose()
    return finish(failed, refused, with_browser=with_browser)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--without-browser", action="store_true")
    # One plain line a step: the application's own log lines are left out.
    structlog.configure(wrapper_class=structlog.make_filtering_bound_logger(logging.CRITICAL))
    logging.disable(logging.CRITICAL)
    with_browser = not parser.parse_args().without_browser
    try:
        return asyncio.run(run(with_browser=with_browser))
    except Stopped as reason:
        print(f"Stopped: {reason}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

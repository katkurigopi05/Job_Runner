"""The steps of `make demo-question`. Started by `scripts/demo_question.py`."""

from __future__ import annotations

import asyncio
import logging
import os
import re
import signal
import socket
import tempfile
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx
import structlog
import uvicorn
from playwright.async_api import Page, async_playwright
from sqlalchemy import insert, text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

HOST = "127.0.0.1"
WEB = Path(__file__).resolve().parent.parent / "apps" / "web"
THIS_MACHINE = frozenset({HOST, "localhost", "::1"})
#: The test suite's own mark (`tests/conftest.py`).
TEST_DATABASE_MARKER = "jobrunner:test"
START_SECONDS = 90
STOP_SECONDS = 10
PAGE_MS = 30_000

EXACT = "how many data analyst jobs are open?"
OWN_WORDS = "What's the tally of open data analyst positions at the moment?"
FOLLOW_UP = "only the remote ones?"
UNCOUNTABLE = "how many data analyst jobs have a dog-friendly office?"
NOT_COUNTED = "I did not count"

#: Title, location, remote, closed.
JOBS = (
    ("Data Analyst", "San Francisco, CA", False, False),
    ("Data Analyst", "Fresno, CA", False, False),
    ("Data Analyst", "Los Angeles, CA", True, False),
    ("Senior Data Analyst", "Remote, US", True, False),
    ("Data Analyst", "Remote, US", True, False),
    ("Data Analyst", "Austin, TX", False, False),
    ("Data Analyst", "Remote, Canada", True, False),
    ("Data Analyst", "Oakland, CA", False, True),
    ("Reporting Analyst", "Remote, US", True, False),
    ("Data Engineer", "San Diego, CA", False, False),
    ("Business Analyst", "San Jose, CA", False, False),
    ("Software Engineer", "Remote, US", True, False),
    ("Payroll Clerk", "Chicago, IL", False, False),
)
#: The rows above, counted without the application's code. The search area is
#: California in any mode and the rest of the United States remote only.
IN_AREA = "(location LIKE '%, CA' OR (is_remote AND location LIKE '%, US'))"
NAMED = "title ILIKE '%data analyst%'"
#: What the page calls the wider group: here, one more title for the same work.
WIDER = f"({NAMED} OR title = 'Reporting Analyst')"
COUNT = f"""
    SELECT count(*) FILTER (WHERE {NAMED} AND {IN_AREA}) AS inside,
           count(*) FILTER (WHERE {WIDER} AND {IN_AREA}) AS wider,
           count(*) FILTER (WHERE {NAMED} AND NOT {IN_AREA}) AS outside
    FROM postings
    WHERE closed_at IS NULL
"""


@dataclass(frozen=True)
class Check:
    said: str
    passed: bool


@dataclass(frozen=True)
class Counted:
    """Open data analyst jobs by plain SQL: in the area, its wider group, and outside."""

    inside: int
    wider: int
    outside: int


@dataclass(frozen=True)
class Told:
    """One printed step: what happened, and what was checked about it."""

    what: str
    checks: tuple[Check, ...]


@dataclass(frozen=True)
class Stage:
    page: Page
    engine: AsyncEngine
    #: Every provider the API tried to build.
    tried: list[str]


def tell(number: int, told: Told) -> list[str]:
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


def numbers(reply: str) -> list[int]:
    return [int(found.replace(",", "")) for found in re.findall(r"\d[\d,]*", reply)]


def only_this_machine() -> list[str]:
    """Refuse every address but this machine's from now on. Returns the refused ones."""
    refused: list[str] = []

    def check(host: Any) -> None:
        name = host.decode() if isinstance(host, bytes) else host
        if name is not None and name not in THIS_MACHINE:
            refused.append(str(name))
            raise PermissionError("The demo connects to this machine only.")

    def guarded(method: Callable[..., Any]) -> Callable[..., Any]:
        def connect(sock: socket.socket, address: Any) -> Any:
            if isinstance(address, tuple):
                check(address[0])
            return method(sock, address)

        return connect

    look_up = socket.getaddrinfo

    def guarded_look_up(host: Any, *args: Any, **kwargs: Any) -> Any:
        check(host)
        return look_up(host, *args, **kwargs)

    for name in ("connect", "connect_ex"):
        setattr(socket.socket, name, guarded(getattr(socket.socket, name)))
    setattr(socket, "getaddrinfo", guarded_look_up)  # noqa: B010 - mypy refuses the assignment
    return refused


@asynccontextmanager
async def own_database(beside: URL) -> AsyncIterator[URL]:
    """A new database next to a marked test one, dropped however the story ends."""
    name = f"jr_question_{uuid.uuid4().hex[:12]}"
    server = create_async_engine(beside, isolation_level="AUTOCOMMIT", hide_parameters=True)
    try:
        async with server.connect() as conn:
            mark = await conn.scalar(
                text(
                    "SELECT shobj_description(oid, 'pg_database') FROM pg_database "
                    "WHERE datname = current_database()"
                )
            )
            if mark != TEST_DATABASE_MARKER:
                raise SystemExit(
                    f"{beside.database} is not marked as a test database. Nothing was changed."
                )
            await conn.execute(text(f'CREATE DATABASE "{name}"'))
        try:
            yield beside.set(database=name)
        finally:
            async with server.connect() as conn:
                await conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
    finally:
        await server.dispose()


@asynccontextmanager
async def serving(app: Any) -> AsyncIterator[int]:
    """`app` on a free port of this machine, and that port."""
    server = uvicorn.Server(
        uvicorn.Config(app, host=HOST, port=0, log_config=None, timeout_graceful_shutdown=3)
    )
    running = asyncio.create_task(server.serve())
    try:
        while not server.started:
            if running.done():
                raise RuntimeError("The API did not start.")
            await asyncio.sleep(0.01)
        yield server.servers[0].sockets[0].getsockname()[1]
    finally:
        server.should_exit = True
        await running


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind((HOST, 0))
        return int(sock.getsockname()[1])


@asynccontextmanager
async def dashboard(api_port: int) -> AsyncIterator[str]:
    """The real dashboard on a free port, run from a copy so no other one is disturbed."""
    port = free_port()
    address = f"http://{HOST}:{port}"
    log = Path(tempfile.gettempdir()) / "dashboard.log"
    with log.open("wb") as output:
        process = await asyncio.create_subprocess_exec(
            "node",
            "e2e/serve.mjs",
            "dev",
            cwd=WEB,
            env={
                **os.environ,
                "E2E_API_PORT": str(api_port),
                "JOBRUNNER_API": f"http://{HOST}:{api_port}",
                "JOBRUNNER_WEB_PORT": str(port),
            },
            stdout=output,
            stderr=output,
            start_new_session=True,
        )
    try:
        async with httpx.AsyncClient() as client, asyncio.timeout(START_SECONDS):
            while True:
                if process.returncode is not None:
                    raise RuntimeError(f"The dashboard did not start:\n{log.read_text()[-2000:]}")
                try:
                    await client.get(f"{address}/icon-that-is-not-there")
                    break
                except httpx.TransportError:
                    await asyncio.sleep(0.1)
        yield address
    finally:
        await stop(process)


async def stop(process: asyncio.subprocess.Process) -> None:
    """End the dashboard, and then anything it started that is still running."""
    if process.returncode is None:
        process.terminate()
        with suppress(TimeoutError):
            await asyncio.wait_for(process.wait(), STOP_SECONDS)
    with suppress(ProcessLookupError):
        os.killpg(process.pid, signal.SIGKILL)
    await process.wait()


async def store_jobs(engine: AsyncEngine) -> Told:
    from packages.core.models import Base, Company, Posting

    async with engine.begin() as conn:
        await conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        await conn.run_sync(Base.metadata.create_all)
        company = uuid.uuid4()
        await conn.execute(insert(Company), {"id": company, "name": "Made-up Mills"})
        await conn.execute(
            insert(Posting),
            [
                {
                    "id": uuid.uuid4(),
                    "company_id": company,
                    "title": title,
                    "location": location,
                    "is_remote": is_remote,
                    "closed_at": datetime.now(UTC) if is_closed else None,
                    "url": f"https://jobs.example.test/{number}",
                    "description_raw": "A made-up role.",
                    "content_hash": uuid.uuid4().hex,
                }
                for number, (title, location, is_remote, is_closed) in enumerate(JOBS)
            ],
        )
        stored = await conn.scalar(text("SELECT count(*) FROM postings"))
        closed = await conn.scalar(
            text("SELECT count(*) FROM postings WHERE closed_at IS NOT NULL")
        )
    sql = await count(engine)
    return Told(
        f"Stored {stored} made-up jobs, {closed} of them closed.",
        (
            Check("all are in the database", stored == len(JOBS) and closed == 1),
            Check(
                f"SQL counts {sql.inside} open data analyst jobs in the search area, "
                f"{sql.wider} in the wider group and {sql.outside} outside the area",
                0 < sql.outside < sql.inside < sql.wider,
            ),
        ),
    )


async def count(engine: AsyncEngine, more: str = "") -> Counted:
    async with engine.connect() as conn:
        row = (await conn.execute(text(f"{COUNT} {more}"))).one()
    return Counted(row.inside, row.wider, row.outside)


async def until_live(page: Page) -> None:
    """Wait for the page's script: until it runs, typing does not enable Send."""
    box = page.get_by_label("Ask the assistant")
    send = page.get_by_role("button", name="Send", exact=True)
    async with asyncio.timeout(PAGE_MS / 1000):
        while not await send.is_enabled():
            await box.fill("")
            await box.fill("ready")
            await asyncio.sleep(0.1)
    await box.fill("")


async def ask(page: Page, question: str) -> str:
    """Type the question on the page, and read the answer the page then shows."""
    box = page.get_by_label("Ask the assistant")
    bubbles = page.locator("div.whitespace-pre-wrap")
    before = await bubbles.count()
    await box.fill(question)
    await page.get_by_role("button", name="Send", exact=True).click()
    await bubbles.nth(before + 1).wait_for()
    if await bubbles.nth(before).inner_text() != question:
        raise RuntimeError("The page does not show the question that was typed.")
    return await bubbles.nth(before + 1).inner_text()


async def ask_count(stage: Stage, question: str, more: str = "") -> Told:
    """Ask for a count, and hold every number in the answer to the SQL one."""
    already = len(stage.tried)
    reply = await ask(stage.page, question)
    sql = await count(stage.engine, more)
    return Told(
        f"Asked “{question}” The page says: “{' '.join(reply.split())}”",
        (
            Check(
                f"every number is SQL's: {sql.inside} in the area, {sql.wider} in the wider "
                f"group, {sql.outside} outside",
                # The page says the first one twice: "including those 5".
                numbers(reply) == [sql.inside, sql.wider, sql.inside, sql.outside],
            ),
            Check("no model was tried", len(stage.tried) == already),
        ),
    )


async def close_one(stage: Stage) -> Told:
    before = await count(stage.engine)
    async with stage.engine.begin() as conn:
        await conn.execute(
            text("UPDATE postings SET closed_at = now() WHERE location = 'Fresno, CA'")
        )
    told = await ask_count(stage, EXACT)
    after = await count(stage.engine)
    return Told(
        f"Closed the Fresno job. {told.what}",
        (
            *told.checks,
            Check(
                f"it moved by one, from {before.inside} to {after.inside}",
                before.inside - after.inside == 1,
            ),
        ),
    )


async def ask_uncountable(stage: Stage) -> Told:
    already = len(stage.tried)
    reply = await ask(stage.page, UNCOUNTABLE)
    tries = len(stage.tried) - already
    return Told(
        f"Asked “{UNCOUNTABLE}” The page says: “{' '.join(reply.split())}” "
        f"The API tried a model {tries} time(s) to read it, and was refused each time.",
        (
            Check("it says it did not count", NOT_COUNTED in reply),
            Check("it shows no number", not numbers(reply)),
        ),
    )


async def play(stage: Stage) -> list[str]:
    """Steps 2 to 6, in one conversation. Returns the checks that failed."""
    failed = tell(2, await ask_count(stage, EXACT))
    failed += tell(3, await ask_count(stage, OWN_WORDS))
    failed += tell(4, await ask_count(stage, FOLLOW_UP, "AND is_remote"))
    failed += tell(5, await close_one(stage))
    failed += tell(6, await ask_uncountable(stage))
    return failed


async def in_the_page(engine: AsyncEngine, address: str, tried: list[str]) -> list[str]:
    """Open `/chat` in a Chromium that can look up no name, and play the steps there."""
    asked: list[str] = []
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(
            args=["--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"]
        )
        try:
            page = await browser.new_page()
            page.set_default_timeout(PAGE_MS)
            page.on("request", lambda request: asked.append(request.url))
            await page.goto(f"{address}/chat")
            await until_live(page)
            failed = await play(Stage(page, engine, tried))
        finally:
            await browser.close()
    outside = sorted({url for url in asked if not url.startswith((address, "data:", "blob:"))})
    return [*failed, *(f"the page asked for {url}" for url in outside)]


def finish(failed: list[str], refused: list[str]) -> int:
    """Say how it went. Returns the exit code."""
    failed = [*failed, *(f"an outside address was tried: {host}" for host in sorted(set(refused)))]
    if failed:
        print(f"{len(failed)} check(s) failed: {'; '.join(failed)}.")
        return 1
    print("Every check passed. No model answered and nothing left this machine.")
    return 0


async def run() -> int:
    refused = only_this_machine()
    tried: list[str] = []
    async with own_database(make_url(os.environ["TEST_DATABASE_URL"])) as url:
        # Before the application is imported: it reads its settings once.
        os.environ["DATABASE_URL"] = url.render_as_string(hide_password=False)
        from apps.api.main import app
        from packages.core.db import get_engine
        from packages.llm import router as llm_router
        from packages.llm.provider import LLMError

        def no_model(name: str, *_: Any, **__: Any) -> Any:
            tried.append(name)
            raise LLMError(f"No model is configured for the demo, and {name} was asked for.")

        engine = get_engine()
        try:
            failed = tell(1, await store_jobs(engine))
            with patch.object(llm_router, "build_provider", no_model):
                async with serving(app) as port, dashboard(port) as address:
                    failed += await in_the_page(engine, address, tried)
        finally:
            await engine.dispose()
    return finish(failed, refused)


def main() -> int:
    # One plain line a step: the application's own log lines are left out.
    structlog.configure(wrapper_class=structlog.make_filtering_bound_logger(logging.CRITICAL))
    logging.disable(logging.CRITICAL)
    return asyncio.run(run())


if __name__ == "__main__":
    raise SystemExit(main())

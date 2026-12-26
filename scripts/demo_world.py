"""The made-up owner, company, form, model and mailbox `demo_story` runs on.

Nothing here leaves the machine: the form is a local page, the model is canned
text, and `only_this_machine` refuses any other address.
"""

from __future__ import annotations

import asyncio
import socket
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import uvicorn
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse
from playwright.async_api import async_playwright
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from apps.worker.browser import DEFAULT_TIMEOUT_MS
from packages.ats.base import ManualCompletionRequired
from packages.core.models import Base
from packages.llm.provider import DEFAULT_TEMPERATURE, StubProvider
from scripts.seed_demo import ORIGINAL

HOST = "127.0.0.1"
THIS_MACHINE = frozenset({"127.0.0.1", "localhost", "::1"})

#: The mark and the lock are the test suite's own (`tests/conftest.py`), so a
#: run of either one never empties the database under the other.
TEST_DATABASE_MARKER = "jobrunner:test"
SCHEMA_LOCK_KEY = 4_917_204

COMPANY = "Acme"
TITLE = "Senior Backend Engineer"
PLACE = "Austin, TX (Remote)"
#: Greenhouse's address, so the real adapter takes it. `page_on` leads it to
#: the local form; Greenhouse is never asked.
JOB_URL = "https://boards.greenhouse.io/acme/jobs/4012345"
JOB_TEXT = (
    "Requirements: Python, FastAPI, PostgreSQL, Docker and Kubernetes. "
    "Write API services in Python and run them on Kubernetes."
)
FORM = Path(__file__).resolve().parent.parent / "tests" / "fixtures" / "greenhouse_posting.html"
FORM_TEXT = (
    "<p>Acme is hiring a Senior Backend Engineer to work on distributed systems.</p>",
    "<p>You will design APIs, own services in production, and mentor engineers.</p>",
)
CONFIRMATION = (
    '<html><body><div id="application_confirmation">'
    "Thank you for applying to Acme.</div></body></html>"
)

#: What the model makes of `ORIGINAL`, a résumé line: the same facts.
REWORDED = "Built FastAPI endpoints for an internal inventory dashboard, backed by PostgreSQL."
#: Another line, and what it makes of that: a tool and a figure from nowhere.
PLAIN = "Created Terraform modules and GitHub Actions pipelines for container services."
INVENTED = (
    "Created Terraform modules, GitHub Actions and Kubernetes pipelines for container services "
    "with 2 million users."
)
LETTER = """Dear Hiring Manager,

I am a software engineer building Python APIs, grounded AI assistants, and cloud infrastructure. \
At Harbor Labs I built FastAPI endpoints backed by PostgreSQL for an internal inventory dashboard. \
I also added pytest integration checks and GitHub Actions workflows for API releases.

At Beacon Systems I provisioned AWS development environments using Terraform and Docker. \
I instrumented service health checks with OpenTelemetry for incident triage.

My projects are close to this work. Agent Workbench is a Python retrieval assistant with source \
citations and evaluation fixtures. For Cloud Launchpad I created Terraform modules and GitHub \
Actions pipelines for container services. For API Contract Kit I built TypeScript contract tests \
for a Next.js dashboard and FastAPI backend.

I would be glad to talk through this work.

Sincerely,
Jordan Chen"""


class CannedModel(StubProvider):
    """Fixed text for two lines and the letter. Any other line comes back as it was."""

    def __init__(self) -> None:
        # The letter first: its prompt holds the whole résumé, both lines included.
        super().__init__({"Write the cover letter.": LETTER, ORIGINAL: REWORDED, PLAIN: INVENTED})

    async def complete(
        self,
        system: str,
        user: str,
        *,
        max_tokens: int = 1024,
        temperature: float = DEFAULT_TEMPERATURE,
    ) -> str:
        answer = await super().complete(
            system, user, max_tokens=max_tokens, temperature=temperature
        )
        if answer != self.UNKNOWN:
            return answer
        _, asked, line = user.rpartition("Original bullet:\n")
        return line.splitlines()[0] if asked else answer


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
            # A path is a Unix socket, which is this machine.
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
async def claimed(engine: AsyncEngine) -> AsyncIterator[None]:
    """The database, emptied before and after. Refuses one without the test mark."""
    async with engine.connect() as held:
        name = await held.scalar(text("SELECT current_database()"))
        mark = await held.scalar(
            text(
                "SELECT shobj_description(oid, 'pg_database') FROM pg_database "
                "WHERE datname = current_database()"
            )
        )
        if mark != TEST_DATABASE_MARKER:
            raise SystemExit(
                f"{name} is not marked as a test database, and the demo empties the one it "
                "is given. Nothing was changed. Point TEST_DATABASE_URL at a test database."
            )
        if not await held.scalar(
            text("SELECT pg_try_advisory_lock(:key)"), {"key": SCHEMA_LOCK_KEY}
        ):
            raise SystemExit(f"A test run or another demo is using {name}. Nothing was changed.")
        # The lock belongs to the session, so it outlives this transaction.
        await held.commit()
        async with engine.begin() as conn:
            await conn.execute(text("SET LOCAL lock_timeout = '5s'"))
            await conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
            await conn.run_sync(Base.metadata.drop_all)
            await conn.run_sync(Base.metadata.create_all)
        try:
            yield
        finally:
            tables = ", ".join(f'"{table}"' for table in Base.metadata.tables)
            async with engine.begin() as conn:
                await conn.execute(text("SET LOCAL lock_timeout = '5s'"))
                await conn.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))


def certificate(folder: Path) -> Path:
    """A throwaway key and certificate for the job's host, in one file."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, str(urlsplit(JOB_URL).hostname))])
    now = datetime.now(UTC)
    signed = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(hours=1))
        .sign(key, hashes.SHA256())
    )
    pem = serialization.Encoding.PEM
    file = folder / "form.pem"
    file.write_bytes(
        key.private_bytes(pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
        + signed.public_bytes(pem)
    )
    return file


@asynccontextmanager
async def serving(app: Any, pem: Path | None = None) -> AsyncIterator[str]:
    """`app` on a free port of this machine, and its address. HTTPS when given a `pem`."""
    server = uvicorn.Server(
        uvicorn.Config(app, host=HOST, port=0, log_config=None, ssl_certfile=pem)
    )
    running = asyncio.create_task(server.serve())
    try:
        while not server.started:
            if running.done():
                raise RuntimeError("A local server for the demo did not start.")
            await asyncio.sleep(0.01)
        scheme = "https" if pem else "http"
        yield f"{scheme}://{HOST}:{server.servers[0].sockets[0].getsockname()[1]}"
    finally:
        server.should_exit = True
        await running


def form_app(received: list[dict[str, str]]) -> FastAPI:
    """The company's form: the tests' Greenhouse page, with this posting's words.

    Each form it is sent goes to `received`, a file as its SHA-256.
    """
    app = FastAPI()
    path = urlsplit(JOB_URL).path
    first, second = FORM_TEXT
    page = FORM.read_text().replace(first, f"<p>{JOB_TEXT}</p>").replace(second, "")

    @app.get(path, response_class=HTMLResponse)
    async def show() -> str:
        return page

    @app.post(path, response_class=HTMLResponse)
    async def receive(request: Request) -> str:
        sent = await request.form()
        received.append(
            {
                name: value if isinstance(value, str) else sha256(await value.read()).hexdigest()
                for name, value in sent.items()
            }
        )
        return CONFIRMATION

    return app


def no_page(*_: Any, **__: Any) -> Any:
    """`browser_page` where there is no Chromium: the job is left to the owner."""
    raise ManualCompletionRequired("The demo was started without a browser.")


def page_on(form: str, asked: list[str]) -> Callable[..., Any]:
    """`browser_page`, in a real Chromium that can reach the local form and nothing else.

    The job's host leads to the form, and no other name is ever looked up. The
    form is not answered by intercepting the request instead: Playwright leaves
    an uploaded file out of what it hands over, so the résumé would not arrive.
    """
    job, local = urlsplit(JOB_URL).hostname, urlsplit(form).netloc
    rules = f"MAP {job}:443 {local}, MAP * ~NOTFOUND"

    @asynccontextmanager
    async def page_for(ats: str, **_: Any) -> AsyncIterator[Any]:
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(args=[f"--host-resolver-rules={rules}"])
            # The certificate is this run's own, so nobody vouches for it.
            page = await browser.new_page(ignore_https_errors=True)
            page.set_default_timeout(DEFAULT_TIMEOUT_MS)
            page.on("request", lambda request: asked.append(request.url))
            try:
                yield page
            finally:
                await browser.close()

    return page_for

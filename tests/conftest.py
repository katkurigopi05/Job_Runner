"""Shared fixtures.

Tests that touch the database use a real Postgres (the schema leans on JSONB,
UUID, and pgvector, so SQLite is not a substitute). When no database is
reachable those tests skip rather than fail, so `pytest` is green on a fresh
checkout before `docker compose up`.

Two isolation strategies live here, and the difference matters:

- `db_session` wraps one connection in a transaction that is always rolled
  back. Fast, and what unit tests use.
- `client` / `worker_session` commit for real, because the API and the worker
  are separate sessions that must see each other's writes. Those tests clean
  up by truncating.
"""

from __future__ import annotations

import importlib
import os
import sys
import uuid
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import pytest
import pytest_asyncio
import structlog
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.ext.asyncio import (
    AsyncConnection,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

# Set the controls path before importing application code or running session fixtures.
_session_controls = TemporaryDirectory(prefix="jobrunner-pytest-controls-")
os.environ["JOBRUNNER_WORKER_CONTROLS_TEST_DIR"] = _session_controls.name
os.environ["JOBRUNNER_WORKER_CONTROLS_FILE"] = str(
    Path(_session_controls.name) / "worker-controls.json"
)

from packages.core.models import (  # noqa: E402
    Application,
    Base,
    Candidate,
    Match,
    Posting,
    Profile,
    User,
)

# Several tests assert on the text of a log line. Nothing configures structlog,
# so it falls back to its default ConsoleRenderer — which colorizes whenever it
# detects a library that can do colour. Installing the `embeddings` extra pulls
# sentence-transformers -> typer -> rich, and four audit tests that had passed
# for months started failing on ANSI escapes wrapped around the value they were
# looking for.
#
# The assertions were right and the renderer changed underneath them, so the
# renderer is what gets pinned. Colour is a display choice; a test reading log
# output should not inherit one from the dependency tree.
structlog.configure(
    processors=[
        structlog.processors.add_log_level,
        structlog.processors.TimeStamper(fmt="iso"),
        structlog.dev.ConsoleRenderer(colors=False),
    ]
)


def _from_env_file(key: str) -> str | None:
    """Read one key out of the selected env file, the way Settings does.

    Without this the tests were the only part of the project that ignored
    `.env`. On a machine where port 5432 is taken by something else — which is
    why `docker-compose.override.yml` exists — `.env` holds the real URL, the
    app reads it, and `make gate-0` still errored on 196 tests unless the
    variable happened to be exported in that shell. A gate whose result
    depends on shell history is not a gate.

    Deliberately not a dotenv dependency: one key, one file, no interpolation.
    """
    configured = os.environ.get("JOBRUNNER_ENV_FILE", "").strip()
    path = (
        Path(configured).expanduser().resolve()
        if configured
        else Path(__file__).resolve().parent.parent / ".env"
    )
    if configured and not path.is_file():
        raise pytest.UsageError("JOBRUNNER_ENV_FILE must point to a regular file")
    if not path.is_file():
        return None
    for line in path.read_text(encoding="utf-8").splitlines():
        name, separator, value = line.partition("=")
        if separator and name.strip() == key:
            return value.strip().strip('"').strip("'") or None
    return None


#: A real environment variable still wins — that is how CI and one-off runs
#: point somewhere else without editing a file that is not theirs.
TEST_DATABASE_URL = (
    os.environ.get("TEST_DATABASE_URL")
    or _from_env_file("TEST_DATABASE_URL")
    or "postgresql+asyncpg://jobrunner:jobrunner@localhost:5432/jobrunner_test"
)

#: What the app would connect to, read before the line below replaces it.
_LIVE_DATABASE_URL = os.environ.get("DATABASE_URL") or _from_env_file("DATABASE_URL")

#: The comment a test database carries. Set once, by a person or by
#: `scripts/init-db.sql`, and never by the suite: a mark it wrote for itself
#: would prove nothing.
TEST_DATABASE_MARKER = "jobrunner:test"

_LOOPBACK = frozenset({"localhost", "127.0.0.1", "::1"})


def _where(url: str | URL) -> str:
    """Host, port and database. Never the user or the password."""
    parsed = make_url(url)
    return f"{parsed.host or 'localhost'}:{parsed.port or 5432}/{parsed.database}"


def _host(name: str | None) -> str:
    host = (name or "localhost").strip("[]").casefold()
    return "localhost" if host in _LOOPBACK else host


def same_database(left: str, right: str) -> bool:
    """Whether two URLs name one database on one server, whatever the driver."""
    a, b = make_url(left), make_url(right)
    return (
        _host(a.host) == _host(b.host)
        and (a.port or 5432) == (b.port or 5432)
        and a.database == b.database
    )


async def unmarked(conn: AsyncConnection) -> str | None:
    """Why the connected database is not one the suite may drop, or None."""
    name = await conn.scalar(text("SELECT current_database()"))
    mark = await conn.scalar(
        text(
            "SELECT shobj_description(oid, 'pg_database') FROM pg_database "
            "WHERE datname = current_database()"
        )
    )
    if mark == TEST_DATABASE_MARKER:
        return None
    return (
        f"{_where(conn.engine.url)} is not marked as a test database, and the suite "
        "drops and recreates the schema of the one it is given. If it is a test "
        "database, mark it once:\n"
        f"  COMMENT ON DATABASE {name} IS '{TEST_DATABASE_MARKER}'"
    )


def pytest_configure(config: pytest.Config) -> None:
    """Refuse a run aimed at the live database, before anything connects.

    The schema drop below takes whatever `TEST_DATABASE_URL` names, and the
    advisory lock only keeps two runs apart: one typo in `.env` was every
    application, the submission ledger and the registry. The mark checked in
    `engine` covers a database this cannot name.
    """
    config.addinivalue_line(
        "markers",
        "real_search_allowance: count Brave and Tavily calls in the test database "
        "instead of the recording stub",
    )
    if _LIVE_DATABASE_URL and same_database(TEST_DATABASE_URL, _LIVE_DATABASE_URL):
        raise pytest.UsageError(
            f"TEST_DATABASE_URL names {_where(TEST_DATABASE_URL)}, the database "
            "DATABASE_URL names. The suite drops and recreates the schema of the one "
            "it is given, so it will not start. Point TEST_DATABASE_URL at the test "
            "database."
        )


#: The suite's only database is the test database, whatever `.env` names.
#:
#: Most code is handed a session by a fixture. Some takes one for itself from
#: `packages.core.db`, which is bound to `DATABASE_URL`, and a test that runs
#: such code without the `client` fixture was talking to the developer's live
#: database. Two did until 2026-10-08: they built a rate limiter the ordinary
#: way and reserved slots in the owner's real `crawler_host_budgets`, while
#: the fixture beside them cleared the test one. Found when halving the floor
#: in code changed nothing, because the live row already held it.
#:
#: Set here, before anything has read the settings. `alembic check` and the
#: app itself are other processes and still read the real variable.
os.environ["DATABASE_URL"] = TEST_DATABASE_URL

#: Privileged commands may prefer this over DATABASE_URL. It belongs to an
#: operator shell, never to pytest: migration tests replace DATABASE_URL with
#: a disposable scratch database, and inheriting a maintenance URL would make
#: Alembic touch that other database instead. Remove it before any test or
#: subprocess can resolve a database credential. Tests of the resolver set it
#: explicitly with monkeypatch and restore this absent state afterwards.
os.environ.pop("MAINTENANCE_DATABASE_URL", None)

#: Truncated between committing tests, children first is handled by CASCADE.
_ALL_TABLES = (
    "applied_postings",
    "application_tasks",
    "application_contacts",
    "contacts",
    "application_events",
    "inbound_messages",
    # Operational state with no foreign key. A checkpoint left by a committing
    # test changes the next test from its bootstrap scan to an incremental one.
    "mailbox_checkpoints",
    "applications",
    "matches",
    "posting_labels",
    "projects",
    "queue_tasks",
    "profiles",
    "resumes",
    "postings",
    "candidates",
    # `company_crawl_states` is reached by CASCADE from here, but the two
    # below are not reachable from anything in this list: `crawl_runs` is
    # referenced by `company_crawl_states` rather than referencing it, and
    # `crawler_host_budgets` has no foreign keys at all. Left out, they
    # survived every committing test and leaked into the next one — which
    # showed up as a scheduler test finding a run it did not create.
    "company_crawl_states",
    "crawl_runs",
    "crawler_host_budgets",
    # Same class as the two above and found the same way: a budget row left
    # behind made the next test's first request its second, so a ceiling of
    # two was already spent before that test made a request.
    "crawler_request_budgets",
    "corpus_stats",
    "companies",
    # No foreign keys, so nothing cascades to it.
    "worker_heartbeats",
    "search_usage",
    "search_preferences",
    "posting_versions",
    "canonical_jobs",
    "ranking_preferences",
    # Wave 5: the owner's offer weights have no foreign key either.
    "offer_criteria",
    "users",
)


#: Set by `make gate-0`. Turns "no database, skip" into a hard failure — a
#: gate that passes because 56 tests silently skipped is worse than no gate.
REQUIRE_DB = os.environ.get("REQUIRE_DB") == "1"


#: Claimed for the whole session by the first pytest process to reach the
#: database, so a second one is refused instead of quietly wrecking it.
#:
#: This is the fix for two failures in `test_worker_host_blocking` that took a
#: morning to explain. A second `pytest` was started — one file, to check an
#: unrelated fix — while the full suite was still running, and the session
#: fixture below *drops and recreates the whole schema* on startup. So rows a
#: running test had committed vanished underneath it: `complete_task` updated a
#: `queue_tasks` row that no longer existed, and `crawl_company` logged
#: `crawl_company_gone` for a company it had created seconds earlier.
#:
#: Nothing in the product was wrong, and that is the expensive part. The
#: failures named an unrelated feature, landed in whichever test happened to be
#: running at the time, and could not be reproduced — the suite is green either
#: side of the collision. A fast, explanatory refusal is worth more here than
#: any amount of per-test defensiveness, because there is no arrangement of a
#: test that survives its tables being dropped.
#:
#: Arbitrary but fixed. Advisory locks are scoped to one database, so pointing
#: `TEST_DATABASE_URL` at a second database still runs two suites at once — two
#: processes sharing *one* database is the only thing refused. The lock is
#: session-level, so it is released when the connection closes: a crashed or
#: interrupted run leaves nothing behind to clear by hand.
SCHEMA_LOCK_KEY = 4_917_204

_CONCURRENT_RUN = (
    f"another pytest process is already using {TEST_DATABASE_URL}.\n"
    "The session fixture drops and recreates the schema, so two runs against "
    "one database delete each other's rows mid-test and fail somewhere "
    "unrelated. Wait for the other run, or point TEST_DATABASE_URL at a "
    "second database for this one."
)


@pytest_asyncio.fixture(scope="session")
async def engine():
    eng = create_async_engine(TEST_DATABASE_URL, pool_pre_ping=True)
    # Held open for the whole session: closing it is what releases the lock.
    claim = None
    try:
        claim = await eng.connect()
        held = await claim.scalar(
            text("SELECT pg_try_advisory_lock(:key)"), {"key": SCHEMA_LOCK_KEY}
        )
        problem = await unmarked(claim)
        # Committed rather than left idle in a transaction — the drop below
        # waits on locks, and this connection must not be holding any. The
        # advisory lock is session-level and survives the commit.
        await claim.commit()
    except Exception as exc:  # noqa: BLE001 - no database reachable at all
        if claim is not None:
            await claim.close()
        await eng.dispose()
        message = (
            f"no database at {TEST_DATABASE_URL}: {exc}\n"
            "Start one with `make up`, or point TEST_DATABASE_URL elsewhere."
        )
        if REQUIRE_DB:
            pytest.fail(message, pytrace=False)
        pytest.skip(message)

    if not held:
        # Never a skip, whatever REQUIRE_DB says: this is a mistake with a
        # remedy, not an absent dependency, and skipping 2,500 tests would
        # hide it exactly as well as the collision did.
        await claim.close()
        await eng.dispose()
        pytest.fail(_CONCURRENT_RUN, pytrace=False)

    if problem is not None:
        # Refused, never skipped, for the reason above: a database the suite
        # may not drop is a mistake with a remedy, not an absent dependency.
        await claim.close()
        await eng.dispose()
        pytest.fail(problem, pytrace=False)

    try:
        async with eng.begin() as conn:
            # Drop first. `create_all` only creates missing *tables*, so a
            # column added since the last run would be silently absent and
            # every test touching it would fail somewhere confusing.
            #
            # The lock timeout matters: a session left "idle in transaction" by
            # an interrupted run holds locks on these tables, and without it
            # the drop waits forever. A fast, explanatory failure beats a hang.
            await conn.execute(text("SET lock_timeout = '5s'"))
            try:
                await conn.run_sync(Base.metadata.drop_all)
            except Exception as exc:  # noqa: BLE001 - report, do not hang
                raise RuntimeError(
                    "could not reset the test schema — another connection is "
                    "holding locks (often a previous run interrupted mid-test). "
                    "Close it, or run: "
                    'psql -c "select pg_terminate_backend(pid) from '
                    "pg_stat_activity where datname='jobrunner_test'\""
                ) from exc
            await conn.run_sync(Base.metadata.create_all)
            # A run that dies mid-test (a crash, a ^C) skips the per-test
            # truncate and leaves committed rows behind. The next run then
            # fails somewhere unrelated: claim_task() is table-wide, so a
            # stray queue_tasks row gets claimed by whichever test claims
            # next. Start every session from an empty database.
            await conn.execute(text(f"TRUNCATE {', '.join(_ALL_TABLES)} RESTART IDENTITY CASCADE"))
    except Exception as exc:  # noqa: BLE001 - any connection failure means skip
        await claim.close()
        await eng.dispose()
        message = (
            f"no database at {TEST_DATABASE_URL}: {exc}\n"
            "Start one with `make up`, or point TEST_DATABASE_URL elsewhere."
        )
        if REQUIRE_DB:
            pytest.fail(message, pytrace=False)
        pytest.skip(message)
    yield eng
    await claim.close()
    await eng.dispose()


@pytest_asyncio.fixture
async def db_session(engine) -> AsyncIterator[AsyncSession]:
    """A session wrapped in a transaction that is always rolled back.

    Tests never see each other's rows and the database stays clean.
    """
    async with engine.connect() as conn:
        trans = await conn.begin()
        session = async_sessionmaker(bind=conn, expire_on_commit=False)()
        try:
            yield session
        finally:
            await session.close()
            await trans.rollback()


@pytest_asyncio.fixture
async def application(db_session: AsyncSession) -> Application:
    """A freshly queued application, with the rows it depends on."""
    suffix = uuid.uuid4().hex[:8]

    user = User(email=f"owner-{suffix}@example.com")
    db_session.add(user)
    await db_session.flush()

    candidate = Candidate(user_id=user.id, name="Test Owner", email=f"owner-{suffix}@example.com")
    db_session.add(candidate)
    await db_session.flush()

    profile = Profile(candidate_id=candidate.id, label="default")
    db_session.add(profile)
    await db_session.flush()

    app = Application(
        candidate_id=candidate.id,
        profile_id=profile.id,
        url=f"https://boards.greenhouse.io/acme/jobs/{suffix}",
        ats="greenhouse",
        status="queued",
    )
    db_session.add(app)
    await db_session.flush()
    return app


# --------------------------------------------------------------------------
# Committing fixtures — for tests that span the API and the worker
# --------------------------------------------------------------------------


@pytest_asyncio.fixture
async def committing_sessionmaker(engine) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    """Sessions that really commit, with a truncate afterwards."""
    maker = async_sessionmaker(engine, expire_on_commit=False)
    try:
        yield maker
    finally:
        async with engine.begin() as conn:
            await conn.execute(text(f"TRUNCATE {', '.join(_ALL_TABLES)} RESTART IDENTITY CASCADE"))


@pytest_asyncio.fixture
async def worker_session(committing_sessionmaker) -> AsyncIterator[AsyncSession]:
    async with committing_sessionmaker() as session:
        yield session


@pytest_asyncio.fixture
async def score_application(committing_sessionmaker):
    """Attach a scored posting to an existing application.

    Auto-submit only fires at or above the profile's min_match_score
    (CLAUDE.md §2.3), and an unscored posting never clears it — there is no
    default that means "good enough". Any test driving the automatic path has
    to say what the score is.
    """

    async def _score(application_id: str, profile_id: str, score: float = 0.95) -> None:
        async with committing_sessionmaker() as session:
            application = await session.get(Application, uuid.UUID(application_id))
            assert application is not None
            posting = Posting(url=application.url, title="Staff Engineer")
            session.add(posting)
            await session.flush()
            session.add(Match(profile_id=uuid.UUID(profile_id), posting_id=posting.id, score=score))
            application.posting_id = posting.id
            await session.commit()

    return _score


@pytest.fixture(autouse=True)
def _tmp_storage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Give each test its own storage root and worker controls."""
    monkeypatch.setenv("JOBRUNNER_WORKER_CONTROLS_TEST_DIR", str(tmp_path))
    monkeypatch.setenv("JOBRUNNER_WORKER_CONTROLS_FILE", str(tmp_path / "worker-controls.json"))
    from packages.core.storage import LocalStorage, set_storage

    set_storage(LocalStorage(tmp_path / "storage"))
    yield
    set_storage(None)


@pytest.fixture(autouse=True)
def _has_a_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """The suite runs the same on a machine that is offline."""
    from packages.core import network

    monkeypatch.setattr(network, "has_network", lambda: True)


@pytest.fixture(autouse=True)
def search_reservations(request, monkeypatch) -> list[tuple[str, int]]:
    """Brave and Tavily credits a test spent, recorded instead of counted (§11).

    A search test needs no database for the allowance: `reserve` records the
    provider and credits here and allows the call. Tests of the allowance
    itself are marked `real_search_allowance` and count in the test database.
    """
    spent: list[tuple[str, int]] = []
    if request.node.get_closest_marker("real_search_allowance"):
        return spent
    from packages.core import search_allowance

    async def record(provider: str, credits: int = 1, *, now=None) -> int:
        spent.append((provider, credits))
        return len(spent)

    monkeypatch.setattr(search_allowance, "reserve", record)
    return spent


@pytest.fixture(autouse=True)
def _no_kept_board_pages() -> Iterator[None]:
    """A board page one test read must not answer another test's crawl."""
    from packages.crawler import handoff

    handoff.clear()
    yield
    handoff.clear()


@pytest.fixture(autouse=True)
def _tmp_kaggle_choice(tmp_path, monkeypatch):
    """The model the owner loaded on Kaggle must not decide a test's model."""
    from packages.llm import kaggle_choice

    monkeypatch.setattr(kaggle_choice, "choice_path", lambda: tmp_path / "kaggle-model.json")


#: The shipped value of every setting the owner's `.env` changes for how a
#: résumé is tailored, who answers the assistant, or how it searches. Read from `.env`, the
#: owner's choices would fail tests on their machine that pass in CI.
SHIPPED_DEFAULTS = {
    # §2.1 lets the owner turn the guard off (amended 2026-12-01), and
    # `tests/test_no_fabrication.py` is still a merge gate.
    "TAILOR_FABRICATION_GUARD": "true",
    # §14 lets the owner make their Kaggle notebook the assistant's default.
    "LLM_TASK_CHAT": "ollama",
    "LLM_TASK_TAILOR": "auto",
    "TAILOR_MODE": "rewrite",
    # The owner's one-page layout (`packages/tailor/one_page.py`): the
    # page-layout fixtures measure the template.
    "RESUME_LAYOUT": "standard",
    "RESUME_PDF_STYLE": "standard",
    # One more call per posting (`packages/tailor/summary.py`).
    "TAILOR_SUMMARY": "false",
    # The same (`packages/tailor/project_order.py`).
    "TAILOR_PROJECT_ORDER": "false",
    # The assistant's search experiment (`.claude/rules/assistant-search.md`).
    "CHAT_SEMANTIC_CANDIDATES": "false",
    # Corrective RAG: up to two more Kaggle calls a question (`matching/crag.py`).
    "CHAT_CRAG": "false",
}

#: Not what ships. Most test postings give no location, which the shipped rule
#: leaves out (owner, 2026-12-24: California in any mode, US remote only).
#: `tests/test_search_area_everywhere.py` runs each reader on the shipped one.
LOOSE_AREA = {"SEARCH_UNSTATED_LOCATION": "true"}


@pytest.fixture(scope="session", autouse=True)
def _shipped_defaults():
    """The suite tests what ships, whatever the owner's `.env` says.

    A test of one of these settings patches it, or passes the value it means
    (`vet(..., fabrication_guard=...)`).
    """
    import os

    from packages.core.config import get_settings

    pinned = SHIPPED_DEFAULTS | LOOSE_AREA
    previous = {name: os.environ.get(name) for name in pinned}
    os.environ.update(pinned)
    get_settings.cache_clear()
    yield
    for name, value in previous.items():
        if value is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = value
    get_settings.cache_clear()


@pytest.fixture(scope="session", autouse=True)
def _no_network_llm():
    """§7: "no test may hit a network LLM". Enforced, not assumed.

    It held for free while nothing cleared the settings cache. The moment
    something did, the developer's own `LLM_PROVIDER=gemini` reached the
    tests, a run made real API calls, hit 429s and slept through 20s/40s/80s
    of backoff — spending the owner's daily quota to do it.

    Session-scoped on purpose: this sets the variable once. Clearing the
    settings cache per test made pydantic re-read and re-validate `.env` on
    every access and took the suite from 90 seconds to over five minutes.
    """
    import os

    from packages.core.config import Settings, get_settings
    from packages.llm.router import CHOOSABLE_TASKS

    previous = os.environ.get("LLM_PROVIDER")
    os.environ["LLM_PROVIDER"] = "stub"
    os.environ["LLM_CALL_INTERVAL_S"] = "0"
    # A per-task route outranks both of the above. The owner's
    # `LLM_TASK_TAILOR=kaggle` sent an apply-pipeline test to the Kaggle
    # notebook and, when that failed, to the local model (2026-12-04). Every
    # route the router reads is put back to what ships, which is "auto".
    routes = {
        setting.upper(): str(Settings.model_fields[setting].default)
        for setting in CHOOSABLE_TASKS.values()
    }
    previous_routes = {name: os.environ.get(name) for name in routes}
    os.environ.update(routes)
    get_settings.cache_clear()

    # Setting LLM_PROVIDER is not sufficient, and finding that out cost an
    # afternoon. §7 routes tailoring, cover letters and open-ended answers to
    # "best available", and `best_available()` deliberately ignores
    # LLM_PROVIDER — it picks the strongest *configured* provider. So once a
    # GEMINI_API_KEY existed in `.env`, the apply-pipeline tests started making
    # real API calls, hit 429s, and slept through 20s/40s/80s of backoff. The
    # suite went from 90 seconds to over eight minutes and was spending the
    # owner's daily quota while it did.
    #
    # Patched here rather than by unsetting the keys, because Ollama counts as
    # configured unconditionally and the fallback would still leave the tests
    # talking to a socket.
    from packages.llm import router

    original_best = router.best_available
    router.best_available = lambda: "stub"  # type: ignore[assignment]
    yield
    router.best_available = original_best  # type: ignore[assignment]
    if previous is None:
        os.environ.pop("LLM_PROVIDER", None)
    else:
        os.environ["LLM_PROVIDER"] = previous
    for name, value in previous_routes.items():
        if value is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = value
    get_settings.cache_clear()


@pytest.fixture(scope="session", autouse=True)
def _lexical_embedder():
    """Tests score with the embedder CI has, not the one `.env` names.

    `embedding_backend` is read from `.env` through Settings, so on a machine
    where the owner set `EMBEDDING_BACKEND=sentence-transformers` the suite
    loaded the real model while CI — which has no `.env` — ran lexically. Two
    tests written against the lexical backend then failed only locally: one
    asserts the `lexical@2` stamp, the other compares a float64 vector with its
    float32 round trip through pgvector. A suite whose verdict depends on the
    developer's `.env` is not testing the code.

    Session-scoped for the reason `_no_network_llm` is. The cached embedder is
    reset as well, since `get_embedder` keeps the first one it builds.
    """
    import os

    from packages.core.config import get_settings
    from packages.matching.embed import set_embedder

    previous = os.environ.get("EMBEDDING_BACKEND")
    os.environ["EMBEDDING_BACKEND"] = "lexical"
    get_settings.cache_clear()
    set_embedder(None)
    yield
    set_embedder(None)
    if previous is None:
        os.environ.pop("EMBEDDING_BACKEND", None)
    else:
        os.environ["EMBEDDING_BACKEND"] = previous
    get_settings.cache_clear()


@pytest.fixture(scope="session", autouse=True)
def _no_reranker():
    """Tests search without the re-ranker `.env` may name.

    The same hazard as `_lexical_embedder`. The owner's `.env` names
    `CHAT_RERANK_MODEL`, so without this every retrieval test on their machine
    would load a 0.7 GB model and assert an order CI, which has no `.env`,
    never sees. Tests of the re-ranker install a fake one.
    """
    import os

    from packages.core.config import get_settings
    from packages.matching.rerank import get_reranker

    previous = os.environ.get("CHAT_RERANK_MODEL")
    os.environ["CHAT_RERANK_MODEL"] = ""
    get_settings.cache_clear()
    get_reranker.cache_clear()
    yield
    get_reranker.cache_clear()
    if previous is None:
        os.environ.pop("CHAT_RERANK_MODEL", None)
    else:
        os.environ["CHAT_RERANK_MODEL"] = previous
    get_settings.cache_clear()


@pytest.fixture(scope="session", autouse=True)
def _no_qwen_search():
    """A developer's opt-in must never load the real query model in tests."""
    from packages.core.config import get_settings

    names = ("CHAT_QWEN_SEARCH", "CHAT_QWEN_ONLY")
    previous = {name: os.environ.get(name) for name in names}
    for name in names:
        os.environ[name] = "false"
    get_settings.cache_clear()
    yield
    for name, value in previous.items():
        if value is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = value
    get_settings.cache_clear()


@pytest.fixture(scope="session", autouse=True)
def _crawler_stores_every_area() -> Iterator[None]:
    """The owner's `CRAWLER_STORE_SEARCH_AREA_ONLY` must not decide what a test stores.

    With it set in `.env`, `_store` skipped a fixture's Arizona posting and an
    Oracle reader test failed on the owner's machine while passing in CI. A test
    of the opt-in sets it itself.
    """
    from packages.core.config import get_settings

    name = "CRAWLER_STORE_SEARCH_AREA_ONLY"
    previous = os.environ.get(name)
    os.environ[name] = "false"
    get_settings.cache_clear()
    yield
    if previous is None:
        os.environ.pop(name, None)
    else:
        os.environ[name] = previous
    get_settings.cache_clear()


@pytest.fixture(scope="session", autouse=True)
def _postings_of_any_age():
    """Store postings of any age unless a test asks for a limit.

    `posting_max_age_days` measures against the wall clock, and crawler
    fixtures carry fixed dates ("2026-01-15"). Left at the shipped 30 days,
    those tests would pass or fail by the day they ran, and three failed the
    day the limit landed. Tests of the limit pass `max_age_days` explicitly.
    """
    import os

    from packages.core.config import get_settings

    previous = os.environ.get("POSTING_MAX_AGE_DAYS")
    os.environ["POSTING_MAX_AGE_DAYS"] = "0"
    get_settings.cache_clear()
    yield
    if previous is None:
        os.environ.pop("POSTING_MAX_AGE_DAYS", None)
    else:
        os.environ["POSTING_MAX_AGE_DAYS"] = previous
    get_settings.cache_clear()


@pytest.fixture(autouse=True)
def _tmp_audit_trail(tmp_path, monkeypatch):
    """The LLM audit trail lives in its own directory per test.

    The daily quota is derived from that trail — deliberately, so there is one
    authority rather than a counter that can disagree with the record. The
    consequence is that a real day's API usage changes what the tests see:
    after an evaluation run spent the 200-call allowance, a *unit* test that
    mocks its HTTP call still failed with QuotaExceeded, because the quota it
    consulted was the real one.

    The path is patched directly rather than by redirecting `VAULT_ROOT` and
    clearing the settings cache, because that clearing is what made the suite
    slow. One function, one patch, no revalidation.
    """
    from packages.llm import audit

    trail = tmp_path / "secrets" / "llm-audit.jsonl"
    trail.parent.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(audit, "audit_path", lambda: trail)
    yield


@pytest.fixture(autouse=True)
def _synthetic_cloud_contacts(monkeypatch):
    """Transport unit tests never read real contacts or need an implicit DB.

    Privacy tests override the loader with synthetic identities; source-query
    tests exercise read_identifiers against the transactional test session.
    """
    from packages.llm import privacy

    async def empty():
        return privacy.Identifiers()

    monkeypatch.setattr(privacy, "load_identifiers", empty)


@pytest_asyncio.fixture
async def client(committing_sessionmaker, monkeypatch) -> AsyncIterator[AsyncClient]:
    """HTTP client bound to the real app, talking to the test database."""
    import packages.core.db as core_db
    from apps.api.main import app

    monkeypatch.setattr(core_db, "get_sessionmaker", lambda: committing_sessionmaker)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://localhost") as ac:
        yield ac


#: Minimal parseable résumé for fixtures.
_SAMPLE_RESUME = b"""Ada Lovelace
ada@example.com | +1 (555) 555-0100

Summary
Backend engineer.

Experience
Staff Engineer, Analytical Engines Ltd

Skills
Python, PostgreSQL
"""


async def _attach_resume(client: AsyncClient, candidate_id: str, profile_id: str) -> None:
    """Upload a résumé and make it the profile's base.

    Required since the completeness gate learned that every ATS form has a
    mandatory résumé field.
    """
    import io

    created = await client.post(
        "/resumes",
        data={"candidate_id": candidate_id},
        files={"file": ("resume.txt", io.BytesIO(_SAMPLE_RESUME), "text/plain")},
    )
    assert created.status_code == 201, created.text
    linked = await client.post(
        f"/resumes/{created.json()['id']}/set-base", params={"profile_id": profile_id}
    )
    assert linked.status_code == 200, linked.text


@pytest_asyncio.fixture
async def bare_candidate(client: AsyncClient) -> dict[str, str]:
    """Profile fields all filled, but no résumé attached.

    For tests about the résumé requirement itself.
    """
    suffix = uuid.uuid4().hex[:8]
    cand = await client.post(
        "/candidates", json={"name": "Bare Owner", "email": f"bare-{suffix}@example.com"}
    )
    assert cand.status_code == 201, cand.text
    prof = await client.post(
        "/profiles",
        json={
            "candidate_id": cand.json()["id"],
            "label": "bare",
            "phone": "+1-555-0100",
            "location": "Austin, TX",
            "work_auth": "US citizen",
            "needs_sponsorship": False,
        },
    )
    assert prof.status_code == 201, prof.text
    return {"candidate_id": cand.json()["id"], "profile_id": prof.json()["id"]}


@pytest_asyncio.fixture
async def complete_candidate(client: AsyncClient) -> dict[str, str]:
    """A candidate + profile that passes the completeness gate."""
    suffix = uuid.uuid4().hex[:8]
    cand = await client.post(
        "/candidates",
        json={"name": "Test Owner", "email": f"owner-{suffix}@example.com"},
    )
    assert cand.status_code == 201, cand.text
    candidate_id = cand.json()["id"]

    prof = await client.post(
        "/profiles",
        json={
            "candidate_id": candidate_id,
            "label": "backend",
            "phone": "+1-555-0100",
            "location": "Austin, TX",
            "work_auth": "US citizen",
            "needs_sponsorship": False,
        },
    )
    assert prof.status_code == 201, prof.text
    profile_id = prof.json()["id"]
    await _attach_resume(client, candidate_id, profile_id)
    return {"candidate_id": candidate_id, "profile_id": profile_id}


@pytest_asyncio.fixture
async def auto_submit_candidate(client: AsyncClient) -> dict[str, str]:
    """A complete candidate whose profile has opted in to auto-submit.

    Both halves of the gate must be on before anything submits: the global
    AUTO_SUBMIT and this per-profile flag. CLAUDE.md §2.3.
    """
    suffix = uuid.uuid4().hex[:8]
    cand = await client.post(
        "/candidates",
        json={"name": "Auto Owner", "email": f"auto-{suffix}@example.com"},
    )
    assert cand.status_code == 201, cand.text
    candidate_id = cand.json()["id"]

    prof = await client.post(
        "/profiles",
        json={
            "candidate_id": candidate_id,
            "label": "auto",
            "phone": "+1-555-0100",
            "location": "Austin, TX",
            "work_auth": "US citizen",
            "needs_sponsorship": False,
            "auto_submit": True,
        },
    )
    assert prof.status_code == 201, prof.text
    profile_id = prof.json()["id"]
    await _attach_resume(client, candidate_id, profile_id)
    return {"candidate_id": candidate_id, "profile_id": profile_id}


@pytest.fixture
def rust_batch_class() -> Any:
    """`pattern_search_rs.SearchesBatch`, the Rust matcher `make rust` builds.

    Skips where it is not installed, and fails instead under REQUIRE_RUST_MATCHER,
    which CI sets after building it: a skip there would hide a broken build.
    """
    if os.environ.get("REQUIRE_RUST_MATCHER") == "1":
        return importlib.import_module("pattern_search_rs").SearchesBatch
    module = pytest.importorskip(
        "pattern_search_rs", reason="the Rust matcher is optional: make rust"
    )
    return module.SearchesBatch


@pytest.fixture(autouse=True)
def _a_fresh_minute_of_tool_calls():
    """The MCP server counts calls a minute, and a test run makes a day's worth."""
    server = sys.modules.get("apps.mcp.server")
    if server is not None:
        server.gate.reset()
    yield

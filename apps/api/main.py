"""FastAPI app. Localhost only — no auth layer, single user. CLAUDE.md §11."""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.responses import PlainTextResponse

from apps.api.errors import register_error_handlers
from apps.api.middleware import LocalhostOnlyMiddleware, TraceContextMiddleware
from apps.api.routers import (
    analytics,
    application_export,
    applications,
    audit,
    calendar,
    candidates,
    chat,
    chat_gaps,
    chat_stream,
    companies,
    company_issues,
    crawl,
    detect,
    events,
    followups,
    hidden,
    inbox,
    interview,
    interview_anyjob,
    interview_anyjob_memory,
    interview_coach,
    interview_coding,
    interview_coding_review,
    interview_companion,
    interview_companion_audio,
    interview_insights,
    interview_live,
    interview_live_audio,
    interview_live_review,
    judgments,
    kaggle,
    labels,
    matches,
    offers,
    postings,
    profiles,
    projects,
    queue,
    ranking,
    resume_studio,
    resumes,
    search_preferences,
    setup,
    submissions,
    system,
    tailoring,
    tracking,
)
from packages.core.config import get_settings
from packages.core.metrics import (
    PROMETHEUS_CONTENT_TYPE,
    MetricsMiddleware,
    get_metrics_registry,
)

app = FastAPI(
    title="Jobrunner",
    description="Local, single-user job-application agent.",
    version="0.1.0",
)

app.add_middleware(MetricsMiddleware)
app.add_middleware(LocalhostOnlyMiddleware, allow_non_local=get_settings().allow_non_local)
# Added last so it wraps the boundary guard too: refused requests still get an
# identifier the caller can use when reporting what happened.
app.add_middleware(TraceContextMiddleware)

register_error_handlers(app)

app.include_router(detect.router)
app.include_router(candidates.router)
app.include_router(profiles.router)
app.include_router(applications.router)
app.include_router(application_export.router)
app.include_router(followups.router)
app.include_router(projects.router)
app.include_router(resumes.router)
app.include_router(resume_studio.router)
app.include_router(postings.router)
app.include_router(inbox.router)
app.include_router(interview.router)
app.include_router(interview_coach.router)
app.include_router(interview_coding.router)
app.include_router(interview_coding_review.router)
app.include_router(interview_anyjob.router)
app.include_router(interview_anyjob_memory.router)
app.include_router(interview_companion.router)
app.include_router(interview_companion_audio.router)
# Before interview_live: its POST /sessions/{id}/{action} would match /review first.
app.include_router(interview_live_review.router)
app.include_router(interview_insights.router)
app.include_router(interview_live.router)
app.include_router(interview_live_audio.router)
app.include_router(chat.router)
app.include_router(chat_gaps.router)
app.include_router(chat_stream.router)
app.include_router(kaggle.router)
app.include_router(crawl.router)
app.include_router(companies.router)
app.include_router(matches.router)
app.include_router(hidden.router)
app.include_router(labels.router)
app.include_router(judgments.router)
app.include_router(analytics.router)
app.include_router(audit.router)
app.include_router(setup.router)
app.include_router(search_preferences.router)
app.include_router(ranking.router)
app.include_router(tailoring.router)
app.include_router(tracking.router)
app.include_router(offers.router)
app.include_router(calendar.router)
app.include_router(events.router)
app.include_router(submissions.router)
app.include_router(system.router)
app.include_router(queue.router)
app.include_router(company_issues.router)


@app.get("/", tags=["meta"])
async def index() -> dict[str, str]:
    """Where things are, for someone who opened the API's address in a browser.

    `/` had no route, so that returned the 404 envelope, and a 404 from the
    front door reads as an API that is down. Paths rather than absolute URLs
    for what this app serves: it does not know what host it was reached by.
    The dashboard is another process, so that one is the configured address.

    No database call. `/health` is the check; this has to answer when the
    check would fail, to say where the check is.
    """
    return {
        "name": app.title,
        "version": app.version,
        "docs": "/docs",
        "openapi": "/openapi.json",
        "health": "/health",
        "metrics": "/metrics",
        "dashboard": get_settings().dashboard_url,
    }


@app.get("/metrics", tags=["meta"], response_class=PlainTextResponse)
async def metrics() -> PlainTextResponse:
    """Loopback-only Prometheus / OpenMetrics telemetry endpoint."""
    return PlainTextResponse(
        get_metrics_registry().render_prometheus(),
        media_type=PROMETHEUS_CONTENT_TYPE,
    )


@app.get("/health", tags=["meta"])
async def health() -> dict[str, str]:
    """Whether the API is up *and* whether it can reach the database.

    It used to return a hardcoded `{"status": "ok"}`, which answered only "did
    this process start". Postgres could be stopped and this still said ok — so
    anything built on it, a dashboard indicator most of all, would report
    healthy while every page that loads data threw. A health check that cannot
    fail is not a health check.

    Still 200 when the database is down, and the body carries the detail. This
    is a liveness endpoint for one local dashboard, not a load-balancer probe:
    the process *is* answering, and a 503 would make the pill unreachable at
    exactly the moment it has something to say. `status` is `degraded` rather
    than `ok` so a caller reading one field still learns something is wrong.

    Never raises. A failure here must not become a second error on top of the
    one it is trying to report.
    """
    from sqlalchemy import text

    from packages.core import db as core_db

    database = "ok"
    try:
        async with core_db.get_sessionmaker()() as session:
            await session.execute(text("SELECT 1"))
    except Exception:  # noqa: BLE001 - reporting the failure is the whole job
        database = "down"

    return {
        "status": "ok" if database == "ok" else "degraded",
        "api": "ok",
        "database": database,
    }

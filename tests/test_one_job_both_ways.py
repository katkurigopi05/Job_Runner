"""One made-up job, asked about in the terminal and by the dashboard's own requests.

Both go to the real app on the test database. The dashboard's side sends what
`apps/web/src/lib/api.ts` and `studio-api.ts` send, with the pages' own defaults.
"""

from __future__ import annotations

import json
import socket
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

from apps.cli import api
from apps.cli.main import run
from apps.mcp.client import JobrunnerClient
from packages.core.application_review import fingerprint
from packages.core.models import (
    Application,
    Candidate,
    Company,
    InboundMessage,
    Match,
    Posting,
    Profile,
    Project,
    Resume,
    User,
)
from packages.core.models_skill_links import ProjectSkill
from packages.core.storage import get_storage
from packages.export.files import sha256
from packages.llm import router as llm_router
from packages.llm.provider import StubProvider
from packages.tailor.docx_export import render_docx
from packages.tailor.parse import parse_text

AT = datetime(2026, 12, 1, tzinfo=UTC)
LINE = "Built a Python telemetry pipeline that cut report time by 40%."
BETTER = "Built a Python telemetry pipeline that reduced report time by 40%."
INVENTED = "Built a Python and Terraform telemetry pipeline that cut report time by 95%."
NOTE = "use a plainer verb"
BASE = f"""Avery Fiction
avery@example.test | 555-010-4477

Experience
Engineer, Fictional Works
{LINE}

Projects
Paper Mill
Simulated a made-up paper mill in Python.

Skills
Python, PostgreSQL
"""
JOB = "Requirements:\nPython, Docker and Terraform for platform services.\n"
LETTER = "Dear team,\nI build made-up plants.\nAvery Fiction"
MAIL = "Robin Recruiter would like a fictional call."
#: Each is stored for this person, and none may be in a plain export.
PRIVATE = ("Avery Fiction", "avery@example.test", "555-010-4477", "12 Elm St", "145000", MAIL)


@dataclass(frozen=True)
class Job:
    candidate_id: str
    profile_id: str
    posting_id: str
    application_id: str
    base_id: str
    tailored_id: str
    tailored_file: bytes


def _posting(company: Company, number: int, **changed: Any) -> Posting:
    values = {
        "company_id": company.id,
        "url": f"https://jobs.example.test/{number}",
        "title": f"Platform Engineer {number}",
        "location": "San Francisco, CA",
        "description_raw": JOB,
        "first_seen_at": AT,
    }
    return Posting(**{**values, **changed})


async def _resumes(session: Any, candidate_id: uuid.UUID) -> tuple[Resume, Resume, bytes]:
    tailored = render_docx(parse_text(BASE.replace(LINE, BETTER)))
    kept = {1: ("txt", BASE.encode(), BASE), 2: ("docx", tailored, BASE.replace(LINE, BETTER))}
    base, second = (
        Resume(
            candidate_id=candidate_id,
            version=version,
            storage_ref=get_storage().put(f"resumes/{candidate_id}/v{version}/resume.{kind}", data),
            parsed_json=parse_text(words).model_dump(mode="json"),
            created_at=AT + timedelta(days=version),
        )
        for version, (kind, data, words) in kept.items()
    )
    session.add_all([base, second])
    await session.flush()
    return base, second, tailored


async def _feed(session: Any, profile_id: uuid.UUID, company: Company) -> Posting:
    """The job, a better and a worse one, one tied with it, one applied to and one closed."""
    job = _posting(company, 1)
    others = [
        (_posting(company, 2), 0.9),
        (_posting(company, 3), 0.5),
        (_posting(company, 4), 0.2),
        (_posting(company, 5), 0.8),
        (_posting(company, 6, closed_at=AT), 0.7),
    ]
    session.add_all([job, *(posting for posting, _ in others)])
    await session.flush()
    reasons = {"matched_terms": ["python"], "missing_terms": ["docker"], "excluded_by": []}
    session.add_all(
        Match(profile_id=profile_id, posting_id=posting.id, score=score, reasons_json=reasons)
        for posting, score in [(job, 0.5), *others]
    )
    return job


def _parked(tailored: bytes) -> dict[str, Any]:
    answers = {"resume": sha256(tailored), "letter": fingerprint(LETTER)}
    return {
        "unanswered": [{"key": "why", "question": "Why plants?", "kind": "text"}],
        "cover_letter": {"text": LETTER},
        "packet": {
            "form": "form",
            "answers": answers,
            "resume_fields": ["resume"],
            "file_fields": ["resume"],
            "answer_fields": ["letter"],
        },
    }


@pytest.fixture
async def job(worker_session) -> Job:
    session = worker_session
    user = User(email="account@example.test")
    company = Company(name="Imaginary Plants")
    session.add_all([user, company])
    await session.flush()
    candidate = Candidate(user_id=user.id, name="Avery Fiction", email="avery@example.test")
    session.add(candidate)
    await session.flush()
    base, tailored, tailored_file = await _resumes(session, candidate.id)
    profile = Profile(
        candidate_id=candidate.id,
        label="backend",
        base_resume_id=base.id,
        phone="555-010-4477",
        location="12 Elm St, Oakridge, CA 90000",
        work_auth="Fictional work permit",
        salary_expectation="145000",
    )
    project = Project(
        candidate_id=candidate.id,
        external_id="1",
        name="mill-deploy",
        full_name="avery-fic/mill-deploy",
        url="https://github.com/avery-fic/mill-deploy",
        description="Deploys a made-up mill with Docker and Python.",
        language="Python",
        topics_json=["docker", "python"],
        dependency_technologies=["Docker"],
        include=True,
        # Backs the résumé's own entry, which the Studio then prints it in place of.
        resume_entry="Paper Mill",
        synced_at=AT,
    )
    session.add_all([profile, project])
    await session.flush()
    session.add_all(
        ProjectSkill(project_id=project.id, skill=skill, origin="dependency", declared_as=skill)
        for skill in ("docker", "python")
    )
    posting = await _feed(session, profile.id, company)
    owned = {"candidate_id": candidate.id, "profile_id": profile.id}
    application = Application(
        **owned,
        posting_id=posting.id,
        url=posting.url,
        status="needs_review",
        tailored_resume_id=tailored.id,
        review_json=_parked(tailored_file),
        created_at=AT,
        updated_at=AT + timedelta(hours=2),
    )
    session.add_all(
        [
            application,
            # Waits for a code. Made later, and waiting longer.
            Application(
                **owned,
                url="https://jobs.example.test/otp",
                status="needs_otp",
                created_at=AT + timedelta(hours=1),
                updated_at=AT + timedelta(hours=1),
            ),
            Application(**owned, url="https://jobs.example.test/5", status="submitted"),
        ]
    )
    await session.flush()
    session.add(
        InboundMessage(
            candidate_id=candidate.id,
            application_id=application.id,
            from_addr="Robin Recruiter <robin@recruiter.test>",
            subject="A made-up call",
            body=MAIL,
        )
    )
    await session.commit()
    return Job(
        *(str(row.id) for row in (candidate, profile, posting, application, base, tailored)),
        tailored_file,
    )


@pytest.fixture
def terminal(client, monkeypatch, capsys) -> Callable[..., Any]:
    """Run a command against the app and give its exit code, JSON and stderr."""
    from apps.api.main import app

    transport = ASGITransport(app=app, client=("127.0.0.1", 1))
    monkeypatch.setattr(
        api,
        "open_client",
        lambda timeout: JobrunnerClient("http://localhost", transport=transport, timeout=timeout),
    )

    async def command(*argv: str) -> tuple[int, Any, str]:
        capsys.readouterr()
        code = await run([*argv, "--json"])
        out, err = capsys.readouterr()
        return code, json.loads(out) if out else None, err

    return command


async def _matches_page(client: AsyncClient) -> list[dict[str, Any]]:
    """`matchFeedQuery` with no filter chosen."""
    response = await client.get("/matches", params={"include_applied": "false"})
    assert response.status_code == 200, response.text
    return response.json()


def _studio_request(job: Job) -> dict[str, Any]:
    """`wanted` in studio-workspace.tsx, as the page opens, with live checking off.

    Off because it reads GitHub. The terminal never does that.
    """
    return {
        "candidate_id": job.candidate_id,
        "profile_id": job.profile_id,
        "base_resume_id": job.base_id,
        "job_description": JOB,
        "role_track": "swe",
        "selected_project_ids": None,
        "selected_certification_ids": [],
        "include_internships": True,
        "use_model": False,
        "live_projects": False,
        "live_code": False,
        "model_provider": "kaggle",
        "replace_source_projects": True,
    }


async def _studio_draft(client: AsyncClient, job: Job) -> dict[str, Any]:
    response = await client.post("/resumes/synthesize", json=_studio_request(job))
    assert response.status_code == 200, response.text
    return response.json()


async def _studio_line(client: AsyncClient, job: Job, line: dict[str, Any]) -> dict[str, Any]:
    """`lineRequest` in studio-line.ts, with "Configured tailoring model" chosen."""
    asked = _studio_request(job)
    kept = ("candidate_id", "profile_id", "base_resume_id", "job_description", "live_code")
    response = await client.post(
        "/resumes/synthesize/line",
        json={
            **{name: asked[name] for name in kept},
            "selected_certification_ids": asked["selected_certification_ids"],
            "include_internships": asked["include_internships"],
            "model_provider": "configured",
            "ask": {
                "line_id": line["line_id"],
                "current": line["text"],
                "action": "custom",
                "instruction": NOTE,
            },
            "rewrite": None,
        },
    )
    assert response.status_code == 200, response.text
    return response.json()


async def _review_page(client: AsyncClient) -> list[dict[str, Any]]:
    """What `review/page.tsx` shows: every application, then its own filter and order."""
    found = (await client.get("/applications")).json()
    waiting = [row for row in found if row["status"] in ("needs_review", "needs_otp")]
    return sorted(waiting, key=lambda row: row["updated_at"])


# 1. shortlist and explain --------------------------------------------------


async def test_the_shortlist_is_the_matches_page(client, job, terminal) -> None:
    page = await _matches_page(client)
    assert {row["url"].rsplit("/", 1)[-1] for row in page} == {"2", "3", "4"}
    code, found, _ = await terminal("shortlist")
    assert code == 0 and found["matches"] == page
    _, first, _ = await terminal("shortlist", "--limit", "2")
    assert first["matches"] == page[:2]


async def test_explain_gives_the_reasons_the_page_gives(client, job, terminal) -> None:
    for row in await _matches_page(client):
        assert await terminal("explain", row["posting_id"]) == (0, row, "")
    # The page hides a job already applied to. Asked for by id, it is explained.
    applied = (await client.get("/matches", params={"posting_id": job.posting_id})).json()
    code, why, _ = await terminal("explain", job.posting_id)
    assert code == 0 and [why] == applied


# 2. plan -------------------------------------------------------------------


async def test_the_plan_is_the_studios(client, job, terminal) -> None:
    draft = await _studio_draft(client, job)
    code, found, _ = await terminal("plan", job.posting_id)
    assert code == 0
    needs = found["plan"]["top_needs"]
    assert [need["term"] for need in needs] == ["Python", "Docker", "Terraform"]
    # The terminal knows the posting's title. The Studio has only pasted text.
    assert (found["plan"].pop("role"), draft["plan"].pop("role")) == ("platform engineer", None)
    assert found["plan"] == draft["plan"]
    assert [p["name"] for p in found["plan"]["projects"]] == ["mill-deploy"]
    assert needs[1]["sources"][0]["ref"] == "mill-deploy"
    (gap,) = found["plan"]["gaps"]
    assert "Terraform" in gap
    assert found["base_resume_id"] == draft["base_resume_id"] == job.base_id
    assert found["lines"] == [
        {"line_id": line["line_id"], "text": line["text"]}
        for lines in draft["lines"].values()
        for line in lines
        if line["line_id"]
    ]


# 3. propose ----------------------------------------------------------------


@pytest.mark.parametrize("answer", [BETTER, INVENTED], ids=["proposed", "refused"])
async def test_a_proposal_is_the_studios(answer, client, job, terminal, monkeypatch) -> None:
    models: list[StubProvider] = []

    def stub() -> StubProvider:
        models.append(StubProvider({LINE: answer}))
        return models[-1]

    monkeypatch.setattr(llm_router, "tailor_resume", stub)
    draft = await _studio_draft(client, job)
    line = next(row for row in draft["lines"]["experience"] if row["text"] == LINE)
    studio = await _studio_line(client, job, line)
    code, found, err = await terminal("propose", job.posting_id, line["line_id"], NOTE)

    assert found == studio
    assert studio["proposed"] == (BETTER if answer == BETTER else None) and studio["reason"]
    assert code == (0 if answer == BETTER else 1)
    route = (await client.get("/llm/tailoring")).json()
    assert studio["sent_to"] == [route["provider"]] == ["stub"] and "stub" in err
    # The same words reached the model both ways.
    assert len(models) == 2 and models[0].calls == models[1].calls != []


# 4. review -----------------------------------------------------------------


async def test_the_review_list_is_the_queue_and_decides_nothing(client, job, terminal) -> None:
    page = await _review_page(client)
    code, found, _ = await terminal("review")
    assert code == 4 and len(page) == 2
    assert [(r["application_id"], r["status"], r["url"]) for r in found["waiting"]] == [
        (r["id"], r["status"], r["url"]) for r in page
    ]
    assert ["Why plants?"] in [row["questions"] for row in found["waiting"]]
    for argv in (["approve", job.application_id], ["review", job.application_id]):
        assert (await terminal(*argv))[0] == 2
    assert (await terminal("review", "--approve"))[0] == 2
    assert await _review_page(client) == page


# 5. export after approval --------------------------------------------------


async def _exported(terminal: Any, job: Job, folder: Path, *extra: str) -> dict[str, bytes]:
    code, _, err = await terminal("export", job.application_id, str(folder), *extra)
    assert code == 0, err
    return {path.name: path.read_bytes() for path in folder.iterdir()}


async def _approve(client: AsyncClient, job: Job) -> None:
    """The review page's button."""
    response = await client.post(f"/applications/{job.application_id}/review", json=APPROVED)
    assert response.status_code == 200, response.text


APPROVED = {"approve": True, "note": None, "answers": {}}


async def test_the_exported_plan_finds_what_the_studios_does(
    client, job, terminal, tmp_path
) -> None:
    plan = (await _studio_draft(client, job))["plan"]
    decision = (await _exported(terminal, job, tmp_path / "plan"))["decision.md"].decode()
    met, gaps = decision.split("## Needs met")[1].split("## Gaps")
    gaps = gaps.split("\n## ")[0]

    for need in plan["top_needs"]:
        assert (f"- {need['term']} (" in met) == (need["status"] != "gap"), need["term"]
        assert (need["term"] in gaps) == (need["status"] == "gap"), need["term"]
    # Docker is only in the repository linked to this entry.
    assert "- Paper Mill: " in decision and "Docker" in decision.split("projects that fit")[1]


async def test_the_export_is_the_approved_resume(client, job, terminal, tmp_path) -> None:
    before = await _exported(terminal, job, tmp_path / "before")
    assert json.loads(before["history.json"])["approved_resume_id"] is None
    await _approve(client, job)
    private = ("--include-private", "--yes")
    first = await _exported(terminal, job, tmp_path / "first", *private)
    # A newer version, adopted, as the résumé page saves one.
    newer = await client.post(
        f"/resumes/{job.tailored_id}/edit",
        json={"adopt": True, "contact": {}, "sections": {"skills": ["Python, Rust"]}},
    )
    assert newer.status_code == 201, newer.text
    moved = await client.patch(
        f"/profiles/{job.profile_id}", json={"base_resume_id": newer.json()["id"]}
    )
    assert moved.status_code == 200, moved.text
    second = await _exported(terminal, job, tmp_path / "second", *private)

    stored = (await client.get(f"/resumes/{job.tailored_id}/file")).content
    for files in (first, second):
        assert json.loads(files["history.json"])["approved_resume_id"] == job.tailored_id
        assert sha256(files["resume.docx"]) == sha256(stored) == sha256(job.tailored_file)
        assert BETTER in files["resume.txt"].decode() and b"Rust" not in files["resume.txt"]


# 6. no side effects --------------------------------------------------------


_SUMMED = "SELECT count(*), md5(coalesce(string_agg(t::text, '|' ORDER BY t::text), ''))"


async def _tables(sessionmaker: Any) -> dict[str, tuple[int, str]]:
    """A count and a checksum of the rows of every table in the database."""
    async with sessionmaker() as session:
        names = await session.scalars(
            text("SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY 1")
        )
        found = {}
        for name in names.all():
            count, digest = (await session.execute(text(f'{_SUMMED} FROM "{name}" t'))).one()
            found[name] = (count, digest)
    return found


def _stored(root: Path) -> dict[str, str]:
    return {
        str(p.relative_to(root)): sha256(p.read_bytes()) for p in root.rglob("*") if p.is_file()
    }


@pytest.fixture
def reached(engine, monkeypatch) -> list[str]:
    """Every address asked for other than the test database's."""
    found: list[str] = []
    database_port = engine.url.port
    connect, resolve = socket.socket.connect, socket.getaddrinfo

    def guarded_connect(self: socket.socket, address: Any) -> None:
        if self.family != socket.AF_UNIX and address[1] != database_port:
            found.append(f"{address[0]}:{address[1]}")
            raise ConnectionRefusedError(str(address))
        return connect(self, address)

    def guarded_resolve(host: Any, port: Any, *rest: Any, **options: Any) -> Any:
        if port != database_port:
            name = host.decode() if isinstance(host, bytes) else host
            found.append(f"{name}:{port}")
            raise socket.gaierror(str(name))
        return resolve(host, port, *rest, **options)

    monkeypatch.setattr(socket.socket, "connect", guarded_connect)
    monkeypatch.setattr(socket, "getaddrinfo", guarded_resolve)
    return found


async def test_the_guard_on_addresses_sees_a_request(reached) -> None:
    async with AsyncClient() as outside:
        with pytest.raises(httpx.ConnectError):
            await outside.get("http://jobs.example.test/")
        with pytest.raises(httpx.ConnectError):
            await outside.get("http://127.0.0.1:9/")
    assert {"jobs.example.test:80", "127.0.0.1:9"} <= set(reached)


async def test_no_command_changes_a_row_or_a_file_or_calls_out(
    client, job, terminal, committing_sessionmaker, reached, tmp_path
) -> None:
    await _approve(client, job)
    _, planned, _ = await terminal("plan", job.posting_id)
    line = next(row["line_id"] for row in planned["lines"] if row["text"] == LINE)
    folder, storage = tmp_path / "folder", tmp_path / "storage"
    commands = {
        ("status",): 0,
        ("discover", "--preview"): 0,
        ("shortlist",): 0,
        ("explain", job.posting_id): 0,
        ("plan", job.posting_id): 0,
        # The stub has no answer for it, so no change is found.
        ("propose", job.posting_id, line, NOTE): 1,
        ("review",): 4,
        ("export", job.application_id, str(folder)): 0,
        ("export", job.application_id, f"{folder}-private", "--include-private", "--yes"): 0,
        ("export", "--read", str(folder)): 0,
        ("render", job.base_id, "--format", "txt", "--out", str(tmp_path / "a.txt")): 0,
        ("render", job.base_id, "--format", "docx", "--out", str(tmp_path / "a.docx")): 0,
        ("render", job.base_id, "--format", "latex", "--out", str(tmp_path / "a.tex")): 1,
        ("render", job.base_id, "--format", "pdf", "--out", str(tmp_path / "a.pdf")): 1,
    }
    rows, files = await _tables(committing_sessionmaker), _stored(storage)
    assert rows["applications"][0] == 3 and len(files) == 2
    for argv, expected in commands.items():
        code, _, err = await terminal(*argv)
        assert code == expected, (argv, err)
        assert await _tables(committing_sessionmaker) == rows, argv
        assert _stored(storage) == files, argv
    assert reached == []


# 7. private values ---------------------------------------------------------


async def test_private_values_need_both_flags(client, job, terminal, tmp_path) -> None:
    await _approve(client, job)
    plain = await _exported(terminal, job, tmp_path / "plain")
    assert "resume.txt" in plain and not {"resume.docx", "resume.pdf"} & set(plain)
    for name, data in plain.items():
        assert [value for value in PRIVATE if value in data.decode()] == [], name

    refused = tmp_path / "refused"
    code, out, err = await terminal("export", job.application_id, str(refused), "--include-private")
    assert (code, out) == (4, None) and "--yes" in err and not refused.exists()

    private = await _exported(terminal, job, tmp_path / "all", "--include-private", "--yes")
    written = b"\n".join(d for name, d in private.items() if not name.endswith(".docx")).decode()
    assert [value for value in PRIVATE if value not in written] == []
    assert private["resume.docx"] == job.tailored_file

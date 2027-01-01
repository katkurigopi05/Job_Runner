"""Studio routes: evidence in tables, a preview that writes nothing, a save that judges every line.

Against the test database through the real app. No route here calls a model:
`use_model` is left off, and the model path is covered offline in
`test_resume_studio.py`.
"""

from __future__ import annotations

import io
import uuid
from unittest.mock import AsyncMock

import pytest
from docx import Document
from pypdf import PdfReader
from sqlalchemy import func, select

from packages.core.enums import PdfStyle
from packages.core.models import Project, Resume
from packages.core.models_skill_links import ResumeSkill
from packages.github.client import GitHubClient
from packages.github.code_search import SearchResult
from packages.matching.skill_links import link_projects
from packages.tailor.pdf_finish import Finished

INTERNSHIP = {
    "company": "Acme Robotics",
    "role": "Software Engineering Intern",
    "started": "Jun 2025",
    "ended": "Aug 2025",
    "stack": ["Python", "FastAPI", "Docker"],
    "bullets": ["Built a telemetry pipeline that cut report time by 40%."],
    "verified": True,
}
DRAFT_INTERNSHIP = {**INTERNSHIP, "company": "Unconfirmed Labs", "verified": False}
CERTIFICATION = {
    "name": "Certified Kubernetes Administrator",
    "issuer": "The Linux Foundation",
    "issued": "Mar 2025",
    "skills": ["Kubernetes", "Helm"],
    "verified": True,
}
POSTING = "Requirements:\nPython, FastAPI, Docker, Kubernetes and Helm for platform services.\n"


async def _save_evidence(client, profile_id: str) -> dict:  # noqa: ANN001
    response = await client.put(
        f"/profiles/{profile_id}/evidence",
        json={"internships": [INTERNSHIP, DRAFT_INTERNSHIP], "certifications": [CERTIFICATION]},
    )
    assert response.status_code == 200, response.text
    return response.json()


async def _resumes(client, candidate_id: str) -> list[dict]:  # noqa: ANN001
    return (await client.get("/resumes", params={"candidate_id": candidate_id})).json()


async def test_evidence_is_kept_in_order_and_replaced_whole(client, complete_candidate) -> None:
    profile_id = complete_candidate["profile_id"]
    saved = await _save_evidence(client, profile_id)
    assert [i["company"] for i in saved["internships"]] == ["Acme Robotics", "Unconfirmed Labs"]

    loaded = (await client.get(f"/profiles/{profile_id}/evidence")).json()
    assert loaded == saved

    cleared = await client.put(
        f"/profiles/{profile_id}/evidence", json={"internships": [], "certifications": []}
    )
    assert cleared.json()["internships"] == [] and cleared.json()["certifications"] == []


async def test_evidence_is_validated(client, complete_candidate) -> None:
    profile_id = complete_candidate["profile_id"]
    response = await client.put(
        f"/profiles/{profile_id}/evidence",
        json={"internships": [{**INTERNSHIP, "company": ""}], "certifications": []},
    )
    assert response.status_code == 422 or response.json()["error"]["code"] == "invalid_request"


async def test_kaggle_preview_without_a_supported_target_skips_provider(
    client, complete_candidate, monkeypatch
):
    from apps.api.routers import resume_studio

    def forbidden(_name):
        raise AssertionError("there is no supported bullet to send to Kaggle")

    monkeypatch.setattr(resume_studio.llm_router, "build_provider", forbidden)
    response = await client.post(
        "/resumes/synthesize",
        json={
            "candidate_id": complete_candidate["candidate_id"],
            "profile_id": complete_candidate["profile_id"],
            "job_description": "Requirements:\nExperience with COBOL and payroll processing.",
            "use_model": True,
            "model_provider": "kaggle",
        },
    )

    assert response.status_code == 200, response.text
    assert response.json()["calls"] == 0


async def test_a_preview_writes_nothing_and_adds_only_confirmed_records(
    client, complete_candidate
) -> None:
    candidate_id, profile_id = complete_candidate["candidate_id"], complete_candidate["profile_id"]
    await _save_evidence(client, profile_id)
    before = (await client.get(f"/profiles/{profile_id}")).json()
    resumes_before = await _resumes(client, candidate_id)

    response = await client.post(
        "/resumes/synthesize",
        json={
            "candidate_id": candidate_id,
            "profile_id": profile_id,
            "job_description": POSTING,
            "role_track": "cloud_devops",
        },
    )
    assert response.status_code == 200, response.text
    preview = response.json()

    experience = "\n".join(preview["sections"]["experience"])
    assert "Acme Robotics" in experience and "Unconfirmed Labs" not in experience
    assert preview["sections"]["certifications"][0].startswith("Certified Kubernetes Administrator")
    origins = {line["origin"] for line in preview["lines"]["experience"]}
    assert {"resume", "internship"} <= origins
    assert preview["ats_after"]["keywords"] > preview["ats_before"]["keywords"]
    assert preview["calls"] == 0 and preview["tailored_by"] is None
    assert "Cloud / DevOps" not in preview["html"]

    assert (await client.get(f"/profiles/{profile_id}")).json() == before
    assert await _resumes(client, candidate_id) == resumes_before


async def test_a_saved_draft_is_a_new_rendered_version_and_can_be_adopted(
    client, complete_candidate, committing_sessionmaker
) -> None:
    candidate_id, profile_id = complete_candidate["candidate_id"], complete_candidate["profile_id"]
    await _save_evidence(client, profile_id)
    async with committing_sessionmaker() as session:
        repo = Project(
            candidate_id=uuid.UUID(candidate_id),
            external_id="1",
            name="platform-kit",
            url="https://github.com/octocat/platform-kit",
            description="Helm charts for small services",
            language="Python",
            topics_json=["kubernetes"],
        )
        session.add(repo)
        await session.commit()
        repo_id = str(repo.id)

    preview = (
        await client.post(
            "/resumes/synthesize",
            json={
                "candidate_id": candidate_id,
                "profile_id": profile_id,
                "job_description": POSTING,
                "selected_project_ids": [repo_id],
            },
        )
    ).json()
    assert [p["name"] for p in preview["projects"] if p["chosen"]] == ["platform-kit"]

    edited = {**preview["sections"]}
    edited["experience"] = [*edited["experience"], "Mentored two new hires."]
    saved = await client.post(
        "/resumes/synthesize/save",
        json={
            "candidate_id": candidate_id,
            "profile_id": profile_id,
            "base_resume_id": preview["base_resume_id"],
            "selected_project_ids": [repo_id],
            "contact": preview["contact"],
            "sections": edited,
            "owner_edits": ["Mentored two new hires."],
            "adopt": True,
        },
    )
    assert saved.status_code == 201, saved.text
    resume = saved.json()["resume"]
    assert saved.json()["adopted"] is True
    assert (await client.get(f"/profiles/{profile_id}")).json()["base_resume_id"] == resume["id"]

    pdf = await client.get(f"/resumes/{resume['id']}/file")
    text = " ".join(page.extract_text() for page in PdfReader(io.BytesIO(pdf.content)).pages)
    assert "Acme Robotics" in text and "platform-kit" in text and "Mentored two new hires" in text

    exported = await client.get(f"/resumes/{resume['id']}/docx")
    document = Document(io.BytesIO(exported.content))
    assert not document.tables
    words = "\n".join(paragraph.text for paragraph in document.paragraphs)
    assert "platform-kit — Helm charts for small services" in words

    parsed = (await client.get(f"/resumes/{resume['id']}/parsed")).json()["parsed"]
    assert "Mentored two new hires." in parsed["raw_lines"]
    assert parsed["resume_studio"]["project_ids"] == [repo_id]

    # A saved Studio version is a base résumé, so the skill graph links it.
    async with committing_sessionmaker() as session:
        linked = await session.scalars(
            select(ResumeSkill.skill).where(ResumeSkill.resume_id == uuid.UUID(resume["id"]))
        )
        assert "python" in set(linked)


async def test_a_line_nothing_backs_is_refused_and_nothing_is_saved(
    client, complete_candidate, committing_sessionmaker
) -> None:
    candidate_id, profile_id = complete_candidate["candidate_id"], complete_candidate["profile_id"]
    preview = (
        await client.post(
            "/resumes/synthesize",
            json={"candidate_id": candidate_id, "job_description": POSTING},
        )
    ).json()
    count = len(await _resumes(client, candidate_id))

    sections = {**preview["sections"]}
    sections["experience"] = [*sections["experience"], "Led a Kubernetes migration for 40 teams."]
    refused = await client.post(
        "/resumes/synthesize/save",
        json={
            "candidate_id": candidate_id,
            "profile_id": profile_id,
            "base_resume_id": preview["base_resume_id"],
            "contact": preview["contact"],
            "sections": sections,
            "rewrites": [
                {
                    "original": "Staff Engineer, Analytical Engines Ltd",
                    "tailored": "Led a Kubernetes migration for 40 teams.",
                }
            ],
            "adopt": True,
        },
    )
    assert refused.status_code == 400
    assert "Led a Kubernetes migration" in refused.json()["error"]["message"]
    assert len(await _resumes(client, candidate_id)) == count


async def test_an_evidence_only_private_repository_cannot_be_printed(
    client, complete_candidate, committing_sessionmaker
) -> None:
    candidate_id = complete_candidate["candidate_id"]
    async with committing_sessionmaker() as session:
        hidden = Project(
            candidate_id=uuid.UUID(candidate_id),
            external_id="2",
            name="secret-harness",
            url="https://github.com/octocat/secret-harness",
            description="Private evaluation harness",
            is_private=True,
        )
        session.add(hidden)
        await session.commit()
        hidden_id = str(hidden.id)
        before = await session.scalar(select(func.count()).select_from(Project))

    preview = (
        await client.post(
            "/resumes/synthesize",
            json={
                "candidate_id": candidate_id,
                "job_description": POSTING,
                "selected_project_ids": [hidden_id],
            },
        )
    ).json()
    pick = next(p for p in preview["projects"] if p["id"] == hidden_id)
    assert not pick["chosen"] and pick["held_back"] == "evidence only"
    assert "secret-harness" not in preview["html"]

    refused = await client.post(
        "/resumes/synthesize/save",
        json={
            "candidate_id": candidate_id,
            "base_resume_id": preview["base_resume_id"],
            "selected_project_ids": [hidden_id],
            "contact": preview["contact"],
            "sections": preview["sections"],
        },
    )
    assert refused.status_code == 400 and "evidence only" in refused.json()["error"]["message"]
    async with committing_sessionmaker() as session:
        assert await session.scalar(select(func.count()).select_from(Project)) == before


async def test_a_studio_request_for_another_candidates_resume_is_refused(
    client, complete_candidate
) -> None:
    response = await client.post(
        "/resumes/synthesize",
        json={
            "candidate_id": complete_candidate["candidate_id"],
            "base_resume_id": str(uuid.uuid4()),
            "job_description": POSTING,
        },
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_request"


async def test_live_code_preview_review_save_and_pdf(
    client, complete_candidate, committing_sessionmaker, monkeypatch
) -> None:
    from packages.github.code_search import search_code
    from packages.matching.requirements import extract
    from packages.matching.skill_vocab import CODE_SKILLS
    from tests.test_github_code import LAMBDA, MockRepository

    candidate_id = complete_candidate["candidate_id"]
    profile_id = complete_candidate["profile_id"]
    jd = "Requirements:\n- AWS Lambda, Docker and Kubernetes"
    mock = MockRepository(
        {
            "src/lambda.py": LAMBDA,
            "README.md": "Docker is described here.\n",
        }
    )

    async def retrieve(text, projects):
        return await search_code(
            projects, extract(text, vocabulary=CODE_SKILLS).skills, github=mock.client()
        )

    monkeypatch.setattr("apps.api.routers.resume_studio.retrieve_evidence", retrieve)
    async with committing_sessionmaker() as session:
        project = Project(
            candidate_id=uuid.UUID(candidate_id),
            external_id="17",
            name="example",
            full_name="owner/example",
            url="https://github.com/owner/example",
            description="A project example.",
            language="Python",
            topics_json=[],
        )
        session.add(project)
        await session.commit()
        project_id = str(project.id)

    body = {
        "candidate_id": candidate_id,
        "profile_id": profile_id,
        "job_description": jd,
        "selected_project_ids": [project_id],
    }
    before = await _resumes(client, candidate_id)
    legacy = await client.post("/resumes/synthesize", json=body)
    assert legacy.status_code == 200 and legacy.json()["code_review"] is None
    assert mock.requests == []

    response = await client.post("/resumes/synthesize", json={**body, "live_code": True})
    assert response.status_code == 200, response.text
    preview = response.json()
    review = preview["code_review"]
    needs = {item["skill"]: item for item in review["requirements"]}
    assert "contribution unconfirmed" in needs["aws_lambda"]["status"]
    assert needs["docker"]["status"] == "unsubstantiated by implementation"
    assert needs["kubernetes"]["status"] == "no verified match"
    assert len(review["suggestions"]) == 1
    suggestion = review["suggestions"][0]
    wording = suggestion["wording"][1]
    assert wording not in preview["html"] and await _resumes(client, candidate_id) == before

    save = {
        **body,
        "live_code": True,
        "base_resume_id": preview["base_resume_id"],
        "sections": preview["sections"],
        "contact": preview["contact"],
    }
    approval = {
        "finding_id": suggestion["finding_id"],
        "entry": None,
        "wording": wording,
        "contribution_confirmed": True,
    }
    invalid = [
        {"code_approvals": [{**approval, "contribution_confirmed": False}]},
        {"code_approvals": [{**approval, "wording": "Led a production Lambda migration."}]},
        {"code_approvals": [{**approval, "entry": "Unrelated employer"}]},
        {
            "sections": {
                **save["sections"],
                "experience": [*save["sections"]["experience"], wording],
            }
        },
    ]
    invalid.append(
        {
            "code_approvals": [approval],
            "owner_edits": [wording],
            "sections": {
                **save["sections"],
                "experience": [*save["sections"]["experience"], wording],
            },
        }
    )
    for changes in invalid:
        refused = await client.post("/resumes/synthesize/save", json={**save, **changes})
        assert refused.status_code in {400, 422}, refused.text
    assert await _resumes(client, candidate_id) == before

    # Rejection is represented by withholding approval. A later change to the
    # branch also invalidates a previously reviewed finding.
    rejected = await client.post("/resumes/synthesize/save", json=save)
    assert rejected.status_code == 201, rejected.text
    mock.commit = "e" * 40
    stale = await client.post(
        "/resumes/synthesize/save",
        json={**save, "code_approvals": [approval]},
    )
    assert stale.status_code == 400 and "new preview" in stale.text
    mock.commit = "a" * 40

    approved = await client.post(
        "/resumes/synthesize/save",
        json={**save, "code_approvals": [approval]},
    )
    assert approved.status_code == 201, approved.text
    for saved in [rejected, approved]:
        resume_id = saved.json()["resume"]["id"]
        pdf = await client.get(f"/resumes/{resume_id}/file")
        extracted = " ".join(
            page.extract_text() for page in PdfReader(io.BytesIO(pdf.content)).pages
        )
        assert (wording in " ".join(extracted.split())) is (saved is approved)
        assert "/blob/" not in extracted and "src/lambda.py" not in extracted
    approved_id = approved.json()["resume"]["id"]
    parsed = (await client.get(f"/resumes/{approved_id}/parsed")).json()["parsed"]
    assert f"• {wording}" in parsed["sections"]["projects"]
    assert parsed["resume_studio"]["github_code_approvals"][0]["commit_sha"] == mock.commit
    # The save's own check is kept for skill-gap answers: public, commit-pinned
    # findings only, never wording. A save that re-checked nothing keeps none.
    findings = parsed["resume_studio"]["github_code_findings"]
    assert suggestion["finding_id"] in {item["id"] for item in findings}
    assert all(item["commit_sha"] == mock.commit for item in findings)
    assert all(f"/blob/{mock.commit}/" in item["url"] for item in findings)
    assert all("wording" not in item for item in findings)
    rejected_id = rejected.json()["resume"]["id"]
    unchecked = (await client.get(f"/resumes/{rejected_id}/parsed")).json()["parsed"]
    assert "github_code_findings" not in unchecked["resume_studio"]
    profile = (await client.get(f"/profiles/{profile_id}")).json()
    assert profile["base_resume_id"] == preview["base_resume_id"]


async def test_live_code_invalid_pdf_is_never_saved(
    client, complete_candidate, monkeypatch
) -> None:
    candidate_id = complete_candidate["candidate_id"]
    before = await _resumes(client, candidate_id)
    response = await client.post(
        "/resumes/synthesize",
        json={"candidate_id": candidate_id, "job_description": POSTING, "live_code": True},
    )
    assert response.status_code == 200, response.text
    preview = response.json()
    monkeypatch.setattr(
        "apps.api.routers.resume_studio.render_finished",
        lambda *args: Finished(b"broken PDF", 1, PdfStyle.STANDARD),
    )
    rejected = await client.post(
        "/resumes/synthesize/save",
        json={
            "candidate_id": candidate_id,
            "base_resume_id": preview["base_resume_id"],
            "live_code": True,
            "sections": preview["sections"],
            "contact": preview["contact"],
        },
    )
    assert rejected.status_code >= 400 and await _resumes(client, candidate_id) == before


# ---- Saved evidence first (brief 211) ----

#: The real one, so a second `_github` in a test replaces the first.
_GITHUB_INIT = GitHubClient.__init__


def _github(monkeypatch, repos: dict[str, dict], *, truncated: bool = False) -> list:
    """GitHub answering for each repository by full name; anything else is a 404."""
    import httpx

    from tests.test_github_live import handler_factory

    handlers = {
        name: handler_factory(repo=repo, truncated=truncated)[0] for name, repo in repos.items()
    }
    requests: list = []

    def handle(request):
        requests.append(request)
        for name, handler in handlers.items():
            if f"/{name}" in request.url.path:
                return handler(request)
        return httpx.Response(404, json={})

    def patched(self, token=None, **kwargs):
        _GITHUB_INIT(self, token, transport=httpx.MockTransport(handle))

    monkeypatch.setattr(GitHubClient, "__init__", patched)
    return requests


async def _add_projects(sessionmaker, candidate_id: str, **external_ids: str) -> dict[str, str]:
    async with sessionmaker() as session:
        rows = [
            Project(
                candidate_id=uuid.UUID(candidate_id),
                external_id=external_id,
                name=name,
                full_name=f"owner/{name}",
                url=f"https://github.com/owner/{name}",
                description="A Python and FastAPI service.",
                language="Python",
                topics_json=[],
                dependency_technologies=["FastAPI"],
            )
            for name, external_id in external_ids.items()
        ]
        session.add_all(rows)
        await session.flush()
        await link_projects(session, uuid.UUID(candidate_id))
        await session.commit()
        return {row.name: str(row.id) for row in rows}


def _repo(name: str, external_id: int, **changes) -> dict:
    from tests.test_github_live import REPO

    return {
        **REPO,
        "id": external_id,
        "name": name,
        "full_name": f"owner/{name}",
        "html_url": f"https://github.com/owner/{name}",
        "description": "A Python and FastAPI service.",
        **changes,
    }


async def test_with_live_options_off_nothing_leaves_the_machine(
    client, complete_candidate, committing_sessionmaker, monkeypatch
) -> None:
    import httpx

    from apps.api.routers import resume_studio

    candidate_id = complete_candidate["candidate_id"]
    await _add_projects(committing_sessionmaker, candidate_id, example="17")
    calls: list[str] = []

    def forbid(name: str):
        def forbidden(*_args, **_kwargs):
            calls.append(name)
            raise AssertionError(f"{name} was called with every live option off")

        return forbidden

    monkeypatch.setattr(resume_studio, "refresh_projects", forbid("refresh_projects"))
    monkeypatch.setattr(resume_studio, "retrieve_evidence", forbid("retrieve_evidence"))
    monkeypatch.setattr(resume_studio.llm_router, "build_provider", forbid("build_provider"))
    monkeypatch.setattr(resume_studio.llm_router, "tailor_resume", forbid("tailor_resume"))
    # The test client speaks ASGI, so any real transport is a call out.
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", forbid("async http"))
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", forbid("http"))

    response = await client.post(
        "/resumes/synthesize",
        json={
            "candidate_id": candidate_id,
            "profile_id": complete_candidate["profile_id"],
            "job_description": POSTING,
            "model_provider": "kaggle",
            "replace_source_projects": True,
        },
    )

    assert response.status_code == 200, response.text
    preview = response.json()
    assert calls == [] and preview["calls"] == 0
    assert [p["name"] for p in preview["projects"] if p["chosen"]] == ["example"]
    assert preview["evidence_state"] == "saved"
    assert preview["evidence_saved_at"] is not None
    # The plan is read from the same saved evidence, with the same zero calls.
    plan = preview["plan"]
    assert plan["resume_id"] == preview["base_resume_id"] and plan["posting_id"] is None
    assert [need["term"] for need in plan["top_needs"]] == ["Python", "FastAPI", "Docker"]
    printed = {line for lines in preview["sections"].values() for line in lines}
    assert {line["text"] for line in plan["lead_with"]} <= printed


async def test_a_failed_live_check_is_never_shown_as_checked(
    client, complete_candidate, committing_sessionmaker, monkeypatch
) -> None:
    candidate_id = complete_candidate["candidate_id"]
    await _add_projects(committing_sessionmaker, candidate_id, good="17", gone="18")
    body = {"candidate_id": candidate_id, "job_description": POSTING, "live_projects": True}

    _github(monkeypatch, {"owner/good": _repo("good", 17)})
    partial = (await client.post("/resumes/synthesize", json=body)).json()
    assert [p["name"] for p in partial["projects"]] == ["good"]
    assert partial["evidence_state"] == "partial"
    assert "1 failed" in partial["project_evidence"]

    _github(monkeypatch, {})
    none = (await client.post("/resumes/synthesize", json=body)).json()
    assert none["projects"] == [] and none["evidence_state"] == "unchecked"

    _github(monkeypatch, {"owner/good": _repo("good", 17), "owner/gone": _repo("gone", 18)})
    whole = (await client.post("/resumes/synthesize", json=body)).json()
    assert whole["evidence_state"] == "checked"


async def test_a_repository_read_only_in_part_is_not_called_checked(
    client, complete_candidate, committing_sessionmaker, monkeypatch
) -> None:
    candidate_id = complete_candidate["candidate_id"]
    await _add_projects(committing_sessionmaker, candidate_id, good="17")
    _github(monkeypatch, {"owner/good": _repo("good", 17)}, truncated=True)

    response = await client.post(
        "/resumes/synthesize",
        json={"candidate_id": candidate_id, "job_description": POSTING, "live_projects": True},
    )

    preview = response.json()
    assert "1 had partial file coverage" in preview["project_evidence"]
    assert preview["evidence_state"] == "partial"


async def test_a_live_code_check_that_reached_nothing_is_not_called_checked(
    client, complete_candidate, monkeypatch
) -> None:
    async def nothing(_text, _projects):
        return SearchResult(limitations=["GitHub could not be reached."])

    monkeypatch.setattr("apps.api.routers.resume_studio.retrieve_evidence", nothing)
    response = await client.post(
        "/resumes/synthesize",
        json={
            "candidate_id": complete_candidate["candidate_id"],
            "job_description": POSTING,
            "live_code": True,
        },
    )
    assert response.status_code == 200, response.text
    preview = response.json()
    assert preview["evidence_state"] is None
    assert preview["code_review"]["findings"] == []
    assert preview["code_review"]["limitations"] == ["GitHub could not be reached."]


async def test_saving_a_live_draft_checks_each_repository_is_still_the_same_one(
    client, complete_candidate, committing_sessionmaker, monkeypatch
) -> None:
    candidate_id = complete_candidate["candidate_id"]
    ids = await _add_projects(committing_sessionmaker, candidate_id, good="17")
    _github(monkeypatch, {"owner/good": _repo("good", 17)})
    preview = (
        await client.post(
            "/resumes/synthesize",
            json={"candidate_id": candidate_id, "job_description": POSTING, "live_projects": True},
        )
    ).json()
    body = {
        "candidate_id": candidate_id,
        "base_resume_id": preview["base_resume_id"],
        "selected_project_ids": [ids["good"]],
        "contact": preview["contact"],
        "sections": preview["sections"],
        "live_projects": True,
    }
    before = await _resumes(client, candidate_id)

    # The same name now belongs to another repository, then it goes private.
    for changed in (_repo("good", 99), _repo("good", 17, private=True)):
        requests = _github(monkeypatch, {"owner/good": changed})
        refused = await client.post("/resumes/synthesize/save", json=body)
        assert refused.status_code == 400, refused.text
        assert requests, "the save must ask GitHub again"
        assert await _resumes(client, candidate_id) == before

    # A draft from saved evidence still needs the project to be the owner's.
    foreign = {**body, "live_projects": False, "selected_project_ids": [str(uuid.uuid4())]}
    assert (await client.post("/resumes/synthesize/save", json=foreign)).status_code == 400

    _github(monkeypatch, {"owner/good": _repo("good", 17)})
    saved = await client.post("/resumes/synthesize/save", json=body)
    assert saved.status_code == 201, saved.text


LINE = "Built a telemetry pipeline that cut report time by 40%."


async def _line_request(client, ids: dict, monkeypatch, *answers: str, locked: str = "", **changes):  # noqa: ANN001, ANN202
    """Ask for one change to the confirmed internship's bullet, with a scripted model."""
    from apps.api.routers import resume_studio

    await _save_evidence(client, ids["profile_id"])
    draft = await client.post("/resumes/synthesize", json={**ids, "job_description": POSTING})
    preview = draft.json()
    index = preview["sections"]["experience"].index(LINE)
    if locked:
        changes = {"line_id": f"{locked}:0", "current": preview["sections"][locked][0]}
    calls: list[str] = []

    class Model:
        name = "scripted"

        async def complete(self, _system: str, user: str, **_options: object) -> str:
            calls.append(user)
            return answers[len(calls) - 1]

    monkeypatch.setattr(resume_studio.llm_router, "tailor_resume", Model)
    ask = {"line_id": f"experience:{index}", "current": LINE, "action": "clearer"}
    response = await client.post(
        "/resumes/synthesize/line",
        json={
            **ids,
            "base_resume_id": preview["base_resume_id"],
            "job_description": POSTING,
            "ask": {**ask, **changes},
        },
    )
    return response, calls


async def test_one_line_is_proposed_and_nothing_is_saved(
    client, complete_candidate, monkeypatch
) -> None:
    before = await _resumes(client, complete_candidate["candidate_id"])
    better = "Built a telemetry pipeline that reduced report time by 40%."
    response, calls = await _line_request(client, complete_candidate, monkeypatch, better)
    assert response.status_code == 200, response.text
    found = response.json()
    assert (found["original"], found["proposed"]) == (LINE, better)
    assert found["sent_to"] == ["scripted"] and len(calls) == 1
    assert await _resumes(client, complete_candidate["candidate_id"]) == before


async def test_a_line_that_moved_on_is_a_conflict(client, complete_candidate, monkeypatch) -> None:
    response, calls = await _line_request(
        client, complete_candidate, monkeypatch, current="Built a pipeline."
    )
    assert response.status_code == 409 and calls == []
    assert response.json()["error"]["code"] == "invalid_state"


async def test_a_locked_line_is_refused_without_a_call(
    client, complete_candidate, monkeypatch
) -> None:
    response, calls = await _line_request(
        client, complete_candidate, monkeypatch, locked="certifications"
    )
    assert response.status_code == 400 and calls == []


BETTER = "Built a telemetry pipeline that reduced report time by 40%."
#: The confirmed internship backs one of these postings' skills and not the other's.
POSTINGS = {"targets": POSTING, "no targets": "Requirements:\nTerraform and Ansible.\n"}


async def _line_draft(client, ids: dict, monkeypatch, *, live: bool, posting: str) -> dict:  # noqa: ANN001
    """The save of a previewed draft whose internship bullet a scripted model changed."""
    from apps.api.routers import resume_studio

    await _save_evidence(client, ids["profile_id"])
    monkeypatch.setattr(resume_studio, "retrieve_evidence", AsyncMock(return_value=SearchResult()))
    asked = {**ids, "job_description": posting, "live_code": live}
    preview = (await client.post("/resumes/synthesize", json=asked)).json()
    line = next(row for row in preview["lines"]["experience"] if row["text"] == LINE)

    class Model:
        name = "scripted"

        async def complete(self, *_prompt: str, **_options: object) -> str:
            return BETTER

    monkeypatch.setattr(resume_studio.llm_router, "tailor_resume", Model)
    ask = {"line_id": line["line_id"], "current": LINE, "action": "clearer"}
    asked = {**asked, "base_resume_id": preview["base_resume_id"]}
    found = await client.post("/resumes/synthesize/line", json={**asked, "ask": ask})
    assert found.json()["proposed"] == BETTER, found.text
    experience = [BETTER if text == LINE else text for text in preview["sections"]["experience"]]
    return {
        **asked,
        "contact": preview["contact"],
        "sections": {**preview["sections"], "experience": experience},
        "line_edits": [{"line_id": line["line_id"], "original": LINE, "tailored": BETTER}],
        "tailored_by": "scripted",
    }


@pytest.mark.parametrize("posting", POSTINGS.values(), ids=POSTINGS)
@pytest.mark.parametrize("live", [False, True], ids=["saved evidence", "live code"])
async def test_an_accepted_line_saves_and_an_altered_one_does_not(
    client, complete_candidate, committing_sessionmaker, monkeypatch, live: bool, posting: str
) -> None:
    save = await _line_draft(client, complete_candidate, monkeypatch, live=live, posting=posting)
    before = await _resumes(client, complete_candidate["candidate_id"])
    experience = save["sections"]["experience"]
    [edit] = save["line_edits"]
    for altered in (BETTER.replace("40%", "60%"), f"Used terraform. {BETTER}", "Led 40 teams."):
        sections = {
            **save["sections"],
            "experience": [altered if text == BETTER else text for text in experience],
        }
        # Altered in the draft alone, and in the edit sent beside it too.
        for edits in ([edit], [{**edit, "tailored": altered}], []):
            refused = await client.post(
                "/resumes/synthesize/save", json={**save, "sections": sections, "line_edits": edits}
            )
            assert refused.status_code == 400, altered
    unread = await client.post("/resumes/synthesize/save", json={**save, "job_description": None})
    assert unread.status_code == 400
    assert await _resumes(client, complete_candidate["candidate_id"]) == before

    saved = await client.post("/resumes/synthesize/save", json=save)
    assert saved.status_code == 201, saved.text
    resume = saved.json()["resume"]
    async with committing_sessionmaker() as session:
        row = await session.get(Resume, uuid.UUID(resume["id"]))
        assert row.tailored_by == "scripted"
    parsed = (await client.get(f"/resumes/{resume['id']}/parsed")).json()["parsed"]
    assert BETTER in parsed["sections"]["experience"]
    assert LINE not in parsed["sections"]["experience"]


@pytest.mark.parametrize("live", [False, True], ids=["saved evidence", "live code"])
async def test_a_changed_line_saves_only_once_and_under_its_own_employer(
    client, complete_candidate, monkeypatch, live: bool
) -> None:
    save = await _line_draft(
        client, complete_candidate, monkeypatch, live=live, posting=POSTINGS["no targets"]
    )
    before = await _resumes(client, complete_candidate["candidate_id"])
    experience = save["sections"]["experience"]
    others = [text for text in experience if text != BETTER]
    other_employer = "Data Analyst, Example Works  Jan 2021 - Dec 2023"
    elsewhere = [other_employer, BETTER, *others]
    under_both = [other_employer, BETTER, *experience]
    twice = [line for text in experience for line in ([text] * 2 if text == BETTER else [text])]
    for lines in (elsewhere, under_both, twice):
        body = {
            **save,
            "sections": {**save["sections"], "experience": lines},
            "owner_edits": [other_employer],
        }
        refused = await client.post("/resumes/synthesize/save", json=body)
        assert refused.status_code == 400, lines
        assert "different employer or project" in refused.json()["error"]["message"]
    assert await _resumes(client, complete_candidate["candidate_id"]) == before


async def test_only_a_bullet_that_describes_work_is_named_as_one_to_change(
    client, complete_candidate
) -> None:
    await _save_evidence(client, complete_candidate["profile_id"])
    body = {**complete_candidate, "job_description": POSTING}
    preview = (await client.post("/resumes/synthesize", json=body)).json()
    named = {
        row["text"]: row["line_id"]
        for rows in preview["lines"].values()
        for row in rows
        if row["line_id"]
    }
    assert LINE in named and all(i.startswith(("experience:", "projects:")) for i in named.values())
    assert not any("Acme Robotics" in text for text in named)


SAMPLE = "Zanzibar mornings suit me. I ran Kubernetes and cut costs by 60%."


async def _editorial(client, ids: dict, monkeypatch, answer: str, **changes) -> tuple[dict, dict]:  # noqa: ANN001, ANN003
    """An editorial preview from a scripted model, and the save the page makes of it."""
    from apps.api.routers import resume_studio

    await _save_evidence(client, ids["profile_id"])
    monkeypatch.setattr(resume_studio, "retrieve_evidence", AsyncMock(return_value=SearchResult()))

    class Model:
        name = "scripted"

        async def complete(self, _system: str, user: str, **_options: object) -> str:
            return answer if LINE in user else user.split("\n")[1]

    monkeypatch.setattr(resume_studio.llm_router, "tailor_resume", Model)
    asked = {**ids, "job_description": POSTING, **changes}
    body = {**asked, "editorial": True, "writing_sample": SAMPLE}
    response = await client.post("/resumes/synthesize", json=body)
    assert response.status_code == 200, response.text
    preview = response.json()
    edited = {b["original"] for b in preview["bullets"] if b["status"] == "edited"}
    save = {
        **asked,
        "base_resume_id": preview["base_resume_id"],
        "contact": preview["contact"],
        "sections": preview["sections"],
        "rewrites": [],
        "line_edits": [
            {"line_id": row["line_id"], "original": row["original"], "tailored": row["text"]}
            for rows in preview["lines"].values()
            for row in rows
            if row["original"] in edited
        ],
        "tailored_by": preview["tailored_by"],
    }
    return preview, save


@pytest.mark.parametrize("live", [False, True], ids=["saved evidence", "live code"])
async def test_an_editorial_draft_saves_and_an_altered_one_is_refused(
    client, complete_candidate, monkeypatch, live: bool
) -> None:
    preview, save = await _editorial(
        client, complete_candidate, monkeypatch, BETTER, live_code=live
    )
    assert BETTER in preview["sections"]["experience"] and preview["tailored_by"] == "scripted"
    [edit] = save["line_edits"]
    altered = BETTER.replace("40%", "60%")
    experience = [altered if t == BETTER else t for t in save["sections"]["experience"]]
    for edits in ([edit], [{**edit, "tailored": altered}]):
        sections = {**save["sections"], "experience": experience}
        refused = await client.post(
            "/resumes/synthesize/save", json={**save, "sections": sections, "line_edits": edits}
        )
        assert refused.status_code == 400

    saved = await client.post("/resumes/synthesize/save", json=save)
    assert saved.status_code == 201, saved.text
    kept = (await client.get(f"/resumes/{saved.json()['resume']['id']}/parsed")).text
    assert BETTER in kept and "Zanzibar" not in kept + str(preview)


async def test_a_sample_is_not_evidence_for_a_draft(
    client, complete_candidate, monkeypatch
) -> None:
    taken = f"{BETTER[:-1]} and costs by 60% on Kubernetes."
    preview, _ = await _editorial(client, complete_candidate, monkeypatch, taken)
    assert LINE in preview["sections"]["experience"]
    assert "60%" not in str(preview["sections"]) + preview["html"]


async def test_a_sample_too_long_is_refused_without_repeating_it(
    client, complete_candidate
) -> None:
    body = {**complete_candidate, "job_description": POSTING, "editorial": True}
    refused = await client.post(
        "/resumes/synthesize", json={**body, "writing_sample": "Zanzibar " * 300}
    )
    assert refused.status_code in (400, 422) and "Zanzibar" not in refused.text


async def test_with_the_mode_off_its_other_inputs_change_nothing(
    client, complete_candidate, monkeypatch
) -> None:
    from apps.api.routers import resume_studio

    def forbidden() -> None:
        raise AssertionError("the mode is off")

    monkeypatch.setattr(resume_studio.llm_router, "tailor_resume", forbidden)
    await _save_evidence(client, complete_candidate["profile_id"])
    body = {**complete_candidate, "job_description": POSTING}
    plain = await client.post("/resumes/synthesize", json=body)
    off = await client.post(
        "/resumes/synthesize", json={**body, "editorial": False, "writing_sample": SAMPLE}
    )
    assert plain.status_code == 200 and plain.content == off.content


async def _save_in(client, ids: dict, preview: dict, layout: str | None) -> dict:  # noqa: ANN001
    saved = await client.post(
        "/resumes/synthesize/save",
        json={
            **ids,
            "base_resume_id": preview["base_resume_id"],
            "contact": preview["contact"],
            "sections": preview["sections"],
            "layout": layout,
        },
    )
    assert saved.status_code == 201, saved.text
    return saved.json()


async def test_a_draft_is_saved_and_later_edited_in_the_layout_picked_for_it(
    client, complete_candidate
) -> None:
    await _save_evidence(client, complete_candidate["profile_id"])
    asked = {**complete_candidate, "job_description": POSTING}
    preview = (await client.post("/resumes/synthesize", json=asked)).json()

    files, records = {}, {}
    for picked in (None, "standard", "compact", "ats"):
        saved = await _save_in(client, complete_candidate, preview, picked)
        resume_id = saved["resume"]["id"]
        assert saved["layout"] == (picked or "standard")
        files[picked] = (await client.get(f"/resumes/{resume_id}/file")).content
        records[picked] = (await client.get(f"/resumes/{resume_id}/parsed")).json()["parsed"]
        assert records[picked]["resume_layout"] == saved["layout"]
        assert records[picked].get("resume_layout_picked", False) is (picked is not None)
    text = {name: PdfReader(io.BytesIO(pdf)).pages[0].extract_text() for name, pdf in files.items()}
    assert text[None] == text["standard"]
    assert len({text["standard"], text["compact"], text["ats"]}) == 3

    latex = await client.get(f"/resumes/{resume_id}/latex")
    assert latex.status_code == 200 and ".tex" in latex.headers["content-disposition"]
    assert latex.text.startswith("% Written by JobRunner and not compiled there")
    assert "telemetry pipeline that cut report time by 40\\%" in latex.text
    # An uploaded résumé too, since its file prints nothing its record lacks.
    uploaded = await client.get(f"/resumes/{preview['base_resume_id']}/latex")
    assert uploaded.status_code == 200

    edited = await client.post(
        f"/resumes/{resume_id}/edit",
        json={"contact": preview["contact"], "sections": preview["sections"]},
    )
    assert edited.status_code == 201, edited.text
    again = (await client.get(f"/resumes/{edited.json()['id']}/parsed")).json()["parsed"]
    assert (again["resume_layout"], again["resume_layout_picked"]) == ("ats", True)

    unknown = await client.post(
        "/resumes/synthesize/save", json={**complete_candidate, "layout": "poster"}
    )
    assert unknown.is_client_error

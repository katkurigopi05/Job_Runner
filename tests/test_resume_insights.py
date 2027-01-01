"""Résumé insights use stored facts and leave their inputs untouched."""

import uuid
from datetime import date

import pytest

from packages.tailor.insights import build_insights
from packages.tailor.parse import ParsedResume
from packages.tailor.transferable import TRANSFERABLE_SKILLS
from tests.approving import approve


def build(source, candidate, **kwargs):
    return build_insights(
        uuid.UUID(int=1),
        ParsedResume(sections=source),
        ParsedResume(sections=candidate),
        posting_title="Senior Engineer",
        posting_text="Requirements:\n5+ years of professional experience. Kotlin. Kafka.",
        today=date(2026, 12, 20),
        **kwargs,
    )


def test_dated_experience_uses_union_and_excludes_internships():
    experience = [
        "Software Engineer | Example | Jan 2020 – Dec 2022",
        "Software Engineer | Other | Jan 2022 – Dec 2023",
        "Software Engineering Intern | Example | Jan 2018 – Dec 2019",
    ]
    insight = build({"experience": experience}, {"experience": experience})
    assert insight.seniority.level == "senior"
    assert insight.seniority.years_required == 5
    assert insight.seniority.years_dated == 4
    assert insight.seniority.gap == "below"
    assert len(insight.seniority.internships) == 1


def test_rewrite_finding_is_stable_and_strengthening_is_listed():
    source = {"experience": ["Contributed to the Java service with 50 endpoints."]}
    candidate = {"experience": ["Led the Java service with 500 endpoints."]}
    first = build(source, candidate)
    assert first == build(source, candidate)
    assert first.seniority.years_dated is None
    assert first.seniority.raised_lines
    assert [(finding.kind, finding.severity) for finding in first.contradictions] == [
        ("fact_changed", "blocking")
    ]
    owner = build(source, candidate, origin="owner_edit")
    assert owner.contradictions[0].severity == "info"
    assert not owner.seniority.raised_lines


def test_transferable_requires_attributed_skill():
    assert not build({}, {}).transferable
    spark = {"skills": ["Apache Spark (PySpark, Spark SQL/DataFrames)"]}
    insight = build(spark, spark)
    pair = next(pair for pair in insight.transferable if pair.posting_term == "Kafka")
    assert pair.backed_skill == "Apache Spark"
    assert pair.source.excerpt == "Apache Spark (PySpark, Spark SQL/DataFrames)"


@pytest.mark.parametrize(("term", "skill", "reason"), TRANSFERABLE_SKILLS)
def test_every_transferable_pair_needs_its_own_backed_skill(term, skill, reason):
    def pairs(resume):
        insight = build_insights(
            uuid.UUID(int=1),
            resume,
            resume,
            posting_title="Engineer",
            posting_text=f"Requirements:\n- Experience with {term}.",
            today=date(2026, 12, 20),
        )
        return [
            (pair.posting_term, pair.backed_skill, pair.reason) for pair in insight.transferable
        ]

    assert pairs(ParsedResume(sections={"skills": [skill]})) == [(term, skill, reason)]
    assert pairs(ParsedResume(sections={"skills": ["Git"]})) == []
    assert pairs(ParsedResume(sections={"skills": [skill, term]})) == []


def test_date_findings_are_distinct_from_experience_totals():
    experience = [
        "Engineer | Alpha | Jan 2020 – Dec 2022",
        "Engineer | Beta | Jan 2022 – Dec 2023",
        "Engineer | Gamma | Jan 2025 – Dec 2024",
        "Research Assistant | University | Jan 2010 – Dec 2020",
    ]
    insight = build({"experience": experience}, {"experience": experience})
    assert {finding.kind: finding.severity for finding in insight.contradictions} == {
        "date_order": "warning",
        "date_overlap": "info",
    }
    assert len(insight.seniority.academic_research) == 1
    assert insight.seniority.years_dated == 4


def test_summary_and_tenure_use_source_experience_by_skill():
    source = {"experience": ["Engineer | Acme | Jan 2022 – Dec 2023", "Built Java services."]}
    candidate = {**source, "summary": ["8 years of Java. Skilled in Kubernetes."]}
    insight = build(source, candidate)
    findings = {finding.kind: finding.severity for finding in insight.contradictions}
    assert findings["summary_unbacked"] == "blocking"
    assert findings["tenure_claim"] == "blocking"
    owner = build(source, candidate, origin="owner_edit", mode="off")
    assert all(finding.severity == "warning" for finding in owner.contradictions)


def test_protected_answers_remain_unchanged():
    from packages.tailor.insights import ProtectedAnswers

    answers = ProtectedAnswers(work_authorization="US citizen", sponsorship=False)
    source = {"additional": ["Work authorization: other", "Sponsorship: Yes"]}
    insight = build(source, source, answers=answers, origin="owner_edit")
    assert len(insight.contradictions) == 2
    assert {finding.kind for finding in insight.contradictions} == {"profile_mismatch"}
    assert {finding.severity for finding in insight.contradictions} == {"blocking"}
    assert source["additional"] == ["Work authorization: other", "Sponsorship: Yes"]
    assert answers.work_authorization == "US citizen"


def test_dropped_technology_and_guard_off_diff():
    from packages.tailor.diff import LineChange

    original = "Built Java and Python services."
    edited = "Built Java and Kotlin services."
    reason = "takes 'Kotlin' from the posting"
    insight = build(
        {"experience": [original]},
        {"experience": [edited]},
        mode="off",
        stored_diff=[LineChange(original=original, tailored=edited, unverified=[reason])],
    )
    assert len(insight.explanations) == 1
    assert [term.term for term in insight.explanations[0].terms] == [reason]
    assert insight.contradictions[0].kind == "fact_dropped"
    assert insight.contradictions[0].severity == "blocking"


async def test_acknowledgment_and_approval_follow_current_version(
    client,
    complete_candidate,
    committing_sessionmaker,
):
    from packages.core.enums import ApplicationStatus
    from packages.core.models import Application, ApplicationEvent, Profile, Resume
    from packages.tailor.insights import REVIEW_BASIS_KEY, ReviewBasis

    created = await client.post(
        "/applications",
        json={**complete_candidate, "url": "https://example.com/jobs/insights"},
    )
    assert created.status_code == 201
    application_id = uuid.UUID(created.json()["id"])
    path = f"/applications/{application_id}"
    assert (await client.get(f"{path}/resume/insights")).json()["error"]["code"] == "invalid_state"

    async def attach(version_number, *, profile_mismatch=False):
        async with committing_sessionmaker() as session:
            application = await session.get(Application, application_id)
            profile = await session.get(Profile, application.profile_id)
            source = await session.get(Resume, profile.base_resume_id)
            parsed = ParsedResume.model_validate(source.parsed_json)
            parsed.sections["summary"] = ["Skilled in Kubernetes."]
            if profile_mismatch:
                parsed.sections["additional"] = ["Sponsorship: yes"]
            version = Resume(
                candidate_id=application.candidate_id,
                version=version_number,
                storage_ref=f"fixture-{application_id}-{version_number}",
                parsed_json={
                    **parsed.model_dump(mode="json"),
                    REVIEW_BASIS_KEY: ReviewBasis(
                        source_resume_id=source.id,
                        guard="on",
                    ).model_dump(mode="json"),
                },
            )
            session.add(version)
            await session.flush()
            application.status = ApplicationStatus.NEEDS_REVIEW.value
            application.tailored_resume_id = version.id
            session.add(
                ApplicationEvent(
                    application_id=application.id,
                    type="resume_tailored",
                    payload_json={"resume_id": str(version.id)},
                )
            )
            await session.commit()
            return str(version.id)

    version = await attach(2)
    read = await client.get(f"{path}/resume/insights")
    assert read.status_code == 200
    assert read.json()["tailored_version_id"] == version
    findings = read.json()["contradictions"]
    finding = next(item for item in findings if item["kind"] == "summary_unbacked")
    refused = await approve(client, path)
    assert refused.status_code == 409
    assert refused.json()["error"]["code"] == "invalid_state"
    endpoint = f"{path}/resume/insights/acknowledgments"
    body = {"tailored_version_id": version, "finding_id": finding["id"]}
    first = await client.post(endpoint, json=body)
    second = await client.post(endpoint, json=body)
    assert first.status_code == 201
    assert second.status_code == 200
    assert first.json() == second.json()
    assert (await approve(client, path)).status_code == 200

    newer = await attach(3, profile_mismatch=True)
    assert (await client.post(endpoint, json=body)).json()["error"]["code"] == "invalid_state"
    historical = await client.get(f"{path}/resume/insights", params={"version_id": version})
    assert historical.status_code == 200
    assert any(item["acknowledged_at"] for item in historical.json()["contradictions"])
    assert (await approve(client, path)).status_code == 409
    findings = (await client.get(f"{path}/resume/insights")).json()["contradictions"]
    protected = next(item for item in findings if item["kind"] == "profile_mismatch")
    mismatch = await client.post(
        endpoint,
        json={
            "tailored_version_id": newer,
            "finding_id": protected["id"],
        },
    )
    assert mismatch.status_code == 409
    assert "cannot be acknowledged" in mismatch.json()["error"]["message"]
    absent = await client.get(f"{path}/resume/insights", params={"version_id": str(uuid.uuid4())})
    assert absent.json()["error"]["code"] == "not_found"
    invalid = await client.post(endpoint, json={"tailored_version_id": "malformed"})
    assert invalid.json()["error"]["code"] == "invalid_request"


def test_project_evidence_has_file_provenance_and_cannot_back_an_employer():
    from packages.tailor.insights import InsightSource

    original = "Built a Java service."
    edited = "Built a Java service in Kotlin."
    citation = InsightSource(
        kind="repo_evidence",
        ref="Tools/build.gradle:19",
        excerpt='"org.jetbrains.kotlin"',
    )
    source = {"projects": ["Tools", original], "experience": ["Built a Python service."]}
    project = build(
        source,
        {**source, "projects": ["Tools", edited]},
        linked={"tools": "Kotlin"},
        project_sources={"tools": {"Kotlin": citation}},
    )
    assert project.explanations[0].terms[0].source == citation
    employer = build(
        source,
        {**source, "experience": ["Built a Python service in Kotlin."]},
        linked={"tools": "Kotlin"},
        project_sources={"tools": {"Kotlin": citation}},
        mode="off",
    )
    assert all(term.source is None for term in employer.explanations[0].terms)
    assert employer.explanations[0].terms


def test_owner_edit_keeps_unmodified_rewrite_findings():
    source = {"experience": ["Built Java services for 50 users."]}
    rewritten = {"experience": ["Built Java services for 500 users."]}
    current = {**rewritten, "skills": ["Java"]}
    insight = build(
        source,
        current,
        origin="owner_edit",
        original_rewrite=ParsedResume(sections=rewritten),
    )
    assert [(item.kind, item.origin, item.severity) for item in insight.contradictions] == [
        ("fact_changed", "rewrite", "blocking"),
    ]


def test_profile_employment_dates_are_compared_as_dates():
    from packages.tailor.insights import ProtectedAnswers

    answers = ProtectedAnswers(employment_history=["Engineer | Acme | January 2020 to Dec 2022"])
    same = {"experience": ["Engineer | Acme | Jan 2020 – December 2022"]}
    different = {"experience": ["Engineer | Acme | Jan 2020 – December 2023"]}
    assert not build(same, same, answers=answers).contradictions
    finding = build(same, different, answers=answers).contradictions[-1]
    assert (finding.kind, finding.severity) == ("profile_mismatch", "blocking")


async def test_mcp_inspection_requests_insights_for_the_same_version(monkeypatch):
    from apps.mcp import server as module

    version = str(uuid.uuid4())
    application = str(uuid.uuid4())
    calls = []

    async def request(method, path, **kwargs):
        calls.append((method, path, kwargs))
        if not kwargs:
            return {"resume_id": version, "is_tailored": True, "sections": {"skills": ["Python"]}}
        return {"tailored_version_id": version}

    monkeypatch.setattr(module, "_call", request)
    result = await module.inspect_application_resume(application)
    assert result["insights"]["tailored_version_id"] == version
    assert result["resume_id"] == version and result["sections"] == {"skills": ["Python"]}
    assert calls[-1] == (
        "GET",
        f"/applications/{application}/resume/insights",
        {"params": {"version_id": version}},
    )


async def test_repo_sync_collects_only_parser_backed_evidence():
    import httpx

    from packages.github.client import GitHubClient, Repository

    files = {
        "requirements.txt": "# README mentions Kotlin\nDjango>=5.0\nredis\n",
        "app.py": "# import redis\nimport django\n",
    }

    def handler(request: httpx.Request) -> httpx.Response:
        if "/git/trees/" in request.url.path:
            tree = [{"path": path, "type": "blob"} for path in files]
            return httpx.Response(200, json={"tree": tree})
        return httpx.Response(200, text=files[request.url.path.split("/main/", 1)[1]])

    repository = Repository.from_api(
        {
            "id": 1,
            "name": "site",
            "full_name": "octocat/site",
            "html_url": "https://github.com/octocat/site",
            "default_branch": "main",
        }
    )
    evidence = []
    client = GitHubClient(transport=httpx.MockTransport(handler))
    found = await client.repository_technologies(repository, citations=evidence)

    assert found == ["Django", "Python"]
    assert [(item.technology, item.path, item.line, item.excerpt) for item in evidence] == [
        ("Django", "app.py", 2, "django"),
        ("Python", "app.py", None, "app.py"),
    ]


def test_review_leaves_render_and_guard_off_prompt_identical():
    from packages.tailor.assemble import AssemblyOptions, assemble_html
    from packages.tailor.guard import SourceCorpus
    from packages.tailor.keywords import analyze
    from packages.tailor.rewrite import _user_prompt

    source = ParsedResume(sections={"skills": ["Apache Spark"], "summary": ["Builds Spark jobs."]})
    posting = "Requirements:\nKafka."
    tailored = source.model_copy(deep=True)
    before = assemble_html(tailored, None, AssemblyOptions()).encode()
    prompt = _user_prompt(
        "Builds Spark jobs.",
        posting,
        analyze(posting, SourceCorpus.from_resume(source)),
        enforced=False,
    )
    insight = build_insights(
        uuid.UUID(int=1),
        source,
        tailored,
        posting_title="Engineer",
        posting_text=posting,
        today=date(2026, 12, 20),
        mode="off",
    )
    assert insight.transferable
    assert assemble_html(tailored, None, AssemblyOptions()).encode() == before
    assert (
        _user_prompt(
            "Builds Spark jobs.",
            posting,
            analyze(posting, SourceCorpus.from_resume(source)),
            enforced=False,
        )
        == prompt
    )
    assert insight.transferable[0].reason not in prompt


async def test_mcp_approval_propagates_the_api_hold(monkeypatch):
    import pytest
    from mcp.server.elicitation import AcceptedElicitation
    from pydantic import BaseModel

    from apps.mcp import server as module
    from apps.mcp.client import ApiCallFailed

    application_id = uuid.uuid4()

    class OwnerDecision(BaseModel):
        owner_approval: bool = True

    class API:
        async def request(self, method, path, **kwargs):
            assert method == "POST"
            assert path == f"/applications/{application_id}/review"
            assert kwargs["json"]["approve"] is True
            raise ApiCallFailed("invalid_state", "Approval held by 1 résumé finding.", 409)

    monkeypatch.setattr(module, "_client", API())
    with pytest.raises(module.ToolError, match="invalid_state: Approval held by 1"):
        await module.approve_application(
            str(application_id),
            AcceptedElicitation(data=OwnerDecision()),
        )

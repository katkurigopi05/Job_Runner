"""Merged contributions: what is listed, what is left out, and that it backs nothing.

No test reaches GitHub: every request is answered by a MockTransport.
"""

from __future__ import annotations

import ast
import uuid
from pathlib import Path

import httpx
import pytest
from httpx import AsyncClient
from sqlalchemy import func, select

from packages.core.models import Base, Project
from packages.github.client import GitHubClient, GitHubError, RateLimited
from packages.github.contributions import MAX_CONTRIBUTIONS, read_merged_contributions
from packages.tailor.evidence import linked_evidence
from packages.tailor.guard import SourceCorpus, check
from packages.tailor.parse import ParsedResume

ME = "wren-fixture"
ROOT = Path(__file__).resolve().parents[1]


def _pull(number: int, repository: str = "northwind/parcels", **changes) -> dict:
    """One pull request, as both of GitHub's answers describe it."""
    values = {
        "author": ME,
        "title": f"Fix the label parser ({number})",
        "merged_at": f"2026-11-{number:02d}T10:00:00Z",
        "files": 3,
        "now_owned_by": repository.split("/")[0],
        **changes,
    }
    owner, name = repository.split("/")
    return {
        "item": {
            "number": number,
            "repository_url": f"https://api.github.com/repos/{repository}",
            "user": {"login": values["author"]},
        },
        "path": f"/repos/{repository}/pulls/{number}",
        "detail": {
            "title": values["title"],
            "user": {"login": values["author"]},
            "merged_at": values["merged_at"],
            "changed_files": values["files"],
            "base": {
                "repo": {
                    "full_name": f"{values['now_owned_by']}/{name}",
                    "owner": {"login": values["now_owned_by"]},
                }
            },
        },
    }


class FakeGitHub:
    def __init__(self, *pulls: dict, found: int | None = None, incomplete: bool = False) -> None:
        self.pulls = pulls
        self.found = len(pulls) if found is None else found
        self.incomplete = incomplete
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.url.path == "/search/issues":
            return httpx.Response(
                200,
                json={
                    "total_count": self.found,
                    "incomplete_results": self.incomplete,
                    "items": [pull["item"] for pull in self.pulls],
                },
            )
        details = {pull["path"]: pull["detail"] for pull in self.pulls}
        return httpx.Response(200, json=details[request.url.path])


def _client(handler) -> GitHubClient:  # noqa: ANN001
    return GitHubClient(transport=httpx.MockTransport(handler))


@pytest.fixture
def github(monkeypatch):
    """Answer the API's own client from a fake, set per test."""
    held: dict = {}
    real_init = GitHubClient.__init__

    def patched(self, token=None, **kwargs) -> None:  # noqa: ANN001
        real_init(self, None, **{**kwargs, "transport": httpx.MockTransport(held["handler"])})

    monkeypatch.setattr(GitHubClient, "__init__", patched)
    return lambda handler: held.update(handler=handler)


async def test_a_merged_pull_request_is_reported_newest_first() -> None:
    fake = FakeGitHub(_pull(4), _pull(9, files=12))

    result = await read_merged_contributions(_client(fake), ME)

    newest = result.contributions[0]
    assert newest.repository == "northwind/parcels"
    assert newest.url == "https://github.com/northwind/parcels/pull/9"
    assert newest.title == "Fix the label parser (9)"
    assert newest.merged_at.isoformat() == "2026-11-09T10:00:00+00:00"
    assert newest.files_changed == 12
    assert [c.url[-1] for c in result.contributions] == ["9", "4"]
    assert result.complete and result.read_at.tzinfo is not None
    query = fake.requests[0].url.params["q"]
    assert query == f"type:pr is:merged author:{ME} -user:{ME}"


@pytest.mark.parametrize(
    "left_out",
    [
        _pull(2, f"{ME}/own-work"),
        _pull(2, f"{ME.upper()}/their-fork"),
        _pull(2, author="somebody-else"),
        _pull(2, now_owned_by=ME),  # moved to the owner after GitHub indexed it
        _pull(2, merged_at=None),
    ],
)
async def test_what_the_search_should_not_have_returned_is_left_out(left_out: dict) -> None:
    result = await read_merged_contributions(_client(FakeGitHub(_pull(1), left_out)), ME)

    assert [c.url for c in result.contributions] == ["https://github.com/northwind/parcels/pull/1"]


async def test_a_list_that_is_not_the_whole_says_so() -> None:
    many = await read_merged_contributions(
        _client(FakeGitHub(_pull(1), found=MAX_CONTRIBUTIONS + 1)), ME
    )
    cut_short = await read_merged_contributions(_client(FakeGitHub(incomplete=True)), ME)

    assert (many.found, many.complete) == (MAX_CONTRIBUTIONS + 1, False)
    assert not cut_short.complete


@pytest.mark.parametrize("name", ["", "wren fixture", "x repo:a/b", "-wren", "a" * 40])
async def test_a_name_that_is_not_a_login_sends_nothing(name: str) -> None:
    fake = FakeGitHub()
    with pytest.raises(GitHubError, match="not a GitHub username"):
        await read_merged_contributions(_client(fake), name)
    assert fake.requests == []


async def test_a_limit_halfway_through_is_not_a_short_list() -> None:
    whole = FakeGitHub(_pull(1), _pull(2))

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/pulls/2"):
            return httpx.Response(403, headers={"x-ratelimit-remaining": "0"})
        return whole(request)

    with pytest.raises(RateLimited):
        await read_merged_contributions(_client(handler), ME)


def _unreachable(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("no route", request=request)


@pytest.mark.parametrize(
    ("handler", "status", "said"),
    [
        (lambda _: httpx.Response(429), 429, "rate limit is reached, so nothing was read"),
        (lambda _: httpx.Response(422, json={}), 400, "no user it can search"),
        (lambda _: httpx.Response(502), 400, "GitHub returned 502"),
        (lambda _: httpx.Response(200, text="<html>"), 400, "could not be read"),
        (lambda _: httpx.Response(200, json={"items": None}), 400, "could not be read"),
        (_unreachable, 400, "could not be reached"),
    ],
)
async def test_a_failure_is_said_plainly(
    client: AsyncClient, github, handler, status: int, said: str
) -> None:
    github(handler)

    response = await client.get("/projects/contributions", params={"username": ME})

    assert response.status_code == status
    assert said in response.json()["error"]["message"]


async def _row_counts(session) -> dict[str, int]:
    return {
        table.name: await session.scalar(select(func.count()).select_from(table)) or 0
        for table in Base.metadata.sorted_tables
    }


async def test_a_contribution_naming_kafka_does_not_let_a_bullet_say_kafka(
    client: AsyncClient, worker_session, complete_candidate, github
) -> None:
    candidate_id = uuid.UUID(complete_candidate["candidate_id"])
    resume = ParsedResume.model_validate(
        {
            "contact": {"name": "Wren Fixture"},
            "sections": {
                "experience": [
                    "Platform Engineer, Northwind Freight  Jan 2023 – May 2025",
                    "Built a parcel scanner in Python.",
                ],
                "projects": ["Parcel Stream", "Built a replay tool in Python."],
            },
        }
    )
    project = Project(
        candidate_id=candidate_id,
        external_id="1",
        name="parcel-stream",
        url="https://github.com/wren-fixture/parcel-stream",
        language="Python",
        resume_entry="Parcel Stream",
    )
    worker_session.add(project)
    await worker_session.commit()
    before = await _row_counts(worker_session)
    github(FakeGitHub(_pull(1, title="Add a Kafka consumer")))

    response = await client.get("/projects/contributions", params={"username": ME})

    assert "Kafka" in response.json()["contributions"][0]["title"]
    await worker_session.rollback()
    assert await _row_counts(worker_session) == before
    linked = await linked_evidence(worker_session, candidate_id)
    corpus = SourceCorpus.from_resume(resume, linked=linked)
    scope = next(item for item in corpus.items if "replay" in item.text)
    assert check("Built a replay tool in Python.", corpus, scope=scope).ok
    assert not check("Built a replay tool in Python and Kafka.", corpus, scope=scope).ok
    assert not check("Built a replay tool in Python and Kafka.", corpus).ok
    # The same word in a linked repository's own files does back it, so the
    # refusal above is about where the word came from.
    project.dependency_technologies = ["Kafka"]
    await worker_session.commit()
    linked = await linked_evidence(worker_session, candidate_id)
    backed = SourceCorpus.from_resume(resume, linked=linked)
    scope = next(item for item in backed.items if "replay" in item.text)
    assert check("Built a replay tool in Python and Kafka.", backed, scope=scope).ok


def test_only_the_page_route_reads_contributions() -> None:
    """Nothing that builds a corpus, a prompt or a project may import it."""
    importers = set()
    for folder in ("packages", "apps", "scripts"):
        for path in (ROOT / folder).rglob("*.py"):
            if "node_modules" in path.parts:
                continue
            source = path.read_text()
            if "contributions" not in source:
                continue
            for node in ast.walk(ast.parse(source)):
                names = (
                    [f"{node.module}.{alias.name}" for alias in node.names]
                    if isinstance(node, ast.ImportFrom)
                    else [alias.name for alias in node.names]
                    if isinstance(node, ast.Import)
                    else []
                )
                if any(name.startswith("packages.github.contributions") for name in names):
                    importers.add(path.relative_to(ROOT).as_posix())
    assert importers == {"apps/api/routers/projects.py"}

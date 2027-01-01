"""Read the owner's own repositories from the GitHub API.

Scope is deliberately narrow: this fetches repositories belonging to one
account — the owner's — and nothing else. It is not a crawler and does not
follow links off GitHub.

Everything it returns is *reported by GitHub verbatim*. Nothing here
summarizes, rewrites, or infers what a project does. A repository with no
description comes back with no description; §2.1 makes inventing one a bug,
not a nicety.

Unauthenticated requests are limited to 60/hour. Set GITHUB_TOKEN (a
read-only token) for 5000/hour and to include private repositories. The
token is sent to GitHub's own two hosts and nowhere else; it is never
stored, logged or put in an error.
"""

from __future__ import annotations

import asyncio
import io
import re
import tarfile
from collections.abc import Callable, Iterator
from datetime import datetime
from typing import Any
from urllib.parse import quote

import httpx
import structlog
from pydantic import BaseModel, Field

from packages.github.file_evidence import (
    is_notebook_path,
    is_workbook_path,
    languages_in,
    notebook_technologies,
    workbook_technologies,
)
from packages.github.infrastructure import declared_in, evidence_order, is_infrastructure_path
from packages.github.manifests import is_manifest_path, packages_in, technologies
from packages.github.technology_evidence import TechnologyEvidence
from packages.github.usage import Use, configured, is_use_path, uses_in

log = structlog.get_logger(__name__)

API_ROOT = "https://api.github.com"

#: File contents come from here, not the contents API: the API answers in
#: base64 and every file costs one of the 60 unauthenticated calls an hour.
RAW_ROOT = "https://raw.githubusercontent.com"

#: Dependency, container and CI files read per repository, shallowest first.
#: A monorepo with a package.json per package is covered well before this.
MAX_MANIFESTS = 25

#: All the bytes read from one repository's files. Past it the rest are left
#: unread: a repository that large is declaring nothing a person typed.
MAX_EVIDENCE_BYTES = 2_000_000

#: A dependency file larger than this is not one a person wrote.
MAX_MANIFEST_BYTES = 512_000

#: Workbooks and notebooks are read smallest first, and once one workbook
#: shows Excel the rest are not fetched (`file_evidence.py`). Their bytes are
#: counted apart from the dependency files', so coursework cannot crowd out a
#: `requirements.txt`.
MAX_WORKBOOKS = 8
MAX_WORKBOOK_BYTES = 5_000_000
MAX_NOTEBOOKS = 40
MAX_NOTEBOOK_BYTES = 3_000_000
MAX_WORK_FILE_BYTES = 25_000_000

#: Code files read one by one to see which declared packages are used. A
#: repository with more is read from one download of the whole of it.
MAX_RAW_CODE_FILES = 80

#: A code file larger than this is data or a bundle.
MAX_CODE_FILE_BYTES = 1_000_000

#: The compressed download, and what is unpacked from it into memory.
MAX_ARCHIVE_BYTES = 100_000_000
MAX_UNPACKED_BYTES = 200_000_000

#: GitHub caps this at 100.
PAGE_SIZE = 100

#: Refuse to page forever if the account is enormous.
MAX_PAGES = 10


class GitHubError(Exception):
    """The API call failed or was refused."""


class TransientGitHubError(GitHubError):
    """A transient upstream GitHub failure (5xx) that can be retried."""


class RateLimited(GitHubError):
    """Out of API quota. Unauthenticated is 60/hour."""


class Repository(BaseModel):
    """One repository, exactly as GitHub reported it."""

    external_id: str
    name: str
    full_name: str
    url: str
    homepage: str | None = None
    description: str | None = None
    language: str | None = None
    topics: list[str] = Field(default_factory=list)
    stars: int = 0
    forks: int = 0
    is_fork: bool = False
    is_archived: bool = False
    is_private: bool = False
    pushed_at: datetime | None = None
    default_branch: str | None = None
    #: The account the repository sits under. Another account's, for a
    #: repository the owner only collaborates on.
    owner_login: str | None = None

    @classmethod
    def from_api(cls, payload: dict[str, Any]) -> Repository:
        return cls(
            external_id=str(payload["id"]),
            name=payload["name"],
            full_name=payload.get("full_name") or payload["name"],
            url=payload["html_url"],
            homepage=payload.get("homepage") or None,
            description=payload.get("description") or None,
            language=payload.get("language") or None,
            topics=list(payload.get("topics") or []),
            stars=payload.get("stargazers_count", 0) or 0,
            forks=payload.get("forks_count", 0) or 0,
            is_fork=bool(payload.get("fork")),
            is_archived=bool(payload.get("archived")),
            is_private=bool(payload.get("private")),
            pushed_at=payload.get("pushed_at"),
            default_branch=payload.get("default_branch") or None,
            owner_login=(payload.get("owner") or {}).get("login") or None,
        )


class GitHubClient:
    """Minimal read-only client. One account, repositories only."""

    def __init__(
        self,
        token: str | None = None,
        *,
        api_root: str = API_ROOT,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = 20.0,
    ) -> None:
        self.api_root = api_root.rstrip("/")
        self.token = token
        self._transport = transport
        self._timeout = timeout

    def _headers(self) -> dict[str, str]:
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "jobrunner",
        }
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        return headers

    async def list_repositories(
        self, username: str, *, include_private: bool = False
    ) -> list[Repository]:
        """Every repository for `username`, newest push first.

        With a token, `/user/repos` is used so private repositories are
        visible, including ones the owner collaborates on under another
        account; without one, only the public listing is available.
        """
        if include_private and not self.token:
            raise GitHubError("include_private requires a GITHUB_TOKEN")

        path = "/user/repos" if include_private else f"/users/{username}/repos"
        repositories: list[Repository] = []

        async with httpx.AsyncClient(
            transport=self._transport, timeout=self._timeout, headers=self._headers()
        ) as client:
            for page in range(1, MAX_PAGES + 1):
                params: dict[str, Any] = {
                    "per_page": PAGE_SIZE,
                    "page": page,
                    "sort": "pushed",
                    "direction": "desc",
                }
                if include_private:
                    params["affiliation"] = "owner,collaborator"
                    params["visibility"] = "all"
                else:
                    params["type"] = "owner"

                response = await client.get(f"{self.api_root}{path}", params=params)
                self._raise_for_status(response)

                batch = response.json()
                if not isinstance(batch, list):
                    raise GitHubError("unexpected response shape from GitHub")
                repositories.extend(Repository.from_api(item) for item in batch)

                if len(batch) < PAGE_SIZE:
                    break

        log.info("github_repos_fetched", username=username, count=len(repositories))
        return repositories

    async def repository_technologies(
        self,
        repository: Repository,
        *,
        citations: list[TechnologyEvidence] | None = None,
    ) -> list[str]:
        """What `repository`'s own files show it uses, by résumé name.

        One API call (the tree listing), and a second for a repository with
        more than `MAX_RAW_CODE_FILES` code files. From the tree: the languages
        its source files are written in, by extension. From the raw host: its
        dependency, container and CI files, at most `MAX_MANIFESTS` of them and
        `MAX_EVIDENCE_BYTES` in all, then its workbooks and notebooks within
        their own budget (`file_evidence.py`). A declared package counts once
        the code uses it (`usage.py`). A rate limit is raised, never read as
        "uses nothing". A tree GitHub answers in an unexpected shape
        reads as nothing.
        """
        branch = repository.default_branch or "HEAD"
        async with httpx.AsyncClient(
            transport=self._transport, timeout=self._timeout, headers=self._headers()
        ) as client:
            blobs = await self._tree(client, repository, branch)
            raw = _RawFiles(client, repository.full_name, branch)
            manifests = sorted(
                (path for path in blobs if is_manifest_path(path) or is_infrastructure_path(path)),
                key=evidence_order,
            )[:MAX_MANIFESTS]
            declared, named = await _declared(raw, manifests, citations)
            used = await self._used(client, repository, branch, raw, blobs, declared)
            worked = await _work_files(raw, blobs, citations)

        languages = languages_in(blobs)
        if citations is not None:
            citations.extend(
                TechnologyEvidence(
                    technology=name,
                    path=use.path,
                    line=use.line,
                    excerpt=use.package if use.line else use.path[:200],
                )
                for use in used
                for name in technologies([use.package])
            )
            remaining = set(languages)
            for path in sorted(blobs):
                for language in sorted(remaining.intersection(languages_in([path]))):
                    citations.append(
                        TechnologyEvidence(
                            technology=language,
                            path=path,
                            excerpt=path[:200],
                        )
                    )
                    remaining.remove(language)
                if not remaining:
                    break
        found = sorted(
            {*technologies(use.package for use in used), *named, *languages, *worked},
            key=str.lower,
        )
        log.info(
            "github_dependencies_read",
            repository=repository.full_name,
            files=len(manifests),
            technologies=len(found),
            unused=sorted({*technologies(declared)} - {*found}),
        )
        return found

    async def _used(
        self,
        client: httpx.AsyncClient,
        repository: Repository,
        branch: str,
        raw: _RawFiles,
        blobs: dict[str, int],
        declared: set[str],
    ) -> list[Use]:
        """Where the repository's own files use each of the `declared` packages."""
        wanted = {package for package in declared if technologies([package])}
        used = {use.package: use for use in configured(blobs, wanted)}
        paths = sorted(
            (p for p, size in blobs.items() if is_use_path(p) and size <= MAX_CODE_FILE_BYTES),
            key=lambda path: ("test" in path.lower(), path),
        )
        if not wanted - used.keys():
            return list(used.values())
        if len(paths) > MAX_RAW_CODE_FILES:
            archive = await self._archive(client, repository, branch)
            # Unpacked and parsed off the event loop: thousands of files.
            return await asyncio.to_thread(_uses, _unpacked(archive, set(paths)), wanted, used)
        for path in paths:
            if not wanted - used.keys():
                break
            content = await raw.get(path, MAX_CODE_FILE_BYTES)
            if content is not None:
                _add_uses(path, content, wanted, used)
        return list(used.values())

    async def _archive(
        self, client: httpx.AsyncClient, repository: Repository, branch: str
    ) -> bytes:
        """The whole repository, compressed, in one request. Held in memory, never on disk."""
        url = f"{self.api_root}/repos/{repository.full_name}/tarball/{quote(branch)}"
        held = io.BytesIO()
        # httpx drops the token when GitHub redirects to its download host.
        async with client.stream("GET", url, follow_redirects=True) as response:
            self._raise_for_status(response)
            async for chunk in response.aiter_bytes():
                held.write(chunk)
                if held.tell() > MAX_ARCHIVE_BYTES:
                    raise GitHubError("the repository is too large to read for its packages")
        return held.getvalue()

    async def _tree(
        self, client: httpx.AsyncClient, repository: Repository, branch: str
    ) -> dict[str, int]:
        """Every file in the repository's tree, with its size in bytes."""
        response = await client.get(
            f"{self.api_root}/repos/{repository.full_name}/git/trees/{quote(branch)}",
            params={"recursive": "1"},
        )
        self._raise_for_status(response)
        listing = response.json()
        tree = listing.get("tree") if isinstance(listing, dict) else None
        if not isinstance(tree, list):
            return {}
        return {
            entry["path"]: entry["size"] if isinstance(entry.get("size"), int) else 0
            for entry in tree
            if isinstance(entry, dict)
            and entry.get("type") == "blob"
            and isinstance(entry.get("path"), str)
        }

    def _raise_for_status(self, response: httpx.Response) -> None:
        if response.status_code == 200:
            return
        if response.status_code in (403, 429):
            remaining = response.headers.get("x-ratelimit-remaining")
            if response.status_code == 429 or remaining == "0" or "retry-after" in response.headers:
                raise RateLimited(
                    "GitHub API rate limit exhausted. Set GITHUB_TOKEN to raise "
                    "the limit from 60/hour to 5000/hour."
                )
            raise GitHubError(f"GitHub refused the request ({response.status_code})")
        if response.status_code == 404:
            raise GitHubError("GitHub account or endpoint not found")
        if response.status_code == 401:
            raise GitHubError("GITHUB_TOKEN was rejected")
        if response.status_code in {500, 502, 503, 504}:
            raise TransientGitHubError(f"GitHub returned {response.status_code}")
        raise GitHubError(f"GitHub returned {response.status_code}")


class _RawFiles:
    """One repository's files on the raw host, read within a byte budget."""

    def __init__(self, client: httpx.AsyncClient, full_name: str, branch: str) -> None:
        self._client = client
        self._root = f"{RAW_ROOT}/{full_name}/{quote(branch)}"

    async def get(self, path: str, limit: int) -> bytes | None:
        """The file's bytes, or None when it is missing or larger than `limit`.

        A refusal is raised. Read as a missing file, it would say that a
        package is not used.
        """
        response = await self._client.get(f"{self._root}/{quote(path)}")
        if response.status_code == 429:
            raise RateLimited("GitHub asked for fewer file requests. Sync again later.")
        if response.status_code >= 500:
            raise TransientGitHubError(f"GitHub returned {response.status_code}")
        if response.status_code != 200 or len(response.content) > limit:
            return None
        return response.content


def _unpacked(archive: bytes, paths: set[str]) -> Iterator[tuple[str, bytes]]:
    """The files of `archive` named in `paths`. Nothing is written to disk."""
    unpacked = 0
    try:
        with tarfile.open(fileobj=io.BytesIO(archive), mode="r|gz") as members:
            for member in members:
                unpacked += member.size
                if unpacked > MAX_UNPACKED_BYTES:
                    raise GitHubError("the repository is too large to read for its packages")
                # GitHub puts everything under one `owner-name-commit/` folder.
                path = member.name.partition("/")[2]
                if path not in paths or not member.isfile():
                    continue
                if (held := members.extractfile(member)) is not None:
                    yield path, held.read()
    except (tarfile.TarError, EOFError, OSError) as exc:
        raise GitHubError("the repository's download could not be read") from exc


def _add_uses(path: str, content: bytes, wanted: set[str], used: dict[str, Use]) -> None:
    text = content.decode("utf-8", errors="replace")
    for use in uses_in(path, text, wanted - used.keys()):
        used[use.package] = use


def _uses(
    files: Iterator[tuple[str, bytes]], wanted: set[str], configured_by: dict[str, Use]
) -> list[Use]:
    used = dict(configured_by)
    for path, content in files:
        if not wanted - used.keys():
            break
        _add_uses(path, content, wanted, used)
    return list(used.values())


def _cite(
    technology: str,
    path: str,
    text: str,
    identifier: str,
) -> TechnologyEvidence:
    token = r"[-_.]".join(re.escape(part) for part in re.split(r"[-_.]", identifier))
    pattern = re.compile(rf"(?<![\w-]){token}(?![\w-])", re.I)
    for position, row in enumerate(text.splitlines(), 1):
        if row.lstrip().startswith(("#", "//", "<!--")):
            continue
        if match := pattern.search(row):
            return TechnologyEvidence(
                technology=technology,
                path=path,
                line=position,
                excerpt=match.group()[:200],
            )
    return TechnologyEvidence(technology=technology, path=path, excerpt=path[:200])


async def _declared(
    raw: _RawFiles,
    paths: list[str],
    citations: list[TechnologyEvidence] | None,
) -> tuple[set[str], set[str]]:
    """The packages the dependency files among `paths` list, and the tools the
    container, CI and deployment files name."""
    declared: set[str] = set()
    named: set[str] = set()
    budget = MAX_EVIDENCE_BYTES
    for path in paths:
        content = await raw.get(path, MAX_MANIFEST_BYTES)
        if content is None:
            continue
        budget -= len(content)
        if budget < 0:
            break
        text = content.decode("utf-8", errors="replace")
        if is_infrastructure_path(path):
            direct = declared_in(path, text)
            named |= direct
            if citations is not None:
                citations.extend(_cite(name, path, text, name) for name in sorted(direct))
        else:
            declared |= packages_in(path, text)
    return declared, named


async def _work_files(
    raw: _RawFiles,
    blobs: dict[str, int],
    citations: list[TechnologyEvidence] | None,
) -> set[str]:
    """What the repository's workbooks and notebooks show, smallest files first."""
    found: set[str] = set()
    budget = MAX_WORK_FILE_BYTES
    workbooks = _smallest(blobs, is_workbook_path, MAX_WORKBOOK_BYTES)[:MAX_WORKBOOKS]
    notebooks = _smallest(blobs, is_notebook_path, MAX_NOTEBOOK_BYTES)[:MAX_NOTEBOOKS]
    for path in workbooks:
        if "Excel" in found or blobs[path] > budget:
            break
        content = await raw.get(path, MAX_WORKBOOK_BYTES)
        if content is not None:
            budget -= len(content)
            direct = workbook_technologies(content)
            found |= direct
            if citations is not None:
                citations.extend(
                    TechnologyEvidence(technology=name, path=path, excerpt=path[:200])
                    for name in sorted(direct)
                )
    for path in notebooks:
        if blobs[path] > budget:
            break
        content = await raw.get(path, MAX_NOTEBOOK_BYTES)
        if content is not None:
            budget -= len(content)
            text = content.decode("utf-8", errors="replace")
            direct = notebook_technologies(text)
            found |= direct
            if citations is not None:
                citations.extend(_cite(name, path, text, name) for name in sorted(direct))
    return found


def _smallest(blobs: dict[str, int], keep: Callable[[str], bool], limit: int) -> list[str]:
    """Paths `keep` accepts and no larger than `limit`, smallest first."""
    return sorted(
        (path for path, size in blobs.items() if keep(path) and size <= limit),
        key=lambda path: (blobs[path], path),
    )

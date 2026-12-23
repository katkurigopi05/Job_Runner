"""The owner's merged pull requests in other people's repositories, to look at only.

**Not a source for a résumé.** CLAUDE.md §2.1 lists what may back a line and
this is not on it: a pull request's title is the owner's own description of a
change, and the repository it landed in is somebody else's work. So nothing
here is stored, and nothing under `packages/tailor`, `packages/llm` or
`apps/worker` may import this module (`tests/test_contributions.py`).

Read when the owner asks and never on a schedule: one search, then one call per
pull request for its file count, at most `MAX_CONTRIBUTIONS`.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any

import httpx
from pydantic import AwareDatetime, BaseModel, Field, TypeAdapter

from packages.github.client import GitHubClient, GitHubError

#: One call each, out of 60 an hour without a token.
MAX_CONTRIBUTIONS = 30

#: GitHub's own rule for a login. Checked because the name goes into a search
#: query, where a space would start another qualifier.
USERNAME = re.compile(r"[A-Za-z0-9](?:-?[A-Za-z0-9]){0,38}")

_REPOSITORY_URL = re.compile(r"/repos/([\w.-]+)/([\w.-]+)$")
_WHEN = TypeAdapter(AwareDatetime)


class Contribution(BaseModel):
    """One merged pull request, as GitHub reported it."""

    repository: str
    url: str
    title: str
    merged_at: datetime
    files_changed: int = Field(ge=0)


class MergedContributions(BaseModel):
    username: str
    contributions: list[Contribution]
    #: How many GitHub's search found. More than are listed when it is large.
    found: int
    #: False when GitHub cut the search short or there were more than are read.
    complete: bool
    read_at: datetime


async def read_merged_contributions(github: GitHubClient, username: str) -> MergedContributions:
    """Merged pull requests `username` wrote in repositories they do not own.

    Raises `GitHubError` for any failure, a partial one included: a short list
    must not pass for the whole of it.
    """
    if not USERNAME.fullmatch(username):
        raise GitHubError("That is not a GitHub username.")
    try:
        async with httpx.AsyncClient(
            transport=github._transport,
            timeout=github._timeout,
            headers=github._headers(),
            follow_redirects=False,
        ) as client:
            listing = await _get(
                client,
                github,
                "/search/issues",
                {
                    "q": f"type:pr is:merged author:{username} -user:{username}",
                    "sort": "updated",
                    "order": "desc",
                    "per_page": MAX_CONTRIBUTIONS,
                },
            )
            items, found = listing["items"], int(listing["total_count"])
            read = [
                await _contribution(client, github, item, username)
                for item in items[:MAX_CONTRIBUTIONS]
            ]
    except GitHubError:
        raise
    except httpx.HTTPError:
        raise GitHubError("GitHub could not be reached. Nothing was read.") from None
    except (ValueError, KeyError, TypeError, AttributeError):
        raise GitHubError("GitHub's answer could not be read.") from None
    contributions = [item for item in read if item is not None]
    return MergedContributions(
        username=username,
        contributions=sorted(contributions, key=lambda c: (c.merged_at, c.url), reverse=True),
        found=found,
        complete=not listing.get("incomplete_results", False) and found <= len(items),
        read_at=datetime.now(UTC),
    )


async def _get(
    client: httpx.AsyncClient,
    github: GitHubClient,
    path: str,
    params: dict[str, Any] | None = None,
) -> dict[str, Any]:
    response = await client.get(f"{github.api_root}{path}", params=params)
    if response.status_code == 422:
        raise GitHubError("GitHub has no user it can search under that name.")
    github._raise_for_status(response)
    payload = response.json()
    if not isinstance(payload, dict):
        raise GitHubError("GitHub's answer could not be read.")
    return payload


async def _contribution(
    client: httpx.AsyncClient, github: GitHubClient, item: dict[str, Any], username: str
) -> Contribution | None:
    """One search result, checked against the pull request itself.

    The search was already asked for this author and other people's
    repositories. Both are checked again here, because a repository can move to
    a new owner while GitHub's search index still has the old one.
    """
    me = username.casefold()
    location = _REPOSITORY_URL.search(item["repository_url"])
    if location is None:
        raise GitHubError("GitHub's answer could not be read.")
    owner, name = location.groups()
    if owner.casefold() == me or item["user"]["login"].casefold() != me:
        return None
    pull = await _get(client, github, f"/repos/{owner}/{name}/pulls/{int(item['number'])}")
    repository = pull["base"]["repo"]
    if (
        pull["user"]["login"].casefold() != me
        or repository["owner"]["login"].casefold() == me
        or pull["merged_at"] is None
    ):
        return None
    return Contribution(
        repository=repository["full_name"],
        # Built here, so a link can only ever open GitHub.
        url=f"https://github.com/{owner}/{name}/pull/{int(item['number'])}",
        title=pull["title"],
        merged_at=_WHEN.validate_python(pull["merged_at"]),
        files_changed=pull["changed_files"],
    )


__all__ = [
    "MAX_CONTRIBUTIONS",
    "Contribution",
    "MergedContributions",
    "read_merged_contributions",
]

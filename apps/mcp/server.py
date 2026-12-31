"""MCP server — drive Jobrunner conversationally.

CLAUDE.md §9 puts this phase early on purpose: once these tools exist, every
later phase is testable by conversation instead of by curl.

Two things to know about the tool surface:

- **Nothing here submits an application.** `approve_application` is the human
  approval gate (§2.3); the worker does the submitting, and only when the
  profile has opted in above its match threshold. There is deliberately no
  "submit now" tool.
- **Tool names describe what they actually do.** CLAUDE.md §4 lists a
  `tailor_resume` tool, and there is none. Tailoring — LLM rewriting behind
  the fabrication guard — is built, but it runs inside the apply pipeline so
  the guard has one caller. What the tools expose is reviewing it:
  `inspect_application_resume`, `compare_tailoring`, `select_tailoring` and
  `edit_application_resume` (guard-checked, because a model is typing).
  `preview_resume` is assembly only — source résumé plus ranked GitHub
  projects — and says so.
- **The owner's decisions make the server ask.** `approve_application`,
  `submit_otp`, and `start_crawl` are marked so that Claude Code prompts on
  every call (see `ASKS_THE_OWNER`). They also elicit the decision or value
  from the person, so a client that ignores the mark cannot make it for them.
- **What the owner must supply, the owner types.** The answers an application
  was parked for, and a verification code, are asked for in a form the client
  shows the person (`_owners_answers`, `_owners_code`). Neither is an argument
  of its tool, so a model has nowhere to put one. §2.2 says a model never
  writes a work-authorization answer, and a question the pipeline could not
  map can be exactly that.
- **A posting's grade is the owner's.** It is chosen in a form, the model is
  not shown the ranker's score or which stream a posting was drawn from, and a
  grade lands only on a posting this server offered, named in the form.
- **An id is one part of a path.** Every id a tool is given goes through
  `_id` on its way into a request's path. Written bare, `../resumes/<id>/edit?`
  in place of an application's id sent the guarded résumé edit to the route
  that does not guard.
- **A result is cut down in `shapes.py` before it goes out.** The model reading
  it is not on this machine, and the API answers a screen that is.
- **Every call passes `rules.py`.** A tool with no rule there does not start.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Awaitable, Callable
from functools import wraps
from typing import Annotated, Any, ClassVar, Literal, NamedTuple, cast

from mcp.server import CacheHint, MCPServer
from mcp.server.elicitation import AcceptedElicitation, ElicitationResult
from mcp.server.mcpserver import Context, Elicit, Resolve
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import BaseModel, Field, create_model

from apps.mcp import SERVER_VERSION, shapes
from apps.mcp.client import ApiCallFailed, ApiDidNotAnswer, ApiUnavailable, JobrunnerClient
from apps.mcp.contacts import MARK, Held, UnknownMark
from apps.mcp.rules import RULES, TOOLS_LIST_TTL_MS, Gate
from packages.core.schemas_search import EmploymentType, PostingSource, WorkArrangement
from packages.matching.labels import RELEVANCE_SCALE

INSTRUCTIONS = """
Jobrunner is a local, single-user job-application agent.

Applications never submit without explicit approval. Use `review_queue` to see
what is waiting, and `approve_application` to release one. An application with
unanswered questions carries the employer's exact wording. You do not answer
them: approving shows the owner a form and they type the answers themselves.
The same goes for a verification code, and for a posting's grade: show the
posting, do not say how well you think it fits, and let `grade_posting` ask.

A count or a percentage of postings comes from `posting_stats`, never from an
estimate or from counting a page of search results.

Lists of jobs and applications come back short. For everything about a few of
them, make the same call again with their ids in `ids`.
""".strip()

#: The most rows `GET /postings` gives, whatever it is asked for.
MOST_POSTINGS = 100

#: Writing a résumé asks a model for one line at a time, and Kaggle's takes up
#: to a minute for each. Given up on here, it would still be written over there.
WRITING_SECONDS = 900.0

#: Every call passes it: the table of rules, the limits and the log.
gate = Gate()

server = MCPServer(
    name="jobrunner",
    instructions=INSTRUCTIONS,
    version=SERVER_VERSION,
    middleware=[gate],
    cache_hints={"tools/list": CacheHint(ttl_ms=TOOLS_LIST_TTL_MS, scope="private")},
)


def _tool[**P](
    *, meta: dict[str, Any] | None = None
) -> Callable[[Callable[P, Awaitable[Any]]], Callable[P, Awaitable[Any]]]:
    """Register a tool under its rule. One with no rule stops the server starting.

    Every result leaves through `Held`, so an address or a phone number in a
    note, a letter or a résumé line is not sent, whichever tool it is in.
    """

    def register(function: Callable[P, Awaitable[Any]]) -> Callable[P, Awaitable[Any]]:
        rule = RULES[function.__name__]

        @wraps(function)
        async def answered(*args: P.args, **kwargs: P.kwargs) -> Any:
            return Held().hide(await function(*args, **kwargs))

        return server.tool(annotations=rule.annotations, meta=meta)(answered)

    return register


#: Claude Code shows the permission prompt on every call to a tool whose
#: `tools/list` entry carries this in `_meta`: in every permission mode, past
#: any allow rule, with no "don't ask again". In the one mode that never
#: prompts it refuses the call. The value has to be the JSON boolean.
ASK_FLAG = "anthropic/requiresUserInteraction"

#: The tools that carry it: the two that move a parked application on the
#: owner's say-so (§2.3). Over MCP the caller is a model, and "only call it
#: when the owner has actually decided" is a sentence in a docstring.
#:
#: `.claude/settings.json` holds an ask rule for the same two, for a client
#: build that does not read the flag. `tests/test_mcp.py` keeps this tuple,
#: the decorators below and that file in agreement.
#:
#: `reject_application` is left out. It is terminal, but it sends nothing to
#: an employer, and a prompt on every tool the review gate has would be read
#: past.
#:
#: `start_crawl` is the third, for a different reason. A crawl makes real
#: requests to every employer's board in the registry, and the assistant's
#: "run crawler" is a typed command matched in code, never inferred from a
#: question (§14). Here the one deciding is a model, and an empty feed is
#: exactly what would make one decide to.
ASKS_THE_OWNER: tuple[str, ...] = ("approve_application", "submit_otp", "start_crawl")

_ASK_EVERY_TIME: dict[str, Any] = {ASK_FLAG: True}

#: Replaced in tests to bind the tools to the ASGI app instead of a socket.
_client = JobrunnerClient()


def set_client(client: JobrunnerClient) -> None:
    global _client
    _client = client


def get_client() -> JobrunnerClient:
    return _client


async def _call(method: str, path: str, **kwargs: Any) -> Any:
    """Run a request, turning transport problems into readable tool errors."""
    try:
        return await _client.request(method, path, **kwargs)
    except ApiUnavailable as exc:
        raise ToolError(f"api_unavailable: {exc}") from exc
    except ApiDidNotAnswer as exc:
        raise ToolError(f"no_answer: {exc}") from exc
    except ApiCallFailed as exc:
        correlation = f" (trace_id={exc.trace_id})" if exc.trace_id else ""
        # A refused résumé edit quotes the line it refused.
        raise ToolError(f"{exc.code}: {Held().hide(exc.message)}{correlation}") from exc


def _chosen(ids: list[str] | None) -> list[str] | None:
    """The ids a list was asked for in full, checked before anything is asked."""
    if ids and len(ids) > shapes.MOST_IDS:
        raise ToolError(f"`ids` takes up to {shapes.MOST_IDS} at a time. Nothing was asked.")
    return [_id(value, "ids") for value in ids] if ids else None


def _under(name: str, result: Any) -> dict[str, Any]:
    """Put a successful API result under its tool-facing name."""
    return {name: result}


#: What an id is made of, as far as a path is concerned. Whether it is
#: anybody's id is the API's to say: every id it issues is a UUID and it
#: answers `invalid_request` to anything else.
_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")


def _id(value: str, name: str = "application_id") -> str:
    """An id on its way into a path. Anything that is not one is refused.

    Every path below is written with this. httpx resolves `..` before it
    sends, so `../inbox?` in place of an application's id asked the API for
    `GET /inbox`: the recruiter mail this server has no tool for, on purpose.
    The one calling is a model, and a posting or a reply it has read can tell
    it what to pass. `tests/test_mcp_ids.py` reads this file to keep a tool
    written later from leaving it out.
    """
    if not isinstance(value, str) or not _ID.fullmatch(value):
        # The value is not repeated back: it may be the instruction that put it there.
        raise ToolError(
            f"`{name}` is not an id, so nothing was asked of Jobrunner. "
            "Pass one a listing tool returned."
        )
    return value


# --------------------------------------------------------------------------
# Discovery
# --------------------------------------------------------------------------


@_tool()
async def detect_ats(url: str) -> dict[str, Any]:
    """Identify which applicant tracking system is behind a posting URL.

    Pure URL-pattern matching, no network call. Returns the ATS name and
    whether Jobrunner has an adapter for it.
    """
    return await _call("POST", "/detect", json={"url": url})


@_tool()
async def supported_ats() -> dict[str, Any]:
    """List the applicant tracking systems Jobrunner can drive."""
    result = await _call("GET", "/ats")
    return _under("supported", result)


@_tool()
async def search_postings(
    query: str = "",
    location: str | None = None,
    ats: str | None = None,
    limit: int = 20,
    detail: shapes.Detail = "short",
    ids: list[str] | None = None,
) -> dict[str, Any]:
    """Search postings Jobrunner has indexed.

    The index is filled by the crawler polling the company registry. An
    empty result means nothing matched, or no crawl has run yet — `make crawl`
    runs one, and the setup page reports when the last one finished. A URL
    can always be applied to directly with `apply_to_url`. `total_indexed` is
    every posting stored, not how many matched.
    """
    chosen = _chosen(ids)
    limit = max(1, min(limit, MOST_POSTINGS))
    params: dict[str, Any] = {"q": query, "limit": limit}
    if location:
        params["location"] = location
    if ats:
        params["ats"] = ats
    found = await _call("GET", "/postings", params=params)
    rows = found["results"]
    listed = shapes.listing(
        "search_postings",
        "results",
        rows,
        row_id="id",
        short=shapes.posting_short,
        full=shapes.posting_full,
        detail=detail,
        ids=chosen,
    )
    listed["total_indexed"] = found["total_indexed"]
    if found.get("note"):
        listed["note"] = found["note"]
    return listed if chosen else {**listed, "may_have_more": len(rows) >= limit}


#: The fixed choices of `posting_stats`, as `packages/matching/stats_schema.py`
#: names them; `tests/test_posting_stats_api.py` holds the two together.
StatsPlace = Literal["search_area", "everywhere", "california", "bay_area", "outside", "unstated"]
StatsWorkMode = Literal["any", "remote", "not_remote"]
StatsGrouping = Literal["role", "title", "company"]


@_tool()
async def posting_stats(
    roles: list[str] | None = None,
    title: str | None = None,
    place: StatsPlace = "search_area",
    cities: list[str] | None = None,
    work_mode: StatsWorkMode = "any",
    share_roles: list[str] | None = None,
    share_title: str | None = None,
    share_work_mode: StatsWorkMode = "any",
    group_by: StatsGrouping | None = None,
    top: int = 10,
) -> dict[str, Any]:
    """Count open postings, with shares and breakdowns, computed from the database.

    Use it for every "how many", "what percentage" or "by role / title /
    company" question about postings, and never estimate one of those numbers
    yourself. Repeat `total`, `matching` and `percentage` as returned, and say
    `scope` and `share_of` so the answer names what was counted.

    The postings counted: `roles` (the role table's eleven roles, such as
    "data engineer", "ML engineer" or "business analyst"), `title` (the role words
    of any title, such as "product manager"), `place`, `cities` (Bay Area
    cities, with place "bay_area") and `work_mode`. `place` defaults to the
    owner's search area; "california" means an office in California.

    The share among them: `share_roles`, `share_title`, `share_work_mode`;
    `percentage` is `matching` out of `total`. `group_by` breaks the counted
    postings down, the `top` largest first; `unclassified` counts what the
    grouping cannot label (most titles, for "role": use "title" to cover all).

    Examples:
    - What percentage of California jobs are data engineer roles?
      place="california", share_roles=["data engineer"]
    - What percentage of data engineer roles are remote?
      roles=["data engineer"], share_work_mode="remote"
    - Jobs in California by title: place="california", group_by="title"

    An unknown role, city or title is refused with the reason. Tell the owner
    rather than substituting a different one.
    """
    body: dict[str, Any] = {
        "roles": roles or [],
        "title": title,
        "place": place,
        "cities": cities or [],
        "work_mode": work_mode,
        "share_roles": share_roles or [],
        "share_title": share_title,
        "share_work_mode": share_work_mode,
        "group_by": group_by,
        "top": top,
    }
    stats: dict[str, Any] = await _call("POST", "/postings/stats", json=body)
    return stats


@_tool()
async def my_matches(
    profile_id: str | None = None,
    role: str | None = None,
    keywords: str = "",
    locations: str = "",
    remote: bool | None = None,
    work_arrangement: WorkArrangement | None = None,
    employment_type: EmploymentType | None = None,
    source: PostingSource | None = None,
    posted_within_days: int | None = None,
    min_salary: float | None = None,
    wanted_skills: str = "",
    sponsorship: str | None = None,
    include_unknown_sponsorship: bool = False,
    exclude_citizenship_restricted: bool = False,
    include_applied: bool | None = None,
    undecided_only: bool = False,
    rank: str | None = None,
    limit: int = 10,
    detail: shapes.Detail = "short",
    ids: list[str] | None = None,
) -> dict[str, Any]:
    """The owner's scored feed: postings matched to their profile, best first.

    Not `search_postings`, which searches everything crawled. This is what the
    dashboard's matches page shows, with the same filters. A filter narrows
    what is listed and is never typed onto an application.

    `keywords`, `locations` and `wanted_skills` are comma-separated. `role` is
    one of the feed's role names and a misspelt one is refused. `sponsorship`
    takes `available`, which keeps only postings that state it; add
    `include_unknown_sponsorship` to drop only the ones that refuse it.
    `rank` is `base` or `personalized`. Leave a filter out to keep the owner's
    standing preference for it, such as their search area.

    `ids` are posting ids. The full rows add `score`, a similarity that is low
    by construction: a strong match can be under 0.1, so say where a posting
    ranks, not a percentage. `sponsorship` and `citizenship` are what the
    posting itself states; "unstated" means it said nothing, not that it is
    available. `last_seen_at` is when the job board last listed it: one not
    seen for weeks may be closed.
    """
    chosen = _chosen(ids)
    asked: dict[str, Any] = {"limit": limit}
    # Only what was given. Several of the feed's defaults are the owner's
    # standing preferences, and sending this tool's own default for each would
    # overrule them without anyone having asked.
    when_set = {
        "profile_id": profile_id,
        "role": role,
        "keywords": keywords,
        "locations": locations,
        "posted_within_days": posted_within_days,
        "min_salary": min_salary,
        "wanted_skills": wanted_skills,
        "sponsorship": sponsorship,
        "rank": rank,
        # These two can be given as false, which is an answer.
        "remote": remote,
        "work_arrangement": work_arrangement,
        "employment_type": employment_type,
        "source": source,
        "include_applied": include_applied,
    }
    asked.update({name: value for name, value in when_set.items() if value not in (None, "")})
    switches = {
        "include_unknown_sponsorship": include_unknown_sponsorship,
        "exclude_citizenship_restricted": exclude_citizenship_restricted,
        "undecided_only": undecided_only,
    }
    asked.update({name: True for name, on in switches.items() if on})

    rows = await _call("GET", "/matches", params=asked)
    if not isinstance(rows, list):
        return rows

    listed: dict[str, Any] = {
        **shapes.listing(
            "my_matches",
            "matches",
            rows,
            row_id="posting_id",
            short=shapes.match_short,
            full=shapes.match_full,
            detail=detail,
            ids=chosen,
        ),
        "asked": asked,
    }
    if not chosen:
        listed.update(count=len(rows), may_have_more=len(rows) >= limit)
    if not rows:
        listed["note"] = (
            "Nothing in the feed fits. Either no posting passes these filters, or nothing "
            "has been scored yet: matches are written when a crawl finishes. A filter on "
            "something a posting does not state hides that posting."
        )
    return listed


# --------------------------------------------------------------------------
# Applying
# --------------------------------------------------------------------------


@_tool()
async def apply_to_url(candidate_id: str, profile_id: str, url: str) -> dict[str, Any]:
    """Queue an application for a posting URL.

    This only enqueues work. The worker fills the form and stops at a review
    screen; nothing reaches the employer without approval.

    Fails with `invalid_request` if the profile is missing anything an ATS form
    requires (phone, location, work authorization, résumé) — those are knowable
    now, so an application that cannot be completed is never created.
    """
    queued = await _call(
        "POST",
        "/applications",
        json={"candidate_id": candidate_id, "profile_id": profile_id, "url": url},
    )
    return shapes.outcome_of_a_step(queued)


@_tool()
async def application_status(application_id: str) -> dict[str, Any]:
    """Current status of one application, with what its review is waiting for.

    What was typed on the form is counted and not shown: the owner reads it on
    the review screen.
    """
    return shapes.application_full(await _call("GET", f"/applications/{_id(application_id)}"))


@_tool()
async def application_history(application_id: str) -> dict[str, Any]:
    """The append-only event log for an application — every state change.

    `also_recorded` names what an event holds that is not shown here, such as
    the owner's note.
    """
    events = await _call("GET", f"/applications/{_id(application_id)}/events")
    return {"events": [shapes.event(recorded) for recorded in events]}


@_tool()
async def list_applications(
    status: str | None = None,
    limit: int = 50,
    detail: shapes.Detail = "short",
    ids: list[str] | None = None,
) -> dict[str, Any]:
    """List applications, newest first, optionally filtered by status.

    Statuses: queued, running, needs_review, needs_otp, submitted, failed.
    `count` is how many there are, `by_status` how many with each status, and
    `returned` how many are listed here. Repeat those numbers, do not recount.
    """
    chosen = _chosen(ids)
    params: dict[str, Any] = {}
    if status:
        params["status"] = status
    result = await _call("GET", "/applications", params=params or None)
    listed = shapes.listing(
        "list_applications",
        "applications",
        result if chosen else result[:limit],
        row_id="id",
        short=shapes.application_short,
        full=shapes.application_full,
        detail=detail,
        ids=chosen,
    )
    return {
        **listed,
        "count": len(result),
        "by_status": Counter(row["status"] for row in result),
        "returned": len(listed["applications"]),
    }


# --------------------------------------------------------------------------
# The approval gate
# --------------------------------------------------------------------------


@_tool()
async def review_queue() -> dict[str, Any]:
    """Applications parked and waiting for a decision.

    Each carries the employer's questions in their original wording under
    `unanswered`. Repeat those exactly — a paraphrase is not something the
    owner can safely stand behind.
    """
    result = await _call("GET", "/applications", params={"status": "needs_review"})
    if not isinstance(result, list):
        return result

    queue = []
    for application in result:
        review = application.get("review") or {}
        queue.append(
            {
                "application_id": application["id"],
                "url": application["url"],
                "ats": application["ats"],
                "fill_rate": review.get("fill_rate"),
                "unanswered": shapes.questions(review),
                "screenshot_ref": review.get("screenshot_ref"),
            }
        )
    return {"waiting": queue, "count": len(queue)}


#: The dashboard to send the owner to when a form cannot reach them.
_REVIEW_PAGE = "http://127.0.0.1:3001/review"


class _CrawlApproval(BaseModel):
    owner_approval: bool = Field(
        title="Owner approval",
        description="Select true to let Jobrunner request the employers' job boards now.",
    )


class _Code(BaseModel):
    code: str = Field(title="Verification code", description="The code the site sent you.")


def _must_reach_the_owner(
    ctx: Context,
    what: str,
    *,
    nothing: str = "Nothing was approved or sent",
    page: str = _REVIEW_PAGE,
) -> None:
    """Refuse, with somewhere to go, when this client cannot show a form.

    The library would refuse too, with a message about capabilities. This one
    says what to do. The check is the library's own: a bare `elicitation` is
    form support, and one that offers only links is not.
    """
    capabilities = ctx.client_capabilities
    elicitation = capabilities.elicitation if capabilities is not None else None
    if elicitation is not None and (elicitation.form is not None or elicitation.url is None):
        return
    raise ToolError(
        f"This client cannot show the owner a form, and {what} must be typed by them. "
        f"{nothing}. The owner can do this at {page}."
    )


class _Shown(BaseModel):
    """A form that remembers which version of the application it was built from."""

    review_fingerprint: ClassVar[str | None] = None


def _form_for(questions: list[dict[str, Any]], fingerprint: str | None) -> type[BaseModel]:
    """One field to a question, titled with the employer's exact wording.

    A question with choices offers those choices and no others: §8's rule that
    a dropdown answer must match an option the employer gave, applied before
    the answer exists. A multi-select stays free text, as it is on `/review`,
    because a form field here holds one value.

    Each field writes itself out under the employer's key, so what the owner
    typed is posted as the review endpoint expects it without a second lookup.
    """
    fields: dict[str, Any] = {
        "owner_approval": (
            bool,
            Field(
                title="Owner approval",
                description="Select true to let this application continue toward submission.",
            ),
        )
    }
    for number, question in enumerate(questions, start=1):
        labels = [option["label"] for option in question.get("options") or []]
        one_of_them = bool(labels) and question.get("kind") != "multi_select"
        fields[f"q{number}"] = (
            Literal[tuple(labels)] if one_of_them else str,  # type: ignore[valid-type]
            Field(
                title=question["question"],
                description=None if one_of_them or not labels else "Choices: " + "; ".join(labels),
                serialization_alias=question["key"],
            ),
        )
    form = create_model("Answers", __base__=_Shown, **fields)
    form.review_fingerprint = fingerprint
    return form


async def _application(application_id: str) -> dict[str, Any]:
    """The application a form is about, read before the form is built."""
    application = await _call("GET", f"/applications/{_id(application_id)}")
    if not isinstance(application, dict) or "error" in application:
        raise ToolError(
            str(application.get("error") if isinstance(application, dict) else application)
        )
    return application


def _which(application: dict[str, Any]) -> str:
    """The application in the server's words: where it is being sent.

    The id is the model's to choose, and a form that showed the employer's
    questions without saying whose they were looked right for any of them. The
    posting's address is what the owner recognises.
    """
    identity = str(application.get("id") or "the requested application")
    return f" {identity}" + (f" ({application['url']})" if application.get("url") else "")


async def _owners_answers(application_id: str, ctx: Context) -> Elicit[BaseModel]:
    """Ask the owner to approve and, when needed, answer employer questions."""
    application = await _application(application_id)
    questions = (application.get("review") or {}).get("unanswered") or []
    fingerprint = application.get("review_fingerprint")
    _must_reach_the_owner(ctx, "approval and any answers to employer questions")
    detail = (
        f" It also has {len(questions)} question(s); what you type goes on the employer's "
        "form as you typed it."
        if questions
        else " It has no unanswered employer questions."
    )
    # The version is in the words of the question for a reason beside the
    # owner's: this runs again when their answer arrives, and an answer to a
    # question worded differently is thrown away and asked for again.
    version = f" You are approving version {fingerprint[:12]} of it." if fingerprint else ""
    return Elicit(
        f"Approve application{_which(application)} to continue toward submission?{detail}{version}",
        _form_for(questions, fingerprint),
    )


async def _owners_crawl(ctx: Context) -> Elicit[_CrawlApproval]:
    """Ask the owner before making requests to employers' job boards."""
    _must_reach_the_owner(
        ctx,
        "starting a crawl requires the owner's confirmation",
        nothing="No crawl was started",
        page="http://127.0.0.1:3001",
    )
    return Elicit(
        "Start a crawl now? Jobrunner will make real requests to employers' job boards.",
        _CrawlApproval,
    )


async def _owners_code(application_id: str, ctx: Context) -> Elicit[_Code]:
    # Before the form: an application that cannot be read is not worth a code typed for it.
    application = await _application(application_id)
    _must_reach_the_owner(ctx, "a verification code")
    return Elicit(
        f"The site sent you a verification code for this application{_which(application)}. "
        "Type it here.",
        _Code,
    )


@_tool(meta=_ASK_EVERY_TIME)
async def approve_application(
    application_id: str,
    answers: Annotated[ElicitationResult[BaseModel], Resolve(_owners_answers)],
    note: str | None = None,
) -> dict[str, Any]:
    """Approve a parked application. The owner supplies any missing answers.

    If the application was left with unanswered questions, the owner is shown
    a form carrying the employer's wording and types the answers. You do not
    pass them, and there is no argument to pass them in. This is the human
    approval gate — only call it when the owner has actually decided.
    Approving resumes the run; it does not itself submit anything.
    """
    if not isinstance(answers, AcceptedElicitation) or not getattr(
        answers.data, "owner_approval", False
    ):
        return {
            "approved": False,
            "error": (
                "Not approved: the owner closed the form without answering. Nothing was "
                f"guessed in its place. They can answer at {_REVIEW_PAGE}."
            ),
        }
    typed = answers.data.model_dump()
    form = type(answers.data)
    fields = form.model_fields
    employer_answers = {
        str(fields[name].serialization_alias or name): value
        for name, value in typed.items()
        if name != "owner_approval"
    }
    approved = await _call(
        "POST",
        f"/applications/{_id(application_id)}/review",
        json={
            "approve": True,
            # A field left empty is still an open question, not an answer.
            "answers": {
                key: value for key, value in employer_answers.items() if str(value).strip()
            },
            "note": note,
            "review_fingerprint": form.review_fingerprint if issubclass(form, _Shown) else None,
        },
    )
    return shapes.outcome_of_a_step(approved)


@_tool()
async def reject_application(application_id: str, note: str | None = None) -> dict[str, Any]:
    """Reject a parked application. Terminal — it fails as rejected_at_review.

    Refused while an attempt to send it may have reached the employer: the
    owner says whether it did on the dashboard's Finish page first.
    """
    rejected = await _call(
        "POST",
        f"/applications/{_id(application_id)}/review",
        json={"approve": False, "answers": {}, "note": note},
    )
    return shapes.outcome_of_a_step(rejected)


@_tool(meta=_ASK_EVERY_TIME)
async def submit_otp(
    application_id: str,
    code: Annotated[ElicitationResult[_Code], Resolve(_owners_code)],
) -> dict[str, Any]:
    """Resume an application parked at needs_otp. The owner types the code.

    The code is asked for in a form; you do not pass it.
    """
    if not isinstance(code, AcceptedElicitation):
        return {
            "submitted": False,
            "error": "No code was sent: the owner closed the form without typing one.",
        }
    resumed = await _call(
        "POST", f"/applications/{_id(application_id)}/otp", json={"code": code.data.code}
    )
    return shapes.outcome_of_a_step(resumed)


@_tool()
async def compare_tailoring(application_id: str, cloud: str | None = None) -> dict[str, Any]:
    """Tailor this posting with the local model and the cloud one, for a choice.

    Answers "would the other model have written a better résumé for this job",
    which is otherwise only answerable by editing `.env` and re-running.

    Costs a real upload. Each remote side sends the owner's résumé to a third
    party, so call it when the owner has asked to compare — not routinely, and
    not to explore. Asking twice for the same posting sends nothing: the
    tailoring cache is keyed per provider.

    Both sides are checked by the fabrication guard before either is returned,
    and `rejected` counts what it refused. A side that could not run — no key,
    spent allowance, Ollama not started — comes back with `error` set rather
    than missing, because a comparison silently down to one column reads as a
    verdict on the column that is there.

    `cloud` names the remote half — "gemini", "anthropic", "openrouter" — for
    this comparison only. Leave it out for whatever real tailoring would use,
    which answers the usual question. Naming one moves no setting: the next
    application tailors exactly as it did before. It exists because OpenRouter
    is deliberately not in the automatic order, so comparing against it
    otherwise meant adopting it for everything first.

    Requires the application to be parked at needs_review. Nothing here changes
    which résumé is sent; `select_tailoring` does that.
    """
    result = await _call(
        "POST",
        f"/applications/{_id(application_id)}/tailoring/compare",
        json={"cloud": cloud},
    )
    if not isinstance(result, dict):
        return result

    review = result.get("review") or {}
    sides = review.get("tailoring_comparison") or []
    return {
        "application_id": result.get("id"),
        "currently_attached": result.get("tailored_resume_id"),
        "candidates": [
            {
                "requested": side.get("requested"),
                # What answered, which differs from what was asked when the
                # remote allowance ran out and the local model took over.
                "answered_by": side.get("answered_by"),
                "resume_id": side.get("resume_id"),
                "changed": side.get("changed"),
                "unchanged": side.get("unchanged"),
                "rejected_by_guard": side.get("rejected"),
                "reused": side.get("reused"),
                "error": side.get("error"),
                "changes": side.get("changes"),
            }
            for side in sides
        ],
    }


@_tool()
async def select_tailoring(application_id: str, resume_id: str) -> dict[str, Any]:
    """Choose which compared résumé this application will upload.

    `resume_id` comes from `compare_tailoring`. The API refuses anything that
    was not one of the compared versions — this decides the file an employer
    receives, and the screen only ever offers two.

    Selecting is not approving. The application stays parked until
    `approve_application` is called.
    """
    selected = await _call(
        "POST",
        f"/applications/{_id(application_id)}/tailoring/select",
        json={"resume_id": resume_id},
    )
    return shapes.outcome_of_a_step(selected)


@_tool()
async def inspect_application_resume(application_id: str) -> dict[str, Any]:
    """The résumé this application will actually upload, line by line.

    The tailored one when tailoring has run, otherwise the profile's base — the
    same rule the uploader applies, answered by the API rather than worked out
    here, so a tool and the worker cannot disagree about which document is
    being sent.

    Call this before `edit_application_resume`: sections are replaced whole, so
    an edit has to be built from the current set rather than guessed.
    `contact_found` names the contact details on it; what they are stays here.
    `[phone 1]` or `[email 1]` in a line stands for one: leave the mark in an edit
    and the detail is kept.
    """
    path = f"/applications/{_id(application_id)}/resume"
    resume = dict(cast(dict[str, Any], await _call("GET", path)))
    resume["contact_found"] = shapes.contact_found(resume.pop("contact", None))
    resume["insights"] = (
        await _call("GET", f"{path}/insights", params={"version_id": resume["resume_id"]})
        if resume["is_tailored"]
        else None
    )
    # Its lines first, so that a mark in an edit is read back from them alone.
    return cast(dict[str, Any], Held().hide({"sections": resume.pop("sections"), **resume}))


async def _as_written(
    path: str, sections: dict[str, list[str]], read: str | None
) -> dict[str, Any]:
    """An edit's lines, with each mark a model was shown turned back into the detail.

    A mark is a place in one version: `[email 1]` of the version before can be
    somebody else's address in this one. So the version it was read from is asked for.
    """
    if not any(MARK.search(line) for lines in sections.values() for line in lines):
        return {"sections": sections, "built_on": read}
    if read is None:
        raise ToolError(
            "`sections` has a mark such as `[phone 1]`. Give the `resume_id` it was read "
            "from too, as `inspect_application_resume` returned it. Nothing was changed."
        )
    attached = await _call("GET", path)
    if attached["resume_id"] != read:
        raise ToolError(
            "another résumé is attached to this application now. Read it again with "
            "`inspect_application_resume`. Nothing was changed."
        )
    held = Held()
    held.hide(attached["sections"])
    try:
        shown = {name: [held.show(line) for line in lines] for name, lines in sections.items()}
    except UnknownMark as exc:
        raise ToolError(
            f"{exc} stands for nothing on the résumé attached now. Read it again with "
            "`inspect_application_resume`. Nothing was changed."
        ) from exc
    return {"sections": shown, "built_on": read}


@_tool()
async def edit_application_resume(
    application_id: str,
    sections: dict[str, list[str]],
    resume_id: str | None = None,
    contact_name: str | None = None,
    contact_email: str | None = None,
    contact_phone: str | None = None,
    contact_links: list[str] | None = None,
    adopt: bool = False,
) -> dict[str, Any]:
    """Edit the résumé an application is about to send. Guarded — see below.

    **Relay the owner's words; do not compose résumé content.** This writes a
    document that goes to a real employer under the owner's name. Use it when
    they have told you what to change — a line to drop, a phrasing they dictated,
    a typo to fix — not to improve their résumé on their behalf.

    The fabrication guard runs on every edit that arrives through this tool, and
    it is not optional here. §2.1 permits rephrasing, reordering and
    re-emphasis; it forbids adding a skill, employer, date, credential or metric
    the résumé does not already support. A refused edit comes back naming the
    lines and the unsupported claims.

    That refusal is not always a verdict on the fact. If the owner says it is
    true and the guard still refuses, the answer is for them to type it on the
    `/review` screen — an edit made there is theirs, and is deliberately not
    guarded. Do not try to reword it past the check.

    `sections` replaces the whole set, so start from `inspect_application_resume`
    and send it back modified, with the `resume_id` it gave: an edit built from
    a version no longer attached is refused. A `contact_*` field left out keeps what the
    résumé has. Give one only when the owner gave you a new value for it, or an
    empty one to take it off.

    Only applications parked at needs_review may be edited, and the edit is
    attached to this application alone — `adopt=True` also makes it the
    profile's base, which is only right for a fix that is true for every future
    application.

    Editing does not approve. The application stays parked, and the edit
    survives approval rather than being re-tailored over.
    """
    path = f"/applications/{_id(application_id)}/resume"
    given: dict[str, str | list[str] | None] = {
        "name": contact_name,
        "email": contact_email,
        "phone": contact_phone,
        "links": contact_links,
    }
    if MARK.search(str(list(given.values()))):
        raise ToolError(
            "a contact field holds a mark such as `[email 1]`, not a detail. Leave the field "
            "out to keep what the résumé has. Nothing was changed."
        )
    written = await _as_written(path, sections, resume_id)
    result = await _call(
        "POST",
        f"{path}/edit",
        json={
            # The model never saw the rest, so the API keeps what is not given.
            "contact": {
                name: value or ([] if name == "links" else None)
                for name, value in given.items()
                if value is not None
            },
            "keep_contact": True,
            **written,
            "adopt": adopt,
            # Never settable from here. The author on this path is a model, and
            # the whole reason this flag exists is that the API cannot tell.
            "guard": True,
        },
    )
    if not isinstance(result, dict) or "error" in result:
        return result

    review = result.get("review") or {}
    pinned = review.get("resume_pinned") or {}
    return {
        "application_id": result.get("id"),
        "resume_id": result.get("tailored_resume_id"),
        "from_version": pinned.get("from_version"),
        "version": pinned.get("version"),
        "adopted_as_base": bool(pinned.get("adopted")),
        "status": result.get("status"),
        "note": (
            "Attached to this application only. It stays parked — call "
            "approve_application when the owner has decided."
        ),
    }


# --------------------------------------------------------------------------
# The tracker
# --------------------------------------------------------------------------
#
# Read only. Adding a task, ticking one off and linking a contact stay on the
# dashboard: the record of who the owner is in touch with is theirs to keep.

#: What a task is cut down to in a list. Its notes and its meeting link come
#: with `application_tracking`, which is one application's and not everyone's.
_TASK_FIELDS = (
    "id",
    "application_id",
    "application_url",
    "kind",
    "title",
    "due_at",
    "overdue",
    "source",
)

#: A contact is somebody else. Over MCP the reader is a model that is not on
#: this machine, and they never chose that; §14 says the same of their mail.
#: Who they are is sent. How to reach them, and what the owner wrote about
#: them, is not.
_CONTACT_FIELDS = ("name", "company", "role")

_SILENT_FIELDS = ("application_id", "url", "days_since", "has_follow_up_task")


def _listed_task(task: dict[str, Any]) -> dict[str, Any]:
    left = [item["text"] for item in task.get("checklist") or [] if not item.get("done")]
    return {**{field: task.get(field) for field in _TASK_FIELDS}, "checklist_left": left}


@_tool()
async def follow_ups(within_days: int = 7, silent_after_days: int | None = None) -> dict[str, Any]:
    """What is waiting on the owner in the tracker: tasks, and unanswered applications.

    Open tasks come in groups: `overdue`, `due` in the next `within_days`,
    `undated`, and a count of the ones due `later`. An undated task is not a
    low priority. An interview or assessment task made from a recruiter's
    reply has no date until the owner reads it out of the message and sets it.

    `silent` is the submitted applications no employer has answered, longest
    wait first. `has_follow_up_task` means the owner already has it in hand.
    `stale` counts the ones too old for a follow-up to be worth sending.
    `silent_after_days` moves how long an application waits before it is
    listed; leave it out for the report's own. `suggested_silent_after_days`
    is that wait worked out from the owner's own history, and is null until
    enough employers have answered.

    Reports only. Jobrunner sends nothing to an employer: a follow-up is the
    owner's to write and to send.
    """
    # The window is the route's to draw, so this has no clock of its own: what
    # the windowed list holds is due or overdue, and the rest is told apart by
    # whether it has a date at all.
    windowed = await _call("GET", "/tasks", params={"due_within_days": within_days})
    if not isinstance(windowed, list):
        return windowed
    every_open = await _call("GET", "/tasks")
    if not isinstance(every_open, list):
        return every_open
    # Only when given. The report's default is its own to hold.
    asked = {} if silent_after_days is None else {"silent_after_days": silent_after_days}
    report = await _call("GET", "/analytics/cadence", params=asked or None)
    if "silent" not in report:
        return report

    in_window = {task["id"] for task in windowed}
    beyond = [task for task in every_open if task["id"] not in in_window]
    waiting: dict[str, Any] = {
        "overdue": [_listed_task(task) for task in windowed if task.get("overdue")],
        "due": [_listed_task(task) for task in windowed if not task.get("overdue")],
        "undated": [_listed_task(task) for task in beyond if task.get("due_at") is None],
        "later": sum(1 for task in beyond if task.get("due_at") is not None),
        "silent": [
            {field: item.get(field) for field in _SILENT_FIELDS}
            for item in report["silent"]
            if not item.get("stale")
        ],
        "stale": report.get("stale", 0),
        "suggested_silent_after_days": (report.get("latency") or {}).get(
            "suggested_silent_after_days"
        ),
        "within_days": within_days,
    }
    if not any(waiting[group] for group in ("overdue", "due", "undated", "silent")):
        waiting["note"] = (
            "Nothing is waiting. A task exists once the owner adds one or a recruiter's "
            "reply is routed to its application, and an application is listed as unanswered "
            "only once it has been submitted and has waited the full time."
        )
    return waiting


@_tool()
async def application_tracking(application_id: str) -> dict[str, Any]:
    """One application's tasks, and the people the owner is in touch with about it.

    A task comes whole: its checklist, its notes, where the interview is. A
    contact is cut to name, relationship, company and role. Their email,
    phone and profile link, and the owner's notes on them, are on the
    dashboard and are not sent here.
    """
    tracking = await _call("GET", f"/applications/{_id(application_id)}/tracking")
    if "contacts" not in tracking:
        return tracking
    return {
        "contacts": [
            {
                **{field: linked["contact"].get(field) for field in _CONTACT_FIELDS},
                "relationship": linked.get("relationship"),
            }
            for linked in tracking["contacts"]
        ],
        "tasks": tracking["tasks"],
    }


# --------------------------------------------------------------------------
# Status
# --------------------------------------------------------------------------
#
# Four that read, and one that starts a crawl. The setup page's registry
# repair is not here: it rewrites company rows, and the owner previews it
# first on that page.

#: What the audit summary is cut down to. The trail keeps digests so that the
#: owner, holding the original, can prove what was sent; a digest is no use to
#: an assistant, and the listing that carries them has no tool.
_AUDIT_FIELDS = (
    "total_calls",
    "uploads",
    "uploaded_chars",
    "by_provider",
    "by_task",
    "first_at",
    "last_at",
)

#: A setup item without its `facts` and its page `actions`.
_SETUP_FIELDS = ("key", "title", "group", "state", "detail", "steps")


@_tool()
async def audit_trail(days: int = 7) -> dict[str, Any]:
    """What left this machine in the last `days`: how many calls, to whom, for what.

    Every call to a model is recorded, local ones too. `uploads` are the ones
    whose text went to a third party, `uploaded_chars` is how much, and
    `by_provider` and `by_task` count those uploads. Tailoring a résumé is the
    upload the owner agreed to; one under another task is worth pointing out.

    Sizes and counts only. The trail holds no prompt text, so none can be
    shown, and this cannot say what a call contained.
    """
    summary = await _call("GET", "/audit/summary", params={"days": days})
    if "uploads" not in summary:
        return summary
    left: dict[str, Any] = {field: summary.get(field) for field in _AUDIT_FIELDS}
    left["days"] = days
    if not summary["uploads"]:
        left["note"] = (
            f"Nothing left this machine in the last {days} days. "
            f"{summary.get('total_calls', 0)} call(s) were answered by a model on it."
        )
    return left


@_tool()
async def setup_health() -> dict[str, Any]:
    """Whether this installation is working, and what to do about what is not.

    `overall` is the worst state of anything checked. `needs_attention` is
    each thing that is not fine, with why and the steps to try in order; the
    steps are for the owner to run. `ok` names what is fine. No check repeats
    a password or a key.
    """
    status = await _call("GET", "/setup/status")
    if "items" not in status:
        return status
    return {
        "overall": status.get("overall"),
        "needs_attention": [
            {field: item.get(field) for field in _SETUP_FIELDS}
            for item in status["items"]
            if item.get("state") != "ok"
        ],
        "ok": [item.get("title") for item in status["items"] if item.get("state") == "ok"],
    }


@_tool()
async def weekly_digest(
    window_days: int | None = None, profile_id: str | None = None
) -> dict[str, Any]:
    """The last week in numbers: postings seen, applications made, replies, what is waiting.

    `window_days` changes the week to another length. `quiet_week` is true
    when nothing happened at all, which more often means the crawler stopped
    than that the market did: check `crawl_status`. A rate under `funnel` is
    null until enough applications stand behind it.
    """
    # Only what was given. The report's week is its own to define.
    asked = {
        name: value
        for name, value in (("window_days", window_days), ("profile_id", profile_id))
        if value is not None
    }
    return await _call("GET", "/analytics/digest", params=asked or None)


@_tool()
async def crawl_status() -> dict[str, Any]:
    """Whether the crawler is working, and how fresh the postings are.

    `stalled` means a crawl is waiting and no worker is running to do it: the
    owner starts one with `make worker`. `newest_posting_at` is what answers
    "are my postings current"; a crawl that ran and found nothing leaves it
    unchanged.
    """
    return await _call("GET", "/crawl/status")


@_tool(meta=_ASK_EVERY_TIME)
async def start_crawl(
    approval: Annotated[ElicitationResult[_CrawlApproval], Resolve(_owners_crawl)],
) -> dict[str, Any]:
    """Start a crawl of the company registry, so new postings reach the feed.

    Only when the owner asks for one. Do not start one because a search or the
    feed came back empty: say so and let them decide. A crawl makes real
    requests to employers' sites, inside the rate limits, and takes a while.

    One crawl runs at a time. If one is already waiting or running, nothing is
    queued and `queued` is false.
    """
    if not isinstance(approval, AcceptedElicitation) or not approval.data.owner_approval:
        return {
            "queued": False,
            "error": "No crawl was started: the owner did not confirm it.",
        }
    started = await _call("POST", "/crawl")
    if "queued" not in started:
        return started
    if not started["queued"]:
        note = "A crawl is already queued or running, so another was not started."
    elif started.get("worker_alive"):
        note = (
            "Crawl started. New postings reach the feed over the next few minutes, and "
            "matching runs when the sweep finishes."
        )
    else:
        note = "Crawl queued."
    if not started.get("worker_alive"):
        note += " No worker is running to do it: the owner starts one with `make worker`."
    return {**started, "note": note}


# --------------------------------------------------------------------------
# Grading postings
# --------------------------------------------------------------------------
#
# The owner's grades are what the ranker is measured against, so the grade is
# theirs: chosen in a form, as an application's missing answers are. A grade a
# model picked would be the ranker marked by another model and stamped `owner`.

_LABEL_PAGE = "http://127.0.0.1:3001/label"

#: What a posting to grade is cut down to. Its score and the stream it was
#: drawn from are left out. `/label` shows the owner both, as two values
#: beside the posting. Here the model writes everything the owner reads about
#: it, and one that knows the ranker's opinion can lean that way unasked.
_GRADING_FIELDS = ("posting_id", "title", "location", "url", "description", "first_seen_at")

#: The form's choices, in the scale's own words. One definition: the ranking
#: metrics read `RELEVANCE_SCALE`, and so does this.
_GRADES: dict[str, int] = {
    f"{grade}: {meaning}": grade for grade, meaning in sorted(RELEVANCE_SCALE.items())
}

_Grade = create_model(
    "Grade",
    grade=(
        Literal[tuple(_GRADES)],  # type: ignore[valid-type]
        Field(title="How well does this posting fit what you are looking for?"),
    ),
    note=(str, Field(default="", title="Why, in a few words (optional)")),
)


class _Offer(NamedTuple):
    """A posting this server offered for grading, and what it was told about it."""

    title: str
    location: str | None
    #: Which stream served it. Sent back with the grade and shown to nobody:
    #: the API records `unseen` only when a serve attests it.
    stream: str | None


#: What `next_to_grade` has offered in this process, by the profile it was
#: offered for and the posting. `grade_posting` takes an offer from here and
#: from nowhere else, so the form can say which posting it is about in the
#: server's words. Lost on a restart, and then the posting is offered again.
#:
#: The profile is in the key because an offer is for one profile: two can be
#: served the same posting, each from a stream of its own. Kept by posting
#: alone, the second offer replaced the first, and a form already open for
#: one profile was recorded under the other. Holding the offer for the length
#: of one call would not have been enough: on protocol 2026-07-28 the resolver
#: runs again once the form is answered.
_OFFERED: dict[tuple[str | None, str], _Offer] = {}


@_tool()
async def next_to_grade(size: int = 3, profile_id: str | None = None) -> dict[str, Any]:
    """The next postings for the owner to grade, a few at a time.

    The owner's grades are how the ranker is checked, so they have to be the
    owner's own. Show each posting as it is: title, place, link, what it asks
    for. Do not say how well you think it fits and do not suggest a grade.
    Then call `grade_posting`, which asks them.

    The postings are drawn on purpose from ones the ranker rated high, ones it
    was unsure of and ones it never rated, so a posting that looks off-target
    belongs here as much as a good one. `profile_id` is only needed when there
    is more than one profile.
    """
    asked: dict[str, Any] = {"size": size}
    if profile_id is not None:
        asked["profile_id"] = profile_id
    rows = await _call("GET", "/labels/next", params=asked)
    if not isinstance(rows, list):
        return rows

    for row in rows:
        _OFFERED[profile_id, str(row["posting_id"])] = _Offer(
            title=row.get("title") or "an untitled posting",
            location=row.get("location"),
            stream=row.get("stream"),
        )
    offered: dict[str, Any] = {
        "postings": [{field: row.get(field) for field in _GRADING_FIELDS} for row in rows],
        "count": len(rows),
    }
    if not rows:
        offered["note"] = (
            "Nothing to grade. Either every posting on hand has been graded, or none "
            "has been crawled yet: a crawl is what brings postings in."
        )
    return offered


async def _owners_grade(posting_id: str, profile_id: str | None, ctx: Context) -> Elicit[BaseModel]:
    """Ask the owner for the grade. Runs before the tool, in place of an
    argument a model could fill."""
    offer = _OFFERED.get((profile_id, posting_id))
    if offer is None:
        raise ToolError(
            "That posting has not been offered for grading here for that profile, so "
            "there is nothing to show the owner about it. Nothing was graded. Ask "
            "`next_to_grade` first, and give `grade_posting` the same `profile_id` "
            "you gave it, or none if you gave none."
        )
    _must_reach_the_owner(ctx, "a grade", nothing="Nothing was graded", page=_LABEL_PAGE)
    where = f", {offer.location}" if offer.location else ""
    return Elicit(
        f"Grade this posting for your own search: {offer.title}{where}. "
        "It is recorded as you give it.",
        _Grade,
    )


@_tool()
async def grade_posting(
    posting_id: str,
    grade: Annotated[ElicitationResult[BaseModel], Resolve(_owners_grade)],
    profile_id: str | None = None,
) -> dict[str, Any]:
    """Record the owner's grade for a posting `next_to_grade` offered.

    The owner is shown a form with the four grades and picks one. You do not
    pass a grade, and there is no argument to pass one in. Show them the
    posting first, and do not tell them which grade you would choose.

    A posting is offered for one profile. If you gave `next_to_grade` a
    `profile_id`, give the same one here; if you gave none, give none.

    Grading applies to nothing: no application is made and no match is decided.
    Asking again for the same posting replaces its grade.
    """
    if not isinstance(grade, AcceptedElicitation):
        return {
            "graded": False,
            "error": (
                "Not graded: the owner closed the form without choosing. Nothing was "
                "recorded in its place."
            ),
        }
    offer = _OFFERED[profile_id, posting_id]
    typed = grade.data.model_dump()
    recorded = await _call(
        "POST",
        "/labels",
        json={
            "posting_id": posting_id,
            "profile_id": profile_id,
            "relevance": _GRADES[typed["grade"]],
            "note": typed.get("note", "").strip() or None,
            "served_stream": offer.stream,
        },
    )
    if "relevance" not in recorded:
        return recorded
    return {
        "graded": True,
        "posting_id": posting_id,
        "relevance": recorded["relevance"],
        # Theirs, and not repeated: they typed it into a form.
        "note_saved": bool(recorded.get("note")),
    }


@_tool()
async def grading_progress(profile_id: str | None = None) -> dict[str, Any]:
    """How many postings the owner has graded, and what the set still lacks.

    `usable` is true once the grades can support a ranking measurement: enough
    of them, more than one grade used, and at least one posting the ranker
    never rated. `notes` says which of those is missing.
    """
    asked = {"profile_id": profile_id} if profile_id is not None else None
    return await _call("GET", "/labels/summary", params=asked)


# --------------------------------------------------------------------------
# Profile, résumé, projects
# --------------------------------------------------------------------------


@_tool()
async def list_candidates() -> dict[str, Any]:
    """List candidates. Most operations need a candidate_id from here."""
    result = await _call("GET", "/candidates")
    return _under("candidates", [shapes.pick(row, shapes.CANDIDATE_FIELDS) for row in result])


@_tool()
async def list_profiles() -> dict[str, Any]:
    """List profiles — the reusable answer sets applications are made from.

    The answers themselves are not here. Work authorization, sponsorship and
    salary are the owner's to read and to change, on the profile page.
    """
    result = await _call("GET", "/profiles")
    return _under("profiles", [shapes.pick(row, shapes.PROFILE_FIELDS) for row in result])


@_tool()
async def list_resumes(candidate_id: str) -> dict[str, Any]:
    """List uploaded résumés for a candidate, newest version first."""
    result = await _call("GET", "/resumes", params={"candidate_id": candidate_id})
    return _under("resumes", result)


@_tool()
async def make_resume(profile_id: str, posting_id: str) -> dict[str, Any]:
    """Write the résumé for one stored job and keep it as a new version with its PDF.

    Give a posting id from `my_matches` or `search_postings`. It is the résumé
    an application to that job would send: the app starts from the owner's
    résumé for that kind of role, and the model set for tailoring rewords lines
    and puts the projects in the job's order. Most of the résumé stays as it is.
    You choose the job. You do not write the lines.

    In the result, `unverified` on a changed line is what no source backs: show
    it to the owner. `asked_for_and_not_on_it` is what the job asks for that the
    résumé does not show: say it, do not add it.

    The owner's bullets and the posting go to that model. Nothing goes to an
    employer and no application is made. Asking twice for one job gives the same
    résumé (`reused`).
    """
    return cast(
        dict[str, Any],
        await _call(
            "POST",
            f"/tailoring/postings/{_id(posting_id, 'posting_id')}/resume",
            params={"profile_id": profile_id},
            timeout=WRITING_SECONDS,
        ),
    )


@_tool()
async def inspect_resume(resume_id: str, detail: shapes.Detail = "short") -> dict[str, Any]:
    """What the parser extracted from a résumé: how many lines in each section.

    Worth checking before applying: a section or a contact detail missing here
    is one an ATS reading the same file may also miss. `detail="full"` adds the
    lines themselves.
    """
    read = await _call("GET", f"/resumes/{_id(resume_id, 'resume_id')}/parsed")
    found = {
        **shapes.pick(read, ("id", "version", "sections", "line_count")),
        "contact_found": shapes.contact_found(read.get("contact")),
    }
    if detail == "full":
        found["lines"] = (read.get("parsed") or {}).get("sections") or {}
        found["layout"] = read.get("layout")
    return found


@_tool()
async def preview_resume(resume_id: str, job_text: str = "", limit: int = 4) -> dict[str, Any]:
    """What an assembled résumé would contain for a given posting.

    Shows which sections survived parsing, which GitHub projects the ranking
    picked, and exactly how each project link will read.

    This is assembly, not tailoring: the source résumé's text is reproduced
    verbatim and only the Projects section is generated. Tailoring itself runs
    in the apply pipeline behind the fabrication guard; review its output with
    `inspect_application_resume` or `compare_tailoring`.
    """
    return await _call(
        "POST",
        f"/resumes/{_id(resume_id, 'resume_id')}/preview",
        params={"job_text": job_text, "limit": limit},
    )


@_tool()
async def sync_github_projects(
    candidate_id: str, username: str, include_private: bool = False
) -> dict[str, Any]:
    """Import the owner's GitHub repositories as résumé project material.

    Re-running updates in place. Your `pinned` and `include` choices, and the
    résumé entry a repository is linked to, are never overwritten by a sync.
    Each of your own repositories' dependency files is read after a new push.
    """
    return await _call(
        "POST",
        "/projects/sync/github",
        json={
            "candidate_id": candidate_id,
            "username": username,
            "include_private": include_private,
        },
    )


@_tool()
async def list_projects(candidate_id: str) -> dict[str, Any]:
    """List imported projects for a candidate."""
    result = await _call("GET", "/projects", params={"candidate_id": candidate_id})
    return _under("projects", result)


@_tool()
async def preview_projects(candidate_id: str, job_text: str = "", limit: int = 4) -> dict[str, Any]:
    """Which projects would go on a résumé for this posting, and why.

    Returns each project's score so the ranking is inspectable rather than
    something you have to trust.
    """
    result = await _call(
        "POST",
        "/projects/preview",
        params={"candidate_id": candidate_id, "job_text": job_text, "limit": limit},
    )
    return _under("selected", result)


@_tool()
async def curate_project(
    project_id: str, pinned: bool | None = None, include: bool | None = None
) -> dict[str, Any]:
    """Pin a project onto every résumé, or exclude it from all of them.

    `pinned=True` guarantees it appears; `include=False` removes it from
    consideration regardless of ranking.
    """
    body: dict[str, Any] = {}
    if pinned is not None:
        body["pinned"] = pinned
    if include is not None:
        body["include"] = include
    return await _call("PATCH", f"/projects/{_id(project_id, 'project_id')}", json=body)


@_tool()
async def project_matches(
    detail: shapes.Detail = "short", ids: list[str] | None = None
) -> dict[str, Any]:
    """Open jobs that directly require a technology the owner's GitHub projects declare.

    The dashboard's "Jobs from my projects" answer: the best five of `searched`,
    each with the shared technologies. A full row adds the public projects that
    declare them and the job's own requirement line. `ids` are posting ids.
    Once skill links are saved (`make skill-links`) it reads every open posting
    in the search area; before that, the 100 best matches.
    A shared technology is not proof of proficiency. Read-only.
    """
    chosen = _chosen(ids)
    found = await _call("GET", "/projects/job-matches")
    listed = shapes.listing(
        "project_matches",
        "jobs",
        found["jobs"],
        row_id="posting_id",
        short=shapes.job_short,
        full=shapes.job_full,
        detail=detail,
        ids=chosen,
    )
    # The summary retells every row, so it goes with the rows in full.
    said = ("scope", "searched", "note", *(("summary",) if detail == "full" else ()))
    return {**shapes.pick(found, said), **listed}


@_tool()
async def github_project_evidence(project_id: str) -> dict[str, Any]:
    """Check an imported public GitHub project now, reading declarations at its current commit.

    Returns commit SHA, check time, primary language, declared technologies,
    evidence file paths and coverage. Private, forked and excluded repositories
    are refused. GitHub credentials stay on the host. This tool never writes.
    """
    return await _call("GET", f"/projects/{_id(project_id, 'project_id')}/live-evidence")


def main() -> None:
    """Run over stdio, which is how Claude Code connects."""
    server.run()


if __name__ == "__main__":
    main()

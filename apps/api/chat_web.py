"""Public search context for a Kaggle chat question."""

import asyncio
import json
import re
from urllib.parse import urlsplit

import httpx
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession

from packages.core import search_allowance
from packages.core.config import get_settings
from packages.core.schemas import ChatReply, WebSource
from packages.crawler.fetch import Blocked, PoliteFetcher, TooLarge
from packages.crawler.ratelimit import HostRateLimiter
from packages.interview.public import PublicTransport, brave_results, search_sources
from packages.llm.privacy import Redactor, read_identifiers

_ACCESS_QUESTION = re.compile(
    r"(?:do you have (?:access to (?:the )?(?:web|internet|web search)|web search(?: access)?)"
    r"|can you (?:search|browse|access) (?:the )?(?:web|internet)"
    r"|is web search (?:on|enabled|available))"
    r"(?: (?:right now|here|in this chat))?[?!.]*",
    re.I,
)


def access_answer(question: str, provider: str, enabled: bool) -> str | None:
    if not _ACCESS_QUESTION.fullmatch(" ".join(question.split())):
        return None
    unavailable = _unavailable(provider, enabled)
    if unavailable:
        return unavailable
    return (
        "Yes. Web search is enabled for this chat. For general questions, Job_Runner "
        "searches the web and gives the Kaggle model snippets with source links."
    )


def _unavailable(provider: str, enabled: bool) -> str | None:
    if provider != "kaggle":
        return "Web search is available in Kaggle chat. Select Kaggle GPU to use it."
    if not enabled:
        return "Web search is off for this question. Turn on Web search to search online."
    settings = get_settings()
    if not (settings.interview_brave_api_key or settings.tavily_api_key or settings.tavily_keyless):
        return "Set INTERVIEW_BRAVE_API_KEY, TAVILY_API_KEY, or TAVILY_KEYLESS=true for web search."
    return None


async def _public_query(session: AsyncSession, question: str) -> str:
    # Search only the current question. Strip URLs (including private query strings)
    # and known contact identifiers before sending it to a second provider.
    text = re.sub(r"(?:https?://|mailto:)\S+", " ", question, flags=re.I)
    redactor = Redactor(await read_identifiers(session))
    query = re.sub(re.escape(redactor.prefix) + r"\d+\]", " ", redactor.mask(text))
    return " ".join(query.split()[:75])[:600].strip()


#: "basic" costs 1 credit, "advanced" 2 (`search_allowance.TAVILY_CREDITS`).
TAVILY_DEPTH = "basic"


async def _tavily_results(
    key: SecretStr | None, query: str, *, count: int, domain: str | None
) -> list[WebSource]:
    payload = {
        "query": query,
        "max_results": count,
        "search_depth": TAVILY_DEPTH,
        "auto_parameters": False,
        "include_answer": False,
        "include_raw_content": False,
        "include_domains": [domain] if domain else [],
    }
    headers = (
        {"Authorization": f"Bearer {key.get_secret_value()}"}
        if key
        else {"X-Tavily-Access-Mode": "keyless"}
    )
    # Billed by depth, read from what is sent; raises SearchRefused, sending nothing.
    credits = search_allowance.tavily_credits(str(payload["search_depth"]))
    await search_allowance.reserve("tavily", credits)
    async with httpx.AsyncClient(timeout=15, follow_redirects=False, trust_env=False) as client:
        response = await client.post(
            "https://api.tavily.com/search",
            json=payload,
            headers=headers,
        )
        response.raise_for_status()
        data = response.json()
    if not isinstance(data, dict):
        raise ValueError("Invalid Tavily Search response")
    return search_sources(data.get("results"), count=count, snippet_field="content")


class _Search:
    """Keep the fallback selected for the rest of a multi-board request."""

    def __init__(self) -> None:
        settings = get_settings()
        self.use_brave = bool(settings.interview_brave_api_key)
        self.tavily_key = settings.tavily_api_key
        self.use_tavily = bool(self.tavily_key or settings.tavily_keyless)
        self.providers: set[str] = set()
        #: Why a provider was skipped: shown with the answer (§11's allowance).
        self.notices: list[str] = []

    async def results(
        self, query: str, *, count: int = 4, domain: str | None = None
    ) -> list[WebSource]:
        if self.use_brave:
            brave_query = f"site:{domain} " + " ".join(query.split()[:74]) if domain else query
            try:
                results = await brave_results(brave_query[:600], count=count)
            except search_allowance.SearchRefused as exc:
                if not self.use_tavily:
                    raise
                self.use_brave = False
                self.notices.append(exc.message)
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code not in {402, 429} or not self.use_tavily:
                    raise
                self.use_brave = False
            else:
                self.providers.add("brave")
                return results
        assert self.use_tavily
        results = await _tavily_results(self.tavily_key, query, count=count, domain=domain)
        self.providers.add("tavily")
        return results


async def lookup(session: AsyncSession, question: str) -> tuple[tuple[WebSource, ...], str | None]:
    if message := _unavailable("kaggle", True):
        return (), message
    query = await _public_query(session, question)
    if not query:
        return (), "Web search skipped because the question has no public search terms."
    search = _Search()
    try:
        sources = tuple(source for source in await search.results(query) if source.snippet)
    except search_allowance.SearchRefused as exc:
        return (), " ".join([*search.notices, exc.message, "This answer has no web sources."])
    except (httpx.HTTPError, ValueError):
        return (), "Web search was unavailable. This answer has no web sources."
    if not sources:
        return (), "Web search returned no usable snippets for this question."
    used = ["Searched with Tavily."] if "tavily" in search.providers else []
    return sources, " ".join([*search.notices, *used]) or None


_WEB = re.compile(
    r"\b(?:from|on|across|using|via)\s+(?:the\s+)?(?:web|internet|brave)(?=\s|[?.!,]|$)"
    r"|\b(?:search|browse)\s+(?:the\s+(?:web|internet)\b|(?:web|internet)\s+for\b)|\bweb search\b"
    r"|\bonline(?=\s*(?:[?.!]|$))|\b(?:search|look)\s+online\b",
    re.I,
)
_POSTINGS = re.compile(
    r"\b(?:jobs?|postings?|openings?|vacanc(?:y|ies)|positions?|listings?|roles?)\b", re.I
)
_COUNT = re.compile(
    r"\b(?:top|any|first|search|for|(?:find|list|show|get|give)(?:\s+me)?)\s+([1-9]\d{0,3})\b"
    r"|\b([1-9]\d{0,3})\s+(?:job|posting|role|opening|position|listing)s?\b",
    re.I,
)
_BOARDS = {
    "job-boards.greenhouse.io": re.compile(r"/[a-zA-Z0-9_-]+/jobs/\d+/?"),
    "jobs.lever.co": re.compile(r"/[a-zA-Z0-9_-]+/[\da-f-]{36}/?"),
    "jobs.ashbyhq.com": re.compile(r"/[a-zA-Z0-9_-]+/[\da-f-]{36}/?"),
}


def requests_web_postings(question: str) -> bool:
    return bool(
        _WEB.search(question)
        and _POSTINGS.search(question)
        and not re.search(
            r"\b(?:do not|don't|without|skip|avoid)\s+(?:search(?:ing)?\s+)?"
            r"(?:the\s+)?(?:web|internet|online|brave)\b",
            question,
            re.I,
        )
    )


_BOARD_LIMITER = HostRateLimiter()


async def _listed(
    fetcher: PoliteFetcher, host: str, path: str, source: WebSource
) -> WebSource | None:
    """Check the board's current title and ID before presenting a Brave hit."""
    slug, job_id = path.split("/")[1], path.rsplit("/", 1)[1]
    endpoints = {
        "job-boards.greenhouse.io": f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs/{job_id}",
        "jobs.lever.co": f"https://api.lever.co/v0/postings/{slug}/{job_id}?mode=json",
        "jobs.ashbyhq.com": f"https://api.ashbyhq.com/posting-api/job-board/{slug}",
    }
    try:
        response = await fetcher.fetch(endpoints[host])
        if not response.ok:
            return None
        data = json.loads(response.text)
        if not isinstance(data, dict):
            return None
        if host == "jobs.ashbyhq.com":
            jobs = data.get("jobs")
            if not isinstance(jobs, list):
                return None
            data = next(
                (
                    job
                    for job in jobs
                    if isinstance(job, dict)
                    and job.get("isListed")
                    and str(job.get("jobUrl", "")).rstrip("/") == f"https://{host}{path}"
                ),
                {},
            )
        elif str(data.get("id")) != job_id:
            return None
        title = data.get("title") or data.get("text")
        if (
            not isinstance(title, str)
            or not title.strip()
            or title.casefold() not in source.title.casefold()
        ):
            return None
        return WebSource(title=f"{title} · {slug}", url=f"https://{host}{path}", snippet="")
    except (httpx.HTTPError, Blocked, TooLarge, ValueError, OSError):
        return None


async def posting_reply(
    session: AsyncSession, question: str, provider: str, enabled: bool
) -> ChatReply:
    if message := _unavailable(provider, enabled):
        return ChatReply(reply=message, provider="facts", grounded=True, shared_mail=False)

    match = _COUNT.search(question)
    requested = int(match[1] or match[2]) if match else 10
    if match:
        start, end = match.span(1 if match[1] else 2)
        question = question[:start] + question[end:]
    query = _WEB.sub(" ", question)
    query = re.sub(
        r"^\s*(?:please\s+)?(?:search|find|list|show|get|give|for)\b\s*(?:me\s+)?(?:for\s+)?(?:any\s+)?",
        "",
        query,
        flags=re.I,
    )
    query = re.sub(r"\b(?:job\s+)?postings?\s+(?:related to|for)\s+", "", query, flags=re.I)
    query = await _public_query(session, query)
    sources: list[WebSource] = []
    limit = min(requested, 20)
    error = False
    seen: set[tuple[str, str]] = set()
    search = _Search()
    if query:
        try:
            async with (
                asyncio.timeout(150),
                PoliteFetcher(
                    rate_limiter=_BOARD_LIMITER,
                    transport=PublicTransport(),
                    timeout=10,
                    record_metrics=False,
                ) as fetcher,
            ):
                for host, detail_path in _BOARDS.items():
                    rows = await search.results(query, count=min(20, limit + 10), domain=host)
                    for row in rows:
                        url = urlsplit(row.url)
                        path = url.path.rstrip("/")
                        key = (host, path)
                        if url.hostname != host or not detail_path.fullmatch(path) or key in seen:
                            continue
                        seen.add(key)
                        if current := await _listed(fetcher, host, path, row):
                            sources.append(current)
                        if len(sources) == limit:
                            break
                    if len(sources) == limit:
                        break
        except search_allowance.SearchRefused as exc:
            search.notices.append(exc.message)
        except (httpx.HTTPError, TimeoutError, ValueError):
            error = True
    names = {"brave": "Brave", "tavily": "Tavily"}
    label = " and ".join(names[provider] for provider in sorted(search.providers))
    reply = f"Found {len(sources)} of {requested} employer-confirmed postings"
    reply += f" using {label}." if label else "."
    if requested > 20:
        reply += " Each search returns up to 20 links."
    if error:
        reply += " The live search ended before all boards could be checked."
    elif not query:
        reply = "Add a public job title or company to search for."
    if search.notices:
        reply += " " + " ".join(search.notices)
    return ChatReply(
        reply=reply,
        provider=next(iter(search.providers)) if len(search.providers) == 1 else "web",
        local=False,
        grounded=bool(sources),
        shared_mail=False,
        web_sources=sources,
    )

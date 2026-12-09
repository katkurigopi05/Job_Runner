"""Public search context for a Kaggle chat question."""

import re

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from packages.core.config import get_settings
from packages.core.schemas import WebSource
from packages.interview.public import brave_results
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
    if provider != "kaggle":
        return "Web search is available in Kaggle chat. Select Kaggle GPU to use it."
    if not enabled:
        return "Web search is off for this question. Turn on Web search to use Brave."
    if not get_settings().interview_brave_api_key:
        return "Web search is on, but Job_Runner still needs INTERVIEW_BRAVE_API_KEY to use Brave."
    return (
        "Yes. Web search is enabled for this chat. For general questions, Job_Runner "
        "searches Brave and gives the Kaggle model live snippets with source links."
    )


async def lookup(session: AsyncSession, question: str) -> tuple[tuple[WebSource, ...], str | None]:
    if not get_settings().interview_brave_api_key:
        return (), "Web search needs INTERVIEW_BRAVE_API_KEY in the API settings."
    # Search only the current question. Strip URLs (including private query strings)
    # and known contact identifiers before sending it to a second provider.
    text = re.sub(r"(?:https?://|mailto:)\S+", " ", question, flags=re.I)
    redactor = Redactor(await read_identifiers(session))
    query = re.sub(re.escape(redactor.prefix) + r"\d+\]", " ", redactor.mask(text))
    query = " ".join(query.split()[:75])[:600].strip()
    if not query:
        return (), "Web search skipped because the question has no public search terms."
    try:
        sources = tuple(source for source in await brave_results(query) if source.snippet)
    except (httpx.HTTPError, ValueError):
        return (), "Brave Search was unavailable. This answer has no live web sources."
    if not sources:
        return (), "Brave Search returned no usable snippets for this question."
    return sources, None

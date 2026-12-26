"""Ask through the real app: `/chat`, `/chat/stream` and the MCP statistics tool."""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Any

from evalkit.blocks import Calls, forget_failed_load

#: Fields the two routes must agree on, besides the words of the reply.
_COMPARED = ("reply", "count_facts", "postings_matched_total", "companies_matched_total")


@dataclass(frozen=True)
class Answer:
    status: int
    body: dict[str, Any]
    ms: float
    calls: dict[str, int] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.status == 200 and "reply" in self.body

    @property
    def text(self) -> str:
        return str(self.body.get("reply", "")) if self.ok else ""


def agree(left: Answer, right: Answer) -> bool:
    if left.ok != right.ok:
        return False
    if not left.ok:
        return True
    return all(left.body.get(name) == right.body.get(name) for name in _COMPARED)


def _done_frame(text: str) -> dict[str, Any]:
    frames = [json.loads(line) for line in text.splitlines() if line.strip()]
    for frame in reversed(frames):
        if isinstance(frame.get("reply"), dict):
            return dict(frame["reply"])
    return {"error": "no done frame"}


async def post(client: Any, route: str, payload: dict[str, Any], calls: Calls) -> Answer:
    forget_failed_load()
    calls.take()
    started = time.perf_counter()
    response = await client.post(route, json=payload)
    ms = (time.perf_counter() - started) * 1000
    try:
        streamed = route.endswith("/stream") and response.status_code == 200
        body = _done_frame(response.text) if streamed else response.json()
    except ValueError:
        body = {"error": "not JSON"}
    return Answer(response.status_code, body, ms, calls.take())


def turn(question: str, answer: Answer) -> dict[str, Any]:
    """The history entry the dashboard would send for this exchange."""
    body = answer.body if answer.ok else {}
    cited = [s["posting_id"] for s in body.get("sources", []) if s.get("cited")][:20]
    return {
        "question": question,
        "answer": answer.text[:20000],
        "mail_in_context": bool(body.get("mail_in_context", False)),
        "cited": cited,
    }


async def ask_mcp(args: dict[str, Any], calls: Calls) -> tuple[dict[str, Any], float]:
    from apps.mcp import server

    calls.take()
    started = time.perf_counter()
    try:
        result = dict(await server.posting_stats(**args))
    except Exception as exc:  # noqa: BLE001 - a refusal is a result here, and is reported
        result = {"error": type(exc).__name__, "detail": str(exc)[:200]}
    return result, (time.perf_counter() - started) * 1000

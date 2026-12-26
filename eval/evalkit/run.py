"""Seed, ask every case in every chat, and keep one record per case."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
import json

from evalkit import judge
from evalkit.ask import Answer, agree, ask_mcp, post, turn
from evalkit.blocks import Calls
from evalkit.seed import changed, row_id, seed

ROUTES = ("/chat", "/chat/stream")
_NO_ANSWER = "I could not answer that."


@dataclass(frozen=True)
class Asked:
    chat: str
    route: str
    result: str
    answer: Answer


@dataclass(frozen=True)
class Record:
    case: dict[str, Any]
    variant: str
    asked: tuple[Asked, ...]
    mcp: dict[str, Any] | None = None
    mcp_ok: bool | None = None

    @property
    def failure(self) -> str | None:
        """The first failure met, or None when every ask in every chat passed."""
        return next((one.result for one in self.asked if one.result != judge.PASS), None)

    @property
    def calls(self) -> dict[str, int]:
        total: dict[str, int] = {}
        for one in self.asked:
            total = {k: total.get(k, 0) + one.answer.calls.get(k, 0)
                     for k in total.keys() | one.answer.calls.keys()}
        return total


@dataclass(frozen=True)
class EvalSet:
    rows: list[dict[str, Any]]
    applications: list[dict[str, str]]
    chats: dict[str, list[dict[str, Any]]]
    variants: list[dict[str, Any]] = field(default_factory=list)


def load(folder: Path) -> EvalSet:
    data = json.loads((folder / "dataset.json").read_text())
    cases = json.loads((folder / "cases.json").read_text())
    base = {"id": "base", "ops": [], "cases": cases["cases"]}
    seen: set[str] = set()
    for variant in [base, *cases.get("variants", [])]:
        for case in variant["cases"]:
            if case["id"] in seen:
                raise SystemExit(f"duplicate case id in {folder.name}")
            seen.add(case["id"])
    return EvalSet(data["rows"], data.get("applications", []), cases["chats"],
                   [base, *cases.get("variants", [])])


async def _history(client: Any, calls: Calls, case: dict[str, Any],
                   earlier: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The unrelated turns, then this case's own earlier questions, really asked."""
    history = [dict(item) for item in earlier]
    for question in case.get("after", []):
        answer = await post(client, "/chat", {"message": question, "history": history}, calls)
        entry = turn(question, answer)
        history = [*history, {**entry, "answer": entry["answer"] or _NO_ANSWER}]
    return history


async def _ask(client: Any, calls: Calls, engine: Any, data: EvalSet, variant: dict[str, Any],
               case: dict[str, Any], ids: dict[str, str]) -> Record:
    asked: list[Asked] = []
    names = case.get("chats", list(data.chats))
    for name in names:
        history = await _history(client, calls, case, data.chats[name])
        if case.get("then"):  # the rows change after the earlier answer was shown
            await seed(engine, changed(changed(data.rows, variant["ops"]), case["then"]),
                       data.applications)
        payload = {"message": case["question"], "history": history}
        if case.get("application"):
            payload = {**payload,
                       "application_id": str(row_id(f"application:{case['application']}"))}
        answers = [await post(client, route, payload, calls) for route in ROUTES]
        same = agree(*answers)
        for route, answer in zip(ROUTES, answers, strict=True):
            result = judge.verdict(answer, case["expect"], ids)
            if result == judge.PASS and not same:
                result = judge.DISAGREE
            asked.append(Asked(name, route, result, answer))
        if case.get("then"):
            await seed(engine, changed(data.rows, variant["ops"]), data.applications)
    if "mcp" not in case:
        return Record(case, variant["id"], tuple(asked))
    result, _ = await ask_mcp(case["mcp"]["args"], calls)
    return Record(case, variant["id"], tuple(asked), result,
                  judge.mcp_passes(result, case["mcp"]["expect"]))


async def evaluate(client: Any, engine: Any, calls: Calls, data: EvalSet) -> list[Record]:
    records = []
    for variant in data.variants:
        rows = changed(data.rows, variant["ops"])
        ids = {row["key"]: str(row_id(row["key"])) for row in rows}
        await seed(engine, rows, data.applications)
        for case in variant["cases"]:
            records.append(await _ask(client, calls, engine, data, variant, case, ids))
    return records

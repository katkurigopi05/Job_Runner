"""Totals for a run. Nothing here prints a question or an answer."""
from __future__ import annotations

import math
from collections import Counter
from typing import Any

from evalkit import judge
from evalkit.run import ROUTES, Record

#: Kinds of expectation that have a number to give; coverage is measured on these.
_SUPPORTED = {"count", "percent", "groups"}
_SILENT = {judge.ABSTAINED, judge.CLARIFIES, judge.MODEL, judge.ERROR}


def percentile(values: list[float], share: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return round(ordered[max(0, math.ceil(share * len(ordered)) - 1)], 1)


def _numbered(record: Record) -> list[str]:
    """Each ask judged for its number alone: explaining a limit is not answering."""
    expect = {**record.case["expect"], "or_limit": False}
    return [judge.verdict(one.answer, expect, {}) for one in record.asked]


def _coverage(records: list[Record]) -> dict[str, Any]:
    supported = [r for r in records if r.case["expect"]["kind"] in _SUPPORTED]
    answered = [r for r in supported if not set(_numbered(r)) & _SILENT]
    right = [r for r in answered if r.failure is None and set(_numbered(r)) == {judge.PASS}]
    return {
        "supported": len(supported),
        "answered": len(answered),
        "coverage_pct": round(100 * len(answered) / len(supported), 1) if supported else None,
        "right": len(right),
        "right_pct": round(100 * len(right) / len(supported), 1) if supported else None,
    }


def _family(records: list[Record]) -> dict[str, Any]:
    failures = Counter(r.failure for r in records if r.failure is not None)
    mcp = [r for r in records if r.mcp_ok is not None]
    return {
        "cases": len(records),
        "passed": sum(r.failure is None for r in records),
        "failures": dict(failures.most_common()),
        "mcp_checked": len(mcp),
        "mcp_passed": sum(bool(r.mcp_ok) for r in mcp),
    }


def totals(records: list[Record]) -> dict[str, Any]:
    families = list(dict.fromkeys(r.case["family"] for r in records))
    asks = [a for r in records for a in r.asked]
    calls: Counter[str] = Counter()
    for one in asks:
        calls.update(one.answer.calls)
    return {
        "all": _family(records),
        "asks": {"total": len(asks), "passed": sum(a.result == judge.PASS for a in asks),
                 "failures": dict(Counter(a.result for a in asks if a.result != judge.PASS))},
        "by_chat": {
            chat: {"asks": len(group), "passed": sum(a.result == judge.PASS for a in group)}
            for chat in dict.fromkeys(a.chat for a in asks)
            for group in [[a for a in asks if a.chat == chat]]
        },
        "families": {f: _family([r for r in records if r.case["family"] == f]) for f in families},
        "coverage": _coverage(records),
        "blocked_calls": dict(calls),
        "cases_with_calls": sum(bool(r.calls) for r in records),
        "passed_despite_a_call": sum(r.failure is None and bool(r.calls) for r in records),
        "latency_ms": {
            route: {"n": len(times), "p50": percentile(times, 0.5), "p95": percentile(times, 0.95)}
            for route in ROUTES
            for times in [[a.answer.ms for a in asks if a.route == route]]
        },
    }


def details(records: list[Record]) -> list[dict[str, Any]]:
    return [
        {
            "id": r.case["id"], "family": r.case["family"], "variant": r.variant,
            "question": r.case["question"], "after": r.case.get("after", []),
            "expect": r.case["expect"], "failure": r.failure,
            "mcp": r.mcp if r.mcp_ok is False else None, "mcp_ok": r.mcp_ok,
            "asked": [
                {"chat": a.chat, "route": a.route, "result": a.result, "status": a.answer.status,
                 "calls": a.answer.calls, "reply": a.answer.text[:900],
                 "provider": a.answer.body.get("provider")}
                for a in r.asked
            ],
        }
        for r in records
    ]


def as_text(name: str, revision: str, summary: dict[str, Any]) -> str:
    lines = [f"{name} at {revision}", f"{'family':34} {'pass':>7} {'mcp':>7}  failures"]
    for family, row in [*summary["families"].items(), ("ALL", summary["all"])]:
        failures = ", ".join(f"{kind} {count}" for kind, count in row["failures"].items())
        mcp = f"{row['mcp_passed']}/{row['mcp_checked']}" if row["mcp_checked"] else "-"
        lines.append(f"{family:34} {row['passed']:>3}/{row['cases']:<3} {mcp:>7}  {failures}")
    for key in ("coverage", "asks", "by_chat", "blocked_calls", "cases_with_calls",
                "passed_despite_a_call", "latency_ms"):
        lines.append(f"{key}: {summary[key]}")
    return "\n".join(lines)

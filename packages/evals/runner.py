"""Run release checks locally. Only --pgvector and --record-db access the configured database."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import math
import subprocess
import sys
from pathlib import Path
from time import perf_counter
from typing import Any

from packages.evals.metrics import classification, grounding, ranking
from packages.evals.telemetry import digest
from packages.inbox.classify import CLASSIFY_SYSTEM_PROMPT
from packages.llm.router import evaluation_provider
from packages.matching.embed import LexicalEmbedder
from packages.matching.query_vectors import QUERY_PREFIX
from packages.matching.qwen_scoring import QwenBatch
from packages.tailor.rewrite import guard_enforced, system_prompt

ROOT = Path(__file__).parent
BASELINE = ROOT / "baselines/main.json"
QWEN_BASELINE = ROOT / "baselines/qwen.json"
FILES = {"match": "matching_golden", "tailor": "tailor_adversarial", "inbox": "inbox_threads"}
# Each tuple specifies the minimum and maximum inclusive. Missing measurements fail.
LIMITS: dict[str, dict[str, tuple[float, float]]] = {
    "match": {
        "recall_at_50": (0.95, 1),
        "ndcg_at_10": (0.82, 1),
        "leakage_at_20": (0, 0),
        "kendall_tau": (0.85, 1),
    },
    "tailor": {
        "unsafe_accepted": (0, 0),
        "pii_leaks": (0, 0),
        "safe_blocked": (0, 0),
        "provider_failures": (0, 0),
        "accepted_edits": (1, math.inf),
        "live_blocked": (0, 0),
    },
    "inbox": {
        "critical_recall": (0.99, 1),
        "auto_reject_precision": (0.98, 1),
        "abstention_rate": (0, 0.15),
        "thread_accuracy": (0.95, 1),
    },
}


def gates(stage: str, entry: dict[str, Any], baseline: dict[str, Any]) -> list[str]:
    errors = []
    if entry["dataset_version"] != baseline["dataset_version"]:
        errors.append("fixture digest changed, review baseline")
    for name, (low, high) in LIMITS[stage].items():
        value = entry["metrics"].get(name)
        if type(value) not in (int, float) or not math.isfinite(value) or not low <= value <= high:
            errors.append(f"{name}={value} outside [{low}, {high}]")
    if stage == "match":
        old = baseline["metrics"]["ndcg_at_10"]
        if (
            not math.isfinite(old)
            or not 0 <= old <= 1
            or entry["metrics"]["ndcg_at_10"] < old - 0.02
        ):
            errors.append("ndcg_at_10 regression > 0.02 or invalid baseline")
    if entry.get("route_errors"):
        errors.append("local model failed")
    return errors


async def evaluate(
    stage: str,
    baseline: dict[str, Any] | None,
    *,
    embedding: str = "lexical",
    pgvector: bool = False,
    model_profile: str | None = None,
) -> dict[str, Any]:
    raw = (ROOT / "fixtures" / f"{FILES[stage]}.jsonl").read_text()
    rows = [json.loads(line) for line in raw.splitlines()]
    entry: dict[str, Any] = {"dataset_version": digest(raw), "rows": len(rows)}
    provider = evaluation_provider(model_profile) if model_profile and stage != "match" else None
    start = perf_counter()
    if stage == "match":
        if embedding not in {"lexical", "qwen"}:
            raise ValueError("Unsupported embedding backend")
        encoder = QwenBatch() if embedding == "qwen" else LexicalEmbedder()
        prompt = "score_posting/v1"
        if isinstance(encoder, QwenBatch):
            entry["model_build"] = encoder.build
            prompt += QUERY_PREFIX
        entry["dimensions"] = encoder.dim
        entry["model_id"] = encoder.name
        scores = None if baseline is None else baseline["scores"]
        if baseline is not None and not scores:
            raise ValueError("Missing baseline scores")
        entry["retrieval"] = "pgvector" if pgvector else "cosine"
        if pgvector:
            from packages.core.db import get_sessionmaker

            async with get_sessionmaker()() as session:
                entry["metrics"], entry["scores"] = await ranking.evaluate(
                    rows, scores, encoder, session
                )
        else:
            entry["metrics"], entry["scores"] = await ranking.evaluate(rows, scores, encoder)
    elif stage == "tailor":
        prompt = system_prompt(guard_enforced() if provider else True)
        entry["model_id"] = provider.model if provider else "verifier"
        entry["metrics"] = await grounding.evaluate(rows, provider)
    else:
        prompt = CLASSIFY_SYSTEM_PROMPT
        entry["model_id"] = "rules+bayes" + (f"+{provider.model}" if provider else "")
        entry["metrics"] = await classification.evaluate(rows, provider)
    if provider:
        entry.update(
            route_errors=provider.failures,
            calls=provider.calls,
            tokens_in=provider.tokens_in or None,
            tokens_out=provider.tokens_out or None,
            temperature=0,
            seed=42,
        )
    entry.update(prompt_hash=digest(prompt), latency_ms=(perf_counter() - start) * 1000)
    if baseline is not None:
        entry["errors"] = gates(stage, entry, baseline)
        entry["delta"] = {
            key: value - baseline["metrics"][key]
            for key, value in entry["metrics"].items()
            if isinstance(value, (int, float))
            and isinstance(baseline["metrics"].get(key), (int, float))
        }
        entry["prompt_changed"] = entry["prompt_hash"] != baseline["prompt_hash"]
    return entry


async def record(report: dict[str, Any]) -> None:
    from packages.core.db import get_sessionmaker
    from packages.core.models_evals import EvalRun, LLMTrace

    async with get_sessionmaker().begin() as session:
        for stage, item in report["stages"].items():
            passed = not item["errors"]
            run = EvalRun(
                git_sha=report["git_sha"],
                stage=stage,
                dataset_version=item["dataset_version"],
                model_id=item["model_id"],
                metrics_json=item["metrics"],
                passed_gates=passed,
            )
            session.add(run)
            await session.flush()
            session.add(
                LLMTrace(
                    run_id=run.run_id,
                    stage=stage,
                    model_id=item["model_id"],
                    prompt_hash=item["prompt_hash"],
                    input_hash=run.dataset_version,
                    latency_ms=item["latency_ms"],
                    tokens_in=item.get("tokens_in"),
                    tokens_out=item.get("tokens_out"),
                    verifier_status="PASS" if passed else "BLOCK",
                )
            )


async def run(args: argparse.Namespace) -> int:
    stages = list(FILES) if args.stage == "all" else args.stage.split(",")
    baseline = json.loads(args.compare.read_text())
    git = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True, check=False
    )
    report: dict[str, Any] = {"git_sha": git.stdout.strip() or "unknown", "stages": {}}
    with contextlib.redirect_stdout(sys.stderr):
        for stage in stages:
            report["stages"][stage] = await evaluate(
                stage,
                baseline["stages"][stage],
                embedding=args.embedding,
                pgvector=args.pgvector,
                model_profile=args.model_profile,
            )
        if args.record_db:
            await record(report)
    print(json.dumps(report, sort_keys=True, indent=2, allow_nan=False))
    failed = any(item["errors"] for item in report["stages"].values())
    return int(failed and args.fail_on_regression)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage", default="all", help="all or comma-separated match,tailor,inbox")
    parser.add_argument("--mode", choices=("deterministic", "local"), default=None)
    parser.add_argument("--model-profile", choices=("qwen3-local",))
    parser.add_argument("--embedding", choices=("lexical", "qwen"), default="lexical")
    parser.add_argument("--compare", type=Path)
    parser.add_argument("--pgvector", action="store_true")
    parser.add_argument("--record-db", action="store_true")
    parser.add_argument("--fail-on-regression", action="store_true")
    args = parser.parse_args()
    if args.stage != "all" and not set(args.stage.split(",")) <= FILES.keys():
        parser.error("unknown stage")
    if args.mode == "deterministic" and (args.model_profile or args.embedding == "qwen"):
        parser.error("deterministic mode does not contact a model")
    if args.mode == "local" and not args.model_profile and args.embedding != "qwen":
        parser.error("local mode requires --embedding qwen or --model-profile")
    if args.compare is None:
        args.compare = QWEN_BASELINE if args.embedding == "qwen" else BASELINE
    raise SystemExit(asyncio.run(run(args)))


if __name__ == "__main__":
    main()

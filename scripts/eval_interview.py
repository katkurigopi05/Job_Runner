"""Evaluate saved interview citations and run a company-grouped ranker in shadow."""

from __future__ import annotations

import argparse
import asyncio
import json
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from statistics import mean
from typing import Any
from uuid import UUID, uuid5

import numpy as np
from sqlalchemy import func, select

from packages.core.db import get_sessionmaker
from packages.core.models_interview import InterviewJudgment, InterviewPlan
from packages.interview.benchmark import (
    DEFAULT_CROSS_ENCODER,
    QUEUE_PATH,
    apply_synthetic_grades,
    evaluate_methods,
    load_review_queue,
    write_review_queue,
)
from packages.interview.plan import CANDIDATE_KINDS, key
from packages.matching.judged_scores import score_ranking
from packages.matching.skill_vocab import find_skills

MIN_LABELS = 30
MIN_COMPANIES = 5


@dataclass(frozen=True)
class Label:
    company: str
    query: str
    source: UUID
    features: tuple[float, ...]
    baseline: float
    grade: int


def _tokens(value: str) -> set[str]:
    return set(re.findall(r"[a-z][a-z0-9+#.-]{2,}", value.casefold()))


def _label(judgment, plan: InterviewPlan) -> Label | None:
    company = (plan.inputs.get("company") or "").strip().casefold()
    if plan.inputs.get("fixture") or not company:
        return None
    item = next((s for s in plan.progress["evidence"] if s["id"] == judgment.evidence), None)
    coverage = next(
        (
            row
            for row in plan.progress["plan"]["coverage"]
            if row["requirement"]["id"] == judgment.requirement
        ),
        None,
    )
    if not item or not coverage or item["kind"] not in CANDIDATE_KINDS:
        return None
    req = coverage["requirement"]
    required = set(req["skills"])
    skills = {skill.key for skill in find_skills(item["excerpt"])}
    terms = _tokens(req["wording"])
    token_overlap = len(terms & _tokens(item["excerpt"])) / max(1, len(terms))
    semantic_overlap = len(required & skills) / max(1, len(required))
    ranked = coverage["evidence_ids"]
    baseline = 1 / (ranked.index(item["id"]) + 1) if item["id"] in ranked else 0.0
    q = key(company, " ".join(req["wording"].casefold().split()))
    source = uuid5(UUID(int=0), key(item["kind"], " ".join(item["excerpt"].split())))
    return Label(
        company,
        q,
        source,
        (
            1.0,
            baseline,
            token_overlap,
            semantic_overlap,
            float(item["kind"] == "project"),
            float(item["kind"] == "coursework"),
        ),
        baseline,
        judgment.grade,
    )


def shadow(labels: list[Label]) -> dict:
    distinct = {(row.company, row.query, row.source): row for row in labels}
    labels = list(distinct.values())
    companies = sorted({row.company for row in labels}, key=lambda value: key("holdout", value))
    result = {"independent_live_labels": len(labels), "labeled_companies": len(companies)}
    if len(labels) < MIN_LABELS or len(companies) < MIN_COMPANIES:
        return {
            **result,
            "status": "insufficient_labels",
            "minimum_labels": MIN_LABELS,
            "minimum_companies": MIN_COMPANIES,
        }
    held_out = set(companies[: max(1, len(companies) // 4)])
    train = [row for row in labels if row.company not in held_out]
    test = [row for row in labels if row.company in held_out]
    if len({row.grade for row in train}) < 2:
        return {**result, "status": "insufficient_training_grade_variation"}
    x = np.asarray([row.features for row in train])
    y = np.asarray([row.grade for row in train])
    weights = np.linalg.solve(x.T @ x + np.eye(x.shape[1]), x.T @ y)
    groups = defaultdict(list)
    for label in test:
        groups[label.query].append(label)
    baseline, trained = [], []
    for pool in groups.values():
        if len(pool) < 2 or len({row.grade for row in pool}) < 2:
            continue
        grades = {row.source: row.grade for row in pool}
        for rows, metrics in (
            (sorted(pool, key=lambda row: (-row.baseline, row.source)), baseline),
            (sorted(pool, key=lambda row: (-float(weights @ row.features), row.source)), trained),
        ):
            value = score_ranking([row.source for row in rows], grades, 10)["ndcg_at_depth"]
            if value is not None:
                metrics.append(value)
    if not baseline:
        return {**result, "status": "insufficient_held_out_query_variation"}
    return {
        **result,
        "status": "completed_shadow_evaluation",
        "train_labels": len(train),
        "holdout_labels": len(test),
        "holdout_companies": len(held_out),
        "graded_holdout_queries": len(baseline),
        "baseline_ndcg_at_10": mean(baseline),
        "trained_ndcg_at_10": mean(trained),
        "paired_mean_difference": mean(b - a for a, b in zip(baseline, trained, strict=True)),
        "scope": "Judged evidence pool only. Serving ranker is unchanged.",
    }


def citation_audit(plans) -> dict:
    report = {
        "plans": 0,
        "topic_references": 0,
        "coverage_references": 0,
        "unresolved_references": 0,
        "judged_coverage_references": 0,
        "relevant_coverage_references": 0,
    }
    for plan, votes in plans:
        report["plans"] += 1
        material = plan.progress["plan"]
        sources = {item["id"]: item for item in plan.progress["evidence"]}
        for topic in material["topics"]:
            for source in topic["evidence_ids"]:
                report["topic_references"] += 1
                report["unresolved_references"] += int(source not in sources)
        for coverage in material["coverage"]:
            for source in coverage["evidence_ids"]:
                report["coverage_references"] += 1
                report["unresolved_references"] += int(source not in sources)
                grade = votes.get((coverage["requirement"]["id"], source))
                if grade is not None:
                    report["judged_coverage_references"] += 1
                    report["relevant_coverage_references"] += int(grade >= 1)
    return report


def queue_summary(queue: list[dict[str, Any]], queue_path: Path) -> dict[str, Any]:
    roles = Counter(str(item.get("role_family")) for item in queue)
    human_graded = [
        item
        for item in queue
        if item.get("relevant") is not None
        and item.get("support") is not None
        and item.get("label_source") != "synthetic_fixture"
    ]
    score_keys = {"score", "rules_score", "ridge_score", "cross_encoder_score", "model_score"}
    has_scores = any(score_keys & set(item.keys()) for item in queue)
    return {
        "path": str(queue_path),
        "total_pairs": len(queue),
        "human_graded_pairs": len(human_graded),
        "ungraded_pairs": len(queue) - len(human_graded),
        "role_counts": dict(roles),
        "companies": len({str(item.get("company")) for item in queue}),
        "model_scores_hidden": not has_scores,
        "grading_instructions": [
            (
                "Open seeds/interview_evidence_queue.json (or use the Grade evidence "
                "relevance panel in the Interview Prep dashboard). Model scores are hidden."
            ),
            "Record two independent judgments for each (requirement, excerpt) pair:",
            (
                "  1. relevant: integer 2 (Directly relevant), 1 (Somewhat relevant), "
                "or 0 (Irrelevant)."
            ),
            (
                "  2. support: 'full' (fully supports the requirement), 'partial' "
                "(near-miss such as inference vs. training or prototype/coursework "
                "vs. production), 'contradicts' (explicit negation or caveat), "
                "or 'none' (no support)."
            ),
            (
                "Re-run `.venv/bin/python -m scripts.eval_interview` to evaluate "
                "once human grades are saved."
            ),
        ],
        "evaluation_command": ".venv/bin/python -m scripts.eval_interview",
        "synthetic_benchmark_command": (
            ".venv/bin/python -m scripts.eval_interview --synthetic-benchmark"
        ),
    }


async def _db_report() -> dict[str, Any]:
    try:
        async with get_sessionmaker()() as session:
            count = int(
                await session.scalar(select(func.count()).select_from(InterviewJudgment)) or 0
            )
            two_part = int(
                await session.scalar(
                    select(func.count())
                    .select_from(InterviewJudgment)
                    .where(InterviewJudgment.support.is_not(None))
                )
                or 0
            )
            grades: dict[UUID, dict[tuple[str, str], int]] = defaultdict(dict)
            labels: list[Label] = []
            rows = await session.execute(
                select(InterviewJudgment, InterviewPlan)
                .join(InterviewPlan)
                .order_by(InterviewPlan.created_at, InterviewJudgment.id)
            )
            for judgment, plan in rows:
                grades[plan.id][judgment.requirement, judgment.evidence] = judgment.grade
                label = _label(judgment, plan)
                if label:
                    labels.append(label)
            plans = list(await session.scalars(select(InterviewPlan)))
        return {
            "database_reachable": True,
            "stored_labels_including_fixtures": count,
            "stored_two_part_judgments": two_part,
            "fixture_citations": citation_audit(
                (plan, grades[plan.id]) for plan in plans if plan.inputs.get("fixture")
            ),
            "live_citations": citation_audit(
                (plan, grades[plan.id]) for plan in plans if not plan.inputs.get("fixture")
            ),
            "ranker": shadow(labels),
        }
    except Exception as exc:
        return {
            "database_reachable": False,
            "database_note": (
                f"Database unavailable ({type(exc).__name__}); "
                "reporting queue and benchmark results."
            ),
            "stored_labels_including_fixtures": 0,
            "stored_two_part_judgments": 0,
        }


async def main(argv: list[str] | None = None) -> dict[str, Any]:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--queue",
        type=Path,
        default=QUEUE_PATH,
        help="Path to the 100-pair blind review queue JSON.",
    )
    parser.add_argument(
        "--write-queue",
        action="store_true",
        help="Regenerate the ungraded 100-pair review queue before evaluating.",
    )
    parser.add_argument(
        "--synthetic-benchmark",
        action="store_true",
        help="Run the rules vs. ridge vs. cross-encoder benchmark using synthetic fixture grades.",
    )
    parser.add_argument(
        "--model",
        default=DEFAULT_CROSS_ENCODER,
        help="Pretrained cross-encoder model name for shadow evaluation.",
    )
    parser.add_argument(
        "--no-db",
        action="store_true",
        help="Skip querying PostgreSQL for stored live judgments.",
    )
    args = parser.parse_args(argv)

    if args.write_queue or not args.queue.exists():
        write_review_queue(args.queue)
    queue = load_review_queue(args.queue)
    summary = queue_summary(queue, args.queue)

    db_info = (
        {
            "database_reachable": False,
            "stored_labels_including_fixtures": 0,
            "stored_two_part_judgments": 0,
        }
        if args.no_db
        else await _db_report()
    )

    human_graded = [
        item
        for item in queue
        if item.get("relevant") is not None
        and item.get("support") is not None
        and item.get("label_source") != "synthetic_fixture"
    ]
    report: dict[str, Any] = {
        **db_info,
        "actual_human_label_count": len(human_graded)
        + int(db_info.get("stored_two_part_judgments", 0)),
        "review_queue": summary,
    }

    if len(human_graded) >= MIN_LABELS:
        report["human_benchmark"] = {
            "label_source": "human_graded",
            **evaluate_methods(human_graded, model_name=args.model),
        }
    else:
        report["human_benchmark"] = {
            "status": "awaiting_human_grades",
            "label_source": "human_graded",
            "human_graded_queue_pairs": len(human_graded),
            "minimum_required_pairs": MIN_LABELS,
        }

    # Always run or allow synthetic fixture benchmark verification and mark it explicitly.
    if args.synthetic_benchmark or len(human_graded) < MIN_LABELS:
        synthetic_pairs = apply_synthetic_grades(queue)
        report["synthetic_fixture_benchmark"] = {
            "label_source": "synthetic_fixture",
            "synthetic_fixture_warning": (
                "SYNTHETIC FIXTURES ONLY: These grades test the company-held-out evaluation "
                "workflow and shadow cross-encoder comparison. Collect human grades in "
                "seeds/interview_evidence_queue.json before promoting the neural reranker."
            ),
            **evaluate_methods(synthetic_pairs, model_name=args.model),
        }

    print(json.dumps(report, indent=2))
    return report


if __name__ == "__main__":
    asyncio.run(main())

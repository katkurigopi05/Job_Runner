"""P1 real-world held-out retrieval evaluation on production PostgreSQL (READ ONLY).

Evaluates held-out questions from `seeds/chat_judgment_questions.json` against
open postings whose `content_hash` still matches `retrieval_judgments.content_hash`,
keeping independent (non-Claude) labels strictly separate from model-generated
(`claude:`) labels.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import subprocess
import time
from collections import defaultdict
from pathlib import Path
from statistics import fmean, median
from typing import Any

from sqlalchemy import select, text

from packages.core.db import get_engine, get_sessionmaker
from packages.core.models import Posting
from packages.core.models_judgments import RetrievalJudgment
from packages.matching import judged, judged_scores


def _aggregate(per_q: list[dict[str, Any]], field: str, judged_key: str) -> dict[str, Any]:
    ans = [x for x in per_q if x["expect"] == "answer"]
    scored_qs = [x for x in ans if x[field] and x[field]["ndcg_at_depth"] is not None]
    tot_ret = sum(x["returned"] for x in ans)
    tot_judged = sum(x[judged_key] for x in ans)
    return {
        "answerable_questions_total": len(ans),
        "questions_with_open_hash_matched_relevant_labels": len(scored_qs),
        "returned_slots_total": tot_ret,
        "judged_slots_in_top_k": tot_judged,
        "unjudged_slots_in_top_k": tot_ret - tot_judged,
        "label_coverage": round(tot_judged / tot_ret, 4) if tot_ret else 0.0,
        "mean_precision_at_5": round(fmean(x[field]["precision_at_5"] for x in scored_qs), 4)
        if scored_qs
        else None,
        "mean_recall_at_depth": round(fmean(x[field]["recall_at_depth"] for x in scored_qs), 4)
        if scored_qs
        else None,
        "mean_mrr": round(fmean(x[field]["reciprocal_rank"] for x in scored_qs), 4)
        if scored_qs
        else None,
        "mean_ndcg_at_depth": round(fmean(x[field]["ndcg_at_depth"] for x in scored_qs), 4)
        if scored_qs
        else None,
    }


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    out_path = parser.parse_args().out
    git_sha = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    qset = judged.load(judged.DEFAULT_SET)
    held_out_questions = [q for q in qset.questions if q.held_out]

    modes_to_run = [
        judged.Mode(
            name,
            {
                "chat_qwen_search": qwen,
                "chat_qwen_only": qwen,
                "chat_semantic_candidates": semantic,
                "chat_rerank_model": "",
                "chat_crag": False,
            },
        )
        for name, qwen, semantic in (
            ("lexical_control", False, False),
            ("qwen", True, False),
            ("qwen_semantic", True, True),
        )
    ]

    try:
        async with get_sessionmaker()() as session:
            await session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))

            # Load held-out judgments with open + content_hash status
            stmt = (
                select(
                    RetrievalJudgment.question_key,
                    RetrievalJudgment.posting_id,
                    RetrievalJudgment.relevance,
                    RetrievalJudgment.note,
                    RetrievalJudgment.content_hash.label("judged_hash"),
                    Posting.closed_at,
                    Posting.content_hash.label("current_hash"),
                )
                .outerjoin(Posting, Posting.id == RetrievalJudgment.posting_id)
                .where(
                    RetrievalJudgment.set_version == qset.version,
                    RetrievalJudgment.held_out.is_(True),
                )
            )
            jrows = (await session.execute(stmt)).all()

            owner_grades: dict[str, dict[Any, int]] = defaultdict(dict)
            model_grades: dict[str, dict[Any, int]] = defaultdict(dict)
            audit_counts = {
                "total_held_out_judgments": len(jrows),
                "closed_postings": 0,
                "open_hash_drift": 0,
                "open_hash_match_total": 0,
                "open_hash_match_owner": 0,
                "open_hash_match_model_claude": 0,
                "owner_total_all_states": 0,
                "model_claude_total_all_states": 0,
                "ungraded": 0,
            }
            for r in jrows:
                is_claude = bool(r.note and r.note.startswith(judged_scores.CLAUDE_NOTE))
                if is_claude:
                    audit_counts["model_claude_total_all_states"] += 1
                else:
                    audit_counts["owner_total_all_states"] += 1
                if r.relevance is None:
                    audit_counts["ungraded"] += 1
                    continue
                if r.closed_at is not None or r.current_hash is None:
                    audit_counts["closed_postings"] += 1
                    continue
                if r.current_hash != r.judged_hash:
                    audit_counts["open_hash_drift"] += 1
                    continue
                audit_counts["open_hash_match_total"] += 1
                if is_claude:
                    audit_counts["open_hash_match_model_claude"] += 1
                    model_grades[r.question_key][r.posting_id] = int(r.relevance)
                else:
                    audit_counts["open_hash_match_owner"] += 1
                    owner_grades[r.question_key][r.posting_id] = int(r.relevance)

            results_by_mode: dict[str, Any] = {}
            for mode in modes_to_run:
                per_q: list[dict[str, Any]] = []
                with judged.searching_as(mode):
                    for q in held_out_questions:
                        t0 = time.perf_counter()
                        asked = await judged.ask(session, q.question, qset.depth)
                        dt = time.perf_counter() - t0
                        top = list(asked.ranked)[: qset.depth]
                        og = owner_grades.get(q.key, {})
                        mg = model_grades.get(q.key, {})

                        owner_scored = (
                            judged_scores.score_ranking(top, og, qset.depth)
                            if q.expect == "answer"
                            else None
                        )
                        model_scored = (
                            judged_scores.score_ranking(top, mg, qset.depth)
                            if q.expect == "answer"
                            else None
                        )
                        owner_judged_in_top = sum(1 for p in top if p in og)
                        model_judged_in_top = sum(1 for p in top if p in mg)
                        unjudged_in_top = sum(1 for p in top if p not in og and p not in mg)

                        abstention_ok = None
                        if q.expect == "none":
                            abstention_ok = asked.attempted and not top
                        elif q.expect == "not_searched":
                            abstention_ok = not asked.attempted

                        per_q.append(
                            {
                                "key": q.key,
                                "stratum": q.stratum,
                                "expect": q.expect,
                                "attempted": asked.attempted,
                                "returned": len(top),
                                "seconds": round(dt, 4),
                                "abstention_ok": abstention_ok,
                                "owner_pool_open_hash_match": len(og),
                                "owner_judged_in_top": owner_judged_in_top,
                                "model_pool_open_hash_match": len(mg),
                                "model_judged_in_top": model_judged_in_top,
                                "unjudged_in_top": unjudged_in_top,
                                "owner_metrics": owner_scored,
                                "model_metrics": model_scored,
                            }
                        )

                abs_qs = [x for x in per_q if x["expect"] != "answer"]
                results_by_mode[mode.name] = {
                    "settings": mode.settings,
                    "depth": qset.depth,
                    "median_seconds": round(median(x["seconds"] for x in per_q), 4),
                    "total_seconds": round(sum(x["seconds"] for x in per_q), 4),
                    "abstention_correct": sum(1 for x in abs_qs if x["abstention_ok"]),
                    "abstention_total": len(abs_qs),
                    "owner_only_summary": _aggregate(per_q, "owner_metrics", "owner_judged_in_top"),
                    "model_generated_claude_summary": _aggregate(
                        per_q, "model_metrics", "model_judged_in_top"
                    ),
                    "per_question": per_q,
                }

            await session.rollback()
    finally:
        await get_engine().dispose()

    report = {
        "git_sha": git_sha,
        "read_only_transaction": True,
        "set_version": qset.version,
        "depth": qset.depth,
        "held_out_questions_count": len(held_out_questions),
        "judgment_audit": audit_counts,
        "coverage_threshold": 0.90,
        "status": "measured"
        if all(
            mode["owner_only_summary"]["label_coverage"] >= 0.90
            for mode in results_by_mode.values()
        )
        else "insufficient_human_coverage",
        "modes": results_by_mode,
    }
    out_path.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    print(f"Wrote {out_path}")
    print(f"Status: {report['status']}")


if __name__ == "__main__":
    asyncio.run(main())

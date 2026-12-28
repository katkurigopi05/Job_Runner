"""Evaluate the same inbox policy used before live status changes."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from packages.core.enums import Classification
from packages.inbox.decision import (
    CRITICAL,
    CRITICAL_MISS_COST,
    _distribution,
    classify_delta,
    decide,
    needs_review,
)


def _ece(samples: list[tuple[float, bool]]) -> float | None:
    """Ten equal-width confidence bins over calibrated top predictions only."""
    if not samples:
        return None
    errors = [0.0] * 10
    for confidence, correct in samples:
        errors[min(int(confidence * 10), 9)] += confidence - int(correct)
    return sum(map(abs, errors)) / len(samples)


async def evaluate(
    rows: list[dict[str, Any]],
    provider: object | None = None,
    *,
    on_prediction: Callable[[dict[str, object]], None] | None = None,
) -> dict[str, float | None]:
    """Score unique messages and the latest decision per thread, in delivery order.

    A gold 'review' denotes an intentionally ambiguous or unsafe message.
    Optional recorded probability distributions evaluate the calibrated policy
    separately from the normal classifier. Missing probabilities yield no ECE.
    """
    seen: set[str] = set()
    threads: dict[str, bool] = {}
    calibration: list[tuple[float, bool]] = []
    critical = hits = rejections = correct_rejections = abstentions = cost = 0
    for row in rows:
        message_id, thread = row["message_id"], row["thread_id"]
        if not message_id or not thread:
            raise ValueError("each message needs a message_id and thread_id")
        if message_id in seen:
            continue
        seen.add(message_id)
        label = "info_request" if row["label"] == "outreach" else row["label"]
        expected = None if label == "review" else Classification(label)
        if "probabilities" in row:
            probabilities = row["probabilities"]
            calibrated = row.get("calibrated") is True
            prediction = decide(probabilities, calibrated=calibrated)
            if calibrated and probabilities and expected is not None:
                scores = _distribution(probabilities)
                top = max(scores, key=scores.__getitem__)
                calibration.append((scores[top], top == expected))
        else:
            result = await classify_delta(row["subject"], row["body"], provider=provider)
            prediction = None if needs_review(result) else result.classification

        correct = expected == prediction
        threads[thread] = correct
        critical += expected in CRITICAL
        hits += expected in CRITICAL and correct
        rejections += prediction is Classification.REJECTION
        correct_rejections += prediction is Classification.REJECTION and correct
        abstentions += prediction is None
        penalty = 0 if correct else CRITICAL_MISS_COST if expected in CRITICAL else 1
        cost += penalty
        if on_prediction:
            on_prediction(
                {
                    "message_id": message_id,
                    "thread_id": thread,
                    "label": label,
                    "prediction": prediction.value if prediction else None,
                    "abstained": prediction is None,
                    "cost": penalty,
                }
            )
    return {
        "critical_recall": hits / critical if critical else None,
        "auto_reject_precision": correct_rejections / rejections if rejections else None,
        "abstention_rate": abstentions / len(seen) if seen else None,
        "thread_accuracy": sum(threads.values()) / len(threads) if threads else None,
        "weighted_cost": float(cost),
        "ece": _ece(calibration),
    }

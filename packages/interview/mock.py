"""A single question, answer, follow-up, answer and rubric feedback."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from packages.interview.plan import RUBRIC
from packages.interview.research import interview_provider, structured
from packages.llm.audit import AuditUnavailable
from packages.llm.provider import LLMError
from packages.llm.quota import QuotaExceeded

FocusKind = Literal["requirement", "project", "gap", "question"]


class MockInput(BaseModel):
    action: Literal["start", "answer"]
    answer: str = Field(default="", max_length=3000)
    turn: Literal["question", "followup"] | None = None
    use_kaggle: bool = False
    focus_kind: FocusKind | None = None
    requirement_id: str | None = Field(default=None, max_length=64)
    evidence_id: str | None = Field(default=None, max_length=64)
    question: str | None = Field(default=None, max_length=300)


class Followup(BaseModel):
    question: str = Field(min_length=1, max_length=300)


class Feedback(BaseModel):
    relevance: str = Field(min_length=1, max_length=400)
    evidence: str = Field(min_length=1, max_length=400)
    reasoning: str = Field(min_length=1, max_length=400)


_CANDIDATE_KINDS = {"resume", "project", "coursework", "internship"}


def _is_threshold_change(text: str) -> bool:
    lowered = text.lower()
    return "threshold" in lowered and any(
        token in lowered
        for token in ("lower", "reduc", "churn", "precision", "recall", "cutoff", "operating point")
    )


def _requirement_meta(entry: dict[str, Any]) -> tuple[str, str]:
    raw = entry.get("requirement")
    if isinstance(raw, dict):
        req_id = str(raw.get("id") or "")
        text = str(raw.get("text") or raw.get("wording") or "").strip()
        return req_id, text
    if isinstance(raw, str):
        return str(entry.get("id") or raw), raw.strip()
    return "", ""


def _saved_questions(plan: dict[str, Any]) -> list[str]:
    questions = [
        *(plan.get("questions") or []),
        *(plan.get("model_questions") or []),
    ]
    cleaned = list(dict.fromkeys(q.strip() for q in questions if isinstance(q, str) and q.strip()))
    return cleaned or [
        "Walk through a technical decision you made recently and how you verified the result."
    ]


def _find_coverage_entry(
    items: list[dict[str, Any]], requirement_id: str | None
) -> dict[str, Any] | None:
    if not items:
        return None
    if requirement_id is None:
        return items[0]
    for item in items:
        req_id, req_text = _requirement_meta(item)
        if requirement_id in {req_id, req_text}:
            return item
    return None


def _resolve_start(progress: dict[str, Any], body: MockInput) -> tuple[str, dict[str, Any]]:
    raw_plan = progress.get("plan")
    plan: dict[str, Any] = raw_plan if isinstance(raw_plan, dict) else {}
    raw_ev = progress.get("evidence")
    raw_evidence: list[Any] = raw_ev if isinstance(raw_ev, list) else []
    evidence_by_id = {
        str(item["id"]): item for item in raw_evidence if isinstance(item, dict) and item.get("id")
    }
    candidate_evidence = [
        item
        for item in raw_evidence
        if isinstance(item, dict) and item.get("kind") in _CANDIDATE_KINDS
    ]
    coverage = [item for item in (plan.get("coverage") or []) if isinstance(item, dict)]
    gaps = [
        item
        for item in (plan.get("gaps") or [c for c in coverage if c.get("status") != "demonstrated"])
        if isinstance(item, dict)
    ]
    saved = _saved_questions(plan)

    kind: FocusKind = body.focus_kind or (
        "project"
        if body.evidence_id and not body.requirement_id
        else "requirement"
        if body.requirement_id
        else "question"
    )

    if kind == "question":
        chosen = body.question.strip() if body.question else saved[0]
        if body.question and chosen not in saved:
            raise ValueError("Choose a saved practice question from this plan.")
        return chosen, {
            "kind": "question",
            "label": "Saved practice question",
            "text": chosen,
            "requirement_id": None,
            "evidence_id": None,
            "exercise": None,
        }

    if kind == "project":
        source = (
            evidence_by_id.get(body.evidence_id)
            if body.evidence_id
            else next(
                (item for item in candidate_evidence if item.get("kind") == "project"),
                candidate_evidence[0] if candidate_evidence else None,
            )
        )
        if source is None or source.get("kind") not in _CANDIDATE_KINDS:
            raise ValueError("Choose a verified project or candidate excerpt from this plan.")
        excerpt = str(source.get("excerpt") or "").strip()
        label = str(source.get("reference") or source.get("label") or "Verified project").strip()
        if _is_threshold_change(excerpt):
            question = "Why did you lower the threshold, and what happened to precision?"
        else:
            snippet = excerpt[:120].rstrip(".")
            question = (
                f'In {label} ("{snippet}"), what key design decision did you make, '
                "and how did you verify the result?"
            )[:300]
        return question, {
            "kind": "project",
            "label": label,
            "text": excerpt,
            "requirement_id": body.requirement_id,
            "evidence_id": str(source["id"]),
            "exercise": None,
        }

    if kind == "gap":
        entry = _find_coverage_entry(gaps, body.requirement_id)
        if entry is None:
            raise ValueError("Choose a skill gap from this plan.")
        req_id, req_text = _requirement_meta(entry)
        status = str(entry.get("status") or "missing")
        exercise = str(
            entry.get("next_action")
            or entry.get("action")
            or (
                f'Build a small verification exercise for "{req_text[:90]}" '
                "and record the trade-offs."
            )
        )
        ev_ids = [str(eid) for eid in (entry.get("evidence_ids") or []) if eid]
        linked = (
            evidence_by_id.get(body.evidence_id)
            if body.evidence_id
            else evidence_by_id.get(ev_ids[0])
            if ev_ids
            else None
        )
        clean_req = req_text.rstrip(".")
        if linked and linked.get("excerpt"):
            snippet = str(linked["excerpt"])[:80].rstrip(".")
            question = (
                f'Practice exercise for "{clean_req}": starting from "{snippet}", '
                "what small prototype or production check would you run before the interview?"
            )[:300]
        else:
            question = (
                f'Practice exercise for "{clean_req}": outline a small exercise you would build '
                "before the interview and how you would verify it works."
            )[:300]
        return question, {
            "kind": "gap",
            "label": f"Skill gap ({status})",
            "text": req_text,
            "requirement_id": req_id or None,
            "evidence_id": str(linked["id"]) if linked else None,
            "exercise": exercise,
        }

    entry = _find_coverage_entry(coverage, body.requirement_id)
    if entry is None:
        raise ValueError("Choose a job requirement from this plan.")
    req_id, req_text = _requirement_meta(entry)
    status = str(entry.get("status") or "missing")
    ev_ids = [str(eid) for eid in (entry.get("evidence_ids") or []) if eid]
    linked = (
        evidence_by_id.get(body.evidence_id)
        if body.evidence_id
        else evidence_by_id.get(ev_ids[0])
        if ev_ids
        else None
    )
    req_exercise: str | None = str(entry.get("next_action") or entry.get("action") or "") or None
    clean_req = req_text.rstrip(".")
    if linked and _is_threshold_change(str(linked.get("excerpt") or "")):
        question = "Why did you lower the threshold, and what happened to precision?"
    elif status in {"partial", "missing"}:
        question = (
            f'Practice exercise for "{clean_req}": what concrete check or prototype '
            "would you build to close this requirement gap before the interview?"
        )[:300]
    elif linked and linked.get("excerpt"):
        snippet = str(linked["excerpt"])[:95].rstrip(".")
        question = (
            f'For "{clean_req}", your evidence notes "{snippet}". '
            "Walk through your design decision and how you verified the outcome."
        )[:300]
    else:
        question = (
            f'Walk through a concrete example where you met "{clean_req}" '
            "and how you verified the result."
        )[:300]
    return question, {
        "kind": "requirement",
        "label": f"Job requirement ({status})",
        "text": req_text,
        "requirement_id": req_id or None,
        "evidence_id": str(linked["id"]) if linked else None,
        "exercise": req_exercise,
    }


def _local_followup(focus: dict[str, Any]) -> str:
    kind = focus.get("kind")
    text = str(focus.get("text") or "")
    label = str(focus.get("label") or "your example")
    if _is_threshold_change(text):
        return (
            "Pick one decision from your answer about the threshold change. "
            "How did you validate the precision-recall trade-off, and what "
            "alternative cutoff did you test?"
        )[:300]
    if kind == "project":
        return (
            f"Pick one decision from your answer on {label[:60]}. "
            "What alternative did you consider, and how did you verify the result?"
        )[:300]
    if kind == "gap":
        clean = text[:75].rstrip(".")
        return (
            f'Pick one decision from your answer for the "{clean}" practice exercise. '
            "What failure mode would you test first, and how would you verify the fix?"
        )[:300]
    if kind == "requirement":
        clean = text[:75].rstrip(".")
        return (
            f'Pick one decision from your answer for "{clean}". '
            "What alternative did you consider, and how would you test your choice?"
        )[:300]
    return (
        "Pick one decision from your answer. What alternative did you consider, "
        "and how would you test your choice?"
    )


def _local_feedback(focus: dict[str, Any], first_answer: str, followup_answer: str) -> Feedback:
    kind = focus.get("kind")
    text = str(focus.get("text") or "")
    label = str(focus.get("label") or "the selected topic")
    short_first = len(first_answer.split()) < 20
    short_followup = len(followup_answer.split()) < 20

    if _is_threshold_change(text):
        return Feedback(
            relevance=(
                "State the threshold change directly first, then explain the "
                "business error cost that motivated it."
                if short_first
                else "Good focus on the threshold decision; keep the opening "
                "sentence tied to the operating point."
            ),
            evidence=(
                f'Tie your explanation to {label} ("{text[:110]}") and cite '
                "the exact precision and recall shift."
            )[:400],
            reasoning=(
                "Compare one alternative operating point or calibration check "
                "and state the test that guards precision."
                if short_followup
                else "Explain what precision drop or drift signal in production "
                "would make you revert the threshold."
            ),
        )

    if kind == "project":
        return Feedback(
            relevance=(
                f"Lead with a direct answer tied to {label}, then connect your "
                "example back to the question."
                if short_first
                else f"Check that your first two sentences stay anchored to {label}."
            )[:400],
            evidence=(
                f'Ground the claim in your verified excerpt ("{text[:120]}") '
                "and state your specific contribution and measured result."
            )[:400],
            reasoning=(
                "Add an alternative design you rejected for this project, why "
                "you chose your approach, and one verification test."
                if short_followup
                else "Explain what failure signal or benchmark result would "
                "cause you to revise this project design."
            )[:400],
        )

    if kind == "gap":
        exercise = str(focus.get("exercise") or "the practice exercise")
        clean = text[:90].rstrip(".")
        return Feedback(
            relevance=(
                f'Start by stating the concrete goal for "{clean}" before '
                "walking through implementation steps."
                if short_first
                else f'Your answer stays focused on closing "{clean}".'
            )[:400],
            evidence=(
                "Turn this gap into proof by completing the practice exercise "
                f"({exercise[:140]}) and recording one verifiable check."
            )[:400],
            reasoning=(
                "Name one edge case or production failure mode your practice "
                "exercise must test before the interview."
                if short_followup
                else "State what benchmark or test outcome in your practice "
                "exercise proves the gap is closed."
            )[:400],
        )

    if kind == "requirement":
        clean_long = text[:100].rstrip(".")
        clean_short = text[:90].rstrip(".")
        return Feedback(
            relevance=(
                f'Lead with a direct answer showing how you address "{clean_long}".'
                if short_first
                else f'Check that your first two sentences directly address "{clean_long}".'
            )[:400],
            evidence=(
                f'Name the specific artifact for "{clean_short}", your personal '
                "contribution, and a verifiable outcome."
            )[:400],
            reasoning=(
                "Add an alternative approach, the trade-off behind your choice, "
                "and one test you would run."
                if short_followup
                else "Explain what production metric or failure mode would "
                "cause you to change your approach."
            )[:400],
        )

    return Feedback(
        relevance=(
            "Lead with a direct answer, then connect the example back to the question."
            if short_first
            else "Check that your first two sentences directly address the question."
        ),
        evidence="Name the artifact and your contribution. Use a verifiable result.",
        reasoning=(
            "Add an alternative, a reason for your choice, and one test you would run."
            if short_followup
            else "Explain what outcome would cause you to change your approach."
        ),
    )


async def advance(
    progress: dict[str, Any],
    body: MockInput,
    *,
    fixture: bool,
    share_mail: bool = False,
) -> dict[str, Any]:
    previous = progress.get("mock", {})
    if body.action == "start":
        question, focus = _resolve_start(progress, body)
        started: dict[str, Any] = {
            "stage": "question",
            "question": question,
            "rubric": list(RUBRIC),
            "focus": focus,
        }
        if focus.get("exercise"):
            started["exercise"] = focus["exercise"]
        return started
    stage = previous.get("stage")
    if stage not in {"question", "followup"} or stage != body.turn or not body.answer.strip():
        raise ValueError("Answer the current mock question first.")
    answer = body.answer.strip()
    focus = previous.get("focus") or {
        "kind": "question",
        "label": "Saved practice question",
        "text": previous.get("question", ""),
        "requirement_id": None,
        "evidence_id": None,
        "exercise": None,
    }
    result = {**previous, "focus": focus}
    trace: dict[str, Any] = {}
    use_kaggle = body.use_kaggle and not fixture
    mode = "fixture" if fixture else "local"
    model_result = None
    if use_kaggle:
        try:
            provider = interview_provider()
            prompt = {
                "task": (
                    "Ask one relevant follow-up about the user's answer."
                    if stage == "question"
                    else "Give concise qualitative feedback for each rubric criterion. "
                    "Cite only what the user says and distinguish verified evidence from claims."
                ),
                "rubric": list(RUBRIC),
                "focus_kind": focus.get("kind", "question"),
                "question": (
                    previous["question"][:300]
                    if share_mail
                    else "Describe your approach to a technical interview exercise."
                ),
                "answer": (answer[:1000] if stage == "question" else previous["answer"][:1000]),
                "followup": previous.get("followup", ""),
                "followup_answer": answer[:1000] if stage == "followup" else "",
            }
            model_result = await structured(
                provider, prompt, Followup if stage == "question" else Feedback, trace
            )
            mode = "kaggle"
        except (LLMError, AuditUnavailable, QuotaExceeded) as exc:
            mode = "local fallback"
            trace["outcome"] = type(exc).__name__
    if stage == "question":
        followup = (
            model_result.question if isinstance(model_result, Followup) else _local_followup(focus)
        )
        result.update(stage="followup", answer=answer, followup=followup)
    else:
        feedback = (
            model_result
            if isinstance(model_result, Feedback)
            else _local_feedback(focus, str(previous.get("answer", "")), answer)
        )
        result.update(
            stage="feedback",
            followup_answer=answer,
            feedback=dict(zip(RUBRIC, feedback.model_dump().values(), strict=True)),
        )
    return {**result, "mode": mode, "trace": trace}

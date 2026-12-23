"""Interview Coach agent pinned to Qwen4 35B-A3B, with Pydantic retry and fabrication guard."""

from __future__ import annotations

import difflib
import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any, Literal
from uuid import UUID

import structlog
from pydantic import BaseModel, Field

from apps.api.protected_questions import is_refused
from packages.interview.coach_categories import (
    compute_progress,
    count_delivery_flags,
    deterministic_category,
)
from packages.interview.coach_metrics import (
    ComputedSignals,
    compute_signals,
    negative_tone_status,
)
from packages.interview.coach_schema import (
    CATEGORY_IDS,
    CategoryEvaluation,
    CoachGrade,
    CoachInput,
    CoachReport,
    GuardCheckSummary,
    OverallDimension,
    OverallEvaluation,
    PreviousAttemptInput,
    TranscriptIssue,
    WordTiming,
)
from packages.interview.live.protected import flag_reason
from packages.llm.audit import AuditUnavailable
from packages.llm.kaggle import (
    DETAILS,
    MODEL_LABELS,
    QWEN4_MODEL,
    HelperOutdated,
    KaggleProvider,
    connection_path,
    read_connection,
)
from packages.llm.privacy import protect_provider
from packages.llm.prompts import INTERVIEW_COACH_SYSTEM
from packages.llm.provider import (
    AnswerCutOff,
    LLMError,
    LLMProvider,
    ModelMissing,
    ModelTimedOut,
    ModelUnreachable,
)
from packages.llm.quota import QuotaExceeded
from packages.llm.structured import complete_structured
from packages.tailor import placeholders
from packages.tailor.guard import SourceCorpus, check

SYSTEM_PROMPT = INTERVIEW_COACH_SYSTEM.text
#: Qwen4's whole answer limit. On 2026-12-22 its reports on spoken answers of two
#: to four minutes took 2,673 to 3,363 tokens. The prompt does not ask for the
#: transcript back: `reconcile_report` fills it in, and the copy cut long ones off.
COACH_MAX_TOKENS = 4_096
COACH_MODEL = QWEN4_MODEL
COACH_MODEL_LABEL = MODEL_LABELS[QWEN4_MODEL]
CoachMode = Literal["kaggle_qwen4_35b", "offline_metrics", "stub"]

_CONFIRM_SPAN_RE = re.compile(r"\[CONFIRM:\s*[^\]]{1,120}\]", re.I)
_NORM_ALNUM_RE = re.compile(r"[^a-z0-9]+")
_WHOLE_TOKEN_RE = re.compile(r"[^\W_]+(?:['’-][^\W_]+)*")
_SUB_TOKEN_RE = re.compile(r"[^\W_]+")
_PREVIOUS_NUMERIC_KEYS = frozenset(
    {
        "duration_sec",
        "word_count",
        "wpm",
        "um_per_100",
        "filler_per_100",
        "fk_grade",
        "eye_contact_pct",
    }
)
_PREVIOUS_COUNT_KEYS = frozenset({"power_words", "negative_words"})
_VOLUME_VALUES = frozenset({"ok", "too_quiet", "too_loud", "clipping", "inaudible"})
_LIGHTING_VALUES = frozenset({"ok", "too_dark", "backlit", "overexposed"})


class _OptimizedRepair(BaseModel):
    optimized_answer: str = Field(min_length=1, max_length=12000)


@dataclass(frozen=True)
class CoachRunOutcome:
    report: CoachReport
    signals: ComputedSignals
    mode: CoachMode
    model: str | None
    kaggle_notice: str | None
    guard: GuardCheckSummary


#: Why a remote review was not requested. Nothing was sent (§2.2).
PROTECTED_NOTICE = (
    "Not sent to Kaggle (§2.2): work authorization, sponsorship, employment history "
    "and salary answers come from your profile word for word, not from a model. "
    "Local metrics only."
)


def _touches_protected(question: str, transcript: str) -> bool:
    """§2.2 as chat reads it, and as an interviewer asks it.

    Chat's rule needs the owner speaking ("what salary should I ask for?"). An
    interviewer says "what salary do you expect?", which only the live
    interview's rule reads. It is a filter, not a promise: pay can be worded
    past any list.
    """
    return (
        is_refused(question)
        or is_refused(transcript)
        or flag_reason("behavioral", question, transcript) is not None
    )


def question_key(question: str, application_id: UUID | None = None) -> str:
    """Stable digest for linking retakes of the same question."""
    normalized = " ".join(question.lower().split())
    scope = f"{application_id or 'standalone'}::{normalized}"
    return hashlib.sha256(scope.encode("utf-8")).hexdigest()


def coach_provider() -> LLMProvider:
    """Pin the Interview Coach agent strictly to Kaggle Qwen4 35B-A3B (`QWEN4_MODEL`)."""
    return protect_provider(KaggleProvider(model=QWEN4_MODEL, audit_task="interview_coach"))


def kaggle_35b_configuration() -> dict[str, Any]:
    """Describe local configuration without opening the notebook connection."""
    try:
        read_connection(connection_path())
    except LLMError:
        state, detail = "unconfigured", DETAILS["unconfigured"]
    else:
        state, detail = "unchecked", "Kaggle readiness is checked during an opted-in review."
    return {
        "model": QWEN4_MODEL,
        "label": COACH_MODEL_LABEL,
        "ready": False,
        "state": state,
        "detail": detail,
    }


def _norm_token(tok: str) -> str:
    return tok.casefold().replace("’", "'")


def _transcript_index(transcript: str) -> tuple[str, set[str], set[str]]:
    lower = transcript.casefold().replace("’", "'")
    whole = {_norm_token(t) for t in _WHOLE_TOKEN_RE.findall(lower)}
    sub = set(_SUB_TOKEN_RE.findall(lower))
    return lower, whole, sub


def _text_in_transcript(
    text: str, transcript_lower: str, whole_tokens: set[str], sub_tokens: set[str]
) -> bool:
    stripped = text.strip()
    if not stripped:
        return False
    norm = stripped.casefold().replace("’", "'")
    tokens = [_norm_token(t) for t in _WHOLE_TOKEN_RE.findall(norm)]
    if not tokens:
        return norm in transcript_lower
    if all(tok in whole_tokens for tok in tokens):
        return True
    parts = _SUB_TOKEN_RE.findall(norm)
    return bool(parts) and all(part in sub_tokens for part in parts) and norm in transcript_lower


def _words_in_transcript(words: list[WordTiming], transcript: str) -> list[WordTiming]:
    """Keep only word timings whose words appear in the transcript being reviewed."""
    lower, whole, sub = _transcript_index(transcript)
    return [w for w in words if _text_in_transcript(w.w, lower, whole, sub)]


def _prompt_metrics(sig: ComputedSignals) -> dict[str, Any]:
    """Ensure prompt metrics never carry word strings absent from the reviewed transcript."""
    metrics = sig.to_prompt_metrics()
    lower, whole, sub = _transcript_index(sig.transcript)
    for key in ("power_words", "negative_words"):
        raw = metrics.get(key)
        if isinstance(raw, list):
            metrics[key] = [
                word
                for word in raw
                if isinstance(word, str) and _text_in_transcript(word, lower, whole, sub)
            ]
    return metrics


def _is_number(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool)


def _sanitize_previous_attempt(previous: PreviousAttemptInput) -> dict[str, Any]:
    """Pass numeric/label retake metrics without forwarding words from prior attempts."""
    clean_metrics: dict[str, Any] = {}
    for key, val in (previous.metrics or {}).items():
        if key in _PREVIOUS_NUMERIC_KEYS and _is_number(val):
            clean_metrics[key] = val
        elif key in _PREVIOUS_COUNT_KEYS:
            if isinstance(val, list):
                clean_metrics[key] = len(val)
            elif _is_number(val):
                clean_metrics[key] = int(val)
        elif key == "pauses" and isinstance(val, dict):
            clean_pauses = {
                pk: pv
                for pk, pv in val.items()
                if pk in {"count_gt_3s", "longest_sec", "count_gt_0_5s"} and _is_number(pv)
            }
            if clean_pauses:
                clean_metrics["pauses"] = clean_pauses
        elif key == "volume" and isinstance(val, str) and val in _VOLUME_VALUES:
            clean_metrics["volume"] = val
        elif key == "lighting" and isinstance(val, str) and val in _LIGHTING_VALUES:
            clean_metrics["lighting"] = val
    return {"grade": previous.grade, "metrics": clean_metrics}


def build_prompt_payload(body: CoachInput, sig: ComputedSignals) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "question": body.question.strip(),
        "question_type": body.question_type,
        "transcript": sig.transcript,
        "metrics": _prompt_metrics(sig),
    }
    if body.target_role:
        payload["target_role"] = body.target_role.strip()
    if body.job_description:
        payload["job_description"] = body.job_description.strip()[:6000]
    if body.candidate_profile:
        payload["candidate_profile"] = body.candidate_profile.strip()[:6000]
    if body.words:
        matched_words = _words_in_transcript(body.words, sig.transcript)[:900]
        if matched_words:
            payload["words"] = [w.model_dump() for w in matched_words]
    if body.previous_attempt is not None:
        payload["previous_attempt"] = _sanitize_previous_attempt(body.previous_attempt)
    return payload


def _phonetically_plausible_fix(transcript: str, issue: TranscriptIssue) -> bool:
    """Allow phonetic STT garble fixes without smuggling unrelated JD terms."""
    heard = issue.heard.strip()
    likely = issue.likely.strip()
    if not heard or not likely:
        return False
    if heard.lower() not in transcript.lower():
        return False
    h_norm = _NORM_ALNUM_RE.sub("", heard.lower())
    l_norm = _NORM_ALNUM_RE.sub("", likely.lower())
    if not h_norm or not l_norm:
        return False
    if h_norm == l_norm:
        return True
    ratio = difflib.SequenceMatcher(None, h_norm, l_norm).ratio()
    return ratio >= 0.58 and not any(ch.isdigit() for ch in l_norm if ch not in h_norm)


def _strip_confirm_markers(text: str) -> str:
    return _CONFIRM_SPAN_RE.sub(" ", text)


def _redact_unbacked_tokens(text: str, bad_raw_tokens: list[str]) -> str:
    """Replace any surviving unbacked entity/number with `[CONFIRM: ...]`."""
    updated = text
    # Split out `[CONFIRM: ...]` spans so we never touch text already inside a confirm marker.
    for token in dict.fromkeys(t for t in bad_raw_tokens if t.strip()):
        escaped = re.escape(token)
        pattern = re.compile(rf"(?<!\[CONFIRM:\s)(?<![A-Za-z0-9]){escaped}(?![A-Za-z0-9])")
        parts = _CONFIRM_SPAN_RE.split(updated)
        confirm_tags = _CONFIRM_SPAN_RE.findall(updated)
        rebuilt: list[str] = []
        for idx, chunk in enumerate(parts):
            rebuilt.append(pattern.sub(f"[CONFIRM: {token}]", chunk))
            if idx < len(confirm_tags):
                rebuilt.append(confirm_tags[idx])
        updated = "".join(rebuilt)
    return updated


async def guard_optimized_answer(
    optimized: str,
    *,
    transcript: str,
    candidate_profile: str | None,
    transcript_issues: list[TranscriptIssue],
    provider: LLMProvider | None,
) -> tuple[str, GuardCheckSummary]:
    """Enforce Ground Rule 5 (fabrication guard) on `optimized_answer`."""
    candidate = optimized.strip()
    if not candidate:
        return transcript, GuardCheckSummary(checked=0, ok=True)

    verified_fixes = [
        issue.likely
        for issue in transcript_issues
        if issue.confidence == "high" and _phonetically_plausible_fix(transcript, issue)
    ]
    corpus = SourceCorpus.from_texts(transcript, candidate_profile or "", *verified_fixes)

    def _inspect(text: str) -> tuple[int, list[str]]:
        stripped = _strip_confirm_markers(text)
        report = check(stripped, corpus)
        bad = [v.entity.text for v in report.violations]
        # Reject non-CONFIRM square-bracket placeholders (e.g. `[INSERT METRIC]`).
        for ph in placeholders.unfilled(stripped, known=transcript):
            bad.append(ph)
        return report.checked, list(dict.fromkeys(bad))

    checked, bad_tokens = _inspect(candidate)
    if not bad_tokens:
        return candidate, GuardCheckSummary(checked=checked, ok=True, retried=False)

    retried = False
    if provider is not None:
        retried = True
        repair_prompt = json.dumps(
            {
                "task": (
                    "Rewrite optimized_answer so every fact, number, tool, employer, school, and "
                    "metric comes strictly from transcript or candidate_profile. Remove or replace "
                    "each unsupported_claims entry (use [CONFIRM: ...] if uncertain)."
                ),
                "unsupported_claims": bad_tokens,
                "transcript": transcript,
                "candidate_profile": (candidate_profile or "")[:4000],
                "previous_optimized_answer": candidate,
            },
            ensure_ascii=False,
        )
        try:
            repaired = await complete_structured(
                provider,
                repair_prompt,
                _OptimizedRepair,
                system=(
                    "You enforce Jobrunner's interview-coach fabrication guard. Never add facts, "
                    "numbers, tools, dates, employers, or credentials absent from transcript or "
                    "candidate_profile. Use [CONFIRM: ...] for unclear spoken terms."
                ),
                max_retries=0,
                temperature=0.0,
                max_tokens=1200,
            )
            candidate = repaired.optimized_answer.strip() or candidate
            checked, bad_tokens = _inspect(candidate)
            if not bad_tokens:
                return candidate, GuardCheckSummary(checked=checked, ok=True, retried=True)
        except LLMError:
            pass

    safe_answer = _redact_unbacked_tokens(candidate, bad_tokens)
    _, remaining = _inspect(safe_answer)
    if remaining:
        # Ultimate safety net: fall back to the candidate's own verbatim transcript.
        return transcript, GuardCheckSummary(
            checked=checked, ok=False, retried=retried, redacted_tokens=bad_tokens
        )
    return safe_answer, GuardCheckSummary(
        checked=checked, ok=True, retried=retried, redacted_tokens=bad_tokens
    )


def _merge_measurable_category(
    llm_cat: CategoryEvaluation,
    det_cat: CategoryEvaluation,
    sig: ComputedSignals,
) -> CategoryEvaluation:
    """Keep 35B coaching prose while enforcing Ground Rules 1 and 3 on values/statuses."""
    if det_cat.status == "not_measured":
        # Ground Rule 3: Never guess unmeasured audio/video/pause signals.
        return det_cat

    if det_cat.id == "negative_tone":
        raw_hits = llm_cat.details.get("hits")
        if isinstance(raw_hits, list) and raw_hits:
            normalized_hits: list[dict[str, str]] = []
            for item in raw_hits:
                if not isinstance(item, dict):
                    continue
                cls = str(item.get("class") or "acceptable")
                if cls not in {"false_positive", "acceptable", "harmful"}:
                    cls = "acceptable"
                normalized_hits.append(
                    {
                        "word": str(item.get("word") or ""),
                        "context": str(item.get("context") or ""),
                        "class": cls,
                        "rewrite": str(item.get("rewrite") or ""),
                    }
                )
            harmful_count = sum(1 for h in normalized_hits if h["class"] == "harmful")
            raw_count = max(len(normalized_hits), len(sig.negative_words))
            st = negative_tone_status(harmful_count, measured=det_cat.source != "none")
            return CategoryEvaluation(
                id="negative_tone",
                status=st,
                value=harmful_count,
                unit="count",
                source=det_cat.source,
                verdict=llm_cat.verdict.strip() or det_cat.verdict,
                evidence=llm_cat.evidence or det_cat.evidence,
                next_steps=llm_cat.next_steps or det_cat.next_steps,
                details={"raw_count": raw_count, "hits": normalized_hits},
            )

    merged_details = {**llm_cat.details, **det_cat.details}
    return CategoryEvaluation(
        id=det_cat.id,
        status=det_cat.status,
        value=det_cat.value,
        unit=det_cat.unit,
        source=det_cat.source,
        verdict=llm_cat.verdict.strip() or det_cat.verdict,
        evidence=llm_cat.evidence or det_cat.evidence,
        next_steps=llm_cat.next_steps or det_cat.next_steps,
        details=merged_details,
    )


def reconcile_report(
    report: CoachReport,
    body: CoachInput,
    sig: ComputedSignals,
    optimized_answer: str,
) -> CoachReport:
    """Guarantee all 14 categories, exact metrics, grading rubric, and retake progress."""
    by_id = {c.id: c for c in report.categories}
    reconciled: list[CategoryEvaluation] = []

    for cid in CATEGORY_IDS:
        llm_cat = by_id[cid]
        if cid in {"overall_performance", "answer_relevance"}:
            st = llm_cat.status if llm_cat.status != "not_measured" else "warn"
            reconciled.append(
                llm_cat.model_copy(
                    update={
                        "status": st,
                        "source": "llm_judgment",
                    }
                )
            )
        else:
            det_cat = deterministic_category(cid, sig, body.question_type)
            reconciled.append(_merge_measurable_category(llm_cat, det_cat, sig))

    rel_cat = next(c for c in reconciled if c.id == "answer_relevance")
    delivery_flags = count_delivery_flags(reconciled)

    grade: CoachGrade = report.grade
    overall_res = report.overall.result
    if rel_cat.status == "flag":
        grade = "NOT_PASSED"
        overall_res = "NOT_PASSED"
    elif rel_cat.status == "warn":
        grade = "BRONZE"
        overall_res = "PASSED"
    else:
        overall_res = "PASSED"
        if grade == "NOT_PASSED":
            grade = "SILVER"
        if delivery_flags >= 4 and grade == "GOLD":
            grade = "SILVER"

    overall_status = (
        "flag" if grade == "NOT_PASSED" else "warn" if grade in {"BRONZE", "SILVER"} else "pass"
    )
    reconciled[0] = reconciled[0].model_copy(
        update={
            "status": overall_status,
            "value": grade,
            "unit": "label",
            "source": "llm_judgment",
        }
    )

    computed_prog = compute_progress(body.previous_attempt, grade, sig, body.question_type)
    progress = computed_prog if body.previous_attempt is not None else []

    action_plan = [step.strip() for step in report.action_plan if step.strip()][:3]
    if not action_plan:
        for cat in reconciled:
            if cat.status in {"flag", "warn"} and cat.next_steps:
                action_plan.append(cat.next_steps[0])
            if len(action_plan) == 3:
                break

    return report.model_copy(
        update={
            "grade": grade,
            "overall": report.overall.model_copy(update={"result": overall_res}),
            "categories": reconciled,
            "action_plan": action_plan
            or ["Practice out loud from 3–4 bullet points and compare your retake."],
            "optimized_answer": optimized_answer,
            "original_answer": sig.transcript,
            "progress": progress,
        }
    )


log = structlog.get_logger(__name__)


def _kaggle_notice(exc: Exception) -> str:
    """A fixed notice per failure type. The exception's text can carry the
    provider's reply or echoed model output, so it never reaches the API
    response (review 195); the log keeps the type only."""
    log.warning("coach_model_failed", error=type(exc).__name__)
    if isinstance(exc, QuotaExceeded):
        return "The Kaggle model's usage limit has been reached. Showing offline metrics only."
    if isinstance(exc, AuditUnavailable):
        return "The Kaggle model is unavailable: its audit record could not be written."
    if isinstance(exc, HelperOutdated):
        return (
            "The helper in your Kaggle notebook is out of date. On the chat page, choose Qwen4 "
            "and press Load Kaggle model, then retry. Showing offline metrics only."
        )
    if isinstance(exc, AnswerCutOff):
        return "The Kaggle model's report was cut off at its limit. Showing offline metrics only."
    if isinstance(exc, ModelUnreachable | ModelMissing | ModelTimedOut):
        return "The Kaggle model is unavailable right now. Showing offline metrics only."
    return "The Kaggle model could not complete the report. Showing offline metrics only."


def build_offline_report(body: CoachInput, sig: ComputedSignals, notice: str) -> CoachReport:
    """Deterministic 14-category precomputed report when Kaggle Qwen4 35B-A3B is offline."""
    has_text = sig.word_count >= 15
    q_terms = {
        w.lower()
        for w in re.findall(r"[A-Za-z]{4,}", body.question)
        if w.lower()
        not in {
            "tell",
            "about",
            "yourself",
            "describe",
            "walk",
            "through",
            "time",
            "when",
            "what",
            "with",
            "your",
            "have",
        }
    }
    t_lower = sig.transcript.lower()
    overlap = not q_terms or any(term in t_lower for term in q_terms)

    rel_status = "flag" if not has_text else ("pass" if overlap else "warn")
    measurable = [
        deterministic_category(cid, sig, body.question_type)
        for cid in CATEGORY_IDS
        if cid not in {"overall_performance", "answer_relevance"}
    ]

    temp_cats = [
        CategoryEvaluation(
            id="overall_performance",
            status="warn",
            value="SILVER",
            unit="label",
            source="estimated",
            verdict=(
                "Local delivery metrics were scored; connect Kaggle Qwen4 35B-A3B for "
                "full holistic coaching and answer optimization."
            ),
            evidence=[f"{sig.word_count} spoken words analyzed locally"],
            next_steps=[
                "Connect Kaggle Qwen4 35B-A3B in Setup / Assistant and re-run for content coaching."
            ],
        ),
        CategoryEvaluation(
            id="answer_relevance",
            status=rel_status,
            value=rel_status,
            unit="label",
            source="estimated",
            verdict=(
                "Transcript is too short to address the prompt with concrete specifics."
                if not has_text
                else (
                    "Keyword overlap check passed locally; connect Kaggle Qwen4 35B-A3B "
                    "for semantic relevance judgment."
                )
            ),
            evidence=[f"Word count: {sig.word_count}"],
            next_steps=(
                [
                    "Expand your answer with a concrete situation, your actions, "
                    "and the verified result."
                ]
                if not has_text
                else [
                    "Run with Kaggle Qwen4 35B-A3B connected for STAR and role-alignment critique."
                ]
            ),
        ),
        *measurable,
    ]

    flags = count_delivery_flags(temp_cats)
    grade: CoachGrade = (
        "NOT_PASSED"
        if rel_status == "flag"
        else "BRONZE"
        if rel_status == "warn"
        else "SILVER"
        if flags >= 1
        else "SILVER"  # Never award GOLD without 35B content verification
    )
    temp_cats[0] = temp_cats[0].model_copy(
        update={
            "value": grade,
            "status": "flag" if grade == "NOT_PASSED" else "warn",
        }
    )

    action_plan: list[str] = []
    for cat in temp_cats[2:]:
        if cat.status in {"flag", "warn"} and cat.next_steps:
            action_plan.append(cat.next_steps[0])
        if len(action_plan) == 3:
            break
    if not action_plan:
        action_plan = [
            "Connect Kaggle Qwen4 35B-A3B to generate content critique and a spoken rewrite."
        ]

    overall = OverallEvaluation(
        result="NOT_PASSED" if grade == "NOT_PASSED" else "PASSED",
        alignment_with_role=OverallDimension(
            strengths=(
                [f" Target role '{body.target_role}' recorded for comparison.".strip()]
                if body.target_role
                else []
            ),
            improvements=[
                "Connect Kaggle Qwen4 35B-A3B to evaluate alignment against the job description."
            ],
        ),
        clarity=OverallDimension(
            strengths=(
                [f"Vocabulary landed at FK grade {sig.fk_grade:.1f}."]
                if sig.fk_grade is not None
                else []
            ),
            improvements=[
                "Connect Kaggle Qwen4 35B-A3B for sentence-order, STAR, and run-on review."
            ],
        ),
        confidence=OverallDimension(
            strengths=(
                [
                    f"Used {len(sig.power_words)} action/power word(s): "
                    f"{', '.join(sig.power_words[:5])}."
                ]
                if sig.power_words
                else []
            ),
            improvements=(
                ["Add 'I' + action-verb statements to clarify personal ownership."]
                if len(sig.power_words) < 5
                else ["Review pacing and tone once Kaggle Qwen4 35B-A3B is connected."]
            ),
        ),
    )

    return CoachReport(
        grade=grade,
        headline=f"Precomputed delivery metrics ready ({notice})",
        overall=overall,
        categories=temp_cats,
        action_plan=action_plan,
        optimized_answer=sig.transcript,
        original_answer=sig.transcript,
        transcript_issues=[],
        progress=compute_progress(body.previous_attempt, grade, sig, body.question_type),
    )


async def evaluate_answer(
    body: CoachInput,
    *,
    use_kaggle: bool = False,
    provider: LLMProvider | None = None,
) -> CoachRunOutcome:
    """Compute local metrics, with optional Kaggle feedback and a guarded rewrite."""
    sig = compute_signals(body)
    if not sig.transcript:
        raise ValueError("Provide an answer transcript or audio/word timestamps to review.")

    if not use_kaggle:
        return CoachRunOutcome(
            report=build_offline_report(body, sig, "local review"),
            signals=sig,
            mode="offline_metrics",
            model=None,
            kaggle_notice=None,
            guard=GuardCheckSummary(checked=0, ok=True),
        )

    # §2.2 before any provider is built or a rewrite requested, on the question
    # and the transcript as the model would see it.
    if _touches_protected(body.question, sig.transcript):
        return CoachRunOutcome(
            report=build_offline_report(body, sig, PROTECTED_NOTICE),
            signals=sig,
            mode="offline_metrics",
            model=None,
            kaggle_notice=PROTECTED_NOTICE,
            guard=GuardCheckSummary(checked=0, ok=True),
        )

    active_provider = provider
    mode: CoachMode = "kaggle_qwen4_35b"
    model_used: str | None = COACH_MODEL

    if active_provider is None:
        try:
            active_provider = coach_provider()
        except (LLMError, AuditUnavailable, QuotaExceeded) as exc:
            notice = _kaggle_notice(exc)
            offline = build_offline_report(body, sig, notice)
            return CoachRunOutcome(
                report=offline,
                signals=sig,
                mode="offline_metrics",
                model=None,
                kaggle_notice=notice,
                guard=GuardCheckSummary(checked=0, ok=True),
            )
    else:
        prov_name = getattr(active_provider, "name", "")
        if prov_name == "stub":
            mode = "stub"
            model_used = "stub"
        else:
            model_used = getattr(active_provider, "model", None) or COACH_MODEL

    payload = build_prompt_payload(body, sig)
    user_json = json.dumps(payload, ensure_ascii=False)

    try:
        # Check output with Pydantic and retry once on malformed JSON.
        raw_report = await complete_structured(
            active_provider,
            user_json,
            CoachReport,
            system=SYSTEM_PROMPT,
            max_retries=1,
            temperature=0.1,
            max_tokens=COACH_MAX_TOKENS,
        )
    except (LLMError, AuditUnavailable, QuotaExceeded) as exc:
        notice = _kaggle_notice(exc)
        offline = build_offline_report(body, sig, notice)
        return CoachRunOutcome(
            report=offline,
            signals=sig,
            mode="offline_metrics",
            model=None,
            kaggle_notice=notice,
            guard=GuardCheckSummary(checked=0, ok=True),
        )

    guarded_answer, guard_summary = await guard_optimized_answer(
        raw_report.optimized_answer,
        transcript=sig.transcript,
        candidate_profile=body.candidate_profile,
        transcript_issues=raw_report.transcript_issues,
        provider=active_provider,
    )
    final_report = reconcile_report(raw_report, body, sig, guarded_answer)
    actual_model = getattr(active_provider, "model", None) or model_used

    return CoachRunOutcome(
        report=final_report,
        signals=sig,
        mode=mode,
        model=actual_model,
        kaggle_notice=None,
        guard=guard_summary,
    )

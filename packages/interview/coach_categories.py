"""Deterministic category evaluations, flag counting, and retake progress comparison."""

from __future__ import annotations

from typing import Any

from packages.interview.coach_metrics import (
    ComputedSignals,
    authenticity_signals,
    eye_contact_status,
    filler_status,
    length_status,
    lighting_status,
    negative_tone_status,
    pace_status,
    pause_status,
    power_words_status,
    um_status,
    vocabulary_band_and_status,
    volume_status,
)
from packages.interview.coach_schema import (
    CategoryEvaluation,
    CategoryId,
    CoachGrade,
    PreviousAttemptInput,
    ProgressDirection,
    ProgressItem,
    QuestionType,
)

_GRADE_RANK: dict[str, int] = {"NOT_PASSED": 0, "BRONZE": 1, "SILVER": 2, "GOLD": 3}


def deterministic_category(
    cid: CategoryId, sig: ComputedSignals, qtype: QuestionType
) -> CategoryEvaluation:
    """Baseline evaluation for each measurable category (used for reconciliation & offline mode)."""
    src = sig.sources.get(cid, "none")

    if cid == "pace_of_speech":
        st = pace_status(sig.wpm)
        if st == "not_measured" or sig.wpm is None:
            return CategoryEvaluation(
                id=cid,
                status="not_measured",
                value=None,
                unit="wpm",
                source="none",
                verdict=(
                    "Speaking pace was not measured because no audio duration or word "
                    "timestamps were supplied."
                ),
                evidence=["No duration_sec or word timestamps provided."],
                next_steps=[
                    "Record with the microphone or attach audio/timestamps to measure pace."
                ],
            )
        verdict = (
            f"Pace is {sig.wpm:.0f} wpm, comfortably within the 115–180 wpm conversational band."
            if st == "pass"
            else f"Pace is {sig.wpm:.0f} wpm, above the 180 wpm ceiling and likely to sound rushed."
            if st == "flag"
            else f"Pace is {sig.wpm:.0f} wpm, near or below the 115–180 wpm target band."
        )
        steps = (
            ["Keep varying speed slightly: quicker on context, slower when landing the result."]
            if st == "pass"
            else [
                "Slow down on key numbers and outcomes; aim near 140–155 wpm."
                if sig.wpm > 175
                else "Bring slightly more vocal energy and momentum toward 130–150 wpm."
            ]
        )
        return CategoryEvaluation(
            id=cid,
            status=st,
            value=round(sig.wpm, 1),
            unit="wpm",
            source=src,
            verdict=verdict,
            evidence=[f"{sig.wpm:.1f} wpm ({sig.word_count} words)"],
            next_steps=steps,
        )

    if cid == "um_counter":
        st = um_status(sig.um_per_100)
        if st == "not_measured" or sig.um_per_100 is None:
            return CategoryEvaluation(
                id=cid,
                status="not_measured",
                value=None,
                unit="per_100_words",
                source="none",
                verdict="Um rate could not be measured from an empty transcript.",
                details={"count": 0},
            )
        verdict = (
            f"Low um rate ({sig.um_per_100:.2f} per 100 words; {sig.um_count} total)."
            if st == "pass"
            else f"Borderline um rate ({sig.um_per_100:.2f} per 100 words; {sig.um_count} total)."
            if st == "warn"
            else f"High um rate ({sig.um_per_100:.2f} per 100 words; {sig.um_count} total)."
        )
        steps = (
            ["Maintain silent micro-pauses between points instead of vocalizing transitions."]
            if st == "pass"
            else [
                "Revisit your 3–4 bullet outline first so you know what comes next.",
                "Practice out loud and replace 'um'/'uh' transitions with a brief silent pause.",
            ]
        )
        return CategoryEvaluation(
            id=cid,
            status=st,
            value=round(sig.um_per_100, 2),
            unit="per_100_words",
            source=src,
            verdict=verdict,
            evidence=[f"{sig.um_per_100:.2f} ums per 100 words ({sig.um_count} total)"],
            next_steps=steps,
            details={"count": sig.um_count},
        )

    if cid == "vocabulary":
        band, st = vocabulary_band_and_status(sig.fk_grade)
        if st == "not_measured" or sig.fk_grade is None or band is None:
            return CategoryEvaluation(
                id=cid,
                status="not_measured",
                value=None,
                unit="grade_level",
                source="none",
                verdict="Vocabulary grade could not be measured.",
                details={"band": "smart_accessible"},
            )
        caveat = " (sparse punctuation lowers FK confidence)" if sig.sparse_punctuation else ""
        verdict = (
            f"Flesch-Kincaid grade {sig.fk_grade:.1f} lands in Smart & Accessible (6–12){caveat}."
            if st == "pass"
            else f"Flesch-Kincaid grade {sig.fk_grade:.1f} reads {band.replace('_', ' ')}{caveat}."
        )
        steps = (
            ["Keep sentences crisp and concrete; clarity beats ornate vocabulary."]
            if st == "pass"
            else [
                "Break long multi-clause sentences into shorter spoken statements."
                if band == "sophisticated"
                else "Name specific technical artifacts and outcomes so you don't undersell work."
            ]
        )
        details: dict[str, Any] = {"band": band}
        if sig.sparse_punctuation:
            details["sparse_punctuation"] = True
        return CategoryEvaluation(
            id=cid,
            status=st,
            value=round(sig.fk_grade, 1),
            unit="grade_level",
            source=src,
            verdict=verdict,
            evidence=[f"FK grade {sig.fk_grade:.1f} ({band})"],
            next_steps=steps,
            details=details,
        )

    if cid == "power_words":
        measured = src != "none"
        count = len(sig.power_words)
        st = power_words_status(count, measured=measured)
        minimizer_note = (
            f" Watch minimizers ({', '.join(sig.minimizer_just_hits[:2])})."
            if sig.minimizer_just_hits
            else ""
        )
        verdict = (
            f"Strong action-verb ownership ({count} power words found).{minimizer_note}"
            if st == "pass"
            else f"Moderate action vocabulary ({count} power words; target 10+).{minimizer_note}"
            if st == "warn"
            else f"Only {count} power words detected (target 10+).{minimizer_note}"
            if measured
            else "Power words were not measured."
        )
        steps = (
            ["Keep leading achievement lines with 'I' + concrete action verbs."]
            if st == "pass" and not sig.minimizer_just_hits
            else [
                "Lead key sentences with 'I built…', 'I reduced…', or 'I verified…' for ownership.",
                *(
                    ["Drop minimizing 'just' phrases so your contribution stands clearly."]
                    if sig.minimizer_just_hits
                    else []
                ),
            ]
        )
        return CategoryEvaluation(
            id=cid,
            status=st,
            value=count if measured else None,
            unit="count",
            source=src,
            verdict=verdict,
            evidence=[
                f"{count} power words"
                + (f": {', '.join(sig.power_words[:8])}" if sig.power_words else "")
            ],
            next_steps=steps,
            details={"found": list(sig.power_words)},
        )

    if cid == "filler_words":
        st = filler_status(sig.filler_per_100)
        if st == "not_measured" or sig.filler_per_100 is None:
            return CategoryEvaluation(
                id=cid,
                status="not_measured",
                value=None,
                unit="per_100_words",
                source="none",
                verdict="Filler rate was not measured.",
                details={"found": []},
            )
        verdict = (
            f"Natural conversational filler rate ({sig.filler_per_100:.2f} per 100 words)."
            if st == "pass"
            else f"Filler rate is {sig.filler_per_100:.2f} per 100 words (over the 8.0 threshold)."
            if st == "flag"
            else (
                f"Very low filler rate ({sig.filler_per_100:.2f} per 100 words) — "
                "fine unless delivery sounds memorized."
            )
        )
        steps = (
            ["Filler rate is within normal conversational bounds (2–8 per 100 words)."]
            if st == "pass"
            else [
                "Trim filler openers ('like', 'basically', 'you know') by pausing before clauses."
            ]
            if st == "flag"
            else [
                "Speak from bullet points rather than a memorized script so phrasing stays natural."
            ]
        )
        return CategoryEvaluation(
            id=cid,
            status=st,
            value=round(sig.filler_per_100, 2),
            unit="per_100_words",
            source=src,
            verdict=verdict,
            evidence=[
                f"{sig.filler_per_100:.2f} fillers per 100 words"
                + (f" ({', '.join(sig.filler_found[:6])})" if sig.filler_found else "")
            ],
            next_steps=steps,
            details={"found": list(sig.filler_found)},
        )

    if cid == "pause_counter":
        st = pause_status(sig.pauses, sig.duration_sec)
        if st == "not_measured" or sig.pauses is None:
            return CategoryEvaluation(
                id=cid,
                status="not_measured",
                value=None,
                unit="count",
                source="none",
                verdict="Pauses were not measured because word timestamps and pauses were absent.",
                evidence=["No pause metrics or word timestamps supplied."],
                next_steps=["Record audio or include word timestamps to inspect silence gaps."],
                details={"longest_sec": 0.0, "count_gt_3s": 0},
            )
        verdict = (
            f"Pauses are controlled ({sig.pauses.count_gt_3s} > 3 s; "
            f"longest {sig.pauses.longest_sec:.1f} s)."
            if st == "pass"
            else (
                f"Noticeable pause pattern ({sig.pauses.count_gt_3s} pauses > 3 s; "
                f"longest {sig.pauses.longest_sec:.1f} s)."
            )
        )
        steps = (
            ["Keep brief 1–2 s topic-shift pauses to help the interviewer follow your structure."]
            if st == "pass"
            else ["Rehearse transitions between your 3–4 bullet points so pauses stay under 3 s."]
        )
        return CategoryEvaluation(
            id=cid,
            status=st,
            value=sig.pauses.count_gt_3s,
            unit="count",
            source=src,
            verdict=verdict,
            evidence=[
                f"{sig.pauses.count_gt_3s} pauses > 3 s; "
                f"longest pause {sig.pauses.longest_sec:.2f} s"
            ],
            next_steps=steps,
            details={
                "longest_sec": round(sig.pauses.longest_sec, 2),
                "count_gt_3s": sig.pauses.count_gt_3s,
            },
        )

    if cid == "eye_contact":
        st = eye_contact_status(sig.eye_contact_pct)
        if st == "not_measured" or sig.eye_contact_pct is None:
            return CategoryEvaluation(
                id=cid,
                status="not_measured",
                value=None,
                unit="percent",
                source="none",
                verdict="Eye contact was not measured (requires video gaze tracking).",
                evidence=["No video gaze signal provided."],
                next_steps=[
                    "Record with camera enabled (and MediaPipe installed) to measure gaze."
                ],
            )
        verdict = (
            f"Eye contact is {sig.eye_contact_pct:.0f}%, inside the natural 50–85% speaking range."
            if st == "pass"
            else f"Eye contact is {sig.eye_contact_pct:.0f}%, below the 40% threshold."
            if st == "flag"
            else f"Eye contact is {sig.eye_contact_pct:.0f}% (target 50–85%)."
        )
        steps = (
            ["Keep holding camera gaze for ~5 s stretches with natural brief glances away."]
            if st == "pass"
            else ["Place notes near the camera lens and look at the lens rather than self-view."]
        )
        return CategoryEvaluation(
            id=cid,
            status=st,
            value=round(sig.eye_contact_pct, 1),
            unit="percent",
            source=src,
            verdict=verdict,
            evidence=[f"{sig.eye_contact_pct:.1f}% camera eye contact"],
            next_steps=steps,
        )

    if cid == "negative_tone":
        measured = src != "none"
        harmful = [h for h in sig.negative_hits if h.get("class") == "harmful"]
        st = negative_tone_status(len(harmful), measured=measured)
        verdict = (
            "No harmful or self-deprecating tone detected."
            if st == "pass" and not sig.negative_hits
            else f"0 harmful phrases ({len(sig.negative_hits)} benign/problem mentions checked)."
            if st == "pass"
            else f"{len(harmful)} self-deprecating or negative phrase(s) worth reframing."
        )
        steps = (
            ["Continue framing obstacles around what you diagnosed and resolved."]
            if st == "pass"
            else [h["rewrite"] for h in harmful[:3] if h.get("rewrite")]
            or ["Replace self-deprecating hedges with neutral, action-focused phrasing."]
        )
        return CategoryEvaluation(
            id=cid,
            status=st,
            value=len(harmful) if measured else None,
            unit="count",
            source=src,
            verdict=verdict,
            evidence=[f"{len(harmful)} harmful hits out of {len(sig.negative_hits)} raw matches"],
            next_steps=steps,
            details={"raw_count": len(sig.negative_hits), "hits": list(sig.negative_hits)},
        )

    if cid == "length":
        st = length_status(sig.duration_sec, qtype)
        if st == "not_measured" or sig.duration_sec is None:
            return CategoryEvaluation(
                id=cid,
                status="not_measured",
                value=None,
                unit="seconds",
                source="none",
                verdict="Answer duration was not measured.",
                evidence=["No duration_sec or word timestamps supplied."],
                next_steps=["Record audio/video or supply duration_sec to check answer length."],
            )
        hi = 140 if qtype == "behavioral" else 120
        verdict = (
            f"Duration is {sig.duration_sec:.0f} s, right inside the 60–{hi} s target window."
            if st == "pass"
            else f"Duration is {sig.duration_sec:.0f} s (target 60–{hi} s for {qtype} questions)."
        )
        steps = (
            ["Keep landing your takeaway inside two minutes so the interviewer can probe deeper."]
            if st == "pass"
            else [
                "Add one concrete example and measurable outcome to flesh out the answer."
                if sig.duration_sec < 60
                else "Trim extra background setup and land the result earlier."
            ]
        )
        return CategoryEvaluation(
            id=cid,
            status=st,
            value=round(sig.duration_sec, 1),
            unit="seconds",
            source=src,
            verdict=verdict,
            evidence=[f"{sig.duration_sec:.1f} seconds ({qtype} target: 60–{hi} s)"],
            next_steps=steps,
        )

    if cid == "authenticity":
        reasons, st = authenticity_signals(sig)
        if st == "not_measured":
            return CategoryEvaluation(
                id=cid,
                status="not_measured",
                value=None,
                unit="count",
                source="none",
                verdict="Authenticity signals could not be evaluated.",
            )
        verdict = (
            "Delivery signals read conversational rather than scripted."
            if st == "pass"
            else f"{len(reasons)} delivery signals suggest the answer may sound read aloud."
        )
        steps = (
            ["Keep practicing from short bullet cues rather than fixed sentences."]
            if st == "pass"
            else [
                "Practice from 3–4 bullet prompts instead of reading a full script.",
                "Vary your speaking pace and allow natural 1 s pauses between sections.",
            ]
        )
        return CategoryEvaluation(
            id=cid,
            status=st,
            value=len(reasons),
            unit="count",
            source=src,
            verdict=verdict,
            evidence=reasons or ["0–1 scripted signals triggered"],
            next_steps=steps,
            details={"scripted_signals": reasons},
        )

    if cid == "volume":
        st = volume_status(sig.volume)
        if st == "not_measured" or sig.volume is None:
            return CategoryEvaluation(
                id=cid,
                status="not_measured",
                value=None,
                unit="label",
                source="none",
                verdict="Audio volume was not measured.",
                evidence=["No audio signal analyzed."],
                next_steps=[
                    "Record with microphone enabled to verify input loudness and clipping."
                ],
            )
        verdict = (
            "Audio loudness is clear and free of clipping."
            if st == "pass"
            else f"Audio level measured as '{sig.volume}'."
        )
        steps = (
            ["Keep the same microphone gain and speaking distance."]
            if st == "pass"
            else ["Adjust microphone input gain and sit a consistent hand-span from the mic."]
        )
        return CategoryEvaluation(
            id=cid,
            status=st,
            value=sig.volume,
            unit="label",
            source=src,
            verdict=verdict,
            evidence=[f"Volume: {sig.volume}"],
            next_steps=steps,
        )

    if cid == "lighting":
        st = lighting_status(sig.lighting)
        if st == "not_measured" or sig.lighting is None:
            return CategoryEvaluation(
                id=cid,
                status="not_measured",
                value=None,
                unit="label",
                source="none",
                verdict="Video lighting was not measured.",
                evidence=["No video frame analyzed."],
                next_steps=["Enable webcam recording or upload video to check lighting balance."],
            )
        verdict = (
            "Face lighting is balanced and clear."
            if st == "pass"
            else f"Video lighting measured as '{sig.lighting}'."
        )
        steps = (
            ["Current front lighting works well."]
            if st == "pass"
            else ["Face a window or key lamp and avoid bright light sources behind you."]
        )
        return CategoryEvaluation(
            id=cid,
            status=st,
            value=sig.lighting,
            unit="label",
            source=src,
            verdict=verdict,
            evidence=[f"Lighting: {sig.lighting}"],
            next_steps=steps,
        )

    raise ValueError(f"Category {cid} is an LLM judgment category.")


def count_delivery_flags(categories: list[CategoryEvaluation]) -> int:
    """Count real delivery flags per Grading rubric (§Grading)."""
    flags = 0
    for cat in categories:
        if cat.id in {"overall_performance", "answer_relevance"} or cat.status != "flag":
            continue
        if cat.id == "filler_words" and isinstance(cat.value, (int, float)) and cat.value < 2.0:
            continue
        if cat.id == "negative_tone":
            hits = cat.details.get("hits")
            if isinstance(hits, list) and not any(
                isinstance(h, dict) and h.get("class") == "harmful" for h in hits
            ):
                continue
        flags += 1
    return flags


def compute_progress(
    previous: PreviousAttemptInput | None,
    current_grade: CoachGrade,
    sig: ComputedSignals,
    qtype: QuestionType,
) -> list[ProgressItem]:
    """Compare current attempt against `previous_attempt` (§Retake comparison)."""
    if previous is None:
        return []
    items: list[ProgressItem] = []

    prev_rank = _GRADE_RANK.get(previous.grade, 0)
    curr_rank = _GRADE_RANK.get(current_grade, 0)
    if previous.grade != current_grade:
        items.append(
            ProgressItem(
                id="grade",
                before=previous.grade,
                after=current_grade,
                direction="improved" if curr_rank > prev_rank else "regressed",
            )
        )

    prev_m = previous.metrics or {}

    def _num(val: Any) -> float | None:
        return float(val) if isinstance(val, (int, float)) and not isinstance(val, bool) else None

    if (
        (b := _num(prev_m.get("um_per_100"))) is not None
        and sig.um_per_100 is not None
        and b != sig.um_per_100
    ):
        items.append(
            ProgressItem(
                id="um_counter",
                before=b,
                after=round(sig.um_per_100, 2),
                direction="improved" if sig.um_per_100 < b else "regressed",
            )
        )

    prev_pw = prev_m.get("power_words")
    b_pw = len(prev_pw) if isinstance(prev_pw, list) else _num(prev_pw)
    if b_pw is not None and b_pw != len(sig.power_words):
        items.append(
            ProgressItem(
                id="power_words",
                before=int(b_pw),
                after=len(sig.power_words),
                direction="improved" if len(sig.power_words) > b_pw else "regressed",
            )
        )

    # Distance to target band: wpm (120–175), filler_per_100 (2–8), duration_sec, eye_contact_pct
    def _band_dist(val: float, lo: float, hi: float) -> float:
        if val < lo:
            return lo - val
        if val > hi:
            return val - hi
        return 0.0

    if (
        (b := _num(prev_m.get("wpm"))) is not None
        and sig.wpm is not None
        and round(b, 1) != round(sig.wpm, 1)
    ):
        d_before, d_after = _band_dist(b, 120.0, 175.0), _band_dist(sig.wpm, 120.0, 175.0)
        direction: ProgressDirection = (
            "improved" if d_after < d_before else "regressed" if d_after > d_before else "same"
        )
        items.append(
            ProgressItem(
                id="pace_of_speech", before=b, after=round(sig.wpm, 1), direction=direction
            )
        )

    if (
        (b := _num(prev_m.get("filler_per_100"))) is not None
        and sig.filler_per_100 is not None
        and round(b, 2) != round(sig.filler_per_100, 2)
    ):
        d_before, d_after = _band_dist(b, 2.0, 8.0), _band_dist(sig.filler_per_100, 2.0, 8.0)
        direction = (
            "improved" if d_after < d_before else "regressed" if d_after > d_before else "same"
        )
        items.append(
            ProgressItem(
                id="filler_words",
                before=b,
                after=round(sig.filler_per_100, 2),
                direction=direction,
            )
        )

    hi_len = 140.0 if qtype == "behavioral" else 120.0
    if (
        (b := _num(prev_m.get("duration_sec"))) is not None
        and sig.duration_sec is not None
        and round(b, 1) != round(sig.duration_sec, 1)
    ):
        d_before, d_after = _band_dist(b, 60.0, hi_len), _band_dist(sig.duration_sec, 60.0, hi_len)
        direction = (
            "improved" if d_after < d_before else "regressed" if d_after > d_before else "same"
        )
        items.append(
            ProgressItem(
                id="length",
                before=b,
                after=round(sig.duration_sec, 1),
                direction=direction,
            )
        )

    if (
        (b := _num(prev_m.get("eye_contact_pct"))) is not None
        and sig.eye_contact_pct is not None
        and round(b, 1) != round(sig.eye_contact_pct, 1)
    ):
        d_before, d_after = _band_dist(b, 50.0, 85.0), _band_dist(sig.eye_contact_pct, 50.0, 85.0)
        direction = (
            "improved" if d_after < d_before else "regressed" if d_after > d_before else "same"
        )
        items.append(
            ProgressItem(
                id="eye_contact",
                before=b,
                after=round(sig.eye_contact_pct, 1),
                direction=direction,
            )
        )

    return items

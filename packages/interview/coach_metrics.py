"""Deterministic metric computation and threshold rules for Interview Coach.

Follows interview_coach_prompt.md ground rules 1–3:
1. Provided numbers in `metrics` are used verbatim (`source="precomputed"`).
2. Missing text/timing metrics are estimated from transcript or words (`source="estimated"`).
3. Missing audio/video signals are never guessed (`status="not_measured"`, `source="none"`).
"""

from __future__ import annotations

import importlib
import re
from dataclasses import dataclass, field
from typing import Any

from packages.interview.coach_schema import (
    CategorySource,
    CategoryStatus,
    CoachInput,
    CoachMetricsInput,
    LightingLabel,
    PauseMetrics,
    QuestionType,
    VocabularyBand,
    VolumeLabel,
    WordTiming,
)

_WORD_RE = re.compile(r"[A-Za-z0-9]+(?:['’-][A-Za-z0-9]+)*")
_SENTENCE_SPLIT_RE = re.compile(r"[.!?]+(?:\s+|$)|\n+")
_VOWEL_GROUP_RE = re.compile(r"[aeiouy]+", re.I)

UM_TOKENS = frozenset({"um", "uh", "er", "ah", "umm", "uhh", "err", "ahh", "hmm"})

#: Seed list from interview_coach_prompt.md §6, expanded with concrete ownership/action verbs.
POWER_WORDS = frozenset(
    {
        "accelerated",
        "achieved",
        "analyzed",
        "architected",
        "authored",
        "automated",
        "better",
        "build",
        "building",
        "built",
        "collaborated",
        "created",
        "cut",
        "debugged",
        "delivered",
        "deployed",
        "designed",
        "developed",
        "diagnosed",
        "documented",
        "drove",
        "earned",
        "eliminated",
        "engineered",
        "enjoy",
        "established",
        "excited",
        "implemented",
        "improved",
        "increased",
        "initiated",
        "instrumented",
        "joined",
        "launched",
        "led",
        "love",
        "master",
        "measured",
        "mentored",
        "migrated",
        "modernized",
        "optimized",
        "orchestrated",
        "owned",
        "partnered",
        "performance",
        "pioneered",
        "prevented",
        "profiled",
        "proud",
        "redesigned",
        "reduced",
        "refactored",
        "resolved",
        "saved",
        "scaled",
        "service",
        "shipped",
        "simplified",
        "solved",
        "spearheaded",
        "stabilized",
        "streamlined",
        "strengthened",
        "tested",
        "transformed",
        "validated",
        "verified",
    }
)

_MULTI_WORD_FILLERS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("you know", re.compile(r"\byou\s+know\b", re.I)),
    ("i mean", re.compile(r"\bi\s+mean\b", re.I)),
    ("kind of", re.compile(r"\bkind\s+of\b", re.I)),
    ("sort of", re.compile(r"\bsort\s+of\b", re.I)),
    ("at the end of the day", re.compile(r"\bat\s+the\s+end\s+of\s+the\s+day\b", re.I)),
    ("to be honest", re.compile(r"\bto\s+be\s+honest\b", re.I)),
)

_SINGLE_FILLERS = frozenset({"basically", "literally", "anyway", "anyways"})
#: Discourse-level "like" / "so" (bounded by pauses/commas/sentence start or hesitation).
_DISCOURSE_LIKE_RE = re.compile(
    r"(?:^|[,;—–-]\s*|\b(?:um|uh|was|is|just)\s+)\blike\b(?=\s*[,;—–-]|\s+(?:i|we|it|the|a|an|in|on|at|\d))",
    re.I,
)
_DISCOURSE_SO_RE = re.compile(
    r"(?:^|[.!?]\s+|[,;—–-]\s+)\bso\b(?=\s*[,;—–-]|\s+(?:um|uh|yeah|basically|like)\b)",
    re.I,
)
_MINIMIZER_JUST_RE = re.compile(
    r"\b(?:i|we)\s+just\s+(?:helped|tried|did|worked|assisted|made|wrote)\b|\bjust\s+(?:a|an)\s+(?:small|little|simple|basic)\b",
    re.I,
)

NEGATIVE_LEXICON = frozenset(
    {
        "annoying",
        "awful",
        "bad",
        "blame",
        "blamed",
        "boring",
        "broken",
        "confused",
        "disaster",
        "dumb",
        "fail",
        "failed",
        "failure",
        "fault",
        "fire",
        "fired",
        "hate",
        "hated",
        "horrible",
        "incompetent",
        "kill",
        "killed",
        "mess",
        "miserable",
        "problem",
        "stupid",
        "struggled",
        "terrible",
        "toxic",
        "unfortunately",
        "useless",
        "weakness",
        "worst",
    }
)

_SELF_DEPRECATING_PATTERNS: tuple[tuple[str, re.Pattern[str], str], ...] = (
    (
        "not great at",
        re.compile(r"\bi(?:'m|\s+am)\s+not\s+(?:very\s+)?(?:great|good|strong)\s+at\b", re.I),
        "State what you currently know and what you are actively building next.",
    ),
    (
        "I only",
        re.compile(r"\bi\s+only\s+(?:did|helped|worked|built|contributed)\b", re.I),
        "Drop 'only' and state your specific contribution directly.",
    ),
    (
        "I guess",
        re.compile(r"\bi\s+guess\b", re.I),
        "Remove 'I guess' so the statement lands with clear ownership.",
    ),
    (
        "just helped",
        re.compile(r"\bi\s+just\s+helped\b", re.I),
        "Name the exact piece you owned instead of minimizing it as 'just helped'.",
    ),
)

_FALSE_POSITIVE_CONTEXT_RE = re.compile(
    r"\b(?:cal\s+fire|fire\s+(?:off|up|department|station|alarm|drill|hydrant)|"
    r"forest\s+fire|wild\s*fire|kill\s+(?:the\s+)?(?:process|job|query|worker|task|thread|pod|container)|"
    r"fault\s*[- ]?(?:tolerant|tolerance|isolation)|problem\s*[- ]?(?:solving|statement|space)|"
    r"no\s+problem|single\s+point\s+of\s+failure|failure\s+(?:mode|rate|domain|recovery))\b",
    re.I,
)

_RESOLUTION_CONTEXT_RE = re.compile(
    r"\b(?:fixed|resolved|traced|caught|improved|reduced|prevented|built|automated|solved|debugged|recovered|mitigated|stabilized)\b",
    re.I,
)

_HARMFUL_BLAME_RE = re.compile(
    r"\b(?:my\s+(?:boss|manager|team|coworker|colleague)s?\s+(?:was|were)|"
    r"they\s+(?:were\s+)?(?:incompetent|useless|stupid|terrible|lazy)|"
    r"their\s+fault|toxic\s+(?:manager|team|company)|i\s+hate(?:d)?)\b",
    re.I,
)


@dataclass(frozen=True)
class ComputedSignals:
    """Resolved metrics + per-field provenance (`precomputed`, `estimated`, or `none`)."""

    transcript: str
    duration_sec: float | None
    word_count: int
    wpm: float | None
    um_count: int
    um_per_100: float | None
    filler_found: list[str]
    filler_per_100: float | None
    pauses: PauseMetrics | None
    fk_grade: float | None
    sparse_punctuation: bool
    power_words: list[str]
    minimizer_just_hits: list[str]
    negative_words: list[str]
    negative_hits: list[dict[str, str]]
    eye_contact_pct: float | None
    volume: VolumeLabel | None
    lighting: LightingLabel | None
    sources: dict[str, CategorySource] = field(default_factory=dict)

    def to_prompt_metrics(self) -> dict[str, Any]:
        """Metrics payload sent to the 35B coach prompt so the model never has to count."""
        out: dict[str, Any] = {}
        if self.duration_sec is not None:
            out["duration_sec"] = round(self.duration_sec, 1)
        out["word_count"] = self.word_count
        if self.wpm is not None:
            out["wpm"] = round(self.wpm, 1)
        if self.um_per_100 is not None:
            out["um_per_100"] = round(self.um_per_100, 2)
        if self.filler_per_100 is not None:
            out["filler_per_100"] = round(self.filler_per_100, 2)
        if self.pauses is not None:
            out["pauses"] = {
                "count_gt_3s": self.pauses.count_gt_3s,
                "longest_sec": round(self.pauses.longest_sec, 2),
            }
        if self.fk_grade is not None:
            out["fk_grade"] = round(self.fk_grade, 1)
        out["power_words"] = list(self.power_words)
        out["negative_words"] = list(self.negative_words)
        if self.eye_contact_pct is not None:
            out["eye_contact_pct"] = round(self.eye_contact_pct, 1)
        if self.volume is not None:
            out["volume"] = self.volume
        if self.lighting is not None:
            out["lighting"] = self.lighting
        return out


def count_syllables(word: str) -> int:
    cleaned = re.sub(r"[^a-z]", "", word.lower())
    if not cleaned:
        return 1
    if len(cleaned) <= 3:
        return 1
    if cleaned.endswith("e") and not cleaned.endswith(("le", "ye")) and len(cleaned) > 3:
        cleaned = cleaned[:-1]
    elif cleaned.endswith(("es", "ed")) and not cleaned.endswith(("ted", "ded", "ses", "zes")):
        cleaned = cleaned[:-2]
    groups = _VOWEL_GROUP_RE.findall(cleaned)
    return max(1, len(groups))


def flesch_kincaid_grade(text: str) -> tuple[float | None, bool]:
    """Flesch-Kincaid grade level (uses textstat when installed, else exact formula)."""
    words = _WORD_RE.findall(text)
    if not words:
        return None, False
    raw_sentences = [seg.strip() for seg in _SENTENCE_SPLIT_RE.split(text) if _WORD_RE.search(seg)]
    sentence_count = max(1, len(raw_sentences))
    has_terminal = bool(re.search(r"[.!?]", text))
    sparse = len(words) >= 35 and (not has_terminal or (len(words) / sentence_count) > 35.0)

    try:
        textstat = importlib.import_module("textstat")
        grade = float(textstat.flesch_kincaid_grade(text))
        return round(max(0.0, grade), 1), sparse
    except ImportError:
        pass

    syllables = sum(count_syllables(w) for w in words)
    grade = 0.39 * (len(words) / sentence_count) + 11.8 * (syllables / len(words)) - 15.59
    return round(max(0.0, grade), 1), sparse


def _extract_fillers(text: str, tokens_lower: list[str]) -> list[str]:
    found: list[str] = []
    for label, pattern in _MULTI_WORD_FILLERS:
        found.extend(label for _ in pattern.finditer(text))
    for tok in tokens_lower:
        if tok in _SINGLE_FILLERS:
            found.append(tok)
    found.extend("like" for _ in _DISCOURSE_LIKE_RE.finditer(text))
    found.extend("so" for _ in _DISCOURSE_SO_RE.finditer(text))
    # Repeated adjacent non-number words ("I I", "the the") are disfluencies (§7).
    for prev, curr in zip(tokens_lower, tokens_lower[1:], strict=False):
        if prev == curr and prev not in UM_TOKENS and not prev.isdigit() and len(prev) <= 6:
            found.append(f"{prev} {curr}")
    return found


def _context_window(text: str, start: int, end: int, radius: int = 48) -> str:
    # Keep context inside the current sentence so adjacent sentences don't bleed in.
    sent_start = max(
        text.rfind(".", 0, start), text.rfind("!", 0, start), text.rfind("?", 0, start)
    )
    left_bound = sent_start + 1 if sent_start != -1 else 0
    next_breaks = [
        pos for pos in (text.find(".", end), text.find("!", end), text.find("?", end)) if pos != -1
    ]
    right_bound = (min(next_breaks) + 1) if next_breaks else len(text)
    left = max(left_bound, start - radius)
    right = min(right_bound, end + radius)
    snippet = " ".join(text[left:right].split())
    return snippet[:160]


def _scan_negative_hits(
    text: str, explicit_words: list[str] | None
) -> tuple[list[str], list[dict[str, str]]]:
    hits: list[dict[str, str]] = []
    words_found: list[str] = []

    for label, pattern, rewrite in _SELF_DEPRECATING_PATTERNS:
        for match in pattern.finditer(text):
            ctx = _context_window(text, match.start(), match.end())
            words_found.append(label)
            hits.append(
                {
                    "word": label,
                    "context": ctx,
                    "class": "harmful",
                    "rewrite": rewrite,
                }
            )

    covered_spans = [
        (m.start(), m.end()) for _, pat, _ in _SELF_DEPRECATING_PATTERNS for m in pat.finditer(text)
    ]

    for match in _WORD_RE.finditer(text):
        tok = match.group(0)
        low = tok.lower()
        if low not in NEGATIVE_LEXICON:
            continue
        if any(s <= match.start() < e for s, e in covered_spans):
            continue
        ctx = _context_window(text, match.start(), match.end(), radius=60)
        words_found.append(low)
        if _FALSE_POSITIVE_CONTEXT_RE.search(ctx):
            hit_class = "false_positive"
            rewrite = ""
        elif _HARMFUL_BLAME_RE.search(ctx):
            hit_class = "harmful"
            rewrite = (
                "Describe the technical or process constraint neutrally and focus on your action."
            )
        elif _RESOLUTION_CONTEXT_RE.search(ctx):
            hit_class = "acceptable"
            rewrite = ""
        elif low in {
            "stupid",
            "dumb",
            "incompetent",
            "useless",
            "pathetic",
            "hate",
            "hated",
            "toxic",
        }:
            hit_class = "harmful"
            rewrite = "Frame the challenge objectively without value judgments on people or teams."
        else:
            hit_class = "acceptable"
            rewrite = ""
        hits.append({"word": low, "context": ctx, "class": hit_class, "rewrite": rewrite})

    if explicit_words is not None:
        # Preserve caller-supplied negative_words verbatim while keeping classifications.
        by_word: dict[str, list[dict[str, str]]] = {}
        for item in hits:
            by_word.setdefault(item["word"].lower(), []).append(item)
        reconciled: list[dict[str, str]] = []
        for raw_word in explicit_words:
            bucket = by_word.get(raw_word.lower())
            if bucket:
                reconciled.append(bucket.pop(0))
            else:
                reconciled.append(
                    {"word": raw_word, "context": raw_word, "class": "acceptable", "rewrite": ""}
                )
        return list(explicit_words), reconciled

    return words_found, hits


def _compute_pauses_from_words(words: list[WordTiming]) -> tuple[float | None, PauseMetrics | None]:
    if not words:
        return None, None
    ordered = sorted(words, key=lambda item: (item.start, item.end))
    duration = max(0.0, ordered[-1].end - min(0.0, ordered[0].start))
    if len(ordered) < 2:
        return duration, PauseMetrics(count_gt_3s=0, longest_sec=0.0, count_gt_0_5s=0)
    gaps = [max(0.0, nxt.start - prev.end) for prev, nxt in zip(ordered, ordered[1:], strict=False)]
    gt_3 = sum(1 for g in gaps if g > 3.0)
    gt_0_5 = sum(1 for g in gaps if g > 0.5)
    longest = round(max(gaps, default=0.0), 2)
    return duration, PauseMetrics(count_gt_3s=gt_3, longest_sec=longest, count_gt_0_5s=gt_0_5)


def compute_signals(body: CoachInput) -> ComputedSignals:
    """Resolve all measurable metrics while honoring Ground Rules 1, 2, and 3."""
    transcript = body.transcript.strip()
    if not transcript and body.words:
        transcript = " ".join(w.w for w in body.words).strip()

    given = body.metrics or CoachMetricsInput()
    sources: dict[str, CategorySource] = {}

    tokens = _WORD_RE.findall(transcript)
    tokens_lower = [t.lower().replace("’", "'") for t in tokens]

    if given.word_count is not None:
        word_count = given.word_count
        sources["word_count"] = "precomputed"
    else:
        word_count = len(tokens)
        sources["word_count"] = "estimated" if transcript else "none"

    words_duration, words_pauses = _compute_pauses_from_words(body.words or [])

    if given.duration_sec is not None:
        duration_sec: float | None = given.duration_sec
        sources["length"] = "precomputed"
    elif words_duration is not None and words_duration > 0:
        duration_sec = round(words_duration, 2)
        sources["length"] = "estimated"
    else:
        duration_sec = None
        sources["length"] = "none"

    if given.wpm is not None:
        wpm: float | None = given.wpm
        sources["pace_of_speech"] = "precomputed"
    elif duration_sec is not None and duration_sec > 0 and word_count > 0:
        wpm = round(word_count / (duration_sec / 60.0), 1)
        sources["pace_of_speech"] = (
            "precomputed"
            if given.duration_sec is not None and given.word_count is not None
            else "estimated"
        )
    else:
        wpm = None
        sources["pace_of_speech"] = "none"

    um_count = sum(1 for t in tokens_lower if t in UM_TOKENS)
    if given.um_per_100 is not None:
        um_val = float(given.um_per_100)
        um_per_100: float | None = um_val
        if word_count > 0 and um_count == 0 and um_val > 0:
            um_count = round(um_val * word_count / 100.0)
        sources["um_counter"] = "precomputed"
    elif word_count > 0:
        um_per_100 = round(um_count * 100.0 / word_count, 2)
        sources["um_counter"] = "estimated"
    else:
        um_per_100 = None
        sources["um_counter"] = "none"

    filler_found = _extract_fillers(transcript, tokens_lower) if transcript else []
    if given.filler_per_100 is not None:
        filler_per_100: float | None = given.filler_per_100
        sources["filler_words"] = "precomputed"
    elif word_count > 0:
        filler_per_100 = round(len(filler_found) * 100.0 / word_count, 2)
        sources["filler_words"] = "estimated"
    else:
        filler_per_100 = None
        sources["filler_words"] = "none"

    if given.pauses is not None:
        pauses: PauseMetrics | None = given.pauses
        sources["pause_counter"] = "precomputed"
    elif words_pauses is not None:
        pauses = words_pauses
        sources["pause_counter"] = "estimated"
    else:
        pauses = None
        sources["pause_counter"] = "none"

    computed_fk, sparse_punct = flesch_kincaid_grade(transcript)
    if given.fk_grade is not None:
        fk_grade: float | None = given.fk_grade
        sources["vocabulary"] = "precomputed"
    elif computed_fk is not None:
        fk_grade = computed_fk
        sources["vocabulary"] = "estimated"
    else:
        fk_grade = None
        sources["vocabulary"] = "none"

    if given.power_words is not None:
        power_words = list(given.power_words)
        sources["power_words"] = "precomputed"
    else:
        power_words = [
            tok for tok, low in zip(tokens, tokens_lower, strict=False) if low in POWER_WORDS
        ]
        sources["power_words"] = "estimated" if word_count > 0 else "none"

    minimizer_hits = [m.group(0) for m in _MINIMIZER_JUST_RE.finditer(transcript)]
    negative_words, negative_hits = _scan_negative_hits(transcript, given.negative_words)
    sources["negative_tone"] = (
        "precomputed"
        if given.negative_words is not None
        else ("estimated" if word_count > 0 else "none")
    )

    eye_contact_pct = given.eye_contact_pct
    sources["eye_contact"] = "precomputed" if eye_contact_pct is not None else "none"

    volume = given.volume
    sources["volume"] = "precomputed" if volume is not None else "none"

    lighting = given.lighting
    sources["lighting"] = "precomputed" if lighting is not None else "none"

    if word_count == 0 and wpm is None and pauses is None:
        sources["authenticity"] = "none"
    elif all(
        sources.get(k) == "precomputed"
        for k in ("pace_of_speech", "um_counter", "filler_words", "pause_counter")
    ):
        sources["authenticity"] = "precomputed"
    else:
        sources["authenticity"] = "estimated"

    return ComputedSignals(
        transcript=transcript,
        duration_sec=duration_sec,
        word_count=word_count,
        wpm=wpm,
        um_count=um_count,
        um_per_100=um_per_100,
        filler_found=filler_found,
        filler_per_100=filler_per_100,
        pauses=pauses,
        fk_grade=fk_grade,
        sparse_punctuation=sparse_punct,
        power_words=power_words,
        minimizer_just_hits=minimizer_hits,
        negative_words=negative_words,
        negative_hits=negative_hits,
        eye_contact_pct=eye_contact_pct,
        volume=volume,
        lighting=lighting,
        sources=sources,
    )


def pace_status(wpm: float | None) -> CategoryStatus:
    if wpm is None:
        return "not_measured"
    if wpm > 180.0:
        return "flag"
    if wpm < 115.0 or wpm < 120.0 or wpm > 175.0:
        return "warn"
    return "pass"


def um_status(um_per_100: float | None) -> CategoryStatus:
    if um_per_100 is None:
        return "not_measured"
    if um_per_100 >= 2.0:
        return "flag"
    if um_per_100 >= 1.5:
        return "warn"
    return "pass"


def vocabulary_band_and_status(
    fk_grade: float | None,
) -> tuple[VocabularyBand | None, CategoryStatus]:
    if fk_grade is None:
        return None, "not_measured"
    if fk_grade < 6.0:
        return "simple", "warn"
    if fk_grade > 12.0:
        return "sophisticated", "warn"
    return "smart_accessible", "pass"


def power_words_status(count: int, *, measured: bool = True) -> CategoryStatus:
    if not measured:
        return "not_measured"
    if count >= 10:
        return "pass"
    if count >= 5:
        return "warn"
    return "flag"


def filler_status(filler_per_100: float | None) -> CategoryStatus:
    if filler_per_100 is None:
        return "not_measured"
    if filler_per_100 > 8.0:
        return "flag"
    if filler_per_100 < 2.0:
        return "warn"
    return "pass"


def pause_status(pauses: PauseMetrics | None, duration_sec: float | None) -> CategoryStatus:
    if pauses is None:
        return "not_measured"
    if pauses.count_gt_3s >= 3 or pauses.longest_sec > 6.0:
        return "flag"
    rehearsed_long = (
        duration_sec is not None
        and duration_sec > 60.0
        and pauses.count_gt_0_5s is not None
        and pauses.count_gt_0_5s <= 1
    )
    if pauses.count_gt_3s == 2 or rehearsed_long:
        return "warn"
    return "pass"


def eye_contact_status(pct: float | None) -> CategoryStatus:
    if pct is None:
        return "not_measured"
    if pct < 40.0:
        return "flag"
    if pct < 50.0 or pct > 85.0:
        return "warn"
    return "pass"


def negative_tone_status(harmful_count: int, *, measured: bool = True) -> CategoryStatus:
    if not measured:
        return "not_measured"
    if harmful_count >= 3:
        return "flag"
    if harmful_count >= 1:
        return "warn"
    return "pass"


def length_status(duration_sec: float | None, question_type: QuestionType) -> CategoryStatus:
    if duration_sec is None:
        return "not_measured"
    pass_hi = 140.0 if question_type == "behavioral" else 120.0
    warn_hi = 160.0 if question_type == "behavioral" else 140.0
    if duration_sec < 45.0 or duration_sec > warn_hi:
        return "flag"
    if duration_sec < 60.0 or duration_sec > pass_hi:
        return "warn"
    return "pass"


def authenticity_signals(sig: ComputedSignals) -> tuple[list[str], CategoryStatus]:
    if sig.sources.get("authenticity") == "none":
        return [], "not_measured"
    reasons: list[str] = []
    if sig.wpm is not None and sig.wpm > 165.0:
        reasons.append(f"fast pace ({sig.wpm:.0f} wpm > 165)")
    if sig.um_per_100 is not None and sig.um_per_100 < 0.5:
        reasons.append(f"very few ums ({sig.um_per_100:.2f} per 100 < 0.5)")
    if sig.filler_per_100 is not None and sig.filler_per_100 < 1.0:
        reasons.append(f"very few fillers ({sig.filler_per_100:.2f} per 100 < 1.0)")
    if sig.pauses is not None and sig.duration_sec is not None and sig.duration_sec > 60.0:
        few_natural = (sig.pauses.count_gt_0_5s is not None and sig.pauses.count_gt_0_5s <= 1) or (
            sig.pauses.count_gt_0_5s is None
            and sig.pauses.count_gt_3s == 0
            and sig.pauses.longest_sec < 0.8
        )
        if few_natural:
            reasons.append("few natural pauses in an answer over 60 s")
    if len(reasons) >= 3:
        return reasons, "flag"
    if len(reasons) == 2:
        return reasons, "warn"
    return reasons, "pass"


def volume_status(volume: VolumeLabel | None) -> CategoryStatus:
    if volume is None:
        return "not_measured"
    if volume == "ok":
        return "pass"
    if volume in {"too_quiet", "too_loud"}:
        return "warn"
    return "flag"


def lighting_status(lighting: LightingLabel | None) -> CategoryStatus:
    if lighting is None:
        return "not_measured"
    if lighting == "ok":
        return "pass"
    return "warn"

"""Notes on each answer, and the session report. Measured and rules only: no model.

- **measured**: delivery metrics from the transcriber, judged against the
  Interview Coach's own thresholds (`coach_metrics`), never re-derived here.
- **rules**: code's reading of the transcript: STAR coverage, overlap with the
  question's key words, and length in words. The Coach leaves these to its
  model, so their thresholds are this module's, named below.

A note never quotes the transcript, so a report can be read without
replaying what was said.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from typing import Literal

from packages.interview.coach_metrics import (
    UM_TOKENS,
    filler_status,
    length_status,
    pace_status,
    pause_status,
    um_status,
    volume_status,
)
from packages.interview.coach_schema import PauseMetrics, QuestionType
from packages.interview.live.contracts import (
    CandidateTurn,
    DeliveryMetrics,
    EvaluationNote,
    InterviewerTurn,
    QuestionReport,
    SessionReport,
)
from packages.interview.live.questions import Style

#: An answer under this many words gets a follow-up, and counts as weak.
SHORT_ANSWER_WORDS = 25
#: A strong answer has at least this many words.
STRONG_ANSWER_WORDS = 60
#: Over this many words a spoken answer is long: about two and a half minutes at 140 wpm.
LONG_ANSWER_WORDS = 350
#: The share of the question's key words an answer must touch to count as on topic.
RELEVANT_OVERLAP = 0.3
#: Key words match answer words on this many leading letters ("deploy" ~ "deployment").
STEM_LETTERS = 5
#: How many "what to practise next" lines a report carries.
MAX_NEXT_STEPS = 5

StarPart = Literal["situation", "task", "action", "result"]
STAR_PARTS: tuple[StarPart, ...] = ("situation", "task", "action", "result")
Verdict = Literal["strong", "weak", "neutral"]

_WORD_RE = re.compile(r"[A-Za-z0-9]+(?:['’-][A-Za-z0-9]+)*")
_STAR_CUES: Mapping[StarPart, re.Pattern[str]] = {
    "situation": re.compile(
        r"\b(?:when i was|while i was|back when|at the time|the situation|the context|"
        r"at my (?:last|previous|current|first) (?:job|role|company|team|internship)|"
        r"in my (?:last |previous |current )?role|we were|our team (?:was|had)|"
        r"last (?:year|quarter|month|summer|semester)|a few (?:weeks|months|years) ago)\b",
        re.I,
    ),
    "task": re.compile(
        r"\b(?:my (?:role|job|task|responsibility|goal) was|i was (?:responsible|asked|tasked|"
        r"in charge)|i needed to|i had to|we needed to|we had to|the goal was|"
        r"the challenge was|the problem was|the task was)\b",
        re.I,
    ),
    "action": re.compile(
        r"\b(?:i|we)\s+(?:then\s+|first\s+|quickly\s+|eventually\s+)?(?:\w+ed|built|wrote|"
        r"led|made|ran|set up|took|chose|did|began|drove|met|spoke|told|brought|"
        r"rewrote|split|sat down)\b",
        re.I,
    ),
    "result": re.compile(
        r"\b(?:result(?:ed|s)?|outcome|in the end|ended up|which (?:meant|led)|"
        r"that (?:meant|led)|led to|so that|improv\w*|reduc\w*|increas\w*|decreas\w*|"
        r"saved|grew|faster|fewer|achiev\w*|succe\w*|learned|lesson)\b"
        r"|\b\d+(?:\.\d+)?\s?(?:%|percent|x\b|times|ms\b|seconds|minutes|hours|days|weeks)",
        re.I,
    ),
}
_STOPWORD_TEXT = """
    a about after again all also an and any are as at be been before being but by can could
    did do does doing done for from get give go had has have how i if in into is it its just
    like make me more most my of on one or our out over own so some than that the their them
    then there these they this those through to too up us very was we were what when where which
    while who why will with would you your yours tell describe walk time times example something
    someone thing things way ways let lets kind sort quick really which before after first last
    did dont don't you've you'd you're we're i'd i'm i've it's that's"""
_STOPWORDS = frozenset(_STOPWORD_TEXT.split())


def words_of(text: str) -> list[str]:
    return [w.lower() for w in _WORD_RE.findall(text)]


def word_count(text: str) -> int:
    return len(_WORD_RE.findall(text))


def star_parts(text: str) -> dict[StarPart, bool]:
    """Which STAR parts the answer shows a cue for. A reading, not a judgment of quality."""
    return {part: bool(_STAR_CUES[part].search(text)) for part in STAR_PARTS}


def key_words(question: str) -> tuple[str, ...]:
    """The question's content words, in order, without stopwords."""
    seen = dict.fromkeys(w for w in words_of(question) if len(w) >= 3 and w not in _STOPWORDS)
    return tuple(seen)


def _matches(key: str, answer_words: set[str], answer_stems: set[str]) -> bool:
    if len(key) < STEM_LETTERS:
        return key in answer_words
    return key[:STEM_LETTERS] in answer_stems


def relevance(question: str, answer: str) -> tuple[float, tuple[str, ...]] | None:
    """The share of the question's key words the answer touches, and the ones it missed."""
    keys = key_words(question)
    if not keys:
        return None
    answer_words = set(words_of(answer))
    stems = {w[:STEM_LETTERS] for w in answer_words if len(w) >= STEM_LETTERS}
    missed = tuple(k for k in keys if not _matches(k, answer_words, stems))
    return (len(keys) - len(missed)) / len(keys), missed


def verdict(style: Style, question: str, answer: str) -> Verdict:
    """Strong or weak, by the rules adaptive difficulty steps on."""
    words = word_count(answer)
    overlap = relevance(question, answer)
    share = None if overlap is None else overlap[0]
    found = star_parts(answer) if style == "story" else None
    star_count = None if found is None else sum(found.values())
    if words < SHORT_ANSWER_WORDS or share == 0.0 or (star_count is not None and star_count <= 1):
        return "weak"
    full_story = found is None or (star_count is not None and star_count >= 3 and found["result"])
    if words >= STRONG_ANSWER_WORDS and (share is None or share >= RELEVANT_OVERLAP) and full_story:
        return "strong"
    return "neutral"


# --------------------------------------------------------------------------
# Rule notes
# --------------------------------------------------------------------------


def _rules(category: str, status: str, detail: str) -> EvaluationNote:
    return EvaluationNote.model_validate(
        {"source": "rules", "category": category, "status": status, "detail": detail}
    )


def _star_note(answer: str) -> EvaluationNote:
    found = star_parts(answer)
    present = [p for p in STAR_PARTS if found[p]]
    missing = [p for p in STAR_PARTS if not found[p]]
    count = len(present)
    status = (
        "pass"
        if count == 4 or (count == 3 and found["result"])
        else "warn"
        if count >= 2
        else "flag"
    )
    detail = f"Heard {', '.join(present) or 'no STAR part'}."
    if missing:
        detail += f" Not heard: {', '.join(missing)}."
    return _rules("star", status, detail)


def _relevance_note(question: str, answer: str) -> EvaluationNote:
    overlap = relevance(question, answer)
    if overlap is None:
        return _rules("relevance", "not_measured", "The question has no key words to compare.")
    share, missed = overlap
    keys = key_words(question)
    status = "pass" if share >= RELEVANT_OVERLAP else "warn" if share > 0 else "flag"
    detail = f"Touched {len(keys) - len(missed)} of the question's {len(keys)} key words."
    if missed and status != "pass":
        detail += f" Not mentioned: {', '.join(missed[:4])}."
    return _rules("relevance", status, detail)


def _conciseness_note(answer: str) -> EvaluationNote:
    words = word_count(answer)
    if words < SHORT_ANSWER_WORDS:
        return _rules("conciseness", "flag", f"{words} words: give one concrete example.")
    if words > LONG_ANSWER_WORDS:
        return _rules("conciseness", "warn", f"{words} words: land the point sooner.")
    return _rules("conciseness", "pass", f"{words} words.")


def rule_notes(style: Style, question: str, answer: str) -> tuple[EvaluationNote, ...]:
    notes = [_relevance_note(question, answer), _conciseness_note(answer)]
    if style == "story":
        notes.insert(0, _star_note(answer))
    return tuple(notes)


# --------------------------------------------------------------------------
# Measured notes, on the Coach's thresholds
# --------------------------------------------------------------------------


def _measured(category: str, status: str, detail: str) -> EvaluationNote:
    return EvaluationNote.model_validate(
        {"source": "measured", "category": category, "status": status, "detail": detail}
    )


def _per_100(count: int, words: int) -> float | None:
    return None if words <= 0 else count * 100.0 / words


def _filler_notes(m: DeliveryMetrics) -> list[EvaluationNote]:
    ums = sum(n for word, n in m.fillers.items() if word.lower() in UM_TOKENS)
    others = max(0, m.filler_count - ums)
    um_rate, other_rate = _per_100(ums, m.words), _per_100(others, m.words)
    um_detail = f"{ums} ums in {m.words} words."
    other_detail = (
        f"{others} other fillers in {m.words} words. The Coach passes 2 to 8 per 100 words; "
        "fewer can sound rehearsed."
    )
    return [
        _measured("ums", um_status(um_rate), um_detail),
        _measured("fillers", filler_status(other_rate), other_detail),
    ]


def _pause_note(m: DeliveryMetrics) -> EvaluationNote:
    if m.longest_pause_s is None:
        return _measured("pauses", "not_measured", "No pause timing for this answer.")
    pauses = PauseMetrics(count_gt_3s=m.long_pauses, longest_sec=m.longest_pause_s)
    detail = f"{m.long_pauses} pauses over 3 s; the longest was {m.longest_pause_s:.1f} s."
    return _measured("pauses", pause_status(pauses, m.duration_s), detail)


def measured_notes(metrics: DeliveryMetrics, style: Style) -> tuple[EvaluationNote, ...]:
    """Delivery against the Coach's thresholds, or one not_measured note for a typed answer."""
    if metrics.duration_s <= 0:
        return (
            _measured(
                "delivery",
                "not_measured",
                "Typed answer: pace, fillers, pauses and volume were not measured.",
            ),
        )
    m = metrics
    wpm = m.words_per_minute
    pace_detail = (
        "No pace without words."
        if wpm is None
        else f"{wpm:.0f} words per minute. The Coach passes 120 to 175."
    )
    kind: QuestionType = "behavioral" if style == "story" else "other"
    repeated = ", ".join(f'"{p}"' for p in m.repeated_phrases[:3])
    notes = [
        _measured("pace", pace_status(wpm), pace_detail),
        *_filler_notes(m),
        _pause_note(m),
        _measured("volume", volume_status(m.volume), f"Volume: {m.volume or 'not measured'}."),
        _measured("length", length_status(m.duration_s, kind), f"{m.duration_s:.0f} s long."),
        _measured(
            "repetition",
            "warn" if repeated else "pass",
            f"Said three or more times: {repeated}." if repeated else "No phrase repeated.",
        ),
    ]
    return tuple(notes)


# --------------------------------------------------------------------------
# The report
# --------------------------------------------------------------------------

_ADVICE: Mapping[str, str] = {
    "star": "Tell each story in order: situation, task, what you did, and what changed.",
    "relevance": "Answer the question asked in your first sentence, using its own words.",
    "conciseness": "Aim for one concrete example in about a minute and a half.",
    "pace": "Slow down on numbers and outcomes.",
    "ums": "Pause silently instead of filling the gap.",
    "fillers": "Keep a few natural fillers, and trim the ones that open every clause.",
    "pauses": "Take a breath before a long answer rather than stopping mid-way.",
    "volume": "Check the microphone level before the next session.",
    "length": "Keep answers between one and two minutes.",
    "repetition": "Vary the phrases you lean on.",
    "remote_followup": "Kaggle did not answer; check the notebook before the next session.",
}


def totals(answers: Sequence[CandidateTurn]) -> DeliveryMetrics | None:
    """Every answer's measured figures summed; pace only over spoken answers."""
    if not answers:
        return None
    metrics = [a.metrics for a in answers]
    spoken = [m for m in metrics if m.duration_s > 0]
    seconds = sum(m.duration_s for m in spoken)
    spoken_words = sum(m.words for m in spoken)
    fillers: Counter[str] = Counter()
    for m in metrics:
        fillers.update(m.fillers)
    pauses = [m.longest_pause_s for m in metrics if m.longest_pause_s is not None]
    volumes = Counter(m.volume for m in spoken if m.volume is not None)
    clipping = [m.clipping_ratio for m in spoken if m.clipping_ratio is not None]
    return DeliveryMetrics(
        duration_s=round(seconds, 2),
        words=sum(m.words for m in metrics),
        words_per_minute=round(spoken_words * 60.0 / seconds, 1) if seconds > 0 else None,
        filler_count=sum(m.filler_count for m in metrics),
        fillers=dict(fillers),
        long_pauses=sum(m.long_pauses for m in metrics),
        longest_pause_s=max(pauses) if pauses else None,
        repeated_phrases=list(dict.fromkeys(p for m in metrics for p in m.repeated_phrases)),
        volume=volumes.most_common(1)[0][0] if volumes else None,
        clipping_ratio=max(clipping) if clipping else None,
    )


#: Notes about the session rather than an answer: a follow-up the local template
#: asked instead of Kaggle, a question repeated from a recent session. Shown beside
#: their question, never turned into something to practise.
SESSION_CATEGORIES = frozenset({"remote_followup", "repeat"})


def next_steps(notes: Iterable[EvaluationNote], answered: int) -> tuple[EvaluationNote, ...]:
    """The categories most often marked warn or flag, each with one line on what to practise."""
    if answered == 0:
        return (_rules("answers", "not_measured", "No answers were recorded in this session."),)
    marked: Counter[tuple[str, str]] = Counter()
    flagged: set[tuple[str, str]] = set()
    for note in notes:
        # A review's notes stay with their answer; next steps come from this machine.
        if note.category in SESSION_CATEGORIES or note.source == "model":
            continue
        if note.status in {"warn", "flag"}:
            marked[(note.source, note.category)] += 1
            if note.status == "flag":
                flagged.add((note.source, note.category))
    if not marked:
        return (_rules("summary", "pass", "Every answer passed the measured and rule checks."),)
    steps = []
    for (source, category), count in marked.most_common(MAX_NEXT_STEPS):
        advice = _ADVICE.get(category, "Practise this before the next session.")
        steps.append(
            EvaluationNote.model_validate(
                {
                    "source": source,
                    "category": category,
                    "status": "flag" if (source, category) in flagged else "warn",
                    "detail": f"Marked on {count} of {answered} answers. {advice}",
                }
            )
        )
    return tuple(steps)


def build_report(
    session_id: object,
    asked: Sequence[tuple[InterviewerTurn, tuple[EvaluationNote, ...]]],
    answers: Mapping[int, CandidateTurn],
    *,
    posting_selected_remotely: bool = True,
) -> SessionReport:
    """Per question and in total. `asked` pairs each interviewer turn with its own notes."""
    questions = []
    every_note: list[EvaluationNote] = []
    for turn, own_notes in asked:
        answer = answers.get(turn.seq)
        notes = (*own_notes, *(answer.notes if answer else ()))
        every_note.extend(notes)
        questions.append(
            QuestionReport(
                question_seq=turn.seq,
                question=turn.text,
                answer=answer.text if answer else None,
                metrics=answer.metrics if answer else None,
                notes=notes,
            )
        )
    answered = list(answers.values())
    used_model = any(
        t.source == "model" or (t.source == "posting" and posting_selected_remotely)
        for t, _ in asked
    ) or any(n.source == "model" for n in every_note)
    return SessionReport.model_validate(
        {
            "session_id": session_id,
            "questions": questions,
            "totals": totals(answered),
            "next_steps": next_steps(every_note, len(answered)),
            "used_remote_ai": used_model,
        }
    )

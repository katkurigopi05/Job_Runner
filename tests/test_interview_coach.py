"""End-to-end tests for Jobrunner Interview Coach (Qwen4 35B-A3B, 14 categories, guard, API)."""

from __future__ import annotations

import io
import json
import math
import wave
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from packages.interview import coach, coach_media, coach_metrics
from packages.interview.coach_schema import (
    CATEGORY_IDS,
    CoachInput,
    CoachMetricsInput,
    PauseMetrics,
    PreviousAttemptInput,
    WordTiming,
)
from packages.llm.kaggle import QWEN4_MODEL, QWEN38_MODEL
from packages.llm.provider import LLMError


class ScriptedProvider:
    """Deterministic test provider returning scripted replies in order."""

    name = "kaggle"
    model = QWEN4_MODEL

    def __init__(self, replies: list[str]) -> None:
        self._replies = list(replies)
        self.calls: list[tuple[str, str]] = []

    async def complete(
        self,
        system: str,
        user: str,
        *,
        max_tokens: int = 1024,
        temperature: float = 0.0,
    ) -> str:
        self.calls.append((system, user))
        if not self._replies:
            raise LLMError("No scripted replies remaining.")
        return self._replies.pop(0)


def _sample_llm_report_json(
    *,
    grade: str = "GOLD",
    relevance_status: str = "pass",
    optimized_answer: str = (
        "I built a Python analytics pipeline using FastAPI and Redis "
        "that reduced report latency by 35%."
    ),
    eye_contact_guess: float | None = None,
    transcript_issues: list[dict[str, str]] | None = None,
) -> str:
    categories: list[dict[str, Any]] = []
    for cid in CATEGORY_IDS:
        status = relevance_status if cid == "answer_relevance" else "pass"
        val: Any = (
            eye_contact_guess if (cid == "eye_contact" and eye_contact_guess is not None) else None
        )
        src = "llm_judgment" if cid in {"overall_performance", "answer_relevance"} else "estimated"
        categories.append(
            {
                "id": cid,
                "status": status,
                "value": val,
                "unit": None,
                "source": src,
                "verdict": f"Coached verdict for {cid}.",
                "evidence": ["Cited from transcript."],
                "next_steps": [f"Concrete next step for {cid}."],
                "details": {},
            }
        )
    payload = {
        "grade": grade,
        "headline": "Clear ownership and strong role alignment.",
        "overall": {
            "result": "NOT_PASSED" if relevance_status == "flag" else "PASSED",
            "alignment_with_role": {
                "strengths": ["Connected Python pipeline work directly to the role."],
                "improvements": ["Tie closing sentence explicitly to team scope."],
            },
            "clarity": {
                "strengths": ["Clear background-to-impact order."],
                "improvements": ["Split one long clause into two spoken sentences."],
            },
            "confidence": {
                "strengths": ["Owned decisions with 'I built' and 'I reduced'."],
                "improvements": ["Slow slightly before stating the 35% result."],
            },
        },
        "categories": categories,
        "action_plan": [
            "Pause cleanly before landing the 35% latency reduction.",
            "End with one sentence linking this work to the target role.",
            "Practice from 3 bullet cues rather than reading.",
        ],
        "optimized_answer": optimized_answer,
        "original_answer": "will be overwritten with verbatim transcript",
        "transcript_issues": transcript_issues or [],
        "progress": [],
    }
    return json.dumps(payload)


def test_coach_provider_pins_strictly_to_qwen4_35b(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Even if dashboard choice saved 27B, Interview Coach uses Qwen4 35B-A3B (`QWEN4_MODEL`)."""
    conn_file = tmp_path / "kaggle-connection.json"
    conn_file.write_text(
        json.dumps(
            {
                "server_url": "https://kkb-production.jupyter-proxy.kaggle.net/k/12345/abc_token/proxy",
                "kernel_id": "00000000-0000-4000-8000-000000000001",
            }
        ),
        encoding="utf-8",
    )
    conn_file.chmod(0o600)
    choice_file = tmp_path / "kaggle-model.json"
    choice_file.write_text(json.dumps({"model": QWEN38_MODEL}), encoding="utf-8")

    monkeypatch.setattr("packages.interview.coach.connection_path", lambda: conn_file)
    monkeypatch.setattr("packages.llm.kaggle.connection_path", lambda: conn_file)

    prov = coach.coach_provider()
    # Unwrap privacy wrapper to inspect the inner KaggleProvider's pinned model.
    inner = getattr(prov, "_inner", prov)
    assert getattr(inner, "_preferred_model", None) == QWEN4_MODEL


def test_thresholds_and_negative_tone_classification() -> None:
    assert coach_metrics.pace_status(110.0) == "warn"
    assert coach_metrics.pace_status(117.0) == "warn"
    assert coach_metrics.pace_status(145.0) == "pass"
    assert coach_metrics.pace_status(178.0) == "warn"
    assert coach_metrics.pace_status(188.0) == "flag"

    assert coach_metrics.um_status(1.2) == "pass"
    assert coach_metrics.um_status(1.7) == "warn"
    assert coach_metrics.um_status(2.4) == "flag"

    assert coach_metrics.vocabulary_band_and_status(5.2) == ("simple", "warn")
    assert coach_metrics.vocabulary_band_and_status(8.4) == ("smart_accessible", "pass")
    assert coach_metrics.vocabulary_band_and_status(13.5) == ("sophisticated", "warn")

    assert coach_metrics.power_words_status(12) == "pass"
    assert coach_metrics.power_words_status(7) == "warn"
    assert coach_metrics.power_words_status(3) == "flag"

    assert coach_metrics.filler_status(0.8) == "warn"
    assert coach_metrics.filler_status(4.5) == "pass"
    assert coach_metrics.filler_status(9.1) == "flag"

    assert coach_metrics.pause_status(PauseMetrics(count_gt_3s=1, longest_sec=4.2), 90.0) == "pass"
    assert coach_metrics.pause_status(PauseMetrics(count_gt_3s=2, longest_sec=3.8), 90.0) == "warn"
    assert coach_metrics.pause_status(PauseMetrics(count_gt_3s=1, longest_sec=6.4), 90.0) == "flag"

    assert coach_metrics.eye_contact_status(38.0) == "flag"
    assert coach_metrics.eye_contact_status(45.0) == "warn"
    assert coach_metrics.eye_contact_status(65.0) == "pass"
    assert coach_metrics.eye_contact_status(90.0) == "warn"

    assert coach_metrics.length_status(130.0, "intro") == "warn"
    assert coach_metrics.length_status(130.0, "behavioral") == "pass"
    assert coach_metrics.length_status(165.0, "behavioral") == "flag"

    sig = coach_metrics.compute_signals(
        CoachInput(
            question="Tell me about an incident you handled.",
            question_type="behavioral",
            transcript=(
                "At Cal Fire we needed to kill the process when a worker hung. "
                "The pipeline failed overnight, so I traced the bottleneck and fixed it. "
                "I guess I'm not great at frontend styling."
            ),
        )
    )
    classes = {h["word"]: h["class"] for h in sig.negative_hits}
    assert classes["fire"] == "false_positive"
    assert classes["kill"] == "false_positive"
    assert classes["failed"] == "acceptable"
    assert classes["I guess"] == "harmful"
    assert classes["not great at"] == "harmful"


async def test_ground_rules_preserve_provided_numbers_and_refuse_av_guesses() -> None:
    """Rule 1 keeps provided metrics verbatim; Rule 3 refuses unmeasured A/V hallucinations."""
    body = CoachInput(
        question="Tell me about yourself.",
        question_type="intro",
        target_role="Backend Engineer",
        transcript=(
            "I built a Python data service using fast API and Readdi that reduced latency by 35%."
        ),
        words=[
            WordTiming(w="I", start=0.0, end=0.2),
            WordTiming(w="built", start=0.25, end=0.6),
            WordTiming(w="services", start=4.2, end=4.8),  # one 3.6s pause -> pass
        ],
        metrics=CoachMetricsInput(wpm=133.0, volume="ok"),
    )
    # Model tries to hallucinate eye_contact=74% even though eye_contact was not measured!
    provider = ScriptedProvider(
        [
            _sample_llm_report_json(
                optimized_answer=(
                    "I built a Python data service using FastAPI and Redis "
                    "that reduced latency by 35%."
                ),
                eye_contact_guess=74.0,
                transcript_issues=[
                    {"heard": "fast API", "likely": "FastAPI", "confidence": "high"},
                    {"heard": "Readdi", "likely": "Redis", "confidence": "high"},
                ],
            )
        ]
    )
    outcome = await coach.evaluate_answer(body, use_kaggle=True, provider=provider)
    by_id = {c.id: c for c in outcome.report.categories}

    assert [c.id for c in outcome.report.categories] == list(CATEGORY_IDS)
    assert by_id["pace_of_speech"].value == 133.0
    assert by_id["pace_of_speech"].source == "precomputed"
    assert by_id["volume"].status == "pass"
    assert by_id["volume"].source == "precomputed"
    assert by_id["pause_counter"].status == "pass"
    assert by_id["pause_counter"].source == "estimated"
    # Ground Rule 3 held:
    assert by_id["eye_contact"].status == "not_measured"
    assert by_id["eye_contact"].value is None
    assert by_id["lighting"].status == "not_measured"
    # Phonetic STT fixes ("FastAPI", "Redis") passed the fabrication guard cleanly:
    assert outcome.guard.ok is True
    assert outcome.guard.redacted_tokens == []
    assert "FastAPI" in outcome.report.optimized_answer
    assert "Redis" in outcome.report.optimized_answer


async def test_pydantic_retries_once_on_malformed_json_and_guards_fabrications() -> None:
    """Retry once on malformed JSON, and guard `optimized_answer` against invented facts."""
    body = CoachInput(
        question="Walk through a backend project.",
        question_type="technical",
        candidate_profile="Skills: Python, PostgreSQL. Built internal billing service.",
        transcript="I built a Python service backed by PostgreSQL for invoice reconciliation.",
    )
    # 1st reply: broken JSON -> triggers retry.
    # 2nd reply: valid report, but optimized_answer invents "Kubernetes" and "92%"!
    # 3rd reply (guard repair): drops invented claims and uses [CONFIRM: school name].
    provider = ScriptedProvider(
        [
            "{not valid json",
            _sample_llm_report_json(
                optimized_answer=(
                    "I deployed our billing service on Kubernetes and cut errors by 92%."
                )
            ),
            json.dumps(
                {
                    "optimized_answer": (
                        "I built a Python billing service on PostgreSQL for invoice reconciliation "
                        "after graduating from [CONFIRM: university name]."
                    )
                }
            ),
        ]
    )
    outcome = await coach.evaluate_answer(body, use_kaggle=True, provider=provider)
    assert len(provider.calls) == 3
    assert outcome.guard.ok is True
    assert outcome.guard.retried is True
    assert "Kubernetes" not in outcome.report.optimized_answer
    assert "92%" not in outcome.report.optimized_answer
    assert "[CONFIRM: university name]" in outcome.report.optimized_answer


def test_audio_and_video_signal_extractors() -> None:
    sr = 16000
    t = np.linspace(0, 2.0, sr * 2, endpoint=False)
    normal_tone = (np.sin(2 * math.pi * 220 * t) * 5000).astype(np.int16)
    dur, vol, _ = coach_media.analyze_pcm_samples(normal_tone, sr)
    assert dur == 2.0
    assert vol == "ok"

    clipped = np.full(sr, 32760, dtype=np.int16)
    _, clip_vol, _ = coach_media.analyze_pcm_samples(clipped, sr)
    assert clip_vol == "clipping"

    quiet = (np.sin(2 * math.pi * 220 * t) * 40).astype(np.int16)
    _, quiet_vol, _ = coach_media.analyze_pcm_samples(quiet, sr)
    assert quiet_vol == "too_quiet"

    balanced_frame = np.full((120, 160, 3), 125, dtype=np.uint8)
    assert coach_media.classify_frame_lighting([balanced_frame]) == "ok"

    dark_frame = np.full((120, 160, 3), 18, dtype=np.uint8)
    assert coach_media.classify_frame_lighting([dark_frame]) == "too_dark"

    backlit_frame = np.full((120, 160, 3), 235, dtype=np.uint8)
    backlit_frame[30:93, 48:112, :] = 30
    assert coach_media.classify_frame_lighting([backlit_frame]) == "backlit"


@pytest.mark.parametrize("choice", [{}, {"use_kaggle": False}])
async def test_api_local_review_never_builds_a_provider(client: Any, monkeypatch, choice) -> None:
    def forbid_provider(*_args, **_kwargs):
        pytest.fail("Local Coach must never build a Kaggle provider")

    monkeypatch.setattr(coach, "coach_provider", forbid_provider)
    response = await client.post(
        "/interview-coach/review",
        json={"transcript": "I built and tested a reporting pipeline.", **choice},
    )
    assert response.status_code == 200
    assert response.json()["mode"] == "offline_metrics"
    assert response.json()["model"] is None
    assert response.json()["kaggle_notice"] is None
    assert "local review" in response.json()["report"]["headline"]


async def test_api_rejects_string_consent(client: Any, monkeypatch) -> None:
    def forbid_provider(*_args, **_kwargs):
        pytest.fail("String input must never build a Kaggle provider")

    monkeypatch.setattr(coach, "coach_provider", forbid_provider)
    response = await client.post(
        "/interview-coach/review",
        json={"transcript": "This is a sample answer.", "use_kaggle": "true"},
    )
    assert response.status_code == 400


async def test_api_context_never_constructs_a_kaggle_client(client: Any, monkeypatch) -> None:
    def forbid_provider(*_args, **_kwargs):
        pytest.fail("Opening Coach must never construct a Kaggle provider")

    monkeypatch.setattr(coach, "read_connection", lambda _path: object())
    monkeypatch.setattr(coach, "KaggleProvider", forbid_provider)
    response = await client.get("/interview-coach/context")
    assert response.status_code == 200
    assert response.json()["kaggle_35b"]["state"] == "unchecked"


@pytest.mark.parametrize("choice", [None, "false", "true"])
async def test_api_media_analysis_stays_local(client: Any, monkeypatch, choice) -> None:
    from apps.api.routers import interview_coach

    def forbid_provider(*_args, **_kwargs):
        pytest.fail("Media analysis must never build a Kaggle provider")

    async def analyze_locally(payload: bytes, filename: str) -> coach_media.MediaAnalysisResult:
        assert payload == b"synthetic audio"
        assert filename == "sample.wav"
        return coach_media.MediaAnalysisResult()

    monkeypatch.setattr(coach, "coach_provider", forbid_provider)
    monkeypatch.setattr(coach, "KaggleProvider", forbid_provider)
    monkeypatch.setattr(interview_coach, "analyze_media", analyze_locally)
    response = await client.post(
        "/interview-coach/analyze-media",
        files={"file": ("sample.wav", b"synthetic audio", "audio/wav")},
        data={} if choice is None else {"use_kaggle": choice},
    )
    assert response.status_code == 200


async def test_api_media_analysis_and_retake_progress(
    client: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. Ephemeral WAV upload -> extracts duration & volume without keeping files on disk.
    # Without the optional [coach] extra, as CI runs: no Whisper download in a test.
    local = coach_media.capabilities()
    monkeypatch.setattr(
        coach_media,
        "capabilities",
        lambda: local.model_copy(update={"faster_whisper": False, "mediapipe": False}),
    )
    buf = io.BytesIO()
    sr = 16000
    samples = (np.sin(np.linspace(0, 80, sr * 2)) * 6000).astype(np.int16)
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(samples.tobytes())

    media_res = await client.post(
        "/interview-coach/analyze-media",
        files={"file": ("answer.wav", buf.getvalue(), "audio/wav")},
    )
    assert media_res.status_code == 200, media_res.text
    media_body = media_res.json()
    assert media_body["metrics"]["duration_sec"] == pytest.approx(2.0, abs=0.1)
    assert media_body["metrics"]["volume"] == "ok"

    # 2. First attempt (SILVER, higher um rate) followed by retake (GOLD, lower um rate).
    replies = [
        _sample_llm_report_json(
            grade="SILVER",
            optimized_answer="I built a Python pipeline that improved query speed.",
        ),
        _sample_llm_report_json(
            grade="GOLD",
            optimized_answer="I built and shipped a Python pipeline that improved query speed.",
        ),
    ]
    scripted = ScriptedProvider(replies)
    monkeypatch.setattr("packages.interview.coach.coach_provider", lambda: scripted)

    first = await client.post(
        "/interview-coach/review",
        json={
            "question": "Tell me about a data pipeline you built.",
            "question_type": "technical",
            "use_kaggle": True,
            "target_role": "Data Engineer",
            "transcript": (
                "Um I built a Python pipeline and uh it improved query speed um significantly "
                "for our analytics team across daily reporting runs."
            ),
            "metrics": {"duration_sec": 75, "wpm": 112},
        },
    )
    assert first.status_code == 200, first.text
    first_data = first.json()
    assert first_data["grade"] == "SILVER"
    assert first_data["mode"] == "kaggle_qwen4_35b"
    assert len(first_data["report"]["categories"]) == 14

    second = await client.post(
        "/interview-coach/review",
        json={
            "question": "Tell me about a data pipeline you built.",
            "question_type": "technical",
            "use_kaggle": True,
            "target_role": "Data Engineer",
            "transcript": (
                "I built, automated, and shipped a Python pipeline that improved query speed "
                "and delivered reliable daily analytics for our team."
            ),
            "metrics": {"duration_sec": 85, "wpm": 142},
        },
    )
    assert second.status_code == 200, second.text
    second_data = second.json()
    assert second_data["grade"] == "GOLD"
    progress_by_id = {p["id"]: p for p in second_data["report"]["progress"]}
    assert progress_by_id["grade"]["direction"] == "improved"
    assert progress_by_id["um_counter"]["direction"] == "improved"
    assert progress_by_id["pace_of_speech"]["direction"] == "improved"

    listed = await client.get("/interview-coach/attempts")
    assert listed.status_code == 200
    assert len(listed.json()) == 2
    assert len(scripted.calls) == 2


async def test_remote_retake_prompt_excludes_words_from_local_attempt(
    client: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    local_word = "ARCHITECTED"
    question = "Describe a pipeline you tested."
    local = await client.post(
        "/interview-coach/review",
        json={
            "question": question,
            "transcript": f"I {local_word} the reporting pipeline and verified the daily results.",
            "words": [{"w": local_word, "start": 0.1, "end": 0.6}],
            "metrics": {"wpm": 101},
        },
    )
    assert local.status_code == 200
    assert local.json()["mode"] == "offline_metrics"
    assert local_word in local.json()["metrics"]["power_words"]

    remote_text = "I tested the new reporting pipeline and verified that the daily totals matched."
    scripted = ScriptedProvider([_sample_llm_report_json(optimized_answer=remote_text)])
    monkeypatch.setattr(coach, "coach_provider", lambda: scripted)
    remote = await client.post(
        "/interview-coach/review",
        json={"question": question, "transcript": remote_text, "use_kaggle": True},
    )
    assert remote.status_code == 200
    assert remote.json()["mode"] == "kaggle_qwen4_35b"
    [(_, prompt)] = scripted.calls
    payload = json.loads(prompt)
    assert payload["transcript"] == remote_text
    assert local_word not in prompt
    previous = payload["previous_attempt"]["metrics"]
    assert previous["power_words"] == len(local.json()["metrics"]["power_words"])
    assert previous["wpm"] == 101


async def test_prompt_excludes_words_absent_from_transcript() -> None:
    """Server-side guard: prompt payload never forwards words not in the given transcript."""
    stale_word = "LocalRecordingJuniper"
    stale_metric_word = "SecretMetricToken"
    stale_prior_word = "PriorNegativeBlame"
    transcript = "I'm testing a real-time application pipeline."

    body = CoachInput(
        question="Walk through a pipeline you tested.",
        question_type="technical",
        transcript=transcript,
        words=[
            WordTiming(w="I'm", start=0.0, end=0.2),
            WordTiming(w=stale_word, start=0.2, end=0.8),
            WordTiming(w=f"pipeline {stale_word}", start=0.8, end=1.1),
            WordTiming(w="cat", start=1.1, end=1.3),  # substring of 'application', not a word
            WordTiming(w="real-time", start=1.3, end=1.8),
            WordTiming(w="pipeline.", start=1.8, end=2.2),
        ],
        metrics=CoachMetricsInput(
            power_words=[stale_metric_word, "testing"],
            negative_words=[stale_prior_word],
        ),
        previous_attempt=PreviousAttemptInput(
            grade="SILVER",
            metrics={
                "wpm": 128,
                "power_words": [stale_word, "built"],
                "negative_words": [stale_prior_word],
                "untrusted_note": stale_word,
            },
        ),
    )
    provider = ScriptedProvider([_sample_llm_report_json(optimized_answer=transcript)])
    outcome = await coach.evaluate_answer(body, use_kaggle=True, provider=provider)
    assert outcome.mode == "kaggle_qwen4_35b"
    [(_, prompt)] = provider.calls
    assert stale_word not in prompt
    assert stale_metric_word not in prompt
    assert stale_prior_word not in prompt

    payload = json.loads(prompt)
    assert [item["w"] for item in payload["words"]] == ["I'm", "real-time", "pipeline."]
    assert payload["metrics"]["power_words"] == ["testing"]
    assert payload["metrics"]["negative_words"] == []
    assert payload["previous_attempt"]["metrics"] == {
        "wpm": 128,
        "power_words": 2,
        "negative_words": 1,
    }

    # When every timed word belongs to a different transcript, omit `words` completely.
    all_stale = CoachInput(
        question="Walk through a pipeline you tested.",
        transcript="I tested a revised reporting pipeline.",
        words=[WordTiming(w=stale_word, start=0.0, end=0.8)],
    )
    stale_payload = coach.build_prompt_payload(all_stale, coach_metrics.compute_signals(all_stale))
    assert "words" not in stale_payload
    assert stale_word not in json.dumps(stale_payload)


async def test_a_provider_error_never_reaches_the_coach_response() -> None:
    """Review 195: an exception's text can carry the provider's reply."""
    sentinel = "RECRUITER-SENTINEL-4471 echoed model output"

    class Failing(ScriptedProvider):
        async def complete(self, system: str, user: str, **_: object) -> str:
            raise LLMError(sentinel)

    body = CoachInput(
        question="Tell me about yourself.",
        question_type="intro",
        target_role="Backend Engineer",
        transcript="I built a Python data service.",
        words=[WordTiming(w="I", start=0.0, end=0.2)],
        metrics=CoachMetricsInput(wpm=133.0, volume="ok"),
    )
    outcome = await coach.evaluate_answer(body, use_kaggle=True, provider=Failing([]))
    assert outcome.mode == "offline_metrics"
    assert outcome.kaggle_notice and sentinel not in outcome.kaggle_notice
    assert sentinel not in outcome.report.model_dump_json()


async def test_api_refuses_a_protected_question_before_any_provider(
    client: Any, monkeypatch
) -> None:
    """§2.2: a salary question chat refuses is not sent to Coach's model either."""

    def forbid_provider(*_args, **_kwargs):
        pytest.fail("A §2.2 question must be refused before a provider is built")

    monkeypatch.setattr(coach, "coach_provider", forbid_provider)
    response = await client.post(
        "/interview-coach/review",
        json={
            "question": "What salary should I ask for?",
            "transcript": "I would aim for the middle of the posted band.",
            "use_kaggle": True,
        },
    )

    assert response.status_code == 200
    assert response.json()["mode"] == "offline_metrics"
    assert response.json()["model"] is None
    assert "§2.2" in response.json()["kaggle_notice"]


SPONSORSHIP_WORDS = ["I", "would", "need", "sponsorship", "for", "an", "H-1B", "visa"]


@pytest.mark.parametrize(
    ("question", "transcript", "words"),
    [
        ("What salary should I ask for?", "I would aim for the posted band.", []),
        ("Tell me about yourself.", "My salary expectation is 150k base.", []),
        # As an interviewer asks: no "I" or "my" for chat's rule to read.
        ("What salary do you expect?", "The middle of the band.", []),
        ("How much are you looking to make?", "The middle of the band.", []),
        ("What are your pay requirements?", "The middle of the band.", []),
        ("What are you hoping to earn?", "The middle of the band.", []),
        ("What is your current base?", "The middle of the band.", []),
        ("What range are you targeting?", "The middle of the band.", []),
        ("Do you need visa sponsorship?", "Yes.", []),
        ("Are you authorized to work in the US?", "Yes.", []),
        ("Walk me through your employment dates.", "Three years in all.", []),
        ("Tell me about yourself.", "I'm looking for around 150 thousand a year.", []),
        # Normalised: no transcript field, only the words it is built from.
        (
            "Tell me about yourself.",
            "",
            [
                WordTiming(w=w, start=i * 0.4, end=i * 0.4 + 0.3)
                for i, w in enumerate(SPONSORSHIP_WORDS)
            ],
        ),
    ],
)
async def test_a_protected_question_or_answer_never_reaches_the_provider(
    question: str, transcript: str, words: list[WordTiming]
) -> None:
    provider = ScriptedProvider([_sample_llm_report_json()])
    body = CoachInput(question=question, transcript=transcript, words=words)

    outcome = await coach.evaluate_answer(body, use_kaggle=True, provider=provider)

    assert provider.calls == []
    assert outcome.mode == "offline_metrics"
    assert outcome.kaggle_notice is not None and "§2.2" in outcome.kaggle_notice


@pytest.mark.parametrize(
    ("question", "transcript"),
    [
        ("Tell me about a hard project.", "I cut the nightly load from two hours to ten minutes."),
        ("How would you design a payroll system?", "I would split out a ledger and a queue."),
        ("How do you pay attention to detail?", "I read every diff twice."),
        ("How would you build a payment service?", "I would make each charge idempotent."),
        ("How did you earn their trust?", "I shipped the small fixes first."),
        ("How much testing did you do?", "At my last internship I tested each step."),
        ("What range of tools have you used?", "Mostly Python and Postgres."),
    ],
)
async def test_an_ordinary_answer_still_reaches_the_provider(
    question: str, transcript: str
) -> None:
    provider = ScriptedProvider([_sample_llm_report_json()])

    await coach.evaluate_answer(
        CoachInput(question=question, transcript=transcript), use_kaggle=True, provider=provider
    )

    assert provider.calls

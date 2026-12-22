"""Kaggle calls are timed like Ollama calls (wave 6 contract A).

Counts and durations only. Time to first token is measured from the request
to the first streamed chunk; a reply that was not streamed records it as
unknown, never as the whole duration.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from packages.llm import kaggle, kaggle_choice, timing
from packages.llm.provider import LLMError

MODEL = kaggle.QWEN38_MODEL
SERVER = "https://kkb-production.jupyter-proxy.kaggle.net/k/123/synthetic-credential/proxy"
KERNEL = "00000000-0000-4000-8000-000000000001"
PROMPT = "synthetic private prompt about a candidate"
ANSWER = "synthetic private answer"


def test_a_streamed_reply_measures_first_token_and_answer_rate() -> None:
    kept = timing.from_kaggle(
        {"prompt_tokens": 300, "completion_tokens": 50},
        started=10.0,
        first_token_at=10.4,
        finished=12.4,
        model=MODEL,
        user=PROMPT,
        context_limit=16384,
    )

    assert kept.provider == "kaggle"
    assert kept.prompt_tokens == 300
    assert kept.answer_tokens == 50
    assert kept.first_token_ms == pytest.approx(400.0)
    assert kept.before_first_token_ms == pytest.approx(400.0)
    assert kept.answer_ms == pytest.approx(2000.0)
    assert kept.total_ms == pytest.approx(2400.0)
    assert kept.answer_tokens_per_second == pytest.approx(25.0)
    assert kept.context_limit == 16384


def test_a_reply_that_was_not_streamed_has_no_first_token_time() -> None:
    kept = timing.from_kaggle(
        {"prompt_tokens": 300, "completion_tokens": 50},
        started=10.0,
        first_token_at=None,
        finished=12.0,
        model=MODEL,
        user=PROMPT,
        context_limit=16384,
    )

    assert kept.first_token_ms is None
    assert kept.before_first_token_ms is None
    assert kept.total_ms == pytest.approx(2000.0)
    # The whole duration includes reading the prompt and the network: not a rate.
    assert kept.answer_ms is None
    assert kept.answer_tokens_per_second is None


def test_an_unstreamed_reply_uses_the_kernels_own_generation_time() -> None:
    kept = timing.from_kaggle(
        {"prompt_tokens": 300, "completion_tokens": 50, "generation_ms": 1000},
        started=10.0,
        first_token_at=None,
        finished=12.0,
        model=MODEL,
        user=PROMPT,
        context_limit=16384,
    )

    assert kept.first_token_ms is None
    assert kept.answer_tokens_per_second == pytest.approx(50.0)


def test_a_full_kaggle_context_is_flagged() -> None:
    kept = timing.from_kaggle(
        {"prompt_tokens": 4000, "completion_tokens": 96},
        started=0.0,
        first_token_at=None,
        finished=1.0,
        model=kaggle.MODEL,
        user=PROMPT,
        context_limit=4096,
    )
    assert kept.context_full is True


def test_older_timing_lines_without_first_token_still_read(tmp_path: Path) -> None:
    line: dict[str, Any] = {
        "at": "2026-12-01T00:00:00+00:00",
        "provider": "ollama",
        "model": "m",
        "user_sha256": "0" * 64,
        "prompt_tokens": 1,
        "answer_tokens": 1,
        "load_ms": None,
        "prompt_ms": 1.0,
        "answer_ms": 1.0,
        "total_ms": 2.0,
        "context_limit": None,
    }
    kept = timing.CallTiming(**line)
    assert kept.first_token_ms is None
    assert kept.before_first_token_ms == pytest.approx(1.0)


# --- the provider -----------------------------------------------------------


@pytest.fixture
def provider(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> kaggle.KaggleProvider:
    kaggle_choice.save_choice(MODEL)
    path = tmp_path / "connection.json"
    path.write_text(json.dumps({"server_url": SERVER, "kernel_id": KERNEL}))
    path.chmod(0o600)
    monkeypatch.setattr(kaggle, "record", lambda *_args, **_kwargs: None)
    return kaggle.KaggleProvider(connection_file=path)


def _kernel(
    provider: kaggle.KaggleProvider, monkeypatch: pytest.MonkeyPatch, reply: dict[str, Any]
) -> None:
    async def exchange(expression: str, *, timeout: float) -> dict[str, Any]:
        if expression == kaggle.HEALTH_EXPRESSION:
            return {
                "state": "ready",
                "model": MODEL,
                "helper": "jobrunner_qwen38_complete",
                "protocol": 1,
                "context_tokens": kaggle.CONTEXT_TOKENS[MODEL],
                "gpu_count": 2,
                "thinking": False,
                "model_sha256": kaggle.QWEN38_SHA256,
            }
        return reply

    monkeypatch.setattr(provider, "_exchange", exchange)


async def test_every_kaggle_reply_is_noted(
    provider: kaggle.KaggleProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    _kernel(
        provider,
        monkeypatch,
        {
            "status": "ok",
            "model": MODEL,
            "text": ANSWER,
            "prompt_tokens": 120,
            "completion_tokens": 30,
        },
    )

    assert await provider.complete("system", PROMPT) == ANSWER

    [kept] = timing.read_timings()
    assert kept.provider == "kaggle"
    assert kept.model == MODEL
    assert kept.prompt_tokens == 120
    assert kept.answer_tokens == 30
    assert kept.first_token_ms is None
    assert kept.total_ms is not None and kept.total_ms >= 0
    assert kept.context_limit == kaggle.CONTEXT_TOKENS[MODEL]
    written = timing.timings_path().read_text(encoding="utf-8")
    assert PROMPT not in written and ANSWER not in written


async def test_a_failed_timing_write_never_fails_the_call(
    provider: kaggle.KaggleProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    _kernel(provider, monkeypatch, {"status": "ok", "model": MODEL, "text": ANSWER})

    def refuse(_kept: timing.CallTiming) -> None:
        raise OSError("disk full at /private/path")

    monkeypatch.setattr(timing, "_append", refuse)

    assert await provider.complete("system", PROMPT) == ANSWER
    assert timing.read_timings() == []


async def test_a_refused_reply_is_not_noted(
    provider: kaggle.KaggleProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    _kernel(provider, monkeypatch, {"status": "busy", "model": MODEL})

    with pytest.raises(LLMError):
        await provider.complete("system", PROMPT)
    assert timing.read_timings() == []

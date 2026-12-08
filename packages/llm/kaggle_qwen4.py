"""Cells that stage, start and stop Qwen4 35B-A3B in the Kaggle kernel, and release 27B.

Each cell sends `scripts/kaggle_qwen4_runtime.py` from this checkout as text
and runs it in a namespace of its own, so none of its names can replace the
27B helper's. Nothing is downloaded from the repository at run time: the model
and llama.cpp come from their publishers and are checked against the SHA-256
pins in the runtime.
"""

from __future__ import annotations

from pathlib import Path

from scripts.kaggle_qwen4_runtime import KNOWN_FAILURES as KNOWN_FAILURES
from scripts.kaggle_qwen4_runtime import MODEL_BUSY as MODEL_BUSY

RUNTIME_FILE = Path(__file__).resolve().parents[2] / "scripts" / "kaggle_qwen4_runtime.py"


def _cell(call: str) -> str:
    source = RUNTIME_FILE.read_text(encoding="utf-8")
    return (
        "_jobrunner4 = {'__name__': 'jobrunner_qwen4_runtime'}\n"
        f"exec(compile({source!r}, 'jobrunner_qwen4_runtime', 'exec'), _jobrunner4)\n"
        "try:\n"
        f"    {call}\n"
        "finally:\n"
        "    del _jobrunner4\n"
    )


def fetch_cell() -> str:
    """Download and check both model files and llama.cpp; no model is touched."""
    return _cell("_jobrunner4['fetch_all']()")


def release_27b_cell() -> str:
    """Close an idle 27B and confirm its GPU memory came back."""
    return _cell("_jobrunner4['release_27b'](globals())")


def release_qwen4_cell() -> str:
    """Stop an idle Qwen4 server and drop its helper."""
    return _cell("_jobrunner4['release_qwen4'](globals())")


def start_cell(context: int | None = None) -> str:
    """Serve Qwen4 at the provider's context and record its identity for the helper."""
    from packages.llm.kaggle import CONTEXT_TOKENS, QWEN4_MODEL

    tokens = int(context or CONTEXT_TOKENS[QWEN4_MODEL])
    return _cell(f"jobrunner4_identity = _jobrunner4['start'](globals(), {tokens})")

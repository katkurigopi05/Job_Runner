"""Local speech for Any Job and verified setup for its voice models."""

from __future__ import annotations

import asyncio
import hashlib
import io
import sys
import urllib.request
import wave
from collections.abc import Callable
from dataclasses import dataclass
from importlib import import_module
from importlib.util import find_spec
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock
from typing import Protocol, cast

import numpy as np
from numpy.typing import NDArray

from packages.core.config import get_settings

DEFAULT_VOICE = "af_heart"
SPEED = 0.92
LANG = "en-us"
_SETUP = "Run make interview-voices to set up local speech."


@dataclass(frozen=True)
class Voice:
    name: str
    about: str


#: The owner's choice, 2026-12-27: five American women and five American men, by the
#: grade Kokoro's makers give each voice. Ties went to the voice understood best.
VOICES = {
    "af_heart": Voice("Heart", "woman"),
    "af_bella": Voice("Bella", "woman"),
    "af_nicole": Voice("Nicole", "woman, speaks slowly"),
    "af_sarah": Voice("Sarah", "woman"),
    "af_aoede": Voice("Aoede", "woman"),
    "am_michael": Voice("Michael", "man"),
    "am_fenrir": Voice("Fenrir", "man"),
    "am_puck": Voice("Puck", "man"),
    "am_echo": Voice("Echo", "man"),
    "am_liam": Voice("Liam", "man"),
}

_MODEL = "model_q8.onnx"
_VOICES = "voices.bin"
_ASSETS = (
    (
        _MODEL,
        "https://huggingface.co/onnx-community/Kokoro-82M-v1.0-ONNX/resolve/"
        "1939ad2a8e416c0acfeecc08a694d14ef25f2231/onnx/model_quantized.onnx",
        "fbae9257e1e05ffc727e951ef9b9c98418e6d79f1c9b6b13bd59f5c9028a1478",
    ),
    (
        _VOICES,
        "https://github.com/thewh1teagle/kokoro-onnx/releases/download/"
        "model-files-v1.0/voices-v1.0.bin",
        "bca610b8308e8d99f32e6fe4197e7ec01679264efed0cac9140fe9c29f1fbf7d",
    ),
)


_MOONSHINE_URL = "https://download.moonshine.ai/model/small-streaming-en/quantized_26_11_02/"
_MOONSHINE_FILES = (
    ("adapter.ort", "100d4806a3ba19b739fa9ae5c952e4d5267983090eea4a085e08d3e0bfd6875b"),
    ("cross_kv.ort", "aa0ed033b7065ef744c36dce00228c708b43f2f2410e8ec782a960105c8595f7"),
    ("decoder_kv.ort", "e4fae3869851b861177b5e1619c77ec9262365b2747ec322298d11753e88b38d"),
    ("encoder.ort", "f61486dc7b017cee99196366dcc977a173f45f2f387b0b7977695d0f0565d234"),
    ("frontend.model.ort", "4a8d5ef7e99a5e3011dbf09ffac4176056587f2aec20f885d606b9f55fbed408"),
    ("frontend.weights.ort", "5379f3dfebe849c6cbacf84f0aa7441956f9572efe1720d44aa267e7dff93056"),
    ("streaming_config.json", "26f02b6afb22d60871a5efd85c3d38e569cc0ddb6c5eb6e93d3260152ae8a47a"),
    ("tokenizer.bin", "6884b35fd6377d4c4d32336a0bc152f36b64d1e45b6503683cdc238250a8472d"),
)


def moonshine_model_dir() -> Path:
    return Path(get_settings().storage_root) / "models" / "moonshine"


def hearing_unavailable_detail() -> str | None:
    if find_spec("moonshine_voice") is None:
        return f"The Moonshine package is missing. {_SETUP}"
    root = moonshine_model_dir()
    if any(not (root / name).is_file() for name, _ in _MOONSHINE_FILES):
        return f"The Moonshine model files are missing. {_SETUP}"
    return None


class SpeechUnavailable(RuntimeError):
    pass


class _Engine(Protocol):
    def create(
        self, text: str, *, voice: str, speed: float, lang: str
    ) -> tuple[NDArray[np.float32], int]: ...


#: Quieter than this is the silence before a voice begins.
_FIRST_SOUND = 0.005
_lock = Lock()
#: Held on the event loop, so a clause can be dropped before it takes a thread.
_in_turn = asyncio.Lock()
_engine: _Engine | None = None


def _model_dir() -> Path:
    return Path(get_settings().storage_root) / "models" / "kokoro"


def unavailable_detail() -> str | None:
    if find_spec("kokoro_onnx") is None:
        return f"The Kokoro package is missing. {_SETUP}"
    root = _model_dir()
    if any(not (root / name).is_file() for name, _, _ in _ASSETS):
        return f"The Kokoro model files are missing. {_SETUP}"
    return None


def _load_engine() -> _Engine:
    kokoro = import_module("kokoro_onnx")

    root = _model_dir()
    return cast(_Engine, kokoro.Kokoro(str(root / _MODEL), str(root / _VOICES)))


def _get_engine() -> _Engine:
    """Call with the speech lock held."""
    global _engine
    if _engine is None:
        detail = unavailable_detail()
        if detail is not None:
            raise SpeechUnavailable(detail)
        try:
            _engine = _load_engine()
        except Exception:
            raise SpeechUnavailable(f"Kokoro could not load. {_SETUP}") from None
    return _engine


def warm() -> None:
    with _lock:
        try:
            _get_engine()
        except SpeechUnavailable:
            return  # The next speech request can report the setup error.


def _from_first_sound(samples: NDArray[np.float32], rate: int) -> NDArray[np.float32]:
    """Without the silence Kokoro begins with, less 10 ms so a soft first sound is whole."""
    loud = np.flatnonzero(np.abs(samples) > _FIRST_SOUND)
    return samples[max(0, int(loud[0]) - rate // 100) :] if loud.size else samples


def render(text: str, voice: str) -> bytes:
    with _lock:
        engine = _get_engine()
        try:
            samples, rate = engine.create(text, voice=voice, speed=SPEED, lang=LANG)
        except Exception:
            raise SpeechUnavailable("Kokoro could not generate speech.") from None
        if rate != 24_000:
            raise SpeechUnavailable("Kokoro returned an unexpected sample rate.")
        pcm = np.clip(_from_first_sound(samples, rate) * 32_768, -32_768, 32_767).astype("<i2")
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav:
        wav.setparams((1, 2, rate, 0, "NONE", "not compressed"))
        wav.writeframes(pcm.tobytes())
    return buffer.getvalue()


async def render_in_turn(text: str, voice: str, is_gone: Callable[[], bool]) -> bytes | None:
    """Speak this after the clauses asked for before it, or None if nobody waits by then.

    A reply the candidate talked over leaves its opening words waiting here. Making
    them anyway kept the next reply's words waiting for most of a second.
    """
    async with _in_turn:
        return None if is_gone() else await asyncio.to_thread(render, text, voice)


def _download(path: Path, url: str, sha256: str) -> None:
    if path.is_file():
        with path.open("rb") as existing:
            if hashlib.file_digest(existing, "sha256").hexdigest() == sha256:
                print(f"Verified {path}")
                return

    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, prefix=f".{path.name}.", delete=False) as partial:
        temp_path = Path(partial.name)
        try:
            digest = hashlib.sha256()
            # The model host refuses urllib's unnamed default.
            request = urllib.request.Request(url, headers={"User-Agent": "jobrunner-setup"})
            with urllib.request.urlopen(request, timeout=60) as response:
                while chunk := response.read(1024 * 1024):
                    digest.update(chunk)
                    partial.write(chunk)
            if digest.hexdigest() != sha256:
                raise ValueError(f"SHA-256 mismatch for {path.name}")
            partial.close()
            temp_path.replace(path)
        finally:
            temp_path.unlink(missing_ok=True)
    print(f"Downloaded and verified {path}")


def main() -> int:
    root = _model_dir()
    try:
        for name, url, sha256 in _ASSETS:
            _download(root / name, url, sha256)
        root = moonshine_model_dir()
        for name, sha256 in _MOONSHINE_FILES:
            _download(root / name, _MOONSHINE_URL + name, sha256)
    except (OSError, ValueError) as exc:
        print(f"Interview voice setup failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

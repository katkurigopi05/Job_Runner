"""Local Kokoro speech for the Any Job interviewer."""

from __future__ import annotations

import hashlib
import io
import sys
import urllib.request
import wave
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


class SpeechUnavailable(RuntimeError):
    pass


class _Engine(Protocol):
    def create(
        self, text: str, *, voice: str, speed: float, lang: str
    ) -> tuple[NDArray[np.float32], int]: ...


_lock = Lock()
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


def render(text: str, voice: str) -> bytes:
    with _lock:
        engine = _get_engine()
        try:
            samples, rate = engine.create(text, voice=voice, speed=SPEED, lang=LANG)
        except Exception:
            raise SpeechUnavailable("Kokoro could not generate speech.") from None
        if rate != 24_000:
            raise SpeechUnavailable("Kokoro returned an unexpected sample rate.")
        pcm = np.clip(samples * 32_768, -32_768, 32_767).astype("<i2")
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav:
        wav.setparams((1, 2, rate, 0, "NONE", "not compressed"))
        wav.writeframes(pcm.tobytes())
    return buffer.getvalue()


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
            with urllib.request.urlopen(url, timeout=60) as response:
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
    except (OSError, ValueError) as exc:
        print(f"Kokoro setup failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

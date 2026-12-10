"""The interview coach hears a recording on this machine only.

Owner, 2026-12-09: transcribe the dashboard's recorder locally rather than
through the browser. The browser's own speech recognition (Web Speech) streams
the microphone to a cloud service while it listens (Chrome: Google's), so the
recorder no longer starts it; faster-whisper transcribes the recording on this
machine after it stops. Eye contact comes from MediaPipe's FaceLandmarker,
whose model file is fetched once and checked against a pinned hash.
"""

from __future__ import annotations

import hashlib
import importlib.machinery
import sys
import types
import wave
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from packages.interview import coach_media

WEB_SRC = Path(__file__).resolve().parent.parent / "apps" / "web" / "src"


def test_the_dashboard_starts_no_browser_speech_recognition():
    sources = [*WEB_SRC.rglob("*.ts"), *WEB_SRC.rglob("*.tsx")]
    assert sources
    for path in sources:
        text = path.read_text(encoding="utf-8")
        assert "SpeechRecognition" not in text, f"{path} streams audio to a speech service"


def _face(nose_x: float, iris_x: float) -> list[SimpleNamespace]:
    points = [SimpleNamespace(x=0.5) for _ in range(478)]
    points[234].x, points[454].x, points[1].x = 0.3, 0.7, nose_x
    points[33].x, points[133].x, points[468].x = 0.35, 0.45, iris_x
    return points


def test_eye_contact_is_the_share_of_frames_facing_the_camera():
    facing = _face(nose_x=0.5, iris_x=0.40)
    turned = _face(nose_x=0.65, iris_x=0.40)
    glancing = _face(nose_x=0.5, iris_x=0.355)
    assert coach_media.eye_contact_pct([facing, facing]) == 100.0
    assert coach_media.eye_contact_pct([facing, turned]) == 50.0
    assert coach_media.eye_contact_pct([facing, glancing, turned]) == 33.3
    assert coach_media.eye_contact_pct([]) is None


class _Response:
    def __init__(self, data: bytes) -> None:
        self._data = data

    def __enter__(self) -> _Response:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def read(self, limit: int = -1) -> bytes:
        return self._data if limit < 0 else self._data[:limit]


def _serve(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, data: bytes) -> list[str]:
    fetched: list[str] = []

    def urlopen(url: str, timeout: float) -> _Response:
        fetched.append(url)
        return _Response(data)

    monkeypatch.setattr(coach_media.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(coach_media, "face_landmarker_path", lambda: tmp_path / "face.task")
    return fetched


def test_the_face_model_is_fetched_once_and_must_match_its_hash(monkeypatch, tmp_path):
    model = b"pinned model bytes"
    monkeypatch.setattr(coach_media, "FACE_LANDMARKER_SHA256", hashlib.sha256(model).hexdigest())
    fetched = _serve(monkeypatch, tmp_path, model)

    assert coach_media.face_landmarker_model() == tmp_path / "face.task"
    assert coach_media.face_landmarker_model() == tmp_path / "face.task"
    assert fetched == [coach_media.FACE_LANDMARKER_URL], "downloaded once, then read from storage"
    assert (tmp_path / "face.task").read_bytes() == model


def test_a_face_model_that_does_not_match_is_not_kept(monkeypatch, tmp_path):
    monkeypatch.setattr(coach_media, "FACE_LANDMARKER_SHA256", "0" * 64)
    _serve(monkeypatch, tmp_path, b"something else")

    assert coach_media.face_landmarker_model() is None
    assert not (tmp_path / "face.task").exists()


def test_whisper_is_loaded_once_per_process(monkeypatch):
    built: list[tuple[str, str, str]] = []

    class WhisperModel:
        def __init__(self, name: str, *, device: str, compute_type: str) -> None:
            built.append((name, device, compute_type))

    monkeypatch.setitem(
        sys.modules, "faster_whisper", types.SimpleNamespace(WhisperModel=WhisperModel)
    )
    coach_media._whisper_model.cache_clear()
    try:
        assert coach_media._whisper_model() is coach_media._whisper_model()
    finally:
        coach_media._whisper_model.cache_clear()
    assert built == [("base.en", "cpu", "int8")], "on this machine's CPU, once"


def _wav(path: Path, *, rate: int, channels: int) -> Path:
    with wave.open(str(path), "wb") as out:
        out.setnchannels(channels)
        out.setsampwidth(2)
        out.setframerate(rate)
        out.writeframes((np.sin(np.linspace(0, 40, rate)) * 8000).astype(np.int16).tobytes())
    return path


def test_whisper_is_given_decoded_samples_not_a_file(monkeypatch, tmp_path):
    """faster-whisper 1.2.1 opens a file with PyAV, and PyAV 19 refuses it (2026-12-09)."""
    given: list[object] = []

    class Model:
        def transcribe(self, audio: object, **kwargs: object) -> tuple[list[object], None]:
            given.append(audio)
            return [], None

    stand_in = types.ModuleType("faster_whisper")
    stand_in.__spec__ = importlib.machinery.ModuleSpec("faster_whisper", None)
    monkeypatch.setitem(sys.modules, "faster_whisper", stand_in)
    monkeypatch.setattr(coach_media, "_whisper_model", Model)

    coach_media._transcribe_faster_whisper(_wav(tmp_path / "a.wav", rate=16000, channels=1))

    (audio,) = given
    assert isinstance(audio, np.ndarray) and audio.dtype == np.float32
    assert float(np.abs(audio).max()) <= 1.0


def test_only_16khz_mono_wav_is_read_as_samples(tmp_path):
    assert coach_media.wav_samples(_wav(tmp_path / "a.wav", rate=16000, channels=1)) is not None
    assert coach_media.wav_samples(_wav(tmp_path / "b.wav", rate=44100, channels=2)) is None

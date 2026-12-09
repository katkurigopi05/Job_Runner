"""Ephemeral local audio/video analysis for Interview Coach.

Extracts:
- Audio duration, RMS dBFS, and peak clipping (`volume`) via ffmpeg + wave + numpy.
- Video frame luminance balance (`lighting`) via ffmpeg + Pillow + numpy.
- Optional word-timestamped speech-to-text (`transcript`, `words`, `pauses`) when
  `faster-whisper` is installed (`pip install -e ".[coach]"`), on this machine's CPU.
  The dashboard's recorder has no other transcript: the browser's own speech
  recognition streams the microphone to a cloud service (Chrome: Google's), so it
  is not used (owner, 2026-12-09).
- Optional camera gaze percentage (`eye_contact_pct`) when `mediapipe` is installed,
  from MediaPipe's FaceLandmarker. Its model is downloaded once into
  `<storage_root>/models/mediapipe/` and checked against a pinned SHA-256.
  MediaPipe 1.x has no `solutions.face_mesh`, which this module used before.

Raw uploaded bytes live only inside an auto-deleted `TemporaryDirectory` and are
never persisted to disk.
"""

from __future__ import annotations

import asyncio
import functools
import hashlib
import importlib
import importlib.util
import math
import shutil
import subprocess
import tempfile
import urllib.request
import wave
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import numpy as np
import structlog
from PIL import Image
from pydantic import BaseModel, Field

from packages.core.config import get_settings
from packages.interview.coach_schema import (
    CoachMetricsInput,
    LightingLabel,
    PauseMetrics,
    VolumeLabel,
    WordTiming,
)

log = structlog.get_logger(__name__)

MAX_MEDIA_BYTES = 80 * 1024 * 1024  # 80 MiB cap for a single 1–3 minute practice recording
#: faster-whisper's English base model: CPU, int8. Downloaded once into the
#: Hugging Face cache on first use, then loaded once per process.
WHISPER_MODEL = "base.en"
#: MediaPipe's face landmarker (478 face and iris points), float16, version 1.
FACE_LANDMARKER_URL = (
    "https://storage.googleapis.com/mediapipe-models/face_landmarker/face_landmarker/"
    "float16/1/face_landmarker.task"
)
FACE_LANDMARKER_SHA256 = "64184e229b263107bc2b804c6625db1341ff2bb731874b0bcc2fe6544e0bc9ff"
FACE_LANDMARKER_MAX_BYTES = 16 * 1024 * 1024
#: Head turned away: the nose sits this far off the middle of the cheeks.
MAX_YAW_RATIO = 0.16
#: Iris inside the middle of the eye opening, as a share of its width.
IRIS_CENTERED = (0.28, 0.72)
WHISPER_DISFLUENCY_PROMPT = (
    "Um, uh, er, ah, like, you know, I mean, so, basically — verbatim interview answer "
    "keeping all ums, uhs, pauses, and filler words."
)


class MediaCapabilities(BaseModel):
    ffmpeg: bool
    faster_whisper: bool
    mediapipe: bool
    textstat: bool


class MediaAnalysisResult(BaseModel):
    transcript: str = ""
    words: list[WordTiming] = Field(default_factory=list)
    metrics: CoachMetricsInput = Field(default_factory=CoachMetricsInput)
    measured_signals: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


def capabilities() -> MediaCapabilities:
    return MediaCapabilities(
        ffmpeg=shutil.which("ffmpeg") is not None,
        faster_whisper=importlib.util.find_spec("faster_whisper") is not None,
        mediapipe=importlib.util.find_spec("mediapipe") is not None,
        textstat=importlib.util.find_spec("textstat") is not None,
    )


def analyze_pcm_samples(
    samples_int16: np.ndarray, sample_rate: int
) -> tuple[float, VolumeLabel, PauseMetrics | None]:
    """Compute duration, loudness/clipping label, and silence gaps from mono int16 PCM."""
    if samples_int16.size == 0 or sample_rate <= 0:
        return 0.0, "inaudible", None

    duration_sec = round(float(samples_int16.size) / float(sample_rate), 2)
    floats = samples_int16.astype(np.float32) / 32768.0
    peak_ratio = float(np.mean(np.abs(floats) >= 0.985))
    rms = float(np.sqrt(np.mean(np.square(floats))))
    dbfs = 20.0 * math.log10(max(rms, 1e-7))

    if rms < 0.0008 or dbfs < -62.0:
        volume: VolumeLabel = "inaudible"
    elif peak_ratio >= 0.004:
        volume = "clipping"
    elif dbfs < -40.0:
        volume = "too_quiet"
    elif dbfs > -7.0:
        volume = "too_loud"
    else:
        volume = "ok"

    # Measure silence gaps (>0.5s and >3.0s) between active speech windows (50ms frames).
    frame_len = max(1, sample_rate // 20)
    usable = (floats.size // frame_len) * frame_len
    pauses: PauseMetrics | None = None
    if usable >= frame_len * 10 and volume != "inaudible":
        frames = floats[:usable].reshape(-1, frame_len)
        frame_rms = np.sqrt(np.mean(np.square(frames), axis=1))
        noise_floor = float(np.percentile(frame_rms, 20))
        speech_thresh = max(0.006, noise_floor * 2.5, rms * 0.28)
        voiced = frame_rms >= speech_thresh
        voiced_idx = np.flatnonzero(voiced)
        if voiced_idx.size >= 2:
            interior = voiced[int(voiced_idx[0]) : int(voiced_idx[-1]) + 1]
            gaps: list[float] = []
            run = 0
            for flag in interior:
                if not bool(flag):
                    run += 1
                elif run > 0:
                    gaps.append(run * 0.05)
                    run = 0
            gt_3 = sum(1 for g in gaps if g > 3.0)
            gt_0_5 = sum(1 for g in gaps if g > 0.5)
            longest = round(max(gaps, default=0.0), 2)
            pauses = PauseMetrics(count_gt_3s=gt_3, longest_sec=longest, count_gt_0_5s=gt_0_5)

    return duration_sec, volume, pauses


def classify_frame_lighting(rgb_frames: list[np.ndarray]) -> LightingLabel | None:
    """Compare subject center-box luminance against outer background border."""
    if not rgb_frames:
        return None
    center_means: list[float] = []
    bg_means: list[float] = []
    for frame in rgb_frames:
        if frame.ndim != 3 or frame.shape[2] < 3:
            continue
        h, w, _ = frame.shape
        if h < 16 or w < 16:
            continue
        lum = (
            0.2126 * frame[:, :, 0].astype(np.float32)
            + 0.7152 * frame[:, :, 1].astype(np.float32)
            + 0.0722 * frame[:, :, 2].astype(np.float32)
        )
        y0, y1 = int(h * 0.25), int(h * 0.78)
        x0, x1 = int(w * 0.30), int(w * 0.70)
        center = lum[y0:y1, x0:x1]
        mask = np.ones((h, w), dtype=bool)
        mask[y0:y1, x0:x1] = False
        bg = lum[mask]
        if center.size > 0 and bg.size > 0:
            center_means.append(float(np.mean(center)))
            bg_means.append(float(np.mean(bg)))

    if not center_means:
        return None
    subj = float(np.mean(center_means))
    back = float(np.mean(bg_means))
    if subj < 48.0 and (back - subj) > 50.0:
        return "backlit"
    if subj < 45.0:
        return "too_dark"
    if subj > 225.0:
        return "overexposed"
    if (back - subj) > 65.0 and back > 175.0:
        return "backlit"
    return "ok"


def face_landmarker_path() -> Path:
    return Path(get_settings().storage_root) / "models" / "mediapipe" / "face_landmarker.task"


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def face_landmarker_model() -> Path | None:
    """The pinned face landmarker, downloaded into storage the first time; None if unavailable."""
    path = face_landmarker_path()
    if path.is_file() and _sha256(path.read_bytes()) == FACE_LANDMARKER_SHA256:
        return path
    try:
        with urllib.request.urlopen(FACE_LANDMARKER_URL, timeout=30) as response:
            data = response.read(FACE_LANDMARKER_MAX_BYTES + 1)
    except OSError as exc:
        log.warning("coach_face_model_unavailable", error=type(exc).__name__)
        return None
    if len(data) > FACE_LANDMARKER_MAX_BYTES or _sha256(data) != FACE_LANDMARKER_SHA256:
        log.warning("coach_face_model_rejected", bytes=len(data))
        return None
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_suffix(".part")
    partial.write_bytes(data)
    partial.replace(path)
    return path


def eye_contact_pct(faces: Sequence[Sequence[Any]]) -> float | None:
    """Share of frames whose face is square to the camera with the iris centred.

    `faces` holds one landmark list per frame that had a face, in MediaPipe's
    face-mesh numbering: nose tip 1, cheeks 234 and 454, left eye corners 33 and
    133, and the left iris centre 468 when the model gives iris points.
    """
    if not faces:
        return None
    looking = 0
    for lm in faces:
        left_x, right_x, nose_x = lm[234].x, lm[454].x, lm[1].x
        span = max(abs(right_x - left_x), 1e-4)
        yaw_ratio = abs((nose_x - left_x) / span - 0.5)
        iris_centered = True
        if len(lm) > 468:
            eye_span = max(abs(lm[133].x - lm[33].x), 1e-4)
            iris_pos = (lm[468].x - min(lm[33].x, lm[133].x)) / eye_span
            iris_centered = IRIS_CENTERED[0] <= iris_pos <= IRIS_CENTERED[1]
        if yaw_ratio <= MAX_YAW_RATIO and iris_centered:
            looking += 1
    return round(100.0 * looking / len(faces), 1)


def _estimate_eye_contact_mediapipe(rgb_frames: list[np.ndarray]) -> float | None:
    if not rgb_frames or importlib.util.find_spec("mediapipe") is None:
        return None
    model = face_landmarker_model()
    if model is None:
        return None
    try:
        mp = importlib.import_module("mediapipe")
        tasks = importlib.import_module("mediapipe.tasks.python")
        vision = importlib.import_module("mediapipe.tasks.python.vision")
        options = vision.FaceLandmarkerOptions(
            base_options=tasks.BaseOptions(model_asset_path=str(model)),
            running_mode=vision.RunningMode.IMAGE,
            num_faces=1,
        )
        faces: list[Sequence[Any]] = []
        with vision.FaceLandmarker.create_from_options(options) as landmarker:
            for frame in rgb_frames:
                image = mp.Image(image_format=mp.ImageFormat.SRGB, data=np.ascontiguousarray(frame))
                found = landmarker.detect(image).face_landmarks
                if found:
                    faces.append(found[0])
    except Exception as exc:  # a MediaPipe build that will not load leaves eye contact unmeasured
        log.warning("coach_eye_contact_failed", error=type(exc).__name__)
        return None
    return eye_contact_pct(faces)


@functools.lru_cache(maxsize=1)
def _whisper_model() -> Any:
    fw = importlib.import_module("faster_whisper")
    return fw.WhisperModel(WHISPER_MODEL, device="cpu", compute_type="int8")


def wav_samples(wav_path: Path) -> np.ndarray | None:
    """A 16 kHz mono 16-bit WAV as float32 in [-1, 1]; None for any other layout.

    Whisper takes these samples as they are. Given a file instead, faster-whisper
    1.2.1 decodes it with PyAV, and PyAV 19 refuses the arguments it passes
    (`metadata_errors`), so every transcription failed.
    """
    with wave.open(str(wav_path), "rb") as wf:
        if wf.getframerate() != 16000 or wf.getnchannels() != 1 or wf.getsampwidth() != 2:
            return None
        raw = wf.readframes(wf.getnframes())
    return np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0


def _transcribe_faster_whisper(wav_path: Path) -> tuple[str, list[WordTiming]]:
    if importlib.util.find_spec("faster_whisper") is None:
        return "", []
    samples = wav_samples(wav_path)
    segments, _ = _whisper_model().transcribe(
        samples if samples is not None else str(wav_path),
        word_timestamps=True,
        initial_prompt=WHISPER_DISFLUENCY_PROMPT,
    )
    parts: list[str] = []
    words: list[WordTiming] = []
    for seg in segments:
        if seg.text:
            parts.append(seg.text.strip())
        for w in getattr(seg, "words", None) or []:
            token = str(w.word or "").strip()
            if token:
                words.append(
                    WordTiming(
                        w=token,
                        start=round(max(0.0, float(w.start)), 2),
                        end=round(max(0.0, float(w.end)), 2),
                    )
                )
    return " ".join(parts).strip(), words


def _analyze_media_sync(payload: bytes, suffix: str) -> MediaAnalysisResult:
    caps = capabilities()
    notes: list[str] = []
    measured: list[str] = []
    transcript = ""
    words: list[WordTiming] = []
    duration_sec: float | None = None
    volume: VolumeLabel | None = None
    pauses: PauseMetrics | None = None
    lighting: LightingLabel | None = None
    eye_contact_pct: float | None = None

    with tempfile.TemporaryDirectory(prefix="jobrunner-coach-") as tmp:
        root = Path(tmp)
        src = root / f"input{suffix or '.bin'}"
        src.write_bytes(payload)

        # If already a standard uncompressed PCM WAV, we can parse even without ffmpeg.
        wav_path = root / "audio.wav"
        decoded_wav = False
        if caps.ffmpeg:
            proc = subprocess.run(
                [
                    "ffmpeg",
                    "-nostdin",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-y",
                    "-i",
                    str(src),
                    "-vn",
                    "-ac",
                    "1",
                    "-ar",
                    "16000",
                    "-sample_fmt",
                    "s16",
                    str(wav_path),
                ],
                capture_output=True,
                timeout=60,
                check=False,
            )
            decoded_wav = (
                proc.returncode == 0 and wav_path.exists() and wav_path.stat().st_size > 44
            )
        elif suffix.lower() == ".wav":
            wav_path = src
            decoded_wav = True
        else:
            notes.append("ffmpeg is not installed; raw media decoding was skipped.")

        if decoded_wav:
            try:
                with wave.open(str(wav_path), "rb") as wf:
                    rate = wf.getframerate()
                    channels = wf.getnchannels()
                    sampwidth = wf.getsampwidth()
                    raw = wf.readframes(wf.getnframes())
                if sampwidth == 2 and rate > 0:
                    pcm = np.frombuffer(raw, dtype=np.int16)
                    if channels > 1:
                        pcm = pcm.reshape(-1, channels)[:, 0]
                    duration_sec, volume, pauses = analyze_pcm_samples(pcm, rate)
                    measured.extend(["duration_sec", "volume"])
                    if pauses is not None:
                        measured.append("pauses")
            except wave.Error:
                notes.append("Could not parse decoded WAV audio stream.")

            if caps.faster_whisper:
                try:
                    transcript, words = _transcribe_faster_whisper(wav_path)
                    if transcript:
                        measured.append("transcript")
                    if words:
                        measured.append("words")
                except Exception as exc:
                    log.warning("coach_transcription_failed", error=type(exc).__name__)
                    notes.append(
                        "faster-whisper transcription failed; enter or edit transcript manually."
                    )
            else:
                notes.append(
                    'faster-whisper is not installed (pip install -e ".[coach]"), so nothing '
                    "transcribed the recording; paste or type the transcript."
                )

        if caps.ffmpeg:
            frames_dir = root / "frames"
            frames_dir.mkdir(exist_ok=True)
            subprocess.run(
                [
                    "ffmpeg",
                    "-nostdin",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-i",
                    str(src),
                    "-vf",
                    "fps=1,scale=320:-1",
                    "-frames:v",
                    "12",
                    str(frames_dir / "frame_%02d.jpg"),
                ],
                capture_output=True,
                timeout=45,
                check=False,
            )
            rgb_frames: list[np.ndarray] = []
            for img_path in sorted(frames_dir.glob("frame_*.jpg"))[:12]:
                with Image.open(img_path) as im:
                    rgb_frames.append(np.asarray(im.convert("RGB")))
            if rgb_frames:
                lighting = classify_frame_lighting(rgb_frames)
                if lighting is not None:
                    measured.append("lighting")
                eye_contact_pct = _estimate_eye_contact_mediapipe(rgb_frames)
                if eye_contact_pct is not None:
                    measured.append("eye_contact_pct")
                elif not caps.mediapipe:
                    notes.append(
                        "MediaPipe is not installed; eye_contact stays not_measured "
                        "unless supplied."
                    )
                else:
                    notes.append(
                        "Eye contact was not measured: no face was found in the video, or "
                        "MediaPipe's face model could not be loaded."
                    )

    metrics_kwargs: dict[str, Any] = {}
    if duration_sec is not None and duration_sec > 0:
        metrics_kwargs["duration_sec"] = duration_sec
    if volume is not None:
        metrics_kwargs["volume"] = volume
    if pauses is not None and not words:
        metrics_kwargs["pauses"] = pauses
    if lighting is not None:
        metrics_kwargs["lighting"] = lighting
    if eye_contact_pct is not None:
        metrics_kwargs["eye_contact_pct"] = eye_contact_pct

    return MediaAnalysisResult(
        transcript=transcript,
        words=words,
        metrics=CoachMetricsInput(**metrics_kwargs),
        measured_signals=measured,
        notes=notes,
    )


async def analyze_media(payload: bytes, filename: str | None = None) -> MediaAnalysisResult:
    """Analyze uploaded audio/video off the event loop and immediately discard temporary files."""
    if not payload:
        raise ValueError("Uploaded media file is empty.")
    if len(payload) > MAX_MEDIA_BYTES:
        raise ValueError("Media file exceeds the 80 MB limit.")
    suffix = Path(filename or "clip.webm").suffix[:12] or ".webm"
    return await asyncio.to_thread(_analyze_media_sync, payload, suffix)

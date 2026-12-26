"""Replay ten local say clips through Companion speech and hint generation on macOS.

Run from the worktree with PYTHONPATH=. .venv/bin/python scripts/bench_companion.py.
Requires the cached Systran/faster-whisper-base.en model, say and ffmpeg.
"""

from __future__ import annotations

import asyncio
import re
import resource
import subprocess
import tempfile
from pathlib import Path
from statistics import median
from time import perf_counter, process_time
from unittest.mock import patch
from uuid import uuid4

from apps.api.routers.interview_companion import ask
from packages.interview.companion import hearing
from packages.interview.companion.contracts import CompanionContext, QuestionAsk
from packages.interview.companion.records import Records
from packages.interview.companion.registry import Registry

MODEL = "base.en"
VOICE = "Samantha"
RATE = 16_000
CHUNK_BYTES = RATE  # half a second of signed 16-bit mono PCM
QUESTIONS = (
    "Can you tell me about a project that you are especially proud of?",
    "How do you find the cause of a problem that only happens in production?",
    "What steps do you take when you review a teammate's pull request?",
    "Tell me about a time when you improved the reliability of a system.",
    "How do you decide which tests to write for a new feature?",
    "Can you describe how you handled a difficult disagreement at work?",
    "How would you explain a technical trade-off to someone outside engineering?",
    "What do you do when two important deadlines fall on the same day?",
    "Tell me about a time when you received feedback that changed your approach.",
    "What questions would you like to ask us about the team?",
)


def make_clips() -> list[bytes]:
    with tempfile.TemporaryDirectory(prefix="companion-bench-") as folder:
        source = Path(folder) / "question.aiff"
        clips = []
        for question in QUESTIONS:
            subprocess.run(
                ["say", "-v", VOICE, "-r", "145", "-o", str(source), question], check=True
            )
            clips.append(
                subprocess.check_output(
                    [
                        "ffmpeg",
                        "-v",
                        "error",
                        "-i",
                        str(source),
                        "-ac",
                        "1",
                        "-ar",
                        str(RATE),
                        "-f",
                        "s16le",
                        "pipe:1",
                    ]
                )
            )
            source.unlink()
            if not clips[-1] or not clips[-1].strip(b"\x00"):
                raise SystemExit(
                    "macOS say produced no speech. Run from a local macOS login session."
                )
        return clips


def words(text: str) -> list[str]:
    return re.findall(r"[a-z]+(?:'[a-z]+)?", text.lower().replace("’", "'"))


def word_errors(reference: list[str], actual: list[str]) -> int:
    previous = list(range(len(actual) + 1))
    for index, expected in enumerate(reference, start=1):
        row = [index]
        for column, heard in enumerate(actual, start=1):
            row.append(
                min(row[-1] + 1, previous[column] + 1, previous[column - 1] + (heard != expected))
            )
        previous = row
    return previous[-1]


async def benchmark(clips: list[bytes]) -> None:
    registry = Registry()
    records = Records(
        context=CompanionContext(
            application_id=uuid4(), company="Benchmark", role="Engineer", resume="", items=()
        ),
        backing=(),
        beside=(),
        requirements=(),
        ask=(),
        protected=(),
    )
    starts: list[float] = []
    latencies: list[float] = []
    errors = total = missed = doubled = 0
    wall_start, cpu_start = perf_counter(), process_time()
    for question, pcm in zip(QUESTIONS, clips, strict=True):
        started = perf_counter()
        session = registry.start(records, "")
        listener = hearing.Hearing()
        await listener.load()
        starts.append(perf_counter() - started)

        utterance = uuid4()
        sample_start = perf_counter()
        heard = ""
        for seq, offset in enumerate(range(0, len(pcm), CHUNK_BYTES)):
            chunk = pcm[offset : offset + CHUNK_BYTES]
            available = sample_start + (offset + len(chunk)) / (RATE * 2)
            await asyncio.sleep(max(0, available - perf_counter()))
            part = await asyncio.to_thread(
                listener.transcriber.append, session.id, utterance, seq, chunk
            )
            heard = part.text
        # The known clip boundary substitutes for the browser's end-of-question decision.
        ended = sample_start + len(pcm) / (RATE * 2)
        if heard.strip():
            await ask(session.id, 1, QuestionAsk(text=heard, origin="audio"), registry)
            latencies.append(perf_counter() - ended)
        else:
            missed += 1
        await listener.discard(session.id, utterance)
        registry.drop(session.id)

        reference, actual = words(question), words(heard)
        total += len(reference)
        errors += word_errors(reference, actual)
        doubled += max(0, max(heard.count("?"), " ".join(actual).count(" ".join(reference))) - 1)

    elapsed = perf_counter() - wall_start
    cpu = process_time() - cpu_start
    peak_mib = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / (1024 * 1024)
    print(
        f"{len(clips)} questions, {total} reference words, {VOICE}, Systran/faster-whisper-{MODEL}"
    )
    print(
        f"First start {starts[0]:.3f} s, later starts median {median(starts[1:]) * 1000:.2f} ms"
        f" (slowest {max(starts[1:]) * 1000:.2f} ms)"
    )
    print(f"Word errors {errors}/{total} ({errors / total:.1%}), missed {missed}, extra {doubled}")
    if latencies:
        print(
            f"Clip end to hint, n={len(latencies)}, median {median(latencies):.3f} s,"
            f" slowest {max(latencies):.3f} s"
        )
    print(
        f"Replay {elapsed:.1f} s, CPU {cpu:.1f} s ({cpu / elapsed:.1%} of one core),"
        f" peak RSS {peak_mib:.1f} MiB"
    )


def main() -> None:
    # This process uses only the requested cached model. The Companion default stays as configured.
    hearing.speech.local_snapshot(MODEL)
    clips = make_clips()
    with patch.object(hearing, "SPEECH_MODEL", MODEL):
        asyncio.run(benchmark(clips))


if __name__ == "__main__":
    main()

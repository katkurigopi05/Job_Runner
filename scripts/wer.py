"""Transcription accuracy (WER) of the local transcriber over the owner's clips.

    make wer clips=<folder>

The folder holds pairs: `<name>.wav` (16 kHz mono 16-bit) and `<name>.txt`
with the true transcript. Each clip is transcribed with the local
faster-whisper transcriber, scored, and the run is written to
`storage/evaluations/wer-<YYYY-MM-DD>.json` with counts and WER only, never
transcript text. Audio is read and dropped; nothing keeps it.

Without clips there is no number (owner decision, 2026-12-21): WER stays
"not measured" and this command refuses.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
from dataclasses import asdict
from datetime import date
from pathlib import Path

from packages.interview.coach_media import _transcribe_faster_whisper, wav_samples
from packages.interview.wer import ClipScore, overall_wer, score

DEFAULT_OUT_DIR = Path("storage/evaluations")
REFUSED = 2
NEEDS = (
    "WER needs the owner's clips: run `make wer clips=<folder>` where <folder> holds "
    "<name>.wav (16 kHz mono 16-bit) with <name>.txt (the true transcript) for each clip. "
    "Until then WER is not measured."
)


class ClipError(RuntimeError):
    """A clip the local transcriber cannot take."""


def transcribe_clip(wav_path: Path) -> str:
    """Transcribe one clip with the local transcriber; the audio is not kept."""
    if importlib.util.find_spec("faster_whisper") is None:
        raise ClipError("faster-whisper is not installed, so the local transcriber cannot run")
    if wav_samples(wav_path) is None:
        raise ClipError(f"{wav_path.name} is not a 16 kHz mono 16-bit WAV")
    text, _words = _transcribe_faster_whisper(wav_path)
    return text


def find_pairs(folder: Path) -> list[tuple[Path, Path]]:
    """(wav, txt) pairs sharing a name, sorted by name."""
    return [
        (wav, wav.with_suffix(".txt"))
        for wav in sorted(folder.glob("*.wav"))
        if wav.with_suffix(".txt").is_file()
    ]


def _print_table(clips: list[ClipScore], overall: float) -> None:
    print(f"{'clip':<30} {'words':>6} {'sub':>5} {'del':>5} {'ins':>5} {'WER':>7}")
    for c in clips:
        print(
            f"{c.name:<30} {c.reference_words:>6} {c.substitutions:>5} "
            f"{c.deletions:>5} {c.insertions:>5} {c.wer:>7.2%}"
        )
    print(f"{'overall':<30} {sum(c.reference_words for c in clips):>6} {'':>17} {overall:>7.2%}")


def _report(clips: list[ClipScore], overall: float, run_date: date) -> dict[str, object]:
    return {
        "date": run_date.isoformat(),
        "transcriber": "faster-whisper (local)",
        "clips": [{**asdict(c), "wer": c.wer} for c in clips],
        "overall": {
            "clips": len(clips),
            "reference_words": sum(c.reference_words for c in clips),
            "errors": sum(c.errors for c in clips),
            "wer": overall,
        },
    }


def run(folder: Path, out_dir: Path) -> int:
    pairs = find_pairs(folder)
    if not pairs:
        print(f"No <name>.wav with a matching <name>.txt in {folder}.\n{NEEDS}")
        return REFUSED
    try:
        clips = [
            score(txt.read_text(encoding="utf-8"), transcribe_clip(wav), name=wav.stem)
            for wav, txt in pairs
        ]
    except (ClipError, ValueError) as exc:
        print(f"Refused: {exc}.\n{NEEDS}")
        return REFUSED
    overall = overall_wer(clips)
    _print_table(clips, overall)
    run_date = date.today()
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"wer-{run_date.isoformat()}.json"
    out_path.write_text(json.dumps(_report(clips, overall, run_date), indent=2) + "\n", "utf-8")
    print(f"Wrote {out_path}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--clips", default="", help="folder of <name>.wav + <name>.txt pairs")
    parser.add_argument("--out-dir", default=str(DEFAULT_OUT_DIR))
    args = parser.parse_args(argv)
    if not args.clips:
        print(NEEDS)
        return REFUSED
    folder = Path(args.clips).expanduser()
    if not folder.is_dir():
        print(f"{folder} is not a folder.\n{NEEDS}")
        return REFUSED
    return run(folder, Path(args.out_dir))


if __name__ == "__main__":
    raise SystemExit(main())

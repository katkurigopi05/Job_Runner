"""Word error rate scoring and the `make wer` harness (wave 6, section B)."""

from __future__ import annotations

import json
import shutil
import subprocess
from datetime import date
from pathlib import Path

import pytest

from packages.interview.wer import ClipScore, normalise, overall_wer, score
from scripts import wer as wer_cli


def test_normalise_lowercases_strips_punctuation_and_keeps_numbers() -> None:
    assert normalise("  Hello,   World!  It's 42.5 ") == ["hello", "world", "its", "42.5"]


def test_identical_text_scores_zero() -> None:
    result = score("The quick brown fox.", "the quick, brown fox")
    assert (result.substitutions, result.deletions, result.insertions) == (0, 0, 0)
    assert result.wer == 0.0


def test_substitution_counted() -> None:
    result = score("the cat sat", "the bat sat")
    assert result.substitutions == 1
    assert result.wer == pytest.approx(1 / 3)


def test_deletion_counted() -> None:
    result = score("the cat sat down", "the cat down")
    assert (result.substitutions, result.deletions, result.insertions) == (0, 1, 0)
    assert result.wer == pytest.approx(1 / 4)


def test_insertion_counted_and_wer_can_exceed_one() -> None:
    result = score("hi", "oh hi there friend")
    assert (result.substitutions, result.deletions, result.insertions) == (0, 0, 3)
    assert result.reference_words == 1
    assert result.wer == pytest.approx(3.0)


def test_empty_hypothesis_is_all_deletions() -> None:
    result = score("one two three", "")
    assert result.deletions == 3
    assert result.wer == 1.0


def test_empty_reference_refused() -> None:
    with pytest.raises(ValueError, match="reference"):
        score(" ,. ", "anything")


def test_overall_sums_edits_over_summed_words() -> None:
    clips = [
        ClipScore(name="a", reference_words=10, substitutions=1, deletions=0, insertions=0),
        ClipScore(name="b", reference_words=2, substitutions=0, deletions=2, insertions=0),
    ]
    assert overall_wer(clips) == pytest.approx(3 / 12)


def test_overall_refuses_no_clips() -> None:
    with pytest.raises(ValueError):
        overall_wer([])


def test_command_refuses_without_folder(capsys: pytest.CaptureFixture[str]) -> None:
    assert wer_cli.main([]) == 2
    out = capsys.readouterr().out
    assert "clips=<folder>" in out
    assert "not measured" in out


def test_command_refuses_missing_folder(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert wer_cli.main(["--clips", str(tmp_path / "nope")]) == 2
    assert "not a folder" in capsys.readouterr().out


def test_command_refuses_folder_without_pairs(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "lonely.wav").write_bytes(b"")
    (tmp_path / "other.txt").write_text("words", encoding="utf-8")
    out_dir = tmp_path / "out"
    assert wer_cli.main(["--clips", str(tmp_path), "--out-dir", str(out_dir)]) == 2
    out = capsys.readouterr().out
    assert "<name>.wav" in out and "<name>.txt" in out
    assert not out_dir.exists()


def test_run_writes_counts_without_text(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "c1.wav").write_bytes(b"")
    (tmp_path / "c1.txt").write_text("secret words here", encoding="utf-8")
    monkeypatch.setattr(wer_cli, "transcribe_clip", lambda _p: "secret word here")
    out_dir = tmp_path / "out"

    assert wer_cli.main(["--clips", str(tmp_path), "--out-dir", str(out_dir)]) == 0

    report = out_dir / f"wer-{date.today().isoformat()}.json"
    raw = report.read_text(encoding="utf-8")
    assert "secret" not in raw
    data = json.loads(raw)
    assert data["clips"][0]["substitutions"] == 1
    assert data["overall"]["reference_words"] == 3
    assert data["overall"]["wer"] == pytest.approx(1 / 3)


@pytest.mark.skipif(shutil.which("say") is None, reason="macOS `say` not available")
def test_end_to_end_with_synthetic_say_clip(tmp_path: Path) -> None:
    pytest.importorskip("faster_whisper")
    clips = tmp_path / "clips"
    clips.mkdir()
    text = "Testing the transcription harness."
    subprocess.run(
        ["say", "-o", str(clips / "synthetic.wav"), "--data-format=LEI16@16000", text],
        check=True,
        timeout=60,
    )
    (clips / "synthetic.txt").write_text(text, encoding="utf-8")
    out_dir = tmp_path / "out"

    assert wer_cli.main(["--clips", str(clips), "--out-dir", str(out_dir)]) == 0

    data = json.loads((out_dir / f"wer-{date.today().isoformat()}.json").read_text("utf-8"))
    assert data["clips"][0]["name"] == "synthetic"
    assert "wer" in data["overall"]

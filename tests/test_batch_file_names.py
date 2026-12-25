"""Every embedding file carries the date its export was made (owner, 2026-11-30).

Every batch saved the same `qwen4b_batch_f16.npy`, so a browser saved the next one
as `qwen4b_batch_f16 (1).npy`, then `(2)`, and which export a vector file belonged
to was a guess. The export and the vectors made from it now share one
stamp, read from the export's own `made` time, which the notebooks read too.
"""

from __future__ import annotations

import gzip
import json
from datetime import UTC, datetime
from pathlib import Path

from packages.matching import chunk_vectors as CV
from scripts.export_pending_chunks import batch_paths, export_name, stamp_of, vectors_name

MADE = datetime(2026, 11, 30, 8, 31, 12, tzinfo=UTC)


def test_the_stamp_is_the_exports_utc_date_and_minute() -> None:
    assert stamp_of("2026-11-30T08:31:12+00:00") == "2026-11-30-0831"


def test_both_files_carry_the_stamp() -> None:
    assert export_name("2026-11-30-0831") == "pending_2026-11-30-0831.json.gz"
    assert vectors_name("2026-11-30-0831") == "qwen4b_batch_f16_2026-11-30-0831.npy"


def test_the_export_records_the_time_its_names_are_stamped_from(tmp_path: Path) -> None:
    path = tmp_path / "pending.json.gz"

    CV.write_export(path, (), made=MADE)

    with gzip.open(path, "rt", encoding="utf-8") as handle:
        made = json.load(handle)["made"]
    assert stamp_of(made) == "2026-11-30-0831"


def test_each_kind_of_file_has_its_own_folder_and_both_share_one_stamp() -> None:
    """Owner, 2026-12-24: one Colab folder, with a subfolder for each kind of file."""
    export, vectors = batch_paths(MADE, None)

    colab = Path("storage/colab.nosync")
    assert export == colab / "data" / "pending_2026-11-30-0831.json.gz"
    assert vectors == colab / "vectors" / "qwen4b_batch_f16_2026-11-30-0831.npy"


def test_a_chosen_folder_keeps_the_stamped_names(tmp_path: Path) -> None:
    export, vectors = batch_paths(MADE, tmp_path)

    assert export.parent == vectors.parent == tmp_path
    assert (export.name, vectors.name) == (
        "pending_2026-11-30-0831.json.gz",
        "qwen4b_batch_f16_2026-11-30-0831.npy",
    )

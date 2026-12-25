"""Write out the postings still missing Qwen vectors — `make export-chunk-vectors-pending`.

The file goes to a Colab notebook (`scripts/colab/qwen_embed_batch.ipynb`, a TPU or a GPU),
whose vectors `make import-chunk-vectors` then attaches. Read-only: it writes a
file, never the database.

    make export-chunk-vectors-pending dry=1   # count only
    make export-chunk-vectors-pending         # write it to storage/colab.nosync/data/
    make export-chunk-vectors-pending all=1   # every posting, not only the owner's area

Only the owner's area is exported by default (`chunk_vectors.OWNER_AREA`): a
California office in any working mode, else remote in the United States.
"""

from __future__ import annotations

import argparse
import asyncio
from datetime import UTC, datetime
from pathlib import Path

from pydantic import ValidationError

from packages.core import db as core_db
from packages.matching.chunk_vectors import (
    ALL_SCOPE,
    CALIBRATION_POSTINGS,
    OWNER_AREA,
    OWNER_AREA_SCOPE,
    pending,
    write_export,
)
from scripts.check_titles import title_filter

#: One folder for everything Colab, a kind of file to each subfolder (owner,
#: 2026-12-24). `.nosync` keeps it out of iCloud, which syncs the owner's Desktop.
COLAB = Path("storage/colab.nosync")
DATA = COLAB / "data"
VECTORS = COLAB / "vectors"
#: What the notebook reads and writes, and the import reads, beside the export.
#: Each carries its export's stamp (owner, 2026-11-30): every batch used to save
#: the same `qwen4b_batch_f16.npy`, so downloads came as "(1)", "(2)" and which
#: export a vector file belonged to was a guess. The notebooks find either form.
EXPORT_PREFIX = "pending"
EXPORT_PATTERN = "pending_*.json.gz"
LEGACY_EXPORT_NAME = "pending.json.gz"
VECTORS_PREFIX = "qwen4b_batch_f16"
#: Chunks the TPU embedded per second on 2026-11-02 (one v5e chip).
TPU_CHUNKS_PER_S = 137


def stamp_of(made: str) -> str:
    """An export's UTC date and minute from its `made` ("2026-11-30T08:31:12+00:00").

    Each notebook carries its own copy, since it cannot import this, and names the
    vector file it saves from the same field. `tests/test_qwen_batch_notebook.py`
    runs both copies against this one.
    """
    return made[:10] + "-" + made[11:13] + made[14:16]


def export_name(stamp: str) -> str:
    return f"{EXPORT_PREFIX}_{stamp}.json.gz"


def vectors_name(stamp: str) -> str:
    return f"{VECTORS_PREFIX}_{stamp}.npy"


def batch_paths(made: datetime, out: Path | None) -> tuple[Path, Path]:
    """The batch's export and vectors, both stamped from one `made` time."""
    stamp = stamp_of(made.astimezone(UTC).isoformat(timespec="seconds"))
    return (out or DATA) / export_name(stamp), (out or VECTORS) / vectors_name(stamp)


def _args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dry-run", action="store_true", help="count only; write nothing")
    parser.add_argument(
        "--it", action="store_true", help="review and export IT in the owner's area"
    )
    parser.add_argument(
        "--all", action="store_true", help="every posting, not only California or US-remote"
    )
    parser.add_argument(
        "--calibrate",
        type=int,
        default=CALIBRATION_POSTINGS,
        help="postings that already have vectors, first, for the import's check (0 for none)",
    )
    parser.add_argument(
        "--out", type=Path, default=None, help=f"folder for both files (default: {DATA}, {VECTORS})"
    )
    return parser.parse_args(argv)


async def main(argv: list[str] | None = None) -> None:
    args = _args(argv)
    all_areas = args.all and not args.it
    try:
        gate = title_filter() if args.it else None
    except (OSError, ValidationError) as error:
        raise SystemExit(f"Cannot load title verdicts: {error}") from error
    async with core_db.get_sessionmaker()() as session:
        exported, report = await pending(
            session,
            scope=None if all_areas else OWNER_AREA,
            calibrate=args.calibrate,
            title_filter=gate,
        )
        await session.rollback()
    if report.needs_review:
        print(f"{len(report.needs_review):,} postings need reading. Run `make check-titles`.")
        raise SystemExit(1)
    print(
        f"{report.covered:,} open postings have Qwen vectors; {report.postings:,} do not "
        f"({report.chunks:,} chunks); {report.not_chunked:,} wait for chunking first "
        "(the matching pass, or `make chunk-postings`)"
    )
    if report.copyable or report.repeats:
        print(
            f"{report.copyable:,} repeat text that already has vectors and "
            f"{report.repeats:,} repeat text this batch sends: left out, and the import "
            "copies their vectors (or `make copy-chunk-vectors`)"
        )
    if report.out_of_scope and args.it:
        print(f"{report.out_of_scope:,} more are outside the area or excluded by the IT filter")
    elif report.out_of_scope:
        print(
            f"{report.out_of_scope:,} more are outside California and US-remote and are left "
            "out (all=1 exports them)"
        )
    if args.dry_run or not report.postings:
        if not report.postings:
            print("nothing to export")
        return
    made = datetime.now(UTC).replace(microsecond=0)
    path, vectors = batch_paths(made, args.out)
    vectors.parent.mkdir(parents=True, exist_ok=True)
    write_export(path, exported, scope=ALL_SCOPE if all_areas else OWNER_AREA_SCOPE, made=made)
    minutes = report.chunks / TPU_CHUNKS_PER_S / 60
    print(f"wrote {path} ({path.stat().st_size / 1e6:.1f} MB); about {minutes:.0f} min on the TPU")
    print("next:")
    print(f"  1. embed {path.name} on a Kaggle GPU (scripts/kaggle/qwen_embed_batch_gpu.ipynb)")
    print("     or Colab, on a TPU or else a GPU (scripts/colab/qwen_embed_batch.ipynb)")
    print(f"  2. put the {vectors.name} it saves in {vectors.parent}/")
    print(f"  3. make import-chunk-vectors export={path} vectors={vectors}")
    if report.calibration:
        print(
            f"the first {report.calibration} postings already have vectors: the import compares "
            "the new ones with them and writes nothing if they disagree"
        )


if __name__ == "__main__":
    asyncio.run(main())

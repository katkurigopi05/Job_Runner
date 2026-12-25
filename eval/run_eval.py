#!/usr/bin/env python3
"""Score one revision on the database questions.

    run_eval.py --worktree PATH --set dev|opened|sealed --out FILE

`sealed` prints and writes totals by family only. Its full record stays inside
the sealed folder, for the evaluator.
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
SEALED = HERE.parent / "eval-sealed"
SEAL = HERE / "SEALED.sha256"
sys.path.insert(0, str(HERE))


def _arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worktree", type=Path, required=True)
    parser.add_argument("--set", dest="name", choices=("dev", "opened", "sealed"), required=True)
    parser.add_argument("--out", type=Path, required=True)
    return parser.parse_args()


def _use_worktree_python(worktree: Path) -> None:
    python = worktree / ".venv" / "bin" / "python"
    if not python.exists():
        raise SystemExit(f"no Python at {python}")
    if Path(sys.prefix).resolve() != (worktree / ".venv").resolve():
        os.execv(str(python), [str(python), *sys.argv])


def check_seal() -> None:
    for line in SEAL.read_text().splitlines():
        digest, name = line.split(maxsplit=1)
        if hashlib.sha256((SEALED / name).read_bytes()).hexdigest() != digest:
            raise SystemExit("refusing: the sealed set is not the one that was frozen")


def _evaluator_digest() -> str:
    """Two runs compare only when the same judge read them."""
    sources = [HERE / "run_eval.py", *sorted((HERE / "evalkit").glob("*.py"))]
    return hashlib.sha256(b"".join(path.read_bytes() for path in sources)).hexdigest()[:12]


def _revision(worktree: Path) -> str:
    def git(*args: str) -> str:
        return subprocess.run(["git", "-C", str(worktree), *args], check=True,
                              capture_output=True, text=True).stdout.strip()

    return git("rev-parse", "--short=8", "HEAD") + (
        " plus uncommitted changes" if git("status", "--porcelain", "-uno") else "")


async def _run(folder: Path) -> list[Any]:
    from evalkit import blocks, guard, run, seed

    from apps.api.main import app
    from apps.mcp import server
    from apps.mcp.client import JobrunnerClient
    from httpx import ASGITransport, AsyncClient
    from packages.core.db import get_engine

    engine = get_engine()
    claim = await guard.claim_database(engine)
    try:
        await seed.reset_schema(engine)
        calls = blocks.Calls()
        blocks.install(calls)
        transport = ASGITransport(app=app, raise_app_exceptions=False)
        server.set_client(JobrunnerClient("http://localhost", transport=transport))
        async with AsyncClient(transport=transport, base_url="http://localhost") as client:
            return await run.evaluate(client, engine, calls, run.load(folder))
    finally:
        await claim.close()
        await engine.dispose()


def main() -> int:
    args = _arguments()
    worktree, out = args.worktree.resolve(), args.out.resolve()
    _use_worktree_python(worktree)
    sealed = args.name == "sealed"
    folder = SEALED if sealed else HERE / args.name
    if sealed:
        check_seal()
    revision = _revision(worktree)

    from evalkit import guard, report

    guard.prepare_environment(worktree)
    # The application logs questions and errors; none of that may reach a builder.
    with open(os.devnull, "w") as quiet, contextlib.redirect_stdout(quiet):
        with contextlib.redirect_stderr(quiet if sealed else sys.stderr):
            guard.check_code_under_test(worktree)
            try:
                records = asyncio.run(_run(folder))
            except Exception as exc:  # noqa: BLE001 - sealed text could be in the message
                if not sealed:
                    raise
                raise SystemExit(f"the sealed run stopped: {type(exc).__name__}") from None

    summary = report.totals(records)
    result = {"set": args.name, "revision": revision,
              "evaluator": _evaluator_digest(), **summary}
    full = {**result, "details": report.details(records)}
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result if sealed else full, indent=1))
    if sealed:
        private = SEALED / "results"
        private.mkdir(mode=0o700, exist_ok=True)
        (private / f"{revision.split()[0]}.json").write_text(json.dumps(full, indent=1))
    print(report.as_text(args.name, revision, summary))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Compare the rewriting modes on the fictional set.

    TAILOR_FABRICATION_GUARD=true python -m scripts.bench_writing [--provider kaggle]

An echo stub answers unless `--provider` names a model. The stub tests the
harness only. Every résumé and ad it sends is made up.
"""

import argparse
import asyncio
import json
import sys
from contextlib import redirect_stdout
from dataclasses import asdict
from pathlib import Path

from packages.llm.provider import build_provider
from packages.tailor import writing_bench as bench


def _progress(row: bench.Result) -> None:
    """One line per finished run on stderr, whole enough to use if the rest is lost."""
    kept = {
        "job": row.job.id,
        "mode": row.mode,
        "calls": row.calls,
        "seconds": round(row.seconds, 1),
        "lines": asdict(row.lines),
        "final": asdict(row.final),
        "proposals": asdict(row.proposals),
        "output": row.output,
    }
    print("RUN " + json.dumps(kept, ensure_ascii=False), file=sys.stderr, flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="Compare the rewriting modes.")
    parser.add_argument("--provider", help="a configured model, such as kaggle or ollama")
    parser.add_argument("--call-limit", type=int, default=bench.DEFAULT_CALL_LIMIT)
    parser.add_argument("--parallel", type=int, default=1, help="runs at once")
    parser.add_argument("--packets", type=Path)
    parser.add_argument("--seed", type=int, default=bench.DEFAULT_SEED)
    args = parser.parse_args()
    try:
        with redirect_stdout(sys.stderr):
            provider = build_provider(args.provider) if args.provider else bench.EchoStub()
            result = asyncio.run(
                bench.compare(
                    bench.load_jobs(),
                    provider,
                    call_limit=args.call_limit,
                    parallel=args.parallel,
                    finished=_progress,
                )
            )
    except ValueError as exc:
        parser.error(str(exc))
    if args.packets is not None:
        bench.write_packets(result, args.packets, seed=args.seed)
    print(bench.render(result))


if __name__ == "__main__":
    main()

"""Compare the rewriting modes on the fictional set.

    TAILOR_FABRICATION_GUARD=true python -m scripts.bench_writing [--provider kaggle]

An echo stub answers unless `--provider` names a model. The stub tests the
harness only. Every résumé and ad it sends is made up.
"""

import argparse
import asyncio
import sys
from contextlib import redirect_stdout
from pathlib import Path

from packages.llm.provider import build_provider
from packages.tailor import writing_bench as bench


def main() -> None:
    parser = argparse.ArgumentParser(description="Compare the rewriting modes.")
    parser.add_argument("--provider", help="a configured model, such as kaggle or ollama")
    parser.add_argument("--call-limit", type=int, default=bench.DEFAULT_CALL_LIMIT)
    parser.add_argument("--packets", type=Path)
    parser.add_argument("--seed", type=int, default=bench.DEFAULT_SEED)
    args = parser.parse_args()
    try:
        with redirect_stdout(sys.stderr):
            provider = build_provider(args.provider) if args.provider else bench.EchoStub()
            result = asyncio.run(
                bench.compare(bench.load_jobs(), provider, call_limit=args.call_limit)
            )
    except ValueError as exc:
        parser.error(str(exc))
    if args.packets is not None:
        bench.write_packets(result, args.packets, seed=args.seed)
    print(bench.render(result))


if __name__ == "__main__":
    main()

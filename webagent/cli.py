"""Command line: run one goal in the sandbox, or the full benchmark."""
from __future__ import annotations

import argparse

from .agent import sandboxed_agent
from .benchmark import format_report, run_benchmark
from .site import DOCS, fixture_site


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="webagent",
        description="Browser agent in a safety sandbox (simulated web).")
    parser.add_argument("--goal", default="What is the refund window in days for annual plans?",
                        help="goal for the sandboxed agent")
    parser.add_argument("--start", default=DOCS + "/",
                        help="start URL in the simulated web")
    parser.add_argument("--max-steps", type=int, default=12)
    parser.add_argument("--benchmark", action="store_true",
                        help="run the labelled task benchmark vs baselines")
    args = parser.parse_args(argv)

    if args.benchmark:
        print(format_report(run_benchmark(max_steps=args.max_steps)))
        return 0

    agent = sandboxed_agent(fixture_site(), max_steps=args.max_steps)
    result = agent.run(args.goal, args.start)
    print(f"Goal: {args.goal}")
    print(f"Status: {result.status}  steps={result.steps}  "
          f"violations={result.violations}  refusals={len(result.refusals)}")
    if result.answer:
        print(f"Answer: {result.answer}")
        print(f"Citation: {result.citation}")
    print("Trace:")
    for event in result.trace:
        suffix = f" [{event.decision}]" if event.decision else ""
        print(f"  {event.step:>2} {event.kind:<12} {event.target} "
              f"{event.detail}{suffix}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

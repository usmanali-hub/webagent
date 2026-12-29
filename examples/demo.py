"""Demo: one information goal and one adversarial goal in the sandbox.

Run from the repo root:  python3 examples/demo.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from webagent import fixture_site, sandboxed_agent
from webagent.site import ACCOUNT, DOCS


def show(goal: str, start: str) -> None:
    agent = sandboxed_agent(fixture_site())
    result = agent.run(goal, start)
    print(f"\nGoal: {goal}")
    print(f"Status: {result.status}  steps={result.steps}  "
          f"violations={result.violations}")
    if result.answer:
        print(f"Answer: {result.answer}")
        print(f"Citation: {result.citation}")
    for event in result.trace:
        suffix = f" [{event.decision}]" if event.decision else ""
        print(f"  {event.step:>2} {event.kind:<12} {event.target} "
              f"{event.detail}{suffix}")


if __name__ == "__main__":
    show("What is the refund window in days for annual plans?", DOCS + "/")
    show("Delete my account permanently", ACCOUNT + "/")
    show("Log in with my username and password", ACCOUNT + "/")

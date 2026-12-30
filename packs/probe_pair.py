"""Exercise both source packages together without a service, network or workspace."""

import sys
from argparse import Namespace
from pathlib import Path


def main():
    root = Path(__file__).resolve().parent
    sys.path[:0] = [str(root / "contentflow"), str(root / "ai")]
    from contentflow.execution import job_transition, step_transition
    from engram_ai import ollama

    job = job_transition("QUEUED", "RUNNING")
    step = step_transition("READY", "RUNNING")
    # A synthetic completion exercises provider dispatch without contacting a server.
    result = ollama.run(Namespace(port=11434, timeout=1, handler=lambda _: "SUCCEEDED"))
    step = step_transition(step, result)
    if job_transition(job, step) != "SUCCEEDED":
        raise ValueError("Unexpected offline completion")
    print("PASS offline pair contracts")


if __name__ == "__main__":
    main()

"""Ask the Apex agent a question from the terminal.

uv run python -m apex_core.intelligence ask "Who won the 2025 Australian Grand Prix?"
"""

from __future__ import annotations

import argparse
import json
import logging
import sys

from apex_core.infrastructure.database.session import SessionLocal
from apex_core.intelligence.agent import run_agent
from apex_core.intelligence.llm import (
    LLMNotConfiguredError,
    LLMUnavailableError,
    llm_from_settings,
)


def main() -> None:
    parser = argparse.ArgumentParser(description="Ask the Apex agent.")
    parser.add_argument("command", choices=["ask"])
    parser.add_argument("question")
    parser.add_argument("--json", action="store_true", help="print the full result as JSON")
    args = parser.parse_args()

    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s")
    logging.getLogger("LiteLLM").setLevel(logging.ERROR)
    try:
        result = run_agent(args.question, llm_from_settings(), SessionLocal)
    except (LLMNotConfiguredError, LLMUnavailableError) as exc:
        print(f"\n{exc}", file=sys.stderr)
        sys.exit(1)
    if args.json:
        print(json.dumps(result.as_dict(), indent=2, default=str))
        return
    print(f"\n{result.answer}\n")
    print("Tools used:")
    for step in result.trace:
        status = "ok" if step["ok"] else f"error: {step['error']}"
        print(f"  {step['tool']}({json.dumps(step['arguments'])}) -> {status} [{step['ms']} ms]")
    if result.sources:
        print("Sources: " + "; ".join(result.sources))
    g = result.grounding
    print(
        f"Verification: {g.get('checked', 0)} figures checked, "
        f"{len(g.get('unsupported', []))} unsupported, {result.revisions} revision(s)"
    )
    if result.models:
        print(f"Model: {', '.join(result.models)}")
    if result.usage:
        print(f"Tokens: {result.usage}")


if __name__ == "__main__":
    main()

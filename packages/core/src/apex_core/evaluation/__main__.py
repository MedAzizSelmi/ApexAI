"""Evaluation suite CLI. Run from the repo root.

uv run python -m apex_core.evaluation list
uv run python -m apex_core.evaluation run --tag smoke            # ~12 cases, quick check
uv run python -m apex_core.evaluation run                        # the full dataset
uv run python -m apex_core.evaluation run --resume evals/runs/<file>.json
uv run python -m apex_core.evaluation rescore evals/runs/<file>.json
uv run python -m apex_core.evaluation compare <old>.json <new>.json
uv run python -m apex_core.evaluation explain evals/runs/<file>.json <case-id>
"""

from __future__ import annotations

import argparse
import logging
import sys
from datetime import UTC, datetime
from pathlib import Path

from apex_core.evaluation.cases import DATASETS, DEFAULT_DATASET, load_dataset, select_cases
from apex_core.evaluation.runner import (
    build_run,
    compare_runs,
    config_fingerprint,
    format_summary,
    load_run,
    reverify,
    run_suite,
    save_run,
    score_case,
)

RUNS_DIR = Path("evals/runs")


def _dataset_path(name: str) -> Path:
    path = Path(name)
    return path if path.suffix == ".toml" else DATASETS / f"{name}.toml"


def _agent_config() -> dict:
    from apex_core.config import get_settings
    from apex_core.intelligence.agent import MAX_REVISIONS, MAX_TOOL_CALLS, SYSTEM_PROMPT
    from apex_core.intelligence.tools import TOOLS

    settings = get_settings()
    shape = {
        "prompt": SYSTEM_PROMPT,
        "tools": [t.schema() for t in TOOLS],
        "max_tool_calls": MAX_TOOL_CALLS,
        "max_revisions": MAX_REVISIONS,
    }
    return {
        "llm_model": settings.llm_model,
        "llm_fallback_model": settings.llm_fallback_model,
        "fingerprint": config_fingerprint(**shape),
    }


def cmd_list(args: argparse.Namespace) -> None:
    dataset = load_dataset(_dataset_path(args.dataset))
    for case in select_cases(dataset.case, tags=args.tag, categories=args.category):
        tags = f" [{', '.join(case.tags)}]" if case.tags else ""
        print(f"{case.id:<40} {case.category.value:<11}{tags}\n    {case.question}")


def cmd_run(args: argparse.Namespace) -> None:
    from sqlalchemy import text
    from sqlalchemy.exc import OperationalError

    from apex_core.infrastructure.database.session import SessionLocal
    from apex_core.intelligence.agent import run_agent
    from apex_core.intelligence.llm import LLMNotConfiguredError, llm_from_settings

    previous_run = load_run(Path(args.resume)) if args.resume else None
    dataset_name = previous_run["dataset"] if previous_run else args.dataset
    dataset = load_dataset(_dataset_path(dataset_name))
    cases = select_cases(dataset.case, ids=args.case, tags=args.tag, categories=args.category)
    if args.limit:
        cases = cases[: args.limit]
    if previous_run:
        wanted = {r["id"] for r in previous_run["cases"]} | {c.id for c in cases}
        cases = [c for c in dataset.case if c.id in wanted]
    if not cases:
        sys.exit("No cases selected.")

    # Fail before the first model call: a stopped database would otherwise spend quota
    # on every case and error each one (live: Docker not started after a reboot).
    try:
        with SessionLocal() as db:
            db.execute(text("SELECT 1"))
    except OperationalError:
        sys.exit(
            "The database isn't reachable. Start it with `docker compose up -d` "
            "(open Docker Desktop first if needed), then run again."
        )

    config = _agent_config()
    try:
        llm = llm_from_settings(use_fallback=args.allow_fallback)
    except LLMNotConfiguredError as exc:
        sys.exit(str(exc))
    previous = {r["id"]: r for r in previous_run["cases"]} if previous_run else None
    mode = "fallback allowed" if args.allow_fallback else "no fallback"
    print(
        f"Running {len(cases)} case(s) on {config['llm_model']} ({mode}, "
        f"config {config['fingerprint']})"
    )
    try:
        records, complete = run_suite(
            cases,
            lambda q: run_agent(q, llm, SessionLocal),
            judge=llm if args.judge else None,
            pause=args.pause,
            previous=previous,
            only_model=None if args.allow_fallback else config["llm_model"],
        )
    except LLMNotConfiguredError as exc:
        sys.exit(f"\n{exc}")

    run = build_run(dataset.name, config, records, complete)
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    path = Path(args.resume) if args.resume else RUNS_DIR / f"{stamp}_{dataset.name}.json"
    save_run(run, path)
    print("\n" + format_summary(run))
    print(f"\nSaved: {path}")


def cmd_rescore(args: argparse.Namespace) -> None:
    """Re-apply the current checks and verifier to saved answers: free, no model calls."""
    path = Path(args.run)
    run = load_run(path)
    cases = {c.id: c for c in load_dataset(_dataset_path(run["dataset"])).case}
    records = [
        score_case(cases[r["id"]], reverify(r))
        if r["status"] != "error" and r["id"] in cases
        else r
        for r in run["cases"]
    ]
    run = build_run(run["dataset"], run["config"], records, run.get("complete", True))
    save_run(run, path)
    print(format_summary(run))


def cmd_explain(args: argparse.Namespace) -> None:
    """Where could each unsupported figure of a case have come from? Lists tool values and
    pairs of values (any field) that produce it, to tell a real analysis error from a rule
    that is too strict."""
    from itertools import combinations

    from apex_core.intelligence.grounding import evidence_values, figures_in

    run = load_run(Path(args.run))
    record = next((r for r in run["cases"] if r["id"] == args.case), None)
    if record is None:
        sys.exit(f"No case {args.case!r} in {args.run}.")
    evidence = [p for obs in record.get("observations", []) for p in evidence_values(obs["data"])]
    unsupported = set((record.get("grounding") or {}).get("unsupported", []))
    print(f"{record['id']}: {len(evidence)} evidence values\n")
    for figure in figures_in(record.get("answer") or ""):
        if figure.text not in unsupported:
            continue
        tolerance = 0.5 * 10 ** (-figure.decimals) + 1e-9
        context = (record["answer"].split(figure.text)[0][-70:] + figure.text).replace("\n", " ")
        print(f"{figure.text}   ...{context}")
        direct = [f"{k}={v}" for k, v in evidence if abs(abs(v) - figure.value) <= tolerance]
        pairs = [
            f"{ka}={a} - {kb}={b}" + ("" if ka == kb else "   [different fields]")
            for (ka, a), (kb, b) in combinations(evidence, 2)
            if abs(abs(a - b) - figure.value) <= tolerance
        ]
        for line in (direct + pairs)[:8] or ["no value or pair of values produces it"]:
            print(f"    {line}")
        print()


def cmd_compare(args: argparse.Namespace) -> None:
    print(compare_runs(load_run(Path(args.old)), load_run(Path(args.new))))


def main() -> None:
    parser = argparse.ArgumentParser(description="Apex agent evaluation suite.")
    sub = parser.add_subparsers(dest="command", required=True)

    def selection(p: argparse.ArgumentParser) -> None:
        p.add_argument("--dataset", default=DEFAULT_DATASET.stem)
        p.add_argument("--tag", action="append", help="only cases with this tag (repeatable)")
        p.add_argument("--category", action="append", help="only this category (repeatable)")

    p_list = sub.add_parser("list", help="show the cases")
    selection(p_list)
    p_list.set_defaults(func=cmd_list)

    p_run = sub.add_parser("run", help="run cases through the agent and score them")
    selection(p_run)
    p_run.add_argument("--case", action="append", help="only this case id (repeatable)")
    p_run.add_argument("--limit", type=int, help="at most N cases")
    p_run.add_argument(
        "--pause", type=float, default=4.0, help="seconds between cases (rate limits)"
    )
    p_run.add_argument("--judge", action="store_true", help="also grade rubrics with the LLM")
    p_run.add_argument("--resume", help="continue an incomplete run file")
    p_run.add_argument(
        "--allow-fallback",
        action="store_true",
        help="let the fallback model answer (default off: a run must measure one model)",
    )
    p_run.set_defaults(func=cmd_run)

    p_rescore = sub.add_parser("rescore", help="re-apply current checks to a saved run")
    p_rescore.add_argument("run")
    p_rescore.set_defaults(func=cmd_rescore)

    p_explain = sub.add_parser("explain", help="trace a case's unsupported figures")
    p_explain.add_argument("run")
    p_explain.add_argument("case")
    p_explain.set_defaults(func=cmd_explain)

    p_compare = sub.add_parser("compare", help="what changed between two runs")
    p_compare.add_argument("old")
    p_compare.add_argument("new")
    p_compare.set_defaults(func=cmd_compare)

    args = parser.parse_args()
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s")
    logging.getLogger("LiteLLM").setLevel(logging.ERROR)
    args.func(args)


if __name__ == "__main__":
    main()

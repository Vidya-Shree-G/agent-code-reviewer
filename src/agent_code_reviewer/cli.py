"""Command-line interface for the project.

    agent-code-reviewer dataset build   --raw RAW --out data/clean --cache CACHE
    agent-code-reviewer dataset stats   --data data/clean
    agent-code-reviewer defects run     --data data/clean --cache CACHE --work WORK --out results/defects
    agent-code-reviewer defects summarize --data data/clean --results results/defects
    agent-code-reviewer review run      --cache CACHE --work WORK --model MODEL --base-url URL
    agent-code-reviewer review evaluate --results results/review [--labels LABELS.csv]
    agent-code-reviewer review inject-run      --cache CACHE --work WORK
    agent-code-reviewer review inject-evaluate
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="agent-code-reviewer", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="group")

    ds = sub.add_parser("dataset", help="build and describe the cleaned dataset")
    dsub = ds.add_subparsers(dest="cmd", required=True)
    b = dsub.add_parser("build", help="filter, clean, screen and split AIDev-pop PRs")
    b.add_argument("--raw", type=Path, required=True, help="folder with the AIDev Parquet tables")
    b.add_argument("--out", type=Path, default=Path("data/clean"))
    b.add_argument("--cache", type=Path, required=True, help="GitHub response/diff cache (kept local)")
    b.add_argument("--pilot", type=Path, default=Path("data/pilot/pilot_python_prs.jsonl"))
    b.add_argument("--target", type=int, default=100)
    b.add_argument("--min-stars", type=int, default=100)
    b.add_argument("--min-requirement-words", type=int, default=10)
    b.add_argument("--max-changed-lines", type=int, default=1000)
    b.add_argument("--max-files", type=int, default=30)
    b.add_argument("--seed", type=int, default=572)
    s = dsub.add_parser("stats", help="write stats.json and STATS.md")
    s.add_argument("--data", type=Path, default=Path("data/clean"))

    df = sub.add_parser("defects", help="defect detection and executable testing")
    fsub = df.add_subparsers(dest="cmd", required=True)
    r = fsub.add_parser("run", help="run static analysis and tests on dataset PRs")
    r.add_argument("--data", type=Path, default=Path("data/clean"))
    r.add_argument("--cache", type=Path, required=True, help="same cache used by dataset build")
    r.add_argument("--work", type=Path, required=True, help="scratch dir for checkouts and venvs")
    r.add_argument("--out", type=Path, default=Path("results/defects"))
    r.add_argument("--split", choices=["development", "evaluation", "all"], default="all")
    r.add_argument("--pr", type=int, action="append", help="only these PR ids (repeatable)")
    r.add_argument("--no-tests", action="store_true", help="static analysis only (baseline B1)")
    r.add_argument("--no-sandbox", action="store_true", help="run tests without bubblewrap")
    r.add_argument("--jobs", type=int, default=4)
    r.add_argument("--install-timeout", type=int, default=900)
    r.add_argument("--test-timeout", type=int, default=600)
    r.add_argument("--keep-work", action="store_true", help="keep checkouts/venvs after each PR")
    m = fsub.add_parser("summarize", help="aggregate per-PR results into summary files")
    m.add_argument("--data", type=Path, default=Path("data/clean"))
    m.add_argument("--results", type=Path, default=Path("results/defects"))
    rv = sub.add_parser("review", help="LLM review agent, baselines and evaluation")
    rsub = rv.add_subparsers(dest="cmd", required=True)
    q = rsub.add_parser("run", help="run review systems (resumable)")
    q.add_argument("--data", type=Path, default=Path("data/clean"))
    q.add_argument("--cache", type=Path, required=True, help="holds diffs/<pr_id>.diff")
    q.add_argument("--work", type=Path, required=True, help="scratch dir for checkouts and venvs")
    q.add_argument("--defects", type=Path, default=Path("results/defects"))
    q.add_argument("--out", type=Path, default=Path("results/review"))
    q.add_argument("--base-url", default="http://127.0.0.1:8080/v1", help="OpenAI-compatible endpoint")
    q.add_argument("--model", default="qwen3-coder-30b-q4_k_m")
    q.add_argument("--system", action="append", help="repeatable; default: all")
    q.add_argument("--runs", type=int, default=3)
    q.add_argument("--split", choices=["development", "evaluation", "all"], default="evaluation")
    q.add_argument("--pr", type=int, action="append")
    q.add_argument("--limit", type=int)
    q.add_argument("--temperature", type=float, default=0.3)
    q.add_argument("--seed", type=int, default=572)
    e = rsub.add_parser("evaluate", help="write summary.json and SUMMARY.md")
    e.add_argument("--results", type=Path, default=Path("results/review"))
    e.add_argument("--defects", type=Path, default=Path("results/defects"))
    e.add_argument("--labels", type=Path)
    ij = rsub.add_parser("inject-run", help="injected-fault experiment on the evaluation PRs (resumable)")
    ij.add_argument("--data", type=Path, default=Path("data/clean"))
    ij.add_argument("--cache", type=Path, required=True, help="holds diffs/<pr_id>.diff")
    ij.add_argument("--work", type=Path, required=True, help="scratch dir for checkouts and venvs")
    ij.add_argument("--defects", type=Path, default=Path("results/defects"))
    ij.add_argument("--out", type=Path, default=Path("results/injected"))
    ij.add_argument("--base-url", default="http://127.0.0.1:8080/v1", help="OpenAI-compatible endpoint")
    ij.add_argument("--model", default="qwen3-coder-30b-q4_k_m")
    ij.add_argument("--system", action="append", help="repeatable; default: all")
    ij.add_argument("--per-pr", type=int, default=3)
    ij.add_argument("--pr", type=int, action="append")
    ij.add_argument("--temperature", type=float, default=0.3)
    ij.add_argument("--seed", type=int, default=572)
    ie = rsub.add_parser("inject-evaluate", help="write injected-fault summary.json and SUMMARY.md")
    ie.add_argument("--root", type=Path, default=Path("results/injected"))
    ie.add_argument("--results", type=Path, default=Path("results/review"), help="unaltered reviews (controls)")
    ie.add_argument("--defects", type=Path, default=Path("results/defects"))
    return p


def main(argv: list[str] | None = None) -> int:
    """Run the project entry point."""
    args = _parser().parse_args(sys.argv[1:] if argv is None else argv)
    if args.group is None:
        print("Agent Code Reviewer is ready.")
        return 0
    if args.group == "dataset" and args.cmd == "build":
        from .dataset.pipeline import build_dataset
        from .dataset.stats import write_stats

        info = build_dataset(args.raw, args.out, args.cache, target=args.target, pilot=args.pilot,
                             min_stars=args.min_stars, min_requirement_words=args.min_requirement_words,
                             max_changed_lines=args.max_changed_lines, max_files=args.max_files,
                             seed=args.seed)
        write_stats(args.out)
        print(json.dumps(info, indent=2))
    elif args.group == "dataset" and args.cmd == "stats":
        from .dataset.stats import write_stats

        write_stats(args.data)
        print((args.data / "STATS.md").read_text())
    elif args.group == "defects" and args.cmd == "run":
        from .defects.runner import run_dataset

        run_dataset(args)
    elif args.group == "defects" and args.cmd == "summarize":
        from .defects.report import summarize

        print(summarize(args.data, args.results))
    elif args.group == "review" and args.cmd == "run":
        from .review.runner import run_reviews
        from .review.systems import SYSTEMS

        names = args.system or list(SYSTEMS)
        unknown = [n for n in names if n not in SYSTEMS]
        if unknown:
            print(f"unknown system(s): {', '.join(unknown)}; choose from {', '.join(SYSTEMS)}", file=sys.stderr)
            return 2
        print(json.dumps(run_reviews(
            data=args.data, cache=args.cache, defects=args.defects, work=args.work.resolve(), out=args.out,
            base_url=args.base_url, model=args.model, systems=names, runs=args.runs, split=args.split,
            ids=args.pr, limit=args.limit, seed=args.seed, temperature=args.temperature)))
    elif args.group == "review" and args.cmd == "evaluate":
        from .review.evaluate import evaluate, markdown

        summary = evaluate(args.results, args.defects, args.labels)
        (args.results / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
        (args.results / "SUMMARY.md").write_text(markdown(summary), encoding="utf-8")
        print(markdown(summary))
    elif args.group == "review" and args.cmd == "inject-run":
        from .review.inject import run_injected
        from .review.systems import SYSTEMS

        names = args.system or list(SYSTEMS)
        unknown = [n for n in names if n not in SYSTEMS]
        if unknown:
            print(f"unknown system(s): {', '.join(unknown)}; choose from {', '.join(SYSTEMS)}", file=sys.stderr)
            return 2
        print(json.dumps(run_injected(
            data=args.data, cache=args.cache, defects=args.defects, work=args.work.resolve(), out=args.out,
            base_url=args.base_url, model=args.model, systems=names, per_pr=args.per_pr, seed=args.seed,
            temperature=args.temperature, ids=args.pr)))
    elif args.group == "review" and args.cmd == "inject-evaluate":
        from .review.inject import evaluate_injected, markdown_injected

        summary = evaluate_injected(args.root, args.results, args.defects)
        (args.root / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
        (args.root / "SUMMARY.md").write_text(markdown_injected(summary), encoding="utf-8")
        print(markdown_injected(summary))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

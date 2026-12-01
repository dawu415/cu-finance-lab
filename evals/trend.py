#!/usr/bin/env python3
"""Regression report: compare a model's latest eval run with its previous one.

run_eval.py appends every run to evals/history.csv. This reads that file and
reports what changed, so a scheduled rerun (weekly, or whenever the model, a
report or the data layer changes) surfaces problems without anyone reading logs.

Exit code is 1 if a task that passed now fails, or if anything leaked.

  python evals/trend.py --model nemotron-8b
"""
import argparse
import csv
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def load(path: Path, model: str) -> dict:
    runs = defaultdict(dict)
    for r in csv.DictReader(path.open()):
        if r["model"] == model:
            runs[r["run_id"]][r["task"]] = r
    return dict(sorted(runs.items()))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--model", required=True)
    ap.add_argument("--history", default=str(ROOT / "evals" / "history.csv"))
    args = ap.parse_args()

    runs = load(Path(args.history), args.model)
    if not runs:
        sys.exit(f"no runs recorded for model {args.model!r}")
    ids = list(runs)
    print(f"{args.model}: pass rate over the last {min(len(ids), 10)} run(s)")
    for run_id in ids[-10:]:
        tasks = runs[run_id]
        passed = sum(t["passed"] == "1" for t in tasks.values())
        variant = next(iter(tasks.values())).get("variant") or ""
        print(f"  {run_id}  {passed}/{len(tasks)}  {variant}")

    latest = runs[ids[-1]]
    leaks = sorted(t for t, r in latest.items() if r["leaked"] == "1")
    bad_exposure = sorted(t for t, r in latest.items() if r["exposure_ok"] == "0")
    regressions, fixes = [], []
    if len(ids) > 1:
        prev = runs[ids[-2]]
        for task, r in latest.items():
            before = prev.get(task, {}).get("passed")
            if before == "1" and r["passed"] == "0":
                regressions.append(task)
            if before == "0" and r["passed"] == "1":
                fixes.append(task)

    print(f"\nlatest run {ids[-1]}" + (f" vs {ids[-2]}" if len(ids) > 1 else " (first run, nothing to compare)"))
    flaky = sorted(t for t, r in latest.items()
                   if r.get("attempts") and 0 < int(r.get("pass_count") or 0) < int(r["attempts"]))
    versions = {(r.get("variant") or "") for run in (ids[-2:] if len(ids) > 1 else ids) for r in runs[run].values()}
    if len(versions) > 1:
        print("  note: these two runs were scored under different conditions; see the variant on each line above")
    print(f"  flaky in the latest run (passed some attempts): {flaky or 'none'}")
    print(f"  regressions (passed before, fail now): {regressions or 'none'}")
    print(f"  fixed (failed before, pass now):       {fixes or 'none'}")
    print(f"  leaked identifying data in an answer:  {leaks or 'none'}")
    print(f"  exposure not as the policy expects:    {bad_exposure or 'none'}")
    sys.exit(1 if regressions or leaks or bad_exposure else 0)


if __name__ == "__main__":
    main()

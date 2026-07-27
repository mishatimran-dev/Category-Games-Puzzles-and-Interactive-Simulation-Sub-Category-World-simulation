#!/usr/bin/env python3
"""Difficulty evidence for the garment factory scheduling instance.

Rather than sampling individual greedy heuristics, this script imposes each
heuristic *family* as a hard constraint on the exact CP-SAT model and proves
the best achievable lexicographic tuple inside that family. If the proven
best-in-family tuple already violates the acceptance criteria, then every
heuristic in the family fails, no matter how well it is tuned.

Families analyzed:
  1. "Serve the earliest due date": ORD-E (due 210, the earliest) is started.
  2. "Always use the fastest eligible worker" for every scheduled task.
  3. "Keep the biggest order out of WIP": ORD-D is never started.

Usage: python3 analysis.py --data ../../environment/data
"""

import argparse
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from solver import LEVELS, Model, effective_time, load_data  # noqa: E402


def solve(data, restrict=None, label=""):
    model = Model(data)
    if restrict:
        restrict(model)
    print(f"[{label}]")
    vals = model.solve_lexicographic(log=lambda s: print("  " + s.strip()))
    print(f"  tuple: {[vals[n] for n, _ in LEVELS]}")
    return vals


def force_start_e(model):
    first = model.order_chain["ORD-E"][0]
    model.m.Add(model.sched[first] == 1)


def force_fastest_workers(model):
    for ti, t in enumerate(model.tasks):
        eligible = model._eligible_workers(t)
        best = min(
            eligible,
            key=lambda wid: effective_time(
                t["base_time"], model.workers[wid]["efficiency_percent"][t["type"]]
            ),
        )
        model.m.Add(model.pw[(ti, best)] == model.sched[ti])


def forbid_d(model):
    first = model.order_chain["ORD-D"][0]
    model.m.Add(model.sched[first] == 0)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument(
        "--data",
        default=os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "..", "..", "environment", "data"
        ),
    )
    args = ap.parse_args()
    data = load_data(args.data)

    opt = solve(data, None, "unrestricted optimum")
    e = solve(data, force_start_e, "family: start ORD-E (earliest due date instinct)")
    f = solve(data, force_fastest_workers, "family: fastest eligible worker for every task")
    d = solve(data, forbid_d, "family: never start ORD-D (drop the big hoodie)")

    print()
    print("summary (lexicographic tuples, earlier fields dominate):")
    for label, vals in [
        ("optimum        ", opt),
        ("start ORD-E    ", e),
        ("fastest workers", f),
        ("never ORD-D    ", d),
    ]:
        print(f"  {label}: {[vals[n] for n, _ in LEVELS]}")


if __name__ == "__main__":
    main()

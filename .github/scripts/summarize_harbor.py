#!/usr/bin/env python3
"""Summarise harbor job results and gate the build on them.

Reads the `result.json` written by `harbor run` for the oracle job and the
nop job, prints the pass@k table (also into $GITHUB_STEP_SUMMARY when running
under Actions), and exits non-zero unless the oracle scored a perfect reward
and the null agent scored zero.
"""

import json
import os
import sys
from pathlib import Path


def load_evals(job_dir):
    result = Path(job_dir) / "result.json"
    if not result.exists():
        sys.exit(f"{result} not found -- did `harbor run` complete?")
    stats = json.loads(result.read_text()).get("stats", {})
    evals = stats.get("evals", {})
    if not evals:
        sys.exit(f"{result} contains no eval results")
    return stats, evals


def describe(job_dir, label):
    stats, evals = load_evals(job_dir)
    lines = [f"### {label} (`{job_dir}`)", ""]
    means = []
    for name, ev in evals.items():
        n_trials = ev.get("n_trials", 0)
        n_errors = ev.get("n_errors", 0)
        mean = None
        for metric in ev.get("metrics") or []:
            if "mean" in metric:
                mean = metric["mean"]
                break
        means.append(mean)
        lines.append(f"- eval `{name}`: {n_trials} trial(s), "
                     f"{n_errors} error(s), mean reward **{mean}**")
        pass_at_k = ev.get("pass_at_k") or {}
        if pass_at_k:
            for k, v in sorted(pass_at_k.items(), key=lambda kv: str(kv[0])):
                lines.append(f"  - **pass@{k} = {v}**")
        else:
            lines.append("  - pass@k not reported by harbor for this job")
        if n_errors:
            lines.append(f"  - exceptions: {ev.get('exception_stats')}")
    lines.append("")
    return stats, means, lines


def main(oracle_dir, nop_dir):
    out = ["## Harbor validation", ""]
    oracle_stats, oracle_means, oracle_lines = describe(oracle_dir, "Oracle solution")
    nop_stats, nop_means, nop_lines = describe(nop_dir, "Null agent (nop)")
    out += oracle_lines + nop_lines

    failures = []
    if oracle_stats.get("n_errored_trials"):
        failures.append(
            f"oracle job had {oracle_stats['n_errored_trials']} errored trial(s)")
    if not oracle_means or any(m != 1.0 for m in oracle_means):
        failures.append(f"oracle mean reward {oracle_means} != 1.0 on every eval")
    if not nop_means or any(m != 0.0 for m in nop_means):
        failures.append(f"nop mean reward {nop_means} != 0.0 on every eval")

    out.append("**PASS**" if not failures
               else "**FAIL**\n\n" + "\n".join(f"- {f}" for f in failures))

    text = "\n".join(out)
    print(text)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a") as fh:
            fh.write(text + "\n")

    if failures:
        sys.exit(1)


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit("usage: summarize_harbor.py ORACLE_JOB_DIR NOP_JOB_DIR")
    main(sys.argv[1], sys.argv[2])

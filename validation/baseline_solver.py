"""Plausible dispatch heuristics for the garment factory puzzle.

These are the solutions a competent planner writes in an hour: pick an order
priority rule, then place each operation as early as possible on the fastest
eligible worker/machine pair, skipping orders that no longer fit.  They produce
genuinely feasible schedules -- and every one of them misses the lexicographic
optimum, which is the point.  `validation/adversarial.sh` uses this module to
prove the verifier rejects merely-reasonable work.

Usage:
    python3 baseline_solver.py DATA_DIR OUT_DIR [policy]
"""

import csv
import json
import sys
from pathlib import Path

for _candidate in (Path(__file__).resolve().parent, Path("/tests"), Path("/app")):
    if (_candidate / "verifier_core.py").exists():
        sys.path.insert(0, str(_candidate))
        break
from verifier_core import (  # noqa: E402
    Instance, effective_minutes, verify_schedule, CSV_COLUMNS,
)

TIER_WEIGHT = {1: 100, 2: 10, 3: 1}

POLICIES = {
    "edd": lambda o: (o["due_min"], o["order_id"]),
    "tier-edd": lambda o: (o["tier"], o["due_min"], o["order_id"]),
    "weighted-spt": lambda o: (
        sum(x["base_min"] for x in o["operations"]) / TIER_WEIGHT[o["tier"]],
        o["order_id"]),
    "tier-spt": lambda o: (
        o["tier"], sum(x["base_min"] for x in o["operations"]), o["order_id"]),
}


def _worker_conflict_free(start, dur, busy):
    """Push `start` forward until [start, start+dur) clears every busy window."""
    moved = True
    while moved:
        moved = False
        for a, b in sorted(busy):
            if a < start + dur and start < b:
                start = b
                moved = True
    return start


def greedy(ins, order_key):
    machine_free = {m: ins.machines[m]["available_from_min"] for m in ins.machines}
    machine_style = {m: "IDLE" for m in ins.machines}
    worker_busy = {w: [] for w in ins.workers}
    committed = {}
    open_intervals = []
    rows = []

    for oid in sorted(ins.orders, key=lambda o: order_key(ins.orders[o])):
        order = ins.orders[oid]

        # Fabric is committed the moment CUT is scheduled; skip if short.
        if committed.get(order["fabric"], 0) + order["fabric_units"] > \
                ins.fabric_supply.get(order["fabric"], 0):
            continue

        trial, mfree, mstyle = [], dict(machine_free), dict(machine_style)
        ready, feasible = 0, True

        for op in ins.required_ops(oid):
            best = None
            for wid, w in ins.workers.items():
                if op["type"] not in w["efficiency_percent"]:
                    continue
                dur = effective_minutes(op["base_min"], w["efficiency_percent"][op["type"]])
                for mid, m in ins.machines.items():
                    if op["type"] not in m["operation_types"]:
                        continue
                    setup = ins.setup_matrix[mstyle[mid]][order["style"]]
                    start = max(ready, mfree[mid] + setup, w["available_from_min"],
                                m["available_from_min"] + setup)
                    busy = worker_busy[wid] + [
                        (r["start"], r["end"]) for r in trial if r["worker_id"] == wid]
                    start = _worker_conflict_free(start, dur, busy)
                    end = start + dur
                    if end > min(w["available_until_min"], m["available_until_min"],
                                 ins.shift_end):
                        continue
                    cand = (end, dur, mid, wid, start, setup)
                    if best is None or cand < best:
                        best = cand
            if best is None:
                feasible = False
                break
            end, _dur, mid, wid, start, setup = best
            if setup:
                trial.append({"activity_type": "SETUP", "machine_id": mid,
                              "worker_id": "", "order_id": oid,
                              "operation_id": op["operation_id"],
                              "start": start - setup, "end": start})
            trial.append({"activity_type": "PROCESS", "machine_id": mid,
                          "worker_id": wid, "order_id": oid,
                          "operation_id": op["operation_id"],
                          "start": start, "end": end})
            mfree[mid], mstyle[mid], ready = end, order["style"], end

        if not feasible:
            continue

        # Respect the work-in-progress cap.
        procs = [r for r in trial if r["activity_type"] == "PROCESS"]
        span = (min(r["start"] for r in procs), max(r["end"] for r in procs))
        events = sorted(
            [(a, 1) for a, _ in open_intervals + [span]] +
            [(b, -1) for _, b in open_intervals + [span]],
            key=lambda e: (e[0], e[1]))
        cur = peak = 0
        for _t, delta in events:
            cur += delta
            peak = max(peak, cur)
        if peak > ins.max_open_orders:
            continue

        open_intervals.append(span)
        committed[order["fabric"]] = committed.get(order["fabric"], 0) + order["fabric_units"]
        rows.extend(trial)
        for r in trial:
            if r["activity_type"] == "PROCESS":
                worker_busy[r["worker_id"]].append((r["start"], r["end"]))
        machine_free, machine_style = mfree, mstyle

    for r in rows:
        r["_line"] = -1
    return rows


def main(data_dir, out_dir, policy="edd"):
    ins = Instance(data_dir)
    rows = greedy(ins, POLICIES[policy])
    metrics = verify_schedule(ins, rows)
    for r in rows:
        r.pop("_line", None)
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    with (out / "schedule.csv").open("w", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=CSV_COLUMNS)
        writer.writeheader()
        writer.writerows(rows)
    (out / "report.json").write_text(json.dumps(metrics, indent=2) + "\n")
    return metrics


if __name__ == "__main__":
    m = main(sys.argv[1], sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else "edd")
    print(json.dumps(m["objective"], indent=2))

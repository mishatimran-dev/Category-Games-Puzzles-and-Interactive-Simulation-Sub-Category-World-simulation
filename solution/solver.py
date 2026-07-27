"""Reference solver: exact lexicographic optimization with CP-SAT.

Stages (earlier stages dominate):
  1. max completed Tier-1 orders     4. min total weighted tardiness
  2. max completed Tier-2 orders     5. min unfinished base minutes
  3. max completed Tier-3 orders     6. min setup/changeover minutes

Every stage is solved to proven optimality, then pinned as a hard
constraint before the next stage runs.
"""

import csv
import json
import sys
from pathlib import Path

from ortools.sat.python import cp_model

sys.path.insert(0, str(Path(__file__).resolve().parent))
from verifier_core import Instance, effective_minutes, verify_schedule, CSV_COLUMNS


def build_model(ins):
    model = cp_model.CpModel()
    H = ins.shift_end

    ops = []          # list of dicts, one per required operation
    by_order = {}     # order_id -> [op dict in chain order]
    for oid in sorted(ins.orders):
        chain = ins.required_ops(oid)
        by_order[oid] = []
        for pos, op in enumerate(chain):
            o = {
                "order_id": oid, "pos": pos, "op": op,
                "style": ins.orders[oid]["style"],
            }
            ops.append(o)
            by_order[oid].append(o)

    for o in ops:
        opid = o["op"]["operation_id"]
        o["performed"] = model.NewBoolVar(f"perf_{opid}")
        o["start"] = model.NewIntVar(0, H, f"start_{opid}")
        o["end"] = model.NewIntVar(0, H, f"end_{opid}")
        o["dur"] = model.NewIntVar(1, H, f"dur_{opid}")
        model.Add(o["end"] == o["start"] + o["dur"])

        # Worker selection.
        o["bw"] = {}
        for wid, w in ins.workers.items():
            if o["op"]["type"] not in w["efficiency_percent"]:
                continue
            b = model.NewBoolVar(f"bw_{opid}_{wid}")
            o["bw"][wid] = b
            d = effective_minutes(o["op"]["base_min"], w["efficiency_percent"][o["op"]["type"]])
            model.Add(o["dur"] == d).OnlyEnforceIf(b)
            model.Add(o["start"] >= w["available_from_min"]).OnlyEnforceIf(b)
            model.Add(o["end"] <= w["available_until_min"]).OnlyEnforceIf(b)
        model.Add(sum(o["bw"].values()) == 1).OnlyEnforceIf(o["performed"])
        model.Add(sum(o["bw"].values()) == 0).OnlyEnforceIf(o["performed"].Not())

        # Machine selection.
        o["bm"] = {}
        for mid, m in ins.machines.items():
            if o["op"]["type"] not in m["operation_types"]:
                continue
            b = model.NewBoolVar(f"bm_{opid}_{mid}")
            o["bm"][mid] = b
            model.Add(o["start"] >= m["available_from_min"]).OnlyEnforceIf(b)
            model.Add(o["end"] <= m["available_until_min"]).OnlyEnforceIf(b)
        model.Add(sum(o["bm"].values()) == 1).OnlyEnforceIf(o["performed"])
        model.Add(sum(o["bm"].values()) == 0).OnlyEnforceIf(o["performed"].Not())

    # Precedence within each order: performed ops form a prefix of the chain.
    for oid, chain in by_order.items():
        for i in range(1, len(chain)):
            model.AddImplication(chain[i]["performed"], chain[i - 1]["performed"])
            model.Add(chain[i]["start"] >= chain[i - 1]["end"]).OnlyEnforceIf(
                chain[i]["performed"])

    # Worker no-overlap.
    for wid in ins.workers:
        intervals = []
        for o in ops:
            if wid in o["bw"]:
                intervals.append(model.NewOptionalIntervalVar(
                    o["start"], o["dur"], o["end"], o["bw"][wid],
                    f"iv_{o['op']['operation_id']}_{wid}"))
        if intervals:
            model.AddNoOverlap(intervals)

    # Machine sequencing with sequence-dependent setups (circuit per machine).
    setup_terms = []
    for mid, m in ins.machines.items():
        cand = [o for o in ops if mid in o["bm"]]
        if not cand:
            continue
        n = len(cand)
        arcs = []
        lits = []
        unused = model.NewBoolVar(f"unused_{mid}")
        arcs.append((0, 0, unused))
        for i, o in enumerate(cand, start=1):
            arcs.append((i, i, o["bm"][mid].Not()))
            lit_start = model.NewBoolVar(f"arc_{mid}_0_{i}")
            arcs.append((0, i, lit_start))
            first_setup = ins.setup_matrix["IDLE"][o["style"]]
            model.Add(o["start"] >= m["available_from_min"] + first_setup).OnlyEnforceIf(lit_start)
            if first_setup:
                setup_terms.append((lit_start, first_setup, mid, o, "IDLE"))
            arcs.append((i, 0, model.NewBoolVar(f"arc_{mid}_{i}_0")))
        for i, oi in enumerate(cand, start=1):
            for j, oj in enumerate(cand, start=1):
                if i == j:
                    continue
                lit = model.NewBoolVar(f"arc_{mid}_{i}_{j}")
                arcs.append((i, j, lit))
                tr = ins.setup_matrix[oi["style"]][oj["style"]]
                model.Add(oj["start"] >= oi["end"] + tr).OnlyEnforceIf(lit)
                if tr:
                    setup_terms.append((lit, tr, mid, oj, oi["style"]))
        model.AddCircuit(arcs)

    # Material limits: fabric is committed when an order's first (CUT) op runs.
    for fabric, supply in ins.fabric_supply.items():
        terms = []
        for oid, order in ins.orders.items():
            if order["fabric"] == fabric:
                terms.append((order["fabric_units"], by_order[oid][0]["performed"]))
        if terms:
            model.Add(sum(u * b for u, b in terms) <= supply)

    # Work-in-progress cap: an order is open from the start of its first
    # scheduled op to the end of its last scheduled op.
    wip_intervals = []
    for oid, chain in by_order.items():
        pres = chain[0]["performed"]
        o_start = model.NewIntVar(0, H, f"open_s_{oid}")
        o_end = model.NewIntVar(0, H, f"open_e_{oid}")
        size = model.NewIntVar(0, H, f"open_len_{oid}")
        model.Add(o_start == chain[0]["start"]).OnlyEnforceIf(pres)
        for o in chain:
            model.Add(o_end >= o["end"]).OnlyEnforceIf(o["performed"])
        wip_intervals.append(model.NewOptionalIntervalVar(
            o_start, size, o_end, pres, f"open_iv_{oid}"))
    model.AddCumulative(wip_intervals, [1] * len(wip_intervals), ins.max_open_orders)

    # Completion / tardiness.
    tier_counts = {1: [], 2: [], 3: []}
    wt_terms = []
    unfinished_terms = []
    from verifier_core import PRIORITY_WEIGHTS
    for oid, chain in by_order.items():
        order = ins.orders[oid]
        completed = chain[-1]["performed"]
        tier_counts[order["tier"]].append(completed)
        t = model.NewIntVar(0, H, f"tard_{oid}")
        model.Add(t >= chain[-1]["end"] - order["due_min"]).OnlyEnforceIf(completed)
        model.Add(t == 0).OnlyEnforceIf(completed.Not())
        wt_terms.append(PRIORITY_WEIGHTS[order["tier"]] * t)
        for o in chain:
            unfinished_terms.append((o["op"]["base_min"], o["performed"]))

    # Busy-minute accounting for the idle objectives (stages 7 and 8).
    busy_vars = []
    for o in ops:
        busy = model.NewIntVar(0, H, f"busy_{o['op']['operation_id']}")
        model.Add(busy == o["dur"]).OnlyEnforceIf(o["performed"])
        model.Add(busy == 0).OnlyEnforceIf(o["performed"].Not())
        busy_vars.append(busy)
    worker_window_total = sum(
        w["available_until_min"] - w["available_from_min"] for w in ins.workers.values())
    machine_window_total = sum(
        m["available_until_min"] - m["available_from_min"] for m in ins.machines.values())
    setup_expr = sum(l * t for l, t, _m, _o, _s in setup_terms)

    objectives = [
        ("tier1_completed", "max", sum(tier_counts[1])),
        ("tier2_completed", "max", sum(tier_counts[2])),
        ("tier3_completed", "max", sum(tier_counts[3])),
        ("weighted_tardiness", "min", sum(wt_terms)),
        ("unfinished_base_minutes", "min",
         sum(b for b, _ in unfinished_terms)
         - sum(b * p for b, p in unfinished_terms)),
        ("setup_minutes", "min", setup_expr),
        ("worker_idle_minutes", "min", worker_window_total - sum(busy_vars)),
        ("machine_idle_minutes", "min",
         machine_window_total - sum(busy_vars) - setup_expr),
    ]
    return model, ops, objectives


def solve_lexicographic(ins, log=print):
    model, ops, objectives = build_model(ins)
    best = {}
    solver = None
    for name, sense, expr in objectives:
        if sense == "max":
            model.Maximize(expr)
        else:
            model.Minimize(expr)
        solver = cp_model.CpSolver()
        solver.parameters.num_workers = 8
        solver.parameters.random_seed = 20260727
        solver.parameters.max_time_in_seconds = 300
        status = solver.Solve(model)
        if status != cp_model.OPTIMAL:
            raise RuntimeError(f"stage {name}: not proven optimal (status={status})")
        val = int(solver.ObjectiveValue())
        best[name] = val
        log(f"  stage {name}: proven optimum = {val}")
        model.Add(expr == val)
    return solver, ops, best


def extract_schedule(ins, solver, ops):
    rows = []
    per_machine = {}
    for o in ops:
        if not solver.Value(o["performed"]):
            continue
        wid = next(w for w, b in o["bw"].items() if solver.Value(b))
        mid = next(m for m, b in o["bm"].items() if solver.Value(b))
        row = {
            "activity_type": "PROCESS", "machine_id": mid, "worker_id": wid,
            "order_id": o["order_id"], "operation_id": o["op"]["operation_id"],
            "start": solver.Value(o["start"]), "end": solver.Value(o["end"]),
            "style": o["style"],
        }
        rows.append(row)
        per_machine.setdefault(mid, []).append(row)

    setup_rows = []
    for mid, mrows in per_machine.items():
        mrows.sort(key=lambda r: r["start"])
        prev_style = "IDLE"
        for r in mrows:
            d = ins.setup_matrix[prev_style][r["style"]]
            if d:
                setup_rows.append({
                    "activity_type": "SETUP", "machine_id": mid, "worker_id": "",
                    "order_id": r["order_id"], "operation_id": r["operation_id"],
                    "start": r["start"] - d, "end": r["start"],
                })
            prev_style = r["style"]

    all_rows = rows + setup_rows
    all_rows.sort(key=lambda r: (r["start"], r["machine_id"], r["operation_id"]))
    for r in all_rows:
        r.pop("style", None)
    return all_rows


def main(data_dir, out_dir):
    ins = Instance(data_dir)
    print("solving lexicographic stages:")
    solver, ops, best = solve_lexicographic(ins)
    rows = extract_schedule(ins, solver, ops)

    for r in rows:
        r["_line"] = -1
    metrics = verify_schedule(ins, rows)
    for r in rows:
        r.pop("_line")

    for key, val in best.items():
        assert metrics["objective"][key] == val, (key, metrics["objective"][key], val)

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    with (out_dir / "schedule.csv").open("w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=CSV_COLUMNS)
        w.writeheader()
        w.writerows(rows)
    (out_dir / "report.json").write_text(json.dumps(metrics, indent=2) + "\n")
    print("objective tuple:", json.dumps(metrics["objective"], indent=2))
    return metrics


if __name__ == "__main__":
    data = sys.argv[1] if len(sys.argv) > 1 else "data"
    out = sys.argv[2] if len(sys.argv) > 2 else "."
    main(data, out)

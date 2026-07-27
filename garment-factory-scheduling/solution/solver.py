#!/usr/bin/env python3
"""Reference solver for the garment factory scheduling puzzle.

Builds an exact CP-SAT model of the full scheduling contract and optimizes the
published lexicographic objective one level at a time, proving optimality at
every level before pinning it and moving to the next. The final solution is
exported as /app/schedule.csv and /app/report.json.

The report is NOT taken from the model variables: the emitted schedule rows are
independently re-simulated by `reconstruct_report`, and the solver asserts that
the reconstruction matches the proven objective tuple before writing anything.

Deterministic: single search worker, fixed seed.
"""

import argparse
import csv
import json
import math
import os
import sys

from ortools.sat.python import cp_model

TIER_WEIGHTS = {1: 100, 2: 10, 3: 1}

LEVELS = [
    ("tier1_completed", "max"),
    ("tier2_completed", "max"),
    ("tier3_completed", "max"),
    ("weighted_tardiness", "min"),
    ("unfinished_minutes", "min"),
    ("setup_minutes", "min"),
    ("worker_idle_minutes", "min"),
    ("machine_idle_minutes", "min"),
]


def effective_time(base, eff):
    return (base * 100 + eff - 1) // eff


def load_data(data_dir):
    def read(name):
        with open(os.path.join(data_dir, name)) as f:
            return json.load(f)

    return {
        "factory": read("factory.json"),
        "machines": read("machines.json"),
        "workers": read("workers.json"),
        "setup": read("setup_times.json"),
        "orders": read("orders.json"),
    }


def build_tasks(data):
    """Expand each order into its scheduling chain, inserting the rework
    operation after the inspected operation when inspection_code % 5 == 0."""
    tasks = []  # list of dicts, chain order preserved per order
    for order in data["orders"]:
        rework_needed = order["inspection_code"] % 5 == 0
        chain = []
        for op in order["operations"]:
            chain.append(dict(op))
            if op["requires_inspection"] and rework_needed:
                rw = dict(order["rework_operation"])
                rw["requires_inspection"] = False
                rw["is_rework"] = True
                chain.append(rw)
        for pos, op in enumerate(chain):
            tasks.append(
                {
                    "order_id": order["order_id"],
                    "op_id": op["op_id"],
                    "type": op["type"],
                    "base_time": op["base_time"],
                    "is_rework": op.get("is_rework", False),
                    "chain_pos": pos,
                    "chain_len": len(chain),
                    "style": order["style"],
                }
            )
    return tasks


class Model:
    def __init__(self, data):
        self.data = data
        self.shift_end = data["factory"]["shift_end"]
        self.tasks = build_tasks(data)
        self.orders = {o["order_id"]: o for o in data["orders"]}
        self.machines = {m["machine_id"]: m for m in data["machines"]}
        self.workers = {w["worker_id"]: w for w in data["workers"]}
        self.setup = data["setup"]
        self.m = cp_model.CpModel()
        self._build()

    def _eligible_machines(self, task):
        return [
            mid
            for mid, m in self.machines.items()
            if task["type"] in m["operation_types"]
        ]

    def _eligible_workers(self, task):
        return [
            wid
            for wid, w in self.workers.items()
            if task["type"] in w["efficiency_percent"]
        ]

    def _build(self):
        m = self.m
        H = self.shift_end
        self.start = {}
        self.end = {}
        self.sched = {}
        self.pw = {}  # (ti, wid) -> presence bool
        self.qm = {}  # (ti, mid) -> presence bool

        order_chain = {}  # order_id -> [task index in chain order]
        for ti, t in enumerate(self.tasks):
            order_chain.setdefault(t["order_id"], []).append(ti)
        self.order_chain = order_chain

        worker_intervals = {wid: [] for wid in self.workers}

        for ti, t in enumerate(self.tasks):
            key = f"{t['order_id']}:{t['op_id']}"
            s = m.NewIntVar(0, H, f"s_{key}")
            e = m.NewIntVar(0, H, f"e_{key}")
            b = m.NewBoolVar(f"sched_{key}")
            self.start[ti], self.end[ti], self.sched[ti] = s, e, b
            m.Add(e == s).OnlyEnforceIf(b.Not())

            wps = []
            for wid in self._eligible_workers(t):
                w = self.workers[wid]
                dur = effective_time(t["base_time"], w["efficiency_percent"][t["type"]])
                p = m.NewBoolVar(f"w_{key}_{wid}")
                iv = m.NewOptionalIntervalVar(s, dur, e, p, f"ivw_{key}_{wid}")
                worker_intervals[wid].append(iv)
                m.Add(s >= w["available_from"]).OnlyEnforceIf(p)
                m.Add(e <= w["available_to"]).OnlyEnforceIf(p)
                self.pw[(ti, wid)] = p
                wps.append(p)
            m.Add(sum(wps) == b)

            qms = []
            for mid in self._eligible_machines(t):
                mach = self.machines[mid]
                q = m.NewBoolVar(f"m_{key}_{mid}")
                m.Add(s >= mach["available_from"]).OnlyEnforceIf(q)
                m.Add(e <= mach["available_to"]).OnlyEnforceIf(q)
                self.qm[(ti, mid)] = q
                qms.append(q)
            m.Add(sum(qms) == b)

        for wid, ivs in worker_intervals.items():
            if ivs:
                m.AddNoOverlap(ivs)

        # Chain precedence + monotone scheduling within each order.
        for oid, chain in order_chain.items():
            for a, bidx in zip(chain, chain[1:]):
                m.Add(self.start[bidx] >= self.end[a])
                m.AddImplication(self.sched[bidx], self.sched[a])

        # Machine circuits with sequence-dependent setups.
        self.setup_terms = []  # (literal, minutes, mid, task_index)
        for mid, mach in self.machines.items():
            nodes = [ti for ti in range(len(self.tasks)) if (ti, mid) in self.qm]
            if not nodes:
                continue
            arcs = []
            unused = m.NewBoolVar(f"unused_{mid}")
            arcs.append((0, 0, unused))
            for i, ti in enumerate(nodes, start=1):
                q = self.qm[(ti, mid)]
                arcs.append((i, i, q.Not()))
                # first on machine: setup from IDLE
                lit = m.NewBoolVar(f"first_{mid}_{ti}")
                arcs.append((0, i, lit))
                su = self.setup["IDLE"][self.tasks[ti]["style"]]
                m.Add(self.start[ti] >= mach["available_from"] + su).OnlyEnforceIf(lit)
                if su > 0:
                    self.setup_terms.append((lit, su, mid, ti))
                arcs.append((i, 0, m.NewBoolVar(f"last_{mid}_{ti}")))
            for i, ta in enumerate(nodes, start=1):
                for j, tb in enumerate(nodes, start=1):
                    if i == j:
                        continue
                    lit = m.NewBoolVar(f"arc_{mid}_{ta}_{tb}")
                    arcs.append((i, j, lit))
                    su = self.setup[self.tasks[ta]["style"]][self.tasks[tb]["style"]]
                    m.Add(self.start[tb] >= self.end[ta] + su).OnlyEnforceIf(lit)
                    if su > 0:
                        self.setup_terms.append((lit, su, mid, tb))
            m.AddCircuit(arcs)

        # Completion per order == last chain task scheduled.
        self.completed = {}
        for oid, chain in order_chain.items():
            self.completed[oid] = self.sched[chain[-1]]

        # WIP: open orders interval, closes at shift end when started but
        # not completed.
        wip_ivs = []
        for oid, chain in order_chain.items():
            first, last = chain[0], chain[-1]
            started = self.sched[first]
            comp = self.completed[oid]
            open_end = m.NewIntVar(0, H, f"open_end_{oid}")
            snc = m.NewBoolVar(f"started_incomplete_{oid}")
            m.AddBoolAnd([started, comp.Not()]).OnlyEnforceIf(snc)
            m.AddBoolOr([started.Not(), comp]).OnlyEnforceIf(snc.Not())
            m.Add(open_end == self.end[last]).OnlyEnforceIf(comp)
            m.Add(open_end == H).OnlyEnforceIf(snc)
            size = m.NewIntVar(0, H, f"open_size_{oid}")
            iv = m.NewOptionalIntervalVar(
                self.start[first], size, open_end, started, f"open_{oid}"
            )
            wip_ivs.append(iv)
        cap = self.data["factory"]["max_open_orders"]
        m.AddCumulative(wip_ivs, [1] * len(wip_ivs), cap)

        # Materials: committed when the order starts.
        budgets = self.data["factory"]["materials"]
        for mat, avail in budgets.items():
            terms = []
            for oid, chain in order_chain.items():
                units = self.orders[oid]["materials"].get(mat, 0)
                if units:
                    terms.append(units * self.sched[chain[0]])
            if terms:
                m.Add(sum(terms) <= avail)

        # ---- Objective expressions ----
        self.obj = {}
        for tier in (1, 2, 3):
            self.obj[f"tier{tier}_completed"] = sum(
                self.completed[oid]
                for oid, o in self.orders.items()
                if o["tier"] == tier
            )

        tard_terms = []
        for oid, chain in order_chain.items():
            o = self.orders[oid]
            comp = self.completed[oid]
            diff = m.NewIntVar(-H, H, f"diff_{oid}")
            m.Add(diff == self.end[chain[-1]] - o["due_time"])
            tmax = m.NewIntVar(0, H, f"tmax_{oid}")
            m.AddMaxEquality(tmax, [diff, 0])
            tard = m.NewIntVar(0, H, f"tard_{oid}")
            m.Add(tard == tmax).OnlyEnforceIf(comp)
            m.Add(tard == 0).OnlyEnforceIf(comp.Not())
            tard_terms.append(TIER_WEIGHTS[o["tier"]] * tard)
        self.obj["weighted_tardiness"] = sum(tard_terms)

        unfinished = []
        for ti, t in enumerate(self.tasks):
            if t["is_rework"]:
                # counts only when triggered (inspected op done) but incomplete
                chain = order_chain[t["order_id"]]
                pos = chain.index(ti)
                inspected = self.sched[chain[pos - 1]]
                unfinished.append(t["base_time"] * (inspected - self.sched[ti]))
            else:
                unfinished.append(t["base_time"] * (1 - self.sched[ti]))
        self.obj["unfinished_minutes"] = sum(unfinished)

        self.obj["setup_minutes"] = sum(
            lit * su for lit, su, _, _ in self.setup_terms
        )

        worker_busy = {}
        for wid, w in self.workers.items():
            terms = []
            for ti, t in enumerate(self.tasks):
                if (ti, wid) in self.pw:
                    dur = effective_time(
                        t["base_time"], w["efficiency_percent"][t["type"]]
                    )
                    terms.append(dur * self.pw[(ti, wid)])
            worker_busy[wid] = sum(terms) if terms else 0
        self.worker_busy = worker_busy
        total_window_w = sum(
            w["available_to"] - w["available_from"] for w in self.workers.values()
        )
        self.obj["worker_idle_minutes"] = total_window_w - sum(worker_busy.values())

        machine_proc = {}
        for mid in self.machines:
            terms = []
            for ti, t in enumerate(self.tasks):
                if (ti, mid) not in self.qm:
                    continue
                q = self.qm[(ti, mid)]
                for wid in self._eligible_workers(t):
                    p = self.pw[(ti, wid)]
                    both = m.NewBoolVar(f"mw_{ti}_{mid}_{wid}")
                    m.AddBoolAnd([q, p]).OnlyEnforceIf(both)
                    m.AddBoolOr([q.Not(), p.Not()]).OnlyEnforceIf(both.Not())
                    dur = effective_time(
                        t["base_time"],
                        self.workers[wid]["efficiency_percent"][t["type"]],
                    )
                    terms.append(dur * both)
            machine_proc[mid] = sum(terms) if terms else 0
        self.machine_proc = machine_proc
        total_window_m = sum(
            mm["available_to"] - mm["available_from"] for mm in self.machines.values()
        )
        self.obj["machine_idle_minutes"] = (
            total_window_m
            - sum(machine_proc.values())
            - self.obj["setup_minutes"]
        )

    def solve_lexicographic(self, log=print):
        tuple_vals = {}
        solver = None
        for name, sense in LEVELS:
            if sense == "max":
                self.m.Maximize(self.obj[name])
            else:
                self.m.Minimize(self.obj[name])
            solver = cp_model.CpSolver()
            solver.parameters.num_search_workers = 1
            solver.parameters.random_seed = 0
            solver.parameters.max_time_in_seconds = 600
            status = solver.Solve(self.m)
            if status != cp_model.OPTIMAL:
                raise RuntimeError(
                    f"level {name}: expected proven optimum, got "
                    f"{solver.StatusName(status)}"
                )
            val = int(round(solver.ObjectiveValue()))
            tuple_vals[name] = val
            log(f"  level {name}: proven optimum = {val}")
            self.m.Add(self.obj[name] == val)
        self.solver = solver
        return tuple_vals

    def extract_schedule(self):
        """Return schedule rows from the final solved model."""
        sv = self.solver
        rows = []
        # machine sequences for setup reconstruction
        for mid, mach in self.machines.items():
            seq = []
            for ti in range(len(self.tasks)):
                if (ti, mid) in self.qm and sv.Value(self.qm[(ti, mid)]):
                    seq.append(ti)
            seq.sort(key=lambda ti: sv.Value(self.start[ti]))
            state = "IDLE"
            for ti in seq:
                t = self.tasks[ti]
                su = self.setup[state][t["style"]]
                start = sv.Value(self.start[ti])
                end = sv.Value(self.end[ti])
                wid = next(
                    w
                    for w in self._eligible_workers(t)
                    if sv.Value(self.pw[(ti, w)])
                )
                if su > 0:
                    rows.append(
                        {
                            "activity": "setup",
                            "order_id": t["order_id"],
                            "op_id": t["op_id"],
                            "machine_id": mid,
                            "worker_id": "",
                            "start": start - su,
                            "end": start,
                        }
                    )
                rows.append(
                    {
                        "activity": "rework" if t["is_rework"] else "process",
                        "order_id": t["order_id"],
                        "op_id": t["op_id"],
                        "machine_id": mid,
                        "worker_id": wid,
                        "start": start,
                        "end": end,
                    }
                )
                state = t["style"]
        rows.sort(key=lambda r: (r["start"], r["machine_id"], r["activity"]))
        return rows


def reconstruct_report(rows, data):
    """Independent re-simulation of a schedule's metrics from its rows."""
    factory = data["factory"]
    H = factory["shift_end"]
    orders = {o["order_id"]: o for o in data["orders"]}
    workers = {w["worker_id"]: w for w in data["workers"]}
    machines = {m["machine_id"]: m for m in data["machines"]}

    proc_rows = [r for r in rows if r["activity"] in ("process", "rework")]
    setup_rows = [r for r in rows if r["activity"] == "setup"]

    completed_ops = {}  # order -> {op_id: end}
    for r in proc_rows:
        completed_ops.setdefault(r["order_id"], {})[r["op_id"]] = r["end"]

    order_info = {}
    tier_counts = {1: 0, 2: 0, 3: 0}
    weighted_tardiness = 0
    unfinished = 0
    for oid, o in orders.items():
        done = completed_ops.get(oid, {})
        rework_needed = o["inspection_code"] % 5 == 0
        insp_op = next(op for op in o["operations"] if op["requires_inspection"])
        rework_triggered = rework_needed and insp_op["op_id"] in done
        required = [op["op_id"] for op in o["operations"]]
        if rework_triggered:
            required.append(o["rework_operation"]["op_id"])
        complete = all(op in done for op in required)
        started = len(done) > 0
        for op in o["operations"]:
            if op["op_id"] not in done:
                unfinished += op["base_time"]
        if rework_triggered and o["rework_operation"]["op_id"] not in done:
            unfinished += o["rework_operation"]["base_time"]
        if complete:
            ctime = max(done[op] for op in required)
            tard = max(0, ctime - o["due_time"])
            tier_counts[o["tier"]] += 1
            weighted_tardiness += TIER_WEIGHTS[o["tier"]] * tard
            order_info[oid] = {
                "status": "completed",
                "completion_time": ctime,
                "tardiness": tard,
                "rework_triggered": rework_triggered,
            }
        else:
            order_info[oid] = {
                "status": "started_incomplete" if started else "not_started",
                "completion_time": None,
                "tardiness": None,
                "rework_triggered": rework_triggered,
            }

    setup_minutes = sum(r["end"] - r["start"] for r in setup_rows)
    worker_busy = {wid: 0 for wid in workers}
    for r in proc_rows:
        worker_busy[r["worker_id"]] += r["end"] - r["start"]
    machine_busy = {mid: 0 for mid in machines}
    for r in proc_rows + setup_rows:
        machine_busy[r["machine_id"]] += r["end"] - r["start"]

    worker_idle = sum(
        (w["available_to"] - w["available_from"]) - worker_busy[wid]
        for wid, w in workers.items()
    )
    machine_idle = sum(
        (m["available_to"] - m["available_from"]) - machine_busy[mid]
        for mid, m in machines.items()
    )

    objective = {
        "tier1_completed": tier_counts[1],
        "tier2_completed": tier_counts[2],
        "tier3_completed": tier_counts[3],
        "weighted_tardiness": weighted_tardiness,
        "unfinished_minutes": unfinished,
        "setup_minutes": setup_minutes,
        "worker_idle_minutes": worker_idle,
        "machine_idle_minutes": machine_idle,
    }
    return {
        "orders": order_info,
        "objective": objective,
        "utilization": {
            "worker_busy_minutes": worker_busy,
            "machine_busy_minutes": machine_busy,
        },
    }


def write_outputs(rows, report, out_dir):
    with open(os.path.join(out_dir, "schedule.csv"), "w", newline="") as f:
        w = csv.DictWriter(
            f,
            fieldnames=[
                "activity",
                "order_id",
                "op_id",
                "machine_id",
                "worker_id",
                "start",
                "end",
            ],
        )
        w.writeheader()
        for r in rows:
            w.writerow(r)
    with open(os.path.join(out_dir, "report.json"), "w") as f:
        json.dump(report, f, indent=2)
        f.write("\n")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default="/app/data")
    ap.add_argument("--out", default="/app")
    args = ap.parse_args()

    data = load_data(args.data)
    model = Model(data)
    print("solving lexicographic objective:")
    tuple_vals = model.solve_lexicographic()
    rows = model.extract_schedule()
    report = reconstruct_report(rows, data)
    for name, _ in LEVELS:
        if report["objective"][name] != tuple_vals[name]:
            raise RuntimeError(
                f"self-check failed at {name}: model={tuple_vals[name]} "
                f"reconstructed={report['objective'][name]}"
            )
    write_outputs(rows, report, args.out)
    print("objective tuple:", [tuple_vals[n] for n, _ in LEVELS])
    print(f"wrote {args.out}/schedule.csv and {args.out}/report.json")


if __name__ == "__main__":
    main()

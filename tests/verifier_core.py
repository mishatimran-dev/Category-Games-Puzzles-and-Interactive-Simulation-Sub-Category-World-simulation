"""Independent timeline reconstruction and validation for the garment factory
scheduling puzzle.

This module is the single source of truth for feasibility and metric
computation.  It trusts nothing from report.json: every metric is recomputed
from schedule.csv plus the pristine instance data.

All times are integer minutes from the start of the shift.  Every activity
interval is half-open: [start, end).
"""

import csv
import json
import math
from pathlib import Path

PRIORITY_WEIGHTS = {1: 100, 2: 10, 3: 1}

CSV_COLUMNS = [
    "activity_type", "machine_id", "worker_id",
    "order_id", "operation_id", "start", "end",
]

REPORT_OBJECTIVE_KEYS = [
    "tier1_completed", "tier2_completed", "tier3_completed",
    "weighted_tardiness", "unfinished_base_minutes", "setup_minutes",
    "worker_idle_minutes", "machine_idle_minutes",
]


class VerificationError(Exception):
    """Raised when the submitted schedule violates a hard constraint."""


def ceil_div(a, b):
    return -(-a // b)


def effective_minutes(base_min, efficiency_percent):
    return ceil_div(base_min * 100, efficiency_percent)


class Instance:
    def __init__(self, data_dir):
        data_dir = Path(data_dir)
        self.factory = json.loads((data_dir / "factory.json").read_text())
        self.setup_matrix = json.loads(
            (data_dir / "setup_matrix.json").read_text())["matrix"]
        self.machines = {
            m["machine_id"]: m
            for m in json.loads((data_dir / "machines.json").read_text())["machines"]
        }
        self.workers = {
            w["worker_id"]: w
            for w in json.loads((data_dir / "workers.json").read_text())["workers"]
        }
        self.orders = {
            o["order_id"]: o
            for o in json.loads((data_dir / "orders.json").read_text())["orders"]
        }
        self.shift_end = self.factory["shift_end_min"]
        self.max_open_orders = self.factory["max_open_orders"]
        self.fabric_supply = self.factory["fabric_supply"]

    def rework_required(self, order_id):
        return self.orders[order_id]["inspection_code"] % 5 == 0

    def required_ops(self, order_id):
        """Ordered chain of required operations for the order, with the
        deterministic rework operation inserted immediately after INSPECT
        when the inspection code triggers it."""
        order = self.orders[order_id]
        chain = []
        for op in order["operations"]:
            chain.append(op)
            if op["type"] == "INSPECT" and self.rework_required(order_id):
                chain.append(order["rework_operation"])
        return chain

    def op_index(self):
        """operation_id -> (order_id, position_in_chain, op_dict)"""
        idx = {}
        for oid in self.orders:
            for pos, op in enumerate(self.required_ops(oid)):
                idx[op["operation_id"]] = (oid, pos, op)
        return idx


def read_schedule_csv(path):
    path = Path(path)
    if not path.exists():
        raise VerificationError(f"missing schedule file: {path}")
    with path.open(newline="") as fh:
        reader = csv.DictReader(fh)
        if reader.fieldnames != CSV_COLUMNS:
            raise VerificationError(
                f"schedule.csv header must be exactly {','.join(CSV_COLUMNS)}; "
                f"got {reader.fieldnames}")
        rows = []
        for lineno, raw in enumerate(reader, start=2):
            if any(raw.get(c) is None for c in CSV_COLUMNS):
                raise VerificationError(f"schedule.csv line {lineno}: wrong column count")
            row = {k: (raw[k] or "").strip() for k in CSV_COLUMNS}
            if row["activity_type"] not in ("PROCESS", "SETUP"):
                raise VerificationError(
                    f"schedule.csv line {lineno}: activity_type must be PROCESS or SETUP")
            for key in ("start", "end"):
                try:
                    row[key] = int(row[key])
                except ValueError:
                    raise VerificationError(
                        f"schedule.csv line {lineno}: {key} must be an integer minute")
            row["_line"] = lineno
            rows.append(row)
    return rows


def verify_schedule(instance, rows):
    """Validate every hard constraint and return recomputed metrics.

    Raises VerificationError on the first violation found.
    """
    ins = instance
    op_index = ins.op_index()

    process_rows = [r for r in rows if r["activity_type"] == "PROCESS"]
    setup_rows = [r for r in rows if r["activity_type"] == "SETUP"]

    # ---- Basic row sanity -------------------------------------------------
    seen_ops = {}
    for r in process_rows:
        opid = r["operation_id"]
        if opid not in op_index:
            raise VerificationError(
                f"line {r['_line']}: unknown or non-required operation '{opid}' "
                "(rework operations exist only for orders whose inspection code "
                "is divisible by 5)")
        oid, _pos, op = op_index[opid]
        if r["order_id"] != oid:
            raise VerificationError(
                f"line {r['_line']}: operation {opid} belongs to order {oid}, "
                f"not {r['order_id']}")
        if opid in seen_ops:
            raise VerificationError(f"operation {opid} is scheduled more than once")
        seen_ops[opid] = r

        if r["machine_id"] not in ins.machines:
            raise VerificationError(f"line {r['_line']}: unknown machine {r['machine_id']}")
        if r["worker_id"] not in ins.workers:
            raise VerificationError(f"line {r['_line']}: unknown worker {r['worker_id']}")

        machine = ins.machines[r["machine_id"]]
        worker = ins.workers[r["worker_id"]]
        if op["type"] not in machine["operation_types"]:
            raise VerificationError(
                f"line {r['_line']}: machine {r['machine_id']} cannot perform {op['type']}")
        if op["type"] not in worker["efficiency_percent"]:
            raise VerificationError(
                f"line {r['_line']}: worker {r['worker_id']} cannot perform {op['type']}")

        expected = effective_minutes(op["base_min"], worker["efficiency_percent"][op["type"]])
        if r["end"] - r["start"] != expected:
            raise VerificationError(
                f"line {r['_line']}: {opid} with worker {r['worker_id']} must take exactly "
                f"{expected} minutes (ceil({op['base_min']}*100/"
                f"{worker['efficiency_percent'][op['type']]})); got {r['end'] - r['start']}")

        if r["start"] < worker["available_from_min"] or r["end"] > worker["available_until_min"]:
            raise VerificationError(
                f"line {r['_line']}: {opid} lies outside worker {r['worker_id']} "
                f"availability [{worker['available_from_min']}, {worker['available_until_min']}]")
        if r["start"] < machine["available_from_min"] or r["end"] > machine["available_until_min"]:
            raise VerificationError(
                f"line {r['_line']}: {opid} lies outside machine {r['machine_id']} "
                f"availability [{machine['available_from_min']}, {machine['available_until_min']}]")
        if r["start"] < 0 or r["end"] > ins.shift_end:
            raise VerificationError(f"line {r['_line']}: {opid} lies outside the shift")

    for r in setup_rows:
        if r["worker_id"] != "":
            raise VerificationError(
                f"line {r['_line']}: setups in this factory are not worker-assisted; "
                "worker_id must be empty on SETUP rows")
        if r["machine_id"] not in ins.machines:
            raise VerificationError(f"line {r['_line']}: unknown machine {r['machine_id']}")
        if r["end"] <= r["start"]:
            raise VerificationError(f"line {r['_line']}: SETUP row must have end > start")
        machine = ins.machines[r["machine_id"]]
        if r["start"] < machine["available_from_min"] or r["end"] > machine["available_until_min"]:
            raise VerificationError(
                f"line {r['_line']}: setup lies outside machine {r['machine_id']} availability")

    # ---- Per-machine timeline: overlap + setup/changeover correctness -----
    setup_minutes = 0
    for mid, machine in ins.machines.items():
        mrows = sorted(
            [r for r in rows if r["machine_id"] == mid],
            key=lambda r: (r["start"], r["end"]))
        for a, b in zip(mrows, mrows[1:]):
            if a["end"] > b["start"]:
                raise VerificationError(
                    f"machine {mid}: activities overlap at lines {a['_line']} and {b['_line']}")

        mprocess = [r for r in mrows if r["activity_type"] == "PROCESS"]
        msetups = [r for r in mrows if r["activity_type"] == "SETUP"]
        used_setups = set()
        prev_style = "IDLE"
        prev_end = machine["available_from_min"]
        for r in mprocess:
            style = ins.orders[r["order_id"]]["style"]
            required = ins.setup_matrix[prev_style][style]
            if required > 0:
                match = [
                    s for s in msetups
                    if s["order_id"] == r["order_id"]
                    and s["operation_id"] == r["operation_id"]
                    and id(s) not in used_setups
                ]
                if not match:
                    raise VerificationError(
                        f"machine {mid}: changeover {prev_style}->{style} before "
                        f"{r['operation_id']} requires a SETUP row of {required} minutes")
                s = match[0]
                used_setups.add(id(s))
                if s["end"] - s["start"] != required:
                    raise VerificationError(
                        f"machine {mid}: setup before {r['operation_id']} must take exactly "
                        f"{required} minutes ({prev_style}->{style}); got {s['end'] - s['start']}")
                if s["end"] > r["start"]:
                    raise VerificationError(
                        f"machine {mid}: setup before {r['operation_id']} must finish "
                        "before processing begins")
                if s["start"] < prev_end:
                    raise VerificationError(
                        f"machine {mid}: setup before {r['operation_id']} starts before the "
                        "preceding activity on that machine has finished")
                setup_minutes += required
            prev_style = style
            prev_end = r["end"]
        unused = [s for s in msetups if id(s) not in used_setups]
        if unused:
            raise VerificationError(
                f"machine {mid}: SETUP row at line {unused[0]['_line']} does not correspond "
                "to any required changeover (zero-minute transitions must not have SETUP rows)")

    # ---- Per-worker overlap ----------------------------------------------
    for wid in ins.workers:
        wrows = sorted(
            [r for r in process_rows if r["worker_id"] == wid],
            key=lambda r: (r["start"], r["end"]))
        for a, b in zip(wrows, wrows[1:]):
            if a["end"] > b["start"]:
                raise VerificationError(
                    f"worker {wid}: activities overlap at lines {a['_line']} and {b['_line']}")

    # ---- Precedence: scheduled ops must form a prefix of each chain -------
    for oid in ins.orders:
        chain = ins.required_ops(oid)
        scheduled = [op["operation_id"] in seen_ops for op in chain]
        if any(scheduled[i] and not scheduled[i - 1] for i in range(1, len(chain))):
            raise VerificationError(
                f"order {oid}: an operation is scheduled while an earlier operation in "
                "its chain is not (precedence violated)")
        for i in range(1, len(chain)):
            if scheduled[i]:
                prev = seen_ops[chain[i - 1]["operation_id"]]
                cur = seen_ops[chain[i]["operation_id"]]
                if cur["start"] < prev["end"]:
                    raise VerificationError(
                        f"order {oid}: {chain[i]['operation_id']} starts before "
                        f"{chain[i-1]['operation_id']} finishes")

    # ---- Material limits --------------------------------------------------
    usage = {}
    for oid, order in ins.orders.items():
        cut_id = ins.required_ops(oid)[0]["operation_id"]
        if cut_id in seen_ops:
            usage[order["fabric"]] = usage.get(order["fabric"], 0) + order["fabric_units"]
    for fabric, used in usage.items():
        supply = ins.fabric_supply.get(fabric, 0)
        if used > supply:
            raise VerificationError(
                f"fabric {fabric}: {used} units consumed but only {supply} available")

    # ---- Work-in-progress cap --------------------------------------------
    events = []
    for oid in ins.orders:
        oprows = [seen_ops[op["operation_id"]] for op in ins.required_ops(oid)
                  if op["operation_id"] in seen_ops]
        if oprows:
            open_start = min(r["start"] for r in oprows)
            open_end = max(r["end"] for r in oprows)
            events.append((open_start, 1))
            events.append((open_end, -1))
    events.sort(key=lambda e: (e[0], e[1]))  # closings processed before openings
    concurrent = 0
    for _t, delta in events:
        concurrent += delta
        if concurrent > ins.max_open_orders:
            raise VerificationError(
                f"more than {ins.max_open_orders} orders are open (started but not "
                "finished) at the same time")

    # ---- Metrics ----------------------------------------------------------
    tier_completed = {1: 0, 2: 0, 3: 0}
    weighted_tardiness = 0
    unfinished = 0
    order_report = {}
    for oid, order in sorted(ins.orders.items()):
        chain = ins.required_ops(oid)
        done = all(op["operation_id"] in seen_ops for op in chain)
        if done:
            completion = max(seen_ops[op["operation_id"]]["end"] for op in chain)
            tard = max(0, completion - order["due_min"])
            wt = PRIORITY_WEIGHTS[order["tier"]] * tard
            tier_completed[order["tier"]] += 1
            weighted_tardiness += wt
            order_report[oid] = {
                "completed": True, "completion_min": completion,
                "tardiness_min": tard, "weighted_tardiness": wt,
            }
        else:
            missing = sum(op["base_min"] for op in chain
                          if op["operation_id"] not in seen_ops)
            unfinished += missing
            order_report[oid] = {
                "completed": False, "completion_min": None,
                "tardiness_min": 0, "weighted_tardiness": 0,
            }

    worker_busy = {wid: 0 for wid in ins.workers}
    for r in process_rows:
        worker_busy[r["worker_id"]] += r["end"] - r["start"]
    worker_idle = sum(
        (w["available_until_min"] - w["available_from_min"]) - worker_busy[wid]
        for wid, w in ins.workers.items())

    machine_busy = {mid: 0 for mid in ins.machines}
    for r in rows:
        machine_busy[r["machine_id"]] += r["end"] - r["start"]
    machine_idle = sum(
        (m["available_until_min"] - m["available_from_min"]) - machine_busy[mid]
        for mid, m in ins.machines.items())

    objective = {
        "tier1_completed": tier_completed[1],
        "tier2_completed": tier_completed[2],
        "tier3_completed": tier_completed[3],
        "weighted_tardiness": weighted_tardiness,
        "unfinished_base_minutes": unfinished,
        "setup_minutes": setup_minutes,
        "worker_idle_minutes": worker_idle,
        "machine_idle_minutes": machine_idle,
    }
    return {"orders": order_report, "objective": objective}

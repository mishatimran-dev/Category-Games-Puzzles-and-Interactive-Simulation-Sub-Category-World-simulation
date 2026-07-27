"""Verifier for the garment factory scheduling puzzle.

Reconstructs the full production timeline from /app/output/schedule.csv and
checks every hard constraint of the published contract, recomputes the
objective tuple from scratch, cross-checks report.json against the
reconstruction, and finally compares the tuple against the proven optimum
under the tolerances published in /app/data/instance_meta.json.

The verifier never trusts any total reported by the agent.
"""

import csv
import json
import os
import shutil
import subprocess
import sys

import pytest

APP_DIR = os.environ.get("GF_APP_DIR", "/app")
DATA_DIR = os.path.join(APP_DIR, "data")
OUT_DIR = os.path.join(APP_DIR, "output")

TIER_WEIGHT = {1: 100, 2: 10, 3: 1}

# Proven optimal objective tuple for instance gf-01, established with an
# exhaustive branch-and-bound over all machine sequences (see solution).
EXPECTED = {
    "tier1_completed": 2,
    "tier2_completed": 2,
    "tier3_completed": 0,
    "weighted_tardiness": 0,
    "unfinished_minutes": 170,
    "setup_minutes": 77,
    "worker_idle_minutes": 287,
    "machine_idle_minutes": 279,
}

MAXIMIZE_EXACT = ["tier1_completed", "tier2_completed", "tier3_completed"]


def ceil_time(base, eff):
    return -((-base * 100) // eff)


# ---------------------------------------------------------------------------
# Model
# ---------------------------------------------------------------------------

class ModelData:
    def __init__(self):
        with open(os.path.join(DATA_DIR, "orders.json")) as f:
            self.orders = {o["order_id"]: o for o in json.load(f)}
        with open(os.path.join(DATA_DIR, "workers.json")) as f:
            self.workers = {w["worker_id"]: w for w in json.load(f)}
        with open(os.path.join(DATA_DIR, "machines.json")) as f:
            self.machines = {m["machine_id"]: m for m in json.load(f)}
        with open(os.path.join(DATA_DIR, "limits.json")) as f:
            self.limits = json.load(f)
        with open(os.path.join(DATA_DIR, "instance_meta.json")) as f:
            self.meta = json.load(f)

        self.shift_end = self.limits["shift_end"]
        self.wip_cap = self.limits["wip_cap"]

        self.op_lookup = {}   # op_id -> (order_id, type, base_time)
        self.chain = {}       # order_id -> expanded op chain (rework included
                              # only for orders whose code triggers rework)
        self.rework = {}
        for oid, o in self.orders.items():
            trig = o["inspection_code"] % 5 == 0
            self.rework[oid] = trig
            chain = []
            for op in o["operations"]:
                self.op_lookup[op["op_id"]] = (oid, op["type"], op["base_time"])
                chain.append(op["op_id"])
                if op["type"] == "INSPECT" and trig:
                    rw = o["rework_operation"]
                    self.op_lookup[rw["op_id"]] = (oid, rw["type"], rw["base_time"])
                    chain.append(rw["op_id"])
            self.chain[oid] = chain


MODEL = ModelData()
_CACHE = {}


# ---------------------------------------------------------------------------
# Reconstruction
# ---------------------------------------------------------------------------

class Row:
    __slots__ = ("kind", "mid", "wid", "oid", "op", "style", "start", "end")

    def __init__(self, kind, mid, wid, oid, op, style, start, end):
        self.kind, self.mid, self.wid = kind, mid, wid
        self.oid, self.op, self.style = oid, op, style
        self.start, self.end = start, end

    def __repr__(self):
        return (f"{self.kind} {self.mid}/{self.wid or '-'} {self.op} "
                f"[{self.start},{self.end})")


def parse_schedule():
    path = os.path.join(OUT_DIR, "schedule.csv")
    assert os.path.isfile(path), "missing /app/output/schedule.csv"
    with open(path, newline="") as f:
        reader = csv.reader(f)
        header = next(reader, None)
        assert header == ["activity", "machine_id", "worker_id", "order_id",
                          "op_id", "style", "start", "end"], \
            f"bad schedule.csv header: {header}"
        rows = []
        for i, raw in enumerate(reader, start=2):
            assert len(raw) == 8, f"line {i}: expected 8 fields, got {len(raw)}"
            kind, mid, wid, oid, op, style, s, e = raw
            assert kind in ("SETUP", "PROC"), f"line {i}: bad activity {kind!r}"
            assert mid in MODEL.machines, f"line {i}: unknown machine {mid!r}"
            assert oid in MODEL.orders, f"line {i}: unknown order {oid!r}"
            assert op in MODEL.op_lookup, f"line {i}: unknown op {op!r}"
            assert MODEL.op_lookup[op][0] == oid, \
                f"line {i}: op {op} does not belong to order {oid}"
            assert style == MODEL.orders[oid]["style"], \
                f"line {i}: style {style!r} != order style"
            assert s.lstrip("-").isdigit() and e.lstrip("-").isdigit(), \
                f"line {i}: non-integer times"
            start, end = int(s), int(e)
            assert 0 <= start < end <= MODEL.shift_end, \
                f"line {i}: bad interval [{start},{end})"
            if wid:
                assert wid in MODEL.workers, f"line {i}: unknown worker {wid!r}"
            rows.append(Row(kind, mid, wid, oid, op, style, start, end))
    return rows


def reconstruct():
    """Validate the schedule and return independently computed metrics."""
    if "result" in _CACHE:
        return _CACHE["result"]

    rows = parse_schedule()
    procs = [r for r in rows if r.kind == "PROC"]
    setups = [r for r in rows if r.kind == "SETUP"]

    # --- each operation processed at most once, rework legality ------------
    seen = set()
    for r in procs:
        assert r.op not in seen, f"operation {r.op} processed more than once"
        seen.add(r.op)
        typ = MODEL.op_lookup[r.op][1]
        if typ == "REWORK":
            assert MODEL.rework[r.oid], \
                f"{r.op}: rework scheduled but inspection_code does not " \
                f"trigger rework for {r.oid}"
    op_end = {r.op: r.end for r in procs}
    op_row = {r.op: r for r in procs}

    # --- precedence within each order's expanded chain ---------------------
    for oid, chain in MODEL.chain.items():
        for idx, op in enumerate(chain):
            if op not in op_row:
                continue
            if idx == 0:
                continue
            pred = chain[idx - 1]
            assert pred in op_end, \
                f"{op} scheduled but predecessor {pred} is not"
            assert op_row[op].start >= op_end[pred], \
                f"{op} starts at {op_row[op].start} before predecessor " \
                f"{pred} ends at {op_end[pred]}"

    # --- machine timelines: overlap, windows, setup state machine ----------
    setup_total = 0
    for mid, mach in MODEL.machines.items():
        ws, we = mach["available"]
        tl = sorted((r for r in rows if r.mid == mid),
                    key=lambda r: (r.start, r.end))
        state = "IDLE"
        prev_end = None
        for i, r in enumerate(tl):
            typ = MODEL.op_lookup[r.op][1]
            assert typ in mach["supported_ops"], \
                f"{r.op} ({typ}) not supported by {mid}"
            assert r.start >= ws and r.end <= we, \
                f"{r!r} outside {mid} availability [{ws},{we}]"
            if prev_end is not None:
                assert r.start >= prev_end, \
                    f"overlap on {mid}: {tl[i-1]!r} and {r!r}"
            prev_end = r.end
            if r.kind == "SETUP":
                expect = mach["setup_matrix"][state].get(r.style) \
                    if state != r.style else 0
                assert expect is not None and expect > 0, \
                    f"unnecessary setup {r!r} (state already {state})"
                assert r.end - r.start == expect, \
                    f"{r!r}: setup duration {r.end - r.start} != {expect} " \
                    f"({state}->{r.style})"
                assert i + 1 < len(tl), f"{r!r}: setup with no following task"
                nxt = tl[i + 1]
                assert nxt.kind == "PROC" and nxt.op == r.op, \
                    f"{r!r}: next activity on {mid} must be PROC {r.op}, " \
                    f"got {nxt!r}"
                if mach["worker_assisted_setup"]:
                    assert r.wid, f"{r!r}: worker-assisted setup needs a worker"
                    assert r.wid == nxt.wid, \
                        f"{r!r}: setup worker must match {nxt!r}"
                else:
                    assert r.wid == "", \
                        f"{r!r}: setup on {mid} is not worker-assisted"
                setup_total += r.end - r.start
                state = r.style
            else:
                assert state == r.style, \
                    f"{r!r}: machine {mid} is configured for {state}, " \
                    f"needs {r.style} (missing setup)"

    # --- worker checks: eligibility, durations, windows, overlap -----------
    for r in procs:
        assert r.wid, f"{r!r}: PROC row without worker"
        w = MODEL.workers[r.wid]
        typ, base = MODEL.op_lookup[r.op][1], MODEL.op_lookup[r.op][2]
        assert r.mid in w["machines"], f"{r!r}: {r.wid} cannot operate {r.mid}"
        assert typ in w["efficiency"], f"{r!r}: {r.wid} cannot perform {typ}"
        assert r.style in w["styles"], \
            f"{r!r}: {r.wid} is not qualified for style {r.style}"
        expect = ceil_time(base, w["efficiency"][typ])
        assert r.end - r.start == expect, \
            f"{r!r}: duration {r.end - r.start} != ceil({base}*100/" \
            f"{w['efficiency'][typ]}) = {expect}"
    for wid, w in MODEL.workers.items():
        ws, we = w["available"]
        acts = sorted((r for r in rows if r.wid == wid),
                      key=lambda r: (r.start, r.end))
        prev = None
        for r in acts:
            assert r.start >= ws and r.end <= we, \
                f"{r!r} outside {wid} availability [{ws},{we}]"
            if prev is not None:
                assert r.start >= prev.end, \
                    f"worker overlap for {wid}: {prev!r} and {r!r}"
            prev = r

    # --- materials ---------------------------------------------------------
    use = {}
    for oid, o in MODEL.orders.items():
        if MODEL.chain[oid][0] in op_row:  # CUT scheduled -> fabric consumed
            use[o["fabric"]] = use.get(o["fabric"], 0) + o["fabric_units"]
    for fabric, used in use.items():
        stock = MODEL.limits["materials"][fabric]
        assert used <= stock, \
            f"material {fabric}: consumed {used} > stock {stock}"

    # --- completion, WIP cap ----------------------------------------------
    completion = {}
    open_iv = {}
    for oid, chain in MODEL.chain.items():
        started_ops = [op_row[op] for op in chain if op in op_row]
        if not started_ops:
            continue
        first = min(r.start for r in started_ops)
        if all(op in op_end for op in chain):
            completion[oid] = op_end[chain[-1]]
            open_iv[oid] = (first, completion[oid])
        else:
            open_iv[oid] = (first, MODEL.shift_end)
    for oid, (s, _) in open_iv.items():
        n_open = sum(1 for o, (s2, e2) in open_iv.items() if s2 <= s < e2)
        assert n_open <= MODEL.wip_cap, \
            f"WIP cap exceeded at t={s}: {n_open} orders open " \
            f"(cap {MODEL.wip_cap})"

    # --- objective tuple ---------------------------------------------------
    tiers = {1: 0, 2: 0, 3: 0}
    wt = 0
    unfinished = 0
    for oid, o in MODEL.orders.items():
        chain = MODEL.chain[oid]
        if oid in completion:
            tiers[o["tier"]] += 1
            wt += TIER_WEIGHT[o["tier"]] * max(0, completion[oid] - o["due_time"])
        for op in chain:
            if op in op_end:
                continue
            _, typ, base = MODEL.op_lookup[op]
            if typ == "REWORK":
                ins = next(p for p in chain
                           if MODEL.op_lookup[p][1] == "INSPECT")
                if ins not in op_end:
                    continue  # rework never triggered
            unfinished += base

    worker_idle = 0
    for wid, w in MODEL.workers.items():
        acts = [r for r in rows if r.wid == wid]
        if not acts:
            continue
        last = max(r.end for r in acts)
        busy = sum(r.end - r.start for r in acts)
        worker_idle += last - w["available"][0] - busy
    machine_idle = 0
    for mid, mach in MODEL.machines.items():
        acts = [r for r in rows if r.mid == mid]
        if not acts:
            continue
        last = max(r.end for r in acts)
        busy = sum(r.end - r.start for r in acts)
        machine_idle += last - mach["available"][0] - busy

    objective = {
        "tier1_completed": tiers[1],
        "tier2_completed": tiers[2],
        "tier3_completed": tiers[3],
        "weighted_tardiness": wt,
        "unfinished_minutes": unfinished,
        "setup_minutes": setup_total,
        "worker_idle_minutes": worker_idle,
        "machine_idle_minutes": machine_idle,
    }
    result = {"objective": objective, "completion": completion}
    _CACHE["result"] = result
    return result


# ---------------------------------------------------------------------------
# Tests (executed in definition order)
# ---------------------------------------------------------------------------

def test_output_files_exist():
    assert os.path.isfile(os.path.join(OUT_DIR, "schedule.csv")), \
        "missing /app/output/schedule.csv"
    assert os.path.isfile(os.path.join(OUT_DIR, "report.json")), \
        "missing /app/output/report.json"
    run_sh = os.path.join(APP_DIR, "run.sh")
    assert os.path.isfile(run_sh), "missing /app/run.sh"
    assert os.access(run_sh, os.X_OK), "/app/run.sh is not executable"


def test_schedule_is_feasible():
    reconstruct()


def test_report_matches_schedule():
    res = reconstruct()
    with open(os.path.join(OUT_DIR, "report.json")) as f:
        report = json.load(f)
    assert set(report) >= {"orders", "objective"}, \
        "report.json must contain 'orders' and 'objective'"

    assert set(report["orders"]) == set(MODEL.orders), \
        "report.json orders must cover every order exactly once"
    for oid, o in MODEL.orders.items():
        entry = report["orders"][oid]
        done = oid in res["completion"]
        comp = res["completion"].get(oid)
        tard = max(0, comp - o["due_time"]) if done else 0
        assert entry.get("completed") is done, \
            f"report: {oid}.completed should be {done}"
        assert entry.get("completion_time") == comp, \
            f"report: {oid}.completion_time should be {comp}"
        assert entry.get("tardiness") == tard, \
            f"report: {oid}.tardiness should be {tard}"

    for key, val in res["objective"].items():
        assert report["objective"].get(key) == val, \
            f"report: objective.{key} = {report['objective'].get(key)!r} " \
            f"but the schedule timeline yields {val}"


def test_objective_meets_acceptance():
    res = reconstruct()
    obj = res["objective"]
    tol = MODEL.meta["acceptance"]["tolerances"]
    for key in MAXIMIZE_EXACT:
        assert obj[key] == EXPECTED[key], \
            f"{key} = {obj[key]}, proven optimum requires {EXPECTED[key]}"
    assert obj["weighted_tardiness"] == EXPECTED["weighted_tardiness"], \
        f"weighted_tardiness = {obj['weighted_tardiness']}, proven optimum " \
        f"requires {EXPECTED['weighted_tardiness']}"
    for key in ("unfinished_minutes", "setup_minutes",
                "worker_idle_minutes", "machine_idle_minutes"):
        limit = EXPECTED[key] + tol[key]
        assert obj[key] <= limit, \
            f"{key} = {obj[key]} exceeds proven optimum {EXPECTED[key]} " \
            f"+ tolerance {tol[key]}"


def test_run_script_regenerates_outputs():
    limit = MODEL.meta.get("run_script_time_limit_sec", 600)
    snap = {}
    for name in ("schedule.csv", "report.json"):
        with open(os.path.join(OUT_DIR, name), "rb") as f:
            snap[name] = f.read()
        os.remove(os.path.join(OUT_DIR, name))
    try:
        proc = subprocess.run(
            ["/bin/bash", os.path.join(APP_DIR, "run.sh")],
            cwd=APP_DIR, timeout=limit,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        )
        assert proc.returncode == 0, \
            f"run.sh exited {proc.returncode}: {proc.stdout[-2000:]!r}"
        for name, before in snap.items():
            path = os.path.join(OUT_DIR, name)
            assert os.path.isfile(path), f"run.sh did not regenerate {name}"
            with open(path, "rb") as f:
                after = f.read()
            assert after == before, \
                f"run.sh produced different {name} than submitted " \
                f"(outputs must be deterministic)"
    finally:
        for name, before in snap.items():
            path = os.path.join(OUT_DIR, name)
            if not os.path.isfile(path):
                with open(path, "wb") as f:
                    f.write(before)


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-rA"]))

"""Verifier for the garment factory scheduling puzzle.

Reconstructs the full production timeline from /app/schedule.csv against a
pristine copy of the input data (shipped alongside this file, so tampering
with /app/data cannot influence verification), checks every hard constraint
of the published contract, recomputes every metric independently, and then:

  * requires /app/report.json to match the reconstruction exactly,
  * requires the objective tuple to satisfy the published acceptance
    criteria against the proven optimum in expected.json,
  * requires /app/run.sh to deterministically regenerate both outputs.

This verifier never trusts any number reported by the agent.
"""

import csv
import json
import os
import subprocess

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(TESTS_DIR, "data")
APP_DIR = os.environ.get("VERIFIER_APP_DIR", "/app")

TIER_WEIGHTS = {1: 100, 2: 10, 3: 1}
OBJECTIVE_FIELDS = [
    "tier1_completed",
    "tier2_completed",
    "tier3_completed",
    "weighted_tardiness",
    "unfinished_minutes",
    "setup_minutes",
    "worker_idle_minutes",
    "machine_idle_minutes",
]
CSV_HEADER = ["activity", "order_id", "op_id", "machine_id", "worker_id", "start", "end"]


def effective_time(base, eff):
    return -((base * 100) // -eff)  # ceil division


class VerificationError(Exception):
    pass


def load_json(path):
    with open(path) as f:
        return json.load(f)


def load_inputs():
    return {
        "factory": load_json(os.path.join(DATA_DIR, "factory.json")),
        "machines": {m["machine_id"]: m for m in load_json(os.path.join(DATA_DIR, "machines.json"))},
        "workers": {w["worker_id"]: w for w in load_json(os.path.join(DATA_DIR, "workers.json"))},
        "setup": load_json(os.path.join(DATA_DIR, "setup_times.json")),
        "orders": {o["order_id"]: o for o in load_json(os.path.join(DATA_DIR, "orders.json"))},
    }


def parse_schedule(path, data):
    if not os.path.isfile(path):
        raise VerificationError(f"missing output file: {path}")
    with open(path, newline="") as f:
        reader = csv.reader(f)
        try:
            header = next(reader)
        except StopIteration:
            raise VerificationError("schedule.csv is empty")
        if header != CSV_HEADER:
            raise VerificationError(
                f"schedule.csv header must be {CSV_HEADER}, got {header}"
            )
        rows = []
        for lineno, raw in enumerate(reader, start=2):
            if not raw or all(c.strip() == "" for c in raw):
                continue
            if len(raw) != len(CSV_HEADER):
                raise VerificationError(f"schedule.csv line {lineno}: wrong column count")
            r = dict(zip(CSV_HEADER, raw))
            if r["activity"] not in ("setup", "process", "rework"):
                raise VerificationError(
                    f"schedule.csv line {lineno}: bad activity {r['activity']!r}"
                )
            try:
                r["start"] = int(r["start"])
                r["end"] = int(r["end"])
            except ValueError:
                raise VerificationError(
                    f"schedule.csv line {lineno}: start/end must be integers"
                )
            shift_end = data["factory"]["shift_end"]
            if not (0 <= r["start"] < r["end"] <= shift_end):
                raise VerificationError(
                    f"schedule.csv line {lineno}: interval [{r['start']},{r['end']}] "
                    f"must satisfy 0 <= start < end <= {shift_end}"
                )
            rows.append(r)
    return rows


def build_chains(data):
    """order_id -> list of required op dicts in precedence order, with the
    rework op inserted when inspection_code % 5 == 0."""
    chains = {}
    for oid, o in data["orders"].items():
        rework_needed = o["inspection_code"] % 5 == 0
        chain = []
        for op in o["operations"]:
            chain.append({**op, "is_rework": False})
            if op["requires_inspection"] and rework_needed:
                chain.append({**o["rework_operation"], "is_rework": True,
                              "requires_inspection": False})
        chains[oid] = chain
    return chains


def verify_schedule(rows, data):
    """Full constraint check; returns independently computed report dict."""
    factory = data["factory"]
    shift_end = factory["shift_end"]
    machines = data["machines"]
    workers = data["workers"]
    setup = data["setup"]
    orders = data["orders"]
    chains = build_chains(data)

    op_index = {}  # (order_id, op_id) -> op def
    for oid, chain in chains.items():
        for op in chain:
            op_index[(oid, op["op_id"])] = op

    proc = [r for r in rows if r["activity"] in ("process", "rework")]

    seen = set()
    for r in proc:
        key = (r["order_id"], r["op_id"])
        if r["order_id"] not in orders:
            raise VerificationError(f"unknown order {r['order_id']}")
        if key not in op_index:
            raise VerificationError(
                f"operation {r['op_id']} is not a valid operation of {r['order_id']} "
                "(note: a rework operation is only valid when its order's "
                "inspection_code is divisible by 5)"
            )
        if key in seen:
            raise VerificationError(f"operation {r['op_id']} of {r['order_id']} scheduled twice")
        seen.add(key)
        op = op_index[key]
        if op["is_rework"] != (r["activity"] == "rework"):
            raise VerificationError(
                f"{r['order_id']}/{r['op_id']}: rework operations must use activity "
                "'rework' and normal operations must use 'process'"
            )
        # machine eligibility + window
        if r["machine_id"] not in machines:
            raise VerificationError(f"unknown machine {r['machine_id']}")
        mach = machines[r["machine_id"]]
        if op["type"] not in mach["operation_types"]:
            raise VerificationError(
                f"{r['order_id']}/{r['op_id']}: machine {r['machine_id']} cannot "
                f"perform type {op['type']}"
            )
        if r["start"] < mach["available_from"] or r["end"] > mach["available_to"]:
            raise VerificationError(
                f"{r['order_id']}/{r['op_id']}: outside machine window of {r['machine_id']}"
            )
        # worker eligibility + window + exact duration
        if r["worker_id"] not in workers:
            raise VerificationError(
                f"{r['order_id']}/{r['op_id']}: unknown or missing worker {r['worker_id']!r}"
            )
        w = workers[r["worker_id"]]
        if op["type"] not in w["efficiency_percent"]:
            raise VerificationError(
                f"{r['order_id']}/{r['op_id']}: worker {r['worker_id']} is not "
                f"qualified for type {op['type']}"
            )
        if r["start"] < w["available_from"] or r["end"] > w["available_to"]:
            raise VerificationError(
                f"{r['order_id']}/{r['op_id']}: outside worker window of {r['worker_id']}"
            )
        expected_dur = effective_time(op["base_time"], w["efficiency_percent"][op["type"]])
        if r["end"] - r["start"] != expected_dur:
            raise VerificationError(
                f"{r['order_id']}/{r['op_id']}: duration {r['end'] - r['start']} != "
                f"ceil({op['base_time']}*100/{w['efficiency_percent'][op['type']]}) = {expected_dur}"
            )

    # Setup rows: structural checks that don't depend on machine ordering.
    for r in rows:
        if r["activity"] != "setup":
            continue
        key = (r["order_id"], r["op_id"])
        if key not in op_index:
            raise VerificationError(
                f"setup row references invalid operation {r['order_id']}/{r['op_id']}"
            )
        if r["worker_id"] != "":
            raise VerificationError(
                f"setup for {r['order_id']}/{r['op_id']}: setups are unassisted, "
                "worker_id must be empty"
            )

    # Precedence within each order (chain order, rework included when required).
    times = {}
    for r in proc:
        times[(r["order_id"], r["op_id"])] = (r["start"], r["end"])
    for oid, chain in chains.items():
        prev_end = None
        prev_id = None
        for pos, op in enumerate(chain):
            key = (oid, op["op_id"])
            if key in times:
                for prior in chain[:pos]:
                    if (oid, prior["op_id"]) not in times:
                        raise VerificationError(
                            f"{oid}/{op['op_id']} scheduled but predecessor "
                            f"{prior['op_id']} is not"
                        )
                s, _ = times[key]
                if prev_end is not None and s < prev_end:
                    raise VerificationError(
                        f"{oid}/{op['op_id']} starts at {s} before predecessor "
                        f"{prev_id} ends at {prev_end}"
                    )
                prev_end = times[key][1]
                prev_id = op["op_id"]

    # Worker overlap.
    by_worker = {}
    for r in proc:
        by_worker.setdefault(r["worker_id"], []).append(r)
    for wid, rs in by_worker.items():
        rs.sort(key=lambda r: r["start"])
        for a, b in zip(rs, rs[1:]):
            if b["start"] < a["end"]:
                raise VerificationError(
                    f"worker {wid} double-booked: {a['order_id']}/{a['op_id']} "
                    f"overlaps {b['order_id']}/{b['op_id']}"
                )

    # Machine timelines: overlap, setup pairing, style-state transitions.
    setup_minutes = 0
    by_machine = {}
    for r in rows:
        by_machine.setdefault(r["machine_id"], []).append(r)
    for mid, rs in by_machine.items():
        if mid not in machines:
            raise VerificationError(f"unknown machine {mid}")
        mach = machines[mid]
        rs.sort(key=lambda r: (r["start"], 0 if r["activity"] == "setup" else 1))
        for a, b in zip(rs, rs[1:]):
            if b["start"] < a["end"]:
                raise VerificationError(
                    f"machine {mid} double-booked: {a['activity']} "
                    f"{a['order_id']}/{a['op_id']} overlaps {b['activity']} "
                    f"{b['order_id']}/{b['op_id']}"
                )
        state = "IDLE"
        pending_setup = None
        for r in rs:
            if r["activity"] == "setup":
                if r["start"] < mach["available_from"] or r["end"] > mach["available_to"]:
                    raise VerificationError(
                        f"setup for {r['order_id']}/{r['op_id']} outside machine "
                        f"window of {mid}"
                    )
                if pending_setup is not None:
                    raise VerificationError(
                        f"machine {mid}: consecutive setup activities without a "
                        "task in between"
                    )
                pending_setup = r
            else:
                style = orders[r["order_id"]]["style"]
                required = setup[state][style]
                if required > 0:
                    if pending_setup is None:
                        raise VerificationError(
                            f"{r['order_id']}/{r['op_id']} on {mid} requires a "
                            f"{required}-minute setup ({state} -> {style}) but no "
                            "setup activity precedes it"
                        )
                    if (pending_setup["order_id"], pending_setup["op_id"]) != (
                        r["order_id"],
                        r["op_id"],
                    ):
                        raise VerificationError(
                            f"setup on {mid} is tagged for "
                            f"{pending_setup['order_id']}/{pending_setup['op_id']} "
                            f"but the next task is {r['order_id']}/{r['op_id']}"
                        )
                    if pending_setup["end"] - pending_setup["start"] != required:
                        raise VerificationError(
                            f"setup for {r['order_id']}/{r['op_id']} on {mid} lasts "
                            f"{pending_setup['end'] - pending_setup['start']} minutes, "
                            f"required {required} ({state} -> {style})"
                        )
                    if pending_setup["end"] > r["start"]:
                        raise VerificationError(
                            f"setup for {r['order_id']}/{r['op_id']} on {mid} ends "
                            "after the task starts"
                        )
                    setup_minutes += required
                    pending_setup = None
                else:
                    if pending_setup is not None:
                        raise VerificationError(
                            f"{r['order_id']}/{r['op_id']} on {mid} needs no setup "
                            f"({state} -> {style} is 0) but a setup activity precedes it"
                        )
                state = style
        if pending_setup is not None:
            raise VerificationError(
                f"machine {mid}: dangling setup activity with no following task"
            )

    # Rework triggering: rework may only run after its inspected operation.
    for oid, o in orders.items():
        chain = chains[oid]
        for pos, op in enumerate(chain):
            if op["is_rework"] and (oid, op["op_id"]) in times:
                insp = chain[pos - 1]
                if (oid, insp["op_id"]) not in times:
                    raise VerificationError(
                        f"{oid}: rework scheduled before inspection of {insp['op_id']}"
                    )

    # Completion, WIP, materials, metrics.
    order_info = {}
    open_intervals = []
    tier_counts = {1: 0, 2: 0, 3: 0}
    weighted_tardiness = 0
    unfinished = 0
    for oid, o in orders.items():
        chain = chains[oid]
        scheduled = [op for op in chain if (oid, op["op_id"]) in times]
        rework_triggered = o["inspection_code"] % 5 == 0 and any(
            op["requires_inspection"] and (oid, op["op_id"]) in times
            for op in chain
        )
        complete = len(scheduled) == len(chain)
        started = len(scheduled) > 0
        for op in chain:
            if (oid, op["op_id"]) in times:
                continue
            if op["is_rework"]:
                if rework_triggered:
                    unfinished += op["base_time"]
            else:
                unfinished += op["base_time"]
        if complete:
            ctime = max(times[(oid, op["op_id"])][1] for op in chain)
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
        if started:
            first_start = min(times[(oid, op["op_id"])][0] for op in scheduled)
            close = (
                max(times[(oid, op["op_id"])][1] for op in scheduled)
                if complete
                else shift_end
            )
            open_intervals.append((first_start, close, oid))

    # WIP capacity: max simultaneous open orders.
    cap = factory["max_open_orders"]
    events = []
    for s, e, oid in open_intervals:
        events.append((s, 1, oid))
        events.append((e, -1, oid))
    events.sort(key=lambda x: (x[0], x[1]))  # closes processed before opens at same t
    level = 0
    for t, delta, oid in events:
        level += delta
        if level > cap:
            raise VerificationError(
                f"work-in-progress limit exceeded at minute {t}: more than "
                f"{cap} orders open (opening {oid})"
            )

    # Materials committed at order start.
    for mat, avail in factory["materials"].items():
        used = sum(
            o["materials"].get(mat, 0)
            for oid, o in orders.items()
            if order_info[oid]["status"] != "not_started"
        )
        if used > avail:
            raise VerificationError(
                f"material {mat} over budget: started orders need {used}, "
                f"available {avail}"
            )

    worker_busy = {wid: 0 for wid in workers}
    for r in proc:
        worker_busy[r["worker_id"]] += r["end"] - r["start"]
    machine_busy = {mid: 0 for mid in machines}
    for r in rows:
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


def compare_reports(submitted, computed):
    if not isinstance(submitted, dict):
        raise VerificationError("report.json must be a JSON object")
    if set(submitted.keys()) != {"orders", "objective", "utilization"}:
        raise VerificationError(
            "report.json top-level keys must be exactly "
            "['orders', 'objective', 'utilization']"
        )
    for section in ("orders", "objective", "utilization"):
        if submitted[section] != computed[section]:
            raise VerificationError(
                f"report.json {section!r} does not match the timeline reconstructed "
                f"from schedule.csv.\nsubmitted: {json.dumps(submitted[section], sort_keys=True)}\n"
                f"computed:  {json.dumps(computed[section], sort_keys=True)}"
            )


def check_acceptance(objective, expected):
    opt = expected["optimal_objective"]
    tol = expected["absolute_tolerances"]
    for field in OBJECTIVE_FIELDS[:4]:
        if objective[field] != opt[field]:
            raise VerificationError(
                f"objective {field} = {objective[field]} does not match the "
                f"proven optimum {opt[field]} (must match exactly)"
            )
    for field in OBJECTIVE_FIELDS[4:]:
        allowed = tol[field]
        if abs(objective[field] - opt[field]) > allowed:
            raise VerificationError(
                f"objective {field} = {objective[field]} is outside the "
                f"published tolerance ({opt[field]} +/- {allowed})"
            )


_CACHE = {}


def full_verification():
    if "result" in _CACHE:
        if isinstance(_CACHE["result"], Exception):
            raise _CACHE["result"]
        return _CACHE["result"]
    try:
        data = load_inputs()
        rows = parse_schedule(os.path.join(APP_DIR, "schedule.csv"), data)
        computed = verify_schedule(rows, data)
        report_path = os.path.join(APP_DIR, "report.json")
        if not os.path.isfile(report_path):
            raise VerificationError("missing output file: /app/report.json")
        with open(report_path) as f:
            try:
                submitted = json.load(f)
            except json.JSONDecodeError as e:
                raise VerificationError(f"report.json is not valid JSON: {e}")
        compare_reports(submitted, computed)
        expected = load_json(os.path.join(TESTS_DIR, "expected.json"))
        check_acceptance(computed["objective"], expected)
        result = (rows, computed)
        _CACHE["result"] = result
        return result
    except Exception as e:
        _CACHE["result"] = e
        raise


def test_schedule_is_feasible_and_metrics_verified():
    """Hard constraints hold and report.json matches the reconstruction."""
    full_verification()


def test_objective_meets_acceptance_criteria():
    """Objective tuple matches the proven optimum within published tolerances."""
    _, computed = full_verification()
    expected = load_json(os.path.join(TESTS_DIR, "expected.json"))
    check_acceptance(computed["objective"], expected)


def test_run_script_regenerates_outputs():
    """/app/run.sh must deterministically regenerate the submitted outputs."""
    full_verification()  # only meaningful once the submission itself is valid
    run_sh = os.path.join(APP_DIR, "run.sh")
    assert os.path.isfile(run_sh), "missing /app/run.sh"
    with open(os.path.join(APP_DIR, "schedule.csv")) as f:
        sched_before = f.read()
    with open(os.path.join(APP_DIR, "report.json")) as f:
        report_before = json.load(f)
    os.rename(os.path.join(APP_DIR, "schedule.csv"), os.path.join(APP_DIR, ".schedule.csv.bak"))
    os.rename(os.path.join(APP_DIR, "report.json"), os.path.join(APP_DIR, ".report.json.bak"))
    try:
        res = subprocess.run(
            ["bash", run_sh],
            cwd=APP_DIR,
            capture_output=True,
            text=True,
            timeout=300,
        )
        assert res.returncode == 0, (
            f"/app/run.sh exited with {res.returncode}\nstdout:\n{res.stdout}"
            f"\nstderr:\n{res.stderr}"
        )
        assert os.path.isfile(os.path.join(APP_DIR, "schedule.csv")), (
            "/app/run.sh did not regenerate /app/schedule.csv"
        )
        assert os.path.isfile(os.path.join(APP_DIR, "report.json")), (
            "/app/run.sh did not regenerate /app/report.json"
        )
        with open(os.path.join(APP_DIR, "schedule.csv")) as f:
            sched_after = f.read()
        with open(os.path.join(APP_DIR, "report.json")) as f:
            report_after = json.load(f)

        def norm(s):
            return [line.rstrip("\r") for line in s.strip().splitlines()]

        assert norm(sched_after) == norm(sched_before), (
            "/app/run.sh regenerated a different schedule.csv than submitted; "
            "the script must be deterministic"
        )
        assert report_after == report_before, (
            "/app/run.sh regenerated a different report.json than submitted; "
            "the script must be deterministic"
        )
    finally:
        os.replace(os.path.join(APP_DIR, ".schedule.csv.bak"), os.path.join(APP_DIR, "schedule.csv"))
        os.replace(os.path.join(APP_DIR, ".report.json.bak"), os.path.join(APP_DIR, "report.json"))

#!/usr/bin/env python3
"""Reference solver for the garment factory scheduling puzzle.

Finds the lexicographically optimal schedule by exhaustive branch-and-bound:

  * Orders can only be worked on if their fabric fits the shared material
    stock, so the solver enumerates the maximal material-feasible subsets of
    orders and searches each one (subsets are compared lexicographically on
    the final objective tuple).
  * Every worker is eligible for exactly one machine in this instance, so a
    schedule is fully determined by the processing sequence chosen for each
    machine plus canonical earliest-start timing.  Left-shifting any activity
    never worsens the lexicographic objective (all eight objectives are
    monotone in activity end times and setup minutes depend only on the
    sequences), so searching canonical timings over all sequences is exact.
  * Cut and sew sequences are enumerated outright; the finishing machine's
    sequence is searched with DFS interleaved with an event-driven joint
    simulation, because the WIP cap couples finishing completions (order
    closes) to the start of later cut operations.

The proven optimal objective tuple is printed at the end and the optimal
schedule is exported to schedule.csv / report.json in the contract format.
"""

import csv
import itertools
import json
import os
import sys

DATA_DIR = os.environ.get("GF_DATA", "/app/data")
OUT_DIR = os.environ.get("GF_OUT", "/app/output")

TIER_WEIGHT = {1: 100, 2: 10, 3: 1}


def ceil_time(base, eff):
    return -((-base * 100) // eff)


# ---------------------------------------------------------------------------
# Model loading
# ---------------------------------------------------------------------------

class Model:
    def __init__(self, data_dir):
        with open(os.path.join(data_dir, "orders.json")) as f:
            self.orders = {o["order_id"]: o for o in json.load(f)}
        with open(os.path.join(data_dir, "workers.json")) as f:
            self.workers = {w["worker_id"]: w for w in json.load(f)}
        with open(os.path.join(data_dir, "machines.json")) as f:
            self.machines = {m["machine_id"]: m for m in json.load(f)}
        with open(os.path.join(data_dir, "limits.json")) as f:
            self.limits = json.load(f)

        self.shift_end = self.limits["shift_end"]
        self.wip_cap = self.limits["wip_cap"]
        self.materials = self.limits["materials"]

        # Expanded chain per order: rework op (if triggered) sits between
        # INSPECT and PACK.  inspection_code % 5 == 0 -> rework required.
        self.chain = {}
        self.rework_required = {}
        self.op_info = {}  # op_id -> (order_id, type, base_time)
        for oid, o in sorted(self.orders.items()):
            ops = list(o["operations"])
            trig = o["inspection_code"] % 5 == 0
            self.rework_required[oid] = trig
            chain = []
            for op in ops:
                chain.append(op["op_id"])
                self.op_info[op["op_id"]] = (oid, op["type"], op["base_time"])
                if op["type"] == "INSPECT" and trig:
                    rw = o["rework_operation"]
                    chain.append(rw["op_id"])
                    self.op_info[rw["op_id"]] = (oid, rw["type"], rw["base_time"])
            self.chain[oid] = chain
            assert self.op_info[chain[0]][1] == "CUT"

        # Machine -> its unique eligible worker (holds for this instance).
        self.machine_worker = {}
        for mid, m in self.machines.items():
            elig = [
                wid
                for wid, w in sorted(self.workers.items())
                if mid in w["machines"]
                and any(t in w["efficiency"] for t in m["supported_ops"])
            ]
            assert len(elig) == 1, f"expected 1 worker for {mid}, got {elig}"
            self.machine_worker[mid] = elig[0]

        self.cut_machine = self._single_machine("CUT")
        self.fin_machine = self._single_machine("INSPECT")
        self.sew_machines = sorted(
            mid for mid, m in self.machines.items() if "SEW" in m["supported_ops"]
        )

        # Effective processing durations per (machine, op).
        self.dur = {}
        for mid, m in self.machines.items():
            wid = self.machine_worker[mid]
            w = self.workers[wid]
            for op_id, (oid, typ, base) in self.op_info.items():
                if typ not in m["supported_ops"]:
                    continue
                if typ not in w["efficiency"]:
                    continue
                if self.orders[oid]["style"] not in w["styles"]:
                    continue
                self.dur[(mid, op_id)] = ceil_time(base, w["efficiency"][typ])

    def _single_machine(self, op_type):
        ms = [m for m, d in self.machines.items() if op_type in d["supported_ops"]]
        assert len(ms) == 1
        return ms[0]

    def eligible_sew_machines(self, oid):
        return [m for m in self.sew_machines if (m, f"{oid}-SEW") in self.dur]

    def subset_material_ok(self, subset):
        use = {}
        for oid in subset:
            o = self.orders[oid]
            use[o["fabric"]] = use.get(o["fabric"], 0) + o["fabric_units"]
        return all(use.get(f, 0) <= s for f, s in self.materials.items()) and all(
            f in self.materials for f in use
        )


# ---------------------------------------------------------------------------
# Simulation state
# ---------------------------------------------------------------------------

class State:
    __slots__ = (
        "mach_free", "mach_style", "queues", "ptr", "op_end",
        "started", "closed", "failed", "acts", "setup_total",
    )

    def clone(self):
        s = State()
        s.mach_free = dict(self.mach_free)
        s.mach_style = dict(self.mach_style)
        s.queues = self.queues  # static per config
        s.ptr = dict(self.ptr)
        s.op_end = dict(self.op_end)
        s.started = dict(self.started)
        s.closed = dict(self.closed)
        s.failed = set(self.failed)
        s.acts = list(self.acts)
        s.setup_total = self.setup_total
        return s


BLOCKED = "blocked"
FAILED = "failed"
PLACED = "placed"


class Search:
    def __init__(self, model):
        self.m = model
        self.best_tuple = None
        self.best_acts = None
        self.best_meta = None

    # -- scheduling primitives ---------------------------------------------

    def place(self, st, mid, op_id):
        """Try to schedule op_id as the next activity on machine mid using
        canonical earliest-start timing.  Returns BLOCKED / FAILED / PLACED."""
        m = self.m
        oid, typ, base = m.op_info[op_id]
        if oid in st.failed:
            return FAILED
        chain = m.chain[oid]
        idx = chain.index(op_id)
        if idx == 0:
            pred_end = 0
        else:
            pred = chain[idx - 1]
            if pred not in st.op_end:
                return BLOCKED
            pred_end = st.op_end[pred]

        mach = m.machines[mid]
        wid = m.machine_worker[mid]
        w = m.workers[wid]
        style = m.orders[oid]["style"]
        dur = m.dur[(mid, op_id)]
        ws_m, we_m = mach["available"]
        ws_w, we_w = w["available"]
        cur_style = st.mach_style[mid]
        sd = 0 if cur_style == style else mach["setup_matrix"][cur_style][style]

        setup_start = max(st.mach_free[mid], ws_m)
        if sd and mach["worker_assisted_setup"]:
            setup_start = max(setup_start, ws_w)
        proc_start = max(setup_start + sd, pred_end, ws_m, ws_w)

        first_proc = idx == 0
        if first_proc:
            gated = self._gate(st, oid, proc_start)
            if gated is None:
                return BLOCKED
            proc_start = gated

        proc_end = proc_start + dur
        if proc_end > min(we_m, we_w, m.shift_end):
            self._fail(st, oid)
            return FAILED
        if sd and setup_start + sd > min(we_m, m.shift_end):
            self._fail(st, oid)
            return FAILED

        if sd:
            sw = wid if mach["worker_assisted_setup"] else ""
            st.acts.append(("SETUP", mid, sw, oid, op_id, style,
                            setup_start, setup_start + sd))
            st.setup_total += sd
        st.acts.append(("PROC", mid, wid, oid, op_id, style, proc_start, proc_end))
        st.mach_free[mid] = proc_end
        st.mach_style[mid] = style
        st.op_end[op_id] = proc_end
        if first_proc:
            st.started[oid] = proc_start
        if op_id == chain[-1]:
            st.closed[oid] = proc_end
        return PLACED

    def _gate(self, st, oid, t):
        """Earliest time >= t at which order oid may open under the WIP cap.
        Returns None if blocked on an order whose close time is unknown."""
        m = self.m
        while True:
            open_close = []
            unknown = False
            for o, s in st.started.items():
                if o == oid or s > t:
                    continue
                c = st.closed.get(o)
                if c is None:
                    if o in st.failed:
                        c = m.shift_end  # started, never completes
                    else:
                        unknown = True
                        continue
                if c > t:
                    open_close.append(c)
            n_open = len(open_close) + (
                sum(1 for o, s in st.started.items()
                    if o != oid and s <= t and st.closed.get(o) is None
                    and o not in st.failed)
            )
            if n_open < m.wip_cap:
                return t
            if unknown or not open_close:
                return None
            nxt = min(c for c in open_close)
            if nxt <= t:
                return None
            t = nxt

    def _fail(self, st, oid):
        st.failed.add(oid)

    def advance(self, st):
        """Push the fixed queues (cut + sew machines) as far as possible."""
        moved = True
        while moved:
            moved = False
            for mid in [self.m.cut_machine] + self.m.sew_machines:
                q = st.queues[mid]
                while st.ptr[mid] < len(q):
                    op_id = q[st.ptr[mid]]
                    oid = self.m.op_info[op_id][0]
                    if oid in st.failed:
                        st.ptr[mid] += 1
                        continue
                    r = self.place(st, mid, op_id)
                    if r == PLACED:
                        st.ptr[mid] += 1
                        moved = True
                        continue
                    if r == FAILED:
                        st.ptr[mid] += 1
                        moved = True
                        continue
                    break  # BLOCKED

    # -- evaluation ---------------------------------------------------------

    def evaluate(self, st):
        m = self.m
        t_done = {1: 0, 2: 0, 3: 0}
        wt = 0
        unfin = 0
        for oid, o in sorted(m.orders.items()):
            chain = m.chain[oid]
            done = all(op in st.op_end for op in chain)
            if done:
                t_done[o["tier"]] += 1
                comp = st.op_end[chain[-1]]
                wt += TIER_WEIGHT[o["tier"]] * max(0, comp - o["due_time"])
            for op in chain:
                if op in st.op_end:
                    continue
                _, typ, base = m.op_info[op]
                if typ == "REWORK":
                    ins = next(p for p in chain if m.op_info[p][1] == "INSPECT")
                    if ins not in st.op_end:
                        continue  # rework never triggered
                unfin += base

        widle = 0
        for wid in sorted(m.workers):
            acts = [a for a in st.acts if a[2] == wid]
            if not acts:
                continue
            last = max(a[7] for a in acts)
            busy = sum(a[7] - a[6] for a in acts)
            widle += last - m.workers[wid]["available"][0] - busy
        midle = 0
        for mid in sorted(m.machines):
            acts = [a for a in st.acts if a[1] == mid]
            if not acts:
                continue
            last = max(a[7] for a in acts)
            busy = sum(a[7] - a[6] for a in acts)
            midle += last - m.machines[mid]["available"][0] - busy
        return (-t_done[1], -t_done[2], -t_done[3], wt, unfin,
                st.setup_total, widle, midle)

    # -- finishing-machine DFS ---------------------------------------------

    def dfs(self, st, remaining):
        m = self.m
        self.advance(st)

        live = [op for op in remaining if m.op_info[op][0] not in st.failed]
        if self._prune(st, live):
            return

        if not live:
            # Drain anything still pending on the fixed queues.
            self.advance(st)
            for mid in [m.cut_machine] + m.sew_machines:
                q = st.queues[mid]
                while st.ptr[mid] < len(q):
                    oid = m.op_info[q[st.ptr[mid]]][0]
                    self._fail(st, oid)
                    st.ptr[mid] += 1
                    self.advance(st)
            tup = self.evaluate(st)
            if self.best_tuple is None or tup < self.best_tuple:
                self.best_tuple = tup
                self.best_acts = list(st.acts)
            return

        # Branch over ready chain-heads on the finishing machine.
        ready = []
        for op in live:
            oid = m.op_info[op][0]
            chain = m.chain[oid]
            idx = chain.index(op)
            if any(p in remaining for p in chain[:idx] if p in self._fin_ops):
                continue  # an earlier finishing op of the same order is pending
            pred = chain[idx - 1]
            if pred in st.op_end:
                ready.append((st.op_end[pred], op))
        ready.sort()
        for _, op in ready:
            child = st.clone()
            rem2 = [x for x in remaining if x != op]
            r = self.place(child, m.fin_machine, op)
            if r == BLOCKED:
                continue
            if r == FAILED:
                rem2 = [x for x in rem2 if m.op_info[x][0] != m.op_info[op][0]]
            self.dfs(child, rem2)

    def _prune(self, st, live):
        """Sound lexicographic lower bound vs. incumbent."""
        if self.best_tuple is None:
            return False
        m = self.m
        t_ub = {1: 0, 2: 0, 3: 0}
        for oid, o in m.orders.items():
            if oid in self._target and oid not in st.failed:
                t_ub[o["tier"]] += 1
        wt_lb = 0
        for oid, c in st.closed.items():
            wt_lb += TIER_WEIGHT[m.orders[oid]["tier"]] * max(
                0, c - m.orders[oid]["due_time"])
        unfin_lb = self._unfin_floor
        for oid in st.failed:
            for op in m.chain[oid]:
                if op not in st.op_end:
                    _, typ, base = m.op_info[op]
                    if typ == "REWORK":
                        ins = next(p for p in m.chain[oid]
                                   if m.op_info[p][1] == "INSPECT")
                        if ins not in st.op_end:
                            continue
                    unfin_lb += base
        setup_lb = st.setup_total + self._fin_setup_lb(st, live)
        lb = (-t_ub[1], -t_ub[2], -t_ub[3], wt_lb, unfin_lb, setup_lb, 0, 0)
        return lb >= self.best_tuple

    def _fin_setup_lb(self, st, live):
        m = self.m
        styles = sorted({m.orders[m.op_info[op][0]]["style"] for op in live})
        if not styles:
            return 0
        cur = st.mach_style[m.fin_machine]
        mat = m.machines[m.fin_machine]["setup_matrix"]
        best = None
        for perm in itertools.permutations(styles):
            cost = 0
            c = cur
            for s in perm:
                cost += 0 if c == s else mat[c][s]
                c = s
            if best is None or cost < best:
                best = cost
        return best

    # -- top-level enumeration ---------------------------------------------

    def search_subset(self, subset):
        m = self.m
        self._target = set(subset)
        self._fin_ops = {
            op for oid in subset for op in m.chain[oid]
            if m.op_info[op][1] in m.machines[m.fin_machine]["supported_ops"]
        }
        self._unfin_floor = sum(
            m.op_info[op][2]
            for oid in sorted(m.orders)
            if oid not in self._target
            for op in m.chain[oid]
            if m.op_info[op][1] != "REWORK"
        )

        # Quick tier-count dominance: skip subset if even completing all of it
        # cannot beat the incumbent's tier counts.
        if self.best_tuple is not None:
            t_ub = {1: 0, 2: 0, 3: 0}
            for oid in subset:
                t_ub[m.orders[oid]["tier"]] += 1
            if (-t_ub[1], -t_ub[2], -t_ub[3]) > self.best_tuple[:3]:
                return

        cut_orders = sorted(subset)
        sew_opts = {oid: m.eligible_sew_machines(oid) for oid in cut_orders}
        assert all(sew_opts.values()), "every order needs a sew machine"

        configs = []
        for cut_seq in itertools.permutations(cut_orders):
            cut_setup = self._path_setup(m.cut_machine,
                                         [m.orders[o]["style"] for o in cut_seq])
            for assign in itertools.product(
                *[[(oid, mid) for mid in sew_opts[oid]] for oid in cut_orders]
            ):
                groups = {mid: [] for mid in m.sew_machines}
                for oid, mid in assign:
                    groups[mid].append(oid)
                for seqs in itertools.product(
                    *[list(itertools.permutations(groups[mid]))
                      for mid in m.sew_machines]
                ):
                    sew_setup = sum(
                        self._path_setup(mid, [m.orders[o]["style"] for o in seq])
                        for mid, seq in zip(m.sew_machines, seqs)
                    )
                    configs.append((cut_setup + sew_setup, cut_seq,
                                    dict(zip(m.sew_machines, seqs))))
        configs.sort(key=lambda c: (c[0], c[1], tuple(sorted(c[2].items()))))

        for setup_lb, cut_seq, sew_cfg in configs:
            if self.best_tuple is not None:
                lb = self._config_lb(cut_seq, sew_cfg, setup_lb)
                if lb >= self.best_tuple:
                    continue
            st = self._init_state(cut_seq, sew_cfg)
            remaining = sorted(self._fin_ops)
            self.dfs(st, remaining)

    def _config_lb(self, cut_seq, sew_cfg, setup_lb):
        """Relaxed (no WIP cap, no finishing contention) lower bound."""
        m = self.m
        t_ub = {1: 0, 2: 0, 3: 0}
        for oid in self._target:
            t_ub[m.orders[oid]["tier"]] += 1
        # Cut completions, sequence-determined.
        t = m.machines[m.cut_machine]["available"][0]
        style = "IDLE"
        mat = m.machines[m.cut_machine]["setup_matrix"]
        cut_end = {}
        for oid in cut_seq:
            s = m.orders[oid]["style"]
            t += mat[style][s] if style != s else 0
            style = s
            t += m.dur[(m.cut_machine, f"{oid}-CUT")]
            cut_end[oid] = t
        wt_lb = 0
        for mid, seq in sew_cfg.items():
            ws_m = m.machines[mid]["available"][0]
            ws_w = m.workers[m.machine_worker[mid]]["available"][0]
            t = max(ws_m, ws_w)
            style = "IDLE"
            mat_s = m.machines[mid]["setup_matrix"]
            for oid in seq:
                s = m.orders[oid]["style"]
                sd = mat_s[style][s] if style != s else 0
                t = max(t + sd, cut_end[oid])
                style = s
                t += m.dur[(mid, f"{oid}-SEW")]
                rest = sum(
                    m.dur[(m.fin_machine, op)]
                    for op in m.chain[oid]
                    if m.op_info[op][1] in
                    m.machines[m.fin_machine]["supported_ops"]
                )
                comp_lb = t + rest
                o = m.orders[oid]
                wt_lb += TIER_WEIGHT[o["tier"]] * max(0, comp_lb - o["due_time"])
        fin_lb = self._fin_setup_lb_styles(
            sorted({m.orders[o]["style"] for o in self._target}))
        return (-t_ub[1], -t_ub[2], -t_ub[3], wt_lb, self._unfin_floor,
                setup_lb + fin_lb, 0, 0)

    def _fin_setup_lb_styles(self, styles):
        m = self.m
        mat = m.machines[m.fin_machine]["setup_matrix"]
        best = None
        for perm in itertools.permutations(styles):
            cost = 0
            c = "IDLE"
            for s in perm:
                cost += 0 if c == s else mat[c][s]
                c = s
            if best is None or cost < best:
                best = cost
        return best or 0

    def _path_setup(self, mid, styles):
        mat = self.m.machines[mid]["setup_matrix"]
        cost = 0
        cur = "IDLE"
        for s in styles:
            cost += 0 if cur == s else mat[cur][s]
            cur = s
        return cost

    def _init_state(self, cut_seq, sew_cfg):
        m = self.m
        st = State()
        st.mach_free = {mid: 0 for mid in m.machines}
        st.mach_style = {mid: "IDLE" for mid in m.machines}
        st.queues = {m.cut_machine: [f"{oid}-CUT" for oid in cut_seq]}
        for mid in m.sew_machines:
            st.queues[mid] = [f"{oid}-SEW" for oid in sew_cfg[mid]]
        st.queues[m.fin_machine] = []
        st.ptr = {mid: 0 for mid in st.queues}
        st.op_end = {}
        st.started = {}
        st.closed = {}
        st.failed = set()
        st.acts = []
        st.setup_total = 0
        return st

    def run(self):
        m = self.m
        order_ids = sorted(m.orders)
        feasible = [
            s for r in range(1, len(order_ids) + 1)
            for s in itertools.combinations(order_ids, r)
            if m.subset_material_ok(s)
        ]
        maximal = [
            s for s in feasible
            if not any(set(s) < set(t) for t in feasible)
        ]

        def tier_key(s):
            c = {1: 0, 2: 0, 3: 0}
            for oid in s:
                c[m.orders[oid]["tier"]] += 1
            return (-c[1], -c[2], -c[3], s)

        for subset in sorted(maximal, key=tier_key):
            self.search_subset(subset)
        return self.best_tuple, self.best_acts


# ---------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------

def export(model, tup, acts, out_dir):
    os.makedirs(out_dir, exist_ok=True)
    rows = sorted(acts, key=lambda a: (a[6], a[1], 0 if a[0] == "SETUP" else 1))
    with open(os.path.join(out_dir, "schedule.csv"), "w", newline="") as f:
        wcsv = csv.writer(f)
        wcsv.writerow(["activity", "machine_id", "worker_id", "order_id",
                       "op_id", "style", "start", "end"])
        for a in rows:
            wcsv.writerow([a[0], a[1], a[2], a[3], a[4], a[5], a[6], a[7]])

    op_end = {a[4]: a[7] for a in acts if a[0] == "PROC"}
    orders_rep = {}
    for oid, o in sorted(model.orders.items()):
        chain = model.chain[oid]
        done = all(op in op_end for op in chain)
        comp = op_end[chain[-1]] if done else None
        tard = max(0, comp - o["due_time"]) if done else 0
        orders_rep[oid] = {
            "completed": done,
            "completion_time": comp,
            "tardiness": tard,
        }
    report = {
        "orders": orders_rep,
        "objective": {
            "tier1_completed": -tup[0],
            "tier2_completed": -tup[1],
            "tier3_completed": -tup[2],
            "weighted_tardiness": tup[3],
            "unfinished_minutes": tup[4],
            "setup_minutes": tup[5],
            "worker_idle_minutes": tup[6],
            "machine_idle_minutes": tup[7],
        },
    }
    with open(os.path.join(out_dir, "report.json"), "w") as f:
        json.dump(report, f, indent=2)
        f.write("\n")


def main():
    model = Model(DATA_DIR)
    search = Search(model)
    tup, acts = search.run()
    if tup is None:
        print("no feasible schedule found", file=sys.stderr)
        sys.exit(1)
    export(model, tup, acts, OUT_DIR)
    print("optimal objective tuple:")
    print(json.dumps({
        "tier1_completed": -tup[0],
        "tier2_completed": -tup[1],
        "tier3_completed": -tup[2],
        "weighted_tardiness": tup[3],
        "unfinished_minutes": tup[4],
        "setup_minutes": tup[5],
        "worker_idle_minutes": tup[6],
        "machine_idle_minutes": tup[7],
    }, indent=2))


if __name__ == "__main__":
    main()

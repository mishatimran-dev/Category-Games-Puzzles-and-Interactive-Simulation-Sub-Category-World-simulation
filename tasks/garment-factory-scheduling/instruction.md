# Multi-Stage Garment Factory Constraint Puzzle

You are the production planner for a garment factory working a single shift.
Your job is to build the **lexicographically optimal** production schedule for
the instance described by the JSON files in `/app/data/`, and to export it in
the exact formats defined below.

This is a fully deterministic constraint puzzle. There is no randomness: the
inspection/rework outcome of every order is determined by its input data, and
a verifier will reconstruct your entire timeline from your schedule file and
recompute every metric itself. It does not trust any number you report.

## Inputs (`/app/data/`)

- `orders.json` — customer orders. Each order has a `tier` (1 is most
  important), a garment `style`, a `due_time`, an `inspection_code`, a fabric
  requirement (`fabric`, `fabric_units`), an ordered list of `operations`
  (`op_id`, `type`, `base_time` in minutes), and a `rework_operation`.
- `workers.json` — workers with an availability window `available =
  [start, end]`, the list of `machines` they may operate, an `efficiency`
  map keyed by operation type (percent), and the garment `styles` they are
  qualified for.
- `machines.json` — machines with `supported_ops`, an availability window,
  a `worker_assisted_setup` flag, and a sequence-dependent `setup_matrix`
  (minutes) keyed by from-style (including `IDLE`) and to-style.
- `limits.json` — `shift_end`, the work-in-progress cap `wip_cap`, and the
  shared `materials` stock.
- `instance_meta.json` — the published acceptance tolerances (see
  *Acceptance criteria*).

## Deliverables

1. `/app/output/schedule.csv` — every setup and processing activity of your
   schedule (format below).
2. `/app/output/report.json` — order completion status and the objective
   values (format below), consistent with `schedule.csv`.
3. `/app/run.sh` — an executable bash script that regenerates both output
   files from `/app/data/` alone. It must be deterministic (byte-identical
   outputs on re-run) and finish within 600 seconds.

## Scheduling rules

All times are integer minutes. Activity intervals are half-open `[start,
end)`: an activity may start exactly when the previous one ends. The shift is
`[0, shift_end)`; every activity must end by `shift_end`.

**Operations and precedence.** The `operations` list of each order is a
precedence chain: each operation may start only after the previous one has
finished. Each operation is processed exactly once, without preemption, on
one machine by one worker.

**Eligibility.** An operation of type T on an order of style S may run on
machine M with worker W only if: T is in M's `supported_ops`; M is in W's
`machines`; T is a key of W's `efficiency`; and S is in W's `styles`.

**Processing time.** With base time B and worker efficiency E percent, the
processing duration is `ceil(B * 100 / E)` minutes (always round up).

**Availability windows.** Every activity of machine M must lie inside M's
availability window. Every activity of worker W (processing, plus setups W
assists) must lie inside W's availability window.

**Setups and changeovers.** Each machine has a style state, initially
`IDLE`. Processing an operation requires the machine's state to equal the
order's style. A `SETUP` activity changes the state: its duration is
`setup_matrix[from_state][to_style]` and must be strictly positive (never
emit zero-length rows; consecutive same-style operations need no setup).
Within a machine's activity sequence, a setup must be **immediately
followed** by the processing activity it prepares (the one named on the
setup row). Idle time between the setup and the processing is allowed, and a
setup may be performed in anticipation, even before the lot's preceding
operation has finished. Setups occupy the machine. On machines with
`worker_assisted_setup = true`, the setup also occupies the worker who
performs the following processing activity (and must name that worker in
the schedule row); on other machines the setup row's worker field must be
empty. A setup cannot cross the shift boundary or the machine's (or, when
assisted, the worker's) availability window.

**Inspection and rework.** Rework is required for an order if and only if
`inspection_code % 5 == 0`. When required, the order's `rework_operation`
must be inserted between INSPECT and PACK (INSPECT → REWORK → PACK).
Scheduling a rework operation for an order that does not trigger rework is
invalid. Rework follows the normal eligibility, efficiency, and setup rules
and can occur at most once per order.

**Work-in-progress cap.** An order is *open* from the start of its first
processing activity until the end of its final operation (or until
`shift_end` if it is started but never completed). At every instant, at most
`wip_cap` orders may be open (half-open interval semantics).

**Materials.** An order's `fabric_units` of its `fabric` are consumed when
its CUT operation starts. Total consumption per fabric must never exceed the
stock in `limits.json`. There is no replenishment.

**Completion.** An order is completed when its final operation finishes;
its completion time is that end time. Orders left incomplete (or never
started) are allowed, but are penalized by the objective.

## Objective (lexicographic — earlier objectives always dominate)

1. Maximize completed Tier-1 orders.
2. Maximize completed Tier-2 orders.
3. Maximize completed Tier-3 orders.
4. Minimize total weighted tardiness: over **completed** orders,
   `sum(weight_tier * max(0, completion - due_time))` with weights
   Tier 1 = 100, Tier 2 = 10, Tier 3 = 1.
5. Minimize unfinished processing minutes: the sum of `base_time`
   (efficiency-neutral) over all operations not completed by shift end.
   A rework operation counts only if it was actually triggered (its order's
   inspection completed and the code requires rework) and not completed.
   Operations of orders never started count in full.
6. Minimize total setup/changeover minutes.
7. Minimize total worker idle minutes. For each worker with at least one
   scheduled activity: `(end of their last activity) - (availability window
   start) - (their total busy minutes)`, where busy minutes are processing
   plus assisted setups. Workers with no activities contribute 0.
8. Minimize total machine idle minutes, defined the same way per machine
   (setups count as machine busy time). Machines with no activities
   contribute 0.
9. The schedule signature (the chronologically sorted tuple sequence
   `(start, machine, worker, order, op)`) is the formal tie-breaker that
   makes the optimum unique, but it is **not** enforced for acceptance —
   see below.

## Acceptance criteria

The verifier reconstructs the timeline from `schedule.csv`, rejects any
hard-constraint violation, recomputes all metrics, and requires that
`report.json` matches the reconstruction exactly. Your objective values are
then compared against a **proven optimum** (not published here) computed
with an exact search:

- Objectives 1–4 must match the optimum exactly.
- Objectives 5–8 must not exceed the optimum by more than the absolute
  tolerances published in `instance_meta.json` (for this instance:
  unfinished 0, setup 0, worker idle 10, machine idle 10 minutes).

Any feasible schedule within these bounds passes; you do not need to
reproduce one specific activity ordering. Be warned that greedy dispatch
rules (earliest-due-date, shortest-processing-time, "start the big order
early") do not reach the optimum on this instance; expect to search.

## Output formats

### `/app/output/schedule.csv`

Header line, then one row per activity (any row order):

```
activity,machine_id,worker_id,order_id,op_id,style,start,end
SETUP,M1,,O9,O9-CUT,TEE,0,6
PROC,M1,W1,O9,O9-CUT,TEE,6,22
```

- `activity` is `SETUP` or `PROC`.
- `SETUP` rows name the operation they prepare in `order_id`/`op_id`;
  `style` is the to-style; `worker_id` is the assisting worker on
  worker-assisted machines and empty otherwise.
- `PROC` rows name the executing worker. `style` is the order's style.
- `start`/`end` are integer minutes.

### `/app/output/report.json`

```json
{
  "orders": {
    "O9": {"completed": true, "completion_time": 123, "tardiness": 0}
  },
  "objective": {
    "tier1_completed": 0,
    "tier2_completed": 0,
    "tier3_completed": 0,
    "weighted_tardiness": 0,
    "unfinished_minutes": 0,
    "setup_minutes": 0,
    "worker_idle_minutes": 0,
    "machine_idle_minutes": 0
  }
}
```

`orders` must contain every order in the instance. Incomplete orders use
`"completed": false`, `"completion_time": null`, `"tardiness": 0`. All eight
objective fields are required and must equal the values implied by your
schedule. Additional keys are ignored.

## Environment

You are working in `/app` with Python 3.13 available. Everything can be
solved with the standard library; no network access is required.

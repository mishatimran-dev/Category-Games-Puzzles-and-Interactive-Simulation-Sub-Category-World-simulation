# Garment Factory Shift Scheduling Puzzle

You are the production planner of a small garment factory for a single shift.
Five customer orders compete for four machines, three workers, shared
materials, and a hard work-in-progress limit. Your job is to produce a
**provably optimal** production schedule under the exact contract below, and
to report its metrics precisely.

This is a deterministic constraint puzzle: every rule, formula, and
tie-breaking priority is fully specified in this document. There is no hidden
randomness. The verifier reconstructs the entire timeline from your submitted
schedule against a pristine copy of the input data and recomputes every
metric itself — it never trusts a number you report, and modifying the files
under `/app/data` has no effect on verification.

## Input files (in `/app/data/`)

| File | Contents |
|---|---|
| `factory.json` | Shift horizon, work-in-progress limit, material budgets |
| `machines.json` | Machines, the operation types each supports, availability windows |
| `workers.json` | Workers, availability windows, per-type efficiency percentages |
| `setup_times.json` | Style-to-style setup matrix, including the `IDLE` initial state |
| `orders.json` | Orders: tier, style, due time, inspection code, materials, operation chains, rework definitions |
| `acceptance.json` | The published acceptance tolerances for the objective (see Acceptance) |

All times are integer minutes. The shift runs from minute `shift_start` (0)
to `shift_end` (480). Every scheduled activity must lie fully inside the
shift: `0 <= start < end <= 480`.

## Scheduling rules

**R1 — Operations and chains.** Each order lists its operations in strict
precedence order (a chain). An operation may be scheduled at most once, runs
without preemption on exactly one machine with exactly one worker, and may
only be scheduled if every earlier operation of its chain is also scheduled.
Each operation must start at or after the end of its chain predecessor.
Scheduling an order partially is allowed (see R7–R9 for what that costs).

**R2 — Eligibility.** A machine can run an operation only if the operation's
`type` appears in the machine's `operation_types`. A worker can run an
operation only if the worker's `efficiency_percent` map contains that type.

**R3 — Effective processing time.** A worker `w` performing an operation `o`
with `base_time(o)` takes exactly

```
effective_time(w, o) = ceil(base_time(o) * 100 / efficiency_percent(w, type(o)))
```

minutes, rounded **up** to the next whole minute. Example: base time 20 and
efficiency 125 gives `ceil(20*100/125) = 16`; base time 30 and efficiency 80
gives `ceil(37.5) = 38`. The verifier requires every scheduled activity's
duration to equal this value exactly.

**R4 — Availability windows.** Processing must lie entirely inside both the
assigned machine's `[available_from, available_to]` window and the assigned
worker's window. A worker or machine can perform at most one activity at a
time. Workers move between machines instantaneously.

**R5 — Setups and changeovers.** Every machine starts the shift in style
state `IDLE`. Before a machine processes a task whose garment style has a
positive setup cost from the machine's current state (i.e.
`setup_times[state][style] > 0`), the machine must undergo a setup of exactly
that many minutes:

* The first task on a machine pays `setup_times["IDLE"][style]`.
* A later task pays `setup_times[prev_style][style]`, where `prev_style` is
  the style of the previous task **processed** on that machine. In this
  instance the same-style diagonal is 0, so consecutive same-style tasks need
  no setup.
* After processing a task, the machine's state becomes that task's style.
* A setup occupies the machine (it must lie inside the machine's window and
  must not overlap any other activity on that machine) but does **not**
  occupy any worker: setups are unassisted in this instance.
* The setup must finish at or before its task starts (an idle gap between
  setup end and task start is allowed), and on that machine's timeline the
  setup must be immediately followed by its task: no other task or setup may
  be scheduled on that machine between a setup and the task it prepares.
* When the required setup is 0 minutes, no setup activity may be listed.

**R6 — Inspection and rework.** Each order marks exactly one operation with
`requires_inspection: true`. Inspection happens instantaneously when that
operation completes and is not a separate activity. Rework is required if and
only if

```
inspection_code % 5 == 0
```

for that order. When rework is required, the order's `rework_operation` must
be performed **between** the inspected operation and the next operation of
the chain (it becomes part of the chain: it may only be scheduled after the
inspected operation, and later operations may only be scheduled after it).
Rework uses the same eligibility and effective-time rules as any operation of
its type, can happen at most once per order, and does not trigger another
inspection. If the inspected operation never completes, rework is never
triggered. Orders whose `inspection_code` is not divisible by 5 must never
schedule their rework operation.

**R7 — Order completion.** An order is **completed** when every operation of
its chain — including the rework operation if and only if rework was
triggered — finishes by `shift_end`. There is no partial completion credit at
the completion level.

**R8 — Work-in-progress limit.** An order is **open** from the start of its
first processing activity (setups do not open an order) until the completion
of its final required operation. An order that starts but is not completed
stays open through `shift_end`. At every instant, at most
`max_open_orders` (from `factory.json`) orders may be open. Intervals are
half-open: an order closing at minute `t` does not overlap an order opening
at minute `t`.

**R9 — Materials.** When an order starts (schedules any processing), it
immediately consumes its full material requirements. For each material, the
total consumed by all started orders must not exceed the available amount in
`factory.json`. Orders that are never started consume nothing.

## Objective (lexicographic — earlier levels always dominate)

1. **Maximize** completed Tier-1 orders.
2. **Maximize** completed Tier-2 orders.
3. **Maximize** completed Tier-3 orders.
4. **Minimize** total weighted tardiness over **completed** orders:
   `sum(priority_weight * max(0, completion_time - due_time))` with weights
   Tier 1 = 100, Tier 2 = 10, Tier 3 = 1.
5. **Minimize** unfinished processing minutes: the sum of `base_time` (not
   efficiency-adjusted) of every operation not completed by shift end —
   including all operations of orders never started, and including a rework
   operation only if rework was triggered but not completed.
6. **Minimize** total setup minutes.
7. **Minimize** total worker idle minutes: for each worker, the length of
   their availability window minus their total processing minutes, summed
   over all workers.
8. **Minimize** total machine idle minutes: for each machine, the length of
   its availability window minus its total busy minutes (processing plus
   setup), summed over all machines.

## Acceptance criteria

Your schedule must satisfy **all** hard constraints (any violation scores 0),
and its objective tuple is compared against the proven optimum for this
instance (computed with an exact solver and per-level optimality proofs, and
not disclosed here):

* Levels 1–4 (`tier1_completed`, `tier2_completed`, `tier3_completed`,
  `weighted_tardiness`) must match the optimum **exactly**.
* Levels 5–8 must be within the absolute tolerances published in
  `/app/data/acceptance.json` (currently: `unfinished_minutes` ±0,
  `setup_minutes` ±0, `worker_idle_minutes` ±10, `machine_idle_minutes` ±10).

Any schedule meeting these criteria is accepted, regardless of how its
activities are ordered — alternative optima are fine. Warning: locally
sensible strategies (serving the earliest due date, always using the fastest
qualified worker, dropping the biggest order, minimizing setups first) are
all provably incompatible with these criteria on this instance. Expect to
need global optimization or exhaustive reasoning, not dispatch heuristics.
Google OR-Tools (`ortools`, CP-SAT) is preinstalled in this environment; you
may use it, any other solver you install, or your own search.

## Required outputs (in `/app/`)

### 1. `/app/schedule.csv`

Exact header, one row per activity:

```
activity,order_id,op_id,machine_id,worker_id,start,end
```

* `activity` is `setup`, `process`, or `rework` (`rework` exactly for rework
  operations, `process` for normal operations).
* Setup rows carry the `order_id`/`op_id` of the task they prepare, the
  `machine_id`, an **empty** `worker_id`, and their own start/end minutes.
* `start`/`end` are integers with `0 <= start < end <= 480`.
* Row order in the file does not matter.

### 2. `/app/report.json`

A JSON object with exactly these three top-level keys. Every field must match
the verifier's own reconstruction of your `schedule.csv` exactly:

```json
{
  "orders": {
    "<order_id>": {
      "status": "completed" | "started_incomplete" | "not_started",
      "completion_time": <int, or null unless completed>,
      "tardiness": <int, or null unless completed>,
      "rework_triggered": <bool>
    }
  },
  "objective": {
    "tier1_completed": <int>,
    "tier2_completed": <int>,
    "tier3_completed": <int>,
    "weighted_tardiness": <int>,
    "unfinished_minutes": <int>,
    "setup_minutes": <int>,
    "worker_idle_minutes": <int>,
    "machine_idle_minutes": <int>
  },
  "utilization": {
    "worker_busy_minutes": { "<worker_id>": <int> },
    "machine_busy_minutes": { "<machine_id>": <int> }
  }
}
```

Notes: `orders` has one entry per order. `rework_triggered` is `true` iff the
order's `inspection_code` is divisible by 5 **and** its inspected operation
completed. `completion_time` and `tardiness` are `null` for non-completed
orders (`tardiness` may be 0 for on-time completed orders).
`worker_busy_minutes` counts processing only; `machine_busy_minutes`
includes setups. Include every worker and every machine, even with 0
minutes.

### 3. `/app/run.sh`

An executable script that deterministically regenerates
`/app/schedule.csv` and `/app/report.json` from `/app/data` when run with
`bash /app/run.sh` from `/app`. The verifier deletes your outputs, reruns
this script (5-minute limit), and requires the regenerated files to be
identical in content to the submitted ones. Leave any code it needs (e.g. a
solver script) in place under `/app`.

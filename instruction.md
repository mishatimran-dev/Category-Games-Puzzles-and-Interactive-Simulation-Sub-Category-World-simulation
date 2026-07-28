# Garment Factory Shift Puzzle

You are the production planner for a garment factory running a single shift.
Your job is to produce a **provably excellent production schedule** for today's
order book, under tightly coupled worker, machine, material, and
work-in-progress constraints.

This is a deterministic constraint puzzle. Every rule is specified exactly in
this document; there is no randomness and no hidden rule. The verifier
reconstructs the entire timeline from your submitted schedule and the input
files, recomputes every metric itself, and compares your schedule's objective
tuple against the proven optimum for this instance.

It then re-runs your solver against a **held-out instance you have never
seen** — same rules, different data — and requires an optimal schedule for
that one too. Build a general solver, not an answer for this instance. See
"Generalization" below for the exact contract.

## Input files (do not modify them)

All inputs are in `/app/data/`. The verifier checks their integrity; if you
change them, you fail.

| File | Contents |
|---|---|
| `factory.json` | Shift end, work-in-progress cap, fabric supply, acceptance tolerances |
| `orders.json` | Orders: tier, style, fabric needs, due time, inspection code, operation chain, rework operation |
| `workers.json` | Workers: availability windows and per-operation-type efficiency percentages |
| `machines.json` | Machines: supported operation types and availability windows |
| `setup_matrix.json` | Sequence-dependent setup minutes between garment styles (including from `IDLE`) |

All times are integer minutes from shift start (minute 0). All activity
intervals are half-open `[start, end)`.

## Scheduling rules

### Operations and precedence

- Each order has an ordered chain of operations (`CUT` → `SEW` → `INSPECT` →
  `FINISH`), plus possibly a rework operation (see below). Operations are
  atomic: no preemption, no splitting.
- An operation may be scheduled only if **every earlier operation in its
  order's chain is also scheduled**, and it may not start before the
  immediately preceding operation ends.
- Partial schedules are legal: you may leave any suffix of an order's chain
  unscheduled (this incurs unfinished-work penalties and forfeits the order's
  completion).
- Each operation may appear **at most once** in the schedule.

### Workers and machines

- Every scheduled operation needs exactly one worker and one machine,
  both eligible for the operation's type. A worker is eligible if the type
  appears in their `efficiency_percent` map; a machine is eligible if the type
  appears in its `operation_types` list.
- A worker or machine can do only one thing at a time.
- Processing must lie fully inside **both** the worker's and the machine's
  availability window, and inside the shift `[0, shift_end_min)`.
- Effective processing time for worker `w` on operation `o`:

  ```
  effective_minutes = ceil(base_min(o) * 100 / efficiency_percent(w, type(o)))
  ```

  Example: base 20 min at 125% efficiency → ceil(2000/125) = 16 minutes.
  Your schedule rows must use **exactly** this duration.

### Setups and changeovers

Each machine has a style state, initially `IDLE`.

- Before a machine processes a task whose garment style differs from the style
  of the previous task processed on that machine (or before its first task,
  from `IDLE`), a setup of exactly `setup_matrix[prev_style][new_style]`
  minutes is required. Same-style transitions cost 0 in this factory.
- Every required nonzero setup must appear in your schedule as its own
  `SETUP` row on that machine, attributed to the upcoming task's
  `order_id`/`operation_id`.
- A setup occupies the machine (no overlap with anything else on it), must
  finish before its task's processing begins, must start no earlier than the
  end of the machine's preceding activity, and must lie fully inside the
  machine's availability window. Setups in this factory are **not**
  worker-assisted (`worker_id` stays empty) and cannot cross the shift end.
- Do **not** emit `SETUP` rows for zero-minute (same-style) transitions.

### Inspection and rework (deterministic)

- An order requires rework **iff** `inspection_code % 5 == 0`.
- For such orders, the designated `rework_operation` from `orders.json` is
  inserted into the chain **immediately after** `INSPECT` (before `FINISH`).
  It follows all normal worker/machine eligibility, duration, and precedence
  rules and is a required operation of that order.
- Orders whose code is not divisible by 5 have no rework operation; scheduling
  one for them is invalid.

### Materials

- An order's fabric (`fabric_units` of its `fabric` type) is committed the
  moment its first operation (`CUT`) is scheduled. Across the whole shift, the
  total committed units per fabric type must not exceed `fabric_supply`.

### Work-in-progress cap

- An order is **open** from the start of its first scheduled operation until
  the end of its last scheduled operation.
- At any moment, at most `max_open_orders` orders may be open (intervals are
  half-open, so an order ending at minute t does not overlap one starting at
  minute t).

## Objective (exact lexicographic order)

Schedules are compared component by component; earlier components always
dominate later ones:

1. **Maximize** completed Tier-1 orders
2. **Maximize** completed Tier-2 orders
3. **Maximize** completed Tier-3 orders
4. **Minimize** total weighted tardiness:
   `sum over completed orders of weight(tier) * max(0, completion - due_min)`
   with weights Tier 1 = 100, Tier 2 = 10, Tier 3 = 1
5. **Minimize** unfinished base minutes: the sum of `base_min` over all
   required operations (including required rework) that are not scheduled
6. **Minimize** total setup/changeover minutes
7. **Minimize** total worker idle minutes: for each worker, the minutes inside
   their availability window not spent processing, summed over workers
8. **Minimize** total machine idle minutes: for each machine, the minutes
   inside its availability window not spent processing or in setup, summed
   over machines

An order is **completed** iff every operation in its (rework-expanded) chain
is scheduled; its completion time is the end of its last operation.

## Required outputs

Produce all three in `/app`:

### 1. `/app/schedule.csv`

Exact header, one row per activity, any row order:

```
activity_type,machine_id,worker_id,order_id,operation_id,start,end
```

- `activity_type` is `PROCESS` or `SETUP`.
- `PROCESS` rows carry the worker; `SETUP` rows leave `worker_id` empty and
  name the task the setup precedes.
- `start`/`end` are integer minutes.

### 2. `/app/report.json`

Exactly this shape (all orders present, keys as shown):

```json
{
  "orders": {
    "O1": {"completed": true, "completion_min": 146, "tardiness_min": 0, "weighted_tardiness": 0},
    "O6": {"completed": false, "completion_min": null, "tardiness_min": 0, "weighted_tardiness": 0}
  },
  "objective": {
    "tier1_completed": 0, "tier2_completed": 0, "tier3_completed": 0,
    "weighted_tardiness": 0, "unfinished_base_minutes": 0, "setup_minutes": 0,
    "worker_idle_minutes": 0, "machine_idle_minutes": 0
  }
}
```

(The numbers above are placeholders, not answers.) Every value must match the
verifier's own reconstruction of your `schedule.csv` exactly.

### 3. `/app/solve.sh`

An executable script that regenerates `schedule.csv` and `report.json`. It
**must** accept two optional positional arguments:

```
/app/solve.sh [DATA_DIR] [OUT_DIR]
```

- `DATA_DIR` — directory holding the five input files, default `/app/data`.
- `OUT_DIR` — directory to write `schedule.csv` and `report.json` into,
  default `/app`.

So `/app/solve.sh` with no arguments must reproduce your submitted outputs,
and `/app/solve.sh /some/other/data /some/out` must solve *that* instance and
write both files into `/some/out`. Read the instance only from `DATA_DIR`;
write outputs only into `OUT_DIR`.

## Generalization: your solver is re-run on an unseen instance

**This is the part most submissions get wrong, so read it carefully.**

After checking your submitted files, the verifier runs your `/app/solve.sh`
twice more:

1. against `/app/data` (reproducibility), and
2. against a **held-out instance you have never seen**, in a directory
   supplied on the command line.

Both runs must produce a feasible, optimal schedule for the instance they were
given. Consequences:

- Hard-coding this instance's answer, or shipping a `solve.sh` that ignores its
  arguments and reprints a stored file, **fails**.
- Reading the instance from anywhere other than `DATA_DIR` — including
  hard-wiring `/app/data` — **fails**.

The held-out instance obeys **exactly** the rules in this document. Nothing new
is introduced. Only the data differs, and it differs freely:

- different numbers of orders, workers, and machines;
- different style codes, fabric names, and operation identifiers (do not assume
  the strings in this instance, e.g. `DNM` or `DENIM`, appear at all);
- different shift length, WIP cap, availability windows, efficiencies,
  setup matrix values, due dates, tiers, and inspection codes;
- a different set of orders requiring rework, and different machines eligible
  for each operation type.

The operation types (`CUT`, `SEW`, `INSPECT`, `FINISH`, `REWORK`), the chain
order, the rework rule (`inspection_code % 5 == 0`, inserted after `INSPECT`),
the tier weights (100/10/1), the duration formula, and the eight-component
lexicographic objective are all fixed and will not change.

Each of the two re-runs is given its own wall-clock budget of **600 seconds**;
exceeding it fails that run. The held-out instance is comparable in size to
this one, and the reference solver proves optimality on it in under 5 seconds.

## Acceptance criteria

Your submission passes only if **all** of the following hold:

1. `schedule.csv` violates no rule above (any hard-constraint violation fails).
2. `report.json` matches the verifier's independent reconstruction exactly.
3. Objective components 1–6 of your schedule **equal the proven optimal
   values** for this instance (computed by an exact solver; not disclosed
   here).
4. Objective components 7–8 are within the absolute tolerances published in
   `factory.json` (`acceptance_tolerances`) of the reference optimum.
5. Re-running `/app/solve.sh` on `/app/data` reproduces outputs that still meet
   criteria 1–4.
6. Running `/app/solve.sh` on the held-out instance produces outputs that meet
   the same criteria against *that* instance's proven optimum.

A locally sensible dispatch heuristic will not pass. Expect to need real
optimization or exhaustive search with backtracking; `ortools` (CP-SAT) is
preinstalled, and you may use any approach that terminates in time.

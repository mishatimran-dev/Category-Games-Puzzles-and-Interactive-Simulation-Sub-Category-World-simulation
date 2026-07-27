# mishatimran-dev/garment-factory-scheduling

**Category:** Games Puzzles and Interactive Simulation · **Sub-category:** Puzzle solving

A deterministic production-planning puzzle. The agent receives a fully
specified factory model (orders, precedence chains, machine/worker
eligibility, efficiency percentages, sequence-dependent setups, availability
windows, a work-in-progress cap, shared material budgets, and deterministic
inspection/rework rules) and must submit a schedule whose objective tuple
matches a **proven lexicographic optimum** — exactly on the four primary
levels, within small published absolute tolerances on the four secondary
levels.

## Why it is hard

The instance is small enough to state on one page but is engineered so that
every natural local strategy is provably locked out of acceptance. The
best-achievable tuple was proven per strategy *family* by re-running the
exact CP-SAT model with the family imposed as a hard constraint
(`solution/authoring/analysis.py`):

| Strategy family (proven best inside family) | Objective tuple | Fails at |
|---|---|---|
| Unrestricted optimum | `(1, 2, 1, 0, 55, 120, 775, 1105)` | — |
| Start ORD-E (earliest due date instinct) | `(1, 2, 1, 0, 115, 70, 910, 1290)` | level 5 (unfinished) |
| Always use the fastest eligible worker | `(1, 2, 1, 0, 55, 125, 912, 1237)` | level 6 (setup) |
| Never start ORD-D ("drop the big hoodie") | `(1, 2, 1, 0, 115, 70, 910, 1290)` | level 5 (unfinished) |

Traps built into the data:

* **Materials force a sacrifice.** Thread demand across all five orders is
  56 against a budget of 55: exactly one order must never be started. The
  earliest-due order (ORD-E, due minute 210) is the one the optimum
  abandons — every earliest-due-date dispatcher starts it and loses.
* **Unfinished-minutes inversion.** Dropping the big rework-laden hoodie
  ORD-D "feels" right (it frees the most capacity) but costs 115 unfinished
  base minutes versus 55 for dropping ORD-E; zero tardiness is achievable
  either way, so level 5 decides — against the intuition.
* **Idle-minutes inversion.** Worker idle is *window minus busy*, so the
  level-7 optimum deliberately assigns *slower* qualified workers wherever
  levels 1–6 leave slack (e.g. the 80 %-efficiency cutter sews for 113
  minutes). "Use your best people" fails the ±10 tolerance by ~130 minutes.
* **Tight coupling.** The Tier-1 dress completes at minute 430 — exactly its
  due time — and only if its 25-minute rework is assigned to the 100 %
  worker rather than the one already at the machine (which would end at 437
  and cost 700 weighted-tardiness points).
* **Deterministic rework** (`inspection_code % 5 == 0`) inserts extra SEW
  work mid-chain for two orders; miscounting it breaks either feasibility or
  the reported metrics.
* **WIP cap 2** with open-until-shift-end semantics for abandoned starts,
  plus a machine that opens late and one that closes early, plus a worker
  arriving at minute 120.

## Verification

`tests/test_outputs.py` reconstructs the full timeline from
`/app/schedule.csv` using a pristine copy of the inputs (shipped under
`tests/data/`, so tampering with `/app/data` cannot influence scoring) and
checks every hard constraint independently: eligibility, exact
efficiency-adjusted durations, precedence, rework insertion, setup pairing
and style-state transitions, machine/worker overlap, availability windows,
WIP, and materials. It then requires `/app/report.json` to equal its own
reconstruction field-for-field, the objective tuple to meet the published
acceptance criteria against the proven optimum (`tests/expected.json`), and
`/app/run.sh` to deterministically regenerate both outputs. Reported totals
are never trusted.

The reference optimum was produced by `solution/solver.py`, an exact CP-SAT
model optimized level by level with a proof of optimality at every level
(status `OPTIMAL` required before pinning and descending). The oracle
solution runs this solver live in the container (~5 s) and passes the
verifier; the same solver with family constraints generates the difficulty
table above.

## Layout

```
environment/          Dockerfile (python:3.11-slim + ortools/pytest) + /app/data inputs
instruction.md        Complete published contract given to the agent
solution/solve.sh     Oracle: installs solver.py as /app/run.sh and runs it
solution/solver.py    Exact lexicographic CP-SAT reference solver
solution/authoring/   analysis.py: proven best-in-family tuples (difficulty evidence)
tests/test.sh         Verifier entry point (writes /logs/verifier/reward.txt)
tests/test_outputs.py Standalone verifier (independent reimplementation)
tests/data/           Pristine input copy used for verification
tests/expected.json   Proven optimal tuple + published tolerances
```

## Reproduce locally

```bash
harbor run -a oracle -p garment-factory-scheduling   # expect reward 1
harbor run -a nop    -p garment-factory-scheduling   # expect reward 0
```

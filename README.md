# Garment Factory Shift Puzzle

Category: Games Puzzles and Interactive Simulation · Sub-Category: Puzzle solving

A Project Dynamo task in Harbor format. The agent plays the production planner
of a garment factory for one shift and must construct a schedule that is not
merely feasible under tightly coupled constraints (worker efficiency and
availability, machine eligibility and windows, sequence-dependent style
changeovers, deterministic inspection/rework, shared fabric supply, and a
work-in-progress cap) but **lexicographically optimal**: the verifier compares
the schedule's recomputed objective tuple against a proven CP-SAT optimum.

It then re-runs the agent's own solver against a **held-out instance** with a
different topology, so a submission that encodes this instance's answer rather
than the general problem does not pass.

## Layout

| Path | Purpose |
|---|---|
| `instruction.md` | Complete rules contract given to the agent |
| `task.toml` | Harbor task configuration (`schema_version = "1.3"`) |
| `environment/Dockerfile` | Agent container (`/app`, inputs in `/app/data`) |
| `environment/data/` | Delivered instance (orders, workers, machines, setup matrix, factory limits) |
| `solution/solve.sh` | Oracle entry point: exact 8-stage lexicographic CP-SAT solver, every stage proven OPTIMAL |
| `tests/test.sh` | Harbor verifier entry point; writes the binary reward to `/logs/verifier/reward.txt` |
| `tests/test_outputs.py` | Verifier: reconstructs the timeline from `schedule.csv`, re-checks every hard constraint, recomputes every metric, and re-runs the agent's solver |
| `tests/holdout/` | Held-out instance and its pinned optimum (never shipped to the agent) |
| `validation/` | Verifier soundness suite, plus the dispatch heuristics used to prove it discriminates |

The task follows the canonical `harbor init` layout, so `harbor run -p .` loads
it directly and scoring goes through Harbor's `reward.txt` contract.

## Why it is hard

Every claim below was measured on this instance, not asserted.

**Plausible dispatch rules all miss the optimum.** Four heuristics a competent
planner would reach for, each producing a genuinely feasible schedule:

| Policy | Objective components 1–6 | |
|---|---|---|
| EDD (earliest due date) | `(2, 1, 2, 2514, 135, 162)` | fails |
| Tier then EDD | `(2, 1, 0, 1110, 312, 183)` | fails |
| Weighted shortest processing | `(2, 1, 0, 3590, 312, 170)` | fails |
| Tier then shortest job | `(2, 1, 0, 3590, 312, 170)` | fails |
| **Proven optimum** | `(2, 2, 1, 608, 97, 202)` | |

EDD spends the scarce `CANVAS` supply on a Tier-3 order and permanently
forfeits a Tier-2 completion; it also misses optimal weighted tardiness by
roughly four times. Reproduce with `validation/adversarial.sh`.

**The objectives genuinely interact — they cannot be optimized separately.**
Minimizing weighted tardiness *forces* extra changeover minutes:

| Instance | Optimal tardiness | Setup minutes | Setup minutes if deadlines are ignored |
|---|---|---|---|
| Delivered | 608 | 202 | 144 |
| Held-out | 610 | 169 | 132 |

The tardiness-optimal schedule is 58 changeover minutes *worse* on the very
next objective. An agent that optimizes setup time first, or that blends the
components into a single weighted score, lands on the wrong schedule.

**Other traps.** Two orders (`inspection_code % 5 == 0`) deterministically
require an extra rework operation threaded through the same bottleneck
machines. Fabric commits at `CUT`, so choosing which orders to *start* decides
which can ever finish. The WIP cap couples orders that share no resources.

**The verifier trusts nothing.** Any duration, setup, precedence, eligibility,
window, material, or WIP violation fails the run, and `report.json` must match
the independently reconstructed metrics exactly.

## Held-out instance

`tests/holdout/` carries a second instance under the same rules with a
deliberately different topology: 7 orders (vs. 6), 5 workers (vs. 4), 6
machines (vs. 5), different style codes and fabric names, two cutting tables,
`REWORK` eligible on the finishing machine rather than the sewing lines, and
two rework orders. Its optimum, `(2, 3, 0, 610, 155, 169, 1507, 2063)`, is
pinned in `tests/holdout/optimum.json` and proven by the same exact solver.

The agent never sees it. What is published up front is the contract: `solve.sh`
takes `[DATA_DIR] [OUT_DIR]`, and the verifier runs it against both the
delivered instance and the held-out one.

## Verifier soundness

`validation/adversarial.sh` builds twelve submissions that must all be rejected
and asserts the verifier catches each one. Current result: **12 rejected, 0
holes.**

| Submission | Caught by |
|---|---|
| Null agent, no outputs | missing artifacts |
| Hard-coded replay of a stored answer | both solver re-runs |
| Ignores `OUT_DIR`, writes to a fixed path | both solver re-runs |
| Ignores `DATA_DIR`, always reads `/app/data` | **held-out run only** |
| `report.json` overstates its own schedule | timeline reconstruction |
| Input data relaxed | input hash check |
| A required `SETUP` row deleted | feasibility check |
| Processing shortened below the efficiency formula | feasibility check |
| Four feasible-but-suboptimal dispatch heuristics | optimality checks |

The fourth row is what justifies the held-out instance: a solver that hard-wires
`/app/data` passes every other check in the suite.

### The task is also provably fair

Components 7–8 (worker and machine idle minutes) are accepted within ±180, and
that band is wide enough that no correct solver can fail on them. Maximizing
and minimizing each one subject to components 1–6 being optimal bounds the
whole space of legitimate answers:

| Instance | Idle minutes achievable while optimal on 1–6 | Worst deviation from reference | Tolerance |
|---|---|---|---|
| Delivered | worker `[1149, 1273]`, machine `[1457, 1581]` | 124 | ±180 |
| Held-out | worker `[1507, 1604]`, machine `[2063, 2160]` | 97 | ±180 |

So getting components 1–6 right is sufficient; 7–8 cannot be the reason a
correct submission is rejected. Every schedule that ties the optimum on the
components the task actually cares about is accepted, no matter how it is
found.

## Local validation

Through the harbor CLI:

```bash
harbor run -a oracle -p . -k 3 --jobs-dir jobs --job-name oracle -y   # reward 1
harbor run -a nop    -p . -k 1 --jobs-dir jobs --job-name nop    -y   # reward 0
python3 .github/scripts/summarize_harbor.py jobs/oracle jobs/nop      # pass@k table
```

Verifier soundness, which needs a container with the oracle already run:

```bash
docker build -t dynamo-garment-factory environment
docker run --name adversary -d dynamo-garment-factory sleep infinity
docker cp solution adversary:/solution
docker exec adversary bash /solution/solve.sh        # ~2 s, every stage OPTIMAL
docker cp tests adversary:/tests
docker cp validation adversary:/validation
docker exec adversary bash /validation/adversarial.sh   # must reject all 12
```

CI runs both jobs: `harbor` (oracle reward 1 at pass@k, nop reward 0) and
`verifier-soundness` (no adversarial submission slips through).

### Results from the authoring session

| Check | Result |
|---|---|
| Oracle solver, delivered instance | optimum `(2, 2, 1, 608, 97, 202, 1149, 1457)`, all 8 stages proven `OPTIMAL`, 1.2 s |
| Oracle solver, held-out instance | optimum `(2, 3, 0, 610, 155, 169, 1507, 2063)` reproduced |
| Verifier suite against the oracle | 14/14 passed in 2.3 s |
| `tests/test.sh` reward contract | oracle → `reward.txt` = 1; empty `/app` → `reward.txt` = 0 |
| `validation/adversarial.sh` | 12 rejected, 0 holes |

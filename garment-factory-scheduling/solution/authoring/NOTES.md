# Authoring notes

## How the reference optimum was established

`solution/solver.py` encodes the full published contract as a CP-SAT model:

* optional interval variables per (operation, worker) with exact
  ceil-rounded durations, and per-worker `NoOverlap`;
* machine sequencing via `AddCircuit` with sequence-dependent setup arcs
  (including the `IDLE` first-use arc, which also enforces that the setup
  fits after the machine window opens);
* monotone chain scheduling per order with the rework operation inserted
  after the inspected operation when `inspection_code % 5 == 0`;
* WIP as a cumulative over per-order open intervals that extend to
  `shift_end` when an order starts but does not complete;
* material budgets over started orders.

The eight objective levels are optimized sequentially. Each level requires
CP-SAT status `OPTIMAL` (a proof, not a timeout) before the level's value is
pinned as an equality and the search descends. The final schedule is then
re-simulated independently (`reconstruct_report`) and the reconstructed
tuple must equal the proven tuple before the outputs are written.

The model-vs-verifier redundancy is deliberate: `tests/test_outputs.py` is a
from-scratch reimplementation of the contract that shares no code with the
solver. The oracle's schedule passing the strict verifier corroborates that
the model's feasibility encoding matches the published contract.

## Determinism

The solver runs with `num_search_workers = 1` and a fixed random seed, so
`/app/run.sh` (which reruns the solver) reproduces byte-identical outputs —
required by the verifier's regeneration check.

## Difficulty evidence

`analysis.py` proves the best achievable tuple *inside* each greedy strategy
family by imposing the family as a hard constraint and re-running the full
lexicographic optimization (all levels again proven optimal):

| Family | Proven best tuple |
|---|---|
| Unrestricted | `(1, 2, 1, 0, 55, 120, 775, 1105)` |
| Start ORD-E (earliest due) | `(1, 2, 1, 0, 115, 70, 910, 1290)` |
| Fastest eligible worker everywhere | `(1, 2, 1, 0, 55, 125, 912, 1237)` |
| Never start ORD-D | `(1, 2, 1, 0, 115, 70, 910, 1290)` |

Acceptance requires levels 1–4 exact, `unfinished_minutes` ±0,
`setup_minutes` ±0, idle levels ±10 — every family above misses by a wide
margin (60 unfinished minutes, or 5 setup minutes plus ~135 idle minutes).
Because these are proofs over entire families rather than samples of
individual heuristics, no amount of tie-break tuning rescues them.

## Instance tuning highlights

* THREAD budget 55 vs total demand 56 forces exactly one order to be
  sacrificed; tier arithmetic makes it a Tier-3 order (keep both Tier-2s).
* ORD-A (Tier 1) completes at minute 430 — exactly its due time — only when
  its triggered 25-minute rework is assigned to W_BEN (25 min) rather than
  W_ANA (32 min), even though W_ANA is otherwise the idle-minimizing choice.
* `M_MULTI` opens at minute 90, `M_FIN` closes at 420, `W_CARA` arrives at
  120: the finishing stage must straddle both machines.
* Setup optimum (120) requires keeping the two TEE tier-2 orders adjacent on
  every machine they share and threading the DRESS changeover exactly once.

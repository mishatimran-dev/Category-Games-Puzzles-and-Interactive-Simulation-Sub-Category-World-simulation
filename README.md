# Garment Factory Shift Puzzle

Category: Games Puzzles and Interactive Simulation · Sub-Category: Puzzle solving

A Project Dynamo task in Harbor format. The agent plays the production planner
of a garment factory for one shift and must construct a schedule that is not
merely feasible under tightly coupled constraints (worker efficiency and
availability, machine eligibility and windows, sequence-dependent style
changeovers, deterministic inspection/rework, shared fabric supply, and a
work-in-progress cap) but **lexicographically optimal**: the verifier compares
the schedule's recomputed objective tuple against a proven CP-SAT optimum.

## Layout

| Path | Purpose |
|---|---|
| `instruction.md` | Complete rules contract given to the agent |
| `task.toml` | Harbor task configuration |
| `environment/Dockerfile` | Agent container (`/app`, inputs in `/app/data`) |
| `environment/data/` | Deterministic instance (orders, workers, machines, setup matrix, factory limits) |
| `solution/` | Oracle: exact 8-stage lexicographic CP-SAT solver, every stage proven OPTIMAL |
| `tests/` | Verifier: reconstructs the full timeline from `schedule.csv`, re-checks every hard constraint, recomputes all metrics, and compares against the pinned proven optimum |

## Why it is hard

- A locally sensible earliest-due-date heuristic completes the wrong order set
  (it spends the scarce CANVAS fabric on a Tier-3 order, permanently losing a
  Tier-2 completion) and misses optimal weighted tardiness by ~4x.
- Minimal weighted tardiness (608) provably *forces* extra changeover minutes
  (202 vs. 144 with relaxed deadlines) — objectives interact and cannot be
  optimized independently.
- Two orders (`inspection_code % 5 == 0`) deterministically require an extra
  rework operation that must be threaded through the same bottleneck machines.
- The verifier trusts nothing: any duration, setup, precedence, eligibility,
  window, material, or WIP violation fails the run, and `report.json` must
  match the independently reconstructed metrics exactly.

## Local validation

```bash
docker build -t dynamo-garment-factory environment
docker run --name oracle -d dynamo-garment-factory sleep infinity
docker cp solution oracle:/solution && docker cp tests oracle:/tests
docker exec oracle bash /solution/solve.sh
docker exec oracle bash /tests/run-tests.sh   # must pass
```

The `null-agent-fails` CI job additionally checks that the verifier fails when
no solution is produced.

## Additional variant: `tasks/garment-factory-scheduling`

An independently built second instance of the same proposal, kept alongside
the primary root-level task above. It uses a stdlib-only exact
branch-and-bound oracle (~0.3 s, no CP-SAT dependency), a different
deterministic instance (`gf-01`: JKT fabric stock makes the Tier-1 and Tier-3
jacket orders mutually exclusive; a WIP cap gates the fourth cut; a late
worker window and changeover matrices defeat EDD/SPT dispatch), and its own
independent verifier with published absolute acceptance tolerances in
`environment/data/instance_meta.json`. See
`tasks/garment-factory-scheduling/solution/NOTES.md` for the optimality
argument and cross-checks. The root-level CI workflow validates only the
primary task.

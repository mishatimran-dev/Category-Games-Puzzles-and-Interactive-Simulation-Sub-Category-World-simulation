# Project Dynamo — Games, Puzzles and Interactive Simulation

Category: Games Puzzles and Interactive Simulation
Sub-Category: Puzzle solving (deterministic world/factory simulation)

## Task: `tasks/garment-factory-scheduling`

A deterministic multi-stage garment factory scheduling puzzle in Harbor
format. The agent receives structured JSON inputs (orders, workers,
machines, setup matrices, materials, WIP cap, shift limits) in `/app/data`
and must produce a lexicographically optimal production schedule
(`schedule.csv`), a matching `report.json`, and a deterministic `run.sh`
that regenerates both.

Layout:

```
tasks/garment-factory-scheduling/
├── task.toml            # Harbor task config
├── instruction.md       # full scheduling & scoring contract given to the agent
├── environment/
│   ├── Dockerfile       # python:3.13-slim + pytest; copies data into /app
│   └── data/            # the puzzle instance (orders, workers, machines, ...)
├── solution/
│   ├── solve.sh         # oracle entrypoint
│   ├── solver.py        # exact branch-and-bound reference solver (~0.3 s)
│   └── NOTES.md         # optimality proof sketch and cross-checks
└── tests/
    ├── run-tests.sh     # verifier entrypoint (pytest)
    └── test_outputs.py  # independent timeline reconstruction + acceptance
```

The verifier rebuilds the entire timeline from `schedule.csv`, enforces
every hard constraint (precedence, eligibility, efficiency rounding,
sequence-dependent setups, availability windows, WIP cap, materials,
deterministic rework), recomputes the eight-part lexicographic objective,
requires `report.json` to match, and compares against a proven optimum with
the tolerances published in `data/instance_meta.json`. It never trusts
reported totals.

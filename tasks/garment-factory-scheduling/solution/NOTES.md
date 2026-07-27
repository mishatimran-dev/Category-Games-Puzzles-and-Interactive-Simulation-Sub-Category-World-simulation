# Reference solution notes

`solver.py` computes the proven lexicographic optimum for instance `gf-01`
with an exhaustive branch-and-bound. Why the search is exact:

1. **Material dominance.** JKT_SHELL stock is 40; O1 needs 18 and O5 needs
   25, so at most one of them can ever start CUT. Completing O1 (Tier 1)
   lexicographically dominates any schedule that cuts O5 instead
   (tier1 = 2 vs 1), and with O1 chosen there is no JKT fabric left for even
   a partial O5 cut. Hence the optimum works exactly the order set
   {O1, O2, O3, O4} and `unfinished_minutes = 170` (O5's full base time) is
   a hard floor.
2. **Worker/machine collapse.** Every machine has exactly one eligible
   worker (W1-M1, W2-M2, W3-M3, W4-M4; W3 cannot sew JKT, which forces both
   JKT sews onto M2). A schedule is therefore fully determined by the
   processing sequence per machine plus timing.
3. **Canonical timing.** All eight objectives are monotone in activity end
   times, and setup minutes depend only on the sequences, so left-shifting
   every activity to its earliest feasible start (with the WIP cap enforced
   as a gate on each order's first operation) is lexicographically optimal
   for fixed sequences. Searching canonical timings over all sequences is
   therefore exact.
4. **Enumeration.** Cut sequences (4!) x sew assignments/sequences (60) are
   enumerated outright; the finishing machine's sequence is searched by DFS
   interleaved with an event-driven joint simulation (the WIP cap couples
   finishing completions to later cut starts). Pruning uses sound lower
   bounds only: tier-count upper bounds, committed tardiness, committed
   setup plus a shortest-style-path bound on remaining changeovers (valid
   because both setup matrices satisfy the triangle inequality). Idle
   minutes are never used to prune, only compared at leaves.

The optimum was cross-checked by (a) rerunning with config-level pruning
disabled and (b) rerunning with the exploration order reversed; all three
searches return the identical tuple:

```
tier1=2, tier2=2, tier3=0, weighted_tardiness=0,
unfinished=170, setup=77, worker_idle=287, machine_idle=279
```

Setup 77 is also provable by hand: M1 >= 6 + 18 (best style path TEE-TEE
grouped), sew >= 12 + 27 (O1 alone on M2, the TEE/TEE/POLO block on M3),
finishing >= 4 + 10, and the searched schedule attains each bound
simultaneously with zero tardiness.

The optimal schedule shows off every mechanic: the fourth cut is WIP-gated
until O1 closes at t=139, M4's POLO changeover runs anticipatorily at
t=208 while the lot is still being sewn, both deterministic reworks
(inspection codes 15 and 40) are inserted, and W3's late window shapes the
whole sew plan.

Runtime: ~0.3 s (pure standard-library Python).

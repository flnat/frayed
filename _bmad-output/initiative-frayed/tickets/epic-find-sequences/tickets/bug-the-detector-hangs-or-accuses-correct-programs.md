---
id: 4
type: bug
title: "The detector hangs or accuses correct programs"
parent: epic-find-sequences
covers: []
invariants: [INV-1, INV-4, INV-5]
context: [_bmad-output/initiative-frayed/tickets/epic-find-sequences/review-rewriter.md, _bmad-output/initiative-frayed/arch-spine-frayed/arch-spine-frayed.md]
after: [2]
refined: true
hitl: false
risk: high
severity: P1
---

# The detector hangs or accuses correct programs

## Description

With `--frayed`, some correct programs never finish, and code that holds one lock from start to end is reported. Both are worse than a missed race: the first blocks a test run, the second costs the user's trust.

## Reproduction

Findings F1, F13, F14 and F19 in the review hold a program each. The orchestrator ran F1, F13 and F14 again on commit 9ab04c0: F1 hung until a 25 second limit, F13 was reported in 5 of 5 runs, and in F14 27 of 200 unrelated tests failed. All pass without `--frayed`.

## Cause Hypothesis

`src/frayed/core/python.py`. F1: objects that frayed kept alive are freed inside frayed, so their finalizers run while the program holds its own locks, or while a shard's mutex is held. F13: the analysis proves that a line was read in this call, not that this object was read there. F14: the generation is raised before the shards are emptied. F19: events are dropped while the thread is inside the core.

## Acceptance Criteria

- **BUG-01 — No deadlock:** WHEN a finalizer takes a lock of the program, frayed shall let every program finish that finishes without `--frayed`.
- **BUG-02 — No user code under a mutex:** frayed shall run no code of the program while it holds one of its own mutexes, garbage collection included.
- **BUG-03 — One lock is enough:** WHILE one lock is held for a whole sequence, frayed shall report nothing, whatever objects the function touched in earlier calls.
- **BUG-04 — Tests are separate:** WHEN a thread outlives a test, frayed shall not compare its accesses with those of an earlier test.
- **BUG-05 — Finalizers hand over:** WHEN a finalizer releases a lock or hands an object over, frayed shall count that ordering.
- **BUG-06 — Regression tests:** WHEN the test suite runs, a new test for each finding shall fail without its fix and pass with it.
- **BUG-07 — Nothing lost:** The verdicts of all existing scenarios and traces shall stay the same.
- **BUG-08 — No-change proof:** IF a finding does not reproduce on current code, THEN the implementer shall record the proof in the result file.

## References

- parent — _bmad-output/initiative-frayed/tickets/epic-find-sequences/epic-find-sequences.md
- review — _bmad-output/initiative-frayed/tickets/epic-find-sequences/review-rewriter.md
- architecture — _bmad-output/initiative-frayed/arch-spine-frayed/arch-spine-frayed.md

## Notes

- Decision: 2026-12-28 — High risk, so one check beyond the criteria: a stress run with many threads, finalizers and forced garbage collections, each run under a time limit, on 3.14t and 3.15t.
- Decision: 2026-12-28 — If F19 can't be fixed without a risk of deadlock, F1 comes first and F19 is documented.

---
id: 5
type: bug
title: "Tracked locks and queues differ from the real ones"
parent: epic-find-sequences
covers: []
invariants: [INV-1, INV-4, INV-5]
context: [_bmad-output/initiative-frayed/tickets/epic-find-sequences/review-rewriter.md, _bmad-output/initiative-frayed/arch-spine-frayed/arch-spine-frayed.md]
after: [2, "3.1"]
refined: true
hitl: false
risk: high
severity: P1
---

# Tracked locks and queues differ from the real ones

## Description

Classes that frayed puts in place of the standard library's behave differently in a few cases. Every `trio.run` fails, a lock can stay locked for good after a `RecursionError`, and handlers that run under one of the `logging` locks are reported.

## Reproduction

Findings F2, F6, F28 and F29 in the review hold a program each. The orchestrator ran the core of F2 again: `threading.Lock().__class__.__module__` is not `_thread`.

## Cause Hypothesis

`src/frayed/sync/`. F2: the replacement lock shows its own class. F6: an exception can arrive between the real acquire or release and the end of frayed's own code. F29: locks made inside `logging` and `queue` are ignored completely, although user code runs while they are held.

## Acceptance Criteria

- **BUG-01 — Same class:** A tracked lock shall name the same class and module as the original, and pass the same `isinstance` checks in both directions.
- **BUG-02 — Never left locked:** IF an exception arrives while frayed's part of an acquire or release runs, THEN the real lock shall be in the state that the program would find without frayed.
- **BUG-03 — Same calls:** Locks, threads and queues shall accept the same calls, overrides, copies and pickles as the originals.
- **BUG-04 — Library locks protect:** WHILE a lock of `logging` or `queue` is held for a whole sequence, frayed shall report nothing.
- **BUG-05 — Library locks do not order:** frayed shall still not let such a lock order threads that merely use the same handler or queue.
- **BUG-06 — Regression tests:** WHEN the test suite runs, a new test for each finding shall fail without its fix and pass with it.
- **BUG-07 — Nothing lost:** The verdicts of all existing scenarios and traces shall stay the same.
- **BUG-08 — No-change proof:** IF a finding does not reproduce on current code, THEN the implementer shall record the proof in the result file.

## References

- parent — _bmad-output/initiative-frayed/tickets/epic-find-sequences/epic-find-sequences.md
- review — _bmad-output/initiative-frayed/tickets/epic-find-sequences/review-rewriter.md
- architecture — _bmad-output/initiative-frayed/arch-spine-frayed/arch-spine-frayed.md

## Notes

- Decision: 2026-12-28 — The same questions apply to the classes that story 3.1 adds, so this bug covers them as well.

---
id: 10
type: bug
title: "A finalizer that takes a lock can hang under frayed"
parent: epic-find-sequences
covers: []
invariants: [INV-1, INV-5]
context: [_bmad-output/initiative-frayed/arch-spine-frayed/arch-spine-frayed.md]
after: [4]
refined: false
hitl: false
risk: high
severity: P2
---

# A finalizer that takes a lock can hang under frayed

## Description

A program whose `__del__` takes a plain `threading.Lock` can hang with `--frayed` although it never hangs without it. A garbage collection can start on any allocation, also on one that frayed makes while the program holds that lock. The finalizer then runs in that thread and waits for a lock that the thread itself holds.

## Reproduction

A pool whose objects are part of a reference cycle, `__del__` with `with self.pool.lock:`, three threads, and a locked block that only does `self.out += 1`, so that it allocates nothing by itself. Normal collection settings. Measured by the orchestrator on `f252c57` of ticket 4, 2026-12-28:

| Objects | 3.14.10t | 3.14.1 with the GIL | Without frayed |
| --- | --- | --- | --- |
| 40 tests with 600 each | 12 of 12 runs hang | 12 of 12 | 0 of 12 on each |
| 1 test with 9,000 | 3 of 10 | 0 of 10 | not run |
| 1 test with 90, 900 or 3,000 | 0 of 10 each | 0 of 10 each | not run |

In all 24 hangs of the first row, the thread waits for its own lock and the finalizer started inside frayed's code. On the implementer's program, the released alpha hung in 10 of 10 runs and the core of ticket 4 in 3 of 60.

## Proposed Fix

Not tried. A finalizer of an analysed class that a garbage collection starts in a thread that holds a tracked lock is put off until the thread holds none, at the latest until the test ends. `gc.callbacks` tells whether a collection is running. INV-1 allows a later release.

To settle before building:

- A finalizer that runs because the last reference goes must not be put off, because programs rely on that moment. The same may hold for an explicit `gc.collect()`.
- `__del__` in libraries, callbacks of weak references and `weakref.finalize` are not analysed code.
- Letting the finalizer through the lock is ruled out. It would run in the middle of the locked block and could damage the program's data without a sign.

## Acceptance Criteria

- **BUG-01 — No deadlock:** WHEN a garbage collection starts a finalizer of an analysed class that takes a lock of the program, frayed shall let every program finish that finishes without `--frayed`.
- **BUG-02 — Same moment:** WHEN an object is finalized because its last reference goes, its finalizer shall run at the same moment as without `--frayed`.
- **BUG-03 — Visible:** IF a thread inside frayed's code waits for a lock that it holds itself, THEN frayed shall say so and name the finalizer.
- **BUG-06 — End of a test:** WHEN frayed lets objects go at the end of a test, their finalizers shall not run under a lock of the program that another part of the program holds or takes in the meantime, so that every program finishes that finishes without `--frayed`.
- **BUG-07 — Collected by another thread:** WHEN a garbage collection in one thread finalizes an object that another thread used last, frayed shall not report the finalizer's accesses to what only that object could reach.
- **BUG-08 — Warnings of the right test:** WHEN a kept object warns as it goes, such as an open file, pytest shall count the warning for the test that made the object.
- **BUG-04 — Regression tests:** WHEN the test suite runs, a new test for each criterion shall fail without its fix and pass with it.
- **BUG-05 — Nothing lost:** The verdicts of all existing scenarios and traces shall stay the same.

## Notes

- Decision: 2026-12-28 — BUG-06 to BUG-08 are findings 7, 8 and 11 and a small one in the review of ticket 4. All of them are also in the released alpha. In finding 7, a thread that outlives a test runs a finalizer under its own lock in 9 of 9 runs, without any collection.
- Decision: 2026-12-28 — The design also has to say whether objects can go earlier than at the end of the test without running a finalizer under a lock of the program. That would settle BUG-12 of ticket 9.
- Decision: 2026-12-28 — Split from ticket 4, whose files can't fix it. Ticket 4 merges without it, because the released alpha hangs more often on the implementer's program.
- Decision: 2026-12-28 — It comes before ticket 9.

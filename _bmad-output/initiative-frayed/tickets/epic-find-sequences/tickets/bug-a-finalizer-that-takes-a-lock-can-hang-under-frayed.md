---
id: 10
type: bug
title: "A finalizer that takes a lock can hang under frayed"
parent: epic-find-sequences
covers: []
invariants: [INV-1, INV-5]
context: [_bmad-output/initiative-frayed/arch-spine-frayed/arch-spine-frayed.md]
after: [4]
refined: true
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

Chosen after a design with prototypes of five variants: frayed holds automatic garbage collections back while a tracked lock is taken, and makes up for them when a thread lets go of its last lock. This also covers `__del__` in libraries, callbacks of weak references and `weakref.finalize`, which frayed doesn't rewrite.

- A finalizer that runs because the last reference goes keeps its moment, and so does an explicit `gc.collect()`.
- Letting the finalizer through the lock is ruled out. It would run in the middle of the locked block and could damage the program's data without a sign.

## Acceptance Criteria

- **BUG-01 — No deadlock:** WHEN a garbage collection starts a finalizer of an analysed class that takes a lock of the program, frayed shall let every program finish that finishes without `--frayed`.
- **BUG-02 — Same moment:** WHEN an object is finalized because its last reference goes, its finalizer shall run at the same moment as without `--frayed`.
- **BUG-03 — Visible:** IF a thread inside frayed's code waits for a lock that it holds itself, THEN frayed shall say so and name the finalizer.
- **BUG-06 — End of a test:** WHEN frayed lets objects go at the end of a test, their finalizers shall not run under a lock of the program that another part of the program holds or takes in the meantime, so that every program finishes that finishes without `--frayed`.
- **BUG-07 — Collected by another thread:** WHEN a garbage collection in one thread finalizes an object that another thread used last, frayed shall not report the finalizer's accesses to what only that object could reach.
- **BUG-08 — Warnings of the right test:** WHEN a kept object warns as it goes, such as an open file, pytest shall count the warning for the test that made the object.
- **BUG-12 — Dead objects:** WHILE a test creates and drops many objects, frayed shall limit both how many of them and how much memory it keeps, and say so in the summary when it reaches a limit. 5,000 dicts with an open file each shall pass at `ulimit -n 1024`, and 3,000 dicts of 1 MB shall take no more memory than with the released alpha.
- **BUG-13 — Limited pause:** WHILE a lock is taken, frayed shall hold collections back only up to a limit. A program that keeps a lock while another thread makes garbage shall take at most about three times the memory that it takes without `--frayed`.
- **BUG-14 — Large heaps:** WHERE a program keeps 1,000,000 objects alive, making up for collections shall not make the run take more than 1.5 times what it takes without the pause.
- **BUG-04 — Regression tests:** WHEN the test suite runs, a new test for each criterion shall fail without its fix and pass with it.
- **BUG-05 — Nothing lost:** The verdicts of all existing scenarios and traces shall stay the same.

## Notes

- Decision: 2026-12-28 — The pause of the collector is the only variant that ended every hang that a collection causes (0 of 12 runs, against 12 of 12), also for finalizers in libraries. Putting single finalizers off missed weak reference callbacks and generators, changed the order of finalizers, and could lose one at exit.
- Decision: 2026-12-28 — BUG-13 and BUG-14 come from the orchestrator's runs of the prototype. A lock used as a signal took 1,206 MB instead of 77, and a program with 1,000,000 live lists took 1.84 s instead of 0.18.
- Decision: 2026-12-28 — One hang stays: on 3.15 free-threaded, CPython can hand the finalizer of an object whose last reference another thread dropped to the thread that made it, which may be in frayed's code under a lock. The guide names it, and BUG-03 names it when it happens. Only wrappers without Python code could end it (E04).
- Decision: 2026-12-28 — BUG-07 is tried with a narrow rule only: the finalized object, and what nothing else refers to. A rule for everything that such a finalizer touches would miss a real lost update. If the narrow rule isn't sound, BUG-07 becomes a ticket of its own.
- Decision: 2026-12-28 — BUG-12 comes from ticket 9. So this ticket has to be merged before the next release.
- Decision: 2026-12-28 — After ticket 3 of epic-accuracy (tracked locks), a `PriorityQueue` and a queue with its own `_put`, `_get` or `_qsize` can hang with a finalizer that uses the same queue. The pause has to cover them too.
- Decision: 2026-12-28 — BUG-06 to BUG-08 are findings 7, 8 and 11 and a small one in the review of ticket 4. All of them are also in the released alpha. In finding 7, a thread that outlives a test runs a finalizer under its own lock in 9 of 9 runs, without any collection.
- Decision: 2026-12-28 — Split from ticket 4, whose files can't fix it. Ticket 4 merges without it, because the released alpha hangs more often on the implementer's program.
- Decision: 2026-12-28 — It comes before ticket 9.

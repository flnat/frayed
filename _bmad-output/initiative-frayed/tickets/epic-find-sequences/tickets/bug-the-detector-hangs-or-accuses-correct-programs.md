---
id: 4
type: bug
title: "The detector hangs or accuses correct programs"
parent: epic-find-sequences
covers: []
invariants: [INV-1, INV-4, INV-5]
context: [_bmad-output/initiative-frayed/tickets/epic-find-sequences/review-rewriter.md, _bmad-output/initiative-frayed/tickets/epic-find-sequences/review-detector.md, _bmad-output/initiative-frayed/arch-spine-frayed/arch-spine-frayed.md]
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

The review of the detector adds five more, numbered D1 to D5 here. In that review they are C1, C5, C9, C11 and C14:

- **D1:** a signal handler that raises just after frayed took a mutex leaves it locked, and the next access waits forever. pytest-timeout's signal method does this. The orchestrator ran it twice: frayed stopped after 13 and 16 tests.
- **D2:** a signal handler or finalizer that writes a tracked attribute during `end_test` or `take_races` blocks its own thread.
- **D3:** a thread that began a hand-off before a test ended overwrites a channel that the next test already uses, so that hand-off is lost.
- **D4:** `clear()` on a dict subclass counts as a write to its attributes, such as `self.hits`. Run again by the orchestrator.
- **D5:** a write by a thread that is started and joined between a check and its write is reported. Run again by the orchestrator.

## Cause Hypothesis

`src/frayed/core/python.py`. F1: objects that frayed kept alive are freed inside frayed, so their finalizers run while the program holds its own locks, or while a shard's mutex is held. F13: the analysis proves that a line was read in this call, not that this object was read there. F14: the generation is raised before the shards are emptied. F19: events are dropped while the thread is inside the core.

## Acceptance Criteria

- **BUG-01 — No deadlock:** WHEN a finalizer takes a lock of the program that its own thread does not hold, frayed shall let every program finish that finishes without `--frayed`.
- **BUG-02 — No user code under a mutex:** frayed shall run no code of the program while it holds one of its own mutexes, garbage collection included.
- **BUG-03 — One lock is enough:** WHILE one lock is held for a whole sequence, frayed shall report nothing, whatever objects the function touched in earlier calls.
- **BUG-04 — Tests are separate:** WHEN a thread outlives a test, frayed shall not compare its accesses with those of an earlier test.
- **BUG-05 — Finalizers hand over:** WHEN a finalizer releases a lock or hands an object over, frayed shall count that ordering.
- **BUG-06 — Interruptions:** IF a signal handler raises at any point inside the core, THEN no mutex of frayed shall stay locked.
- **BUG-07 — Handlers while a test ends:** WHEN a signal handler or finalizer uses tracked objects while frayed ends a test, frayed shall not wait for itself.
- **BUG-08 — Right location:** WHEN a container is cleared, frayed shall count that as a write to its items and not to its attributes.
- **BUG-09 — Joined threads:** WHEN a thread is started and joined between a check and the write that depends on it, frayed shall not report that thread's writes.
- **BUG-10 — Regression tests:** WHEN the test suite runs, a new test for each finding shall fail without its fix and pass with it.
- **BUG-11 — Nothing lost:** The verdicts of all existing scenarios and traces shall stay the same.
- **BUG-12 — No-change proof:** IF a finding does not reproduce on current code, THEN the implementer shall record the proof in the result file.
- **BUG-13 — Stronger traces:** The 47 traces proposed in the review of the detector shall belong to the shared set, and a replayed trace shall also compare the kind, the owner and the key of each race.

## References

- parent — _bmad-output/initiative-frayed/tickets/epic-find-sequences/epic-find-sequences.md
- review of the rewriter — _bmad-output/initiative-frayed/tickets/epic-find-sequences/review-rewriter.md
- review of the detector — _bmad-output/initiative-frayed/tickets/epic-find-sequences/review-detector.md
- architecture — _bmad-output/initiative-frayed/arch-spine-frayed/arch-spine-frayed.md

## Notes

- Decision: 2026-12-28 — A thread that is started and joined inside a sequence counts like a function call, also for read-modify-write. That hides `self.n += load()` if the thread in `load` changes `self.n`, an update that is lost on every run, also without frayed. Limiting the rule to checks brings back a false alarm for a value that is saved and restored (the orchestrator tried it).
- Decision: 2026-12-28 — BUG-01 leaves out a finalizer that waits for a lock of its own thread. This ticket's files can't fix that, so ticket 10 takes it. The guide says until then that such a program can hang.
- Decision: 2026-12-28 — Objects that frayed kept alive are freed only when a test ends, and above a limit no more are kept (CD1 in the review of the detector). Freeing them in a thread that holds no lock is not enough: the orchestrator found a correct program that still hangs, because another thread waits for that thread.
- Decision: 2026-12-28 — The core may work without locks of its own, which changes AD-11. Conditions: only operations that CPython documents as atomic, and a stress test in which every race between two threads that arrive at the same moment is found.
- Decision: 2026-12-28 — The stronger traces moved here from E04, because this ticket rewrites much of the core. The present 35 traces pass on many cores that were broken on purpose.
- Decision: 2026-12-28 — High risk, so one check beyond the criteria: a stress run with many threads, finalizers and forced garbage collections, each run under a time limit, on 3.14t and 3.15t.
- Decision: 2026-12-28 — Split locks on an object that threads take from a locked list stay reported, although only one thread has it at a time. AD-2 accepts this, because the core can't tell it from a real split lock. The guide says so, and E03 decides after the real-project runs.
- Decision: 2026-12-28 — If F19 can't be fixed without a risk of deadlock, F1 comes first and F19 is documented.

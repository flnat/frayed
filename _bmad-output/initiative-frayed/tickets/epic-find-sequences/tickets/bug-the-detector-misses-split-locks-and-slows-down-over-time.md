---
id: 9
type: bug
title: "The detector misses split locks and slows down over time"
parent: epic-find-sequences
covers: []
invariants: [INV-1, INV-3, INV-4]
context: [_bmad-output/initiative-frayed/tickets/epic-find-sequences/review-detector.md, _bmad-output/initiative-frayed/arch-spine-frayed/arch-spine-frayed.md]
after: [4]
refined: true
hitl: false
risk: high
severity: P2
---

# The detector misses split locks and slows down over time

## Description

A split lock is missed as soon as the thread holds any other lock around it. Long test runs also get slower and larger: repeats of one race, short-lived keys, short-lived threads and locks that another thread released all pile up.

## Reproduction

Findings C19 to C26 and C29 in the review of the detector hold a program or numbers each. The first point of C22 belongs to ticket 6. The orchestrator ran the split lock inside another lock again: nothing was reported.

## Cause Hypothesis

`src/frayed/core/python.py`. C19: all shared locks must have been released in between, also those that the other thread never takes. C20: a release by another thread doesn't end the hold. C21: `_count()` leaves out threads that C code started. C23 to C26: races, keys, clocks and dicts are kept longer than any comparison needs them.

## Acceptance Criteria

- **BUG-01 — Split lock inside a lock:** WHILE a thread holds another lock that the other thread does not take, frayed shall still report a split lock.
- **BUG-02 — Release by another thread:** WHEN a thread releases a `Lock` that another thread acquired, frayed shall end the hold of the thread that acquired it.
- **BUG-03 — Threads of C code:** WHEN two threads that C code started race, frayed shall report it as it does for other threads.
- **BUG-04 — No code of the program:** WHEN frayed names the owner of a race, it shall not read the object's own `__class__`.
- **BUG-05 — Repeats:** WHEN the same race happens again, frayed shall use no more memory for it.
- **BUG-06 — Short-lived keys:** WHEN 40,000 objects are added to one dict as keys and removed again within one test, frayed shall take less than a second for them, and forget those that are gone.
- **BUG-07 — Short-lived threads:** WHILE threads are started and joined one after the other, the size of the clocks shall not grow with their number.
- **BUG-08 — One thread:** WHILE only one thread runs, frayed shall keep no object of the program alive.
- **BUG-09 — Regression tests:** WHEN the test suite runs, a new test for each finding shall fail without its fix and pass with it, and the two tests named in C29 shall fail when the rule that they check is removed.
- **BUG-10 — Nothing lost:** The verdicts of all existing scenarios and traces shall stay the same, except for the trace `nested-lock-taken-again-other-holds-only-that`, which then expects the split lock `[[1, 2, 5]]`.
- **BUG-11 — No-change proof:** IF a finding does not reproduce on current code, THEN the implementer shall record the proof in the result file.

## References

- parent — _bmad-output/initiative-frayed/tickets/epic-find-sequences/epic-find-sequences.md
- review of the detector — _bmad-output/initiative-frayed/tickets/epic-find-sequences/review-detector.md
- architecture — _bmad-output/initiative-frayed/arch-spine-frayed/arch-spine-frayed.md

## Notes

- Decision: 2026-12-29 — An attribute that is checked and then written (`if box.n >= 0: box.n = 1`) costs about 20 % more once tickets 1.3, 3.1 and 1.6 are together: 3,006 ns instead of about 2,500 with any one of them (T4 in the review of the three together). This ticket looks for the reason.
- Decision: 2026-12-28 — Speed also decides whether some tests finish. If one thread adds jobs without limit and another works them off, the queue grows by the ratio of their costs in every round. `n += 1` on a `nonlocal` variable costs 1,400 ns under frayed instead of 25 (ticket 3). So Trio's stress test of `run_sync_soon` ran past its limit of 8 s on the stack of tickets 3, 4 and 6: its consumer took 3 times as long as its producer. With tracked locks (ticket 3 in E03) the ratio is 0.93, which is close to the edge. This ticket measures that ratio before and after, and the guide says what such a test needs: a limit for its queue.
- Decision: 2026-12-28 — BUG-12 (dead objects) moved to ticket 10, whose fix lets objects go early. The numbers behind it: ticket 4 keeps up to about 12,000 dead dicts until the test ends, where the alpha kept about 700: the 5,000 open files fail with "Too many open files", and the 3,000 dicts take 3,108 MB instead of 892 (finding 5 in the review of ticket 4; run again by the orchestrator, except for the memory). The reviewer tried a limit of 256 MB: 932 MB, at 0.4 to 0.7 µs per small dict and about 20 µs with 300 values, so only a few dozen values may be looked at. It doesn't help with open files.
- Decision: 2026-12-28 — Ticket 4 makes a tracked `+=` slower: 2,411 to 2,849 ns with one thread, 1,458 to 2,182 ns with four threads on their own objects, 11,047 to 11,269 ns with four threads on one locked counter (the implementer's numbers). This ticket should win that back. Fewer collected objects per event help, and also make the hang of ticket 10 rarer.
- Decision: 2026-12-28 — BUG-08 includes closure variables: an object in a `nonlocal` variable stays alive after its function has returned, also with one thread (T5 in the review of story 3).
- Decision: 2026-12-28 — Tests of cost compare a small and a large run, or use a wide limit. A tight time limit would fail on a busy machine.
- Decision: 2026-12-28 — Ticket 4 rewrites the core, so its result file may already settle some of these.
- Decision: 2026-12-28 — Sequences with a lock at one end only stay as they are (CD4 in the review). The guide lists them, and the variant with the hand-off clock waits for the real-project runs, because its false alarms are unknown.
- Finding: 2026-12-29 — From ticket 6: within one test, frayed keeps state for every new key of a dict and never drops it before the test ends. In a stress program whose threads kept adding keys, the process grew to about 90 million memory blocks after 35 seconds, and starting a child by fork then took seconds. Measure this when working on the slowdown, and look at what can be dropped once a key is gone.
- Finding: 2026-12-29 — From the review of ticket 5 in E03: if threads go on busily after the last test, the end of the run can take 1 to more than 20 s with the GIL, against less than 0.8 s without frayed. `Finder.left_out` calls `realpath` for every module, and after each file access it has to wait for the GIL again.

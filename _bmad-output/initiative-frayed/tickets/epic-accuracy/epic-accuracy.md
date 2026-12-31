---
type: epic
title: "frayed runs cleanly on real projects"
parent: initiative-frayed
covers: [CAP-3]
okrs: [OKR-1, OKR-2, OKR-3]
invariants: [INV-1, INV-4, INV-5]
sources:
  - _bmad-output/initiative-frayed/initiative-frayed.md
companions:
  - _bmad-output/initiative-frayed/arch-spine-frayed/arch-spine-frayed.md
refined: false
risk: high
---

# frayed runs cleanly on real projects

## Description

E01 knows only threads, locks and queues. Real projects also use futures, events, conditions, semaphores and barriers, and every one frayed does not know becomes a false alarm. This epic adds them and tests frayed on five real projects. It ends with the first public release.

## Outcome

A maintainer of a real project can act on every frayed report without first asking whether it is a false alarm.

## OKRs

| ID | Measure | Baseline | Passable | Good | Excellent | How Measured | Owning Stories |
| --- | --- | --- | --- | --- | --- | --- | --- |
| OKR-1 | Real, already-fixed bugs caught, out of 18 | 7 (2026-12-30) | 9 | 12 | 15 | Benchmark run on every release | not sliced |
| OKR-2 | False alarms across the full test suites of 5 real projects | unknown | 5 or fewer | 1 or fewer | 0, across 10 projects | Every report checked by hand, on every release | not sliced |
| OKR-3 | Median slowdown of those test suites with `--frayed` | unknown | 10x or less | 3x or less | 1.5x or less | Timed with and without the flag | not sliced |

## Invariants

- **INV-1 — Same behavior:** see parent.
- **INV-4 — Miss rather than guess:** see parent.
- **INV-5 — Own faults stay visible:** see parent.

## Requirements

The synchronization part (01 to 09) and what the first score asked for (10 to 12) are settled. The rest is written once the five projects are chosen.

- **E03-REQ-01 — Futures:** WHEN a task is submitted to an executor, frayed shall order the submission before the task, and the end of the task before any call that returns its result or exception or reports it as done.
- **E03-REQ-02 — Executor shutdown:** WHEN `Executor.shutdown(wait=True)` or the end of a `with` block returns, frayed shall order every finished task before it.
- **E03-REQ-03 — Events:** WHEN `Event.wait` or `Event.is_set` returns true, frayed shall order the earlier `Event.set` before it.
- **E03-REQ-04 — Conditions:** WHEN `Condition.wait` or `Condition.wait_for` returns after a notification, frayed shall order the earlier `notify` or `notify_all` before it.
- **E03-REQ-05 — Semaphores:** WHEN a `Semaphore` or `BoundedSemaphore` is acquired, frayed shall order every earlier release of it before the acquisition.
- **E03-REQ-06 — Barriers:** WHEN `Barrier.wait` returns, frayed shall order every arrival of that round before it.
- **E03-REQ-07 — Simple queues:** frayed shall treat `queue.SimpleQueue` as it treats `queue.Queue`.
- **E03-REQ-08 — Nothing handed over:** IF a call times out, fails or reports "not yet", THEN frayed shall not order anything by it.
- **E03-REQ-09 — Races stay visible:** WHILE a program uses any of these classes, frayed shall still report a race between accesses that they do not order.
- **E03-REQ-10 — Reset before use:** WHEN a thread finds that an attribute or a shared variable is not `None`, or is true, and then reads it again where that finding should still hold, while an unordered thread can undo it, frayed shall report a check-then-use race with the check, the second read and the reset.
- **E03-REQ-11 — Only what undoes the finding counts:** frayed shall not report a write that leaves the finding true, nor a second read that only asks again.
- **E03-REQ-12 — A later look settles an earlier one:** WHEN a thread looks at the same place again in any part of an `and` or `or`, frayed shall go by the later look, also if that part is skipped in some runs.

## Done when

- Five real projects pass the same tests with and without `--frayed`.
- OKR-1 and OKR-2 are at Passable or better, and the slowdown baseline for OKR-3 is recorded.
- frayed is on PyPI with a short guide to reading and ignoring reports.

## Boundaries

- Non-goal: making the core faster. That is E04.
- Non-goal: `asyncio`.

## References

- parent — _bmad-output/initiative-frayed/initiative-frayed.md, section Capabilities
- architecture — _bmad-output/initiative-frayed/arch-spine-frayed/arch-spine-frayed.md, sections AD-2 to AD-9 and Explicitly deferred decisions

## Notes

- Decision: 2026-12-28 — The runs on real projects also settle three questions about split locks, each measured with both variants: whether a hand-off passes on what the sender learned through locks (R11 in the review of story 1, a countdown latch is reported otherwise), whether objects that change hands through a locked list are reported (CD3 in the review of the detector), and whether a sequence with a lock at one end only uses the hand-off clock (CD4 there).
- Decision: 2026-12-28 — A semaphore keeps ordering every earlier release before an acquisition, although that hides races inside a semaphore with several permits (R15). The other rule brings back false alarms for pools of connections.
- Decision: 2026-12-28 — The core tracks threads, not tasks. Two tasks that run one after the other on the same worker therefore count as ordered, and implementer C measured that two quick submits were reported in only 0 to 2 of 200 tries. E03-REQ-09 is not fully met until story 4 adds an event for the start of a task, which changes the contract in AD-10. It has to land before the real-project runs.
- Decision: 2026-12-28 — The orchestrator wrote the synchronization requirements under the user's delegation. The user approved them the same day, without changes.
- Decision: 2026-12-28 — Story 1 starts before the benchmark exists. It needs only the event interface, which E01 settled, and works in other files than the open E01 story. Story 2 still waits for the benchmark, so "quieter does not mean blinder" is checked before any release.
- Decision: 2026-12-28 — The five projects are urllib3, s3transfer, dogpile.cache, filelock and Pykka. The reserves are prometheus client_python, Loguru and Dramatiq, in that order. The user approved them. Nobody has run their tests under frayed yet.
- Decision: 2026-12-30 — The first score is 7 of 18, with one of 18 fixed versions reported. Causes of the 11 misses: 4 gaps, 6 blind spots, 1 noise. Stories 9 to 11 answer five of them, which would make 12. Story 9 comes first. `urwid-1338`, `otel-5437`, `networkx-8659` and `pymongo-2848` are left out on purpose: a rule for them would report much correct code.
- Decision: 2026-12-30 — How the list is scored stays as it is, although frayed reports a real race next to the bug in three misses (`otel-5437`, `networkx-8659`, `pymongo-2848`). Changing the rule after seeing the result would make the score worthless. A report that shows how the code got there would help users all the same, and is an idea for later.

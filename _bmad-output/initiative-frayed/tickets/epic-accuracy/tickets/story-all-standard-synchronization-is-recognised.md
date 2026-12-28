---
id: 1
type: story
title: "All standard synchronization is recognised"
parent: epic-accuracy
covers: [E03-REQ-01, E03-REQ-02, E03-REQ-03, E03-REQ-04, E03-REQ-05, E03-REQ-06, E03-REQ-07, E03-REQ-08, E03-REQ-09]
okrs: [OKR-2]
invariants: [INV-1, INV-4, INV-5]
context: [_bmad-output/initiative-frayed/arch-spine-frayed/arch-spine-frayed.md]
after: ["1.2"]
refined: true
hitl: false
risk: high
---

# All standard synchronization is recognised

## Description

frayed knows locks, threads and `queue.Queue`. Everything else that Python offers to hand data from one thread to another is invisible to it, so correct code that uses a future or an event is reported as a race. Such false alarms are the quickest way to lose a user. This story teaches frayed the rest of the standard library's thread synchronization.

- **What counts:** futures and executors, `Event`, `Condition`, `Semaphore`, `BoundedSemaphore`, `Barrier` and `queue.SimpleQueue`.
- **The trap:** it is easy to become quiet by ordering too much. Each class therefore needs a test that stays quiet and one that still reports.

## Requirements

- **E03-REQ-01 — Futures:** WHEN a task is submitted to an executor, frayed shall order the submission before the task, and the end of the task before any call that returns its result or exception or reports it as done.
- **E03-REQ-02 — Executor shutdown:** WHEN `Executor.shutdown(wait=True)` or the end of a `with` block returns, frayed shall order every finished task before it.
- **E03-REQ-03 — Events:** WHEN `Event.wait` or `Event.is_set` returns true, frayed shall order the earlier `Event.set` before it.
- **E03-REQ-04 — Conditions:** WHEN `Condition.wait` or `Condition.wait_for` returns after a notification, frayed shall order the earlier `notify` or `notify_all` before it.
- **E03-REQ-05 — Semaphores:** WHEN a `Semaphore` or `BoundedSemaphore` is acquired, frayed shall order every earlier release of it before the acquisition.
- **E03-REQ-06 — Barriers:** WHEN `Barrier.wait` returns, frayed shall order every arrival of that round before it.
- **E03-REQ-07 — Simple queues:** frayed shall treat `queue.SimpleQueue` as it treats `queue.Queue`.
- **E03-REQ-08 — Nothing handed over:** IF a call times out, fails or reports "not yet", THEN frayed shall not order anything by it.
- **E03-REQ-09 — Races stay visible:** WHILE a program uses any of these classes, frayed shall still report a race between accesses that they do not order.

## Invariants & Boundaries

- Binding invariants: `INV-1` (same behavior), `INV-4` (miss rather than guess), `INV-5` (own faults stay visible)
- Must not change: the event interface, the verdicts of the existing traces, and what is reported for locks, threads and `queue.Queue`.
- Out: `asyncio`, `multiprocessing`, and synchronization from third-party libraries.

## Verification

| Case / ID | Input / Condition | Expected Observable Output | Check Method |
| --- | --- | --- | --- |
| E03-REQ-01 | A task fills a dict; the caller reads and updates it after `result()`, `exception()`, `done()`, `wait`, `as_completed`, `map`, or in a done callback | No report | pytester run, 30 of 30 |
| E03-REQ-02 | Tasks update separate counters; the caller updates them after the `with` block | No report | pytester run, 30 of 30 |
| E03-REQ-03 to 07 | For each class, one thread prepares data and hands it over, the other then updates it | No report | pytester run, 30 of 30 |
| E03-REQ-04 | Producer and consumer around one `Condition`, with the data checked before and after `wait` | No report, and no split-lock report | pytester run, 30 of 30 |
| E03-REQ-08 | `wait(timeout=0)` returns false, `result(timeout=0)` raises, `acquire(blocking=False)` fails; then both threads update | One report each | pytester run, 30 of 30 |
| E03-REQ-09 | For each class, two workers update one counter without a lock, and the class orders something else | One report each | pytester run, 30 of 30 |
| INV-1 | Subclasses, `isinstance`, `repr`, pickling errors, a broken barrier, a cancelled future, an executor initializer that raises | Same results and exception types as without frayed | Comparison test |
| INV-5 | A fault raised inside each new patch | The test's result is unchanged and the summary says that the analysis is incomplete | Negative test |

Verify: for each of these classes, `pytest --frayed` passes a test that uses it correctly and fails one where the race is not covered by it.

## References

- parent — _bmad-output/initiative-frayed/tickets/epic-accuracy/epic-accuracy.md, section Requirements
- architecture — _bmad-output/initiative-frayed/arch-spine-frayed/arch-spine-frayed.md (AD-2, AD-7, AD-8, AD-10, AD-11)

## Notes

- Decision: 2026-12-28 — High risk, so one check beyond the criteria: run the test suites of cachetools, tenacity and werkzeug with and without `--frayed`, as story 1.2 did, and explain every new report and every new failure.

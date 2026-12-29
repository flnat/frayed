---
id: 3
type: bug
title: "Tracked locks and queues differ from the real ones"
parent: epic-accuracy
covers: []
invariants: [INV-1, INV-4, INV-5]
context: [_bmad-output/initiative-frayed/tickets/epic-find-sequences/review-rewriter.md, _bmad-output/initiative-frayed/tickets/epic-find-sequences/review-detector.md, _bmad-output/initiative-frayed/arch-spine-frayed/arch-spine-frayed.md]
after: ["1.2", 1]
refined: true
hitl: false
risk: high
severity: P1
---

# Tracked locks and queues differ from the real ones

## Description

Classes that frayed puts in place of the standard library's behave differently in a few cases. Every `trio.run` fails, a lock can stay locked for good after a `RecursionError`, and handlers that run under one of the `logging` locks are reported. In the other direction, a mock hides every race around it, because all mocks of a process share one lock.

## Reproduction

Findings F2, F6, F28 and F29 in the review hold a program each. The orchestrator ran the core of F2 again: `threading.Lock().__class__.__module__` is not `_thread`.

The review of the detector found the same four as C27, C4 and C10, with more cases. It adds three:

- **C15:** `Queue.shutdown` orders nothing, so code that runs after `queue.ShutDown` is reported.
- **C16:** objects in `threading.local()` are finalized after frayed's last event of the thread, so they seem to belong to a stranger.
- **C18:** `unittest.mock` takes a shared `RLock` on every call. An unlocked `self.n += 1` between two calls of a `MagicMock` was reported in 0 of 30 runs, and in 30 of 30 with a plain class.

Stories 1.3 and 3.1 left five more, numbered S1 to S5 here:

- **S1:** a `queue.Queue.put` that raises `Full` still orders what came before it, against E03-REQ-08.
- **S2:** `queue.Queue.get` loses the item that it took if frayed's own event raises. `queue.SimpleQueue` already returns it.
- **S3:** Python 3.15's `threading.serialize_iterator` and its relatives make their lock inside `threading`, so correct code that uses them is reported.
- **S4:** three of CPython's own tests in `test_threading` fail only with `--frayed`: `CRLockTests.test_signature`, `MiscTestCase.test__all__` and `ThreadTests.test_lock_no_subclass`.
- **S5:** a subclass of `queue.Queue` with a `get_all` that waits on `self.not_empty` and empties `self.queue` is reported, 8 of 8 on every build, also on the released alpha (F5 in the second look at story 3.1).

## Cause Hypothesis

`src/frayed/sync/`. F2: the replacement lock shows its own class. F6: an exception can arrive between the real acquire or release and the end of frayed's own code. F29: locks made inside `logging` and `queue` are ignored completely, although user code runs while they are held. C18: locks made in all other standard-library modules count as locks of the program.

## Acceptance Criteria

- **BUG-01 — Same class:** A tracked lock shall name the same class and module as the original, and pass the same `isinstance` checks in both directions.
- **BUG-02 — Never left locked:** IF an exception arrives while frayed's part of an acquire or release runs, THEN the real lock shall be in the state that the program would find without frayed.
- **BUG-03 — Same calls:** Locks, threads and queues shall accept the same calls, overrides, copies and pickles as the originals.
- **BUG-04 — Library locks protect:** WHILE a lock made in a standard-library module, such as `logging` or `queue`, is held for a whole sequence, frayed shall report nothing.
- **BUG-05 — Library locks do not order:** frayed shall not let such a lock order threads that merely use the same handler, queue or mock.
- **BUG-06 — Regression tests:** WHEN the test suite runs, a new test for each finding shall fail without its fix and pass with it.
- **BUG-07 — Nothing lost:** The verdicts of all existing scenarios and traces shall stay the same.
- **BUG-08 — No-change proof:** IF a finding does not reproduce on current code, THEN the implementer shall record the proof in the result file.
- **BUG-09 — Queue shutdown:** WHEN a queue method raises `queue.ShutDown`, frayed shall order the earlier `shutdown` before it.
- **BUG-10 — Thread-local objects:** WHEN a thread's local objects are finalized as it ends, frayed shall not report those accesses against the same thread or one that joined it.
- **BUG-11 — Failed put:** IF `Queue.put` raises, THEN frayed shall not order anything by it.
- **BUG-12 — No lost item:** IF frayed's own part of a queue method fails, THEN the program shall still get the item.
- **BUG-13 — CPython's tests:** CPython's `test_threading` and `test_queue` shall give the same results with and without `--frayed`. Where a difference can't be avoided, the guide shall name it.
- **BUG-14 — A queue's own lock:** WHEN the program itself takes the lock of a `queue.Queue`, directly or through one of its conditions, frayed shall order every earlier `put` and `task_done` of that queue before it.

## References

- parent — _bmad-output/initiative-frayed/tickets/epic-accuracy/epic-accuracy.md
- review of the rewriter — _bmad-output/initiative-frayed/tickets/epic-find-sequences/review-rewriter.md
- review of the detector — _bmad-output/initiative-frayed/tickets/epic-find-sequences/review-detector.md
- architecture — _bmad-output/initiative-frayed/arch-spine-frayed/arch-spine-frayed.md

## Notes

- Decision: 2026-12-28 — A signal handler that raises may not leave the lock of a plain queue held more often than in plain Python, also on 3.15, where that never happens in `q.qsize()`. A test that a time limit ends would hang in its teardown otherwise. A descriptor that gives `queue`'s own code the C method of the real lock does it: 0 of 1,000 interruptions on 3.15, against 447 with a function (the orchestrator's probe, outside frayed).
- Decision: 2026-12-28 — BUG-14 is narrower than it says, after the review of this ticket: `task_done` is handed over only to a program that takes the lock through `all_tasks_done`. Otherwise a queue class that takes its own lock in `put` or `get` hides every race between its workers (0 of 40 found, 40 of 40 before). A program that only reads `unfinished_tasks` under the queue's lock may be reported. If this can't be built without reporting code that empties a queue or waits on it, BUG-14 stays as it is and the guide names the miss.
- Decision: 2026-12-28 — The locks of only a few library modules (those named before this ticket, and `unittest.mock`) order nothing. Taking every module of the standard library reported correct code that uses `ThreadPool.imap` or `multiprocessing.Queue`, and project modules named like a library module.
- Decision: 2026-12-28 — BUG-14 hides a race if a thread only looks at a queue under its lock, without taking an item, after another thread's `put`. That is accepted: emptying a queue or waiting on it is far more common, and INV-4 prefers a miss.
- Decision: 2026-12-28 — The rule for library locks (BUG-04 and BUG-05) needs a change in `core/python.py`, which ticket 4 in E01 is rewriting. It comes last, on top of that ticket's branch. It should also settle S3.
- Decision: 2026-12-28 — Locks made in any standard-library module protect but do not order (CD2 in the review of the detector). Nobody has tried it yet, and it changes AD-8. IF it costs an existing verdict, THEN `unittest.mock` joins the list in `sync/__init__.py`, which found the race in 60 of 60 runs, and the false alarms under library locks go into the guide.
- Decision: 2026-12-28 — The same questions apply to the classes that story 3.1 adds, so this bug covers them as well.

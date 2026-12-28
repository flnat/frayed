---
title: "All standard synchronization is recognised"
ticket: 1
status: built
interactive: false
review: "low"
baseline_revision: "9ab04c0ad2274e2fdb8f679725aa7d331b78e07f"
---

## Verification & AC Proof

`tests/` passes on macOS with CPython 3.14.1 and 3.15.2 with the GIL, and 3.14.10 and 3.15.2 free-threaded: 403 tests on 3.14, 405 on 3.15. `ruff format --check`, `ruff check`, `mypy` and `zensical build --strict` are clean. Every scenario runs 30 times in a `pytest --frayed` process of its own. Source paths are below `src/frayed/sync/`. H is `tests/scenarios/test_handoffs.py`, S is `tests/test_sync.py`.

| ID | Implementation | Executed Test / Command | Observed Result |
| --- | --- | --- | --- |
| E03-REQ-01 | `futures.py:42-229` | H `test_hand_off_is_quiet`: `result`, `exception`, `done`, `wait`, `as_completed`, `map`, done callbacks, cancellation | 0 of 30 reported |
| E03-REQ-02 | `threads.py` (unchanged `join`), `futures.py:208` | H `test_hand_off_is_quiet` "end of the with block", "shutdown"; `test_separate_counters_are_quiet_after_the_pool` | 0 of 30 |
| E03-REQ-03 | `handoffs.py:45` | H `test_hand_off_is_quiet` "event…" | 0 of 30 |
| E03-REQ-04 | `handoffs.py:75` | H `test_hand_off_is_quiet` "condition…", `test_producer_and_consumer_are_quiet` | No report, no split-lock report |
| E03-REQ-05 | `handoffs.py:114` | H `test_hand_off_is_quiet` "semaphore…", `test_semaphore_used_as_a_lock_is_quiet` | 0 of 30 |
| E03-REQ-06 | `handoffs.py:160` | H `test_hand_off_is_quiet` "barrier…", `test_tasks_of_a_barrier_see_each_other` | 0 of 30 |
| E03-REQ-07 | `queues.py:21-82` | H `test_hand_off_is_quiet` "simple queue…"; S `test_classes_behave_the_same` | 0 of 30 |
| E03-REQ-08 | `futures.py`, `handoffs.py`, `queues.py` | H `test_failed_call_hands_nothing_over` | 30 of 30 reported. **Not met** for `queue.Queue.put` that raises `Full` (see Rulings) |
| E03-REQ-09 | `__init__.py:27` and the above | H `test_race_next_to_it_is_reported` | 30 of 30 reported. **Not fully met** for two tasks on one pool worker (see Rulings) |
| INV-1 | all of `sync/` | S `test_classes_behave_the_same`, `test_patches_are_taken_out_again`, `test_interrupted_acquisition_keeps_the_permit`, `test_item_taken_from_a_simple_queue_arrives`, `test_nothing_is_lost_when_the_stack_runs_out`, `test_clocks_die_with_their_objects` | Same values, errors and attributes as without frayed; patches come out again |
| INV-4 | `__init__.py:63` (one clock per object and kind) | H quiet and reporting scenarios | Where frayed cannot tell, it orders and stays quiet. Two false alarms remain: the wait loop (Rulings) and the 3.15 iterators (Review) |
| INV-5 | `__init__.py:63`, `runtime.py` (unchanged) | S `test_own_fault_in_a_patch_does_not_change_results` | Result unchanged, summary says incomplete |
| OKR-2 | | Five project suites, below | 0 reports |

79 rules were broken one at a time in a copy of the code. The tests notice 78 of them, some only after tests were added or made stricter. The remaining one was a `send` that changed nothing, and it is removed.

**High-risk check: real projects, free-threaded 3.14.10, with and without `--frayed`.** Released sdists, in a temporary directory outside the repository.

| Project | Result | Races | Test time without -> with |
| --- | --- | --- | --- |
| cachetools 8.0.5 | Same (500 passed) | 0 | 0.6 s -> 4.7 s (4.3 s with the code before) |
| tenacity 9.2.1 | 1 more failure (185 -> 184 passed) | 0 | 4.0 s -> 5.8 s |
| werkzeug 3.1.9 | Same (980 passed, 1 skipped) | 0 | 18.9 s -> 15.4 s |
| more-itertools 11.2.1 | Same (765 passed) | 0 | 20.6 s -> 45.8 s |
| attrs 26.1.0 | 2 more failures (1380 -> 1378 passed) | 0 | 7.7 s -> 7.6 s |

Both new failures also happen with the code before this ticket.

- tenacity `test_trio_basic`: trio asserts that `lock.__class__.__module__` is `_thread`, and the replacement lock in `locks.py` says otherwise.
- attrs `test_no_references_to_original` (two tests): they count leftover references, as recorded in stories 1.1 and 1.2.

The times are rough: the machine was busy with other work, with a load of 40 on 12 cores.

## Rulings

- Ruling: **E03-REQ-09 is not fully met for pools.** Two tasks that run one after the other on the same worker count as ordered: two quick `submit` calls on 4 workers were reported in 0 to 2 of 200 tests, `map` over 100 tasks in 200 of 200. The event interface stays, and ticket 3.4 adds the event (coordinator, 2026-12-28) - cost if wrong: missed races between pool tasks until then, so a run without a report proves nothing there.
- Ruling: A `queue.Queue.put` that raises `Full` still orders what came before it, against E03-REQ-08, because this ticket must not change what is reported for `queue.Queue` - cost if wrong: a missed race after a failed `put`.
- Ruling: A semaphore hands over like a signal, not like a lock, also with one permit, so a two-step update under `Semaphore(1)` is reported only if another write really lands between the steps - cost if wrong: missed split updates where a semaphore serves as a lock.
- Ruling: `Condition.notify` hands over after the real call, not before: it raises without the lock, and no waiter returns before the notifier lets go of it - cost if wrong: one line in `handoffs.py`.
- Ruling: `wait_for` hands over whenever its result is true, also if it never waited, or the verdict would depend on whether the notification came first - cost if wrong: a missed race where the predicate is true for another reason.
- Ruling: A `while not ready: condition.wait()` that finds `ready` true at once is ordered by the lock only, so a two-step update after it can be reported as a split lock. No notification was waited for. The guide says so and names `wait_for` - cost if wrong: false alarms on such loops.
- Ruling: `Timer.finished` is tracked, `cancel` and `add_done_callback` are hand-offs, and a False from `set_running_or_notify_cancel` reports the cancellation - cost if wrong: missed races around these calls.
- Ruling: A future has one clock for its result and one for its cancellation, and a barrier one per round, finer than the one merged clock of AD-8, so that a failed `cancel` or a broken round hands nothing over (E03-REQ-08) - cost if wrong: a few lines.
- Ruling: The clocks are in a table of frayed's own, keyed by `id` and cleared through a weak reference, not in the object's `__dict__`, which a subclass may copy - cost if wrong: `sync/__init__.py`.
- Ruling: `_queue.SimpleQueue` is replaced along with `queue.SimpleQueue`, by a class whose module is `_queue`, so that `__class__`, `isinstance` and `pickle` agree with the original - cost if wrong: one line in `queues.py`.
- Ruling: If the stack runs out in frayed's event after `SimpleQueue.get` took an item, the item is returned and the summary does not mention it, since nothing can be recorded without stack. A signal handler that raises at that instant loses the item, as one right after `get` returns would - cost if wrong: a missed hand-off in a test that exhausts the stack.
- Ruling: The error for pickling a lock now names `_thread.lock`, as without frayed - cost if wrong: one string.

## For ticket 3.4: a task as a unit

- A task starts in `concurrent.futures.thread._WorkItem.run(ctx)`, which calls `set_running_or_notify_cancel()` and then `ctx.run(task)`. frayed wraps it already (`tracked_run` in `sync/futures.py`, which receives the submission).
- It ends when `run` returns: after `set_result` or `set_exception`, whose done callbacks run on the worker, or after a False from `set_running_or_notify_cancel`.
- `thread.py` and `interpreter.py` are the same in 3.14.10 and 3.15.2.
- Initializer: `_worker` calls `ctx.initialize()` once per worker before its first task, and it is ordered before every task of that worker. A new task must start from the worker's clocks as they were after it, not from empty ones. frayed has no hook there yet; `WorkerContext.initialize` in `thread` and `interpreter` is the place.
- Send the new event in `tracked_run`, before `receive(self, SUBMITTED)`.
- The core skips whatever has the same thread id (`core/python.py`, `other == thread.id`). So a new task needs a new logical thread, with a new id and empty reads. Smaller clocks alone would change nothing.
- With `max_workers=1` tasks really run in order, so no new task there.
- `multiprocessing.pool.ThreadPool` has its own loop (`multiprocessing.pool.worker`) and would need its own hook. `asyncio.run_in_executor` goes through `submit`.

## Review

- Level: low, two inline passes by the builder. No independent review.
- Fixed after the coordinator's review of the released code, each with a test that fails without the fix: clocks were kept in each object's `__dict__`; the replacement `SimpleQueue` showed its own module; a semaphore permit or a queue item was lost if frayed's event raised.
- Fixed by the passes and the broken rules: `SimpleQueue.get` still lost the item if the stack ran out on the call of the handler; the leading `send` of a barrier's last arrival did nothing; two executor scenarios depended on which worker took a task (pointed out by the coordinator).
- Open: the thread-safe iterators of 3.15 (`threading.serialize_iterator` and its relatives) make their lock inside `threading`, so it is not tracked and correct code is reported. They were not in this ticket's list, and the guide says so.
- Open: `queue.Queue.get` loses the item if frayed's event raises, as it did before this ticket.
- Not verified: Linux and Windows; real signals (the tests raise from the patched event); `asyncio`, `ProcessPoolExecutor`, `InterpreterPoolExecutor` and `multiprocessing` have no test in the repository, only a throwaway smoke test, which passes on all four builds with 0 races.
- Rejected findings: none.

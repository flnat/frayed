---
title: "Tracked locks and queues differ from the real ones"
ticket: 3
status: built
interactive: false
review: "low"
baseline_revision: "276e15fd5a964468a07f667cd1ec7b9462f94386a32a86476d2a7ee7befe1f6b"
---

# Result

Branch `pr/tracked-locks`, on top of `pr/same-behavior` (6f485d7). It holds the commits of this ticket only: what was on `locks-on-core` up to `25c0f60`, moved onto the stack, and then the fixes of a second review. Story 3.1 and its fixes are in the stack already. `locks-on-core` is unchanged. Nothing is pushed. The first review started at the baseline above and read up to `1478145`, the second read `1478145..25c0f60`.

All criteria are built, and the findings of both reviews are fixed or written down, see [The review](#the-review) and [The second review](#the-second-review). BUG-02 is met for `RecursionError`, and only in part for signal handlers, see [BUG-02](#bug-02-what-remains). Jinja's suite and CPython's tests ran later, see [After the merge with 1.6](#after-the-merge-with-16).

## Verification & AC Proof

`O` is `tests/test_originals.py`, `L` is `tests/test_library_locks.py`, `S` is `tests/test_sync.py`.

| ID | Implementation | Executed Test / Command | Observed Result |
|---|---|---|---|
| BUG-01 (F2, C27) | `sync/locks.py` | O `test_locks_show_the_original_classes`; Jinja and Trio suites before the rebase | Pass |
| BUG-02 (F6, C4) | `sync/locks.py`, `sync/handoffs.py`, `sync/queues.py` | O `test_recursion_leaves_no_lock_held`, `test_no_lock_stays_held_when_the_stack_runs_out`, `test_interrupted_*`; L `test_a_look_at_a_queue_*` | Pass. Signals: **met only in part** |
| BUG-03 (F28, C27, S4) | `sync/locks.py`, `sync/threads.py` | O `test_locks_take_the_same_calls`, `test_join_does_not_ask_the_thread` | Pass |
| BUG-04 (F29, C10, S3) | `sync/locks.py`, `core/python.py` | L `test_a_library_lock_protects_what_runs_under_it`, `test_an_iterator_made_safe_by_threading_is_quiet` (3.15); `tests/traces/library-lock-*` | Pass |
| BUG-05 (C18) | `core/python.py`, `sync/__init__.py` (`made_by_library`) | L `test_a_library_lock_does_not_order_those_who_share_it`, with a handler, a queue and a `MagicMock`; `test_only_the_locks_of_a_few_library_modules_order_nothing` | Pass |
| BUG-06 | | Each new test on the code before its fix, or with its rule broken | It fails there |
| BUG-07 | | All traces and scenarios | No verdict changed, so the `unittest.mock` fallback was not needed |
| BUG-08 | | All findings reproduced | Nothing to record |
| BUG-09 (C15) | `sync/queues.py` | O `test_shutdown_comes_before_what_it_causes`, `test_only_an_immediate_shutdown_orders_join` | Pass |
| BUG-10 (C16) | `core/python.py` (`on_exit`), `sync/threads.py` | S `test_a_finalizer_of_thread_local_data_is_part_of_its_thread`; `tests/traces/finalizer-*` | Pass |
| BUG-11 (S1) | `sync/queues.py` | O `test_a_failed_put_orders_nothing`, `test_a_put_that_succeeds_still_orders` | Pass |
| BUG-12 (S2) | `sync/queues.py`, `sync/handoffs.py` | O `test_what_frayed_cannot_record_is_not_lost` | Pass for `RecursionError`. A signal handler that raises after the item left the queue still loses it |
| BUG-13 (S4) | `sync/locks.py` | CPython `test_threading` and `test_queue` before the rebase | Same results with and without `--frayed`. Not run on this branch |
| BUG-14 (S5) | `sync/locks.py` (`_learn`), `sync/queues.py` | L `test_a_program_that_takes_a_queues_lock_receives_from_it`, `test_a_queue_that_takes_its_own_lock_does_not_order_its_workers`; `tests/scenarios/test_handoffs.py::test_a_race_behind_a_look_into_a_queue_is_missed` | Pass, with `task_done` only through `all_tasks_done` |
| R1, R2 of the review of 3.1 | D's core | S `test_a_time_limit_ends_tests_that_spin_on_an_event`, `test_no_alarm_is_lost_in_a_patched_class`, `test_a_finalizer_with_a_lock_does_not_deadlock_a_simple_queue` | Pass. They fail on the code of 0b58e51 |
| Shutdown, and F4 of the second review | `Patches.live` in `sync/__init__.py`, `_Tracked._frayed_tracking` | `tests/test_shutdown.py`: a client calls what it kept, at the very end, with and without frayed | Same results, on all four builds |
| INV-1 | | The rows with a comparison above | Same results, apart from the open points here |
| INV-4 | | The quiet half of the traces and tests above | Pass |
| INV-5 | | S `test_own_fault_in_a_patch_does_not_change_results`, now with `on_exit` | Pass |

**Verified on the whole branch.** `tests/` passes on 3.14.10 free-threaded and on 3.14.1 with the GIL (1220 passed, 2 skipped) and on 3.15.2, both builds (1224). `ruff format --check`, `ruff check`, `mypy` and `zensical build --strict` are clean. The programs of both reviews behave as decided on 3.14t and 3.15; what they still report is in [Open](#open) and in the guide.

## The review

| ID | What was done | Test, or the reviewer's program |
|---|---|---|
| R1 | A `put` hands over before the item is in where it can't fail for want of room. Where it can, the clocks are merged before the mutex is taken and only stored in `notify` (`on_prepare`, `on_pass`). `queue`'s own takes of a plain queue's lock send no event, and `qsize`, `empty` and `full` take the real lock itself. Hangs remain, see [Open](#open) | L `test_frayed_takes_no_memory_under_a_queues_lock`, `test_a_look_at_a_queue_*`, `test_queue_does_no_more_in_a_look_than_frayed_does`; four traces `hand-off-*`; `finq` |
| R2 | `_learn` skips `handoffs.py` too | L `test_a_call_of_a_queue_that_waits_receives_nothing`; `workers`, 20 of 20, and `blocked` |
| R3 | `all_tasks_done` hands over `task_done` again | L `test_a_queue_that_is_emptied_by_hand_still_ends_join` |
| R4 | Option (a): the four modules of the base and `unittest.mock`, apart from what a mock passes on | L `test_only_the_locks_of_a_few_library_modules_order_nothing`; `imap`, `maker` |
| R5 | The lock of a future of the standard library is the original one. `wait` on 8000 futures takes 11 ms, as on the base, and took 1.2 s | L `test_nothing_is_recorded_for_the_lock_of_each_future`; `manyfutures` |
| R6 | The lock of a barrier is tracked, and that of an `Event` or semaphore of a class of the program | L `test_what_the_program_runs_under_a_lock_of_threading_is_protected`; `barrier`, `semsub` |
| R7 | A lost event is a fault, which the summary names. A take that fails leaves nothing behind in the core | L `test_a_lock_released_without_stack_left_*`, `test_a_lock_that_could_not_be_taken_*`; `recursion`, `stale` |
| R8 | `Condition._release_save` of a `Lock` lets go last | L `test_an_exception_as_a_wait_lets_go_*`; `wait.py`: at most 5 of 1000 alarms end wrong on 3.14, where the reviewed head had up to 20 |
| R9 | Option (a). `task_done` goes to a program that takes the lock in `with q.all_tasks_done:`, or comes back from `wait` with it | L `test_a_queue_that_takes_its_own_lock_does_not_order_its_workers`; `look`. Its five producers of `Unique` stay missed, by BUG-14 |
| R10 | No `ValueError` without a Python frame. The other differences are in the guide | L `test_a_call_that_no_python_code_makes`; `noframe` |
| R11 | The lock shows a shutdown. The R1 fix also cured the stand-in for `not_empty` and the raising `put` of a `PriorityQueue` without a limit. The rest is in [Open](#open) | L `test_a_shutdown_that_is_seen_under_the_queues_lock_comes_first`; `putmany`, `replaced`, `prio` |
| R12 to R14 | The guide | `iters`, `iters-own`, `liblocks`, `over`, `tls2`, `left.py` |
| R15 | This file | |
| Cost | A condition that orders nothing returns from `notify` at once; the other change of the trial came with R1 | [Cost](#cost) |
| Tests | One for each of the nine rules; each fails with its rule broken. `__exit__` takes the arguments that the original takes, so three on 3.15 | `test_core.py` (three traces), L, `test_sync.py`, `test_originals.py` |

## The second review

"Program" is one of `reviews/3.3-programs/second/`.

| ID | What was done | Test, or the program |
|---|---|---|
| T1 | A queue with a container or condition of its own counts like one with methods of its own: its lock is recorded, and what runs there is handed over. The three looks check the container too | L `test_the_programs_own_parts_of_a_queue_are_protected_by_its_lock`; `container` |
| T2 | A `PriorityQueue` without a limit hands over before the item is in, and once more in `notify` | L `test_what_the_program_runs_in_a_put_is_handed_over`; `lessthan` |
| T3 | Nothing to do: the stack's `_without` is kept. A comment in the core says that no event has a loop with a condition inside its `try` | `blind`: 0 of 1500 |
| T4 | A class that has anything whose `__module__` is `queue` is not plain, and for such a queue the frame tells who takes the lock | L `test_a_function_named_after_one_of_queue_is_not_taken_for_it`; `wrapped` |
| T5 | A prepared hand-over is passed on once | L `test_a_hand_over_is_not_passed_on_twice`; `twice` |
| T6 | `on_prepare` takes in what waits at the channel | `test_core.py::test_hand_overs_that_nobody_receives_do_not_pile_up`; `grow`: none left of 200,000 `put`s |
| T7 | A queue's lost event is a fault, as for locks. Three tests had written the quiet loss down, and now ask for the line that says so (the coordinator) | L `test_a_lost_event_of_a_queue_is_reported`; S `test_a_deep_stack_that_loses_no_event_is_not_incomplete`; `silent` |
| T8 | The guide and the numbers below | `left.py` |
| T9 | Two traces and tests for the other rules | `tests/traces/hand-off-prepared-after-another-was-passed.json`, `hand-off-passed-ends-a-step.json`; L `test_a_queue_of_the_programs_own_holds_its_lock_after_a_wait`, `test_a_get_that_waits_leaves_nothing_behind_on_its_lock`, `test_a_put_replaced_on_one_queue_is_protected_by_its_lock` and the raising `put` in the test of T2 |

Each of these tests fails without its fix, or with its rule broken.

## The last look

The reviewer looked at the fixes of the second review (`reviews/3.3-last.md`). "Program" is one of `reviews/3.3-programs/last/`.

| ID | What was done | Test, or the program |
|---|---|---|
| L1 | `_runs_no_code_of_the_programs` looks only into copies of the class dicts, and asks only functions for their module. A class of the program that has a `_put`, `_get` or `_qsize` of its own is not plain, without looking it up on the class | L `test_making_a_queue_runs_no_code_of_the_program`; `raises` |
| L2 | A condition of a class of the program records every take of its lock, from when it is made. The container is not looked at in `get` (the coordinator) | L `test_an_own_condition_of_a_queue_is_protected_by_its_lock`; `parts`: 11 of 14 quiet, the two containers set from outside and the stand-in for `get` stay |
| L3 | A test of the core notices each of the three lines of the undo again | `test_core.py::test_a_lock_that_could_not_be_taken_does_not_count_as_held` |
| L4 | A lost `notify` of a condition makes the run incomplete | L `test_a_lost_notification_is_reported`; `quiet` |
| L5 | Stays, for ticket 1.7. The guide names it | `lt` |
| L6 | The nine tests ask that the first fault is a lost event, and `test_interrupted_lock_is_left_free` for 2 of them. `test_a_lock_released_without_stack_left_is_reported_as_a_fault` asks only if the run says it is incomplete, which depends on where the stack ends | `conftest.LOST` |

With a fault of frayed's own put into every release, acquisition, hand-over or receive of the core, 4, 5, 5 and 4 of the nine tests now fail. Before, none did. The others stay green: they never reach that event, or lose one of their own first.

## Cost

Nanoseconds for one acquire and release, one `put` with its `get`, or one call of `qsize`, `empty` or `full`. Best of 300 runs of 4,000, with a second thread idle, on a machine with a load of 13 to 15. 3.14 free-threaded / 3.14 with the GIL.

| | Plain Python | stack without this ticket (6f485d7) | before the second review's fixes | now |
|---|---|---|---|---|
| Lock of the program | 36 / 36 | 1029 / 997 | 1078 / 979 | 1057 / 980 |
| `RLock` of the program | 38 / 36 | 1033 / 989 | 1094 / 1013 | 1059 / 1001 |
| Lock of the library (`logging` handler) | 38 / 36 | 37 / 36 | 494 / 442 | 501 / 444 |
| `queue.Queue` `put` and `get` | 380 / 363 | 2500 / 2378 | 2788 / 2629 | 3019 / 2788 |
| The same, `Queue(10)` | 407 / 391 | 2600 / 2448 | 3071 / 2902 | 3492 / 3129 |
| `PriorityQueue` | 413 / 366 | 2610 / 2360 | 3924 / 3660 | 5616 / 5178 |
| A subclass with its own `_put` | 388 / 361 | 2520 / 2421 | 4202 / 3915 | 4733 / 4256 |
| `qsize`, `empty`, `full` | 68 / 62 | 68 / 63 | 142 / 135 | 197 / 195 |

A lock of the program costs what it did. A lock of the library was left alone before and now costs half a microsecond. A queue with code of the program under its lock records every take of it. The second review's fixes cost 1.5 to 1.7 µs for a `PriorityQueue`, which hands over twice, about 60 ns for a look, and 0.2 to 0.5 µs for the other queues.

A producer that is faster than its consumer (the coordinator's program): on 6f485d7 the consumer takes 2.8 to 3.5 times as long as the producer, now 0.9 times.

### BUG-02: what remains

`RecursionError` inside `with lock:`, 12 tries on each build: held 12 times before, 0 times now.

A signal handler that raises can leave a lock held. Measured with the reviewer's `second/left.py`, with a loop of `put` and `get` and one of `shutdown` added. It takes a new lock for every try and drops what an interrupted take leaves in the core. The numbers that stood here before were too low: the program of the first review kept that, which slowed frayed down with every round and hid the narrow places (T8). How often the lock stayed held in 1000 interruptions, on 3.14t / 3.14.1 / 3.15 / 3.15t:

| Loop | Plain Python | now |
|---|---|---|
| `with lock:` | 549 / 517 / 0 / 0 | 92 / 100 / 77 / 72 |
| `acquire`, `try`, `release` | 673 / 710 / 510 / 553 | 95 / 91 / 95 / 104 |
| `q.qsize()` | 373 / 382 / 0 / 0 | 202 / 219 / 0 / 0 |
| `q.put(1); q.get()` | 236 / 236 / 193 / 244 | 35 / 41 / 24 / 25 |
| `q.shutdown()` | 109 / 99 / 0 / 0 | 37 / 33 / 20 / 27 |
| `handler.handle(record)` | 528 / 552 / 0 / 0 | 84 / 79 / 56 / 46 |

The handler runs at one of two places: on entry to frayed's `__exit__`, before its `try`, and after the real `acquire` returned, before the `try`. Both are places where CPython runs signal handlers between two Python instructions. Plain `_thread.lock` acquires and releases in C, without such a place on 3.15. Pure Python cannot close them. A native core could. After such a signal the core can also think that a free lock is held, and then frees nothing more in the session.

Finding S4 of the review of 1.6 (`alarm-and-lock`): of 60 alarms in `with box.lock:`, the lock stayed locked after 18 to 33 on 6f485d7, and after 1 to 6 now, on 3.15 and 3.15t. Plain Python: 0.

`qsize`, `empty` and `full` only count the items, and frayed records nothing there, to leave finalizers their lock (R1). So they take the real lock with its own C code, and on 3.15 no signal leaves it held. A `PriorityQueue` goes the same way, since no code of the program runs in its looks. That has a price on 3.14: recorded, its lock stayed held in 60 to 106 of 1000 (the second review), and now in about 200 to 300, against about 370 in plain Python.

R7's first fix merged the clocks before the lock was counted as held, as the review's trial did. That left a lock held about a quarter more often, since the calls in the merge are where a waiting handler raises while the lock can still be given back. The merge is last again, and a failure undoes the bookkeeping (accepted by the coordinator).

### Third-party suites

From before the last two parts, and not run since. All in temporary directories. Trio leaves out `test_dtls.py` (it hangs without frayed too) and `tools/` (missing packages). The 14 failures that remain come from the missing `pylint` and `jedi`.

- **Trio, plugin as configured:** 491 passed, 14 failed, plain and frayed. Trio's plugin is loaded before frayed there, so this run proves less.
- **Trio, plugin loaded from a `conftest.py`, after frayed:** frayed adds two failures, `test_classes_are_final` and `test_core_is_properly_reexported`. Both come from helper names that the rewriter puts into module globals. With the rewriter of bf37ec8 (branch `same-behavior`) and this branch's `sync/`, the result is the same as plain.

## Rulings

- `Ruling:` The real release always happens. `release` and `__exit__` swallow only `RecursionError`, and record a fault (R7). An acquire that cannot be recorded gives the lock back - the program must see the lock as without frayed - at the recursion limit, the core can think a released lock is still held.
- `Ruling:` The two signal windows stay - a trick with C iterators would narrow only the second one - a program that catches a signal handler's exception and goes on can find a lock held.
- `Ruling:` `__class__` of a tracked lock gives the original class; `type(lock)` stays frayed's class, named `_thread.lock` or `_thread.RLock` - `_thread.lock` cannot be subclassed, and code checks `__class__` - `type(lock) is _thread.LockType` is false. The guide says so.
- `Ruling:` frayed replaces `threading._CRLock`, not `threading.RLock` - same signature, warnings and errors - a module that imported `RLock` before frayed started now gets tracked locks, so more library locks order threads until BUG-05.
- `Ruling:` A `put` that can't fail for want of room hands over before the item is in; one that can, in `not_empty.notify()` - a failed `put` must order nothing (BUG-11), and nothing may take memory under the mutex (R1) - a `PriorityQueue` with a limit whose `put` raises in `__lt__` leaves an item that nobody handed over.
- `Ruling:` A queue's lock is recorded for every take if the class overrides `_put`, `_get` or `_qsize`, and only for the program's takes else - that is where `queue` runs the program's code - such a queue can still hang with a finalizer.
- `Ruling:` frayed replaces `qsize`, `empty` and `full`, which take the real lock wherever the queue's `_qsize` is that of `queue` – each is `with self.mutex:` around one expression, the same on all four builds, so the mutex stays a lock like any other, `type(q.mutex)` does not change and no `with` costs more (the coordinator proposed a descriptor) – a Python that does more there fails `test_queue_does_no_more_in_a_look_than_frayed_does`, and needs the same in frayed.
- `Ruling:` Only `shutdown(immediate=True)` orders `join` - only it ends `join` - a `join` that returned for another reason at the same moment is ordered too, which can hide a race.
- `Ruling:` A thread's clocks are not in `Thread.__dict__` but on the condition of the event that says it has started - BUG-03 - none known.

Rulings of the last two parts.

- `Ruling:` The interface has one flag more, `new_channel(orders=False)`, for a lock that keeps others out and orders nothing - the smallest change that protects without ordering - cost if wrong: `core/python.py` and the traces.
- `Ruling:` A lock of the library is one that `threading`, `queue`, `concurrent.futures`, `logging` or `unittest.mock` makes for itself (R4, the coordinator). A mock passes on what `_execute_mock_call` or `patch.__enter__` calls - those are the two places - a race next to another module's lock is missed.
- `Ruling:` The locks inside an `Event`, a semaphore and a future of the standard library stay the original ones - no code of the program runs under them - one that reaches into `future._condition` and keeps data under it is reported, as on the base. A subclass of `Future` in the program stays tracked, so waiting for thousands of those is slow (accepted by the coordinator).
- `Ruling:` A lock of the library never counts for a split lock - it was not tracked before either - a check and a write under two uses of such a lock are reported like ones under no lock, also if the threads run one after the other.
- `Ruling:` Code that relied on the order of a lock of those five modules is reported - BUG-05 - a false alarm, named in the guide.
- `Ruling:` A program that takes a queue's own lock receives from every earlier `put` and from `shutdown`, whatever it does there (BUG-14, the coordinator's criterion), and from `task_done` only through `all_tasks_done` (R9) - a race between what came before a `put` and a thread that only looks is missed when the look comes after the `put` (`tests/scenarios/test_handoffs.py::test_a_race_behind_a_look_into_a_queue_is_missed`).
- `Ruling:` frayed sees that a lock is taken through `all_tasks_done` by the frame of `threading` above it, whose `self` is that condition - no new object, no cycle - `q.all_tasks_done.acquire()` is the lock's own method, so code that takes it that way and need not `wait` is reported.
- `Ruling:` The end of a thread is an event of its own, `on_exit`, which hands over every later step of the thread, and the core keeps the thread's state in a `ContextVar` for its finalizers - `sync/` alone would have had to keep a clock for every thread for good - a thread that was not started through `threading.Thread` keeps the false alarm.
- `Ruling:` Every public method that frayed replaces looks at a flag before it needs a module of frayed - taking frayed's modules out of `sys.modules` at exit was tried: it kept the program's own objects alive, which were then never finalized - a method that is added later needs the look too. Seven of 41 looks have no test, because the call fails at shutdown without frayed too, or has no effect there.
- `Ruling:` A finalizer that waits for a lock of its own thread is left alone (ticket 1.10, the coordinator).

Rulings of the move onto the stack and of the second review.

- `Ruling:` `sync/` keeps `sys._getframe` and `sys._getframemodulename` as they were when frayed was imported - a test can replace them, as the stack's tests do - a module that takes them from `sys` again calls the stand-in.
- `Ruling:` `on_prepare` also makes the tuple for `sender`, with the step of that moment, and `on_pass` only stores it - `on_pass` must take no memory under the queue's lock, and no thread takes over from what a `put` hands over - cost if wrong: the Started chain.
- `Ruling:` `lost_event` follows the list of faults of the run that is active - a run can start inside another, and the list is then another one - none known.
- `Ruling:` A queue with a container that is not a plain `deque` or `list`, or with a condition that is not a plain `Condition`, is recorded like one with methods of its own - code of the program runs under its lock - such a queue can hang with a finalizer.
- `Ruling:` A queue class with anything whose `__module__` is `queue` is not plain (T4, the coordinator: in doubt, not plain) - also one that keeps `queue.Full` in a class attribute pays for the record.
- `Ruling:` A queue's lost event makes the run incomplete (the coordinator, INV-5).

## Review

Level low, inline, by the builder, and two Opus reviews of its own and a last look at the second one's fixes, whose findings are above. The fixes of the last look have not been reviewed.

## After the merge with 1.6

The coordinator put this ticket on top of 1.6 with `gc.freeze` and added one fix: `_new_entry` no longer searches for ever if the object is let go of meanwhile (`test_an_object_let_go_as_its_entry_is_made_ends_the_search_for_one`, which fails without the fix). On that state:

- Suite on 3.14.10 free-threaded and on 3.14.1 with the GIL: 1245 passed, 2 skipped. Format, lint, types and strict docs are clean.
- Other projects' suites, in the closed-off VM on 3.14.11 free-threaded: Jinja, toolz, most of Trio, and CPython's tests of `queue`, `threading` and futures (threads, `wait`, processes), the first two of these also with the GIL. No test differs. Four false alarms remain in Trio's thread tests (ticket 3.5).

## Open

For ticket 1.10, finalizers:

- A finalizer that uses a `PriorityQueue`, or a queue whose class overrides `_put`, `_get` or `_qsize`, or with a container or condition of its own, can still hang the run, as can one that takes a lock of the program. With four producers and a finalizer that puts, a queue with its own `_put` hung on all four builds after 1,000 to 105,000 operations, and a `PriorityQueue` on 3.14.1, 3.15 and 3.15t after 4,000 to 380,000; with one producer on 3.14.1. Plain, limited and LIFO queues ran 260,000 to 1.4 million operations in 8 seconds on all four without a hang. The reviewed head of the first review hung every kind, the base none. These numbers are from before the move onto the stack.
- A finalizer that puts into a queue whose lock the program takes itself, as with `with q.all_tasks_done:`, can hang the run: frayed records under that lock (second review, 3 of 11 runs on 3.14.1, none in plain Python).

For ticket 1.7, what stays of R11 and R12:

- Jobs that the program puts into a queue under its lock without `put` are not handed over.
- A `PriorityQueue` with a limit: the item that a raising `put` leaves behind is not handed over. The base is quiet here (accepted by the coordinator).
- An item that goes through `threading.concurrent_tee` is reported when its receiver updates it.
- A generator that reads before a `yield` and writes after it is reported as a split lock.
- A handler that keeps records under its own lock and hands them out is reported.
- A finalizer of thread-local data that joins a helper thread: the joiner of the thread does not come after the helper.
- A `_get` or `_qsize` that is replaced on one object, as by `monkeypatch.setattr`: what it does under the queue's lock is reported (T1, left by the coordinator).
- A function that is not part of a class, is named after one of `queue` with `functools.wraps` and takes the lock of a plain queue passes for `queue` itself, and what it then does under the lock is reported.
- A signal handler that raises after a `put` had the item in and before the hand-over was passed on: the item arrives without its order, about 1 in 5 interrupted `put`s into a queue with a limit or a `_put` of its own. Plain queues are not affected.
- A container of the program's that is set from outside while items are in it: what it does in a `get` is reported until a `put`, `qsize`, `empty` or `full` (L2, left by the coordinator).
- An `__lt__` that writes to a job during a `get` of a `PriorityQueue`: it is reported when another consumer takes that job and changes it (L5; the same on the base).

Other:

- The places where a signal can leave a lock held (BUG-02).
- One run in about a hundred of the three tests of R1 and R2 printed one warning. The verdicts were the same, and 40 further runs did not show it again.
- A program that forks without the plugin, as `fork/prog.py` does, ends with "Exception ignored" from `_Thread.__del__` in the core, on the reviewed head too.

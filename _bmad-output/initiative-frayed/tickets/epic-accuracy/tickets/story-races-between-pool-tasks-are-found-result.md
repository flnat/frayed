---
title: "Races between pool tasks are found"
ticket: 4
status: built
interactive: false
review: "none"
baseline_revision: "bd5e5fdddfb50349be70f973a19d4b5675cd284a"
---

## Verification & AC Proof

A task of a `ThreadPoolExecutor` or an `InterpreterPoolExecutor` is a thread of its own to the core. Source paths are below `src/frayed/`. T is `tests/test_tasks.py`, C is `tests/test_core.py` with `tests/traces/`. P is the trial's 82 programs, which stay outside the repository.

| ID | Implementation | Executed Test | Observed Result |
| --- | --- | --- | --- |
| TSK-01 | `core/python.py` `on_begin_task`, `_place`; `sync/tasks.py` | T `test_tasks_of_one_worker_are_compared` | Reported, the locked version not |
| TSK-02 | the same | T `test_threads_that_share_a_pool_are_compared`, both executors | Reported for pools with more than one worker. Threads that share a pool with one worker count as ordered through it (Rulings) |
| TSK-03 | the same | T, "task on a worker started in the middle of a sequence" | Reported |
| TSK-04 | `sync/tasks.py` stand-ins, `_changed_context`; `sync/earlier.py` for modules imported before frayed | T `test_what_only_the_worker_can_reach_is_not_reported`, `tests/test_early_modules.py` `test_thread_data_of_a_module_imported_early_is_seen`, `test_the_thread_local_class_in_python_is_seen_if_imported_early` | Not reported, a race next to it is |
| TSK-05 | `sync/tasks.py` `_start_worker`, `core/python.py` `on_begin_task` | T `test_a_pool_of_one_worker_runs_its_tasks_in_order`, C the trace of a serial worker | Not reported, also what an earlier task was given; four workers of which one has started are |
| TSK-06 | `on_begin_task` receives the submission as a start | T `test_what_is_ordered_through_the_pool_is_not_reported` | Not reported |
| TSK-07 | the same | T `test_submit_and_wait_inside_a_sequence`, worker new and there | Not reported |
| TSK-08 | `sync/tasks.py` | T `test_the_stand_ins_behave_like_the_originals`, `test_the_stand_ins_are_put_back`, `tests/test_sync.py` `test_patches_are_taken_out_again` | Same behaviour and put back. `isinstance` for locals made before frayed is no longer asked (Rulings) |
| TSK-09 | hooks go in as a pool starts a worker; a worker keeps two identities per function | T `test_the_stand_ins_are_put_back`, C `test_a_worker_takes_no_more_identities_than_its_functions_need`, the table below | Within 2 times in every shape measured; see below |
| TSK-10 | `core/events.py` | C, 22 new traces | Pass |
| TSK-11 | `docs/site/guide.md` | `tests/test_docs.py` `test_guide_says_what_holds_for_the_tasks_of_pools` | Passes |
| TSK-13 | `runtime.py` `method`, `rewrite/transform.py` `TAKING` | T `test_what_a_task_takes_out_of_a_list_deque_or_set` | Not reported, also `set.pop` |
| TSK-12 | | Rules broken one at a time | Every test above fails without its change |

**Checks at `fc6ed48`**, after the review and with ticket 5 merged. `tests/` passes on CPython 3.14.10 free-threaded and 3.14.1 with the GIL (1476 passed, 2 skipped), and on 3.15.2 with and without the GIL (1480). `ruff format --check`, `ruff check`, `mypy` and `zensical build --strict` are clean. With the small points of the last look on top, `tests/` passes on both builds of 3.14 (1477 passed, 2 skipped) and these are still clean; 3.15 ran only the tests of tasks and early modules, and the programs below were not run again.

**The trial's 82 programs** give the verdict that their name expects in 10 of 10 runs on both builds of 3.14, apart from the two that share a pool with one worker, which are missed now (Rulings). They were not run again on 3.15, where they gave it in 5 of 5 at `e06cbac`. The resource pool program, which the trial reported, is quiet. The four `ThreadPool` programs give what they give on the base.

**The reviewer's programs** (`alarms`, `share`, `life`, `more`), 5 runs each on the base and on `fc6ed48`, on both builds of 3.14, and `life` also on 3.15. The programs of the first two findings are quiet. Still reported are one on plain threads that the base reports too, the two on what an initializer was given, the log filter, and nine that hand an object on in another way than by calling `pop` on a list, a deque or a set, among them `set.pop` passed on as a value. `share` reports the racy programs of pools with more than one worker. The four racy programs of `more` on `asyncio.to_thread` and the executor are reported in every run on 3.14t and in none on 3.14.1, as the review describes. `life` reports only its racy program.

**fork-stress**, the reviewers' program that forks while threads work in the core, on `fc6ed48`: every child ended, in 15 runs each on 3.14t and 3.14.1 with `--frayed-report=warn` and in 12 more on 3.14t, taken in turn with the base. On 3.14.1 no child finalized what was dropped before the fork. On 3.14t a few did, as on the base: in the runs taken in turn, 1 to 3 children a run now and 0 to 5 on the base. Without `warn`, the program's intended race report sometimes fails its own test of the results, on the base too.

### Cost (TSK-09)

100,000 tasks in one test (the many pools: 312 pools of 32 tasks), against the base bd5e5fd, both under frayed. Microseconds per task and peak memory, median of 3 runs on a machine that was idle apart from a virtual machine. The rows "shared and locked" and "312 pools" were measured again on `fc6ed48`, the others on `e06cbac`. For "shared and locked", `e8e6ba3` and `fc6ed48` side by side give the same times. The base ran faster on the second day, so these ratios are higher than before.

| Shape, workers | 3.14t base → now | time, memory | 3.14.1 base → now | time, memory |
| --- | --- | --- | --- | --- |
| nothing shared, 4 | 12 µs, 438 MB → 12, 443 | 1.02, 1.01 | 21 µs, 419 MB → 23, 422 | 1.13, 1.01 |
| own object, 4 | 12, 438 → 12, 444 | 0.98, 1.01 | 26, 419 → 32, 422 | 1.24, 1.01 |
| shared and locked, 4 | 24, 466 → 35, 522 | 1.47, 1.12 | 22, 424 → 31, 478 | 1.42, 1.13 |
| shared and racy, 4 | 12, 506 → 19, 612 | 1.60, 1.21 | 26, 479 → 32, 566 | 1.22, 1.18 |
| submit and wait one by one, 4 | 49, 55 → 59, 55 | 1.19, 1.00 | 30, 44 → 39, 45 | 1.29, 1.02 |
| nothing shared, 32 | 20, 457 → 23, 464 | 1.13, 1.02 | 16, 420 → 22, 424 | 1.42, 1.01 |
| shared and locked, 32 | 70, 640 → 132, 1107 | 1.87, 1.73 | 64, 544 → 111, 919 | 1.75, 1.69 |
| shared and racy, 32 | 64, 1156 → 120, 1862 | 1.87, 1.61 | 59, 1051 → 105, 1704 | 1.77, 1.62 |
| 312 pools, 4 | 742, 70 → 1386, 72 | 1.87, 1.03 | 87, 57 → 138, 58 | 1.59, 1.02 |

A program without a pool, one operation in nanoseconds, best of 15:

| Operation | 3.14t base → now | 3.14.1 base → now |
| --- | --- | --- |
| `get_ident()` | 15.4 → 22.0 | 15.8 → 20.6 |
| `get_native_id()` | 14.2 → 19.7 | 13.8 → 18.3 |
| `current_thread()` | 33.5 → 56.8 | 32.2 → 50.4 |
| a read of a plain thread-local | 18.6 → 24.0 | 18.5 → 21.8 |
| a read of a thread-local of a subclass | 24.2 → 24.2 | 21.1 → 21.8 |
| `append` and `popleft` of a deque | 19.0 → 43.8 | 14.6 → 38.2 |
| `append` and `pop` of a list | 47.4 → 56.5 | 45.6 → 54.3 |
| a tracked `+=` | 1781 → 1775 | 1725 → 1715 |

## Review

The build had no review of its own. The builder's own reading of the change found three faults, each fixed with a test: a run inside a run broke every new pool, the hooks ran code of a metaclass of the program, and a task that recorded no access made a race between the tasks around it go missing. The cost table found a fourth: 312 pools in one test took 3.9 times as long on 3.14.1, as each new worker added its identities to every clock.

Another agent then reviewed `e8e6ba3` (orchestrator): ready after small fixes. It found no pair of tasks that the identities misjudge, and two kinds of correct programs that are quiet on the base and were reported in every run. What was done with its findings:

| Finding | Done |
| --- | --- |
| A pool with one worker that owns some data was reported: a task did not learn what the earlier ones knew | Fixed. Threads that share such a pool now count as ordered through it |
| `threading.currentThread` and `_threading_local.local` did not count as asking for the thread | Fixed |
| No test failed without the look through `asyncio.to_thread`, or if a fault of frayed got out before a task. The tests' helper compared names without their parameters | Tests added, helper fixed |
| Five points of the guide | Taken, with the miss of the first finding |
| `set.pop` was not taken as `list.pop` is | Fixed. `dict.pop`, `heapq.heappop` and a `pop` kept in a variable are named in the guide |
| What an initializer was given can be reported | Left as it is, as the reviewer advised: the base reports the same if another thread started the worker |
| `pop` of a list that the task made itself orders the task | Ticket 3.8. The reviewer's patch is on the branch `trial/own-lists`, not reviewed |
| A child of a fork can inherit the lock of the hooks | A further worker no longer takes it |

The same agent then looked at `e8e6ba3..e38de74`: the changes for these findings, and the part on modules imported before frayed, which came after ticket 5 (`6ea2584` is merged, and such a module gets the stand-ins for `threading.local`, `get_ident`, `get_native_id` and `current_thread` under the names that it holds them by). Ready, with nothing that had to be fixed before the pull request. Of its small points, these were added after that review:

- `_threading_local` imported before frayed kept the real `current_thread`, so two tasks of one worker that used its `local` were reported. Fixed.
- A fault in the core's own step before a task had no test. Added.
- Two sentences of the guide.

## Rulings

- Ruling (orchestrator, 2026-12-29): The stand-in for `threading.local` has no metaclass, so `isinstance` is false for a thread-local made before frayed started. A metaclass would make `class X(threading.local, metaclass=M)` raise `TypeError` for every `M` that doesn't derive from it. The guide says so next to the same sentence on `queue.SimpleQueue` - cost if wrong: a program that asks an old object this gets another answer.
- Ruling (orchestrator, 2026-12-29): A pool with one worker orders its tasks after all that the earlier ones knew, so TSK-02 holds for pools with more than one worker. A false alarm in every run is worse than a miss in a rare setup (INV-4) - cost if wrong: a race between threads that share a one-worker pool is missed, as on the base.
- Ruling: In a module imported before frayed, a name of `threading.local` gets the stand-in although `isinstance` is then false there for a thread-local made during the import. Without the stand-in every thread-local made later would be unseen - cost if wrong: a plugin that asks an old object this gets another answer. The guide says so.
- Ruling: The summary also names a module that keeps `get_ident`, `get_native_id` or `current_thread` elsewhere than in a global, not only one with a plain thread-local - cost if wrong: a module is named that was not the cause.
- Ruling: A task still starts with no reads of its own, although the review found this to have no effect beside the floor. What names a call can repeat, and an entry of before the task could then pass for one of its own - cost if wrong: one needless statement.
- Ruling: The context of a task is compared by the variables that it has, not also by their number, as a variable cannot be unset again - cost if wrong: a task run in an emptied context does not come after the earlier ones for that alone.
- Ruling (orchestrator, 2026-12-29): TSK-09 counts as met although one call without a pool costs 3 to 25 ns more - cost if wrong: a program that calls these in a tight loop notices.
- Ruling: A task takes over the identity of a worker that has ended if it comes after what was done with it, and else gets a new one. This goes beyond the ticket, which keeps identities to their worker, and changes no verdict - cost if wrong: `_taken` in `core/python.py`.
- Ruling: `popleft` is looked up through the runtime, as `pop` already is, so a program without a pool pays one call for it - cost if wrong: about 25 ns for each `popleft`.
- Ruling: Errors about a thread-local name `_local`, not `_thread._local`, and the class can be changed, which the hook needs. `get_ident` and `get_native_id` are not built-in functions - cost if wrong: a program that compares these texts or asks `inspect.isbuiltin`.
- Ruling: The function of a task is also looked up through `__wrapped__`, so that functions under one decorator of `functools.wraps` or under `lru_cache` are told apart - cost if wrong: two wrappers of one function count as one, and more pairs are missed.
- Ruling: A callable without code, such as a built-in function or an object with `__call__`, is told apart by its type only - cost if wrong: missed races between such tasks.
- Ruling: Code of any module outside the standard library that asks for its thread orders the task, also a library that logs the thread - cost if wrong: missed races in tasks that log with such a library.
- Ruling: A task in a pool that takes from any `list` or `deque` with `pop` or `popleft` is ordered, also from one that it made itself, as TSK-13 is worded - cost if wrong: missed races in tasks that use a list as a stack.
- Ruling: The 2 times bound of TSK-09 is measured, not tested: a test of a time is flaky. The tests hold the two things that keep the cost down - cost if wrong: a slow-down goes unnoticed until the next measurement.

## Open

- **What a module imported before frayed can't be given:** a `threading.local()` object made during its import, and one of the four that is kept somewhere else than in a global of the module. A task that reaches the worker's own data that way can be reported. The summary names the module if a pool started a worker and there is a report. As for locks, it does not look into lists, dicts or objects.
- **Not run here:** CPython's `test_threading`, `test_queue` and `test_concurrent_futures`, and the real projects. They need the virtual machine.
- `multiprocessing.pool.ThreadPool` is ticket 6.
- **From the review, not changed:** with 150 pools open in one test, clocks and histories are about 3 times as long as on the base, and a pool takes 8.5 ms instead of 3 to 4.6 ms. On a build with the GIL, two quick racy tasks of `asyncio.to_thread` are often missed, because the first has ended before `asyncio` adds its callback.
- **From the last look, not changed:** the two hangs on builds without the GIL that it describes belong to ticket 1.10 (orchestrator). A tool that has put its own `get_ident` or `local` into `threading` before frayed starts gets frayed's stand-in over it, so the tool's version no longer runs, as with `threading.Lock`.
- **For ticket 3.8:** the patch of `trial/own-lists` knows lists and deques that a call makes, not sets, which now order a task too.

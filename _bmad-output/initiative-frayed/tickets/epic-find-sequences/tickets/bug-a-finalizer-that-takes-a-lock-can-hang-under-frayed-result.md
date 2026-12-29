---
title: "A finalizer that takes a lock can hang under frayed"
ticket: 10
status: built
baseline_revision: "587679a95cb9337069cbdc52bf720d28c67f5a1e1f1049afe899556d7f88e7a0"
interactive: false
review: "low"
---

Branch `pr/finalizers`, on top of `combined` at `5840be5`. How it works and why is in [the design](design-finalizer-locks.md). Everything below was run on `c54ddd5`. Later commits make three tests independent of timing and fix one more fault (S1, under Review).

**The hang of the ticket is gone.** Its pool finishes 30 runs of 30 on 3.14.10t and on 3.14.1 with the GIL, and hung 12 of 12 before. BUG-04, 05, 12 and 14 are met. BUG-01, 02, 03, 06 and 08, INV-1 and INV-5 are met in part. **BUG-13 is missed in two cases.**

**Met only in part.** The orchestrator accepted the first three on 2026-12-29, see the ticket's notes. The last one is in ticket 12:

- BUG-13: a lock used as a signal takes 3.4 times the memory of plain Python on 3.14t, where "about three times" was asked. A program that sets a collector threshold of 20,000 itself takes up to 4.7 times.
- BUG-03: a finalizer that CPython starts on a line of the program, not in frayed's code, is not named, and its run hangs without a word.
- BUG-08: on free-threaded Python, a warning of an object that a pool worker kept counts for a later test, as before the ticket.
- INV-5: the tracked locks call `collector.py` unguarded. With a fault injected there, the test failed with it, and nothing said that the analysis is incomplete. No such fault is known.

## Verification & AC Proof

`pytest -n 4` on macOS: 1,383 passed and 2 skipped on 3.14.10t and on 3.14.1, and 1,387 passed on 3.15.2 free-threaded and with the GIL. `ruff format --check`, `ruff check`, `mypy` and the strict docs build are clean.

Real projects, run by the orchestrator in the VM on the final source (Jinja, toolz, most of Trio, CPython's tests of `queue`, `threading` and futures on 3.14.11 free-threaded, the first two of CPython's also with the GIL; 2,677 test runs): no test differs, and none reaches the limit. Four false alarms remain in Trio's thread tests (ticket 3.5). On `f6e1c35`, no test kept more than 43 objects at its end.

Tests are in `tests/scenarios/test_collector.py` and `tests/test_core.py`. Programs named by one word are those of the reviews and of the design, outside the repository.

| ID | Implementation | Executed Test / Command | Observed Result |
| --- | --- | --- | --- |
| BUG-01 No deadlock | `collector.py`: the threshold goes up at the first tracked lock; `sync/locks.py` | `test_a_collection_does_not_run_a_finalizer_under_the_lock_that_it_needs`, `test_the_valve_stays_shut_while_the_thread_has_a_lock`; the ticket's pool; `libdel`, `refcallback`, `finalize`, `generator`, `prio`, `ownput` | **In part.** All of these finish, 12 runs of 12 or more. A `Semaphore` used as a lock does not hold the collector back (`semcycle2`: 6 of 6 hang on 3.14t, none without frayed), and at the limit it starts under the lock |
| BUG-02 Same moment | Nothing moves a finalizer of the last reference | `test_a_replaced_value_is_finalized_in_the_write`; `moment`, and a probe | **In part.** An object with weak-reference support is finalized as without frayed. A `__slots__` object, or what a dict holds, waits for the end of its test, as in the released alpha. Decided in the ticket on 2026-12-29 |
| BUG-03 Visible | `collector.py`, `_wait` | `test_a_finalizer_inside_frayed_that_waits_for_a_lock_is_named`, `test_a_finalizer_that_interrupted_frayed_is_told_from_the_program`; `brc`, `runson` | **In part.** Named in all hung runs of `brc` on 3.14t and 3.15t, and in 4 of 6 of `runson` on 3.14t. The other 2 were not named: in such a run that I looked at, the finalizer had started on a line of the program. Only for `Lock` and `RLock` |
| BUG-06 End of a test | `core/python.py`: `end_test`, `on_given_back`, `_drop_stale`; `collector.test_ended` | `test_a_test_end_frees_nothing_while_a_lock_is_taken`, `test_what_a_thread_kept_for_an_ended_test_goes_as_it_gives_something_back`, `test_a_thread_that_goes_on_as_a_test_ends_finalizes_nothing_in_its_event`; `poolworker`, `idleworker`, `tokenworker`, `condpool`, `sempool`, `takeover` | **In part.** Those six programs pass. On free-threaded Python, `runson` hangs, and `heldnext` and `leftlock` make a test wait until its own timeout; the guide names all three kinds |
| BUG-08 Warnings of the right test | `session.py`: pytest collects unraisable errors again after the end of a test | `test_a_warning_of_a_kept_object_counts_for_the_test_that_made_it`, `test_what_a_teardown_raises_is_not_replaced_by_a_warning_of_a_kept_object`; a probe with a pool worker | **In part.** With the GIL, the warning counts for the test that made the object. On free-threaded Python, not for what a thread that runs on has kept |
| BUG-12 Dead objects | `core/python.py`: `_look_at`, `_size`, the limits of `_keep_alive`; the line in `session.py` | `test_dropped_objects_are_limited_in_number`, `test_dropped_objects_are_limited_in_size`, `test_what_waits_for_the_end_of_a_test_is_limited_in_size`, `test_above_the_limit_new_objects_are_not_kept_until_the_test_ends`, `test_xdist_workers_say_that_not_everything_was_tracked` | **Met**, numbers below. The 256 MB are an estimate that doesn't look into objects: 1 MB inside an object in each of 3,000 dicts takes 551 MB (alpha: 830 to 920) |
| BUG-13 Limited pause | `collector.py`: the valve, and a start of its own at 1.5 times the valve | `test_a_lock_that_is_held_all_along_does_not_stop_the_collector`; `signal`, `pile-held`, `payload` | **Missed in two cases**, numbers below. The test checks that the collector runs, not the factor |
| BUG-14 Large heaps | `collector.py`: `SHARE`, `FULL_SHARE` | `test_a_large_heap_makes_the_collections_rarer`; `heap` | **Met:** 1.0 to 1.2 times, numbers below |
| BUG-04 Regression tests | the tests above | For each of BUG-01, 03, 06, 08, 12, 13 and 14, a copy of the source with its fix taken out | **Met.** The tests fail there on both 3.14 builds, but that of BUG-14 asserts nothing with the GIL. The test of the 3,000 dicts passes with either the freeing of plain data or the limits alone; the code before the ticket takes 2,964 MB there. BUG-02 has no fix to take out |
| BUG-05 Nothing lost | — | the whole suite, with all scenarios and traces | **Met.** No verdict changed. One trace and new tests; the stress test of `test_detector.py` arms its timer differently; tests of the core follow the new freeing, three under new names |
| INV-1 Same behavior | all of the above | the suite, the real projects, the programs | **In part.** The hangs under "A few hangs are left" in the guide. On free-threaded Python, objects can also outlive their test, which is more than INV-1 allows |
| INV-5 Own faults | `runtime.given_back` and the end of a test record faults | `test_a_give_back_without_stack_left_is_no_fault`, `tests/test_foreign_exceptions.py` | **In part.** See `collector.py` above |

### Measured

Peak memory or time of one run, on a Mac with 12 cores. "Alpha" is `v0.1.0-alpha.1`.

| | 3.14.10t | 3.14.1 with the GIL |
| --- | --- | --- |
| Ticket's pool, 40 tests of 600 objects: runs that hang | 0 of 30; before 12 of 12, alpha 0 of 12 | 0 of 30; before 12 of 12, alpha 12 of 12 |
| 5,000 dicts with an open file each, `ulimit -n 1024`; no lock, the test's, another thread's | pass, and the summary names the limit | the same |
| 3,000 dicts of 1 MB, no lock or the test's: frayed / alpha / without frayed | 158 / 795–867 / 49 MB | 152 / 905–916 / 41 MB |
| the same, another thread holding a lock | 159 / 404–410 / 49 MB | 152 / 512–535 / 41 MB |
| **BUG-13**, lock as a signal: frayed / without | 244 / 71 MB, **3.4 times** | 62 / 50 MB, 1.2 times |
| one lock held all along | 1.2 times | 1.7 times |
| cycles with 100 B to 100 kB each, lock held or brief | at most 1.1 times | at most 1.5 times |
| the same, the program's threshold at 20,000 | **2.2 to 3.0 times** | **3.4 to 4.7 times** |
| **BUG-14**, 1,000,000 live lists: with / without the pause, median of 12 | 0.17 / 0.17 s | 0.25 / 0.23 s |
| the same, ten times as long, median of 3 | 1.64 / 1.50 s | 2.97 / 2.52 s |

"Without the pause" is the same source with the threshold left alone. Plain Python takes 0.05 and 0.09 s for the shorter run.

## Review

Three independent reviews; reports and programs are kept by the orchestrator. The first found six correct programs that failed, so only plain data is freed during a test. The second led to `on_given_back`, the one place where a thread lets go of old objects. The last found an `RLock` that, taken again, kept everything, and a hang as a test ends with the GIL (`a057d9e`). That commit differs from the proposed patch in two places: whether an `RLock` is taken anew is asked of the lock, not of the record, which a signal can leave stale; and `stale_bytes` is read after the objects are set aside.

**S1**, from a later review of ticket 3.5 on top of this branch: a plugin that holds its own lock around each test made every test look as if it left a lock taken, so what tests dropped stayed until the end of the run, and nothing said so. 60 tests that each drop an open file ended with 67 files open. Fixed with `begin_test`: what the thread that runs a test holds as the test begins counts as taken before it, and what another thread holds then does not. Now 7 files are open. The suite has 1,387 passed and 2 skipped on both 3.14 builds, and 1,391 passed on both 3.15 builds.

## Open

**Ticket 11 (BUG-07).** `gcown` is correct and still reported, in 3 of 3 runs on each build. `lost-update`, a real one, is reported in 12 of 12.

**Ticket 12:**

- `with q.mutex` is slow on free-threaded Python: 2.9 ms each on 3.15t and 17 µs on 3.14t with three busy threads (one run each).
- `childdrop`, the rare hang in a forked child (not run again).
- `leftlock`; `crowd`; the size of uneven dicts; a worker that gives back one thing and holds another.
- Three rules that no test notices, the comparison of types in `sync/queues.py`, and `gc.freeze` under load.

**Left by the fix for S1,** as before it: with such a plugin, what a test keeps for a lock that it really left stays until the run ends, also after the lock is let go of. And the tests of a run inside a run keep what they drop while the run around it holds any lock, such a plugin's too.

**Only in the guide and the design:** the finalizer that free-threaded CPython hands to the maker of an object (`brc` on 3.15t, `runson`, and `busyend`, a mix of ordinary workers, in 7 of 40 runs on 3.15t and in none of 40 without frayed), the `Semaphore` used as a lock, a test that waits for a worker while it holds what an old finalizer needs (`heldnext`), and a fork while threads start and end.

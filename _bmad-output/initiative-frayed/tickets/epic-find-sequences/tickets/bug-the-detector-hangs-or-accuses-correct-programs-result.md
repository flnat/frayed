---
title: "The detector hangs or accuses correct programs"
ticket: 4
status: built
interactive: false
review: "low"
baseline_revision: "802ef209c6d28c53418e40b1c5537fa455d9fecf4bc644fa05435413822741fe"
---

# Result

The core now takes no lock of its own. It frees the objects that it kept when a test ends or the session stops. A sequence starts only from a read of the same call, and a read that is not tracked ends that start. Findings F1, F13, F14, F19 and D1 to D5 are fixed, each with a test that failed first.

An independent review of `b12e25d` found 16 things (2026-12-28). 1, 2, 3 (A and B), 4 (first way), 6, 9, 10, 12, 13, 14, 15 and 16 are fixed on top of it. See "Findings of the review".

A second look at `b12e25d..2f7d01b` found five more things. All are fixed in `bcd347e`. See "Findings of the second look".

Not met, or open:

- **Finding 5 is worse than on main.** A test that drops thousands of `dict`s that hold open files fails with "Too many open files". Main passes it. Decision of the coordinator: not in this ticket, but solved before the next release, as the first part of ticket 1.9.
- **BUG-01** is not met for a finalizer that takes a `threading.Lock` in three cases: a collection starts it, a thread that outlives a test drops the object (review 7), or a test end waits for a lock of another thread (review 8). Ticket 1.10.
- **BUG-03** is not met where one call took the other branch (review 4, second way). Ticket 1.7.

"Released core" below is `src/` at the baseline revision, which is also `main`.

## Verification & AC Proof

Paths without a directory are in `src/frayed/core/python.py`. "Core test" is `tests/test_core.py`. "Scenario" is `tests/scenarios/test_detector.py`, which runs `pytest --frayed` in a subprocess with a time limit of 60 s.

| ID | Implementation | Executed Test / Command | Observed Result |
| --- | --- | --- | --- |
| BUG-01 | no lock in the core (`:11`); `_free` (`:574`) runs only from `end_test` (`:479`), which `close` (`:521`) also calls | Scenarios `test_finalizer_needs_a_lock_that_is_held_while_frayed_cleans_up`, `..._by_a_thread_that_waits`, `..._of_a_collection_takes_a_lock_that_is_in_use` | **Not met in three cases**, ticket 1.10, see above. All three scenarios pass. The third hung on the released core in 20 of 20 runs and passed on the new core in 200 of 200 |
| BUG-02 | no mutex in the core; `_Clocks.later` and `dict.setdefault` replace them | Same scenarios; the reviewer program `cleanfin.py` | No finalizer ran under a mutex of the core. The released core ran 17,312 finalizers with a shard mutex locked, the new core 0. Two mutexes outside the core remain, see "Seen, not fixed" |
| BUG-03 | `_sequence` (`:709`), `_call` (`:876`), `on_untracked_read` (`:369`), `runtime.py` | Scenario `test_a_read_of_an_earlier_call_starts_no_sequence` (linked list, attribute of another object, check of another key), 30 runs each | Nothing reported. All reported on the released core. A read of an earlier call also counted when this call's read was not tracked (review 4, fixed). It still counts when this call took the other branch (ticket 1.7) |
| BUG-04 | `_Test` (`:280`) swapped in one store; `_Channel.add` (`:194`) keeps a newer generation | Scenario `test_threads_that_outlive_a_test_race_with_nothing_before_it`; core tests `..._outlives_a_test_meets_nothing_of_it`, `test_a_test_can_end_at_any_point_of_a_hand_off`, `test_a_race_of_an_ended_test_is_not_reported_later` | Pass at every instruction of the core. The scenario gave 67 errors on the released core |
| BUG-05 | `on_acquire` to `on_receive` (`:406`) also run while the thread is in the core; `_learn` (`:297`) | Core tests `test_what_a_finalizer_gives_back_inside_the_core_is_handed_over`, `test_what_a_finalizer_learns_inside_the_core_is_kept` | Pass at every delivery point |
| BUG-06 | no mutex in the core; `busy` set inside `try`; `__del__` (`:132`) accepts a half-built thread | Core test `test_an_exception_can_interrupt_the_core_anywhere`; scenario `test_timeout_in_the_middle_of_tracked_code_does_not_hang`; pytest-timeout with the signal method, 60 slow tests | Pass. With pytest-timeout the released core stopped after 31 tests; the new core ran all 61 (60 timed out, 1 passed) in 6 s |
| BUG-07 | `take_races` (`:471`) and `end_test` take no lock | Core test `test_a_handler_can_use_tracked_objects_while_a_test_ends`; reviewer program `selfdead.py` | Pass; 362,069 test ends under 14,456 signals without a deadlock |
| BUG-08 | `_races_of` (`:790`): `ALL_ITEMS` meets only locations of items | Scenario `test_clearing_a_dict_writes_none_of_its_attributes`; trace `clear-leaves-an-attribute-alone` | Pass; reported on the released core |
| BUG-09 | `_was_helper` (`:890`), `_Thread.born`, `Started` | Scenario `test_a_helper_thread_that_is_joined_inside_a_sequence`, joined and not joined, 30 runs each; `test_an_update_of_a_joined_helper_that_is_overwritten_is_not_reported`; traces `helper-started-and-joined`, `helper-not-joined`, `worker-that-ran-before-the-read` | Joined: quiet. Not joined: reported 30 of 30. The released core reports the joined helper. Since the review only a thread that the reader started, or one that such a thread started, counts as a helper |
| BUG-10 | the tests in this table | The new tests against the released core, on `61112bf` | 26 fail and 99 pass: F1 4, F13 4, F14 3, F19 2, D1 2, D2 1, D3 1, D4 1, D5 2, and 6 tests of the new rules for freeing and ending a test. Three of the 26 prove nothing about a finding, because they need a core without locks or read a name the released core lacks: `..._race_of_an_ended_test_is_not_reported_later` and `..._hands_on_what_it_read_as_its_test_ended` time out, and `..._in_an_event_while_a_test_ends_holds_no_kept_object` raises `AttributeError`. Every finding has another test that fails for its own reason |
| BUG-11 | | All 35 earlier traces and all earlier scenarios, on four builds | Pass. Their events and verdicts are unchanged. The review asked for the step in `races`, so that line now names it; `split-lock` finds its race at two steps |
| BUG-12 | | Reviewer program for F19 (pools), released core | It does **not** show the false report: 30 of 30 runs passed on both cores, no ordering event was dropped. The lost hand-off does happen at the core: the core test for BUG-05 fails on the released core. So F19 is fixed |
| BUG-13 | `tests/traces/`, replay in the core test | `test_trace` | 98 traces pass (35 earlier, 47 from the detector review, 16 new). The replay compares kind, owner, key, split lock and the step that finds each race. A step can name the call, and a key can be an attribute |
| INV-1 | objects are only freed later; `close` frees what waits when the session stops | Existing `test_program_behaves_the_same`; program that counts finalizers | Same values, order and errors. A test that expects a finalizer to have run can now fail (10,000 handles left open in the reviewer program `e2e_fin`, which hung on the released core). The guide says so. **Not met** by review 5: a program that passes without frayed fails with "Too many open files" |
| INV-4 | an access that arrives while its thread is in the core is dropped; a read of another call starts nothing, also when this call's read was not tracked | Scenarios and traces for BUG-03 | Misses, no guesses |
| INV-5 | unchanged | Existing `test_own_fault_does_not_change_results` | Pass |

High risk check from the ticket: scenario `test_many_threads_finalizers_and_collections_under_stress` (8 threads, 250 rounds, 6 tests, finalizers, forced collections, helper threads, `clear`, a repeating signal, a thread that outlives tests). It failed on the released core. New core: see "Checks on the final head".

Condition for the core without locks: `test_two_threads_at_the_same_moment_find_their_race` puts two threads on the same location at the same moment 9,000 times. All 9,000 report. With the order "compare, then record" it missed 539, 1,032 and 759 of 9,000 in three runs.

## Findings of the review

The review is in the chat scratch folder of the coordinator (`reviews/1.4.md`), with its programs. Findings 1 to 4, 6, 9, 10, 12 and 13 each have a test here that fails on `b12e25d`. Not every test in the table does: some are the correct or racy neighbour of one that fails, or show a finding a second way, and the tests of finding 14 notice rules that were already right there when those are broken. "Core" tests are in `tests/test_core.py`, the others in `tests/scenarios/test_detector.py`.

| # | What changed | Test |
| --- | --- | --- |
| 1 | `_free` pops only what waits when it starts | `test_a_test_ends_while_a_service_keeps_dropping_objects`, core `test_a_test_ends_though_threads_that_outlive_it_keep_adding_to_what_waits` |
| 2 | Empty tables do not wait. Only a lock taken during the test that ends postpones freeing, and only of what that test kept | `test_a_lock_that_is_left_held_does_not_end_the_tracking_of_dicts`, `..._a_fixture_that_keeps_a_lock_held_...`, core `test_what_waits_for_a_held_lock_does_not_hold_up_later_tests` |
| 3 A, B | A helper is a thread that the reader started after the read, or that such a thread started (`Started`) | `test_an_update_by_a_thread_that_the_reader_did_not_start_is_reported`, 4 traces |
| 4, first way | `runtime.py` reports a read that it does not track, and the core drops what an earlier call read there (`on_untracked_read`) | `test_an_untracked_read_ends_what_an_earlier_call_read`, 3 traces |
| 6 | A lock that another thread released counts from depth 0 when it is taken again | core `test_a_lock_that_is_taken_again_after_its_use_as_a_signal_is_held`, `test_a_lock_that_was_used_as_a_signal_counts_as_held`, 2 traces |
| 9 | `held` is rebuilt in a function of its own (`_without`) | the sweep `test_an_exception_can_interrupt_the_core_anywhere`, which now also raises at a backward jump |
| 10 | `Session.stop` calls `Core.close`, which frees what waits. What a held lock guards is kept until the process ends | `test_finalizers_can_still_work_when_the_session_is_cut_short`, `test_a_session_ends_though_a_lock_is_never_released`, core `test_closing_the_core_frees_what_still_waits`, `test_what_a_held_lock_guards_is_never_freed_once_the_core_is_closed` |
| 12 | Only keys that keep an object alive count. A weak key is marked as one (`events.Weak`) | `test_dead_dicts_with_objects_for_keys_do_not_end_the_tracking`, core `test_a_key_that_frayed_keeps_alive_is_not_freed_inside_an_event` |
| 13 | Threads that find a left-over entry agree on one successor (`_Owner.later`) | core `test_two_threads_that_find_a_left_over_entry_find_their_race` (every instruction), `test_a_left_over_entry_says_nothing_about_a_new_object` |
| 14 | A test for each of the six rules and for `busy` | 5 core tests, traces `clear-leaves-an-attribute-alone` and `helper-that-only-checked`. All six rules and the two checks of `busy`, broken one at a time, are noticed (9 broken copies, because the rule for `clear` breaks in two ways) |
| 15 | A trace names the step of each race, can give a step a call, can use attribute keys and can record an untracked read | `test_trace`. A core without the rule for "same call", one that tells each race late and one that mixes up items and attributes now fail |
| 16 | AD-9, AD-11, the contract index, the docstrings of the core and the comment in `session.py` | |

Not fixed, by decision of the coordinator:

- **3 C.** A job that another thread gives to a pool which starts its thread inside a sequence is taken for work of the reader: missed. The guide says so. Ticket 3.4 looks at it again.
- **4, second way.** `if from_parent: n = parent.n` and `else: n = node.n`: the read of an earlier call that took the other branch still starts a sequence. Ticket 1.7.
- **5.** Dead `dict`s wait for the end of their test. Those that hold open files exhaust them: `OSError: Too many open files` with `ulimit -n 1024`, where main passes. Memory is below. Must be solved before the next release, first part of ticket 1.9.
- **7, 8, 11, and the `ResourceWarning` that fails the next test.** Ticket 1.10. The guide names 7, 8 and 11 until then. Checked on the final head: 7 hangs on 3.14t and 3.15t, and passes on 3.14 with the GIL, where main reports an error. 8 hangs on all three, as on main. 11 reports its false alarm, as on main.
- **A nested call at the same line, and `end_test` emptying the reads of a thread that has begun the new test.** Ticket 1.7. The fix for 4 did not need the `_Read` in `latest`, so it is not there.

## Findings of the second look

The report is `reviews/1.4-second.md`, its programs are in `reviews/1.4-programs/second/`.

| # | What changed | Test |
| --- | --- | --- |
| 1 | A lock that no longer exists postpones nothing. Its channel keeps a weak reference to it (`new_channel`, `_holds_a_lock` `:915`) | `test_only_a_lock_that_still_exists_holds_back_what_a_test_dropped`, gone and still there |
| 2 | Only the event of a start says who started a thread (`on_receive(..., start=True)`), whatever the thread did before. The three rules about a first read, write or send are gone. A trace writes `start` | `test_what_a_helper_does_before_its_start_is_seen_does_not_count_against_it`, joined and not joined, 30 runs each; traces `helper-that-worked-before-its-start` and `thread-that-received-but-was-not-started-there` |
| 3 | `method()` tells the core about a read that it does not track only for `get` | core `test_only_get_is_told_as_a_read_that_is_not_tracked` |
| 4 | Without `ctypes`, a line on stderr says that the exit can hang. The hang itself stays | core `test_a_missing_ctypes_is_told_on_stderr`, missing and there |
| 5 | A test for each of the three rules. The case "a property that raises" and the `finally` in `Place.value` that it was for are removed | `test_a_read_of_an_object_that_is_not_kept_ends_an_earlier_read`; `test_the_keys_of_a_dead_object_wait_while_a_lock_is_left_held`, for two rules |

The tests of 1 to 4 that show the fault fail on `2f7d01b`; the case next to each passes there. The tests of 5 pass on `2f7d01b`, because the rules were right. Each fails on a copy of the code with its rule removed: a false alarm for the first, a hang for the other two.

The programs of the second look, on 3.14.10 free-threaded and 3.14.1 with the GIL, `gcstart` also on 3.15.2, and the last three only free-threaded:

| Program | `2f7d01b` | `bcd347e` |
| --- | --- | --- |
| `heldfiles`, `ulimit -n 1024` | 20 of 40 failed, "Too many open files" | 40 passed |
| `deadlock`, 40 tests with 50 `dict`s of 1 MB | 1,989 to 1,993 MB, none of 2,000 finalizers ran | 93 to 98 MB, all ran |
| `gcstart`, correct tests reported, with the GIL | 2 of 20 on 3.14.1, 12 of 20 on 3.15.2; 20 of 20 on both with a collection every 60 objects | 0 of 20 in each case |
| `noctypes` | hangs, says nothing | hangs, says so |
| `limitread`, `keyheld`, `untracked`, `close`, `forked`, `helpers`, `chain.py`, `two.py`, `nested.py` | as the review describes | the same |

`cost.py`, ns per step of its loop, fastest of 15:

| One step | `main` | `2f7d01b` | `bcd347e` |
| --- | --- | --- | --- |
| `append` and `pop` of a `list` | 84 to 86 | 314 to 332 | 101 to 102 |
| `set.update` | 85 to 87 | 316 to 333 | 102 |
| `deque.clear` | 76 to 78 | 304 to 324 | 93 to 94 |

## Checks on the final head

macOS, load average 4 to 10. The last commit that changes what the code does is `bcd347e`. The commit of this file changes documents only.

| Check | Result |
| --- | --- |
| `ruff format --check`, `ruff check`, `mypy`, docs build | Pass |
| `uv run pytest -n 4`, 3.14.10 free-threaded | 347 passed |
| the same, 3.14.1 with the GIL | 347 passed |
| the same, 3.15.2 with the GIL | 347 passed |
| the same, 3.15.2 free-threaded | 347 passed |
| built wheel, `scripts/test_package.sh 3.14t` | 347 passed |
| `tests/scenarios/test_detector.py`, 30 rounds, 3.14.10 free-threaded | 0 rounds failed |
| the stress scenario, 30 rounds, 3.15.2 free-threaded | 0 rounds failed |

The programs of the first review, on 3.14.10 free-threaded, 3.14.1 with the GIL and 3.15.2 free-threaded, run again on `bcd347e` except for the fuzz runs against older cores:

| Program | Result |
| --- | --- |
| `stress`, 90 s with and without churn, each build | No missed race and no false report in about 1.1 million rounds |
| `outlive` | 4,000 passed |
| `fuzz`, 90 s each: against the released core, 2.5 million traces | 452 differ. All leave out a race with a helper |
| `fuzz` against `b12e25d`, 2.5 million traces | 3 differ. All report a race that the wider helper rule hid |
| `fuzz` against `2f7d01b`, 5 million traces | None differs, when a thread gets `start` where `2f7d01b` took it as started |
| `conc-sig.py`, 90 s each build | No race lost and no thread left busy, in about 780,000 interrupted rounds. `b12e25d` lost races after an interrupted `release` (review 9) |
| `conc-stale.py`, `stale_entry2.py` | No race missed (review 13). `b12e25d`, 3.14t: missed 2,430 of 211,600 rounds, and 6 of 300 |
| the programs of findings 1 to 4, 6, 9, 10 and 12 | As expected after the fixes. `helper` (3 C) and `flow-stale_branch` (4, second way) stay, by decision |

Not run: Linux and Windows. No test or source of another project was run.

## Speed per tracked `+=`

Fastest of 8 alternating runs, free-threaded 3.14.10, load average 4 to 7. Measured on `dcda7ae`. Measured again for `bcd347e` against `2f7d01b` (load 5 to 10): one thread 2,046 and 2,140 ns, four with own objects 1,215 and 1,234 ns, four with a locked counter 7,846 and 7,897 ns.

| Case | Without frayed | Released core | `b12e25d` | Final head | Final head against released |
| --- | --- | --- | --- | --- | --- |
| 1 thread | 14 ns | 1,644 ns | 2,089 ns | 2,101 ns | +28 % |
| 4 threads, own objects | 5 ns | 975 ns | 1,227 ns | 1,247 ns | +28 % |
| 4 threads, one locked counter | 72 ns | 7,020 ns | 8,024 ns | 8,089 ns | +15 % |

The fixes of the review cost at most 2 %. The core reads the frame of the caller, for F13. When this was measured for `b12e25d`, one thread took 2,278 ns instead of 2,849 ns without that read. The rest of the difference to the released core was not examined. For ticket 1.9.

## Memory

A test that drops many `dict`s that hold large values keeps them until it ends. Peak of one test on free-threaded 3.14.10, with content that does not compress. Each case reads and writes back one value of each `dict`:

| `dict`s in one test | Without frayed | Released core | `b12e25d` | Final head |
| --- | --- | --- | --- | --- |
| 3,000 of 1 MB | 52 MB | 882 to 915 MB | 3,107 MB | 3,107 MB |
| 10,000 of 100 kB | 50 MB | 152 to 157 MB | 1,204 MB | 1,204 to 1,205 MB |

The 1,725 MB that this file gave before was too low, because its content compressed. At most about 12,000 `dict`s wait; the limit counts objects, not bytes and not open files. So the bound is about 12,000 times the size of one `dict`. This makes finding C26 of the detector review worse. It is finding 5 of the review of this ticket, and the first part of ticket 1.9.

No finding among C19 to C26 and C29 is solved by this work, except that C29 (`busy` is tested by nothing) is now closed.

## BUG-01: the case that stays

A finalizer takes a `threading.Lock`. A garbage collection can start at any allocation, also at one of frayed, while the thread of the program holds that lock. The finalizer then runs in that thread and waits for itself. Every stuck stack that was examined ended in `acquire`, under `__del__`, under `core/python.py`, under the program's own `with` block.

```python
# app.py
import threading
class Pool:
    def __init__(self):
        self.lock = threading.Lock()
        self.used = 0
        self.made = 0
class Connection:
    def __init__(self, pool):
        self.pool = pool
        self.me = self  # a cycle, so the garbage collector frees it
    def __del__(self):
        with self.pool.lock:
            self.pool.used -= 1
def churn(pool):
    for _ in range(60000):
        Connection(pool)
        pool.made += 1
def use(pool):
    for _ in range(60000):
        with pool.lock:
            pool.used += 1

# test_app.py
import threading
import app

def test_pool():
    pool = app.Pool()
    threads = [threading.Thread(target=f, args=(pool,)) for f in (app.churn, app.use)]
    for t in threads: t.start()
    for t in threads: t.join()
```

Runs that hung, free-threaded 3.14.10, load average 27 to 34:

| Build of this program | Without frayed | Released core | New core |
| --- | --- | --- | --- |
| This ticket | 0 of 100 | 18 of 20 | 14 of 300 |

All 14 stuck runs on the new core are a thread that waits for its own lock (`use`, at `pool.used += 1`), with the main thread in `join`. The released core hangs for another reason, F1: `use` holds `pool.lock` and waits for a shard mutex, whose holder runs `__del__` and waits for `pool.lock`. The numbers first given to the coordinator (10 of 10, 3 of 60, 0 of 10) came from two variants of this program, which differ in whether `churn` counts with a tracked write.

The coordinator measured a commit of this ticket (`f252c57` before the rebase) with a pool of 3 threads, `__del__` with a plain `Lock`, the locked line `self.out += 1`, and the default collection settings:

| Program | 3.14.10 free-threaded | 3.14.1 with the GIL | Without frayed |
| --- | --- | --- | --- |
| 40 tests with 600 objects each | 12 of 12 hang | 12 of 12 hang | 0 of 12 on each |
| 1 test with 90, 900 or 3,000 objects | 0 of 10 each | 0 of 10 each | |
| 1 test with 9,000 objects | 3 of 10 | 0 of 10 | |

In all 24 hangs of the long runs a thread waits for its own lock, and the finalizer started in frayed's code. The 40-test program was run again here on the free-threaded build: 8 of 8 hung with `--frayed`, 0 of 8 without.

So the case is **not rare**. It is more likely the more such objects a test run creates. The guide says so. Ticket 1.10 takes the fix and the message from the tracked lock.

The way proposed for ticket 1.10 (put off a finalizer of an analysed class that a garbage collection starts, seen through `gc.callbacks`, in a thread that holds a tracked lock) can work for `__del__`. It does not cover all of the hazard. A garbage collection also runs weak reference callbacks and `weakref.finalize` functions, which no rewrite of a class reaches, and finalizers of classes that are not analysed. A finalizer that is put off until the test ends can also run in another thread than the collection would have used. An object that a finalizer put off stays alive, and CPython does not call its `__del__` a second time, so frayed has to call it itself.

## The collection scenario

`test_finalizer_of_a_collection_takes_a_lock_that_is_in_use` uses an `RLock` (decision of the coordinator). It tests that a collection that starts in the core meets no mutex of frayed. Released core: 20 of 20 runs hung past 60 s. New core: 200 of 200 passed.

## Mutation checks

Before the review, 40 rules were broken one at a time in a copy of the code, and `tests/test_core.py` and `tests/scenarios/test_detector.py` were run against each copy. 37 were noticed, each by at least one failure that is not a timeout. The reviewer broke 46 and found six more that no test noticed (review 14); those are noticed now. Still not noticed:

- Setting `busy` before the `try` instead of inside it. No instruction in between is one at which CPython runs a signal handler or a collection, so nothing can see the difference.
- In `_start_over`, storing the new generation first. Same reason: no call follows before the other stores.

The third one of the first run, the use of a left-over entry in `_new_entry`, is tested now.

A first run of these checks stopped at the first failure. It counted some rules as noticed that were not: a sweep that timed out on a busy machine, and a scenario that still depended on timing, failed for reasons of their own. Tests were added for the rules concerned. The three sweeps over the end of a test run with 4 shards instead of 64, because the same instructions repeat for every shard.

A replay core that tells each race twice still passes all traces, because a report names a race once.

## Rulings

- Ruling: the core takes no lock (AD-11 changed, accepted by the coordinator). What threads share changes by single operations that CPython documents as atomic without the GIL, and by rebinding one attribute. The list of CPython does not cover rebinding; CPython 3.14 stores the pointer atomically - cost if wrong: a torn read on a later interpreter.
- Ruling: AD-1 and AD-3 now say what D5 and F13 need, AD-9 says when kept objects are dropped and that the marker of `clear` overlaps items only, and AD-11 says when the core frees - cost if wrong: a few sentences.
- Ruling: at most 10,000 things wait for their test to end: kept objects, keys that keep an object alive and tables that are not empty. After that no more are kept (`MAX_WAITING`, `:71`) - cost if wrong: missed races past the limit. Below it, finding 5: memory and open files.
- Ruling: a lock that was taken during a test, is still held at its end and still exists postpones freeing of what that test kept. Later test ends free it once their thread holds no lock. `close` never frees what a held lock guards, and keeps it until the process ends with `ctypes.pythonapi.Py_IncRef` - cost if wrong: an object of a lock that is never released is never finalized. A finalizer that needs a lock which has been held since an earlier test can still deadlock at a later test end.
- Ruling: "same call" is the frame of the first caller outside frayed. A trace names the call of a step, and events without one accept any read - cost if wrong: false alarms where one call's read is taken for another's. Two ways were found (review 4): the untracked read is fixed, the other branch is open. It also costs speed, see above.
- Ruling: of the methods that go through `method()` in `runtime.py`, only the read of `get` can start a sequence, so only `get` is told to the core when it is not tracked - cost if wrong: a method that starts sequences later must be added there, or its reads leave an earlier read standing.
- Ruling: only the event of a start says who started a thread. A thread that frayed did not see start counts as started by nobody, also if the first thing it does is to take work from a queue - cost if wrong: a false alarm for a helper that `_thread` or C code starts.
- Ruling: a helper's write is left out only if the reader started the helper after the read, or a thread so started did, and its write was handed back - cost if wrong: **missed lost updates**. Case 3 C is one.
- Ruling: such a helper counts like a function call, also for a read-modify-write (confirmed by the coordinator). An update that it makes and that is then overwritten is missed: `self.n += load()`, where `load` does `self.n += 1` in such a thread, loses an update, which the released core reports. Limiting the rule to checks would bring back the false alarm for `old = self.n`, helper thread, `self.n = old` - cost if wrong: missed lost updates.
- Ruling: a thread that was there when a test began counts as started by nobody (`born` is empty from `_start_over` on), also if an earlier test's thread started it - cost if wrong: more reports for a pool that lives across tests.
- Ruling: a race that was found and not taken is kept for the next `take_races`. A race that an event of an ended test finds later is dropped - cost if wrong: a missed race at the end of a test.
- Ruling: `runtime.py` and `session.py` were changed, although they belong to another implementer, because 4, 10 and 12 need it - cost if wrong: a merge conflict.
- Ruling: the guide names `queue.SimpleQueue` for finalizers (asked by the coordinator) and adds that frayed does not follow its order yet. Without that sentence the advice leads to a false report: 10 of 10 runs of a pool that hands a connection back through `SimpleQueue` reported its counter, none with `queue.Queue` - cost if wrong: one sentence, to be removed with E03-REQ-07.

## Seen, not fixed

- `runtime.py` (`_faults_mutex`) and `rewrite/sites.py` (`_mutex`) are still mutexes of frayed, taken with `with`. A signal handler that raises just after the acquire can leave one locked (D1). They are used to record a fault and to register sites. These files belong to another implementer.
- A pool that is refilled from `__del__`, where the object is in a `dict`, blocks under frayed, on the released core too. The guide says so.
- On free-threaded CPython a finalizer can run in the thread that made the object, while that thread runs, also when frayed drops the last reference at a test end. A thread that outlives a test can therefore run such a finalizer at any call.
- `queue.SimpleQueue` orders nothing for frayed (E03-REQ-07).
- A signal handler that raises in the first event of a thread, before the thread is listed, leaves its kept objects alive until its next event. Also on `b12e25d` (`conc-sig.py`, about 1 % of the interrupted rounds).

## Review

- Builder: level low, two inline passes.
- Fixed in these passes, or found by the checks, each with a test that failed first: a race found by an event of an ended test was told to the next test; a thread state that a signal cut short raised an ignored `AttributeError`; a thread that was in an event when its test ended could free kept objects itself; two sentences in the guide and AD-11.
- Fixed in the tests: two scenarios depended on timing. 510 runs of the detector scenarios gave 5 failures before the fix. The helper thread of one could run after the write it must precede, and the signal of the other could arrive before its `pytest.raises` block was active.
- Independent: level high, on `b12e25d`, verdict "ready after small fixes". See "Findings of the review". None of its findings was rejected. The second look at the fixes, on `2f7d01b`, found the fixes sound and five small things, see "Findings of the second look".

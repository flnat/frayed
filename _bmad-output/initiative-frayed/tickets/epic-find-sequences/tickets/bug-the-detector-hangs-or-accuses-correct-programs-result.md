---
title: "The detector hangs or accuses correct programs"
ticket: 4
status: built
interactive: false
review: "low"
baseline_revision: "802ef209c6d28c53418e40b1c5537fa455d9fecf4bc644fa05435413822741fe"
---

# Result

The core now takes no lock of its own. It frees the objects that it kept only when a test ends. A sequence starts only from a read of the same call. Findings F1, F13, F14, F19 and D1 to D5 are fixed, each with a test that failed first. BUG-01 is met except for one case: a finalizer that takes a `threading.Lock` (see "BUG-01: the case that stays", ticket 1.10).

"Released core" below is `src/` at the baseline revision.

## Verification & AC Proof

Paths without a directory are in `src/frayed/core/python.py`. "Core test" is `tests/test_core.py`. "Scenario" is `tests/scenarios/test_detector.py`, which runs `pytest --frayed` in a subprocess with a time limit of 60 s.

| ID | Implementation | Executed Test / Command | Observed Result |
| --- | --- | --- | --- |
| BUG-01 | no lock in the core (`:11`); `_free` (`:509`) runs only from `end_test` (`:435`) | Scenarios `test_finalizer_needs_a_lock_that_is_held_while_frayed_cleans_up`, `..._by_a_thread_that_waits`, `..._of_a_collection_takes_a_lock_that_is_in_use` | **Met except for one case**, ticket 1.10. All three pass. The third hung on the released core in 20 of 20 runs and passed on the new core in 200 of 200 |
| BUG-02 | no mutex in the core; `_Clocks.later` and `dict.setdefault` replace them | Same scenarios; the reviewer program `cleanfin.py` | No finalizer ran under a mutex of the core. The released core ran 17,312 finalizers with a shard mutex locked, the new core 0. Two mutexes outside the core remain, see "Seen, not fixed" |
| BUG-03 | `_sequence` (`:637`), `_call` (`:799`) | Scenario `test_a_read_of_an_earlier_call_starts_no_sequence` (linked list, attribute of another object, check of another key), 30 runs each | Nothing reported. All reported on the released core |
| BUG-04 | `_Test` (`:260`) swapped in one store; `_Channel.add` (`:176`) keeps a newer generation | Scenario `test_threads_that_outlive_a_test_race_with_nothing_before_it`; core tests `..._outlives_a_test_meets_nothing_of_it`, `test_a_test_can_end_at_any_point_of_a_hand_off`, `test_a_race_of_an_ended_test_is_not_reported_later` | Pass at every instruction of the core. The scenario gave 67 errors on the released core |
| BUG-05 | `on_acquire` to `on_receive` (`:365`) also run while the thread is in the core; `_learn` (`:277`) | Core tests `test_what_a_finalizer_gives_back_inside_the_core_is_handed_over`, `test_what_a_finalizer_learns_inside_the_core_is_kept` | Pass at every delivery point |
| BUG-06 | no mutex in the core; `busy` set inside `try`; `__del__` (`:119`) accepts a half-built thread | Core test `test_an_exception_can_interrupt_the_core_anywhere`; scenario `test_timeout_in_the_middle_of_tracked_code_does_not_hang`; pytest-timeout with the signal method, 60 slow tests | Pass. With pytest-timeout the released core stopped after 31 tests; the new core ran all 61 (60 timed out, 1 passed) in 6 s |
| BUG-07 | `take_races` (`:427`) and `end_test` take no lock | Core test `test_a_handler_can_use_tracked_objects_while_a_test_ends`; reviewer program `selfdead.py` | Pass; 362,069 test ends under 14,456 signals without a deadlock |
| BUG-08 | `_races_of` (`:713`): `ALL_ITEMS` meets only locations of items | Scenario `test_clearing_a_dict_writes_none_of_its_attributes`; traces | Pass; reported on the released core |
| BUG-09 | `_was_helper` (`:813`), `_Thread.born` | Scenario `test_a_helper_thread_that_is_joined_inside_a_sequence`, joined and not joined, 30 runs each; `test_an_update_of_a_joined_helper_that_is_overwritten_is_not_reported`; traces `helper-started-and-joined`, `helper-not-joined`, `worker-that-ran-before-the-read` | Joined: quiet. Not joined: reported 30 of 30. The released core reports the joined helper |
| BUG-10 | the tests in this table | The new tests against the released core | 26 fail and 99 pass: F1 4, F13 4, F14 3, F19 2, D1 2, D2 1, D3 1, D4 1, D5 2, and 6 tests of the new rules for freeing and ending a test. Three of the 26 prove nothing about a finding, because they need a core without locks or read a name the released core lacks: `..._race_of_an_ended_test_is_not_reported_later` and `..._hands_on_what_it_read_as_its_test_ended` time out, and `..._in_an_event_while_a_test_ends_holds_no_kept_object` raises `AttributeError`. Every finding has another test that fails for its own reason |
| BUG-11 | | All 35 earlier traces and all earlier scenarios, on four builds | Pass, none changed. `git diff --name-status` shows only added traces |
| BUG-12 | | Reviewer program for F19 (pools), released core | It does **not** show the false report: 30 of 30 runs passed on both cores, no ordering event was dropped. The lost hand-off does happen at the core: the core test for BUG-05 fails on the released core. So F19 is fixed |
| BUG-13 | `tests/traces/`, replay in the core test | `test_trace` | 85 traces pass (35 earlier, 47 from the review, 3 new). The replay compares kind, owner, key and split lock at the step that finds each race |
| INV-1 | objects are only freed later | Existing `test_program_behaves_the_same`; program that counts finalizers | Same values, order and errors. A test that expects a finalizer to have run can now fail (10,000 handles left open in the reviewer program `e2e_fin`, which hung on the released core). The guide says so |
| INV-4 | an access that arrives while its thread is in the core is dropped; a read of another call starts nothing | Scenarios and traces for BUG-03 | Misses, no guesses |
| INV-5 | unchanged | Existing `test_own_fault_does_not_change_results` | Pass |

High risk check from the ticket: scenario `test_many_threads_finalizers_and_collections_under_stress` (8 threads, 250 rounds, 6 tests, finalizers, forced collections, helper threads, `clear`, a repeating signal, a thread that outlives tests). It failed on the released core. New core: see "Checks on the final head".

Condition for the core without locks: `test_two_threads_at_the_same_moment_find_their_race` puts two threads on the same location at the same moment 9,000 times. All 9,000 report. With the order "compare, then record" it missed 539, 1,032 and 759 of 9,000 in three runs.

## Checks on the final head

macOS, load average 1 to 13.

| Check | Result |
| --- | --- |
| `ruff format --check`, `ruff check`, `mypy`, docs build | Pass |
| `uv run pytest -n 4`, 3.14.10 free-threaded | 296 passed |
| the same, 3.14.1 with the GIL | 296 passed |
| the same, 3.15.2 with the GIL | 296 passed |
| the same, 3.15.2 free-threaded | 296 passed |
| built wheel, `scripts/test_package.sh 3.14t` | 296 passed |
| `tests/scenarios/test_detector.py`, 30 rounds, 3.14.10 free-threaded | 0 rounds failed |
| the stress scenario, 30 rounds, 3.15.2 free-threaded | 0 rounds failed |

These ran on `1dbbc8a`. The next commit, `61112bf`, adds the two scenarios for the joined helper, moves one assertion in a core test below the behaviour it guards, and adds one sentence to the guide. For it, ruff, mypy, the docs build, and `tests/test_core.py` with `tests/scenarios/test_detector.py` on 3.14t ran again: 127 passed. `tests/test_core.py` with the two new scenarios: 0 of 30 rounds failed.

Not run: Linux and Windows. No test or source of another project was run.

## Speed per tracked `+=`

Fastest of 8 alternating runs, free-threaded 3.14.10, load average 17 to 23.

| Case | Without frayed | Released core | New core |
| --- | --- | --- | --- |
| 1 thread | 23 ns | 2,411 ns | 2,849 ns (+18 %) |
| 4 threads, own objects | 13 ns | 1,458 ns | 2,182 ns (+50 %) |
| 4 threads, one locked counter | 93 ns | 11,047 ns | 11,269 ns (+2 %) |

The new core reads the frame of the caller, for F13. Without that read one thread takes 2,278 ns. The rest of the difference was not examined. For ticket 1.9.

## Memory

A test that drops many `dict`s that hold large values now keeps them until it ends. One thread that reads and writes 3,000 `dict`s of 1 MB, one after the other: peak 875 MB on the released core, 1,725 MB on the new one. At most 10,000 objects wait; the limit counts objects, not bytes. This makes finding C26 of the detector review worse. For ticket 1.9.

No finding among C19 to C26 and C29 is solved by this work.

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

40 rules were broken one at a time in a copy of the code, and `tests/test_core.py` and `tests/scenarios/test_detector.py` were run against each copy. 37 are noticed, each by at least one failure that is not a timeout. Three are not:

- Setting `busy` before the `try` instead of inside it. No instruction in between is one at which CPython runs a signal handler or a collection, so nothing can see the difference.
- In `_start_over`, storing the new generation first. Same reason: no call follows before the other stores.
- In `_new_entry`, using a leftover entry. This check is carried over from the released core, and no test reaches it.

A first run of these checks stopped at the first failure. It counted some rules as noticed that were not: a sweep that timed out on a busy machine, and a scenario that still depended on timing, failed for reasons of their own. Tests were added for the rules concerned. The three sweeps over the end of a test now run with 4 shards instead of 64, because the same instructions repeat for every shard.

## Rulings

- Ruling: the core takes no lock (AD-11 changed, accepted by the coordinator). What threads share changes by single operations that CPython documents as atomic without the GIL, and by rebinding one attribute. The list of CPython does not cover rebinding; CPython 3.14 stores the pointer atomically - cost if wrong: a torn read on a later interpreter.
- Ruling: AD-1 and AD-3 now say what D5 and F13 need, and AD-9 says when kept objects are dropped - cost if wrong: three sentences.
- Ruling: at most 10,000 objects wait for their test to end, after that no more are kept (`MAX_WAITING`, `:62`) - cost if wrong: one constant, and missed races or memory.
- Ruling: `end_test` frees nothing while its own thread holds a tracked lock. A later test end frees it - a finalizer may need that lock - cost if wrong: objects live longer than INV-1 allows, in a test that leaves a lock locked.
- Ruling: "same call" is the frame of the first caller outside frayed. It needs no change in the rewriter or the runtime. Events that no helper of frayed sends, such as a replayed trace, accept any read - cost if wrong: the speed above.
- Ruling: a helper's write is left out only if the helper started after the read and its write was handed back - cost if wrong: more reports.
- Ruling: such a helper counts like a function call, also for a read-modify-write (confirmed by the coordinator). An update that it makes and that is then overwritten is missed: `self.n += load()`, where `load` does `self.n += 1` in such a thread, loses an update, which the released core reports. Limiting the rule to checks would bring back the false alarm for `old = self.n`, helper thread, `self.n = old` - cost if wrong: missed lost updates.
- Ruling: a race that was found and not taken is kept for the next `take_races`. A race that an event of an ended test finds later is dropped - cost if wrong: a missed race at the end of a test.
- Ruling: the guide names `queue.SimpleQueue` for finalizers (asked by the coordinator) and adds that frayed does not follow its order yet. Without that sentence the advice leads to a false report: 10 of 10 runs of a pool that hands a connection back through `SimpleQueue` reported its counter, none with `queue.Queue` - cost if wrong: one sentence, to be removed with E03-REQ-07.

## Seen, not fixed

- `runtime.py` (`_faults_mutex`) and `rewrite/sites.py` (`_mutex`) are still mutexes of frayed, taken with `with`. A signal handler that raises just after the acquire can leave one locked (D1). They are used to record a fault and to register sites. These files belong to another implementer.
- A pool that is refilled from `__del__`, where the object is in a `dict`, blocks under frayed, on the released core too. The guide says so.
- On free-threaded CPython a finalizer can run in the thread that made the object, while that thread runs, also when frayed drops the last reference at a test end. A thread that outlives a test can therefore run such a finalizer at any call.
- `queue.SimpleQueue` orders nothing for frayed (E03-REQ-07).

## Review

- Level: low, two inline passes by the builder. No independent review by the builder.
- Fixed in these passes, or found by the checks, each with a test that failed first: a race found by an event of an ended test was told to the next test; a thread state that a signal cut short raised an ignored `AttributeError`; a thread that was in an event when its test ended could free kept objects itself; two sentences in the guide and AD-11.
- Fixed in the tests: two scenarios depended on timing. 510 runs of the detector scenarios gave 5 failures before the fix. The helper thread of one could run after the write it must precede, and the signal of the other could arrive before its `pytest.raises` block was active.
- Rejected findings: none.
- Open: the case of BUG-01 above (ticket 1.10).

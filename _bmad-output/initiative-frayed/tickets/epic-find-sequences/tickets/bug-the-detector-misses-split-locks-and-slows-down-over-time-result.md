---
title: "The detector misses split locks and slows down over time"
ticket: 9
status: in-progress
interactive: false
review: "none"
baseline_revision: "261a2c336ef894181eaba2de5d4fa22fc7ad9a597f173e75576586b4659635df"
---

# Result

First part of two: the memory findings, BUG-05 to BUG-08, with their share of BUG-09 to BUG-11. BUG-01 to BUG-04 and the notes about speed are not built, so the ticket stays in progress.

BUG-05, BUG-06 and BUG-07 are fixed. BUG-08 is only partly met, as before this work. One race can now be missed that was found before, in a narrow case with a pool initializer (see "Rulings").

## Verification & AC Proof

Paths without a directory are in `src/frayed/core/python.py`. Tests are in `tests/test_core.py` unless a trace in `tests/traces/` is named. "Before" is the baseline revision. Peak memory and times are from 3.14t in a Linux container.

| ID | Implementation | Executed Test / Command | Observed Result |
| --- | --- | --- | --- |
| BUG-05 | `_report` (`:1767`), `_Test.races` | `test_a_race_that_is_found_again_takes_no_more_memory`; 100 threads with 100 racy increments | Passes, fails before. 299 MB and 1.3 s before, 102 MB and 0.5 s now |
| BUG-06 | `_forget_dead_keys` (`:1638`), `_bury` (`:1955`), `_clean_up_reads` (`:1521`), `_WeakIdentity` in `runtime.py` (`:509`) | `test_keys_that_are_gone_are_forgotten`, `..._die_all_at_once_...`, `test_the_key_of_a_new_object_never_hashes_as_that_of_a_dead_one`, `test_clear_still_meets_the_sequences_of_keys_that_are_gone`; 40,000 keys | Pass, all four fail before. 4.9 to 17 s and up to 152 MB before, 0.10 to 0.28 s and 63 MB now |
| BUG-07 | `_go_on_as_one_that_ended` (`:1121`), `_would_excuse` (`:1185`), `_give_back` (`:1162`), `_keep_earlier` (`:1891`) | `test_threads_that_come_one_after_another_hold_nothing_more`; 500, 1,000 and 2,000 threads | Pass, fails before. 75, 108 and 230 MB before, 63, 63 and 64 MB now (57 to 58 MB without frayed) |
| BUG-08 | unchanged | `test_reading_while_there_is_only_one_thread_keeps_few_dicts_alive`; 1,000 dicts of 1 MB; objects in `nonlocal` cells and dicts | **Partly met.** Plain data goes during the test, also before this work: 137 MB, not the 878 MB of C26. An object with a finalizer still lives until its test ends: 200 of 200, before and now |
| BUG-09 | the new tests and traces | The new tests on the baseline; mutation checks | 8 tests fail on the baseline, each for its own finding. Each rule of the new code, broken one at a time, is noticed. The two tests of C29 belong to no finding built here: NOT VERIFIED |
| BUG-10 | | All earlier traces and scenarios on 3.14.1, 3.14t, 3.15.2 and 3.15.2t; random lockstep against the baseline core | Pass. One earlier test expects 1 race where it expected 2: `test_a_race_that_is_not_yet_taken_outlives_its_test`, which is BUG-05. 78,340 random programs with 42 million events: no unexplained difference; those that met the case below were left out |
| BUG-11 | | BUG-08 on the baseline | Its test passes on the baseline, so the plain-data half did not reproduce |
| INV-1 | nothing is freed earlier than before | `tests/test_same_behavior.py`, in the suites above | Pass |
| INV-3 | a takeover needs the hand-off clock, `_go_on_as_one_that_ended` | Lockstep: no report that the baseline core does not make; traces; stress and two-thread programs | No new report |
| INV-4 | | Lockstep | One new miss, below |

Suites: 1659 passed and 2 skipped on 3.14t and 3.14.1, 1663 passed on 3.15.2 and 3.15.2t. `ruff check`, `ruff format --check` and `mypy` are clean.

Costs of single operations on 3.14t: writes under a new identity key are 2 to 5 % slower, which is at the ticket's limit. Nothing else measured is more than 3 % slower, and starting a thread got cheaper.

## Rulings

- Ruling: a race is stored once for each pair of places, split flag and owner name until it is taken - the report names that pair once - if wrong, a report that wants every key would lose all but the first.
- Ruling: a new thread takes over the identity of an ended one, if its hand-off clock knows the end and no helper excuse gets in the way - else clocks grow with every thread - if wrong, races are lost.
- Ruling: a pool worker takes over no identity, and gives back one that it took at its start - its tasks come after all that is under its identity - tests with hundreds of pools keep a clock entry for each worker, about 4 MB for 200 pools of 4.
- Ruling: what an earlier thread left at a site moves to a second key whenever a later thread records there - the later one can replace its own entry with an unlike one - if wrong, only memory.
- Ruling: one miss is accepted, in two cases: a pool initializer that hears of a later thread with an identity which the worker knew from its start, and a finalizer that records in a pool thread before frayed knows it as one - one entry can't say "the later thread only" - a task of that pool then misses a race with the earlier thread. The guide names the first.
- Ruling: keys of value types are never forgotten - an equal key names the same location later - a dict with ever new string keys grows by about 1 KB a key.
- Ruling: the rest of BUG-08 stays - finalizers must not run inside an event (AD-11) - such objects live until their test ends.
- Ruling: a dict's keys are all looked through only if a sample of about 16 of them has a dead one - walking all cost 17 to 20 % on writes under new identity keys - if wrong, only memory.
- Ruling: a weak item key hashes as its weak reference - CPython gives out the same one for an object while it is held - if that changed, one key would have two hashes and its races would be missed; a test would fail.

## Review

Independent review on 2026-12-31, on `c227d42`: no false alarm, five small defects. All are fixed, with 17 traces and 9 tests more:

1. An end that is told twice, as by a pytest run inside a test, gave two running threads one identity. Races between them were missed.
2. Each start of a thread went through all that its starter had read. With 10,000 reads that took up to 4 ms, now 5 to 7 µs (15 µs before the ticket). BUG-07 was not met where the starter reads another item while each thread runs.
3. The look for dead keys took a reference for a moment, so a finalizer could run in the wrong thread, under the program's lock.
4. Dead keys that also hold an object used up what frayed can keep, and later races were missed.
5. Two threads that removed dead keys at once could lose a race with `clear`.

Decided on the reviewer's advice: pool workers take over no identities, which took 4 fields and 42 lines out, and a new thread looks at 16 ended ones instead of 4. With four threads that each start and join others, clocks then have 14 entries instead of about 250. The line numbers and the numbers for pools above are from before the review.

Left for later tickets: a false alarm with a pool initializer that is older than this work, and what is left of BUG-08.

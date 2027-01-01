---
title: "Values reset between a check and their use are reported"
ticket: 9
status: built
interactive: false
review: "none"
baseline_revision: "5ae6b0e36c275cc8e505dd15a3ba069f91f772cde3213a6338af8fadc73f5913"
---

## Verification & AC Proof

Five commits of code on `reset-before-use`: `ca7e139` (E03-REQ-12, can go out alone), `f1a45f6` (the rule in the core, with its traces and model), `7e08327` (rewriter, report, guide), and two that the orchestrator decided after the build: `8e1dae3` (a value that is only looped over) and the commit after `2d5ccff` (copies and views of it, and what needs something in it). R is `tests/scenarios/test_resets.py`, K is `tests/scenarios/test_caches.py`, C is `tests/test_core.py` with `tests/traces/`.

| ID | Implementation | Executed Test | Observed Result |
| --- | --- | --- | --- |
| E03-REQ-10 | `rewrite/sequences.py` `learn`, `read_again`; `core/python.py` `_sequence`, `_can_undo` | R `test_a_reset_is_reported` (attribute, global, `nonlocal`), `test_what_relies_on_a_finding_is_reported`, `test_every_form_of_reset_of_an_attribute`, `..._of_a_variable` | Reported in 30 of 30 runs |
| E03-REQ-10 | the same | R `test_one_lock_on_both_sides_is_quiet`, `test_a_value_read_once_is_quiet`, `test_a_reset_after_a_join_is_quiet` | Silent 30 of 30 |
| E03-REQ-11 | `runtime.py` `_effect_of`, `_effect_of_deletion`; `sequences.py` `ask` | R `test_a_reset_that_leaves_the_finding_true_is_quiet`, `test_what_is_correct_is_quiet`, shutdown, `__init__` and before-start tests | Silent |
| E03-REQ-11 | `_effect_of` | R `test_the_truth_of_a_value_is_told_without_code_of_the_program`, `test_a_value_that_may_be_true_is_no_reset` | Neither `__bool__` nor `__len__` is called |
| E03-REQ-12 | `sequences.py` `_settled`, `looked_later` | K `test_a_later_look_*`, `test_a_skipped_later_look_still_settles_an_earlier_one` | Silent, whichever half comes first; 7 of 9 failed before the change |
| rule | `core/python.py` | C: 26 new traces, and a model of the rule on 5,000 random traces (2,504 races, 178 split-lock) | Pass; cores broken on purpose each fail the model |
| only gone through | `sequences.py` `_gone_through`, `loop_over`; `runtime.py` `_effect_of`; `core/python.py` `_can_undo` | R `test_an_empty_container_is_no_reset_for_a_loop`: 39 forms against `[]` and `{}`: `for`, `async for`, comprehensions, `yield from`, `*`, `**`, `in`, `join`, the eleven builtins, `.items()`, `.keys()`, `.values()`, `.copy()` | Silent 30 of 30 |
| only gone through | the same | R `test_what_can_not_be_looped_over_is_a_reset` (the 39 forms against `None`, `0`, `False`, `del`), `test_a_loop_after_a_check_for_none`, `test_another_read_next_to_a_loop_is_still_reported`, `test_a_loop_over_a_variable` | Reported 30 of 30; `is not None` checks as before |
| needs something | `sequences.py` `_to_be_filled`, `fill` | R `test_an_empty_container_is_a_reset_for_what_needs_something`: `max`, `min`, `next`, an index, `pop`, unpacking, `random.choice`, also around a copy or view (21 forms) | Reported 30 of 30. Two of them, `max(*x)` and `min(v for v in x)`, were silent after `8e1dae3` |

**The reviewer's programs**, on this Mac: 22 pass and 10 fail, the same in 10 of 10 runs, and the same verdicts on the last commit (today's frayed: 24 and 8). Every program of `test_what_a_new_rule_must_leave_alone.py` is quiet. Against today's: the three `test_missed_*` resets and `test_locked_again.py::test_missed` are now reported, `test_locked_again.py::test_noise` is quiet, and `test_first_look_outside` is quiet too (see Open).

**My own probes:** 27 correct programs (locks, hand-offs through queues, conditions, pools and futures, thread data, double-checked and lazy creation, stop flags, asyncio): no report. Computed attributes (property, own descriptor, own `__setattr__`, `cached_property`, `__getattr__`): no reset is reported for them.

**Checks on the last commit:** the whole suite on 3.14t and on 3.14 with the GIL (2060 passed, 2 skipped), and on 3.15 with and without the GIL the files `test_resets.py`, `test_caches.py`, `test_core.py`, `test_same_behavior.py` and `test_docs.py` (850 passed; the whole suite passed there on `7e08327`). `ruff format --check`, `ruff check`, `mypy --strict` and `zensical build --strict` are clean. The core commit was also tested on its own.

## Trials in the VM

Trials, not a score. 5 runs a side; today's frayed is `5ae6b0e`. They ran on `7e08327` and were not repeated. The two later commits can only take a report away from what that tree gives, where the second read only goes through the value and the reset is an empty container.

| Bug | Before the fix, today → new | After the fix, today → new |
| --- | --- | --- |
| `nab-1413` | 0 → 5 of 5 (`records.py` 327, 333, reset at 353) | 0 → 0 |
| `tableau-1871` | 0 → 5 of 5 (`server.py` 297, 300, reset at 231) | 0 → 0 |
| `threadpoolctl-285` | the noise → 5 of 5 also the reset (`threadpoolctl.py` 2033, 2034, reset at 2049) | 2 races → 0 |
| `psycopg-1513`, `cuid2-73`, `plum-316`, `unsloth-7698`, `kedro-5695`, `openfeature-614` | 5 of 5, the same races | 0 → 0 |
| `filelock-745` | 5 of 5, and one race more | 0 → 0 |

The race more on `filelock-745` is real: `_register_context_descriptor` checks `lock_file_fd is not None` (`_api.py:1359`), reads it again (1361), and `_mark_descriptor_released` sets it to `None` (1165). The other races of this entry differ from run to run, with either frayed.

| Suite, on the fixed commit | Reports, today → new | Plain, today, new (pytest's time) |
| --- | --- | --- |
| threadpoolctl (28 passed, 75 skipped) | 1 → 0 | 2.8 s, 2.9 s, 2.9 s |
| nab-provider (3,024) | 0 → 0 | 3.6 s, 16.1 s, 21.5 s |
| tableauserverclient (927) | 0 → 0 | 5.9 s, 7.5 s, 7.0 s |
| openfeature (172) | 0 → 0 | 0.7 s, 0.8 s, 0.8 s |
| pymongo, the files that need no server (617 passed) | 0 → 0 | 15.4 s, 16.4 s, 16.0 s |

pymongo's 7 failures are the same without frayed. openfeature's failures are tests that depend on timing and fail without frayed too: in 40 runs of `test_registry.py`, two tests fail 25 and 6 times without frayed, 23 and 20 with today's, 25 and 12 with the new one.

### Cost

No suite comes near 1.5 times today's time. The highest is nab-provider at **1.34 times** (medians of 6 runs each, taken in turn); the other suites are single runs. The benchmark's tests on the fixed commits: 0.80 to 1.25 times pytest's time (medians of 5, most under 0.6 s, `filelock-745` 2.1 → 2.5 s), and five runs of the container took within 2 s of today's. Another agent also used the VM; today's and the new frayed were timed in turn, except in the suites run once.

## Rulings

- Ruling: a look in an operand that `and` or `or` can skip replaces an earlier look at the same place, and only for a place that was looked at before. The runtime tells whether it ran; where it was skipped, no check was made. The prototype drops the sequence altogether instead.
- Ruling: a finding counts only where it holds on every path. What a short-circuit branch found adds nothing.
- Ruling: a read that only asks (truth test, `not`, operands of `is` and `==`, left of `in`, `bool`, `callable`, `type`, `isinstance`, `hasattr`, three-argument `getattr`, `assert` test, `match` subject, all but the last operand of `and` and `or`) is no use and settles what was found. So `if self.x:`, `if self.x == 1: ...`, `self.x.foo()` is missed.
- Ruling: what a write leaves true is judged for exact built-in types only. An own `__bool__` or `__len__`, and subclasses, count as leaving it true.
- Ruling: `del` of an attribute is judged by what the class then gives; with `__getattr__` it counts as leaving it true.
- Ruling: `name = value` of one shared variable is rewritten to a walrus, so that the helper gets the object that was stored. Other forms (unpacking, a `for` target, `with ... as`) read the variable back, so another thread's value can be judged for a moment's write.
- Ruling: a write of the thread's own settles a finding, as for check-then-act.
- Ruling: a read that only goes through the value is a kind of its own, `true-then-loop`, which an empty container does not interrupt. A report still calls it check-then-use. An empty `str` or `bytes` is an empty container.
- Ruling: `async for` counts, as decided, although an empty list can't be looped over by it. A reset of an asynchronous source to `[]` is missed.
- Ruling: the builtins and methods are told by their names, so a function or method of the program with such a name is taken for one of them. That can only miss.
- Ruling: where something must be in the container, no wrapper around the read counts: `max(x.values())`, `sorted(x)[0]`, `next(iter(x.values()))`, `first, second = list(x)`. A slice, and `max` or `next` with a default, do without.
- Ruling: two small additions to what was decided: `join` on a `bytes` constant counts like one on a string, and `random.choice` needs something, like `max`.
- Ruling: the effect of a write does not tell which kind of container is empty. So `.items()` or `**` on a `list` that replaced a `dict`, `reversed` of an empty `set` and `.copy()` of an empty `tuple` fail and are not reported.
- Ruling: four tests in `tests/test_same_behavior.py` now expect the effect `false` or `empty` for writes of false values. They check as much as before.

## Open

**Missed:** an item of a `dict` set to `None`; checks by `isinstance`, `==` with a constant, `assert`, `match` or a local copy; a check that holds on some paths only; check in one function and use in another; `setattr()` and property setters, which were not seen before either.

**Unsure, for the reviewer:**

- **A double check without a lock is now reported only if the threads overlap.** `if self.value is None:` then `if force or self.value is None:` and the write, with no lock: today's frayed reports it in 20 of 20 runs, the new one in 0 of 20, because the later look is now the check, and the second thread never gets to it. With both threads writing, both report it. This is E03-REQ-12's price in a second form; the guide names it.
- `if self.x: log(self.x)` against `self.x = None` is reported. It is what E03-REQ-10 asks for, but some would call a `None` in a log harmless.
- **Still reported although an empty container would do no harm**, seen in a probe: `dict(x)`, `zip(x, ...)`, `map(f, x)`, `filter(f, x)` and `next(iter(x), None)`. The guide says that every other use counts.
- **Silent although an empty container fails there**, seen in a probe: after `names = list(x)`, a `names[0]`; `sum(x) / len(x)`; `statistics.mean(list(x))` and other functions of libraries that need something. The guide names the first two. A division by `len(x)` could be taken like `max`, if it is worth a rule.

## Review

The build had no review of its own. Two independent reviews have happened since, see "After the review" and "After the second review". The score on `main` after the merge is still to come.

## After the review

The review's findings are fixed on the branch, and the PO decided that an empty value, `0` or `False` undoes a check only for a use that needs an item (an index, `pop`, `next`, `max`, `min`, `choice`, unpacking, a division). `None` and `del` undo it for every use. That replaces the rulings above about values that are only gone through: the kind `true-then-loop` and the lists of harmless uses are gone. Of what "Open" lists, `sum(x) / len(x)` is now reported and the harmless uses of an empty container are quiet. A plain copy joins the silent cases: `names = self.items` and then `names[0]`.

**Acceptance row "the 7 bugs caught today, and `nab-1413`, `tableau-1871`, `threadpoolctl-285`":** met for the seven and for `tableau-1871` and `threadpoolctl-285`, **not met for `nab-1413`**. The cause is the decision: nab resets with `wheel.url = ""` and then calls `urlsplit(self.url)`, which raises nothing on an empty string, so the use needs no item. The orchestrator decided to keep the decision and record the miss. `unsloth-7698` is silent in some runs before its fix, as it was before these changes (12 of 40 then, 15 of 40 now).

**Checks on the final source:** the whole suite on 3.14t (2224 passed, 3 skipped) and on 3.14 with the GIL (2225 passed, 2 skipped), `ruff`, `mypy --strict` and the docs build. In the VM: no new report in the suites of nab, tableau, threadpoolctl, openfeature and pymongo (without a server); nab's takes 1.07 times as long as with today's frayed (1.36 before these changes).

The new rules (a copy that is asked about, a comparison as a later look, handled errors, what a value is made from, leaving looks out until there is a second thread, half of the room for what is only looked at) were reviewed after this, see below.

## After the second review

The first review found 17 things, among them fully locked code that was reported, a lost signal handler's exception and two kinds of race that were missed. The second review covered the fixes for them (`638a6c1..8fae558`) and found ten. Five blocked a pull request: fully locked code reported for a comparison that a run skips (1), a published object reported for its start values (2), uses reported that can't fail on an empty value or a zero (3), a reset by a thread that ended before the first look missed (4), and looks that used up the room of the other kinds (5). The others: second looks that were not seen (6), copies that are checked another way (7), the advice for a lost update (8), the guide (9) and a miss for `dict` items (10).

Its eight patches are on `checked-values`, on `main` with ticket 1.9. The one for finding 4 was replaced: with a thread that only exists, as in each xdist worker, nab-provider took 1.58 times as long as on `main`, above the ticket's limit of 1.5. Looks now count once the test starts a thread, a second thread uses something tracked, or the test's own thread hands something over while another one is there. That gives 1.13 times with one real xdist worker (24.6 s against 21.7 s, measured by the orchestrator). A first version let any event of a second thread count: xdist's receiver thread then turned it on, with 1.42 times.

A second reading of the patches found two faults in the room for looks, both fixed: an object that an ended test had kept gave up a place that it did not hold, so the count could go below zero, and an object that was looked at and then written kept its place.

The reviewer's 20 rule programs are in `test_resets.py`, with programs for findings 1 to 8 and for the latch, and the two new limits and the latch in `test_core.py`. In the VM, each patch and each line of the latch, undone on its own, made a test fail.

## After the last review

A third reviewer looked at what came after the second review, and at this ticket together with 1.9. 52,000 random programs told the same races with and without the takeover of ended threads and the forgetting of dead keys. Found and fixed:

- **An assignment ran code of the program.** To tell a start value, frayed asked an object for its `__class__`, which a proxy can compute. That could load an object, hang on a lock or raise. The same held for a compiled property.
- **A second `close()` hid the first one's reset**, also between two tasks of a pool.
- The guide did not say that a check and its use before an older thread's first value are missed, nor that letting go of a plain `Lock` is no hand-over. Three rules had no test that held them.

**Checks on the final source:** the whole suite on 3.14t (2,344 passed, 3 skipped) and on 3.14 with the GIL (2,345 passed, 2 skipped), `ruff`, `mypy --strict` and the docs build. In the VM: 11 suites of real projects and of CPython with the same results as without frayed. Eight known bugs are found before their fix in 3 of 3 runs, and nothing is reported after any fix. `unsloth-7698` is found in some runs only: silent in 5 of 12 with this source and in 4 of 12 with `main`, which is within chance (ticket 3.13).

**Open after the reviews:**

- Finding 6: `count = len(self.jobs)` and then `if count:`, `min(self.left, 5) > 0` and a look in another method are no second looks, so they can be reported if a reset and a refill land between the two looks.
- Finding 7: a copy that a `for` over a tuple makes, one that only a lambda, a comprehension or an inner function asks about, and one whose use is handled.
- Some more forms of both from the last review, and a room for looks that closures can use up, are noted in tickets 3.14 and 1.9.
- Finding 10: after `if 1 in self.left:`, a second look at `self.left[1]` that a run skips hides a `pop` of the item.
- About 2.6 kB for each live object with weak-reference support that is looked at, with no limit, until the test ends. `main` pays the same for objects that are updated. Objects with `__slots__` are limited to 250, but by number: the size of what is in their slots is not seen.
- Missed by design, and named in the guide: a check before a second thread takes part, races of threads that C code starts while no Python thread runs, a reset that came before the value was set in this run, and `total % self.count`.

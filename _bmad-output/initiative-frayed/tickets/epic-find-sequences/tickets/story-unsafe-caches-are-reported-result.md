---
title: "Unsafe caches are reported"
ticket: 2
status: built
baseline_revision: "f30072d29b9ef2789f6fcd1f3c3faf71e0570e53ae78e7ca08e127b248212c18"
interactive: true
review: "low"
---

## Verification & AC Proof

`tests/` passes (210 tests) on macOS with CPython 3.14.1 and 3.15.2 with the GIL, and 3.14.10 and 3.15.2 free-threaded, and against the built wheel and sdist. ruff and `mypy --strict` are clean. Every scenario runs 30 times. All tests named here are in `tests/scenarios/test_caches.py` unless noted.

| ID | Implementation | Executed Test / Command | Observed Result |
| --- | --- | --- | --- |
| E01-REQ-07 | `src/frayed/core/python.py` | `test_two_fills_are_reported_whatever_the_timing`: at once, overlapping, never overlapping | 30 of 30, one race each |
| E01-REQ-08 | `src/frayed/rewrite/sequences.py` | `test_every_form_of_check`, `test_locked_checks_are_quiet` with 13 forms | Racy: 30 of 30. Locked: 0 of 30 |
| E01-REQ-09 | `src/frayed/core/python.py`, `src/frayed/runtime.py` | `test_removal_between_check_and_use`, `test_clear_between_check_and_use`, `test_setting_between_check_and_use_is_quiet` | Removed: 30 of 30. Only set: 0 of 30 |
| E01-REQ-10 | `src/frayed/core/python.py` | `test_split_lock_is_reported`, `test_split_update_is_reported` | 30 of 30 |
| E01-REQ-11 | `src/frayed/core/python.py` | `test_correct_patterns_are_quiet`, `test_separate_locations_are_quiet` | 0 of 30 |
| INV-1 | `src/frayed/rewrite/transform.py`, `src/frayed/runtime.py` | `test_keys_that_lock_or_raise_behave_the_same`; `tests/test_same_behavior.py` with 10 new programs | Same values, order and errors |
| INV-3 | `src/frayed/report.py` | `test_removal_between_check_and_use`, `test_split_lock_is_reported` | File, line and function of all three places; the lock named as cause |
| INV-4 | `src/frayed/core/python.py` | `test_separate_locations_are_quiet`: locked list, short-lived dicts | 0 of 30 |

19 rules were broken one at a time in a copy of the code. The tests noticed each one, 4 of them only after tests were added or made stricter.

**High-risk check: real projects, free-threaded 3.14, with and without `--frayed`.**

| Project | Result | Races | Test time without -> with |
| --- | --- | --- | --- |
| cachetools | Same (500 passed) | 0, after two fixes | 0.2 s -> 2.3 s |
| tenacity | Same (184 passed) | 0 | 1.9 s -> 2.1 s |
| werkzeug | Same (1017 passed) | 0 | 5.4 s -> 5.3 s |
| more-itertools | Same (779 passed) | 0 | 5.9 s -> 20.5 s |
| attrs | 2 more failures, as in story 1 | 0 | 2.9 s -> 3.5 s |

cachetools first gave 6 reports, all false alarms. The lock of a bare `Condition()` was not tracked, and the analysis mixed up `cache[key]` and `pending[key]` where two paths meet. Both are fixed and tested. No real bug was found in any project.

All 655 standard-library files that compile also compile after rewriting.

## Rulings

- Ruling: For check-then-act, another thread that only made the same check counts as a possible write - the epic asks for reports when threads never overlap, and then the second thread finds the value and never writes - cost if wrong: false alarms where the second caller would not have written for another reason.
- Ruling: A check no longer counts after a write by its own thread - otherwise `if self.busy: return`, `self.busy = True`, `self.busy = False` is reported - cost if wrong: missed races after such a write.
- Ruling: The lock of a bare `Condition()` is tracked now, although conditions belong to E03 - it is a lock, and without it correct code is reported - cost if wrong: one function in `sync/locks.py`.
- Ruling: Only dicts are tracked, not lists and sets - the requirements name keys and attributes - cost if wrong: missed races in, for example, `if x not in seen: seen.add(x)`.
- Open: AD-9's early freeing works for memory, but an unused object can still live until the next cleanup. The two attrs tests still notice.

## Review

- Level: low, by the builder. No independent review.
- Rejected findings: none.

---
title: "Unlocked counters are reported"
ticket: 1
status: built
baseline_revision: "199dab6909996fb1466b872fc99e77baca427c01244f775eb5e15ebf4342f0a8"
interactive: true
review: "low"
---

## Verification & AC Proof

`tests/` passes (97 tests) on macOS with CPython 3.14.1 and 3.15.2 with the GIL, and 3.14.10 and 3.15.2 free-threaded. ruff and `mypy --strict` are clean. Every scenario runs 30 times in a `pytest --frayed` process of its own.

| ID | Implementation | Executed Test / Command | Observed Result |
| --- | --- | --- | --- |
| E01-REQ-01 | `src/frayed/core/python.py`, `src/frayed/runtime.py` | `test_unlocked_update_is_reported`, `test_update_is_reported_when_threads_never_overlap` | 30 of 30 reported, one race each |
| E01-REQ-02 | `src/frayed/rewrite/sequences.py` | The same test with 5 forms of update | 30 of 30 for each form |
| E01-REQ-03 | `src/frayed/sync/locks.py` | `test_locked_update_is_quiet` with `Lock` and `RLock` | 0 of 30 |
| E01-REQ-04 | `src/frayed/sync/threads.py`, `queues.py` | `test_ordered_updates_are_quiet`, `test_using_the_same_queue_does_not_order_threads` | Ordered: 0 of 30. Same queue, not ordered: 30 of 30 |
| E01-REQ-05 | `src/frayed/session.py` | `test_report_names_both_places`, `test_race_in_a_fixture_is_an_error` | Test fails, with files and lines |
| E01-REQ-06 | `src/frayed/session.py` | `test_warn_mode_lists_races_without_failing`, `test_xdist_run_ends_with_one_summary` | Tests pass, races listed |
| E01-REQ-15 | `.github/`, `scripts/`, `docs/site/`, `CONTRIBUTING.md`, `SECURITY.md` | `scripts/test_package.sh`, `zensical build --strict`, actionlint, zizmor, `gh api` comparison with py-pnet | Tests pass against wheel and sdist; docs build; settings differ from py-pnet only in the check names. The workflows on GitHub: NOT VERIFIED |
| INV-1 | `src/frayed/rewrite/transform.py`, `src/frayed/runtime.py` | `test_program_behaves_the_same` (12 programs, with and without events) | Same values, order and errors |
| INV-2 | `src/frayed/plugin.py` | `test_off_means_off`, `test_everything_is_put_back_after_the_run`, `test_rewritten_code_is_never_cached` | Pass |
| INV-3 | `src/frayed/report.py` | `test_report_names_both_places`, `tests/test_docs.py` | Pass |
| INV-5 | `src/frayed/runtime.py`, `src/frayed/session.py` | `test_own_fault_does_not_change_results` | Result unchanged, summary says incomplete |

**High-risk check: real projects, free-threaded 3.14, with and without `--frayed`.** No race was reported in any of them.

| Project | Result | Test time without -> with |
| --- | --- | --- |
| cachetools | Same (500 passed) | 0.3 s -> 0.7 s |
| tenacity | Same (184 passed) | 2.3 s -> 2.0 s |
| werkzeug | Same (1017 passed) | 5.7 s -> 5.3 s |
| more-itertools | Same (779 passed) | 5.2 s -> 18.7 s |
| attrs | 2 more failures | 2.8 s -> 2.7 s |

Both attrs failures count leftover references during a test. The class involved has `__slots__` without weak-reference support, so frayed keeps its object until the test ends. INV-1 allows this. Only cachetools and werkzeug have test files that mention `threading`, so this says little about false alarms.

All 655 standard-library files that compile also compile after rewriting.

## Rulings

- Ruling: A race fails every test it occurs in and is listed once in the summary - otherwise the result of a test would depend on which tests ran before it - cost if wrong: one condition in `report.py`.
- Ruling: Properties, thread-local objects and classes with their own `__setattr__` are left out - their data can differ per thread (INV-4) - cost if wrong: missed races in, for example, pydantic models.
- Ruling: The site is built from `docs/site/`, not `docs/` as in py-pnet - `docs/brief.md` would have been published - cost if wrong: one setting.

## Review

- Level: low, two inline passes by the builder. No independent review.
- Fixed, each with a test that failed first: xdist workers ignored warn mode and the final summary said "0 races"; `runpy` crashed on a rewritten module; slotted objects outlived their test; a `Thread` subclass saw frayed's attributes being set; a forked child could inherit a held lock.
- Rejected findings: none.

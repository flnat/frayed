---
title: "Races inside test files are reported"
ticket: 3
status: built
baseline_revision: "9ab04c0ad2274e2fdb8f679725aa7d331b78e07f5d0caf338aa517761395aa5f"
interactive: false
review: "low"
---

## Verification & AC Proof

`uv run pytest -n 4` passes (351 tests) on macOS with CPython 3.14.10 and 3.15.2 free-threaded, and 3.14.1 and 3.15.2 with the GIL. `ruff format --check`, `ruff check`, `mypy --strict` and the strict docs build are clean. Every scenario in `tests/scenarios/test_variables.py` runs 30 times. `tests/test_test_files.py` and `tests/test_same_behavior.py`, which don't repeat their cases themselves, passed 30 rounds in a row.

| ID | Implementation | Executed Test / Command | Observed Result |
| --- | --- | --- | --- |
| E01-REQ-12 | `src/frayed/rewrite/hook.py:92` (`TestFileLoader`), `src/frayed/rewrite/transform.py:46` | `test_race_written_in_a_test_file_is_reported`, `test_race_in_a_conftest_is_reported`, `test_xdist_workers_analyse_test_files`, `test_accesses_inside_an_assert_are_analysed` | One report with the right lines, also from a `conftest.py`, from workers and from inside an `assert` |
| E01-REQ-13 | `src/frayed/rewrite/scopes.py:32`, `src/frayed/rewrite/transform.py:305`, `src/frayed/runtime.py:414` | `test_unlocked_update_is_reported`, `test_unlocked_check_is_reported` and their locked forms; `test_what_is_not_shared_is_quiet`; `tests/test_same_behavior.py::test_every_write_to_a_variable_is_reported` | Unlocked: 30 of 30, one race each. Locked: 0 of 30. Two calls with their own `nonlocal`: 0 of 30 |
| E01-REQ-14 | `src/frayed/rewrite/hook.py:80`, `src/frayed/session.py:117` | `test_test_files_are_skipped_if_pytest_has_changed` (also with `-n 2`), `test_nothing_is_said_to_be_skipped_if_pytest_rewrites_no_asserts` | Tests run as without frayed; the summary names the skipped test files |
| INV-1 | `src/frayed/rewrite/transform.py`, `src/frayed/runtime.py:77` | `tests/test_same_behavior.py`, `test_assert_messages_are_those_of_pytest`; CPython 3.14.10's own tests (3914 results) with and without `--frayed`; every `.py` file of its `Lib/test` (1148) and standard library (1096) rewritten and compiled, alone and with pytest's rewriter | Same values, order and errors. Assert messages identical. All files compile. 3 CPython tests differ, all from `sync/locks.py`, also on `9ab04c0` |
| INV-2 | `src/frayed/rewrite/hook.py:92` | `test_no_cache_is_shared_between_runs`, with and without `--assert=plain` | No `.pyc` written by a `--frayed` run is used later, and no earlier one is used by it |
| INV-5 | `src/frayed/runtime.py:47`, `src/frayed/rewrite/transform.py:94` | `test_assert_that_cannot_be_matched_is_left_alone_and_counted`, `test_own_fault_leaves_a_test_file_to_pytest`, `test_a_builtin_that_the_test_replaces_does_not_break_it` | Same result; the summary says that the analysis is incomplete |
| AC: the ticket's "Verify" | as above | `test_nonlocal_race_fails_and_the_assert_shows_both_values` | The test fails under `--frayed`, and the assert shows `2 == 3` |
| AC: pytest's assert messages do not change | `src/frayed/rewrite/transform.py:94` | `test_assert_messages_are_those_of_pytest`, default and `--import-mode=importlib` | 9 failing asserts give the same text |

57 rules were broken one at a time in a copy of the code. The tests noticed each one, 5 of them only after tests were added. One guard that no test could notice had no effect and was removed.

Differences that `--frayed` made to CPython's tests during the work, all fixed and tested now:

- 72 modules or asserts were not analysed: locations were filled in for nodes that pytest leaves without an end.
- `test_lru_reentrancy_with_len` failed: it replaces `builtins.len`, and frayed then raised while it described its own error.

## Rulings

- Ruling: frayed rewrites the insides of `assert` statements after `rewrite_asserts`, not before. It finds each node again by its exact position. If a node is not found exactly once, the whole `assert` is left alone and counted (approved by the coordinator, "1A") - pytest builds its messages from the expressions as written, so a rewrite before it put frayed's helpers into the messages - cost if wrong: AD-6 says "just before"; the coordinator changes its text.
- Ruling: A write is not reported if it runs before other code can have the variable: module-level and class-body code during import, and a function's writes before the first statement that holds the `nonlocal` function (approved, "2A"). A loop that holds both, and a generator expression, count as normal writes - reported, they gave false alarms, for example for a locked global counter and a lazy import in a thread - cost if wrong: AD-4 says "every write"; a thread that a module body starts is not reported for a later module-level write. The guide says so.
- Ruling: `module.x` and the global `x` of that module are one location - they are the same dict entry - cost if wrong: none known.
- Ruling: Reports name a global `module.x` and a closure variable `nonlocal x`. `core/python.py` got `_owner_name` for this; the event interface is unchanged - the owner is a dict or a cell, whose type names say nothing - cost if wrong: report text.
- Ruling: The token of AD-9 for a closure variable is its cell - one call makes it, and it lives as long as the variable - cost if wrong: none known.
- Ruling: Of closure variables, only those that some inner function declares `nonlocal` are tracked - without that, only the owning call can write - cost if wrong: none known.
- Ruling: `frayed_packages` applies to test files too - E01-REQ-12 says "as it does project code" - cost if wrong: users who set it must add their test package to see races written there. The guide says so.
- Ruling: "module(s) analysed" now counts test files and `conftest.py` files. Three expected numbers in existing tests went up by one - they are analysed modules now - cost if wrong: summary text.
- Ruling: The summary names skipped test files only if there are some - with `--assert=plain`, test files are analysed even if pytest's rewriter changed - cost if wrong: no line when a changed pytest meets a run without test files.
- Ruling: The loader for test files reads and writes no bytecode cache - AD-6 - cost if wrong: slower start with many test files.
- Ruling: At the three new `except Exception` sites, an exception that passed through a signal handler goes on to user code. Handlers that are functions or bound methods are recognised, not `functools.partial` objects or callable instances - the coordinator asked not to repeat that pattern; the older sites are ticket 1.6 - cost if wrong: ticket 1.6 replaces one helper.
- Ruling: A `case` capture of a shared variable ends a check-then-act sequence, like other assignments.

## Review

- Level: low, two inline passes by the builder. No independent review.
- Fixed: the invalid locations; `record_fault` raising; a generator expression counted as running where it stands; a `case` capture that ended no sequence; a "skipped" line with `--assert=plain`; an unused parameter in `runtime._location`; a guard in `rewrite/sequences.py` with no effect.
- Rejected findings: none.
- Not verified: Linux (only macOS was run here); a pytest other than 9.2.0 (a replaced signature stands in for it); third-party projects (CPython's tests were used instead).

## Outside this ticket

- frayed's `Lock` and `RLock` replacements change 3 tests of CPython's `test_threading`: `CRLockTests.test_signature`, `MiscTestCase.test__all__` and `ThreadTests.test_lock_no_subclass`. They fail on `9ab04c0` too (`src/frayed/sync/`).
- A sequence inside a lambda or a comprehension is not analysed, for attributes and items as before, and now for variables (`src/frayed/rewrite/sequences.py`). The guide does not list this.
- The core calls builtins by name. A test that replaces one, such as `builtins.len`, makes the analysis incomplete, and a replacement that counts calls also counts frayed's.

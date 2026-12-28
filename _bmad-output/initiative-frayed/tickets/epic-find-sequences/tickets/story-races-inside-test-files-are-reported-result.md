---
title: "Races inside test files are reported"
ticket: 3
status: built
baseline_revision: "9ab04c0ad2274e2fdb8f679725aa7d331b78e07f5d0caf338aa517761395aa5f"
interactive: false
review: "low"
---

## Verification & AC Proof

`uv run pytest -n 4` passes on macOS with CPython 3.14.10 free-threaded and 3.14.1 with the GIL (457 tests, 1 skipped), and with 3.15.2 free-threaded and with the GIL (458 tests), after the fixes for both reviews. `ruff format --check`, `ruff check`, `mypy --strict` and the strict docs build are clean. Every scenario in `tests/scenarios/test_variables.py` runs 30 times. `tests/test_test_files.py`, `tests/test_same_behavior.py` and `tests/test_analysis.py`, which don't repeat their cases themselves, passed 30 rounds in a row.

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

The builder broke 57 rules of their own choosing in a copy of the code, and the tests noticed each one. That said little about the other rules: the review broke 204, and 112 of those went unnoticed (T21).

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
- Ruling: A write of the very object that was just read, as `items += [1]` does on a list, ends its sequence like any other write, but two such writes don't break each other, for variables, attributes and items (T10, changed by the coordinator after S1). The core gets such a write as `Effect.SAME`; AD-10 says so - nothing is lost between two of them, but a write of another object in between is - cost if wrong: a report where a thread stores what it read and no one minds losing the other write.
- Ruling: Writes that come from an `import` are not reported (coordinator, T11). The test for a lazy import now expects silence - an import can't lose an update - cost if wrong: a module that is imported twice on purpose.
- Ruling: Whether a module is still being imported is read from `__spec__._initializing` (T9) - importlib has no public way to ask - cost if wrong: if the attribute goes, a global that a function sets during import is reported again.
- Ruling: A module owns its variables, not its dict (T5). `_owner_name` in `core/python.py` names it, and the import line of that file got `ModuleType` - a module can be weakly referenced - cost if wrong: a merge conflict with implementer D's branch in the imports.
- Ruling: `g, [][0] = 5, 6` reports no write (T16) - the statement fails, so a report would be a guess (INV-4) - cost if wrong: a race through a partial assignment is missed.
- Ruling: `definition()` restores `unshared` after an inner function - without it, a write after a helper inside a branch counts as one that others can see, and a correct program is reported (`test_a_helper_inside_a_branch_shares_nothing`) - cost if wrong: none known.
- Ruling: A module that is no longer in `sys.modules` owns nothing: its dict of globals does (T5). Then `global n` and `mod.n` are two locations, and a race between the two is missed, which `44cc2ef` found. A test that drops a module and imports it again can get there - a module can't be found from its dict without it - cost if wrong: that race.
- Ruling: A value is followed through a global or `nonlocal` variable only if no other function of the file declares and assigns it (S5) - a call between the write and the read can replace the value, and frayed doesn't see which function a call runs - cost if wrong: a split lock through such a variable is missed, for example if a `reset` also sets it. The guide says so.
- Ruling: A check of a variable is forgotten at the statement from which on other functions have it, not at a write (S3). The sketch of the review instead kept after an `if` only the checks that both branches still had. That hides a race where one branch imports the name (`a check around an import that one path makes`) - cost if wrong: none known.
- Ruling: Nothing that reads a global is recorded while its module is imported, as for writes (S4) - a check that is recorded counts against the same check in another thread, although the import lock orders them - cost if wrong: a sequence that starts during the import and ends after it, in a thread that the module started, is missed.
- Ruling: The loader of pytest's rewriter is recognised by a module name that starts with `_pytest.` (S6) - cost if wrong: a plugin in `_pytest` that loads modules another way is taken for it.

## Review

- Level: low, two inline passes by the builder. An independent review followed, see below.
- Fixed: the invalid locations; `record_fault` raising; a generator expression counted as running where it stands; a `case` capture that ended no sequence; a "skipped" line with `--assert=plain`; an unused parameter in `runtime._location`; a guard in `rewrite/sequences.py` with no effect.
- Rejected findings: none.
- Not verified: Linux (only macOS was run here); a pytest other than 9.2.0 (a replaced signature stands in for it); third-party projects (CPython's tests were used instead).

## Review findings

An independent review (Opus, level high) of `44cc2ef` found the story not ready: T1 to T22. Its report and programs are kept outside the repository, by the coordinator.

| ID | Finding | What happened |
| --- | --- | --- |
| T1 | A correct program with a `nonlocal` variable can hang | Not here. Implementer D's branch fixes it. The program is to become a test once this branch is on top of it |
| T2 | A timeout in a test file is lost, or hangs the run | Not here. Ticket 1.6, together with D's branch. To be tested on both |
| T3 | Setters and other calls in a test file seem to come from frayed | Not here. Ticket 1.6, on `same-behavior` |
| T4 | Tests find frayed's helpers in their module | Not here. Ticket 1.6, on `same-behavior`. The case with subinterpreters is still open there |
| T5 | Objects stay alive until the test ends | Modules: fixed (`16ccae5`, `test_a_module_is_released_when_the_program_drops_it`). Closure variables: tickets 1.7 and 1.9. The guide says that they are freed later |
| T6 | Errors in a test file show frayed's frames | Fixed (`16ccae5`, `test_a_file_that_fails_to_import_shows_nothing_of_frayed`). The line of a method call over several lines: ticket 1.6 |
| T7 | A fixture that saves and restores a global is reported | Not here. Implementer D's branch fixes it. The program is to become a test once this branch is on top of it |
| T8 | A locked variable is reported if it was checked before it was shared | Fixed (`88b255d`, quiet case "a check before the function that shares it") |
| T9 | A global that a function sets during import is reported | Fixed (`88b255d`, `test_import_time_values_do_not_interrupt[through a function]`) |
| T10 | `items += [x]` is reported | Fixed for variables, attributes and items (`88b255d`, quiet case "a list that is extended in place", `test_a_write_in_place_can_still_break_a_check`). Also settles F18 of ticket 1.7 |
| T11 | Is a lazy global import a race? | Decided: no (`88b255d`, `test_lazy_import_is_quiet`) |
| T12 | Races are lost if the value goes through a shared variable | Fixed (`0f8a7e1`, `test_value_is_followed_through_a_shared_variable`) |
| T13 | `{**d for d in ds}` leaves out the module on 3.15 | Fixed (`0f8a7e1`, `test_unpacking_in_a_comprehension_leaves_nothing_out`) |
| T14 | A check and then `-= 1` on a variable is missed | Not here. Tickets 1.7 and 1.9. The guide no longer promises it |
| T15 | Long expressions reach the recursion limit earlier | Fixed (`0f8a7e1`, `test_long_expression_is_analysed`) |
| T16 | Walrus in a default value, writes that are not recorded, `type K = int` | Fixed: the walrus, `case g if False:` and the type alias. An `import` is no longer reported (T11). Not changed: `g, [][0] = 5, 6`, see Rulings |
| T17 | `pytest --frayed` doesn't start without pytest's rewriter module | Fixed (`16ccae5`, `test_frayed_starts_without_pytests_rewriter`) |
| T18 | A fault is not counted if the module then fails or skips | Fixed (`16ccae5`, `test_own_fault_is_counted_if_the_file_then_fails`) |
| T19 | All `conftest.py` files count as one module | Fixed (`16ccae5`, `test_every_conftest_is_a_module_of_its_own`) |
| T20 | The guide says things that aren't so | Fixed (`2fcbecf`, strict docs build) |
| T21 | Many rules can break without a test noticing | Tests added for the rules that the review named. See below |
| T22 | Code that nothing needs | Removed, each item. `events.py` describes the owners |

T21: each rule that the review named was broken again in a copy of the code, and a test failed for each. The third rule of the review's table, about restoring `initialising`, went with `0f8a7e1`; `test_a_write_after_the_functions_that_share_it_is_reported` fails on the old code with that rule broken. The quiet case that passed without any handling of parameters was replaced by two that need it. The review's demonstration programs show more rules that a user would notice: a write or `del` that fails, the order of a write after `q.get()`, a check and use inside `+=`, a module with a class of its own, and the name given to the items of a dict. They have tests too. The review's full list of 204 broken rules was not run again, so others may still be unguarded.

## Findings of the second review

A second review (Opus) of `44cc2ef..aa4d600` found the story ready after small fixes. Its report and programs are kept outside the repository, by the coordinator.

| ID | Finding | What happened | Racy neighbour that is tested |
| --- | --- | --- | --- |
| S1 | A write of the same object hides a lost update (`failed \|= check()` against `failed = True`) | Fixed. The coordinator changed the rule of T10, see Rulings. `test_an_update_in_place_that_loses_a_write_is_reported`, four traces in `tests/traces/` | The cases themselves; `a list that is extended in place` stays quiet |
| S2 | `found += walk(child)` is reported if `walk` runs the same statement | Fixed: what was read is remembered by statement and frame. Quiet case "an augmented assignment that runs again inside itself" | "a total of a function that calls itself" |
| S3 | A variable that is converted conditionally before it is shared is reported | Fixed: quiet cases "a value that is converted before it is shared", also with `else` | "a check after the variable is shared", "a check around an import that one path makes" |
| S4 | A check that runs during an import is reported | Fixed: `test_a_check_during_an_import_does_not_count` | `test_the_same_check_after_an_import_counts` |
| S5 | A followed value that a called function replaces, and private names | Fixed: quiet cases "a shared variable that a called function replaces", "a private global that try replaces" | "a shared variable that no other function replaces", "a private global that only its method writes" |
| S6 | Test files are left out without a word if pytest moves its rewriter | Fixed: `test_test_files_are_not_left_out_in_silence_if_pytest_moves_its_loader` | With a changed `rewrite_asserts` too, the files are named as skipped |

The review also found 95 of 226 broken rules that no test noticed, and for 37 of them a program whose result changes. Those programs are now in `tests/test_analysis.py`, and a `SIGTERM` handler and the two helpers of augmented assignments were added to `test_what_a_signal_handler_raises_is_not_swallowed`. Each of the 37 rules was broken again in a copy of the code, in the form that the code has now, and a test failed for each. The other 58 have no tests; the review found no visible difference for them.

## Outside this ticket

- frayed's `Lock` and `RLock` replacements change 3 tests of CPython's `test_threading`: `CRLockTests.test_signature`, `MiscTestCase.test__all__` and `ThreadTests.test_lock_no_subclass`. They fail on `9ab04c0` too (`src/frayed/sync/`).
- A sequence inside a lambda or a comprehension is not analysed, for attributes and items as before, and now for variables (`src/frayed/rewrite/sequences.py`). The guide lists this now.
- The core calls builtins by name. A test that replaces one, such as `builtins.len`, makes the analysis incomplete, and a replacement that counts calls also counts frayed's.

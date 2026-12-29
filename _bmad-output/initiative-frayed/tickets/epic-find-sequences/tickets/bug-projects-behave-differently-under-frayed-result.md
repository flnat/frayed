---
title: "Projects behave differently under --frayed"
ticket: 6
status: built
baseline_revision: "44cc2eff6f9c2eb2613249b75e3711752c1a5c5f3b81db13621c4d79e593dfe7"
interactive: false
review: "low"
---

Branch `same-behavior`, on top of `races-in-test-files` at `d9cc88a`. A review found the first version (`172ccc0`) not ready; "Findings of the review" below says what happened to each of S1 to S19. A second look at `39d0871` found it ready after small fixes; "Findings of the second look" says what happened to W1 to W7.

**For the coordinator first:**

- S4 is not fixed on this branch: on 3.15 free-threaded, up to half of the locks that an alarm interrupts stay locked, and none without frayed. Don't release 1.6 without implementer C's branch, which I have not tried together with it.
- S8: a missing module is still looked up twice, so BUG-04 ("once") holds for modules that exist only.
- BUG-03 has the gap that you decided on (Ruling 3). BUG-02 holds except where frayed does an operation itself (Ruling 4). Since your decision A that includes every value that code can provide, so a `__getattr__` that warns with `stacklevel=2` names a file of frayed's at a check.
- S15: items cost as on `aa4d600` again. A checked read of an attribute costs more than it did at `39d0871`, see "F4".
- You ran Jinja, toolz, cloudpickle, Trio, CPython's tests of `queue`, `threading` and `concurrent.futures`, ddtrace and wrapt on `39d0871` together with `detector-fixes` and `locks-on-core`: no other result. None of them has been run since the fixes for the second look.
- Nobody but the builder has read the fixes for the second look. `trial-combined` has not been updated, as you asked: after `detector-fixes` is merged, the waiting getters of W1 that use an `Event` or the future of a pool need another run.

## Verification & AC Proof

`pytest -n 4` passes on macOS with CPython 3.14.10 free-threaded and 3.14.1 with the GIL (785 tests, 1 skipped), and with 3.15.2 free-threaded and with the GIL (786 tests). `ruff format --check`, `ruff check`, `mypy --strict` and the strict docs build are clean. The six test files that the fixes for the second look touched passed 30 rounds in a row on both 3.14 builds (343 tests each), and the rest of the suite on 3.14 free-threaded (442 tests, 1 skipped).

The branch `trial-combined` holds implementer D's `detector-fixes` at `b12e25d`, `races-in-test-files` at `d9cc88a` and this branch up to `a54c986` (later commits change documents only). There the full suite passes on 3.14 free-threaded and with the GIL (786 tests, 1 skipped), and the strict docs build is clean. It does not hold implementer C's work.

| ID | Implementation | Executed Test / Command | Observed Result |
| --- | --- | --- | --- |
| BUG-01 Own names (F3) | `rewrite/transform.py`, `compile_rewritten` | `tests/test_unchanged.py`: `test_a_module_has_exactly_the_names_of_its_source`, `test_a_function_runs_with_other_globals`, `test_a_class_body_with_a_namespace_that_makes_up_names` | A module has the names that its source gives it |
| BUG-02 Own places (F4, F11) | `rewrite/transform.py`; `runtime.py`, `seen` and `method`; `rewrite/hook.py`, `Loader.get_code` | `tests/test_frames.py` | Warnings, tracebacks and `sys._getframe` name the same file and line. Where frayed does an operation itself, its frame remains (Ruling 4) |
| BUG-03 Foreign exceptions (F5, C3) | `runtime.py`, `_reraise_foreign` | `tests/test_foreign_exceptions.py` | The exception reaches the program, but for the gap of Ruling 3 |
| BUG-04 Import system (F7, F8, F9) | `rewrite/hook.py`, `Finder`, `Loader`, `_names`, `_origin` | `tests/test_import_system.py` | Specs and loaders pickle and copy, a finder is asked once for a module that exists, a lazy module stays unloaded, a run inside a run leaves the outer one on |
| BUG-05 Safe start (F9) | `plugin.py`, `_start` | `test_a_fault_while_starting_leaves_the_tests_to_run` | The tests run; the summary says that the analysis is incomplete and why |
| BUG-06 Fork (F10, C6) | `session.py`, `_turn_off_in_the_child`; `rewrite/sites.py` | `test_pytest_can_go_on_in_a_forked_child`, `test_a_forked_child_waits_for_no_mutex_of_the_sites` | The child waits for no mutex, also when pytest goes on in it |
| BUG-07 Compiled functions (F27) | `rewrite/transform.py`, `compiled` and `origins` | `tests/test_compiled.py`; a program with numba 0.68.1 on 3.14.1 | Passes as without `--frayed` |
| BUG-08 Regression tests | the files above | Each new test was run against the code without its fix. Rules of the code were broken one at a time (S17) | The tests fail there |
| BUG-09 Nothing lost | — | The whole suite, with all scenarios and traces | Same verdicts. Existing tests that changed: Rulings 12 and 20 |
| BUG-10 No-change proof | — | — | Every listed finding reproduced, so nothing to record |
| BUG-11 Attributes that disappear (C22, point 1) | `runtime.py`, `_is_plain` | `test_a_class_attribute_that_disappears_is_no_fault_of_frayed` | One lookup, so no fault and no lost event |
| AC: the ticket's "Verify", programs | as above | The new tests are built from the findings' programs | Pass with `--frayed` |
| AC: the ticket's "Verify", toolz 1.2.0 | — | Its 193 tests, plain and `--frayed`, on 3.14 free-threaded and with the GIL | 193 passed in all four runs, before the first review. You ran it again on `39d0871` with the two other branches: no other result. **Not repeated since the second look.** With the code of `44cc2ef`, 2 fail with the GIL (F3) |
| AC: the ticket's "Verify", cloudpickle 3.1.3 | — | Its tests from the release tag, test by test on both 3.14 builds; once more with `numpy` and `ipykernel` on 3.14 with the GIL | No test differed, before the first review: 259 passed, 14 skipped, 2 xfailed, and 264, 12, 2 with the two packages. You ran it again on `39d0871` with the two other branches: no other result. **Not repeated since the second look.** With the code of `44cc2ef`, 2 fail with the GIL (F7) |

In those runs, "module(s) analysed" differed from `44cc2ef`, and nothing was lost by it. toolz had 33 instead of 36 because `tlz.curried.operator` and two others are toolz's own files under a second name, and modules are counted by file since `aa4d600`. cloudpickle had 11 instead of 10 because the test that used to fail now got as far as importing `submod`.

The guide got the two remarks from 1.3 as well: sequences inside lambdas and comprehensions are not analysed (already in `aa4d600`), and a test that replaces a builtin makes the analysis incomplete (still so).

### F4: the two variants

The access of a plain attribute or item runs in the program's own frame (Ruling 2); `aa4d600` does it through a proxy. Nanoseconds per call of a small function next to an idle second thread, best of 9 processes for each tree, taken in turn (the reviewer's `cost/bench.py`, with one function more for a class that has a `__getattr__`), on a busy machine:

| Function | 3.14t, `aa4d600` | `39d0871` | now | 3.15t, `aa4d600` | `39d0871` | now |
| --- | --- | --- | --- | --- | --- | --- |
| `if box.n >= 0: box.n = 1` | 2094 | 2355 | 2515 | 2016 | 2281 | 2437 |
| the same, on a class 8 levels below `Box` | 2408 | 3058 | 3234 | 2380 | 2922 | 3100 |
| the same, on a class with a `__getattr__` | 2048 | 2287 | 2546 | 1988 | 2183 | 2461 |
| the same, on a property | 1254 | 1474 | 1524 | 1229 | 1399 | 1442 |
| `box.n = 1` | 830 | 1014 | 1016 | 814 | 963 | 977 |
| `box.n += 1` | 1605 | 1683 | 1696 | 1574 | 1652 | 1670 |
| `if "k" in data: data["k"] = 1` | 2573 | 2877 | 2558 | 2451 | 2768 | 2457 |
| `data["k"] += 1` | 1867 | 2201 | 1879 | 1785 | 2116 | 1808 |
| `v = data.get("k")`, then a write if None | 1282 | 1633 | 1294 | 1260 | 1575 | 1249 |
| `seq[0] += 1` on a list | 201 | 63 | 65 | 205 | 61 | 65 |

Items are back at `aa4d600`: nobody can replace a method of `dict` itself, so nothing is looked up for a plain dict (Ruling 25). A checked read of an attribute costs about 7 % more than at `39d0871`, which is the question whether code can provide the value (Ruling 2), and 20 to 35 % more than on `aa4d600`. On a class with a `__getattr__`, where such a read goes through the stand-in, it is 11 % more than at `39d0871`. The reviewer reported more for the trial of the same change: 2690 against 2375, and 3802 against 3120 on the deep class. What is left of the walk through the base classes is for the attribute itself, which must not run code of a metaclass; I see no easy way to cache it.

## Left to this ticket by the review of 1.3

| ID | Finding | What happened |
| --- | --- | --- |
| T2 | A timeout in a test file is lost, or hangs the run | The handler's exception reaches the program (`467e677`). A mutex that an exception leaves locked needs implementer D's branch. On a first trial of the two together, the review's 8 tests passed 10 of 10 runs on 3.14t and on 3.14 with the GIL |
| T3 | Assignments in a test file seem to come from frayed | Fixed (`f59665e`). Its program was run in a test file with and without `--frayed`: same results |
| T4 | Tests find frayed's helpers in their module | Fixed (`a4044c3`) for collection, `globals()` and `FunctionType`, checked the same way. Code of a rewritten function still can't be marshalled (Ruling 1) |
| T6 | A method call over several lines names the first line | Fixed (`f59665e`). `tests/test_frames.py` covers it in a project module; in a test file it was checked by hand |

The `NameError` at interpreter exit that implementer C saw in Trio's test suite is fixed in `100fefa`: rewritten code runs in weakref callbacks, `__del__` and `atexit` functions during shutdown (`test_code_that_runs_at_shutdown`).

## Rulings

1. Ruling: The helpers are constants of the rewritten code, not globals - a module then has only its own names, and functions keep working with other globals - cost if wrong: the code of a rewritten function can't be written with `marshal`. A subinterpreter takes a function that no module defines as its code, so a nested function or a `lambda` that frayed rewrote can't go to one. Functions that a module defines go there as before. The guide says so.
2. Ruling (D1 and A, the coordinator's): A read of a plain attribute, and of an item of a dict, is recorded just before the program does it, except where code of the program can provide the value: an attribute of a class with a `__getattr__` or `__getattribute__` written in Python, or with a class attribute whose `__get__` is, and an item of a dict with a `__missing__` of its own (Ruling 14). Such a read goes through the stand-in, which reads once and records after it. frayed never reads a value of the program ahead of it. A write is recorded after it worked. Writes, and the read of an augmented assignment, go through a stand-in too (Ruling 4) - that code can wait for the thread that stores the value, or store it itself, and a read that was recorded before it then comes before that write: correct code was reported (W1), and the usual lazy default was missed (W2). The reason that was given for leaving it, that the getter which waits is quiet on implementer D's core, does not hold: it is quiet there only if the getter starts the thread itself. Telling whether a read runs code still costs no second run of it (S1). A read through the stand-in is reported also where the getter raises, so one that isn't there counts as read, as before - cost if wrong: such a getter has frayed as its caller, and the guide says so.
3. Ruling (the coordinator's): An exception is foreign if a signal handler raised it, if its class is not built in, or if it is an `OSError`. A handler is known by its frame argument, and a function or method also by its code - frayed does no input or output where it could raise one - cost if wrong: another built-in exception that a thread sets with `PyThreadState_SetAsyncExc` is taken for frayed's own, and so is one of a handler that is written in C or lets go of its frame, if it is neither a function nor a method, or has taken itself off with `signal.signal` (W7). The guide names both.
4. Ruling: Where frayed does the operation itself (writing or deleting an attribute or a dict item, reading it for an augmented assignment, reading a value that code can provide, calling a dict method), its frame stays and is documented under "Side effects". For methods of other objects the call stays in the program's frame - Python evaluates the target of `x.n += 1` once, so the read and the write use one object - cost if wrong: the last line of such a traceback sees frayed as the caller, and so do `__hash__`, `__del__`, an own `__delattr__` or `__missing__`, a `__getattr__`, `__getattribute__` or descriptor that provides a value, the `__getattribute__` of a dict when a method is looked up, and a `defaultdict` factory that provides the value for `+=`.
5. Ruling: The kept identity of an in-place write (T10) moved into the stand-ins - the object they were kept in is gone - cost if wrong: none known.
6. Ruling: Every helper looks at `_core` before anything else - while Python shuts down, the globals of `frayed.runtime` are `None` - cost if wrong: none known.
7. Ruling: A spec or loader unpickles as a plain `SourceFileLoader`, which frayed's loader compares equal to - the core can't be pickled - cost if wrong: a module loaded from an unpickled spec is not analysed.
8. Ruling (the coordinator's): Asked again for the same name, the finder goes on with the finders behind the one that it is asking, and takes over that spec. A module that ends up with a loader that frayed doesn't know is named as left out - cost if wrong: a missing module is still looked up twice, as on `aa4d600`; when a lookup through a finder that asks again fails, the finders behind it are asked once more; a finder that asks again and answers the second question itself gets the module of a finder behind it instead, if one knows the name (W7, the guide names it).
9. Ruling: A module's names are read with the descriptor of `ModuleType`, and what is not a module is ignored - asking the module, or its own `__dict__`, can load it - cost if wrong: a module that makes up `__file__` without having a spec is not listed as imported too early.
10. Ruling: In the child of a fork frayed is off - a thread that the child didn't inherit may hold a mutex - cost if wrong: races in tests that run there are not found. The guide says so.
11. Ruling: Compiled functions are recognised by the name of the decorator, following the imports of the file. `vectorize`, `register_jitable`, `overload` and the other extension decorators count only if they come from numba. Excluding code by hand is not built, that question is with the user - cost if wrong: the call form `njit(f)`, and a decorator that a module of the project passes on under another name, still fail to compile. The guide says so.
12. Ruling: Two existing tests changed. `test_is_not_rewritten` looks for helpers among the constants of the code, not in `globals()`; `outcome()` in `test_same_behavior.py` compiles with `compile_rewritten` - the helpers are no longer globals (Ruling 1) - cost if wrong: none, both check what they checked before.
13. Ruling: A read through `super()` is not recorded - the stand-in for it would keep `self` alive - cost if wrong: a race on a value that is only read this way is missed. The guide says so.
14. Ruling: Only a `__missing__` written as a Python function sends a read through the stand-in; one of C, such as `defaultdict`'s, leaves it in the program's frame - that of C can't wait for a thread unless its factory does - cost if wrong: a `defaultdict` factory that waits for the thread which stores the key is reported.
15. Ruling: The modules that are named as left out are found when the run ends: modules in scope in `sys.modules` that have run and whose file frayed was never asked to compile. One has run if its dict has `__builtins__`; its file is the origin of its spec, and only without one its `__file__` - nothing else tells what another loader loaded, a module can set its own `__file__`, and one that was made by hand or never loaded did not run (W5) - cost if wrong: a module that is gone from `sys.modules` by then is not named.
16. Ruling: What `hook.py`, `runtime.py` and `report.py` call is taken when frayed is imported, and `os.path.realpath`, `abspath` and `relpath` are copies that see `os` as it was then - a test can replace any of them - cost if wrong: frayed doesn't follow a replacement either that a project means it to follow, such as a fake file system.
17. Ruling: After a run inside a run, the outer one forgets what it knew - it did not see what put the threads in order meanwhile - cost if wrong: a race with one access before the inner run and one after it is missed. What it did not see can also be a release: a lock that a thread takes before the inner run and releases during it counts as held by that thread until the outer run ends, so its split-lock races are missed (W7, the guide names it).
18. Ruling: `__setattr__` is looked up through Python's type cache - much cheaper on deep classes - cost if wrong: a `__setattr__` that is itself a descriptor of the program's own, or a data descriptor of that name on a metaclass, runs once more.
19. Ruling: S19 needs no change - the rule that fixed S2 of the second review of 1.3 covers it - cost if wrong: none known.
20. Ruling: Existing tests changed because behavior was decided. Handlers in `test_foreign_exceptions.py` and `test_same_behavior.py` raise a built-in exception that is no `OSError`, or they would pass by the new `OSError` rule and no longer test the handler rules. Calls of `runtime.method(...)` in the tests use what it returns (S5). `test_a_signal_while_a_fault_is_described` patches `runtime._format_exc` (Ruling 16). The tests of numpy's `vectorize` are now `test_what_is_not_numbas_leaves_a_function_analysed`, and the other compiled tests import `vectorize` from a fake numba (Ruling 11). The counts in `test_analysis.py` include the new cases - cost if wrong: none, each checks what it checked before.
21. Ruling: Also a module with a `__getattr__` in its dict, a class attribute with such a `__get__` that is read on the class itself, and the `__getattr__` behind a slot, which can be empty, count as code that can provide a value - each runs code of the program for a read that looks plain, and the reviewer's trial left the three out - cost if wrong: frayed's frame there too. On a class with a `__getattr__`, a checked read of a stored attribute goes through the stand-in as well, because frayed doesn't look into the instance to tell.
22. Ruling: A dict's method is looked up by frayed, once, also if the dict has a `__getattribute__` of its own (W3) - leaving the lookup to the program lost the race there - cost if wrong: that `__getattribute__` sees frayed as its caller. The guide says so.
23. Ruling: If frayed can't open a source file, it records that and leaves the module to Python, or to pytest, which may have a compiled copy (W4) - a fault of frayed's must not end a test - cost if wrong: none known. Any other `OSError` is passed on, as before.
24. Ruling: The report reads source files with `io.open_code`, not with `linecache` (W4) - `linecache` asks `os.stat`, which a test can replace; this was a third place besides the two of the review - cost if wrong: source that only a loader can give, such as that of a zip file, would not be shown. frayed analyses no such file.
25. Ruling: A plain dict is answered for before anything is looked up (`cls is dict`, S15) - nobody can replace a method of `dict` - cost if wrong: none.
26. Ruling: Existing tests changed for the second look. `test_a_fault_before_a_run_inside_is_still_reported` uses a subclass of `dict`, or it would cause no fault any more (Ruling 25). `test_specs_and_loaders_can_be_pickled_and_copied`, `test_what_is_not_frayeds_reaches_the_program_through_an_import` and `test_frayed_runs_no_code_of_the_program_to_look_at_an_object` check more than before. The counts in `test_analysis.py` and `test_frames.py` include the new cases. In `test_plugin.py`, the threads of `TEST` don't overlap any more: three tests expect its count to be right while the program is racy, and one of them failed once in 30 rounds - cost if wrong: none, each checks what it checked before.

## Review

- Level: low, two inline passes by the builder over the source diff of the first version.
- Fixed by those: telling loaders apart could run code of the program through `==`, and reading `__file__` could fail if `__dict__` is not a dict (`f9c39a8`); the guide and Ruling 4 didn't name the read of an augmented assignment among the places where frayed's frame stays.
- Then an independent review (level high) of `aa4d600..172ccc0` found the ticket not ready: S1 to S19. A second look (one pass) at `205e008..39d0871` found it ready after small fixes: W1 to W7, and eleven groups of rules that could break unnoticed. Reports and programs are kept outside the repository, by the coordinator.
- Not verified: Linux (only macOS was run here); other projects' tests since the fixes for the second look; the reviewer's programs that import `propcache`, `py`, `apipkg`, `ddtrace` or `wrapt`; the fixes for the second look together with implementer C's or D's branch.

## Findings of the review

Every fix of behavior has a test that fails without it.

| ID | Finding | What happened | Tests, and the racy or correct program next to them |
| --- | --- | --- | --- |
| S1 | A property read through `super()`, or a compiled descriptor, runs twice | Fixed with D1 (`2ec4e23`): frayed never reads ahead | `test_a_property_that_is_read_through_super_runs_once`, `test_what_a_property_raises_through_super_reaches_the_program`, `test_a_read_through_super_keeps_nothing_alive`; racy `test_a_value_of_a_descriptor_is_checked`. The reviewer's C extension passes 3 of 3 |
| S2 | A module with its own `__dict__` is loaded whole, and frayed may not start | Fixed (`d12acc5`), Ruling 9 | `test_a_module_with_a_dict_of_its_own_is_left_alone`: the race is found with frayed, and the plain run passes |
| S3 | Exceptions of handlers and threads are lost; what a replaced function raises comes out of frayed | Fixed (`b0b46e3`), Rulings 3 and 16 | Handlers that drop their frame or walk the stack, `test_an_os_error_is_passed_on`, `test_a_module_that_is_imported_while_a_test_replaces_functions_is_analysed`; next to them `test_a_fault_of_frayed_is_only_recorded`. In the reviewer's script, no exception of a Python handler and no `TimeoutError` of another thread is lost, of 40 each. Lost are a `RuntimeError` of another thread (16 to 26, the gap) and what a `partial` of a C function raises as a handler (24 to 31, as on `aa4d600`: 25 to 30) |
| S4 | A lock stays locked after an interrupt | **Not on this branch**: implementer C's. The reviewer's program, 60 alarms, three runs on 3.15 free-threaded: none stays locked in plain Python, 23 to 31 on this branch, 21 to 27 on `trial-combined`, which has no work of C's. On 3.14 free-threaded plain Python leaves 29 and frayed 23, and this branch alone then hangs in the core (C1) | — |
| S5 | frayed's frame shows in more places than the guide says | Fixed for what is not a dict (`40a3538`); the guide names the other places | `test_a_method_of_another_object_is_looked_up_by_the_program`, `test_a_method_that_is_not_there_fails_on_its_line`; next to them the dict methods of `tests/test_frames.py` |
| S6 | Reference counts change, and numpy's `resize` fails | Fixed (`3c21ce2`) | `test_reference_counts_stay`, with and without frayed. The reviewer's numpy program: 6 pass and 2 fail, as in plain Python |
| S7 | numba under another name and its extension decorators don't compile | Fixed (`cce12fc`, `92de074`), Ruling 11 | `test_numbas_compilers_are_known_by_what_the_file_imports`; correct neighbour `test_what_is_not_numbas_leaves_a_function_analysed`. With numba 0.68.1 the alias and extension cases raised `TypingError` at `205e008` and pass now |
| S8 | Smaller differences | A pickled spec is equal again (`82b4333`). The guide names the debugger. **A missing module is still looked up twice**: frayed can't avoid it without wrapping the other finders | `test_specs_and_loaders_can_be_pickled_and_copied` |
| S9 | Code that holds its lock is reported | Fixed with D1 | `test_a_cached_property_is_deleted_under_the_lock`, `test_a_default_of_getattr_is_deleted_under_the_lock`; racy: the cases of S13 |
| S10 | A `__missing__` that waits for a thread is reported | Fixed with D1: its read goes through the stand-in | `test_a_missing_item_waits_for_the_thread_that_stores_it`; racy `test_a_default_that_a_missing_item_stores_is_checked` |
| S11 | After a run inside a run, correct code is reported; sessions stay in memory | Fixed (`a4ea8c9`), Ruling 17 | `test_after_a_run_inside_a_run_the_outer_one_starts_afresh`, `test_a_run_that_has_ended_is_let_go`. The reviewer's two programs pass |
| S12 | Nothing is analysed if another tool hooks into imports | Fixed (`d12acc5`), Rulings 8 and 15 | `test_a_module_whose_loader_is_wrapped_is_analysed`, `test_a_module_that_another_loader_imports_is_named`. The reviewer's program with a hook of its own: race found 3 of 3. ddtrace and wrapt themselves: not run |
| S13 | Races on values that code provides are missed without a word | Fixed with D1 | Racy: `test_a_default_of_getattr_is_checked`, `test_an_attribute_of_an_own_getattribute_is_updated`, `test_a_cached_property_is_checked`, `test_a_value_of_a_descriptor_is_checked`, `test_a_default_that_a_missing_item_stores_is_checked` |
| S14 | A correct run that looks at `None` is called incomplete | Fixed with D1 | `test_nothing_is_read_from_none` |
| S15 | A tracked read costs more than on `aa4d600` | **Partly** (`b97aee4`), see "F4" | No test: speed only |
| S16 | A wrong setting no longer stops the run | Fixed (`64b52e7`) | `test_a_setting_of_the_wrong_type_stops_the_run`; next to it `test_a_fault_while_starting_leaves_the_tests_to_run` |
| S17 | Rules can break without a test noticing | Fixed (`667067d`, `92de074`): `run` refuses "could not start" and "incomplete" unless a test asks for them. Of the 45 broken rules for which the reviewer has a program that shows the effect, 21 still apply and are caught. 9 were about code that is gone, and 15 are caught written again for the new code | The racy and correct cases of `tests/test_analysis.py`, and tests in six more files. The rest of the 151 broken rules was not run again |
| S18 | Texts that are no longer true | Fixed (`bfed466`, `a54c986`): the docstring of `on_read`, AD-4, AD-5, AD-9, the docstrings, the guide | `tests/test_docs.py`, the strict docs build |
| S19 | A recursive `+=` on a shared list is reported | Covered by the fix for S2 of the second review of 1.3 (Ruling 19) | The quiet case "an augmented assignment that runs again inside itself"; the reviewer's program: 0 races, 3 of 3 |

After the first review, the reviewer's programs that need only frayed, pytest, numpy and numba were run again at `39d0871`'s state. Where plain pytest and `--frayed` still differed, it was by one of these: a race that is there, S4, `getter-that-waits` (Ruling 2, since fixed by A), `marshal` and nested functions in a subinterpreter (Ruling 1), a finder that warns, `del` with an own `__delattr__` and a debugger (all in the guide), `njit(f)` (Ruling 11), a missing module that is looked up twice (S8), a setting of the wrong type, which frayed refuses again (S16), and a hang in the core after an interrupt (C1: 3 of 40 runs of `handler-that-walks-the-stack`, none of 40 on `trial-combined`). The 464 results of `many-kinds-of-objects` and the lines of `lines` were identical.

## Findings of the second look

Every fix of behavior has a test that fails without it.

| ID | Finding | What happened | Tests, and the racy or correct program next to them |
| --- | --- | --- | --- |
| W1 | A getter that waits for a thread which was already running is reported | Fixed (A), Rulings 2 and 21 | `test_a_getter_that_waits_for_a_running_thread_is_quiet`, six kinds of getter; racy `test_a_default_that_a_getter_stores_is_checked` |
| W2 | A race is missed if the getter stores the value itself | Fixed (A) | `test_a_default_that_a_getter_stores_is_checked`, seven kinds of getter; racy too `test_a_check_of_an_attribute_that_a_getter_fails_to_provide`; correct: the test of W1 |
| W3 | Races on a dict with its own `__getattribute__` are missed | Fixed, Ruling 22 | `test_a_check_before_a_method_of_a_dict_that_looks_up_itself`, `test_a_method_that_removes_from_a_dict_that_looks_up_itself`; correct `test_a_method_is_looked_up_once_on_a_dict_that_looks_up_itself` |
| W4 | A fault of frayed's own can end a test | Fixed, also in `linecache`, Rulings 23 and 24 | `test_a_module_whose_source_frayed_cannot_read_runs_and_is_named`, `test_races_are_reported_while_a_test_replaces_how_files_are_found` |
| W5 | Modules are named as loaded by another loader for which it isn't true | Fixed, Ruling 15 | `test_only_a_module_that_ran_without_frayed_is_named`; next to it `test_a_module_that_another_loader_imports_is_named` |
| W6 | `from numba import *` with `@vectorize` doesn't compile | Fixed | The cases `a star` and `a star for extending`; next to them `a star from numpy`. Tried with a stand-in for numba, not with numba |
| W7 | Small gaps in Rulings 8, 3 and 17 | Named in those rulings and in the guide; no change of code | — |
| S15 | The shortcut for dicts | Done, Ruling 25 | `test_nothing_is_looked_up_for_a_plain_dict` |

Of the eleven groups of rules, ten have a test now; the one about an own `__getattribute__` of a dict went with W3. 33 rules were broken one at a time, those of the ten groups and those of the new code, and a test failed for each.

The reviewer's programs, at `39d0871` and now:

| Program | `39d0871` | now |
| --- | --- | --- |
| `short` | the correct test is reported, the racy one is not | the other way round, as it should be |
| `getter-that-writes` | 20 of 50 found | 50 of 50 |
| `getter-that-waits-2` | 40 of 40 reported | 16 of 40: those that wait by an `Event` or a pool's future, which this core doesn't know. The reviewer saw none with the core of the three branches together; I have not repeated that |
| `between` | 8 of 48 reported (a hand-off through a queue in a `__getattr__`) | none |
| `dict-with-own-lookup` | 10 of 20 found | 20 of 20 |
| `getter-frames` | the warning names the program's file | it names a file of frayed's: the price of A |
| `two-tools`, `metaclasses` | | the same verdicts and calls as before |

What A does not reach: a getter or `__getattr__` written in compiled code is still taken to come after the read. With a stand-in for one (`functools.partial`), the lazy default is missed and the waiting getter is reported. The guide says so.

## On top of the other stories

This story was put on `detector-fixes`, `races-in-test-files` and `standard-sync`.

- Ruling: In the child of a fork, the end of the session closes the core too. This changes Ruling 10 in that point only - the core has no mutex any more, and without `close` the child doesn't end if a finalizer needs a lock that is held there (`test_a_forked_child_can_end_while_a_finalizer_needs_a_lock`) - cost if wrong: a finalizer runs in a child on what another thread left half done.
- Ruling: In the child of a fork, the core frees nothing, and lets go at the fork of the owners of the current test that the program still refers to (`Core.on_fork`). This replaces the ruling above and keeps what it was for - the parent had dropped these objects before the fork, so freeing them in the child ran their finalizers twice, or waited for good for a lock that a lost thread held. Nothing is freed at the end of the session there, so no lock is needed (`test_a_forked_child_runs_no_finalizer_of_the_parent`, `test_a_forked_child_can_end_while_a_finalizer_needs_a_lock`, `test_a_forked_child_finalizes_what_it_drops_at_once`, `test_in_the_child_of_a_fork_only_what_is_in_use_is_finalized`) - cost if wrong: a finalizer that a child would run without frayed doesn't run there.
- Ruling: The child keeps, and so never finalizes, an object without weak-reference support that frayed holds in a key, or from a test that left a lock held - to look through all that the core holds takes seconds per child once a test with threads has tracked a few million accesses: 150 forks in such a test didn't end in 250 s, and now take 6 s - cost if wrong: as above. The same holds for an object that only a thread-local of another thread holds: Python finalizes it at the fork, before frayed is asked, and frayed can't tell it from one that the parent dropped.
- Ruling: At the fork the core also freezes the garbage collector (`gc.freeze`), before it lets go of anything - what it lets go of can be referred to by garbage alone, as a dict of handlers is by the object that it refers back to, and the child's next collection then finalized what the parent had dropped, or waited for a lock. It comes first because a collection can run while the core is letting go: with the call at the end, 11 of 200 such cycles were still finalized on 3.15 with the GIL (`test_a_forked_child_leaves_a_cycle_that_the_parent_dropped`, `test_a_process_of_multiprocessing_leaves_a_cycle_that_the_parent_dropped`, `test_no_collection_after_a_fork_reaches_a_cycle_that_was_there`) - cost if wrong: a cycle that existed at the fork is not finalized in the child, and `gc.get_objects` and `gc.get_referrers` don't list there what is older than the fork. Also, on free-threaded Python and 3.14 the freeze goes through the whole heap: about 10 ms and 140 MB per million small objects in each child, up to 23 ms with 8 children at once; on 3.15 with the GIL it takes no time. A process whose frayed state grows without bound, to tens of millions of blocks, pays seconds per child, which it also can without the freeze.
- Ruling: In the child of a fork the core reads its dicts with `gc.get_referents` - on free-threaded Python, to copy or loop over a dict takes its lock, and a thread that the child didn't inherit may have been handed it. Without frayed, a child that copied a dict that other threads used hung 92 of 3000 times on 3.14 free-threaded and 6 of 1500 on 3.15, and never with `gc.get_referents` (`test_after_a_fork_no_dict_of_the_core_is_locked`) - cost if wrong: none known.
- Ruling: Ruling 16 covers `core/python.py` and `sync/` too, which take `sys._getframe`, `sys.getrefcount` and `weakref.ref` when frayed is imported (`test_what_a_test_replaces_is_not_called`) - a test can replace any of them - cost if wrong: frayed doesn't follow a replacement.
- The waiting getters of W1 that use an `Event` or the future of a pool are quiet now (`getter-that-waits-2`: 40 passed).
- S4 is still there. The reviewer's program leaves 15 of 60 locks locked on 3.15 free-threaded and 25 on 3.15 with the GIL, one run each, and none without frayed.

## Found outside this ticket

- **Tracked locks fail while Python shuts down.** A finalizer that uses a lock made under frayed raises `AttributeError: 'NoneType' object has no attribute 'acquired'` (`sync/locks.py`). Implementer C is rewriting `sync/`, so it is left alone.
- F6 and C4 (ticket for tracked locks): since this ticket, a foreign exception leaves `runtime.acquired` and `runtime.releasing`, so their fix has to release the lock in that case.
- Lazy initialization written as `try: return self.x` with `except AttributeError: self.x = ...` is not reported: no sequence is made for it. D1 doesn't change this.
- C22, point 2, is in the core, which implementer D is rewriting.
- F10 needed nothing from the core.

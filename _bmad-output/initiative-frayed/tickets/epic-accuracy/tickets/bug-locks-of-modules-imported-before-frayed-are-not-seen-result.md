---
title: "Locks of modules imported before frayed are not seen"
ticket: 5
status: built
interactive: false
review: "low"
baseline_revision: "912cfc67c7053fef9c6dc04f84126c4a907ed06386734a8ad309b5c671726eb9"
---

# Result

Built on `early-locks`, on top of `pr/tracked-locks` (a4b42be), and then changed after an independent review on `pr/early-locks`. That branch has `pr/same-behavior` (66e4a1a) and then `pr/finalizers` (bd5e5fd, ticket 1.10) merged in, see [With ticket 1.10](#with-ticket-110). Nothing is pushed. The way of the ticket holds: when frayed starts, every name of a module outside the standard library that has one of Python's originals gets frayed's replacement, and gets the original back when frayed stops.

- `sync/earlier.py` does the replacing, after the other patches: the three real classes, and each function that frayed has wrapped, which it learns from `Patches`.
- `modules.py` is new. It reads the names of the imported modules without loading or asking them. This was `_names` of `rewrite/hook.py`, which now uses it from there.
- The summary says that reports can be wrong, and the guide has a paragraph "Modules that are imported early".

## Verification & AC Proof

`E` is `tests/test_early_modules.py`.

| ID | Implementation | Executed Test / Command | Observed Result |
|---|---|---|---|
| BUG-01 | `sync/earlier.py`, `Patches.set_item` | E `test_a_lock_of_a_module_imported_early_hands_over`, `test_every_name_of_a_replacement_is_seen`; the program of the ticket with `-p worker` and with `-p plug`, which imports it | Pass on all four builds. At a4b42be the program reports the race on all four |
| BUG-02 | | E `test_a_race_next_to_such_a_lock_is_still_found` | The correct test passes, the racy one is reported |
| BUG-03 | `sync/earlier.py`, `session.py` | E `test_modules_with_a_lock_that_frayed_cannot_see_are_named` (without and with a worker), `test_modules_that_are_named_as_too_early_are_said_to_be_in_doubt`, `test_a_run_without_reports_names_no_module_for_them`, `test_without_a_report_nothing_is_said_to_be_in_doubt` | Pass |
| BUG-05 | `Patches.set_item`, `_put_back`, `session.py` | E `test_every_name_is_put_back` (also a run inside a run, and names that the program rebinds or deletes), `test_every_name_is_put_back_after_a_start_that_failed` (in the look through the modules, and after the patches) | Pass. The reviewer's `putback` leaves what it did before: a name in which the program kept the class, annotations read during the run, and a `mock.patch` that ends after frayed |
| BUG-06 | `modules.py`, `sync/earlier.py` | E `test_looking_through_the_modules_runs_nothing_of_the_program`: a lazy module, a module `__getattr__`, a metaclass, an object that claims a class, a `Condition` with a `__dict__` property, a name of a class derived from `str` | Pass |
| Changes by other threads | `modules.py`, `sync/earlier.py` | E `test_modules_that_change_meanwhile_are_left_as_they_are`, which changes modules, names and a class between any two lines | Pass |
| E1 | `sync/earlier.py` (`_bases_of`, `_derived`), `queues.EarlierSimpleQueue` | E `test_a_name_stays_where_a_class_is_derived_from_it`, `test_a_name_stays_where_a_derived_class_of_another_module_is`, `test_queues_from_before_are_instances_of_what_the_name_means`, `test_a_queue_of_the_original_can_be_used_by_the_name_of_the_class` | Pass |
| E2 | `sync/earlier.py` | E `test_a_tool_keeps_its_own_classes` | Pass. The reviewer's `ownlock` passes with the class and with the function |
| E4 | `locks._LockType`, `queues._earlier_class` | E `test_a_table_keyed_by_the_originals_finds_frayeds_classes`; `test_patches_are_taken_out_again` now compares by identity | Pass |
| E5, E6 | `Patches.set_item`, `sync/earlier.py` | E `test_a_module_that_the_program_drops_is_freed`, `test_the_standard_library_under_a_second_name_is_left_alone` | Pass, as do the reviewer's `dropped` and `twonames` (whose third test is a real race) |
| E7, untested rules | `sync/earlier.py` | E `test_modules_with_a_lock_that_frayed_cannot_see_are_named`, `test_modules_that_hold_unusual_things_are_looked_through` | Pass. The reviewer's `named`: 6 modules named, 2 before |
| BUG-04 | | 31 rules taken out one at a time, in a copy of the tree | Each makes at least one test of E fail |

**Trio's `test_threads.py` was not run here.** The orchestrator runs it in the VM.

Suite, format, lint, types and docs: see [Checks](#checks).

## What the summary says

Both sentences come only in a run with reports, and end in `See "Modules that are imported early" in frayed's guide.` "Not analysed, imported too early: …" comes in every run.

- For the modules of that line: "Reports about code that uses them may be wrong, as frayed may not see their locks."
- For other modules in which frayed noticed something that it can't see: "Reports about code that uses these may be wrong, as frayed can't see every lock and queue that they have: …"

## What changes for such a module

A lock that it makes later is one of the program's: it orders threads, and what the guide says about finalizers holds for it.

The reviewer's `behaviour` uses the classes in 48 ways. **11 differ from plain Python**, on all four builds (27 before this change, 12 with the reviewer's patch; 1 of 48 in a module that is imported normally, which is `dunder_class_is_lock`):

- `is` with a class that was kept elsewhere, or with the class of something made before: `type_is_early_queue`, `type_is_early_lock`, `default_is_the_global`, `queue_default_is_the_global`, `attribute_is_the_global`, `origin_of_alias`,
- `type_is_allocated_lock`: `_thread.allocate_lock` is not replaced, `_thread.LockType` is,
- `dunder_class_is_lock`: as in every module,
- `function_as_key`: a table keyed by `wait` raises `KeyError`, as functions can't take the `==` of another,
- `method_taken_from_lock`: `_acquire = Lock.acquire`, taken during the import, raises `TypeError` for a lock made later,
- `pickle_kinds`: `pickle` refuses the real `SimpleQueue` class while frayed's stands under its name.

Outside these 48:

- A class that such a module defines while frayed runs can't be derived from both its `SimpleQueue` and a class with a metaclass of its own.

## With ticket 1.10

1.10 gives each tracked lock a key, made as the lock is set up, and raises the collector's threshold while locks are taken.

**Locks and their keys.**

- A lock that an early module makes during the run is set up like any other, with its key.
- A lock made before is a real one. `with`, a `Condition` on it and a queue of that time call its own methods, so no code of frayed's asks it for a key. `Lock.acquire(lock)`, by the name of the class, did reach frayed's method and raised `AttributeError`, as the first result of this ticket said. It now goes to the original's method.
- A class derived from an early module's `RLock` that never calls `__init__` raised `AttributeError`, if the module derived it only once frayed ran: the real `RLock` needs no `__init__`, and frayed's lock was set up there. Everything is now set up in `__new__`, and the arguments are judged as the real `RLock` does, also on 3.15. The guide no longer asks such a class to call `super().__init__()`, in any module.

**Queues, semaphores and tasks.** frayed wraps the methods of the classes, so a `queue.Queue`, a semaphore and an executor from before say what is given back, like new ones. A real `SimpleQueue` from before says nothing. A thread that only takes from one keeps old objects up to the limit of 1.10: on 3.14.10t such a worker kept 500 of 4,000, the summary said that not everything was tracked, and nothing failed. On 3.14.1 it kept none.

**The collector's threshold.** A test that takes no lock of its own already ran with it raised on 1.10 alone: in an xdist worker every test, because xdist takes its test queue's lock before each, and without xdist any test that logs, because of the handler's lock. This ticket adds the locks that early modules make during the run. Of the test tools here, that is one lock of execnet, in the process of xdist that runs no test. A plugin that takes such a lock in every test raises the threshold in every test, as xdist does. All that changes is when cyclic garbage is collected, which is no new kind of difference, so no code changed for it. The guide now says that the lock can be one of `logging`, a library or a plugin.

**The collector's functions.** An early module that had run `from gc import set_threshold` set the real threshold, and frayed put the old one back as the test ended. Such a name now gets frayed's function, like the others.

**Finalizers of early libraries** (E3 of the review). The reviewer's `places/hang.sh`, with its paths changed: runs of 5 that hung within 20 s, before the merge (12d68ed) and after it.

| Test | 3.14.1 | 3.14.10t | 3.15.2 | 3.15.2t |
|---|---|---|---|---|
| finalizer, one thread | 5, 0 | 0, 0 | 5, 0 | 5, 0 |
| finalizer, four threads | 5, 0 | 5, 0 | 5, 0 | 5, 0 |
| `weakref` callback | 5, 0 | 5, 0 | 5, 0 | 5, 0 |
| signal handler | 0, 0 | 0, 0 | 0, 0 | 0, 0 |

Plain Python and the same library imported after frayed started: 0 in every cell.

**Programs of 1.10**, each with its lock or pool in a module imported before frayed, made as that module is imported ("at import", which frayed can't see) or later through the names that frayed has replaced. Runs of 6 that hung, before the merge and after it; without frayed none hangs.

| Program | 3.14.1, at import | 3.14.1, later | 3.14.10t, at import | 3.14.10t, later |
|---|---|---|---|---|
| `poolworker` | 0, 0 | 0, 0 | 0, 0 | 0, 0 |
| `condpool` | 0, 0 | 0, 0 | 5, 0 | 6, 0 |
| `sempool` | 0, 0 | 0, 0 | 1, 0 | 3, 0 |
| `takeover` | 6, 0 | 6, 0 | 6, 0 | 6, 0 |
| `reenter` | 0, 0 | 0, 0 | 0, 0 | 0, 0 |

`reenter` counts objects that are still alive: at its end 20 or 40, against 0 without frayed. 40 is also what 1.10 alone gives for the program as it is written.

`fork-cycle` (12 passed), `fork-cycle-processes` (2 passed) and `fork-inside` (1 failed, 4 passed) give the same as without frayed on all four builds.

`fork-stress`, 15 runs on 3.14.10t: 81 passed in each, and every child ended. Some children finalize what was dropped before the fork, which free-threaded Python does without frayed too. How many was compared in 30 runs each, taken in turn with 1.10 alone: a median of 3 children a run for both.

## Names on frayed's classes

A class of the program's that derives from `type(threading.RLock())` shares its names with frayed's lock. All that frayed has there beside the names of the real class is now called `_frayed_*`, attributes and methods, also on the two module loaders, which a program gets with `type(__loader__)`. `SimpleQueue` had no other names already. `test_frayeds_classes_add_no_name_that_a_program_would_use` fails for a new one.

## Rulings

- **Ruling:** a class derived from one of frayed's loaders loads as one derived from `SourceFileLoader` does, so what it loads isn't analysed - it has no core to report to, and recorded a fault inside frayed - cost if wrong: one condition in `Loader.get_code`.
- **Ruling:** frayed asks the real lock for its recursion count, no longer `self._recursion_count()` - a subclass can override that, and the real `RLock` doesn't call it - cost if wrong: none known.
- **Ruling:** the second line leaves out what the first one names, and a library such as numba would put it into every run if it came without a report - cost if wrong: one condition in `session.py`.
- **Ruling:** a module "has a class derived" from an original if such a class is defined in it, wherever it is kept (`__subclasses__`), or if one of its globals is such a class - a class in a registry calls its base by name too, and so does a module with a class that it has imported - cost if wrong: a module keeps a real class that frayed could have replaced, and is named.
- **Ruling:** the real classes are replaced also where a tool has put its own into `threading` after the module imported them - the module holds Python's own - cost if wrong: one dict in `sync/earlier.py`.
- **Ruling:** `put`, `put_nowait`, `get` and `get_nowait` of frayed's `SimpleQueue` pass on a queue that isn't frayed's - `SimpleQueue.put(mail, item)` by name raised `TypeError` for a queue made before, and `queue.SimpleQueue.put(self, item)` for a class derived before, the second also before this ticket (`test_a_queue_of_the_original_can_be_used_by_the_name_of_the_class`) - cost if wrong: one `isinstance` in each of these calls.
- **Ruling:** frayed's lock and early queue classes keep the original in `_frayed_original`, no longer in `original` - a class of the program's has their metaclass and may have an attribute `original` - cost if wrong: none known.
- **Ruling:** the `pickle` of an early module's `SimpleQueue` class gives that class back in the same process, and the real one where frayed isn't on - cost if wrong: a pickle of the class names a function of frayed's.
- **Ruling:** noticed are locks, `RLock`s and queues that exist, their classes, and `wait` and `as_completed`, where a global, a module-level `Condition`, a class attribute, a default or a closure of the module's own functions and classes holds them. Lists, dicts and objects are not looked into - that would walk the program's whole data, and the guide says that a module can go unnamed - cost if wrong: a report without that line.
- **Ruling:** "the standard library" is what `sys.stdlib_module_names` names, and frayed itself is left alone too. `__main__` is not left alone - a script that calls `pytest.main` is a module of the program - cost if wrong: one set in `sync/earlier.py`.
- **Ruling:** the names are looked at when frayed starts, once for a process. It took about 15 ms with 768 modules (numpy and numba among them) - cost if wrong: none for results.
- **Ruling:** AD-7 of the architecture has one more sentence, which now names the exception for derived classes, and its source tree names the two new files.
- **Ruling:** frayed's lock is set up in `__new__`, and has no `__init__` - the real `RLock` needs none, and judges arguments by whether a class has one - cost if wrong: a lock of a class with its own `__new__` counts as made there, not where `__init__` ran.
- **Ruling:** a method that is asked of `Lock` or `RLock` by name is a second function, which passes on anything but frayed's locks to the original; calls on a lock don't go through it - a check in each method would cost every lock operation - cost if wrong: one `__getattribute__` of the metaclass, which every look at an attribute of these two classes runs.
- **Ruling:** frayed's `gc.get_threshold` and `gc.set_threshold` carry `__wrapped__`, so the rule for wrapped functions reaches them - cost if wrong: two lines in `collector.install`.

## Independent review

Of `3186ee7`: ready after small fixes (E1 to E10). E1, E2 and E4 to E10 are settled as decided; E3 needs no code here. A lock in a global object is still not looked for: almost every module has a logger, whose handler has a lock, so the line would name them all.

The look through 800 made modules, each with 100 constants, 30 functions and 10 classes, took 0.11 to 0.17 s, against 0.14 to 0.24 s on `3186ee7`, in five runs each on a busy machine.

**Second look,** of `0004164`: ready after small fixes (S1 to S5).

- **S1,** fixed: a plugin that holds its own lock around each test kept what tests drop until the run ends. 1.10 did that by itself where the plugin is in `conftest.py`, and `begin_test` of 1.10 (646bdc2, merged in) fixes both. A test here has the plugin given by `-p`, and fails without the fix.
- **S2,** the guide: an unseen lock can hang the run, a thread that waits already as frayed starts, `_thread.RLock`, the clash of metaclasses for `RLock`, and what differs with replaced classes moved to the side effects.
- **S3,** fixed: at the exit of Python, a module that lives to the very end can again make an object of a class derived from its `RLock` or `SimpleQueue`, and use a `SimpleQueue` from before by the name of the class.
- **S4** (`__setattr__`, `__getstate__`) and ten of the eleven rules of **S5** that no test notices go into a ticket. The eleventh has a test now: a class derived from a derived one keeps the name.

## The guide's remedies

Tried with a plugin that an installed package registers, on a global lock, which frayed can't see: `-p no:NAME` removes the report, and so does naming a `-p` plugin in `pytest_plugins` of the root `conftest.py`. Both together keep the plugin's fixtures, unless its name is the name of its module: `-p no:` then blocks that too. The guide says so.

## Review

Level low, two passes of my own. Found and fixed:

- `type(member) in (classmethod, staticmethod)` called the `__eq__` of a metaclass of the program (BUG-06).
- A module with a `SimpleQueue` made while it was imported was not named (BUG-03).
- Two new tests passed without their fix: one module was also listed as too early, and in the other test the controller of xdist imported the plugin itself.

## Checks

On the final code, with 646bdc2 of 1.10 merged in, with `-n 4`:

| Python | Suite |
|---|---|
| 3.14.10t | 1427 passed, 2 skipped |
| 3.14.1 | 1427 passed, 2 skipped |
| 3.15.2 | 1431 passed |
| 3.15.2t | 1431 passed |

`ruff format --check`, `ruff check`, `mypy --strict` and `zensical build --strict` are clean. The new names cost nothing: `with lock:` takes as long as before, and `with rlock:` as long or less, up to 12% less on 3.14.1.

The reviewer's programs, on all four builds:

- `aroundtest` now gives what 1.10 alone gives: only its real race fails. Before the merge, `test_gone` failed too.
- `atexit_real` gives what plain Python gives in each of its seven uses.
- `behaviour`: all 48 pass in plain Python, 11 fail with an early module, as decided, and 1 with a module imported after frayed, as before.
- `hang.sh`, 5 runs of each of its four tests: none of the new code hung. 1.10 alone (bd5e5fd) hung in all 5 runs of the `weakref` callback on each build.

Of the second look's fixes, at `c3f4f38`:

- `byclass` differed from plain Python in two uses fewer than on `0004164`, both by the new names, and in none more.
- `oldlock` hung where it hung on `0004164`. `waiting` and `rlock_direct`, run on 3.14.1 only, failed as they did.
- The new tests for S3 and S5 were each tried without the rule that they cover, on 3.14.10t, and failed then.

At the first merge of 1.10, both programs of the ticket passed on all four builds, and the reviewer's `ownlock`, `dropped`, `twonames`, `named` and `putback` gave the same on each as before it.

The five new tests of E were each tried on copies of the tree without their fix, on 3.14.10t and 3.15.2. Each fails on at least one of the two, apart from the one on what queues and semaphores say, which only records what already held. The two rules on arguments show on 3.15 only, as 3.14 takes any argument of an `RLock`.

## Open

- Between the look at a name and the assignment to it, at the start and at the end, another thread can assign the same name. That assignment is then lost. Python has no operation that does both in one.
- What frayed still does not see is in the guide: locks and queues that exist, and classes that are kept elsewhere than in a name of the module.
- A class of the program's can't derive from both `type(threading.RLock())` and a class with a metaclass of its own, such as `abc.ABC`: it raises `TypeError: metaclass conflict`, and without frayed it doesn't. This holds for every module, not only early ones. The guide says so.
- A subclass of `RLock` with a `__setattr__` of its own is also called for frayed's attributes. One that refuses names it doesn't know raises.

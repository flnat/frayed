---
title: "frayed architecture spine"
template: arch-spine
version: 1.0.0
status: final
created: "2026-12-27"
updated: "2026-12-29"
sources:
  - docs/brief.md
  - _bmad-output/initiative-frayed/initiative-frayed.md
---

# frayed architecture spine

## Context and inherited invariants

This fixes what the five epics in the [initiative ticket](../initiative-frayed.md) must agree on. The ticket holds the targets (OKR-1 bugs caught, OKR-2 false alarms, OKR-3 slowdown) and the invariants (INV-1 to INV-5).

The riskiest decisions were tried in a [throwaway spike](spike/spike_scenarios.py) on free-threaded CPython 3.14.10. Decisions marked **tested** rest on it. The spike calls the detector by hand, so automatic rewriting of real code is still unproven and is the first thing E01 has to show.

## Design paradigm and boundaries

frayed is an event pipeline. Rewritten code and patched synchronization classes emit events, the core decides, and the plugin reports.

```mermaid
flowchart LR
  P[plugin] --> RW[rewrite]
  P --> S[sync]
  P --> RP[report]
  RW -. generates code calling .-> RT[runtime]
  RT --> C[core]
  S --> C
  RP --> C
  S --> G[collector]
  C --> G
```

| Module | Owns | Must not know about |
|---|---|---|
| `frayed.plugin` | pytest hooks, options, installing and removing everything | how races are detected |
| `frayed.rewrite` | import hook, `ast` changes, finding sequences | threads |
| `frayed.runtime` | helpers that rewritten code calls; working out which object an access touches | pytest |
| `frayed.sync` | patches for `threading`, `queue` and `concurrent.futures` | rewriting |
| `frayed.collector` | the garbage collector's threshold, and which tracked locks are taken (AD-14) | clocks, events, pytest |
| `frayed.core` | clocks, access history, the verdict | `ast`, pytest, which class sent an event |
| `frayed.report` | text, de-duplication, ignore rules | clocks |

## Invariants and decisions

### AD-1 — A report is a sequence that another thread can interrupt

- **Binds:** E01, E02, E03, E04
- **Prevents:** one epic reporting every unsynchronized access while another reports only bugs.
- **Rule:** For Python objects, a report needs a *sequence* (a check or read, then a dependent write or use of the same location in the same thread) and a *write* to that location in another thread. The write is reported unless it is ordered before the read or after the end of the sequence, or unless the reading thread started that thread after the read, itself or through threads that it started, and it handed back before the end, as a helper that is started and joined does. Three kinds exist: read-modify-write, check-then-act and check-then-use. For check-then-use, the other write must be able to undo the check: remove the key that was found, or, for an attribute or a shared variable that was tested, set it to `None` or delete it. Where the later use needs an item of a value that was found true, an empty container, `0` or `False` undoes the check too, and where it divides by the value, `0` or `False`. A write that takes nothing away, as a first value or `None` over `None`, undoes nothing. For check-then-act, another thread making the same check counts as a write: it may have found a value already, but with other timing it would have written.
- **Why:** single dict and list operations are already safe in free-threaded CPython. The sequence is the bug.

### AD-2 — Two clocks per thread and per task (tested)

- **Binds:** E01, E03, E04
- **Prevents:** missing sequences whose steps are each locked, but separately.
- **Rule:** Each thread, and each task of a pool (AD-10), keeps two vector clocks. The *full* clock advances on locks and hand-offs, the *hand-off* clock on hand-offs only: start/join, queue, future, event, condition, semaphore, barrier.
  - **Unsynchronized:** the full clock does not order the write and the sequence.
  - **Split lock:** the full clock does order them, but the hand-off clock does not; both ends of the sequence hold the same lock from *different* acquisitions, and the other write holds that lock too.
- **Why:** one clock with locks included misses split locks whenever the threads happen not to overlap. One without locks raises false alarms on objects passed through a locked list.

### AD-3 — Sequences are found in the source and confirmed at run time

- **Binds:** E01, E03
- **Prevents:** pairing an unrelated read with a later write.
- **Rule:** The rewriter finds sequences within one function and records which reads belong to which write. At run time, a pair counts only if both touched the same location and belong to the same call. When several checks qualify, the latest one starts the sequence. A check no longer counts once its own thread has written the location. A later look at a value settles what an earlier one found, and a read that only asks about a value, or whose failure the code handles, ends no sequence.
- **Why:** "latest check wins" is what keeps correct double-checked locking quiet (tested).

### AD-4 — Track all writes, but only the reads that start a sequence

- **Binds:** E01, E03, E04
- **Prevents:** paying for reads that can never appear in a report.
- **Rule:** Rewrite every write to an attribute, item, global or closure variable, and every known mutating method call, except in the body of a function or class that a known decorator compiles from its bytecode. Rewrite a read only when it belongs to a sequence. Writes to `self` inside `__init__` do not count as the interrupting write. Neither does a write that creates a variable: a global assigned in the module body, or a closure variable assigned before the inner function that shares it exists.

### AD-5 — Rewriting preserves evaluation order

- **Binds:** E01, E03, E05
- **Prevents:** breaking INV-1 (same behavior).
- **Rule:** An access runs in the program's own frame, so that warnings, tracebacks and `sys._getframe` name the user's line. The read of an attribute or item is recorded just before it, so one that isn't there counts as read too, and that of a variable just after. frayed never reads a value of the program ahead of the program. A write is recorded once it worked. Stored attributes and dict items are written through a stand-in for the object, which records too, because Python evaluates the object once and there are no temporary variables. So `x.n += 1` is also read through it, and recorded after the read. So is a value that code of the program can provide, because such code can wait for the thread that stores it, or store it itself: an attribute of a class with a `__getattr__` or `__getattribute__` written in Python, or with a class attribute whose `__get__` is, and an item of a dict with a `__missing__` of its own. There, and in a dict method, which frayed looks up and calls itself, frayed's frame stays. Other objects look up and call their own methods. Helpers are constants of the code, not names of the module. The rewriter mangles private names. Rewritten code is never cached.
- **Scope:** modules under the pytest root directory, except virtual environments. `frayed_packages` overrides this.

### AD-6 — Test files go through pytest's own rewriter (tested on pytest 9.2.0)

- **Binds:** E01, E03
- **Prevents:** two import hooks competing for the same file.
- **Rule:** For test files, frayed's changes run just before pytest's `rewrite_asserts`, in the same pass. The insides of `assert` statements are the exception: they are changed right after it, so that pytest's messages stay the same. An assert that can't be matched afterwards is left alone and counted as an incomplete analysis. That function is private. If it is missing or its signature changes, frayed skips test files and says so. Files rewritten by frayed never share a bytecode cache with normal runs, either pytest's or Python's.

### AD-7 — Patch before user code is imported

- **Binds:** E01, E03
- **Prevents:** `from threading import Lock` picking up the untracked class.
- **Rule:** Patches go in during `pytest_load_initial_conftests` and come out when the session ends. First-party modules imported before that point are listed in the summary as not analysed. Modules imported before that point, other than the standard library's, get the replacements under the names by which they hold the originals, except for an original that the module has derived a class from. Replacement classes pass the same `isinstance` checks as the originals.

### AD-8 — Standard-library internals stay invisible (tested)

- **Binds:** E01, E03
- **Prevents:** two unrelated `queue.put` calls seeming to order two threads, and correct code that runs under a lock of the library being reported.
- **Rule:** A lock that `threading`, `queue`, `concurrent.futures`, `logging` or `unittest.mock` makes for itself keeps others out and orders nothing: a write that holds it can't come between the ends of a sequence that held it all along, and it neither orders two threads nor counts as a split lock. One thing orders through such a lock: a program that takes the lock of a `queue.Queue`, directly or with one of its conditions, receives from every earlier `put` of that queue, and one that takes it in `with q.all_tasks_done:`, to wait for the tasks, also from every `task_done`. So a queue class that takes its own lock does not order its workers. The locks inside an `Event`, a semaphore or a future of the standard library stay the original ones, because no code of the program runs under them. In a subclass of the program it can, and a `Barrier` runs its action under its lock, so those are tracked. The lock of a bare `Condition()` counts as created by whoever made the condition, and a lock that a mock passes on or `mock.patch` makes counts as the program's. A lock that another module of the library makes for itself orders like one of the program: frayed can't tell whether it is how the module hands something over, and rather misses a race (INV-4). What `threading`, `queue`, `concurrent.futures` and `logging` make for themselves, such as the conditions of a queue, orders nothing either. Their meaning is modelled instead: `put` comes before `get`, `set` before `wait`, `set_result` before `result`. Each such object has one merged clock, or a few where one would order what never is ordered: a barrier has a new one for each round, and a queue one each for its items, its tasks and its shutdown. A merged clock can order too much, which causes a miss and not a false alarm (INV-4).

### AD-9 — A location is an owner plus a key

- **Binds:** all
- **Prevents:** a reused memory address linking two unrelated objects.
- **Rule:**

| Access | Owner | Key |
|---|---|---|
| `obj.name` | the object | the attribute name |
| `d[k]` | the container | `k`, compared by value for `str`, `bytes`, `int`, `bool`, `float`, `None` and tuples of these; by identity otherwise |
| whole container (`clear`, iteration, `len`) | the container | a marker that overlaps every item, and no attribute |
| global | the module's dict | the name |
| closure variable | a token made by the enclosing function call | the name |

- **Left out (INV-4):** thread-local objects, properties, and classes with their own `__setattr__`. Their data can belong to a different object in every thread. What is read through `super()`, which stores nothing. Other values that code provides, as `__getattr__` and `cached_property` do, are tracked like stored ones.

- **Lifetime:** use a weak reference where the type allows one. `dict` and `list` do not, so keep a strong reference. The thread that first used the object keeps it and looks at it again while the test runs. Once only frayed refers to it, plain data is dropped at once, because that runs no user code: built-in containers that hold nothing but built-in values, classes, members of an enum and more such containers, as far as the first 32 values show, and nothing that something else refers to and can change. A set or frozenset with a weak reference isn't plain, nor is a member of an enum with its own `_missing_`. Anything else waits for the end of its test (AD-11): its finalizer can need something that the program is using at that moment and that frayed can't see, such as a queue that serves as a pool or the set that a loop goes over. Above 500 such objects or about 256 MB of them in one test, or 10,000 things that wait for the end of a test, no more are kept until the test ends, and none for a thread that still keeps as much of ended tests (AD-11): accesses to further ones go unrecorded, and the summary says so. The size of a dict or list is estimated from the values that are looked at. What is kept for an item whose key object is gone is dropped while the test runs, except what `clear` compares with, and except keys that also hold an object. An equal string or number names the same item later, so what is kept for those stays. While no other thread is running, writes are compared but not recorded, because every later thread starts after them. A read that only looks at a value is left out until the test has started a thread, a second thread has used something tracked in it, or the test's own thread has handed something over while another one was there. A thread that only exists does not count, nor do the locks and hand-offs of others and what comes between two tests: in each worker of pytest-xdist, a thread receives the next test at any time. What is kept only for such reads has a room of its own: 250 objects, also those that the program still uses, and half of the bytes above for those that it has dropped. An object that is written as well gives its place back. Access history is cleared after each test. Clocks from before that point then count as empty, because they could only order forgotten accesses.

### AD-10 — One event interface, two cores

- **Binds:** E01, E03, E04, E05
- **Prevents:** the Rust core behaving differently from the Python one.
- **Rule:** Everything reaches the core through the interface in the Contract index. A write of the very object that was just read, as `+=` on a list makes it, is sent as `Effect.SAME`: it ends its sequence like any other write, but two such writes don't break each other. The Python core stays as the reference and the fallback. One shared set of event traces, with expected verdicts, must pass on both. No other module may import a specific core. A task of a pool is a thread of its own to the core. It takes over from whoever submitted it, not from the tasks before it. Locks and lifetimes stay with the thread.

### AD-11 — The core takes no lock, and chooses when user code can run

- **Binds:** E01, E03, E04
- **Prevents:** deadlocks and endless recursion inside the detector.
- **Rule:** The core takes no lock of its own, because a signal handler, a finalizer or a garbage collection can run at any point of it. Clocks belong to one thread. What threads share is changed by single operations that CPython documents as safe without the GIL, which the module names, or by rebinding one attribute, and an access is recorded before it is compared. During a test, the core drops only plain data (AD-9), which runs no code of the program, so it can do that anywhere. Anything else that only frayed still refers to is dropped at the end of its test, while no tracked lock is taken: with the GIL by the thread that ends the test, without it by the thread that kept it, if it ends the test or has ended, and else at its next `on_given_back`: after it gave back a permit or an item, before it takes its next item, or as it starts a task. Not at other events, and not as it releases a lock, after which it may hold what it took under it. Old objects go while the thread holds no lock and none is taken that was taken since the last test ended. A test begins with `begin_test`: what the thread that runs it holds by then, such as the lock of a plugin that has its own around each test, counts as taken before the test, and what another thread holds then does not. The end of a test drops nothing of that while a lock that was taken during it still is, and what then waits is never freed if that lock is never let go of. A lock that no longer exists holds nothing back. Without the GIL, no other thread looks at a kept object while tests run; only the end of the session drops what other threads kept, if no lock is taken then. The reference that a look holds for a moment can be the last one, and free-threaded CPython then hands what the object refers to back to the thread that made it, which finalizes it at any point, also under a lock. In the child of a fork the core frees nothing that only frayed refers to, because the parent finalizes that, and lets go of what the child still uses, so that the child finalizes what it drops itself. It takes these from what the threads keep and not from the tables that all threads write to: a thread that the child didn't inherit can have held the lock of a table at the fork. The core asks whether an object is gone without taking a reference to it (`is_dead`), because that one could be the last. The core never calls `__eq__`, `__hash__`, `__repr__` or anything else a user can define, also not of a metaclass: it compares classes by their addresses. Accesses raised while a thread is already inside frayed are ignored. Acquisitions, releases and hand-offs raised there still count.

### AD-12 — Races fail tests

- **Binds:** E01, E02, E03
- **Prevents:** reports that nobody notices in CI.
- **Rule:** A race fails the test during which it was found. `--frayed-report=warn` only lists it. The same pair of code locations is listed once in the summary, with the number of tests; every test that hits it fails. `# frayed: ignore` on either line hides it. Under pytest-xdist, each worker analyses its own tests and the main process merges the results.

### AD-13 — Objects handled by C use a stricter rule

- **Binds:** E05
- **Prevents:** weakening AD-1 to fit NumPy.
- **Rule:** For types named in a rule file, any two unordered accesses are reported when at least one writes; no sequence is needed. Rule files are data only (TOML) and say which arguments a call reads and writes.

### AD-14 — No collection starts under a program's lock, within a limit

- **Binds:** E01, E03, E04
- **Prevents:** a program that never hangs hanging under frayed (INV-1), because a collection that frayed's own allocations start runs a finalizer that takes a lock which the thread holds already.
- **Rule:** From the first tracked lock that a test takes, except the one that a plain `queue.Queue` takes for its own calls, under which frayed takes no memory, `frayed.collector` raises the collector's first threshold to one and a half times a *valve*: ten times the program's first threshold, and without the GIL at least an eighth of the memory blocks that the last collection left in use. It restores the threshold as a test ends with no tracked lock taken. A thread that releases its last tracked lock collects by hand once more than the valve has piled up: without the GIL a full collection, with it one of the young objects, and a full one after allocations of a quarter of the memory blocks. The program reads and sets its own thresholds. frayed never enables or disables the collector, and a forked child gets the program's threshold back. When the program takes the lock of a plain queue itself, frayed records under it, so a collection that is nearly due is put off until the lock is released. A finalizer that runs inside frayed's code and has waited 5 s for a tracked lock is named.
- **Why:** this keeps collections out of all the places where frayed takes memory, also for finalizers that frayed never rewrites: those of libraries, callbacks of weak references and `weakref.finalize`. Putting single finalizers off, or running them on another thread, changed their order or missed some ([design](../tickets/epic-find-sequences/tickets/design-finalizer-locks.md)). With the collector switched off, garbage would pile up without end while a lock is used as a signal. The threshold is set once per test and not once per lock, because free-threaded CPython stops all threads to change it.
- **Left open:** a collection that does start under a lock once very much has piled up, and, on free-threaded 3.15, a finalizer that another thread's last reference hands to the thread that made the object.

## Consistency conventions

| Concern | Convention |
|---|---|
| Vocabulary | *location*, *sequence*, *interrupting write*, *hand-off*, in code and in reports |
| Code locations | Integer site ids, resolved to file, line and function only when reporting |
| Time | Events are ordered by clocks, never by wall-clock time |
| Configuration | pytest options, plus `frayed_*` keys in the pytest configuration. No separate file |
| Internal errors | Caught where user code meets frayed, counted, and shown in the summary (INV-5) |
| Tests of the detector | Never rely on lucky timing: a scenario must give the same verdict on 30 runs out of 30 |
| Type hints | All of `src/frayed` passes `mypy --strict` |

## Stack

Versions are current as of 2026-12-27.

| Name | Version | From |
|---|---|---|
| CPython | 3.14 and 3.15, each with and without the GIL | E01 |
| pytest | 9.2 | E01 |
| uv, ruff, mypy | 0.13, 0.17, 2.5 | E01 |
| Rust, PyO3, maturin | 1.101, 0.30, 1.17 | E04 |

frayed's only runtime dependency is pytest. E01 to E03 ship as pure Python. The switch to maturin happens in E04.

## Structural seed and operations

```text
pyproject.toml
docs/site/        # the published documentation
src/frayed/
  plugin.py  session.py  report.py  runtime.py  collector.py
  rewrite/        # import hook, transformer, sequence finder
  sync/           # one file per patched module, and earlier.py for modules imported before
  modules.py      # the imported modules, for rewrite/ and sync/
  core/           # events.py (the interface), python.py
  rules/          # E05
tests/
  scenarios/      # small racy and fixed programs, run through pytest --frayed
  traces/         # event traces and verdicts shared by both cores (AD-10)
benchmark/        # E02
rust/             # E04
```

CI runs ruff, mypy and the tests on 3.14 and 3.15, both builds, on Linux, plus free-threaded 3.14 on macOS after a merge. Pull requests, releases, documentation and dependency updates work as in py-pnet. frayed runs locally and sends nothing anywhere.

**Cost so far:** the spike's Python core took 1 to 1.4 µs per tracked `+=` with one thread and 2 to 2.3 µs with four, without the rewriting helpers. OKR-3 can't be judged from that; E03 measures it on real projects.

## Contract index

| Contract | Status | Owning epic | Canonical path |
|---|---|---|---|
| Event interface | Settled in E01 stories 1 and 2 | E01 | `src/frayed/core/events.py` |
| Event traces | Settled in E01 story 1; see `tests/test_core.py` | E01 | `tests/traces/` |
| Benchmark entry | Open | E02 | `benchmark/` |
| Rule file | Open | E05 | `src/frayed/rules/` |

```python
class Core(Protocol):
    def register(self, sequences: Mapping[int, Starts]) -> None: ...
    def new_channel(self, lock: object | None = None, orders: bool = True) -> Channel: ...  # `lock` for the channel of a lock
    def on_read(self, owner: object, key: Key, site: int, call: Hashable | None = None) -> None: ...  # before or after the read, see AD-5
    def leaves_out(self, site: int) -> bool: ...         # whether that read can go unreported for now (AD-9)
    def on_untracked_read(self, site: int, call: Hashable | None = None) -> None: ...  # that line reads something untracked
    def on_write(self, owner: object, key: Key, site: int, effect: Effect = Effect.SET, call: Hashable | None = None) -> None: ...  # after the real write
    def on_acquire(self, lock: Channel) -> None: ...     # after the real acquire
    def on_release(self, lock: Channel) -> None: ...     # before the real release
    def on_send(self, channel: Channel) -> None: ...     # before start, put
    def on_prepare(self, channel: Channel) -> Prepared: ...  # what of on_send takes memory
    def on_pass(self, channel: Channel, prepared: Prepared) -> None: ...  # the rest of it
    def on_exit(self, channel: Channel) -> None: ...     # as a thread ends, for join
    def on_receive(self, channel: Channel, start: bool = False) -> None: ...  # after join, get; `start` in a new thread
    def on_given_back(self) -> None: ...                 # where a thread is likely to hold nothing that others wait for (AD-11)
    def on_worker_starts(self, serial: bool) -> None: ...  # in a new worker of a pool, before its initializer
    def on_worker_ready(self) -> None: ...                 # after it: tasks start from here
    def on_begin_task(self, submitted: Channel, work: int | None) -> None: ...  # receives the submission, then picks the identity
    def on_end_task(self) -> None: ...                     # the thread takes in what the task knows
    def on_reach_own(self) -> None: ...                    # the task reaches what belongs to its thread
    def take_races(self) -> list[Race]: ...              # after each phase of a test
    def reached_a_limit(self) -> bool: ...               # whether some accesses went unrecorded (AD-9)
    def begin_test(self) -> None: ...                    # as a test begins, in its thread: what that holds now, the test doesn't leave taken (AD-9)
    def end_test(self) -> None: ...                      # forgets every access
    def on_fork(self) -> None: ...                       # in the child of a fork, only `close` follows
    def close(self) -> None: ...                         # the last call, frees what still waits
```

This keeps the brief's four calls. `on_send` and `on_receive` cover thread start/join and every other hand-off. `on_given_back` orders nothing. The workers of `ThreadPoolExecutor` and `InterpreterPoolExecutor` and their tasks have events of their own. A worker keeps two identities for each function that its tasks run, up to eight functions, and gives a task one whose last access it comes after where it can, so that runs that the program orders use up nothing. A task takes over the identity of a worker that has ended, if it comes after what was done with it, so that clocks don't grow with every pool. A thread that has just started goes on with the identity of an ended thread if its hand-off clock knows that end, so that clocks grow with the threads that run at once and not with all that a test starts. It doesn't if a thread that started it has read something in between that did not come after that end, because a write of the new thread would then be excused as a helper's. A worker of a pool gives such an identity back, because its tasks would come after all that is recorded under it. `on_given_back` comes before `on_begin_task`: what a finalizer of an old object does there is the worker's, not the task's. A new thread takes over from its starter with `on_receive(channel, start=True)`, and only that event tells who started a thread, whatever the new thread did before it. The end of a thread is `on_exit`, because the finalizers of its thread-local data run after its last event: what it hands over covers them, and the core keeps the thread's state until they have run. The core gets the lock that a channel is for, so that it can tell whether it still exists, and keeps no lock alive. A channel made with `orders=False` stands for a lock that only keeps others out (AD-8). A hand-off can come in two parts, `on_prepare` and `on_pass`, for a `put` that only hands over once the item is in: a garbage collection that started then, under the queue's lock, could run a finalizer that needs that lock. So `on_pass` takes no memory that could start one, unless the thread has received something since `on_prepare`. `call` names the call of the program's code that an access belongs to (AD-3); a core that gets none finds it out itself. `register` passes in the sequences the rewriter found. The core makes a `Channel` for each lock or hand-off and is the only one to look inside it. `effect` says what a write leaves true of its location: set, removed, the very object that it read (`SAME`), or, for an attribute or a shared variable, `None`, empty or another false value, and the key `ALL_ITEMS` stands for a whole container.

## Capability map

| Epic | Lives in | Governed by |
|---|---|---|
| E01 Find sequences | all modules, first version | AD-1 to AD-12 |
| E02 Benchmark | `benchmark/` | AD-1, AD-12 |
| E03 Accuracy | `sync`, `rewrite`, `report` | AD-2 to AD-9, AD-12 |
| E04 Speed | `rust/`, `core` | AD-4, AD-10, AD-11 |
| E05 C boundary | `rules`, `runtime` | AD-9, AD-13 |

## Explicitly deferred decisions

| Decision | Settled in | When |
|---|---|---|
| Whether split-lock reports stay on by default. Some code looks up under a lock, computes outside it and stores under it again on purpose | E03 | After the first run on real projects |
| Iterating a container while another thread changes it | E03 | When the benchmark shows how often it occurs |
| Synchronization built by third-party libraries | E03 | When a real project needs it |
| Rust wheel targets, and whether one wheel can serve several free-threaded versions | E04 | At the start of E04 |
| Overlapping NumPy views | E05 | In E05's own design |

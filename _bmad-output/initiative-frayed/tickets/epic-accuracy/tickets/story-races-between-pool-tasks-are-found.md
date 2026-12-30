---
id: 4
type: story
title: "Races between pool tasks are found"
parent: epic-accuracy
covers: [E03-REQ-09]
invariants: [INV-1, INV-4, INV-5]
context: [_bmad-output/initiative-frayed/arch-spine-frayed/arch-spine-frayed.md]
after: [1, "1.4", "1.10"]
refined: true
hitl: false
risk: high
---

# Races between pool tasks are found

## Description

The core tracks threads, not tasks. Two tasks that one worker runs one after the other count as ordered, so a race between them is found only if two workers happen to take them. A worker also passes on what it has heard from every submitter, so threads that share a pool count as ordered.

After this story, a task comes after what its submitter did before `submit`, after what the worker's initializer did, and after what it waits for itself. It does not come after the tasks its worker ran before, unless it reaches for something that belongs to that worker. In short: **frayed judges two tasks of one worker as it judges two tasks of two workers today.**

Pools: `ThreadPoolExecutor` and `InterpreterPoolExecutor`. `multiprocessing.pool.ThreadPool` follows in ticket 6. Threads of the program's own that take jobs from a queue, and executors of its own that run stdlib work items on their own threads, stay as they are.

## The Way

Tried on branch `trial/pool-tasks` (0e29e8b), which is to be thrown away. Its programs are in `trial-3.4/` there. All 82 give the verdict that their name expects in 30 of 30 runs on 3.14t and 3.14 with the GIL, and in 5 runs on both builds of 3.15.

### A task is a logical thread

The core keeps two things apart: the **thread** (who holds locks, whose lists keep objects alive) and **who an access or a hand-off is** (one field, `me`). Outside pools they are the same.

A task starts with:

- what it was submitted with, received as a start (`born` names the submitter),
- what the worker's initializer learned, without what the worker's starter gave it,
- the worker's own step after the initializer,

and with empty caches of reads. When it ends, the worker's thread takes in all that the task knows, so `shutdown`, `join` and finalizers on the worker see it.

### Identities

A new identity for every task would make clocks and access history grow with the number of tasks. Each worker therefore keeps a few, and gives a task, in this order:

1. one **of the same function** whose last access the task already comes after (nothing is lost),
2. if the function has fewer than two: one of another function that the task comes after, or else a new one,
3. else the one of the function that was used longest ago. The two then count as ordered, which is a miss and never a false alarm.

"Function" is the code object of what was submitted, looked up through `partial`, bound methods, `Context.run` and `mapstar`, without calling code of the program. A worker tells 8 functions apart; further ones share. A pool with `max_workers=1` or `processes=1` has one identity, so its tasks are ordered.

So two tasks of one worker are compared if they run different functions, or are two runs of one function with no unordered run of it between them. Runs that the program orders anyway use up nothing.

### What the same worker really orders

Data that only one worker can reach can't move to another, so ordering it is sound. A task comes after everything its worker has run from the moment it

- reads an attribute of a `threading.local` or `_thread._local`, also in a library that is not analysed (frayed replaces the class),
- calls `get_ident`, `get_native_id` or `current_thread` from code outside the standard library,
- or, as it starts, finds a context variable that differs from what the worker had before its initializer,
- or, as it starts, finds its worker holding a lock that an earlier task took.

### Pools

- **Executors:** around `_worker`, `WorkerContext.initialize` and `_WorkItem.run`.
- **`ThreadPool`:** ticket 6.

### Requirements the trial found

- Nothing frayed adds in front of a task may raise. The task has not started, so nobody else ends its future. In the trial an `AttributeError` there hung every test.
- The stand-ins for `get_ident` and `get_native_id` must not bind as methods (a plain function does, and `class C: ident = threading.get_ident` then raises `TypeError`), and must pickle by name.
- The stand-in for `threading.local` must show the same name. The trial doesn't. A plain local made before frayed is not an instance of it (see the notes).
- `concurrent.futures.interpreter` must not be imported only to patch it. The trial does, and the put-back test notices.
- Modules imported before frayed get the stand-ins too, as they get the lock classes (ticket 3.5). Existing Python subclasses of `_local` need the hook patched onto them.
- Programs without a pool should not pay for the hooks. In the trial a read of a thread-local goes from 25 ns to 160–250 ns and `get_ident()` from 18 ns to 230–300 ns, pool or not. Add the hook to the `local` class only when the first pool worker starts, and let the `get_ident` stand-in look at one flag before anything else. Not tried yet: if it can't work, the implementer asks before building something else.

## Acceptance Criteria

Each program runs 30 times on 3.14t and 3.14 with the GIL.

- **TSK-01 — One worker:** WHEN two tasks of a pool race and are different functions, or consecutive runs of one function, frayed shall report it, whether one worker runs them or two. Two quick tasks that each run an unlocked `self.count += 1` are reported 30 of 30, the locked version 0.
- **TSK-02 — Shared pool:** WHEN two threads that share a pool of more than one worker race outside its tasks, frayed shall report it, for both kinds of executor.
- **TSK-03 — Worker started mid-sequence:** WHEN a pool starts a worker while a thread is in a read-modify-write, and runs another thread's racing task on it, frayed shall report it.
- **TSK-04 — The worker's own data:** WHILE tasks share only what belongs to their worker (thread-locals, also in a library that is not analysed; dicts keyed by ident or thread name; attributes of the current thread; context variables; an event loop or decimal context of the thread), frayed shall not report them.
- **TSK-05 — Serial pools:** WHILE a pool has one worker at most, frayed shall not report its tasks against each other. A pool of four of which one has started is not serial.
- **TSK-06 — Order through the pool:** frayed shall not report what is ordered by `map`, `as_completed`, `wait`, a done callback, `shutdown`, `cancel`, a task that submits and waits, a semaphore, queue or event that an earlier task fed, a lock that one task takes and a later one releases, or `asyncio.to_thread` between two tasks.
- **TSK-07 — Submit inside a sequence:** WHEN a thread submits a task in the middle of a sequence and waits for it, frayed shall not report it, whether or not the worker existed before. Today it does if the worker existed.
- **TSK-08 — Same behaviour:** WHILE a program runs under frayed, the stand-ins shall behave like the originals (see the requirements above), and all shall be put back when frayed stops.
- **TSK-09 — Cost:** 100,000 short tasks shall take at most twice the time and memory that they take without this story, measured on an idle machine. A program without a pool shall pay nothing that a user would notice: at most 25 ns for each call of `get_ident` or read of a thread-local, and nothing for a tracked update.
- **TSK-10 — One interface:** the new events shall be in `core/events.py`, with traces that both cores must pass.
- **TSK-11 — Guide:** the guide shall drop "frayed sees threads, not tasks" and what it says about executors, and shall name the misses and false alarms below.
- **TSK-13 — A resource pool in a list:** WHEN a task takes an object out of a `list`, `set` or `deque` with `pop` or `popleft`, frayed shall order it after all that its worker ran before.
- **TSK-12 — Regression tests:** each criterion shall have a test that fails without its change.

## What Stays a Miss, and Why

| Miss | Why |
|---|---|
| Runs of one function with another unordered run between them: `add(x)`, `add(y)`, `add(x)` | Two identities per function. A third costs about half again as much on a shared location (measured with plain rings of 2, 3, 4). |
| A pair in which the later task has touched a thread-local, asked for its thread's identity, or started on a worker with a changed context variable | The price of not accusing the worker's own data. It orders everything, not only that data. |
| All tasks of a worker after one leaves a context variable set (a request id, `decimal.getcontext()` used once) | frayed can't see which variable a task reads. |
| More than 8 functions on one worker | They share. |
| Own worker threads that take jobs from a queue | A thread, not a pool: unchanged. |
| A custom executor that calls `_WorkItem.run` on its own threads | Unchanged. |

## False Alarms

**Already reported between two workers today, now also on one** (so each run, not only some):

| Correct pattern | What is done |
|---|---|
| An object handed from task to task through a `list` or `deque` (a resource pool) | TSK-13. In the trial (`FRAYED_TRIAL_TAKES=1`) this silences the program and loses no racy one. It helps only on one worker; the guide already names the general case. |
| A task that polls a plain flag which an earlier task set | **Can't be told from a race.** At the level of accesses it is the race the ticket is about: read what an earlier task wrote, then write. A rule that orders on such a read would miss `count += 1`. Name it in the guide. |
| A finalizer of an earlier task's object, run by a collection inside a later task | Ticket 1.11. Its idea (the start of a finalizer comes after every earlier access to the object) covers tasks. Add this program there. |

**New, because today one worker is one thread:**

| Data that belongs to a thread in a way frayed can't see | What is done |
|---|---|
| Thread-local storage of a C extension, reached without `threading.local` or `get_ident` | Guide. No rule can see it. |
| A plain `threading.local()` object made before frayed started, in a module imported early | Guide. Subclasses can be hooked, plain objects can't. The summary names such a module, as it does for a lock that frayed can't see (ticket 5), if the run used a pool. |

## Change to AD-10, and Other Decisions

**AD-10**, Contract index, new events:

```python
def on_worker_starts(self, serial: bool) -> None: ...  # in a new worker of a pool, before its initializer
def on_worker_ready(self) -> None: ...                 # after it: tasks start from here
def on_begin_task(self, submitted: Channel, work: int | None) -> None: ...  # receives the submission, then picks the identity
def on_end_task(self) -> None: ...                     # the thread takes in what the task knows
def on_reach_own(self) -> None: ...                    # the task reaches what belongs to its thread
```

The trial has `on_begin_task` and `on_place_task` as two events; one is enough.

Text to add: "A task of a pool is a thread of its own to the core. It takes over from whoever submitted it, not from the tasks before it. Locks and lifetimes stay with the thread."

- **AD-2:** two clocks per thread *and per task*.
- **AD-9:** unchanged. Thread-local objects are still left out, but their class is replaced.

## Cost

Seconds or microseconds per task, today against the trial, 3.14.10t. The machine was loaded (load 6 to 10, other test runs), so read the ratios, roughly.

| 100,000 tasks | 4 workers: today | trial | 32 workers: today | trial |
|---|---|---|---|---|
| nothing shared | 14 µs, 432 MB | 15 µs, 432 MB | 23 µs, 452 MB | 27 µs, 439 MB |
| own object | 14 µs, 435 MB | 15 µs, 432 MB | | |
| shared, locked | 30 µs, 454 MB | 46 µs, 515 MB | 112 µs, 541 MB | 202 µs, 944 MB |
| shared, racy | 18 µs, 502 MB | 22 µs, 562 MB | 62 µs, 1055 MB | 116 µs, 1519 MB |
| submit and wait, one by one | 45 µs, 54 MB | 71 µs, 55 MB | 53 µs, 53 MB | 58 µs, 55 MB |
| `ThreadPool.map`, chunk 1 | 30 µs, 97 MB | 45 µs, 104 MB | | |

3.14.1 with 4 workers: 1.2 to 1.7 times today's time, `ThreadPool` 2 times. 312 pools of 32 tasks in one test: 688 to 1307 µs per task (that shape is slow today too, because every new thread adds to every clock).

Why two identities and not more, with plain rings at 32 workers: shared and locked, 126 µs today, 170 with 2, 200 with 3, 318 with 4, 601 with 8.

## References

- parent — _bmad-output/initiative-frayed/tickets/epic-accuracy/epic-accuracy.md
- architecture — _bmad-output/initiative-frayed/arch-spine-frayed/arch-spine-frayed.md
- trial — branch `trial/pool-tasks`

## Notes

- Decision: 2026-12-29 — A task of a pool with one worker comes after all that the earlier ones knew. Otherwise a pool that owns some data, which one thread hands over with `submit` and another asks it to use, is reported in every run although it is correct. The price: two threads that share such a pool count as ordered, as before this story. There is no way to have both (review of 2026-12-29).
- Decision: 2026-12-29 — `pop` on a list that the task made itself hides races. The rewriter can prove which lists these are, at no cost at run time. That is ticket 8.
- Decision: 2026-12-29 — No metaclass on the stand-in for `threading.local`. It would let old locals pass `isinstance`, but `class X(threading.local, metaclass=M)` would raise `TypeError` for every `M` of the program. The same was decided for `queue.SimpleQueue`. The guide names it.
- Decision: 2026-12-29 — Based on a trial by implementer C: 82 small programs, 30 runs each on 3.14 with and without the GIL, all as expected. The orchestrator ran the trial against the real projects in the virtual machine: 0 races reported and 0 results different in Jinja, toolz, Trio, and CPython's tests of queue and concurrent.futures. In CPython's test_threading one test differs, because the stand-in for `local` doesn't show the original's module.
- Decision: 2026-12-29 — The promise is narrower than "every time": different functions, and consecutive runs of one function. A third identity for each function costs about half again as much on a shared location. The guide says it as it stands.
- Decision: 2026-12-29 — A task that polls a plain flag is reported. It is the same race as `count += 1`, so no rule can silence one without the other.
- Decision: 2026-12-29 — `ThreadPool` is a ticket of its own (6). It is a third of the work, hangs on private names, and is used much less than executors. A smaller change is also reviewed better.
- Decision: 2026-12-29 — Built on top of ticket 10 of E01, which reworks the same part of the core. A task changes who an access belongs to, the clocks and the caches of reads. The holders of locks and what keeps objects alive stay with the thread.
- Decision: 2026-12-29 — Not part of the release 0.1.0-alpha.2, which already finds these races whenever two workers take the tasks.
- Decision: 2026-12-28 — R16 of the review of 3.1 belongs here: threads that share a pool count as ordered.

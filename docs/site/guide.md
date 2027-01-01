# Guide

## Read a report

A report shows a *sequence*, two steps of one thread of which the second relies on the first, and a write of another thread that can land between them:

```text
frayed: read-modify-write race on Counter.count

  one thread reads:
    counter.py:7 in Counter.hit
      count = self.count
  and then writes:
    counter.py:8 in Counter.hit
      self.count = count + 1
  another can write in between:
    counter.py:11 in Counter.reset
      self.count = 0

No lock or hand-off puts these in order.
```

The first line names what is shared: `Counter.count` is an attribute, `app.count` is a global variable of the module `app`, and `nonlocal count` is a variable of an enclosing function.

It does not say that the write landed there during this run. It says that nothing prevents it.

A single write such as `self.done = True` is not reported by itself, because Python already keeps single reads and writes intact.

There are three kinds of sequence:

| Kind | Example | What can go wrong |
|---|---|---|
| read-modify-write | `self.count += 1` | An update is lost. |
| check-then-act | `if key not in cache: cache[key] = make()` | Both threads find nothing, and both act. |
| check-then-use | `if key in cache: return cache[key]` | The key is removed after the check. |
| check-then-use | `if self.conn is not None: self.conn.send()` | The value is reset after the check. |

For check-then-act, one thread that writes is enough. If another thread only made the same check, because it found a value already, frayed reports that too: the other thread could have come first.

For check-then-use, only a write that undoes what the check found is reported:

| The check | The later use | Reported if another thread |
|---|---|---|
| `if key in cache` | `cache[key]` | removes the key |
| `if self.conn is not None` or `if self.conn` | any use, such as `self.conn.send()` | writes `None` or deletes it |
| `if self.items` or `if len(self.items)` | one that needs an item: an index, as in `sorted(self.items)[0]`, `pop`, `next`, `max`, `min`, `random.choice`, unpacking, or a division by its length or by its `sum` | also writes `False`, zero, or an empty string, bytes or container |
| `if self.count` | a division by it, as in `total / self.count` or `7 % self.count` | also writes `False` or zero |

The last three rows hold for attributes and for global and `nonlocal` variables. Writing another value is not reported: one connection that replaces another leaves the check true. Nor, for an attribute, is a write that takes nothing away: its first value, or `None` over `None`, as where `__init__` calls a method that sets `self.conn = None`. That goes by what stood there in this run, so a `close()` that came before another thread connected is not reported, though it could come later. Only objects of the built-in types and `deque` themselves count as empty or zero. Any other object, such as an `OrderedDict`, a `defaultdict`, a `Decimal` or one with a `__bool__` or `__len__` of its own, counts as a new value, because frayed can't tell its truth without running your code.

The second read has to use the value. These don't:

- asking about it again, as in `while self.running:`, `self.name or "anonymous"`, `self.conn is None`, `self.state == "open"` or `isinstance(self.conn, Connection)`,
- copying it into a local variable that the function asks about, as `conn = self.conn` and then `if conn is not None:`, also with `or`, `x if wanted else None` or `cast` in the copy,
- a use where the code expects the reset, under `suppress` or in a `try` with `except` for `AttributeError` or `TypeError`. Against an empty value it is enough to handle `IndexError`, `KeyError`, `LookupError`, `ValueError`, `StopIteration`, `ZeroDivisionError` or `ArithmeticError`.

The report of such a race says that one thread *checks* and then *reads it again*, and that another *can reset it in between*.

`self.pending > 0`, `len(self.jobs) > 0` and `name in self.jobs` are different. They fail for `None`, so they count as uses that a reset to `None` breaks. They also settle what an earlier check found: what is read after them is reported against a reset to `None` only, no longer against an empty value or zero.

**split-lock** in front of the kind means that both steps hold the same lock, but it is released in between:

```python
with self.lock:
    value = self.cache.get(key)
if value is None:
    value = make()
    with self.lock:
        self.cache[key] = value  # another thread may have stored one by now
```

## Fix the bug

Hold one lock for the whole sequence, and the same lock for the other write:

```python
def hit(self):
    with self.lock:
        self.count += 1
```

For a cache with a slow `make`, check again once you hold the lock. `dict.setdefault` is fine too:

```python
if key not in self.cache:
    with self.lock:
        if key not in self.cache:
            self.cache[key] = make()
```

A value that another thread can reset can also be read once:

```python
conn = self.conn
if conn is not None:
    conn.send()
```

This helps only if the old value may still be used. If the other thread closes the connection before it sets `None`, only a lock helps.

The standard library has locks of its own, such as the one of a `logging` handler, of a `queue.Queue` or of a `MagicMock`. What runs under one for a whole update is as safe as under your own lock. The locks that `threading`, `queue`, `concurrent.futures`, `logging` and `unittest.mock` make for themselves don't put threads in order: two threads that only log to the same handler, or use the same queue, can still race. A lock that `mock.patch` or a mock's `wraps` makes for your code is yours.

frayed also accepts an order that comes from handing something over:

- `Thread.start` and `Thread.join`
- `put` before `get`, and `task_done` before `join`, of a `queue.Queue` or `queue.SimpleQueue`
- `put` of a `queue.Queue`, before your code takes the queue's own lock, directly (`q.mutex`) or through one of its conditions, such as `q.not_empty`
- `task_done` of a `queue.Queue`, before your code takes that lock in `with q.all_tasks_done:`, to wait for the tasks with a time limit
- `Queue.shutdown`, before the `ShutDown` that it causes, and with `immediate=True` also before `join` returns
- futures and executors: what comes before `submit` also comes before the task, and the task comes before whatever tells of its end, such as `result`, `exception`, `done`, `wait`, `as_completed`, `map` or a done callback
- the end of an executor's `with` block, or `shutdown()` if it waits, which comes after every task
- `Event.set`, before `wait` or `is_set` returns true
- `Condition.notify` or `notify_all`, and what the notifier then does under the lock, before `wait` or `wait_for` returns
- releasing a `Semaphore` or `BoundedSemaphore`, before a later `acquire`
- a `Barrier`, where everyone arrives before anyone leaves

A call that fails or times out hands nothing over, apart from a `task_done` that raises.

frayed takes each task of a `ThreadPoolExecutor` or an `InterpreterPoolExecutor` for a thread of its own. A task comes after what its submitter did before `submit`, after what the initializer of its worker did, and after what it waits for, but not after the tasks that the worker ran before it. So a race between two tasks is found also if one worker happens to run both. A pool with `max_workers=1` runs its tasks one after another, so they are in order: each comes after what any thread did before it submitted an earlier one. Threads that share such a pool can then count as ordered too, and a race between them can be missed.

What only one worker can reach keeps a task in order with the earlier ones. A task comes after all that its worker ran before once it reads an attribute of a `threading.local`, calls `get_ident`, `get_native_id` or `current_thread` from your code or a library that isn't part of Python, or takes an object out of a `list`, a `deque` or a `set` in your code with `pop` or `popleft`. So does a task that starts with a context variable that differs from what the worker had before its initializer, or on a worker that holds a lock that an earlier task took.

## Options

| Option | Effect |
|---|---|
| `--frayed` | Look for races. Without it, frayed does nothing. |
| `--frayed-report=warn` | List races at the end instead of failing the tests. |

frayed analyses the modules under pytest's root directory, except virtual environments. That includes your test files and `conftest.py` files. To choose the packages yourself, name them in your pytest configuration. Test files outside those packages are then left out too:

```toml
[tool.pytest.ini_options]
frayed_packages = ["myproject"]
```

Use the names that the modules are imported by. In pytest's default import mode, a test file in a folder without `__init__.py` is a module named after the file alone, such as `test_cache`. `frayed_packages = ["tests"]` finds nothing in such a folder.

To accept a race, add a comment to one of the lines in the report:

```python
self.hits += 1  # frayed: ignore
```

## Test files

In test files, frayed works together with pytest's assert rewriter, so the messages of failed asserts stay as they are. That rewriter is a private part of pytest. If a new version of pytest changes it, frayed leaves your test files out, runs them as usual, and lists them at the end of the run.

If frayed fails to analyse something, such as a single `assert` that it can't find again in pytest's result, the end of the run says that the analysis is incomplete. It says so too if frayed can't start, and then the tests run without it. A test that replaces a builtin, such as `len`, while other threads run can have the same effect, because frayed calls builtins too. A replacement that counts its calls counts frayed's as well. What the next section lists is left out without a word.

## What frayed can't see yet

- **Globals that are assigned while their module is imported.** Neither the module's top-level code nor a function that it calls then is reported for them, also if it has started a thread that uses them.
- **A sequence inside a lambda or a comprehension.** Writes there are seen, so they can interrupt other code.
- **A check before an augmented assignment**, such as `if tickets > 0: tickets -= 1`. frayed sees the `-=`, but not that it depends on the check.
- **What is in containers.** Only items of a `dict`, or of a subclass that keeps its methods, are tracked: not those of lists, sets and other containers. A dict that changes during iteration is not reported either.
- **Checks and uses in another function**, such as `if self.has(key): ...`, or `if self.conn is not None: self._send()` where `_send` reads `self.conn`.
- **A look that an `and` or `or` looks at again.** In `if self.x is None:` and then `with self.lock:` and `if force or self.x is None:`, frayed goes by the second look, also where a run skips it, as with `force=True`. A race that only the first look shows is then missed. So without the lock, such a double check is reported only if both threads get to the second look in a run.
- **A thread that your code starts and joins between a read and the write that depends on it** counts like a function call, and so do the threads that it starts in turn. So does a worker that a pool of your own or a `multiprocessing.pool.ThreadPool` starts there, also with the jobs that other threads give the pool. Updates of such threads that are then overwritten can be missed. A pool whose threads run already isn't affected, and neither is a `ThreadPoolExecutor`.
- **A value that goes through a global or `nonlocal` variable that another function of the file assigns too**, as in `last = self.n` and then `self.n = last + 1` where `reset` also sets `last`. frayed can't tell whether a call in between replaced the value.
- **Other checks of a value.** Only a test of the attribute or variable itself, or of its length as in `if len(self.jobs):`, counts: whether it is true, or with `is`, `is not`, `==` or `!=` whether it is `None`. A check of another kind, such as `isinstance(self.conn, Connection)`, `self.state == "open"`, `len(self.jobs) > 0` or `assert self.conn`, is none. Neither is the guard of a `case`, `ok = self.conn is not None` and then `if ok:`, or a test of a local copy, as `conn = self.conn` and then `if conn: self.conn.send()`. A test has to hold on every path to the use: after `if self.conn is None: self.connect()`, nothing is known about `self.conn`.
- **Other uses that fail on an empty value**, such as `popitem`, `functools.reduce` or `statistics.mean`, what fails one step later, as `names[0]` after `names = self.items` or `names = list(self.items)`, and `total % self.count` or `n %= self.count`: with a variable on the left, frayed can't tell `%` from the one that fills in a text.
- **A value that was looked at again.** After `if self.conn:`, another look at it, such as `if self.conn == other:`, `if self.pending > 0:`, `for job in self.jobs:`, `if "k" in self.data:` or `match self.conn:`, settles what the first one found. A race that only the first look shows is then missed.
- **Some resets.** frayed does not see `setattr(self, name, None)` or a change of `self.__dict__`. For a global or `nonlocal` variable it takes `x = y = None`, `x, y = None, None` and `for x in [None]` for new values. Of the items of a `dict`, only a removal is reported, not a `None` that is written into it.
- **A check before a second thread takes part**, with the use after it in the same call. Until the test starts a thread, hands something to one that is there, or another thread uses a value that frayed tracks, frayed skips the reads that only look at a value. That also holds for a thread that was there before the test, such as a worker of a pool of a fixture, and then also if the use comes before that thread's first value. Letting go of a plain `Lock` that such a thread waits for is not handing it something.
- **Threads that C code starts**, as an extension module can. frayed doesn't count them, so while no thread that Python started runs, their races with your test are missed.
- **Some races next to a lock.** If only the check or only the write is locked, or if an unlocked update runs between two uses of a lock, frayed finds the race in some runs and misses it in others. It depends on the order in which the threads ran. Of the writes that one line makes in one thread, frayed keeps only the latest, so a write under a lock hides an earlier one of the same line that had none. A reset does not hide behind a later write of its line that leaves a value.
- **Races next to other locks.** The lock that a module of the standard library makes for itself, such as the one of a `sched.scheduler`, puts threads in order like one of yours, and so does a lock that a pytest plugin takes in all threads, such as to count calls. A race next to such a lock can be missed. Leave the plugin out with `-p no:NAME`.
- **Races inside a semaphore.** Each `acquire` counts as coming after every earlier `release`, also if a permit was free. So two threads inside a block with several permits can count as ordered, and a race between them is often missed. A `Semaphore(1)` is treated the same way and not as a lock: an update in two steps under it is reported only in a run in which another write lands between the steps.
- **Races behind a look into a `queue.Queue`.** A thread that takes the queue's lock to see how it stands counts as coming after every earlier `put`, like one that takes the items out, and with `q.all_tasks_done` also after every `task_done`. A race with what happened before those calls is then missed in the runs in which the thread looks after them. A queue class that takes its own lock in `put`, as to drop duplicates, orders its producers this way.
- **Some races between tasks of one worker of an executor.** frayed compares tasks that run different functions, and two runs of one function with no unordered run of it between them. It keeps two identities for each function on a worker, so of `add(x)`, `add(y)` and `add(x)` on one worker, the first and the third count as ordered. A worker tells 8 functions apart, and further ones share. The function is the code that was submitted, looked up through `partial`, bound methods, decorators that use `functools.wraps`, and `asyncio.to_thread`. To test a function against itself, submit it twice in a row to a pool with two workers or more.
- **Tasks that have reached what belongs to their worker** (see [Fix the bug](#fix-the-bug)). Such a task is ordered after all earlier ones of the worker, in all it does and not only in what it took from there. So a race between it and one of them is missed. A context variable that a task leaves set, such as a request id, or a `decimal.getcontext()` used once, does this to all later tasks of the worker. So does `stack.pop()` of a list, a `deque` or a set that the task made itself.
- **Rare races of a pool whose `initializer` waits for another thread.** If the initializer takes a lock that another thread has used, or an item from it, the tasks of that worker can count as coming after a third thread that had ended before the worker started. A race between that thread and a task is then missed.
- **Tasks of threads of your own and of a `multiprocessing.pool.ThreadPool`.** Threads that take jobs from a queue, and executors of your own that run the work items of the standard library on their threads, are threads: two jobs of one thread count as ordered, and so can threads that give jobs to the same worker, as it passes on what it has heard from all of them.
- **Keys that are equal but not the same object**, unless they are strings, bytes, numbers, `None` or tuples of these.
- **Properties, thread-local objects, classes with their own `__setattr__` and compiled code behind an attribute.** The data of the first three can live somewhere else, so frayed leaves them out, as it does what is read through `super()`. A `__getattr__` or descriptor written in compiled code, such as the `cached_property` of propcache, is taken to read before it runs: a race can be missed if it stores the value itself, and correct code can be reported if it waits for another thread.
- **A split-lock race after a run of pytest inside a test.** If a thread took a lock before that run and releases it during it, frayed takes the thread to hold it for the rest of the outer run.
- **Compiled functions.** numba can't compile what frayed adds, so frayed leaves the body of a function or class as it is under a decorator called `njit`, `jit`, `guvectorize`, `cfunc`, `jitclass`, `stencil` or `generated_jit`, wherever the name comes from, and under numba's `vectorize`, `register_jitable`, `overload`, `overload_method`, `overload_attribute`, `overload_classmethod` and `intrinsic`. It follows the imports of the file, as in `from numba import njit as fast`. What the file doesn't tell is rewritten, and may then fail to compile: a function that is compiled without a decorator, as in `fast = njit(slow)`, a decorator that a module of yours passes on under another name, and one of the last seven that such a module passes on.
- **Modules that another import hook loads**, such as one that puts its own loader in place of Python's without asking the other finders. The end of the run names them.
- **Tests in a forked process**, such as with pytest-forked. frayed turns itself off in the child of a fork.
- **Code that your tests never run from several threads.**

## False alarms

frayed knows the locks, threads, queues, futures, executors, events, conditions, semaphores and barriers of the standard library. It does not know `asyncio`, `multiprocessing`, or synchronization that a library builds in C. If your code relies on one of these, frayed can report a race that isn't one.

**Modules that are imported early.** pytest imports plugins before it starts frayed: those that you give with `-p` or name in the variable `PYTEST_PLUGINS`, and those that installed packages register. What they import is not analysed, and the end of the run names your own modules among them as imported too early. Except in the standard library, frayed puts its lock classes into such modules, under the names that they have imported them by, so it sees a lock that they make later. So it does with `threading.local`, `get_ident`, `get_native_id` and `current_thread`, so that it sees what a task of a pool keeps for its thread. It still does not see:

- a lock or a `queue.SimpleQueue` that was made before frayed started, such as a global `LOCK = threading.Lock()`, or the lock of an object that was made during the import,
- a lock class or `SimpleQueue` that is kept somewhere else than in a global of the module, such as in a class attribute, a default argument, a closure, an alias such as `Mail = SimpleQueue[int]`, or the `default_factory` of a dataclass field,
- the locks or queues of a module that has a class derived from `queue.SimpleQueue` or `_thread.RLock`. Such a class can call its base by name, so there the names of that base stay as they are,
- the first thing that is handed to a thread that such a module started while it was imported, if the thread waits in `get`, `wait`, `acquire` or `result` as frayed starts. Later ones are seen,
- a lock from `_thread.allocate_lock`, which frayed sees in no module. Nor does it see one from `_thread.RLock` in a module that is imported normally, as after `from _thread import RLock`,
- a `threading.local()` object that was made before frayed started, and `local`, `get_ident`, `get_native_id` or `current_thread` that is kept somewhere else than in a global of the module. The same holds in a module that has a class derived from `local`, for its global `local`. Two tasks of one worker can then be reported for what only that worker reaches.

frayed can then report correct code that relies on one of these. If a finalizer needs such a lock, the run can also hang, because frayed can't keep the finalizer away from it. The end of a run with reports names the modules where frayed noticed one, and those with thread-local data only if a pool started a worker. It does not look into lists, dicts or objects, so a module that it does not name can have one too.

What helps is to have the module imported after frayed has started:

- If an installed package registers the plugin and your tests don't use it, leave it out with `-p no:NAME`. `pytest --trace-config` lists the names under `active plugins`.
- If you give the plugin with `-p` or in `PYTEST_PLUGINS`, name it in `pytest_plugins` in the `conftest.py` of your root directory instead. pytest imports it from there after frayed has started.
- The two together work for an installed plugin that your tests use, if its name is not the name of its module: `-p no:NAME` also blocks a module of that name.

A plugin in `PYTEST_PLUGINS` is blocked by the name of its module only, not by the name that its package registers.

Where none of this works, mark the line with `# frayed: ignore`.

A `Condition` hands over when `wait` or `wait_for` returns. In `while not ready: condition.wait()`, a thread that finds `ready` true at once never calls `wait`, so only the lock orders it. If it then updates something in two locked steps, frayed can report a split lock. `condition.wait_for(lambda: ready)` does not have this gap: what the notifier did before `notify` counts as ordered, however late you wait.

A hand-off passes on what its sender did, and what was handed to the sender, but not what the sender learned through a lock. Take a countdown latch: each worker updates an object of its own under that object's lock, then counts down under a shared one, and the last worker sets an event. Whoever waits for the event is ordered after the last worker only. If it then updates another worker's object in two locked steps, frayed reports a split lock.

What your code puts into a queue under its lock without `put`, such as `with q.not_empty: q.queue.extend(jobs); q.not_empty.notify(len(jobs))`, is not handed over. Nor is the item that a `put` into a `queue.PriorityQueue` with a limit leaves behind when it raises because two items can't be compared. Whoever takes such a job can be reported, and so can whoever takes a job that its `__lt__` wrote to while a `get` compared the jobs.

If you give a queue a container of your own while items are in it, as with `q.queue = Recent(q.queue)`, what that container does in a `get` can be reported, unless somebody calls `put`, `qsize`, `empty` or `full` first.

A thread that reads `q.unfinished_tasks` under `q.mutex`, or without a lock, does not count as coming after `task_done`, and what it then does with the work of those tasks can be reported. Wait with `q.join()` or in `with q.all_tasks_done:`.

Because those locks put nothing in order, frayed does not see a hand-off that goes only through one of them, as with a `logging` handler that keeps records in a list of its own, under its lock, until another thread takes them out. It can report what that thread then does with them.

The thread-safe iterators that Python 3.15 adds to `threading` protect what runs in them, but put nothing in order. So an item that went through `threading.concurrent_tee` from the thread that made it to another can be reported when that one updates it. A generator that reads before a `yield` and writes after it can be reported as a split lock, also if every `next` holds a lock of yours.

The end of a thread is handed over before the finalizers of its thread-local data run. If one of them waits for a helper thread, whoever joins your thread does not count as coming after the helper.

Some code releases a lock between a check and a write on purpose, because computing a value twice does no harm. frayed can't tell, so mark such a line with `# frayed: ignore`.

The same goes for a check-then-use race that does no harm. It says that the value can be reset between the two reads, not that this matters: `log.debug("%s", self.error)` after `if self.error is not None:` logs `None` at worst.

A reset that no thread can see is reported as well. If one thread runs `with self.lock: self.conn = None; self.conn = connect()`, and another checks `self.conn` and uses it in two blocks under that lock, frayed reports a split lock, though every read under the lock finds a connection.

An object that only one thread uses at a time, such as a connection from a pool, can be reported too, because frayed does not see that a `list`, a `deque`, a `dict`, a `set` or an attribute hands it on. If a lock guards the container, this happens to an object that updates itself in two locked steps. If only a `Semaphore` with several permits guards it, as with a `deque` of connections, a plain `self.uses += 1` is enough. Passing the object on through a `queue.Queue` avoids both. A task of an executor that takes the object out of a `list`, a `deque` or a `set` with `pop` or `popleft` comes after the earlier tasks of its worker, not after those of other workers. Taken another way, such as with `dict.pop`, `heapq.heappop` or a `pop` that you keep in a variable, it can be reported even if one worker runs both tasks.

A task that waits for an earlier one by looking at a plain variable, as in `while not done: time.sleep(0.01)`, is reported when it then updates what the earlier task did. Nothing puts the two in order, and an `Event` does.

Two tasks of one worker can be reported for data that belongs to their thread in a way that frayed can't see: the thread-local storage of an extension module, reached without `threading.local` or `get_ident`, a thread's number or name that comes from a log record, as in a `logging.Filter` that counts by `record.thread`, and a plain `threading.local()` object that a module made before frayed started. Import such a module later (see above), or mark the line with `# frayed: ignore`.

The same happens to an object whose `__del__` changes what the object used before, if a garbage collection runs it in another thread, or in a later task of an executor. frayed doesn't see that nobody else can reach the object by then.

## Side effects

frayed does not change what your code computes, but tests run slower and can take more memory, and some things happen at other moments. In short:

- A finalizer (`__del__`, `weakref.finalize`, a weak reference callback) can run later than without frayed. Don't let a test count on it having run.
- To give something back from a finalizer, use `queue.SimpleQueue`, whose `put` is safe there.
- A test that drops more than about 500 dicts, lists and the like that hold objects of yours, or that only checks values in more than 250 objects with `__slots__` or `nonlocal` variables, can miss races. The summary then says so.

The details follow.

**A dropped object can stay until the end of its test.** This is about objects without weak-reference support, such as a `dict` or an object with `__slots__`, together with everything in them, and about what a `nonlocal` variable holds after its function has returned. Freeing them can run code of yours, and that code can need something that your thread is using just then, such as a connection from a pool. Only plain data goes at once: built-in containers of strings, numbers, classes, enum members and more such containers, up to about 30 values in all. A set with a weak reference doesn't count as plain, nor does a member of an enum with its own `_missing_`. So a test that counts on a finalizer having run can fail, and code that waits for what only a finalizer gives back, such as a pool that is refilled from `__del__`, can block.

**On free-threaded Python, it can outlive its test.** There only the thread that used an object first can let go of it. It does so when it releases a semaphore, puts into a `queue.Queue`, takes from a queue, or starts its next task in an executor. It waits with that while it holds a lock itself, or while any thread holds one that was taken since the last test ended. A plugin's lock around each test doesn't count. Releasing a lock is not enough, because a pool releases its lock right after it has handed something out. A thread that does none of these, such as one that only takes locks, keeps the objects until it ends. An idle thread lets go of nothing. What a thread that still runs keeps as the run ends is never finalized, because its finalizers could hang the exit. So a port or a file of an earlier test can still be open, and a test that waits for what only such a finalizer gives back waits for good.

**What waits is limited.** Once about 500 such objects, about 256 MB of them, or many thousands of things have piled up in one test, frayed stops keeping new ones until the test ends, and your code frees them as without frayed. The same holds for a thread that still keeps that much of ended tests. Objects that are kept only because your code checked a value in them are counted apart: at most 250 per test, also ones that your code still uses, and those that it has dropped take at most 128 MB. One that the test also writes to while another thread runs no longer counts there. Races on instances, globals, and dicts or `__slots__` objects already in use are still found. Races on dicts, `__slots__` objects and `nonlocal` variables made from then on are missed, and so are checks of further ones once the 250 are reached. The summary says so. frayed estimates the memory from a few values of each dict or list and can't look into objects of your classes, so it can grow well past 256 MB.

**The keys of a dict are remembered.** Within one test, frayed keeps about 1 KB for each key that a dict has had, if the key is a string, a number or `bytes`: an equal key is the same item later. In our measurement, a test that put 20,000 new strings into a cache took 21 MB more. What frayed keeps for keys that are other objects goes with them, and what it keeps for threads that were joined goes too.

**The garbage collector runs later once a test takes a lock,** also one that `logging`, a library or a plugin takes. In an xdist worker that is every test. A collection can start wherever memory is taken, also in frayed's code while your thread holds a lock, and a finalizer that needs that lock would then wait for its own thread. So from the first lock that a test takes, frayed raises the collector's threshold, and a thread that lets go of its last lock collects instead. Cyclic garbage is freed later, weak references to it die later, and `gc.get_count` grows further. A test with a lock that stays taken while it makes much garbage takes more memory, about three times as much in our measurement. Code that waits, while it holds a lock, for something that only a collection gives back can wait much longer. `gc.get_threshold`, `gc.set_threshold` and `gc.disable` work as without frayed.

**A test that leaves one of its locks taken keeps what it dropped,** because a finalizer could need that lock. It is freed once a test ends with no lock taken, and never if the lock stays taken to the end of the run. A lock that no longer exists doesn't count. One that has been held since an earlier test, such as by a module fixture, doesn't hold up what later tests drop, and neither does one that a plugin holds around each test. A finalizer that needs such a lock waits for it. Under such a plugin no test ends with no lock taken, so what is kept for a lock that a test left stays until the run ends.

**A few hangs are left.** A finalizer that only puts into a `queue.SimpleQueue` causes none of these:

- On free-threaded Python, CPython can run a finalizer in the thread that made the object, at any point, also while that thread holds the lock that the finalizer needs, in frayed's code too. On 3.15 this happens when another thread drops the last reference. On 3.14 and 3.15 it also happens when a thread that runs on past a test made an object that a short-lived thread used first, and now and then in other threads that run on past a test. If the finalizer waits for a `Lock` or `RLock` and started inside frayed's code, frayed names it after 5 seconds. Either way the run stays stuck.
- On free-threaded Python, a finalizer of a reference cycle can start while your thread has a `Semaphore`, or anything else but a `Lock` or `RLock`, that it uses as a lock and the finalizer takes.
- A thread that takes very much memory while it holds one lock: the collector then starts after all, under that lock.
- An assignment to an attribute keeps the new value alive while frayed reports it. If another thread replaces it just then, its finalizer runs where the assignment stands, and waits for good if it needs a lock that is held there.
- On free-threaded Python, a finalizer of an ended test runs as its thread gives something back, takes from a queue or starts its next task. It hangs if it needs something that this thread still holds, or that another thread holds while it waits for this one: a test that has the only connection and waits for a worker, for example, or a test around which a plugin or a fixture holds the lock that the finalizer takes.
- On free-threaded Python, a fork while threads start and end can hang the child inside CPython, which is more likely with frayed, because frayed keeps thread-local data for every thread.

**Some finalizers don't run in the child of a fork.** A finalizer runs there when the child drops the last reference, as without frayed. frayed frees nothing that only it refers to, because the parent has dropped that and finalizes it. But unlike without frayed, the child doesn't run the finalizer of an object without weak-reference support that frayed has seen used as a key, or that only a thread-local of another thread referred to at the fork. frayed also calls `gc.freeze()` there: a reference cycle that existed at the fork is not finalized in the child, and `gc.get_objects()` and `gc.get_referrers()` don't list what is older than the fork. On free-threaded Python and on 3.14, that takes each child time and memory in proportion to the number of objects, about 10 ms and 140 MB for a million small ones. On free-threaded Python, a fork while a thread is still finalizing objects can give the child the rest of them to finalize, which happens more often with frayed.

**Warnings and tracebacks can name frayed.** They name the same files and lines as without it, except where frayed does an operation itself: when it writes or deletes an attribute or an item of a dict, when it reads one for an augmented assignment such as `+=`, when it reads a value that code of yours can provide (by `__getattr__`, `__getattribute__`, a descriptor such as `functools.cached_property`, or a `__missing__`), and when it calls a method of a dict. An error from such an operation has a line of frayed's at the end of its traceback, and code that runs during it, such as a `__hash__` or a `__del__`, has frayed as its caller, so a warning with `stacklevel=2` names a file of frayed's. The same can happen with a finder of yours while a module is imported, and a finder that looks up the same name again while it is asked can get the answer of the finder behind it. A debugger that steps into a line can step into frayed, and it stops once more at an assignment of a global or `nonlocal` variable that is written over several lines.

**What a signal handler raises reaches your code,** also while frayed works, and so does an `OSError`, such as `TimeoutError`, and an exception of a class that isn't built in. Another built-in exception that another thread sets in this one, as `PyThreadState_SetAsyncExc` does, is lost if it arrives there, and the end of the run says that the analysis is incomplete. The same can happen with a signal handler written in C, and with one that lets go of its `frame` argument, as `del frame` does, if it is neither a function nor a method, or has taken itself off with `signal.signal`.

**A function that frayed has rewritten can't be written with `marshal`.** A subinterpreter takes a function that no module defines as its code, so a nested function or a `lambda` that frayed has rewritten can't go to one. Functions that a module defines go there as before.

**A `queue.SimpleQueue` made before frayed started,** by a module that a pytest plugin imports, is not an instance of `queue.SimpleQueue` in a module that is imported after frayed has started. Nor is a thread-local that such a module made an instance of `threading.local`, or of the `local` that it had imported.

**frayed puts its classes into a module that was imported early,** under the names that the module had imported them by. A class that was kept elsewhere is then no longer the one that the global names. `==` and a table keyed by the class still find it, but `is` does not, as in `kind is Lock` for a default argument `kind=Lock`. A table keyed by the functions `wait` or `as_completed` raises `KeyError`. A method that was taken from the class, such as `acquire = Lock.acquire`, does not work on a lock that is made later. `pickle` refuses a `SimpleQueue` class that was kept elsewhere. The same holds for `local`, `get_ident`, `get_native_id` and `current_thread`: one that was kept elsewhere `is` no longer the one that the global names.

**frayed's locks pass for the real ones:** their classes are named `_thread.lock` and `_thread.RLock`, and `isinstance` accepts them. Some differences remain:

- `type(lock)` is not the class that `lock.__class__` gives. So code that compares a type with `is`, such as `type(lock) is _thread.LockType` or `lock.__class__ is threading.Lock`, gets another answer. `lock.__class__()` makes a lock that frayed doesn't track, so correct code under it can be reported.
- For a class of your own that subclasses `type(threading.RLock())`, `isinstance(x, _thread.RLock)` is false, and its `repr` shows another name.
- A class can't be derived from both `type(threading.RLock())` and a class with a metaclass of its own, such as `abc.ABC`: that raises `TypeError`. Once frayed runs, the same holds for the `SimpleQueue` of a module that was imported before it.
- If a signal handler raises an exception just as a lock is taken or released, the lock can stay held. With `with lock:`, Python 3.15 never does that by itself. Under frayed, it happened in about 10 of 100 interruptions of a loop that did nothing but take a lock, and in 2 to 4 of 100 of one that did nothing but call `q.shutdown()`, which takes the queue's lock. After `lock.acquire()` followed by `try`, and before 3.15, Python does it too.

**Thread-local data and thread identity have stand-ins too:** `threading.local`, `get_ident`, `get_native_id` and `current_thread`. `get_ident` and `get_native_id` are not built-in functions, the class of a thread-local can be changed, and messages of its errors name `_local` and not `_thread._local`. Until a pool of an executor starts its first worker they cost next to nothing. After that, every attribute that is read of a thread-local goes through frayed.

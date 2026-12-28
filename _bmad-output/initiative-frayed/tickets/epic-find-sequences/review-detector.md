# Review of the detector (stories 1.1 and 1.2)

Reviewed: `src/frayed/core/`, `src/frayed/sync/`, `src/frayed/runtime.py`, `tests/test_core.py`, `tests/traces/` and `tests/scenarios/` at commit `9ab04c0ad2274e2fdb8f679725aa7d331b78e07f5d0caf338aa517761395aa5f`, on 2026-12-28. Line numbers refer to that commit. Findings are numbered C1, C2, … so that they don't clash with F1 to F32 in [review-rewriter.md](review-rewriter.md).

## Verdict

**The idea is sound, the shell around it is not yet.** The two-clock logic does what AD-1 and AD-2 say. I compared it with a separate, slow implementation of those two rules on 33,555 random event traces: it never reported a race that the rules don't allow, and it missed one in 27 traces. That comparison starts from events, so it says nothing about C7.

Four things need to change before anything is built on this half:

1. **It can hang a test run that is fine without it** (C1 to C6). The causes are user code that runs inside the core, and exceptions that arrive there.
2. **It accuses correct code in common situations** (C7 to C17). A linked list under one lock and a background thread that outlives a test are the worst two.
3. **It misses races as soon as the threads use a mock** (C18), and many tests do.
4. **The shared traces don't define the core** (C28). Six cores that I broke on purpose pass all 35, among them one that gives every race the wrong kind and name. A Rust core (E04) must not start from them.

> **Code review complete.** 5 `decision-needed`, 30 `patch`, 0 `defer`, 4 rejected.

30 findings: 7 high, 20 medium, 3 low. 19 are new, 11 are also in the other review. C2 and C10 need a decision first (CD1, CD2).

- **All of C1 to C27 were reproduced by running code.** Where I didn't rerun a lens's program myself, the finding says so.
- **Builds:** C2, C4, C7, C8, C10 to C16 and C19 were seen on 3.14 and 3.15, each with and without the GIL. The rest was run on free-threaded 3.14, unless the finding says otherwise.
- **Overlap:** "= F13" means that the other review found the same cause on its own.

## Hangs and changed behavior (INV-1)

### C1 — After a timeout or Ctrl-C, the session can hang for good (high, new)

- **Where:** every `with …mutex:` in `src/frayed/core/python.py` (`:270`, `:311`, `:330`, `:349`, `:366`, `:384`, `:448`, `:549`).
- **Cause:** Python can run a signal handler right after a mutex was acquired, before the `with` block protects it. If the handler raises, nobody releases the mutex.
- **Reproduction:** pytest-timeout 2.4.0, 60 tests that run into a limit of 0.02 s, and `def spin(self): while True: with self.lock: self.n += 1`:

  ```text
  pytest --timeout 0.02            60 failed, 1 passed in 1.75s
  pytest --timeout 0.02 --frayed   FFF, then nothing until I stopped it after 20 s
  ```

  A second program without the plugin, with the same kind of handler, shows where it waits: `python.py:330 in end_test`, called by `session.py:55`. Two lenses saw the same stack.

- **Expected:** the same 60 failures, and an end.
- **Builds:** 3.14 with and without the GIL. 400 interruptions on 3.15t left no mutex locked.
- **Fix tried by a lens:** make the mutexes `_thread.RLock`, and on any exception release those that `_is_owned()`. 600 tests then passed. Its copy left out the mutexes of channels.

### C2 — Finalizers of the program run inside the core, and correct programs deadlock (high, = F1)

- **Where:** `core/python.py:448-469` and `:384-389` (mutex held), `:390` and `:470` (kept objects are freed). Breaks AD-11.
- **Cause 1, a mutex is held:** a garbage collection starts inside the `with` block and runs a `__del__` that waits for a lock of the program. Its holder waits for the mutex.
- **Cause 2, the program's own lock is held:** frayed keeps a dict alive and frees it in some later core call. If that thread holds the lock that a `__del__` in the dict needs, it waits for itself.
- **Reproduction for cause 1:**

  ```python
  class Connection:
      def __init__(self, pool): self.pool = pool; self.me = self     # a cycle
      def __del__(self):
          with self.pool.lock: self.pool.used -= 1
  # thread 1: Connection(pool); pool.checked += 1        thread 2: with pool.lock: pool.used += 1
  ```

  60,000 rounds each take 0.03 s without frayed. With it, this hung on all four builds: `__del__` below `_races_of` in one thread, `_access:448` in the other.
- **Cause 2:** F1 has a program. Another one, with two threads and correct locks, hung in 3 of 3 runs here (`__del__` below `_reference:390`) and takes 0.02 s without frayed.
- **More than F1 says:** cycles are not needed. In `clean_up` (`:182`), `owner.get()` can briefly hold the last reference to an object. In 25 s, 50,267 finalizers ran there with the mutex locked, with the garbage collector off.
- **Expected:** both programs finish.
- **Fix:** see decision CD1. For cause 1, no thread may wait for a core mutex without a limit: drop the event and record a fault (INV-4, INV-5).

### C3 — Exceptions from a user's signal handler are swallowed (high, = F5)

- **Where:** every `except Exception` in `src/frayed/runtime.py`.
- **Reproduction:** a `SIGALRM` handler that raises `TimeoutError` after 0.3 s, and `while True: self.n += 1` inside `pytest.raises(TimeoutError)`.
- **Happens:** the error is recorded as frayed's own and dropped, so the loop never ends. Without frayed: 1 passed in 0.30 s.
- **Fix tried by two lenses:** raise again if the innermost traceback frame is not frayed's.

### C4 — A lock of the program stays locked after an exception (high, = F6)

- **Where:** `src/frayed/sync/locks.py:54-62`, `:103-113`.
- **Reproduction 1:** `def down(self): with self.lock: self.down()` with an `RLock`, inside `pytest.raises(RecursionError)`. Afterwards the lock is still held: 12 of 12 with frayed, 0 of 12 without.
- **Reproduction 2:** an alarm that raises during `with lock: box.n += 1`. Still locked afterwards, of 300:

  | Build | Without frayed | With frayed |
  |---|---|---|
  | 3.15, with and without the GIL | 0 | 286 and 275 |
  | 3.14.1 with the GIL | 108 | 280 |

- **Expected:** released whenever plain Python releases it.
- **Fix tried by a lens on 3.15:** release the real lock in a `finally`, and also if recording the acquire fails. That lowered 445 of 1,000 to 37.

### C5 — `end_test` and `take_races` can block their own thread (medium, new)

- **Where:** `core/python.py:320-340`. Unlike the event methods, these two don't set `busy`.
- **Cause:** a signal handler or finalizer that writes a tracked attribute while the main thread holds a mutex there waits for that same mutex.
- **Reproduction:** a 1 ms timer whose handler updates tracked objects, while the core's two methods run in a loop: blocked within 20 s, `_access:448 <- handler <- end_test:330`. Two lenses also saw it through pytest: with a timer after about 2,000 empty tests, and in 4 of 4 runs with objects that another thread drops.
- **Fix tried by a lens:** set `busy` in both. Its program then finished in 3 of 3 runs.

### C6 — A forked child that goes on running pytest hangs (medium, = F10)

- **Where:** `core/python.py:320-340`, called by `src/frayed/session.py:55`, `:73`. The fork handler clears only `runtime._core`.
- **Reproduction:** two threads use the core, a child is forked and calls `take_races` and `end_test`: 17 of 20 children hung.
- **Limits:** children that only run the program's own code are fine (25 of 25 here, 60 and 150 in two lenses). pytest-forked 1.7.5 doesn't work with pytest 9.2, with or without frayed.
- **Expected:** the session's hooks do nothing in a child.

## False alarms on correct code

### C7 — A read left over from an earlier call starts a sequence (high, = F13)

- **Where:** `core/python.py:405-427`, filled at `:241`. Breaks AD-3 and E01-REQ-03.
- **Cause:** the rewriter pairs a read and a write by name and leaves the object check to the core. The core accepts any earlier read of that object at that line, also from another call.
- **Reproduction:** a textbook LRU cache where every method holds one lock from start to end:

  ```python
  def _unlink(self, link):
      next = link.next; prev = link.prev
      prev.next = next; next.prev = prev
  ```

  Three threads give five "split-lock" races. `child.depth = parent.depth + 1` under a lock gives another.
- **Expected:** no report.
- **The fix tried in F13 hides real races.** It counts only the latest run of a read's line. My copy with that rule is quiet on the cases above and passes `tests/test_core.py`, and a lens saw the scenarios pass too. But it also misses this one, which is found today:

  ```python
  def get(self, n):                    # two threads, no lock
      if n not in self.memo:
          self.memo[n] = n if n < 2 else self.get(n - 1) + self.get(n - 2)
  ```

  The inner calls run the same check again, so it is no longer the latest one. **The read has to belong to the same call as the write.** BUG-07 doesn't catch this, because no scenario or trace covers recursion.

### C8 — Threads that outlive a test race with the past (high, = F14)

- **Where:** `core/python.py:325-340`, `:353-358`, `:448-458`.
- **Cause:** `end_test` raises the generation and then empties 64 shards one by one. A thread that comes in between has empty clocks, but still meets the old accesses.
- **Reproduction:** three daemon threads run `with self.lock: self.n += 1` forever, followed by 30 tests that don't touch the counter. 21 of 40 runs failed, usually as `ERROR at setup` of an unrelated test.
- **Fix tried:** store the generation with each owner, and drop owners from an older one. 0 of 40 runs failed, and `tests/test_core.py` passes.

### C9 — A late `put` from the last test erases a newer hand-off (medium, new)

- **Where:** `core/python.py:366-372`.
- **Cause:** if the generations differ, the channel is overwritten, also when the *sender* is the older one.
- **Reproduction:** a background thread that puts into a queue all the time, and tests that hand an object over through the same queue. On free-threaded builds, 19 of 5,000 tests (3.14) and 26 of 5,000 (3.15) reported the object. With an injected pause it happens every time.
- **Expected:** a sender from an older generation leaves a newer channel alone. The fix for C8 doesn't cover this.

### C10 — Code that runs under a lock of `logging` or `queue` is reported (medium, = F29)

- **Where:** `sync/locks.py:14`, `:38-39`.
- **Reproduction:** `self.seen += 1` in `logging.Handler.emit`, or in `_put` of a `queue.Queue` subclass. The library holds its lock around both.
- **AD-8 leaves these locks out on purpose,** and names only misses as the price. Here the price is a false alarm. See CD2.

### C11 — `clear()` counts as a write to attributes (medium, new)

- **Where:** `core/python.py:512-514`. The other direction (`:486`) checks for this.
- **Reproduction:** `class Cache(dict)`, one thread runs `with self.stats_lock: self.hits += 1`, then another runs `self.clear()`:

  ```text
  frayed: read-modify-write race on Cache[]
  ```

  If `clear()` comes first, nothing is reported.
- **Also:** `:472` names a race after the current access, so a real race that `clear()` completes is called `dict[]` instead of `dict['k']` (= F26).
- **Fix tried:** visit only locations whose key is a tuple. Quiet, and `tests/test_core.py` passes.

### C12 — `setdefault` on an existing key counts as a write (medium, = F16)

- **Where:** `src/frayed/runtime.py:319-323`.
- **Reproduction:** `self.counts.setdefault(key, 0)`, then `with self.lock: self.counts[key] += 1`. The guide calls `setdefault` fine.

### C13 — In-place `+=` on a list or set is reported (medium, = F18)

- **Where:** `runtime.py:138-142`.
- **Reproduction:** `self.lines += [x]` or `self.seen |= {x}` from two threads. All 40,000 items arrive, yet it is reported as a lost update.

### C14 — A helper thread inside a sequence is reported (medium, new)

- **Where:** `core/python.py:490-498`.
- **Reproduction:** one user, one helper that is started and joined:

  ```python
  if self.state is None:
      t = Thread(target=self._load); t.start(); t.join()     # sets self.state = "loaded"
      self.state = "running"
  ```

- **Happens:** check-then-act, "No lock or hand-off puts these in order." `start` and `join` do, and the guide says that frayed accepts them.
- **Fix tried by a lens:** skip a write that was handed over in both directions. Quiet, and the core and scenario tests pass. AD-1 needs one more sentence for it.

### C15 — `Queue.shutdown` orders nothing (medium, new)

- **Where:** `src/frayed/sync/queues.py`. E01-REQ-04 names `queue.Queue`, and story 3.1 doesn't mention `shutdown`.
- **Reproduction:** the producer runs `stats.hit(); q.shutdown()`. The worker leaves its loop on `queue.ShutDown` and then runs `stats.hit()`. Reported.
- **Expected:** `shutdown` comes before every `ShutDown` that it causes.

### C16 — Finalizers of thread-local objects look like a stranger's (medium, new)

- **Where:** `src/frayed/sync/threads.py:26-29`, `core/python.py:343-350`.
- **Cause:** Python clears a thread's local data after `_bootstrap_inner`, so after frayed's last hand-off. The core's own thread-local is gone by then as well, and the thread gets a new id with empty clocks.
- **Reproduction:** a connection in `threading.local()` whose `__del__` resets `self.queries`. Only one thread ever touches it, and it is reported as racing with itself. Threads that are joined one after the other are reported too, if any other thread is alive.
- **Expected:** `join` orders these accesses, or they are ignored.

### C17 — A hand-off made by a finalizer is lost (medium, = F19)

- **Where:** `core/python.py:351-352`.
- **Reproduction:** `__del__` returns a connection with `queue.put`, and the core itself triggers it by freeing a dict. The next user of the connection is reported.
- **Fix tried by two lenses:** free the garbage after `busy` is reset. That covers objects that frayed kept, not finalizers that a garbage collection starts inside the core.

## Races that are missed

### C18 — A mock hides the races around it (high, new)

- **Where:** `src/frayed/sync/locks.py:14`.
- **Cause:** all mocks of a process share one `RLock` (`unittest/mock.py:444`), taken on every call. frayed takes it for a lock of the program, so two threads that use any mock look ordered.
- **Reproduction:** `self.client.send("start"); self.n += 1; self.client.send("done")` in two threads that don't overlap, 30 runs each:

  | `client` | Reported |
  |---|---|
  | a class with an empty `send` | 30 of 30 |
  | `MagicMock()` | 0 of 30, and "0 race(s) found" without any hint |

- **More:** without the pause, the gap sweep still saw most of them missed. If a plugin imports `unittest.mock` before frayed starts, all are found.
- **Expected:** reported. The epic asks for this when the threads never overlap, and AD-8 is called "Standard-library internals stay invisible", but its list has four modules only. `asyncio` and `sysconfig` have such locks too.
- **Fix tried by the gap sweep:** add `unittest.mock` to `INTERNAL`. All 60 runs are then reported. See CD2 for a general rule.

### C19 — Any other lock held throughout hides a split lock (medium, new)

- **Where:** `core/python.py:115-121`. AD-2 and the guide's split-lock section say that this is found.
- **Cause:** all shared locks must have been released in between, also those that the other thread never takes.
- **Reproduction:** `with self.outer:` around the guide's split-lock example, and another thread that writes under `self.lock`. Without `outer` it is reported, with it nothing is.
- **Fix tried by two lenses:** compare only the shared locks that the other write also holds. Found, and all 145 core and scenario tests pass.

### C20 — A `Lock` released by another thread counts as held forever (medium, new)

- **Where:** `core/python.py:260-294`. Python allows this for `Lock`, and `end_test` doesn't clear it.
- **Missed races:** the lock never gets a new acquisition number in that thread, so its later split locks are missed (`[(1, 2, 3, 'split')]` becomes `[]`). Through C19, a lock that a test leaves locked hides split locks in later tests of that thread.
- **Time:** `held` keeps every such lock and is copied on each acquire. With one per test, acquire and release went from 0.8 µs to 118 µs after 3,000 tests.
- **Expected:** a release ends the hold of whoever acquired the lock.

### C21 — Threads started by C code are missed (low, new)

- **Where:** `core/python.py:444`. `_count()` leaves them out, so each one counts as alone.
- **Reproduction:** two C threads run `self.samples += 1`. Nothing is reported, unless an idle Python thread exists.

### C22 — Small faults inside frayed (low, new)

- `runtime.py:102-103` looks up a class attribute twice. If it is removed in between, the event is lost and the run is called incomplete: 54 `KeyError`s in 3.4 million calls.
- `core/python.py:543`: `isinstance(owner, type)` reads the object's `__class__`, which can be the program's own property. If that raises, the race is lost. AD-11 and `SECURITY.md` say that frayed runs no code of the program. `issubclass(type(owner), type)` avoids it.

## Memory and time

### C23 — Every repeat of a race is stored (medium, new)

- **Where:** `core/python.py:540-550`.
- **Reproduction:** 4 threads with 100,000 unlocked `+=` each, one race: 296 MB instead of about 50, and 20 s of reporting after the test body, which took 6 s.
- **Fix tried by a lens:** keep races in a set or dict. A similar run went from 16 s to 6 s.

### C24 — Items of a live dict are never forgotten during a test (medium, new)

- **Where:** `core/python.py:460-469`, `runtime.py:163-187`.
- **Reproduction 1:** `self.active[request] = True; del self.active[request]` with a new object each time. Dead keys at a reused address share a hash and are never equal, so every lookup walks through all of them. 10,000 requests: 0.8 s. 40,000: 29 s, against 0.01 s without frayed.
- **Reproduction 2:** a cache that never holds more than 100 items grew by 189 MB over 100,000 keys.

### C25 — Clocks grow with the square of the number of threads (medium, new)

- **Where:** `core/python.py:188-195`, `:362-373`.
- **Reproduction:** short threads that take a lock once, joined one by one, in one test. 1,000: 69 MB. 2,000: 202 MB, and 557 MB if the hand-offs are kept, as a list of `Thread` objects does.
- **Expected:** a joined thread that no stored access refers to needs no entry.

### C26 — One thread is enough to keep dicts alive (medium, new)

- **Where:** `core/python.py:236-241`, `:37`. Reads store a strong reference, also when no other thread runs, and cleanup counts objects and not their size.
- **Reproduction:** `d["views"] += 1` on 3,000 dicts of 1 MB, one at a time, in one thread: peak 878 MB, against 50 MB.
- **Test gap:** `test_nothing_is_kept_while_there_is_only_one_thread` only covers writes.

## Differences in the replaced classes

### C27 — Programs can tell frayed's locks, threads and queues from the real ones (medium, mostly = F2 and F28)

| Code | Without frayed | With frayed |
|---|---|---|
| `isinstance(threading.Lock(), _thread.LockType)`, same for `RLock` | `True` | `False` (AD-7; F2 says this breaks Trio, which I didn't try) |
| `pickle.dumps(q)` for a `Queue` subclass with its own `__getstate__`, after a `put` | works | `TypeError` |
| `Thread.join` on a subclass with its own `is_alive` | not called | called; if it returns `True`, the join is not counted |
| `threading.RLock(1)` on 3.14 | a lock and a `DeprecationWarning` | `TypeError` (new) |
| `class L(threading.Lock)` | `TypeError` | works (new, harmless) |

`runtime.py` also causes F3 (public helper names in every module) and F4 (extra frames, which shift `warnings.warn(stacklevel=2)`). I saw both.

## Tests

### C28 — The shared traces don't define the core (medium now, high for E04, new)

- **Where:** `tests/traces/`, `tests/test_core.py:58-102`. AD-10 relies on them.
- **Evidence:** a lens broke 155 rules of the core, one at a time. 96 of the broken cores pass `tests/test_core.py`. 14 of those behave the same, so 82 are gaps, and 64 of the 82 also pass `tests/scenarios/`. I repeated six of them:

  | Broken rule | Shipped traces that fail | Proposed traces that fail |
  |---|---|---|
  | A clock replaces instead of merging | 0 of 35 | 5 of 47 |
  | The clock at the end of a sequence is used, not the one at its read | 0 | 2 |
  | The first read of a line is kept, not the latest | 0 | 2 |
  | A removal never interrupts an update | 0 | 2 |
  | Only the last write to a place is remembered | 0 | 3 |
  | Every race gets the wrong kind, object and key | 0 | 0 (the harness ignores them) |

- **Why:** no thread repeats an access within a test, no trace expects two races, no thread combines two hand-offs or holds two locks, and `replay` compares only line numbers and one split flag.
- **Fix:** add the 47 traces in the [appendix](#appendix-proposed-traces). All pass on today's core. In `replay`, also compare kind, owner and key, allow attribute keys, and register modules one by one. Lifetime, reused addresses and nested events need Python tests that run for every entry in `CORES`; today they only run for `PythonCore`.
- **Before adding `nested-lock-taken-again-other-holds-only-that`:** it holds today's answer to C19. With C19 fixed it has to expect a split-lock race, `[[1, 2, 5]]`.

### C29 — Two tests prove less than they say (low, new)

- `tests/test_core.py:116-127` checks that events from inside the core are ignored. With that rule removed it still passes, because it registers no sequence.
- `tests/scenarios/test_caches.py:114`, `:140`, `:350` rely on a pause of 5 ms, although `CONTRIBUTING.md` rules out lucky timing. A lens delayed the first thread by 10 ms and 4 tests failed. I didn't rerun that one, and saw no failure in normal runs.

### C30 — `events.py` is not enough to write a second core from (medium for E04, new)

- **Missing:** what a race is, or a pointer to AD-1 to AD-3; that owners are compared by identity and not kept alive; that a channel adds up all earlier sends; that nested acquires each send an event, and another thread can release; that events from inside the core are ignored; what `Race.other` and `Race.key` hold when the other thread only checked, or used `clear`.
- **Wrong:** `:61` says that `on_read` is called "also if it found nothing". For attributes it isn't (`runtime.py:128`).

## Decisions needed

- **CD1 — When may frayed free a dict that it kept alive? (C2, C17, C26)** Options: as today, in any later event, which can deadlock; only in `end_test`, which needs more memory. A lens tried the second: both of its deadlocks were gone in 3 of 3 runs. Waiting until the thread holds no tracked lock did not help. **Recommended:** only in `end_test`, and stop tracking new dicts above a limit (INV-4), because a missed race is cheaper than a hang. The limit is untested.
- **CD2 — How should locks of the standard library count? (C10, C18) `[Spec conflict]` with AD-8.** Tracked, they hide races (`unittest.mock`). Untracked, they cause false alarms (`logging`, `queue`). Options: keep a list of modules and document the false alarms; or treat accesses under the same library lock as safe, without letting the lock order anything else, for every lock made in a standard-library module. **Recommended:** the second. Untested. Until then, `unittest.mock` belongs on the list.
- **CD3 — Split locks on objects that change hands through a locked list. `[Spec conflict]` inside AD-2.** A connection pool with a locked list hands each connection to one thread at a time. If the connection updates itself in two locked steps, frayed reports a split lock. AD-2 says two clocks prevent false alarms on such objects, but they do that only for unlocked accesses. **Recommended:** document it under "False alarms" now, and settle it with the open question whether split-lock reports stay on by default.
- **CD4 — Sequences with the lock at one end only. `[Spec conflict]` with the README.** For `with lock: n = self.n`, then `self.n = n + 1` without it, against `with lock: self.n = 0`: reported if the update runs first, missed if the reset does. The same goes for `self.n += 1` between two uses of any lock. The README says that a race is found "even if the threads never overlapped". **Recommended:** correct the README and guide now. A lens tried using the hand-off clock for the first case: found in both orders, and all 145 core and scenario tests pass, but its false alarms on real projects are unknown.
- **CD5 — Check-then-use on attributes.** `if self.conn is not None: self.conn.send()` against `self.conn = None` is not reported, and the guide doesn't say so. **Recommended:** list it under "What frayed can't see yet", and leave the feature to E03.

`pop` against `if k not in d` is D4 in the other review. I saw the same, and agree with its recommendation.

## Checked and found sound

- **Clock logic:** 33,555 random traces with 3 threads, 2 locks, 2 channels, removals and `clear`. No report outside the rules. Of the 27 misses, 24 come from keeping only the latest sequence per line, and 3 from C19.
- **Reused addresses and lifetime:** 2.1 million short-lived dicts, lists and objects in 3 threads, with and without `end_test` running beside them: no false race, no error, memory bounded.
- **Races inside the core:** random events from short-lived threads next to `end_test` and `take_races` gave no error and left nothing behind, on 3.14t, 3.15t and 3.14.1 (gap sweep).
- **Lock order in the core:** no two of its mutexes are ever held together (read, by me and two lenses).
- **Keys:** the program's `__eq__` and `__hash__` are not called by the core.
- **Correct programs, all quiet on three builds:** producer and consumer on a condition (own lock and bare, `wait` and `wait_for`), one lock per key, double-checked locking with a reset, copy on write, jobs that travel through two queues, a swapped buffer.
- **Attributes** of modules and `SimpleNamespace` are tracked.
- **Daemon threads at shutdown:** clean exits here, and in 15 and 8 runs of two lenses.
- **Fork:** see C6.
- **Condition and RLock:** save and restore, and nested acquires, match the standard library (read).

## Rejected

- **A dying thread breaks the iteration in `end_test`.** `WeakSet` iterates over a copy in 3.14 and 3.15.
- **A check-then-use stays open after the thread's own write.** Correct: another thread can still remove the key afterwards.
- **Tuples are compared part by part, not by identity.** A dict does the same.
- **`getrefcount` could be too low, so that a dict in use is dropped.** The gap sweep saw no case in 30,000 rounds on each of four builds. By reading, the worst outcome is a missed race.

## Not checked

- Linux and Windows, subinterpreters, greenlets.
- Speed as such (E04), beyond the cases above.
- The builder's table of real projects. Only the test programs named here were run.
- Whether the fixes tried here work together. Each was tried alone, or with one or two others.

## How the review ran

BMad `bmad-code-review` at level `high`, unattended, `fixes=handoff`. Six lenses and one gap sweep ran at my own model (Opus 5.6), and I reran their claims unless a finding says otherwise; the mutant totals in C28 are the lens's. In the checkout, only this file was written, plus the skill's own rendered files in `_bmad/render/`, which git ignores. The programs are in `/tmp/frayed-review-detector.lxNa/r/`, which won't last.

## Appendix: proposed traces

One file each in `tests/traces/`, for C28. All 47 pass on today's core with the harness as it is. They come from the test-strength lens; I ran them once more.

```text
act-then-use {"sequences":{"2":{"1":"check-then-act"},"4":{"3":"check-then-use"}},"steps":[["a","read","c.k",1],["a","write","c.k",2],["a","read","c.k",3],["a","read","c.k",4],["b","write","c.k",5]],"races":[[1,2,5]]}
check-act-and-check-again {"sequences":{"2":{"1":"check-then-act"}},"steps":[["a","read","c.k",1],["a","write","c.k",2],["a","send","q"],["b","receive","q"],["a","read","c.k",1],["a","write","c.k",2],["b","write","c.k",5]],"races":[[1,2,5]]}
check-again-after-the-hand-off {"sequences":{"2":{"1":"check-then-act"}},"steps":[["b","read","c.k",1],["b","send","q"],["b","read","c.k",1],["a","receive","q"],["a","read","c.k",1],["a","write","c.k",2]],"races":[[1,2,2]]}
checked-removal-then-check-then-use {"sequences":{"2":{"1":"check-then-act"},"4":{"3":"check-then-use"}},"steps":[["a","read","c.k",1],["a","remove","c.k",2],["b","read","c.k",3],["b","read","c.k",4]],"races":[[3,4,2]]}
clear-interrupts-an-update {"sequences":{"2":[1]},"steps":[["a","read","c.k",1],["a","write","c.k",2],["b","clear","c.",7]],"races":[[1,2,7]]}
count-or-create-read-later {"sequences":{"2":{"1":"check-then-act"},"4":{"1":"read-modify-write"}},"steps":[["a","read","c.k",1],["a","write","c.k",4],["b","read","c.k",1]],"races":[]}
count-or-create {"sequences":{"2":{"1":"check-then-act"},"4":{"1":"read-modify-write"}},"steps":[["b","read","c.k",1],["a","read","c.k",1],["a","write","c.k",4]],"races":[]}
double-checked-locking-sites-reversed {"sequences":{"2":{"1":"check-then-act","3":"check-then-act"}},"steps":[["a","read","c.k",3],["b","read","c.k",3],["a","acquire","l"],["a","read","c.k",1],["a","write","c.k",2],["a","release","l"],["b","acquire","l"],["b","read","c.k",1],["b","release","l"],["c","read","c.k",3]],"races":[]}
hand-off-between-two-locked-steps {"sequences":{"2":{"1":"check-then-act"}},"split_lock":true,"steps":[["b","acquire","l"],["b","write","c.k",5],["b","release","l"],["a","acquire","l"],["a","read","c.k",1],["a","release","l"],["b","send","q"],["a","receive","q"],["a","acquire","l"],["a","write","c.k",2],["a","release","l"]],"races":[[1,2,5]]}
hand-off-inside-a-sequence {"sequences":{"2":[1]},"steps":[["a","read","c.k",1],["a","send","q"],["a","write","c.k",2],["b","receive","q"],["b","write","c.k",5]],"races":[[1,2,5]]}
lock-held-over-the-end-of-a-test {"sequences":{"2":{"1":"check-then-act"}},"split_lock":true,"steps":[["a","acquire","l"],["m","end_test"],["a","read","c.k",1],["a","release","l"],["a","acquire","l"],["a","write","c.k",2],["a","release","l"],["b","acquire","l"],["b","write","c.k",5],["b","release","l"]],"races":[[1,2,5]]}
lock-order-is-not-handed-over {"sequences":{"2":{"1":"check-then-act"}},"split_lock":true,"steps":[["a","acquire","l"],["a","read","c.k",1],["a","release","l"],["a","acquire","l"],["a","write","c.k",2],["a","release","l"],["b","acquire","l"],["b","release","l"],["b","send","q"],["c","receive","q"],["c","acquire","l"],["c","read","c.k",1],["c","release","l"],["c","acquire","l"],["c","write","c.k",2],["c","release","l"]],"races":[[1,2,2]]}
lock-order-of-an-earlier-test {"sequences":{"2":[1]},"steps":[["a","acquire","l"],["a","release","l"],["m","end_test"],["a","read","c.k",1],["a","write","c.k",2],["b","acquire","l"],["b","release","l"],["b","read","c.k",1],["b","write","c.k",2]],"races":[[1,2,2]]}
lock-taken-after-the-write {"sequences":{"2":{"1":"check-then-act"}},"steps":[["b","write","c.k",5],["b","acquire","l"],["b","release","l"],["a","acquire","l"],["a","read","c.k",1],["a","release","l"],["a","acquire","l"],["a","write","c.k",2],["a","release","l"]],"races":[]}
locked-updates-in-turns {"sequences":{"2":[1]},"steps":[["a","acquire","l"],["a","read","c.k",1],["a","write","c.k",2],["a","release","l"],["b","acquire","l"],["b","read","c.k",1],["b","write","c.k",2],["b","release","l"],["a","acquire","l"],["a","read","c.k",1],["a","write","c.k",2],["a","release","l"]],"races":[]}
locked-write-after-an-unlocked-read {"sequences":{"2":[1]},"steps":[["a","read","c.k",1],["b","read","c.k",1],["b","acquire","l"],["b","write","c.k",2],["b","release","l"],["a","acquire","l"],["a","write","c.k",2],["a","release","l"]],"races":[[1,2,2]]}
many-reads-between-check-and-act: a reads c.k at 1, then 70 other keys at 1, then writes c.k at 2; b writes c.k at 5. Expects [[1, 2, 5]].
nested-lock-taken-again-other-holds-only-that {"sequences":{"2":[1]},"steps":[["a","acquire","l"],["a","acquire","m"],["a","read","c.k",1],["a","release","m"],["a","acquire","m"],["a","write","c.k",2],["a","release","m"],["a","release","l"],["b","acquire","m"],["b","write","c.k",5],["b","release","m"]],"races":[]}
nested-lock-taken-again {"sequences":{"2":[1]},"steps":[["a","acquire","l"],["a","acquire","m"],["a","read","c.k",1],["a","release","m"],["a","acquire","m"],["a","write","c.k",2],["a","release","m"],["a","release","l"],["b","acquire","l"],["b","acquire","m"],["b","read","c.k",1],["b","write","c.k",2],["b","release","m"],["b","release","l"]],"races":[]}
old-lock-clock-after-a-hand-off {"sequences":{"2":[1]},"steps":[["a","acquire","l"],["a","release","l"],["a","read","c.k",1],["a","write","c.k",2],["a","send","q"],["b","receive","q"],["b","acquire","l"],["b","release","l"],["b","read","c.k",1],["b","write","c.k",2]],"races":[]}
one-thread-alone {"sequences":{"2":[1]},"steps":[["b","send","q"],["a","read","c.k",1],["a","write","c.k",2],["a","read","c.k",1],["a","write","c.k",2]],"races":[]}
other-thread-checked-first {"sequences":{"2":{"1":"check-then-act"}},"steps":[["b","read","c.k",1],["a","read","c.k",1],["a","write","c.k",2]],"races":[[1,2,2]]}
own-plain-write-settles-the-check {"sequences":{"2":{"1":"check-then-act"}},"steps":[["a","acquire","l"],["a","read","c.k",1],["a","write","c.k",5],["a","release","l"],["b","acquire","l"],["b","read","c.k",1],["b","release","l"],["a","acquire","l"],["a","write","c.k",2],["a","release","l"]],"races":[]}
own-removal-settles-the-check {"sequences":{"2":{"1":"check-then-act"}},"steps":[["a","acquire","l"],["a","read","c.k",1],["a","remove","c.k",6],["a","release","l"],["b","acquire","l"],["b","read","c.k",1],["b","release","l"],["a","acquire","l"],["a","write","c.k",2],["a","release","l"]],"races":[]}
own-write-does-not-settle-a-use {"sequences":{"2":{"1":"check-then-use"}},"steps":[["a","read","c.k",1],["a","write","c.k",5],["a","read","c.k",2],["b","remove","c.k",6]],"races":[[1,2,6]]}
own-write-does-not-settle-an-update {"sequences":{"2":[1]},"steps":[["a","read","c.k",1],["a","write","c.k",5],["b","write","c.k",6],["a","write","c.k",2]],"races":[[1,2,6]]}
plain-write-again-after-the-hand-off {"sequences":{"2":[1]},"steps":[["a","write","c.k",5],["a","send","q"],["a","write","c.k",5],["b","receive","q"],["b","read","c.k",1],["b","write","c.k",2]],"races":[[1,2,5]]}
release-too-early {"sequences":{"2":[1]},"steps":[["a","acquire","l"],["a","release","l"],["a","read","c.k",1],["a","write","c.k",2],["b","acquire","l"],["b","release","l"],["b","read","c.k",1],["b","write","c.k",2]],"races":[[1,2,2]]}
removal-interrupts-a-check {"sequences":{"2":{"1":"check-then-act"}},"steps":[["a","read","c.k",1],["a","write","c.k",2],["b","remove","c.k",6]],"races":[[1,2,6]]}
removal-interrupts-an-update {"sequences":{"2":[1]},"steps":[["a","read","c.k",1],["a","write","c.k",2],["b","remove","c.k",6]],"races":[[1,2,6]]}
removed-and-put-back {"sequences":{"2":{"1":"check-then-use"}},"steps":[["b","remove","c.k",6],["b","write","c.k",5],["a","read","c.k",1],["a","read","c.k",2]],"races":[[1,2,6]]}
sequence-does-not-span-tests {"sequences":{"2":[1]},"steps":[["a","read","c.k",1],["m","end_test"],["a","write","c.k",2],["b","write","c.k",5]],"races":[]}
set-then-check-then-use {"sequences":{"2":{"1":"check-then-use"}},"steps":[["b","write","c.k",5],["a","read","c.k",1],["a","read","c.k",2]],"races":[]}
split-lock-handed-over-by-a-third-thread {"sequences":{"2":{"1":"check-then-act"}},"steps":[["a","acquire","l"],["a","read","c.k",1],["a","release","l"],["a","acquire","l"],["a","write","c.k",2],["a","release","l"],["a","send","q"],["c","receive","q"],["c","send","r"],["b","receive","r"],["b","acquire","l"],["b","read","c.k",1],["b","release","l"],["b","acquire","l"],["b","write","c.k",2],["b","release","l"]],"races":[]}
split-lock-other-thread-checked-first {"sequences":{"2":{"1":"check-then-act"}},"split_lock":true,"steps":[["b","acquire","l"],["b","read","c.k",1],["b","release","l"],["a","acquire","l"],["a","read","c.k",1],["a","release","l"],["a","acquire","l"],["a","write","c.k",2],["a","release","l"]],"races":[[1,2,2]]}
split-lock-then-an-unlocked-check {"sequences":{"2":{"1":"check-then-act"}},"split_lock":true,"steps":[["a","acquire","l"],["a","read","c.k",1],["a","release","l"],["a","acquire","l"],["a","write","c.k",2],["a","release","l"],["b","acquire","l"],["b","release","l"],["b","read","c.k",1]],"races":[[1,2,2]]}
split-lock-two-hand-offs-add-up {"sequences":{"2":{"1":"check-then-act"}},"steps":[["a","acquire","l"],["a","read","c.k",1],["a","release","l"],["a","acquire","l"],["a","write","c.k",2],["a","release","l"],["a","send","q"],["b","send","r"],["c","receive","q"],["c","receive","r"],["c","acquire","l"],["c","read","c.k",1],["c","release","l"],["c","acquire","l"],["c","write","c.k",2],["c","release","l"]],"races":[]}
split-lock-two-senders-one-receiver {"sequences":{"2":{"1":"check-then-act"}},"steps":[["a","acquire","l"],["a","read","c.k",1],["a","release","l"],["a","acquire","l"],["a","write","c.k",2],["a","release","l"],["a","send","q"],["b","send","q"],["c","receive","q"],["c","acquire","l"],["c","read","c.k",1],["c","release","l"],["c","acquire","l"],["c","write","c.k",2],["c","release","l"]],"races":[]}
two-hand-offs-add-up {"sequences":{"2":[1]},"steps":[["a","read","c.k",1],["a","write","c.k",2],["a","send","q"],["b","send","r"],["c","receive","q"],["c","receive","r"],["c","read","c.k",1],["c","write","c.k",2]],"races":[]}
two-locks-split-other-holds-one {"sequences":{"2":[1]},"split_lock":true,"steps":[["a","acquire","l"],["a","acquire","m"],["a","read","c.k",1],["a","release","m"],["a","release","l"],["a","acquire","l"],["a","acquire","m"],["a","write","c.k",2],["a","release","m"],["a","release","l"],["b","acquire","m"],["b","write","c.k",5],["b","release","m"]],"races":[[1,2,5]]}
two-senders-one-receiver {"sequences":{"2":[1]},"steps":[["a","read","c.k",1],["a","write","c.k",2],["a","send","q"],["b","send","q"],["c","receive","q"],["c","read","c.k",1],["c","write","c.k",2]],"races":[]}
two-writes-before-the-sequence {"sequences":{"2":[1]},"steps":[["b","write","c.k",5],["b","write","c.k",6],["a","read","c.k",1],["a","write","c.k",2]],"races":[[1,2,5],[1,2,6]]}
unlocked-write-after-a-locked-read {"sequences":{"2":[1]},"steps":[["a","acquire","l"],["a","read","c.k",1],["a","release","l"],["a","write","c.k",2],["b","acquire","l"],["b","write","c.k",5],["b","release","l"]],"races":[[1,2,5]]}
unlocked-write-hidden-by-a-locked-one {"sequences":{"2":[1]},"steps":[["b","write","c.k",5],["c","acquire","l"],["c","write","c.k",5],["c","release","l"],["a","acquire","l"],["a","read","c.k",1],["a","write","c.k",2],["a","release","l"]],"races":[[1,2,5]]}
update-again-after-the-hand-off {"sequences":{"2":[1]},"steps":[["a","read","c.k",1],["a","write","c.k",2],["a","send","q"],["a","read","c.k",1],["a","write","c.k",2],["b","receive","q"],["b","write","c.k",5]],"races":[[1,2,5]]}
value-read-before-a-settled-check {"sequences":{"2":{"1":"read-modify-write","3":"check-then-act"}},"steps":[["a","read","c.k",1],["a","read","c.k",3],["a","write","c.k",5],["a","write","c.k",2],["b","write","c.k",6]],"races":[[1,2,6]]}
writes-on-both-sides {"sequences":{"2":[1]},"steps":[["b","write","c.k",5],["a","read","c.k",1],["a","write","c.k",2],["b","write","c.k",6]],"races":[[1,2,5],[1,2,6]]}
```

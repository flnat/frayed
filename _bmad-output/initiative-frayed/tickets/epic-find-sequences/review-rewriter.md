# Review of the rewriter and the plugin (stories 1.1 and 1.2)

Independent audit of commit `9ab04c0` on 2026-12-28. Skill `bmad-code-review`, level high, unattended, `workflow.fixes=handoff`. No code was changed.

## Verdict

**The rewriting itself is sound enough to build on. `pytest --frayed` as a whole is not yet.**

- **Sound:** what an expression returns, raises and evaluates, and in which order. 13,837 of CPython's own tests and about 6,000 random programs gave no difference in that respect.
- **Not sound, changed behavior:** `--frayed` breaks correct projects. Every `trio.run` fails, 20 tests in Jinja, 2 in toolz and 2 in cloudpickle go from passing to failing, functions compiled by numba fail, and some correct programs deadlock.
- **Not sound, false alarms:** code that holds one lock from start to end is reported, with the untrue sentence "The lock is released between the two steps."

F1 to F6, F13, F14 and F27 should be fixed before the benchmark (E02) measures anything, and before the next alpha. F3 and F4 get worse with story 1.3, because test files will then be rewritten too.

Some causes lie in `core/` and `sync/`, the other reviewer's half. They are listed because they show up through this half; they are marked **(other half)**. The numbers are not a ranking; F27 to F32 came last.

All findings were reproduced with the unchanged code of that commit on free-threaded 3.14.10, unless a finding says otherwise. "Fix tried" means that the fix was applied to a private copy and that the reproduction then passed.

## Changed behavior and crashes (INV-1)

### F1 — Correct programs deadlock, because finalizers run inside frayed (high, other half)

- **Where:** `src/frayed/core/python.py:383-391` (cleanup), `:448-469` (shard mutex).
- **Cause 1:** frayed keeps a `dict` alive after the program dropped it, and frees it later, in whatever code runs at that moment. A `__del__` inside then runs there, even if that code holds the lock that the `__del__` needs. One thread is enough:

  ```python
  class Conn:
      def __init__(self, pool): self.pool = pool
      def __del__(self):
          with self.pool.lock: self.pool.open -= 1
  def request(pool, key):
      cache = {}
      if key not in cache: cache[key] = Conn(pool)
      del cache                       # closes the connection here
      with pool.lock:
          seen = {}
          if key not in seen: seen[key] = 1
  ```

  `pool` is an object with `lock = threading.Lock()` and `open = 0`. Calling `request` in a loop hangs within 500 rounds: `locks.py:55 acquire`, from `Conn.__del__`, from `python.py:390 _reference`.
- **Cause 2:** a garbage collection can start while a shard mutex is held. Thread A then runs a `__del__` that waits for a user lock, whose holder B waits for the shard mutex (`python.py:448`). Hung on both runs.
- **Expected:** both finish, as they do without `--frayed`.
- **Fix:** not proven. Free kept objects only where no user lock is held, and never let user code run while a mutex is held.

### F2 — Tracked locks are not `_thread` locks, which breaks Trio (high, other half)

- **Where:** `src/frayed/sync/locks.py:42-43`, `:88-99`. Breaks AD-7.
- **Reproduction:** `def test(): trio.run(main)`, with `async def main(): return 1`.
- **Happens:** `trio.TrioInternalError`, with 0 modules analysed. Trio asserts `self.lock.__class__.__module__ == "_thread"`. 20 of Jinja's tests fail this way. `isinstance(threading.Lock(), _thread.LockType)` is also `False`.
- **Expected:** passes. The existing test checks only the other direction, `isinstance(original(), Lock)`.
- **Fix tried:** a `__class__` property on `_Tracked` that returns `type(self._lock)`. All 911 Jinja tests then pass.

### F3 — Four public names appear in every analysed module (high)

- **Where:** `src/frayed/rewrite/hook.py:60`, `src/frayed/runtime.py:341-350`.
- **Reproduction:** `[cls() for _, cls in inspect.getmembers(app, inspect.isclass)]`, or `__all__ = [n for n in dir() if not n.startswith("_")]`.
- **Happens:** `TypeError: Item.__init__() missing 4 required positional arguments`; `__all__` gains `@frayed_place` and three more, and `from app import *` copies them. Code that registers every class of a module registers `Place` and `Item`. Two toolz tests fail for this reason.
- **Expected:** the module has the names its source gives it.
- **Same cause:** `types.FunctionType(f.__code__, {})` raises `NameError: name '@frayed_item' is not defined`.
- **Fix tried:** put the helpers in `builtins` instead. toolz then passes (193 of 193), as do frayed's own `test_plugin`, `test_same_behavior`, `test_core` and `test_docs`. Only a class body whose metaclass namespace defines `__missing__` still fails (`TypeError: 'str' object is not callable`).

### F4 — frayed's own frames sit between user frames (high)

- **Where:** `src/frayed/rewrite/hook.py:61`; `src/frayed/runtime.py:128`, `:141`, `:147`, `:247`, `:257`, `:263`, `:270`, `:293`.
- **Reproduction 1:** `old.py` starts with `warnings.warn("old", DeprecationWarning, stacklevel=2)` and `other.py` imports it. The project sets `filterwarnings = error` and `ignore::DeprecationWarning:other`.
- **Happens:** passes without `--frayed`. With it, collection stops with `DeprecationWarning: old`, because the warning now points to `frayed/rewrite/hook.py`.
- **Reproduction 2:** a deprecated property that warns with `stacklevel=2`. The warning points to `frayed/runtime.py:141`, so filters by module stop working and `w[0].filename` is wrong.
- **Reproduction 3:** a property setter that sets the same property on its parent, 600 levels deep: `RecursionError` only with `--frayed`. Without it, 900 levels pass.
- **Also:** `sys._getframe(1)` in `__setitem__` or `__contains__`, and the last entry of a traceback, are frayed's.
- **Expected:** the user's file and line.
- **Fix tried for imports:** once the helpers are in `builtins`, override only `Loader.get_code` and drop `exec_module`. The import frame disappears, and `runpy` still works.
- **Accesses need a decision,** see D1.

### F5 — Exceptions from a user's signal handler are swallowed (high)

- **Where:** every `except Exception` in `src/frayed/runtime.py` (`:49` to `:336`); the same pattern in `hook.py:55` and `session.py:56`, `:75`.
- **Reproduction:** `signal.setitimer(ITIMER_REAL, 0.3)`, a handler that raises `TimeoutError`, and a loop of `self.n += 1`.
- **Happens:** the exception often arrives while frayed's code runs, and is then recorded as "error(s) inside frayed" and dropped. 3 of 3 runs: `DID NOT RAISE TimeoutError`. A loop without its own limit would never end.
- **Expected:** `TimeoutError` after 0.3 s.
- **Fix tried:** in `record_fault`, raise again if the innermost traceback frame is not one of frayed's.

### F6 — A lock stays locked after a `RecursionError` (high, other half)

- **Where:** `src/frayed/sync/locks.py:54-62`, `:70-76`.
- **Reproduction:** `def walk(self): with self.lock: self.walk()` with an `RLock`, inside `pytest.raises(RecursionError)`. Then another thread calls `lock.acquire(timeout=1)`.
- **Happens:** `False`. The error was raised after the real acquire, or before the real release. Any later user of the lock waits forever.
- **Expected:** `True`.
- **Fix tried:** release the real lock in a `finally`, also in `__exit__`, and again if recording the acquire fails.

### F7 — Module specs can no longer be pickled or copied (medium)

- **Where:** `src/frayed/rewrite/hook.py:43`, `:97`. The loader holds the core, and the core holds mutexes.
- **Reproduction:** `pickle.dumps(app.__spec__)` or `copy.deepcopy(app.__loader__)`.
- **Happens:** `TypeError: cannot pickle '_thread.lock' object`. Two cloudpickle tests fail.
- **Expected:** works, as with `SourceFileLoader`.
- **Fix tried:** `__reduce__` that returns `SourceFileLoader, (self.name, self.path)`. The cloudpickle tests then pass.

### F8 — The finder also asks the finders in front of it (medium)

- **Where:** `src/frayed/rewrite/hook.py:81-88`; for the second part `src/frayed/runtime.py:20-30`, `src/frayed/session.py:35-39`.
- **Happens:**
  - A finder that a test inserts at position 0 is called twice per import, so `finder.calls == ["x"]` fails.
  - A second finder that delegates like frayed's recurses until `RecursionError`. So does `pytester.runpytest_inprocess("--frayed")` inside a `--frayed` run.
  - The inner run also switches the outer one off without a word: the next racy test passes with `0 race(s) found`.
- **Expected:** each finder is asked once; the outer run goes on.
- **Fix tried:** ask only the finders after `self`. Not tried: restore the previous core and faults in `stop`.

### F9 — frayed can crash pytest before the first test (medium)

- **Where:** `src/frayed/rewrite/hook.py:103-112`, called without a guard from `src/frayed/session.py:27`. Breaks INV-5.
- **Reproduction:** a `-p` plugin registers a module through `importlib.util.LazyLoader`, and that module needs a missing optional dependency.
- **Happens:** `getattr(module, "__file__", None)` loads the module. pytest ends with `ImportError` and runs nothing.
- **Expected:** runs as without `--frayed`.
- **Fix tried:** read `__file__` from `object.__getattribute__(module, "__dict__")`. The call should also be guarded with `record_fault`: today any fault in `Session.__init__` ends the run.

### F10 — Forked children hang (medium)

- **Where:** `src/frayed/session.py:33`, `:55`, `:73`; `src/frayed/rewrite/sites.py:15`.
- **Cause:** the fork handler clears only `runtime._core`. The session's hooks in the child still lock `self.core`, whose mutex another thread may have held.
- **Reproduction:** run each test in a forked child, as pytest-forked does, while one background thread makes locked updates. pytest-forked itself was not tried.
- **Happens:** 21 children hung in `end_test` before I stopped the run; none of 200 without `--frayed`. `sites._mutex` has the same gap: 4 of 1,500 children hung while importing. The security lens measured that, and I did not rerun it.
- **Also:** tests in forked children are never analysed, and nothing says so.
- **Fix:** not tried. In the child, turn the session's hooks off and make new mutexes.

### F11 — Tracebacks name the wrong line of a multi-line access (medium)

- **Where:** `src/frayed/rewrite/transform.py:190` (items), `:153-161` (method calls). On 3.14 and 3.15.
- **Happens:** `return d[⏎k⏎]` fails on the line of `]` instead of `d[`. `(d⏎.pop("missing"))` fails on the line of `d` instead of `.pop`.
- **Cause:** Python takes the line of an attribute from its end.
- **Fix tried:** for items, end the new attribute where the item starts; for method calls, move the call to the end line of the method name. All seven multi-line cases then match.

### F12 — Smaller differences a program can see (low)

All in `src/frayed/rewrite/transform.py` unless noted. On 3.14 and 3.15:

| Code | Expected | With frayed |
|---|---|---|
| `C.__static_attributes__`, attributes set outside `__init__` (`:128`) | `('a', 'b')` | `()` |
| `from __future__ import annotations; def f(x: d.pop('a'))`; also `annotationlib` with `STRING` (`:142`) | `"d.pop('a')"` | `"@frayed_method(d, 'pop', 0)('a')"` |
| `class A: class B(*[object for x.__y in (1,)])` (`:87-92`) | sets `_A__y` | sets `_B__y` |
| `a.__debug__ = 1` | `SyntaxError` | runs |
| A syntax error in user code (`hook.py:57`) | `__context__` is `None` | the same error again |
| `hasattr` on a descriptor whose metaclass `__getattr__` raises (`runtime.py:104`) | not called | called, and counted as an error inside frayed |

### F27 — Functions compiled by numba stop working (high)

- **Where:** `src/frayed/rewrite/transform.py:122-196`. Tried with numba 0.68.1 on 3.14.1.
- **Reproduction:** `@njit` on `def fill(out, x): for i in range(len(out)): out[i] = x`, or on a function with `a[i] += a[i - 1]`.
- **Happens:** `TypingError: Untyped global name '@frayed_item'`. A function that assigns no item still works. Other tools that compile from bytecode should be hit too; none was tried.
- **Expected:** the function compiles, as without `--frayed`.
- **Workaround today:** name all *other* packages in `frayed_packages`. One module or function can't be left out.
- **Fix:** needs a decision, see D5.

### F28 — Three smaller breaks in the patched classes (medium, other half)

- `src/frayed/sync/locks.py:70-76`: `lock.__exit__()` without arguments raises `TypeError` and leaves the lock held. Expected: released. Fix: `def __exit__(self, *exc_info)`.
- `src/frayed/sync/threads.py:33`: `join` calls the user's own `is_alive`. If that raises, `join` raises. If it returns `True` as a health check, the join isn't recorded and later code is falsely reported. Fix: call the original `Thread.is_alive`.
- `src/frayed/sync/queues.py:15-20`: the channel is stored in the queue's `__dict__`. A `Queue` subclass with its own `__getstate__` can no longer be pickled or deep-copied after a `put`: `TypeError: cannot pickle '_thread.lock' object`.

## False alarms on correct code

### F13 — A read of another object starts a sequence (high)

- **Where:** `src/frayed/rewrite/sequences.py:7-13` states the assumption, `src/frayed/core/python.py:403-424` relies on it.
- **Cause:** the analysis proves that the *place in the code* was read in this call, not that *this object* was read there. The core then uses what the same thread read on that object in an earlier call.
- **Reproduction:** a textbook LRU cache, one `Lock` around every method:

  ```python
  def _unlink(self, node):
      before, after = node.prev, node.next
      before.next = after
      after.prev = before
  ```

- **Happens:** `split-lock read-modify-write race on Node.prev … The lock is released between the two steps.` In 10 of 10 runs. It isn't released.
- **Also reported, both fully locked:** `if old.active: old.active = False; new.active = True`, and `if name in self.owners: …; name = new; self.owners[name] = owner`.
- **Expected:** no report (INV-4).
- **Fix tried:** remember per thread which location each read site touched last, and accept a start only if it is the current location. All three are quiet, and the real races in the same file are still found.

### F14 — A thread that outlives a test races with the past (high, other half)

- **Where:** `src/frayed/core/python.py:325-340`, called from `src/frayed/session.py:55`.
- **Reproduction:** a module fixture runs two threads that do `with self.lock: self.n += 1`, next to 200 tests that only sleep for 1 ms.
- **Happens:** 45 and 46 of 200 tests fail with `No lock or hand-off puts these in order.` The generation is raised before the shards are emptied, so a thread with fresh clocks meets old accesses.
- **Expected:** 200 passed.
- **Fix tried:** store the generation with each owner, and drop owners from an older one.

### F15 — The analysis pairs reads that did not run (medium)

- **Where and reproduction,** each under one lock, each reported as a split-lock race:
  - `src/frayed/rewrite/sequences.py:235-249`: `if (only_new and key not in self.items) or force: self.items[key] = value`. The second half alone can make it true.
  - `:354-359`: `with suppress(ValueError): …; v = self.n`, then `self.n = v + 1`. The body of a `with` is assumed to finish.
- **Seen in the analysis only, not end to end:** `use` drops `d[k]` starts and keeps the rest (`:162-168`), `first_lookups` trusts the first statement (`:442-468`), and a `break` through `finally` keeps an old value (`:337-340`).
- **Also a miss:** `with suppress(KeyError): return self.items[k]` makes everything after it unreachable, so the cache bug below it isn't found. The same code with `try`/`except KeyError` is.
- **Fix tried** for `and`/`or` and `use`. For `suppress`, not tried: treat it like `try`/`except`.

### F16 — `setdefault` of an existing key counts as a write (medium)

- **Where:** `src/frayed/runtime.py:319-323`.
- **Reproduction:** `self.d.setdefault(k, 0)`, then `with self.lock: self.d[k] += 1`, in two threads.
- **Happens:** a read-modify-write race that names the `setdefault` line. It can't lose an update, because the update has already found the key.
- **Expected:** no report. The guide recommends `setdefault`.
- **Fix:** not tried. Give `setdefault` an effect of its own that interrupts only a check that found nothing.

### F17 — Setting up an object outside a direct `self.x = …` (medium)

- **Where:** `src/frayed/rewrite/transform.py:79-84`, `:163-172`.
- **Reproduction:** correct double-checked locking around an object whose `__init__` calls `self.reset()`, or a dataclass with `__post_init__`. One thread creates it; another updates it under its lock.
- **Happens:** reported in 4 of 4 runs, naming the set-up line. With `self.n = 0` directly in `__init__` it is quiet.
- **Fix:** not tried. Treat an object as under construction while its `__init__` runs, whatever code sets the attribute.

### F18 — `self.items += [1]` is reported as a lost update (medium)

- **Where:** `src/frayed/rewrite/transform.py:98-110`.
- **Happens:** two threads that extend a list, or do `|=` on a set or dict, are reported. Each stores the same object back, and no item is lost (two lenses counted 80,000 of 80,000 and 200,000 of 200,000).
- **Expected:** no report, unless another write puts a different object there.
- **Fix:** not tried. Skip the write event if the stored object is the one just read and its type is mutable.

### F19 — A hand-off made by a finalizer is lost (medium, other half)

- **Where:** `src/frayed/core/python.py:351`. Events are dropped while the thread is inside the core, and collections often start there.
- **Reproduction:** a handle in a reference cycle gives its connection back to a locked pool in `__del__`; the next thread takes it and does `self.uses += 1`.
- **Happens:** 22 of 31 tests failed; all pass without `--frayed`.
- **Fix:** not tried.

### F29 — Code that runs under a lock of `logging` or `queue` is reported (medium, other half)

- **Where:** `src/frayed/sync/locks.py:12-14`, `:38-39`. Those locks are left untracked on purpose (AD-8), but user code runs while they are held.
- **Reproduction:** `class H(logging.Handler): def emit(self, record): self.count += 1`, used from two threads. Also a `queue.Queue` subclass that checks and fills a dict in `_put`, and `with q.mutex: self.n += 1`.
- **Happens:** all three are reported with "No lock or hand-off puts these in order."
- **Expected:** no report, because one lock covers the whole sequence. The guide doesn't name this case.
- **Fix:** not tried. Record these locks as held, without letting them order threads.

### F30 — Writes at module level count as interrupting writes (medium)

- **Where:** `src/frayed/rewrite/transform.py:163-172`.
- **Reproduction:** `settings.py` has `current = Settings(); current.hits = 0`. One thread imports it first. Another runs `from settings import current`, then `with lock: current.hits += 1`.
- **Happens:** a race that names `settings.py` in `<module>`. The import system has already put the two in order.
- **Expected:** no report.
- **Fix:** not tried. Treat such writes like those to `self` in `__init__`.

### F31 — A fault inside frayed fails correct tests (medium)

- **Where:** `src/frayed/runtime.py:44-69`, `src/frayed/session.py:66-68`. Breaks INV-5.
- **Reproduction:** make `PythonCore.on_acquire`, `on_release` or `new_channel` raise, and run a correctly locked counter.
- **Happens:** the lost event removes the ordering, so the test fails with a race, next to "The analysis is incomplete".
- **Expected:** the test's result stays the same. The existing test breaks only `on_write`, where a loss can only hide races.
- **Fix:** not tried. After a lost ordering event, stop failing tests.

## Races that are missed or not shown

### F20 — Races are counted, but nobody can see where (medium)

- **Where:** `src/frayed/session.py:59-69`, `:108-112`. Breaks INV-3 and AD-12.
- **Cause:** the summary leaves races out because "Failed tests already show their races". These don't:

| Test with a race | Output with `--frayed` |
|---|---|
| `@xfail` | `1 xfailed`, `1 race(s) found`, no place, exit 0 |
| `@xfail(strict=True)` that passes | **changes from failed (exit 1) to `1 xfailed` (exit 0)** |
| ends with `pytest.skip()` | `1 skipped`, no place, exit 0 |
| `unittest.TestCase` with a failing assertion | only the assertion |
| failing test with `--show-capture=no` | only the assertion |

- **Expected:** both places are shown, and `--frayed` never turns a failure into a success.
- **Fix:** list every race that no failure showed. Whether an xfail test should fail is D2.

### F21 — A race during import is blamed on the first test (medium)

- **Where:** `src/frayed/session.py:42-43`, `:71-80`; `src/frayed/report.py:73`.
- **Reproduction:** a module that races while it is imported, and `def test_innocent(): pass`.
- **Happens:** `ERROR at setup of test_innocent`. With `-n2`, one innocent test per worker. With `--collect-only` the summary says "Seen in 1 test", though none ran.
- **Expected:** "outside a test".
- **Fix:** not tried. Call `_races(OUTSIDE)` and `end_test()` when collection ends, and print the label instead of counting it as a test.

### F22 — Project modules are skipped without a word (medium)

- **Where:** `src/frayed/rewrite/hook.py:33-40`, `:91-99`. The guide says that all modules under the root are analysed, except virtual environments.
- **Happens:** the racy test passes with `0 race(s) found` in each case:
  - `pyvenv.cfg` in the project root (`python -m venv .`) or in any folder above it.
  - `pytest.register_assert_rewrite("app")`, `python_files = *.py`, or a project that ships a pytest plugin. pytest's own loader takes these.
  - `--typeguard-packages=app`, tried with the real typeguard: any loader that isn't exactly `SourceFileLoader`.
- **Also:** "N module(s) analysed" counts modules that were only looked up with `find_spec`, and modules whose rewriting failed. For a failed one, the summary prints a traceback (1,900 lines in one case) that never names the module.
- **Expected:** analysed, or listed as not analysed.
- **Fix:** not tried. Stop at the root in `_is_installed`; at the end, list modules in scope that `Loader` didn't run; count in the loader.

### F23 — A check followed by `-=` under a lock is missed (medium)

- **Where:** `src/frayed/rewrite/transform.py:98-110`, `src/frayed/rewrite/sequences.py:330-332`.
- **Reproduction:** `if self.left > 0:`, then `with self.lock: self.left -= 1`, in two threads.
- **Happens:** nothing is reported. With `self.left = 0` instead, it is. The guide lists check-then-act without this exception.
- **Fix:** not tried. Let an augmented assignment also end the checks around it.

### F24 — `match` is not seen as a check (low)

- **Where:** `src/frayed/rewrite/sequences.py:470-485`.
- **Happens:** `match self.state: case "idle": self.state = "busy"` is not reported, `if self.state == "idle": self.state = "busy"` is. Fix it, or add it to "What frayed can't see yet".

## Reports, packaging and documentation

### F25 — Tools that run after the build can change the published packages (medium)

- **Where:** `.github/workflows/release.yml:56-70`, `scripts/test_package.sh:18-19`, `.github/workflows/dependabot-auto-merge.yml:3-7`, `:29-34`.
- **Happens:** the `build` job builds `dist/`, then installs and runs pytest-xdist, mypy, ruff and their dependencies, without hashes, and only then uploads `dist/` for publishing. Their small updates are merged without a person. In a copy, a test-time plugin changed the wheel, and the script still succeeded. The security lens ran that; I only read the workflow.
- **Expected:** nothing that runs after the build can change what is uploaded.
- **Fix:** upload right after `uv build`, and test the downloaded packages in another job that `publish` also needs.

### F32 — Rules that can break without a test noticing (medium)

I broke the first four in a copy, and `tests/test_plugin.py` still passed. The lens saw all 210 tests pass, for these and the rest:

- `frayed_packages` matches nothing at all (`hook.py:27-28`). The only test expects 0 modules.
- frayed starts only in `pytest_configure` (`plugin.py:34-41`), too late for modules that `conftest.py` imports.
- `# frayed: ignore` counts only on the first step's line (`report.py:36-38`). The only test has all three steps on one line.
- Virtual environments are analysed (`hook.py:30`).
- Most fault handling: the fallback after a failed rewrite, `on_read`, `on_acquire`, `end_test`, and faults or crashes in xdist workers.
- Racy code in `async def`, `v = self.n; v += 1; self.n = v`, `if k in d: del d[k]` or `d.pop(k)`, `a if check else b`, `while check:`, and `except (KeyError, IndexError)`. All are found today.

`tests/test_same_behavior.py` also never goes through the import hook, and never compares a module's names, warning locations or line numbers. That is why F3, F4 and F11 went unnoticed.

### F26 — Smaller points (low)

- `src/frayed/report.py:53-57`: `self.a += 1; self.b += 1` on one line gives one race. `b` appears only after `a` is fixed.
- `src/frayed/report.py:24-29`, `src/frayed/core/python.py:472`: if `clear()` completes the race, it is titled `dict[]` instead of `dict['k']`.
- `src/frayed/report.py:36-38`: `# frayed: ignore` after the closing bracket of a multi-line statement has no effect. The guide does say to put it on a line from the report.
- `src/frayed/report.py:32-38`: the comment is read from disk while the test's patches are active. In a test that patches `os.stat` to raise, `# frayed: ignore` has no effect and the report shows blank source lines. Fix: keep the line's text in `Site`.
- `src/frayed/sync/locks.py:124`: a lock made before frayed starts, for example in a `-p` plugin, is untracked, so code it guards is falsely reported. The summary names the module only if it is in scope. The guide doesn't mention it.
- `src/frayed/session.py:92-97`: a worker that crashed in user code is called "1 error(s) inside frayed".
- `.github/workflows/dependabot-auto-merge.yml:34`: updates merged by the workflow start no CI, Docs or Release run on `main`. Commit `863b96a` has none.
- `src/frayed/plugin.py:46`: the comment is wrong. With xdist 3.9, workers already start in `pytest_load_initial_conftests`.
- `docs/site/guide.md:96`: says "numbers"; `complex` and `Decimal` keys are compared by identity.
- `src/frayed/rewrite/hook.py:67`: with `--assert=plain`, test files are analysed.

## Decisions needed

- **D1 — Frames around accesses (AD-5 against INV-1).** `Place(x, "n", …).value` always adds a frame. Options: accept it and document it under "Side effects"; or let the helper return the object itself, so that `helper(x, …).n = v` runs in the user's frame, and record the event just after it. **Recommended:** the second, tried out before story 1.3 rewrites test files, where `pytest.warns` checks such as `w[0].filename == __file__` are common. It is untested, and AD-4's rule that a write that raises is not recorded needs another way.
- **D2 — Should a race fail an xfail or skipped test?** Options: fail it; or keep the outcome and list the race. **Recommended:** keep the outcome of xfail and skipped tests, always list the race, and let a strict xfail that passes stay failed.
- **D3 — Exit code for a race outside a test.** It is listed today, with exit 0. **Recommended:** exit 1 in `fail` mode, otherwise CI hides it.
- **D4 — `pop` and `clear` as an interruption of `if k not in d: d[k] = 1`.** Both are reported, which AD-1 asks for. Removing a key that was found missing does no harm. **Recommended:** report only writes that set, as check-then-use already does the other way round.
- **D5 — A way to leave code out.** Needed for numba (F27). Options: skip functions with a known compiling decorator (`njit`, `jit`, `vectorize`, …); let `# frayed: ignore` on a `def` line leave the whole function alone; add a `frayed_exclude` setting. **Recommended:** the comment on `def` plus the known decorators, because a project then works without configuration.

## Rejected

- **Objects live longer, so leak tests fail** (3 lenses, also seen in sortedcontainers). The guide's "Side effects" and INV-1 allow it. The deadlock that follows from it is F1.
- **A dict subclass that overrides `__setitem__` gives no events.** The guide says "a subclass that keeps its methods".
- **Flask's `test_async_view` is reported.** It goes through a future (asgiref), a known false alarm.
- **Trace functions, opcodes and variable counts differ** (42 of the CPython tests). Unavoidable for rewritten code.
- **A module with a very long expression is left out.** The summary says so. That it doesn't name the module is in F22.

## Checked and found sound

- **Meaning of rewritten code.** CPython's own test files, loaded through frayed's import hook: 86 modules with 8,595 tests on 3.14.10, and 41 modules with 5,242 tests on 3.15.2. 46 tests changed: all check opcodes, trace events, variable counts or `__static_attributes__` (F12). Covers walrus, `match`, comprehensions, async, decorators, type parameters, t-strings, lazy annotations and imports, name mangling, `__slots__`, descriptors, `super()`, `except*`, dataclasses, enum and typing.
- **Random programs.** About 6,000, with and without events, on 3.14t, 3.15 and 3.15t. Same log order, exceptions, exception chains and final state. The only differences were the lines in F11.
- **Real projects, compared test by test.** No change in blinker, click, h11, itsdangerous, structlog, marshmallow, wtforms, pluggy, packaging, rich, traitlets, typeguard, sqlparse, lark and boltons. Changed: Jinja (F2), toolz (F3), cloudpickle (F7), sortedcontainers and Flask (see Rejected).
- **Import hook.** Namespace packages, `importlib.reload`, zip files (left alone), `importlib.resources`, `inspect.getsource`, pickling of instances, `-O`, `-OO`, `--import-mode=importlib`, circular imports, and imports from 8 threads at once.
- **Off means off (INV-2).** With no flag, with only `--frayed-report=warn`, with only `frayed_packages`, and under xdist: nothing patched, no finder, no extra module loaded.
- **xdist.** Races merge into one summary with the right number of tests, in every `--dist` mode, and with modules imported by `conftest.py`.
- **`# frayed: ignore`** works on every line that a report shows.
- **Coverage** with branches gives the same table with and without `--frayed`.
- **Analysis time.** 14 nested loops take 0.2 s; a function with 800 checks takes 0.6 s.
- **Packaging.** Wheel and sdist hold all modules, `py.typed`, licences and the entry point, and frayed's tests pass against them on 3.14t, 3.15 and 3.15t. No path leads from a pull request to `publish`.

## Not checked

- Windows, Linux and x86. Everything ran on macOS on Apple silicon.
- Most findings on the builds with the GIL. The security lens saw F1, F14 and F19 there too.
- pytest-forked, pytest-rerunfailures, pytest-timeout and beartype.
- cattrs, starlette and dill: their suites did not start in this environment, with or without `--frayed`.
- The builder's table of real projects, and the claim that 19 broken rules are noticed. F32 shows others that aren't.

## How the review ran

Seven lenses and a gap sweep, each a separate agent on the same model as this session. I reran every finding myself, apart from the parts that say otherwise. The reproductions are in `/tmp/frayed-review.NFQZVE`, as long as the system keeps them.

The only file written in the checkout is this one, so the skill's `deferred-work.md` and campaign manifest were left out.

**Contact with the outside.** Nothing about the project was sent anywhere, and nothing was posted or pushed. But:

- **One lens went too far.** It ran the doctests of standard-library modules. One opens `https://xkcd.com/353/` in the browser, and others try an anonymous connection to `ftp.python.org`. Browser tabs or windows may have appeared. It stopped after that run.
- I downloaded packages from PyPI and public repositories from GitHub, and read this repository's workflow runs and pull request 3 with `gh`.

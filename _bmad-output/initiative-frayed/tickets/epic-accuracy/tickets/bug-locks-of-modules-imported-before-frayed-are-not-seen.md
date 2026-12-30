---
id: 5
type: bug
title: "Locks of modules imported before frayed are not seen"
parent: epic-accuracy
covers: []
invariants: [INV-1, INV-4]
context: [_bmad-output/initiative-frayed/arch-spine-frayed/arch-spine-frayed.md]
after: [3]
refined: true
hitl: false
risk: medium
severity: P3
---

# Locks of modules imported before frayed are not seen

## Description

A module that runs `from threading import Lock` before frayed starts keeps the real `Lock`. frayed then sees no hand-off through its locks and reports correct code that relies on them. This happens to every library that a pytest plugin imports, because pytest loads its plugins first. The summary lists the modules as "imported too early", but nothing connects that to the report.

## Reproduction

`worker.py`, a thread that is woken by releasing a lock, like Trio's thread cache:

```python
from threading import Lock, Thread
class Worker:
    def __init__(self):
        self.go = Lock(); self.go.acquire(); self.job = None
        Thread(target=self.loop, daemon=True).start()
    def loop(self):
        while True:
            self.go.acquire(); job, done = self.job; job(); done.release()
    def run(self, job):
        done = Lock(); done.acquire(); self.job = job, done; self.go.release(); done.acquire()
```

`test_w.py`:

```python
import types, worker
W = worker.Worker()
def test_state():
    for _ in range(3):
        state = types.SimpleNamespace(ran=0)
        def job(): state.ran += 1
        state.ran = 0
        W.run(job); W.run(job)
        assert state.ran == 2
```

Run by the orchestrator on 3.14.10t with all story branches together: `pytest --frayed` passes, `pytest -p worker --frayed` reports a race on `SimpleNamespace.ran`. In Trio's own tests, which load a plugin of Trio, four such reports come from `test_run_in_worker_thread_limiter`. Its results don't change.

## Proposed Fix

Not tried. When frayed starts, it puts its own classes in the place of the real ones in the globals of modules that are already imported, and puts the real ones back when it stops. It looks for the objects themselves (`Lock`, `RLock`, `SimpleQueue` and whatever else `frayed.sync` replaces by name), under any name, so `from threading import Lock as Mutex` counts too.

- **Left alone:** modules of the standard library. For them, the rules of ticket 3 stay as they are.
- **Not reached:** a lock that already exists by then, and a class that is kept somewhere else, such as in a default argument, a class attribute or a closure. The summary names the modules, so that a reader can judge a report.

## Acceptance Criteria

- **BUG-01 — No false alarm:** WHEN a module was imported before frayed started and hands data over with a `Lock` that it makes later, frayed shall not report the accesses that the lock orders.
- **BUG-02 — Races stay visible:** WHILE such a module is loaded, frayed shall still report a race that its locks don't order.
- **BUG-03 — Visible:** IF frayed can't see the locks of a module, THEN the summary shall say that reports about code using it may be wrong.
- **BUG-05 — Put back:** WHEN frayed stops, also after a start that failed halfway or in a run inside a run, every module shall have the names and objects that it had before.
- **BUG-06 — Loads nothing:** WHILE frayed looks through the imported modules, it shall not load a lazy module, call a module's `__getattr__`, or run any other code of the program.
- **BUG-04 — Regression tests:** WHEN the test suite runs, a new test for each criterion shall fail without its fix and pass with it.

## References

- parent — _bmad-output/initiative-frayed/tickets/epic-accuracy/epic-accuracy.md
- architecture — _bmad-output/initiative-frayed/arch-spine-frayed/arch-spine-frayed.md

## Notes

- Decision: 2026-12-29 — After the independent review of the built ticket: a name stays as it is in a module that has a class derived from what the name means, and only Python's own classes, and functions that frayed has wrapped, are replaced, so that a tool keeps its own. frayed's classes take `==` and `hash` of the originals. A lock in a global object is still not looked for.
- Decision: 2026-12-29 — A finalizer of an early library that takes its lock can hang the run, as that of an analysed module can. No code here: ticket 1.10 stops the collector inside frayed's events, which should cure it. The orchestrator runs the reviewer's `places/hang.sh` once both are together.
- Decision: 2026-12-29 — Of the three ways, frayed takes the second one, replacing the classes in modules that are already imported. Starting earlier depends on the order in which pytest loads plugins, which frayed can't choose. Leaving out races that an unseen lock might order would hide real ones without a word.
- Decision: 2026-12-29 — Not needed for the release 0.1.0-alpha.2: the results of tests don't change, only a report can be wrong, and the summary already names the modules.
- Decision: 2026-12-28 — It comes before the runs on real projects (ticket 2), because a plugin that imports its library early is common.

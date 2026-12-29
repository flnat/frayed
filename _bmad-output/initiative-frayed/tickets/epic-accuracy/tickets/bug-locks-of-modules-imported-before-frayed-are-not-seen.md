---
id: 5
type: bug
title: "Locks of modules imported before frayed are not seen"
parent: epic-accuracy
covers: []
invariants: [INV-1, INV-4]
context: [_bmad-output/initiative-frayed/arch-spine-frayed/arch-spine-frayed.md]
after: [3]
refined: false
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

Not tried. Three ways to look at when this is refined:

- Start earlier: patch `threading` as soon as the plugin is loaded with `--frayed` on the command line. This doesn't help for plugins that pytest loads before frayed.
- When frayed starts, replace the real `Lock` and `RLock` in the globals of modules that are already imported. Locks that exist by then stay unseen.
- Don't report a race if an unseen lock may order it. For example, name the modules in the report, or leave out races between threads that such a module started.

## Acceptance Criteria

- **BUG-01 — No false alarm:** WHEN a module was imported before frayed started and hands data over with a `Lock` that it makes later, frayed shall not report the accesses that the lock orders.
- **BUG-02 — Races stay visible:** WHILE such a module is loaded, frayed shall still report a race that its locks don't order.
- **BUG-03 — Visible:** IF frayed can't see the locks of a module, THEN the summary shall say that reports about code using it may be wrong.
- **BUG-04 — Regression tests:** WHEN the test suite runs, a new test for each criterion shall fail without its fix and pass with it.

## References

- parent — _bmad-output/initiative-frayed/tickets/epic-accuracy/epic-accuracy.md
- architecture — _bmad-output/initiative-frayed/arch-spine-frayed/arch-spine-frayed.md

## Notes

- Decision: 2026-12-28 — It comes before the runs on real projects (ticket 2), because a plugin that imports its library early is common.

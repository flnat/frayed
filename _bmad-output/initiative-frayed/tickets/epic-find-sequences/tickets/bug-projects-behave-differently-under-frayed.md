---
id: 6
type: bug
title: "Projects behave differently under --frayed"
parent: epic-find-sequences
covers: []
invariants: [INV-1, INV-2, INV-5]
context: [_bmad-output/initiative-frayed/tickets/epic-find-sequences/review-rewriter.md, _bmad-output/initiative-frayed/tickets/epic-find-sequences/review-detector.md, _bmad-output/initiative-frayed/arch-spine-frayed/arch-spine-frayed.md]
after: [3]
refined: true
hitl: false
risk: high
severity: P1
---

# Projects behave differently under --frayed

## Description

Some correct projects fail as soon as `--frayed` is on, before any race is involved. Extra names appear in their modules, warnings point at frayed, a signal handler's exception disappears, and functions compiled by numba stop working.

## Reproduction

Findings F3, F4, F5, F7, F8, F9, F10, F11 and F27 in the review hold a program each. The orchestrator ran F5 again: `TimeoutError` got lost in 4 of 5 runs, and the sixth never ended.

The review of the detector found F5 and F10 again, as C3 and C6, with more detail. It adds the first point of C22: `runtime.py` looks up a class attribute twice, so the event is lost and the run counts as incomplete if the attribute disappears in between.

## Cause Hypothesis

`src/frayed/rewrite/hook.py`, `src/frayed/rewrite/transform.py`, `src/frayed/runtime.py` and `src/frayed/session.py`. The helpers live in every module's namespace, frayed's frames sit between the program's, and `except Exception` also catches what a signal handler raises.

## Acceptance Criteria

- **BUG-01 — Own names only:** An analysed module shall have exactly the names that its source gives it.
- **BUG-02 — Own places:** WHEN a warning, a traceback or `sys._getframe` names the caller, it shall name the same file and line as without `--frayed`.
- **BUG-03 — Foreign exceptions:** IF an exception that is not frayed's own arrives while frayed's code runs, THEN it shall reach the program.
- **BUG-04 — Import system:** Specs shall be picklable, each finder shall be asked once, and no lazy module shall be loaded by frayed.
- **BUG-05 — Safe start:** IF frayed fails while it starts, THEN the tests shall run and the summary shall say that the analysis is incomplete.
- **BUG-06 — Fork:** WHEN a process forks, the child shall not wait for a mutex of frayed, also if it goes on running pytest.
- **BUG-07 — Compiled functions:** The tests of a function under a known compiling decorator shall pass as they do without `--frayed`.
- **BUG-08 — Regression tests:** WHEN the test suite runs, a new test for each finding shall fail without its fix and pass with it.
- **BUG-09 — Nothing lost:** The verdicts of all existing scenarios and traces shall stay the same.
- **BUG-10 — No-change proof:** IF a finding does not reproduce on current code, THEN the implementer shall record the proof in the result file.
- **BUG-11 — Attributes that disappear:** WHEN a class attribute is removed while frayed looks at it, frayed shall not record a fault of its own.

## References

- parent — _bmad-output/initiative-frayed/tickets/epic-find-sequences/epic-find-sequences.md
- review of the rewriter — _bmad-output/initiative-frayed/tickets/epic-find-sequences/review-rewriter.md
- review of the detector — _bmad-output/initiative-frayed/tickets/epic-find-sequences/review-detector.md
- architecture — _bmad-output/initiative-frayed/arch-spine-frayed/arch-spine-frayed.md

## Notes

- Decision: 2026-12-28 — A read of a plain attribute is recorded just before it runs, whether or not code provides the value, and frayed never runs the read to find out (D1 in the review of this ticket). The variant that asked first ran a property twice, reported code that holds its lock everywhere, and missed races on values from `__getattr__` and `cached_property`.
- Decision: 2026-12-28 — frayed calls nothing that a test can replace. It keeps its own references to `os` and `pathlib` functions.
- Decision: 2026-12-28 — F4 for accesses (D1 in the review): try the variant in which the access runs in the program's own frame and the event follows it. AD-5 changes if it passes all behavior tests; otherwise the frames are documented under "Side effects".
- Open question: how a project leaves a function or module out by hand (D5 in the review). The user decides. The known decorators do not wait for it.

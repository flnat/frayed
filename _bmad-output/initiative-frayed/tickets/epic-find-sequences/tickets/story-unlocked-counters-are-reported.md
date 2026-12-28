---
id: 1
type: story
title: "Unlocked counters are reported"
parent: epic-find-sequences
covers: [E01-REQ-01, E01-REQ-02, E01-REQ-03, E01-REQ-04, E01-REQ-05, E01-REQ-06, E01-REQ-15]
okrs: []
invariants: [INV-1, INV-2, INV-3, INV-5]
context: [_bmad-output/initiative-frayed/arch-spine-frayed/arch-spine-frayed.md]
after: []
refined: true
hitl: false
risk: high
---

# Unlocked counters are reported

## Description

frayed is a pytest plugin that finds thread-safety bugs while existing tests run. This first story makes one bug work from end to end: two threads running `self.count += 1` on the same object without a lock.

- **What the maintainer sees:** `pytest --frayed` fails the test and shows the update, the other thread's write, and both code locations.
- **What gets built:** the package itself, then a first version of every part in the architecture's module table, the CI checks and the shared event traces.

## Requirements

- **E01-REQ-01 — Unlocked update:** WHEN two unordered threads run a read-modify-write on the same attribute, frayed shall report a read-modify-write race.
- **E01-REQ-02 — Forms of update:** The rewriter shall recognise `x += v`, `x = x + v`, and a read into a local variable that the later write uses.
- **E01-REQ-03 — Locked update:** WHILE every thread holds the same `Lock` or `RLock` for the whole sequence, frayed shall report nothing.
- **E01-REQ-04 — Hand-offs:** WHEN `Thread.start`, `Thread.join` or `queue.Queue` orders two accesses, frayed shall treat them as ordered.
- **E01-REQ-05 — Failing test:** WHEN frayed finds a race during a test, frayed shall fail that test.
- **E01-REQ-06 — Warn mode:** WHERE `--frayed-report=warn` is set, frayed shall list races in the summary without failing tests.
- **E01-REQ-15 — Project setup:** The repository shall have the same setup as py-pnet: required checks, branch and tag rules, a tested documentation site, a contribution guide, a security policy, dependency updates and a release workflow.

## Invariants & Boundaries

- Binding invariants: `INV-1` (same behavior), `INV-2` (off means off), `INV-3` (evidence), `INV-5` (own faults stay visible)
- Must not change: the result of any test when `--frayed` is absent.
- Not here: caches and other checks (story 2), and code written in test files (story 3). Sample classes therefore live in a module that the test imports.

## Verification

| Case / ID | Input / Condition | Expected Observable Output | Check Method |
| --- | --- | --- | --- |
| E01-REQ-01 | Two threads run `self.count += 1` | One read-modify-write report, on 30 runs out of 30 | Scenario test |
| E01-REQ-01 | The same, with a pause so that the threads never overlap | The same report, 30 out of 30 | Scenario test |
| E01-REQ-02 | `self.n = self.n + 1`, and `v = self.n; self.n = v + 1` | One report each | Scenario test |
| E01-REQ-03 | The same counters under one `Lock`, then one `RLock` | No report, on 30 runs out of 30 | Negative test |
| E01-REQ-04 | One thread updates, is joined, then another updates; and the same through `Queue` | No report | Negative test |
| E01-REQ-04 | Two threads update without a lock, then both call `put` on one queue | One report | Scenario test |
| E01-REQ-05 | A racy test whose own asserts pass | The test fails; the report has both files and lines | pytester run |
| E01-REQ-06 | The same with `--frayed-report=warn` | The test passes; the summary lists the race | pytester run |
| E01-REQ-15 | A fresh environment with the built wheel, and the GitHub settings | The tests pass against the wheel; the settings match py-pnet's | Package test, `gh api` comparison |
| INV-1 | `f().n += g()`, private names, properties, `__slots__`, an exception on the right-hand side | Same values, order and exceptions as without frayed | Comparison test |
| INV-2 | `pytest` without the flag | `threading.Lock` is the original and no import hook is installed | Automated test |
| INV-5 | A fault injected into the core | The test's result is unchanged; the summary says the analysis is incomplete | Negative test |

Verify: in a sample project, `pytest --frayed` fails the unlocked counter test and passes the locked one; plain `pytest` passes both.

## References

- parent — _bmad-output/initiative-frayed/tickets/epic-find-sequences/epic-find-sequences.md, section Requirements
- architecture — _bmad-output/initiative-frayed/arch-spine-frayed/arch-spine-frayed.md (AD-1 to AD-5, AD-7 to AD-12, Contract index)
- spike — _bmad-output/initiative-frayed/arch-spine-frayed/spike/spike_core.py, for the clock logic only; do not copy it as production code

## Notes

- One check beyond the criteria, because the risk is high: run a real project's test suite with and without `--frayed` and compare the results. Differences are bugs in the rewriter.

---
id: 2
type: story
title: "Unsafe caches are reported"
parent: epic-find-sequences
covers: [E01-REQ-07, E01-REQ-08, E01-REQ-09, E01-REQ-10, E01-REQ-11]
okrs: []
invariants: [INV-1, INV-3, INV-4]
context: [_bmad-output/initiative-frayed/arch-spine-frayed/arch-spine-frayed.md]
after: [1]
refined: true
hitl: false
risk: high
---

# Unsafe caches are reported

## Description

frayed already reports unlocked counters. This story adds its second kind of bug: code that checks something and then acts on the answer, although another thread can change it in between.

- **Typical case:** `if key not in cache: cache[key] = make()`, or a lazy `if self._conn is None: self._conn = connect()`.
- **Harder case:** the check and the write are each locked, but the lock is released in between.
- **Just as important:** correct code stays quiet, above all double-checked locking.

## Requirements

- **E01-REQ-07 — Check-then-act:** WHEN two unordered threads check a key or attribute and then write it, frayed shall report a check-then-act race.
- **E01-REQ-08 — Forms of check:** The rewriter shall recognise `in` and `not in`, `is None` and truth tests, `.get()` into a local variable, an early return, and `try`/`except KeyError`.
- **E01-REQ-09 — Check-then-use:** WHEN one thread checks a key and then reads it while an unordered thread can remove it, frayed shall report a check-then-use race.
- **E01-REQ-10 — Split lock:** WHEN the check and the write hold the same lock in two separate acquisitions, frayed shall report a split-lock race.
- **E01-REQ-11 — Correct patterns:** frayed shall report nothing for double-checked locking, `dict.setdefault`, or threads that use different keys.

## Invariants & Boundaries

- Binding invariants: `INV-1` (same behavior), `INV-3` (evidence), `INV-4` (miss rather than guess)
- Must not change: any verdict from story 1.
- Not here: iterating over a container while another thread changes it.

## Verification

| Case / ID | Input / Condition | Expected Observable Output | Check Method |
| --- | --- | --- | --- |
| E01-REQ-07 | Two threads fill the same missing key; two threads fill the same lazy attribute | One check-then-act report each, 30 runs out of 30 | Scenario test |
| E01-REQ-08 | Each listed form of check, once racy and once locked | Racy: one report. Locked: none | Parametrized test |
| E01-REQ-09 | One thread runs `if k in d: use(d[k])`, another runs `d.pop(k, None)` | One check-then-use report | Scenario test |
| E01-REQ-09 | The other thread only sets `d[k]` | No report | Negative test |
| E01-REQ-10 | Check under the lock, release, write under the lock | One split-lock report, 30 out of 30 | Scenario test |
| E01-REQ-11 | Double-checked locking with 4 threads; `setdefault`; two threads with different keys | No report, 30 out of 30 | Negative test |
| INV-4 | An object is passed between threads through a list guarded by a lock | No report | Negative test |
| INV-4 | Many short-lived dicts, so that memory addresses are reused | No report | Negative test |
| INV-1 | Keys whose `__eq__` or `__hash__` raises, or takes a tracked lock | Same behavior as without frayed; no deadlock | Comparison test |

Verify: in a sample project, `pytest --frayed` fails the unlocked and split-lock cache tests and passes the locked, double-checked and `setdefault` ones.

## References

- parent — _bmad-output/initiative-frayed/tickets/epic-find-sequences/epic-find-sequences.md, section Requirements
- architecture — _bmad-output/initiative-frayed/arch-spine-frayed/arch-spine-frayed.md (AD-1 to AD-4, AD-9, AD-11)

## Notes

- One check beyond the criteria, because the risk is high: run the same real project as in story 1 and look at every new report by hand.
- AD-9 promises to free dict and list owners before the test ends once nothing else refers to them. Story 1 frees them only at the end of the test; attrs' own tests notice.

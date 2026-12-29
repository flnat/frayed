---
type: epic
title: "pytest --frayed finds the count and cache bugs"
parent: initiative-frayed
covers: [CAP-1]
okrs: []
invariants: [INV-1, INV-2, INV-3, INV-4, INV-5]
sources:
  - _bmad-output/initiative-frayed/initiative-frayed.md
  - docs/brief.md
companions:
  - _bmad-output/initiative-frayed/arch-spine-frayed/arch-spine-frayed.md
refined: true
risk: high
---

# pytest --frayed finds the count and cache bugs

## Description

This is the brief's prototype: a working plugin in pure Python that catches `self.count += 1` and `if key not in cache: cache[key] = ...`, and stays quiet once they are properly locked. It goes through every layer of the architecture once, so it proves or breaks the design early.

## Outcome

A maintainer runs `pytest --frayed` on a project with an unlocked counter or cache and is shown the bug, even when the threads never overlapped during the run.

## Invariants

The wording is in the parent ticket.

- **INV-1 — Same behavior**
- **INV-2 — Off means off**
- **INV-3 — Evidence**
- **INV-4 — Miss rather than guess**
- **INV-5 — Own faults stay visible**

## Requirements

- **E01-REQ-01 — Unlocked update:** WHEN two unordered threads run a read-modify-write on the same attribute, frayed shall report a read-modify-write race.
- **E01-REQ-02 — Forms of update:** The rewriter shall recognise `x += v`, `x = x + v`, and a read into a local variable that the later write uses.
- **E01-REQ-03 — Locked update:** WHILE every thread holds the same `Lock` or `RLock` for the whole sequence, frayed shall report nothing.
- **E01-REQ-04 — Hand-offs:** WHEN `Thread.start`, `Thread.join` or `queue.Queue` orders two accesses, frayed shall treat them as ordered.
- **E01-REQ-05 — Failing test:** WHEN frayed finds a race during a test, frayed shall fail that test.
- **E01-REQ-06 — Warn mode:** WHERE `--frayed-report=warn` is set, frayed shall list races in the summary without failing tests.
- **E01-REQ-07 — Check-then-act:** WHEN two unordered threads check a key or attribute and then write it, frayed shall report a check-then-act race.
- **E01-REQ-08 — Forms of check:** The rewriter shall recognise `in` and `not in`, `is None` and truth tests, `.get()` into a local variable, an early return, and `try`/`except KeyError`.
- **E01-REQ-09 — Check-then-use:** WHEN one thread checks a key and then reads it while an unordered thread can remove it, frayed shall report a check-then-use race.
- **E01-REQ-10 — Split lock:** WHEN the check and the write hold the same lock in two separate acquisitions, frayed shall report a split-lock race.
- **E01-REQ-11 — Correct patterns:** frayed shall report nothing for double-checked locking, `dict.setdefault`, or threads that use different keys.
- **E01-REQ-12 — Test files:** WHEN a sequence is written in a test file, frayed shall analyse it as it does project code.
- **E01-REQ-13 — Shared variables:** frayed shall treat module globals and `nonlocal` variables as shared locations.
- **E01-REQ-14 — Unsupported pytest:** IF pytest's internal rewriter has changed, THEN frayed shall skip test files and state this in the summary.
- **E01-REQ-15 — Project setup:** The repository shall have the same setup as py-pnet: required checks, branch and tag rules, a tested documentation site, a contribution guide, a security policy, dependency updates and a release workflow.

## Story Coverage Matrix

| Story | Chunky Vertical Slice | Requirements Covered | Binding Invariants | OKRs Moved |
| --- | --- | --- | --- | --- |
| **S1** | Unlocked counters in project code | E01-REQ-01 to E01-REQ-06, E01-REQ-15 | INV-1, INV-2, INV-3, INV-5 | none |
| **S2** | Unsafe caches in project code | E01-REQ-07 to E01-REQ-11 | INV-1, INV-3, INV-4 | none |
| **S3** | Races written in test files | E01-REQ-12 to E01-REQ-14 | INV-1, INV-2, INV-5 | none |

## Done when

- The brief's `cache` and `count` examples are reported on 30 runs out of 30, and their locked versions on none.
- The same holds when the threads never overlap in time.
- frayed's own test suite passes on free-threaded 3.14, and on 3.14 with the GIL.

## Boundaries

- Non-goal: futures, events, conditions, semaphores and barriers. They are E03, so code that relies on them can give false alarms until then.
- Non-goal: a stable release. Alpha versions go to PyPI; the first release meant for general use belongs to E03.
- Non-goal: Rust.

## References

- parent — _bmad-output/initiative-frayed/initiative-frayed.md, section Capabilities
- architecture — _bmad-output/initiative-frayed/arch-spine-frayed/arch-spine-frayed.md, sections AD-1 to AD-12

## Notes

- Decision: 2026-12-28 — No release either until ticket 10 is merged, which holds BUG-12 (dead objects, before in ticket 9). Ticket 4 merges without it: it removes hangs and false alarms that hit more programs than the memory does.
- Decision: 2026-12-28 — No release until ticket 3 in E03 is merged as well. After ticket 6, a timeout that strikes inside `with lock:` leaves the lock locked more often (24 of 60 runs on 3.15, 5 of 60 before), and ticket 3 in E03 holds the fix (S4 in the review of ticket 6).
- Decision: 2026-12-28 — No release until tickets 3, 4 and 6 are all merged. The review of story 3 showed that known faults reach far more users once test files are analysed: hangs after a timeout, warnings that point at frayed, and extra names in test modules.
- Decision: 2026-12-28 — An independent review of the released alpha found programs that hang, fail or are wrongly reported. The fixes (tickets 4 to 10, and ticket 3 in E03) come before new stories, and before the benchmark scores anything.
- Decision: 2026-12-28 — The user agreed to publish an alpha before E03, mainly to secure the name on PyPI.
- Decision: 2026-12-27 — The stories run in order, because all three change the rewriter and the core.
- Decision: 2026-12-27 — No separate epic PRD or design. The brief and the architecture spine settle enough.
- Decision: 2026-12-27 — The user asked for the project setup to follow py-pnet. It belongs to story 1, which creates the package.

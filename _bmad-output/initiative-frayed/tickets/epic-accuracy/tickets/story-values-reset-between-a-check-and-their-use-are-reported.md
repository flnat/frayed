---
id: 9
type: story
title: "Values reset between a check and their use are reported"
parent: epic-accuracy
covers: [E03-REQ-10, E03-REQ-11, E03-REQ-12]
okrs: [OKR-1]
invariants: [INV-1, INV-3, INV-4]
context: [_bmad-output/initiative-frayed/arch-spine-frayed/arch-spine-frayed.md]
after: [4]
refined: true
hitl: false
risk: high
---

# Values reset between a check and their use are reported

## Description

`if self.conn is not None: self.conn.send()` breaks if another thread sets `self.conn = None` in between. For the items of a dict, frayed reports this today. For attributes, globals and `nonlocal` variables it says nothing, and the guide lists that as a gap. In the first score it is the cause of two misses (`nab-1413`, `tableau-1871`) and hides the real bug of a third (`threadpoolctl-285`).

That third bug also shows a false alarm that has to go first: in `if force or self.value is None`, asked again under the lock, frayed ignores the second look, because the later half of an `or` doesn't always run.

## User Story

As a maintainer, I want frayed to report a value that another thread can reset between my check and my use, so that I find the `None` that shows up once a month before my users do.

## Requirements

- **E03-REQ-10 — Reset before use:** WHEN a thread finds that an attribute or a shared variable is not `None`, or is true, and then reads it again where that finding should still hold, while an unordered thread can undo it, frayed shall report a check-then-use race with the check, the second read and the reset.
- **E03-REQ-11 — Only what undoes the finding counts:** frayed shall not report a write that leaves the finding true, such as replacing one connection with another, setting `0` after a check for `None`, or a value whose truth frayed can't tell without running code of the program. It shall not report a second read that only asks again, such as `while self.running`.
- **E03-REQ-12 — A later look settles an earlier one:** WHEN a thread looks at the same place again in any part of an `and` or `or`, frayed shall go by the later look, also if that part is skipped in some runs.

## Acceptance Criteria

| Requirement | Given | Then | Shown by |
| --- | --- | --- | --- |
| E03-REQ-10 | `if self.x is not None: use(self.x)`, `if not self.x: return` and then `use(self.x)`, the same for a global and a `nonlocal`, against `self.x = None`, `= ""`, `= False` or `del self.x` | One check-then-use report each, in 30 of 30 runs | Scenario tests |
| E03-REQ-10 | The same with both sides under one lock, with the value read once into a local, or with the reset after a `join` | Silent in 30 of 30 runs | Scenario tests |
| E03-REQ-11 | Every program in the reviewer's `test_what_a_new_rule_must_leave_alone.py`, and lazy creation with a second look under the lock | Silent | Scenario tests |
| E03-REQ-11 | A reset to an object with its own `__bool__` or `__len__` | Neither is called | Unit test |
| E03-REQ-12 | `if a is None or n != self.n:` under the lock after an unlocked look at `self.n` | Silent, whichever half stands first | Scenario test |
| all | The 7 bugs caught today, and `nab-1413`, `tableau-1871`, `threadpoolctl-285` | Reported before the fix, silent after it, 5 runs a side | Trial in the VM, not a score |
| all | The project suites that the reviewer ran (threadpoolctl, nab, tableau, pymongo without a server, openfeature) | No report that today's frayed doesn't give | Trial in the VM |

**Cost:** measured on those suites and on the programs in `benchmark/`. If a suite takes more than 1.5 times as long as with today's frayed, stop and bring the numbers to the orchestrator.

## Boundaries

- A check in one function and the use in another stay unseen, as today.
- Two attributes that have to match (`urwid-1338`) and records written field by field (`otel-5437`) are not part of this.
- E03-REQ-12 has a price that is accepted: if the later half is always skipped and only the first look counts, a real race is no longer reported. INV-4 prefers the miss. The guide names it.
- Attributes that frayed leaves out today (properties, descriptors, classes with their own `__setattr__`) stay out.

## Technical Notes

- A prototype of the reviewer exists, about 155 lines on `22c1bf3` without tests: `prototype.patch`. It is a proof that the rule works, not code to take over unread. It adds two kinds of sequence and two effects of a write.
- For the reader, both new kinds are "check-then-use". The report says "checks", "reads it again" and "another can reset it in between".
- The new reads are recorded only where a sequence needs them (AD-9).
- The rule goes into the trace tests of the core, with its own model, as the others did.

## Definition of Done

- The guide's table shows an attribute for check-then-use, and the entry under "What frayed can't see yet" is gone or narrowed.
- An independent review looked for false alarms with programs of its own.
- The score is taken by the scoring command on `main` after the merge, never on the branch.

## References

- parent — _bmad-output/initiative-frayed/tickets/epic-accuracy/epic-accuracy.md
- score and causes — benchmark/scores/0.1.0a1-22c1bf3b9abd.json, benchmark/causes.toml
- finding — _bmad-output/initiative-frayed/tickets/epic-find-sequences/review-detector.md, CD5

## Notes

- Decision: 2026-12-30 — This comes next after the first score, because one rule and one small fix answer three of eleven misses, and it cost no new report in the suites that were tried.

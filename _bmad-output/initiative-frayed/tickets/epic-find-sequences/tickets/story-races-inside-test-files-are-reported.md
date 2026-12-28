---
id: 3
type: story
title: "Races inside test files are reported"
parent: epic-find-sequences
covers: [E01-REQ-12, E01-REQ-13, E01-REQ-14]
okrs: []
invariants: [INV-1, INV-2, INV-5]
context: [_bmad-output/initiative-frayed/arch-spine-frayed/arch-spine-frayed.md]
after: [2]
refined: true
hitl: false
risk: medium
---

# Races inside test files are reported

## Description

frayed so far analyses only project code that tests import. Many people will try it by writing a race straight into a test file, where the shared data is often a global or a `nonlocal` variable. This story makes that work.

- **The difficulty:** pytest rewrites test files itself to give detailed assert messages, so both changes must happen in one pass.
- **The trap:** pytest caches the rewritten files. A later run without `--frayed` must not pick up frayed's version.

## Requirements

- **E01-REQ-12 — Test files:** WHEN a sequence is written in a test file, frayed shall analyse it as it does project code.
- **E01-REQ-13 — Shared variables:** frayed shall treat module globals and `nonlocal` variables as shared locations.
- **E01-REQ-14 — Unsupported pytest:** IF pytest's internal rewriter has changed, THEN frayed shall skip test files and state this in the summary.

## Invariants & Boundaries

- Binding invariants: `INV-1` (same behavior), `INV-2` (off means off), `INV-5` (own faults stay visible)
- Must not change: pytest's assert messages.

## Verification

| Case / ID | Input / Condition | Expected Observable Output | Check Method |
| --- | --- | --- | --- |
| E01-REQ-12 | A class with an unlocked counter, defined and used in one test file | One report with the right line numbers | pytester run |
| E01-REQ-13 | A `global` and a `nonlocal` counter, unlocked and then locked | Unlocked: one report each. Locked: none | pytester run |
| E01-REQ-13 | Two calls of the same outer function, each with its own `nonlocal` counter | No report | Negative test |
| E01-REQ-14 | pytest's rewriter replaced by one with another signature | Tests run normally; the summary says that test files were skipped | Negative test |
| INV-1 | A failing `assert a == b` | The message still shows both values | pytester run |
| INV-2 | A run with `--frayed`, then one without | The second run executes no frayed code | pytester run |

Verify: a single test file with a `nonlocal` counter shared by two threads fails under `pytest --frayed`, and a failing assert in it still shows both values.

## References

- parent — _bmad-output/initiative-frayed/tickets/epic-find-sequences/epic-find-sequences.md, section Requirements
- architecture — _bmad-output/initiative-frayed/arch-spine-frayed/arch-spine-frayed.md (AD-6, AD-9)

## Notes

- Decision: 2026-12-28 — A write of the very object that was just read, as `items += [x]` does on a list, ends its sequence like any other write, but two such writes don't break each other. This holds for variables, attributes and items, and adds a value to `Effect` in the event interface. It replaces a rule of the same day, "such a write loses nothing", which hid real lost updates: with `self.failed |= check()` against `self.failed = True`, plain Python lost the `True` in 31 of 50 runs and frayed was silent (S1 in the second look at this story).
- Decision: 2026-12-28 — Writes that come from an `import` are not reported (T11 in the review of this story).

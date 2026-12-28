---
type: epic
title: "frayed finds unsafe sharing of NumPy arrays"
parent: initiative-frayed
covers: [CAP-5]
okrs: [OKR-1]
invariants: [INV-1, INV-3, INV-4]
sources:
  - _bmad-output/initiative-frayed/initiative-frayed.md
companions:
  - _bmad-output/initiative-frayed/arch-spine-frayed/arch-spine-frayed.md
refined: false
risk: high
---

# frayed finds unsafe sharing of NumPy arrays

## Description

Rewriting Python code can't see what C code does with an object. Small rule files say which calls read and which calls write, so frayed can treat a call like an access.

## Outcome

A maintainer whose threads share a NumPy array sees where one thread writes it while another uses it.

## OKRs

| ID | Measure | Baseline | Passable | Good | Excellent | How Measured | Owning Stories |
| --- | --- | --- | --- | --- | --- | --- | --- |
| OKR-1 | Real, already-fixed bugs caught | 0 at the C boundary | open | open | open | A second bug list, because the 18-bug list leaves C code out | not sliced |

## Invariants

- **INV-1 — Same behavior:** see parent.
- **INV-3 — Evidence:** see parent.
- **INV-4 — Miss rather than guess:** see parent.

## Done when

- Two threads using one array without synchronization, at least one writing, are reported; the locked version is not.
- A project can add rules for its own C extension without changing frayed.

## Boundaries

- Non-goal: races inside a single C call.
- Non-goal: rule files for libraries other than NumPy.

## References

- parent — _bmad-output/initiative-frayed/initiative-frayed.md, section Capabilities
- architecture — _bmad-output/initiative-frayed/arch-spine-frayed/arch-spine-frayed.md, section AD-13

## Notes

- Open question: how often do real projects share arrays between threads this way? The experiment left C-boundary bugs to a separate one. Check before refining this epic.

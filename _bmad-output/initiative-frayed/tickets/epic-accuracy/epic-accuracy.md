---
type: epic
title: "frayed runs cleanly on real projects"
parent: initiative-frayed
covers: [CAP-3]
okrs: [OKR-1, OKR-2, OKR-3]
invariants: [INV-1, INV-4, INV-5]
sources:
  - _bmad-output/initiative-frayed/initiative-frayed.md
companions:
  - _bmad-output/initiative-frayed/arch-spine-frayed/arch-spine-frayed.md
refined: false
risk: high
---

# frayed runs cleanly on real projects

## Description

E01 knows only threads, locks and queues. Real projects also use futures, events, conditions, semaphores and barriers, and every one frayed does not know becomes a false alarm. This epic adds them and tests frayed on five real projects. It ends with the first public release.

## Outcome

A maintainer of a real project can act on every frayed report without first asking whether it is a false alarm.

## OKRs

| ID | Measure | Baseline | Passable | Good | Excellent | How Measured | Owning Stories |
| --- | --- | --- | --- | --- | --- | --- | --- |
| OKR-1 | Real, already-fixed bugs caught, out of 18 | set by E02 | 9 | 12 | 15 | Benchmark run on every release | not sliced |
| OKR-2 | False alarms across the full test suites of 5 real projects | unknown | 5 or fewer | 1 or fewer | 0, across 10 projects | Every report checked by hand, on every release | not sliced |
| OKR-3 | Median slowdown of those test suites with `--frayed` | unknown | 10x or less | 3x or less | 1.5x or less | Timed with and without the flag | not sliced |

## Invariants

- **INV-1 — Same behavior:** see parent.
- **INV-4 — Miss rather than guess:** see parent.
- **INV-5 — Own faults stay visible:** see parent.

## Done when

- Five real projects pass the same tests with and without `--frayed`.
- OKR-1 and OKR-2 are at Passable or better, and the slowdown baseline for OKR-3 is recorded.
- frayed is on PyPI with a short guide to reading and ignoring reports.

## Boundaries

- Non-goal: making the core faster. That is E04.
- Non-goal: `asyncio`.

## References

- parent — _bmad-output/initiative-frayed/initiative-frayed.md, section Capabilities
- architecture — _bmad-output/initiative-frayed/arch-spine-frayed/arch-spine-frayed.md, sections AD-2 to AD-9 and Explicitly deferred decisions

## Notes

- Open question: which five projects? Pick them when this epic is refined, and choose ones whose tests really use threads.

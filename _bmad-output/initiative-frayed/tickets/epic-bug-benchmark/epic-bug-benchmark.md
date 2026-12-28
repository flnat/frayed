---
type: epic
title: "Real bugs measure frayed"
parent: initiative-frayed
covers: [CAP-2]
okrs: [OKR-1]
invariants: [INV-3]
sources:
  - _bmad-output/initiative-frayed/initiative-frayed.md
  - _bmad-output/experiment-existing-race-detectors/experiment-existing-race-detectors.md
refined: false
risk: medium
---

# Real bugs measure frayed

## Description

The experiment plan already says how to collect 18 real, fixed thread-safety bugs and names 12 candidates. This epic follows those selection and scoring rules, but scores frayed instead of the existing tools.

## Outcome

frayed's developers see, with one command, how many of 18 real bugs the current version catches.

## OKRs

| ID | Measure | Baseline | Passable | Good | Excellent | How Measured | Owning Stories |
| --- | --- | --- | --- | --- | --- | --- | --- |
| OKR-1 | Real, already-fixed bugs caught, out of 18: reported before the fix, silent after it | 0 | 9 | 12 | 15 | Benchmark run on every release | not sliced |

## Invariants

- **INV-3 — Evidence:** Every report shall name the file and line of the sequence and of the access that can interrupt it.

## Done when

- The list of bugs, with both versions and a test for each, is frozen before frayed runs on any of them.
- One command runs everything in a container without credentials and prints the score.
- Each miss has a recorded cause.

## Boundaries

- Non-goal: running PyVFT or threadcheck.
- Non-goal: changing frayed to catch a specific bug. That is E03.

## References

- parent — _bmad-output/initiative-frayed/initiative-frayed.md, section Capabilities
- experiment — _bmad-output/experiment-existing-race-detectors/experiment-existing-race-detectors.md, sections Test and Guardrails (local file, not in the repository)

## Notes

- Decision: 2026-12-27 — Collecting the bugs needs no working frayed, so it can run alongside E01. Only the scoring waits.
- Open question: if fewer than 15 bugs qualify after 60 candidates, is a smaller benchmark enough? The experiment would have stopped there.

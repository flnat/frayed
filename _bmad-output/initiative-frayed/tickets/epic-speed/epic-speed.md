---
type: epic
title: "frayed is fast enough for everyday runs"
parent: initiative-frayed
covers: [CAP-4]
okrs: [OKR-3]
invariants: [INV-1]
sources:
  - _bmad-output/initiative-frayed/initiative-frayed.md
companions:
  - _bmad-output/initiative-frayed/arch-spine-frayed/arch-spine-frayed.md
refined: false
risk: medium
---

# frayed is fast enough for everyday runs

## Description

The tracking core moves to Rust as `frayed._core`, behind the same event interface. The Python core stays as the reference.

## Outcome

A maintainer can leave `--frayed` on in CI, because the test run stays within the slowdown target.

## OKRs

| ID | Measure | Baseline | Passable | Good | Excellent | How Measured | Owning Stories |
| --- | --- | --- | --- | --- | --- | --- | --- |
| OKR-3 | Median slowdown of 5 real test suites with `--frayed` | recorded by E03 | 10x or less | 3x or less | 1.5x or less | Timed with and without the flag | not sliced |

## Invariants

- **INV-1 — Same behavior:** see parent.

## Done when

- Both cores give identical verdicts on every shared event trace and on the benchmark.
- OKR-3 is at Good or better.
- `pip install frayed` needs no Rust compiler on Linux, macOS and Windows.

## Boundaries

- Non-goal: moving the rewriter or the plugin to Rust.
- Non-goal: any change to what is reported.

## References

- parent — _bmad-output/initiative-frayed/initiative-frayed.md, section Capabilities
- architecture — _bmad-output/initiative-frayed/arch-spine-frayed/arch-spine-frayed.md, sections AD-10 and AD-11

## Notes

- Decision: 2026-12-28 — The first story makes the interface complete, before any Rust. The review of the detector found that `events.py` is not enough to write a second core from (C30), and that tests of lifetime, reused addresses and nested events run only for the Python core (C28). Ticket 4 in E01 already adds the stronger traces.
- Assumption: the core is where the time goes. Profile the E03 runs first; if the Python helpers dominate, Rust has to cover those too.
- Decision: 2026-12-30 — Ticket 1.13 made tests with many threads fast enough without a change to the clocks. What it left belongs here: a clock has an entry for every thread that a test ever started (4,000 short-lived threads take 800 MB), which needs a change to AD-2. The cost of single operations (3 to 8 µs) keeps filelock's test with 20 threads and a lock object each at 6.5 times its plain time. A location that races is reported once for every entry at each access.

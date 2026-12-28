---
type: initiative
title: "Python maintainers find thread-safety bugs with the tests they already have"
okrs: [OKR-1, OKR-2, OKR-3]
sources:
  - docs/brief.md
  - _bmad-output/experiment-existing-race-detectors/experiment-existing-race-detectors.md
companions:
  - _bmad-output/initiative-frayed/arch-spine-frayed/arch-spine-frayed.md
risk: high
---

# Python maintainers find thread-safety bugs with the tests they already have

## Description

Without the GIL, hidden thread-safety bugs surface in Python code. frayed is a pytest plugin: `pytest --frayed` watches the existing tests run and reports sequences such as `if key not in cache: cache[key] = ...` that another thread can interrupt.

## Outcome

A maintainer adds one flag to their test command and gets the two code locations behind each real thread-safety bug their tests exercise, with almost no false alarms.

## OKRs

The brief gives no numbers except "most" and "close to zero". The bands below were proposed and then approved on 2026-12-27.

| ID | Measure | Baseline | Passable | Good | Excellent | How Measured | Owning Children |
| --- | --- | --- | --- | --- | --- | --- | --- |
| OKR-1 | Real, already-fixed bugs caught, out of 18: reported before the fix, silent after it | 0 | 9 | 12 | 15 | Benchmark run on every release | E02 measures; E01, E03 move it |
| OKR-2 | False alarms across the full test suites of 5 real projects | unknown | 5 or fewer | 1 or fewer | 0, across 10 projects | Every report checked by hand, on every release | E03 |
| OKR-3 | Median slowdown of those test suites with `--frayed` | unknown | 10x or less | 3x or less | 1.5x or less | Same runs, timed with and without the flag | E03 records the baseline; E04 moves it |

## Capabilities

| ID | Capability / Workstream | Owning Children | OKRs Moved |
| --- | --- | --- | --- |
| CAP-1 | Find interruptible sequences in Python code, and stay quiet once they are locked | E01 | OKR-1 |
| CAP-2 | Measure frayed against real, fixed bugs | E02 | OKR-1 |
| CAP-3 | Recognise all common synchronization, and run cleanly on real projects | E03 | OKR-1, OKR-2, OKR-3 |
| CAP-4 | Run fast enough for everyday use | E04 | OKR-3 |
| CAP-5 | Find unsynchronized sharing of objects handled by C code, starting with NumPy | E05 | OKR-1 |

## Invariants

- **INV-1 — Same behavior:** Code run under frayed shall return the same values, raise the same exception types and evaluate its expressions in the same order as without frayed. One exception: objects may be freed later, at the latest when the test ends.
- **INV-2 — Off means off:** IF `--frayed` is absent, THEN frayed shall neither patch nor rewrite anything.
- **INV-3 — Evidence:** Every report shall name the file and line of the sequence and of the access that can interrupt it.
- **INV-4 — Miss rather than guess:** IF frayed cannot identify the object behind an access, THEN frayed shall leave that access out of every report.
- **INV-5 — Own faults stay visible:** IF frayed itself fails, THEN frayed shall leave the test's result unchanged and state in the summary that the analysis is incomplete.

## Done when

- The benchmark of 18 real bugs reaches at least the Passable band of OKR-1, on free-threaded 3.14.
- Five real projects run with `--frayed` within the Passable bands of OKR-2 and OKR-3.
- A NumPy array written by two threads without synchronization is reported.
- `pip install frayed` followed by `pytest --frayed` works on a machine with no Rust compiler.

## Boundaries

- Non-goal: reporting every unsynchronized access. A single `self.x = 1` is not a report.
- Non-goal: making tests run in more threads. frayed only sees what the tests run concurrently; pytest-run-parallel complements it.
- Non-goal: deadlocks, `asyncio` interleavings, multiple processes, and races inside C code.
- Non-goal: rules that span two variables, such as "`total` always equals `len(items)`".
- Later: runners other than pytest, and IDE integration.

## References

- brief — docs/brief.md
- experiment — _bmad-output/experiment-existing-race-detectors/experiment-existing-race-detectors.md, section Test (local file, not in the repository)
- architecture — _bmad-output/initiative-frayed/arch-spine-frayed/arch-spine-frayed.md

## Notes

- Decision: 2026-12-27 — Build frayed. Extending an existing tool is not an option. This replaces roadmap step 1 as a go/no-go gate; the comparison run of PyVFT and threadcheck is dropped.
- Decision: 2026-12-28 — Keep building frayed, knowing that Meta published pytsan 0.1.0 on 2026-12-16. It reports every unlocked access where at least one side writes, runs only on Linux and has no pytest option. frayed has to win on few false alarms, split locks and ease of use, so OKR-2 weighs more. The user decided this.
- Decision: 2026-12-27 — The bug collection from that step stays, as frayed's own benchmark (E02).
- Decision: 2026-12-27 — The OKR bands above are approved.
- Decision: 2026-12-27 — A race fails the test it was found in. `--frayed-report=warn` only reports it.
- Decision: 2026-12-27 — Python 3.14 and newer, with and without the GIL. Free-threaded 3.14 is the build that must pass.
- Decision: 2026-12-27 — "MIT OR Apache-2.0", as in py-pnet.

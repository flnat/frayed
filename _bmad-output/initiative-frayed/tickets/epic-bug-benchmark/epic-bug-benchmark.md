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
refined: true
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
| OKR-1 | Real, already-fixed bugs caught, out of 18: reported before the fix, silent after it | 0 | 9 | 12 | 15 | Benchmark run on every release | S2 |

## Invariants

- **INV-3 — Evidence:** Every report shall name the file and line of the sequence and of the access that can interrupt it.

## Requirements

"The experiment" is the plan under References. Its rules for choosing and scoring bugs apply here, with frayed in place of the two tools.

- **E02-REQ-01 — Selection:** The benchmark shall hold the first 18 merged public fixes, in the experiment's search order, that meet every one of its selection rules and E02-REQ-13, with at most two per project.
- **E02-REQ-02 — Entry:** Each entry shall name the fix, the commit before it, the commit after it, the functions the fix changed or added, and the test that runs the faulty code from at least two threads.
- **E02-REQ-03 — Both versions run:** Each entry's test shall run to completion on free-threaded 3.14 on both commits, in a container without credentials and without network access.
- **E02-REQ-04 — Search log:** The benchmark shall list every candidate checked, in order, with the rule that excluded it or the word "qualifies".
- **E02-REQ-05 — Frozen list:** The bug list shall be committed before frayed runs on any of its entries.
- **E02-REQ-06 — Search limit:** IF 100 fixes are checked and fewer than 15 qualify, THEN the search shall stop and report how many qualify.
- **E02-REQ-07 — One command:** WHEN a developer runs the benchmark command, the benchmark shall run every entry five times on each commit and print the score.
- **E02-REQ-08 — Catch rule:** The benchmark shall count a bug as caught only if at least one run before the fix reports a race inside a changed function, none of the five runs after the fix reports one, and each of those five shows that silence: it finishes, every test passes, no thread ends with an exception, frayed has no error inside, and frayed analysed every file with a faulty function.
- **E02-REQ-09 — Setup check:** IF frayed does not report an unlocked counter, or reports a locked one, THEN the benchmark shall stop without a score.
- **E02-REQ-10 — Cause of a miss:** WHEN a bug is not caught, the benchmark shall record one cause from the experiment's table: gap, noise or blind spot.
- **E02-REQ-11 (OKR-1) — Recorded score:** WHEN a run ends, the benchmark shall write the score, the frayed version and the verdict for each bug to a file.
- **E02-REQ-12 — Stuck run:** IF a single run takes longer than 10 minutes, THEN the benchmark shall stop it and count it as a run that did not finish and made no report.
- **E02-REQ-13 — Established projects:** Every project on the list shall belong to one of the 5,000 most downloaded packages on PyPI, by a public ranking whose date is fixed before the search.
- **E02-REQ-14 — Closed off:** The code of the listed projects, of their dependencies and of other race detectors shall be downloaded, read and run only inside the benchmark's virtual machine, which shall not be able to reach the host's services, the local network or a VPN.
- **E02-REQ-15 — Not brand new:** Every fix and every dependency version shall have been public for at least 14 days when the list is frozen.

## Story Coverage Matrix

| Story | Chunky Vertical Slice | Requirements Covered | Binding Invariants | OKRs Moved |
| --- | --- | --- | --- | --- |
| **S1** | A frozen list of real bugs that run in a container | E02-REQ-01 to E02-REQ-06, E02-REQ-13 to E02-REQ-15 | none | none |
| **S2** | One command that scores frayed on them | E02-REQ-07 to E02-REQ-12 | INV-3 | OKR-1 |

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

- Decision: 2026-12-28 — The first list (16 bugs, never scored) is dropped. The user found many of its projects too small, and running unknown code too risky. E02-REQ-13 to E02-REQ-15 follow from that. frayed had not run on any candidate, so changing the rules is fair. This replaces the search described in the next notes, except for the title filter.
- Decision: 2026-12-28 — The new search: first those of the 12 named fixes whose projects are established, then the three searches of the experiment, each over the repositories of the ranked packages only and newest first. The limit rises from 60 to 100, because fewer fixes in large projects are plain Python races between threads.
- Decision: 2026-12-28 — The orchestrator refined and sliced this epic under the user's delegation. The user approved it the same day, without changes.
- Decision: 2026-12-28 — The limit of 60 counts fixes, as the experiment says. "Candidates" was the orchestrator's wording error, and it let dependency updates use up the limit. The 12 named pull requests count as fixes. In the search results, a fix is a pull request whose title matches `race|thread[- ]?(un)?saf|concurren`, ignoring case. The other results are logged but not counted. Each of the three searches ends at GitHub's limit of 1000 results.
- Decision: 2026-12-28 — Scoring (story 2) waits for the fixes 1.4 and 1.6, and also for 3.3. The last one stands only here, because as a dependency it would make this epic and E03 wait for each other.
- Decision: 2026-12-28 — Two stories instead of one, so that the list is frozen before anything can score it. The user looks at the list between the two.
- Decision: 2026-12-28 — Containers for the benchmark run in a Lima virtual machine of their own, without access to the host's files. The user decided this, because the existing Podman machine belongs to another project.
- Decision: 2026-12-28 — No epic PRD or design. The experiment already settles selection, scoring and limits.
- Decision: 2026-12-27 — Collecting the bugs needs no working frayed, so it can run alongside E01. Only the scoring waits.
- Open question: if fewer than 15 bugs qualify after 60 candidates, is a smaller benchmark enough? The experiment would have stopped there.

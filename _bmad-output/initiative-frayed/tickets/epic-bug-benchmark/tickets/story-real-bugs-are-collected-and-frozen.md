---
id: 1
type: story
title: "Real bugs are collected and frozen"
parent: epic-bug-benchmark
covers: [E02-REQ-01, E02-REQ-02, E02-REQ-03, E02-REQ-04, E02-REQ-05, E02-REQ-06, E02-REQ-13, E02-REQ-14, E02-REQ-15]
okrs: []
invariants: []
context: [_bmad-output/initiative-frayed/arch-spine-frayed/arch-spine-frayed.md]
after: []
refined: true
hitl: false
risk: high
---

# Real bugs are collected and frozen

## Description

frayed needs an honest measure of how many real bugs it catches. This story builds the list it is measured against: 18 thread-safety bugs that other projects have already fixed, each with the version before the fix, the version after it, and a test that runs the faulty code from several threads.

- **The trap:** a list chosen with frayed in mind would flatter it. The order of the search is therefore fixed in advance, every rejected candidate is logged with its reason, and frayed never runs on a candidate before the list is committed.
- **The danger:** this runs unfamiliar code. It runs only in a container, without credentials, without the home folder, and without network while a test runs.

## Requirements

- **E02-REQ-01 — Selection:** The benchmark shall hold the first 18 merged public fixes, in the experiment's search order, that meet every one of its selection rules and E02-REQ-13, with at most two per project.
- **E02-REQ-02 — Entry:** Each entry shall name the fix, the commit before it, the commit after it, the functions the fix changed or added, and the test that runs the faulty code from at least two threads.
- **E02-REQ-03 — Both versions run:** Each entry's test shall run to completion on free-threaded 3.14 on both commits, in a container without credentials and without network access.
- **E02-REQ-04 — Search log:** The benchmark shall list every candidate checked, in order, with the rule that excluded it or the word "qualifies".
- **E02-REQ-05 — Frozen list:** The bug list shall be committed before frayed runs on any of its entries.
- **E02-REQ-06 — Search limit:** IF 100 fixes are checked and fewer than 15 qualify, THEN the search shall stop and report how many qualify.
- **E02-REQ-13 — Established projects:** Every project on the list shall belong to one of the 5,000 most downloaded packages on PyPI, by a public ranking whose date is fixed before the search.
- **E02-REQ-14 — Closed off:** The code of the listed projects, of their dependencies and of other race detectors shall be downloaded, read and run only inside the benchmark's virtual machine, which shall not be able to reach the host's services, the local network or a VPN.
- **E02-REQ-15 — Not brand new:** Every fix and every dependency version shall have been public for at least 14 days when the list is frozen.

## Invariants & Boundaries

- Must not change: anything under `src/`, and frayed's own test run. The benchmark is not part of the published package.
- Must not contain: source code copied from the listed projects. Entries point at public commits; a test written for an entry is our own.

## Verification

| Case / ID | Input / Condition | Expected Observable Output | Check Method |
| --- | --- | --- | --- |
| E02-REQ-01 | The search log, read top to bottom | The first 18 that qualify are the list; no project appears more than twice | Automated check of the list against the log |
| E02-REQ-02 | Any entry | Both commits exist in the public repository, the second contains the fix, and the named functions are in its diff | Automated check |
| E02-REQ-03 | Every entry, both commits, network off | Each test finishes, and at least two threads ran a changed function | Container run |
| E02-REQ-04 | A candidate that was rejected | Its row names one rule and says what was seen | Reading 5 rows against the linked fixes |
| E02-REQ-05 | The commit that adds the list | No earlier commit or result mentions a frayed run on an entry | Git history |
| E02-REQ-06 | Fewer than 15 qualify after 100 fixes | The story ends as blocked with the count | Only if it happens |
| E02-REQ-13 | Every entry | Its package is in the saved ranking, at place 5,000 or better, and the ranking names its repository | Automated check |
| E02-REQ-14 | A probe in the machine and in a container with network | No answer from the host, the local network or a VPN address; PyPI and GitHub answer | Probe that `run.py` repeats before every build |
| E02-REQ-15 | Every entry and requirement file | Merge date and cut-off date are at least 14 days before the freeze | Automated check |

Verify: one command runs any listed bug's test on both commits in a container without network.

## References

- parent — _bmad-output/initiative-frayed/tickets/epic-bug-benchmark/epic-bug-benchmark.md, section Requirements
- experiment — _bmad-output/experiment-existing-race-detectors/experiment-existing-race-detectors.md, sections Test and Guardrails (local file, not in the repository)
- architecture — _bmad-output/initiative-frayed/arch-spine-frayed/arch-spine-frayed.md, section Structural seed and operations

## Notes

- Decision: 2026-12-29 — An independent review found that project code can't leave the machine and that the list is honest: the repeated search gave the same 84 fixes. Two of our own tests, `nab-1413` and `pymongo-2848`, never ran the faulty lines, which breaks E02-REQ-02. They are replaced after the freeze. That is fair, because frayed has run on no entry, and the bugs, commits and functions stay as they are.
- Decision: 2026-12-29 — "At least two threads run the faulty code" is judged by the changed lines, not by calls of the changed function. The weaker check had let the two tests through.
- Decision: 2026-12-29 — The user approved the list of 18 bugs as it is, with the two smallest projects, and that frayed runs on it once it is ready. Ready means: the tools of this story are reviewed and merged, and frayed's fixes of tickets 3, 4 and 6 of epic-find-sequences and ticket 3 of epic-accuracy are on `main`. Until then, frayed still runs on none of these projects, so that no fix is shaped by the list.
- Decision: 2026-12-28 — The first list (16 bugs, never scored) is dropped. The user found many of its projects too small, and running unknown code too risky. E02-REQ-13 to E02-REQ-15 follow from that. frayed had not run on any candidate, so changing the rules is fair. This replaces the search described in the next notes, except for the title filter.
- Decision: 2026-12-28 — The new search: first those of the 12 named fixes whose projects are established, then the three searches of the experiment, each over the repositories of the ranked packages only and newest first. The limit rises from 60 to 100, because fewer fixes in large projects are plain Python races between threads.
- Decision: 2026-12-28 — The limit of 60 counts fixes, as the experiment says. "Candidates" was the orchestrator's wording error, and it let dependency updates use up the limit. The 12 named pull requests count as fixes. In the search results, a fix is a pull request whose title matches `race|thread[- ]?(un)?saf|concurren`, ignoring case. The other results are logged but not counted. Each of the three searches ends at GitHub's limit of 1000 results.
- Open question: if fewer than 15 bugs qualify, is a smaller benchmark enough? The user decides, and only if it happens.

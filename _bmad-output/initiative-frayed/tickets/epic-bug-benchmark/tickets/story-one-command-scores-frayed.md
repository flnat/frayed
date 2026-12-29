---
id: 2
type: story
title: "One command scores frayed"
parent: epic-bug-benchmark
covers: [E02-REQ-07, E02-REQ-08, E02-REQ-09, E02-REQ-10, E02-REQ-11, E02-REQ-12]
okrs: [OKR-1]
invariants: [INV-3]
context: [_bmad-output/initiative-frayed/arch-spine-frayed/arch-spine-frayed.md]
after: [1, "1.4", "1.6"]
refined: true
hitl: false
risk: medium
---

# One command scores frayed

## Description

A developer runs one command and learns how many of the 18 frozen bugs the current frayed catches, and why it misses the others. The number is the first key result of the initiative, so it has to be right even when it is unpleasant.

- **The trap:** a fault in the setup looks like a miss, and a lucky report looks like a catch. The command therefore first proves on two counters that frayed works at all, and it counts a bug only if the fixed version stays silent.
- **What exists:** `benchmark/run.py` builds an image for each entry and runs its test on both commits, cut off from everything. This story runs the same tests with frayed.

## Requirements

- **E02-REQ-07 — One command:** WHEN a developer runs the benchmark command, the benchmark shall run every entry five times on each commit and print the score.
- **E02-REQ-08 — Catch rule:** The benchmark shall count a bug as caught only if at least one run before the fix reports a race inside a changed function, none of the five runs after the fix reports one, and each of those five shows that silence: it finishes, every test passes, no thread ends with an exception, frayed has no error inside, and frayed analysed every file with a faulty function.
- **E02-REQ-09 — Setup check:** IF frayed does not report an unlocked counter, or reports a locked one, THEN the benchmark shall stop without a score.
- **E02-REQ-10 — Cause of a miss:** WHEN a bug is not caught, the benchmark shall record one cause from the experiment's table: gap, noise or blind spot.
- **E02-REQ-11 (OKR-1) — Recorded score:** WHEN a run ends, the benchmark shall write the score, the frayed version and the verdict for each bug to a file.
- **E02-REQ-12 — Stuck run:** IF a single run takes longer than 10 minutes, THEN the benchmark shall stop it and count it as a run that did not finish and made no report.

The three causes, from the experiment. If a second one also fits, the miss is not a gap:

| Cause | What happened |
| --- | --- |
| Gap | frayed never recorded one of the accesses, locks or hand-offs involved, or it crashed or ran out of time |
| Noise | It recorded everything, but still reports the fixed version |
| Blind spot | It recorded everything and reported nothing |

## Invariants & Boundaries

- INV-3 (Evidence): every report names the file and line of the sequence and of the access that can interrupt it. The score file fulfils it by naming the places of each race.
- Must not change: the list, the commits, the named functions, the tests of the entries, and anything under `src/`.
- frayed runs on no entry of the list while this story is built. Everything is shown on small programs of our own. The first real run follows when the conditions in story 1 are met.
- All rules of story 1 for running other people's code stay in force: only in the machine, tests without network, no project code in a build step.

## Verification

| Case / ID | Input / Condition | Expected Observable Output | Check Method |
| --- | --- | --- | --- |
| E02-REQ-07 | The command without arguments, on our own stand-in entries | Five runs on each side of each entry, then one line "caught X of Y" | Container run |
| E02-REQ-08 | Stand-ins: reported before and silent after; reported on both sides; silent on both; a race outside the changed functions; reported in 1 of 5 runs | Caught; not caught; not caught; not caught; caught | Container run and unit test of the rule |
| E02-REQ-08 | A changed function inside another function (`create_counter.<locals>.counter`) | A race in it counts, although frayed writes `create_counter.counter` | Unit test |
| E02-REQ-09 | A frayed that reports nothing, and one that reports a locked counter | The command stops with an error and writes no score | Container run with a broken build of frayed |
| E02-REQ-10 | A miss without a recorded cause | The command names the bug, writes the score file and marks the cause as missing | Container run |
| E02-REQ-11 | The file after a run | Score, frayed's version and commit, verdict, cause and number of reports for each bug and side | Reading the file |
| E02-REQ-12 | A stand-in that never ends, with a shorter limit | The run is stopped and counted as a run without a report; the other entries go on | Container run |
| INV-3 | The score file after a run | Each race with the file and line of its three places | Reading the file |

Verify: The command prints a score out of the number of frozen bugs, and running it twice on the same frayed version gives the same score.

## References

- parent — _bmad-output/initiative-frayed/tickets/epic-bug-benchmark/epic-bug-benchmark.md, section Requirements
- experiment — _bmad-output/experiment-existing-race-detectors/experiment-existing-race-detectors.md, sections 5 and 6 of the test (local file, not in the repository)
- list and runner — benchmark/README.md

## Notes

- Decision: 2026-12-29 — A race is "inside a changed function" if at least one of its three places (start, end, the other thread) is in a function that the entry names. frayed prints no `<locals>`, so names are compared without it.
- Decision: 2026-12-29 — Noise is set by the command itself, when both sides are reported. A crash, a run out of memory or a timeout on all runs before the fix is a gap. Every other miss needs a person to look: the cause and one sentence of reason go into a file next to the list. The command never guesses one. A cause goes stale when the verdict changes, and the command says so.
- Decision: 2026-12-29 — The score file belongs in the repository, one for each scored version, so that scores can be compared. It names the commit, and says if there were uncommitted changes.
- Decision: 2026-12-29 — frayed gets into an image as a wheel built from the working tree, installed without network and without dependencies, on top of the entry's image. With network, code from installed packages could run at that point. Every entry already pins the pytest that frayed needs.
- Decision: 2026-12-29 — The probe that counts threads stays out when scoring. It takes a real lock at every call of a changed function, which puts threads in an order that the program itself doesn't have.
- Decision: 2026-12-29 — A run gets 2 GB of memory instead of 1, because frayed keeps more objects alive. A run that is killed for its memory is shown as such.
- Decision: 2026-12-29 — `lightning-21618` stays, although its fix only swallows the error and leaves the race in. A correct detector reports both versions, so by E02-REQ-08 it can hardly count as caught, and 17 is the best score to expect. Known before frayed ran on any entry. Dropping it now would shape the list.
- Decision: 2026-12-29 — Building this can start before tickets 1.6 and 3.3 are on `main`, because it needs no run on the list. The first real run waits for them.
- Decision: 2026-12-29 — A bug is not caught when a run after the fix did not finish, by a crash, memory or time: a catch means reported before the fix and silent after it, and such a run has not shown silence. Reported before and not after, with such a run, is a verdict of its own, so that a recorded cause can go stale against it, and the command sets `gap` with how many runs did not finish and why. A race inside a changed function in a run after the fix stays `noise`, finished or not, except in a run stopped for time, which counts as silent. Before the fix one reporting run is still enough. A test that fails is a finished run. Decided before frayed ran on any entry of the list.
- Decision: 2026-12-29 — After an independent review: a run after the fix shows silence only if it proved something. It finished, every test passed (none failed, none skipped, subtests included), no thread ended with an exception, also where the project silences the warning, frayed had no error inside, and frayed analysed every file with a faulty function. If one of the five runs doesn't, the verdict is `reported before, fix not shown silent`, with the reason of each run. This replaces "A test that fails is a finished run" above for the runs after the fix; before the fix one reporting run is still enough. The command sets `gap` by itself only if all runs in question crashed or ran out of time or memory; otherwise a person gives the cause. pytest's own exit codes 2 to 5 are `pytest stopped`. Decided before frayed ran on any entry of the list.
- Decision: 2026-12-29 — The first complete run of a commit is its score. No score file is replaced, and causes are filled into the file without running again (`score.py --fill`). The setup check has an unlocked and a locked counter for each kind of race and of place, each checked by name.
- Decision: 2026-12-29 — With `--real-list` the command runs only on committed sources: it stops before anything runs if frayed's source or the benchmark has uncommitted changes, and names the files. There is no option to go on.

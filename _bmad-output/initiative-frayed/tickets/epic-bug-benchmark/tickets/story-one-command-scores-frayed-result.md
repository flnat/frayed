---
title: "One command scores frayed"
ticket: 2
status: built
interactive: false
review: low
baseline_revision: "6702ec989962dcec2dbe98aa137242dc5ccf4ac935b7882422076fd2ea375e15"
---

# Result

`benchmark/score.py` runs every entry five times with `pytest --frayed` on each commit, counts the caught bugs, records a cause for each miss and writes the score file. It was built and shown on small entries of our own, reviewed twice by an independent reviewer (ready after small fixes, both times) and fixed. frayed has run on no entry of the list, and nothing under `src/` changed.

```sh
export CONTAINER_HOST=unix://$HOME/.lima/frayed-bench/sock/podman.sock
uv run benchmark/score.py --list benchmark/stand_ins --limit 30   # our own entries
uv run benchmark/score.py --real-list                             # the 18 bugs
uv run benchmark/score.py --real-list --fill benchmark/scores/FILE.json   # causes, later
```

Commits on `score`, on `main` at `0186a37`: `6702ec9` (ticket), `3c62858` (scoring), `53fa555` (result), `2934f4b` (no catch when a run on the fix did not finish), `6f5ffb5` (result), `866e21c` (the fixes after the review), `37d8fc4` (result), and the commit that holds this text (the fixes after the second look).

| Part | File |
|------|------|
| The command | `benchmark/score.py`, `tests/test_benchmark_score.py` |
| Catch rule, what a run has to prove, causes; no Podman | `benchmark/rule.py`, `tests/test_benchmark_rule.py` |
| Races, test outcomes and dead threads out of a run | `benchmark/container/bench_score.py` |
| frayed on top of an entry's image | `benchmark/container/frayed.Containerfile` |
| Entries from a local folder | `benchmark/run.py --list`, `benchmark/container/local.Containerfile` |
| Setup check, stand-ins | `benchmark/setup_check/`, `benchmark/stand_ins/` |
| Causes of the real list (none yet) | `benchmark/causes.toml` |

## Verification & AC Proof

"Stand-in run" is `score.py --list benchmark/stand_ins --limit 30`.

| ID | Implementation (file:line) | Executed Test / Command | Observed Result |
|----|----------------------------|-------------------------|-----------------|
| E02-REQ-07 | `benchmark/score.py`: `score_entry`, `score` | Stand-in run; unit test | 5 runs on each commit of 9 entries, `caught 2 of 9` as the last line. The command without `--real-list` refuses the real list. |
| E02-REQ-08, five cases | `benchmark/rule.py`: `judge` | Stand-in run; `pytest tests/test_benchmark_rule.py` | `caught` 5/5 to 0/5: caught. `noise` 5/5 to 5/5: not. `blind-spot` 0/5 to 0/5: not. `outside` (a race in an unchanged function) 0/5: not. `one-of-five` 1/5 to 0/5: caught. |
| E02-REQ-08, silence after the fix | `benchmark/rule.py`: `doubts`, `judge` | Unit tests; stand-in `fix-unfinished`; the reviewer's tricky entries | `fix-not-rewritten`, `fix-imported-early`, `fix-raises-with-frayed`, `fix-test-fails`, `fix-test-skipped`, `fix-subtest-fails`, `fix-prints-much`: 5/5 to 0/5, all `reported before, fix not shown silent`; before the fixes six of them were `caught`. `hard-options` and `child-out-of-memory` stay caught. `caught`, whose test fails before the fix only, is caught. |
| E02-REQ-08, a dead thread however pytest is set | `benchmark/container/bench_score.py`: `watch_threads` | Unit test with frayed; a control in an entry's image | Counted with `-Wignore`, `filterwarnings=ignore`, `--disable-warnings`, `-p no:threadexception` and `-p no:warnings`, where the test passes and pytest says nothing. |
| E02-REQ-09 | `benchmark/score.py`: `check_setup` | Seven broken builds of frayed; the setup check 100 times on each side outside the machine | Items unseen, items failing inside frayed, variables unseen, check-then-act unseen, check-then-use unseen, `RLock` unseen, `join` unseen: each `STOP, no score`, naming the counter or the error. 6 of 6 unlocked and 0 locked counters reported, 100 of 100 times. |
| E02-REQ-10 | `benchmark/rule.py`: `explain`, `judge` | Stand-in run; tricky entries | `noise` and four `gap` set by the command, `blind spot` from the file, `outside` named and `missing`. `pytest stopped`, `too much output` and every doubt wait for a person. |
| E02-REQ-11 (OKR-1) | `benchmark/score.py`: `new_file`, `write`, `fill`, `score` | Read the file; a second scoring; a scoring stopped by SIGINT and one by a Podman failure; `--fill` | The commits of frayed and of the benchmark, `complete`, and per bug verdict, cause, reason and per commit the reports and the problem of every run. The second file is `-run2`. The stopped ones hold what ran and `complete: false`. `--fill` changed the `cause` and `reason` lines only and refused a score of another list. |
| E02-REQ-12 | `benchmark/score.py`: `attempt` | Stand-in `never-ends` | 5 of 5 `did not finish (time)`, the other entries ran. |
| INV-3 | `benchmark/score.py`: `summary` | Read the score file | Each race with the file and line of its three places. |
| Committed sources only, with `--real-list` | `benchmark/score.py`: `committed`, `require_committed` | Unit tests, one with a real git checkout; on a clone without `CONTAINER_HOST` | With a changed file and a new log in the clone: `STOP`, both named, before the machine is asked. A clean clone, with a log in `benchmark/scores/`, goes on to ask for the machine. |
| `--fill` on a bad file | `benchmark/score.py`: `check_record` | Unit tests; the reviewer's 16 files | The nine files that were accepted or rewritten are refused and stay as they were, and so is a verdict that does not exist. |
| What a test prints | `benchmark/score.py`: `indented` | Unit tests | The last 30 lines, each cut at 200 characters, tabs widened first; also in the message of a Podman failure. |
| The same result twice | | Stand-in run twice from `866e21c`, a clean tree | Byte-identical score files and the same terminal lines, apart from quoted output. |
| The rest of the suite | | `ruff format --check`, `ruff check`, `mypy`, `check.py --offline`, `pytest -n 4` | Clean; 962 passed, 1 skipped. |
| Do the tests notice | | `rule.py`, `score.py`, `bench_score.py` and `run.py` broken in 101 ways, one at a time | 101 of 101 noticed by the two test files. Of the second reviewer's breaks one is not: outcomes of setup and teardown, where the exit code and "a test did not run" still catch it. |

## Check of the 18 entries under the stricter rule, without frayed

2026-12-29, in the machine, in the images of the list as they are (none has frayed installed), with a plugin of our own that counts dead threads as `bench_score.py` does:

- 90 of 90 runs on the fix (18 entries, 5 each): every test passed, none skipped, no thread ended with an exception, the GIL off.
- Every file with a faulty function exists on the fix, and it is the one that the test imports.
- The tests of `cuid2-73`, `urwid-1338` and `plum-281` collect the errors of their threads. None of them swallows one: with the faulty method made to raise once in a worker thread, at runtime and in the container only, each test failed and named that error. So no entry is named here.

## Found while verifying

- A time limit was told from elapsed time, and two of five hanging runs counted as crashes in one whole run. The machine's timer can fire a little early. `State.ExitCode` -1 decides now.
- `filelock-745`'s project gives each test 20 s (`pytest-timeout`), and its test takes 12 s without frayed. Scoring switches that limit off (`PYTEST_TIMEOUT=0`).
- The reviewer's check-then-act counter was written only if a thread got there first, so whether the setup check saw it depended on timing. Every thread gets through it now, and check-then-use got a counter of its own.

## Rulings

- Ruling: the real list needs `--real-list` - the orchestrator asked for it - one word to type.
- Ruling: only `State.OOMKilled`, the time limit, the output limit, pytest's exit codes 2 to 5 and a missing result make a run unfinished. A test that was skipped or failed before it was called leaves the run finished, with a doubt - "gap" by itself is for a crash, time and memory only - a person looks at a run that was called a crash before.
- Ruling: a run stopped for what it prints is `too much output`, not a crash - it is our limit, so no gap by itself - a person looks.
- Ruling: exit code 1 with every test passed is a doubt too - something failed, and silence should not count then - a miss that a person has to look at.
- Ruling: the rule on `gap` by itself holds before the fix as well: `pytest stopped` on any run before leaves the cause to a person - one rule for both - none.
- Ruling: the verdict of a bug reported before the fix whose fix is not shown silent reads `reported before, fix not shown silent` - the orchestrator's words.
- Ruling: `noise` and the automatic `gap` win over a recorded cause, and the command says that it did not use it - decision of 2026-12-29 - none.
- Ruling: named entries print their result and write no score file - a part of the list is no score - none.
- Ruling: `--fill` writes into the file it is given, in one step, and refuses a file with an entry that the list does not have - causes belong in the score of the first run - none.
- Ruling: `-dirty` also marks a score whose benchmark had uncommitted changes; `causes.toml` and `scores/` mark nothing - they change nothing that is measured - none.
- Ruling: no `--jobs` - a run may take 2 GB of the machine's 4 GB - a full run is longer.
- Ruling: `--verbose` is gone - what it showed is always shown.
- Ruling: `--real-list` also refuses a `--frayed` folder that is not the top of a git checkout - what is committed there cannot be told - a copy without git has to be committed somewhere first.
- Ruling: lines are cut at 200 characters - the orchestrator asked for it - a narrower terminal still wraps them, so a line of a project can still start a row; the last line and the score file stay right.

## Before the first real run

- Time: the 180 runs take 6 minutes without frayed (one plain pass of all 18: 116 s, 75 s of it in runs). With images and the setup check that makes about 9 minutes at the least. How much frayed slows these projects is not measured. A guess is 15 to 40 minutes. The limit of 10 minutes a run bounds it at 30 hours.
- Commit everything first. Let nothing else run in the machine meanwhile: some tests have deadlines of 5 to 60 seconds, and one late thread can lose a catch. Score no single entries of the real list beforehand.
- Save the terminal output: the score file has no output of the runs. Put it into `benchmark/scores/`, which does not count as a change, or outside the repository: `mkdir -p benchmark/scores`, then `uv run benchmark/score.py --real-list 2>&1 | tee -a benchmark/scores/first-run.log`. Most bug tests fail before the fix, so expect about 30 lines for most bugs.
- The first complete run is the score. An incomplete file is committed too. Causes go into `causes.toml`, then `--fill`.
- The score file holds what frayed reported, not what it recorded. To tell a gap from a blind spot, someone has to look in the machine, for example in the image `localhost/frayed-bench-<id>-frayed:<digest>`.
- The plugin reads races at `Report._describe` and dead threads at `threading._make_invoke_excepthook`. If frayed renames the first, the setup check stops the score; a Python without the second stops the plugin.

## Not verified

- No entry of the list ran with frayed, and this run of the work built no frayed layer on a real entry's image (the reviewer built all 18). A layer that does not build stops the command before the first run.
- That two scorings give the same verdicts is shown on the stand-ins only. On the real list a race that depends on timing may show in one scoring and not in the next.
- Not counted as a dead thread: one started with `_thread.start_new_thread`, or one in a child process.
- An error that a thread pool keeps and the test never asks for counts as silence. No entry of the list is affected: the second reviewer let the changed functions of all 18 raise on the fix, without frayed, and no run was clean. An entry that is added later has to be checked for it.
- The first error inside frayed does not name the file it was about. That goes into a ticket for frayed.
- Whether the plugin fits under `pytest-xdist`. No entry installs it.

## Review

Level low, two inline passes over the changes since `6702ec9`. Fixed: `--limit 0` would have removed Podman's time limit; `causes.toml` would have marked a score as dirty; one README sentence. An independent review of `6f5ffb5` then found 11 things, all fixed in `866e21c`:

| Finding | Fix |
|---------|-----|
| 1. A run on the fix counted as silent although it proved nothing | `rule.doubts`; any doubt or unfinished run after the fix, no catch |
| 2. A mistake of the setup became a gap | `pytest stopped`, no automatic cause |
| 3. The setup check knew one kind of race and lock | A counter for each kind, each by name, no error inside frayed |
| 4. One failure lost all results, and a second run replaced the first | Written after every entry, never replaced, `--fill` |
| 5. A changed rule or list did not show | The benchmark's commit is in the file |
| 6. No tests for the command | `tests/test_benchmark_score.py` |
| 7. Two scorings could take each other's image | Images by id |
| 8. A catch in a function without the fault looked like any other | `in_faulty_function`, and a line on the terminal |
| 9. "silent on both" hid reports elsewhere | A line with their number |
| 10. The text of a problem was thrown away | The end of the first such run and the first error inside frayed are shown |
| 11. README: the last line | `caught X of Y` is the last line now |

A second look at `6f5ffb5..37d8fc4` found 6 things, none of which gives a wrong score for an entry of the list:

| Finding | What was done |
|---------|---------------|
| 1. A log or an edited ticket made the first score `-dirty` | `--real-list` stops on uncommitted changes and names them; both states are printed at the start; README and this file say where the log goes |
| 2. A line of output was printed at any length | Cut at 200 characters |
| 3. `--fill` accepted counts changed by hand | Checked before anything is written; an unknown verdict is refused |
| 4. An error that a thread pool keeps counts as silence | README, next to the rule, and Not verified |
| 5. The first error inside frayed does not name its file | A ticket for frayed |
| 6. Tests missed 8 of 44 breaks | Tests for `-dirty`, the incomplete file, a later outcome, the hook of a project, an error without text, the last 30 lines, and the refusal |

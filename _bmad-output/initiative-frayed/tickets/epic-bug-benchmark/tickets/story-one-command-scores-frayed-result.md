---
title: "One command scores frayed"
ticket: 2
status: built
interactive: false
review: low
baseline_revision: "6702ec989962dcec2dbe98aa137242dc5ccf4ac935b7882422076fd2ea375e15"
---

# Result

`benchmark/score.py` runs every entry five times with `pytest --frayed` on each commit, counts the caught bugs, records a cause for each miss and writes the score file. It was built and shown on nine small entries of our own. frayed has run on no entry of the list, and nothing under `src/` changed.

```sh
export CONTAINER_HOST=unix://$HOME/.lima/frayed-bench/sock/podman.sock
uv run benchmark/score.py --list benchmark/stand_ins --limit 30   # our own entries
uv run benchmark/score.py --real-list                             # the 18 bugs
```

Commits on `score`, rebased on `main` at `0186a37`: `6702ec9` (ticket), `3c62858` (scoring), `53fa555` (result), `2934f4b` (no catch when a run on the fix did not finish), and this file.

| Part | File |
|------|------|
| The command | `benchmark/score.py` |
| Catch rule and causes, no Podman | `benchmark/rule.py`, `tests/test_benchmark_rule.py` |
| Races out of a run | `benchmark/container/bench_score.py` |
| frayed on top of an entry's image | `benchmark/container/frayed.Containerfile` |
| Entries from a local folder | `benchmark/run.py --list`, `benchmark/container/local.Containerfile` |
| Setup check, stand-ins | `benchmark/setup_check/`, `benchmark/stand_ins/` |
| Causes of the real list (none yet) | `benchmark/causes.toml` |

## Verification & AC Proof

"Stand-in run" is `score.py --list benchmark/stand_ins --limit 30`.

| ID | Implementation (file:line) | Executed Test / Command | Observed Result |
|----|----------------------------|-------------------------|-----------------|
| E02-REQ-07 | `benchmark/score.py:270`, `:316` | Stand-in run | 5 runs on each commit of 9 entries, `caught 2 of 9`. The command without arguments refuses instead (Rulings). |
| E02-REQ-08, five cases | `benchmark/rule.py:77` | Stand-in run; `pytest tests/test_benchmark_rule.py` | `caught` 5/5 to 0/5: caught. `noise` 5/5 to 5/5: not. `blind-spot` 0/5 to 0/5: not. `outside` (1 report per run, in an unchanged function) 0/5: not. `one-of-five` 1/5 to 0/5: caught. |
| E02-REQ-08, a run on the fix that did not finish | `benchmark/rule.py:92` | Unit tests; stand-in `fix-unfinished`, whose fix crashes in one run of five | 5/5 to 0/5: `missed, reported before, fix not shown silent: gap`, `1 of 5 runs after the fix did not finish (1 crash)`. `caught`, whose test fails on both commits, stays caught. |
| E02-REQ-08, `<locals>` | `benchmark/rule.py:62` | Unit test; stand-in `caught` | `create_counter.counter` counts for `create_counter.<locals>.counter`. |
| E02-REQ-09 | `benchmark/score.py:225` | `--frayed` with a copy whose `take_races` returns nothing, and one without the lock patches | `STOP, no score: frayed does not report an unlocked counter` and `… reports a locked counter`. Exit 1, no file. A source that does not build stops the same way. |
| E02-REQ-10 | `benchmark/rule.py:105` | Stand-in run | `noise` and four `gap` (time, crash, memory, a fix that did not finish) set by the command, `blind spot` from the file, `outside` named and `missing`, a made-up cause for `caught` called stale. File written. |
| E02-REQ-11 (OKR-1) | `benchmark/score.py:370` | Read the file | Score, version, commit, uncommitted flag, and per bug verdict, cause, reason, and per commit the reports of every run and the places of the races. |
| E02-REQ-12 | `benchmark/score.py:201` | Stand-in `never-ends`; 30 runs of it at a 4 s limit | 5 of 5 `did not finish (time)`, the other entries ran. 30 of 30 classified as time; crash 15 of 15, memory 15 of 15. A run stopped for time on the fix is no silence (unit test). |
| INV-3 | `benchmark/rule.py:77` | The stand-in run twice; the places in the score file | Two whole runs from `2934f4b`, a clean tree: the same terminal output and byte-identical score files, `caught 2 of 9`. Each place has a file and a line. |
| The rest of the suite | | `ruff format --check`, `ruff check`, `mypy`, `check.py --offline`, `pytest -n 4` | Clean; 854 passed, 1 skipped. |

## Found while verifying

- A time limit was told from elapsed time, and two of five hanging runs counted as crashes in the second whole run. The machine's timer can fire a little early. `State.ExitCode` -1 decides now.
- Two scorings at once would have replaced each other's frayed. The images carry a digest of the wheel now.
- `filelock-745`'s project gives each test 20 s (`pytest-timeout`), and its test takes 12 s without frayed. Scoring switches that limit off (`PYTEST_TIMEOUT=0`). The entry's test has no timeout mark of its own.

## Rulings

- Ruling: the real list needs `--real-list`, so the command without arguments only says why it refuses - the orchestrator asked for it - one word to type, or a default to change.
- Ruling: only `State.OOMKilled`, the time limit and a missing result make a run unfinished. It is also unfinished if a test of the entry did not run. Races of a crashed run that did print count; those of a run stopped for time do not (`E02-REQ-12`) - the rule names only time, and the decision of 2026-12-29 on runs after the fix says the same - a verdict in a corner case.
- Ruling: the verdict of a bug reported before the fix whose fix did not finish reads `reported before, fix not shown silent` - a verdict of its own was asked for, its words were not - a rename, and recorded causes that name it.
- Ruling: `noise` and the automatic `gap` win over a recorded cause, and the command says that it did not use it - decision of 2026-12-29 - none.
- Ruling: named entries print their result and write no score file - a part of the list is no score - none.
- Ruling: no `--jobs` - a run may take 2 GB of the machine's 4 GB, and a kill for memory would count against frayed - a full run is longer.
- Ruling: `causes.toml` and `scores/` do not mark a score as `-dirty` - they change nothing that is measured - none.
- Ruling: entries of our own have their own recipe - `entry.Containerfile` and the 18 verified images stay as they were - two recipes to keep alike.

## Before the first real run

- Time: the 180 runs take 6 minutes without frayed (one plain pass of all 18: 116 s, 75 s of it in runs). With images and the setup check that makes about 9 minutes at the least. How much frayed slows these projects is not measured. A guess is 15 to 40 minutes. The limit of 10 minutes a run bounds it at 30 hours.
- To record causes: score once, write `causes.toml`, score again, then commit both. There is no way to fill causes into a score without running again.
- The score file holds what frayed reported, not what it recorded. To tell a gap from a blind spot, someone has to look in the machine, for example in the image `localhost/frayed-bench-<id>-frayed:<digest>`.
- The plugin reads races at `Report._describe`. If frayed renames it, the setup check stops the score.
- The branch sits on `main` with #11 (futures, events, conditions and more), and the stand-ins ran on that frayed.

## Not verified

- No entry of the list ran with frayed, and no frayed layer was built on a real entry's image. A layer that does not build stops the command before the first run.
- That two scorings give the same verdicts is shown on the stand-ins only. On the real list a race that depends on timing may show in one scoring and not in the next.
- Whether the plugin fits under `pytest-xdist`. No entry installs it.

## Review

Level low, two inline passes over the changes since `6702ec9`. Fixed: `--limit 0` would have removed Podman's time limit; `causes.toml` would have marked a score as dirty; one README sentence. No finding was rejected. The orchestrator then decided that a bug is not caught when a run after the fix did not finish; that is in, with its tests. An independent review follows.

---
title: "Real bugs are collected and frozen"
ticket: 1
status: built
interactive: false
review: low
baseline_revision: "9ab04c0ad2274e2fdb8f679725aa7d331b78e07f5d0caf338aa517761395aa5f"
---

# Result

`benchmark/` holds 18 real, fixed thread-safety bugs, all in projects of the 5,000 most downloaded PyPI packages (ranking of 2026-12-01). The search took 75 fixes to find them and stopped at row 87 of the log. The first list and its log are gone from `benchmark/`. frayed has not run on any candidate.

Commits on `bug-benchmark`: `39736f9` (ranking and search), `b528da7` (closed-off runs and checks), `cbf9ada` (list and log), `bbb17cf` (no default Podman machine), `5b96187` (the fixes after the independent review of 2026-12-29).

```sh
export CONTAINER_HOST=unix://$HOME/.lima/frayed-bench/sock/podman.sock
uv run benchmark/run.py cuid2-73     # one bug, both commits, no network
uv run benchmark/run.py --jobs 2 --repeat 30
uv run benchmark/check.py --lines     # which threads reach the faulty lines
```

## Runs

30 runs per commit. Each cell is finished, passed, fewest threads that ran the faulty code. The GIL stayed off in every run.

| Entry | Before the fix | With the fix |
|-------|----------------|--------------|
| psycopg-1513 | 30/30, 30/30, 6 | 30/30, 30/30, 6 |
| lightning-21618 | 30/30, 30/30, 4 | 30/30, 30/30, 4 |
| openfeature-329 | 30/30, 0/30, 2 | 30/30, 30/30, 2 |
| cuid2-73 | 30/30, 0/30, 8 | 30/30, 30/30, 8 |
| threadpoolctl-285 | 30/30, 23/30, 2 | 30/30, 30/30, 2 |
| nab-1413 | 30/30, 0/30, 2 | 30/30, 30/30, 2 |
| scylla-1087 | 30/30, 25/30, 3 | 30/30, 30/30, 3 |
| urwid-1338 | 30/30, 0/30, 6 | 30/30, 30/30, 6 |
| filelock-745 | 30/30, 0/30, 25 | 30/30, 30/30, 33 |
| plum-316 | 30/30, 0/30, 2 | 30/30, 30/30, 2 |
| tableau-1871 | 30/30, 29/30, 4 | 30/30, 30/30, 4 |
| unsloth-7698 | 30/30, 0/30, 6 | 30/30, 30/30, 4 |
| kedro-5695 | 30/30, 0/30, 20 | 30/30, 30/30, 20 |
| otel-5437 | 30/30, 0/30, 76 | 30/30, 30/30, 101 |
| plum-281 | 30/30, 0/30, 16 | 30/30, 30/30, 1601 |
| openfeature-614 | 30/30, 1/30, 4 | 30/30, 30/30, 4 |
| pymongo-2848 | 30/30, 30/30, 3 | 30/30, 30/30, 3 |
| networkx-8659 | 30/30, 13/30, 8 | 30/30, 30/30, 8 |

Fifteen entries come from one `--jobs 2 --repeat 30` run of all 18 and `networkx-8659` from a run of its own after its test changed, all before the review. `nab-1413` and `pymongo-2848` have the tests written after the review, with 30 runs through the new images and `run.py`. After the review every image was built again from the same pins, and every entry finished one run on each commit through the new `run.py` with the GIL off and two or more threads on the faulty code.

## Faulty lines

`check.py --lines` on the commit before the fix, one run per entry. An entry passes if two threads that run at the same time, both alive at one moment, reach the lines that the fix changed in its faulty functions. All 18 pass. `Inside` counts the threads that were between their first and last such line at one moment, which depends on timing.

| Entry | Reach | At once | Inside | Changed lines | Run | Run by two at once |
|-------|-------|---------|--------|---------------|-----|--------------------|
| psycopg-1513 | 6 | 6 | 4 | 11 | 6 | 6 |
| lightning-21618 | 4 | 4 | 2 | 3 | 3 | 3 |
| openfeature-329 | 2 | 2 | 2 | 6 | 4 | 0 |
| cuid2-73 | 8 | 8 | 6 | 4 | 4 | 4 |
| threadpoolctl-285 | 2 | 2 | 2 | 3 | 3 | 3 |
| nab-1413 | 2 | 2 | 2 | 2 | 2 | 2 |
| scylla-1087 | 3 | 2 | 2 | 9 | 9 | 0 |
| urwid-1338 | 6 | 6 | 5 | 5 | 5 | 5 |
| filelock-745 | 33 | 8 | 8 | 6 | 6 | 6 |
| plum-316 | 2 | 2 | 1 | 2 | 2 | 0 |
| tableau-1871 | 4 | 4 | 4 | 6 | 6 | 6 |
| unsloth-7698 | 3 | 3 | 2 | 4 | 4 | 4 |
| kedro-5695 | 20 | 20 | 20 | 7 | 6 | 6 |
| otel-5437 | 76 | 50 | 50 | 14 | 14 | 14 |
| plum-281 | 16 | 16 | 16 | 14 | 13 | 13 |
| openfeature-614 | 4 | 4 | 4 | 2 | 2 | 2 |
| pymongo-2848 | 3 | 2 | 2 | 16 | 9 | 8 |
| networkx-8659 | 8 | 8 | 8 | 4 | 4 | 4 |

Where `Run by two at once` is 0, the threads reach different faulty lines: a writer and a reader, or two writers of different functions.

Thirty rounds of the same check per entry give the same verdict every time for 16 entries. The other two do not:

- `scylla-1087` passed 29 of 30. Our test starts its threads without a barrier, so the adding thread can be done before the dropping one begins. A barrier would fix it. It is not one of the two tests that were to change, so it is as it was.
- `unsloth-7698` passed 19 of 30. The fix changed only the lines that blank and restore `formatting_func`. A follower that reads the blanked value, which is the bug, leaves on an unchanged line and reaches none of them. Without watching, 7 or 8 threads run the function in 20 of 20 runs; watched, one thread alone reached the changed lines in 7 of 20. For this entry the rule depends on timing.

The new test of `pymongo-2848` passed only 28 of 30 at first, for the same reason as `scylla-1087`. Its four threads now start at a barrier: 30 of 30.

Changed lines that did not run:

- `psycopg-1513`: five counter increments on error paths (failed requests and connections, lost and bad connections).
- `openfeature-329`: the body of `remove_client_handler`, which the project's test does not call.
- `kedro-5695`: an early return. `plum-281`: an `else` branch.
- `pymongo-2848`: seven lines of debug logging.

The pass rule alone would not have caught the two tests that the review found: with the old tests, `nab-1413` and `pymongo-2848` pass it too, because two threads do reach some changed lines at once. The list of lines never run does show it: line 333 of `records.py`, the second read of `self.url`, and lines 884 to 888 of `pool.py`, the call that publishes the event.

## Verification & AC Proof

| ID | Implementation (file:line) | Executed Test / Command | Observed Result |
|----|----------------------------|-------------------------|-----------------|
| E02-REQ-01 | `benchmark/check.py:95`, `benchmark/check.py:137` | `uv run benchmark/check.py` | 75 fixes checked, 18 qualify, 18 entries. The list follows the log, at most two per project. |
| E02-REQ-02 | `benchmark/entries.toml`, `benchmark/check.py:278`, `benchmark/container/lines_probe.py` | `uv run benchmark/check.py`, `uv run benchmark/check.py --lines` | Named functions match the diff of every entry. `before` is checked as the parent when the image is built. In all 18, two threads that run at once reach the faulty lines. |
| E02-REQ-03 | `benchmark/run.py:341` | `uv run benchmark/run.py --jobs 2 --repeat 30` | See the table. `--network=none`, unprivileged user, no mounts, rootless Podman. |
| E02-REQ-04 | `benchmark/search-log.md` | `uv run benchmark/check.py` | 87 rows in search order, each with one verdict and what was seen. |
| E02-REQ-05 | commit `cbf9ada` | `git log` | The list is committed. No frayed, PyVFT or threadcheck run on any candidate. |
| E02-REQ-06 | `benchmark/check.py:403` | none | Not triggered: 18 qualify. NOT VERIFIED: the message for fewer than 15. |
| E02-REQ-13 | `benchmark/rank.py`, `benchmark/check.py:166` | `uv run benchmark/check.py` | Every package is in the saved ranking, which names its repository. |
| E02-REQ-14 | `benchmark/run.py:147`, `benchmark/run.py:211`, `benchmark/container/closed_off.sh` | `run.require_closed_off()` before every build; a stand-in `podman` on the PATH | Host, gateway, private and VPN addresses do not answer, also with a listener on each of the Mac's addresses; PyPI and GitHub do. A machine with another host name, a rootful one and no answer each get one `podman info` and nothing else. |
| E02-REQ-15 | `benchmark/search.py:46`, `benchmark/check.py:300` | `uv run benchmark/check.py` | Every fix was merged, and every pinned version released, before 2026-12-14. |
| Must not change `src/` or frayed's test run | none | `git show --name-only` on my commits; `uv run pytest -n 4` | Only `benchmark/` and this file. 210 passed. |
| Must not contain copied project code | `benchmark/entries/` | reading | Commit ids, function names, dependency pins and tests written here. |
| Threads per function in the normal output | `benchmark/run.py:427` | `uv run benchmark/run.py` | Printed for each commit; the faulty count is also in each `qualifies` row. |
| `pytest benchmark` collects no entry test | `benchmark/conftest.py` | `uv run pytest benchmark --collect-only` | No tests collected. |

Also run, after the review: ruff and `mypy --strict` on the Python files of `benchmark/` (pass); frayed's `ruff check`, `ruff format --check` and `mypy` (pass). frayed's ruff, mypy and pytest settings do not pick up `benchmark/`; CI now runs `check.py --offline`, which was tried on Linux in the VM, not on GitHub.

- Noisy tests through `run.run()`: one that prints without end is stopped after 4 MB, on stdout and on stderr, with no container left and at most 141 MB of memory used on the Mac; escape sequences arrive as replacement characters; a second, broken, deeply nested or wrongly typed result line counts as not finished.
- Logins: `podman build` as it is sent two made-up logins to the VM; through `run.podman` it sent no login header.
- The reviewer's broken copies plus five more, against `check.py --offline`: 34 of 38 are noticed, none ends in a traceback. Not noticed are another index and removed hashes in a lock file and a changed `before`, which a build rejects (the online check reports each such entry and goes on with the others); a `commits` added to an entry, which the online check asks GitHub about; and a verdict swapped for another rule, which takes a reader.

## Rulings

- `needs-build` is a new verdict for `astropy#20425`, `python-driver#981` and, since the review, `scipy#26491`: their faulty code cannot be imported without compiling the project's own extensions, which runs its build scripts in a build step. If wrong, each that passes the other rules enters and pushes out the last entry.
- `streamlit#15404` is `not-a-fix`: a refactor that states "no user-visible behavior change", and the dict it locks is replaced, never changed in place. If wrong, it takes the place of `networkx-8659`.
- `unsloth-7698` sets `UNSLOTH_ALLOW_CPU` (the test-only switch of `unsloth_zoo`, as there is no GPU), leaves out `hf-transfer` and compiles `tokenizers`. If wrong, drop it and search on after row 87.
- Nine entries use a test of ours (`bench_test/`), where the project's cannot run on the old commit or does not put the faulty code on two threads: psycopg, lightning, threadpoolctl, nab, scylla, tableau, openfeature-614, pymongo, networkx. For networkx, the project's test sometimes left one thread to compile everything.
- `cuid2-73` takes only the test file from the fix. The fix's `conftest.py` needs an attribute the old code lacks.
- `nab#1413` was merged into the branch of another pull request, so the entry runs its own three commits.
- `urwid`, `filelock` and `plum` get a written version module, since none of their build steps run.
- "Threads that run at the same time" in `check.py --lines` means alive at one moment. The main thread, which outlives all others, counts only at the moments at which it runs a faulty line.
- The tests of `nab-1413` and `pymongo-2848` changed on 2026-12-29, after the freeze and before frayed ran on any entry.
- `lightning-21618` stays, as does the catch rule, although its fix only swallows the `AttributeError`: a correct detector reports the race before and after, so the entry can hardly count as caught.
- A fix merged on or after the cut-off gets `too-new` and does not count towards the 100.
- Search results whose title does not match are counted in the log's table but not listed.
- The base image went from uv 0.14.0 to 0.13.15, because 0.14.0 was less than 14 days old.

## Not verified

- **x86_64.** All runs were on aarch64.
- **IPv6.** The probe is IPv4 only. The machine had only a link-local IPv6 address.
- **An open host loopback.** Testing it needs a change of the machine's settings. The settings file is unchanged.
- **A stopped build inside the machine.** When the time or output limit stops a build, no further step starts, but the step it was in goes on until it ends (seen with a `sleep`).
- **A forged result.** A test that prints one well-formed result line and ends the process before the probe does is still believed.
- **32 verdicts rest on the names of the changed files**, not on their diffs: only C, C++ or Cython sources, or only tests or documents, changed.
- **`known-to-tool`.** No listed project occurs in the sources or issues of PyVFT or threadcheck, apart from `filelock` as a locked dependency of PyVFT. A bug described without its project name would be missed.

## Review

- Level: low, two inline passes. Verdict: approved after fixes.
- Fixed: the thread probe raised errors at interpreter shutdown; the `networkx` project test reached the second thread only by timing.
- Rejected: after a `STOP` in one `--jobs` worker, other workers may still run tests of images already built (each build probes for itself, and tests have no network).
- Independent review, 2026-12-29: ready after small fixes, 14 findings. All are fixed in `5b96187`, together with the renaming of the requirement files that the orchestrator added; the commit after it starts the threads of the `pymongo-2848` test together.

## For story 2.2

- `psycopg-1513`, `lightning-21618` and `pymongo-2848` pass every run on the old commit, and five more pass some: the tests run the faulty code (see Faulty lines), but a plain run does not reliably show the bug. `nab-1413` now fails every run on the old commit; until the review its test and that of `pymongo-2848` did not run the fault at all.
- `lightning-21618` can hardly count as caught (see Rulings).
- `unsloth-7698` takes about 17 s a run and its first build compiles Rust.
- `scylla-1087`'s two writers do not overlap in about 1 of 30 runs (see Faulty lines).
- Entries may set `options`, `environment`, `from_after`, `commits`, `compile` and `without`. `run.run()` applies them.

## Text read from the machine

Diffs and test files read inside the machine appear in my session transcript on the Mac, because reading them shows them there. After the review these were the fix of `lightning-21618`, a few lines of SciPy and the lines that the line check listed as never run. No code was cloned, fetched or saved on the Mac on purpose, and none of it ran there. I removed three of my run logs that quoted source lines. No repository text tried to direct me.

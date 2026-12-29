# Bug benchmark

18 real, fixed thread-safety bugs in widely used Python projects. Each has a test that
runs the faulty code from at least two threads, on the commit before the fix and on the
fix. The list was frozen before frayed ran on any of it.

> **This runs other people's code.** It downloads the projects, their dependencies and
> their tests, and runs them. Do that only in a virtual machine that shares no folder
> with your computer and **cannot reach your computer, your local network or a VPN**.
> The scripts first ask the machine for its host name and send it nothing else unless
> the name contains `frayed-bench`. Then they probe the network before they build
> anything and stop if something private answers. The probe covers IPv4 and a few
> usual addresses, so it backs up the machine's own firewall and does not replace it.

| File | Holds |
|------|-------|
| [entries.toml](entries.toml) | The bugs, in the order of the search |
| `entries/<id>/` | Pinned dependencies of an entry, and its test where it needed one of ours |
| [search-log.md](search-log.md) | Every fix looked at, with the rule that excluded it or `qualifies` |
| [rank.py](rank.py), [ranking.tsv](ranking.tsv) | The most downloaded PyPI packages and their repositories, saved before the search |
| [search.py](search.py), `search/` | The order, the title filter and the saved search results |
| [run.py](run.py), `container/` | Builds and runs an entry in a container |
| [changed.py](changed.py) | The functions a fix changed, read inside an entry's image |
| [check.py](check.py) | Checks that the list follows from the log, and the log from the search |
| [score.py](score.py), [rule.py](rule.py) | Scores frayed on the list, and the rules by which a run counts |
| [causes.toml](causes.toml), `scores/` | Why a bug was missed, and the score of each version |
| `stand_ins/`, `setup_check/` | Small entries of our own, to try the scoring and to guard it |

## Run it

You need [uv](https://docs.astral.sh/uv/) and a **rootless** Podman in a machine as
described above, with `frayed-bench` in its host name (a Lima machine of that name has
it). Point `CONTAINER_HOST` at it:

```sh
export CONTAINER_HOST=unix://$HOME/.lima/<machine>/sock/podman.sock

uv run benchmark/run.py                        # every entry, both commits
uv run benchmark/run.py cuid2-73               # one entry
uv run benchmark/run.py --jobs 2 --repeat 30   # two at once, 30 runs per commit
uv run benchmark/run.py urwid-1338 --verbose   # pytest's whole output as well
uv run benchmark/check.py                      # the list against the log, GitHub, PyPI
uv run benchmark/check.py --offline            # the saved files only (CI runs this)
uv run benchmark/check.py --lines              # which threads reach the faulty lines
uv run benchmark/run.py --list benchmark/stand_ins standin-noise   # an entry of our own
```

The first run builds the images and needs several GB of disk.

Each entry prints a line per commit, and under it the threads that ran each changed
function:

| Column | Meaning |
|--------|---------|
| `finished` | Runs in which every test of the entry ran to completion |
| `passed` | Runs in which the tests passed |
| `threads` | The fewest distinct threads, over all runs, that ran a changed function |
| `gil` | `off` if the GIL stayed disabled |

A starred function holds the faulty code. A run is good when it **finishes** with the
faulty code on **two or more threads** and the GIL off. It does not have to pass: a test
of the bug may well fail on the old code, and whether the bug shows on a given run is
left to chance.

These threads only had to enter the function, one after the other or only to set the
test up. `check.py --lines` looks closer: on the commit before the fix it watches the
lines that the fix changed in the faulty functions. An entry passes when two threads
that run at the same time reach them, which means that both were alive at one moment.
It also lists the changed lines that never ran. It is a run of its own because watching
lines slows the faulty code and so changes its timing.

## Score frayed

```sh
uv run benchmark/score.py --list benchmark/stand_ins --limit 30   # try it on our entries
uv run benchmark/score.py --real-list                             # score the 18 bugs
uv run benchmark/score.py --real-list --frayed ../another-branch  # another frayed
uv run benchmark/score.py --fill benchmark/scores/FILE.json       # causes into a score
```

Without `--real-list` the command refuses the 18 bugs: the list may only change as long
as frayed has run on none of it. With it, the command stops before anything runs if
frayed's source or the benchmark has uncommitted changes, and names the files. The score
files and `causes.toml` do not count.

Each entry's test runs 5 times with `pytest --frayed --frayed-report=warn` on the commit
before its fix and 5 times on the fix. A bug is **caught** if

- at least one run before the fix reports a race inside a function the fix changed,
  whatever the other runs did,
- no run after the fix reports one, and
- every run after the fix shows that silence: it finished, every test passed (none
  failed, none skipped, subtests included), no thread ended with an exception, frayed had
  no error inside, and frayed analysed every file with a faulty function.

A thread that ends with an exception counts even if the project silences pytest's warning
about it. A run does not finish if it crashes, runs out of memory, is stopped for time or
for what it prints, or if pytest gives up by itself (its exit codes 2 to 5).

An error that a thread pool keeps and that the test never asks for counts as silence. On
the list no entry is affected, but an entry that is added later has to be checked for it.

A report names three places: where a thread's sequence starts and ends, and the other
thread's write. One of them inside a changed function is enough, also one that does not
hold the fault; the score file says whether a race is in a faulty function.

frayed is built as a wheel from this repository, or from `--frayed DIR`, and installed on
top of each entry's image without network. A run gets 2 GB of memory and 10 minutes
(`--limit`), and a run stopped for time counts as one without a report. The limit that a
project sets for `pytest-timeout` is switched off. The thread probe of `run.py` is not
loaded.

Before any entry, a [setup check](setup_check/) runs frayed on unlocked and locked
counters: one of each for every kind of race frayed knows and every kind of place. There
is no score unless frayed reports every unlocked counter and no locked one, has no error
inside, and the plugin that reads its races still fits it.

| Cause of a miss | Meaning | Who says so |
|-----------------|---------|-------------|
| `noise` | frayed reports the fixed version too | the command, when both commits are reported |
| `gap` | frayed did not see an access, lock or hand-off, or crashed, ran out of memory or time | the command, when every run before the fix, or every run after it that shows no silence, crashed or ran out of memory or time |
| `blind spot` | frayed saw everything and reported nothing | a person |

Every other miss needs a person, who writes the cause and a sentence into
[causes.toml](causes.toml), with the verdict the command showed. Until then the cause is
`missing`, and the command names the bug. If the verdict changes, the command calls the
cause stale and does not use it. `--fill` reads causes.toml and writes what it records
into a score file: causes, reasons and notes only, never a verdict, a count or a run. It
refuses a file of another list, or one whose counts do not fit its entries, and leaves it
as it was.

For each bug the command shows the reason of every run after the fix that does not show
silence, and, for each commit, the end of the output of the first run that did not go well
and the first error inside frayed. The last line is `caught X of Y`.

The score goes to `scores/<version>-<commit>.json`, with `-dirty` if frayed's source or
the benchmark had uncommitted changes. The file is written after every entry and says in
`complete` whether all of them ran. It is never replaced: the next scoring of a commit
writes `-run2`, then `-run3`. **The first complete run of a commit is its score, and
causes are filled into that file.** It holds the commits of frayed and of the benchmark
and, for each bug and commit, the runs that reported, the number of reports and the
problem of every run, the places of the races, errors inside frayed and faulty files it
did not analyse. If you name entries, only those run and no score file is written. Commit
the files of the real list.

### The first run of a version

It is the score of that version, so:

- commit everything first,
- let nothing else run in the machine meanwhile: a test that is late under load can lose a
  catch,
- score no single entries of the real list beforehand, which would leave no file for
  anyone to see,
- keep the log in `benchmark/scores/`, which does not count as a change, or outside the
  repository, and
- commit the score file also if it is incomplete.

```sh
mkdir -p benchmark/scores
uv run benchmark/score.py --real-list 2>&1 | tee -a benchmark/scores/first-run.log
```

## How a run is isolated and pinned

Images are built with network access, except the layer that adds frayed. Tests run with
none, as an unprivileged user, with every capability dropped, no new privileges, no
mounts, and limits on memory, processes and time. The files of an entry are copied into
its image. No code of a candidate runs while an image is built: its source is only
checked out, and dependencies are installed from wheels unless an entry names one to
compile. Such a dependency is downloaded first, with its Rust crates and build tools,
and then compiled in a step without network, as an unprivileged user. Its source has to
match the hash in `locked.txt`, and its crates the `Cargo.lock` inside that source.

A run or build that prints more than 4 MB or takes too long is stopped, so that a test
cannot fill the memory of your computer. A stopped build takes no further step, but the
step it was in goes on in the machine until it ends. What comes from the machine is
shown without control characters. Podman is given an empty login file, so your registry
logins stay with you. These are guards against accidents: a test can still print a
result line of its own and end before the real one is printed.

Both commits, the base image and the Rust image (by digest), Debian packages (by
snapshot date), CPython (3.14.11 free-threaded) and every Python dependency (by version
and hash) are pinned. Nothing released on or after 2026-12-14, two weeks before the
list was frozen, is installed. The CPU index for torch gives no upload dates, so
`check.py` asks PyPI when the same version of torch was released. Runs set
`PYTHON_GIL=0` and `PYTHONHASHSEED=0`.

## An entry

```toml
[[entry]]
id = "cuid2-73"
fix = "https://github.com/gordon-code/cuid2/pull/73"
package = "cuid2"             # its name in ranking.tsv
before = "…"                  # first parent of the commit that merged the fix
after = "…"                   # the commit that merged the fix
test = ["tests/…::test_name"]
pythonpath = ["src"]          # inside the checkout
from_after = ["tests/…"]      # optional: taken from `after` for both commits
options = ["-o", "addopts="]  # optional: passed to pytest
version_files = ["…"]         # optional: version modules written for a source tree
commits = 3                   # optional: `after` is the head of a pull request this long
apt = ["gcc"]                 # optional: Debian packages
rust = true                   # optional: build with a Rust toolchain
compile = ["tokenizers"]      # optional: dependencies built from source, offline
without = ["hf-transfer"]     # optional: dependencies left out, see below
environment = { NAME = "1" }  # optional: variables set for the test
functions = ["path/to/file.py::Class.method"]
faulty = ["path/to/file.py::Class.method"]
```

`functions` are the functions the fix changed or added, named as Python names them
(`co_qualname`). Comments, docstrings, tests, docs and examples do not count. `faulty`
are those of them that hold the faulty code.

`wanted.in` lists what the test needs to run. After changing it, run
`uv run benchmark/run.py <id> --lock` to rewrite `locked.txt`. The two are not called
`requirements.in` and `requirements.txt` because the old versions are frozen on
purpose, and GitHub's dependency alerts about them would hide those that matter to
frayed.

## How bugs were chosen

First the ranking: hugovk's
[top-pypi-packages](https://hugovk.dev/top-pypi-packages/) of 2026-12-01, its first
5,000 packages, each with the GitHub repository its PyPI metadata names. Only projects
in it count.

Then the fixes, in this order: those of the twelve the experiment named whose project is
in the ranking, then merged public Python pull requests of the ranked repositories that
mention `free-threaded`, `race condition` and `thread-safe`, newest first by the day
the pull request was opened (the log shows the day it was merged). A search
result counts as a fix if its title matches `race|thread[- ]?(un)?saf|concurren`. The
search takes the first 18 fixes that meet every rule, at most two per project, and stops
after 100 fixes checked. A fix merged on or after 2026-12-14 is too new: it is logged
and does not count towards the 100.

A verdict names the first of these rules that a fix fails:

| Verdict | The fix fails because |
|---------|-----------------------|
| `too-new` | It was merged less than 14 days before the freeze. |
| `not-a-fix` | It repairs no bug between threads: a feature, documentation, tests only, another sense of the word, or a race between processes, coroutines, greenlets or database transactions. |
| `not-python` | What the threads share, or one side of the race, is handled in C, Rust or another language. |
| `no-3.14t` | The two versions do not install and run on free-threaded CPython 3.14 on the machine. |
| `needs-build` | The faulty code cannot be imported without compiling the project's own extensions, which would run its build scripts while the image is built. |
| `no-test` | No test runs the faulty code from two threads, and none could be written. |
| `known-to-tool` | PyVFT or threadcheck found the bug or uses it as an example. |
| `project-full` | Two earlier entries come from the same project. |

Where a rule needed reading:

- "Runs on free-threaded 3.14" is judged by the test running with the pinned
  dependencies it needs. A dependency without a free-threaded wheel is compiled. One
  that no test imports and that cannot be compiled either is left out (`without`).
- `unsloth-7698` expects a GPU. It sets `UNSLOTH_ALLOW_CPU`, the switch that
  `unsloth_zoo` has for tests on a CPU.
- The project's own test is used if it runs on both commits and runs the faulty code
  from two threads. Otherwise the test is ours (`bench_test/`), written with
  `threading.Thread`.

## Known before any tool ran

`lightning-21618` can hardly count as caught. Its fix only swallows the `AttributeError`
that the race raised: the unsynchronized changes to the class stay. A correct detector
reports the race before and after the fix, and a bug counts as caught only if it is
reported before and not after. The entry stays, and so does that rule.

## Changing the list

Don't, once a tool has run on it: the scores would no longer mean anything. A bug added,
dropped or swapped after the first tool run means new scores for a new list.

On 2026-12-29, a day after the freeze, our tests of `nab-1413` and `pymongo-2848`
changed: a review found that they did not run the fault. In the first the releasing
thread was through before the readers had woken up, and in the second nobody listened
for the event whose publishing was the bug. The list, the commits and the functions
stayed as they were, and frayed had run on no entry by then.

# /// script
# requires-python = ">=3.14"
# ///
"""Score frayed on the benchmark: how many of the bugs it catches.

    uv run benchmark/score.py --real-list                the 18 bugs of entries.toml
    uv run benchmark/score.py --list DIR [ID ...]        entries of our own, in DIR
    uv run benchmark/score.py [--list DIR] --fill FILE   causes into a score file

Every entry's test runs 5 times with `pytest --frayed` on the commit before its fix and
5 times on the fix. frayed is built from this repository, or from the source that
--frayed names, and put into each entry's image. Podman builds and runs where
CONTAINER_HOST points, under the same rules as for run.py. With --real-list, frayed's
source and the benchmark have to be committed. --fill runs nothing: it writes what
causes.toml records into a score file that is there already.
"""

import argparse
import contextlib
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import rule
import run

RUNS = 5  # per commit
LIMIT = 600  # seconds for one run
MEMORY = "2g"
WIDTH = 200  # characters that are shown of a line that a test or a project printed
SETUP = run.HERE / "setup_check"  # the unlocked and the locked counter
NOT_BY_ACCIDENT = """\
These are bugs of the real list, and it is not scored by accident: the list may only
change as long as frayed has run on none of it, and its first score waits for stories
1.4, 1.6 and 3.3 to be on main. Pass --real-list to score it all the same, or
--list benchmark/stand_ins to try this command on entries of our own."""


@dataclass(frozen=True)
class Attempt:
    """A run, and what else the score file and the terminal say about it."""

    run: rule.Run
    reports: int | None = None  # as frayed's summary counts; None without a result
    analysed: frozenset[str] = frozenset()
    too_early: tuple[str, ...] = ()
    errors: int = 0  # inside frayed
    first_error: str = ""  # inside frayed
    thread_error: str = ""  # of the first thread that ended with an exception
    output: str = ""


def git(folder: Path, *args: str) -> str | None:
    command = ["git", "-C", str(folder), *args]
    result = subprocess.run(command, capture_output=True, text=True)
    # Only the end: the first line of a status may start with a blank.
    return result.stdout.rstrip() if result.returncode == 0 else None


def committed(folder: Path) -> tuple[str, list[str] | None]:
    """The commit of a source, and the files that differ from it, as git lists them.

    The score files and the causes do not count. Neither changes what is measured. Of a
    folder that is not the top of a git checkout, neither can be told.
    """
    top = git(folder, "rev-parse", "--show-toplevel")
    if top is None or Path(top).resolve() != folder:
        return "unknown", None
    skipped = (":(exclude)benchmark/scores", ":(exclude)benchmark/causes.toml")
    # Every new file by its name, also where git is set not to list them.
    asked = ("status", "--porcelain", "--untracked-files=all", "--", ".", *skipped)
    changes, commit = git(folder, *asked), git(folder, "rev-parse", "HEAD")
    if changes is None or commit is None:
        return "unknown", None
    return commit, changes.splitlines()


def require_committed(folders: Iterable[Path]) -> None:
    """Stop unless every source is as it was committed.

    The first complete run of a commit is its score, so it has to be a run of a commit.
    """
    found = []
    for folder in dict.fromkeys(folders):
        changes = committed(folder)[1]
        if changes is None:
            found.append(f"{folder} is not the top of a git checkout.")
        elif changes:
            found.append(f"Not committed in {folder}:")
            found += [f"    {change}" for change in changes]
    if found:
        why = (
            "STOP: --real-list runs only on committed sources. Commit or remove first."
        )
        sys.exit(run.printable("\n".join([why, *found])))


def wheel(source: Path, folder: Path) -> Path:
    """Build frayed here on this computer: it is our own code."""
    command = ["uv", "build", "--wheel", "--out-dir", str(folder), str(source)]
    result = subprocess.run(command, capture_output=True, text=True)
    if result.returncode:
        raise RuntimeError(f"frayed does not build:\n{result.stderr}")
    [built] = folder.glob("frayed-*.whl")
    return built


def prepare(entry: run.Entry, built: Path) -> str:
    """Build the entry's image, put this frayed on top and return the id of that.

    By id, because a scoring that runs at the same time can take the names: with the
    same frayed and another bench_score.py, or another version of an entry.
    """
    below = run.build(entry)
    digest = hashlib.sha256(built.read_bytes()).hexdigest()
    image = f"{run.image(entry)}-frayed:{digest[:12]}"
    with tempfile.TemporaryDirectory() as context:
        recipe = run.CONTAINER / "frayed.Containerfile"
        for path in (recipe, run.CONTAINER / "bench_score.py", built):
            shutil.copy(path, context)
        result = run.podman(
            "build",
            "--network=none",
            "--pull=never",
            "-t",
            image,
            "-f",
            f"{context}/{recipe.name}",
            f"--build-arg=ENTRY={below}",
            context,
            timeout=run.BUILD_TIMEOUT,
        )
        run.succeeded(result, f"adding frayed to the image of {entry['id']}")
    return run.image_id(result.stdout)


def as_place(found: Any) -> rule.Place:
    match found:
        case [str(file), int(line), str(function)]:
            return file, line, function
    raise ValueError(f"not a place: {found!r}")


def said(found: Any) -> dict[str, Any] | None:
    """The line of bench_score.py, or nothing if it is not what the plugin prints."""
    match found:
        case {
            "gil": bool(),
            "tests": dict(),
            "races": list(races),
            "reports": int(),
            "analysed": list(),
            "too_early": list(),
            "errors": int(),
            "first_error": str(),
            "thread_errors": int(),
            "first_thread_error": str(),
        }:
            with contextlib.suppress(TypeError, ValueError):
                found["races"] = tuple(
                    (as_place(start), as_place(end), as_place(other))
                    for start, end, other in races
                )
                return dict(found)
    return None


def attempt(
    entry: run.Entry, image: str, side: str, number: int, limit: int
) -> Attempt:
    """Run the entry's test once with frayed, cut off from everything."""
    name = f"frayed-bench-{entry['id'].lower()}-{side}-{os.getpid()}"
    root = f"/work/{side}"
    variables = {
        **run.environment(entry, side),
        "BENCH_ROOT": root,
        "BENCH_RUN": str(number),  # a stand-in of ours races in one run only
        # A project's own limit for pytest-timeout would cut off a test that frayed
        # slows down. The only limit of a run is ours.
        "PYTEST_TIMEOUT": "0",
    }
    started = time.monotonic()
    try:
        result = run.podman(
            "run",
            *run.isolation(name, MEMORY, limit),
            f"--workdir={root}",
            *(f"--env={key}={value}" for key, value in variables.items()),
            image,
            "/opt/venv/bin/python",
            "-m",
            "pytest",
            "-pbench_score",
            "-pno:cacheprovider",
            "-q",
            "--tb=line",
            "--frayed",
            "--frayed-report=warn",  # or a race in a fixture would stop the test
            *entry.get("options", []),
            *entry["test"],
            timeout=limit + 60,
        )
        seconds = time.monotonic() - started
        # Without --rm, so that the machine can still say what ended the run.
        asked = "--format={{.State.OOMKilled}} {{.State.ExitCode}}"
        state = run.podman("inspect", asked, name, timeout=60)
    finally:
        run.podman("rm", "--force", "--time=0", name, timeout=60)
    # Podman's own failures. Counted against frayed they would make a wrong score.
    if result.returncode in (125, 126, 127) or state.returncode:
        errors = (result.stderr + state.stderr).splitlines()[-30:]  # a test's too
        raise RuntimeError(f"Podman could not run {entry['id']}:\n{indented(errors)}")

    output = result.stdout + result.stderr
    out_of_memory, _, code = state.stdout.strip().partition(" ")
    found = said(run.reported(result.stdout, "BENCH-SCORE "))
    completed = result.returncode in (0, 1)
    if completed and found:
        unfinished = ""
    elif out_of_memory == "true":
        unfinished = rule.MEMORY
    # Podman records -1 for a run that hit --timeout. Its timer ticks in whole seconds
    # and can fire a little early, so the time measured here does not tell. That only
    # covers a run that had to be stopped from here.
    elif code == "-1" or (not completed and seconds >= limit):
        unfinished = rule.TIME
    elif result.returncode < 0 and result.stderr.endswith(run.TOO_MUCH):
        unfinished = rule.TOO_MUCH_OUTPUT
    elif result.returncode in (2, 3, 4, 5):  # what pytest itself gives up with
        unfinished = rule.PYTEST_STOPPED
    else:
        unfinished = rule.CRASH
    if found is None:
        return Attempt(rule.Run(unfinished=unfinished), output=output)
    if found["gil"]:
        raise RuntimeError(f"the GIL was on in {entry['id']}")
    if bool(found["reports"]) != bool(found["races"]):
        raise RuntimeError("bench_score.py no longer gets the races from frayed")
    doubts: tuple[str, ...] = ()
    if not unfinished:
        doubts = rule.doubts(
            outcomes=found["tests"].values(),
            all_ran=run.ran_all(entry, found["tests"]),
            exit_code=result.returncode,
            thread_errors=found["thread_errors"],
            frayed_errors=found["errors"],
            not_analysed=sorted(faulty_files(entry) - set(found["analysed"])),
        )
    return Attempt(
        rule.Run(found["races"], unfinished, doubts),
        found["reports"],
        frozenset(found["analysed"]),
        tuple(found["too_early"]),
        found["errors"],
        found["first_error"],
        found["first_thread_error"],
        output,
    )


def faulty_files(entry: run.Entry) -> set[str]:
    return {name.partition("::")[0] for name in entry["faulty"]}


def indented(lines: Sequence[str]) -> str:
    """Lines of somebody else's, set apart from ours."""
    # Cut, or a terminal wraps a long line, and its rest stands where our lines do.
    whole = (line.expandtabs() for line in lines)
    cut = (line if len(line) <= WIDTH else f"{line[:WIDTH]} ..." for line in whole)
    return "\n".join(f"        {line}" for line in cut)


def explanation(made: Attempt) -> list[str]:
    """What a run that did not go well says about why."""
    kept = [
        line for line in made.output.splitlines() if not line.startswith("BENCH-SCORE ")
    ]
    end = "\n".join(kept).rstrip().splitlines()[-30:]
    found = ["    Its output ends:", indented(end)]
    if made.thread_error:
        found += [
            "    The first thread that ended with an exception:",
            indented(made.thread_error.splitlines()),
        ]
    return found


def shown(side: str, attempts: Sequence[Attempt]) -> list[str]:
    """What explains the problems of one commit: the first run with one, and the first
    error inside frayed."""
    found = []
    for number, made in enumerate(attempts, 1):
        if problem := made.run.problem():
            found += [f"    {side}, run {number}: {problem}", *explanation(made)]
            break
    if error := next((made.first_error for made in attempts if made.first_error), ""):
        said = indented(error.splitlines())
        found += [f"    {side}: the first error inside frayed:", said]
    return found


def check_setup(built: Path, limit: int) -> None:
    """Stop unless frayed reports each unlocked counter and none of the locked ones.

    There is one of each for every kind of race that frayed knows and every kind of
    place. A frayed or a plugin that is broken in one would otherwise make a score that
    looks real.
    """
    [entry] = run.entries([], SETUP)
    image = prepare(entry, built)
    unlocked, locked = (attempt(entry, image, side, 0, limit) for side in run.SIDES)
    for counters, made in (("unlocked", unlocked), ("locked", locked)):
        if made.run.problem():
            said = "\n".join(shown(counters, [made]))
            raise RuntimeError(f"the setup check proves nothing:\n{said}")
    for name in entry["functions"]:
        if not any(rule.inside(race, [name]) for race in unlocked.run.races):
            raise RuntimeError(f"frayed does not report an unlocked counter: {name}")
    if locked.run.races:
        raise RuntimeError(f"frayed reports a locked counter: {locked.run.races}")


def summary(entry: run.Entry, attempts: Sequence[Attempt]) -> dict[str, Any]:
    """What the score file says about one commit of an entry."""
    changed = entry["functions"]
    answered = [made for made in attempts if made.reports is not None]
    analysed = {file for made in answered for file in made.analysed}
    races = dict.fromkeys(race for made in attempts for race in made.run.reported())
    unfinished = Counter(m.run.unfinished for m in attempts if m.run.unfinished)
    return {
        "reporting_runs": rule.reporting([made.run for made in attempts], changed),
        "reports_per_run": [made.reports for made in attempts],
        # Why each run would not show silence after the fix; empty if it would.
        "problems_per_run": [made.run.problem() for made in attempts],
        "unfinished": dict(unfinished),
        "frayed_errors": max(made.errors for made in attempts),
        # Without a single result there is nothing to say about the files.
        "faulty_files_not_analysed": (
            sorted(faulty_files(entry) - analysed) if answered else None
        ),
        "imported_too_early": sorted({m for made in attempts for m in made.too_early}),
        "races": [
            {
                "in_changed_function": rule.inside(race, changed),
                "in_faulty_function": rule.inside(race, entry["faulty"]),
                "places": [f"{file}:{line} in {name}" for file, line, name in race],
            }
            for race in races
        ],
    }


def score_entry(
    entry: run.Entry, image: str, limit: int, recorded: rule.Recorded | None
) -> tuple[dict[str, Any], list[Attempt], list[Attempt]]:
    """Run the entry 5 times on each commit and count it."""
    before, after = (
        [attempt(entry, image, side, number, limit) for number in range(RUNS)]
        for side in run.SIDES
    )
    by_the_runs = rule.judge(
        [made.run for made in before],
        [made.run for made in after],
        entry["functions"],
    )
    judgement = rule.explain(by_the_runs, recorded)
    result = {
        "id": entry["id"],
        "caught": judgement.verdict == rule.CAUGHT,
        "verdict": judgement.verdict,
        "cause": judgement.cause,
        "reason": judgement.reason,
        "notes": list(judgement.notes),
        # What --fill starts from, whatever was recorded at the time.
        "by_the_runs": {"cause": by_the_runs.cause, "reason": by_the_runs.reason},
        "before": summary(entry, before),
        "after": summary(entry, after),
    }
    return result, before, after


def lines(result: dict[str, Any]) -> list[str]:
    """What the terminal shows of one entry."""
    before, after = (result[side]["reporting_runs"] for side in run.SIDES)
    missed = f"missed, {result['verdict']}: {result['cause']}"
    verdict = "caught" if result["caught"] else missed
    found = [f"{result['id']:32}{f'{before}/{RUNS}':8}{f'{after}/{RUNS}':8}{verdict}"]
    reasons = dict.fromkeys((result["reason"], result["by_the_runs"]["reason"]))
    found += [f"    {reason}" for reason in reasons if reason]
    for side in run.SIDES:
        part = result[side]
        for how, count in part["unfinished"].items():
            found.append(f"    {side}: {count} of {RUNS} runs did not finish ({how})")
        doubted = Counter(
            why
            for why in part["problems_per_run"]
            if why and why not in part["unfinished"]
        )
        for why, count in doubted.items():
            found.append(f"    {side}: {count} of {RUNS} runs: {why}")
        races = part["races"]
        if races and not part["reporting_runs"]:
            many = "1 race" if len(races) == 1 else f"{len(races)} races"
            found.append(f"    {side}: {many}, none in a changed function")
        faulty = any(race["in_faulty_function"] for race in races)
        if part["reporting_runs"] and not faulty:
            found.append(f"    {side}: no race is in a faulty function")
    return found + [f"    {note}" for note in result["notes"]]


def new_file(folder: Path, name: str) -> Path:
    """Make a file that did not exist: no score replaces an earlier one."""
    folder.mkdir(parents=True, exist_ok=True)
    path, number = folder / f"{name}.json", 1
    while True:
        with contextlib.suppress(FileExistsError):
            path.touch(exist_ok=False)
            return path
        number += 1
        path = folder / f"{name}-run{number}.json"


def write(path: Path, record: dict[str, Any]) -> None:
    """Put the whole text there in one step, so that no file is ever half written."""
    part = path.with_name(f"{path.name}.part")
    part.write_text(json.dumps(record, indent=1) + "\n")
    part.replace(path)


def check_record(record: Any, ids: set[str]) -> None:
    """Refuse a score of another list, or one that somebody changed by hand.

    What a score says twice has to agree.
    """
    entries = record["entries"]
    named = [result["id"] for result in entries]
    if unknown := sorted(set(named) - ids):
        raise ValueError(f"{', '.join(unknown)}: not an entry of this list")
    for result in entries:
        if result["verdict"] not in (rule.CAUGHT, *rule.MISSES):
            raise ValueError(f"there is no verdict {result['verdict']!r}")
    caught = [result["id"] for result in entries if result["verdict"] == rule.CAUGHT]
    if not (
        len(set(named)) == len(named)
        and caught == [result["id"] for result in entries if result["caught"]]
        and record["caught"] == len(caught)
        and record["bugs"] == len(ids)
        and record["complete"] == (len(entries) == len(ids))
    ):
        raise ValueError("its counts do not fit its entries")


def fill(path: Path, causes: dict[str, rule.Recorded], ids: set[str]) -> list[str]:
    """Put the recorded causes into a score file and return what to show.

    Only the causes, reasons and notes change: no verdict, no count and no run.
    """
    record = json.loads(path.read_text())
    check_record(record, ids)  # before anything is written
    found = []
    for result in record["entries"]:
        by_the_runs = result["by_the_runs"]
        judgement = rule.explain(
            rule.Judgement(
                result["verdict"], by_the_runs["cause"], by_the_runs["reason"], ()
            ),
            causes.get(result["id"]),
        )
        result["cause"] = judgement.cause
        result["reason"] = judgement.reason
        result["notes"] = list(judgement.notes)
        if not result["caught"]:
            found.append(f"{result['id']:32}{judgement.cause}: {judgement.reason}")
        found += [f"{result['id']:32}{note}" for note in judgement.notes]
    write(path, record)
    complete = "" if record["complete"] else ", of a scoring that is not complete"
    found += [f"filled {path}{complete}", ""]
    return [*found, f"caught {record['caught']} of {record['bugs']}"]


def score(
    options: argparse.Namespace,
    selected: list[run.Entry],
    causes: dict[str, rule.Recorded],
) -> None:
    frayed = options.frayed.resolve()
    commit, changes = committed(frayed)  # before anything is written
    benchmark, own_changes = committed(run.HERE.parent)
    uncommitted, benchmark_uncommitted = changes != [], own_changes != []
    with tempfile.TemporaryDirectory() as scratch:
        built = wheel(frayed, Path(scratch))
        version = built.name.split("-")[1]
        for what, at, changed in (
            (f"frayed {version}", commit, uncommitted),
            ("benchmark", benchmark, benchmark_uncommitted),
        ):
            state = ", with uncommitted changes" if changed else ""
            print(f"{what} at {at[:12]}{state}", flush=True)
        run.build_shared(run.BASE, "base.Containerfile")
        if any(entry.get("rust") for entry in selected):
            run.build_shared(run.RUST, "rust.Containerfile")
        check_setup(built, options.limit)
        print("setup check: every unlocked counter is reported, no locked one")
        # Every image before the first run, so that a build that fails stops early.
        images = [prepare(entry, built) for entry in selected]

    folder = options.folder.resolve()
    results: list[dict[str, Any]] = []

    def record() -> dict[str, Any]:
        return {
            "caught": sum(result["caught"] for result in results),
            "bugs": len(selected),
            "complete": len(results) == len(selected),
            "frayed": {
                "version": version,
                "commit": commit,
                "uncommitted_changes": uncommitted,
            },
            # What counted the runs: its rule, its plugin and its list.
            "benchmark": {
                "commit": benchmark,
                "uncommitted_changes": benchmark_uncommitted,
            },
            "runs_per_commit": RUNS,
            "seconds_per_run_at_most": options.limit,
            "entries": results,
        }

    path = None
    if not options.ids:  # only the whole list makes a score
        dirty = "-dirty" if uncommitted or benchmark_uncommitted else ""
        name = f"{version}-{commit[:12]}{dirty}"
        path = new_file(options.out or folder / "scores", name)
        write(path, record())
        print(f"writing to {path} after every entry", flush=True)

    print(f"\n{'entry':32}{'before':8}{'after':8}verdict", flush=True)
    for entry, image in zip(selected, images, strict=True):
        recorded = causes.get(entry["id"])
        result, before, after = score_entry(entry, image, options.limit, recorded)
        results.append(result)
        if path:  # after every entry, so that what stops a scoring costs only one
            write(path, record())
        said = lines(result) + shown("before", before) + shown("after", after)
        print(run.printable("\n".join(said)), flush=True)

    if missing := [r["id"] for r in results if r["cause"] == rule.MISSING]:
        print(f"no cause recorded in {folder / 'causes.toml'}: {', '.join(missing)}")
    if path:
        print(f"written to {path}")
    else:
        print("only a part of the list ran, so no score file is written")
    print(f"\ncaught {record()['caught']} of {len(results)}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("ids", nargs="*", help="only these entries; no score file")
    parser.add_argument(
        "--real-list", action="store_true", help="score bugs of the real list"
    )
    parser.add_argument(
        "--list",
        type=Path,
        default=run.HERE,
        dest="folder",
        metavar="DIR",
        help="take the entries from DIR",
    )
    parser.add_argument(
        "--frayed",
        type=Path,
        default=run.HERE.parent,
        metavar="DIR",
        help="the source of the frayed to score; default: this repository",
    )
    parser.add_argument(
        "--limit", type=int, default=LIMIT, help="seconds for one run; default: 600"
    )
    parser.add_argument(
        "--out", type=Path, help="folder for the score file; default: scores/ in DIR"
    )
    parser.add_argument(
        "--fill",
        type=Path,
        metavar="FILE",
        help="write the causes of causes.toml into this score file; nothing runs",
    )
    options = parser.parse_args()
    if options.limit < 1:  # to Podman, 0 means no limit at all
        parser.error("--limit needs at least 1 second")

    folder = options.folder.resolve()
    ids = [entry["id"] for entry in run.entries([], folder)]
    # Read before anything runs: a mistake in it must not cost the whole run.
    file = folder / "causes.toml"
    try:
        text = file.read_text() if file.exists() else ""
        causes = rule.recorded_causes(text, ids)
    except ValueError as error:
        sys.exit(f"{file}: {error}")
    if options.fill:
        if options.ids:
            parser.error("--fill takes no ids")
        try:
            said = fill(options.fill, causes, set(ids))
        except (OSError, ValueError, KeyError, TypeError) as error:
            why = f"{options.fill}: not a score of this list: {error}"
            sys.exit(run.printable(why))
        print(run.printable("\n".join(said)))
        return
    selected = run.entries(options.ids, folder)
    if not options.real_list and not all(map(run.local, selected)):
        sys.exit(NOT_BY_ACCIDENT)
    if options.real_list:  # before the machine is asked and before anything is built
        require_committed([options.frayed.resolve(), run.HERE.parent])
    run.machine()
    try:
        score(options, selected, causes)
    except RuntimeError as error:
        sys.exit(run.printable(f"STOP, no score: {error}"))


if __name__ == "__main__":
    main()

# /// script
# requires-python = ">=3.14"
# ///
"""Score frayed on the benchmark: how many of the bugs it catches.

    uv run benchmark/score.py --real-list                the 18 bugs of entries.toml
    uv run benchmark/score.py --list DIR [ID ...]        entries of our own, in DIR

Every entry's test runs 5 times with `pytest --frayed` on the commit before its fix and
5 times on the fix. frayed is built from this repository, or from the source that
--frayed names, and put into each entry's image. Podman builds and runs where
CONTAINER_HOST points, under the same rules as for run.py.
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
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import rule
import run

RUNS = 5  # per commit
LIMIT = 600  # seconds for one run
MEMORY = "2g"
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
    output: str = ""


def git(folder: Path, *args: str) -> str | None:
    command = ["git", "-C", str(folder), *args]
    result = subprocess.run(command, capture_output=True, text=True)
    return result.stdout.strip() if result.returncode == 0 else None


def committed(folder: Path) -> tuple[str, bool]:
    """The commit of a source, and whether anything differs from it.

    The score files and the causes do not count. Neither changes what is measured, and
    a run that fills in causes should replace the score, not mark it as another.
    """
    top = git(folder, "rev-parse", "--show-toplevel")
    if top is None or Path(top).resolve() != folder:
        return "unknown", True
    skipped = (":(exclude)benchmark/scores", ":(exclude)benchmark/causes.toml")
    changes = git(folder, "status", "--porcelain", "--", ".", *skipped)
    return git(folder, "rev-parse", "HEAD") or "unknown", changes != ""


def wheel(source: Path, folder: Path) -> Path:
    """Build frayed here on this computer: it is our own code."""
    command = ["uv", "build", "--wheel", "--out-dir", str(folder), str(source)]
    result = subprocess.run(command, capture_output=True, text=True)
    if result.returncode:
        raise RuntimeError(f"frayed does not build:\n{result.stderr}")
    [built] = folder.glob("frayed-*.whl")
    return built


def prepare(entry: run.Entry, built: Path) -> str:
    """Build the entry's image, put this frayed on top and return the name of that.

    The name holds a digest of the wheel, so that two scorings of two versions of
    frayed, running at once, never take each other's.
    """
    run.build(entry)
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
            f"--build-arg=ENTRY={run.image(entry)}",
            context,
            timeout=run.BUILD_TIMEOUT,
        )
        run.succeeded(result, f"adding frayed to the image of {entry['id']}")
    return image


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
        errors = result.stderr + state.stderr
        raise RuntimeError(f"Podman could not run {entry['id']}:\n{errors}")

    output = result.stdout + result.stderr
    out_of_memory, _, code = state.stdout.strip().partition(" ")
    found = said(run.reported(result.stdout, "BENCH-SCORE "))
    completed = result.returncode in (0, 1)
    if completed and found and run.ran_all(entry, found["tests"]):
        unfinished = ""
    elif out_of_memory == "true":
        unfinished = "memory"
    # Podman records -1 for a run that hit --timeout. Its timer ticks in whole seconds
    # and can fire a little early, so the time measured here does not tell. That only
    # covers a run that had to be stopped from here.
    elif code == "-1" or (not completed and seconds >= limit):
        unfinished = "time"
    else:
        unfinished = "crash"
    if found is None:
        return Attempt(rule.Run(unfinished=unfinished), output=output)
    if found["gil"]:
        raise RuntimeError(f"the GIL was on in {entry['id']}")
    if bool(found["reports"]) != bool(found["races"]):
        raise RuntimeError("bench_score.py no longer gets the races from frayed")
    return Attempt(
        rule.Run(found["races"], unfinished),
        found["reports"],
        frozenset(found["analysed"]),
        tuple(found["too_early"]),
        found["errors"],
        output,
    )


def tail(output: str) -> str:
    return "\n".join(output.splitlines()[-30:])


def check_setup(built: Path, limit: int) -> None:
    """Stop unless frayed reports an unlocked counter and does not report a locked one.

    A frayed or a plugin that is broken would otherwise make a score that looks real.
    """
    [entry] = run.entries([], SETUP)
    image = prepare(entry, built)
    unlocked, locked = (attempt(entry, image, side, 0, limit) for side in run.SIDES)
    for made in (unlocked, locked):
        if made.run.unfinished:
            how = f"{made.run.unfinished}:\n{tail(made.output)}"
            raise RuntimeError(f"the setup check did not finish, {how}")
    changed = entry["functions"]
    if not any(rule.inside(race, changed) for race in unlocked.run.races):
        raise RuntimeError("frayed does not report an unlocked counter")
    if locked.run.races:
        raise RuntimeError(f"frayed reports a locked counter: {locked.run.races}")


def summary(entry: run.Entry, attempts: Sequence[Attempt]) -> dict[str, Any]:
    """What the score file says about one commit of an entry."""
    changed = entry["functions"]
    answered = [made for made in attempts if made.reports is not None]
    faulty = {name.partition("::")[0] for name in entry["faulty"]}
    analysed = {file for made in answered for file in made.analysed}
    races = dict.fromkeys(race for made in attempts for race in made.run.reported())
    unfinished = Counter(m.run.unfinished for m in attempts if m.run.unfinished)
    return {
        "reporting_runs": rule.reporting([made.run for made in attempts], changed),
        "reports_per_run": [made.reports for made in attempts],
        "unfinished": dict(unfinished),
        "frayed_errors": max(made.errors for made in attempts),
        # Without a single result there is nothing to say about the files.
        "faulty_files_not_analysed": sorted(faulty - analysed) if answered else None,
        "imported_too_early": sorted({m for made in attempts for m in made.too_early}),
        "races": [
            {
                "in_changed_function": rule.inside(race, changed),
                "places": [f"{file}:{line} in {name}" for file, line, name in race],
            }
            for race in races
        ],
    }


def score_entry(
    entry: run.Entry, image: str, limit: int, recorded: rule.Recorded | None
) -> tuple[dict[str, Any], list[Attempt]]:
    """Run the entry 5 times on each commit and count it."""
    before, after = (
        [attempt(entry, image, side, number, limit) for number in range(RUNS)]
        for side in run.SIDES
    )
    judgement = rule.judge(
        [made.run for made in before],
        [made.run for made in after],
        entry["functions"],
        recorded,
    )
    result = {
        "id": entry["id"],
        "caught": judgement.verdict == rule.CAUGHT,
        "verdict": judgement.verdict,
        "cause": judgement.cause,
        "reason": judgement.reason,
        "notes": list(judgement.notes),
        "before": summary(entry, before),
        "after": summary(entry, after),
    }
    return result, before + after


def lines(result: dict[str, Any]) -> list[str]:
    """What the terminal shows of one entry."""
    before, after = (result[side]["reporting_runs"] for side in run.SIDES)
    missed = f"missed, {result['verdict']}: {result['cause']}"
    verdict = "caught" if result["caught"] else missed
    found = [f"{result['id']:32}{f'{before}/{RUNS}':8}{f'{after}/{RUNS}':8}{verdict}"]
    if result["reason"]:
        found.append(f"    {result['reason']}")
    for side in run.SIDES:
        part = result[side]
        for how, count in part["unfinished"].items():
            found.append(f"    {side}: {count} of {RUNS} runs did not finish ({how})")
        if part["frayed_errors"]:
            found.append(f"    {side}: {part['frayed_errors']} errors inside frayed")
        if skipped := part["faulty_files_not_analysed"]:
            found.append(f"    {side}: frayed did not analyse {', '.join(skipped)}")
    return found + [f"    {note}" for note in result["notes"]]


def score(
    options: argparse.Namespace,
    selected: list[run.Entry],
    causes: dict[str, rule.Recorded],
) -> None:
    frayed = options.frayed.resolve()
    commit, uncommitted = committed(frayed)  # before anything is written
    with tempfile.TemporaryDirectory() as scratch:
        built = wheel(frayed, Path(scratch))
        version = built.name.split("-")[1]
        changes = ", with uncommitted changes" if uncommitted else ""
        print(f"frayed {version} at {commit[:12]}{changes}", flush=True)
        run.build_shared(run.BASE, "base.Containerfile")
        if any(entry.get("rust") for entry in selected):
            run.build_shared(run.RUST, "rust.Containerfile")
        check_setup(built, options.limit)
        print("setup check: the unlocked counter is reported, the locked one is not")
        # Every image before the first run, so that a build that fails stops early.
        images = [prepare(entry, built) for entry in selected]

    print(f"\n{'entry':32}{'before':8}{'after':8}verdict", flush=True)
    results = []
    for entry, image in zip(selected, images, strict=True):
        recorded = causes.get(entry["id"])
        result, attempts = score_entry(entry, image, options.limit, recorded)
        results.append(result)
        print("\n".join(lines(result)), flush=True)
        if options.verbose:
            for made in [m for m in attempts if m.run.unfinished][:1]:
                print(tail(made.output), flush=True)

    caught = sum(result["caught"] for result in results)
    print(f"\ncaught {caught} of {len(results)}")
    folder = options.folder.resolve()
    if missing := [r["id"] for r in results if r["cause"] == rule.MISSING]:
        print(f"no cause recorded in {folder / 'causes.toml'}: {', '.join(missing)}")
    if options.ids:
        print("only a part of the list ran, so no score file is written")
        return
    record = {
        "caught": caught,
        "bugs": len(results),
        "frayed": {
            "version": version,
            "commit": commit,
            "uncommitted_changes": uncommitted,
        },
        "runs_per_commit": RUNS,
        "seconds_per_run_at_most": options.limit,
        "entries": results,
    }
    out = options.out or folder / "scores"
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"{version}-{commit[:12]}{'-dirty' if uncommitted else ''}.json"
    path.write_text(json.dumps(record, indent=1) + "\n")
    print(f"written to {path}")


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
        "--verbose", action="store_true", help="show a run that did not finish"
    )
    options = parser.parse_args()
    if options.limit < 1:  # to Podman, 0 means no limit at all
        parser.error("--limit needs at least 1 second")

    folder = options.folder.resolve()
    everything = run.entries([], folder)
    selected = run.entries(options.ids, folder)
    if not options.real_list and not all(map(run.local, selected)):
        sys.exit(NOT_BY_ACCIDENT)
    # Read before anything runs: a mistake in it must not cost the whole run.
    file = folder / "causes.toml"
    try:
        text = file.read_text() if file.exists() else ""
        causes = rule.recorded_causes(text, [entry["id"] for entry in everything])
    except ValueError as error:
        sys.exit(f"{file}: {error}")
    run.machine()
    try:
        score(options, selected, causes)
    except RuntimeError as error:
        sys.exit(f"STOP, no score: {error}")


if __name__ == "__main__":
    main()

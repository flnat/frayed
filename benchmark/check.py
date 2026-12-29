# /// script
# requires-python = ">=3.14"
# ///
"""Check that the bug list follows from the search log, and the log from the search.

    uv run benchmark/check.py             everything (needs gh and CONTAINER_HOST)
    uv run benchmark/check.py --offline   only the saved files
    uv run benchmark/check.py --lines     run each test, watching the faulty lines

Offline it also checks that every project is in the ranking, every fix was merged
before the cut-off, every row says why, names the faulty functions of the list, and
every entry has its pinned dependencies and, where the test is ours, its test. Online
it compares the named functions with the diff, inside the image of each entry, asks
GitHub whether the fix was merged as one commit, and asks PyPI when each pinned
dependency was released. --lines runs the test on the commit before the fix and passes
an entry if two threads that run at the same time reach the lines that the fix changed
in its faulty functions.
"""

import argparse
import json
import re
import sys
import tomllib
from collections import Counter
from pathlib import Path
from typing import Any

import rank
import run
import search

HERE = Path(__file__).resolve().parent
LIMIT = 100  # fixes checked
WANTED = 18
ENOUGH = 15
RULES = {
    "not-a-fix",
    "not-python",
    "no-3.14t",
    "needs-build",
    "no-test",
    "known-to-tool",
    "project-full",
    "too-new",
}
ROW = re.compile(
    r"\| (?P<number>\d+) \| \[(?P<name>[^\]]+)\]\((?P<url>[^)]+)\) "
    r"\| (?P<merged>[^|]+) \| (?P<term>[^|]+) \| (?P<verdict>[^|]+) "
    r"\| (?P<seen>[^|]+) \|"
)
PINNED = re.compile(r"^([A-Za-z0-9._-]+)(?:\[[^\]]*\])?==([^\s;\\+]+)", re.M)
# The same with the whole version, such as 2.10.0+cpu.
LOCKED = re.compile(r"^([A-Za-z0-9._-]+)(?:\[[^\]]*\])?==([^\s;\\]+)", re.M)
# A requirement in wanted.in and the version it asks for, if it asks for one exactly.
ASKED = re.compile(
    r"^([A-Za-z0-9][A-Za-z0-9._-]*)(?:\[[^\]]*\])?[ \t]*(?:==[ \t]*([^\s;,]+))?",
    re.M,
)


def address(name: str) -> str:
    repository, number = name.split("#")
    return f"https://github.com/{repository}/pull/{number}"


def table(rows: list[dict[str, str]]) -> list[str]:
    """For each search, how many results it had and how many of them were read."""
    lines = []
    for term in search.TERMS:
        read = [row for row in rows if row["term"] == term]
        young = sum(row["verdict"] == "too-new" for row in read)
        lines.append(
            f"| {term} | {search.total(term)} | {len(search.results(term))} "
            f"| {len(read) - young} | {young} |"
        )
    return lines


def check_row(row: dict[str, str], fix: dict[str, str]) -> list[str]:
    problems = []
    if (row["term"], row["merged"]) != (fix["term"], fix["merged"][:10]):
        problems.append("wrong search or merge date")
    if row["url"] != address(row["name"]):
        problems.append("the link does not match the name")
    if row["verdict"] not in RULES | {"qualifies"}:
        problems.append(f"unknown verdict {row['verdict']!r}")
    if not re.search("[A-Za-z]", row["seen"]):
        problems.append("no reason is given")
    if (row["verdict"] == "too-new") != search.too_new(fix):
        problems.append(f"merged {fix['merged']}, the cut-off is {search.CUTOFF}")
    return problems


def check_log(text: str) -> tuple[list[dict[str, str]], list[str]]:
    matches = map(ROW.fullmatch, text.splitlines())
    rows = [match.groupdict() for match in matches if match]
    fixes = search.fixes()
    problems = []
    taken: Counter[str] = Counter()
    for number, row in enumerate(rows, 1):
        where = f"row {number} ({row['name']})"
        if number > len(fixes) or row["name"] != fixes[number - 1]["name"]:
            expected = fixes[number - 1]["name"] if number <= len(fixes) else "nothing"
            problems.append(f"{where}: the search has {expected} here")
            break
        if int(row["number"]) != number:
            problems.append(f"{where}: wrong number")
        found = check_row(row, fixes[number - 1])
        problems += [f"{where}: {problem}" for problem in found]
        project = row["name"].split("#")[0].lower()
        if row["verdict"] != "too-new":
            if (taken[project] >= 2) != (row["verdict"] == "project-full"):
                problems.append(
                    f"{where}: {taken[project]} earlier entries of this project"
                )
        taken[project] += row["verdict"] == "qualifies"

    checked = sum(row["verdict"] != "too-new" for row in rows)
    qualified = sum(row["verdict"] == "qualifies" for row in rows)
    if checked > LIMIT:
        problems.append(f"{checked} fixes checked, the limit is {LIMIT}")
    if qualified > WANTED:
        problems.append(f"{qualified} qualify, the search stops at {WANTED}")
    if qualified == WANTED and rows[-1]["verdict"] != "qualifies":
        problems.append(f"the search stops at the {WANTED}th entry")
    if qualified < WANTED and checked < LIMIT and len(rows) < len(fixes):
        problems.append(f"the search is not finished: {checked} fixes checked")
    if f"{checked} fixes checked and {qualified} qualify" not in text:
        problems.append(f"the text should say {checked} checked and {qualified}")
    for line in table(rows) if not problems else []:
        if line not in text.splitlines():
            problems.append(f"the table of the searches should have: {line}")
    return rows, problems


def check_list(rows: list[dict[str, str]], entries: list[run.Entry]) -> list[str]:
    expected = [row["url"] for row in rows if row["verdict"] == "qualifies"]
    listed = [entry["fix"] for entry in entries]
    problems = []
    if listed != expected:
        problems.append(
            "the list is not what the log says: "
            f"missing {sorted(set(expected) - set(listed))}, "
            f"not in the log {sorted(set(listed) - set(expected))}, or out of order"
        )
    if len({entry["id"] for entry in entries}) != len(entries):
        problems.append("two entries have the same id")
    seen = {row["url"]: row["seen"] for row in rows}
    for entry in entries:
        sentence = seen.get(entry["fix"], "").partition("Faulty: ")[2].partition(";")
        named = set(re.findall("`([^`]+)`", sentence[0]))
        faulty = {function.split("::")[-1] for function in entry["faulty"]}
        if entry["fix"] in seen and named != faulty:
            problems.append(
                f"{entry['id']}: its row names {sorted(named)} as faulty, "
                f"the list {sorted(faulty)}"
            )
    names = {entry["id"] for entry in entries}
    for folder in sorted((HERE / "entries").iterdir()):
        if folder.name not in names and folder.name != "__pycache__":
            problems.append(f"entries/{folder.name}: no entry has this folder")
    return problems


def check_entry(entry: run.Entry) -> list[str]:
    """The entry against the saved ranking and search results."""
    name, repository = entry["id"], run.repository(entry)
    problems = []

    places = {package: (place, repo) for place, package, repo, _ in rank.ranked()}
    place, repo = places.get(entry["package"], (rank.PLACES + 1, ""))
    if place > rank.PLACES or repo.lower() != repository.lower():
        problems.append(f"{name}: the ranking does not put it in {repository}")

    number = entry["fix"].rsplit("/", 1)[1]
    fix = {fix["name"]: fix for fix in search.fixes()}.get(f"{repository}#{number}")
    if fix is None:
        problems.append(f"{name}: the search has no such fix")
    elif search.too_new(fix):
        problems.append(f"{name}: merged after the cut-off")
    # An entry with `commits` runs the commits of its pull request, not the merge.
    # Only GitHub knows those, so check_commits asks it.
    elif "commits" not in entry and fix["commit"] != entry["after"]:
        problems.append(f"{name}: `after` is not the merge commit of the fix")

    if not entry["faulty"] or set(entry["faulty"]) - set(entry["functions"]):
        problems.append(f"{name}: `faulty` must name changed functions")

    return problems + check_files(entry)


def normal(package: str) -> str:
    """A package name as PyPI compares them."""
    return re.sub(r"[-_.]+", "-", package).lower()


def check_files(entry: run.Entry) -> list[str]:
    """The dependencies of the entry, and its test where it is one of ours."""
    name = entry["id"]
    folder = HERE / "entries" / name
    missing = [
        file for file in ("wanted.in", "locked.txt") if not (folder / file).is_file()
    ]
    missing += [
        file
        for test in entry["test"]
        if test.startswith("bench_test/")
        for file in [test.removeprefix("bench_test/").split("::")[0]]
        if not (folder / file).is_file()
    ]
    if missing:
        return [f"{name}: entries/{name} has no {', '.join(missing)}"]

    problems = []
    locked = (folder / "locked.txt").read_text()
    if not locked.startswith(run.locked_header() + "\n"):
        problems.append(f"{name}: the requirements were not locked at the cut-off")
    pins = {normal(package): version for package, version in LOCKED.findall(locked)}
    left_out = {normal(package) for package in entry.get("without", [])}
    for package, version in ASKED.findall((folder / "wanted.in").read_text()):
        if normal(package) in left_out:
            continue
        pin = pins.get(normal(package))
        if pin is None:
            problems.append(f"{name}: locked.txt has no {package}, wanted.in does")
        # As in PEP 440, a version without a local label (+cpu) matches one with it.
        elif version and version != (pin if "+" in version else pin.split("+")[0]):
            problems.append(
                f"{name}: wanted.in pins {package} {version}, locked.txt {pin}"
            )
    return problems


def changes(entry: run.Entry) -> dict[str, list[str]]:
    """What changed.py says, run without network in the image of the entry."""
    run.build(entry)
    result = run.podman(
        "run",
        "--rm",
        "--interactive",
        "--replace",
        f"--name=frayed-bench-{entry['id'].lower()}-check",
        "--network=none",
        "--user=bench",
        "--cap-drop=all",
        "--security-opt=no-new-privileges",
        "--memory=1g",
        "--pids-limit=256",
        f"--timeout={run.TIMEOUT}",
        run.image(entry),
        "python3t",
        "-I",
        "-",
        "/work/after",
        entry["before"],
        entry["after"],
        input=(HERE / "changed.py").read_text(),
    )
    run.succeeded(result, f"reading the fix of {entry['id']}")
    found: dict[str, list[str]] = json.loads(result.stdout)
    return found


def pull_request(entry: run.Entry) -> dict[str, Any]:
    """The paths a pull request changed and its commit ids. No content."""
    owner, name = run.repository(entry).split("/")
    number = int(entry["fix"].rsplit("/", 1)[1])
    data = search.graphql(
        f'query {{ repository(owner: "{owner}", name: "{name}") '
        f"{{ pullRequest(number: {number}) {{ headRefOid commits {{ totalCount }} "
        "files(first: 100) { nodes { path } } } } }"
    )
    found: dict[str, Any] = data["repository"]["pullRequest"]
    return found


def check_commits(entry: run.Entry) -> list[str]:
    name = entry["id"]
    found = changes(entry)
    pull = pull_request(entry)
    problems = []
    if "commits" in entry:
        head = (pull["headRefOid"], pull["commits"]["totalCount"])
        if head != (entry["after"], entry["commits"]):
            problems.append(f"{name}: `after` and `commits` are not the pull request's")
    # After a rebase merge `after` is only the last commit of the fix, and the one
    # before it already holds the rest.
    paths = (node["path"] for node in pull["files"]["nodes"])
    code = {path for path in paths if path.endswith(".py")}
    if outside := sorted(code - set(found["files"])):
        problems.append(f"{name}: the fix also changes {outside} before `after`")
    if missing := sorted(set(found["functions"]) - set(entry["functions"])):
        problems.append(f"{name}: changed but not named: {missing}")
    if extra := sorted(set(entry["functions"]) - set(found["functions"])):
        problems.append(f"{name}: named but not changed: {extra}")
    return problems


def check_releases(entry: run.Entry) -> list[str]:
    locked = (HERE / "entries" / entry["id"] / "locked.txt").read_text()
    problems = []
    for package, version in PINNED.findall(locked):
        answer: Any = rank.get(f"https://pypi.org/pypi/{package}/{version}/json")
        files = answer["urls"] if answer else []
        uploads = [file["upload_time_iso_8601"] for file in files]
        if not uploads or min(uploads) >= search.CUTOFF:
            problems.append(f"{entry['id']}: {package} {version} is too new")
    return problems


def check_online(entry: run.Entry) -> list[str]:
    """The checks that need the image of the entry, GitHub and PyPI."""
    try:
        return check_commits(entry) + check_releases(entry)
    except Exception as error:  # one broken entry must not hide the others
        return [f"{entry['id']}: {type(error).__name__}: {error}"]


def watch_lines(entry: run.Entry) -> tuple[list[str], bool]:
    """Which threads reach the lines that the fix changed in the faulty functions."""
    name = entry["id"]
    run.build(entry)
    outcome = run.run(entry, "before", lines=True)
    found = outcome["lines"]
    if not outcome["finished"] or outcome["gil"] is not False or not found:
        tail = outcome["output"].splitlines()[-20:]
        return [f"{name:20}no result, or the test did not finish", *tail], False
    functions = found["functions"].values()
    changed = sum(len(function["changed"]) for function in functions)
    never = sum(len(function["never"]) for function in functions)
    by_two = sum(len(function["by_two"]) for function in functions)
    lines = [
        f"{name:20}{found['threads']:<8}{found['at_once']:<9}{found['inside']:<8}"
        f"{changed:<9}{changed - never:<6}{by_two}"
    ]
    for function, seen in found["functions"].items():
        if seen["never"]:
            numbers = " ".join(map(str, seen["never"]))
            lines.append(f"    never run: {function.split('::')[1]} {numbers}")
    return lines, found["at_once"] >= 2


def check_lines(entries: list[run.Entry]) -> list[str]:
    print("Threads that reach the faulty lines: how many, how many of them at the same")
    print("time, and how many were between their first and last one at once (timing).")
    print("Lines: changed in the faulty functions, run, run by two at the same time.")
    print(f"{'entry':20}{'reach':8}{'at once':9}{'inside':8}{'changed':9}run   by two")
    failed = []
    for entry in entries:
        try:
            lines, well = watch_lines(entry)
        except Exception as error:  # one broken entry must not hide the others
            lines, well = [f"{entry['id']:20}{type(error).__name__}: {error}"], False
        print(run.printable("\n".join(lines)), flush=True)
        if not well:
            failed.append(entry["id"])
    return [f"{name}: no two threads reach the faulty lines at once" for name in failed]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--offline", action="store_true", help="only the saved files")
    mode.add_argument(
        "--lines",
        nargs="*",
        metavar="ID",
        help="only watch the faulty lines, of every entry or the ones named",
    )
    options = parser.parse_args()

    if options.lines is not None:
        selected = run.entries(options.lines)
        run.machine()
        run.build_shared(run.BASE, "base.Containerfile")
        if any(entry.get("rust") for entry in selected):
            run.build_shared(run.RUST, "rust.Containerfile")
        if problems := check_lines(selected):
            sys.exit("\n".join(problems))
        return

    offline = options.offline
    rows, problems = check_log((HERE / "search-log.md").read_text())
    entries = tomllib.loads((HERE / "entries.toml").read_text())["entry"]
    problems += check_list(rows, entries)
    for entry in entries:
        problems += check_entry(entry)
    if rank.date() >= search.UNTIL:
        problems.append("the ranking is not older than the search")
    if not offline:
        run.machine()
        run.build_shared(run.BASE, "base.Containerfile")
        if any(entry.get("rust") for entry in entries):
            run.build_shared(run.RUST, "rust.Containerfile")
        for entry in entries:
            problems += check_online(entry)

    checked = sum(row["verdict"] != "too-new" for row in rows)
    qualified = sum(row["verdict"] == "qualifies" for row in rows)
    print(f"{checked} fixes checked, {qualified} qualify, {len(entries)} entries")
    if qualified < ENOUGH:
        print(f"fewer than {ENOUGH} qualify: the user decides what happens next")
    if problems:
        # Paths and names come from other people's repositories.
        sys.exit(run.printable("\n".join(problems)))
    print("the log follows the search, and the list follows the log")
    if not offline:
        print("every entry's functions and dependencies match the fix and the cut-off")


if __name__ == "__main__":
    main()

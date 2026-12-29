# /// script
# requires-python = ">=3.11"
# ///
"""The candidates of the benchmark, in the order they are checked.

    uv run benchmark/search.py --fetch   save the result lists (needs gh)
    uv run benchmark/search.py           list the fixes in the order of the search

First those of the twelve pull requests the experiment names whose project is in the
ranking, then the merged Python pull requests of the ranked repositories that mention
each term, newest first. Of those only the ones with a matching title count as fixes.
Only metadata is fetched: titles, dates and commit ids.
"""

import argparse
import json
import re
import subprocess
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import rank

FIX = re.compile(r"race|thread[- ]?(un)?saf|concurren", re.IGNORECASE)
TERMS = ("free-threaded", "race condition", "thread-safe")
SOURCES = ("given", *TERMS)
GIVEN = (
    "psycopg/psycopg#1513",
    "coveragepy/coveragepy#2382",
    "Lightning-AI/pytorch-lightning#21618",
    "modern-python/modern-di#344",
    "idfkit/idfkit#254",
    "RailtownAI/railtracks#1840",
    "open-feature/python-sdk#329",
    "serjflint/saitenka#178",
    "ceb10n/pydantic-settings-aws#49",
    "HugoXK/lares#156",
    "Polandia94/aiointercept#181",
    "luke-kucing/alaya#49",
)
# The day the list is frozen. A fix merged less than 14 days before it waits.
FREEZE = date(2026, 12, 28)
CUTOFF = f"{FREEZE - timedelta(days=14)}T00:00:00Z"
# Pull requests opened later are left out, so that the lists can be fetched again.
SINCE, UNTIL = "2008-01-01T00:00:00Z", "2026-12-28T14:00:00Z"
RESULTS = Path(__file__).resolve().parent / "search"

PULL = (
    "number title createdAt mergedAt mergeCommit { oid } repository { nameWithOwner }"
)
SEARCH = (
    "query($q: String!, $after: String) {"
    " search(query: $q, type: ISSUE, first: 100, after: $after) {"
    " issueCount pageInfo { hasNextPage endCursor }"
    f" nodes {{ ... on PullRequest {{ {PULL} }} }} }} }}"
)

Node = dict[str, Any]  # one pull request, as GitHub describes it


def graphql(query: str, **variables: str) -> dict[str, Any]:
    """Ask GitHub, waiting out its rate limits."""
    command = ["gh", "api", "graphql", "-f", f"query={query}"]
    for key, value in variables.items():
        command += ["-f", f"{key}={value}"]
    for _ in range(5):
        time.sleep(1)
        result = subprocess.run(command, capture_output=True, text=True)
        if result.returncode == 0:
            data: dict[str, Any] = json.loads(result.stdout)["data"]
            return data
        if "rate limit" not in result.stderr.lower():
            break
        time.sleep(90)
    sys.exit(f"asking GitHub failed: {result.stderr.strip()}")


def repositories() -> list[str]:
    """The ranked repositories that GitHub calls Python, each once."""
    python = {name for _, _, name, language in rank.ranked() if language == "Python"}
    return sorted(python, key=str.lower)


def query(term: str, repos: str, since: str, until: str) -> str:
    head = f'"{term}" is:pr is:merged is:public language:python'
    return f"{head} created:{since}..{until} {repos}"


def search(term: str, names: list[str], since: str, until: str) -> list[Node]:
    """Every result for these repositories and dates."""
    text = query(term, " ".join(f"repo:{name}" for name in names), since, until)
    found: list[Node] = []
    after: dict[str, str] = {}
    while True:
        answer = graphql(SEARCH, q=text, **after)["search"]
        if answer["issueCount"] > 1000:  # GitHub answers no further than result 1000
            return narrower(term, names, since, until)
        found += answer["nodes"]
        if not answer["pageInfo"]["hasNextPage"]:
            return found
        after = {"after": answer["pageInfo"]["endCursor"]}


def narrower(term: str, names: list[str], since: str, until: str) -> list[Node]:
    """The same results, asked for in two halves."""
    if len(names) > 1:
        half = len(names) // 2
        first = search(term, names[:half], since, until)
        return first + search(term, names[half:], since, until)
    start, end = datetime.fromisoformat(since), datetime.fromisoformat(until)
    middle = start + (end - start) / 2
    halves = ((start, middle), (middle + timedelta(seconds=1), end))
    stamp = "%Y-%m-%dT%H:%M:%SZ"
    return [
        node
        for first, last in halves
        for node in search(term, names, f"{first:{stamp}}", f"{last:{stamp}}")
    ]


def name_of(node: Node) -> str:
    return f"{node['repository']['nameWithOwner']}#{node['number']}"


def saved(source: str) -> Path:
    return RESULTS / f"{source.replace(' ', '-')}.tsv"


def save(source: str, head: list[str], nodes: list[Node]) -> None:
    lines = [f"# fetched: {time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}", *head]
    lines.append("# name\tcreated\tmerged\tmerge commit\ttitle")
    for node in nodes:
        commit = (node["mergeCommit"] or {}).get("oid", "-")
        title = " ".join(node["title"].split())
        row = (name_of(node), node["createdAt"], node["mergedAt"], commit, title)
        lines.append("\t".join(row))
    RESULTS.mkdir(exist_ok=True)
    saved(source).write_text("\n".join(lines) + "\n")


def fetch_given() -> None:
    """The named pull requests whose project is in the ranking."""
    ranked = {name.lower() for _, _, name, _ in rank.ranked()}
    nodes = []
    for name in GIVEN:
        repository, number = name.split("#")
        if repository.lower() in ranked:
            owner, short = repository.split("/")
            data = graphql(
                f'query {{ repository(owner: "{owner}", name: "{short}") '
                f"{{ pullRequest(number: {number}) {{ {PULL} }} }} }}"
            )
            nodes.append(data["repository"]["pullRequest"])
    save("given", [f"# the ranked ones of the {len(GIVEN)} named fixes"], nodes)
    print(f"given: saved {len(nodes)} of {len(GIVEN)}")


def fetch(term: str) -> None:
    names = repositories()
    found = {}
    for start in range(0, len(names), 100):
        for node in search(term, names[start : start + 100], SINCE, UNTIL):
            found[name_of(node)] = node
    newest = sorted(found.values(), key=lambda node: node["createdAt"], reverse=True)
    matching = [node for node in newest if FIX.search(node["title"])]
    head = [
        f"# query: {query(term, '<repo: for each>', SINCE, UNTIL)}",
        f"# repositories: {len(names)}, the ranked ones that GitHub calls Python",
        f"# results: {len(found)}; below, newest first, those whose title matches",
    ]
    save(term, head, matching)
    print(f"{term}: {len(found)} results, {len(matching)} with a matching title")


def results(source: str) -> list[dict[str, str]]:
    """The saved results of one source, in order."""
    keys = ("name", "created", "merged", "commit", "title")
    return [
        dict(zip(keys, line.split("\t"), strict=True)) | {"term": source}
        for line in saved(source).read_text().splitlines()
        if not line.startswith("#")
    ]


def total(term: str) -> int:
    """How many results a search had, whatever their titles."""
    return int(re.findall(r"^# results: (\d+)", saved(term).read_text(), re.M)[0])


def fixes() -> list[dict[str, str]]:
    """Every candidate, in the order it is checked."""
    listed, seen = [], set()
    for source in SOURCES:
        for fix in results(source):
            if fix["name"].lower() not in seen:
                seen.add(fix["name"].lower())
                listed.append(fix)
    return listed


def too_new(fix: dict[str, str]) -> bool:
    return fix["merged"] >= CUTOFF


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--fetch", action="store_true", help="save the result lists")
    if parser.parse_args().fetch:
        fetch_given()
        for term in TERMS:
            fetch(term)
        return
    for number, fix in enumerate(fixes(), 1):
        note = "too new" if too_new(fix) else ""
        print(f"{number:>5} {fix['term']:15}{note:8} {fix['name']}  {fix['title']}")


if __name__ == "__main__":
    main()

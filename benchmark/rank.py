# /// script
# requires-python = ">=3.11"
# ///
"""Which projects are established: the most downloaded packages and their repositories.

    uv run benchmark/rank.py    write ranking.tsv (needs gh)

The first 5,000 packages of a public ranking of PyPI downloads, each with the GitHub
repository its PyPI metadata names. Only metadata is read, never a package.
"""

import json
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

SOURCE = "https://hugovk.dev/top-pypi-packages/top-pypi-packages.min.json"
PLACES = 5000
RANKING = Path(__file__).resolve().parent / "ranking.tsv"
GITHUB = re.compile(
    r"(?:git\+)?(?:\w+://)?(?:[\w-]+@)?(?:www\.)?github\.com[/:]+"
    r"([\w-]+)/([\w.-]+)"
)
NOT_OWNERS = {"apps", "features", "marketplace", "orgs", "sponsors", "users"}


def github(address: str) -> str:
    """owner/name if the address is in a GitHub repository, else nothing."""
    match = GITHUB.match(address.strip())
    if not match or match[1].lower() in NOT_OWNERS:
        return ""
    return f"{match[1]}/{match[2].removesuffix('.git').rstrip('.')}"


def order(key: str) -> int:
    """How surely a link with this label leads to the project's own repository."""
    if key.startswith(("source", "repo", "code", "github")):
        return 0
    if key.startswith("home"):
        return 1
    return 2 if key.startswith(("bug", "change", "issue", "tracker")) else 3


def repository(info: dict[str, Any]) -> str:
    links = info.get("project_urls") or {}
    urls = {re.sub("[^a-z]", "", key.lower()): url for key, url in links.items()}
    urls.setdefault("homepage", info.get("home_page") or "")
    for key in sorted(urls, key=order):
        paid = key.startswith(("donat", "fund", "sponsor"))
        if not paid and (found := github(urls[key])):
            return found
    return ""


def get(address: str) -> Any:
    request = urllib.request.Request(address, headers={"User-Agent": "frayed-bench"})
    for attempt in range(5):
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                return json.load(response)
        except urllib.error.HTTPError as error:
            if error.code == 404:
                return None
        except OSError:
            pass
        time.sleep(2**attempt)
    sys.exit(f"no answer from {address}")


def metadata(package: str) -> str:
    answer = get(f"https://pypi.org/pypi/{package}/json")
    return repository(answer["info"]) if answer else ""


def describe(names: list[str]) -> list[tuple[str, str]]:
    """Each repository's name today and its main language; empty if it is gone."""
    fields = "nameWithOwner primaryLanguage { name }"
    parts = []
    for number, name in enumerate(names):
        owner, short = (json.dumps(part) for part in name.split("/"))
        parts.append(f"r{number}: repository(owner:{owner},name:{short}){{{fields}}}")
    result = subprocess.run(
        ["gh", "api", "graphql", "-f", f"query=query{{{' '.join(parts)}}}"],
        capture_output=True,
        text=True,
    )
    # gh exits 1 when some repositories are gone, and still prints the others.
    data = json.loads(result.stdout or "{}").get("data")
    if not data:
        sys.exit(f"asking GitHub about repositories failed: {result.stderr.strip()}")
    found = []
    for number in range(len(names)):
        one = data.get(f"r{number}") or {}
        language = (one.get("primaryLanguage") or {}).get("name", "")
        found.append((one.get("nameWithOwner", ""), language))
    return found


def ranked() -> list[tuple[int, str, str, str]]:
    """Place, package, repository and language, as saved."""
    found = []
    for line in RANKING.read_text().splitlines():
        if not line.startswith("#"):
            place, package, name, language = line.split("\t")
            found.append((int(place), package, name, language))
    return found


def date() -> str:
    """When the saved ranking was made."""
    found = re.search(r"^# ranked: (\S+)", RANKING.read_text(), re.M)
    return found[1] if found else ""


def main() -> None:
    ranking = get(SOURCE)
    packages = [row["project"] for row in ranking["rows"][:PLACES]]
    with ThreadPoolExecutor(8) as pool:
        named = list(pool.map(metadata, packages))

    unique = sorted({name for name in named if name})
    known: dict[str, tuple[str, str]] = {}
    for start in range(0, len(unique), 100):
        batch = unique[start : start + 100]
        known |= zip(batch, describe(batch), strict=True)

    lines = [
        f"# The {PLACES} most downloaded PyPI packages and their GitHub repositories.",
        f"# source: {SOURCE}",
        f"# ranked: {ranking['last_update'].replace(' ', 'T')}Z",
        f"# saved: {time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}",
        "# place\tpackage\trepository\tlanguage",
    ]
    for place, (package, name) in enumerate(zip(packages, named, strict=True), 1):
        today, language = known.get(name, ("", ""))
        lines.append(f"{place}\t{package}\t{today or '-'}\t{language or '-'}")
    RANKING.write_text("\n".join(lines) + "\n")
    print(f"saved {len(packages)} packages to {RANKING.name}")


if __name__ == "__main__":
    main()

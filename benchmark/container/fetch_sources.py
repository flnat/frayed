"""Download what an entry has to compile, before anything of it is compiled.

    python3t -I fetch_sources.py LOCKED DESTINATION PACKAGE ...

entry.Containerfile runs this inside the image build, while there is network. It takes
the source distribution of each package, which has to match a hash in the lock file, and
its Rust crates, which cargo checks against the Cargo.lock in that source. It runs
nothing of what it downloads, and prints the requirements of the tools that build it.
"""

import hashlib
import io
import json
import re
import subprocess
import sys
import tarfile
import tomllib
import urllib.request
from pathlib import Path
from typing import Any

# What pip and uv take where a project names no build system.
DEFAULT_BUILD = ["setuptools>=40.8.0", "wheel"]


def pinned(locked: str, package: str) -> tuple[str, set[str]]:
    """The version and the hashes that the lock file gives a package."""
    block = re.search(
        rf"(?mi)^{re.escape(package)}==([^\s;\\]+)[^\n]*\n((?:[ \t]+--hash=.*\n)+)",
        locked,
    )
    if not block:
        sys.exit(f"the lock file pins no {package} with a hash")
    return block[1], set(re.findall(r"sha256:([0-9a-f]{64})", block[2]))


def download(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=300) as response:
        data: bytes = response.read()
    return data


def fetch(package: str, locked: str, destination: Path) -> list[str]:
    version, hashes = pinned(locked, package)
    answer: Any = json.loads(
        download(f"https://pypi.org/pypi/{package}/{version}/json")
    )
    (source,) = [file for file in answer["urls"] if file["packagetype"] == "sdist"]
    data = download(source["url"])
    if hashlib.sha256(data).hexdigest() not in hashes:
        sys.exit(f"the source of {package} {version} has none of the locked hashes")
    before = set(destination.iterdir())
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        archive.extractall(destination, filter="data")
    (folder,) = set(destination.iterdir()) - before

    project: dict[str, Any] = {}
    if (folder / "pyproject.toml").is_file():
        project = tomllib.loads((folder / "pyproject.toml").read_text())
    maturin = project.get("tool", {}).get("maturin", {})
    manifest = folder / maturin.get("manifest-path", "Cargo.toml")
    if manifest.is_file():
        subprocess.run(
            ["cargo", "fetch", "--quiet", "--locked", "--manifest-path", manifest],
            check=True,
            stdout=sys.stderr,
        )
    requires: list[str] = project.get("build-system", {}).get("requires", DEFAULT_BUILD)
    return requires


def main() -> None:
    locked, destination = Path(sys.argv[1]).read_text(), Path(sys.argv[2])
    destination.mkdir()
    for package in sys.argv[3:]:
        print(*fetch(package, locked, destination), sep="\n")


if __name__ == "__main__":
    main()

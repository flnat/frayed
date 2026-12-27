"""Turns races into text."""

import linecache
import os
import re
from collections.abc import Iterable
from pathlib import Path

from frayed.core.events import Race
from frayed.rewrite import sites
from frayed.rewrite.sites import Site

_IGNORE = re.compile(r"#\s*frayed:\s*ignore\b")


def _source(site: Site) -> str:
    return linecache.getline(site.file, site.line).strip()


def _is_ignored(race: Race) -> bool:
    used = (race.read, race.write, race.other)
    return any(_IGNORE.search(_source(sites.get(site))) for site in used)


class Report:
    """The races of one session. Each pair of code locations is listed once."""

    def __init__(self, root: Path) -> None:
        self.root = root
        # pair of locations -> (description, tests it was seen in)
        self.races: dict[str, tuple[str, set[str]]] = {}

    def add(self, races: Iterable[Race], test: str) -> list[str]:
        """Describe the races of `test`, without ignored and repeated ones."""
        new: dict[str, str] = {}
        for race in races:
            ends = {self._place(sites.get(site)) for site in (race.write, race.other)}
            pair = " ".join(sorted(ends))
            if pair not in new and not _is_ignored(race):
                new[pair] = self._describe(race)
                self.races.setdefault(pair, (new[pair], set()))[1].add(test)
        return list(new.values())

    def export(self) -> dict[str, tuple[str, list[str]]]:
        """Return plain data that another process can `merge`."""
        return {
            pair: (text, sorted(tests)) for pair, (text, tests) in self.races.items()
        }

    def merge(self, exported: dict[str, tuple[str, list[str]]]) -> None:
        for pair, (text, tests) in exported.items():
            self.races.setdefault(pair, (text, set()))[1].update(tests)

    def summary(self) -> list[str]:
        lines = []
        for text, tests in self.races.values():
            seen = "1 test" if len(tests) == 1 else f"{len(tests)} tests"
            lines += [f"{text} Seen in {seen}.", ""]
        return lines

    def _describe(self, race: Race) -> str:
        read, write, other = map(sites.get, (race.read, race.write, race.other))
        lines = [f"{race.kind.value} race on {race.owner}.{race.key}", ""]
        if read.line == write.line:
            lines += self._step("one thread runs", write)
        else:
            lines += self._step("one thread reads", read)
            lines += self._step("and then writes", write)
        lines += self._step("another can write in between", other)
        return "\n".join([*lines, "", "No lock or hand-off puts these in order."])

    def _place(self, site: Site) -> str:
        try:
            file = os.path.relpath(site.file, self.root)
        except ValueError:  # another drive on Windows
            file = site.file
        return f"{file}:{site.line}"

    def _step(self, label: str, site: Site) -> list[str]:
        return [
            f"  {label}:",
            f"    {self._place(site)} in {site.function}",
            f"      {_source(site)}",
        ]

"""Turns races into text."""

import os
import re
from collections.abc import Callable, Iterable
from importlib.util import decode_source
from io import open_code
from pathlib import Path
from types import FunctionType, SimpleNamespace
from typing import cast

from frayed.core.events import CHECKED_VALUE, Race, SequenceKind
from frayed.rewrite import sites
from frayed.rewrite.sites import Site

_IGNORE = re.compile(r"#\s*frayed:\s*ignore\b")

# A test can have replaced a function of `os` or `os.path` by the time a race is
# reported. So files are named by a copy of `relpath` that sees them as they are now,
# and read with `open_code`, not with `linecache`, which asks `os.stat` first.
_paths: dict[str, object] = {**vars(os.path), "os": SimpleNamespace(**vars(os))}
for _shipped in (os.path.abspath, os.path.relpath):
    _copy = cast(FunctionType, _shipped)
    _paths[_copy.__name__] = FunctionType(
        _copy.__code__, _paths, argdefs=_copy.__defaults__
    )
_relpath = cast(Callable[[str, str], str], _paths["relpath"])


# What the first step does, what the second does, and how another thread interrupts.
_LABELS = {
    SequenceKind.READ_MODIFY_WRITE: ("reads", "writes", "write"),
    SequenceKind.CHECK_THEN_ACT: ("checks", "writes", "write"),
    SequenceKind.CHECK_THEN_USE: ("checks", "uses it", "remove it"),
    SequenceKind.NOT_NONE_THEN_USE: ("checks", "reads it again", "reset it"),
    SequenceKind.TRUE_THEN_USE: ("checks", "reads it again", "reset it"),
    SequenceKind.TRUE_THEN_DIVIDE: ("checks", "reads it again", "reset it"),
}
# What to do about a value that is reset between two reads of it.
_READ_ONCE = "Read the value once into a local variable, or hold one lock for both."
# For a reader, a check of a value that is read again is a check-then-use as well.
_NAMES = dict.fromkeys(CHECKED_VALUE, SequenceKind.CHECK_THEN_USE.value)


def _name(race: Race) -> str:
    if isinstance(race.key, tuple):
        # Never the object's own `repr`, which could run user code.
        key = ", ".join(map(repr, race.key))
        return f"{race.owner}[{key if len(key) <= 60 else key[:57] + '...'}]"
    if race.owner == "nonlocal":
        return f"nonlocal {race.key}"
    return f"{race.owner}.{race.key}"


class Report:
    """The races of one session. Each pair of code locations is listed once."""

    def __init__(self, root: Path) -> None:
        self.root = str(root)
        # pair of locations -> (description, tests it was seen in)
        self.races: dict[str, tuple[str, set[str]]] = {}
        # The lines of each file that a race is in.
        self.lines: dict[str, list[str]] = {}

    def add(self, races: Iterable[Race], test: str) -> list[str]:
        """Describe the races of `test`, without ignored and repeated ones."""
        new: dict[str, str] = {}
        # Of two for one pair of lines, the one that a second read is no remedy for
        for race in sorted(races, key=lambda race: race.kind in CHECKED_VALUE):
            ends = {self._place(sites.get(site)) for site in (race.end, race.other)}
            pair = " ".join(sorted(ends))
            if pair not in new and not self._is_ignored(race):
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

    def _is_ignored(self, race: Race) -> bool:
        used = (race.start, race.end, race.other)
        return any(_IGNORE.search(self._source(sites.get(site))) for site in used)

    def _source(self, site: Site) -> str:
        if (lines := self.lines.get(site.file)) is None:
            try:
                with open_code(site.file) as source:
                    lines = decode_source(source.read()).split("\n")
            except OSError, SyntaxError, UnicodeDecodeError:
                lines = []
            self.lines[site.file] = lines
        return lines[site.line - 1].strip() if 0 < site.line <= len(lines) else ""

    def _describe(self, race: Race) -> str:
        start, end, other = map(sites.get, (race.start, race.end, race.other))
        kind = _NAMES.get(race.kind, race.kind.value)
        if race.split_lock:
            kind = f"split-lock {kind}"
        lines = [f"{kind} race on {_name(race)}", ""]
        first, then, interrupt = _LABELS[race.kind]
        if start.line == end.line:
            lines += self._step("one thread runs", end)
        else:
            lines += self._step(f"one thread {first}", start)
            lines += self._step(f"and then {then}", end)
        lines += self._step(f"another can {interrupt} in between", other)
        reason = (
            "The lock is released between the two steps."
            if race.split_lock
            else "No lock or hand-off puts these in order."
        )
        if race.kind in CHECKED_VALUE:
            reason += f"\n{_READ_ONCE}"
        return "\n".join([*lines, "", reason])

    def _place(self, site: Site) -> str:
        try:
            file = _relpath(site.file, self.root)
        except ValueError:  # another drive on Windows
            file = site.file
        return f"{file}:{site.line}"

    def _step(self, label: str, site: Site) -> list[str]:
        return [
            f"  {label}:",
            f"    {self._place(site)} in {site.function}",
            f"      {self._source(site)}",
        ]

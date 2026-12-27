"""Every core has to give the verdicts in `traces/`.

A trace is a list of steps, `[thread, action, ...]`, run one after the other. Reads and
writes name a location ("object.key") and a site.
"""

import json
import queue
import threading
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Any

import pytest

from frayed.core.events import Core, SequenceInfo, SequenceKind
from frayed.core.python import PythonCore

CORES: list[Callable[[], Core]] = [PythonCore]
TRACES = sorted((Path(__file__).parent / "traces").glob("*.json"))


class Thing:
    pass


class Threads:
    """Runs functions in named threads, one at a time."""

    def __init__(self) -> None:
        self.inboxes: dict[str, queue.SimpleQueue[Callable[[], None] | None]] = {}
        self.done: queue.SimpleQueue[BaseException | None] = queue.SimpleQueue()

    def run(self, name: str, action: Callable[[], None]) -> None:
        if name not in self.inboxes:
            self.inboxes[name] = queue.SimpleQueue()
            threading.Thread(target=self._work, args=(self.inboxes[name],)).start()
        self.inboxes[name].put(action)
        if error := self.done.get(timeout=10):
            raise error

    def _work(self, inbox: queue.SimpleQueue[Callable[[], None] | None]) -> None:
        while action := inbox.get():
            try:
                action()
            except BaseException as error:
                self.done.put(error)
            else:
                self.done.put(None)

    def stop(self) -> None:
        for inbox in self.inboxes.values():
            inbox.put(None)


def replay(core: Core, trace: dict[str, Any]) -> list[list[int]]:
    kind = SequenceKind.READ_MODIFY_WRITE
    core.register(
        {
            int(write): SequenceInfo(kind, frozenset(reads))
            for write, reads in trace["sequences"].items()
        }
    )
    things: dict[str, Thing] = {}
    channels: dict[str, Any] = {}
    threads = Threads()

    def perform(action: str, *details: Any) -> None:
        if action == "end_test":
            core.end_test()
        elif action in ("read", "write"):
            place, site = details
            name, _, key = place.partition(".")
            thing = things.setdefault(name, Thing())
            (core.on_read if action == "read" else core.on_write)(thing, key, site)
        else:
            name = details[0]
            if name not in channels:
                channels[name] = core.new_channel()
            getattr(core, f"on_{action}")(channels[name])

    try:
        for thread, *step in trace["steps"]:
            threads.run(thread, partial(perform, *step))
    finally:
        threads.stop()
    # Both threads can notice the same race, so repeats don't count.
    found = {(r.read, r.write, r.other) for r in core.take_races()}
    return [list(race) for race in sorted(found)]


@pytest.mark.parametrize("create", CORES)
@pytest.mark.parametrize("path", TRACES, ids=lambda path: path.stem)
def test_trace(path: Path, create: Callable[[], Core]) -> None:
    trace = json.loads(path.read_text())
    assert replay(create(), trace) == trace["races"]


def test_there_are_traces() -> None:
    assert len(TRACES) >= 8


def test_events_from_a_finalizer_inside_the_core_are_ignored() -> None:
    core = PythonCore()

    class Nosy:
        def __hash__(self) -> int:
            core.on_write(thing, "n", 2)
            return 1

    thing = Thing()
    core.on_write(thing, Nosy(), 1)
    assert core.take_races() == []

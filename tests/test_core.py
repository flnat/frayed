"""Every core has to give the verdicts in `traces/`.

A trace is a list of steps, `[thread, action, ...]`, run one after the other. Reads and
writes name a location ("object.key") and a site. A sequence is listed by the site it
ends at, with its possible starts: a list for read-modify-write, or start and kind.
"""

import json
import queue
import subprocess
import sys
import threading
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Any

import pytest

from frayed.core.events import ALL_ITEMS, Core, Effect, SequenceKind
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
    core.register(
        {
            int(end): {int(start): SequenceKind(kind) for start, kind in starts.items()}
            if isinstance(starts, dict)
            else dict.fromkeys(starts, SequenceKind.READ_MODIFY_WRITE)
            for end, starts in trace["sequences"].items()
        }
    )
    things: dict[str, Thing] = {}
    channels: dict[str, Any] = {}
    threads = Threads()

    def perform(action: str, *details: Any) -> None:
        if action == "end_test":
            core.end_test()
        elif action in ("read", "write", "remove", "clear"):
            place, site = details
            name, _, key = place.partition(".")
            thing = things.setdefault(name, Thing())
            if action == "read":
                core.on_read(thing, (key,), site)
            elif action == "clear":
                core.on_write(thing, ALL_ITEMS, site, Effect.REMOVE)
            else:
                effect = Effect.SET if action == "write" else Effect.REMOVE
                core.on_write(thing, (key,), site, effect)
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
    races = core.take_races()
    assert {race.split_lock for race in races} <= {trace.get("split_lock", False)}
    found = {(race.start, race.end, race.other) for race in races}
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


def test_dead_dicts_are_forgotten_during_a_test() -> None:
    core = PythonCore()
    core.register({2: {1: SequenceKind.CHECK_THEN_ACT}})
    kept: dict[str, Thing] = {}

    def work() -> None:
        core.on_read(kept, ("k",), 1)
        core.on_write(kept, ("k",), 2)
        for _ in range(20_000):
            cache = {"thing": Thing()}
            core.on_read(cache, ("k",), 1)
            core.on_write(cache, ("k",), 2)

    thread = threading.Thread(target=work)
    thread.start()
    thread.join()
    held = sum(len(shard.strong) + len(shard.owners) for shard in core._shards)
    assert held < 10_000
    # What is still in use is remembered.
    core.on_read(kept, ("k",), 1)
    assert len(core.take_races()) == 1


def test_nothing_is_kept_while_there_is_only_one_thread() -> None:
    # In a process of its own, because pytest-xdist has threads.
    code = """if True:
        from frayed.core.python import PythonCore
        core = PythonCore()
        for _ in range(100):
            core.on_write({}, ("k",), 1)
        assert not any(shard.owners or shard.strong for shard in core._shards)
    """
    subprocess.run([sys.executable, "-c", code], check=True)

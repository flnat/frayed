"""Every core has to give the verdicts in `traces/`.

A trace is a list of steps, `[thread, action, ...]`, run one after the other. Reads and
writes name a location and a site: "object.key" is an item, "object@name" an attribute.
A write is "write", "same" for one of the object that was read, "remove", "none" for one
of `None`, "empty" for one of an empty container, "false" for one of another value that
is false, or "clear".
A sequence is listed by the site it ends at, with its possible starts: a list for
read-modify-write, or start and kind.

A read or a write can name the call of the program it is part of, after its site. A read
that is not tracked, such as of a property, has only the site and that call:
`[thread, "untracked", site, call]`.

The other actions name a lock or a hand-off: `acquire`, `release`, `send` and `receive`.
A thread that was just started takes over from its starter with `start`, which is the
only one to tell who started it.

`given_back` names nothing: a thread tells of it where it is likely to hold nothing
that others wait for, and it orders nothing.

`worker` makes the thread a worker of a pool, with `"serial"` one that has no others,
`ready` follows its initializer. `begin` takes up a task, with the channel that it was
submitted through and a number for its work, and `end` ends it. `own` is the task
reaching what belongs to its worker.

`prepare` and `pass` are a hand-off in two parts. What a thread prepares for a channel
is what its next `pass` to that channel hands over.

A race is found by the step that completes it, and is named after the object and the key
of that step. Its kind is that of the sequence. `races` lists each with each step that
finds it, as `[start, end, other, step]`, with the steps counted from 1.

The locks listed as `unordered` only keep others out, as those of the standard library
do.
"""

import dis
import enum
import gc
import itertools
import json
import os
import queue
import random as random_module
import subprocess
import sys
import threading
import time
import typing
import warnings
import weakref
from _thread import _count
from collections import UserDict, deque
from collections.abc import Callable, Hashable, Iterator
from contextlib import contextmanager
from decimal import Decimal
from functools import partial
from pathlib import Path
from types import CodeType, FrameType
from typing import Any, Never, cast

import pytest

from frayed import collector, runtime
from frayed.core import python
from frayed.core.events import (
    ALL_ITEMS,
    Channel,
    Core,
    Effect,
    Key,
    Prepared,
    SequenceKind,
)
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


# The actions of a trace that write
WRITES = ("write", "same", "remove", "none", "empty", "false")


def location(place: str) -> tuple[str, Key]:
    """Split "object.key" or "object@name" into the object and the key."""
    if "@" in place:
        name, _, attribute = place.partition("@")
        return name, attribute
    name, _, item = place.partition(".")
    return name, (item,)


def replay(core: Core, trace: dict[str, Any]) -> list[list[int]]:
    sequences = {
        int(end): {int(start): SequenceKind(kind) for start, kind in starts.items()}
        if isinstance(starts, dict)
        else dict.fromkeys(starts, SequenceKind.READ_MODIFY_WRITE)
        for end, starts in trace["sequences"].items()
    }
    core.register(sequences)
    things: dict[str, Thing] = {}
    channels: dict[str, Any] = {}
    prepared: dict[tuple[int, str], Any] = {}
    unordered = trace.get("unordered", [])
    threads = Threads()

    def perform(action: str, *details: Any) -> None:
        if action == "end_test":
            core.end_test()
        elif action == "begin_test":
            core.begin_test()
        elif action == "untracked":
            core.on_untracked_read(*details)
        elif action == "given_back":
            core.on_given_back()
        elif action == "worker":
            core.on_worker_starts("serial" in details)
        elif action == "ready":
            core.on_worker_ready()
        elif action == "end":
            core.on_end_task()
        elif action == "own":
            core.on_reach_own()
        elif action in ("read", "clear", *WRITES):
            place, site, *call = details
            name, key = location(place)
            # A class of its own, because a race names the class of its object.
            thing = things.setdefault(name, type(name, (Thing,), {})())
            if action == "read":
                core.on_read(thing, key, site, *call)
            elif action == "clear":
                core.on_write(thing, ALL_ITEMS, site, Effect.REMOVE, *call)
            else:
                effect = Effect.SET if action == "write" else Effect(action)
                core.on_write(thing, key, site, effect, *call)
        else:
            name = details[0]
            if name not in channels:
                channels[name] = core.new_channel(orders=name not in unordered)
            if action == "start":
                core.on_receive(channels[name], start=True)
            elif action == "begin":
                core.on_begin_task(channels[name], details[1])
            elif action == "prepare":
                made = core.on_prepare(channels[name])
                prepared[threading.get_ident(), name] = made
            elif action == "pass":
                made = prepared.pop((threading.get_ident(), name))
                core.on_pass(channels[name], made)
            else:
                getattr(core, f"on_{action}")(channels[name])

    found = set[tuple[int, int, int, int]]()
    try:
        for number, (thread, action, *details) in enumerate(trace["steps"], 1):
            threads.run(thread, partial(perform, action, *details))
            for race in core.take_races():
                name, key = location(details[0])
                items = ALL_ITEMS if action == "clear" else key
                assert (race.owner, race.key) == (name, items)
                assert race.kind is sequences[race.end][race.start]
                assert race.split_lock == trace.get("split_lock", False)
                # A step can notice a race from both sides.
                found.add((race.start, race.end, race.other, number))
    finally:
        threads.stop()
    return [list(race) for race in sorted(found)]


@pytest.mark.parametrize("create", CORES)
@pytest.mark.parametrize("path", TRACES, ids=lambda path: path.stem)
def test_trace(path: Path, create: Callable[[], Core]) -> None:
    trace = json.loads(path.read_text())
    assert replay(create(), trace) == trace["races"]


def test_there_are_traces() -> None:
    assert len(TRACES) >= 8


# The rule for a value that another thread resets between a check and its use, once
# more, as slowly and as plainly as it can be said, to compare the core with.

# Which writes undo which finding
UNDOES = {
    SequenceKind.NOT_NONE_THEN_USE: {"none", "remove"},
    SequenceKind.TRUE_THEN_USE: {"none", "empty", "false", "remove"},
    SequenceKind.TRUE_THEN_DIVIDE: {"none", "false", "remove"},
}


def random_trace(random: random_module.Random) -> dict[str, Any]:
    """A trace of checks, uses and writes of attributes, under locks and hand-offs.

    Every write and every use has a site of its own, because a core keeps only the
    latest of each thread and site.
    """
    steps: list[list[Any]] = []
    sequences: dict[str, dict[str, str]] = {}
    checks: dict[tuple[str, str], list[int]] = {}
    holder: dict[str, str] = {}
    sites = itertools.count(1)
    for _ in range(random.randint(4, 24)):
        thread, place = random.choice("abc"), random.choice(["c@x", "c@x", "c@y"])
        action = random.choice(
            ["check", "check", "use", "use", "write", "write", "lock", "handoff"]
        )
        # Often a step is in a block of its own under a lock, so that locks split
        lock = random.choice("llm")
        locked = action in ("check", "use", "write") and lock not in holder
        locked = locked and random.random() < 0.7
        inside: list[list[Any]] = []
        if action == "check":
            site = next(sites)
            checks.setdefault((thread, place), []).append(site)
            inside = [[thread, "read", place, site]]
        elif action == "use" and checks.get((thread, place)):
            found = checks[thread, place]
            site = next(sites)
            sequences[str(site)] = {
                str(start): random.choice(list(UNDOES)).value
                for start in random.sample(found, random.randint(1, len(found)))
            }
            inside = [[thread, "read", place, site]]
        elif action == "write":
            effect = random.choice(WRITES)
            inside = [[thread, effect, place, next(sites)]]
        elif action == "lock":
            if lock not in holder:
                holder[lock] = thread
                steps.append([thread, "acquire", lock])
            elif holder[lock] == thread:
                del holder[lock]
                steps.append([thread, "release", lock])
        elif action == "handoff":
            steps.append([thread, random.choice(["send", "receive"]), "q"])
        if locked and inside:
            inside = [[thread, "acquire", lock], *inside, [thread, "release", lock]]
        steps += inside
    return {"sequences": sequences, "steps": steps}


def by_the_rule(trace: dict[str, Any]) -> list[tuple[int, int, int, int, bool]]:
    """The races of `trace` as AD-1 and AD-2 define them: start, end, other, the step
    that completes it, and whether it splits a lock.

    What a step knows is the set of the steps that happened before it.
    """
    full: dict[str, set[int]] = {name: set() for name in "abc"}
    handed: dict[str, set[int]] = {name: set() for name in "abc"}
    locks: dict[str, set[int]] = {}
    sent, sent_by_hand = set[int](), set[int]()
    held: dict[str, dict[str, int]] = {name: {} for name in "abc"}
    # By step: what it knows both ways, and which acquisition of each lock it holds
    known: dict[int, tuple[set[int], set[int], dict[str, int]]] = {}
    steps: list[list[Any]] = trace["steps"]
    for number, (thread, action, *details) in enumerate(steps, 1):
        if action == "acquire":
            full[thread] |= locks.get(details[0], set())
            held[thread][details[0]] = number
        elif action == "release":
            locks.setdefault(details[0], set()).update(full[thread])
            del held[thread][details[0]]
        elif action == "send":
            sent |= full[thread]
            sent_by_hand |= handed[thread]
        elif action == "receive":
            full[thread] |= sent
            handed[thread] |= sent_by_hand
        else:
            full[thread].add(number)
            handed[thread].add(number)
            known[number] = (set(full[thread]), set(handed[thread]), dict(held[thread]))
    found = []
    for end, (thread, action, *details) in enumerate(steps, 1):
        if action != "read" or str(details[1]) not in trace["sequences"]:
            continue
        place, end_site = details
        starts = trace["sequences"][str(end_site)]
        # A write of its own settles what a thread had found before.
        start = None
        for number, step in enumerate(steps[: end - 1], 1):
            if step[0] != thread or step[2:3] != [place]:
                continue
            if step[1] != "read":
                start = None
            elif str(step[3]) in starts:
                start = number
        if start is None:
            continue
        start_site = steps[start - 1][3]
        kind = SequenceKind(starts[str(start_site)])
        before, before_by_hand, before_held = known[start]
        _, _, after_held = known[end]
        shared = [lock for lock in before_held if lock in after_held]
        for write, (other, effect, *at) in enumerate(steps, 1):
            if other == thread or effect not in UNDOES[kind] or at[0] != place:
                continue
            after, after_by_hand, write_held = known[write]
            split = any(lock in write_held for lock in shared) and all(
                before_held[lock] != after_held[lock] for lock in shared
            )
            unordered = write not in before and end not in after
            if unordered or (
                split and write not in before_by_hand and end not in after_by_hand
            ):
                found.append((start_site, end_site, at[1], max(end, write), split))
    return sorted(found)


def by_the_core(core: Core, trace: dict[str, Any]) -> list[tuple[int, ...]]:
    core.register(
        {
            int(end): {int(start): SequenceKind(kind) for start, kind in starts.items()}
            for end, starts in trace["sequences"].items()
        }
    )
    thing = Thing()
    channels: dict[str, Any] = {name: core.new_channel() for name in ("l", "m", "q")}
    threads = Threads()

    def perform(action: str, *details: Any) -> None:
        if action == "read":
            core.on_read(thing, details[0].partition("@")[2], details[1])
        elif action in WRITES:
            key = details[0].partition("@")[2]
            effect = Effect.SET if action == "write" else Effect(action)
            core.on_write(thing, key, details[1], effect)
        else:
            getattr(core, f"on_{action}")(channels[details[0]])

    found = []
    try:
        for number, (thread, action, *details) in enumerate(trace["steps"], 1):
            threads.run(thread, partial(perform, action, *details))
            found += [
                (race.start, race.end, race.other, number, race.split_lock)
                for race in core.take_races()
            ]
    finally:
        threads.stop()
    return sorted(set(found))


@pytest.mark.parametrize("create", CORES)
def test_a_core_follows_the_rule_for_a_reset_value(create: Callable[[], Core]) -> None:
    random = random_module.Random(17)
    found = split = 0
    for number in range(5000):
        trace = random_trace(random)
        expected = by_the_rule(trace)
        found += len(expected)
        split += sum(race[4] for race in expected)
        assert by_the_core(create(), trace) == expected, (number, trace)
    # Enough of the traces have a race, and some of those split a lock.
    assert found > 1000
    assert split > 100


class Nosy:
    """A key that does something while the core looks it up, as a finalizer or a
    signal handler does that runs while its thread is in there.
    """

    def __init__(self, action: Callable[[], None]) -> None:
        self.action = action

    def __hash__(self) -> int:
        self.action()
        return 1


def test_hand_overs_that_nobody_receives_do_not_pile_up() -> None:
    core = PythonCore()
    channel = core.new_channel()
    threads = Threads()
    prepared: dict[str, Prepared] = {}

    def prepare(name: str) -> None:
        prepared[name] = core.on_prepare(channel)

    def hand_over(name: str) -> None:
        core.on_pass(channel, prepared[name])

    try:
        for _ in range(100):
            for name in ("a", "b"):
                threads.run(name, partial(prepare, name))
            for name in ("a", "b"):  # `b` is overtaken, and can't be put behind `a`
                threads.run(name, partial(hand_over, name))
        assert len(channel.passed) <= 1
    finally:
        threads.stop()


def test_events_from_a_finalizer_inside_the_core_are_ignored() -> None:
    core = PythonCore()
    core.register({2: {1: SequenceKind.READ_MODIFY_WRITE}})
    thing, other = Thing(), Thing()
    threads = Threads()
    try:
        # A read from in there starts no sequence.
        read = Nosy(partial(core.on_read, thing, "n", 1))
        threads.run("a", partial(core.on_write, other, read, 4))
        threads.run("b", partial(core.on_write, thing, "n", 3))
        threads.run("a", partial(core.on_write, thing, "n", 2))
        assert core.take_races() == []
        # A write from in there interrupts none.
        write = Nosy(partial(core.on_write, thing, "m", 3))
        threads.run("b", partial(core.on_read, thing, "m", 1))
        threads.run("a", partial(core.on_write, other, write, 4))
        threads.run("b", partial(core.on_write, thing, "m", 2))
        assert core.take_races() == []
    finally:
        threads.stop()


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


@pytest.mark.parametrize("depth", [0, 1])
def test_a_lock_that_could_not_be_taken_does_not_count_as_held(
    depth: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    core = PythonCore()
    lock = core.new_channel()
    for _ in range(depth):  # an `RLock` that the thread has already
        core.on_acquire(lock)
    core.on_send(lock)  # so that there is something to learn

    def too_deep(*args: object) -> None:
        raise RecursionError

    with monkeypatch.context() as patch:
        patch.setattr(python, "_learn", too_deep)
        with pytest.raises(RecursionError):
            core.on_acquire(lock)
    thread = core._thread(core._test)
    assert (lock in thread.held, lock.holder is thread.id) == (depth > 0, depth > 0)
    for _ in range(depth):
        core.on_release(lock)
    assert not thread.held
    assert lock.holder is None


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


def test_a_turn_runs_no_more_of_the_core_for_each_thread_that_had_one() -> None:
    # Threads that take turns on one lock each leave entries at what they share there,
    # and every clock has a step of each. Going through them in Python takes so long
    # under the program's lock that the others pile up behind it.
    def instructions(before: int) -> int:
        core = PythonCore()
        core.register({2: {1: SequenceKind.READ_MODIFY_WRITE}})
        lock, thing = core.new_channel(), Thing()
        run = 0

        def turn() -> None:
            core.on_acquire(lock)
            increment(core, thing)
            core.on_release(lock)

        def count(frame: FrameType, event: str, arg: object) -> Any:
            nonlocal run
            if frame.f_code.co_filename != python.__file__:
                return None
            frame.f_trace_opcodes = True
            run += event == "opcode"
            return count

        def work() -> None:
            turn()
            done.release()
            leave.wait()

        done, leave = threading.Semaphore(0), threading.Event()
        # They stay, so that none ends while the instructions are counted.
        workers = [threading.Thread(target=work) for _ in range(before)]
        try:
            for worker in workers:
                worker.start()
                assert done.acquire(timeout=10)
            turn()  # what a thread does only the first time is done now
            # `_Thread.__del__` is code of the core too, and a collection can run it.
            gc.collect()
            gc.disable()
            previous = sys.gettrace()
            sys.settrace(count)
            try:
                turn()
            finally:
                sys.settrace(previous)
                gc.enable()
        finally:
            leave.set()
            for worker in workers:
                worker.join()
        assert not core.take_races()
        return run

    # Above `python.CROWD`, up to which clocks are merged one by one
    assert instructions(python.CROWD + 32) == instructions(python.CROWD + 2) > 0


def test_nothing_is_asked_where_there_is_nothing_to_compare_with(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    core = PythonCore()
    core.register(
        {
            2: {1: SequenceKind.READ_MODIFY_WRITE},
            6: {5: SequenceKind.CHECK_THEN_USE},
        }
    )
    shared, settings, lock = Thing(), Thing(), core.new_channel()

    def work() -> None:
        # Written by all, but no sequence ends there
        core.on_acquire(lock)
        for key in ("n", ("a",), ("b",)):
            core.on_write(shared, key, 3)
        core.on_write(shared, ALL_ITEMS, 4, Effect.REMOVE)
        core.on_release(lock)
        # Checked and used by all, but never written
        core.on_read(settings, "n", 5)
        core.on_read(settings, "n", 6)
        # Only this thread has it, once with a lock for something else in between.
        own = Thing()
        increment(core, own)
        core.on_acquire(lock)
        increment(core, own)
        core.on_read(own, "n", 1)
        core.on_release(lock)
        core.on_write(own, "n", 2)

    def asked(*args: object) -> Never:
        raise AssertionError

    monkeypatch.setattr(python, "_all_before", asked)
    monkeypatch.setattr(python._Sequence, "find_locks", asked)
    with another_thread():
        threads = Threads()
        try:
            for name in ("a", "b", "c", "a"):
                threads.run(name, work)
        finally:
            threads.stop()
    assert not core.take_races()


def test_large_clocks_merge_to_the_later_step_of_each_thread() -> None:
    # Above `python.CROWD`, it is asked first whether one clock has all of the other.
    threads = [object() for _ in range(python.CROWD + 2)]
    first = dict.fromkeys(threads, 2)
    later = dict.fromkeys(threads, 3)
    for second in (
        later,
        {**later, object(): 1},
        {**later, threads[-1]: 1},
        dict.fromkeys(threads[:-1], 3),
    ):
        steps = {**first, **second}
        expected = {one: max(first.get(one, 0), second.get(one, 0)) for one in steps}
        assert python._merge(first, second) == expected
    assert first == dict.fromkeys(threads, 2)


def in_time(function: Callable[[], None]) -> None:
    """Call a function of this module in a process of its own, so that a hang fails."""
    name = function.__name__
    code = f"from tests.test_core import {name}; {name}()"
    root = Path(__file__).parent.parent
    subprocess.run([sys.executable, "-c", code], cwd=root, check=True, timeout=120)


def interrupt(
    action: Callable[[], None],
    point: int,
    interruption: Callable[[], None],
    at_checks: bool = False,
) -> bool:
    """Run `action`, and `interruption` before the `point`-th instruction of the core.

    With `at_checks`, count only the places where CPython runs signal handlers and
    garbage collections: after a call, on entry to a function, and as a loop goes back.
    What is raised then comes from that jump, so it is counted itself: on 3.14 a jump
    can lie outside the handlers around it. Returns whether `action` got to the
    `point`-th.
    """
    count = 0
    previous: dict[FrameType, str] = {}
    tables: dict[CodeType, dict[int, str]] = {}

    def trace(frame: FrameType, event: str, arg: object) -> Any:
        nonlocal count
        if frame.f_code.co_filename != python.__file__:
            return None
        frame.f_trace_opcodes = True
        if event == "opcode":
            if frame.f_code not in tables:
                instructions = dis.get_instructions(frame.f_code)
                tables[frame.f_code] = {i.offset: i.opname for i in instructions}
            before = previous.get(frame, "RESUME")
            here = previous[frame] = tables[frame.f_code].get(frame.f_lasti, "")
            checks = before.startswith(("CALL", "RESUME")) or here.startswith(
                "JUMP_BACKWARD"
            )
            if checks or not at_checks:
                count += 1
                if count == point:
                    interruption()
        return trace

    sys.settrace(trace)
    try:
        action()
    finally:
        sys.settrace(None)
    return count >= point


@contextmanager
def another_thread() -> Iterator[None]:
    """Keep a second thread around, so that accesses are recorded."""
    done = threading.Event()
    thread = threading.Thread(target=done.wait)
    thread.start()
    try:
        yield
    finally:
        done.set()
        thread.join()


def in_thread(action: Callable[[], None]) -> None:
    thread = threading.Thread(target=action)
    thread.start()
    thread.join()


def increment(core: Core, thing: object) -> None:
    core.on_read(thing, "n", 1)
    core.on_write(thing, "n", 2)


def few_shards() -> None:
    """For a sweep over `end_test`, which repeats the same instructions for each shard.

    With all of them, thousands of points make a test too slow for a busy machine. Call
    it only in a process of its own.
    """
    python.SHARDS = 4


class Stop(BaseException):
    """Like `KeyboardInterrupt`, or the failure of pytest-timeout."""


def raise_at(point: int) -> bool:
    def stop() -> None:
        raise Stop

    core = PythonCore()
    core.register({2: {1: SequenceKind.READ_MODIFY_WRITE}})
    lock, channel, thing = core.new_channel(), core.new_channel(), Thing()
    raced = Thing()
    in_thread(partial(core.on_write, raced, "n", 3))

    def events() -> None:
        core.on_acquire(lock)
        increment(core, thing)
        core.on_release(lock)
        core.on_send(channel)
        core.on_receive(channel)
        for _ in range(3):  # enough to clean up what is kept, and what has died
            increment(core, {})
            increment(core, Thing())
        increment(core, raced)  # a race to report
        core.take_races()
        core.end_test()

    ignored: list[type[BaseException]] = []
    sys.unraisablehook = lambda unraisable: ignored.append(unraisable.exc_type)
    try:
        reached = interrupt(events, point, stop, at_checks=True)
    except Stop:
        reached = True
    gc.collect()  # the traceback keeps what the cut short event made
    # That is let go of without an error of its own. The exception itself is ignored if
    # it is raised in a finalizer.
    assert set(ignored) <= {Stop}, (point, ignored)
    sys.unraisablehook = sys.__unraisablehook__
    # Other threads can go on, and this one is still tracked.
    fresh = Thing()
    increment(core, fresh)
    in_thread(partial(increment, core, fresh))
    in_thread(partial(core.on_acquire, lock))
    assert core.take_races(), point
    return reached


def raise_at_every_point() -> None:
    few_shards()
    python.CLEANUP_SIZE = 2  # so that a few objects make it clean up
    with another_thread():
        for point in itertools.count(1):
            if not raise_at(point):
                return


def test_an_exception_can_interrupt_the_core_anywhere() -> None:
    in_time(raise_at_every_point)


def test_a_write_counts_although_its_event_is_cut_short(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    core = PythonCore()
    core.register({2: {1: SequenceKind.READ_MODIFY_WRITE}})
    thing = Thing()

    def too_deep(*args: object) -> Never:
        raise RecursionError

    with another_thread():
        core.on_read(thing, "n", 1)
        with monkeypatch.context() as patch:
            patch.setattr(python, "_splits", too_deep)
            with pytest.raises(RecursionError):
                core.on_write(thing, "n", 2)
        in_thread(partial(increment, core, thing))
    assert core.take_races()


def cut_a_split_lock_short(point: int, compare: str) -> bool:
    core = PythonCore()
    core.register(
        {
            2: {1: SequenceKind.READ_MODIFY_WRITE},
            4: {3: SequenceKind.READ_MODIFY_WRITE},
        }
    )
    lock, before, thing = core.new_channel(), core.new_channel(), Thing()
    left = dict[str, bool]()
    reached = False

    def stop() -> None:
        raise Stop

    def turn() -> None:
        core.on_receive(before)
        core.on_acquire(lock)
        increment(core, thing)
        core.on_release(lock)
        core.on_send(before)

    def split() -> None:
        nonlocal reached
        core.on_receive(before)
        core.on_acquire(lock)
        core.on_read(thing, "n", 1)
        core.on_release(lock)
        core.on_acquire(lock)
        write = partial(core.on_write, thing, "n", 2)
        try:
            reached = interrupt(write, point, stop, at_checks=True)
        except Stop:
            reached = True
        core.on_release(lock)
        me = core._thread(core._test).me
        entry = core._test.shard(id(thing)).owners[id(thing)]
        location = entry.locations["n"]
        left["sequence"] = (me, 2) in location.sequences
        left["write"] = (me, 2) in location.writes

    def write_under_the_lock() -> None:
        core.on_receive(before)
        core.on_acquire(lock)
        core.on_write(thing, "n", 5)
        core.on_release(lock)

    def update() -> None:
        core.on_receive(before)
        core.on_read(thing, "n", 3)
        core.on_write(thing, "n", 4)

    in_thread(turn)
    in_thread(turn)
    in_thread(split)
    core.take_races()
    # Only one of these, as what it does would be compared with the other.
    in_thread(write_under_the_lock if compare == "sequence" else update)
    race = (2, 5) if compare == "sequence" else (4, 2)
    found = race in [(race.end, race.other) for race in core.take_races()]
    assert found == left[compare], point
    return reached


def cut_a_split_lock_short_at_every_point() -> None:
    with another_thread():
        for compare in ("sequence", "write"):
            point = 1
            while cut_a_split_lock_short(point, compare):
                point += 1


def test_what_an_event_that_was_cut_short_has_left_is_compared() -> None:
    in_time(cut_a_split_lock_short_at_every_point)


def handle_while_a_test_ends(point: int) -> bool:
    core = PythonCore()
    core.register({2: {1: SequenceKind.READ_MODIFY_WRITE}})
    things = [Thing() for _ in range(32)]

    def handler() -> None:
        for thing in things:
            increment(core, thing)

    def end() -> None:
        core.take_races()
        core.end_test()

    handler()
    return interrupt(end, point, handler)


def handle_at_every_point_of_ending_a_test() -> None:
    few_shards()
    with another_thread():
        for point in itertools.count(1):
            if not handle_while_a_test_ends(point):
                return


def test_a_handler_can_use_tracked_objects_while_a_test_ends() -> None:
    in_time(handle_at_every_point_of_ending_a_test)


def locked_increments(core: Core, lock: Any, things: list[Thing]) -> None:
    for thing in things:
        core.on_acquire(lock)
        increment(core, thing)
        core.on_release(lock)


def update_at_every_point_of_ending_a_test() -> None:
    few_shards()
    with another_thread():
        for point in itertools.count(1):
            core = PythonCore()
            core.register({2: {1: SequenceKind.READ_MODIFY_WRITE}})
            things = [Thing() for _ in range(8)]
            work = partial(locked_increments, core, core.new_channel(), things)
            in_thread(work)
            reached = interrupt(core.end_test, point, partial(in_thread, work))
            # Every thread held the lock, before and after the end of the test.
            assert core.take_races() == [], point
            if not reached:
                return


def test_a_thread_that_outlives_a_test_meets_nothing_of_it() -> None:
    in_time(update_at_every_point_of_ending_a_test)


def end_a_test_during_a_hand_off(point: int) -> bool:
    core = PythonCore()
    core.register({2: {1: SequenceKind.READ_MODIFY_WRITE}})
    channel, thing = core.new_channel(), Thing()

    def hand_over() -> None:
        increment(core, thing)
        core.on_send(channel)

    def next_test() -> None:
        core.end_test()
        in_thread(hand_over)

    reached = interrupt(partial(core.on_send, channel), point, next_test)
    if reached:
        # The hand-off of the next test survives the late one.
        core.on_receive(channel)
        increment(core, thing)
        assert core.take_races() == [], point
    return reached


def end_a_test_at_every_point_of_a_hand_off() -> None:
    with another_thread():
        for point in itertools.count(1):
            if not end_a_test_during_a_hand_off(point):
                return


def test_a_test_can_end_at_any_point_of_a_hand_off() -> None:
    in_time(end_a_test_at_every_point_of_a_hand_off)


def give_back(core: Core, how: str, channel: Any) -> None:
    """What a finalizer does that returns a connection to its pool."""
    if how == "hand-off":
        core.on_send(channel)
    else:
        core.on_acquire(channel)
        core.on_release(channel)


def finalize_inside_an_event(how: str, point: int) -> bool:
    core = PythonCore()
    core.register({2: {1: SequenceKind.READ_MODIFY_WRITE}})
    channel, connection = core.new_channel(), Thing()
    reached = False

    def use() -> None:
        nonlocal reached
        increment(core, connection)
        event = partial(core.on_write, Thing(), "n", 3)
        reached = interrupt(event, point, partial(give_back, core, how, channel))

    def take() -> None:
        if how == "hand-off":
            core.on_receive(channel)
        else:
            core.on_acquire(channel)
        increment(core, connection)

    in_thread(use)
    if reached:
        in_thread(take)
        assert core.take_races() == [], (how, point)
    return reached


def finalize_at_every_point_of_an_event() -> None:
    with another_thread():
        for how in ("hand-off", "release"):
            for point in itertools.count(1):
                if not finalize_inside_an_event(how, point):
                    break


def test_what_a_finalizer_gives_back_inside_the_core_is_handed_over() -> None:
    in_time(finalize_at_every_point_of_an_event)


def test_a_race_that_is_not_yet_taken_outlives_its_test() -> None:
    core = PythonCore()
    core.register({2: {1: SequenceKind.READ_MODIFY_WRITE}})
    thing = Thing()

    with another_thread():
        core.on_read(thing, "n", 1)
        in_thread(partial(increment, core, thing))
        core.on_write(thing, "n", 2)
        core.end_test()
    # Either can come between the other's two, and both say the same, so it is one.
    assert len(core.take_races()) == 1
    assert core.take_races() == []


def end_a_test_during_an_access(point: int) -> bool:
    core = PythonCore()
    core.register({2: {1: SequenceKind.READ_MODIFY_WRITE}})
    thing = Thing()

    def end() -> None:
        core.take_races()  # as at the end of every test
        core.end_test()

    in_thread(partial(increment, core, thing))
    core.on_read(thing, "n", 1)
    reached = interrupt(partial(core.on_write, thing, "n", 2), point, end)
    if reached:
        # What is found once a test has ended is not told to the next one.
        assert core.take_races() == [], point
    return reached


def end_a_test_at_every_point_of_an_access() -> None:
    with another_thread():
        for point in itertools.count(1):
            if not end_a_test_during_an_access(point):
                return


def test_a_race_of_an_ended_test_is_not_reported_later() -> None:
    in_time(end_a_test_at_every_point_of_an_access)


def receive_inside_an_event(point: int, thread: str, how: str) -> bool:
    core = PythonCore()
    core.register({2: {1: SequenceKind.READ_MODIFY_WRITE}})
    first, second, thing = core.new_channel(), core.new_channel(), Thing()

    def send(channel: Any, owner: object) -> None:
        increment(core, owner)
        core.on_send(channel)

    def update_under_a_lock() -> None:
        core.on_acquire(second)
        increment(core, thing)
        core.on_release(second)

    def acquire() -> None:
        core.on_acquire(second)
        core.on_release(second)

    if thread != "new":
        core.on_read(Thing(), "n", 1)  # this thread has been around
    if thread == "ended":
        in_thread(core.end_test)  # so its next event starts over
    else:
        in_thread(partial(send, first, Thing()))
    finalizer: Callable[[], None]
    if how == "receive":
        in_thread(partial(send, second, thing))
        finalizer = partial(core.on_receive, second)
    else:
        in_thread(update_under_a_lock)
        finalizer = acquire
    event = partial(core.on_receive, first)
    reached = interrupt(event, point, finalizer, at_checks=True)
    if reached:
        increment(core, thing)
        assert core.take_races() == [], (point, thread, how)
    return reached


def receive_at_every_point_of_an_event() -> None:
    with another_thread():
        for thread, how in itertools.product(
            ("new", "running", "ended"), ("receive", "acquire")
        ):
            for point in itertools.count(1):
                if not receive_inside_an_event(point, thread, how):
                    break


def test_what_a_finalizer_learns_inside_the_core_is_kept() -> None:
    in_time(receive_at_every_point_of_an_event)


class Noisy:
    """Has a finalizer and no weak references, so that frayed keeps it alive."""

    __slots__ = ("freed",)

    def __init__(self, freed: list[int]) -> None:
        self.freed = freed

    def __del__(self) -> None:
        self.freed.append(1)


# A look at a value and the use of it, and the two steps of a lost update
LOOK_AND_UPDATE = {
    2: {1: SequenceKind.NOT_NONE_THEN_USE},
    4: {3: SequenceKind.READ_MODIFY_WRITE},
}


def test_a_later_write_of_the_same_line_hides_no_reset() -> None:
    core = PythonCore()
    core.register(LOOK_AND_UPDATE)
    thing = Noisy([])

    def reset_twice() -> None:
        core.on_write(thing, "n", 5, Effect.NONE)
        core.on_write(thing, "n", 5, Effect.SET)  # the second takes nothing away

    with another_thread():
        core.on_read(thing, "n", 1)
        in_thread(reset_twice)
        core.on_read(thing, "n", 2)
    assert len(core.take_races()) == 1


def test_a_thread_that_only_exists_leaves_looks_out() -> None:
    core = PythonCore()
    core.register(LOOK_AND_UPDATE)
    with another_thread():
        assert core.leaves_out(1)  # as in each worker of pytest-xdist


def test_what_plugins_do_with_their_threads_leaves_looks_out() -> None:
    """In a worker of pytest-xdist, one thread receives what to run next, at any time,
    and the main thread takes it from there between two tests.
    """
    core = PythonCore()
    core.register(LOOK_AND_UPDATE)
    lock, queue = core.new_channel(), core.new_channel()

    def receive_the_next_test() -> None:
        core.on_acquire(lock)
        core.on_send(queue)
        core.on_pass(queue, core.on_prepare(queue))
        core.on_receive(queue)
        core.on_release(lock)

    with another_thread():
        core.on_send(queue)
        core.begin_test()
        assert core.leaves_out(1)
        in_thread(receive_the_next_test)
        assert core.leaves_out(1)
        core.end_test()
        in_thread(partial(core.on_write, Noisy([]), "n", 5))
        core.begin_test()
        assert core.leaves_out(1)


def test_a_thread_that_the_test_starts_makes_looks_count() -> None:
    core = PythonCore()
    core.register(LOOK_AND_UPDATE)
    core.begin_test()
    in_thread(partial(core.on_receive, core.new_channel(), start=True))
    assert not core.leaves_out(1)


def test_a_test_can_run_in_any_thread() -> None:
    core = PythonCore()
    core.register(LOOK_AND_UPDATE)
    left_out = list[bool]()

    def run() -> None:
        core.begin_test()
        core.on_write(Noisy([]), "n", 5)
        left_out.append(core.leaves_out(1))

    in_thread(run)
    assert left_out == [True]


def test_a_thread_that_only_looks_makes_looks_count() -> None:
    core = PythonCore()
    core.register(LOOK_AND_UPDATE)
    left_out = list[bool]()
    in_thread(lambda: left_out.append(core.leaves_out(1)))
    assert left_out == [False]
    assert not core.leaves_out(1)


@pytest.mark.parametrize("access", [PythonCore.on_read, PythonCore.on_write])
def test_a_thread_that_did_something_and_ended_makes_looks_count(
    access: Callable[[PythonCore, object, str, int], None],
) -> None:
    core = PythonCore()
    core.register(LOOK_AND_UPDATE)
    in_thread(partial(access, core, Noisy([]), "n", 5))
    assert not core.leaves_out(1)


@pytest.mark.parametrize("hand_over", [PythonCore.on_send, PythonCore.on_prepare])
def test_a_hand_over_to_a_thread_that_is_there_makes_looks_count(
    monkeypatch: pytest.MonkeyPatch,
    hand_over: Callable[[PythonCore, Channel], object],
) -> None:
    core = PythonCore()
    core.register(LOOK_AND_UPDATE)
    with monkeypatch.context() as alone:  # a worker of pytest-xdist never is
        alone.setattr(python, "_count", lambda: 0)
        hand_over(core, core.new_channel())
    assert core.leaves_out(1)  # there was no one to take it
    with another_thread():
        hand_over(core, core.new_channel())
        assert not core.leaves_out(1)


@pytest.mark.parametrize("limit", ["MAX_LOOKED", "MAX_LOOKED_BYTES"])
def test_what_is_only_looked_at_has_a_room_of_its_own(
    monkeypatch: pytest.MonkeyPatch, limit: str
) -> None:
    monkeypatch.setattr(python, limit, 1)
    # Each new object, and each that was kept before, is looked at right away.
    monkeypatch.setattr(python, "CLEANUP_SIZE", 1)
    monkeypatch.setattr(python, "AGED", 1)
    core = PythonCore()
    core.register(LOOK_AND_UPDATE)
    freed = list[int]()
    with another_thread():
        # The number counts the first at once, the size once the program has dropped it.
        for _ in range(2 if limit == "MAX_LOOKED" else 3):
            core.on_read(Noisy(freed), "n", 1)
        assert core.reached_a_limit()
        thing = Noisy(freed)  # written, so it takes other room
        core.on_read(thing, "n", 3)
        in_thread(partial(core.on_write, thing, "n", 5))
        core.on_write(thing, "n", 4)
    assert core.take_races()


@pytest.mark.parametrize("uses", [[], [2]], ids=["written", "used, then written"])
def test_what_is_written_too_gives_its_place_to_another_look(
    monkeypatch: pytest.MonkeyPatch, uses: list[int]
) -> None:
    monkeypatch.setattr(python, "MAX_LOOKED", 1)
    core = PythonCore()
    core.register(LOOK_AND_UPDATE)
    freed = list[int]()
    written, other = Noisy(freed), Noisy(freed)
    with another_thread():
        for site in [1, *uses]:
            core.on_read(written, "n", site)
        core.on_write(written, "n", 5)
        core.on_read(other, "n", 1)
    assert not core.reached_a_limit()


def test_plain_data_that_is_dropped_gives_its_place_to_another_look(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(python, "MAX_LOOKED", 2)
    monkeypatch.setattr(python, "CLEANUP_SIZE", 1)
    monkeypatch.setattr(python, "AGED", 1)
    core = PythonCore()
    core.register(LOOK_AND_UPDATE)
    with another_thread():
        for _ in range(10):
            core.on_read({}, ("n",), 1)
    assert not core.reached_a_limit()


def test_a_place_for_a_look_that_an_ended_test_took_is_not_given_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(python, "_FREE_THREADED", True)  # each thread lets go itself
    monkeypatch.setattr(python, "MAX_LOOKED", 1)
    monkeypatch.setattr(python, "CLEANUP_SIZE", 1)
    core = PythonCore()
    core.register(LOOK_AND_UPDATE)
    looked, ended = threading.Event(), threading.Event()

    def look_and_stay() -> None:
        core.on_read({}, ("n",), 1)  # plain data, which is let go of when found
        looked.set()
        ended.wait()

    with another_thread():
        thread = threading.Thread(target=look_and_stay)
        thread.start()
        assert looked.wait(10)
        core.end_test()
        ended.set()
        thread.join()
        deadline = time.monotonic() + 10
        while not core._ended:  # it can leave what it kept a moment after the join
            assert time.monotonic() < deadline
            time.sleep(0.001)
        first, second = dict[str, int](), dict[str, int]()
        # Takes the one place, and then looks at what the thread left behind
        core.on_read(first, ("n",), 1)
        assert not core._ended
        core.on_read(second, ("n",), 1)
    assert core.reached_a_limit()


def test_what_only_frayed_keeps_alive_is_freed_before_its_test_ends() -> None:
    core = PythonCore()
    freed = list[int]()

    with another_thread():
        for _ in range(4_500):
            core.on_write(Noisy(freed), (Noisy(freed),), 2)
        assert len(freed) > 4_000  # the objects in the keys still wait
        core.end_test()
    assert len(freed) == 9_000


def test_nothing_is_freed_early_while_a_lock_is_held() -> None:
    core = PythonCore()
    lock, freed = core.new_channel(), list[int]()

    with another_thread():
        core.on_acquire(lock)
        for _ in range(400):
            core.on_write(Noisy(freed), "n", 2)
        assert not freed
        core.on_release(lock)
        core.end_test()
    assert len(freed) == 400


def test_a_test_ends_though_threads_that_outlive_it_keep_adding_to_what_waits() -> None:
    core = PythonCore()
    freed = list[int]()

    class Feeding:
        """Its finalizer lets the next one wait, as such a thread would."""

        __slots__ = ()

        def __del__(self) -> None:
            freed.append(1)
            if len(freed) < 100:
                core._waiting.append(Feeding())

    with another_thread():
        core.on_write(Feeding(), "n", 2)
        core.end_test()
        assert len(freed) == 1  # only what waited when it started to free
        core.end_test()
        assert len(freed) == 2


def test_nothing_is_freed_while_the_ending_thread_holds_a_lock() -> None:
    core = PythonCore()
    lock, freed = core.new_channel(), list[int]()

    with another_thread():
        core.on_acquire(lock)
        core.on_write(Noisy(freed), "n", 2)
        core.end_test()
        assert not freed
        core.on_release(lock)
        core.end_test()
    assert freed


def test_what_waits_for_a_held_lock_does_not_hold_up_later_tests() -> None:
    core = PythonCore()
    lock, first, later = core.new_channel(), list[int](), list[int]()

    with another_thread():
        core.on_acquire(lock)  # never released in the test that takes it
        core.on_write(Noisy(first), "n", 2)
        core.end_test()
        core.on_write(Noisy(later), "n", 2)
        core.end_test()
        # What a finalizer of the first test needs may still be locked.
        assert later and not first
        core.on_release(lock)
        core.end_test()
        assert first


def test_a_lock_that_is_left_held_does_not_end_the_tracking_of_dicts() -> None:
    core = PythonCore()
    core.register({2: {1: SequenceKind.READ_MODIFY_WRITE}})
    lock, cache = core.new_channel(), dict[str, int]()

    with another_thread():
        core.on_acquire(lock)
        for _ in range(200):
            core.end_test()
        core.on_read(cache, ("n",), 1)
        in_thread(partial(core.on_write, cache, ("n",), 3))
        core.on_write(cache, ("n",), 2)
    assert len(core.take_races()) == 1


def leave_an_entry_behind(core: PythonCore, thing: object) -> None:
    """As an object does that had the address of `thing`, if its weak reference is
    cleared without being called back.
    """
    in_thread(partial(increment, core, thing))
    core.take_races()
    core._test.shard(id(thing)).owners[id(thing)].get = lambda: None


def meet_at_a_left_over_entry(point: int) -> bool:
    core = PythonCore()
    core.register({2: {1: SequenceKind.READ_MODIFY_WRITE}})
    thing = Thing()
    leave_an_entry_behind(core, thing)
    other = partial(in_thread, partial(increment, core, thing))
    core.on_read(thing, "n", 1)
    reached = interrupt(partial(core.on_write, thing, "n", 2), point, other)
    if reached:
        assert core.take_races(), point
    return reached


def meet_at_every_point_of_replacing_an_entry() -> None:
    with another_thread():
        for point in itertools.count(1):
            if not meet_at_a_left_over_entry(point):
                return


def test_two_threads_that_find_a_left_over_entry_find_their_race() -> None:
    in_time(meet_at_every_point_of_replacing_an_entry)


def test_a_left_over_entry_says_nothing_about_a_new_object() -> None:
    core = PythonCore()
    core.register({2: {1: SequenceKind.READ_MODIFY_WRITE}})
    thing = Thing()

    with another_thread():
        leave_an_entry_behind(core, thing)
        increment(core, thing)
    assert core.take_races() == []


def test_an_object_let_go_as_its_entry_is_made_ends_the_search_for_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    core = PythonCore()
    thing: dict[str, int] = {}  # without weak-reference support, so it is kept
    keep_alive, keep_back = core._keep_alive, python._keep_back
    searched = list[int]()

    def and_let_go(test: Any, owner: object) -> Any:
        strong = keep_alive(test, owner)
        # As the thread that keeps it does, if the test ends during this event
        assert strong is not None
        strong.let_go()
        return strong

    def counted(waiting: Any, items: Any) -> None:
        searched.append(1)
        assert len(searched) < 10, "the search for an entry does not end"
        keep_back(waiting, items)

    monkeypatch.setattr(core, "_keep_alive", and_let_go)
    monkeypatch.setattr(python, "_keep_back", counted)
    with another_thread():
        core.on_write(thing, "n", 2)
    assert core.take_races() == []


def test_closing_the_core_frees_what_still_waits() -> None:
    core = PythonCore()
    freed = list[int]()

    with another_thread():
        core.on_write(Noisy(freed), "n", 2)
        core.close()
    assert freed


def test_what_a_held_lock_guards_is_never_freed_once_the_core_is_closed() -> None:
    core = PythonCore()
    lock, freed = core.new_channel(), list[int]()

    with another_thread():
        core.on_acquire(lock)
        core.on_write(Noisy(freed), "n", 2)
        core.end_test()
        core.close()
    del core
    gc.collect()
    assert not freed


def test_a_lock_that_is_taken_again_after_its_use_as_a_signal_is_held() -> None:
    core = PythonCore()
    lock, freed = core.new_channel(), list[int]()

    with another_thread():
        core.on_acquire(lock)
        in_thread(partial(core.on_release, lock))  # the other thread says it is done
        core.on_acquire(lock)
        core.on_write(Noisy(freed), "n", 2)
        core.end_test()
    assert not freed


def test_a_lock_that_another_thread_released_is_not_held() -> None:
    core = PythonCore()
    lock, freed = core.new_channel(), list[int]()

    with another_thread():
        core.on_acquire(lock)
        in_thread(partial(core.on_release, lock))
        core.on_write(Noisy(freed), "n", 2)
        core.end_test()
    assert freed


def test_memory_stays_bounded_in_a_long_test() -> None:
    core = PythonCore()
    freed = list[int]()

    with another_thread():
        for _ in range(40_000):
            core.on_write(Noisy(freed), "n", 2)
        # frayed stopped keeping them, so these were freed as usual.
        assert len(freed) > 20_000
        core.end_test()
    assert len(freed) == 40_000


def test_a_thread_that_is_in_an_event_while_a_test_ends_holds_no_kept_object() -> None:
    core = PythonCore()
    freed = list[int]()

    with another_thread():
        core.on_write(Noisy(freed), "n", 2)
        held = core._test  # as a thread that is in an event holds it
        core.end_test()
        # Left there, it would be freed by that thread, which may hold a lock that the
        # finalizer needs.
        assert freed
    del held


def test_keys_are_freed_with_their_test_and_not_by_a_later_collection() -> None:
    core = PythonCore()
    owner, freed = Thing(), list[int]()

    gc.disable()
    try:
        with another_thread():
            core.on_write(owner, (Noisy(freed),), 2)
            assert not freed
            core.end_test()
        assert freed
    finally:
        gc.enable()


@pytest.mark.parametrize("nested", [False, True], ids=["object", "in a tuple"])
def test_the_keys_of_a_dead_object_wait_for_the_end_of_the_test(nested: bool) -> None:
    core = PythonCore()
    owner, freed = Thing(), list[int]()

    with another_thread():
        core.on_write(owner, ((1, Noisy(freed)) if nested else Noisy(freed),), 2)
        del owner
        core.on_write(Thing(), "n", 2)  # the entry of the dead one is tidied away here
        assert not freed
        core.end_test()
    assert freed


def test_a_threshold_of_0_stays_0_however_large_the_heap_is(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Without the GIL, the size of the heap alone would switch the collector on."""
    monkeypatch.setattr(collector, "_FREE_THREADED", True)
    monkeypatch.setattr(collector, "_heap", 10**8)
    monkeypatch.setattr(collector, "_program", (0, 10, 10))
    assert collector._limit() == 0


@pytest.mark.parametrize("by", ["its own", "another thread's"])
def test_old_objects_go_one_by_one_while_no_lock_is_taken(
    by: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(python, "_FREE_THREADED", True)  # the keeper lets go itself
    core = PythonCore()
    lock, freed, seen = core.new_channel(), list[int](), list[int]()
    threads = Threads()

    def keep() -> None:
        core.on_write(Noisy(freed), "n", 2)
        core.on_write(Noisy(freed), "n", 2)

    def give_back() -> None:
        core.on_given_back()
        gc.collect()
        seen.append(len(freed))

    try:
        threads.run("a", keep)
        if by == "its own":  # one that it has had since before the test ended
            threads.run("a", partial(core.on_acquire, lock))
            core.end_test()
            threads.run("a", give_back)
            threads.run("a", partial(core.on_release, lock))
        else:  # one that is taken as soon as the first object has gone
            core.end_test()
            monkeypatch.setattr(collector, "idle", lambda new_only=False: not freed)
            threads.run("a", give_back)
            monkeypatch.undo()
            monkeypatch.setattr(python, "_FREE_THREADED", True)
        threads.run("a", give_back)
    finally:
        threads.stop()
    assert seen == [0 if by == "its own" else 1, 2]


def test_the_history_of_a_dropped_object_goes_with_it() -> None:
    core = PythonCore()

    with another_thread():
        dropped = [{"n": n} for n in range(1_000)]
        for each in dropped:
            core.on_write(each, ("n",), 2)
        del dropped, each
        kept = [{"n": n} for n in range(3_000)]  # enough to look at the old ones again
        for each in kept:
            core.on_write(each, ("n",), 2)
    assert sum(len(shard.owners) for shard in core._shards) < 3_500


def test_the_end_of_a_test_ignores_what_the_finalizers_that_it_runs_do() -> None:
    """It lets go of what is kept while it is inside frayed, not only as it returns."""
    core = PythonCore()
    core.register({2: {1: SequenceKind.READ_MODIFY_WRITE}})
    stats = Thing()

    class Counting:
        __slots__ = ()

        def __del__(self) -> None:
            core.on_read(stats, "n", 1)
            core.on_write(stats, "n", 2)

    with another_thread():
        core.on_write(Counting(), "n", 2)
        core.end_test()
        in_thread(partial(core.on_write, stats, "n", 3))
    assert not core.take_races()


def test_closing_leaves_what_other_threads_keep_without_the_gil(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(python, "_FREE_THREADED", True)  # the end of a test does not
    core, freed = PythonCore(), list[int]()
    threads = Threads()
    try:
        threads.run("a", lambda: core.on_write(Noisy(freed), "n", 2))
        core.close()
        gc.collect()
        # The thread lives on. It would run the finalizer wherever it is just then.
        assert not freed
    finally:
        threads.stop()


def test_the_keys_of_reads_that_are_forgotten_wait_for_the_end_of_the_test() -> None:
    core = PythonCore()
    owner, freed = Thing(), list[int]()
    others = [Thing() for _ in range(200)]

    core.on_read(owner, (Noisy(freed),), 1)
    del owner
    for other in others:  # enough for the reads of the dead one to be dropped
        core.on_read(other, "n", 1)
    assert not freed
    core.end_test()
    assert freed


def test_a_call_keeps_its_read_while_it_reads_much_else() -> None:
    core = PythonCore()
    core.register({2: {1: SequenceKind.READ_MODIFY_WRITE}})
    thing = Thing()
    others = [Thing() for _ in range(200)]

    with another_thread():
        core.on_read(thing, "n", 1, "outer")
        for other in others:
            core.on_read(other, "n", 1, "inner")
        in_thread(partial(core.on_write, thing, "n", 3))
        core.on_write(thing, "n", 2, call="outer")
    assert len(core.take_races()) == 1


def compare_with_a_thread_that_has_ended() -> None:
    core = PythonCore()
    core.register({2: {1: SequenceKind.READ_MODIFY_WRITE}})
    thing = Thing()
    core.on_read(thing, "n", 1)
    in_thread(partial(core.on_write, thing, "n", 3))
    while _count():  # until this thread is the only one again
        time.sleep(0.001)
    core.on_write(thing, "n", 2)
    assert len(core.take_races()) == 1


def test_a_thread_that_is_alone_is_compared_with_those_that_have_ended() -> None:
    in_time(compare_with_a_thread_that_has_ended)


def test_only_the_thread_that_kept_an_object_alive_lets_go_of_it() -> None:
    """Without the GIL. With it, the end of a test lets go for idle threads too."""
    core = PythonCore()
    lock, freed, owner = core.new_channel(), list[int](), Thing()
    noisy = [Noisy(freed), Noisy(freed)]
    read, go = threading.Event(), threading.Event()
    seen = list[int]()

    def idle() -> None:
        core.on_read(noisy.pop(), "n", 1)  # an object that frayed keeps alive
        core.on_read(owner, (noisy.pop(),), 1)  # and a key that only the read holds
        read.set()
        go.wait()
        core.on_read(owner, "n", 1)  # it uses the core again
        seen.append(len(freed))
        core.on_given_back()  # and only now lets go of what it kept

    thread = threading.Thread(target=idle)
    thread.start()
    try:
        read.wait()
        core.on_acquire(lock)
        core.end_test()
        # Free-threaded CPython can leave a count to the thread that made a container,
        # until the next collection.
        gc.collect()
        assert not freed  # not while the ending thread holds a lock
        core.on_release(lock)
        core.end_test()
        gc.collect()
        # The key, which the idle thread need not hold on to. With the GIL also the
        # object that it kept, as no count is left to the thread that made it.
        assert len(freed) == (1 if python._FREE_THREADED else 2)
    finally:
        go.set()
        thread.join()
    gc.collect()
    assert len(freed) == 2
    # Not at any event: it may have just taken what a finalizer needs.
    assert seen == [1 if python._FREE_THREADED else 2]


@pytest.mark.parametrize("limit", ["MAX_DEAD", "MAX_DEAD_BYTES"])
def test_no_more_is_kept_for_a_thread_that_still_keeps_much_of_ended_tests(
    monkeypatch: pytest.MonkeyPatch, limit: str
) -> None:
    """A thread that never gives anything back would keep more with each test."""
    monkeypatch.setattr(python, "_FREE_THREADED", True)  # each thread lets go itself
    monkeypatch.setattr(python, limit, 1)
    core = PythonCore()
    freed, seen = list[int](), list[tuple[int, bool]]()
    kept, ended = threading.Event(), threading.Event()

    def note() -> None:
        seen.append((len(freed), core.reached_a_limit()))

    def work() -> None:
        core.on_write(Noisy(freed), "n", 2)
        note()
        kept.set()
        ended.wait()
        core.on_write(Noisy(freed), "n", 2)  # the first one is still kept
        note()
        core.on_given_back()
        note()
        core.on_write(Noisy(freed), "n", 2)  # and there is room again
        note()

    thread = threading.Thread(target=work)
    thread.start()
    try:
        assert kept.wait(10)
        core.end_test()
    finally:
        ended.set()
        thread.join()
    assert seen == [(0, False), (1, True), (2, True), (2, True)]


def test_a_lock_that_is_taken_again_as_a_test_ends_is_not_old(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A lock that counts as old does not keep a finalizer of an ended test from
    running, so one that a thread has only just taken must not.
    """

    class Held:
        _frayed_key: collector.Key

        def _frayed_lets_go(self) -> bool:
            return True

    lock = Held()
    lock._frayed_key = collector.Key(lock)

    class Meanwhile(dict[collector.Key, int]):
        def clear(self) -> None:  # another thread, while the test ends
            collector.releasing(lock)
            collector.taken(lock)
            super().clear()

    monkeypatch.setattr(collector, "_on", True)
    monkeypatch.setattr(collector, "_is_raised", True)  # leaves the threshold alone
    monkeypatch.setattr(collector, "_taken", {})
    monkeypatch.setattr(collector, "_old", Meanwhile())
    collector.taken(lock)
    collector.test_ended()
    assert not collector.idle(new_only=True)
    monkeypatch.setattr(collector, "_old", {})
    collector.test_ended()
    assert collector.idle(new_only=True)  # held all through a test now


def test_only_the_keeping_thread_looks_at_a_kept_object(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A look holds the object for a moment. If the keeper lets go just then, the other
    thread is left with it, and finalizes it wherever it is.
    """
    strays = list[str]()

    class Watched(python._Strong):
        __slots__ = ("keeper",)

        def __init__(self, target: object) -> None:
            super().__init__(target)
            self.keeper = threading.get_ident()

        def __getattribute__(self, name: str) -> object:
            if name == "target" and threading.get_ident() != self.keeper:
                strays.append(sys._getframe(1).f_code.co_name)
            return super().__getattribute__(name)

    monkeypatch.setattr(python, "_Strong", Watched)
    monkeypatch.setattr(collector, "idle", lambda new_only=False: False)  # locked
    core = PythonCore()
    mine: dict[str, int] = {}
    core.on_read(mine, "n", 1)
    read, go = threading.Event(), threading.Event()

    def other() -> None:
        core.on_read(mine, "n", 1)  # it uses this one for now
        for i in range(200):
            core.on_read({"n": i}, "n", 1)  # it drops these
        read.set()
        go.wait()

    thread = threading.Thread(target=other)
    thread.start()
    try:
        read.wait()
        core.end_test()
    finally:
        go.set()
        thread.join()
    assert not strays


def end_a_test_during_a_read(point: int) -> bool:
    core = PythonCore()
    freed = list[int]()
    noisy = [Noisy(freed)]

    def read() -> None:
        core.on_read(noisy.pop(), "n", 1)

    reached = interrupt(read, point, partial(in_thread, core.end_test))
    gc.collect()
    before = len(freed)
    idle = collector.idle
    collector.idle = lambda new_only=False: False  # some thread has a lock
    core.on_write(Thing(), "n", 2)  # this thread starts over
    gc.collect()
    # What it read for the ended test, it hands on. Freeing that here could run a
    # finalizer while the thread holds a lock that the finalizer needs.
    assert len(freed) == before, point
    collector.idle = idle
    core.end_test()
    gc.collect()
    assert freed, point
    return reached


def end_a_test_at_every_point_of_a_read() -> None:
    with another_thread():
        for point in itertools.count(1):
            if not end_a_test_during_a_read(point):
                return


def test_a_thread_hands_on_what_it_read_as_its_test_ended() -> None:
    in_time(end_a_test_at_every_point_of_a_read)


def test_a_thread_that_ends_frees_nothing() -> None:
    core = PythonCore()
    cache, freed = dict[str, int](), list[int]()

    with another_thread():
        in_thread(partial(core.on_read, cache, (Noisy(freed),), 1))
        assert not freed
        core.end_test()
    assert freed


def start_worker(core: PythonCore) -> None:
    core.on_worker_starts(False)
    core.on_worker_ready()


def submission(core: Core) -> Any:
    """What a task is submitted through, sent by this thread."""
    channel = core.new_channel()
    core.on_send(channel)
    return channel


def run_task(
    core: Core, channel: Any, work: int, *actions: Callable[[], object]
) -> None:
    core.on_begin_task(channel, work)
    for action in actions:
        action()
    core.on_end_task()


def test_a_worker_takes_no_more_identities_than_its_functions_need() -> None:
    core = PythonCore()
    thing, slots = Thing(), list[Any]()
    with another_thread():
        # Sent by this thread, which learns of no task, so no task comes after another.
        channels = [submission(core) for _ in range(100)]

        def work_on_them() -> None:
            start_worker(core)
            for number, channel in enumerate(channels):
                work = partial(increment, core, thing)
                run_task(core, channel, number % 20, work)
            slots.extend(core._thread(core._test).slots)

        in_thread(work_on_them)
    # Two for each of eight functions, and two for all further ones
    assert len(slots) == 18
    assert len({slot[3] for slot in slots}) == 9


def test_workers_that_come_one_after_another_take_over_identities() -> None:
    core = PythonCore()
    thing, found = Thing(), set[object]()
    with another_thread():
        for _ in range(20):
            channel, ended = submission(core), core.new_channel()

            def work_on_it(channel: Any = channel, ended: Any = ended) -> None:
                start_worker(core)
                run_task(core, channel, 1, partial(increment, core, thing))
                found.update(slot[0] for slot in core._thread(core._test).slots)
                core.on_exit(ended)

            in_thread(work_on_it)
            core.on_receive(ended)  # joined, so the next task comes after it
    assert len(found) == 1


def test_tasks_that_submit_tasks_make_no_long_chain_of_starts() -> None:
    core = PythonCore()
    lengths = list[int]()

    def resubmit() -> None:
        start_worker(core)
        channel = submission(core)
        for _ in range(1_000):
            core.on_begin_task(channel, 1)
            channel = submission(core)
            born, length = core._thread(core._test).born, 0
            while born:
                born, length = born[2], length + 1
            lengths.append(length)
            core.on_end_task()

    in_thread(resubmit)
    assert len(lengths) == 1_000 and max(lengths) <= 3


def test_a_worker_of_an_earlier_test_starts_its_next_task_from_nothing() -> None:
    core = PythonCore()
    core.register({2: {1: SequenceKind.READ_MODIFY_WRITE}})
    thing, threads = Thing(), Threads()
    work = partial(increment, core, thing)
    try:
        with another_thread():
            threads.run("w", partial(start_worker, core))
            first = submission(core)
            threads.run("w", partial(run_task, core, first, 1, work))
            core.end_test()
            # Of the new test only: two tasks of one worker race.
            for channel in [submission(core), submission(core)]:
                threads.run("w", partial(run_task, core, channel, 1, work))
    finally:
        threads.stop()
    assert core.take_races()


def test_a_task_that_outlives_its_test_goes_on() -> None:
    core = PythonCore()
    core.register({2: {1: SequenceKind.READ_MODIFY_WRITE}})
    thing, threads = Thing(), Threads()
    work = partial(increment, core, thing)
    try:
        with another_thread():
            channel = submission(core)
            threads.run("w", partial(start_worker, core))
            threads.run("w", partial(core.on_begin_task, channel, 1))
            threads.run("w", work)
            core.end_test()
            threads.run("w", work)
            threads.run("w", core.on_reach_own)
            threads.run("w", core.on_end_task)
            # What the task did in the new test is its worker's, as before.
            threads.run("w", work)
            assert core.take_races() == []
            threads.run("main", work)
    finally:
        threads.stop()
    assert core.take_races()


def meet_at_every_location(rounds: int = 9_000) -> None:
    """Two threads reach a location at the same moment. Neither may miss the other."""
    core = PythonCore()
    core.register({2: {1: SequenceKind.READ_MODIFY_WRITE}})
    lasting, shared = Thing(), list[object]([None, None])
    arrived, missed = [0, 0], list[int]()

    def meet(me: int, turn: int) -> None:
        arrived[me] = turn
        while arrived[1 - me] < turn:
            time.sleep(0)

    def work(me: int) -> None:
        for turn in range(rounds):
            if me == 0:
                # New each time, so that both set up its entry or its location at once.
                shared[:] = [(Thing(), "n"), ({}, "n"), (lasting, turn)][turn % 3]
            meet(me, 3 * turn + 1)
            thing, key = shared
            core.on_read(thing, key, 1)
            core.on_write(thing, key, 2)
            meet(me, 3 * turn + 2)
            if me == 0 and not core.take_races():
                missed.append(turn)
            meet(me, 3 * turn + 3)

    threads = [threading.Thread(target=work, args=(me,)) for me in (0, 1)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert missed == [], f"{len(missed)} of {rounds}"


def test_two_threads_at_the_same_moment_find_their_race() -> None:
    in_time(meet_at_every_location)


class Listener(PythonCore):
    """Notes which reads were told as not tracked."""

    def __init__(self) -> None:
        super().__init__()
        self.untracked = list[int]()

    def on_untracked_read(self, site: int, call: Hashable | None = None) -> None:
        self.untracked.append(site)


def test_only_get_is_told_as_a_read_that_is_not_tracked() -> None:
    core = Listener()
    runtime.activate(core)
    try:
        # As rewritten code calls them: on what stands in for the owner.
        runtime.method([1], "pop", 1).pop()
        runtime.method({1}, "update", 2).update(())
        runtime.method(deque([1]), "clear", 3).clear()
        with pytest.raises(KeyError):
            runtime.method({}, "pop", 4).pop("k")
        runtime.method(UserDict(k=1), "get", 5).get("k")
        with pytest.raises(TypeError):
            runtime.method({}, "get", 6).get([])
    finally:
        runtime.deactivate()
    assert core.untracked == [5, 6]


@pytest.mark.parametrize("ctypes", ["missing", "there"])
def test_a_missing_ctypes_is_told_on_stderr(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], ctypes: str
) -> None:
    if ctypes == "missing":
        monkeypatch.setitem(sys.modules, "ctypes", None)  # importing it now fails
    core = PythonCore()
    lock = core.new_channel()

    with another_thread():
        core.on_acquire(lock)
        core.on_write(Noisy(list[int]()), "n", 2)
        core.close()
    assert ("without ctypes" in capsys.readouterr().err) is (ctypes == "missing")


class Named:
    """Like `Noisy`, but tells which one was freed."""

    __slots__ = ("freed", "name")

    def __init__(self, freed: list[str], name: str) -> None:
        self.freed, self.name = freed, name

    def __del__(self) -> None:
        self.freed.append(self.name)


class Colour(enum.StrEnum):
    RED = "r"


SHARED_LIST = [1]
SHARED_TUPLE = ([1],)
CONSTANTS = (1, (2, 3))


def closed_over(value: object) -> object:
    """A cell that holds `value`, which nothing else does."""

    def read() -> object:
        return value

    assert read.__closure__ is not None
    return read.__closure__[0]


# What `handle` drops, and whether freeing it runs no code of the program
DROPPED: dict[str, tuple[Callable[[], object], bool]] = {
    "empty": (dict, True),
    "built-ins all through": (lambda: {"a": [1, (2, {"b": bytearray(9)})]}, True),
    "sets": (lambda: [{1, 2}, frozenset({"x"})], True),
    "keys that are tuples": (lambda: {("a", int("1000")): 1}, True),
    "classes": (lambda: {"a": Named, "b": int}, True),
    "members of an enum": (lambda: {Colour.RED: [Colour.RED]}, True),
    "constants that others have": (lambda: {"a": CONSTANTS}, True),
    "a variable of a closure": (lambda: closed_over([[1]]), True),
    "an object": (lambda: {"a": Thing()}, False),
    "an object as a key": (lambda: {Thing(): 1}, False),
    "an object deep down": (lambda: {"a": [(Thing(),)]}, False),
    "a function": (lambda: {"a": lambda: None}, False),
    "a list that others have": (lambda: {"a": SHARED_LIST}, False),
    "a list in a tuple that others have": (lambda: {"a": SHARED_TUPLE}, False),
    "a closure's variable that others have": (lambda: closed_over(SHARED_LIST), False),
    "more than is looked at": (lambda: {n: n for n in range(100)}, False),
}


@pytest.mark.parametrize("name", DROPPED)
def test_only_data_that_is_freed_without_code_of_the_program_is_plain(
    name: str,
) -> None:
    make, plain = DROPPED[name]
    value = make()
    assert python._size(value)[1] is plain


def test_what_nothing_else_refers_to_counts_towards_the_size() -> None:
    held = "y" * int("100000")
    own = {"a": [bytearray(200_000)], "b": "x" * int("100000"), "c": held}
    assert 300_000 < python._size(own)[0] < 400_000


def test_a_large_dict_or_list_counts_with_what_is_in_it() -> None:
    """Else ever more of them waits for the end of a test."""
    assert python._size(dict.fromkeys(range(100_000), 1.5))[0] > 2_000_000
    assert python._size([None] * 100_000)[0] > 700_000
    # Only a few values are looked at. The others count like these.
    names = {"names": [f"{n:60}" for n in range(100_000)]}
    assert python._size(names)[0] > 10_000_000


def test_the_end_of_a_test_leaves_what_a_thread_keeps_for_the_new_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With the GIL, the end of a test lets go for the other threads. One of them can
    have gone on to the new test meanwhile.
    """
    monkeypatch.setattr(python, "_FREE_THREADED", False)
    core, owner, freed = PythonCore(), Thing(), list[int]()
    ready, go, used, done = [threading.Event() for _ in range(4)]

    def work() -> None:
        core.on_read(owner, "n", 1)
        ready.set()
        go.wait()
        core.on_write(Noisy(freed), "n", 2)  # the new test has begun
        used.set()
        done.wait()

    living = core._living_threads

    def meanwhile() -> list[python._Thread]:
        go.set()
        assert used.wait(10)
        return living()

    thread = threading.Thread(target=work)
    thread.start()
    try:
        assert ready.wait(10)
        monkeypatch.setattr(core, "_living_threads", meanwhile)
        core.end_test()
        gc.collect()
        assert not freed  # the new test still knows the object
    finally:
        go.set()
        done.set()
        thread.join()


def test_a_thread_that_goes_on_as_a_test_ends_finalizes_nothing_in_its_event(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With the GIL, the end of a test takes over what a thread keeps. The thread can be
    just putting it aside for the new test, right after it has taken a lock.
    """
    monkeypatch.setattr(python, "_FREE_THREADED", False)
    core, freed = PythonCore(), list[int]()
    aside, taken_over = threading.Event(), threading.Event()
    seen = list[int]()
    set_aside = python._set_aside

    def slowly(strongs: list[Any], to: Any) -> int:
        aside.set()
        assert taken_over.wait(10)
        return set_aside(strongs, to)

    living = core._living_threads

    def meanwhile() -> list[python._Thread]:
        go.set()
        assert aside.wait(10)
        return living()

    ready, go = threading.Event(), threading.Event()
    states = list[python._Thread]()

    def work() -> None:
        core.on_write(Noisy(freed), "n", 2)
        states.append(core._local.thread)
        # As if it still kept much of earlier tests, which this end takes over too
        states[0].stale_bytes = 10**9
        ready.set()
        go.wait()
        core.on_write(Thing(), "n", 2)  # the new test has begun
        seen.append(len(freed))

    thread = threading.Thread(target=work)
    thread.start()
    try:
        assert ready.wait(10)
        monkeypatch.setattr(core, "_living_threads", meanwhile)
        monkeypatch.setattr(python, "_set_aside", slowly)
        core.end_test()
    finally:
        go.set()
        taken_over.set()
        thread.join()
    assert seen == [0]
    assert states[0].stale_bytes < 10**9  # what was taken over is not counted again


def test_a_lock_is_new_when_taken_also_if_its_release_was_not_recorded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A signal handler can raise in a release before frayed has recorded it."""

    class Held:
        _frayed_key: collector.Key

        def _frayed_lets_go(self) -> bool:
            return True

    lock = Held()
    lock._frayed_key = collector.Key(lock)
    monkeypatch.setattr(collector, "_on", True)
    monkeypatch.setattr(collector, "_is_raised", True)  # leaves the threshold alone
    monkeypatch.setattr(collector, "_taken", {})
    monkeypatch.setattr(collector, "_old", {})
    collector.taken(lock)
    collector.test_ended()
    assert collector.idle(new_only=True)
    collector.taken(lock)  # by the same thread, and the record still has it
    assert not collector.idle(new_only=True)


class Frame:
    """A frame of a function `name` in `filename`, called by `back`."""

    def __init__(self, where: str, back: Frame | None) -> None:
        filename, name = where.split(":")
        if filename.startswith("frayed/"):
            package = Path(collector.__file__).parent
            filename = str(package / filename.removeprefix("frayed/"))
        module = compile(f"def {name}(): pass", filename, "exec")
        self.f_code = next(c for c in module.co_consts if isinstance(c, CodeType))
        if name == "cast":
            self.f_code = typing.cast.__code__
        self.f_back = back


# The frames from the one that waits outwards, and the one to name
STACKS = {
    "a finalizer in the core": (
        ["frayed/collector.py:acquire", "frayed/sync/locks.py:acquire", "app:__del__"]
        + ["frayed/core/python.py:on_read", "app:work"],
        "__del__",
    ),
    "a finalizer in the collector": (
        ["frayed/collector.py:acquire", "app:__del__", "frayed/collector.py:taken"]
        + ["app:work"],
        "__del__",
    ),
    "a finalizer in a tracked lock": (
        [
            "frayed/collector.py:acquire",
            "app:__del__",
            "frayed/sync/locks.py:_frayed_learn",
        ]
        + ["app:work"],
        "__del__",
    ),
    "a finalizer in typing.cast": (
        ["app:__del__", "typing:cast", "frayed/core/python.py:_thread", "app:work"],
        "__del__",
    ),
    "a lock that the program takes": (
        ["frayed/collector.py:acquire", "frayed/sync/locks.py:acquire", "app:work"],
        None,
    ),
    "a lock of the program's, which frayed lets go of": (
        ["frayed/collector.py:acquire", "app:__exit__"]
        + ["frayed/sync/locks.py:tracked_exit", "app:work"],
        None,
    ),
}


@pytest.mark.parametrize("name", STACKS)
def test_a_finalizer_that_interrupted_frayed_is_told_from_the_program(
    name: str,
) -> None:
    places, named = STACKS[name]
    frame = None
    for place in reversed(places):
        frame = Frame(place, frame)
    found = collector._finalizer_inside_frayed(cast(FrameType, frame))
    assert (None if found is None else found.f_code.co_name) == named


@pytest.fixture
def unfrozen() -> Iterator[None]:
    """`on_fork` freezes the collector, which is meant for a child. Thaw it again."""
    yield
    gc.unfreeze()


@pytest.mark.usefixtures("unfrozen")
def test_in_the_child_of_a_fork_only_what_is_in_use_is_finalized() -> None:
    core = PythonCore()
    lock, freed, shared = core.new_channel(), list[str](), dict[str, int]()

    def key(thing: object) -> Key:
        return (runtime._by_value(thing),)  # as rewritten code makes it

    with another_thread():
        # Dropped, and put aside because a test left a lock held, which stays held.
        core.on_acquire(lock)
        core.on_write(Named(freed, "left by a test"), "n", 2)
        core.end_test()
        # Dropped, and put aside by a look at what the thread keeps.
        core.on_write(Named(freed, "looked at"), "n", 2)
        core._sweep(core._thread(core._test))
        # Dropped, as an owner, as an owner and as a key, and only as a key.
        core.on_write(Named(freed, "owner"), "n", 2)
        twice = Named(freed, "owner and key")
        core.on_write(twice, "n", 2)
        core.on_write(shared, key(twice), 2)
        core.on_read(shared, key(Named(freed, "key")), 1)
        del twice
        owner, item = Named(freed, "owner in use"), Named(freed, "key in use")
        core.on_write(owner, "n", 2)
        core.on_write(shared, key(item), 2)
    core.on_fork()
    assert freed == []
    del owner
    assert freed == ["owner in use"]  # at once, as without frayed
    del item  # a key stays: frayed doesn't look whether it is in use
    core.close()
    del core
    gc.collect()
    assert freed == ["owner in use"]


@pytest.mark.usefixtures("unfrozen")
def test_in_the_child_of_a_fork_what_is_in_use_and_threads_keep_is_let_go() -> None:
    core = PythonCore()
    freed = list[str]()
    living = Named(freed, "kept by a thread that lives on")
    ended = Named(freed, "kept by a thread that ended")
    kept, go, leave = threading.Barrier(3), threading.Event(), threading.Event()

    def keep(things: list[object], until: threading.Event) -> None:
        core.on_write(things.pop(), "n", 2)  # this thread then has no reference
        kept.wait()
        until.wait()

    with another_thread():
        threads = [
            threading.Thread(target=keep, args=([living], go)),
            threading.Thread(target=keep, args=([ended], leave)),
        ]
        for thread in threads:
            thread.start()
        try:
            kept.wait()
            core.end_test()  # the tables of the test go, the lists of the threads stay
            leave.set()
            threads[1].join()
            core.on_fork()
            del living, ended
            assert sorted(freed) == [
                "kept by a thread that ended",
                "kept by a thread that lives on",
            ]
        finally:
            go.set()
            leave.set()
            for thread in threads:
                thread.join()


class Stored(PythonCore):
    """Records the attributes that are stored on it."""

    stored: list[str]

    def __setattr__(self, name: str, value: object) -> None:
        self.__dict__.setdefault("stored", []).append(name)
        super().__setattr__(name, value)


def test_a_limit_that_leaves_objects_out_is_noted_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(python, "MAX_WAITING", 0)  # so that nothing is kept
    core = Stored()
    core.stored.clear()
    for _ in range(3):
        core.on_read(Noisy([]), "n", 1)
    assert core.reached_a_limit()
    # Not for each object: `on_fork` stores on the core too, in a child that may find
    # its lock taken for good if many threads went on storing there.
    assert core.stored.count("_limited") == 1


@pytest.mark.skipif(not hasattr(os, "fork"), reason="needs os.fork")
def test_the_child_of_a_fork_keeps_what_the_threads_that_it_lost_had() -> None:
    core = PythonCore()
    dropped, in_use = list[int](), list[int]()
    thing = Noisy(in_use)
    met, leave = threading.Event(), threading.Event()

    def use() -> None:
        core.on_write(Noisy(dropped), "n", 1)
        core.on_write(thing, "n", 2)  # it is the first to use it, so it keeps it
        met.set()
        leave.wait()

    other = threading.Thread(target=use)
    other.start()
    try:
        assert met.wait(60)
        with warnings.catch_warnings(action="ignore", category=DeprecationWarning):
            child = os.fork()
        if not child:
            # What the thread had was finalized in `os.fork`. Nothing of it is moved to
            # where all threads move theirs, under a lock that a lost thread may have.
            moved = bool(core._ended)
            core.on_fork()  # which still finds the thread
            del thing
            os._exit(0 if not moved and in_use and not dropped else 1)
        assert os.waitstatus_to_exitcode(os.waitpid(child, 0)[1]) == 0
    finally:
        leave.set()
        other.join()


class Listening:
    """Refers back to itself through a dict, so that only a collection frees it."""

    def __init__(self, freed: list[int]) -> None:
        self.freed = freed
        self.handlers: dict[str, object] = {"click": self}

    def __del__(self) -> None:
        self.freed.append(1)


@pytest.mark.usefixtures("unfrozen")
def test_no_collection_after_a_fork_reaches_a_cycle_that_was_there() -> None:
    core = PythonCore()
    freed = list[int]()
    for _ in range(200):  # spread over the shards, so that some are let go of early
        core.on_read(Listening(freed).handlers, ("click",), 1)
    threshold = gc.get_threshold()
    gc.set_threshold(1)  # so that collections run while the core is at work
    try:
        core.on_fork()
        gc.collect()
    finally:
        gc.set_threshold(*threshold)
    assert not freed


def held(container: Any) -> Any:
    """A copy of `container` that fails where it would be read under its lock, which a
    thread holds that the child of a fork didn't inherit.
    """

    def taken(*args: object) -> Never:
        raise AssertionError("took the lock of a container")

    # What reads a whole container under its lock
    methods = dict.fromkeys(["copy", "values", "items", "__iter__"], taken)
    return type("Held", (type(container),), methods)(container)


@pytest.mark.usefixtures("unfrozen")
def test_after_a_fork_no_container_of_the_core_is_locked() -> None:
    core = PythonCore()
    freed = list[int]()
    thing = Noisy(freed)
    core.on_read(thing, "n", 1)
    for thread in core._living_threads():
        for name in ("looking", "mine", "aged", "dead", "stale"):
            setattr(thread, name, held(getattr(thread, name)))
    for shard in core._shards:
        shard.owners, shard.strong = held(shard.owners), held(shard.strong)
    core._ended, core._threads = held(core._ended), held(core._threads)
    core.on_fork()
    del thing
    assert freed  # it was in use, so the core has let go of it
    core.close()  # which, in a child, looks for the threads again


def test_a_race_that_is_found_again_takes_no_more_memory() -> None:
    core = PythonCore()
    core.register({2: {1: SequenceKind.READ_MODIFY_WRITE}})
    cache = dict[str, int]()

    with another_thread():
        for number in range(100):
            key = (f"k{number}",)
            core.on_read(cache, key, 1)
            in_thread(partial(core.on_write, cache, key, 2))
            core.on_write(cache, key, 2)

    assert len(core._test.races) == 1
    # The report names a pair of places once, and by what it found first.
    assert [race.key for race in core.take_races()] == [("k0",)]


def check_and_remove(core: Core, cache: object, key: Key) -> None:
    core.on_read(cache, key, 1)
    core.on_write(cache, key, 2)
    core.on_write(cache, key, 3, Effect.REMOVE)


def test_keys_that_are_gone_are_forgotten() -> None:
    def held(number: int) -> list[int]:
        core = PythonCore()
        core.register({2: {1: SequenceKind.CHECK_THEN_ACT}})
        cache = dict[object, int]()
        with another_thread():
            for _ in range(number):
                check_and_remove(core, cache, (runtime._by_value(Thing()),))
        entry = core._test.shard(id(cache)).owners[id(cache)]
        thread = core._thread(core._test)
        return [
            len(entry.locations),
            sum(len(location.sequences) for location in entry.locations.values()),
            len(thread.reads),
        ]

    # Dead keys wait until a dict has many of them, 64 at first
    assert max(held(4_000)) <= 128


def test_keys_that_die_all_at_once_are_forgotten_as_others_come() -> None:
    core = PythonCore()
    core.register({2: {1: SequenceKind.CHECK_THEN_ACT}})
    cache = dict[object, int]()
    things = [Thing() for _ in range(1_000)]

    with another_thread():
        for thing in things:
            check_and_remove(core, cache, (runtime._by_value(thing),))
        del things, thing
        others = [Thing() for _ in range(5_000)]
        for other in others:
            check_and_remove(core, cache, (runtime._by_value(other),))

    entry = core._test.shard(id(cache)).owners[id(cache)]
    assert len(entry.locations) <= len(others) + 1  # and one for all that are gone
    assert len(core._thread(core._test).reads) <= len(others)


def test_the_key_of_a_new_object_never_hashes_as_that_of_a_dead_one() -> None:
    thing = Thing()
    stored = runtime._by_value(thing)
    # CPython gives out the same weak reference for an object while one is held.
    again = runtime._by_value(thing)
    assert again == stored and hash(again) == hash(stored)
    del thing
    assert hash(stored) not in {hash(runtime._by_value(Thing())) for _ in range(100)}


def test_looking_for_dead_keys_refers_to_none_of_them() -> None:
    # A reference for a moment could be the last one, and a finalizer would run here.
    core, cache = PythonCore(), dict[object, int]()
    things = [Thing() for _ in range(100)]
    called = list[object]()

    def calls(code: CodeType, offset: int, what: object, first: object) -> None:
        if type(what) is weakref.ref and code is not test.__code__:
            called.append(what)

    def test() -> None:
        for thing in things:
            core.on_write(cache, (runtime._by_value(thing),), 1)
            core.on_read(cache, (runtime._by_value(thing),), 1)

    tool = sys.monitoring.DEBUGGER_ID
    with another_thread():
        sys.monitoring.use_tool_id(tool, "calls")
        try:
            sys.monitoring.register_callback(tool, sys.monitoring.events.CALL, calls)
            for code in (
                runtime._WeakIdentity.gone.__code__,
                python._is_gone.__code__,
            ):
                sys.monitoring.set_local_events(tool, code, sys.monitoring.events.CALL)
            test()
        finally:
            sys.monitoring.free_tool_id(tool)

    entry = core._test.shard(id(cache)).owners[id(cache)]
    assert entry.sweep_at > python.SWEEP  # they were looked through
    assert not called


def test_keys_with_a_part_that_is_held_do_not_use_up_what_can_be_kept(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(python, "MAX_WAITING", 50)
    core = PythonCore()
    core.register({2: {1: SequenceKind.CHECK_THEN_ACT}})
    cache = dict[object, int]()

    with another_thread():
        for number in range(500):
            # A `Decimal` can't be weakly referenced, so frayed holds it.
            key = runtime._by_value((Thing(), Decimal(number)))
            check_and_remove(core, cache, (key,))
        assert core._reference(core._test, {}) is not None  # there is room for more
    assert not core.reached_a_limit()


def test_two_that_forget_dead_keys_at_once_keep_the_later_sequence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    core = PythonCore()
    core.register({2: {1: SequenceKind.READ_MODIFY_WRITE}})
    cache, told, threads = dict[object, int](), core.new_channel(), Threads()
    monkeypatch.setattr(python, "SWEEP", 3)
    things, new = [Thing(), Thing()], [Thing(), Thing()]

    def add(thing: Thing) -> None:
        core.on_write(cache, (runtime._by_value(thing),), 4)

    def and_another_thread(*steps: int) -> int:
        """Stands in for `max`: another thread looks through the dict just then."""
        monkeypatch.undo()
        in_thread(partial(add, new[1]))
        return max(*steps)

    try:
        for thing in things:
            key = (runtime._by_value(thing),)
            threads.run("s", partial(increment_item, core, cache, key))
            if thing is things[0]:
                threads.run("s", partial(core.on_send, told))
                threads.run("x", partial(core.on_receive, told))
        del thing, key
        things.clear()
        monkeypatch.setattr(python, "max", and_another_thread, raising=False)
        threads.run("a", partial(add, new[0]))
        # It comes after the first of the two sequences, and races with the second.
        threads.run("x", partial(core.on_write, cache, ALL_ITEMS, 3, Effect.REMOVE))
    finally:
        threads.stop()

    assert [(race.start, race.end, race.other) for race in core.take_races()] == [
        (1, 2, 3)
    ]


def test_clear_still_meets_the_sequences_of_keys_that_are_gone() -> None:
    core = PythonCore()
    core.register({2: {1: SequenceKind.READ_MODIFY_WRITE}})
    cache, things = dict[object, int](), [Thing() for _ in range(200)]

    with another_thread():
        for thing in things:
            key = (runtime._by_value(thing),)
            increment_item(core, cache, key)
        del things, thing, key
        # Enough new keys that all of those above are looked at
        others = [Thing() for _ in range(600)]
        for other in others:
            core.on_write(cache, (runtime._by_value(other),), 4)
        entry = core._test.shard(id(cache)).owners[id(cache)]
        assert len(entry.locations) == len(others) + 1  # and one for all that are gone
        in_thread(partial(core.on_write, cache, ALL_ITEMS, 3, Effect.REMOVE))

    assert [(race.start, race.end, race.other) for race in core.take_races()] == [
        (1, 2, 3)
    ]


@pytest.mark.parametrize("known", ["a", "b", "ab"])
def test_clear_meets_what_each_thread_left_for_keys_that_are_gone(
    monkeypatch: pytest.MonkeyPatch, known: str
) -> None:
    monkeypatch.setattr(python, "SWEEP", 3)
    core, threads = PythonCore(), Threads()
    core.register({2: {1: SequenceKind.READ_MODIFY_WRITE}})
    cache, told = dict[object, int](), core.new_channel()
    try:
        for name in ("a", "b"):
            key = (runtime._by_value(Thing()),)
            threads.run(name, partial(increment_item, core, cache, key))
        for name in known:
            threads.run(name, partial(core.on_send, told))
        forget_dead_keys(core, cache, threads)
        threads.run("c", partial(core.on_receive, told))
        clear = partial(core.on_write, cache, ALL_ITEMS, 3, Effect.REMOVE)
        threads.run("c", clear)
    finally:
        threads.stop()

    races = [(race.start, race.end, race.other) for race in core.take_races()]
    assert races == ([] if known == "ab" else [(1, 2, 3)])


def test_clear_meets_a_split_lock_for_keys_that_are_gone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(python, "SWEEP", 3)
    core, threads = PythonCore(), Threads()
    core.register({2: {1: SequenceKind.READ_MODIFY_WRITE}})
    cache, lock = dict[object, int](), core.new_channel()

    def under_lock(*access: Any) -> None:
        core.on_acquire(lock)
        access[0](cache, *access[1:])
        core.on_release(lock)

    try:
        for name in ("a", "b"):
            key = (runtime._by_value(Thing()),)
            threads.run(name, partial(under_lock, core.on_read, key, 1))
            threads.run(name, partial(under_lock, core.on_write, key, 2))
        del key
        forget_dead_keys(core, cache, threads)
        clear = (core.on_write, ALL_ITEMS, 3, Effect.REMOVE)
        threads.run("c", partial(under_lock, *clear))
    finally:
        threads.stop()

    assert [(race.start, race.end, race.other) for race in core.take_races()] == [
        (1, 2, 3)
    ]


def forget_dead_keys(core: PythonCore, cache: object, threads: Threads) -> None:
    """Add keys until those that are gone have no entry of their own any more."""
    kept = [Thing() for _ in range(6)]
    for thing in kept:
        key = (runtime._by_value(thing),)
        threads.run("adds", partial(core.on_write, cache, key, 4))
    entry = core._test.shard(id(cache)).owners[id(cache)]
    assert len(entry.locations) == len(kept) + 1  # and one for all that are gone


def test_places_are_told_for_each_class_and_for_a_split_lock() -> None:
    core, threads = PythonCore(), Threads()
    core.register({2: {1: SequenceKind.READ_MODIFY_WRITE}})
    lock, thing, split = core.new_channel(), Thing(), Thing()
    other = type("Other", (Thing,), {})()

    def under_lock(access: Callable[..., None], *details: Any) -> None:
        core.on_acquire(lock)
        access(split, "n", *details)
        core.on_release(lock)

    try:
        threads.run("a", partial(under_lock, core.on_read, 1))
        threads.run("a", partial(under_lock, core.on_write, 2))
        threads.run("b", partial(under_lock, core.on_write, 3))
        for owner in (thing, other):
            threads.run("a", partial(increment, core, owner))
            threads.run("c", partial(core.on_write, owner, "n", 3))
    finally:
        threads.stop()

    races = core.take_races()  # all have the same three places
    assert sorted((race.owner, race.split_lock) for race in races) == [
        ("Other", False),
        ("Thing", False),
        ("Thing", True),
    ]


def test_a_thread_starts_others_after_its_own_starter_is_gone() -> None:
    core, threads = PythonCore(), Threads()
    started = core.new_channel()
    in_thread(partial(core.on_send, started))  # nothing is left of this thread
    clocks: list[int] = []
    try:
        threads.run("t", partial(core.on_receive, started, start=True))
        for name in ("a", "b", "c"):
            started, ended = core.new_channel(), core.new_channel()
            threads.run("t", partial(core.on_send, started))
            threads.run(name, partial(core.on_receive, started, start=True))
            threads.run(name, partial(core.on_exit, ended))
            threads.run("t", partial(core.on_receive, ended))
        threads.run("t", lambda: clocks.append(len(core._thread(core._test).full)))
    finally:
        threads.stop()

    assert clocks == [3]  # its starter, itself, and one for all that it has started


def increment_item(core: Core, owner: object, key: Key) -> None:
    core.on_read(owner, key, 1)
    core.on_write(owner, key, 2)


def held_after_threads(number: int, looks: bool = False) -> list[int]:
    """Start and join `number` threads, one after the other, that each add to a counter
    under a lock, and say what the core then holds. With `looks`, this thread reads a
    place that it has not read before while each of them runs.
    """
    core = PythonCore()
    core.register({2: {1: SequenceKind.READ_MODIFY_WRITE}})
    lock, thing, jobs = core.new_channel(), Thing(), dict[int, int]()

    def work(started: Any, ended: Any) -> None:
        core.on_receive(started, start=True)
        core.on_acquire(lock)
        increment(core, thing)
        core.on_release(lock)
        core.on_exit(ended)

    for i in range(number):
        started, ended = core.new_channel(), core.new_channel()
        core.on_send(started)
        in_thread(partial(work, started, ended))
        if looks:
            core.on_read(jobs, (i,), 1, call=1)
        core.on_receive(ended)
    assert not core.take_races()
    thread = core._thread(core._test)
    [location] = core._test.shard(id(thing)).owners[id(thing)].locations.values()
    newest = lock.newest()
    return [
        len(thread.full),
        len(thread.handed),
        len(newest.full),
        len(newest.handed),
        len(location.newest),
        len(location.writes),
        len(location.sequences),
        len(getattr(core._test, "finished", ())),
    ]


@pytest.mark.parametrize("looks", [False, True])
def test_threads_that_come_one_after_another_hold_nothing_more(looks: bool) -> None:
    assert held_after_threads(200, looks) == held_after_threads(400, looks)


def test_a_thread_start_does_not_go_through_all_that_its_starter_has_read() -> None:
    def instructions(reads: int) -> int:
        core, table, run = PythonCore(), dict[int, int](), 0
        for i in range(reads):
            core.on_read(table, (i,), 1, call=1)
        started, ended = core.new_channel(), core.new_channel()
        core.on_send(started)

        def live() -> None:
            core.on_receive(started, start=True)
            core.on_exit(ended)

        in_thread(live)
        core.on_receive(ended)
        core.on_read(table, (0,), 1, call=1)
        begins = core.new_channel()
        core.on_send(begins)

        def count(frame: FrameType, event: str, arg: object) -> Any:
            nonlocal run
            frame.f_trace_opcodes = True
            run += event == "opcode"
            return count

        def begin() -> None:
            sys.settrace(count)
            core.on_receive(begins, start=True)
            sys.settrace(None)

        in_thread(begin)
        return run

    assert instructions(10) == instructions(1_000)


def test_an_end_that_is_told_twice_frees_one_identity() -> None:
    # As in a run inside a run, where `Thread._bootstrap_inner` is wrapped twice
    core = PythonCore()
    core.register({2: {1: SequenceKind.READ_MODIFY_WRITE}})
    thing, threads = Thing(), Threads()

    def begin(name: str) -> None:
        started = core.new_channel()
        core.on_send(started)
        threads.run(name, partial(core.on_receive, started, start=True))

    try:
        begin("first")
        ended = core.new_channel()
        for _ in range(2):
            threads.run("first", partial(core.on_exit, ended))
        core.on_receive(ended)
        begin("a")
        begin("b")
        threads.run("a", partial(increment, core, thing))
        threads.run("b", partial(core.on_write, thing, "n", 3))
    finally:
        threads.stop()

    assert [(race.start, race.end, race.other) for race in core.take_races()] == [
        (1, 2, 3)
    ]


def test_reading_while_there_is_only_one_thread_keeps_few_dicts_alive() -> None:
    # In a process of its own, because pytest-xdist has threads.
    code = """if True:
        from frayed.core.events import SequenceKind
        from frayed.core.python import CLEANUP_SIZE, PythonCore
        core = PythonCore()
        core.register({2: {1: SequenceKind.READ_MODIFY_WRITE}})
        for _ in range(1_000):
            page = {"views": 0, "body": bytes(1_000)}
            core.on_read(page, ("views",), 1)
            core.on_write(page, ("views",), 2)
        assert sum(len(shard.strong) for shard in core._shards) <= 2 * CLEANUP_SIZE
    """
    subprocess.run([sys.executable, "-c", code], check=True)

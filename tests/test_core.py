"""Every core has to give the verdicts in `traces/`.

A trace is a list of steps, `[thread, action, ...]`, run one after the other. Reads and
writes name a location and a site: "object.key" is an item, "object@name" an attribute.
A sequence is listed by the site it ends at, with its possible starts: a list for
read-modify-write, or start and kind.

A read or a write can name the call of the program it is part of, after its site. A read
that is not tracked, such as of a property, has only the site and that call:
`[thread, "untracked", site, call]`.

The other actions name a lock or a hand-off: `acquire`, `release`, `send` and `receive`.
A thread that was just started takes over from its starter with `start`, which is the
only one to tell who started it.

`prepare` and `pass` are a hand-off in two parts. What a thread prepares for a channel
is what its next `pass` to that channel hands over.

A race is found by the step that completes it, and is named after the object and the key
of that step. Its kind is that of the sequence. `races` lists each with each step that
finds it, as `[start, end, other, step]`, with the steps counted from 1.

The locks listed as `unordered` only keep others out, as those of the standard library
do.
"""

import dis
import gc
import itertools
import json
import queue
import subprocess
import sys
import threading
import time
from _thread import _count
from collections import UserDict, deque
from collections.abc import Callable, Hashable, Iterator
from contextlib import contextmanager
from functools import partial
from pathlib import Path
from types import CodeType, FrameType
from typing import Any, Never

import pytest

from frayed import runtime
from frayed.core import python
from frayed.core.events import ALL_ITEMS, Core, Effect, Key, Prepared, SequenceKind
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
        elif action == "untracked":
            core.on_untracked_read(*details)
        elif action in ("read", "write", "remove", "same", "clear"):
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
    assert len(core.take_races()) == 2  # either can come between the other's two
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


def test_kept_objects_are_freed_only_when_their_test_ends() -> None:
    core = PythonCore()
    lock, freed = core.new_channel(), list[int]()

    def churn() -> None:
        for _ in range(4_500):  # more per shard than it takes to clean one up
            core.on_write(Noisy(freed), (Noisy(freed),), 2)

    with another_thread():
        in_thread(churn)
        # No event frees them, whether a lock is held or not.
        core.on_acquire(lock)
        core.on_write(Thing(), "n", 2)
        core.on_release(lock)
        core.on_write(Thing(), "n", 2)
        core.on_receive(lock)
        assert not freed
        assert core._waiting  # the clean-ups did run, so there was something to free
        core.end_test()
    assert len(freed) == 9_000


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

    def and_let_go(shard: Any, owner: object) -> Any:
        strong = keep_alive(shard, owner)
        # As another thread does that cleans up and takes the object for garbage
        assert strong is not None
        strong.target = None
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


def test_an_idle_thread_keeps_nothing_of_an_ended_test_alive() -> None:
    core = PythonCore()
    lock, freed, owner = core.new_channel(), list[int](), Thing()
    noisy = [Noisy(freed), Noisy(freed)]
    read, done = threading.Event(), threading.Event()

    def idle() -> None:
        core.on_read(noisy.pop(), "n", 1)  # an object that frayed keeps alive
        core.on_read(owner, (noisy.pop(),), 1)  # and a key that only the read holds
        read.set()
        done.wait()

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
        assert len(freed) == 2
    finally:
        done.set()
        thread.join()


def end_a_test_during_a_read(point: int) -> bool:
    core = PythonCore()
    freed = list[int]()
    noisy = [Noisy(freed)]

    def read() -> None:
        core.on_read(noisy.pop(), "n", 1)

    reached = interrupt(read, point, partial(in_thread, core.end_test))
    gc.collect()
    before = len(freed)
    core.on_write(Thing(), "n", 2)  # this thread starts over
    gc.collect()
    # What it read for the ended test, it hands on. Freeing that here could run a
    # finalizer while the thread holds a lock that the finalizer needs.
    assert len(freed) == before, point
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
        # Dropped, and kept with what a test left that had a lock held.
        core.on_acquire(lock)
        core.on_write(Named(freed, "left by a test"), "n", 2)
        core.end_test()
        core.on_release(lock)
        # Dropped, and taken off the objects by a cleanup.
        core.on_write(Named(freed, "cleaned up"), "n", 2)
        for shard in core._shards:
            shard.cleanup_size = 0
            core._clean_up(shard)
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


class Held(dict[int, python._Strong]):
    """A dict whose lock a thread holds that a child didn't inherit."""

    def taken(self, *args: object) -> Never:
        raise AssertionError("took the lock of the dict")

    # What reads a whole dict under its lock
    copy = values = items = __iter__ = taken


@pytest.mark.usefixtures("unfrozen")
def test_after_a_fork_no_dict_of_the_core_is_locked() -> None:
    core = PythonCore()
    freed = list[int]()
    thing = Noisy(freed)
    core.on_read(thing, "n", 1)
    for shard in core._shards:
        shard.strong = Held(shard.strong)
    core.on_fork()
    del thing
    assert freed  # it was in use, so the core has let go of it

"""The reference core: vector clocks in pure Python.

Every thread counts its own steps and keeps a clock: the last step it knows of from
each other thread. An access happened before the current point of a thread if that
thread's clock has reached the step of the access.
"""

import itertools
import weakref
from _thread import _local, allocate_lock
from collections.abc import Callable, Mapping
from typing import cast

from frayed.core import events
from frayed.core.events import Key, Race, SequenceInfo

# Never changed once shared, so taking a snapshot is just keeping a reference.
type Clock = dict[int, int]

SHARDS = 64


class _Thread:
    __slots__ = (
        "__weakref__",
        "busy",
        "clock",
        "generation",
        "id",
        "reads",
        "step",
    )

    def __init__(self, id: int, generation: int) -> None:
        self.id = id
        self.generation = generation
        self.step = 1
        self.clock: Clock = {}
        # (owner id, key, site) -> what the read saw
        self.reads: dict[tuple[int, Key, int], _Read] = {}
        # True while this thread is inside the core. A finalizer or a signal handler
        # can run there and send events of its own, which are ignored.
        self.busy = False


class _Read:
    __slots__ = ("clock", "order", "owner", "site")

    def __init__(
        self, owner: Callable[[], object], site: int, clock: Clock, order: int
    ) -> None:
        self.owner = owner
        self.site = site
        self.clock = clock
        self.order = order


class _Channel:
    __slots__ = ("clock", "generation", "mutex")

    def __init__(self) -> None:
        self.mutex = allocate_lock()
        self.clock: Clock = {}
        self.generation = 0


class _Location:
    __slots__ = ("sequences", "writes")

    def __init__(self) -> None:
        # (thread id, write site) -> step of the latest write there
        self.writes: dict[tuple[int, int], int] = {}
        # (thread id, write site) -> (read site, step of the write)
        self.sequences: dict[tuple[int, int], tuple[int, int]] = {}


class _Owner:
    __slots__ = ("get", "locations")

    def __init__(self, get: Callable[[], object]) -> None:
        self.get = get
        self.locations: dict[Key, _Location] = {}


class _Shard:
    __slots__ = ("mutex", "owners")

    def __init__(self) -> None:
        self.mutex = allocate_lock()
        self.owners: dict[int, _Owner] = {}


def _merge(a: Clock, b: Clock) -> Clock:
    if not b or a is b:
        return a
    merged = dict(a)
    for thread, step in b.items():
        if merged.get(thread, 0) < step:
            merged[thread] = step
    return merged


def _reference(owner: object) -> Callable[[], object]:
    try:
        return weakref.ref(owner)
    except TypeError:
        # Kept alive until the test ends, so that its address isn't used again.
        return lambda: owner


class PythonCore:
    def __init__(self) -> None:
        self._sequences: dict[int, SequenceInfo] = {}
        self._shards = [_Shard() for _ in range(SHARDS)]
        self._local = _local()
        self._threads: weakref.WeakSet[_Thread] = weakref.WeakSet()
        self._threads_mutex = allocate_lock()
        self._thread_ids = itertools.count(1)
        self._read_order = itertools.count()
        # Goes up when a test ends. Clocks of an older generation count as empty: they
        # could only order accesses that are forgotten by now.
        self._generation = 0
        self._races: list[Race] = []
        self._races_mutex = allocate_lock()

    def register(self, sequences: Mapping[int, SequenceInfo]) -> None:
        self._sequences.update(sequences)

    def new_channel(self) -> _Channel:
        return _Channel()

    def on_read(self, owner: object, key: Key, site: int) -> None:
        thread = self._enter()
        if thread is None:
            return
        try:
            slot = (id(owner), key, site)
            before = thread.reads.get(slot)
            known = before is not None and before.owner() is owner
            thread.reads[slot] = _Read(
                before.owner if before and known else _reference(owner),
                site,
                thread.clock,
                next(self._read_order),
            )
        finally:
            thread.busy = False

    def on_write(self, owner: object, key: Key, site: int) -> None:
        thread = self._enter()
        if thread is None:
            return
        try:
            read = self._start_of_sequence(thread, owner, key, site)
            address = id(owner)
            shard = self._shards[(address >> 4) % SHARDS]
            with shard.mutex:
                entry = shard.owners.get(address)
                if entry is None or entry.get() is not owner:
                    entry = shard.owners[address] = _Owner(_reference(owner))
                location = entry.locations.get(key)
                if location is None:
                    location = entry.locations[key] = _Location()
                found = self._check(location, thread, read, site)
                location.writes[thread.id, site] = thread.step
                if read is not None:
                    location.sequences[thread.id, site] = (read.site, thread.step)
            if found:
                self._report(found, owner, key)
        finally:
            thread.busy = False

    def on_acquire(self, lock: events.Channel) -> None:
        self.on_receive(lock)

    def on_release(self, lock: events.Channel) -> None:
        self.on_send(lock)

    def on_send(self, channel: events.Channel) -> None:
        thread = self._enter()
        if thread is None:
            return
        try:
            target = cast(_Channel, channel)
            clock = {**thread.clock, thread.id: thread.step}
            with target.mutex:
                if target.generation == thread.generation:
                    clock = _merge(target.clock, clock)
                target.clock = clock
                target.generation = thread.generation
            thread.step += 1
        finally:
            thread.busy = False

    def on_receive(self, channel: events.Channel) -> None:
        thread = self._enter()
        if thread is None:
            return
        try:
            source = cast(_Channel, channel)
            with source.mutex:
                clock, generation = source.clock, source.generation
            if generation == thread.generation:
                thread.clock = _merge(thread.clock, clock)
        finally:
            thread.busy = False

    def take_races(self) -> list[Race]:
        with self._races_mutex:
            races, self._races = self._races, []
        return races

    def end_test(self) -> None:
        # In this order: an access recorded after its shard was emptied must not lose
        # the hand-offs that follow it.
        self._generation += 1
        for shard in self._shards:
            with shard.mutex:
                owners, shard.owners = shard.owners, {}
            # Freed outside the lock, because this can run finalizers.
            del owners
        with self._threads_mutex:
            threads = list(self._threads)
        for thread in threads:
            # An idle thread would otherwise keep these objects alive.
            thread.reads = {}

    def _enter(self) -> _Thread | None:
        thread: _Thread | None = getattr(self._local, "thread", None)
        generation = self._generation
        if thread is None:
            thread = _Thread(next(self._thread_ids), generation)
            self._local.thread = thread
            thread.busy = True
            with self._threads_mutex:
                self._threads.add(thread)
        elif thread.busy:
            return None
        elif thread.generation != generation:
            thread.generation = generation
            thread.clock = {}
            thread.reads = {}
        thread.busy = True
        return thread

    def _start_of_sequence(
        self, thread: _Thread, owner: object, key: Key, site: int
    ) -> _Read | None:
        info = self._sequences.get(site)
        if info is None:
            return None
        latest: _Read | None = None
        for candidate in info.reads:
            read = thread.reads.get((id(owner), key, candidate))
            if read is None or read.owner() is not owner:
                continue
            if latest is None or read.order > latest.order:
                latest = read
        return latest

    @staticmethod
    def _check(
        location: _Location, thread: _Thread, read: _Read | None, site: int
    ) -> list[tuple[int, int, int]]:
        found = []
        if read is not None:
            for (other, other_site), step in location.writes.items():
                if other != thread.id and read.clock.get(other, 0) < step:
                    found.append((read.site, site, other_site))
        for (other, end), (start, step) in location.sequences.items():
            if other != thread.id and thread.clock.get(other, 0) < step:
                found.append((start, end, site))
        return found

    def _report(
        self, found: list[tuple[int, int, int]], owner: object, key: Key
    ) -> None:
        named = owner if isinstance(owner, type) else type(owner)
        name = type.__dict__["__qualname__"].__get__(named)
        races = [
            Race(self._sequences[end].kind, start, end, other, name, key)
            for start, end, other in found
        ]
        with self._races_mutex:
            self._races.extend(races)

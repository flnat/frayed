"""The reference core: vector clocks in pure Python.

Every thread counts its own steps and keeps clocks: the last step it knows of from each
other thread. An access happened before the current point of a thread if that thread's
clock has reached the step of the access.

There are two clocks. Locks and hand-offs both advance the `full` clock, only hand-offs
advance the `handed` clock. The difference shows sequences that are locked piece by
piece: locks put them in some order, but another thread could still get in between.
"""

import itertools
import sys
import weakref
from _thread import _count, _local, allocate_lock
from collections.abc import Callable, Iterator, Mapping
from typing import cast

from frayed.core import events
from frayed.core.events import (
    ALL_ITEMS,
    Effect,
    Key,
    Race,
    SequenceKind,
    Starts,
)

# Neither is changed once shared, so taking a snapshot is just keeping a reference.
type Clock = dict[int, int]
# lock -> number of the acquisition
type Held = dict[_Channel, int]

SHARDS = 64
# Leftovers of dead objects are removed when a collection has grown to this size, or to
# twice of what the last cleanup left.
CLEANUP_SIZE = 64


class _Thread:
    __slots__ = (
        "__weakref__",
        "busy",
        "cleanup_size",
        "depths",
        "full",
        "generation",
        "handed",
        "held",
        "id",
        "reads",
        "step",
    )

    def __init__(self, id: int, generation: int) -> None:
        self.id = id
        self.generation = generation
        self.step = 1
        self.full: Clock = {}
        self.handed: Clock = {}
        self.held: Held = {}
        # How often each held lock was acquired, for `RLock`.
        self.depths: dict[_Channel, int] = {}
        # (owner id, key) -> what this thread read there
        self.reads: dict[tuple[int, Key], _Reads] = {}
        self.cleanup_size = CLEANUP_SIZE
        # True while this thread is inside the core. A finalizer or a signal handler
        # can run there and send events of its own, which are ignored.
        self.busy = False


class _Read:
    __slots__ = ("full", "handed", "held", "order", "site")

    def __init__(self, site: int, thread: _Thread, order: int) -> None:
        self.site = site
        self.full = thread.full
        self.handed = thread.handed
        self.held = thread.held
        self.order = order


class _Reads:
    __slots__ = ("by_site", "last_write", "owner")

    def __init__(self, owner: Callable[[], object]) -> None:
        self.owner = owner
        self.by_site: dict[int, _Read] = {}
        # When this thread last wrote there itself.
        self.last_write = -1


class _Channel:
    __slots__ = ("full", "generation", "handed", "mutex")

    def __init__(self) -> None:
        self.mutex = allocate_lock()
        self.full: Clock = {}
        self.handed: Clock = {}
        self.generation = 0


class _Sequence:
    __slots__ = ("end", "end_held", "kind", "start", "step")

    def __init__(
        self, kind: SequenceKind, start: _Read, end: int, thread: _Thread
    ) -> None:
        self.kind = kind
        self.start = start
        self.end = end
        self.end_held = thread.held
        self.step = thread.step

    def splits_a_lock(self, other: Held) -> bool:
        """Whether a write holding `other` fits between two uses of the same lock."""
        before = self.start.held
        shared = before.keys() & self.end_held.keys()
        return any(lock in other for lock in shared) and all(
            before[lock] != self.end_held[lock] for lock in shared
        )


class _Location:
    __slots__ = ("checks", "sequences", "writes")

    def __init__(self) -> None:
        # Each by (thread id, site), with only the latest one there.
        self.writes: dict[tuple[int, int], tuple[int, Held, Effect]] = {}
        self.sequences: dict[tuple[int, int], _Sequence] = {}
        # Steps of the reads that can start a check-then-act sequence.
        self.checks: dict[tuple[int, int], int] = {}


class _Owner:
    __slots__ = ("get", "locations")

    def __init__(self, get: Callable[[], object]) -> None:
        self.get = get
        self.locations: dict[Key, _Location] = {}


class _Strong:
    """Keeps an object without weak-reference support, so its address isn't reused.

    There is only one per object, so the object is garbage once this is its last
    reference.
    """

    __slots__ = ("target",)

    def __init__(self, target: object) -> None:
        self.target: object = target

    def __call__(self) -> object:
        return self.target


class _Shard:
    __slots__ = ("cleanup_size", "mutex", "owners", "strong")

    def __init__(self) -> None:
        self.mutex = allocate_lock()
        self.owners: dict[int, _Owner] = {}
        self.strong: dict[int, _Strong] = {}
        self.cleanup_size = CLEANUP_SIZE

    def clean_up(self) -> list[object]:
        """Forget dead objects. Free the result after letting go of the mutex."""
        garbage: list[object] = []
        if len(self.owners) + len(self.strong) < self.cleanup_size:
            return garbage
        for address, strong in list(self.strong.items()):
            # One reference is in `strong`, one is the argument of `getrefcount`. If the
            # count is off because other threads are using the object, the worst
            # outcome is that some accesses are forgotten.
            if sys.getrefcount(strong.target) <= 2:
                garbage.append(strong.target)
                strong.target = None
                del self.strong[address]
        for address, owner in list(self.owners.items()):
            if owner.get() is None:
                garbage.append(self.owners.pop(address))
        self.cleanup_size = max(CLEANUP_SIZE, 2 * (len(self.owners) + len(self.strong)))
        return garbage


def _merge(a: Clock, b: Clock) -> Clock:
    if not b or a is b:
        return a
    merged = dict(a)
    for thread, step in b.items():
        if merged.get(thread, 0) < step:
            merged[thread] = step
    return merged


class PythonCore:
    def __init__(self) -> None:
        self._starts: dict[int, Starts] = {}
        # The sites that can start a check-then-act sequence.
        self._checks: set[int] = set()
        self._shards = [_Shard() for _ in range(SHARDS)]
        self._local = _local()
        self._threads: weakref.WeakSet[_Thread] = weakref.WeakSet()
        self._threads_mutex = allocate_lock()
        self._thread_ids = itertools.count(1)
        self._order = itertools.count()
        # Goes up when a test ends. Clocks of an older generation count as empty: they
        # could only order accesses that are forgotten by now.
        self._generation = 0
        self._races: list[Race] = []
        self._races_mutex = allocate_lock()

    def register(self, sequences: Mapping[int, Starts]) -> None:
        self._starts.update(sequences)
        self._checks.update(
            site
            for starts in sequences.values()
            for site, kind in starts.items()
            if kind is SequenceKind.CHECK_THEN_ACT
        )

    def new_channel(self) -> _Channel:
        return _Channel()

    def on_read(self, owner: object, key: Key, site: int) -> None:
        thread = self._enter()
        if thread is None:
            return
        try:
            # The read can be the use that ends a check-then-use sequence.
            sequence = self._sequence(thread, owner, key, site)
            if sequence is not None or site in self._checks:
                self._access(thread, owner, key, site, sequence, None)
            slot = (id(owner), key)
            reads = thread.reads.get(slot)
            if reads is None or reads.owner() is not owner:
                self._clean_up_reads(thread)
                reads = thread.reads[slot] = _Reads(self._reference(owner))
            reads.by_site[site] = _Read(site, thread, next(self._order))
        finally:
            thread.busy = False

    def on_write(
        self, owner: object, key: Key, site: int, effect: Effect = Effect.SET
    ) -> None:
        thread = self._enter()
        if thread is None:
            return
        try:
            sequence = self._sequence(thread, owner, key, site)
            reads = thread.reads.get((id(owner), key))
            if reads is not None and reads.owner() is owner:
                reads.last_write = next(self._order)
            self._access(thread, owner, key, site, sequence, effect)
        finally:
            thread.busy = False

    def on_acquire(self, lock: events.Channel) -> None:
        thread = self._enter()
        if thread is None:
            return
        try:
            source = cast(_Channel, lock)
            depth = thread.depths.get(source, 0)
            thread.depths[source] = depth + 1
            if depth == 0:
                thread.held = {**thread.held, source: next(self._order)}
            with source.mutex:
                full, generation = source.full, source.generation
            if generation == thread.generation:
                thread.full = _merge(thread.full, full)
        finally:
            thread.busy = False

    def on_release(self, lock: events.Channel) -> None:
        thread = self._enter()
        if thread is None:
            return
        try:
            target = cast(_Channel, lock)
            depth = thread.depths.pop(target, 0)
            if depth > 1:
                thread.depths[target] = depth - 1
            elif depth == 1:
                thread.held = {
                    held: number
                    for held, number in thread.held.items()
                    if held is not target
                }
            self._send(thread, target, hand_off=False)
        finally:
            thread.busy = False

    def on_send(self, channel: events.Channel) -> None:
        thread = self._enter()
        if thread is None:
            return
        try:
            self._send(thread, cast(_Channel, channel), hand_off=True)
        finally:
            thread.busy = False

    def on_receive(self, channel: events.Channel) -> None:
        thread = self._enter()
        if thread is None:
            return
        try:
            source = cast(_Channel, channel)
            with source.mutex:
                full, handed = source.full, source.handed
                generation = source.generation
            if generation == thread.generation:
                thread.full = _merge(thread.full, full)
                thread.handed = _merge(thread.handed, handed)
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
                garbage = (shard.owners, shard.strong)
                shard.owners, shard.strong = {}, {}
                shard.cleanup_size = CLEANUP_SIZE
            # Freed outside the lock, because this can run finalizers.
            del garbage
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
            thread.full = {}
            thread.handed = {}
            thread.reads = {}
            thread.cleanup_size = CLEANUP_SIZE
        thread.busy = True
        return thread

    @staticmethod
    def _send(thread: _Thread, target: _Channel, hand_off: bool) -> None:
        full = {**thread.full, thread.id: thread.step}
        handed = {**thread.handed, thread.id: thread.step} if hand_off else {}
        with target.mutex:
            if target.generation == thread.generation:
                full = _merge(target.full, full)
                handed = _merge(target.handed, handed)
            target.full = full
            target.handed = handed
            target.generation = thread.generation
        thread.step += 1

    def _shard(self, owner: object) -> _Shard:
        return self._shards[(id(owner) >> 4) % SHARDS]

    def _reference(self, owner: object) -> Callable[[], object]:
        try:
            return weakref.ref(owner)
        except TypeError:
            pass
        shard = self._shard(owner)
        with shard.mutex:
            strong = shard.strong.get(id(owner))
            garbage: list[object] = []
            if strong is None:
                garbage = shard.clean_up()
                strong = shard.strong[id(owner)] = _Strong(owner)
        del garbage
        return strong

    @staticmethod
    def _clean_up_reads(thread: _Thread) -> None:
        """Forget reads of dead objects."""
        if len(thread.reads) < thread.cleanup_size:
            return
        thread.reads = {
            slot: reads
            for slot, reads in thread.reads.items()
            if reads.owner() is not None
        }
        thread.cleanup_size = max(CLEANUP_SIZE, 2 * len(thread.reads))

    def _sequence(
        self, thread: _Thread, owner: object, key: Key, site: int
    ) -> _Sequence | None:
        """Return the sequence that ends here. It starts at the latest possible read."""
        starts = self._starts.get(site)
        if starts is None:
            return None
        reads = thread.reads.get((id(owner), key))
        if reads is None or reads.owner() is not owner:
            return None
        latest: _Read | None = None
        for candidate, kind in starts.items():
            read = reads.by_site.get(candidate)
            if read is None or (latest is not None and read.order < latest.order):
                continue
            # After a write of its own, a thread no longer acts on what it had checked.
            # Think of `if self.busy: return`, `self.busy = True`, `self.busy = False`.
            if kind is SequenceKind.CHECK_THEN_ACT and read.order < reads.last_write:
                continue
            latest = read
        if latest is None:
            return None
        return _Sequence(starts[latest.site], latest, site, thread)

    def _access(
        self,
        thread: _Thread,
        owner: object,
        key: Key,
        site: int,
        sequence: _Sequence | None,
        effect: Effect | None,
    ) -> None:
        """Look for races with what other threads did, and record this access.

        `effect` is None for a read.
        """
        # With no other thread around, every later one is started after this access and
        # thereby ordered. It still has to be compared with threads that have ended.
        alone = _count() == 0
        reference = None if alone else self._reference(owner)
        shard = self._shard(owner)
        garbage: list[object] = []
        with shard.mutex:
            entry = shard.owners.get(id(owner))
            if entry is not None and entry.get() is not owner:
                garbage.append(shard.owners.pop(id(owner)))
                entry = None
            if entry is None:
                if reference is None:
                    return
                garbage += shard.clean_up()
                entry = shard.owners[id(owner)] = _Owner(reference)
            found = list(self._races_of(entry, thread, key, site, sequence, effect))
            if not alone:
                location = entry.locations.get(key)
                if location is None:
                    location = entry.locations[key] = _Location()
                here = (thread.id, site)
                if sequence is not None:
                    location.sequences[here] = sequence
                if effect is not None:
                    location.writes[here] = (thread.step, thread.held, effect)
                elif site in self._checks:
                    location.checks[here] = thread.step
        del garbage
        if found:
            self._report(found, owner, key)

    def _races_of(
        self,
        entry: _Owner,
        thread: _Thread,
        key: Key,
        site: int,
        sequence: _Sequence | None,
        effect: Effect | None,
    ) -> Iterator[tuple[_Sequence, int, bool]]:
        # This sequence, and what others did before it.
        if sequence is not None:
            start = sequence.start
            for place in (key, ALL_ITEMS) if type(key) is tuple else (key,):
                location = entry.locations.get(place)
                if location is None:
                    continue
                for (other, other_site), write in location.writes.items():
                    step, held, other_effect = write
                    if other == thread.id or not _can_undo(sequence, other_effect):
                        continue
                    split = sequence.splits_a_lock(held)
                    if start.full.get(other, 0) < step or (
                        split and start.handed.get(other, 0) < step
                    ):
                        yield sequence, other_site, split
                if sequence.kind is not SequenceKind.CHECK_THEN_ACT:
                    continue
                # Another thread made the same check. It may not have written, because
                # it saw a value already, but it could have come first.
                for (other, check), step in location.checks.items():
                    if other == thread.id or check != start.site:
                        continue
                    split = sequence.splits_a_lock(sequence.end_held)
                    if start.full.get(other, 0) < step or (
                        split and start.handed.get(other, 0) < step
                    ):
                        yield sequence, sequence.end, split
        # Sequences of others, and what this thread does after them.
        places = (
            list(entry.locations.values())
            if key == ALL_ITEMS
            else [entry.locations[key]]
            if key in entry.locations
            else []
        )
        for location in places:
            for (other, end), earlier in location.sequences.items():
                if other == thread.id:
                    continue
                if effect is not None:
                    if not _can_undo(earlier, effect):
                        continue
                    other_site, held = site, thread.held
                elif (
                    earlier.kind is SequenceKind.CHECK_THEN_ACT
                    and earlier.start.site == site
                ):
                    other_site, held = end, earlier.end_held
                else:
                    continue
                split = earlier.splits_a_lock(held)
                if thread.full.get(other, 0) < earlier.step or (
                    split and thread.handed.get(other, 0) < earlier.step
                ):
                    yield earlier, other_site, split

    def _report(
        self, found: list[tuple[_Sequence, int, bool]], owner: object, key: Key
    ) -> None:
        named = owner if isinstance(owner, type) else type(owner)
        name = type.__dict__["__qualname__"].__get__(named)
        races = [
            Race(s.kind, s.start.site, s.end, other, split, name, key)
            for s, other, split in found
        ]
        with self._races_mutex:
            self._races.extend(races)


def _can_undo(sequence: _Sequence, effect: Effect) -> bool:
    return sequence.kind is not SequenceKind.CHECK_THEN_USE or effect is Effect.REMOVE

"""The reference core: vector clocks in pure Python.

Every thread counts its own steps and keeps clocks: the last step it knows of from each
other thread. An access happened before the current point of a thread if that thread's
clock has reached the step of the access.

There are two clocks. Locks and hand-offs both advance the `full` clock, only hand-offs
advance the `handed` clock. The difference shows sequences that are locked piece by
piece: locks put them in some order, but another thread could still get in between.

The core takes no lock of its own, because almost anything can run in the middle of it:
a signal handler, a finalizer, or a whole garbage collection. Any of these may raise,
send events itself, or wait for a lock of the program. So no thread ever waits here. An
access that arrives while its thread is already in the core is dropped. Acquisitions,
releases and hand-offs still count: a finalizer that a collection runs in here can give
something back to another thread.

What threads share is changed by one operation at a time, in an order that stays usable
if an exception stops a thread halfway, and loops run over copies. CPython documents
most of the operations as safe without the GIL: `d[k]`, `k in d`, `d.get`, `len` and
`d.copy` to read a dict; `d[k] = v`, `d.setdefault`, `d.pop` and `d.clear` to change it;
`set.add` and `in`; appending to and popping from a `deque`. It does not speak of the
rest: the length and the truth of a `deque`, making and calling a weak reference that
threads share, and rebinding an attribute that others read. Attributes are only ever
rebound, so that a reader sees either the old value or the new one. A set that `in`
looks into may be in the middle of a change, which here happens only while modules are
imported.

Some objects stay alive only because frayed refers to them. Their finalizers are user
code, so they are freed in one place, `_free`, and only when a test ends or the core is
closed. Freeing them sooner, even in a thread that holds no lock, can hang a correct
program, because another thread may hold a lock and wait for this one. What a test drops
while it leaves its thread holding a lock waits until that thread holds none, and is
never freed if that does not happen.

In the child of a fork the core frees none of them, because the parent does. It only
lets go of those that the child still uses, right at the fork. The garbage collector
leaves alone what exists by then, because one of them can be part of a cycle that is
garbage.
"""

import gc
import os
import sys
import weakref
from _thread import _count, _local, get_ident
from collections import deque
from collections.abc import Callable, Hashable, Iterator, Mapping
from contextvars import ContextVar
from functools import partial
from itertools import count
from types import CellType, FrameType, ModuleType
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

# What the core calls while the program runs, as it was when frayed was imported. A
# test can replace any of these, and its stand-in would then be called from here.
_getframe = sys._getframe
_refcount = sys.getrefcount
_weak = weakref.ref
_freeze = gc.freeze
_referents = gc.get_referents

# Neither is changed once shared, so taking a snapshot is just keeping a reference.
type Clock = dict[object, int]
# lock -> number of the acquisition
type Held = dict[_Channel, int]
# Who started a thread: the id of that thread, its step at the start, and who started
# it. Empty for a thread that was there already.
type Started = tuple[object, int, Started] | tuple[()]

SHARDS = 64
# Leftovers of dead objects are removed when a collection has grown to this size, or to
# twice of what the last cleanup left.
CLEANUP_SIZE = 64
# While this many objects wait for their test to end, no more are kept alive. Missing a
# race is better than keeping ever more of a long test in memory.
MAX_WAITING = 10_000
# What `runtime` puts into a key as it is. Anything else in a key refers to an object.
_VALUES = frozenset({str, bytes, int, float, bool, type(None)})
# Code in files below this is frayed's own.
_PACKAGE = os.path.dirname(os.path.dirname(__file__)) + os.sep
# Numbers the tests of all cores of this process: a lock or a queue can be used in a run
# and in one inside it, and each of the two has to tell what the other one left there
# from its own. Made in C, so that no two tests get the same.
_numbers = count(1)


class _Thread:
    __slots__ = (
        "__weakref__",
        "born",
        "busy",
        "cleanup_size",
        "depths",
        "full",
        "generation",
        "handed",
        "held",
        "id",
        "latest",
        "order",
        "reads",
        "step",
        "test_began",
        "threads",
        "waiting",
    )

    def __init__(
        self,
        generation: int,
        threads: dict[object, weakref.ref[_Thread]],
        waiting: deque[object],
    ) -> None:
        # Unique for as long as a clock mentions it, without a counter to share.
        self.id = object()
        self.threads = threads
        self.waiting = waiting
        self.generation = generation
        self.step = 1
        # Numbers the reads and acquisitions of this thread.
        self.order = 0
        # `order` when this thread last ended a test.
        self.test_began = 0
        self.full: Clock = {}
        self.handed: Clock = {}
        # Who started this thread. Empty if nothing that frayed saw did.
        self.born: Started = ()
        self.held: Held = {}
        # How often each held lock was acquired, for `RLock`.
        self.depths: dict[_Channel, int] = {}
        # (owner id, key) -> what this thread read there
        self.reads: dict[tuple[int, Key], _Reads] = {}
        # (call, site) -> the one of these that the call read last at that site
        self.latest: dict[tuple[Hashable, int], _Reads] = {}
        self.cleanup_size = CLEANUP_SIZE
        # True while this thread is inside the core. A finalizer or a signal handler
        # can run there and send events of its own: its accesses are ignored, while
        # acquisitions, releases and hand-offs still count.
        self.busy = False

    def __del__(self) -> None:
        if not hasattr(self, "busy"):
            return  # an exception cut `__init__` short
        # The thread has ended. Its reads can hold the last reference to a key.
        _keep_back(self.waiting, [key for _, key in self.reads.copy()])
        self.threads.pop(self.id, None)


class _Read:
    __slots__ = ("full", "handed", "held", "order", "site", "step")

    def __init__(self, site: int, thread: _Thread) -> None:
        self.site = site
        self.full = thread.full
        self.handed = thread.handed
        self.held = thread.held
        self.order = thread.order
        self.step = thread.step


class _Reads:
    __slots__ = ("by_site", "last_write", "owner")

    def __init__(self, owner: Callable[[], object]) -> None:
        self.owner = owner
        self.by_site: dict[int, _Read] = {}
        # When this thread last wrote there itself.
        self.last_write = -1


class _Clocks:
    """What a channel holds. Never changed, only followed by newer clocks."""

    __slots__ = ("full", "generation", "handed", "later")

    def __init__(self, generation: int, full: Clock, handed: Clock) -> None:
        self.generation = generation
        self.full = full
        self.handed = handed
        self.later: dict[int, _Clocks] = {}


class _Channel:
    __slots__ = ("clocks", "holder", "lock", "orders", "passed", "sender")

    def __init__(self, lock: object | None = None, orders: bool = True) -> None:
        # False for a lock that keeps others out and orders nothing.
        self.orders = orders
        # Can lag behind. `later` leads to the newest.
        self.clocks = _Clocks(0, {}, {})
        # The thread that holds this, while it is a lock.
        self.holder: object = None
        # The lock that this stands for. One that no longer exists is held by nobody.
        self.lock = None if lock is None else _weak(lock)
        # Who handed something over here last. For the channel of a start, that is who
        # started the thread.
        self.sender: Started = ()
        # What `on_pass` could not put behind `clocks`, by its `id`.
        self.passed: dict[int, _Clocks] = {}

    def newest(self) -> _Clocks:
        clocks = self.clocks
        while (later := clocks.later.get(0)) is not None:
            clocks = later
        return clocks

    def add(self, generation: int, full: Clock, handed: Clock) -> None:
        while True:
            clocks = self.newest()
            if clocks.generation > generation:
                return  # A later test uses the channel by now.
            if clocks.generation == generation:
                new = _Clocks(
                    generation,
                    _merge(clocks.full, full),
                    _merge(clocks.handed, handed),
                )
            else:
                new = _Clocks(generation, full, handed)
            # Of the threads that add at once, only one gets to follow `clocks`.
            if clocks.later.setdefault(0, new) is new:
                self.clocks = new
                return

    def take_in(self) -> None:
        """Add what has been passed to this channel."""
        for address, clocks in self.passed.copy().items():
            # Added before it goes, so that no receiver can miss it in between.
            self.add(clocks.generation, clocks.full, clocks.handed)
            self.passed.pop(address, None)


class _Sequence:
    __slots__ = ("end", "end_held", "kind", "same", "start", "step")

    def __init__(
        self, kind: SequenceKind, start: _Read, end: int, thread: _Thread
    ) -> None:
        self.kind = kind
        # Whether it ends with a write of the very object that it read.
        self.same = False
        self.start = start
        self.end = end
        self.end_held = thread.held
        self.step = thread.step

    def splits_a_lock(self, other: Held) -> bool:
        """Whether a write holding `other` fits between two uses of the same lock."""
        before = self.start.held
        # A lock that does not order neither splits a sequence nor keeps one whole here.
        shared = [lock for lock in before.keys() & self.end_held.keys() if lock.orders]
        return any(lock in other for lock in shared) and all(
            before[lock] != self.end_held[lock] for lock in shared
        )

    def keeps_out(self, other: Held) -> bool:
        """Whether a lock held all along keeps a write holding `other` out.

        Only for a lock that does not order. The clocks tell that of the others.
        """
        before = self.start.held
        return any(
            not lock.orders
            and lock in before
            and before[lock] == self.end_held.get(lock)
            for lock in other
        )


class _Location:
    __slots__ = ("checks", "sequences", "writes")

    def __init__(self) -> None:
        # Each by (thread id, site), with only the latest one there.
        self.writes: dict[tuple[object, int], tuple[int, Started, Held, Effect]] = {}
        self.sequences: dict[tuple[object, int], _Sequence] = {}
        # The reads that can start a check-then-act sequence.
        self.checks: dict[tuple[object, int], tuple[int, Started, Held]] = {}


class _Owner:
    __slots__ = ("get", "later", "locations")

    def __init__(self, get: Callable[[], object]) -> None:
        self.get = get
        self.locations: dict[Key, _Location] = {}
        # What takes over the address, once this entry is found to be left over.
        self.later: dict[int, _Owner] = {}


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
    __slots__ = ("cleanup_size", "owners", "strong")

    def __init__(self) -> None:
        self.owners: dict[int, _Owner] = {}
        self.strong: dict[int, _Strong] = {}
        self.cleanup_size = CLEANUP_SIZE


class _Test:
    """What belongs to one test. An event looks it up once, and stays with it."""

    __slots__ = ("number", "races", "shards")

    def __init__(self, number: int) -> None:
        # Each test of each core has its own, and a later one is higher. Clocks of
        # another number count as empty: they could only order accesses that are
        # forgotten by now, or that another core was told about.
        self.number = number
        self.shards = [_Shard() for _ in range(SHARDS)]
        # Its own, so that what is found once it has ended is not told to the next one.
        self.races: deque[Race] = deque()

    def shard(self, address: int) -> _Shard:
        return self.shards[(address >> 4) % SHARDS]


def _learn(thread: _Thread, full: Clock, handed: Clock) -> None:
    """Add what a channel holds to the clocks of `thread`."""
    while True:
        before_full, before_handed = thread.full, thread.handed
        merged = _merge(before_full, full), _merge(before_handed, handed)
        # A finalizer's event can change them while they are merged. No call may come
        # between this check and the assignment, so that none can do it then.
        if thread.full is before_full and thread.handed is before_handed:
            thread.full, thread.handed = merged
            return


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
        self._test = _Test(next(_numbers))
        self._local = _local()
        # The threads that are alive, by their id.
        self._threads: dict[object, weakref.ref[_Thread]] = {}
        # A thread that is ending, with its identifier. Its context lives longer than
        # its thread-local data, `_local` included, whose finalizers send events.
        self._ending: ContextVar[tuple[int, _Thread]] = ContextVar("frayed_ending")
        # Entries of objects that have died.
        self._dead: deque[_Owner | None] = deque()
        # Keys and objects of the program that only frayed may still refer to, and the
        # tables of entries from tests that have ended. All wait for `_free`.
        self._waiting: deque[object] = deque()
        self._old: deque[dict[int, _Owner]] = deque()
        # The same for what a test dropped that left a lock held, which its finalizers
        # may need.
        self._postponed: deque[object] = deque()
        self._postponed_old: deque[dict[int, _Owner]] = deque()
        # Whether this is the child of a fork.
        self._forked = False

    def register(self, sequences: Mapping[int, Starts]) -> None:
        for end, starts in sequences.items():
            self._starts[end] = starts
            for site, kind in starts.items():
                if kind is SequenceKind.CHECK_THEN_ACT:
                    self._checks.add(site)

    def new_channel(self, lock: object | None = None, orders: bool = True) -> _Channel:
        return _Channel(lock, orders)

    # In every event, `busy` is set inside the `try`, so that an exception raised at any
    # point leaves the thread as it was.

    def on_read(
        self, owner: object, key: Key, site: int, call: Hashable | None = None
    ) -> None:
        test = self._test
        thread = self._thread(test)
        if thread.busy:
            return
        try:
            thread.busy = True
            if call is None:
                call = _call(_getframe(1))
            self._read(test, thread, owner, key, site, call)
            if self._dead:
                self._tidy()
        finally:
            thread.busy = False

    def on_untracked_read(self, site: int, call: Hashable | None = None) -> None:
        thread = self._thread(self._test)
        if call is None:
            call = _call(_getframe(1))
        # One operation, on what only this thread uses, so it needs no `busy`.
        thread.latest.pop((call, site), None)

    def on_write(
        self,
        owner: object,
        key: Key,
        site: int,
        effect: Effect = Effect.SET,
        call: Hashable | None = None,
    ) -> None:
        test = self._test
        thread = self._thread(test)
        if thread.busy:
            return
        try:
            thread.busy = True
            if call is None and site in self._starts:
                call = _call(_getframe(1))
            sequence = self._sequence(thread, owner, key, site, call)
            if sequence is not None:
                sequence.same = effect is Effect.SAME
            reads = thread.reads.get((id(owner), key))
            if reads is not None and reads.owner() is owner:
                thread.order += 1
                reads.last_write = thread.order
            self._access(test, thread, owner, key, site, sequence, effect)
            if self._dead:
                self._tidy()
        finally:
            thread.busy = False

    # The events that order threads save and restore `busy`, because they also run
    # inside another event. None of them has a loop with a condition in its `try`, also
    # not in a comprehension, see `_without`.

    def on_acquire(self, lock: events.Channel) -> None:
        thread = self._thread(self._test)
        busy = thread.busy
        try:
            thread.busy = True
            source = cast(_Channel, lock)
            # What this thread counted no longer holds if another thread released it,
            # as when a lock is used as a signal.
            depth = thread.depths.get(source, 0) if source.holder is thread.id else 0
            thread.depths[source] = depth + 1
            if depth == 0:
                thread.order += 1
                thread.held = {**thread.held, source: thread.order}
                source.holder = thread.id
            # Last: a call in here lets a waiting signal handler raise while the caller
            # can still give the lock back, and what comes after it widens the time in
            # which one leaves the lock held.
            if source.orders:
                try:
                    clocks = source.newest()
                    if clocks.generation == thread.generation:
                        _learn(thread, clocks.full, {})
                except BaseException:
                    # A handler raised, or the stack ran out. The lock goes back, so it
                    # may not count as held. Without a call, for which there may be no
                    # stack. Nothing else has seen the new `held` yet.
                    thread.depths[source] = depth
                    if not depth:
                        del thread.held[source]
                        source.holder = None
                    raise
        finally:
            thread.busy = busy

    def on_release(self, lock: events.Channel) -> None:
        thread = self._thread(self._test)
        busy = thread.busy
        try:
            thread.busy = True
            target = cast(_Channel, lock)
            depth = thread.depths.pop(target, 0)
            if depth > 1:
                thread.depths[target] = depth - 1
            else:
                # Also if this thread is not the holder, which `Lock` allows.
                target.holder = None
            if depth == 1:
                thread.held = _without(thread.held, target)
            if target.orders:
                self._send(thread, target, hand_off=False)
        finally:
            thread.busy = busy

    def on_exit(self, channel: events.Channel) -> None:
        thread = self._thread(self._test)
        busy = thread.busy
        try:
            thread.busy = True
            self._ending.set((get_ident(), thread))
            # Every step, also those still to come: finalizers of the thread's local
            # data run after this, and whoever receives it comes after them too.
            every = {thread.id: sys.maxsize}
            cast(_Channel, channel).add(
                thread.generation, {**thread.full, **every}, {**thread.handed, **every}
            )
        finally:
            thread.busy = busy

    def on_send(self, channel: events.Channel) -> None:
        thread = self._thread(self._test)
        busy = thread.busy
        try:
            thread.busy = True
            target = cast(_Channel, channel)
            target.sender = (thread.id, thread.step, thread.born)
            self._send(thread, target, hand_off=True)
        finally:
            thread.busy = busy

    def on_prepare(self, channel: events.Channel) -> events.Prepared:
        thread = self._thread(self._test)
        busy = thread.busy
        try:
            thread.busy = True
            known = thread.full
            full = {**known, thread.id: thread.step}
            handed = {**thread.handed, thread.id: thread.step}
            target = cast(_Channel, channel)
            if target.passed:  # so that no more wait there than threads `put` at once
                target.take_in()
            seen = target.newest()
            if seen.generation == thread.generation:
                full, handed = _merge(seen.full, full), _merge(seen.handed, handed)
            # Made here, as a tuple takes memory. The step is the one of now: no thread
            # takes over from what a `put` hands over, so nothing asks for it.
            sender = (thread.id, thread.step, thread.born)
            return seen, _Clocks(thread.generation, full, handed), known, sender
        finally:
            thread.busy = busy

    def on_pass(self, channel: events.Channel, prepared: events.Prepared) -> None:
        # Unless it has to send after all, nothing here takes memory that could start a
        # garbage collection.
        thread = self._thread(self._test)
        target = cast(_Channel, channel)
        seen, new, known, sender = cast(
            "tuple[_Clocks, _Clocks, Clock, Started]", prepared
        )
        if thread.full is not known:
            self.on_send(channel)  # what the thread has learned since belongs to it
            return
        target.sender = sender
        # So does what it has done since. These keys are there already.
        new.full[thread.id] = new.handed[thread.id] = thread.step
        thread.step += 1
        if seen.generation <= new.generation and seen.later.setdefault(0, new) is new:
            target.clocks = new
        else:  # others have handed over since `on_prepare`
            target.passed[id(new)] = new

    def on_receive(self, channel: events.Channel, start: bool = False) -> None:
        thread = self._thread(self._test)
        busy = thread.busy
        try:
            thread.busy = True
            source = cast(_Channel, channel)
            if source.passed:
                source.take_in()
            clocks = source.newest()
            if clocks.generation == thread.generation:
                _learn(thread, clocks.full, clocks.handed)
            # Only this event tells who started a thread. What the thread did before,
            # such as in a finalizer that ran first, does not count against it.
            if start:
                thread.born = source.sender
        finally:
            thread.busy = busy

    def take_races(self) -> list[Race]:
        found, races = self._test.races, list[Race]()
        while True:
            try:
                races.append(found.popleft())
            except IndexError:
                return races

    def end_test(self) -> None:
        old = self._test
        # One store: a thread sees the old test or the new one, never parts of both.
        self._test = new = _Test(next(_numbers))
        # Found, not yet taken. What an event of the ended test finds later is not told.
        while old.races:
            new.races.append(old.races.popleft())
        for shard in old.shards:
            # Empty tables would count towards how much waits.
            if shard.owners:
                self._old.append(shard.owners)
            if shard.strong:
                self._waiting.append(shard.strong)
            # A thread that is in an event still holds `old`. It must not be the one to
            # free these, because it may hold a lock that a finalizer needs.
            shard.strong = {}
        for reference in self._threads.copy().values():
            idle = reference()
            if idle is not None and idle.generation != new.number:
                # An idle thread would otherwise keep these objects alive.
                _keep_back(self._waiting, [key for _, key in idle.reads.copy()])
                idle.reads = {}
                idle.latest = {}
        thread = self._thread(new)
        # A lock acquired since the last test ended is one that this test left held.
        since, thread.test_began = thread.test_began, thread.order
        if thread.busy:
            return
        try:
            thread.busy = True
            self._tidy()
            if _holds_a_lock(thread, since):
                _move(self._waiting, self._postponed)
                _move(self._old, self._postponed_old)
            else:
                if not _holds_a_lock(thread, 0):
                    _move(self._postponed, self._waiting)
                    _move(self._postponed_old, self._old)
                self._free()
        finally:
            thread.busy = False

    def on_fork(self) -> None:
        self._forked = True
        # An object that is let go of below can be referred to by garbage alone, which
        # the parent finalizes: a dict in which an object keeps its own methods, for
        # one. So what exists now is not collected here. Frozen first, because a
        # collection can run at any point from here on.
        _freeze()
        # What this test is using is let go of. A key that keeps an object alive, and
        # what an earlier test left, stay: to tell those apart takes going through all
        # that the core holds, which after a long test costs each child seconds.
        # The dicts are read as the collector reads them, without their locks. To copy
        # or loop over one takes its lock, and a thread that the child didn't inherit
        # may have been handed that: the child would wait for good.
        for each in _referents(*[shard.strong for shard in self._test.shards]):
            # One reference is in `each`, one is the argument of `getrefcount`.
            if type(each) is _Strong and _refcount(each.target) > 2:
                each.target = None

    def close(self) -> None:
        if self._forked:
            # Shutting Python down would free what is still held here. Finalizers that
            # the parent runs would run again then, or wait for a lock that a thread
            # held that the child didn't inherit. Not done at the fork, where the import
            # that this needs can wait for one too.
            _never_free(self)
            return
        thread = self._thread(self._test)
        thread.test_began = 0  # any lock that is still held counts now
        self.end_test()
        if self._postponed or self._postponed_old:
            # Shutting Python down would free these, and their finalizers would wait
            # for the lock then.
            _never_free(self._postponed, self._postponed_old)

    def _thread(self, test: _Test) -> _Thread:
        """Return the current thread, ready for `test`."""
        thread: _Thread | None = getattr(self._local, "thread", None)
        if thread is None:
            # A context can be copied to another thread, so the identifier counts.
            ident, ending = self._ending.get((0, None))
            if ident == get_ident():
                thread = ending
        if thread is None:
            new = _Thread(test.number, self._threads, self._waiting)
            # A finalizer can run just before this and make one first.
            thread = cast(_Thread, self._local.__dict__.setdefault("thread", new))
            self._threads[thread.id] = _weak(thread)
        elif thread.generation != test.number and not thread.busy:
            self._start_over(thread, test.number)
        return thread

    def _start_over(self, thread: _Thread, generation: int) -> None:
        # No call until the new generation is stored, so that a finalizer's event finds
        # this thread either untouched or ready. It may have run just before this.
        if thread.generation == generation:
            return
        reads = thread.reads
        thread.reads, thread.latest = {}, {}
        thread.full, thread.handed = {}, {}
        thread.cleanup_size = CLEANUP_SIZE
        # It was there when the test began. This also keeps the chain of starts short.
        thread.born = ()
        # Last, so that all of this is done again if an exception cuts it short.
        thread.generation = generation
        # `end_test` has emptied these, unless the thread was in an event just then.
        if reads:
            self._waiting.append(reads)

    def _tidy(self) -> None:
        """Keep back what the entries of dead objects still refer to."""
        while True:
            try:
                entry = self._dead.popleft()
            except IndexError:
                return
            if entry is not None:
                _keep_back(self._waiting, list(entry.locations.copy()))

    def _drop(self, owners: dict[int, _Owner], address: int) -> None:
        entry = owners.pop(address, None)
        if entry is not None:
            _keep_back(self._waiting, list(entry.locations.copy()))

    def _free(self) -> None:
        """Let go of what has waited. Finalizers of the program run here."""
        while True:
            try:
                # The weak references in a table refer back to it. Emptying it here
                # keeps the garbage collector from picking the moment.
                self._old.popleft().clear()
            except IndexError:
                break
        # Only what waits by now. Threads that outlive the test can add to this faster
        # than it is emptied, above all while finalizers run.
        for _ in range(len(self._waiting)):
            try:
                self._waiting.popleft()
            except IndexError:
                return

    def _read(
        self,
        test: _Test,
        thread: _Thread,
        owner: object,
        key: Key,
        site: int,
        call: Hashable | None,
    ) -> None:
        # The read can be the use that ends a check-then-use sequence.
        sequence = self._sequence(thread, owner, key, site, call)
        if sequence is not None or site in self._checks:
            self._access(test, thread, owner, key, site, sequence, None)
        slot = (id(owner), key)
        reads = thread.reads.get(slot)
        if reads is None or reads.owner() is not owner:
            reference = self._reference(test, owner)
            if reference is None:
                if call is not None:
                    # What an earlier call read here must not pass for this one's.
                    thread.latest.pop((call, site), None)
                return
            self._clean_up_reads(thread)
            reads = thread.reads[slot] = _Reads(reference)
        thread.order += 1
        reads.by_site[site] = _Read(site, thread)
        if call is not None:
            thread.latest[call, site] = reads

    def _send(self, thread: _Thread, target: _Channel, hand_off: bool) -> None:
        full = {**thread.full, thread.id: thread.step}
        handed = {**thread.handed, thread.id: thread.step} if hand_off else {}
        target.add(thread.generation, full, handed)
        thread.step += 1

    @property
    def _shards(self) -> list[_Shard]:
        return self._test.shards

    def _reference(self, test: _Test, owner: object) -> Callable[[], object] | None:
        """Return a reference to `owner` that is good for as long as frayed needs it.

        None if it would have to keep `owner` alive, but too much waits to be freed.
        """
        try:
            return _weak(owner)
        except TypeError:
            return self._keep_alive(test.shard(id(owner)), owner)

    def _keep_alive(self, shard: _Shard, owner: object) -> _Strong | None:
        strong = shard.strong.get(id(owner))
        if strong is None:
            # Others change the deque, so its length is only rough. That will do.
            if len(self._waiting) >= MAX_WAITING:
                return None
            self._clean_up(shard)
            strong = shard.strong.setdefault(id(owner), _Strong(owner))
        return strong

    def _clean_up(self, shard: _Shard) -> None:
        """Forget objects that only frayed still refers to, and let them wait."""
        if len(shard.strong) < shard.cleanup_size:
            return
        for address, strong in shard.strong.copy().items():
            # One reference is in `strong`, one is the argument of `getrefcount`. If the
            # count is off because other threads are using the object, the worst
            # outcome is that some accesses are forgotten.
            if _refcount(strong.target) <= 2:
                self._waiting.append(strong.target)
                self._drop(shard.owners, address)
                shard.strong.pop(address, None)
                strong.target = None
        shard.cleanup_size = max(CLEANUP_SIZE, 2 * len(shard.strong))

    def _new_entry(self, shard: _Shard, owner: object) -> _Owner | None:
        address = id(owner)
        owners = shard.owners
        get: Callable[[], object] | None
        try:
            # Takes the entry out when the object dies, before its address can be used
            # again. Made of C functions only, so that nothing can interrupt it.
            popped = map(owners.pop, (address,), (None,), strict=True)
            get = _weak(owner, partial(next, map(self._dead.append, popped)))
        except TypeError:
            get = self._keep_alive(shard, owner)
            if get is None:
                return None
        entry = owners.setdefault(address, _Owner(get))
        while entry.get() is not owner:
            # Another thread can clean up just now and take the object for one that
            # nobody uses, if the count of its references is off for a moment. No entry
            # would match any more, and the search for one would never end.
            if get() is not owner:
                return None
            # Left over: forgetting an object was cut short, or the collector cleared
            # the reference without calling it back. Threads can find that at once, and
            # all of them have to go on with the same new entry.
            following = entry.later.setdefault(0, _Owner(get))
            _keep_back(self._waiting, list(entry.locations.copy()))
            if owners.get(address) is entry:
                owners[address] = following
            entry = following
        return entry

    def _clean_up_reads(self, thread: _Thread) -> None:
        """Forget reads of dead objects."""
        if len(thread.reads) < thread.cleanup_size:
            return
        alive, dead = {}, []
        for slot, reads in thread.reads.copy().items():
            if reads.owner() is None:
                dead.append(slot[1])
            else:
                alive[slot] = reads
        _keep_back(self._waiting, dead)
        thread.reads = alive
        thread.latest = {
            at: reads
            for at, reads in thread.latest.copy().items()
            if reads.owner() is not None
        }
        thread.cleanup_size = max(CLEANUP_SIZE, 2 * len(alive))

    def _sequence(
        self,
        thread: _Thread,
        owner: object,
        key: Key,
        site: int,
        call: Hashable | None,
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
            # The analysis proves that this call ran the line of the read, but not that
            # it read this location there. What the line read last tells, if it was
            # tracked. It is not told apart if the call took another branch.
            if call is not None and thread.latest.get((call, candidate)) is not reads:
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
        test: _Test,
        thread: _Thread,
        owner: object,
        key: Key,
        site: int,
        sequence: _Sequence | None,
        effect: Effect | None,
    ) -> None:
        """Record this access, and look for races with what other threads did.

        `effect` is None for a read.
        """
        # With no other thread around, every later one is started after this access and
        # thereby ordered. It still has to be compared with threads that have ended.
        alone = _count() == 0
        shard = test.shard(id(owner))
        entry = shard.owners.get(id(owner))
        if entry is None or entry.get() is not owner:
            if alone:
                return
            entry = self._new_entry(shard, owner)
            if entry is None:
                return
        if not alone:
            # Recorded first and compared after: of two threads that are here at once,
            # at least one then sees what the other did.
            location = entry.locations.get(key)
            if location is None:
                location = entry.locations.setdefault(key, _Location())
            here = (thread.id, site)
            born = thread.born
            if sequence is not None:
                location.sequences[here] = sequence
            if effect is not None:
                location.writes[here] = (thread.step, born, thread.held, effect)
            elif site in self._checks:
                location.checks[here] = (thread.step, born, thread.held)
        found = list(self._races_of(entry, thread, key, site, sequence, effect))
        if found:
            self._report(found, owner, key, test.races)
        if test is not self._test:
            # The test has ended during this event. Dropping the entry here could free
            # what it refers to.
            self._waiting.append(entry)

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
                for (other, other_site), write in location.writes.copy().items():
                    step, born, held, other_effect = write
                    if other == thread.id or not _can_undo(sequence, other_effect):
                        continue
                    if sequence.keeps_out(held):
                        continue
                    if _was_helper(thread, start, other, step, born):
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
                for (other, check), (
                    step,
                    born,
                    held,
                ) in location.checks.copy().items():
                    if other == thread.id or check != start.site:
                        continue
                    if sequence.keeps_out(held):
                        continue
                    if _was_helper(thread, start, other, step, born):
                        continue
                    split = sequence.splits_a_lock(sequence.end_held)
                    if start.full.get(other, 0) < step or (
                        split and start.handed.get(other, 0) < step
                    ):
                        yield sequence, sequence.end, split
        # Sequences of others, and what this thread does after them.
        if key == ALL_ITEMS:
            # Only the items. `clear` leaves the attributes of a dict subclass alone.
            places = [
                location
                for place, location in entry.locations.copy().items()
                if type(place) is tuple
            ]
        else:
            location = entry.locations.get(key)
            places = [] if location is None else [location]
        for location in places:
            for (other, end), earlier in location.sequences.copy().items():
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
                # What this thread holds now, not what the writes above are taken to.
                if earlier.keeps_out(thread.held):
                    continue
                split = earlier.splits_a_lock(held)
                if thread.full.get(other, 0) < earlier.step or (
                    split and thread.handed.get(other, 0) < earlier.step
                ):
                    yield earlier, other_site, split

    def _report(
        self,
        found: list[tuple[_Sequence, int, bool]],
        owner: object,
        key: Key,
        races: deque[Race],
    ) -> None:
        name = _owner_name(owner, key)
        for s, other, split in found:
            races.append(Race(s.kind, s.start.site, s.end, other, split, name, key))


def _call(sender: FrameType) -> int | None:
    """Return what tells this call of the program's code from others: its frame.

    None if `sender` is not one of frayed's helpers. Others, such as the replay of a
    trace, have no calls to tell apart.
    """
    frame: FrameType | None = sender
    if not sender.f_code.co_filename.startswith(_PACKAGE):
        return None
    while frame is not None and frame.f_code.co_filename.startswith(_PACKAGE):
        frame = frame.f_back
    return id(frame)


def _was_helper(
    thread: _Thread, read: _Read, other: object, step: int, born: Started
) -> bool:
    """Whether `other` was started after `read`, and has since handed back its access.

    A thread that this one started and joined in the middle of a sequence did what it
    was asked to do, such as loading what was missing. So did the threads that such a
    one started. Threads that others started, or that were there already, are not
    helpers, even if this one has handed them something since.
    """
    if thread.handed.get(other, 0) < step:
        return False
    while born:
        starter, started_at, born = born
        if starter is thread.id:
            return started_at >= read.step
    return False


def _without(held: Held, lock: _Channel) -> Held:
    # Not written out where it is used: 3.14 leaves the loop of a comprehension inside
    # `try` outside the handler, so what a signal raises there skips the `finally`.
    return {other: number for other, number in held.items() if other is not lock}


def _holds_a_lock(thread: _Thread, since: int) -> bool:
    """Whether `thread` holds a lock that it acquired after what it numbered `since`.

    A lock that no longer exists does not count, because nobody can wait for it. If a
    finalizer of what waits to be freed needs a lock, that object keeps the lock alive.
    """
    # A `Lock` can be released by another thread, and `held` does not learn of that.
    return any(
        lock.holder is thread.id
        and number > since
        and (lock.lock is None or lock.lock() is not None)
        for lock, number in thread.held.items()
    )


def _move[T](source: deque[T], target: deque[T]) -> None:
    # One at a time, so that nothing is lost that a thread adds meanwhile.
    for _ in range(len(source)):
        target.append(source.popleft())


def _keep_back(waiting: deque[object], keys: list[Key]) -> None:
    """Let those of `keys` wait whose objects might be freed along with them."""
    for key in keys:
        if _holds_objects(key):
            waiting.append(key)


def _holds_objects(key: Key) -> bool:
    """Whether freeing `key` can free an object of the program."""
    if type(key) is tuple:
        return any(map(_holds_objects, key))
    return type(key) not in _VALUES and not issubclass(type(key), events.Weak)


def _never_free(*kept: object) -> None:
    """Keep `kept` and what it refers to until the process ends."""
    try:
        import ctypes  # only ever needed here
    except ImportError:  # Python was built without libffi
        print(
            "frayed: without ctypes, a finalizer that needs a lock that a test left"
            " held can hang the exit of Python.",
            file=sys.stderr,
        )
        return

    for each in kept:
        ctypes.pythonapi.Py_IncRef(ctypes.py_object(each))


def _owner_name(owner: object, key: Key) -> str:
    """Name the owner of a location for a report, without running user code."""
    # A closure variable lives in a cell. No class can be called `nonlocal`.
    if type(owner) is CellType:
        return "nonlocal"
    # A module owns its variables. So does a plain dict with a plain name as key, for a
    # module that is gone from `sys.modules`: the keys of a dict's items are tuples.
    names = owner
    if issubclass(type(owner), ModuleType):
        names = vars(ModuleType)["__dict__"].__get__(owner)
    if type(names) is dict and type(key) is str:
        module = names.get("__name__")
        if type(module) is str:
            return module
    named = owner if isinstance(owner, type) else type(owner)
    qualname: str = type.__dict__["__qualname__"].__get__(named)
    return qualname


def _can_undo(sequence: _Sequence, effect: Effect) -> bool:
    if sequence.same and effect is Effect.SAME:
        return False
    return sequence.kind is not SequenceKind.CHECK_THEN_USE or effect is Effect.REMOVE

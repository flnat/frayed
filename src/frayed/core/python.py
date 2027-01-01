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
code, which may need anything: a lock, a pooled connection, a set that is being looped
over. So while a test runs, only plain data is let go of, which runs no code. Everything
else waits for the end of its test, and longer if a lock that was taken during it still
is. What has to wait is bounded in number and in size. Above that no more objects are
kept for that test, and races on further ones are missed.

Without the GIL, only the thread that keeps an object lets go of it: CPython hands an
object that another thread drops back to the thread that made it, which then finalizes
it wherever it happens to be. A thread that waits keeps what it used in an ended test
until it runs again.

In the child of a fork the core frees none of them, because the parent does. It only
lets go of those that the child still uses, right at the fork. The garbage collector
leaves alone what exists by then, because one of them can be part of a cycle that is
garbage.
"""

import gc
import os
import sys
import sysconfig
import weakref
from _thread import _count, _local, get_ident
from collections import deque
from collections.abc import Callable, Hashable, Iterable, Iterator, Mapping
from contextvars import ContextVar
from enum import Enum, EnumType, Flag
from functools import partial
from itertools import chain, count, islice, repeat
from operator import ge
from types import CellType, FrameType, ModuleType
from typing import Any, cast

from frayed import collector
from frayed.core import events
from frayed.core.events import (
    ALL_ITEMS,
    CHECKED_VALUE,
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
_sizeof = sys.getsizeof
_weak = weakref.ref
_weak_count = weakref.getweakrefcount
_freeze = gc.freeze
_getpid = os.getpid
_referents = gc.get_referents

_FREE_THREADED = bool(sysconfig.get_config_var("Py_GIL_DISABLED"))

# Neither is changed once shared, so taking a snapshot is just keeping a reference.
type Clock = dict[object, int]
# lock -> number of the acquisition
type Held = dict[_Channel, int]
# Who started a thread: the identity of that thread, its step at the start, who started
# it, and the `_Thread.id` under which it is found. Empty for a thread that was there
# already.
type Started = tuple[object, int, Started, object] | tuple[()]

SHARDS = 64
# Leftovers of dead objects are looked for when a collection has grown to this size, or
# by this much since the last look.
CLEANUP_SIZE = 64
# The thread that keeps objects alive looks at those that the program still referred to
# the last time only once there are this many, or twice as many as then.
AGED = 4 * CLEANUP_SIZE
# How many identities the tasks of one function take in turn on one worker of a pool,
# and how many functions a worker tells apart. More of either find more and cost more.
SLOTS = 2
WORKS = 8
# How many identities of workers that have ended a task looks at before it gets a new
# one, and how many of threads that have ended a new thread looks at
TRIES = 16
# A thread that ends hands over its own steps up to this many further, for what
# finalizers of its thread-local data still send. A thread that is given its identity
# goes on counting above them.
AFTER_ITS_END = 1 << 32
# The keys of a dict are looked through for dead ones once there are this many, or eight
# times as many as were there after the last time
SWEEP = 64
# About this many of them, spread over all, are looked at first. With none of those
# dead, too few are for a walk through all to pay.
PROBE = 16
# While this many things wait for their test to end, no more objects are kept alive.
# Missing a race is better than keeping ever more of a long test in memory.
MAX_WAITING = 10_000
# Nor for the rest of a test that has dropped this many objects that are more than plain
# data, and have to wait for its end,
MAX_DEAD = 500
# or ones that take about this much memory.
MAX_DEAD_BYTES = 256 * 2**20
# How many objects are kept because a value in them was looked at, and how much memory
# those that were dropped may take. Unlike above, the number includes those that the
# program still uses: there can be very many, and what is in slots can't be measured.
MAX_LOOKED = 250
MAX_LOOKED_BYTES = MAX_DEAD_BYTES // 2
# How many values of one of them are looked at to tell its size
_LOOKED_AT = 32
# Clocks with more threads than this are asked at once, in C, whether one has all that
# the other has, which is often so. Up to here, merging them one by one costs as little.
CROWD = 8


def _addresses(*types: type) -> frozenset[int]:
    """Stand for `types`, which others are compared with by address: a metaclass of the
    program can define `__eq__` and `__hash__`.
    """
    return frozenset(map(id, types))


# What `runtime` puts into a key as it is. Anything else in a key refers to an object.
_VALUES = _addresses(str, bytes, int, float, bool, type(None))
# Code in files below this is frayed's own.
_PACKAGE = os.path.dirname(os.path.dirname(__file__)) + os.sep
# Numbers the tests of all cores of this process: a lock or a queue can be used in a run
# and in one inside it, and each of the two has to tell what the other one left there
# from its own. Made in C, so that no two tests get the same.
_numbers = count(1)
# Types whose size takes no code of the program to tell, and whose end runs none if
# what is in them is of these too
_SIZED = _addresses(
    str, bytes, bytearray, int, float, dict, list, tuple, set, frozenset
)
# Those of them that hold other objects, and a cell, which holds one
_HOLDING = _addresses(dict, list, tuple, set, frozenset, CellType)
# Those of these that are iterated over as they are
_ITERATED = _addresses(list, tuple, set, frozenset)
# Those of these that nobody can change
_UNCHANGING = _addresses(tuple, frozenset)
# Those of these that can have weak references, whose callbacks run as they go
_WEAKLY = _addresses(set, frozenset)
# What makes no new member for a value that a `Flag` or another enum doesn't have, or
# keeps the one that it makes
_MISSING = (Enum.__dict__["_missing_"], Flag.__dict__["_missing_"])


# An identity that tasks of one worker take in turn: itself, the step that the next of
# them starts at, the step of the last access that the one before recorded, and the work
# of that one.
type _Slot = tuple[object, int, int, int | None]
# What a worker was before the task that it runs: who, its step, its clocks and who
# started it
type _Base = tuple[object, int, Clock, Clock, Started]
# The identity of a thread that has ended, the last step that it handed over, and what
# had started it
type _Ended = tuple[object, int, Started]


# Those of the threads that the child of a fork didn't inherit. See `_Thread.__del__`.
_lost: list[_Thread] = []


class _Thread:
    __slots__ = (
        "__weakref__",
        "base",
        "before",
        "born",
        "busy",
        "cleanup_size",
        "depths",
        "ended",
        "floor",
        "full",
        "generation",
        "handed",
        "held",
        "id",
        "joined",
        "last",
        "latest",
        "looking",
        "age_at",
        "aged",
        "dead",
        "me",
        "mine",
        "nested",
        "offered",
        "order",
        "process",
        "read_at",
        "reads",
        "serial",
        "since",
        "slots",
        "stale",
        "stale_bytes",
        "start",
        "step",
        "test_began",
        "took",
        "threads",
        "waiting",
        "work",
    )

    def __init__(
        self,
        generation: int,
        threads: dict[object, weakref.ref[_Thread]],
        waiting: deque[object],
        ended: deque[_Strong],
    ) -> None:
        # Unique for as long as a clock mentions it, without a counter to share.
        self.id = object()
        # Who its accesses and hand-offs are: the thread itself, a thread that ended
        # before it and whose identity it goes on with, or the task that a worker of a
        # pool runs. Locks and what keeps objects alive go by `id`.
        self.me = self.id
        # A worker of a pool, see `on_worker_starts`: what it was given when it started,
        # until it is ready; then what its tasks start with; the identities that they
        # take in turn, the one used longest ago first.
        self.serial = False
        self.before: tuple[Clock, Clock] | None = None
        self.start: tuple[Clock, Clock] | None = None
        self.slots: list[_Slot] = []
        # While it runs a task: what it was before, how many more tasks run inside that
        # one, whether it comes after all that the thread has run, and its work
        self.base: _Base | None = None
        self.nested = 0
        self.joined = False
        self.work: int | None = None
        # Reads with an `order` up to this are of earlier tasks, and start nothing.
        self.floor = 0
        # The step of the last access that was recorded
        self.last = 0
        self.threads = threads
        self.waiting = waiting
        self.ended = ended
        self.generation = generation
        self.step = 1
        # Numbers the reads and acquisitions of this thread.
        self.order = 0
        # `order` when this thread last ended a test.
        self.test_began = 0
        # The step of its last read that is in `reads`
        self.read_at = 0
        # The first step of a thread that took over the identity of one that had ended,
        # which recorded its accesses below this. 0 for any other thread.
        self.since = 0
        # What it took over, as it was in `_Test.finished`
        self.took: _Ended | None = None
        # Whether its identity is there for others to take
        self.offered = False
        self.full: Clock = {}
        self.handed: Clock = {}
        # Who started this thread. Empty if nothing that frayed saw did.
        self.born: Started = ()
        self.held: Held = {}
        # How often each held lock was acquired, for `RLock`.
        self.depths: dict[_Channel, int] = {}
        # (owner id, key) -> what this thread read there
        self.reads: dict[tuple[int, Key], _Reads] = {}
        # (call, site) -> the one of these that the call read last at that site. Without
        # a call, any read can start a sequence, so each has an entry of its own.
        self.latest: dict[tuple[Hashable, int], _Reads] = {}
        self.cleanup_size = CLEANUP_SIZE
        # The objects that this thread keeps alive for frayed. Of this test: those kept
        # since the last look, those that the program referred to then, and those that
        # it has dropped. Of ended tests: what it had dropped and, without the GIL, has
        # not let go of yet, and about how much memory that takes.
        self.mine: list[_Strong] = []
        self.aged: list[_Strong] = []
        self.dead: list[_Strong] = []
        self.stale: deque[_Strong] = deque()
        self.stale_bytes = 0
        # Those of the above that are being looked at, for `on_fork`
        self.looking: list[_Strong] = []
        self.age_at = AGED
        # The process that the thread runs in
        self.process = _getpid()
        # True while this thread is inside the core. A finalizer or a signal handler
        # can run there and send events of its own: its accesses are ignored, while
        # acquisitions, releases and hand-offs still count.
        self.busy = False

    def __del__(self) -> None:
        if not hasattr(self, "busy"):
            return  # an exception cut `__init__` short
        if _getpid() != self.process:
            # The child of a fork does this for the threads that it didn't inherit,
            # before it runs any handler. One of them may have been handed a lock that
            # is taken below: the child would wait for good. So it is kept as it is,
            # where `on_fork` and `close` find it.
            _lost.append(self)
            return
        # The thread has ended. Its reads can hold the last reference to a key.
        _keep_back(self.waiting, [key for _, key in self.reads.copy()])
        # Another thread looks after what it kept alive.
        self.ended.extend([*self.mine, *self.aged, *self.dead, *self.stale])
        self.threads.pop(self.id, None)

    def hand_over(self, generation: int) -> list[_Strong]:
        """What this thread keeps alive of the tests before `generation`, which it then
        no longer does.
        """
        kept = list[_Strong]()
        # Emptied, not replaced: with the GIL, the thread can be in `_start_over`. What
        # it still adds would go with a deque that nobody has any more, in the middle of
        # its event.
        while self.stale:
            try:
                kept.append(self.stale.popleft())
            except IndexError:  # the thread got here too
                break
        self.stale_bytes = 0
        if self.generation != generation:
            # It has not gone on to the new test, so all of it is of earlier ones.
            kept += [*self.mine, *self.aged, *self.dead]
            self.mine, self.aged, self.dead = [], [], []
            self.age_at = AGED
        return kept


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


# Those that can let a write come between the two uses of a sequence, and those that
# keep one out, see `_Sequence.find_locks`
type _Locks = tuple[tuple[_Channel, ...], tuple[_Channel, ...]]


class _Sequence:
    __slots__ = ("end", "end_held", "kind", "locks", "same", "start", "step")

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
        self.locks: _Locks | None = None

    def find_locks(self) -> _Locks:
        """The locks that a write of another thread is asked about, once for the
        sequence: there can be an entry for every thread to compare it with.

        A write fits between the two uses if it holds one of the first. Those are the
        locks that both uses had and that order, if each of them was taken again in
        between. A lock that does not order neither splits a sequence nor keeps one
        whole there. A write is kept out if it holds one of the second, which were held
        all along and don't order. The clocks tell that of the others.
        """
        before, after = self.start.held, self.end_held
        both = [lock for lock in before if lock.orders and lock in after]
        broken = tuple(both)
        if any(before[lock] == after[lock] for lock in both):
            broken = ()
        kept = tuple(
            lock
            for lock in before
            if not lock.orders and before[lock] == after.get(lock)
        )
        self.locks = broken, kept
        return self.locks


class _Location:
    __slots__ = ("checks", "newest", "sequences", "split", "writes")

    def __init__(self) -> None:
        # The step of each thread as it last added to one of the three below
        self.newest: Clock = {}
        # Whether a write can get into one of the sequences here under a lock that both
        # of its uses took. Else none gets into one that the clocks have ordered.
        self.split = False
        # Each by (thread id, site), with only the latest one there.
        # But for what `_keep_earlier` keeps, where the second part says more than the
        # site, which is then its first value
        self.writes: dict[tuple[object, object], tuple[int, Started, Held, Effect]] = {}
        # But for `_GONE` and what is kept, where the second part says more
        self.sequences: dict[tuple[object, Hashable], _Sequence] = {}
        # The reads that can start a check-then-act sequence.
        self.checks: dict[tuple[object, object], tuple[int, Started, Held]] = {}


class _Gone(events.Weak):
    """Stands where a key stands, for the items whose keys are gone. No access names
    it, so only `clear` compares with what is there.
    """

    __slots__ = ()

    def gone(self) -> bool:
        return False


_GONE: Key = (_Gone(),)


class _Owner:
    __slots__ = ("get", "later", "locations", "sweep_at")

    def __init__(self, get: Callable[[], object]) -> None:
        self.get = get
        self.locations: dict[Key, _Location] = {}
        # The number of locations at which they are looked through for dead keys
        self.sweep_at = SWEEP
        # What takes over the address, once this entry is found to be left over.
        self.later: dict[int, _Owner] = {}


class _Strong:
    """Keeps an object without weak-reference support, so its address isn't reused.

    There is only one per object, so the object is garbage once this is its last
    reference.

    Only the thread that keeps it looks at `target`, except to find that it is what the
    thread is using itself. A look is a reference for a moment. If the keeper lets go
    just then, the other thread is left with the object, and finalizes it wherever it
    is. What concerns other threads is in `gone`.
    """

    __slots__ = ("dropped", "gone", "looked", "target")

    def __init__(self, target: object) -> None:
        self.target: object = target
        self.gone = False
        # The number of the test in whose room for looks it has a place, as it was kept
        # for a look at a value in it. Else 0.
        self.looked = 0
        # Whether the program is known to refer to it no longer, so that it waits.
        self.dropped = False

    def __call__(self) -> object:
        return self.target

    def let_go(self) -> None:
        self.gone = True
        self.target = None  # if it was the last reference, finalizers run here


class _Shard:
    __slots__ = ("owners", "strong")

    def __init__(self) -> None:
        self.owners: dict[int, _Owner] = {}
        self.strong: dict[int, _Strong] = {}


class _Test:
    """What belongs to one test. An event looks it up once, and stays with it."""

    __slots__ = (
        "dropped",
        "dropped_bytes",
        "finished",
        "home",
        "looked",
        "looked_bytes",
        "number",
        "races",
        "retired",
        "shards",
        "shared",
    )

    def __init__(self, number: int) -> None:
        # Each test of each core has its own, and a later one is higher. Clocks of
        # another number count as empty: they could only order accesses that are
        # forgotten by now, or that another core was told about.
        self.number = number
        self.shards = [_Shard() for _ in range(SHARDS)]
        # Its own, so that what is found once it has ended is not told to the next one.
        # Each is here once until it is taken, however often it is found: by the two
        # sites of its sequence, the other one, whether a lock is split, and the owner.
        self.races: dict[tuple[int, int, int, bool, str], Race] = {}
        # The identities of workers that have ended, for the tasks of others
        self.retired: deque[_Slot] = deque()
        # Those of threads that have ended, for threads that are started later
        self.finished: deque[_Ended] = deque()
        # How many objects that wait for this test to end the program has dropped in it,
        # and about how much memory they take. Roughly, as threads add at once.
        self.dropped = 0
        self.dropped_bytes = 0
        # The same for objects that are kept only because the program looked at a value
        # in them, but with those that it still uses. They have a room of their own, or
        # many looks would leave none for the others.
        self.looked = 0
        self.looked_bytes = 0
        # The thread that the test runs in, and whether another one can have a part in
        # it: it was started, used something that is tracked, or was there as the test
        # handed something over. One that only exists or takes locks of its own, as in
        # each worker of pytest-xdist, does not count.
        self.home = get_ident()
        self.shared = False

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
    # Often `b` has all that `a` has: what a thread knows as it lets go of a lock, or
    # what the lock holds that it takes next. Clocks grow with the threads.
    if len(a) > CROWD:
        in_b = map(b.get, a, repeat(0))
        if all(map(ge, in_b, a.values(), strict=True)):
            return b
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
        # The sites of sequences that are only about what a check found of a value.
        self._looks: set[int] = set()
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
        # What threads that have ended kept alive, and how much of it there may be
        # before it is looked at.
        self._ended: deque[_Strong] = deque()
        self._look_at_ended = CLEANUP_SIZE
        # Whether a limit ever left an object out.
        self._limited = False
        # Whether this core is being closed.
        self._closing = False

    def register(self, sequences: Mapping[int, Starts]) -> None:
        others = set[int]()
        for end, starts in sequences.items():
            self._starts[end] = starts
            for site, kind in starts.items():
                if kind is SequenceKind.CHECK_THEN_ACT:
                    self._checks.add(site)
                if kind in CHECKED_VALUE:
                    self._looks.update((site, end))
                else:
                    others.update((site, end))
        self._looks -= others

    def new_channel(self, lock: object | None = None, orders: bool = True) -> _Channel:
        return _Channel(lock, orders)

    # In every event, `busy` is set inside the `try`, so that an exception raised at any
    # point leaves the thread as it was.

    def leaves_out(self, site: int) -> bool:
        """Whether a read at `site` can be left out: it only looks at a value, and the
        test has had no other thread yet that could undo what is found.
        """
        if site not in self._looks:
            return False
        test = self._test
        if not test.shared and get_ident() != test.home:
            test.shared = True  # this may be all that the thread ever does
        return not test.shared

    def on_read(
        self, owner: object, key: Key, site: int, call: Hashable | None = None
    ) -> None:
        test = self._test
        thread = self._thread(test)
        if thread.busy:
            return
        if not test.shared and get_ident() != test.home:
            test.shared = True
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
        if not test.shared and get_ident() != test.home:
            test.shared = True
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
        test = self._test
        thread = self._thread(test)
        busy = thread.busy
        try:
            thread.busy = True
            self._ending.set((get_ident(), thread))
            # Every step, also those still to come: finalizers of the thread's local
            # data run after this, and whoever receives it comes after them too.
            last = thread.step + AFTER_ITS_END
            every = {thread.me: last}
            cast(_Channel, channel).add(
                thread.generation, {**thread.full, **every}, {**thread.handed, **every}
            )
            # A worker runs no more tasks, so others can take over its identities.
            slots, thread.slots = thread.slots, []
            for slot in slots:
                test.retired.append(slot)
            # Once: a run inside a run tells it twice, and two threads that run at once
            # must not get the same identity.
            if thread.base is None and not thread.offered:
                thread.offered = True
                test.finished.append((thread.me, last, thread.born))
        finally:
            thread.busy = busy

    def on_send(self, channel: events.Channel) -> None:
        test = self._test
        thread = self._thread(test)
        if not test.shared and get_ident() == test.home and _count() > 0:
            test.shared = True
        busy = thread.busy
        try:
            thread.busy = True
            target = cast(_Channel, channel)
            target.sender = (thread.me, thread.step, thread.born, thread.id)
            self._send(thread, target, hand_off=True)
        finally:
            thread.busy = busy

    def on_prepare(self, channel: events.Channel) -> events.Prepared:
        test = self._test
        thread = self._thread(test)
        if not test.shared and get_ident() == test.home and _count() > 0:
            test.shared = True
        busy = thread.busy
        try:
            thread.busy = True
            known = thread.full, thread.handed
            full = {**known[0], thread.me: thread.step}
            handed = {**known[1], thread.me: thread.step}
            target = cast(_Channel, channel)
            if target.passed:  # so that no more wait there than threads `put` at once
                target.take_in()
            seen = target.newest()
            if seen.generation == thread.generation:
                full, handed = _merge(seen.full, full), _merge(seen.handed, handed)
            # Made here, as a tuple takes memory. The step is the one of now: no thread
            # takes over from what a `put` hands over, so nothing asks for it.
            sender = (thread.me, thread.step, thread.born, thread.id)
            return seen, _Clocks(thread.generation, full, handed), known, sender
        finally:
            thread.busy = busy

    def on_pass(self, channel: events.Channel, prepared: events.Prepared) -> None:
        # Unless it has to send after all, nothing here takes memory that could start a
        # garbage collection.
        thread = self._thread(self._test)
        target = cast(_Channel, channel)
        seen, new, known, sender = cast(
            "tuple[_Clocks, _Clocks, tuple[Clock, Clock], Started]", prepared
        )
        # Both: a hand-off can tell what the thread knew by a lock already, and `full`
        # can be the very clock again that the lock holds, see `_merge`.
        if thread.full is not known[0] or thread.handed is not known[1]:
            self.on_send(channel)  # what the thread has learned since belongs to it
            return
        target.sender = sender
        # So does what it has done since. These keys are there already.
        new.full[thread.me] = new.handed[thread.me] = thread.step
        thread.step += 1
        if seen.generation <= new.generation and seen.later.setdefault(0, new) is new:
            target.clocks = new
        else:  # others have handed over since `on_prepare`
            target.passed[id(new)] = new

    def on_receive(self, channel: events.Channel, start: bool = False) -> None:
        test = self._test
        thread = self._thread(test)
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
                test.shared = True
                thread.born = source.sender
                if test.finished:
                    self._go_on_as_one_that_ended(thread, test.finished)
        finally:
            thread.busy = busy

    # A task of a pool is a thread of its own, see `events.Core`. It runs with a new
    # identity, clocks and calls, while its worker waits in `base`.

    def on_worker_starts(self, serial: bool) -> None:
        test = self._test
        thread = self._thread(test)
        busy = thread.busy
        try:
            thread.busy = True
            thread.serial = serial
            thread.start, thread.slots = None, []
            self._give_back(thread, test.finished)
            thread.before = (thread.full, thread.handed)
        finally:
            thread.busy = busy

    def on_worker_ready(self) -> None:
        thread = self._thread(self._test)
        before = thread.before
        if before is not None:
            full, handed = before
            # An entry can stand for all the threads that had an identity in turn. So
            # if the worker started out knowing an earlier one, and its initializer
            # hears of a later one, its tasks come after both: they miss a race with the
            # earlier one.
            thread.start = (
                _learned(thread.full, full),
                _learned(thread.handed, handed),
            )
            thread.before = None

    def on_begin_task(self, submitted: events.Channel, work: int | None) -> None:
        test = self._test
        thread = self._thread(test)
        start = thread.start
        if start is None:  # a thread of its own, such as that of a custom executor
            self.on_receive(submitted)
            return
        if thread.base is not None:  # a task inside a task
            thread.nested += 1
            self.on_receive(submitted)
            return
        busy = thread.busy
        try:
            thread.busy = True
            # What the worker did on its own, in its initializer and in finalizers
            # between tasks, comes before the task.
            own = {thread.me: thread.step}
            full, handed = _merge(start[0], own), _merge(start[1], own)
            thread.base = (
                thread.me,
                thread.step + 1,
                thread.full,
                thread.handed,
                thread.born,
            )
            thread.full, thread.handed, thread.born = full, handed, ()
            thread.latest, thread.floor = {}, thread.order
            thread.nested, thread.joined, thread.last = 0, False, 0
            self.on_receive(submitted, start=True)
            thread.born = _without_repeats(thread.born)
            # The tasks of a pool with one worker run in order, so each comes after all
            # that the ones before it knew: what one was given, the next can find.
            # So does a task that runs under a lock which an earlier one took, or the
            # next to take the lock would not learn what that one did under it.
            if thread.serial or _holds_a_lock(thread, 0):
                _join(thread)
            _place(thread, work, test.retired)
        finally:
            thread.busy = busy

    def on_end_task(self) -> None:
        thread = self._thread(self._test)
        if thread.nested:
            thread.nested -= 1
            return
        base = thread.base
        if base is None:
            return
        busy = thread.busy
        try:
            thread.busy = True
            me, step, full, handed, born = base
            own = {thread.me: thread.step}
            full = _merge(full, _merge(thread.full, own))
            handed = _merge(handed, _merge(thread.handed, own))
            if thread.me is not me:  # unless it got none, as when `_place` failed
                thread.slots.append(
                    (thread.me, thread.step + 1, thread.last, thread.work)
                )
            thread.me, thread.step, thread.born = me, step, born
            thread.full, thread.handed = full, handed
            thread.latest, thread.floor, thread.base = {}, thread.order, None
        finally:
            thread.busy = busy

    def on_reach_own(self) -> None:
        thread: _Thread | None = getattr(self._local, "thread", None)
        if thread is None or thread.base is None or thread.joined:
            return
        _join(self._thread(self._test))

    def take_races(self) -> list[Race]:
        found = self._test.races
        # One at a time, so that one that is found meanwhile waits for the next call.
        return [race for spot in found.copy() if (race := found.pop(spot, None))]

    def begin_test(self) -> None:
        test = self._test
        thread = self._thread(test)
        thread.test_began = thread.order
        # What came since the last test was the work of plugins. pytest-xdist hands over
        # the next test then.
        test.home = get_ident()
        test.shared = False
        collector.test_began()

    def end_test(self) -> None:
        old = self._test
        # One store: a thread sees the old test or the new one, never parts of both.
        self._test = new = _Test(next(_numbers))
        # Found, not yet taken. What an event of the ended test finds later is not told.
        for spot in old.races.copy():
            if race := old.races.pop(spot, None):
                new.races[spot] = race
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
        # What the test kept alive. Without the GIL, only the thread that kept an object
        # lets go of it, so those of other threads that live on stay with them.
        ending: _Thread | None = self._local.__dict__.get("thread")
        ended: list[_Strong] = []
        for thread in self._living_threads():
            if thread is ending or not _FREE_THREADED:
                ended += thread.hand_over(new.number)
        # And what threads that have ended did.
        while self._ended:
            try:
                ended.append(self._ended.popleft())
            except IndexError:  # another thread took it
                break
        self._look_at_ended = CLEANUP_SIZE
        thread = self._thread(new)
        # A lock acquired since the last test ended is one that this test left held.
        since, thread.test_began = thread.test_began, thread.order
        # So is one that any other thread took during it, and still has.
        left = collector.test_ended()
        if self._closing:
            left = not collector.idle()  # any lock that is taken counts now
        if thread.busy:
            _set_aside(ended, self._postponed)
            return
        try:
            thread.busy = True
            self._tidy()
            if left or _holds_a_lock(thread, since):
                _move(self._waiting, self._postponed)
                _move(self._old, self._postponed_old)
                _set_aside(ended, self._postponed)
            else:
                if collector.idle() and not _holds_a_lock(thread, 0):
                    _move(self._postponed, self._waiting)
                    _move(self._postponed_old, self._old)
                self._free()
                for strong in ended:
                    strong.let_go()
        finally:
            thread.busy = False

    def on_fork(self) -> None:
        self._forked = True
        # An object that is let go of below can be referred to by garbage alone, which
        # the parent finalizes: a dict in which an object keeps its own methods, for
        # one. So what exists now is not collected here. Frozen first, because a
        # collection can run at any point from here on.
        _freeze()
        # What the child still uses is let go of, so that the child finalizes it as it
        # drops it. A key that keeps an object alive, and what an earlier test left in
        # its tables, stay: to tell those apart takes going through all that the core
        # holds, which after a long test costs each child seconds.
        #
        # Threads keep them, also those of earlier tests, which the tables of this one
        # don't have. Those of a thread that the child didn't inherit are with the
        # thread, or what it left behind as it went.
        for thread in self._living_threads():
            _let_go_of_what_is_in_use(
                thread.looking, thread.mine, thread.aged, thread.dead, thread.stale
            )
        _let_go_of_what_is_in_use(self._ended)

    def close(self) -> None:
        if self._forked:
            # Shutting Python down would free what is still held here. Finalizers that
            # the parent runs would run again then, or wait for a lock that a thread
            # held that the child didn't inherit. Not done at the fork, where the import
            # that this needs can wait for one too. A thread's lists are its own, so it
            # is kept as well.
            _never_free(self, *self._living_threads())
            return
        thread = self._thread(self._test)
        thread.test_began = 0  # any lock that is still held counts now
        self._closing = True
        self.end_test()
        if self._postponed or self._postponed_old:
            # Shutting Python down would free these, and their finalizers would wait
            # for the lock then.
            _never_free(self._postponed, self._postponed_old)
        # Other threads, which have not let go of what they kept alive. Without the GIL,
        # one that still runs would finalize it wherever it is just then, also under a
        # lock that the finalizer needs. So nobody does.
        for other in self._living_threads():
            ours = other is thread or not _FREE_THREADED
            if ours and collector.idle() and not _holds_a_lock(thread, 0):
                for strong in [*other.mine, *other.aged, *other.dead, *other.stale]:
                    strong.let_go()
            else:
                _never_free(other.mine, other.aged, other.dead, other.stale)

    def _go_on_as_one_that_ended(
        self, thread: _Thread, finished: deque[_Ended]
    ) -> None:
        """Let a thread that has just been started take over the identity of one that
        has ended, and count on from its last step, if it comes after all of that one.
        Clocks and locations have an entry for each identity, so they grow with the
        threads that run at once, not with all that a test starts.

        That loses no race: whoever comes after the new thread comes after the old one.
        So where an entry of the new one stands for a like one of the old one, see
        `_keep_earlier`, a later access is ordered with the new one only if it was with
        the old one. Except that a helper is excused though nothing orders it before,
        see `_would_excuse`.
        """
        # Only one that has left nothing behind under its own identity
        if (
            thread.base is not None
            or thread.me is not thread.id
            or thread.step > 1
            or thread.last
            or thread.reads
        ):
            return
        for _ in range(min(TRIES, len(finished))):
            try:
                me, last, born = finished.pop()  # the one that ended last
            except IndexError:
                return
            if thread.handed.get(me, 0) >= last and not self._would_excuse(
                thread.born, born, me, last
            ):
                thread.step = thread.since = last + 1
                thread.me, thread.took = me, (me, last, born)
                return
            finished.appendleft((me, last, born))

    def _give_back(self, thread: _Thread, finished: deque[_Ended]) -> None:
        """Let a thread that has turned out to be a worker of a pool be itself again. It
        cannot go on under the identity that it took over: its tasks would come after
        all that the threads before it recorded under that one. If a finalizer has
        recorded something in it by now, that is what they do, and miss a race.
        """
        took = thread.took
        if took is None or thread.last:  # what it has recorded stays under it
            return
        unused = thread.step == thread.since
        thread.me, thread.step, thread.since, thread.took = thread.id, 1, 0, None
        # Else it has handed steps of it to others, which a later thread would repeat
        if unused:
            finished.append(took)

    def _would_excuse(
        self, born: Started, ended_born: Started, me: object, last: int
    ) -> bool:
        """Whether a thread that started the new one, or its starter, has read
        something between the start of the ended one and that of the new one that did
        not come after `last` of `me`. A write of the new one is excused for that read
        as a helper's, and it can come to stand for a like write of the ended one, which
        was none.
        """
        earlier = _starts_of(ended_born)
        # Only the threads that started one in the chain, and only as long as each is
        # still the one that it then was. Looking at all that there are would cost more
        # for every thread that stays.
        for identity, (start, ident) in _starts_of(born).items():
            reference = self._threads.get(ident)
            other = None if reference is None else reference()
            if other is None or other.me is not identity:
                continue
            after = earlier.get(identity, (0, None))[0]
            if other.read_at <= after:
                continue
            # Not all that it has read, which can be a lot: only what a call has read
            # last at a site can still start a sequence.
            for (_, site), reads in other.latest.copy().items():
                read = reads.by_site.get(site)
                if (
                    read is not None
                    and after < read.step <= start
                    and (read.full.get(me, 0) < last or read.handed.get(me, 0) < last)
                ):
                    return True
        return False

    def _living_threads(self) -> list[_Thread]:
        """The `_Thread`s that there still are, those of threads that ended too."""
        # The child of a fork reads the dict without its lock, as in
        # `_let_go_of_what_is_in_use`. Elsewhere others change it meanwhile.
        references = (
            _referents(self._threads) if self._forked else self._threads.copy().values()
        )
        found = []
        for reference in references:
            # `gc` lists the keys too.
            if type(reference) is _weak:
                thread = reference()
                if thread is not None:
                    found.append(thread)
        return found

    def _thread(self, test: _Test) -> _Thread:
        """Return the current thread, ready for `test`."""
        thread: _Thread | None = getattr(self._local, "thread", None)
        if thread is None:
            # A context can be copied to another thread, so the identifier counts.
            ident, ending = self._ending.get((0, None))
            if ident == get_ident():
                thread = ending
        if thread is None:
            new = _Thread(test.number, self._threads, self._waiting, self._ended)
            # A finalizer can run just before this and make one first.
            thread = cast(_Thread, self._local.__dict__.setdefault("thread", new))
            self._threads[thread.id] = _weak(thread)
        elif thread.generation != test.number and not thread.busy:
            self._start_over(thread, test.number)
        return thread

    def on_given_back(self) -> None:
        # Not at any event: a finalizer that runs right after the thread has taken
        # something can wait for good for another one of it.
        thread = self._thread(self._test)
        if thread.stale and not thread.busy and collector.idle(new_only=True):
            try:
                thread.busy = True
                self._drop_stale(thread)
            finally:
                thread.busy = False

    def _start_over(self, thread: _Thread, generation: int) -> None:
        # No call until the new generation is stored, so that a finalizer's event finds
        # this thread either untouched or ready. It may have run just before this.
        if thread.generation == generation:
            return
        reads, mine, aged, dead = thread.reads, thread.mine, thread.aged, thread.dead
        thread.reads, thread.latest = {}, {}
        thread.read_at = 0
        thread.took = None
        thread.mine, thread.aged, thread.dead = [], [], []
        thread.full, thread.handed = {}, {}
        thread.cleanup_size = CLEANUP_SIZE
        # It was there when the test began. This also keeps the chain of starts short.
        thread.born = ()
        # What a worker of a pool keeps of an earlier test counts as empty too.
        if thread.before is not None:
            thread.before = ({}, {})
        if thread.start is not None:
            thread.start, thread.slots = ({}, {}), []
        base = thread.base
        if base is not None:
            thread.base = (base[0], base[1], {}, {}, ())
        # Last, so that all of this is done again if an exception cuts it short.
        thread.generation = generation
        thread.age_at = AGED
        # Without the GIL, the end of the test left these to this thread.
        kept = _set_aside([*mine, *aged, *dead], thread.stale)
        thread.stale_bytes += kept  # read now, as the end of a test can have reset it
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
                waited = self._waiting.popleft()
            except IndexError:
                return
            if type(waited) is _Strong:
                waited.let_go()  # also if the history of a thread still refers to it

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
            reference = self._reference(test, owner, site in self._looks)
            if reference is None:
                if call is not None:
                    # What an earlier call read here must not pass for this one's.
                    thread.latest.pop((call, site), None)
                return
            self._clean_up_reads(thread)
            reads = thread.reads[slot] = _Reads(reference)
        thread.order += 1
        thread.read_at = thread.step
        reads.by_site[site] = _Read(site, thread)
        thread.latest[slot if call is None else call, site] = reads

    def _send(self, thread: _Thread, target: _Channel, hand_off: bool) -> None:
        full = {**thread.full, thread.me: thread.step}
        handed = {**thread.handed, thread.me: thread.step} if hand_off else {}
        target.add(thread.generation, full, handed)
        thread.step += 1

    @property
    def _shards(self) -> list[_Shard]:
        return self._test.shards

    def _reference(
        self, test: _Test, owner: object, look: bool = False
    ) -> Callable[[], object] | None:
        """Return a reference to `owner` that is good for as long as frayed needs it.

        None if it would have to keep `owner` alive, but too much waits to be freed for
        that. `look` says that only a value in it is looked at.
        """
        try:
            return _weak(owner)
        except TypeError:
            return self._keep_alive(test, owner, look)

    def _keep_alive(
        self, test: _Test, owner: object, look: bool = False
    ) -> _Strong | None:
        shard = test.shard(id(owner))
        strong = shard.strong.get(id(owner))
        if strong is None:
            thread = self._local.__dict__.get("thread")
            # Others change the deque, so its length is only rough. That will do.
            if (
                look
                and (test.looked >= MAX_LOOKED or test.looked_bytes >= MAX_LOOKED_BYTES)
                or test.dropped >= MAX_DEAD
                or test.dropped_bytes >= MAX_DEAD_BYTES
                or len(self._waiting) >= MAX_WAITING
                # Also for a thread that still keeps as much of ended tests: one that
                # never gives anything back would keep more with each test.
                or thread is not None
                and (
                    len(thread.stale) >= MAX_DEAD
                    or thread.stale_bytes >= MAX_DEAD_BYTES
                )
            ):
                # Stored once: a store takes the lock of the core, where `on_fork`
                # stores too, in a child that didn't inherit all threads.
                if not self._limited:
                    self._limited = True
                return None
            new = _Strong(owner)
            new.looked = test.number if look else 0
            strong = shard.strong.setdefault(id(owner), new)
            if strong is new and look:
                test.looked += 1
            if strong is new and thread is not None:
                thread.mine.append(new)
                if len(thread.mine) >= CLEANUP_SIZE:
                    self._sweep(thread)
                if len(self._ended) >= self._look_at_ended:
                    self._take_over(thread)
        return strong

    def _take_over(self, thread: _Thread) -> None:
        """Look after what threads that have ended kept alive. Threads that live for a
        moment, and there can be many, never get to look for themselves.
        """
        kept = []
        while self._ended:
            try:
                kept.append(self._ended.popleft())
            except IndexError:  # another thread took it
                break
        thread.looking = kept
        self._look_at(thread, kept)
        thread.looking = []
        self._look_at_ended = len(self._ended) + CLEANUP_SIZE

    def _sweep(self, thread: _Thread) -> None:
        """Look for objects that only frayed refers to among those that this thread
        keeps alive: among the new ones each time, and now and then among the others.
        """
        thread.looking, thread.mine = thread.mine, []
        self._look_at(thread, thread.looking)
        if len(thread.aged) >= thread.age_at:
            thread.looking, thread.aged = thread.aged, []
            self._look_at(thread, thread.looking)
            thread.age_at = max(AGED, 2 * len(thread.aged))
        thread.looking = []

    def _look_at(self, thread: _Thread, strongs: list[_Strong]) -> None:
        """Forget those that only frayed refers to. Plain data is let go of at once. The
        end of anything else can run code of the program, so it waits for the end of
        the test.
        """
        test = self._test
        for strong in strongs:
            if strong.target is None:
                continue
            if strong.dropped:  # found before, by a thread that has ended
                thread.dead.append(strong)
                continue
            # One reference is in `strong`, one is the argument of `getrefcount`. If the
            # count is off because other threads are using the object, the worst outcome
            # is that some accesses are forgotten.
            if _refcount(strong.target) > 2:
                thread.aged.append(strong)
                continue
            address = id(strong.target)
            shard = test.shard(address)
            if shard.strong.get(address) is strong:
                self._drop(shard.owners, address)
                shard.strong.pop(address, None)
            size, plain = _size(strong.target)
            if plain:
                strong.let_go()
                # One that an ended test kept has no place here to give up.
                if strong.looked == test.number:
                    test.looked -= 1
            else:
                strong.dropped = True
                thread.dead.append(strong)
                if strong.looked:
                    test.looked_bytes += size
                else:
                    test.dropped += 1
                    test.dropped_bytes += size

    def _drop_stale(self, thread: _Thread) -> None:
        """Let go of what `thread` kept of ended tests. Finalizers of the program run
        here, so no lock may be taken.
        """
        # A lock that was taken before the last test ended and still is, such as one
        # that a service holds as long as it runs, is not waited for.
        while (
            thread.stale
            and collector.idle(new_only=True)
            and not _holds_a_lock(thread, 0)
        ):
            try:
                thread.stale.popleft().let_go()
            except IndexError:  # a finalizer got here too
                break
        if not thread.stale:
            thread.stale_bytes = 0

    def reached_a_limit(self) -> bool:
        return self._limited

    def _new_entry(self, test: _Test, owner: object) -> _Owner | None:
        address = id(owner)
        owners = test.shard(address).owners
        get: Callable[[], object] | None
        try:
            # Takes the entry out when the object dies, before its address can be used
            # again. Made of C functions only, so that nothing can interrupt it.
            popped = map(owners.pop, (address,), (None,), strict=True)
            get = _weak(owner, partial(next, map(self._dead.append, popped)))
        except TypeError:
            get = self._keep_alive(test, owner)
            if get is None:
                return None
        entry = owners.setdefault(address, _Owner(get))
        while entry.get() is not owner:
            # The thread that keeps an object lets go of it once the test has ended,
            # which can be while this event of that test still runs. No entry would
            # match any more, and the search for one would never end.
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
            # No access can name a dead key again, so no sequence starts at its reads.
            if _is_gone(reads.owner) or _is_dead(slot[1]):
                dead.append(slot[1])
            else:
                alive[slot] = reads
        _keep_back(self._waiting, dead)
        thread.reads = alive
        kept = set(map(id, alive.values()))
        thread.latest = {
            at: reads for at, reads in thread.latest.copy().items() if id(reads) in kept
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
            if read.order <= thread.floor:  # of an earlier task
                continue
            # The analysis proves that this call ran the line of the read, but not that
            # it read this location there. What the line read last tells, if it was
            # tracked. It is not told apart if the call took another branch.
            if call is not None and thread.latest.get((call, candidate)) is not reads:
                continue
            # After a write of its own, a thread no longer acts on what it had checked.
            # Think of `if self.busy: return`, `self.busy = True`, `self.busy = False`.
            # Nor does what it found about a value still hold.
            settles = kind is SequenceKind.CHECK_THEN_ACT or kind in CHECKED_VALUE
            if settles and read.order < reads.last_write:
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
            entry = self._new_entry(test, owner)
            if entry is None:
                return
        if not alone:
            # Recorded first and compared after: of two threads that are here at once,
            # at least one then sees what the other did.
            location = entry.locations.get(key)
            if location is None:
                location = entry.locations.setdefault(key, _Location())
                # Here, where only a new key pays for the question. It can come first:
                # an access that an exception cuts short in here does not happen.
                if len(entry.locations) >= entry.sweep_at:
                    self._forget_dead_keys(thread, entry)
            here = (thread.me, site)
            born = thread.born
            step = thread.last = thread.step
            # First, so that an exception cannot leave an entry that this doesn't cover.
            location.newest[thread.me] = step
            if thread.since and thread.base is None:
                _keep_earlier(location, here, thread, sequence)
            if effect is not None:
                before = location.writes.get(here)
                if before is not None and before[3] is not effect:
                    # The later one does not answer for it: a second `close()` takes
                    # nothing away, but the first one did.
                    _keep_write(location, here, before)
                location.writes[here] = (step, born, thread.held, effect)
                get = entry.get
                if type(get) is _Strong and get.looked == test.number:
                    # Written too, so it is kept anyway: its place goes to another look.
                    get.looked = 0
                    test.looked -= 1
            elif site in self._checks:
                location.checks[here] = (step, born, thread.held)
            # Last, as this makes calls: one that raises must not lose the write too.
            if sequence is not None:
                if _splits(sequence):
                    location.split = True
                location.sequences[here] = sequence
        found = list(self._races_of(entry, thread, key, site, sequence, effect))
        if found:
            self._report(found, owner, key, test.races)
        if test is not self._test:
            # The test has ended during this event. Dropping the entry here could free
            # what it refers to.
            self._waiting.append(entry)

    def _forget_dead_keys(self, thread: _Thread, entry: _Owner) -> None:
        """Call as a dict has gained many items. Forgets what is kept for those whose
        keys are gone, as no access can name them again.
        """
        keys = entry.locations.copy()
        # An odd step, so that where keys that stay and keys that die take turns, not
        # only those that stay are sampled
        if any(map(_is_dead, islice(keys, 0, None, len(keys) // PROBE | 1))):
            for key in keys:
                if _is_dead(key):
                    _bury(entry, key, thread.me)
        entry.sweep_at = max(SWEEP, 8 * len(entry.locations))

    def _races_of(
        self,
        entry: _Owner,
        thread: _Thread,
        key: Key,
        site: int,
        sequence: _Sequence | None,
        effect: Effect | None,
    ) -> Iterator[tuple[_Sequence, int, bool]]:
        # Every identity that has been here has entries of its own. Nearly all of them
        # are ordered before this access, which takes many threads to find one by one.
        # That is only asked where there is something to go through, or it costs more.
        # This sequence, and what others did before it.
        if sequence is not None:
            start = sequence.start
            for place in (key, ALL_ITEMS) if type(key) is tuple else (key,):
                location = entry.locations.get(place)
                if location is None or (
                    len(location.newest) > 1
                    and (location.writes or location.checks)
                    and not _splits(sequence)
                    and _all_before(location.newest, start.full, thread.me)
                ):
                    continue
                for (other, other_site), write in location.writes.copy().items():
                    if other == thread.me:
                        continue
                    step, born, held, other_effect = write
                    broken, kept = sequence.locks or sequence.find_locks()
                    split = bool(broken) and not held.keys().isdisjoint(broken)
                    if start.full.get(other, 0) >= step and not (
                        split and start.handed.get(other, 0) < step
                    ):
                        continue
                    if not _can_undo(sequence, other_effect):
                        continue
                    if kept and not held.keys().isdisjoint(kept):
                        continue
                    if not _was_helper(thread, start, other, step, born):
                        yield sequence, _first(other_site), split
                if sequence.kind is not SequenceKind.CHECK_THEN_ACT:
                    continue
                # Another thread made the same check. It may not have written, because
                # it saw a value already, but it could have come first.
                for (other, check), (
                    step,
                    born,
                    held,
                ) in location.checks.copy().items():
                    if other == thread.me or (
                        # Or one that says more than the site, see `_keep_earlier`
                        check != start.site and _first(check) != start.site
                    ):
                        continue
                    broken, kept = sequence.locks or sequence.find_locks()
                    # The end holds all of these, so any of them lets the write in.
                    split = bool(broken)
                    if start.full.get(other, 0) >= step and not (
                        split and start.handed.get(other, 0) < step
                    ):
                        continue
                    if kept and not held.keys().isdisjoint(kept):
                        continue
                    if not _was_helper(thread, start, other, step, born):
                        yield sequence, sequence.end, split
        # Sequences of others, and what this thread does after them.
        if effect is None and site not in self._checks:
            return  # a read only competes with them as the same check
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
            if (
                location.sequences
                and len(location.newest) > 1
                and not location.split
                and _all_before(location.newest, thread.full, thread.me)
            ):
                continue
            for (other, _), earlier in location.sequences.copy().items():
                if other == thread.me:
                    continue
                broken, kept = earlier.locks or earlier.find_locks()
                step = earlier.step
                if thread.full.get(other, 0) >= step and (
                    not broken or thread.handed.get(other, 0) >= step
                ):
                    continue
                if effect is not None:
                    if not _can_undo(earlier, effect):
                        continue
                    other_site, held = site, thread.held
                elif (
                    earlier.kind is SequenceKind.CHECK_THEN_ACT
                    and earlier.start.site == site
                ):
                    other_site, held = earlier.end, earlier.end_held
                else:
                    continue
                # What this thread holds now, not what the writes above are taken to.
                if kept and not thread.held.keys().isdisjoint(kept):
                    continue
                split = bool(broken) and not held.keys().isdisjoint(broken)
                if thread.full.get(other, 0) < step or (
                    split and thread.handed.get(other, 0) < step
                ):
                    yield earlier, other_site, split

    def _report(
        self,
        found: list[tuple[_Sequence, int, bool]],
        owner: object,
        key: Key,
        races: dict[tuple[int, int, int, bool, str], Race],
    ) -> None:
        name = _owner_name(owner, key)
        for s, other, split in found:
            # A report names a pair of places once, whichever key and however often.
            spot = (s.start.site, s.end, other, split, name)
            if spot not in races:
                race = Race(s.kind, s.start.site, s.end, other, split, name, key)
                races.setdefault(spot, race)


def _splits(sequence: _Sequence) -> bool:
    """Whether a write can get into `sequence` under a lock that both of its uses took.
    No, without asking, if no lock was taken or let go of in between, or if one of them
    had none.
    """
    before, after = sequence.start.held, sequence.end_held
    if before is after or not before or not after:
        return False
    return bool((sequence.locks or sequence.find_locks())[0])


def _all_before(newest: Clock, known: Clock, me: object) -> bool:
    """Whether `known` has reached the step in `newest` of every thread but `me`. Asked
    in C, as it is for each access to what many threads use.
    """
    others = newest.copy()
    others.pop(me, None)
    reached = map(known.get, others, repeat(0))
    return all(map(ge, reached, others.values(), strict=True))


def _join(thread: _Thread) -> None:
    """Order the task that `thread` runs after all that the thread has run."""
    base = thread.base
    if base is not None:
        thread.joined = True
        _learn(thread, base[2], base[3])


def _place(thread: _Thread, work: int | None, retired: deque[_Slot]) -> None:
    """Give the task that `thread` runs an identity, after it has received what it was
    submitted with. Two tasks with the same one count as ordered, so a race between them
    is missed. No pair is ever judged worse for it than two tasks of two threads.
    """
    slots = thread.slots
    if work is not None and _works_without(slots, work) >= WORKS:
        work = None  # one for all further ones
    mine = [i for i, slot in enumerate(slots) if slot[3] == work]
    # One whose last access this task comes after anyway loses nothing: first of the
    # same work, and of another one only if a new one could be made.
    free = mine
    if len(mine) < SLOTS:
        free = mine + [i for i, slot in enumerate(slots) if slot[3] != work]
    handed = thread.handed
    after = [i for i in free if handed.get(slots[i][0], 0) >= slots[i][2]]
    # The last access of an identity stays its last one through tasks that make none.
    if after:
        thread.me, thread.step, thread.last, _ = slots.pop(after[0])
    elif len(mine) >= SLOTS:  # the one used longest ago
        thread.me, thread.step, thread.last, _ = slots.pop(mine[0])
    else:
        thread.me, thread.step, thread.last = _taken(retired, handed)
    thread.work = work


def _taken(retired: deque[_Slot], handed: Clock) -> tuple[object, int, int]:
    """An identity for a task that needs one more on its worker: one of a worker that
    has ended, if the task comes after what was done with it, or else a new one. Pools
    that come one after another then don't make every clock longer.
    """
    for _ in range(TRIES):
        try:
            slot = retired.popleft()
        except IndexError:
            break
        if handed.get(slot[0], 0) >= slot[2]:
            return slot[0], slot[1], slot[2]
        retired.append(slot)
    return object(), 1, 0


def _works_without(slots: list[_Slot], work: int) -> int:
    """How many functions `slots` tell apart, `work` not counted. 0 if it is among
    them: then it has its place already.
    """
    works = {slot[3] for slot in slots}
    if work in works:
        return 0
    works.discard(None)
    return len(works)


def _learned(now: Clock, before: Clock) -> Clock:
    """What `now` has beyond `before`."""
    return {thread: step for thread, step in now.items() if before.get(thread) != step}


def _without_repeats(born: Started) -> Started:
    """A chain of starts with each starter once, its latest one: `_was_helper` looks no
    further. Without this, tasks that submit tasks would make chains as long as the
    test.
    """
    links, seen, link, repeats = [], set(), born, False
    while link:
        starter, started_at, link, ident = link
        if starter in seen:
            repeats = True
        else:
            seen.add(starter)
            links.append((starter, started_at, ident))
    if not repeats:
        return born
    shorter: Started = ()
    for starter, started_at, ident in reversed(links):
        shorter = (starter, started_at, shorter, ident)
    return shorter


def _keep_earlier(
    location: _Location,
    here: tuple[object, int],
    thread: _Thread,
    sequence: _Sequence | None,
) -> None:
    """Call before `thread` records at `here`, where an earlier thread with its identity
    may have recorded. What that one left moves to a key that says what it is like:
    held locks and kinds that differ can tell two of them apart. Of two that are alike,
    the later one answers for both, as whoever comes after it comes after the earlier.
    It moves even if what `thread` records is alike, which `thread` can replace in turn.
    """
    me, site = here
    since = thread.since
    write = location.writes.get(here)
    if write is not None and write[0] < since:
        _keep_write(location, here, write)
    check = location.checks.get(here)
    if check is not None and check[0] < since:
        location.checks[me, (site, frozenset(check[2]))] = check
    if sequence is not None:  # else none is replaced
        earlier = location.sequences.get(here)
        if earlier is not None and earlier.step < since:
            location.sequences[me, _kind(earlier)] = earlier


def _keep_write(
    location: _Location,
    here: tuple[object, int],
    write: tuple[int, Started, Held, Effect],
) -> None:
    """Move what was written at `here` to a key that says what it was like."""
    me, site = here
    location.writes[me, (site, frozenset(write[2]), write[3])] = write


def _first(site: object) -> int:
    """The site in the second part of a key in `writes` or `checks`, which is it alone
    but for what `_keep_earlier` keeps.
    """
    return cast(int, site[0] if type(site) is tuple else site)


def _kind(sequence: _Sequence) -> tuple[Hashable, ...]:
    """What, with its thread and its step, tells whether an access races with it."""
    broken, kept = sequence.locks or sequence.find_locks()
    return (sequence.end, sequence.start.site, sequence.same, broken, kept)


def _starts_of(born: Started) -> dict[object, tuple[int, object]]:
    """For each identity in a chain of starts, its step and its `_Thread.id` at its
    latest start in it.
    """
    starts: dict[object, tuple[int, object]] = {}
    while born:
        starter, step, born, ident = born
        starts.setdefault(starter, (step, ident))
    return starts


def _is_dead(key: Key) -> bool:
    """Whether an object that `key` refers to is gone. No access can name it then.

    One that also holds an object doesn't count. It would have to wait for the end of
    the test, and so many can that no more objects are kept, see `MAX_WAITING`.
    """
    return _names_what_is_gone(key) and not _holds_objects(key)


def _names_what_is_gone(key: Key) -> bool:
    parts: tuple[Any, ...] = key if type(key) is tuple else (key,)
    for part in parts:  # nearly always one
        kind = type(part)
        if id(kind) not in _VALUES:
            if kind is tuple:
                if _names_what_is_gone(part):
                    return True
            elif issubclass(kind, events.Weak) and part.gone():
                return True
    return False


def _bury(entry: _Owner, key: Key, me: object) -> None:
    """Forget what is kept for `key`, which is dead. Only `clear`, which meets all
    items, still compares with the sequences there, so those stay: the latest of each
    kind that it could tell apart. One for each thread, `me`, that does this: of two
    that do it at once, one could replace the later sequence of the other.
    """
    location = entry.locations.get(key)
    if location is None:
        return
    if location.sequences:
        gone = entry.locations.get(_GONE)
        if gone is None:
            gone = entry.locations.setdefault(_GONE, _Location())
        gone.split = True  # so that the clocks are asked about each
        for (other, _), sequence in location.sequences.copy().items():
            spot = (other, (me, _kind(sequence)))
            latest = gone.sequences.get(spot)
            if latest is None or latest.step < sequence.step:
                # First, so that an exception cannot leave an entry that this doesn't
                # cover.
                gone.newest[other] = max(gone.newest.get(other, 0), sequence.step)
                gone.sequences[spot] = sequence
    # Last, so that an exception cannot lose a sequence.
    entry.locations.pop(key, None)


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
        starter, started_at, born, _ = born
        if starter is thread.me:
            return started_at >= read.step
    return False


def _is_gone(reference: Callable[[], object]) -> bool:
    """Whether what a `weakref.ref` or a `_Strong` stands for is no longer there."""
    if type(reference) is _Strong:
        return reference.gone
    return events.is_dead(cast("weakref.ref[object]", reference))


def _let_go_of_what_is_in_use(*containers: list[_Strong] | deque[_Strong]) -> None:
    """Let go of those in `containers` that something else refers to too, which runs no
    code. For the child of a fork.

    The containers are read as the collector reads them, without their locks. To copy or
    loop over one takes its lock, and a thread that the child didn't inherit may have
    been handed that: the child would wait for good.
    """
    for strong in _referents(*containers):
        # `gc` lists the type of a deque too. One reference is in `strong`, one is the
        # argument of `getrefcount`.
        if (
            type(strong) is _Strong
            and strong.target is not None
            and _refcount(strong.target) > 2
        ):
            strong.let_go()


def _set_aside(strongs: list[_Strong], aside: deque[_Strong] | deque[object]) -> int:
    """Let go of those that the program still refers to, and of plain data: neither runs
    code of the program. The rest goes to `aside`. Returns about how much memory that
    takes.
    """
    kept = 0
    for strong in strongs:
        if strong.target is None:
            continue
        if _refcount(strong.target) > 2:
            strong.let_go()
            continue
        size, plain = _size(strong.target)
        if plain:
            strong.let_go()
        else:
            strong.dropped = True
            aside.append(strong)
            kept += size
    return kept


def _size(target: object) -> tuple[int, bool]:
    """About how much memory `target` takes, and whether it is plain data all through,
    so that freeing it runs no code of the program. Both by looking at a few of its
    values: the size takes the others for more of the same.

    Only values that nothing else refers to count. They go with it, and no thread can
    change them or drop them meanwhile. What something else refers to as well can only
    be plain if nobody can change it. Calls no code of the program, which could define
    its own `__sizeof__` or `__len__`.
    """
    # A dict and a list have their table in a block of its own, which `object` doesn't
    # count.
    if issubclass(type(target), dict):
        size = dict.__sizeof__(cast("dict[object, object]", target))
    elif issubclass(type(target), list):
        size = list.__sizeof__(cast("list[object]", target))
    else:
        size = object.__sizeof__(target)
    plain = True
    # And whether something else can reach the value, through what it is in
    values: list[tuple[object, bool]] = [(target, False)]
    left = _LOOKED_AT
    while values:
        value, reached = values.pop()
        items: Iterable[object]
        # References to an item of `value`: from `value` and `item`. The argument of
        # `_refcount` borrows that of `item`, since 3.14.
        held = 2
        if issubclass(type(value), dict):
            table = cast("dict[object, object]", value)
            # A key that is more than a value, such as a tuple, is looked at like one.
            keys = [
                key
                for key in islice(dict.keys(table), left)
                if id(type(key)) not in _VALUES
            ]
            items, count = chain(keys, dict.values(table)), dict.__len__(table)
            count += len(keys)
        elif id(type(value)) in _ITERATED:
            items = cast("list[object]", value)
            count = len(items)
        elif type(value) is CellType:
            try:
                items, count = (value.cell_contents,), 1
            except ValueError:  # an empty one
                continue
            held = 3  # and the tuple
        else:
            return size, False  # only `target` can be anything else
        # What is not looked at could be anything.
        plain = plain and count <= left and id(type(value)) in _HOLDING
        before, looked = size, max(min(count, left), 1)
        for item in islice(items, max(left, 0)):
            left -= 1
            kind = id(type(item))
            if kind in _SIZED:
                own = not reached and _refcount(item) <= held  # only `value` has it
                if own:
                    size += _sizeof(item)
                if kind in _WEAKLY and _weak_count(item):
                    plain = False
                elif kind in _HOLDING:
                    if own or kind in _UNCHANGING:
                        values.append((item, not own))
                    else:
                        plain = False  # others can still put anything into it
            elif kind not in _VALUES:
                # Only what something else refers to as well can outlast `value`.
                plain = plain and _refcount(item) > held and _lasts(item)
        size += (size - before) * (count - looked) // looked  # the rest are like these
    return size, plain


def _lasts(item: object) -> bool:
    """Whether letting go of a reference never ends `item`: a class is always part of a
    cycle, and a member of an enum is held by its class. Calls nothing of the program.
    """
    kind = type(item)
    if issubclass(kind, type):
        return True
    if not issubclass(type(kind), EnumType):
        return False
    # The program's own `_missing_` can make a member that its class doesn't hold.
    for base in type.__dict__["__mro__"].__get__(kind):
        found = type.__dict__["__dict__"].__get__(base).get("_missing_")
        if found is not None:
            return any(found is each for each in _MISSING)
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
    return id(type(key)) not in _VALUES and not issubclass(type(key), events.Weak)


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
    kind = sequence.kind
    if kind is SequenceKind.CHECK_THEN_USE:
        return effect is Effect.REMOVE
    if kind is SequenceKind.NOT_NONE_THEN_USE:
        return effect is Effect.REMOVE or effect is Effect.NONE
    if kind is SequenceKind.TRUE_THEN_USE:
        return effect is not Effect.SET and effect is not Effect.SAME
    if kind is SequenceKind.TRUE_THEN_DIVIDE:
        return effect in (Effect.REMOVE, Effect.NONE, Effect.FALSE)
    return True

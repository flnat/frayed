"""The interface between the core and everything that sends it events."""

import weakref
from _weakref import _remove_dead_weakref  # type: ignore[attr-defined]
from collections.abc import Hashable, Mapping
from dataclasses import dataclass
from enum import Enum
from typing import Protocol

# A location is an owner and a key. The owner is the object that has the attribute or
# item. A module owns its global variables, which are its attributes. If it is gone from
# `sys.modules`, its dict of globals owns them. A closure variable is owned by its cell.
#
# An attribute or a variable is its name. An item is a tuple with one value, which keeps
# `x["a"]` apart from `x.a`. Hashing or comparing a key must not run user code.
type Key = Hashable

# Every item of a container at once, for `clear`.
ALL_ITEMS: Key = ()


def is_dead(reference: weakref.ref[object]) -> bool:
    """Whether the object of `reference` is gone.

    Without calling it: that refers to the object for a moment. If another thread drops
    the last other reference just then, its finalizer runs in this thread, in the middle
    of an event, under whatever lock the program holds here.
    """
    table = {0: reference}
    _remove_dead_weakref(table, 0)
    return not table


class Weak:
    """Marks a part of a key that refers to an object without keeping it alive.

    A core lets go of such a part whenever it likes. Any other part that is no plain
    value may hold the last reference to an object, and freeing it runs user code.
    """

    __slots__ = ()

    def gone(self) -> bool:
        """Whether that object no longer exists. No access names this part then."""
        raise NotImplementedError


class SequenceKind(Enum):
    READ_MODIFY_WRITE = "read-modify-write"
    CHECK_THEN_ACT = "check-then-act"
    CHECK_THEN_USE = "check-then-use"
    # Check-then-use of an attribute or a variable: the check found that it is not
    # `None`, or that it is true, and it is read again. The first kind needs only a
    # value, which `None` and `del` take away. The second needs an item of one that was
    # found true, as an index does, which an empty value, zero and `False` lack too.
    NOT_NONE_THEN_USE = "not-none-then-use"
    TRUE_THEN_USE = "true-then-use"
    # The same for a value that is divided by, which only a zero spoils: an empty text
    # behind a `/` is a part of a path.
    TRUE_THEN_DIVIDE = "true-then-divide"


# The kinds that only a write which undoes what was found can interrupt. Their ends are
# reads, and a write of the thread's own settles them.
CHECKED_VALUE = (
    SequenceKind.NOT_NONE_THEN_USE,
    SequenceKind.TRUE_THEN_USE,
    SequenceKind.TRUE_THEN_DIVIDE,
)


# The reads that can start a sequence, by site, and what each of them would make it.
type Starts = Mapping[int, SequenceKind]


class Effect(Enum):
    """What a write does to its location."""

    SET = "set"
    REMOVE = "remove"
    # Stores the very object that it read, as `+=` on a list does. It ends its sequence
    # like any write, but two such writes lose nothing of each other.
    SAME = "same"
    # Sets an attribute or a variable to `None`, to an empty container, or to another
    # value that is false, where telling so takes no code of the program. A write of an
    # item counts as `SET`.
    NONE = "none"
    EMPTY = "empty"
    FALSE = "false"


@dataclass(frozen=True, slots=True)
class Race:
    """A sequence, and a write in another thread that can interrupt it.

    `start`, `end` and `other` are site ids.
    """

    kind: SequenceKind
    start: int
    end: int
    other: int
    # Both ends hold the same lock, but it is released in between.
    split_lock: bool
    # What a report calls the owner: its class, its module, or `nonlocal` for a cell.
    owner: str
    key: Key


class Channel(Protocol):
    """Carries ordering from one thread to another. Only its core looks inside."""


class Prepared(Protocol):
    """A hand-off that is made and not passed on yet. Only its core looks inside."""


class Core(Protocol):
    def register(self, sequences: Mapping[int, Starts]) -> None:
        """Add the sequences found in one module, by the site they end at."""

    def new_channel(self, lock: object | None = None, orders: bool = True) -> Channel:
        """Return a channel for a hand-off, or for `lock`.

        A core keeps no lock alive. It can ask later whether `lock` still exists.

        With `orders` False, for a lock that only keeps others out. A write that holds
        it can't come between the two ends of a sequence that held it all along. It
        orders nothing, and no lock is ever split by it.
        """

    def on_read(
        self, owner: object, key: Key, site: int, call: Hashable | None = None
    ) -> None:
        """Report a read.

        Of a variable, after it. Of an attribute or item, just before it, so that one
        that isn't there counts as read too. Just after it in an augmented assignment,
        and where code of the program can provide the value, as `__missing__` can.

        `call` tells this call of the program's code from others. A sequence starts
        only at a read of the call that ends it. A core that is given none finds that
        out itself, where it can.
        """

    def leaves_out(self, site: int) -> bool:
        """Whether a read at `site` can't matter now, so that `on_read` isn't needed.

        So it is for one that only looks at a value, while no second thread has a part
        in the test: none was started, used something tracked or was there as the test's
        own thread handed something over. A thread that asks counts, as it may never do
        anything else.
        """

    def on_untracked_read(self, site: int, call: Hashable | None = None) -> None:
        """Call if the line of `site` reads something that is not tracked.

        Such as a property. What the call read there before starts no sequence any
        more. Like `on_read`, this can come before the read or after it.
        """

    def on_write(
        self,
        owner: object,
        key: Key,
        site: int,
        effect: Effect = Effect.SET,
        call: Hashable | None = None,
    ) -> None:
        """Call after the real write. For `call`, see `on_read`."""

    def on_acquire(self, lock: Channel) -> None:
        """Call after the real acquire."""

    def on_release(self, lock: Channel) -> None:
        """Call before the real release."""

    def on_exit(self, channel: Channel) -> None:
        """Call as a thread ends, to hand over to whoever joins it. That covers what the
        thread still does after this, in finalizers of its thread-local data.
        """

    def on_send(self, channel: Channel) -> None:
        """Call before the real hand-off, such as `Thread.start` or `Queue.put`."""

    def on_prepare(self, channel: Channel) -> Prepared:
        """Do the part of `on_send` that takes memory, ahead of `on_pass`."""

    def on_pass(self, channel: Channel, prepared: Prepared) -> None:
        """Hand over what `on_send` would at this point, by the `channel` that was given
        to `on_prepare`. Call before the real hand-off can be seen.

        If the thread has received nothing since `on_prepare`, it takes no memory that
        could start a garbage collection, so it can be called under a lock that a
        finalizer may need.
        """

    def on_receive(self, channel: Channel, start: bool = False) -> None:
        """Call after the real hand-off, such as `Thread.join` or `Queue.get`.

        `start` is true for the event with which a thread that was just started takes
        over from the thread that started it. No other event tells who started a thread.
        """

    def on_given_back(self) -> None:
        """Call where a thread is likely to hold nothing that others wait for: after it
        gave back a permit or an item, before it takes its next item, and as it starts
        its next task. Not as it releases a lock, under which it may just have taken
        something.

        A core can finalize objects of the program here that it has kept alive for too
        long. A thread that is never here keeps them, and a core can then stop keeping
        objects for it.
        """

    # A task of a pool is a thread of its own to the core. It takes over from whoever
    # submitted it, not from the tasks before it on the same worker. Locks and what
    # keeps objects alive stay with the thread.

    def on_worker_starts(self, serial: bool) -> None:
        """Call in a new worker of a pool, before its initializer. With `serial` True,
        the pool never has more than this one worker, so that its tasks run in order
        and each comes after all those before it.
        """

    def on_worker_ready(self) -> None:
        """Call in the worker after its initializer. What the initializer learned comes
        before every task of the worker, what the starter of the worker knew does not.
        """

    def on_begin_task(self, submitted: Channel, work: int | None) -> None:
        """Call as a worker takes up a task, instead of `on_receive` of what it was
        submitted with. The task takes over from its submitter like a new thread.

        `work` tells what the task does apart from what others do, such as the code of
        its function. None if that can't be told.

        On a thread that was not announced with `on_worker_starts`, this is no more than
        `on_receive`.
        """

    def on_end_task(self) -> None:
        """Call after the task, in any case. The worker takes in all that it knew, for
        whoever joins the worker and for what it does between tasks.
        """

    def on_reach_own(self) -> None:
        """Call as the running task reaches what belongs to its worker, such as a
        thread-local or the identifier of its thread, or takes an object out of a list,
        a deque or a set that an earlier task may have put there. It comes after all
        that its worker ran.

        Outside a task, this does nothing.
        """

    def take_races(self) -> list[Race]:
        """Return the races found since the last call, in the order found. Each once, by
        its three sites, `split_lock` and `owner`, with the key that it was first found
        with, so that a race that repeats takes no more memory.
        """

    def reached_a_limit(self) -> bool:
        """Whether some accesses were not recorded, to keep what is held bounded."""

    def begin_test(self) -> None:
        """Call as a test begins, in the thread that runs it. A lock that this thread
        holds by now, such as that of a plugin that has its own around each test, is not
        one that the test leaves taken. What other threads did since the last test gives
        them no part in this one.
        """

    def end_test(self) -> None:
        """Forget every access, so that no race spans two tests."""

    def on_fork(self) -> None:
        """Call in the child of a fork, right after it. Only `close` may follow.

        The parent runs the finalizers of what only the core keeps alive, also through
        a reference cycle, so the child never may. The core lets go of what the child
        still uses, as far as it can tell cheaply, so that the child finalizes that when
        its own code drops it.
        """

    def close(self) -> None:
        """The last call: free what only the core still refers to, if that is safe."""

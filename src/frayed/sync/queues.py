"""`Queue.put` comes before `get`, `task_done` before `join`, and `shutdown` before
every `ShutDown`. The first also for `SimpleQueue`, which has no more than that.

A `put` that raises orders nothing. A queue has one clock for all its items. That can
order threads that are not ordered, which hides a race, but never invents one.

A garbage collection can start wherever memory is taken, and can run a finalizer that
needs the queue's lock. So frayed takes none while `queue` holds that lock: a hand-over
is done before, or prepared before and only passed on under the lock.

Where frayed's event comes before the real call, or after what can't be undone, a
`RecursionError` in it stays here: the program must not lose an item to it.
"""

import _queue
import queue
import threading
from _thread import get_ident
from collections import deque
from concurrent.futures import process
from functools import wraps
from types import FunctionType
from typing import Any, Final

from frayed import runtime
from frayed.core.events import Prepared
from frayed.sync import (
    Clocks,
    Patches,
    channel_of,
    getframe,
    getframemodulename,
    made_internally,
    receive,
    send,
    set_clock,
)
from frayed.sync.handoffs import CONDITION
from frayed.sync.locks import (
    _LockType,
    own_lock_of_a_queue,
    receive_when_taken,
    receive_when_taken_with,
    record_every_use,
)

# A `queue.Queue` keeps these clocks on its `not_empty`.
ITEMS = "items"
TASKS = "tasks"
SHUTDOWN = "shutdown"

_ORIGINAL: Final = _queue.SimpleQueue

# For each thread that is in a `put`, by its identifier: the queue for whose
# `not_empty.notify` something is left to do, and what has been prepared for that.
# Not in a `threading.local`, which takes memory at a thread's first look: `notify`
# is also called under the lock of a plain queue, as by `get`.
_putting: dict[int, list[Any]] = {}


class SimpleQueue(_queue.SimpleQueue[Any]):
    """`queue.SimpleQueue` is written in C and takes no other methods, so this stands
    in for it. It has no metaclass, which would not go together with that of another
    base class.

    Its objects can outlive frayed, down to the end of the interpreter, when this module
    has been emptied under them. So once frayed stops, they need nothing from it.
    """

    # It shows itself as the original, and is found as that by `pickle`.
    __module__ = "_queue"
    __slots__ = ("_frayed_clocks",)
    _frayed_clocks: Clocks
    _frayed_clocks_type = Clocks
    _frayed_tracking = False  # on while frayed runs

    def __new__(cls, *args: Any, **kwargs: Any) -> SimpleQueue:
        self = super().__new__(cls, *args, **kwargs)
        self._frayed_clocks = cls._frayed_clocks_type()
        if cls._frayed_tracking:
            try:
                # A thread pool has a queue of its own, which orders nothing.
                if made_internally(getframe().f_back):
                    self._frayed_clocks[ITEMS] = None
            except Exception:
                runtime.record_fault()
        return self

    # A call by name, as `SimpleQueue.put(mail, item)`, can bring a queue here that is
    # of the original class, or of one that was derived from it before frayed started.
    # frayed doesn't track those, so they are passed on. `__class__` and its base need
    # nothing from this module.

    # It has no bound, so it can't fail for want of room.
    def put(self, item: Any, block: bool = True, timeout: float | None = None) -> None:
        if not isinstance(self, __class__):  # type: ignore[name-defined]
            __class__.__base__.put(self, item, block, timeout)  # type: ignore[name-defined]
            return
        try:
            if self._frayed_tracking:
                send(self, ITEMS)
        except RecursionError:
            runtime.lost_event(runtime.LOST)
        finally:
            super().put(item, block, timeout)

    def put_nowait(self, item: Any) -> None:
        if not isinstance(self, __class__):  # type: ignore[name-defined]
            __class__.__base__.put_nowait(self, item)  # type: ignore[name-defined]
            return
        # Not by way of `put`, which a subclass can override.
        try:
            if self._frayed_tracking:
                send(self, ITEMS)
        except RecursionError:
            runtime.lost_event(runtime.LOST)
        finally:
            super().put_nowait(item)

    # A finalizer may call `put`, so neither that nor `put_nowait` runs one. What waits
    # for this thread goes before it takes its next item.

    def get(self, block: bool = True, timeout: float | None = None) -> Any:
        __tracebackhide__ = True
        if not isinstance(self, __class__):  # type: ignore[name-defined]
            return __class__.__base__.get(self, block, timeout)  # type: ignore[name-defined]
        if self._frayed_tracking:
            try:
                runtime.given_back()
            except RecursionError:
                pass  # what waits goes at a later one
        item = super().get(block, timeout)
        # The item is taken and cannot go back to the front, so it has to arrive,
        # even without stack left for frayed.
        if self._frayed_tracking:
            try:
                receive(self, ITEMS)
            except RecursionError:
                runtime.lost_event(runtime.LOST)
        return item

    def get_nowait(self) -> Any:
        __tracebackhide__ = True
        if not isinstance(self, __class__):  # type: ignore[name-defined]
            return __class__.__base__.get_nowait(self)  # type: ignore[name-defined]
        if self._frayed_tracking:
            try:
                runtime.given_back()
            except RecursionError:
                pass
        item = super().get_nowait()
        # The item is taken and cannot go back to the front, so it has to arrive,
        # even without stack left for frayed.
        if self._frayed_tracking:
            try:
                receive(self, ITEMS)
            except RecursionError:
                runtime.lost_event(runtime.LOST)
        return item

    # A subclass keeps the usual message.
    def __reduce_ex__(self, protocol: Any) -> Any:
        cls = type(self)
        if cls is SimpleQueue or cls is EarlierSimpleQueue:
            raise TypeError("cannot pickle '_queue.SimpleQueue' object")
        return super().__reduce_ex__(protocol)


def _earlier_class() -> type:
    """What `pickle` calls to get `EarlierSimpleQueue` back. In a process without
    frayed, that is the real class.
    """
    found: type = queue.SimpleQueue
    return EarlierSimpleQueue if found is SimpleQueue else found


class EarlierSimpleQueue(SimpleQueue, metaclass=_LockType):
    """What a module calls `SimpleQueue` that was imported before frayed started. Such a
    module can hold queues of the original, and they have to stay instances of it. That
    takes a metaclass, which only a class that the module defines while frayed runs can
    clash with.
    """

    __module__ = "_queue"
    __qualname__ = "SimpleQueue"
    __slots__ = ()
    _frayed_original = _ORIGINAL
    _frayed_reduced = _earlier_class, ()


EarlierSimpleQueue.__name__ = "SimpleQueue"


def _runs_no_code_of_the_programs(cls: type) -> bool:
    """Whether a call of `queue` runs none while it holds the lock of such a queue. A
    `PriorityQueue` calls `__lt__`, and a subclass can do anything in these.

    The program makes a queue while this looks, so it runs none of the program's code
    either, and raises nothing.
    """
    for base in cls.__mro__:
        if base is queue.Queue or base is queue.LifoQueue or base is object:
            continue
        # A copy in one step, as another thread can add to the class. Nothing is looked
        # up as an attribute, which can run code of the program.
        members = vars(base).copy()
        if not members.keys().isdisjoint(("_put", "_get", "_qsize")):
            return False
        # While such a queue is locked, whoever takes its lock in the name of `queue`
        # passes for `queue` itself. `functools.wraps` gives that name to a function of
        # the program, so a class that has anything of that name is not plain.
        for member in members.values():
            if type(member) is property:
                member = member.fget
            elif type(member) in (classmethod, staticmethod):
                member = member.__func__
            if type(member) is FunctionType and member.__module__ == "queue":
                return False
    return True


def _keeps_items_in_c(jobs: Any) -> bool:
    """Whether the items are in what `queue` makes for them. Code of the program runs
    under the lock of a queue that has a container of its own.
    """
    return type(getattr(jobs, "__dict__", {}).get("queue")) in (deque, list)


def _receive_shutdown(jobs: Any) -> None:
    """Call for a `ShutDown`, which must reach the program as it is."""
    try:
        receive(jobs.not_empty, SHUTDOWN)
    except RecursionError:
        runtime.lost_event(runtime.LOST)


def _install_put(patches: Patches) -> None:
    """`put` hands over, unless it raises for want of room."""
    queue_class: Any = queue.Queue
    condition: Any = threading.Condition
    put, notify = queue_class.put, condition.notify
    live = patches.live
    # None of the program's code runs in these.
    plain = (queue_class._put, queue.LifoQueue._put, queue.PriorityQueue._put)

    def before_put(jobs: Any) -> tuple[Any, Prepared | None]:
        """Do what can be done of a hand-over before the queue's lock is taken.

        Returns the queue for whose `not_empty.notify` something is left to do, and
        what has been prepared for it to pass on. With nothing prepared, it sends.
        """
        filled = getattr(jobs, "not_empty", None)
        method = getattr(getattr(jobs, "_put", None), "__func__", None)
        own = method not in plain
        # The program's own container or condition runs under the lock too.
        mixed = type(filled) is not condition or not _keeps_items_in_c(jobs)
        if own or mixed:
            record_every_use(getattr(jobs, "mutex", None))
        # What stands in for the condition may not have a `notify` that frayed sees.
        if isinstance(filled, condition):
            limit = getattr(jobs, "maxsize", 0)
            # A put that is limited can fail for want of room, and then hands nothing
            # over. And what the program's `_put` does is handed over too.
            if own or type(limit) is int and limit > 0:
                return jobs, runtime.preparing(channel_of(filled, ITEMS))
            # So is what else of the program's runs in `put`, such as `__lt__`. But
            # first now, because that can raise with the item in, and then in `notify`.
            if mixed or method is queue.PriorityQueue._put:
                if not jobs.is_shutdown:
                    send(filled, ITEMS)
                return jobs, runtime.preparing(channel_of(filled, ITEMS))
        if filled is not None and not jobs.is_shutdown:
            send(filled, ITEMS)
        return None, None

    @wraps(put)
    def tracked_put(
        self: Any, item: object, block: bool = True, timeout: float | None = None
    ) -> None:
        __tracebackhide__ = True
        if not live[0]:
            put(self, item, block, timeout)
            return
        ident = get_ident()
        outer = _putting.get(ident)  # a `put` can be part of another
        entry: list[Any] = [None, None]
        try:
            entry[:] = before_put(self)
        except RecursionError:
            runtime.lost_event(runtime.LOST)
        try:
            _putting[ident] = entry
            put(self, item, block, timeout)
        except queue.ShutDown:
            _receive_shutdown(self)
            raise
        finally:
            if outer is None:
                _putting.pop(ident, None)
            else:
                _putting[ident] = outer
        try:
            runtime.given_back()
        except RecursionError:
            pass  # what waits goes at a later one

    @wraps(notify)
    def tracked_notify(self: Any, n: int = 1) -> None:
        __tracebackhide__ = True
        notify(self, n)
        if not live[0]:
            return
        # `put` calls this once it has the item in, still holding the queue's lock. So
        # this is early enough for every `get`.
        entry = _putting.get(get_ident())
        if entry is not None and entry[0] is not None and self is entry[0].not_empty:
            try:
                prepared = entry[1]
                if prepared is None:
                    send(self, ITEMS)
                else:
                    # Once only. If the program's `_put` notifies too, the next is sent.
                    entry[1] = None
                    runtime.passing(channel_of(self, ITEMS), prepared)
            except RecursionError:
                runtime.lost_event(runtime.LOST)

    patches.set(queue_class, "put", tracked_put)
    patches.set(condition, "notify", tracked_notify)


def _install_queue(patches: Patches) -> None:
    queue_class: Any = queue.Queue
    init, get = queue_class.__init__, queue_class.get
    task_done, join = queue_class.task_done, queue_class.join
    shutdown = queue_class.shutdown
    live = patches.live

    @wraps(init)
    def tracked_init(self: Any, *args: Any, **kwargs: Any) -> None:
        __tracebackhide__ = True
        init(self, *args, **kwargs)
        # The queue in which a process pool keeps its tasks orders nothing.
        if getframemodulename(1) == process.__name__:
            set_clock(self.not_empty, ITEMS, None)
            set_clock(self.not_empty, TASKS, None)
        # A program that takes the queue's lock, directly or with one of its conditions,
        # receives from every earlier `put`. From `task_done` only one that takes it
        # with `all_tasks_done`, to wait for them: a queue class that takes its own lock
        # would else order its workers.
        items = channel_of(self.not_empty, ITEMS)
        tasks = channel_of(self.not_empty, TASKS)
        ended = channel_of(self.not_empty, SHUTDOWN)  # which the lock shows too
        if items and tasks and ended:
            # `_init` of a subclass can make a container of its own.
            plain = _runs_no_code_of_the_programs(type(self)) and _keeps_items_in_c(
                self
            )
            receive_when_taken(self.mutex, (items, ended), plain)
            receive_when_taken_with(self.all_tasks_done, tasks)
            # A program that ends `join` itself, by emptying the queue under its lock,
            # tells of it with this condition.
            set_clock(self.all_tasks_done, CONDITION, tasks)

    @wraps(get)
    def tracked_get(
        self: Any, block: bool = True, timeout: float | None = None
    ) -> object:
        __tracebackhide__ = True
        if not live[0]:
            return get(self, block, timeout)
        try:
            runtime.given_back()  # done with what it took before
        except RecursionError:
            pass  # what waits goes at a later one
        try:
            item = get(self, block, timeout)
        except queue.ShutDown:
            _receive_shutdown(self)
            raise
        try:
            receive(self.not_empty, ITEMS)
        except RecursionError:
            runtime.lost_event(runtime.LOST)
        return item

    @wraps(task_done)
    def tracked_task_done(self: Any) -> None:
        __tracebackhide__ = True
        try:
            if live[0]:
                send(self.not_empty, TASKS)
        except RecursionError:
            runtime.lost_event(runtime.LOST)
        finally:
            task_done(self)

    @wraps(join)
    def tracked_join(self: Any) -> None:
        __tracebackhide__ = True
        join(self)
        if live[0]:
            receive(self.not_empty, TASKS)

    @wraps(shutdown)
    def tracked_shutdown(self: Any, immediate: bool = False) -> None:
        __tracebackhide__ = True
        if not live[0]:
            shutdown(self, immediate)
            return
        try:
            send(self.not_empty, SHUTDOWN)
            if immediate:
                send(self.not_empty, TASKS)  # it ends `join` as well
        except RecursionError:
            runtime.lost_event(runtime.LOST)
        finally:
            shutdown(self, immediate)

    patches.set(queue_class, "__init__", tracked_init)
    patches.set(queue_class, "get", tracked_get)
    patches.set(queue_class, "task_done", tracked_task_done)
    patches.set(queue_class, "join", tracked_join)
    patches.set(queue_class, "shutdown", tracked_shutdown)


def _install_looks(patches: Patches) -> None:
    """`qsize`, `empty` and `full` take the queue's lock to count the items, and frayed
    has nothing to record there. So they take the real lock with its own C code: under
    frayed's Python code, a signal handler that raises would often leave it locked.
    """
    queue_class: Any = queue.Queue
    qsize, empty, full = queue_class.qsize, queue_class.empty, queue_class.full
    # They call `_qsize` under the lock. Of one that the program wrote, frayed records
    # what it does.
    counts = (queue_class._qsize, queue.LifoQueue._qsize, queue.PriorityQueue._qsize)
    live = patches.live

    def bare(jobs: Any) -> Any:
        """The lock to look at `jobs` with, if that can go without frayed."""
        if live[0] and getattr(jobs._qsize, "__func__", None) in counts:
            if _keeps_items_in_c(jobs):
                return own_lock_of_a_queue(jobs.mutex)
            record_every_use(jobs.mutex)  # the container's `__len__` runs under it
        return None

    @wraps(qsize)
    def tracked_qsize(self: Any) -> Any:
        __tracebackhide__ = True
        if (lock := bare(self)) is None:
            return qsize(self)
        with lock:
            return self._qsize()

    @wraps(empty)
    def tracked_empty(self: Any) -> Any:
        __tracebackhide__ = True
        if (lock := bare(self)) is None:
            return empty(self)
        with lock:
            return not self._qsize()

    @wraps(full)
    def tracked_full(self: Any) -> Any:
        __tracebackhide__ = True
        if (lock := bare(self)) is None:
            return full(self)
        with lock:
            return 0 < self.maxsize <= self._qsize()

    patches.set(queue_class, "qsize", tracked_qsize)
    patches.set(queue_class, "empty", tracked_empty)
    patches.set(queue_class, "full", tracked_full)


def install(patches: Patches) -> None:
    _install_put(patches)
    _install_queue(patches)
    _install_looks(patches)
    patches.set(SimpleQueue, "_frayed_tracking", True)
    patches.set(queue, "SimpleQueue", SimpleQueue)
    patches.set(_queue, "SimpleQueue", SimpleQueue)

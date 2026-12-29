"""`Queue.put` comes before `get`, and `task_done` before `join`. The same for
`SimpleQueue`, which has no tasks.

A queue has one clock for all its items. That can order threads that are not ordered,
which hides a race, but never invents one.
"""

import _queue
import queue
import sys
from concurrent.futures import process
from functools import wraps
from typing import Any, Final

from frayed import runtime
from frayed.sync import (
    Clocks,
    Patches,
    channel_of,
    made_internally,
    receive,
    send,
    set_clock,
)
from frayed.sync.handoffs import CONDITION

# A `queue.Queue` keeps these clocks on its `not_empty`.
ITEMS = "items"
TASKS = "tasks"

_ORIGINAL: Final = _queue.SimpleQueue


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
                if made_internally(sys._getframe(1)):
                    self._frayed_clocks[ITEMS] = None
            except Exception:
                runtime.record_fault()
        return self

    def put(self, item: Any, block: bool = True, timeout: float | None = None) -> None:
        if self._frayed_tracking:
            send(self, ITEMS)
        super().put(item, block, timeout)

    def put_nowait(self, item: Any) -> None:
        if self._frayed_tracking:
            send(self, ITEMS)
        super().put_nowait(item)

    def get(self, block: bool = True, timeout: float | None = None) -> Any:
        __tracebackhide__ = True
        item = super().get(block, timeout)
        # The item is taken and cannot go back to the front, so it has to arrive,
        # even without stack left for frayed.
        if self._frayed_tracking:
            try:
                receive(self, ITEMS)
            except RecursionError:
                pass
        return item

    def get_nowait(self) -> Any:
        __tracebackhide__ = True
        item = super().get_nowait()
        # The item is taken and cannot go back to the front, so it has to arrive,
        # even without stack left for frayed.
        if self._frayed_tracking:
            try:
                receive(self, ITEMS)
            except RecursionError:
                pass
        return item

    # A subclass keeps the usual message.
    def __reduce_ex__(self, protocol: Any) -> Any:
        if type(self) is SimpleQueue:
            raise TypeError("cannot pickle '_queue.SimpleQueue' object")
        return super().__reduce_ex__(protocol)


def _install_queue(patches: Patches) -> None:
    queue_class: Any = queue.Queue
    init, put, get = queue_class.__init__, queue_class.put, queue_class.get
    task_done, join = queue_class.task_done, queue_class.join

    @wraps(init)
    def tracked_init(self: Any, *args: Any, **kwargs: Any) -> None:
        __tracebackhide__ = True
        init(self, *args, **kwargs)
        # The queue in which a process pool keeps its tasks orders nothing.
        if sys._getframe(1).f_globals.get("__name__") == process.__name__:
            set_clock(self.not_empty, ITEMS, None)
            set_clock(self.not_empty, TASKS, None)
        # A program can wait on `all_tasks_done` itself, as a `join` with a time limit
        # does. Such a wait receives from `task_done` like `join`.
        set_clock(self.all_tasks_done, CONDITION, channel_of(self.not_empty, TASKS))

    def tracked_put(
        self: Any, item: object, block: bool = True, timeout: float | None = None
    ) -> None:
        send(self.not_empty, ITEMS)
        put(self, item, block, timeout)

    def tracked_get(
        self: Any, block: bool = True, timeout: float | None = None
    ) -> object:
        item = get(self, block, timeout)
        receive(self.not_empty, ITEMS)
        return item

    def tracked_task_done(self: Any) -> None:
        send(self.not_empty, TASKS)
        task_done(self)

    def tracked_join(self: Any) -> None:
        join(self)
        receive(self.not_empty, TASKS)

    patches.set(queue_class, "__init__", tracked_init)
    patches.set(queue_class, "put", tracked_put)
    patches.set(queue_class, "get", tracked_get)
    patches.set(queue_class, "task_done", tracked_task_done)
    patches.set(queue_class, "join", tracked_join)


def install(patches: Patches) -> None:
    _install_queue(patches)
    patches.set(SimpleQueue, "_frayed_tracking", True)
    patches.set(queue, "SimpleQueue", SimpleQueue)
    patches.set(_queue, "SimpleQueue", SimpleQueue)

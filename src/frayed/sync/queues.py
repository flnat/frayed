"""`Queue.put` comes before `get`, and `task_done` before `join`. The same for
`SimpleQueue`, which has no tasks.

A queue has one clock for all its items. That can order threads that are not ordered,
which hides a race, but never invents one.
"""

import _queue
import queue
import sys
from typing import Any, Final

from frayed.sync import Clocks, Patches, made_internally, receive, send

# A `queue.Queue` keeps these clocks on its `not_empty`.
ITEMS = "items"
TASKS = "tasks"

_ORIGINAL: Final = _queue.SimpleQueue


class _SimpleQueueType(type):
    def __call__(cls, *args: Any, **kwargs: Any) -> Any:
        # A thread pool has a queue of its own, which orders nothing.
        if cls is SimpleQueue and made_internally(sys._getframe(1)):
            return _ORIGINAL(*args, **kwargs)
        return super().__call__(*args, **kwargs)

    # Queues made before, or for the standard library, are of the original type.
    def __instancecheck__(cls, instance: object) -> bool:
        if cls is SimpleQueue:
            return isinstance(instance, _ORIGINAL)
        return super().__instancecheck__(instance)

    def __subclasscheck__(cls, subclass: type) -> bool:
        if cls is SimpleQueue:
            return issubclass(subclass, _ORIGINAL)
        return super().__subclasscheck__(subclass)


class SimpleQueue(_queue.SimpleQueue[Any], metaclass=_SimpleQueueType):
    """`queue.SimpleQueue` is written in C and takes no other methods, so this stands
    in for it."""

    # It shows itself as the original, and is found as that by `pickle`.
    __module__ = "_queue"
    __slots__ = ("_frayed_clocks",)
    _frayed_clocks: Clocks

    def __new__(cls, *args: Any, **kwargs: Any) -> SimpleQueue:
        self = super().__new__(cls, *args, **kwargs)
        self._frayed_clocks = Clocks()
        return self

    def put(self, item: Any, block: bool = True, timeout: float | None = None) -> None:
        send(self, ITEMS)
        super().put(item, block, timeout)

    def put_nowait(self, item: Any) -> None:
        send(self, ITEMS)
        super().put_nowait(item)

    def get(self, block: bool = True, timeout: float | None = None) -> Any:
        __tracebackhide__ = True
        item = super().get(block, timeout)
        # The item is taken and cannot go back to the front, so it has to arrive,
        # even without stack left for frayed.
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
    put, get = queue_class.put, queue_class.get
    task_done, join = queue_class.task_done, queue_class.join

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

    patches.set(queue_class, "put", tracked_put)
    patches.set(queue_class, "get", tracked_get)
    patches.set(queue_class, "task_done", tracked_task_done)
    patches.set(queue_class, "join", tracked_join)


def install(patches: Patches) -> None:
    _install_queue(patches)
    patches.set(queue, "SimpleQueue", SimpleQueue)
    patches.set(_queue, "SimpleQueue", SimpleQueue)

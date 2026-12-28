"""`Queue.put` comes before `get`, and `task_done` before `join`.

A queue has one clock for all its items. That can order threads that are not ordered,
which hides a race, but never invents one.
"""

import queue
from typing import Any

from frayed import runtime
from frayed.core.events import Channel
from frayed.sync import Patches


def _channel(owner: Any, name: str) -> Channel | None:
    channels: dict[str, Any] = owner.__dict__
    channel = channels.get(name)
    if channel is None:
        channel = channels.setdefault(name, runtime.new_channel())
    return channel  # type: ignore[no-any-return]


def install(patches: Patches) -> None:
    queue_class: Any = queue.Queue
    put, get = queue_class.put, queue_class.get
    task_done, join = queue_class.task_done, queue_class.join

    def tracked_put(
        self: Any, item: object, block: bool = True, timeout: float | None = None
    ) -> None:
        runtime.sending(_channel(self, "_frayed_items"))
        put(self, item, block, timeout)

    def tracked_get(
        self: Any, block: bool = True, timeout: float | None = None
    ) -> object:
        item = get(self, block, timeout)
        runtime.received(_channel(self, "_frayed_items"))
        return item

    def tracked_task_done(self: Any) -> None:
        runtime.sending(_channel(self, "_frayed_tasks"))
        task_done(self)

    def tracked_join(self: Any) -> None:
        join(self)
        runtime.received(_channel(self, "_frayed_tasks"))

    patches.set(queue_class, "put", tracked_put)
    patches.set(queue_class, "get", tracked_get)
    patches.set(queue_class, "task_done", tracked_task_done)
    patches.set(queue_class, "join", tracked_join)

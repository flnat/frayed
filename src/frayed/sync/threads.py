"""`Thread.start` comes before everything in the thread, which comes before `join`.

A thread's clocks are on the condition of the event that says it has started.
"""

import threading
from typing import Any

from frayed.sync import Patches, receive, send

STARTED = "started"
FINISHED = "finished"


def install(patches: Patches) -> None:
    thread_class: Any = threading.Thread
    start, join = thread_class.start, thread_class.join
    bootstrap = thread_class._bootstrap_inner

    def tracked_start(self: Any) -> None:
        # Without `__init__` there is nothing to send from, and `start` says so.
        if self._initialized:
            send(self._started._cond, STARTED)
        start(self)

    def tracked_bootstrap(self: Any) -> None:
        # The one event with which a new thread takes over from its starter
        receive(self._started._cond, STARTED, start=True)
        try:
            bootstrap(self)
        finally:
            send(self._started._cond, FINISHED)

    def tracked_join(self: Any, timeout: float | None = None) -> None:
        join(self, timeout)
        if not self.is_alive():
            receive(self._started._cond, FINISHED)

    patches.set(thread_class, "start", tracked_start)
    patches.set(thread_class, "_bootstrap_inner", tracked_bootstrap)
    patches.set(thread_class, "join", tracked_join)

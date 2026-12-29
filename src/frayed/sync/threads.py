"""`Thread.start` comes before everything in the thread, which comes before `join`.

A thread's clocks are on the condition of the event that says it has started.
"""

import threading
from typing import Any

from frayed import runtime
from frayed.sync import Patches, channel_of, receive, send, take_over

STARTED = "started"
FINISHED = "finished"


def install(patches: Patches) -> None:
    thread_class: Any = threading.Thread
    start, join = thread_class.start, thread_class.join
    bootstrap = thread_class._bootstrap_inner
    # What `join` goes by. A subclass can say what it likes in `is_alive`.
    is_alive = thread_class.is_alive
    live = patches.live

    def tracked_start(self: Any) -> None:
        # Without `__init__` there is nothing to send from, and `start` says so.
        if live[0] and self._initialized:
            send(self._started._cond, STARTED)
        start(self)

    def tracked_bootstrap(self: Any) -> None:
        take_over(self._started._cond, STARTED)
        try:
            bootstrap(self)
        finally:
            # The thread's local data goes after this, and `join` waits for that too.
            if runtime.active():
                runtime.exiting(channel_of(self._started._cond, FINISHED))

    def tracked_join(self: Any, timeout: float | None = None) -> None:
        join(self, timeout)
        if live[0] and not is_alive(self):
            receive(self._started._cond, FINISHED)

    patches.set(thread_class, "start", tracked_start)
    patches.set(thread_class, "_bootstrap_inner", tracked_bootstrap)
    patches.set(thread_class, "join", tracked_join)

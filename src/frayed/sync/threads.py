"""`Thread.start` comes before everything in the thread, which comes before `join`."""

import threading
from threading import Thread
from typing import Any

from frayed import runtime
from frayed.sync import Patches


def install(patches: Patches) -> None:
    thread_class: Any = threading.Thread
    start, join = thread_class.start, thread_class.join
    bootstrap = thread_class._bootstrap_inner

    def tracked_start(self: Any) -> None:
        if "_frayed_started" not in self.__dict__:
            # Not with setattr, which a subclass can override.
            self.__dict__["_frayed_started"] = runtime.new_channel()
            self.__dict__["_frayed_finished"] = runtime.new_channel()
        runtime.sending(self.__dict__["_frayed_started"])
        start(self)

    def tracked_bootstrap(self: Any) -> None:
        runtime.received(self.__dict__.get("_frayed_started"), start=True)
        try:
            bootstrap(self)
        finally:
            runtime.sending(self.__dict__.get("_frayed_finished"))

    def tracked_join(self: Thread, timeout: float | None = None) -> None:
        join(self, timeout)
        if not self.is_alive():
            runtime.received(self.__dict__.get("_frayed_finished"))

    patches.set(thread_class, "start", tracked_start)
    patches.set(thread_class, "_bootstrap_inner", tracked_bootstrap)
    patches.set(thread_class, "join", tracked_join)

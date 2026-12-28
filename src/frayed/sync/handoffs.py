"""`Event.set` comes before `wait`, `notify` before `wait`, `release` before `acquire`,
and every arrival at a `Barrier` before anyone leaves.

Each object has one clock. That can order threads that are not ordered, which hides a
race, but never invents one. A call that fails or times out receives nothing.

`Event`, `Barrier` and semaphores are built on a `Condition`. That one is made by
`threading` itself, so it orders nothing on top of them.
"""

import sys
import threading
from collections.abc import Callable
from functools import wraps
from typing import Any

from frayed import runtime
from frayed.sync import (
    Patches,
    forget_clock,
    made_internally,
    order_nothing_by,
    receive,
    send,
)


def _skip_internal(patches: Patches, cls: Any) -> None:
    """Order nothing by the objects that the standard library makes for itself."""
    init = cls.__init__

    @wraps(init)
    def tracked_init(self: Any, *args: Any, **kwargs: Any) -> None:
        __tracebackhide__ = True
        init(self, *args, **kwargs)
        try:
            if made_internally(sys._getframe(1)):
                order_nothing_by(self)
        except Exception:
            runtime.record_fault()

    patches.set(cls, "__init__", tracked_init)


def _install_event(patches: Patches) -> None:
    event: Any = threading.Event
    set_, wait, is_set = event.set, event.wait, event.is_set

    @wraps(set_)
    def tracked_set(self: Any) -> None:
        send(self)
        set_(self)

    @wraps(wait)
    def tracked_wait(self: Any, timeout: float | None = None) -> bool:
        __tracebackhide__ = True
        signaled: bool = wait(self, timeout)
        if signaled:
            receive(self)
        return signaled

    @wraps(is_set)
    def tracked_is_set(self: Any) -> bool:
        flag: bool = is_set(self)
        if flag:
            receive(self)
        return flag

    _skip_internal(patches, event)
    patches.set(event, "set", tracked_set)
    patches.set(event, "wait", tracked_wait)
    patches.set(event, "is_set", tracked_is_set)


def _install_condition(patches: Patches) -> None:
    condition: Any = threading.Condition
    wait, wait_for = condition.wait, condition.wait_for
    notify = condition.notify

    @wraps(wait)
    def tracked_wait(self: Any, timeout: float | None = None) -> bool:
        __tracebackhide__ = True
        notified: bool = wait(self, timeout)
        if notified:
            receive(self)
        return notified

    @wraps(wait_for)
    def tracked_wait_for(
        self: Any, predicate: Callable[[], Any], timeout: float | None = None
    ) -> Any:
        __tracebackhide__ = True
        result = wait_for(self, predicate, timeout)
        # Also if there was nothing to wait for any more. Whether the notification came
        # before this call or during it is a matter of timing.
        if result:
            receive(self)
        return result

    @wraps(notify)
    def tracked_notify(self: Any, n: int = 1) -> None:
        __tracebackhide__ = True
        notify(self, n)
        # Afterwards, because `notify` raises without the lock. No waiter returns before
        # this thread has let go of it.
        send(self)

    _skip_internal(patches, condition)
    patches.set(condition, "wait", tracked_wait)
    patches.set(condition, "wait_for", tracked_wait_for)
    patches.set(condition, "notify", tracked_notify)


def _install_semaphores(patches: Patches) -> None:
    semaphore: Any = threading.Semaphore
    bounded: Any = threading.BoundedSemaphore
    acquire, release = semaphore.acquire, semaphore.release
    bounded_release = bounded.release

    @wraps(acquire)
    def tracked_acquire(
        self: Any, blocking: bool = True, timeout: float | None = None
    ) -> bool:
        __tracebackhide__ = True
        acquired: bool = acquire(self, blocking, timeout)
        if acquired:
            try:
                receive(self)
            except BaseException:
                # A signal handler raised, say. The permit goes back, as if that had
                # happened before it was taken.
                release(self)
                raise
        return acquired

    @wraps(release)
    def tracked_release(self: Any, n: int = 1) -> None:
        __tracebackhide__ = True
        # Otherwise `release` raises. Its own test, so that a bad `n` fails alike.
        if not n < 1:
            send(self)
        release(self, n)

    @wraps(bounded_release)
    def tracked_bounded_release(self: Any, n: int = 1) -> None:
        __tracebackhide__ = True
        # One release too many raises as well.
        if not n < 1 and self._value + n <= self._initial_value:
            send(self)
        bounded_release(self, n)

    _skip_internal(patches, semaphore)
    patches.set(semaphore, "acquire", tracked_acquire)
    # The class holds on to the function it started with.
    patches.set(semaphore, "__enter__", tracked_acquire)
    patches.set(semaphore, "release", tracked_release)
    patches.set(bounded, "release", tracked_bounded_release)


def _install_barrier(patches: Patches) -> None:
    """A barrier keeps one clock for each round.

    These three methods run while the barrier holds its lock: `_wait` for every arrival
    but the last, `_release` for the last one, and `_exit` for everyone who leaves.
    """
    barrier: Any = threading.Barrier
    wait, release, exit_ = barrier._wait, barrier._release, barrier._exit

    @wraps(wait)
    def tracked_wait(self: Any, timeout: float | None) -> None:
        __tracebackhide__ = True
        send(self)
        wait(self, timeout)  # raises if the round breaks
        receive(self)

    @wraps(release)
    def tracked_release(self: Any) -> None:
        __tracebackhide__ = True
        receive(self)  # the action comes after every arrival
        release(self)
        # Everyone else still waits for the barrier's lock. So this is early enough for
        # what the action did, and for what this thread did before it arrived.
        send(self)

    @wraps(exit_)
    def tracked_exit(self: Any) -> None:
        exit_(self)
        # The next round gets a clock of its own, which nothing of this one reaches,
        # also if it broke.
        if self._count == 0:
            forget_clock(self)

    patches.set(barrier, "_wait", tracked_wait)
    patches.set(barrier, "_release", tracked_release)
    patches.set(barrier, "_exit", tracked_exit)


def install(patches: Patches) -> None:
    _install_event(patches)
    _install_condition(patches)
    _install_semaphores(patches)
    _install_barrier(patches)

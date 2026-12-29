"""`Event.set` comes before `wait`, `notify` before `wait`, `release` before `acquire`,
and every arrival at a `Barrier` before anyone leaves.

Each object has one clock. That can order threads that are not ordered, which hides a
race, but never invents one. A call that fails or times out receives nothing.

An `Event`, `Barrier` or semaphore keeps its clock with the condition that it is built
on. That one is made by `threading` itself, so it orders nothing on top of them.
"""

import threading
from collections.abc import Callable
from concurrent.futures import _base, process
from functools import wraps
from typing import Any

from frayed import runtime
from frayed.sync import (
    CLOCKS,
    Patches,
    Waiters,
    current_thread,
    forget_clock,
    getframe,
    getframemodulename,
    has_clock,
    made_internally,
    receive,
    send,
    set_clock,
)
from frayed.sync.locks import record_every_use, send_again_on_release

EVENT = "event"
CONDITION = "condition"
SEMAPHORE = "semaphore"
BARRIER = "barrier"

# The condition of a future is how its end is handed over, so it orders also where the
# standard library makes the future for itself.
_FUTURE = _base.Future.__init__.__code__
# Marks the condition of a task of a process pool
PROCESS_TASK = "process_task"
# What a call goes through on its way from who ends a future to `notify`
_ENDS_A_FUTURE = (__name__, "frayed.sync.futures", "threading", _base.__name__)


def _skip_internal(
    patches: Patches, cls: Any, holder: Callable[[Any], object], name: str
) -> None:
    """Order nothing by the objects that the standard library makes for itself."""
    init = cls.__init__

    @wraps(init)
    def tracked_init(self: Any, *args: Any, **kwargs: Any) -> None:
        __tracebackhide__ = True
        init(self, *args, **kwargs)
        try:
            made_by = getframe().f_back  # None as the function of a thread
            if made_by and made_by.f_code is not _FUTURE and made_internally(made_by):
                set_clock(holder(self), name, None)
        except Exception:
            runtime.record_fault()

    patches.set(cls, "__init__", tracked_init)


def _told_by_the_pool(condition: object) -> bool:
    """Whether a process pool is telling how one of its tasks ended.

    The thread that does has heard from everybody who uses the pool, and hands nothing
    of that on. What the task comes after was sent when it was submitted.
    """
    if not has_clock(condition, PROCESS_TASK) or not isinstance(
        current_thread(), process._ExecutorManagerThread
    ):
        return False
    # A done callback of the program runs in that thread too, and can cancel tasks.
    caller = getframe(1)
    while caller.f_back and caller.f_globals.get("__name__") in _ENDS_A_FUTURE:
        caller = caller.f_back
    return caller.f_globals.get("__name__") == process.__name__


class _Answer:
    """What the predicate of a `wait_for` returned. Keeps how that asked for its truth,
    so that nobody has to ask again."""

    __slots__ = ("true", "value")

    def __init__(self, value: object) -> None:
        self.value = value
        self.true = False

    def __bool__(self) -> bool:
        self.true = bool(self.value)
        return self.true


def _install_event(patches: Patches) -> None:
    event: Any = threading.Event
    set_, wait, is_set = event.set, event.wait, event.is_set
    live = patches.live

    @wraps(set_)
    def tracked_set(self: Any) -> None:
        if live[0]:
            send(self._cond, EVENT)
        set_(self)

    @wraps(wait)
    def tracked_wait(self: Any, timeout: float | None = None) -> bool:
        __tracebackhide__ = True
        signaled: bool = wait(self, timeout)
        if signaled and live[0]:
            receive(self._cond, EVENT)
        return signaled

    @wraps(is_set)
    def tracked_is_set(self: Any) -> bool:
        flag: bool = is_set(self)
        if flag and live[0]:
            receive(self._cond, EVENT)
        return flag

    _skip_internal(patches, event, lambda self: self._cond, EVENT)
    patches.set(event, "set", tracked_set)
    patches.set(event, "wait", tracked_wait)
    patches.set(event, "is_set", tracked_is_set)


def _install_condition(patches: Patches) -> None:
    condition: Any = threading.Condition
    init, wait, wait_for = condition.__init__, condition.wait, condition.wait_for
    notify = condition.notify
    live = patches.live

    @wraps(init)
    def tracked_init(self: Any, *args: Any, **kwargs: Any) -> None:
        __tracebackhide__ = True
        init(self, *args, **kwargs)
        self._waiters = Waiters()  # before anyone can wait on it
        # `queue` runs such a class's code under its lock, if the program puts one of
        # these in the place of a queue's own.
        if type(self) is not condition:
            record_every_use(self._lock)

    @wraps(wait)
    def tracked_wait(self: Any, timeout: float | None = None) -> bool:
        __tracebackhide__ = True
        notified: bool = wait(self, timeout)
        # `queue` receives for itself, once it has let go of its lock.
        if notified and live[0] and getframemodulename(1) != "queue":
            receive(self, CONDITION)
        return notified

    @wraps(wait_for)
    def tracked_wait_for(
        self: Any, predicate: Callable[[], Any], timeout: float | None = None
    ) -> Any:
        __tracebackhide__ = True
        if not live[0]:
            return wait_for(self, predicate, timeout)
        answer: _Answer = wait_for(self, lambda: _Answer(predicate()), timeout)
        # Also if there was nothing to wait for any more. Whether the notification came
        # before this call or during it is a matter of timing.
        if answer.true:
            receive(self, CONDITION)
        return answer.value

    @wraps(notify)
    def tracked_notify(self: Any, n: int = 1) -> None:
        __tracebackhide__ = True
        notify(self, n)
        if not live[0]:
            return
        # Most are of a queue, and order nothing.
        clocks = getattr(self._waiters, CLOCKS, None)
        if clocks is not None and clocks.get(CONDITION, clocks) is None:
            return
        depth = 1
        while getframemodulename(depth) == "threading":  # `notify_all`
            depth += 1
        # `queues` hands over for what `queue` notifies, and takes no memory under the
        # queue's lock.
        if getframemodulename(depth) == "queue":
            return
        # Afterwards, because `notify` raises without the lock. No waiter returns before
        # this thread has let go of it.
        try:
            if not _told_by_the_pool(self) and (channel := send(self, CONDITION)):
                # Also what this thread still does under the lock comes before every
                # waiter's return.
                send_again_on_release(self._lock, channel)
        except RecursionError:
            # A future and a queue notify halfway through their own calls, which must
            # not stop there.
            runtime.lost_event(runtime.LOST)

    patches.set(condition, "__init__", tracked_init)
    _skip_internal(patches, condition, lambda self: self, CONDITION)
    patches.set(condition, "wait", tracked_wait)
    patches.set(condition, "wait_for", tracked_wait_for)
    patches.set(condition, "notify", tracked_notify)


def _install_semaphores(patches: Patches) -> None:
    semaphore: Any = threading.Semaphore
    bounded: Any = threading.BoundedSemaphore
    acquire, release = semaphore.acquire, semaphore.release
    bounded_release = bounded.release
    live = patches.live

    @wraps(acquire)
    def tracked_acquire(
        self: Any, blocking: bool = True, timeout: float | None = None
    ) -> bool:
        __tracebackhide__ = True
        acquired: bool = acquire(self, blocking, timeout)
        if acquired and live[0]:
            try:
                receive(self._cond, SEMAPHORE)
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
        handing = live[0] and not n < 1
        try:
            if handing:
                send(self._cond, SEMAPHORE)
        finally:
            # The permits go back also if a signal handler raised in frayed's event.
            release(self, n)
        if live[0]:
            try:
                runtime.given_back()
            except RecursionError:
                pass  # what waits goes at a later one

    @wraps(bounded_release)
    def tracked_bounded_release(self: Any, n: int = 1) -> None:
        __tracebackhide__ = True
        # One release too many raises as well.
        handing = live[0] and not n < 1 and self._value + n <= self._initial_value
        try:
            if handing:
                send(self._cond, SEMAPHORE)
        finally:
            bounded_release(self, n)
        if live[0]:
            try:
                runtime.given_back()
            except RecursionError:
                pass

    _skip_internal(patches, semaphore, lambda self: self._cond, SEMAPHORE)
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
        send(self._cond, BARRIER)
        wait(self, timeout)  # raises if the round breaks
        receive(self._cond, BARRIER)

    @wraps(release)
    def tracked_release(self: Any) -> None:
        __tracebackhide__ = True
        try:
            receive(self._cond, BARRIER)  # the action comes after every arrival
        finally:
            release(self)  # or the others wait for ever
        # Everyone else still waits for the barrier's lock. So this is early enough for
        # what the action did, and for what this thread did before it arrived.
        send(self._cond, BARRIER)

    @wraps(exit_)
    def tracked_exit(self: Any) -> None:
        exit_(self)
        # The next round gets a clock of its own, which nothing of this one reaches,
        # also if it broke.
        if self._count == 0:
            forget_clock(self._cond, BARRIER)

    patches.set(barrier, "_wait", tracked_wait)
    patches.set(barrier, "_release", tracked_release)
    patches.set(barrier, "_exit", tracked_exit)


def install(patches: Patches) -> None:
    _install_event(patches)
    _install_condition(patches)
    _install_semaphores(patches)
    _install_barrier(patches)

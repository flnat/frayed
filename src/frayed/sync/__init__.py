"""Replaces synchronization in the standard library with versions that send events."""

import sys
import threading
from collections import deque
from collections.abc import Callable
from concurrent.futures import thread
from types import FrameType
from typing import Any, Final

from frayed import runtime
from frayed.core.events import Channel

# As they were when frayed was imported: a test can replace either, and its stand-in
# would then be called whenever the program makes a lock or a queue, or a process pool
# ends a task.
getframe: Final = sys._getframe
current_thread: Final = threading.current_thread

# What these modules make for themselves is a detail of a queue, a future and so on.
# Tracking it would order threads that merely use the same one.
INTERNAL = ("threading", "queue", "concurrent.futures", "logging")

# Making one of these objects is part of making another one, whose caller counts. Taken
# now, before anything is replaced.
_PART_OF_ANOTHER = (
    # `Condition()` makes the lock that its user then holds.
    threading.Condition.__init__.__code__,
    threading.BoundedSemaphore.__init__.__code__,
    # `Timer.finished` is there for the user to wait on.
    threading.Timer.__init__.__code__,
)

# Here a thread pool calls a task. What that makes is the user's, also if the task is a
# class of the standard library, as in `pool.submit(threading.Event)`.
_CALLS_A_TASK = thread.WorkerContext.run.__code__


def made_internally(frame: FrameType | None) -> bool:
    """Whether the standard library makes an object for itself, called from `frame`."""
    while frame:
        module = frame.f_globals.get("__name__")
        if not isinstance(module, str):
            break
        ours = module.startswith(f"{__name__}.")
        if not ours and all(frame.f_code is not code for code in _PART_OF_ANOTHER):
            if frame.f_code is _CALLS_A_TASK:
                break
            return any(
                module == name or module.startswith(f"{name}.") for name in INTERNAL
            )
        frame = frame.f_back
    return False


# An object's clocks are kept in a private part of it: the condition that it is built
# on, which lives exactly as long as it does, also for its finalizers, and which its
# copies share. A condition keeps them with its waiters, so that its own attributes stay
# as they are. `SimpleQueue` is a class of frayed's own and has a slot.
CLOCKS = "_frayed_clocks"


class Clocks(dict[str, Channel | None]):
    """The clocks of one object, by name. None where nothing is to be ordered."""

    # A pickle has a plain dict in their place, which needs nothing from frayed. Clocks
    # hold locks, and a condition can keep them in its attributes.
    def __reduce__(self) -> tuple[Any, ...]:
        return dict, ()


# Taken now, before anything is replaced
_REPLACING = threading.RLock()


class Waiters(deque[Any]):
    """The waiters of a condition, with the clocks that are kept there."""

    __slots__ = ("_frayed_clocks",)

    # With arguments, because `deque` calls its type to copy itself.
    def __init__(self, *args: Any) -> None:
        super().__init__(*args)
        self._frayed_clocks = Clocks()

    # A pickle is a plain deque, which needs nothing from frayed.
    def __reduce__(self) -> tuple[Any, ...]:
        return deque, (list(self),)


def _clocks_of(holder: Any) -> Clocks:
    clocks = getattr(holder, CLOCKS, None)
    if not isinstance(clocks, Clocks):
        clocks = getattr(getattr(holder, "_waiters", None), CLOCKS, None)
    if not isinstance(clocks, Clocks):
        # A condition made before frayed started, or one from a pickle. In one step, so
        # that all threads get the same ones.
        clocks = holder.__dict__.setdefault(CLOCKS, Clocks())
        if not isinstance(clocks, Clocks):
            with _REPLACING:  # the empty dict that a pickle left
                clocks = holder.__dict__[CLOCKS]
                if not isinstance(clocks, Clocks):
                    clocks = holder.__dict__[CLOCKS] = Clocks()
    return clocks


def channel_of(holder: object, name: str) -> Channel | None:
    """The clock that `holder` has as `name`, made when first needed.

    None if nothing is to be ordered by it.
    """
    try:
        clocks = _clocks_of(holder)
        if name not in clocks:
            clocks.setdefault(name, runtime.new_channel())
        return clocks[name]
    except Exception:
        runtime.record_fault()
        return None


def set_clock(holder: object, name: str, clock: Channel | None) -> None:
    """Use `clock` as `name` on `holder`. With None, nothing is ordered by it."""
    try:
        _clocks_of(holder)[name] = clock
    except Exception:
        runtime.record_fault()


def has_clock(holder: object, name: str) -> bool:
    try:
        return name in _clocks_of(holder)
    except Exception:
        runtime.record_fault()
        return False


def forget_clock(holder: object, name: str) -> None:
    """The next hand-off starts from a new clock."""
    try:
        _clocks_of(holder).pop(name, None)
    except Exception:
        runtime.record_fault()


# With frayed stopped, as in a forked child, no clock is looked up: another thread of
# the parent may have been in the middle of adding one.


def send(holder: Any, name: str) -> Channel | None:
    """Call before the real hand-off. Returns the clock it went to."""
    if not runtime.active():
        return None
    channel = channel_of(holder, name)
    runtime.sending(channel)
    return channel


def receive(holder: Any, name: str) -> None:
    """Call after the real hand-off."""
    if runtime.active():
        runtime.received(channel_of(holder, name))


def take_over(holder: Any, name: str) -> None:
    """`receive` for the one event with which a new thread takes over from its starter.

    See `Core.on_receive`.
    """
    if runtime.active():
        runtime.received(channel_of(holder, name), start=True)


class Patches:
    """Attributes that were replaced, and how to put them back."""

    def __init__(self) -> None:
        self._undo: list[Callable[[], None]] = []

    def set(self, owner: Any, name: str, value: object) -> None:
        original = getattr(owner, name)
        self._undo.append(lambda: setattr(owner, name, original))
        setattr(owner, name, value)

    def undo(self) -> None:
        while self._undo:
            self._undo.pop()()


def install() -> Patches:
    from frayed.sync import futures, handoffs, locks, queues, threads

    patches = Patches()
    try:
        for module in (locks, threads, queues, handoffs, futures):
            module.install(patches)
    except BaseException:
        patches.undo()
        raise
    return patches

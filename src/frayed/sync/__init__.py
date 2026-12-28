"""Replaces synchronization in the standard library with versions that send events."""

import threading
import weakref
from collections.abc import Callable
from types import FrameType
from typing import Any

from frayed import runtime
from frayed.core.events import Channel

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


def made_internally(frame: FrameType | None) -> bool:
    """Whether the standard library makes an object for itself, called from `frame`."""
    while frame:
        module = frame.f_globals.get("__name__")
        if not isinstance(module, str):
            break
        ours = module.startswith(f"{__name__}.")
        if not ours and all(frame.f_code is not code for code in _PART_OF_ANOTHER):
            return any(
                module == name or module.startswith(f"{name}.") for name in INTERNAL
            )
        frame = frame.f_back
    return False


# The clock of an event, condition, semaphore or barrier
CLOCK = "_frayed_clock"

# The clocks of the objects that order threads, by address. Kept here and not on the
# objects: a subclass may copy or pickle its `__dict__`.
_clocks: dict[int, tuple[weakref.ref[Any], dict[str, Channel | None]]] = {}


def _clocks_of(owner: object) -> dict[str, Channel | None]:
    key = id(owner)
    entry = _clocks.get(key)
    if entry is None:
        # Bound now: an object can die while this module is being torn down.
        def gone(_: object, pop: Callable[..., object] = _clocks.pop) -> None:
            pop(key, None)

        # In one step, so that all threads get the same one.
        entry = _clocks.setdefault(key, (weakref.ref(owner, gone), {}))
    return entry[1]


def channel_of(owner: object, name: str) -> Channel | None:
    """The clock that `owner` has as `name`, made when first needed.

    None if nothing is to be ordered by `owner`.
    """
    try:
        clocks = _clocks_of(owner)
        if name not in clocks:
            clocks.setdefault(name, runtime.new_channel())
        return clocks[name]
    except Exception:
        runtime.record_fault()
        return None


def order_nothing_by(owner: object) -> None:
    try:
        _clocks_of(owner)[CLOCK] = None
    except Exception:
        runtime.record_fault()


def forget_clock(owner: object) -> None:
    """The next hand-off through `owner` starts from a new clock."""
    try:
        _clocks_of(owner).pop(CLOCK, None)
    except Exception:
        runtime.record_fault()


def send(owner: Any, name: str = CLOCK) -> None:
    """Call before the real hand-off through `owner`."""
    runtime.sending(channel_of(owner, name))


def receive(owner: Any, name: str = CLOCK) -> None:
    """Call after the real hand-off through `owner`."""
    runtime.received(channel_of(owner, name))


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

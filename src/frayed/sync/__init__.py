"""Replaces synchronization in the standard library with versions that send events."""

import sys
import threading
import weakref
from collections import deque
from collections.abc import Callable
from concurrent.futures import _base, thread
from functools import partial
from types import FrameType, ModuleType
from typing import Any, Final

from frayed import runtime
from frayed.core.events import Channel
from frayed.modules import names_of

# As they were when frayed was imported: a test can replace them, and its stand-ins
# would then be called whenever the program makes or takes a lock or a queue, or a
# process pool ends a task.
getframe: Final = sys._getframe
getframemodulename: Final = sys._getframemodulename
current_thread: Final = threading.current_thread

# What these modules make for themselves is a detail of a queue, a future and so on.
# Tracking it would order threads that merely use the same one.
INTERNAL = ("threading", "queue", "concurrent.futures", "logging")

# Making one of these objects is part of making another one, whose caller counts. Taken
# now, before anything is replaced.
_PART_OF_ANOTHER = (
    # A function that makes a lock for its caller.
    getattr(threading.RLock, "__code__", None),
    # `Condition()` makes the lock that its user then holds.
    threading.Condition.__init__.__code__,
    threading.BoundedSemaphore.__init__.__code__,
    # `Timer.finished` is there for the user to wait on.
    threading.Timer.__init__.__code__,
)

# The locks that these make need no events, unless a subclass of the program takes them,
# see `for_itself_alone`. A barrier runs the program's action under its lock.
HELD_ONLY_BY_THREADING = (
    threading.Event.__init__.__code__,
    threading.Semaphore.__init__.__code__,
)

# `threading` makes a lock in the child of a fork and takes it, before frayed is told of
# the fork. frayed must stay out: a thread that the child didn't inherit can have held a
# lock of one of the tables that frayed would write to.
_AFTER_FORK: Final = getattr(threading, "_after_fork").__code__  # noqa: B009

# Here a thread pool calls a task. What that makes is the user's, also if the task is a
# class of the standard library, as in `pool.submit(threading.Event)`.
_CALLS_A_TASK = thread.WorkerContext.run.__code__

# Where `unittest.mock` calls what stands behind a mock, such as `wraps`, and where
# `mock.patch` calls its `new_callable`. What that makes is the user's too.
_CALLS_FOR_THE_PROGRAM = ("_execute_mock_call", "__enter__")


_FUTURE = _base.Future.__init__.__code__
_HANDOFFS = f"{__name__}.handoffs"


def made_in_a_forked_child(frame: FrameType | None) -> bool:
    """Whether `threading.RLock`, which runs in `frame`, is called by `_after_fork`."""
    return frame is not None and getattr(frame.f_back, "f_code", None) is _AFTER_FORK


def made_for_a_future(frame: FrameType | None) -> bool:
    """Whether a lock is that of the condition of a future of the standard library.

    No code of the program runs under it, and `futures.wait` holds that of every future
    at once, which takes long if each of them is recorded.
    """
    while frame and frame.f_globals.get("__name__") in ("threading", _HANDOFFS):
        frame = frame.f_back
    return (
        frame is not None
        and frame.f_code is _FUTURE
        and for_itself_alone(frame.f_locals.get("self"))
    )


def for_itself_alone(made: object) -> bool:
    """Whether only the standard library ever holds the lock inside `made`. A subclass
    of the program can run code under it.
    """
    return type(made).__module__.partition(".")[0] in ("threading", "concurrent")


def made_internally(frame: FrameType | None) -> bool:
    """Whether `INTERNAL` makes an object for itself, called from `frame`."""
    module = _maker(frame)
    return any(module == name or module.startswith(f"{name}.") for name in INTERNAL)


def made_by_library(frame: FrameType | None) -> bool:
    """Whether a lock that is made here keeps others out and orders nothing.

    Those are the locks that threads share who merely use the same queue, handler or
    mock. Of any other module's lock, frayed can't tell whether it is how that module
    hands something over, and rather misses a race than reports correct code.
    """
    return made_internally(frame) or _maker(frame) == "unittest.mock"


def _maker(frame: FrameType | None) -> str:
    """The module that makes an object, called from `frame`. Empty if that is none of
    frayed's business, as for what a task of a pool makes.
    """
    while frame:
        module = frame.f_globals.get("__name__")
        if not isinstance(module, str):
            break
        ours = module.startswith(f"{__name__}.")
        if not ours and all(frame.f_code is not code for code in _PART_OF_ANOTHER):
            if frame.f_code is _CALLS_A_TASK:
                break
            if module == "unittest.mock":
                if frame.f_code.co_name in _CALLS_FOR_THE_PROGRAM:
                    break
            return module
        frame = frame.f_back
    return ""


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


def clock_of(condition: object, name: str) -> Channel | None:
    """The clock that a condition has as `name`, without making one."""
    clocks = getattr(getattr(condition, "_waiters", None), CLOCKS, None)
    return clocks.get(name) if isinstance(clocks, Clocks) else None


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
    """Attributes that were replaced, and how to put them back.

    A program can hold on to a method that was replaced, and call it after that, down to
    the end of the interpreter, when frayed's modules have been emptied under it. So
    every public method looks at `live` first. Once that says no, it needs nothing from
    a module of frayed.
    """

    def __init__(self) -> None:
        self._undo: list[Callable[[], None]] = []
        # A list, so that the closures that hold it see the change
        self.live = [True]
        # What was replaced in a module of the standard library, by the original's `id`
        self.in_modules: dict[int, tuple[object, object]] = {}
        # The modules that were imported before, with locks or queues that are not seen,
        # and those with thread-local data or thread identity that is not
        self.unseen: list[str] = []
        self.unseen_data: list[str] = []
        # Whether a pool has started a worker: only its tasks are judged by those
        self.used_a_pool = False

    def set(self, owner: Any, name: str, value: object) -> None:
        original = getattr(owner, name)
        self._undo.append(lambda: setattr(owner, name, original))
        setattr(owner, name, value)
        if isinstance(owner, ModuleType):
            self.in_modules[id(original)] = original, value

    def set_item(
        self,
        module: weakref.ref[ModuleType],
        name: str,
        original: object,
        value: object,
    ) -> None:
        """Put `value` where `module` has `original` under `name`. That is undone only
        for a name that still has `value` then, not for one that the program has used
        for something else. The program can drop the module, so frayed doesn't keep it.
        """
        names = names_of(module()) or {}
        # As `dict` does it, so that no code of the program runs.
        if dict.get(names, name) is original:
            self._undo.append(partial(_put_back, module, name, value, original))
            dict.__setitem__(names, name, value)

    def on_undo(self, action: Callable[[], None]) -> None:
        self._undo.append(action)

    def undo(self) -> None:
        self.live[0] = False
        while self._undo:
            self._undo.pop()()


def _put_back(
    module: weakref.ref[ModuleType], name: str, ours: object, original: object
) -> None:
    names = names_of(module()) or {}
    if dict.get(names, name) is ours:
        dict.__setitem__(names, name, original)


def install() -> Patches:
    from frayed import collector
    from frayed.sync import earlier, futures, handoffs, locks, queues, tasks, threads

    patches = Patches()
    try:
        # The collector first, so that it is put back last. `earlier` last: it needs
        # to know what the others have replaced.
        modules = (collector, locks, threads, queues, handoffs, futures, tasks, earlier)
        for module in modules:
            module.install(patches)
    except BaseException:
        patches.undo()
        raise
    return patches

"""`threading.Lock` and `threading.RLock`."""

import _thread
import sys
import threading
from types import FrameType, TracebackType
from typing import Any, ClassVar, NoReturn

from frayed import runtime
from frayed.sync import Patches

# Locks made in these modules are details of queues, futures and so on. Tracking them
# would order threads that merely use the same queue.
INTERNAL = ("threading", "queue", "concurrent.futures", "logging")


def _is_internal(module: object) -> bool:
    return isinstance(module, str) and any(
        module == name or module.startswith(f"{name}.") for name in INTERNAL
    )


def _made_internally(caller: FrameType) -> bool:
    if caller.f_code is threading.Condition.__init__.__code__:
        # `Condition()` makes the lock that its user then holds. What matters is who
        # made the condition.
        outer: FrameType | None = caller
        while outer and outer.f_globals.get("__name__") == "threading":
            outer = outer.f_back
        caller = outer or caller
    return _is_internal(caller.f_globals.get("__name__"))


class _LockType(type):
    original: Any

    def __call__(cls, *args: Any, **kwargs: Any) -> Any:
        if _made_internally(sys._getframe(1)):
            return cls.original(*args, **kwargs)
        return super().__call__(*args, **kwargs)

    def __instancecheck__(cls, instance: object) -> bool:
        return super().__instancecheck__(instance) or isinstance(instance, cls.original)


class _Tracked:
    __slots__ = ("__weakref__", "_channel", "_lock")
    original: ClassVar[Any]

    def __init__(self) -> None:
        self._lock = self.original()
        self._channel = runtime.new_channel(self)

    def acquire(self, blocking: bool = True, timeout: float = -1) -> bool:
        acquired: bool = self._lock.acquire(blocking, timeout)
        if acquired:
            runtime.acquired(self._channel)
        return acquired

    def release(self) -> None:
        runtime.releasing(self._channel)
        self._lock.release()

    def locked(self) -> bool:
        locked: bool = self._lock.locked()
        return locked

    __enter__ = acquire

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        self.release()

    def _at_fork_reinit(self) -> None:
        self._lock._at_fork_reinit()

    def __repr__(self) -> str:
        return repr(self._lock)

    def __reduce__(self) -> NoReturn:
        raise TypeError(f"cannot pickle '{type(self._lock).__qualname__}' object")


class Lock(_Tracked, metaclass=_LockType):
    __slots__ = ()
    original = _thread.allocate_lock().__class__

    acquire_lock = _Tracked.acquire
    release_lock = _Tracked.release
    locked_lock = _Tracked.locked


class RLock(_Tracked, metaclass=_LockType):
    __slots__ = ()
    original = _thread.RLock

    # `threading.Condition` uses these to let go of the lock while it waits.

    def _release_save(self) -> object:
        depth = self._recursion_count()
        for _ in range(depth):
            runtime.releasing(self._channel)
        return depth, self._lock._release_save()

    def _acquire_restore(self, saved: tuple[int, object]) -> None:
        depth, state = saved
        self._lock._acquire_restore(state)
        for _ in range(depth):
            runtime.acquired(self._channel)

    def _is_owned(self) -> bool:
        owned: bool = self._lock._is_owned()
        return owned

    def _recursion_count(self) -> int:
        count: int = self._lock._recursion_count()
        return count


def install(patches: Patches) -> None:
    patches.set(threading, "Lock", Lock)
    patches.set(threading, "RLock", RLock)

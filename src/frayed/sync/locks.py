"""`threading.Lock` and `threading.RLock`."""

import _thread
import sys
import threading
from types import TracebackType
from typing import Any, ClassVar, NoReturn

from frayed import runtime
from frayed.core.events import Channel
from frayed.sync import Patches, made_internally


class _LockType(type):
    original: Any

    def __call__(cls, *args: Any, **kwargs: Any) -> Any:
        if made_internally(sys._getframe(1)):
            return cls.original(*args, **kwargs)
        return super().__call__(*args, **kwargs)

    def __instancecheck__(cls, instance: object) -> bool:
        return super().__instancecheck__(instance) or isinstance(instance, cls.original)


class _Tracked:
    __slots__ = ("__weakref__", "_channel", "_lock", "_notified")
    original: ClassVar[Any]

    def __init__(self) -> None:
        self._lock = self.original()
        self._channel = runtime.new_channel(self)
        # The clocks of conditions that were notified while the lock was held
        self._notified: tuple[Channel, ...] = ()

    def acquire(self, blocking: bool = True, timeout: float = -1) -> bool:
        acquired: bool = self._lock.acquire(blocking, timeout)
        if acquired:
            runtime.acquired(self._channel)
        return acquired

    def release(self) -> None:
        if self._notified:
            self._send_notified(last=True)
        runtime.releasing(self._channel)
        self._lock.release()

    def _send_notified(self, last: bool) -> None:
        """Send again for every `notify`, before the lock is let go of."""
        for channel in self._notified:
            runtime.sending(channel)
        if last:
            self._notified = ()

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
        raise TypeError(f"cannot pickle '_thread.{type(self._lock).__name__}' object")


class Lock(_Tracked, metaclass=_LockType):
    __slots__ = ()
    original = _thread.allocate_lock().__class__

    acquire_lock = _Tracked.acquire
    release_lock = _Tracked.release
    locked_lock = _Tracked.locked


class RLock(_Tracked, metaclass=_LockType):
    __slots__ = ()
    original = _thread.RLock

    def release(self) -> None:
        if self._notified:
            # Only the outermost release lets go of the lock.
            self._send_notified(last=self._recursion_count() <= 1)
        runtime.releasing(self._channel)
        self._lock.release()

    # `threading.Condition` uses these to let go of the lock while it waits.

    def _release_save(self) -> object:
        if self._notified:
            self._send_notified(last=True)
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


def send_again_on_release(lock: object, channel: Channel) -> None:
    """Send to `channel` once more when `lock`, if frayed's, is let go of."""
    if isinstance(lock, _Tracked) and channel not in lock._notified:
        lock._notified += (channel,)


def install(patches: Patches) -> None:
    patches.set(threading, "Lock", Lock)
    patches.set(threading, "RLock", RLock)

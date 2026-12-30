"""`threading.Lock` and `threading.RLock`.

The standard library's own locks, such as that of a `logging` handler or of a queue,
are tracked too: what runs under one is protected, and nothing is ordered by it. A
program that takes a queue's lock does so to look at the queue, and receives what has
been handed over there.

Code must not be able to tell the tracked locks from the real ones. Their classes are
named like the originals, their instances say that they are of the original class, and
`isinstance` works both ways.
"""

import _thread
import copyreg
import sys
import threading
from typing import Any, ClassVar, NoReturn

from frayed import collector, runtime
from frayed.core.events import Channel
from frayed.sync import (
    HELD_ONLY_BY_THREADING,
    Patches,
    clock_of,
    for_itself_alone,
    getframe,
    getframemodulename,
    made_by_library,
    made_for_a_future,
    made_in_a_forked_child,
    set_clock,
)

# A condition takes its lock for whoever takes the condition, and `wait` passes through
# frayed's wrapper of it on the way.
_TAKES_IT_FOR_OTHERS = ("threading", __name__, "frayed.sync.handoffs")

# The clock of a queue's `task_done`, on its `all_tasks_done`
_DONE = "done"


class _LockType(type):
    original: Any
    _frayed_tracking: bool

    def __call__(cls, *args: Any, **kwargs: Any) -> Any:
        # Without frayed's globals, which may be gone by then. A subclass stays one.
        if not cls._frayed_tracking and "original" in vars(cls):
            return cls.original(*args, **kwargs)
        # None where no Python code calls, as when this is the function of a thread
        maker = getframe().f_back
        if maker and any(maker.f_code is code for code in HELD_ONLY_BY_THREADING):
            if for_itself_alone(maker.f_locals.get("self")):
                return cls.original(*args, **kwargs)
        elif made_for_a_future(maker) or made_in_a_forked_child(maker):
            return cls.original(*args, **kwargs)
        return super().__call__(*args, **kwargs)

    # Locks made before, or for the standard library, are of the original class. That
    # makes them instances of `Lock` or `RLock`, not of a subclass of `RLock`.
    def __instancecheck__(cls, instance: object) -> bool:
        original = cls.__dict__.get("original")
        if original and isinstance(instance, original):
            return True
        return super().__instancecheck__(instance)

    def __subclasscheck__(cls, subclass: type) -> bool:
        original = cls.__dict__.get("original")
        if original and issubclass(subclass, original):
            return True
        return super().__subclasscheck__(subclass)


class _Tracked:
    """A lock of the program or of the standard library.

    It can outlive frayed, down to the end of the interpreter, when this module has been
    emptied under it. So once frayed stops, it needs nothing from the module.
    """

    __slots__ = (
        "__weakref__",
        "_channel",
        "_frayed_key",
        "_lock",
        "_notified",
        "_plain",
        "_skipped",
        "_told",
    )
    original: ClassVar[Any]
    _key_class: ClassVar[type[collector.Key]] = collector.Key
    _frayed_tracking: ClassVar[bool] = False  # on while frayed runs
    # From 3.15 on, the real `__exit__` wants exactly three arguments.
    _exits_with_three: ClassVar[bool] = sys.version_info >= (3, 15)

    # The arguments are for the original to judge.
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self._lock = self.original(*args, **kwargs)
        # For the record of the locks that are taken
        self._frayed_key = self._key_class(self)
        self._channel: Channel | None = None
        if self._frayed_tracking:
            # A lock of the standard library keeps others out, but must not order
            # threads that merely use the same handler or queue.
            library = made_by_library(getframe(1))
            self._channel = runtime.new_channel(self, orders=not library)
        # The clocks of conditions that were notified while the lock was held
        self._notified: tuple[Channel, ...] = ()
        # What the program receives when it takes the lock, see `receive_when_taken`
        self._told: tuple[Channel, ...] = ()
        # Whether `queue` runs none of the program's code under this lock. None until
        # something is known.
        self._plain: bool | None = None
        # Whether the holder took it without an event. Only the holder changes this.
        self._skipped = False

    # What a look at `__class__` shows, and what `isinstance` with the original class
    # goes by. A subclass of `RLock` stays what it is.
    @property  # type: ignore[misc]  # nothing sets `__class__`
    def __class__(self) -> type:
        cls = type(self)
        original: type = cls.__dict__.get("original", cls)
        return original

    def acquire(self, blocking: bool = True, timeout: float = -1) -> bool:
        if not self._frayed_tracking:
            untracked: bool = self._lock.acquire(blocking, timeout)
            return untracked
        acquired = collector.acquire(self, blocking, timeout)
        if acquired:
            try:
                if self._told and self._learn(2) and self._plain:
                    # Nothing to record, and a finalizer may need this lock next.
                    self._skipped = True
                else:
                    collector.taken(self)
                    runtime.acquired(self._channel)
            except BaseException:
                # A signal handler raised, or the stack ran out. The lock goes back, as
                # if that had happened before it was taken.
                try:
                    collector.releasing(self)
                finally:
                    self._lock.release()
                raise
        return acquired

    def _learn(self, depth: int) -> bool:
        """Receive what was handed over, if the program takes the lock. `depth` leads to
        the frame that asks for it. Returns whether that is `queue`, which takes it for
        its own calls and those order nothing.

        For `queue` it takes no memory, so it looks at no frame object.
        """
        condition = 0  # where `threading` takes it for a condition, if it does
        while (module := getframemodulename(depth)) in _TAKES_IT_FOR_OTHERS:
            if module == "threading" and not condition:
                condition = depth
            depth += 1
        if module == "queue":
            # `functools.wraps` gives a function of the program that name. Where such
            # a one can be, the frame tells.
            if self._plain or getframe(depth).f_globals.get("__name__") == "queue":
                return True
        # Before the events, which take memory: see `collector.acquire`.
        collector.pause(self._plain is True)
        for channel in self._told:
            runtime.received(channel)
        if condition:
            taken_with = getframe(condition).f_locals.get("self")
            if done := clock_of(taken_with, _DONE):
                runtime.received(done)
        return False

    def release(self) -> None:
        recorded = False
        try:
            if self._skipped:
                self._skipped = False
            elif self._frayed_tracking:
                recorded = True
                try:
                    if self._notified:
                        self._send_notified()
                    runtime.releasing(self._channel)
                finally:
                    collector.releasing(self)
        except RecursionError:
            # frayed's own frames ran out of stack, which the program must not see.
            runtime.lost_event(runtime.LOST)
        finally:
            # Also if a signal handler raised in the event.
            self._lock.release()
        if recorded:
            # Also after that: what piled up while locks were taken is collected here.
            try:
                collector.released()
            except RecursionError:
                pass  # the lock is released, which the program must be able to rely on

    def _send_notified(self) -> None:
        """Send again for every `notify`, before the lock is let go of."""
        for channel in self._notified:
            runtime.sending(channel)
        if self._lets_go():
            self._notified = ()

    def _lets_go(self) -> bool:
        """Whether the next release lets go of the lock."""
        return True

    def locked(self) -> bool:
        locked: bool = self._lock.locked()
        return locked

    __enter__ = acquire

    # By name, so that a call makes no tuple: a collection could start here, under the
    # lock. `more` is the empty tuple that there always is, and `...` what a call left
    # out.
    def __exit__(
        self, a: object = ..., b: object = ..., c: object = ..., *more: object
    ) -> None:
        if (c is ... or more) and self._exits_with_three:
            # The original raises for any other number, and keeps the lock.
            self._lock.__exit__(*[each for each in (a, b, c) if each is not ...], *more)
        # Not through `release`: without stack for that call, the lock would stay shut.
        recorded = False
        try:
            if self._skipped:
                self._skipped = False
            elif self._frayed_tracking:
                recorded = True
                try:
                    if self._notified:
                        self._send_notified()
                    runtime.releasing(self._channel)
                finally:
                    collector.releasing(self)
        except RecursionError:
            runtime.lost_event(runtime.LOST)
        finally:
            self._lock.release()
        if recorded:
            try:
                collector.released()
            except RecursionError:
                pass

    def _at_fork_reinit(self) -> None:
        self._lock._at_fork_reinit()

    def __repr__(self) -> str:
        return repr(self._lock)

    def __reduce__(self) -> NoReturn:
        raise TypeError(f"cannot pickle '_thread.{type(self._lock).__name__}' object")


class Lock(_Tracked, metaclass=_LockType):
    __module__ = "_thread"
    __qualname__ = "lock"
    __slots__ = ()
    original = _thread.allocate_lock().__class__

    def __init_subclass__(cls) -> NoReturn:
        raise TypeError("type '_thread.lock' is not an acceptable base type")

    acquire_lock = _Tracked.acquire
    release_lock = _Tracked.release
    locked_lock = _Tracked.locked


class RLock(_Tracked, metaclass=_LockType):
    __module__ = "_thread"
    __slots__ = ()
    original = _thread.RLock

    def _lets_go(self) -> bool:
        # Only the outermost release does. A release of another thread's lock, for which
        # the count is 0, raises and lets go of nothing.
        return self._recursion_count() == 1

    # `threading.Condition` uses these to let go of the lock while it waits.

    def _release_save(self) -> object:
        depth = self._recursion_count()
        if self._frayed_tracking:
            for channel in self._notified:  # lets go of the lock at any depth
                runtime.sending(channel)
            self._notified = ()
            for _ in range(depth):
                runtime.releasing(self._channel)
            # No valve here: the thread is about to wait.
            collector.releasing(self, everything=True)
        return depth, self._lock._release_save()

    def _acquire_restore(self, saved: tuple[int, object]) -> None:
        depth, state = saved
        if self._frayed_tracking:
            collector.pause()
        self._lock._acquire_restore(state)
        if self._frayed_tracking:
            # The caller relies on holding the lock afterwards, also if this fails.
            try:
                collector.taken(self)
            except RecursionError:
                runtime.lost_event(runtime.LOST)
            for _ in range(depth):
                runtime.acquired(self._channel)

    def _is_owned(self) -> bool:
        owned: bool = self._lock._is_owned()
        return owned

    def _recursion_count(self) -> int:
        count: int = self._lock._recursion_count()
        return count


Lock.__name__ = "lock"


def _named(name: str) -> type:
    """What `pickle` calls to get one of these classes back."""
    found: type = getattr(threading, name)
    return found


def _reduce_class(cls: type) -> Any:
    # `pickle` looks a class up by its name, and these names belong to the originals.
    if cls is Lock:
        return _named, ("Lock",)
    if cls is RLock:
        return _named, ("_CRLock",)
    return cls.__qualname__  # a subclass is found by its own name


copyreg.pickle(_LockType, _reduce_class)


def receive_when_taken(
    lock: object, channels: tuple[Channel, ...], plain: bool
) -> None:
    """Whenever the program takes `lock`, if frayed's, receive from `channels`.

    With `plain`, `queue` runs none of the program's code under it.
    """
    if isinstance(lock, _Tracked):
        lock._told = channels
        # A condition on it may have been made already, see `record_every_use`.
        lock._plain = plain and lock._plain is not False


def receive_when_taken_with(condition: object, channel: Channel) -> None:
    """The program receives from `channel` too if it takes the lock of `condition`
    with it, as with `with condition:`.
    """
    set_clock(condition, _DONE, channel)


def record_every_use(lock: object) -> None:
    """The program's code runs under `lock` after all."""
    if isinstance(lock, _Tracked):
        lock._plain = False


def own_lock_of_a_queue(lock: object) -> Any:
    """The real lock inside `lock`, if `lock` is what a queue made for itself, else
    None. Whoever takes the real one records nothing.
    """
    # Only a queue's own lock is told what to receive.
    if type(lock) is Lock and lock._told:
        return lock._lock
    return None


def send_again_on_release(lock: object, channel: Channel) -> None:
    """Send to `channel` once more when `lock`, if frayed's, is let go of."""
    if isinstance(lock, _Tracked) and channel not in lock._notified:
        lock._notified += (channel,)


def install(patches: Patches) -> None:
    condition: Any = threading.Condition
    restore = condition._acquire_restore

    def tracked_restore(self: Any, saved: object) -> None:
        lock = self._lock
        if type(lock) is not Lock:
            restore(self, saved)
            return
        # `Condition.wait` takes a `Lock` back with this. Its caller relies on holding
        # it afterwards, also if frayed's event fails.
        if lock._frayed_tracking and not lock._plain:
            collector.pause()
        lock._lock.acquire()
        if lock._told and lock._learn(2) and lock._plain:
            lock._skipped = True
        else:
            if lock._frayed_tracking:
                try:
                    collector.taken(lock)
                except RecursionError:
                    runtime.lost_event(runtime.LOST)
            runtime.acquired(lock._channel)

    save = condition._release_save

    def tracked_save(self: Any) -> object:
        lock = self._lock
        if type(lock) is not Lock:
            return save(self)
        # `Condition.wait` lets go of a `Lock` with this, and takes it back only if the
        # call returns. So the real release comes last: if a signal handler raises
        # before it, the caller still holds the lock, as it then expects to.
        if lock._skipped:
            lock._skipped = False
        elif lock._frayed_tracking:
            try:
                if lock._notified:
                    lock._send_notified()
                runtime.releasing(lock._channel)
            except RecursionError:
                runtime.lost_event(runtime.LOST)
            # Not before, and no valve: a signal handler that raises in the events
            # leaves the lock taken, and after them the thread is about to wait.
            collector.releasing(lock)
        lock._lock.release()
        return None

    exit_ = condition.__exit__

    # In place of the original, not around it: one more level of calls, and the stack
    # could run out before the lock is let go of.
    def tracked_exit(
        self: Any, a: object = ..., b: object = ..., c: object = ..., *more: object
    ) -> object:
        # `queue` lets go of its locks this way. The original would take memory to pass
        # the call on, and a collection could start whose finalizers need the lock.
        lock = self._lock
        if type(lock) is Lock and lock._skipped:
            lock._skipped = False
            return lock._lock.release()
        return lock.__exit__(a, b, c, *more)

    # What `inspect` shows of both is what it showed before.
    tracked_exit.__wrapped__ = exit_  # type: ignore[attr-defined]
    _Tracked.__exit__.__wrapped__ = Lock.original.__exit__  # type: ignore[attr-defined]
    patches.set(condition, "__exit__", tracked_exit)
    patches.set(_Tracked, "_frayed_tracking", True)
    patches.set(threading, "Lock", Lock)
    # `threading.RLock` stays the function that it is, and makes its locks with this.
    patches.set(threading, "_CRLock", RLock)
    patches.set(condition, "_acquire_restore", tracked_restore)
    patches.set(condition, "_release_save", tracked_save)

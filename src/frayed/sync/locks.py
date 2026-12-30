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
from functools import update_wrapper
from typing import Any, ClassVar, NoReturn, Self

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
    _frayed_original: Any
    _frayed_tracking: bool

    def __call__(cls, *args: Any, **kwargs: Any) -> Any:
        # Without frayed's globals, which may be gone by then. A subclass stays one.
        if not cls._frayed_tracking:
            if "_frayed_original" in vars(cls):
                return cls._frayed_original(*args, **kwargs)
            return super().__call__(*args, **kwargs)
        # None where no Python code calls, as when this is the function of a thread
        maker = getframe().f_back
        if maker and any(maker.f_code is code for code in HELD_ONLY_BY_THREADING):
            if for_itself_alone(maker.f_locals.get("self")):
                return cls._frayed_original(*args, **kwargs)
        elif made_for_a_future(maker) or made_in_a_forked_child(maker):
            return cls._frayed_original(*args, **kwargs)
        return super().__call__(*args, **kwargs)

    # By the name of `Lock` or `RLock`, as in `Lock.acquire(lock)`, a method can be
    # called with a lock that was made before frayed started, see `_for_any`. A call on
    # a lock doesn't come here. Without frayed's globals, as above.
    def __getattribute__(cls, name: str) -> Any:
        members = type.__getattribute__(cls, "__dict__")
        if "_frayed_for_any" in members and name in members["_frayed_for_any"]:
            return members["_frayed_for_any"][name]
        return type.__getattribute__(cls, name)

    # Locks made before, or for the standard library, are of the original class. That
    # makes them instances of `Lock` or `RLock`, not of a subclass of `RLock`.
    def __instancecheck__(cls, instance: object) -> bool:
        original = cls.__dict__.get("_frayed_original")
        if original and isinstance(instance, original):
            return True
        return super().__instancecheck__(instance)

    def __subclasscheck__(cls, subclass: type) -> bool:
        original = cls.__dict__.get("_frayed_original")
        if original and issubclass(subclass, original):
            return True
        return super().__subclasscheck__(subclass)

    # As a key, and in `type(lock) in (Lock, RLock)`, each of these classes stands for
    # its original: a table can be keyed by either, also one that was made before
    # frayed started. A subclass of the program's stands for itself.
    def __eq__(cls, other: object) -> bool:
        if cls is other:
            return True
        original = cls.__dict__.get("_frayed_original")
        if original is None:
            return NotImplemented
        return other is original or (
            type(other) is _LockType
            and other.__dict__.get("_frayed_original") is original
        )

    def __hash__(cls) -> int:
        return hash(cls.__dict__.get("_frayed_original") or id(cls))


class _Tracked:
    """A lock of the program or of the standard library.

    It can outlive frayed, down to the end of the interpreter, when this module has been
    emptied under it. So once frayed stops, it needs nothing from the module.
    """

    __slots__ = (
        "__weakref__",
        "_frayed_channel",
        "_frayed_key",
        "_frayed_lock",
        "_frayed_notified",
        "_frayed_plain",
        "_frayed_skipped",
        "_frayed_told",
    )
    _frayed_original: ClassVar[Any]
    _frayed_key_class: ClassVar[type[collector.Key]] = collector.Key
    _frayed_tracking: ClassVar[bool] = False  # on while frayed runs
    # From 3.15 on, the real `__exit__` wants exactly three arguments.
    _frayed_exits_with_three: ClassVar[bool] = sys.version_info >= (3, 15)

    _frayed_for_any: ClassVar[dict[str, Any]]
    _frayed_lock: Any
    # For the record of the locks that are taken
    _frayed_key: collector.Key
    _frayed_channel: Channel | None
    # The clocks of conditions that were notified while the lock was held
    _frayed_notified: tuple[Channel, ...]
    # What the program receives when it takes the lock, see `receive_when_taken`
    _frayed_told: tuple[Channel, ...]
    # Whether `queue` runs none of the program's code under this lock. None until
    # something is known.
    _frayed_plain: bool | None
    # Whether the holder took it without an event. Only the holder changes this.
    _frayed_skipped: bool

    # All in `__new__`, as a class of the program need not call `__init__`: the real
    # `RLock` works without.
    def __new__(cls, *args: Any, **kwargs: Any) -> Self:
        self = object.__new__(cls)
        # The original judges the arguments. It leaves them to a class that has an
        # `__init__` of its own, and so does this.
        if cls.__init__ is not object.__init__:
            args, kwargs = (), {}
        self._frayed_lock = self._frayed_original(*args, **kwargs)
        self._frayed_key = self._frayed_key_class(self)
        self._frayed_channel = None
        if self._frayed_tracking:
            # A lock of the standard library keeps others out, but must not order
            # threads that merely use the same handler or queue.
            library = made_by_library(getframe(1))
            self._frayed_channel = runtime.new_channel(self, orders=not library)
        self._frayed_notified = ()
        self._frayed_told = ()
        self._frayed_plain = None
        self._frayed_skipped = False
        return self

    # What a look at `__class__` shows, and what `isinstance` with the original class
    # goes by. A subclass of `RLock` stays what it is.
    @property  # type: ignore[misc]  # nothing sets `__class__`
    def __class__(self) -> type:
        cls = type(self)
        original: type = cls.__dict__.get("_frayed_original", cls)
        return original

    def acquire(self, blocking: bool = True, timeout: float = -1) -> bool:
        if not self._frayed_tracking:
            untracked: bool = self._frayed_lock.acquire(blocking, timeout)
            return untracked
        acquired = collector.acquire(self, blocking, timeout)
        if acquired:
            try:
                if self._frayed_told and self._frayed_learn(2) and self._frayed_plain:
                    # Nothing to record, and a finalizer may need this lock next.
                    self._frayed_skipped = True
                else:
                    collector.taken(self)
                    runtime.acquired(self._frayed_channel)
            except BaseException:
                # A signal handler raised, or the stack ran out. The lock goes back, as
                # if that had happened before it was taken.
                try:
                    collector.releasing(self)
                finally:
                    self._frayed_lock.release()
                raise
        return acquired

    def _frayed_learn(self, depth: int) -> bool:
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
            if (
                self._frayed_plain
                or getframe(depth).f_globals.get("__name__") == "queue"
            ):
                return True
        # Before the events, which take memory: see `collector.acquire`.
        collector.pause(self._frayed_plain is True)
        for channel in self._frayed_told:
            runtime.received(channel)
        if condition:
            taken_with = getframe(condition).f_locals.get("self")
            if done := clock_of(taken_with, _DONE):
                runtime.received(done)
        return False

    def release(self) -> None:
        recorded = False
        try:
            if self._frayed_skipped:
                self._frayed_skipped = False
            elif self._frayed_tracking:
                recorded = True
                try:
                    if self._frayed_notified:
                        self._frayed_send_notified()
                    runtime.releasing(self._frayed_channel)
                finally:
                    collector.releasing(self)
        except RecursionError:
            # frayed's own frames ran out of stack, which the program must not see.
            runtime.lost_event(runtime.LOST)
        finally:
            # Also if a signal handler raised in the event.
            self._frayed_lock.release()
        if recorded:
            # Also after that: what piled up while locks were taken is collected here.
            try:
                collector.released()
            except RecursionError:
                pass  # the lock is released, which the program must be able to rely on

    def _frayed_send_notified(self) -> None:
        """Send again for every `notify`, before the lock is let go of."""
        for channel in self._frayed_notified:
            runtime.sending(channel)
        if self._frayed_lets_go():
            self._frayed_notified = ()

    def _frayed_lets_go(self) -> bool:
        """Whether the next release lets go of the lock."""
        return True

    def locked(self) -> bool:
        locked: bool = self._frayed_lock.locked()
        return locked

    __enter__ = acquire

    # By name, so that a call makes no tuple: a collection could start here, under the
    # lock. `more` is the empty tuple that there always is, and `...` what a call left
    # out.
    def __exit__(
        self, a: object = ..., b: object = ..., c: object = ..., *more: object
    ) -> None:
        if (c is ... or more) and self._frayed_exits_with_three:
            # The original raises for any other number, and keeps the lock.
            self._frayed_lock.__exit__(
                *[each for each in (a, b, c) if each is not ...], *more
            )
        # Not through `release`: without stack for that call, the lock would stay shut.
        recorded = False
        try:
            if self._frayed_skipped:
                self._frayed_skipped = False
            elif self._frayed_tracking:
                recorded = True
                try:
                    if self._frayed_notified:
                        self._frayed_send_notified()
                    runtime.releasing(self._frayed_channel)
                finally:
                    collector.releasing(self)
        except RecursionError:
            runtime.lost_event(runtime.LOST)
        finally:
            self._frayed_lock.release()
        if recorded:
            try:
                collector.released()
            except RecursionError:
                pass

    def _at_fork_reinit(self) -> None:
        self._frayed_lock._at_fork_reinit()

    def __repr__(self) -> str:
        return repr(self._frayed_lock)

    def __reduce__(self) -> NoReturn:
        raise TypeError(
            f"cannot pickle '_thread.{type(self._frayed_lock).__name__}' object"
        )


class Lock(_Tracked, metaclass=_LockType):
    __module__ = "_thread"
    __qualname__ = "lock"
    __slots__ = ()
    _frayed_original = _thread.allocate_lock().__class__

    def __init_subclass__(cls) -> NoReturn:
        raise TypeError("type '_thread.lock' is not an acceptable base type")

    acquire_lock = _Tracked.acquire
    release_lock = _Tracked.release
    locked_lock = _Tracked.locked


class RLock(_Tracked, metaclass=_LockType):
    __module__ = "_thread"
    __slots__ = ()
    _frayed_original = _thread.RLock

    def _frayed_lets_go(self) -> bool:
        # Only the outermost release does. A release of another thread's lock, for which
        # the count is 0, raises and lets go of nothing.
        count: int = self._frayed_lock._recursion_count()
        return count == 1

    # `threading.Condition` uses these to let go of the lock while it waits.

    def _release_save(self) -> object:
        depth = self._frayed_lock._recursion_count()
        if self._frayed_tracking:
            for channel in self._frayed_notified:  # lets go of the lock at any depth
                runtime.sending(channel)
            self._frayed_notified = ()
            for _ in range(depth):
                runtime.releasing(self._frayed_channel)
            # No valve here: the thread is about to wait.
            collector.releasing(self, everything=True)
        return depth, self._frayed_lock._release_save()

    def _acquire_restore(self, saved: tuple[int, object]) -> None:
        depth, state = saved
        if self._frayed_tracking:
            collector.pause()
        self._frayed_lock._acquire_restore(state)
        if self._frayed_tracking:
            # The caller relies on holding the lock afterwards, also if this fails.
            try:
                collector.taken(self)
            except RecursionError:
                runtime.lost_event(runtime.LOST)
            for _ in range(depth):
                runtime.acquired(self._frayed_channel)

    def _is_owned(self) -> bool:
        owned: bool = self._frayed_lock._is_owned()
        return owned

    def _recursion_count(self) -> int:
        count: int = self._frayed_lock._recursion_count()
        return count


Lock.__name__ = "lock"

# What can be called by the name of a class with a lock as the first argument
_BY_NAME = (
    "__enter__",
    "__exit__",
    "__repr__",
    "_acquire_restore",
    "_at_fork_reinit",
    "_is_owned",
    "_recursion_count",
    "_release_save",
    "acquire",
    "acquire_lock",
    "locked",
    "locked_lock",
    "release",
    "release_lock",
)


def _for_any(cls: type[_Tracked], public: str, name: str) -> Any:
    """The method `name` of `cls` for a lock of frayed's. Anything else goes to the
    original's, which serves a lock that was made before frayed started and refuses the
    rest.
    """
    original, ours, tracked = cls._frayed_original, getattr(cls, name), _Tracked

    # With builtins only, as this can be kept beyond frayed.
    def method(lock: Any, /, *args: Any, **kwargs: Any) -> Any:
        if tracked in type(lock).__mro__:
            return ours(lock, *args, **kwargs)
        return getattr(original, name)(lock, *args, **kwargs)

    update_wrapper(method, ours)
    method.__qualname__ = f"{public}.{name}"  # where `pickle` finds it
    return method


for _cls, _public in ((Lock, "Lock"), (RLock, "RLock")):
    _cls._frayed_for_any = {
        name: _for_any(_cls, _public, name)
        for name in _BY_NAME
        if hasattr(_cls._frayed_original, name)
    }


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
    if reduced := cls.__dict__.get("_frayed_reduced"):
        return reduced
    return cls.__qualname__  # a subclass is found by its own name


copyreg.pickle(_LockType, _reduce_class)


def receive_when_taken(
    lock: object, channels: tuple[Channel, ...], plain: bool
) -> None:
    """Whenever the program takes `lock`, if frayed's, receive from `channels`.

    With `plain`, `queue` runs none of the program's code under it.
    """
    if isinstance(lock, _Tracked):
        lock._frayed_told = channels
        # A condition on it may have been made already, see `record_every_use`.
        lock._frayed_plain = plain and lock._frayed_plain is not False


def receive_when_taken_with(condition: object, channel: Channel) -> None:
    """The program receives from `channel` too if it takes the lock of `condition`
    with it, as with `with condition:`.
    """
    set_clock(condition, _DONE, channel)


def record_every_use(lock: object) -> None:
    """The program's code runs under `lock` after all."""
    if isinstance(lock, _Tracked):
        lock._frayed_plain = False


def own_lock_of_a_queue(lock: object) -> Any:
    """The real lock inside `lock`, if `lock` is what a queue made for itself, else
    None. Whoever takes the real one records nothing.
    """
    # Only a queue's own lock is told what to receive.
    if type(lock) is Lock and lock._frayed_told:
        return lock._frayed_lock
    return None


def send_again_on_release(lock: object, channel: Channel) -> None:
    """Send to `channel` once more when `lock`, if frayed's, is let go of."""
    if isinstance(lock, _Tracked) and channel not in lock._frayed_notified:
        lock._frayed_notified += (channel,)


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
        if lock._frayed_tracking and not lock._frayed_plain:
            collector.pause()
        lock._frayed_lock.acquire()
        if lock._frayed_told and lock._frayed_learn(2) and lock._frayed_plain:
            lock._frayed_skipped = True
        else:
            if lock._frayed_tracking:
                try:
                    collector.taken(lock)
                except RecursionError:
                    runtime.lost_event(runtime.LOST)
            runtime.acquired(lock._frayed_channel)

    save = condition._release_save

    def tracked_save(self: Any) -> object:
        lock = self._lock
        if type(lock) is not Lock:
            return save(self)
        # `Condition.wait` lets go of a `Lock` with this, and takes it back only if the
        # call returns. So the real release comes last: if a signal handler raises
        # before it, the caller still holds the lock, as it then expects to.
        if lock._frayed_skipped:
            lock._frayed_skipped = False
        elif lock._frayed_tracking:
            try:
                if lock._frayed_notified:
                    lock._frayed_send_notified()
                runtime.releasing(lock._frayed_channel)
            except RecursionError:
                runtime.lost_event(runtime.LOST)
            # Not before, and no valve: a signal handler that raises in the events
            # leaves the lock taken, and after them the thread is about to wait.
            collector.releasing(lock)
        lock._frayed_lock.release()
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
        if type(lock) is Lock and lock._frayed_skipped:
            lock._frayed_skipped = False
            return lock._frayed_lock.release()
        return lock.__exit__(a, b, c, *more)

    # What `inspect` shows of both is what it showed before.
    tracked_exit.__wrapped__ = exit_  # type: ignore[attr-defined]
    _Tracked.__exit__.__wrapped__ = Lock._frayed_original.__exit__  # type: ignore[attr-defined]
    patches.set(condition, "__exit__", tracked_exit)
    patches.set(_Tracked, "_frayed_tracking", True)
    patches.set(threading, "Lock", Lock)
    # `threading.RLock` stays the function that it is, and makes its locks with this.
    patches.set(threading, "_CRLock", RLock)
    patches.set(condition, "_acquire_restore", tracked_restore)
    patches.set(condition, "_release_save", tracked_save)

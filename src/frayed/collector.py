"""When the garbage collector may run, and which of the tracked locks are taken.

A collection can start wherever memory is taken, also in frayed's own code under a lock
of the program, and then run a finalizer that needs that lock: a program that never
hangs would hang. So from the first tracked lock that a test takes, frayed raises the
first threshold of the collector, so far that it starts by itself only once very much
has piled up. A program without frayed would have collected many times by then, also
under that lock. The threshold goes back as the test ends.

What piles up meanwhile is mostly collected earlier, by a thread that lets go of its
last lock: the valve. That thread holds none then, so a finalizer can't wait for it.

The lock of a plain `queue.Queue` is left out: frayed takes no memory while `queue`
holds it.

Changing the threshold stops all threads without the GIL, which takes far too long to
do for every lock. The program sees its own thresholds, and frayed never enables or
disables the collector.
"""

import gc
import os
import sys
import sysconfig
import weakref
from _thread import get_ident
from operator import index
from types import FrameType
from typing import TYPE_CHECKING, Any, Final, cast

if TYPE_CHECKING:
    from frayed.sync import Patches

# The valve opens once more than this many times the program's first threshold has piled
# up,
VALVE: Final = 10
# and without the GIL, where each collection looks at everything, also more than this
# share of the memory blocks that the last one left in use. Else a program with a large
# heap would spend its time in collections. CPython waits in the same way.
SHARE: Final = 8
# With the GIL, one collection looks at everything after allocations of this share of
# the memory blocks. The others look at young objects only.
FULL_SHARE: Final = 4
# Seconds that a finalizer inside frayed waits for a lock before it is named
PATIENCE = 5

_FREE_THREADED: Final = bool(sysconfig.get_config_var("Py_GIL_DISABLED"))
_MOST: Final = 2**31 - 1  # the collector takes a C int
_PACKAGE: Final = os.path.dirname(__file__) + os.sep
# Code of the program never runs on top of these, unless it interrupted them
_INSIDE: Final = (
    _PACKAGE + "core" + os.sep,
    __file__,
    _PACKAGE + "sync" + os.sep + "locks.py",
)
# Except on top of these functions of theirs, which call the program's code
_CALLING: Final = frozenset(
    {"__call__", "tracked_exit", "tracked_restore", "tracked_save"}
)

# What is called while the program runs, as it was when frayed was imported. A test can
# replace any of these, and its stand-in would then be called from here.
_blocks: Final = sys.getallocatedblocks
_collect: Final = gc.collect
_getframe: Final = sys._getframe
_get_count: Final = gc.get_count
_get_threshold: Final = gc.get_threshold
_is_enabled: Final = gc.isenabled
_set_threshold: Final = gc.set_threshold
_weak: Final = weakref.ref
_write: Final = os.write


class Key(weakref.ref[Any]):
    """A weak reference to a tracked lock, for the record of those that are taken. It
    compares by itself: a subclass of `RLock` can define `__eq__`, which a plain
    reference would go by.
    """

    __slots__ = ()
    __eq__ = object.__eq__
    __hash__ = object.__hash__


_on = False  # while frayed runs, except in a forked child
_nested = 0  # how many runs have started inside the run that is on
# The tracked locks that are taken: the thread that took each
_taken: dict[Key, int] = {}
# Those that were taken already when the last test ended, each with its thread. Every
# `get_ident` makes a new number, so the very same one means that the lock has not been
# taken anew since.
_old: dict[Key, int] = {}

_program = _get_threshold()  # the thresholds that the program set
_is_raised = False
_raised = 0  # the first threshold while it is raised
_valve = 0  # how much may pile up before the valve is looked at
_heap = 0  # memory blocks in use after the last collection of the valve
_since_full = 0
_collecting = False
_terminal = 2  # where to say something while pytest captures


def acquire(lock: Any, blocking: bool, timeout: float) -> bool:
    """Take the real lock of the tracked `lock`. Follow with `taken` if frayed records
    that it was taken.
    """
    # Before the lock is taken: a collection that is due runs here at the latest. Under
    # the lock of a plain queue frayed takes no memory, so that one needs no pause.
    if _on and not _is_raised and not lock._frayed_plain:
        _raise()
    acquired: bool
    if _on and blocking and timeout == -1:
        acquired = lock._frayed_lock.acquire(False) or _wait(lock._frayed_lock)
    else:
        acquired = lock._frayed_lock.acquire(blocking, timeout)
    return acquired


def pause(plain: bool = False) -> None:
    """Call before frayed takes memory under a lock that `acquire` didn't pause for.
    `plain` is the lock of a plain queue, which the program takes itself.
    """
    if _on:
        if not _is_raised:
            _raise()
        if plain and _valve:
            # A finalizer that puts into the queue needs this lock, so a collection
            # that is nearly due waits until it is let go of. The valve runs then.
            _set_threshold(_MOST)  # so that the count, a new tuple, starts none
            _set_threshold(max(_raised, min(_get_count()[0] + _valve, _MOST)))


def taken(lock: Any) -> None:
    """Call after the real acquire."""
    if _on:
        key = lock._frayed_key
        # An `RLock` that the thread has already is not taken anew: it can be one that
        # it has had since an earlier test. The lock says so. The record can't, which
        # still has a lock if a signal handler cut its release short.
        if lock._frayed_lets_go() or key not in _taken:
            _taken[key] = get_ident()
        # A test may have ended meanwhile and put the threshold back.
        if not _is_raised:
            _raise()


def releasing(lock: Any, everything: bool = False) -> None:
    """Call before the real release, while the lock is still taken. `everything` lets go
    of a lock that was taken more than once.
    """
    if _on and (everything or lock._frayed_lets_go()):
        key = lock._frayed_key
        _taken.pop(key, None)
        if _old:
            _old.pop(key, None)


def released() -> None:
    """Call after the real release."""
    if _on and _get_count()[0] > _valve:
        try:
            _open_valve()
        except RecursionError:
            pass  # the lock is released, which the program must be able to rely on


def idle(new_only: bool = False) -> bool:
    """Whether no thread has a tracked lock, or with `new_only` none that was taken
    since the last test ended.
    """
    if _taken:
        _forget_the_dead()
        if new_only:
            return all(_old.get(key) is by for key, by in _taken.copy().items())
    return not _taken


def test_began() -> None:
    """Call as a test begins, in the thread that runs it. The test can't leave taken
    what this thread holds by now, such as the lock of a plugin that has its own around
    each test.
    """
    if not _nested:
        ident = get_ident()
        # Not what another thread holds by now: a finalizer can't run while it does.
        _old.update({key: by for key, by in _taken.copy().items() if by == ident})


def test_ended() -> bool:
    """Call as a test ends. Returns whether a lock that was taken during it still is."""
    global _heap, _is_raised
    _forget_the_dead()
    if _nested:
        # No test of the run around this one ends here. A finalizer may need any lock
        # that is taken, and the threshold stays for that run's test.
        return bool(_taken)
    taken_now = _taken.copy()
    new = any(_old.get(key) is not by for key, by in taken_now.items())
    _old.clear()
    _old.update(taken_now)  # not old if it has been let go of and taken meanwhile
    if _is_raised and not taken_now:
        _is_raised = False
        # What the test took up is gone, or most of it. The next one must not be
        # allowed to pile up as much as this one did.
        _heap = min(_heap, _blocks())
        _set_limits()
        _set_threshold(_program[0])
        if _taken or _is_raised:  # taken meanwhile, or about to be
            _raise()
    return new


def _raise() -> None:
    global _is_raised
    # First, so that `test_ended` in another thread can't leave it set for a threshold
    # that is not raised.
    _is_raised = True
    _set_threshold(_raised)


def _forget_the_dead() -> None:
    # A lock that no longer exists can't be waited for.
    for key in _taken.copy():
        if key() is None:
            _taken.pop(key, None)
            _old.pop(key, None)


def _limit() -> int:
    """How much may pile up before the valve opens, as the heap is now."""
    if not _program[0]:
        return 0  # the program has switched the collector off
    limit = VALVE * _program[0]
    if _FREE_THREADED:
        limit = max(limit, _heap // SHARE)
    return min(limit, _MOST)


def _set_limits() -> None:
    global _raised, _valve
    _valve = _limit()
    # While a lock is taken, the collector starts by itself once half as much again has
    # piled up as opens the valve. So a lock that stays taken costs some memory, but not
    # ever more of it. Free-threaded 3.14 does not use again at once what such a
    # collection frees, so that the memory grows with this limit.
    raised = min(_valve + _valve // 2, _MOST)
    if raised != _raised:
        _raised = raised
        if _is_raised:
            _set_threshold(raised)


def turn_off() -> None:
    """Call in the child of a fork. It has one thread: what the others had taken stays
    taken, and frayed sends no more events.
    """
    global _nested, _old, _on, _taken
    if _on:
        _on = False
        _nested = 0
        # Not cleared: a thread that the child didn't inherit can have held the lock of
        # one of these at the fork, which then is held for good.
        _taken, _old = {}, {}
        _restore()


def _open_valve() -> None:
    """Collect, if this thread holds no tracked lock and much has piled up."""
    global _collecting, _heap, _since_full
    # A threshold of 0 and `gc.disable` both switch the automatic collection off.
    if _collecting or not _program[0] or not _is_enabled():
        return
    if _taken:
        _forget_the_dead()
        if get_ident() in _taken.copy().values():
            return
    piled = _get_count()[0]
    if piled > _limit():
        _collecting = True
        try:
            if _FREE_THREADED:
                _collect()
                _heap = _blocks()
            else:
                _since_full += piled
                full = _since_full > _blocks() // FULL_SHARE
                _collect(2 if full else 1)
                if full:
                    _since_full = 0
        finally:
            _collecting = False
        if _is_raised:
            _set_threshold(_raised)  # `pause` may have left room above it
    _set_limits()


def _wait(lock: Any) -> bool:
    """Wait for `lock` for good. A finalizer that runs inside frayed's code may wait for
    a lock that its own thread holds, and is named (BUG-03).
    """
    finalizer = _finalizer_inside_frayed(_getframe(1))
    if finalizer is not None:
        if lock.acquire(True, PATIENCE):
            return True
        code = finalizer.f_code
        _write(
            _terminal,
            (
                f"\nfrayed: a finalizer has waited {PATIENCE} s for a lock:"
                f" {code.co_qualname} ({code.co_filename}:{finalizer.f_lineno}). It"
                " started inside frayed's code. If its own thread holds the lock, the"
                " run is stuck.\n"
            ).encode(errors="replace"),
        )
    acquired: bool = lock.acquire()
    return acquired


def _finalizer_inside_frayed(frame: FrameType | None) -> FrameType | None:
    """The function of the program that frayed's code was interrupted by, or None.

    What runs on top of it, a finalizer or a signal handler, started by itself.
    """
    above = None
    while frame is not None:
        code = frame.f_code
        if not code.co_filename.startswith(_PACKAGE):
            # The core calls `typing.cast`, and a finalizer can start in there.
            if code is not cast.__code__:
                above = frame
        elif (
            above is not None
            and code.co_filename.startswith(_INSIDE)
            and code.co_name not in _CALLING
        ):
            return above
        frame = frame.f_back
    return None


def _get() -> tuple[int, int, int]:
    return _program


def _set(*thresholds: Any) -> None:
    global _program
    _set_threshold(*thresholds)  # which checks them
    # frayed never changes the later ones.
    _program = (index(thresholds[0]), *_get_threshold()[1:])
    _set_limits()
    if _is_raised:
        _set_threshold(_raised)


def _restore() -> None:
    global _is_raised
    if _is_raised:
        _is_raised = False
        _set_threshold(_program[0])


def install(patches: Patches) -> None:
    global _heap, _program, _since_full, _terminal
    module = sys.modules[__name__]
    if _on:
        # A run inside a run. The locks and the thresholds are those of the process, and
        # what is known of them stays.
        patches.set(module, "_nested", _nested + 1)
        return
    _program = _get_threshold()
    _taken.clear()
    _old.clear()
    _heap = _since_full = 0
    _set_limits()
    _terminal = os.dup(2)
    patches.on_undo(lambda: os.close(_terminal))
    patches.on_undo(_restore)
    # A module that was imported before frayed started gets these too, see `earlier`.
    _get.__wrapped__ = gc.get_threshold  # type: ignore[attr-defined]
    _set.__wrapped__ = gc.set_threshold  # type: ignore[attr-defined]
    patches.set(gc, "get_threshold", _get)
    patches.set(gc, "set_threshold", _set)
    patches.set(module, "_on", True)

"""A task of a pool is a thread of its own to the core, see `events.Core`.

The workers of `ThreadPoolExecutor` and `InterpreterPoolExecutor` are told to the core,
as are their initializers. What only its worker can reach keeps a task in order with
those before it: a thread-local, what is found by `get_ident`, `get_native_id` or
`current_thread`, and context variables.

The stand-ins for these are in place from the start, but look at nothing until a pool
starts its first worker. So a program without a pool pays next to nothing for them.
"""

import _thread
import functools
import sys
import threading
from collections.abc import Callable
from concurrent.futures import thread
from contextvars import Context, copy_context
from functools import partial, wraps
from types import BuiltinMethodType, FrameType, FunctionType, MethodType
from typing import Any, Final

from frayed import runtime
from frayed.core.events import Channel
from frayed.sync import Patches, getframe

# As they were when frayed was imported
_LOCAL: Final = _thread._local
_CURRENT_THREAD: Final = threading.current_thread

# Of each worker: how many tasks it runs, one inside another, and the context that it
# had before its initializer. Of the original class, so that looking here is not seen.
_here: Final = _LOCAL()
# What asks for the thread on behalf of nobody of the program. The thread-local class in
# Python does it for its user.
_STDLIB: Final = frozenset({*sys.stdlib_module_names, "frayed"} - {"_threading_local"})
# The old name of `current_thread`, a function of `threading` that calls it
_OLD_NAME: Final = getattr(getattr(threading, "currentThread", None), "__code__", None)
# What stands for a function that `functools.lru_cache` wraps
_CACHED: Final = type(functools.lru_cache(lambda: None))
_ABSENT: Final = object()

# While frayed runs, the number of runs, and whether the hooks are in
_runs: Final = [0]
_hooking: Final = _thread.allocate_lock()
# Whether they are in, for what `current_thread` looks at first
_on: Final = [False]
# The classes of thread-locals that have a hook, each with what it had itself
_hooked: list[tuple[type, object]] = []


class Local(_thread._local):
    """Stands in for `threading.local`. Its hook is put in as a pool starts a worker.

    It shows itself as the original. It has no metaclass, which would not go together
    with that of another base class, so a thread-local that was made before frayed
    started is not an instance of it.
    """

    __slots__ = ()


Local.__module__ = _LOCAL.__module__
Local.__name__ = Local.__qualname__ = _LOCAL.__name__
Local.__doc__ = _LOCAL.__doc__


def _in_a_task() -> bool:
    return bool(_here.__dict__.get("tasks"))


def _by_the_program(frame: FrameType) -> bool:
    if frame.f_code is _OLD_NAME and frame.f_back is not None:
        frame = frame.f_back
    name = frame.f_globals.get("__name__")
    return not (type(name) is str and name.partition(".")[0] in _STDLIB)


def _reaching(original: Callable[[Any, str], Any]) -> Callable[[Any, str], Any]:
    """`__getattribute__` of a thread-local, whose values belong to their thread."""

    def __getattribute__(self: Any, name: str) -> Any:
        __tracebackhide__ = True
        if _in_a_task():
            runtime.own_state()
        return original(self, name)

    return __getattribute__


class _Builtin:
    """Stands in for a builtin that tells which thread this is.

    Like the builtin, and unlike a function, it is not bound as a method in a class
    that holds it, and a pickle names it. Each builtin has a class of its own, whose
    `__call__` can be swapped for all who hold the stand-in.
    """

    def __init__(self, original: Any) -> None:
        for name in ("__name__", "__qualname__", "__doc__", "__module__"):
            setattr(self, name, getattr(original, name))
        self.original = original

    def __reduce__(self) -> str:
        return str(self.original.__name__)

    def __repr__(self) -> str:
        return repr(self.original)


def _stand_in(original: Any) -> Any:
    cls = type(original.__name__, (_Builtin,), {"__call__": staticmethod(original)})
    return cls(original)


_GET_IDENT: Final = _stand_in(_thread.get_ident)
_GET_NATIVE_ID: Final = _stand_in(_thread.get_native_id)


def _asking(original: Callable[[], int]) -> Callable[[], int]:
    """`original`, noting that a task asks which thread it is."""

    def asked() -> int:
        __tracebackhide__ = True
        if _in_a_task() and _by_the_program(getframe(1)):
            runtime.own_state()
        return original()

    return asked


def _current_thread(on: list[bool]) -> Callable[[], threading.Thread]:
    original, here = _CURRENT_THREAD, _here

    @wraps(original)
    def current_thread() -> threading.Thread:
        __tracebackhide__ = True
        # `on` first: until a pool starts a worker, this costs next to nothing, and once
        # frayed has stopped, it needs nothing from its modules.
        if on[0] and here.__dict__.get("tasks") and _by_the_program(getframe(1)):
            runtime.own_state()
        return original()

    return current_thread


_STANDING_IN_FOR_CURRENT_THREAD: Final = _current_thread(_on)

# What a module that was imported before frayed can hold, and gets a stand-in for
THREAD_LOCAL: Final = _LOCAL
ORIGINALS: Final = (
    _LOCAL,
    _GET_IDENT.original,
    _GET_NATIVE_ID.original,
    _CURRENT_THREAD,
)


def _hook() -> None:
    """Put the hooks in, once: a pool is about to start its first worker."""
    # Before taking the lock, which the child of a fork can inherit taken
    if _on[0]:
        return
    with _hooking:
        if _hooked or not _runs[0]:
            return
        # Also the subclasses that were made before frayed started, which are not of
        # `Local`. A subclass of one of these inherits its hook.
        classes: list[type] = [Local]
        classes += [c for c in _LOCAL.__subclasses__() if not issubclass(c, Local)]
        for cls in classes:
            own = type.__getattribute__(cls, "__dict__").get("__getattribute__")
            hook = _reaching(type.__getattribute__(cls, "__getattribute__"))
            try:
                # Not through a `__setattr__` of a metaclass of the program
                type.__setattr__(cls, "__getattribute__", hook)
            except TypeError:  # an immutable class of a compiled module
                continue
            _hooked.append((cls, own))
        for stand_in in (_GET_IDENT, _GET_NATIVE_ID):
            type(stand_in).__call__ = staticmethod(_asking(stand_in.original))
        _on[0] = True


def _unhook() -> None:
    with _hooking:
        _on[0] = False
        while _hooked:
            cls, own = _hooked.pop()
            if own is None:
                type.__delattr__(cls, "__getattribute__")
            else:
                type.__setattr__(cls, "__getattribute__", own)
        for stand_in in (_GET_IDENT, _GET_NATIVE_ID):
            type(stand_in).__call__ = staticmethod(stand_in.original)


def _work(function: Any, args: tuple[object, ...]) -> int | None:
    """What tells the work of a task apart from that of others: the code that it runs.

    Looks only at what calls no code of the program. None if it can't tell.
    """
    for _ in range(8):
        cls = type(function)
        if cls is FunctionType or cls is _CACHED:
            wrapped = function.__dict__.get("__wrapped__")
            if wrapped is None:
                if cls is _CACHED:
                    break
                return id(function.__code__)
            function = wrapped
        elif cls is MethodType:
            function = function.__func__
        elif cls is partial:
            function, args = function.func, function.args
        elif (
            cls is BuiltinMethodType
            and type(function.__self__) is Context
            and function.__name__ == "run"
            and args
        ):
            # As `asyncio.to_thread` submits it
            function, args = args[0], args[1:]
        else:
            return id(cls)
    return None


def _changed_context() -> bool:
    """Whether a context variable differs from what the worker had before its
    initializer: then an earlier task left it for the ones after it.
    """
    before = _here.__dict__.get("context")
    if before is None:
        return False
    # Looking at those of `now` is enough: a variable that was set can't be unset again,
    # only reset to what it held.
    now = copy_context()
    return any(now[var] is not before.get(var, _ABSENT) for var in now)


def begin(submitted: Channel | None, item: Any) -> bool:
    """Call as a thread takes up the work item `item` of an executor.

    True if the core was told of a task, whose end it then has to be told.

    Nothing here raises: the task has not run yet, and nobody else would end its future.
    """
    work = None
    try:
        task = item.task
        work = _work(task[0], task[1])
    except Exception:
        runtime.record_fault()
    runtime.task_begins(submitted, work)
    try:
        _here.tasks = _here.__dict__.get("tasks", 0) + 1
        if _changed_context():
            runtime.own_state()
    except Exception:
        runtime.record_fault()
    return submitted is not None


def end(told: bool) -> None:
    """Call after the work item, in any case, with what `begin` returned."""
    tasks = _here.__dict__.get("tasks")
    if tasks:
        _here.tasks = tasks - 1
    if told:
        runtime.task_ends()


def _start_worker(executor_reference: Callable[[], Any], context: Any) -> None:
    # In a run inside a run, `_worker` is wrapped twice, and the worker is told once.
    if "context" in _here.__dict__:
        return
    try:
        executor = executor_reference()
        serial = executor is not None and executor._max_workers == 1
        del executor
        _hook()
        runtime.worker_starts(serial)
        _here.context = copy_context()
        _tell_when_ready(context)
    except Exception:
        runtime.record_fault()


def _tell_when_ready(context: Any) -> None:
    """Tell the core once `context` has run the initializer of its worker."""
    initialize = context.initialize

    def initialize_then_ready() -> None:
        # First, as this and the context would keep each other alive, and with them
        # the arguments of the initializer.
        del context.initialize
        initialize()
        runtime.worker_ready()

    context.initialize = initialize_then_ready


def _install_workers(patches: Patches) -> None:
    worker = thread._worker
    live = patches.live

    @wraps(worker)
    def tracked_worker(executor_reference: Any, context: Any, work_queue: Any) -> None:
        if live[0] and runtime.active():
            patches.used_a_pool = True
            _start_worker(executor_reference, context)
        worker(executor_reference, context, work_queue)

    patches.set(thread, "_worker", tracked_worker)


def _stop() -> None:
    _runs[0] -= 1
    if not _runs[0]:
        _unhook()


def install(patches: Patches) -> None:
    _runs[0] += 1
    patches.on_undo(_stop)
    patches.set(threading, "local", Local)
    patches.set(_thread, "_local", Local)
    for name, stand_in in (
        ("get_ident", _GET_IDENT),
        ("get_native_id", _GET_NATIVE_ID),
    ):
        patches.set(threading, name, stand_in)
        patches.set(_thread, name, stand_in)
    patches.set(threading, "current_thread", _STANDING_IN_FOR_CURRENT_THREAD)
    _install_workers(patches)

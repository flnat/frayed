"""What rewritten code and patched classes call. Passes events on to the core.

Nothing in here may change what user code does: a failure inside frayed is recorded
and never raised. What isn't frayed's own, such as the exception of a signal handler,
goes on as it would without frayed.
"""

import operator
import signal
import sys
import traceback
import weakref
from _thread import _local
from collections import deque
from collections.abc import Callable
from importlib.machinery import ModuleSpec
from types import (
    BuiltinMethodType,
    CodeType,
    FrameType,
    FunctionType,
    MemberDescriptorType,
    MethodDescriptorType,
    MethodType,
    ModuleType,
    WrapperDescriptorType,
)
from typing import Any, cast

from frayed.core.events import (
    ALL_ITEMS,
    Channel,
    Core,
    Effect,
    Key,
    Prepared,
    Weak,
    is_dead,
)

_core: Core | None = None
_faults: list[str] = []

# What frayed calls while the program runs, as it was when frayed was imported. A test
# can replace any of these, and its stand-in would then be called from here.
_exception = sys.exception
_format_exc = traceback.format_exc
_getframe = sys._getframe
_getsignal = signal.getsignal
_valid_signals = signal.valid_signals
_weak = weakref.ref


def activate(core: Core) -> Callable[[], None]:
    """Send events to `core` from now on. Returns what puts it back as it was.

    A run can start inside another one, as with `pytest.main` in a test.
    """
    global _core, _faults, lost_event
    before = _core, _faults, lost_event
    faults: list[str] = []
    _core, _faults, lost_event = core, faults, faults.append

    def restore() -> None:
        global _core, _faults, lost_event
        _core, _faults, lost_event = before
        # It wasn't told what has put threads in order in the meantime, so it forgets
        # what it knows.
        if _core is not None:
            try:
                _core.end_test()
            except Exception:
                record_fault()

    return restore


def active() -> bool:
    return _core is not None


def deactivate() -> None:
    """Stop sending events. Rewritten modules keep working."""
    global _core
    _core = None


# Records that an event was lost for want of stack. Without a frame of its own, for
# which there may be no room.
lost_event = _faults.append
LOST = "an event was lost at the recursion limit\n"


def faults() -> list[str]:
    return list(_faults)


def record_fault(text: str = "") -> None:
    """Record what frayed could not do: `text`, or else the exception being handled."""
    # Without a lock: a signal handler or a forked child could find it taken.
    _faults.append(text or describe_fault())


def describe_fault() -> str:
    """Describe the exception being handled, which has to be a fault of frayed's own.

    Any other one is raised again.
    """
    _reraise_foreign()
    try:
        return _format_exc()
    except Exception:
        _reraise_foreign()
        # The program may have replaced a builtin that describing an error needs.
        return "an error inside frayed that could not be described\n"


def _reraise_foreign() -> None:
    error = _exception()
    if error is not None:
        # What frayed can fail with is built in. Another thread can send any class into
        # this one, and that leaves no frame behind. An `OSError`, such as
        # `TimeoutError`, is never frayed's, which reads no more than Python would.
        if (
            type(error).__module__ != "builtins"
            or isinstance(error, OSError)
            or _from_a_signal_handler(error)
        ):
            raise


def _from_a_signal_handler(error: BaseException) -> bool:
    """Whether `error` was raised by a signal handler, which can run at any point.

    Whatever kind of callable a handler is, it is given the frame that it interrupted.
    So one of the frames that the exception went through was told about its caller. A
    function that has let go of that frame again is known by its code.
    """
    codes = _handler_codes()
    caller: FrameType | None = None
    step = error.__traceback__
    while step is not None:
        frame = step.tb_frame
        if any(frame.f_code is code for code in codes):
            return True
        if caller is not None:
            for value in frame.f_locals.values():
                # `*args` holds it in a tuple.
                parts = value if type(value) is tuple else (value,)
                if any(part is caller for part in parts):
                    return True
        caller, step = frame, step.tb_next
    return False


def _handler_codes() -> list[CodeType]:
    """The code of each signal handler that is registered and is a function."""
    codes = []
    for number in _valid_signals():
        handler: object = _getsignal(number)
        if type(handler) is MethodType:
            handler = handler.__func__
        if type(handler) is FunctionType:
            codes.append(handler.__code__)
    return codes


def new_channel(lock: object | None = None, orders: bool = True) -> Channel | None:
    core = _core
    if core is not None:
        try:
            return core.new_channel(lock, orders)
        except Exception:
            record_fault()
    return None


def acquired(lock: Channel | None) -> None:
    core = _core
    if core is not None and lock is not None:
        try:
            core.on_acquire(lock)
        except Exception:
            record_fault()


def releasing(lock: Channel | None) -> None:
    core = _core
    if core is not None and lock is not None:
        try:
            core.on_release(lock)
        except Exception:
            record_fault()


def sending(channel: Channel | None) -> None:
    core = _core
    if core is not None and channel is not None:
        try:
            core.on_send(channel)
        except Exception:
            record_fault()


def exiting(channel: Channel | None) -> None:
    core = _core
    if core is not None and channel is not None:
        try:
            core.on_exit(channel)
        except Exception:
            record_fault()


def preparing(channel: Channel | None) -> Prepared | None:
    core = _core
    if core is not None and channel is not None:
        try:
            return core.on_prepare(channel)
        except Exception:
            record_fault()
    return None


def passing(channel: Channel | None, prepared: Prepared) -> None:
    core = _core
    if core is not None and channel is not None:
        try:
            core.on_pass(channel, prepared)
        except Exception:
            record_fault()


def given_back() -> None:
    """Call where the program has just given something back, or takes up new work."""
    core = _core
    if core is not None:
        try:
            core.on_given_back()
        except RecursionError:
            pass  # nothing is lost: what waits goes at a later one
        except Exception:
            record_fault()


def received(channel: Channel | None, start: bool = False) -> None:
    core = _core
    if core is not None and channel is not None:
        try:
            core.on_receive(channel, start)
        except Exception:
            record_fault()


# The workers of a pool and their tasks, see `events.Core`.


# Whether a pool has started a worker, so that a task can take something
_pools = False


def worker_starts(serial: bool) -> None:
    global _pools
    _pools = True
    core = _core
    if core is not None:
        try:
            core.on_worker_starts(serial)
        except Exception:
            record_fault()


def worker_ready() -> None:
    core = _core
    if core is not None:
        try:
            core.on_worker_ready()
        except Exception:
            record_fault()


def task_begins(submitted: Channel | None, work: int | None) -> None:
    core = _core
    if core is not None and submitted is not None:
        try:
            core.on_begin_task(submitted, work)
        except Exception:
            record_fault()


def task_ends() -> None:
    core = _core
    if core is not None:
        try:
            core.on_end_task()
        except Exception:
            record_fault()


def own_state() -> None:
    """Call as the program reaches what belongs to the thread that runs it."""
    core = _core
    if core is not None:
        try:
            core.on_reach_own()
        except Exception:
            record_fault()


# A class is read through these, so that no metaclass runs code of the program.
_bases = type.__dict__["__mro__"].__get__
_namespace = type.__dict__["__dict__"].__get__
_class_name = type.__dict__["__name__"].__get__
_ABSENT = object()


def _class_attribute(cls: type, name: str) -> object:
    """What `name` is in `cls` or one of its bases, or `_ABSENT`."""
    for base in _bases(cls):
        # In one step: another thread can remove the attribute at any time.
        found = _namespace(base).get(name, _ABSENT)
        if found is not _ABSENT:
            return found
    return _ABSENT


_module_dict = vars(ModuleType)["__dict__"].__get__
_ELSEWHERE = object()


def _plain_in(owner: object, name: str) -> object:
    """What the class of `owner` has as `name`, where `owner.name` is stored on `owner`.

    That can be `_ABSENT` or a slot. `_ELSEWHERE` if it isn't stored there:
    thread-local objects, proxies and properties can lead to a different object in
    every thread, so their accesses are left out. So is what is read through `super`,
    which stores nothing: the core would only keep its object alive.
    """
    cls = type(owner)
    # Through the cache that Python looks up a type's attributes with, so that a class
    # with many bases costs no more. No code of a metaclass runs for this.
    stored = type.__getattribute__(cls, "__setattr__")
    if stored is not object.__setattr__ and stored is not type.__setattr__:
        return _ELSEWHERE
    if issubclass(cls, (_local, super)):
        return _ELSEWHERE
    found = _class_attribute(cls, name)
    if found is _ABSENT or type(found) is MemberDescriptorType:
        return found
    if _class_attribute(type(found), "__set__") is _ABSENT:
        return found
    return _ELSEWHERE


def _is_plain(owner: object, name: str) -> bool:
    """Whether `name` is stored on `owner` itself."""
    return _plain_in(owner, name) is not _ELSEWHERE


def _given_by_code(owner: object, name: str, found: object) -> bool:
    """Whether code of the program can provide `owner.name`, where `found` is what
    `_plain_in` returned.

    Such code can wait for the thread that stores the value, or store it itself. A read
    that was reported before it would then come before that write.
    """
    cls = type(owner)
    if type(type.__getattribute__(cls, "__getattribute__")) is FunctionType:
        return True
    if issubclass(cls, ModuleType):
        if "__getattr__" in _module_dict(owner):
            return True
    elif issubclass(cls, type):
        # `found` is what the metaclass has. The class and its bases come first.
        own = _class_attribute(cast(type, owner), name)
        found = found if own is _ABSENT else own
    if found is not _ABSENT and type(found) is not MemberDescriptorType:
        return type(_class_attribute(type(found), "__get__")) is FunctionType
    # Nothing in the class, or a slot, which can be empty: `__getattr__` is then asked.
    if type(cls) is type:
        # Through the cache, and without an exception where there is none.
        return type(getattr(cls, "__getattr__", None)) is FunctionType
    return type(_class_attribute(cls, "__getattr__")) is FunctionType


# Accesses. A read that can start a sequence is reported first and then done by the
# program's own code, unless code of the program can provide the value: that read goes
# through a stand-in, which reports it once it is done. For a write, the program's own
# code gets an object to write to: the owner itself where the write can run code of the
# program, or else a stand-in that reports the write once it has worked. So a warning,
# a traceback or `sys._getframe` in code of the program name the user's line, except for
# what runs inside a stand-in: there frayed is the caller.
#
# Rewritten code can still run while Python shuts down, when the names in this module
# are None. So what it calls looks at `_core` before anything else here, and finds that
# there is nothing to do.


# The exact types whose truth takes no code of the program to tell, by address
_NUMBERS = frozenset(map(id, (bool, int, float, complex)))
_CONTAINERS = frozenset(
    map(id, (str, bytes, bytearray, tuple, list, dict, set, frozenset, range, deque))
)


_CHANGEABLE = frozenset(map(id, (bytearray, list, dict, set, deque)))


def _effect_of(value: object) -> Effect:
    """What a write of `value` leaves true of its location. What is not known, such as
    whether an object with a `__bool__` of its own is true, counts as left alone.
    """
    if value is None:
        return Effect.NONE
    kind = id(type(value))
    if kind in _CONTAINERS:
        return Effect.SET if value else Effect.EMPTY
    if kind in _NUMBERS and not value:
        return Effect.FALSE
    return Effect.SET


def _undoes(effect: Effect, owner: object, name: str) -> bool:
    """Whether a value with `effect` takes something away from `owner.name`, which is
    stored on `owner`. Call before it is stored.

    A start value doesn't: what stood there was nothing or no better, so no check can
    have found more. Without this, `self.conn = None` in what `__init__` calls would
    undo what other threads find once they have the object.
    """
    if effect is Effect.SET:
        return True
    found = _plain_in(owner, name)
    if _given_by_code(owner, name, found):
        return True
    # Not `isinstance`, which asks an object that is no class for its `__class__`.
    if issubclass(type(owner), type):
        stood = _class_attribute(cast(type, owner), name)
        if stood is _ABSENT:
            stood = found  # a default of the metaclass
    elif (
        found is not _ABSENT
        and type(found) is not MemberDescriptorType
        and _class_attribute(type(found), "__get__") is not _ABSENT
    ):
        # Compiled code can make it up, which would run here.
        return True
    else:
        try:
            # So this only looks up what is stored.
            stood = object.__getattribute__(owner, name)
        except AttributeError:
            return False
    if stood is _ABSENT or stood is None:
        return False
    # An empty list may have had items when others looked.
    return (
        effect is Effect.NONE
        or id(type(stood)) in _CHANGEABLE
        or _effect_of(stood) is Effect.SET
    )


def _effect_of_deletion(owner: object, name: str) -> Effect:
    """What `owner.name`, stored on `owner` until now, is left as by deleting it."""
    cls = type(owner)
    # Code of the program can make it up again, such as `__getattr__`.
    if _given_by_code(owner, name, _plain_in(owner, name)):
        return Effect.SET
    found = _ABSENT
    if issubclass(cls, type):
        found = _class_attribute(cast(type, owner), name)
    if found is _ABSENT:
        found = _class_attribute(cls, name)
    if found is _ABSENT:
        return Effect.REMOVE
    if type(found) is MemberDescriptorType:  # an empty slot raises
        return Effect.REMOVE
    # It can be computed again, as by `functools.cached_property`.
    if _class_attribute(type(found), "__get__") is not _ABSENT:
        return Effect.SET
    return _effect_of(found)


def _attribute_read(owner: object, name: str, site: int) -> None:
    core = _core
    if core is not None and site >= 0:
        try:
            core.on_read(owner, name, site)
        except Exception:
            record_fault()


def _attribute_written(owner: object, name: str, site: int, effect: Effect) -> None:
    core = _core
    if core is not None:
        try:
            core.on_write(owner, name, site, effect)
        except Exception:
            record_fault()


def seen(owner: Any, name: str, site: int) -> Any:
    """Stands in for `owner` in `owner.name`, a read that can start a sequence."""
    core = _core
    if core is not None:
        try:
            if core.leaves_out(site):
                return owner
            found = _plain_in(owner, name)
            if found is _ELSEWHERE:
                _untracked_read(site)
            elif _given_by_code(owner, name, found):
                return _Attribute((owner, site, -1, -1, []))
            else:
                _attribute_read(owner, name, site)
        except Exception:
            record_fault()
    return owner


# An augmented assignment can write the very object that it read, as `+=` on a list
# does. It is reported as `Effect.SAME`, at a site of its own, `kept`. The stand-ins
# hold what was read in `held` to tell.


class _Attribute(tuple[Any, int, int, int, list[object]]):
    """Stands in for an object while an attribute that is stored on it is written, or
    while code of the program provides it."""

    __slots__ = ()

    def __getattribute__(self, name: str) -> Any:
        # The read of an augmented assignment, or one that code of the program provides.
        __tracebackhide__ = True
        owner, read, _, kept, held = self
        try:
            value = getattr(owner, name)
        finally:
            # Also where it fails: one that isn't there counts as read too.
            _attribute_read(owner, name, read)
        if kept >= 0:
            held.append(value)
        return value

    def __setattr__(self, name: str, value: object) -> None:
        __tracebackhide__ = True
        owner, _, write, kept, held = self
        if held and value is held[0]:
            write, effect = kept, Effect.SAME
        else:
            # Before other threads can have it, and empty it
            effect = _effect_of(value)
            try:
                if not _undoes(effect, owner, name):
                    effect = Effect.SET
            except Exception:
                record_fault()
        setattr(owner, name, value)
        _attribute_written(owner, name, write, effect)

    def __delattr__(self, name: str) -> None:
        __tracebackhide__ = True
        owner, _, write, _, _ = self
        delattr(owner, name)
        try:
            effect = _effect_of_deletion(owner, name)
        except Exception:
            record_fault()
            effect = Effect.SET
        _attribute_written(owner, name, write, effect)


def attribute(owner: Any, name: str, read: int, write: int, kept: int = -1) -> Any:
    """Stands in for `owner` where `owner.name` is assigned, updated or deleted."""
    if _core is not None:
        try:
            if _is_plain(owner, name):
                return _Attribute((owner, read, write, kept, []))
        except Exception:
            record_fault()
    return owner


# By address, because a metaclass decides how its classes compare.
_BY_VALUE = frozenset(map(id, (str, bytes, int, bool, float, type(None))))


class _Identity:
    """Stands for a key whose own `__eq__` and `__hash__` must not run in the core."""

    __slots__ = ("_address", "_get", "_type")

    def __init__(self, key: object, get: Callable[[], object]) -> None:
        self._address = id(key)
        self._type = _class_name(type(key))
        self._get = get

    def __hash__(self) -> int:
        return self._address

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, _Identity) or self._address != other._address:
            return False
        key = self._get()
        return key is not None and key is other._get()

    def __repr__(self) -> str:
        return f"<{self._type}>"


class _WeakIdentity(_Identity, Weak):
    __slots__ = ()

    def __init__(self, key: object, get: Callable[[], object]) -> None:
        # Hashed and first compared by its reference, not by the address of the object,
        # which a new one can have once that is gone: a lookup would walk through the
        # keys of all that had it. `weakref.ref` gives out the same reference for an
        # object while it is held, as a stored key does.
        self._address = id(get)
        self._type = _class_name(type(key))
        self._get = get

    def gone(self) -> bool:
        return is_dead(cast("weakref.ref[object]", self._get))


def _by_value(key: object) -> Key:
    if id(type(key)) in _BY_VALUE:
        return key
    if type(key) is tuple:
        return tuple([_by_value(part) for part in key])
    try:
        return _WeakIdentity(key, _weak(key))
    except TypeError:
        return _Identity(key, lambda: key)


def _is_builtin(owner: object, method: str) -> bool:
    """Whether `owner` is a dict that has not replaced `method`.

    Other containers can keep their items anywhere. If their code is analysed, the
    places it uses are tracked themselves.
    """
    cls = type(owner)
    # Nobody can replace a method of `dict` itself, so nothing is looked up for it.
    if cls is dict:
        return True
    return issubclass(cls, dict) and type(_class_attribute(cls, method)) in (
        MethodDescriptorType,
        WrapperDescriptorType,
    )


def _item_read(owner: object, key: object, site: int, method: str) -> None:
    core = _core
    if core is not None and site >= 0:
        try:
            if _is_builtin(owner, method):
                core.on_read(owner, (_by_value(key),), site)
            else:
                core.on_untracked_read(site)
        except Exception:
            record_fault()


def _untracked_read(site: int) -> None:
    core = _core
    if core is not None:
        try:
            core.on_untracked_read(site)
        except Exception:
            record_fault()


def forget(*sites: int) -> None:
    """Call before a test that can skip the reads at `sites`. What they read in an
    earlier round of a loop, or in an earlier call, must not pass for this one's.
    """
    if _core is not None:
        for site in sites:
            _untracked_read(site)


def _item_written(
    owner: object, key: object, site: int, effect: Effect, method: str
) -> None:
    core = _core
    if core is not None:
        try:
            if _is_builtin(owner, method):
                core.on_write(owner, (_by_value(key),), site, effect)
        except Exception:
            record_fault()


def _has_own_missing(owner: object) -> bool:
    """Whether `owner` is a dict that runs code of the program for a missing item."""
    cls = type(owner)
    if cls is dict:
        return False
    return issubclass(cls, dict) and (
        type(_class_attribute(cls, "__missing__")) is FunctionType
    )


def seen_item(owner: Any, key: object, site: int) -> tuple[Any, object]:
    """Stands in for the two parts of `owner[key]`, a read that can start a sequence."""
    if _core is not None:
        try:
            if _has_own_missing(owner):
                # It can wait for a thread that stores the item, so the read is
                # reported once it is done, as that of an augmented assignment is.
                return _Items((owner, site, -1, -1, [])), key
        except Exception:
            record_fault()
        _item_read(owner, key, site, "__getitem__")
    return owner, key


def seen_in(key: object, owner: Any, site: int) -> tuple[Any, object]:
    """Stands in for the two parts of `key in owner`, turned around."""
    if _core is not None:
        _item_read(owner, key, site, "__contains__")
    return owner, key


class _Items(tuple[Any, int, int, int, list[object]]):
    """Stands in for a dict while one of its items is written."""

    __slots__ = ()

    def __getitem__(self, key: object) -> Any:
        # The read of an augmented assignment.
        __tracebackhide__ = True
        owner, read, _, kept, held = self
        try:
            value = owner[key]
        finally:  # also if there is no such item
            _item_read(owner, key, read, "__getitem__")
        if kept >= 0:
            held.append(value)
        return value

    def __setitem__(self, key: object, value: object) -> None:
        __tracebackhide__ = True
        owner, _, write, kept, held = self
        owner[key] = value
        effect = Effect.SET
        if held and value is held[0]:
            write, effect = kept, Effect.SAME
        _item_written(owner, key, write, effect, "__setitem__")

    def __delitem__(self, key: object) -> None:
        __tracebackhide__ = True
        owner, _, write, _, _ = self
        del owner[key]
        _item_written(owner, key, write, Effect.REMOVE, "__delitem__")


def item(owner: Any, method: str, read: int, write: int, kept: int = -1) -> Any:
    """Stands in for `owner` where `owner[key]` is assigned, updated or deleted.

    `method` is what does that. A dict that has replaced it, or another container, is
    left to the program.
    """
    if _core is not None:
        try:
            if _is_builtin(owner, method):
                return _Items((owner, read, write, kept, []))
        except Exception:
            record_fault()
    return owner


def method(owner: Any, name: str, site: int) -> Any:
    """Stands in for `owner` where `owner.name` is called, such as `cache.pop(key)`.

    What is not a dict looks the method up and calls it itself, so that what code of
    its own does there happens in its own frame. A dict's method is looked up here,
    once, also if the dict has a `__getattribute__` of its own.
    """
    __tracebackhide__ = True
    if _core is None:
        return owner
    if name in ("pop", "popleft"):
        # A task that takes an object, say from a pool of resources, may get one that
        # an earlier task of its worker used.
        if _pools and issubclass(type(owner), (list, deque, set)):
            own_state()
        if name == "popleft":
            return owner
    try:
        tracked = issubclass(type(owner), dict) and _is_builtin(owner, name)
    except Exception:
        record_fault()
        tracked = False
    if not tracked:
        # Of these methods only `get` reads in a way that can start a sequence.
        if name == "get":
            _untracked_read(site)
        return owner
    bound = getattr(owner, name)
    # Something else than the method, such as a function on the object itself.
    if type(bound) is not BuiltinMethodType or bound.__self__ is not owner:
        if name == "get":
            _untracked_read(site)
        return _Callee((bound,))
    return _Callee((_Method(owner, bound, name, site),))


class _Method:
    """Calls a dict method and reports what it did."""

    __slots__ = ("_bound", "_name", "_owner", "_site")

    def __init__(self, owner: Any, bound: Any, name: str, site: int) -> None:
        self._owner = owner
        self._bound = bound
        self._name = name
        self._site = site

    def __call__(self, /, *args: Any, **kwargs: Any) -> Any:
        __tracebackhide__ = True
        try:
            result = self._bound(*args, **kwargs)
        except BaseException:
            if self._name == "get":
                _untracked_read(self._site)
            raise
        try:
            _called(self._owner, self._name, self._site, args, kwargs, result)
        except Exception:
            record_fault()
        return result

    def __repr__(self) -> str:
        # pytest shows the method in the message of a failed assert.
        return repr(self._bound)


class _Callee(tuple[Any]):
    """Stands in for a dict with what was looked up on it, for the program to call."""

    __slots__ = ()

    def __getattribute__(self, name: str) -> Any:
        return self[0]


def _called(
    owner: object,
    name: str,
    site: int,
    args: tuple[Any, ...],
    kwargs: dict[str, Any],
    result: Any,
) -> None:
    """Report what a dict method did."""
    match name:
        case "get":
            _item_read(owner, args[0], site, name)
        case "clear":
            _cleared(owner, site)
        case "popitem":
            _item_written(owner, result[0], site, Effect.REMOVE, name)
        case "pop" | "setdefault":
            # `OrderedDict` also takes the key by name.
            key = args[0] if args else kwargs["key"]
            effect = Effect.REMOVE if name == "pop" else Effect.SET
            _item_written(owner, key, site, effect, name)
        case "update":
            # From anything but a dict, the keys are not known any more.
            source = args[0] if args else None
            for key in [*(list(source) if type(source) is dict else ()), *kwargs]:
                _item_written(owner, key, site, Effect.SET, name)


def _cleared(owner: object, site: int) -> None:
    core = _core
    if core is not None:
        try:
            core.on_write(owner, ALL_ITEMS, site, Effect.REMOVE)
        except Exception:
            record_fault()


# Variables. A module's are in its dict. A closure variable is in a cell, which one call
# of the enclosing function makes, and `cell` is a lambda that refers to it. Its first
# argument is the value, so that a read that fails raises what it always did.


def read[T](value: T, cell: FunctionType | None, name: str, site: int) -> T:
    """Stands in for reading a variable."""
    __tracebackhide__ = True
    core = _core
    if core is not None:
        try:
            if core.leaves_out(site):
                return value
            frame = _getframe(1)
            # As for writes: a check that is recorded would count against other threads.
            if cell is None and _is_being_imported(frame.f_globals):
                return value
            core.on_read(_variables(cell, frame), name, site)
        except Exception:
            record_fault()
    return value


def written(cell: FunctionType | None, name: str, site: int) -> None:
    """Call after assigning a variable, where the value isn't at hand. It counts as
    `SET`: by the time it is read back, another thread may have stored something else.
    """
    if _core is not None:
        _variable_written(cell, _getframe(1), name, site, Effect.SET)


# The addresses of the objects that variables had before augmented assignments, by
# statement and frame. A statement can run again inside itself, as in
# `found += walk(child)` where `walk` has that line, and a frame belongs to one thread.
_held: dict[tuple[int, int], int] = {}


def held(
    value: object, cell: FunctionType | None, name: str, site: int, kept: int
) -> None:
    """Call before an augmented assignment to a variable."""
    __tracebackhide__ = True
    core = _core
    if core is not None:
        try:
            _held[kept, id(_getframe(1))] = id(value)
            core.on_read(_variables(cell, _getframe(1)), name, site)
        except Exception:
            record_fault()


def updated(
    value: object, cell: FunctionType | None, name: str, site: int, kept: int
) -> None:
    """Call after an augmented assignment to a variable."""
    if _core is None:
        return
    if _held.pop((kept, id(_getframe(1))), None) == id(value):
        site, effect = kept, Effect.SAME
    else:
        effect = _effect_of(value)
        # The value is read back, and only another thread leaves a `None` there.
        if effect is Effect.NONE:
            effect = Effect.SET
    _variable_written(cell, _getframe(1), name, site, effect)


def deleted(cell: FunctionType | None, name: str, site: int) -> None:
    """Call after deleting a variable."""
    if _core is not None:
        _variable_written(cell, _getframe(1), name, site, Effect.REMOVE)


def assigned[T](value: T, cell: FunctionType | None, name: str, site: int) -> T:
    """Stands in for `(name := value)`."""
    __tracebackhide__ = True
    if _core is not None:
        _variable_written(cell, _getframe(1), name, site, _effect_of(value))
    return value


# `name = value` of one variable becomes `stored(judged(name := value), ...)`. No
# reference to the value is left when the core is told: the finalizer of one that
# another thread has replaced would run here, where the program may hold its lock.


def judged(value: object) -> Effect | None:
    """What a variable is left as, told from the value that was just stored there."""
    __tracebackhide__ = True
    # Not at shutdown, where the globals of this module are gone.
    return None if _core is None else _effect_of(value)


def stored(
    effect: Effect | None, cell: FunctionType | None, name: str, site: int
) -> None:
    """Call after `judged`."""
    __tracebackhide__ = True
    if _core is not None and effect is not None:
        _variable_written(cell, _getframe(1), name, site, effect)


def _is_being_imported(names: dict[str, Any]) -> bool:
    spec = names.get("__spec__")
    # Only the standard kind, so that no code of the program runs.
    return type(spec) is ModuleSpec and bool(spec.__dict__.get("_initializing"))


def _variables(cell: FunctionType | None, frame: FrameType) -> object:
    """Return the owner of a variable: its module, or its cell."""
    if cell is None:
        return _module_of(frame.f_globals)
    return (cell.__closure__ or ())[0]


def _module_of(names: dict[str, Any]) -> object:
    """Return the module that has the globals `names`, or else `names`.

    A module can be referenced weakly, unlike its dict, so frayed doesn't keep it.
    """
    name = names.get("__name__")
    if type(name) is str:
        module = sys.modules.get(name)
        if issubclass(type(module), ModuleType) and _module_dict(module) is names:
            return module
    return names


def _variable_written(
    cell: FunctionType | None,
    frame: FrameType,
    name: str,
    site: int,
    effect: Effect,
) -> None:
    core = _core
    if core is not None:
        try:
            # The import lock orders what runs while a module is imported before every
            # use of the module, and frayed doesn't see that lock.
            if cell is None and _is_being_imported(frame.f_globals):
                return
            core.on_write(_variables(cell, frame), name, site, effect)
        except Exception:
            record_fault()


# What rewritten code calls, by names that user code can't clash with. The names are
# only in the tree: compiling puts the helpers themselves into the code.
SEEN = "@frayed_seen"
SEEN_ITEM = "@frayed_seen_item"
SEEN_IN = "@frayed_seen_in"
GETITEM = "@frayed_getitem"
CONTAINS = "@frayed_contains"
ATTRIBUTE = "@frayed_attribute"
ITEM = "@frayed_item"
METHOD = "@frayed_method"
READ = "@frayed_read"
WRITTEN = "@frayed_written"
DELETED = "@frayed_deleted"
HELD = "@frayed_held"
UPDATED = "@frayed_updated"
ASSIGNED = "@frayed_assigned"
JUDGED = "@frayed_judged"
STORED = "@frayed_stored"
FORGET = "@frayed_forget"
HELPERS: dict[str, object] = {
    SEEN: seen,
    SEEN_ITEM: seen_item,
    SEEN_IN: seen_in,
    # Written in C, so that they add no frame.
    GETITEM: operator.getitem,
    CONTAINS: operator.contains,
    ATTRIBUTE: attribute,
    ITEM: item,
    METHOD: method,
    READ: read,
    WRITTEN: written,
    DELETED: deleted,
    HELD: held,
    UPDATED: updated,
    ASSIGNED: assigned,
    JUDGED: judged,
    STORED: stored,
    FORGET: forget,
}

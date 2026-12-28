"""What rewritten code and patched classes call. Passes events on to the core.

Nothing in here may change what user code does: a failure inside frayed is recorded
and never raised. What isn't frayed's own, such as the exception of a signal handler,
goes on as it would without frayed.
"""

import signal
import sys
import traceback
import weakref
from _thread import _local
from collections.abc import Callable
from importlib.machinery import ModuleSpec
from types import (
    CodeType,
    FrameType,
    FunctionType,
    MemberDescriptorType,
    MethodDescriptorType,
    MethodType,
    ModuleType,
    WrapperDescriptorType,
)
from typing import Any

from frayed.core.events import ALL_ITEMS, Channel, Core, Effect, Key, Weak

_core: Core | None = None
_faults: list[str] = []


def activate(core: Core) -> None:
    global _core
    _faults.clear()
    _core = core


def active() -> bool:
    return _core is not None


def deactivate() -> None:
    """Stop sending events. Rewritten modules keep working."""
    global _core
    _core = None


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
        return traceback.format_exc()
    except Exception:
        _reraise_foreign()
        # The program may have replaced a builtin that describing an error needs.
        return "an error inside frayed that could not be described\n"


def _reraise_foreign() -> None:
    error = sys.exception()
    if error is not None:
        # What frayed can fail with is built in. Another thread can send any class into
        # this one, and that leaves no frame behind.
        if type(error).__module__ != "builtins" or _from_a_signal_handler(error):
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
    for number in signal.valid_signals():
        handler: object = signal.getsignal(number)
        if type(handler) is MethodType:
            handler = handler.__func__
        if type(handler) is FunctionType:
            codes.append(handler.__code__)
    return codes


def new_channel(lock: object | None = None) -> Channel | None:
    core = _core
    if core is not None:
        try:
            return core.new_channel(lock)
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


def received(channel: Channel | None, start: bool = False) -> None:
    core = _core
    if core is not None and channel is not None:
        try:
            core.on_receive(channel, start)
        except Exception:
            record_fault()


def _is_plain(owner: object, name: str) -> bool:
    """Whether `name` is stored on `owner` itself.

    Thread-local objects, proxies and properties can lead to a different object in
    every thread, so their accesses are left out.
    """
    cls = type(owner)
    if cls.__setattr__ not in (object.__setattr__, type.__setattr__):
        return False
    if issubclass(cls, _local):
        return False
    for base in cls.__mro__:
        if name in base.__dict__:
            found = base.__dict__[name]
            return type(found) is MemberDescriptorType or not hasattr(
                type(found), "__set__"
            )
    return True


_module_dict = vars(ModuleType)["__dict__"].__get__


class Place:
    """Stands in for one attribute: `x.n` becomes `Place(x, "n", ...).value`.

    Python then evaluates everything around it in its usual order, whether the
    attribute is read, assigned, updated, deleted, or a loop target.
    """

    __slots__ = ("_kept", "_name", "_owner", "_read", "_seen", "_write")

    def __init__(
        self, owner: object, name: str, read: int, write: int, kept: int = -1
    ) -> None:
        self._owner = owner
        self._name = name
        self._read = read
        self._write = write
        # The site of a write that stores what was read, in an augmented assignment.
        self._kept = kept

    @property
    def value(self) -> object:
        __tracebackhide__ = True
        value = getattr(self._owner, self._name)
        if self._kept >= 0:
            self._seen: object = value
        core = _core
        if core is not None:
            try:
                if _is_plain(self._owner, self._name):
                    core.on_read(self._owner, self._name, self._read)
                else:
                    core.on_untracked_read(self._read)
            except Exception:
                record_fault()
        return value

    @value.setter
    def value(self, value: object) -> None:
        __tracebackhide__ = True
        setattr(self._owner, self._name, value)
        if self._kept >= 0 and value is self._seen:
            self._written(self._kept, Effect.SAME)
        else:
            self._written(self._write)

    @value.deleter
    def value(self) -> None:
        __tracebackhide__ = True
        delattr(self._owner, self._name)
        self._written(self._write, Effect.REMOVE)

    def _written(self, site: int, effect: Effect = Effect.SET) -> None:
        core = _core
        if core is not None:
            try:
                if _is_plain(self._owner, self._name):
                    core.on_write(self._owner, self._name, site, effect)
            except Exception:
                record_fault()


_BY_VALUE = frozenset({str, bytes, int, bool, float, type(None)})


class _Identity:
    """Stands for a key whose own `__eq__` and `__hash__` must not run in the core."""

    __slots__ = ("_address", "_get", "_type")

    def __init__(self, key: object, get: Callable[[], object]) -> None:
        self._address = id(key)
        self._type = type(key).__name__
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


def _by_value(key: object) -> Key:
    if type(key) in _BY_VALUE:
        return key
    if type(key) is tuple:
        return tuple([_by_value(part) for part in key])
    try:
        return _WeakIdentity(key, weakref.ref(key))
    except TypeError:
        return _Identity(key, lambda: key)


def _is_builtin(owner: object, method: str) -> bool:
    """Whether `owner` is a dict that has not replaced `method`.

    Other containers can keep their items anywhere. If their code is analysed, the
    places it uses are tracked themselves.
    """
    return issubclass(type(owner), dict) and type(getattr(type(owner), method)) in (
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


class Item:
    """Stands in for one item: `x[k]` becomes `Item(x, k, ...).value`."""

    __slots__ = ("_kept", "_key", "_owner", "_read", "_seen", "_write")

    def __init__(
        self, owner: Any, key: object, read: int, write: int, kept: int = -1
    ) -> None:
        self._owner = owner
        self._key = key
        self._read = read
        self._write = write
        self._kept = kept

    @property
    def value(self) -> object:
        __tracebackhide__ = True
        try:
            value = self._owner[self._key]
        finally:  # also if there is no such item
            _item_read(self._owner, self._key, self._read, "__getitem__")
        if self._kept >= 0:
            self._seen: object = value
        return value

    @value.setter
    def value(self, value: object) -> None:
        __tracebackhide__ = True
        self._owner[self._key] = value
        site, effect = self._write, Effect.SET
        if self._kept >= 0 and value is self._seen:
            site, effect = self._kept, Effect.SAME
        _item_written(self._owner, self._key, site, effect, "__setitem__")

    @value.deleter
    def value(self) -> None:
        __tracebackhide__ = True
        del self._owner[self._key]
        _item_written(self._owner, self._key, self._write, Effect.REMOVE, "__delitem__")


def contains(key: object, owner: Any, site: int) -> bool:
    """Stands in for `key in owner`."""
    __tracebackhide__ = True
    try:
        found = key in owner
    finally:
        _item_read(owner, key, site, "__contains__")
    return found


def method(owner: Any, name: str, site: int) -> Any:
    """Stands in for `owner.name` where that is called, such as `cache.pop(key)`."""
    __tracebackhide__ = True
    bound = getattr(owner, name)
    if _core is None:
        return bound
    try:
        tracked = (
            issubclass(type(owner), dict)
            and _is_builtin(owner, name)
            and getattr(bound, "__self__", None) is owner
        )
    except Exception:
        record_fault()
        tracked = False
    # Of these methods only `get` reads in a way that can start a sequence.
    reads = name == "get"
    if not tracked:
        if reads:
            _untracked_read(site)
        return bound

    return _Method(owner, bound, name, site)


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
            frame = sys._getframe(1)
            # As for writes: a check that is recorded would count against other threads.
            if cell is None and _is_being_imported(frame.f_globals):
                return value
            core.on_read(_variables(cell, frame), name, site)
        except Exception:
            record_fault()
    return value


def written(cell: FunctionType | None, name: str, site: int) -> None:
    """Call after assigning a variable."""
    _variable_written(cell, sys._getframe(1), name, site, Effect.SET)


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
            _held[kept, id(sys._getframe(1))] = id(value)
            core.on_read(_variables(cell, sys._getframe(1)), name, site)
        except Exception:
            record_fault()


def updated(
    value: object, cell: FunctionType | None, name: str, site: int, kept: int
) -> None:
    """Call after an augmented assignment to a variable."""
    effect = Effect.SET
    if _held.pop((kept, id(sys._getframe(1))), None) == id(value):
        site, effect = kept, Effect.SAME
    _variable_written(cell, sys._getframe(1), name, site, effect)


def deleted(cell: FunctionType | None, name: str, site: int) -> None:
    """Call after deleting a variable."""
    _variable_written(cell, sys._getframe(1), name, site, Effect.REMOVE)


def assigned[T](value: T, cell: FunctionType | None, name: str, site: int) -> T:
    """Stands in for `(name := value)`."""
    __tracebackhide__ = True
    _variable_written(cell, sys._getframe(1), name, site, Effect.SET)
    return value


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


# What rewritten modules call, by names that user code can't clash with.
PLACE = "@frayed_place"
ITEM = "@frayed_item"
CONTAINS = "@frayed_contains"
METHOD = "@frayed_method"
READ = "@frayed_read"
WRITTEN = "@frayed_written"
DELETED = "@frayed_deleted"
HELD = "@frayed_held"
UPDATED = "@frayed_updated"
ASSIGNED = "@frayed_assigned"
HELPERS: dict[str, object] = {
    PLACE: Place,
    ITEM: Item,
    CONTAINS: contains,
    METHOD: method,
    READ: read,
    WRITTEN: written,
    DELETED: deleted,
    HELD: held,
    UPDATED: updated,
    ASSIGNED: assigned,
}

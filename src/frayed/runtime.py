"""What rewritten code and patched classes call. Passes events on to the core.

Nothing in here may change what user code does: a failure inside frayed is recorded
and never raised.
"""

import traceback
from _thread import _local, allocate_lock
from types import MemberDescriptorType

from frayed.core.events import Channel, Core

_core: Core | None = None
_faults: list[str] = []
_faults_mutex = allocate_lock()


def activate(core: Core) -> None:
    global _core
    _faults.clear()
    _core = core


def deactivate() -> None:
    """Stop sending events. Rewritten modules keep working."""
    global _core
    _core = None


def faults() -> list[str]:
    return list(_faults)


def record_fault() -> None:
    """Record the exception being handled."""
    text = traceback.format_exc()
    with _faults_mutex:
        _faults.append(text)


def new_channel() -> Channel | None:
    core = _core
    if core is not None:
        try:
            return core.new_channel()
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


def received(channel: Channel | None) -> None:
    core = _core
    if core is not None and channel is not None:
        try:
            core.on_receive(channel)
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


class Place:
    """Stands in for one attribute: `x.n` becomes `Place(x, "n", ...).value`.

    Python then evaluates everything around it in its usual order, whether the
    attribute is read, assigned, updated, deleted, or a loop target.
    """

    __slots__ = ("_name", "_owner", "_read", "_write")

    def __init__(self, owner: object, name: str, read: int, write: int) -> None:
        self._owner = owner
        self._name = name
        self._read = read
        self._write = write

    @property
    def value(self) -> object:
        __tracebackhide__ = True
        value = getattr(self._owner, self._name)
        core = _core
        if core is not None:
            try:
                if _is_plain(self._owner, self._name):
                    core.on_read(self._owner, self._name, self._read)
            except Exception:
                record_fault()
        return value

    @value.setter
    def value(self, value: object) -> None:
        __tracebackhide__ = True
        setattr(self._owner, self._name, value)
        self._written()

    @value.deleter
    def value(self) -> None:
        __tracebackhide__ = True
        delattr(self._owner, self._name)
        self._written()

    def _written(self) -> None:
        core = _core
        if core is not None:
            try:
                if _is_plain(self._owner, self._name):
                    core.on_write(self._owner, self._name, self._write)
            except Exception:
                record_fault()

"""Modules that were imported before frayed started, such as those that a pytest plugin
imports.

Such a module can have run `from threading import Lock` and holds the real class under a
name of its own, where the replacement in `threading` doesn't reach. Every name of this
kind gets frayed's class too, and so does one with a function that frayed has wrapped,
with the thread-local class or with what tells which thread this is. A class that a tool
has put where Python's was stays the tool's. The modules of the standard library keep
what they have.

What frayed can't replace, it can't see: a lock or queue that exists already, and a
class that is kept somewhere else than in a name of the module, nor a thread-local
object that exists already. A module that has a class derived from one of the originals
keeps the names of that one, because the class can call it by name. Modules with any of
these are noted, so that a reader can judge a report.
"""

import sys
import threading
import weakref
from collections.abc import Iterator
from concurrent.futures import _base
from types import FunctionType
from typing import Any, Final

from frayed import modules
from frayed.sync import Patches, tasks
from frayed.sync.locks import Lock, RLock
from frayed.sync.queues import EarlierSimpleQueue, SimpleQueue

# The thread-local class in Python asks for the thread for whoever uses it, see `tasks`.
_LEFT_ALONE: Final = frozenset(
    {*sys.stdlib_module_names, "frayed"} - {"_threading_local"}
)

# What a module gets instead of each of the real classes
_OURS: Final = (Lock, RLock, EarlierSimpleQueue)
_CLASSES: Final = tuple(ours._frayed_original for ours in _OURS)
# The same with the functions that frayed wraps
_REPLACEABLE: Final = frozenset(map(id, (*_CLASSES, _base.wait, _base.as_completed)))
# The thread-local class, what tells which thread this is and what asks for it
_THREAD_DATA: Final = frozenset(map(id, tasks.ORIGINALS))
# What a class of a module can be derived from and call by name
_BASES: Final = (*_CLASSES, tasks.THREAD_LOCAL)

# The real `Condition`, also where a tool has derived one from it and put that into
# `threading`, and what reads the attributes of one without running a property
_CONDITION: Final = threading.Condition.__mro__[-2]
_ATTRIBUTES: Final = _CONDITION.__dict__["__dict__"]


def install(patches: Patches) -> None:
    # The real classes, also where a tool has put its own into `threading` or `queue`:
    # that one stays the tool's. A function that frayed has wrapped does what it did
    # before, whoever wrote it.
    replaced: dict[int, tuple[object, object]] = {
        id(ours._frayed_original): (ours._frayed_original, ours) for ours in _OURS
    }
    replaced |= {
        key: (original, ours)
        for key, (original, ours) in patches.in_modules.items()
        if key in _THREAD_DATA or getattr(ours, "__wrapped__", None) is original
    }
    imported = list(modules.imported())
    # A module can be there a second time, under another name.
    left_alone = {id(it) for name, it, _ in imported if _is_left_alone(name)}
    derived = _derived()
    for module, it, names in imported:
        if id(it) in left_alone:
            continue
        # A copy in one step, as another thread can add to the module.
        items = list(dict.items(names))
        own = dict.get(names, "__name__")
        kept_as_they_are = _bases_of(items)
        if type(own) is str:
            kept_as_they_are |= derived.get(own, set())
        for name, value in items:
            found = replaced.get(id(value))
            # A name of a class derived from `str` would run its `__eq__`.
            if found and id(value) not in kept_as_they_are and type(name) is str:
                patches.set_item(weakref.ref(it), name, *found)
        kept = list(_kept(module, names))
        # A name of the thread-local class that stays is found among `kept`.
        if kept_as_they_are - {id(tasks.THREAD_LOCAL)} or any(map(_is_unseen, kept)):
            patches.unseen.append(module)
        if any(map(_is_unseen_data, kept)):
            patches.unseen_data.append(module)


def _is_left_alone(module: str) -> bool:
    return module.partition(".")[0] in _LEFT_ALONE


def _derived() -> dict[str, set[int]]:
    """The originals that each module has derived a class from, by `id`, under the
    module's name. A class counts wherever it is kept, also in a registry.
    """
    found: dict[str, set[int]] = {}
    for kind in _BASES:
        # `type` asks no metaclass of the program.
        waiting = type.__subclasses__(kind)
        while waiting:
            cls = waiting.pop()
            # frayed's own, and what is derived from them
            if cls is SimpleQueue or cls is tasks.Local:
                continue
            waiting += type.__subclasses__(cls)
            module = type.__dict__["__dict__"].__get__(cls).get("__module__")
            if type(module) is str:
                found.setdefault(module, set()).add(id(kind))
    return found


def _bases_of(items: list[tuple[str, object]]) -> set[int]:
    """The originals that a class among `items` is derived from, by `id`. It can be a
    class of another module, which the module's code then hands to the original.
    """
    classes = [value for _, value in items if issubclass(type(value), type)]
    return {
        id(kind)
        for value in classes
        for kind in _BASES
        if value is not kind and _is_class_of(value, kind)
    }


def _is_class_of(value: object, kinds: type | tuple[type, ...]) -> bool:
    """Whether `value` is one of `kinds` or a class derived from one. Frayed's own are
    not.
    """
    # `kinds` do the asking, so this runs nothing of a metaclass of the program.
    return (
        issubclass(type(value), type)
        and issubclass(value, kinds)  # type: ignore[arg-type]
        and not issubclass(value, (SimpleQueue, tasks.Local))  # type: ignore[arg-type]
    )


def _is_unseen(value: object) -> bool:
    """Whether `value` is a lock or queue that frayed can't see, or makes one."""
    if issubclass(type(value), _CONDITION):
        value = _ATTRIBUTES.__get__(value).get("_lock")
    kind = value if issubclass(type(value), type) else type(value)
    return id(value) in _REPLACEABLE or _is_class_of(kind, _CLASSES)


def _is_unseen_data(value: object) -> bool:
    """Whether `value` keeps something for each thread that frayed can't see: a plain
    thread-local object, or what makes one or tells which thread this is.
    """
    return type(value) is tasks.THREAD_LOCAL or id(value) in _THREAD_DATA


def _kept(module: str, names: dict[str, object]) -> Iterator[object]:
    """What `module` holds: its names, and what the classes and functions that it
    defines keep. None of the program's code runs for this.
    """
    waiting = list(dict.values(names))
    seen = set()  # classes, as one can hold itself or another that holds it
    for value in waiting:  # which grows by what the classes of the module hold
        yield value
        if type(value) is FunctionType:
            if _is_from(value.__module__, module):
                yield from _held_by(value)
        elif issubclass(type(value), type) and id(value) not in seen:
            seen.add(id(value))
            # Not `vars`, which would ask a metaclass of the program.
            members = type.__dict__["__dict__"].__get__(value).copy()
            if not _is_from(members.get("__module__"), module):
                continue
            for member in members.values():
                # By identity: `in` would ask a metaclass of the program for `==`.
                if type(member) is classmethod or type(member) is staticmethod:
                    member = member.__func__
                elif type(member) is property:
                    member = member.fget
                waiting.append(member)


def _is_from(found: object, module: str) -> bool:
    return type(found) is str and found == module


def _held_by(function: Any) -> Iterator[object]:
    """What a function keeps with it: its defaults and what it closes over."""
    yield from function.__defaults__ or ()
    yield from dict.values(function.__kwdefaults__ or {})
    for cell in function.__closure__ or ():
        try:
            yield cell.cell_contents
        except ValueError:  # an empty one
            pass

"""The modules that are imported, looked at without loading or asking any of them."""

import sys
from collections.abc import Iterator
from types import ModuleType


def names_of(module: object) -> dict[str, object] | None:
    """The names that `module` has now. Asking it would load a lazy module."""
    # Anything can be in `sys.modules`. A class can provide its own `__dict__`, which
    # loads all of a lazy module, so the one that every module has is read.
    if not issubclass(type(module), ModuleType):
        return None
    names: dict[str, object] = vars(ModuleType)["__dict__"].__get__(module)
    return names


def imported() -> Iterator[tuple[str, ModuleType, dict[str, object]]]:
    """The name under which each module is imported, the module and its names."""
    # A copy in one step, as another thread can import meanwhile.
    for name, module in list(sys.modules.items()):
        # Anything can be in there, under anything.
        if type(name) is str and (names := names_of(module)) is not None:
            yield name, module, names

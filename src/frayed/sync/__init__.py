"""Replaces synchronization in the standard library with versions that send events."""

from collections.abc import Callable
from typing import Any


class Patches:
    """Attributes that were replaced, and how to put them back."""

    def __init__(self) -> None:
        self._undo: list[Callable[[], None]] = []

    def set(self, owner: Any, name: str, value: object) -> None:
        original = getattr(owner, name)
        self._undo.append(lambda: setattr(owner, name, original))
        setattr(owner, name, value)

    def undo(self) -> None:
        while self._undo:
            self._undo.pop()()


def install() -> Patches:
    from frayed.sync import locks, queues, threads

    patches = Patches()
    try:
        for module in (locks, threads, queues):
            module.install(patches)
    except BaseException:
        patches.undo()
        raise
    return patches

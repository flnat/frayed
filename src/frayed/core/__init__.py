"""Decides which accesses race. Knows nothing about pytest or source code."""

from frayed.core.events import Core


def create_core() -> Core:
    from frayed.core.python import PythonCore

    return PythonCore()

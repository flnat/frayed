"""Code locations, by the number that stands for them at run time."""

import os
from _thread import allocate_lock
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Site:
    file: str
    line: int
    function: str


_sites: list[Site] = []
_mutex = allocate_lock()


def _renew_mutex() -> None:
    # A thread that the child of a fork didn't inherit may have held it.
    global _mutex
    _mutex = allocate_lock()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_renew_mutex)


def add(site: Site) -> int:
    with _mutex:
        _sites.append(site)
        return len(_sites) - 1


def get(id: int) -> Site:
    return _sites[id]

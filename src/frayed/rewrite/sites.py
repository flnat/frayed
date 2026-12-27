"""Code locations, by the number that stands for them at run time."""

from _thread import allocate_lock
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Site:
    file: str
    line: int
    function: str


_sites: list[Site] = []
_mutex = allocate_lock()


def add(site: Site) -> int:
    with _mutex:
        _sites.append(site)
        return len(_sites) - 1


def get(id: int) -> Site:
    return _sites[id]

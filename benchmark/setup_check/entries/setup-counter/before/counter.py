"""One unlocked counter for each kind of race that frayed knows and each kind of place.

A counter is named after the function that holds it, in the setup check's entries.toml.
"""

from collections.abc import Callable

total = 0


class Counter:
    def __init__(self) -> None:
        self.count = 0
        self.counts = {"a": 0}
        self.level = 0
        self.cache = {"k": 0}

    def add(self) -> None:
        self.count += 1  # read-modify-write of an attribute

    def add_item(self) -> None:
        self.counts["a"] += 1  # read-modify-write of an item

    def settle(self) -> None:
        if self.level >= 0:  # check-then-act, which every thread gets through
            self.level = 0

    def look_up(self) -> None:
        if "k" in self.cache:  # check-then-use
            try:
                _ = self.cache["k"]
            except KeyError:
                pass  # the race has happened, which is no fault of the test

    def drop(self) -> None:
        self.cache.pop("k", None)
        self.cache["k"] = 0

    def add_at_the_end(self) -> None:
        self.count += 1  # needs no lock: only called once every thread is joined


def add_global() -> None:
    global total
    total += 1  # a global variable


def create_counter() -> Callable[[], None]:
    count = 0

    def counter() -> None:
        nonlocal count
        count += 1  # a closure variable

    return counter

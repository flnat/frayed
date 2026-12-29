"""The same counters, each behind a `Lock` or an `RLock`."""

import threading
from collections.abc import Callable

total = 0
total_lock = threading.Lock()


class Counter:
    def __init__(self) -> None:
        self.count = 0
        self.counts = {"a": 0}
        self.level = 0
        self.cache = {"k": 0}
        self.lock = threading.Lock()
        self.rlock = threading.RLock()

    def add(self) -> None:
        with self.lock:
            self.count += 1

    def add_item(self) -> None:
        with self.rlock:
            self.counts["a"] += 1

    def settle(self) -> None:
        with self.rlock:
            if self.level >= 0:
                self.level = 0

    def look_up(self) -> None:
        with self.rlock:
            if "k" in self.cache:
                _ = self.cache["k"]

    def drop(self) -> None:
        with self.rlock:
            self.cache.pop("k", None)
            self.cache["k"] = 0

    def add_at_the_end(self) -> None:
        self.count += 1  # needs no lock: only called once every thread is joined


def add_global() -> None:
    global total
    with total_lock:
        total += 1


def create_counter() -> Callable[[], None]:
    count = 0
    lock = threading.Lock()

    def counter() -> None:
        nonlocal count
        with lock:
            count += 1

    return counter

import threading
from collections.abc import Callable


def create_counter() -> Callable[[], None]:
    count = 0
    lock = threading.Lock()

    def counter() -> None:
        nonlocal count
        with lock:
            count += 1

    return counter

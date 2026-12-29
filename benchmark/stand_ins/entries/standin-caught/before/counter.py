from collections.abc import Callable


def create_counter() -> Callable[[], None]:
    count = 0

    def counter() -> None:
        nonlocal count
        count += 1

    return counter

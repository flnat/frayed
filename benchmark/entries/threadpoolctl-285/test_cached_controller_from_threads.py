"""Two threads ask for the cached controller while a third keeps dropping it."""

import threading

from threadpoolctl import get_cached_controller, reset_cached_controller

ROUNDS = 200


def test_readers_while_the_cache_is_reset():
    done = threading.Event()
    missing = []

    def read():
        for _ in range(ROUNDS):
            if get_cached_controller() is None:
                missing.append(True)

    def reset():
        while not done.is_set():
            reset_cached_controller()

    readers = [threading.Thread(target=read) for _ in range(2)]
    resetter = threading.Thread(target=reset)
    resetter.start()
    for reader in readers:
        reader.start()
    for reader in readers:
        reader.join()
    done.set()
    resetter.join()
    assert not missing

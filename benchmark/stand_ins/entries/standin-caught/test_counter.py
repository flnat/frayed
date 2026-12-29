import threading

from counter import create_counter


def test_counter_from_two_threads() -> None:
    shared = create_counter()
    threads = [threading.Thread(target=shared) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    # On purpose: a test that fails is still a finished run, so this stays caught.
    raise AssertionError("fails on both commits")

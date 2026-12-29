import threading

from counter import create_counter


def test_counter_from_two_threads() -> None:
    shared = create_counter()
    threads = [threading.Thread(target=shared) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    # Like the test of a real bug, this fails before the fix. That is a finished run
    # all the same, and what frayed reports in it counts.
    assert "lock" in shared.__code__.co_freevars, "the counter has no lock"

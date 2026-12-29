import threading

from counter import Counter


def test_counter_from_two_threads() -> None:
    shared = Counter()
    threads = [threading.Thread(target=shared.add) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

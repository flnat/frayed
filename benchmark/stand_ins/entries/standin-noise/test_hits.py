import threading

from hits import Hits


def test_hits_from_two_threads() -> None:
    shared = Hits()
    threads = [threading.Thread(target=shared.add) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

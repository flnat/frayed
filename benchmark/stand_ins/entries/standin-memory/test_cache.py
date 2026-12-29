import threading

from cache import Cache


def test_cache_from_two_threads() -> None:
    shared = Cache()
    threads = [threading.Thread(target=shared.fill) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

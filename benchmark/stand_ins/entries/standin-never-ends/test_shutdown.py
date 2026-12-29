import threading

from shutdown import Shutdown


def test_shutdown_from_two_threads() -> None:
    shared = Shutdown()
    threads = [threading.Thread(target=shared.close) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

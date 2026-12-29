import threading

from meter import Meter


def test_meter_from_two_threads() -> None:
    shared = Meter()
    threads = [threading.Thread(target=shared.add) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

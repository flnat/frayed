import threading

from job import Job


def test_job_from_two_threads() -> None:
    shared = Job()
    threads = [threading.Thread(target=shared.start) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

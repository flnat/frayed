"""Threads read wheels' metadata URLs while another releases their payloads."""

import threading

from nab_provider.records import release_wheel_payload
from nab_provider.testing import make_wheel

URL = "https://files.example/pkg-1.0-py3-none-any.whl"
ROUNDS = 200


def test_metadata_url_is_read_while_the_payload_is_released():
    wheels = [make_wheel(url=URL) for _ in range(ROUNDS)]
    barrier = threading.Barrier(3)
    answers = []

    # A wheel keeps its first answer, so all three meet again before each wheel.
    # Otherwise the releasing thread is through before the readers have woken up.
    def read():
        for wheel in wheels:
            barrier.wait()
            answers.append(wheel.metadata_url)

    def release():
        for wheel in wheels:
            barrier.wait()
            release_wheel_payload(wheel)

    threads = [threading.Thread(target=target) for target in (read, read, release)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert set(answers) <= {URL + ".metadata", None}

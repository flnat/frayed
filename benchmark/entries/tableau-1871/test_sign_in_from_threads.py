"""Threads sign one Server in and out while others read its token."""

import threading

import tableauserverclient as TSC
from tableauserverclient.server.endpoint.exceptions import NotSignedInError

ROUNDS = 200


def test_sign_in_and_out_while_threads_read_the_token():
    server = TSC.Server("http://localhost")
    barrier = threading.Barrier(4)
    read = []

    def sign_in_and_out():
        barrier.wait()
        for _ in range(ROUNDS):
            server._set_auth("site", "user", "token", "url")
            server._clear_auth()

    def read_token():
        barrier.wait()
        for _ in range(ROUNDS):
            try:
                read.append(server.auth_token)
            except NotSignedInError:
                pass

    targets = (sign_in_and_out, sign_in_and_out, read_token, read_token)
    threads = [threading.Thread(target=target) for target in targets]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert None not in read

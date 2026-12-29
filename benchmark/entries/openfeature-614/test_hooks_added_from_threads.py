"""Threads add hooks to one client and to the global list, and evaluate a flag."""

import threading

from openfeature import api
from openfeature.hook import Hook, add_hooks, clear_hooks, get_hooks

THREADS = 4
ROUNDS = 100


def test_hooks_added_from_several_threads():
    clear_hooks()
    client = api.get_client()
    barrier = threading.Barrier(THREADS)

    def work():
        barrier.wait()
        for _ in range(ROUNDS):
            client.add_hooks([Hook()])
            add_hooks([Hook()])
        client.get_boolean_value("flag", False)

    threads = [threading.Thread(target=work) for _ in range(THREADS)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    added = (len(client.hooks), len(get_hooks()))
    clear_hooks()
    assert added == (THREADS * ROUNDS, THREADS * ROUNDS)

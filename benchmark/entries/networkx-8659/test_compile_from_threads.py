"""Threads make the first call to argmap wrappers: one of their own, then shared ones."""

import threading

from networkx.utils.decorators import argmap

THREADS = 8
SHARED = 64


def wrapper(answer):
    return argmap(lambda x: x, 0)(lambda x: answer)


def test_first_calls_from_several_threads():
    own = [wrapper(number) for number in range(THREADS)]
    shared = [wrapper(number) for number in range(SHARED)]
    barrier = threading.Barrier(THREADS)
    answers = {}

    def call(number):
        barrier.wait()
        # No other thread calls this one, so every thread compiles at least once.
        first = own[number](None)
        answers[number] = (first, [shared_one(None) for shared_one in shared])

    threads = [threading.Thread(target=call, args=(n,)) for n in range(THREADS)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert answers == {n: (n, list(range(SHARED))) for n in range(THREADS)}

"""What a program keeps of frayed's objects works down to the end of the interpreter.

Finalizers run then, after frayed has stopped and its modules have been emptied.
"""

from textwrap import dedent

import pytest

# A client keeps what it needs for closing, and closes when it goes, at the very end.
CLIENT = r"""
import os
import sys

if FRAYED:
    from frayed import runtime, sync
    from frayed.core.python import PythonCore

    patches = sync.install()
    runtime.activate(PythonCore())

import functools
import queue
import threading
from concurrent import futures


class Client:
    def __init__(self):
        lock, rlock = threading.Lock(), threading.RLock()
        event = threading.Event()
        permits, bounded = threading.Semaphore(0), threading.BoundedSemaphore(1)
        condition = threading.Condition()
        jobs, mail = queue.Queue(), queue.SimpleQueue()
        done, pending, failed = futures.Future(), futures.Future(), futures.Future()
        done.set_result(1)
        failed.set_exception(KeyError("x"))
        worker = threading.Thread(target=int)
        worker.start()
        worker.join()
        called = []
        # Made while frayed runs, and finished when it has stopped
        early, held = futures.Future(), threading.Lock()
        early.add_done_callback(called.append)
        held.acquire()
        ended = futures.as_completed([done])
        barrier = threading.Barrier(1)
        processes = futures.ProcessPoolExecutor(1)
        dropped, second = futures.Future(), futures.Future()
        dropped.cancel()
        unstarted = threading.Thread(target=int)

        def under(lock):
            with lock:
                with condition:
                    return lock.locked() if hasattr(lock, "locked") else None

        def new_lock(make=threading.Lock):
            made = make()
            with made:
                return made.acquire(False)

        self.calls = {
            "with lock": functools.partial(under, lock),
            "with rlock": functools.partial(under, rlock),
            "lock.acquire": lock.acquire,
            "lock.release": lock.release,
            "a new lock": new_lock,
            "event.set": event.set,
            "event.is_set": event.is_set,
            "event.wait": event.wait,
            "semaphore.release": functools.partial(permits.release, 2),
            "semaphore.acquire": permits.acquire,
            "bounded.acquire": bounded.acquire,
            "bounded.release": bounded.release,
            "condition.acquire": condition.acquire,
            "condition.notify": condition.notify,
            "condition.notify_all": condition.notify_all,
            "condition.wait": functools.partial(condition.wait, 0),
            "condition.release": condition.release,
            "queue.put": functools.partial(jobs.put, 1),
            "queue.qsize": jobs.qsize,
            "queue.get": jobs.get,
            "queue.task_done": jobs.task_done,
            "queue.join": jobs.join,
            "queue.get_nowait": jobs.get_nowait,
            "simple.put": functools.partial(mail.put, 1),
            "simple.get": mail.get,
            "future.result": done.result,
            "future.exception": done.exception,
            "future.done": done.done,
            "future.cancelled": done.cancelled,
            "future.cancel": done.cancel,
            "failed.result": failed.result,
            "pending.result": functools.partial(pending.result, 0),
            "pending.add": functools.partial(pending.add_done_callback, called.append),
            "pending.running": pending.set_running_or_notify_cancel,
            "pending.set": functools.partial(pending.set_result, 2),
            "early.set": functools.partial(early.set_result, 3),
            "called": lambda: len(called),
            "held.release": held.release,
            "as_completed": lambda: next(ended).result(),
            "barrier.wait": barrier.wait,
            "semaphore.__enter__": permits.__enter__,
            "processes.shutdown": functools.partial(
                processes.shutdown, False, cancel_futures=True
            ),
            "condition.wait_for": functools.partial(condition.wait_for, lambda: True),
            "dropped.exception": dropped.exception,
            "dropped.cancel": dropped.cancel,
            "dropped.cancelled": dropped.cancelled,
            "dropped.running": dropped.set_running_or_notify_cancel,
            "second.cancel": second.cancel,
            "simple.put_nowait": functools.partial(mail.put_nowait, 2),
            "simple.get_nowait": mail.get_nowait,
            "queue.shutdown": jobs.shutdown,
            "processes.kill_workers": processes.kill_workers,
            "thread.start": unstarted.start,
            "wait": functools.partial(futures.wait, [done], 0),
            "thread.join": worker.join,
            "thread.is_alive": worker.is_alive,
        }
        self.write = functools.partial(os.write, 2)

    def __del__(self):
        for name, call in self.calls.items():
            try:
                value = call()
                if name in ("wait", "a new lock"):
                    value = None
                self.write(f"{name}: {value!r}\n".encode())
            except BaseException as error:
                self.write(f"{name}: {type(error).__name__}: {error}\n".encode())


sys.client = Client()
if FRAYED:
    runtime.deactivate()
    patches.undo()
"""


def test_closing_at_shutdown_goes_as_without_frayed(pytester: pytest.Pytester) -> None:
    plain, frayed = (
        pytester.runpython_c(dedent(f"FRAYED = {on}\n{CLIENT}")) for on in (False, True)
    )
    assert plain.ret == 0 and frayed.ret == 0
    # There is little to compare if these fail without frayed already.
    for line in ("with lock: True", "queue.get: 1", "future.result: 1", "called: 2"):
        assert line in plain.errlines
    assert frayed.errlines == plain.errlines

"""Hand-offs through the standard library order threads, and nothing else does.

Most scenarios have two steps, the first of which has to stay ahead of the second. They
run twice: without any lock, and as a write under a lock followed by an update that is
locked piece by piece. Only a hand-off keeps the latter quiet, so it shows that an order
is more than the order of some lock.

Where a scenario needs one thread to be further than another one without ordering them,
it uses a `signal()`, which frayed doesn't see.
"""

import re
from concurrent.futures import Future
from textwrap import indent

import pytest

from tests.conftest import Run

RUNS = 30
# A broken hand-off can leave a scenario waiting forever. Fail instead.
TIMEOUT = (
    "-o",
    "faulthandler_timeout=60",
    "-o",
    "faulthandler_exit_on_timeout=true",
)

APP = """
import threading

class Counter:
    def __init__(self):
        self.n = 0
        self.lock = threading.Lock()

    def hit(self):
        self.n += 1

    def put(self):
        with self.lock:
            self.n = 5

    def split_hit(self):
        with self.lock:
            value = self.n
        with self.lock:
            self.n = value + 1
"""

HELPERS = """
import _thread, queue
from concurrent import futures
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor

def signal():
    lock = _thread.allocate_lock()
    lock.acquire()
    return lock

def until(check):
    while not check():
        time.sleep(0.001)

class Hooked:
    # The lock of a condition, which runs `then` once after its owner lets go of it
    # in the way named. Letting go while waiting on the condition doesn't count.
    def __init__(self, then, way):
        self.lock, self.then, self.way = _thread.RLock(), then, way
        self.owner = threading.current_thread()

    def let_go(self, way):
        self.lock.release()
        mine = way == self.way and threading.current_thread() is self.owner
        if mine and self.then:
            then, self.then = self.then, None
            then()

    def acquire(self, *args):
        return self.lock.acquire(*args)

    __enter__ = acquire

    def release(self):
        self.let_go("release")

    def __exit__(self, *args):
        self.let_go("exit")

    def locked(self):
        return self.lock.locked()

    def _is_owned(self):
        return self.lock._is_owned()

    def _release_save(self):
        self.lock.release()

    def _acquire_restore(self, state):
        self.lock.acquire()

def meanwhile(future, work, way="exit"):
    # Has another thread do `work` right after the next call on `future`.
    go, gone = signal(), signal()
    def other():
        go.acquire()
        work()
        gone.release()
    threading.Thread(target=other, daemon=True).start()
    lock = Hooked(lambda: (go.release(), gone.acquire()), way)
    future._condition = threading.Condition(lock)

def too_late(step, end=lambda future: future.set_result(1)):
    future = Future()
    meanwhile(future, lambda: (step(), end(future)))
    return future

def after(first, second):
    # `second` starts once `first` is done, but nothing frayed sees says so.
    done = signal()
    def then():
        done.acquire()
        second()
    together(lambda: (first(), done.release()), then)
"""

STEPS = {"unlocked": ("c.hit", "c.hit"), "split": ("c.put", "c.split_hit")}


def scenario(run: Run, body: str, steps: str = "split") -> str:
    first, second = STEPS[steps]
    # Whole words only, to leave `FIRST_COMPLETED` alone.
    body = re.sub(r"\bFIRST\b", first, body.strip("\n"))
    body = re.sub(r"\bSECOND\b", second, body)
    test = f"""{HELPERS}
@pytest.mark.parametrize("run", range({RUNS}))
def test_scenario(run):
    c = app.Counter()
{indent(body, "    ")}
"""
    return run(APP, test, *TIMEOUT).stdout.str()


def assert_quiet(output: str) -> None:
    assert f"{RUNS} passed" in output, output
    assert "0 race(s) found, 2 module(s) analysed" in output, output
    assert "incomplete" not in output, output


def assert_reported(output: str) -> None:
    assert f"{RUNS} failed" in output, output
    assert "1 race(s) found, 2 module(s) analysed" in output, output
    assert "incomplete" not in output, output


# A task runs `FIRST`, and the caller goes on with `SECOND` once it knows of its end.
# Still inside the `with` block, so that the shutdown of the pool orders nothing.
def future(wait: str, task: str = "FIRST") -> str:
    return f"""
with ThreadPoolExecutor(2) as pool:
    def task():
        {task}()
    future = pool.submit(task)
{indent(wait, "    ")}
"""


def failing(wait: str) -> str:
    return f"""
with ThreadPoolExecutor(2) as pool:
    def task():
        FIRST()
        raise TimeoutError("the task's own")
    future = pool.submit(task)
{indent(wait, "    ")}
"""


def handed(create: str, send: str, receive: str) -> str:
    """One thread hands over to another through a shared object."""
    return f"""
{create}
def first():
    FIRST()
    {send}
def second():
    {receive}
    SECOND()
together(second, first)
"""


# The consumer is certain to be waiting when the producer notifies.
def condition(wait: str, create: str = "threading.Condition()") -> str:
    return f"""
condition, done, waiting = {create}, [], signal()
def first():
    waiting.acquire()
    FIRST()
    with condition:
        done.append(1)
        condition.notify_all()
def second():
    with condition:
        waiting.release()
        {wait}
    SECOND()
together(second, first)
"""


QUIET = {
    # E03-REQ-01
    "result": future("future.result()\nSECOND()"),
    "result with timeout": future("future.result(timeout=30)\nSECOND()"),
    "exception": future("assert future.exception() is None\nSECOND()"),
    "done": future("until(future.done)\nSECOND()"),
    "wait": future("futures.wait([future])\nSECOND()"),
    "wait for the first": future(
        "done, _ = futures.wait([future], return_when=FIRST_COMPLETED)\nSECOND()"
    ),
    "as_completed": future("for done in futures.as_completed([future]):\n    SECOND()"),
    "as_completed, imported by name": future(
        "from concurrent.futures import as_completed, wait\n"
        "for done in as_completed([future]):\n    SECOND()"
    ),
    "exception of a failed task": failing("future.exception()\nSECOND()"),
    "result of a failed task": failing(
        "with pytest.raises(TimeoutError, match='own'):\n    future.result()\nSECOND()"
    ),
    "wait for a failure": failing(
        "futures.wait([future], return_when=futures.FIRST_EXCEPTION)\nSECOND()"
    ),
    "map": """
with ThreadPoolExecutor(2) as pool:
    for _ in pool.map(lambda _: FIRST(), [1]):
        SECOND()
""",
    "map with a buffer": """
with ThreadPoolExecutor(2) as pool:
    for _ in pool.map(lambda _: FIRST(), [1], buffersize=1):
        SECOND()
""",
    "callback in the worker": future(
        "called = signal()\n"
        "future.add_done_callback(lambda _: (SECOND(), called.release()))\n"
        "called.acquire()"
    ),
    "callback in the caller": future(
        "finished = signal()\n"
        "future.add_done_callback(lambda _: finished.release())\n"
        "finished.acquire()\n"
        "future.add_done_callback(lambda _: SECOND())"
    ),
    "submission to an idle worker": """
with ThreadPoolExecutor(1) as pool:
    pool.submit(int).result()
    FIRST()
    pool.submit(SECOND).result()
""",
    "submission to a busy worker": """
with ThreadPoolExecutor(1) as pool:
    gate = signal()
    pool.submit(gate.acquire)
    FIRST()
    task = pool.submit(SECOND)
    gate.release()
    task.result()
""",
    "callback added after writing": """
with ThreadPoolExecutor(1) as pool:
    gate = signal()
    task = pool.submit(gate.acquire)
    FIRST()
    called = signal()
    task.add_done_callback(lambda _: (SECOND(), called.release()))
    gate.release()
    called.acquire()
""",
    "future of one's own": handed("f = Future()", "f.set_result(1)", "f.result()"),
    "future with an exception": handed(
        "f = Future()", "f.set_exception(OSError())", "f.exception()"
    ),
    "cancelled": handed("f = Future()", "assert f.cancel()", "until(f.cancelled)"),
    "cancelled and done": handed("f = Future()", "f.cancel()", "until(f.done)"),
    "cancelled result": handed(
        "f = Future()",
        "f.cancel()",
        "with pytest.raises(futures.CancelledError):\n        f.result()",
    ),
    "cancelled exception": handed(
        "f = Future()",
        "f.cancel()",
        "with pytest.raises(futures.CancelledError):\n        f.exception()",
    ),
    "cancelled twice": handed(
        "f, done = Future(), signal()",
        "f.cancel()\n    done.release()",
        "done.acquire()\n    assert f.cancel()",
    ),
    "cancelled and waited for": handed(
        "f = Future()",
        "f.cancel()\n    f.set_running_or_notify_cancel()",
        "futures.wait([f])",
    ),
    "cancelled by the shutdown": """
pool = ThreadPoolExecutor(1)
gate, running = signal(), signal()
pool.submit(lambda: (running.release(), gate.acquire()))
running.acquire()
task = pool.submit(int)
def first():
    FIRST()
    pool.shutdown(wait=False, cancel_futures=True)
def second():
    until(task.cancelled)
    SECOND()
together(first, second)
gate.release()
""",
    "cancelled, as an executor learns it": handed(
        "f, done = Future(), signal()",
        "f.cancel()\n    done.release()",
        "done.acquire()\n    assert not f.set_running_or_notify_cancel()",
    ),
    # E03-REQ-02
    "end of the with block": """
with ThreadPoolExecutor(2) as pool:
    pool.submit(FIRST)
SECOND()
""",
    "shutdown": """
pool = ThreadPoolExecutor(2)
pool.submit(FIRST)
pool.shutdown()
SECOND()
""",
    # E03-REQ-03
    "event": handed("e = threading.Event()", "e.set()", "e.wait()"),
    "event with timeout": handed(
        "e = threading.Event()", "e.set()", "assert e.wait(9)"
    ),
    "event is set": handed("e = threading.Event()", "e.set()", "until(e.is_set)"),
    "event subclass": handed(
        "class Ready(threading.Event):\n    def __init__(self):\n"
        "        super().__init__()\ne = Ready()",
        "e.set()",
        "e.wait()",
    ),
    "timer": """
timer = threading.Timer(0, FIRST)
timer.start()
timer.finished.wait()
SECOND()
timer.join()
""",
    # E03-REQ-04
    "condition": condition("while not done:\n            condition.wait()"),
    "condition wait_for": condition("condition.wait_for(lambda: done)"),
    "condition wait_for with timeout": condition(
        "assert condition.wait_for(lambda: done, 9)"
    ),
    "condition on a lock": condition(
        "condition.wait_for(lambda: done)", "threading.Condition(threading.Lock())"
    ),
    "condition on an rlock": condition(
        "with condition:\n            condition.wait_for(lambda: done)",
        "threading.Condition(threading.RLock())",
    ),
    "condition subclass": condition(
        "condition.wait_for(lambda: done)",
        "type('Ready', (threading.Condition,), {})()",
    ),
    "notified before the wait": """
condition, done = threading.Condition(), []
def first():
    FIRST()
    with condition:
        done.append(1)
        condition.notify()
def second():
    with condition:
        condition.wait_for(lambda: done)
    SECOND()
after(first, second)
""",
    # E03-REQ-05
    "semaphore": handed("s = threading.Semaphore(0)", "s.release()", "s.acquire()"),
    "semaphore as context": handed(
        "s = threading.Semaphore(0)", "s.release()", "with s:\n        pass"
    ),
    "semaphore without blocking": handed(
        "s = threading.Semaphore(0)",
        "s.release()",
        "until(lambda: s.acquire(blocking=False))",
    ),
    "bounded semaphore": handed(
        "s = threading.BoundedSemaphore()\ns.acquire()", "s.release()", "s.acquire()"
    ),
    "semaphore released by the first": handed(
        "s, done = threading.Semaphore(2), signal()",
        "s.release()\n    done.release()",
        "done.acquire()\n    s.acquire()",
    ),
    "semaphore released twice": """
s = threading.Semaphore(0)
def first():
    FIRST()
    s.release(2)
def second():
    s.acquire()
    s.acquire()
    SECOND()
together(second, first)
""",
    # E03-REQ-06
    "barrier": handed("b = threading.Barrier(2)", "b.wait()", "b.wait()"),
    "barrier, first to arrive": """
b = threading.Barrier(2)
def first():
    FIRST()
    until(lambda: b.n_waiting)
    b.wait()
def second():
    b.wait()
    SECOND()
together(second, first)
""",
    "barrier action after an arrival": """
b = threading.Barrier(2, action=SECOND)
def first():
    FIRST()
    b.wait()
def second():
    until(lambda: b.n_waiting)
    b.wait()
together(first, second)
""",
    "barrier action before leaving": """
b = threading.Barrier(2, action=FIRST)
def first():
    until(lambda: b.n_waiting)
    b.wait()
def second():
    b.wait()
    SECOND()
together(second, first)
""",
    "barrier, third round": handed(
        "b = threading.Barrier(2)",
        "b.wait()\n    b.wait()\n    b.wait()",
        "b.wait()\n    b.wait()\n    b.wait()",
    ),
    # E03-REQ-07
    "simple queue": handed("q = queue.SimpleQueue()", "q.put(1)", "q.get()"),
    "simple queue with timeout": handed(
        "q = queue.SimpleQueue()", "q.put(1, timeout=1)", "q.get(timeout=9)"
    ),
    "simple queue without waiting": handed(
        "q = queue.SimpleQueue()",
        "q.put_nowait(1)",
        "until(lambda: not q.empty())\n    q.get_nowait()",
    ),
    "simple queue imported by name": handed(
        "from queue import SimpleQueue\nq = SimpleQueue()", "q.put(1)", "q.get()"
    ),
    "simple queue subclass": handed(
        "class Mine(queue.SimpleQueue):\n    def __init__(self, name):\n"
        "        self.name = name\nq = Mine('mine')",
        "q.put(1)",
        "q.get()",
    ),
}


# New in 3.15, and what `asyncio` reads a future with.
if hasattr(Future, "_get_snapshot"):
    QUIET["snapshot"] = handed(
        "f = Future()", "f.set_result(1)", "until(lambda: f._get_snapshot()[0])"
    )


@pytest.mark.parametrize("steps", STEPS)
@pytest.mark.parametrize("body", QUIET.values(), ids=QUIET.keys())
def test_hand_off_is_quiet(run: Run, body: str, steps: str) -> None:
    assert_quiet(scenario(run, body, steps))


# A permit that is taken and given back keeps the other thread out, like a lock.
@pytest.mark.parametrize(
    "create", ["threading.Semaphore()", "threading.BoundedSemaphore()"]
)
def test_semaphore_used_as_a_lock_is_quiet(run: Run, create: str) -> None:
    body = f"""
s = {create}
def work():
    with s:
        c.hit()
together(work, work)
"""
    assert_quiet(scenario(run, body))


def test_producer_and_consumer_are_quiet(run: Run) -> None:
    app = """
    import threading

    class Buffer:
        def __init__(self):
            self.changed = threading.Condition()
            self.items = 0
            self.taken = 0

        def produce(self):
            with self.changed:
                if self.items < 3:
                    self.items += 1
                self.changed.notify_all()

        def consume(self):
            with self.changed:
                while not self.items:
                    self.changed.wait()
                if self.items:
                    self.items -= 1
                    self.taken += 1
    """
    test = f"""
@pytest.mark.parametrize("run", range({RUNS}))
def test_buffer(run):
    b = app.Buffer()
    together(b.consume, b.produce, b.consume, b.produce)
    assert b.taken == 2
"""
    assert_quiet(run(app, test, *TIMEOUT).stdout.str())


def test_separate_counters_are_quiet_after_the_pool(run: Run) -> None:
    body = """
counters = [app.Counter() for _ in range(4)]
with ThreadPoolExecutor(2) as pool:
    for counter in counters:
        pool.submit(counter.hit)
for counter in counters:
    counter.hit()
"""
    assert_quiet(scenario(run, body))


def test_tasks_of_a_barrier_see_each_other(run: Run) -> None:
    body = """
b, counters = threading.Barrier(2), [app.Counter(), app.Counter()]
def work(mine):
    counters[mine].put()
    b.wait()
    counters[1 - mine].split_hit()
together(lambda: work(0), lambda: work(1))
"""
    assert_quiet(scenario(run, body))


# Nothing is handed over by a call that fails, so the second step is not ordered after
# the first one, although the first one is long done.
NOTHING_HANDED_OVER = {
    # E03-REQ-08
    "event wait": """
e = threading.Event()
def second():
    assert not e.wait(timeout=0)
    SECOND()
after(lambda: (FIRST(), e.set(), e.clear()), second)
""",
    "event is not set": """
e = threading.Event()
def second():
    assert not e.is_set()
    SECOND()
after(lambda: (FIRST(), e.set(), e.clear()), second)
""",
    "semaphore": """
s = threading.Semaphore(0)
def second():
    assert not s.acquire(blocking=False)
    SECOND()
after(lambda: (FIRST(), s.release(), s.acquire()), second)
""",
    "semaphore timeout": """
s = threading.Semaphore(0)
def second():
    assert not s.acquire(timeout=0.001)
    SECOND()
after(lambda: (FIRST(), s.release(), s.acquire()), second)
""",
    "one release too many": """
s = threading.BoundedSemaphore()
def first():
    FIRST()
    with pytest.raises(ValueError):
        s.release()
after(first, lambda: (s.acquire(), SECOND()))
""",
    "release of nothing": """
s = threading.Semaphore()
def first():
    FIRST()
    with pytest.raises(ValueError):
        s.release(0)
after(first, lambda: (s.acquire(), SECOND()))
""",
    "broken barrier": """
b = threading.Barrier(2)
def first():
    FIRST()
    with pytest.raises(threading.BrokenBarrierError):
        b.wait(timeout=0)
    b.reset()
def second():
    together(b.wait, lambda: (b.wait(), SECOND()))
after(first, second)
""",
    # The one that times out breaks a round in which the other one has arrived.
    "broken barrier, another arrived": """
b = threading.Barrier(3)
def first():
    FIRST()
    with pytest.raises(threading.BrokenBarrierError):
        b.wait()
def second():
    until(lambda: b.n_waiting)
    with pytest.raises(threading.BrokenBarrierError):
        b.wait(timeout=0)
    SECOND()
together(first, second)
""",
    "aborted barrier": """
b = threading.Barrier(2)
def first():
    FIRST()
    with pytest.raises(threading.BrokenBarrierError):
        b.wait()
def second():
    until(lambda: b.n_waiting)
    b.abort()
    until(lambda: not b._count)
    b.reset()
    together(b.wait, lambda: (b.wait(), SECOND()))
together(first, second)
""",
    "simple queue": """
q = queue.SimpleQueue()
def second():
    with pytest.raises(queue.Empty):
        q.get_nowait()
    with pytest.raises(queue.Empty):
        q.get(timeout=0.001)
    SECOND()
after(lambda: (FIRST(), q.put(1), q.get()), second)
""",
    "result not there yet": """
f, done, checked = Future(), signal(), signal()
def first():
    FIRST()
    done.release()
    checked.acquire()
    f.set_result(1)
def second():
    done.acquire()
    with pytest.raises(TimeoutError):
        f.result(timeout=0)
    with pytest.raises(TimeoutError):
        f.exception(timeout=0)
    assert not f.done() and not f.cancelled() and not f.running()
    assert not futures.wait([f], timeout=0).done
    with pytest.raises(TimeoutError):
        list(futures.as_completed([f], timeout=0))
    SECOND()
    checked.release()
together(first, second)
""",
    "result set twice": """
f = Future()
f.set_result(1)
def first():
    FIRST()
    with pytest.raises(futures.InvalidStateError):
        f.set_result(2)
    with pytest.raises(futures.InvalidStateError):
        f.set_exception(OSError())
after(first, lambda: (f.result(), SECOND()))
""",
    "cancel that fails": """
f = Future()
f.set_result(1)
def first():
    FIRST()
    assert not f.cancel()
after(first, lambda: (f.result(), SECOND()))
""",
    "not cancelled": """
f = Future()
def first():
    FIRST()
    f.set_result(1)
def second():
    assert not f.cancelled()
    SECOND()
after(first, second)
""",
    "result just too early": """
f = too_late(FIRST)
with pytest.raises(TimeoutError):\n    f.result(timeout=0)
assert f._state == "FINISHED"
SECOND()
""",
    "exception just too early": """
f = too_late(FIRST)
with pytest.raises(TimeoutError):\n    f.exception(timeout=0)
assert f._state == "FINISHED"
SECOND()
""",
    "done just too early": """
f = too_late(FIRST)
assert not f.done()
assert f._state == "FINISHED"
SECOND()
""",
    "wait just too early": """
f = too_late(FIRST)
assert not futures.wait([f], timeout=0).done
assert f._state == "FINISHED"
SECOND()
""",
    "cancelled just too late": """
f = too_late(FIRST, end=Future.cancel)
assert not f.cancelled()
assert f._state == "CANCELLED"
SECOND()
""",
    "cancelled already": """
f = Future()
f.cancel()
def first():
    FIRST()
    assert f.cancel()
after(first, lambda: (until(f.cancelled), SECOND()))
""",
    "shutdown without waiting": """
pool, done = ThreadPoolExecutor(1), signal()
pool.submit(lambda: (FIRST(), done.release()))
done.acquire()
pool.shutdown(wait=False)
SECOND()
""",
    "condition wait": """
changed = threading.Condition()
def first():
    FIRST()
    with changed:
        changed.notify_all()
def second():
    with changed:
        assert not changed.wait(timeout=0)
        assert not changed.wait_for(lambda: False, timeout=0.001)
    SECOND()
after(first, second)
""",
    "notify without the lock": """
changed = threading.Condition()
def first():
    FIRST()
    with pytest.raises(RuntimeError):
        changed.notify()
def second():
    with changed:
        changed.wait_for(lambda: True)
    SECOND()
after(first, second)
""",
}

# A condition has a lock of its own, which orders unlocked steps like any lock.
ONLY_SPLIT = {"condition wait", "notify without the lock"}


@pytest.mark.parametrize(
    ("body", "steps"),
    [
        pytest.param(body, steps, id=f"{name}-{steps}")
        for name, body in NOTHING_HANDED_OVER.items()
        for steps in STEPS
        if steps == "split" or name not in ONLY_SPLIT
    ],
)
def test_failed_call_hands_nothing_over(run: Run, body: str, steps: str) -> None:
    assert_reported(scenario(run, body, steps))


# Both threads update one counter. The class is in use, and orders something else.
def both(create: str, before: str, after_update: str = "pass") -> str:
    return f"""
{create}
def work():
    {before}
    c.hit()
    {after_update}
together(work, work)
"""


STILL_REPORTED = {
    # E03-REQ-09
    "future": both("f = Future()\nf.set_result(1)", "f.result()", "f.done()"),
    "future waited for": both(
        "f = Future()\nf.set_result(1)",
        "futures.wait([f])\n    list(futures.as_completed([f]))",
        "f.exception()",
    ),
    "future cancelled": both("f = Future()\nf.cancel()", "f.cancelled()", "f.cancel()"),
    "callbacks": both(
        "f = Future()\nf.set_result(1)",
        "f.add_done_callback(lambda _: None)",
        "f.add_done_callback(lambda _: None)",
    ),
    # Each task waits for the other one, so each has a worker of its own. Two tasks on
    # one worker count as ordered, which is not what is tested here.
    "executor": """
meet = threading.Barrier(2)
def task():
    meet.wait()
    c.hit()
with ThreadPoolExecutor(2) as pool:
    pool.submit(task)
    pool.submit(task)
""",
    "executor map": """
meet = threading.Barrier(2)
def task(_):
    meet.wait()
    c.hit()
with ThreadPoolExecutor(2) as pool:
    list(pool.map(task, [1, 2]))
""",
    "event": both("e = threading.Event()\ne.set()", "e.wait()\n    e.is_set()"),
    "event set by both": both("e = threading.Event()", "e.set()", "e.set()"),
    "condition": both(
        "changed = threading.Condition()\nwith changed:\n    changed.notify_all()",
        "with changed:\n        changed.wait_for(lambda: True)\n"
        "        changed.notify()",
    ),
    "semaphore": both("s = threading.Semaphore(0)\ns.release(2)", "s.acquire()"),
    "semaphore released by both": both(
        "s = threading.Semaphore(0)", "s.release()", "s.release()"
    ),
    "bounded semaphore": both(
        "s = threading.BoundedSemaphore(2)", "with s:\n        pass"
    ),
    "barrier": both("b = threading.Barrier(2)", "b.wait()"),
    "barrier with an action": both(
        "b = threading.Barrier(2, action=lambda: None)", "b.wait()"
    ),
    "simple queue": both("q = queue.SimpleQueue()", "q.put(1)", "q.put(1)"),
    # `put` had to wait for `get`, but a queue orders only the other way round.
    "full queue": """
q = queue.Queue(1)
q.put(0)
def first():
    until(lambda: q.not_full._waiters)
    FIRST()
    q.get()
def second():
    q.put(1)
    SECOND()
together(second, first)
""",
    # Both are finished, but the caller has been told of one only.
    "as_completed, the other future": """
a, b = Future(), Future()
# The pool locks them in this order, and lets go of them in the same one.
last = max(a, b, key=id)
meanwhile(last, lambda: (a.set_result(1), FIRST(), b.set_result(2)), "release")
for done in futures.as_completed([a, b]):
    assert done is a
    SECOND()
    break
""",
    # The task is taken from the pool's queue after a later one was put there, which
    # must not order it after what the caller did in between.
    "a later submission": """
gate = signal()
with ThreadPoolExecutor(1) as pool:
    pool.submit(gate.acquire)
    pool.submit(c.hit)
    c.hit()
    pool.submit(int)
    gate.release()
""",
    # The pool notes that a worker is idle. That is its own business.
    "idle worker": """
done = signal()
with ThreadPoolExecutor(2) as pool:
    pool.submit(lambda: (c.hit(), done.release()))
    done.acquire()
    time.sleep(0.02)
    pool.submit(int)
    c.hit()
""",
}


@pytest.mark.parametrize("body", STILL_REPORTED.values(), ids=STILL_REPORTED.keys())
def test_race_next_to_it_is_reported(run: Run, body: str) -> None:
    assert_reported(scenario(run, body))


# A thread that only looks into a queue under its lock is told what was put there, like
# one that takes everything out. frayed can't tell them apart, so this race is missed.
# It is reported if the thread looks before the `put`.
def test_a_race_behind_a_look_into_a_queue_is_missed(run: Run) -> None:
    body = """
q = queue.Queue()
def first():
    FIRST()
    q.put(1)
def second():
    with q.mutex:
        len(q.queue)
    SECOND()
after(first, second)
"""
    assert_quiet(scenario(run, body, "unlocked"))

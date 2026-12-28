"""Unlocked counters are reported, and correctly ordered ones are not."""

import pytest

from tests.conftest import Run

RUNS = 30

UPDATES = {
    "augmented": "self.n += 1",
    "plain": "self.n = self.n + 1",
    "local": "v = self.n\n        self.n = v + 1",
    "two locals": "v = self.n\n        w = v + 1\n        self.n = w",
    "branches": (
        "if self.n > 5:\n            v = self.n\n        else:\n"
        "            v = self.n + 1\n        self.n = v"
    ),
}


def counter(update: str, lock: str = "") -> str:
    body = update
    if lock:
        body = "with self.lock:\n            " + update.replace("\n", "\n    ")
    return f"""\
import threading

class Counter:
    def __init__(self):
        self.n = 0
        self.lock = threading.{lock or "Lock"}()

    def hit(self):
        {body}
"""


def repeated(body: str) -> str:
    return f"""
@pytest.mark.parametrize("run", range({RUNS}))
def test_counter(run):
    c = app.Counter()
    {body}
"""


@pytest.mark.parametrize("update", UPDATES.values(), ids=UPDATES.keys())
def test_unlocked_update_is_reported(run: Run, update: str) -> None:
    result = run(counter(update), repeated("together(c.hit, c.hit)"))
    result.assert_outcomes(failed=RUNS)
    result.stdout.fnmatch_lines(["*1 race(s) found, 1 module(s) analysed"])


def test_update_is_reported_when_threads_never_overlap(run: Run) -> None:
    test = repeated("together(c.hit, c.hit, pause=0.01)")
    run(counter("self.n += 1"), test).assert_outcomes(failed=RUNS)


@pytest.mark.parametrize("lock", ["Lock", "RLock"])
@pytest.mark.parametrize("update", UPDATES.values(), ids=UPDATES.keys())
def test_locked_update_is_quiet(run: Run, update: str, lock: str) -> None:
    result = run(counter(update, lock), repeated("together(c.hit, c.hit)"))
    result.assert_outcomes(passed=RUNS)
    result.stdout.fnmatch_lines(["*0 race(s) found, 1 module(s) analysed"])


def test_different_locks_do_not_help(run: Run) -> None:
    app = """
    import threading

    class Counter:
        def __init__(self):
            self.n = 0
        def hit(self):
            with threading.Lock():
                self.n += 1
    """
    run(app, repeated("together(c.hit, c.hit)")).assert_outcomes(failed=RUNS)


def test_plain_write_can_interrupt_an_update(run: Run) -> None:
    app = """
    class Counter:
        def __init__(self):
            self.n = 0
        def hit(self):
            self.n += 1
        def reset(self):
            self.n = 0
    """
    result = run(app, repeated("together(c.hit, c.reset)"))
    result.assert_outcomes(failed=RUNS)
    result.stdout.fnmatch_lines(
        ["*app.py:5 in Counter.hit", "*app.py:7 in Counter.reset"]
    )


def test_plain_writes_alone_are_quiet(run: Run) -> None:
    app = """
    class Counter:
        def __init__(self):
            self.n = 0
        def reset(self):
            self.n = 0
    """
    run(app, repeated("together(c.reset, c.reset)")).assert_outcomes(passed=RUNS)


ORDERED = {
    "join": "together(c.hit)\n    together(c.hit)\n    c.hit()",
    "queue": """
    import queue
    q = queue.Queue()
    def first():
        c.hit()
        q.put(c)
    def second():
        q.get().hit()
    together(first, second)""",
    "queue join": """
    import queue
    q = queue.Queue()
    q.put(1)
    def work():
        q.get()
        c.hit()
        q.task_done()
    t = threading.Thread(target=work)
    t.start()
    q.join()
    c.hit()
    t.join()""",
    "locked list": """
    lock, shared = threading.Lock(), []
    def first():
        c.hit()
        with lock:
            shared.append(c)
    def second():
        while True:
            with lock:
                if shared:
                    break
        shared[0].hit()
    together(first, second)""",
    "condition with its own lock": """
    condition, ready = threading.Condition(), []
    def first():
        with condition:
            c.hit()
            ready.append(1)
            condition.notify()
    def second():
        with condition:
            condition.wait_for(lambda: ready)
            c.hit()
    together(second, first)""",
    "condition on a user lock": """
    condition, ready = threading.Condition(threading.RLock()), []
    def first():
        with condition:
            c.hit()
            ready.append(1)
            condition.notify()
    def second():
        with condition:
            condition.wait_for(lambda: ready)
            c.hit()
    together(second, first)""",
}


@pytest.mark.parametrize("body", ORDERED.values(), ids=ORDERED.keys())
def test_ordered_updates_are_quiet(run: Run, body: str) -> None:
    result = run(counter("self.n += 1"), repeated(body.strip()))
    result.assert_outcomes(passed=RUNS)


def test_using_the_same_queue_does_not_order_threads(run: Run) -> None:
    body = """
    import queue
    q = queue.Queue()
    def work():
        q.put(1)
        c.hit()
        q.put(1)
    together(work, work, pause=0.005)"""
    result = run(counter("self.n += 1"), repeated(body.strip()))
    result.assert_outcomes(failed=RUNS)


def test_using_the_same_future_or_event_does_not_order_threads(run: Run) -> None:
    body = """
    from concurrent.futures import Future
    future, event = Future(), threading.Event()
    def work():
        future.done()
        event.set()
        c.hit()
        future.done()
        event.set()
    together(work, work, pause=0.005)"""
    result = run(counter("self.n += 1"), repeated(body.strip()))
    result.assert_outcomes(failed=RUNS)


NOT_SHARED = {
    "thread-local": (
        "import threading\nclass Counter(threading.local):\n    n = 0\n"
        "    def hit(self):\n        self.n += 1\n"
    ),
    "property over a thread-local": (
        "import threading\nclass Counter:\n"
        "    def __init__(self):\n        self.local = threading.local()\n"
        "    @property\n    def n(self):\n"
        "        return getattr(self.local, 'n', 0)\n"
        "    @n.setter\n    def n(self, value):\n        self.local.n = value\n"
        "    def hit(self):\n        self.n += 1\n"
    ),
    "proxy": (
        "import threading\nlocal = threading.local()\nclass Counter:\n"
        "    def __getattr__(self, name):\n        return getattr(local, name, 0)\n"
        "    def __setattr__(self, name, value):\n        setattr(local, name, value)\n"
        "    def hit(self):\n        self.n += 1\n"
    ),
    "skipped read": (
        # The second call writes without reading, so nothing depends on the old read.
        "class Counter:\n    n = 0\n"
        "    def hit(self):\n        self.set(True)\n        self.set(False)\n"
        "    def set(self, read):\n        if read:\n            v = self.n\n"
        "        else:\n            v = 0\n        self.n = v\n"
    ),
}


@pytest.mark.parametrize("app", NOT_SHARED.values(), ids=NOT_SHARED.keys())
def test_what_only_looks_like_a_shared_update_is_quiet(run: Run, app: str) -> None:
    run(app, repeated("together(c.hit, c.hit)")).assert_outcomes(passed=RUNS)


def test_new_objects_at_old_addresses_are_quiet(run: Run) -> None:
    app = """
    class Counter:
        __slots__ = ("n", "__weakref__")
        def __init__(self):
            self.n = 0
        def hit(self):
            self.n += 1
    """
    body = """
    def work():
        for _ in range(500):
            app.Counter().hit()
    together(work, work, work)"""
    run(app, repeated(body.strip())).assert_outcomes(passed=RUNS)

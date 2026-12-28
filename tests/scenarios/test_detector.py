"""Correct programs finish under frayed, and are not reported."""

from collections.abc import Callable
from textwrap import dedent

import pytest

from tests.conftest import THREADS

RUNS = 30

type Run = Callable[[str, str], pytest.RunResult]


@pytest.fixture
def run_in_time(pytester: pytest.Pytester) -> Run:
    """Like `run`, but kills the process if it hangs."""

    def run(app: str, test: str) -> pytest.RunResult:
        files = {
            "app": dedent(app),
            "test_app": f"import app, pytest\n{THREADS}\n{dedent(test)}",
        }
        pytester.makepyfile(**files)
        flags = ["--frayed", "-p", "no:xdist"]
        return pytester.runpytest_subprocess(*flags, timeout=60)

    return run


def test_finalizer_needs_a_lock_that_is_held_while_frayed_cleans_up(
    run_in_time: Run,
) -> None:
    app = """
    import threading
    class Pool:
        def __init__(self):
            self.lock = threading.Lock()
            self.open = 0
    class Conn:
        def __init__(self, pool):
            self.pool = pool
        def __del__(self):
            with self.pool.lock:
                self.pool.open -= 1
    def request(pool, key):
        cache = {}
        if key not in cache:
            cache[key] = Conn(pool)
        del cache
        with pool.lock:
            seen = {}
            if key not in seen:
                seen[key] = 1
    """
    test = """
    def test_requests():
        pool = app.Pool()
        for _ in range(2000):
            app.request(pool, "k")
    """
    run_in_time(app, test).assert_outcomes(passed=1)


def test_finalizer_of_a_collection_takes_a_lock_that_is_in_use(
    run_in_time: Run,
) -> None:
    app = """
    import threading
    class Pool:
        def __init__(self):
            self.lock = threading.Lock()
            self.used = 0
            self.made = 0
    class Connection:
        def __init__(self, pool):
            self.pool = pool
            self.me = self  # a cycle, so the garbage collector frees it
        def __del__(self):
            with self.pool.lock:
                self.pool.used -= 1
    def churn(pool):
        for _ in range(60000):
            Connection(pool)
            pool.made += 1
    def use(pool):
        for _ in range(60000):
            with pool.lock:
                pool.used += 1
    """
    test = """
    def test_pool():
        pool = app.Pool()
        together(lambda: app.churn(pool), lambda: app.use(pool))
    """
    run_in_time(app, test).assert_outcomes(passed=1)


def test_finalizer_needs_a_lock_that_is_held_by_a_thread_that_waits(
    run_in_time: Run,
) -> None:
    app = """
    import threading
    class Pool:
        def __init__(self):
            self.lock = threading.Lock()
            self.used = 0
    class Connection:
        def __init__(self, pool):
            self.pool = pool
        def __del__(self):
            with self.pool.lock:
                self.pool.used -= 1
    def fill(pool, rounds):
        for _ in range(rounds):  # every dict dies while nobody holds the lock
            info = {"conn": Connection(pool), "n": 0}
            info["n"] += 1
    def work(go, rounds):  # never touches the pool or its lock
        go.wait()
        for _ in range(rounds):
            mine = {"n": 0}
            mine["n"] += 1
    """
    test = """
    def test_pool():
        pool, go = app.Pool(), threading.Event()
        worker = threading.Thread(target=app.work, args=(go, 20000))
        worker.start()
        app.fill(pool, 3000)
        with pool.lock:
            go.set()
            worker.join()
    """
    run_in_time(app, test).assert_outcomes(passed=1)


def test_timeout_in_the_middle_of_tracked_code_does_not_hang(run_in_time: Run) -> None:
    # What pytest-timeout does with its signal method.
    app = """
    class Counter:
        def __init__(self):
            self.n = 0
        def spin(self):
            while True:
                self.n += 1
        def hit(self):
            self.n += 1
    """
    test = """
    import signal

    class Stop(BaseException):
        pass

    def stop(*_):
        raise Stop

    idle = threading.Event()

    @pytest.fixture(autouse=True, scope="session")
    def another_thread():
        thread = threading.Thread(target=idle.wait, daemon=True)
        thread.start()
        yield
        idle.set()

    @pytest.mark.skipif(not hasattr(signal, "setitimer"), reason="needs SIGALRM")
    @pytest.mark.parametrize("run", range(100))
    def test_interrupted(run):
        signal.signal(signal.SIGALRM, stop)
        counter = app.Counter()
        signal.setitimer(signal.ITIMER_REAL, 0.002 + run % 20 / 10000)
        with pytest.raises(Stop):
            counter.spin()
        counter.hit()
    """
    result = run_in_time(app, test)
    result.assert_outcomes(passed=100)

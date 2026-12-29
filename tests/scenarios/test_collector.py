"""Finalizers that take a lock, and what frayed does to the collector for them."""

import os
from textwrap import dedent, indent

import pytest

from tests.conftest import THREADS, Run

POOL = """
import gc, threading, weakref

class Pool:
    def __init__(self):
        self.lock, self.back, self.out = threading.Lock(), 0, 0

    def give_back(self, n):
        with self.lock:
            self.back = n

    def work(self, rounds):
        for n in range(rounds):
            make(self, n)
            with self.lock:
                self.out += 1
"""

# Each makes garbage whose finalizer takes the lock of the pool, in its own way.
FINALIZERS = {
    "del": """
        class Item:
            def __init__(self, pool, n):
                self.pool, self.n, self.me = pool, n, self  # a cycle
            def __del__(self):
                self.pool.give_back(self.n)
        def make(pool, n):
            Item(pool, n)
    """,
    "finalize": """
        class Item:
            def __init__(self):
                self.me = self
        def make(pool, n):
            weakref.finalize(Item(), pool.give_back, n)
    """,
    "weak reference callback": """
        refs = set()
        class Item:
            def __init__(self):
                self.me = self
        def make(pool, n):
            def gone(ref):
                refs.discard(ref)
                pool.give_back(n)
            refs.add(weakref.ref(Item(), gone))
    """,
    "generator": """
        def borrowed(pool, n):
            try:
                yield
            finally:
                pool.give_back(n)
        class Item:
            def __init__(self, pool, n):
                self.me, self.gen = self, borrowed(pool, n)
                next(self.gen)
        def make(pool, n):
            Item(pool, n)
    """,
}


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


@pytest.mark.parametrize("kind", FINALIZERS)
def test_a_collection_does_not_run_a_finalizer_under_the_lock_that_it_needs(
    run_in_time: Run, kind: str
) -> None:
    test = """
    @pytest.mark.parametrize("run", range(40))
    def test_pool(run):
        pool = app.Pool()
        together(*[lambda: pool.work(200)] * 3)
    """
    run_in_time(POOL + dedent(FINALIZERS[kind]), test).assert_outcomes(passed=40)


# Makes more garbage than opens the valve, but less than starts a collection while a
# lock is taken, and then lets go of another lock. `held` tells each collection that
# starts whether the lock in question is taken by then.
UNDER_A_LOCK = """
import gc, threading
from frayed import collector

held, collections = [False], []

class Node:
    def __init__(self):
        self.me = self

def seen(phase, info):
    if phase == "start":
        collections.append(held[0])

def work():
    held[0] = True
    for _ in range(collector._valve * 5 // 4):
        Node()
    with threading.Lock():
        pass
    held[0] = False

def run(take):
    gc.collect()  # nothing has piled up yet
    gc.callbacks.append(seen)
    take()
    gc.callbacks.remove(seen)
    with threading.Lock():  # now the valve has to open
        for _ in range(collector._valve * 5 // 4):
            Node()
    return collections
"""

# How the lock comes to be taken
TAKEN = {
    "another lock": """
        with threading.Lock():
            work()
    """,
    "an RLock after an inner release": """
        lock = threading.RLock()
        with lock:
            with lock:
                pass
            work()
    """,
    "a Lock after Condition.wait": """
        condition = threading.Condition(threading.Lock())
        with condition:
            condition.wait(0.001)
            work()
    """,
    "an RLock after Condition.wait": """
        condition = threading.Condition()
        with condition:
            condition.wait(0.001)
            work()
    """,
}


@pytest.mark.parametrize("how", TAKEN)
def test_the_valve_stays_shut_while_the_thread_has_a_lock(run: Run, how: str) -> None:
    app = f"{UNDER_A_LOCK}\ndef take():{indent(dedent(TAKEN[how]), '    ')}"
    test = """
    def test_take():
        collections = app.run(app.take)
        assert collections and not any(collections)
    """
    run(app, test).assert_outcomes(passed=1)


def test_a_replaced_value_is_finalized_in_the_write(run: Run) -> None:
    app = """
    class Child:
        def __init__(self, log):
            self.log = log
        def __del__(self):
            self.log.append("finalized")

    class Parent:
        def __init__(self, log):
            self.lock = threading.Lock()
            self.child = Child(log)

        def replace(self, log):
            with self.lock:
                self.child = None
                log.append("written")
    """
    test = """
    def test_replace():
        log = []
        app.Parent(log).replace(log)
        assert log == ["finalized", "written"]
    """
    run("import threading\n" + dedent(app), test).assert_outcomes(passed=1)


def test_the_collector_runs_outside_locks_where_it_can(run: Run) -> None:
    app = """
    import gc, threading

    lock = threading.Lock()

    class Node:
        def __init__(self):
            self.me = self

    def work():
        under_the_lock = []

        def seen(phase, info):
            if phase == "start":
                under_the_lock.append(lock.locked())

        gc.callbacks.append(seen)
        for _ in range(20_000):
            with lock:
                for _ in range(5):
                    Node()
        gc.callbacks.remove(seen)
        return under_the_lock
    """
    test = """
    def test_work():
        under_the_lock = app.work()
        assert under_the_lock and not any(under_the_lock)
    """
    run(app, test).assert_outcomes(passed=1)


@pytest.mark.parametrize("make", ["queue.PriorityQueue()", "app.Latest()"])
def test_the_collector_runs_outside_the_lock_of_a_queue(run: Run, make: str) -> None:
    """A queue that runs code of the program under its lock counts like any lock. It
    lets go of it in `queue` itself, and the valve has to open there too.
    """
    app = """
    import gc, queue

    class Latest(queue.Queue):
        def _put(self, item):
            self.last = item
            self.queue.append(item)

    class Node:
        def __init__(self):
            self.me = self

    def work(jobs):
        under_the_lock = []

        def seen(phase, info):
            if phase == "start":
                under_the_lock.append(jobs.mutex.locked())

        gc.callbacks.append(seen)
        for n in range(20_000):
            for _ in range(5):
                Node()
            jobs.put((0, n))
            jobs.get()
        gc.callbacks.remove(seen)
        return under_the_lock
    """
    test = f"""
    import queue

    def test_work():
        under_the_lock = app.work({make})
        assert under_the_lock and not any(under_the_lock)
    """
    run(app, test).assert_outcomes(passed=1)


def test_the_lock_of_a_plain_queue_does_not_stop_the_collector(run: Run) -> None:
    app = """
    import queue
    from frayed import collector

    def use():
        jobs, seen = queue.Queue(), []
        for n in range(100):
            jobs.put(n)
            jobs.get()
            jobs.qsize()
        seen.append(collector._get_threshold()[0])  # the one that is in force
        with jobs.all_tasks_done:  # here the program takes the lock itself
            seen.append(collector._get_threshold()[0])
        return seen
    """
    test = """
    def test_use():
        alone, taken = app.use()
        assert alone == 2000 < taken
    """
    run(app, test).assert_outcomes(passed=1)


def test_a_due_collection_waits_while_the_program_holds_a_plain_queue(
    run_in_time: Run,
) -> None:
    """What frayed records for such a `with` takes memory under the queue's lock, which
    a finalizer that puts needs.
    """
    app = """
    import gc, sysconfig
    from frayed import collector

    class Job:
        def __init__(self, jobs):
            self.jobs, self.me = jobs, self  # a cycle
        def __del__(self):
            self.jobs.put(1)

    def use(jobs):
        with jobs.all_tasks_done:  # raises the threshold
            pass
        for short in range(1, 30):
            # Without the GIL, allocations are counted in batches.
            if sysconfig.get_config_var("Py_GIL_DISABLED"):
                short = 600
            Job(jobs)
            kept = []
            while gc.get_count()[0] < collector._raised - short:
                kept.append([])
            with jobs.all_tasks_done:
                pass
    """
    test = """
    import gc, queue

    def test_use():
        jobs = queue.Queue()
        app.use(jobs)  # would hang, if one were finalized under the lock
        gc.collect()
        assert jobs.qsize() == 29
    """
    run_in_time(app, test).assert_outcomes(passed=1)


def test_a_thread_that_only_gets_has_no_memory_taken_under_the_queue_lock(
    run_in_time: Run,
) -> None:
    """`get` notifies under the lock of the queue, and frayed's stand-in for `notify`
    runs there. A thread of `_thread` has not been through it before.
    """
    app = """
    import _thread, gc, sysconfig
    from frayed import collector

    class Job:
        def __init__(self, jobs):
            self.jobs, self.me = jobs, self  # a cycle
        def __del__(self):
            self.jobs.put(1)

    def take(jobs, short, done):
        # Without the GIL, allocations are counted in batches.
        if sysconfig.get_config_var("Py_GIL_DISABLED"):
            short = 600
        Job(jobs)
        kept = []
        while gc.get_count()[0] < collector._raised - short:
            kept.append([])
        jobs.get()
        done.release()

    def use(jobs):
        with jobs.all_tasks_done:  # raises the threshold
            pass
        for short in range(1, 8):
            jobs.put(0)
            done = _thread.allocate_lock()
            done.acquire()
            _thread.start_new_thread(take, (jobs, short, done))
            assert done.acquire(timeout=20), short
    """
    test = """
    import queue

    def test_use():
        app.use(queue.Queue())
    """
    run_in_time(app, test).assert_outcomes(passed=1)


def test_a_lock_that_is_held_all_along_does_not_stop_the_collector(run: Run) -> None:
    app = """
    import threading, weakref

    class Node:
        def __init__(self):
            self.me = self

    def work():
        with threading.Lock():
            first = weakref.ref(Node())
            for _ in range(100_000):
                Node()
            return first()
    """
    test = """
    def test_work():
        assert app.work() is None
    """
    run(app, test).assert_outcomes(passed=1)


def test_a_large_heap_makes_the_collections_rarer(run: Run) -> None:
    app = """
    import gc, sysconfig, threading

    LIVE = [[i] for i in range(300_000)]

    class Node:
        def __init__(self):
            self.me = self

    def work():
        lock, collections = threading.Lock(), []

        def seen(phase, info):
            if phase == "start":
                collections.append(1)

        gc.callbacks.append(seen)
        for _ in range(20_000):
            with lock:
                for _ in range(20):
                    Node()
        gc.callbacks.remove(seen)
        return len(collections)
    """
    test = """
    def test_work():
        # With the GIL, a collection looks at young objects, however large the heap is.
        if app.sysconfig.get_config_var("Py_GIL_DISABLED"):
            assert app.work() < 8  # 400,000 objects; 20 at every 20,000
    """
    run(app, test).assert_outcomes(passed=1)


def test_the_program_sees_its_own_thresholds(run: Run) -> None:
    app = """
    import gc, threading

    lock = threading.Lock()

    def look():
        before = gc.get_threshold()
        with lock:
            under = gc.get_threshold()
            gc.set_threshold(700, 5, 5)
            changed = gc.get_threshold()[0]
        after = gc.get_threshold()[0]
        gc.set_threshold(*before)
        return before == under, changed, after, gc.get_threshold() == before
    """
    test = """
    def test_look():
        assert app.look() == (True, 700, 700, True)
    """
    run(app, test).assert_outcomes(passed=1)


def test_the_threshold_goes_back_as_a_test_ends(run: Run) -> None:
    app = """
    import threading
    from frayed import collector

    def threshold():
        return collector._get_threshold()[0]  # the one that is in force

    def lock():
        before = threshold()
        with threading.Lock():
            return before, threshold()
    """
    test = """
    def test_lock():
        before, under = app.lock()
        assert under > 10 * before

    def test_after():
        assert app.threshold() == 2000
    """
    run(app, test).assert_outcomes(passed=2)


@pytest.mark.skipif(not hasattr(os, "fork"), reason="no fork")
def test_a_forked_child_has_the_usual_threshold(run_in_time: Run) -> None:
    app = """
    import os, threading
    from frayed import collector

    def fork():
        with threading.Lock():
            child = os.fork()
            if not child:
                os._exit(0 if collector._get_threshold()[0] == 2000 else 1)
        return os.waitstatus_to_exitcode(os.waitpid(child, 0)[1])
    """
    test = """
    def test_fork():
        assert app.fork() == 0
    """
    run_in_time(app, test).assert_outcomes(passed=1)


def test_the_child_of_a_fork_stays_clear_of_what_threads_of_the_parent_wrote_to(
    run_in_time: Run,
) -> None:
    """A thread that the child didn't inherit can have held the lock of a table that
    many threads write to, which the child would then wait for at once and for good.
    """
    app = """
    import os, threading, _thread, warnings
    from frayed import collector

    def fork():
        taken = collector._taken
        with warnings.catch_warnings(action="ignore"):
            pid = os.fork()
        if pid == 0:
            # `threading` takes this one before frayed is told of the fork.
            untracked = type(threading._active_limbo_lock) is _thread.RLock
            os._exit(0 if untracked and collector._taken is not taken else 1)
        return os.waitpid(pid, 0)[1]
    """
    test = """
    def test_fork():
        assert app.fork() == 0
    """
    run_in_time(app, test).assert_outcomes(passed=1)


@pytest.mark.parametrize("held_by", ["a background thread", "a fixture"])
def test_a_test_end_frees_nothing_while_a_lock_is_taken(
    run_in_time: Run, held_by: str
) -> None:
    app = """
    import threading

    class Pool:
        def __init__(self):
            self.lock, self.open = threading.Lock(), 0

    class Connection:
        def __init__(self, pool):
            self.pool = pool
            with pool.lock:
                pool.open += 1

        def __del__(self):
            with self.pool.lock:
                self.pool.open -= 1

    def handle(pool, request):
        if "connection" not in request:
            request["connection"] = Connection(pool)

    class Maintenance:
        \"\"\"Nobody may open a connection until `stop`.\"\"\"

        def __init__(self, pool):
            self.pool, self.end, self.on = pool, threading.Event(), threading.Event()
            self.thread = threading.Thread(target=self._run, daemon=True)
            self.thread.start()
            self.on.wait()

        def _run(self):
            with self.pool.lock:
                self.on.set()
                self.end.wait()

        def stop(self):
            self.end.set()
            self.thread.join()
    """
    holder = {
        # Another thread holds the lock as the test ends.
        "a background thread": "m = app.Maintenance(pool)\n    yield\n    m.stop()",
        # The thread that ends the test holds it.
        "a fixture": "pool.lock.acquire()\n    yield\n    pool.lock.release()",
    }[held_by]
    test = f"""
pool = app.Pool()

@pytest.fixture(scope="module")
def holding():
    {holder}

def test_request_then_maintenance(request):
    app.handle(pool, {{}})
    request.getfixturevalue("holding")

def test_still_held(holding):
    assert pool.lock.locked()
"""
    run_in_time(app, test).assert_outcomes(passed=2)


def test_a_thread_lets_go_of_what_it_kept_alive_itself(run_in_time: Run) -> None:
    """Free-threaded CPython hands a container that another thread drops back to the
    thread that made it, which can then finalize it just after it has taken a lock.
    """
    app = """
    import threading

    class Pool:
        def __init__(self):
            self.lock, self.used = threading.Lock(), 0

    class Connection:
        def __init__(self, pool):
            self.pool = pool

        def __del__(self):
            with self.pool.lock:
                self.pool.used -= 1

    def background(pool, stop):
        while not stop.is_set():
            for _ in range(20):
                info = {"connection": Connection(pool), "n": 0}
                info["n"] += 1
                del info
            for _ in range(200):
                with pool.lock:
                    pool.used += 1
    """
    test = """
    @pytest.fixture(scope="module", autouse=True)
    def worker():
        pool, stop = app.Pool(), threading.Event()
        thread = threading.Thread(target=app.background, args=(pool, stop), daemon=True)
        thread.start()
        yield
        stop.set()
        thread.join(20)
        assert not thread.is_alive()

    @pytest.mark.parametrize("run", range(100))
    def test_something_else(run):
        time.sleep(0.002)
    """
    run_in_time(app, test).assert_outcomes(passed=100)


# Each drops a dict, closure or slotted object that holds something with a finalizer,
# or has one itself.
DROPPED = {
    "dict": """
        info = {"item": Item()}
        if "n" not in info:
            info["n"] = i
    """,
    "variable of a closure": """
        item = Item()
        def replace():
            nonlocal item
            if item is not None:
                item = item
        replace()
    """,
    "slotted": """
        item = Item()
        item.n = i
        item.n += 1
    """,
    "set with a weak reference callback": """
        tags = {i}
        weakref.finalize(tags, finalized.append, 1)
        info = {"tags": tags}
        if "n" not in info:
            info["n"] = i
    """,
    "frozenset with a weak reference callback": """
        tags = frozenset({i})
        weakref.finalize(tags, finalized.append, 1)
        info = {"tags": (tags,)}
        if "n" not in info:
            info["n"] = i
    """,
    "enum member that _missing_ made": """
        code = Code(i + 1)
        info = {"code": code, "again": code}  # which looks as if something held it
        if "n" not in info:
            info["n"] = i
    """,
    "enum member made past its class": """
        info = {"color": object.__new__(Color)}
        if "n" not in info:
            info["n"] = i
    """,
    "class that compares in its own way": """
        row = Row()
        row.n = i
        info = {"row": row}
        if "n" not in info:
            info["n"] = i
    """,
}
ITEMS = """
import enum, gc, sys, sysconfig, threading, time, weakref
from concurrent.futures import ThreadPoolExecutor, thread

POOL = ThreadPoolExecutor(1)
LOCK = threading.Lock()
FREE_THREADED = bool(sysconfig.get_config_var("Py_GIL_DISABLED"))
finalized = []

class Item:
    __slots__ = ("n",)
    def __del__(self):
        finalized.append(1)

class Code(enum.Enum):
    OK = 0

    @classmethod
    def _missing_(cls, value):
        member = object.__new__(cls)
        member._name_, member._value_ = None, value
        return member

    def __del__(self):
        finalized.append(1)

class Color(enum.Enum):
    RED = 1

    def __del__(self):
        finalized.append(1)

class ByName(type):
    def __eq__(cls, other):  # also leaves the class without a hash
        return True

class Row(metaclass=ByName):
    __slots__ = ("n",)

    def __del__(self):
        finalized.append(1)

def handle(i):
    {dropping}

def drop(n):
    for i in range(n):
        handle(i)

def wait_for(box):
    end = time.monotonic() + 10
    while not box and time.monotonic() < end:
        time.sleep(0.001)
    return box

def hold_a_task():
    '''Give the pool's thread its next task, and keep it from starting that until the
    returned function is called, which returns how many were finalized as it started.

    So the thread is known to wait here, also as a test ends. And it starts the task
    only when `submit` has let go of the pool's lock, under which nothing old goes,
    rightly so.
    '''
    run, waits, go, seen = thread._WorkItem.run, [], [], []

    def late(*args):
        waits.append(True)
        wait_for(go)
        run(*args)

    thread._WorkItem.run = late
    POOL.submit(lambda: seen.append(len(finalized)))
    assert wait_for(waits)
    thread._WorkItem.run = run

    def start():
        go.append(True)
        return wait_for(seen)[0]

    return start
"""


def items(kind: str) -> str:
    return ITEMS.format(dropping=indent(dedent(DROPPED[kind]), "    ").strip())


@pytest.mark.parametrize("kind", DROPPED)
def test_what_can_run_code_as_it_is_freed_waits_for_the_end_of_its_test(
    run_in_time: Run, kind: str
) -> None:
    test = """
    def test_drop():
        app.drop(300)
        assert app.finalized == []

    def test_next():
        assert len(app.finalized) == 300
    """
    run_in_time(items(kind), test).assert_outcomes(passed=2)


def test_above_the_limit_new_objects_are_not_kept_until_the_test_ends(
    run_in_time: Run,
) -> None:
    test = """
    def test_drop():
        app.drop(900)
        # The program frees these itself. Those that frayed keeps stay.
        assert 0 < len(app.finalized) <= 400

    def test_next():
        assert len(app.finalized) == 900
        app.drop(300)
        assert len(app.finalized) == 900  # the limit was for the first test

    def test_last():
        assert len(app.finalized) == 1_200
    """
    result = run_in_time(items("dict"), test)
    result.assert_outcomes(passed=3)
    result.stdout.fnmatch_lines(["Some dicts, lists and the like were not tracked*"])


def test_the_end_of_a_test_finalizes_what_an_idle_thread_dropped(
    run_in_time: Run,
) -> None:
    """Without the GIL, only that thread can, and does as it starts its next task."""
    test = """
    def test_first():
        app.POOL.submit(app.handle, 0).result()
        app.start = app.hold_a_task()

    def test_next():
        assert app.finalized == ([] if app.FREE_THREADED else [1])
        assert app.start() == 1  # before the task
    """
    run_in_time(items("dict"), test).assert_outcomes(passed=2)


def test_a_lock_that_was_taken_since_the_last_test_ended_holds_up_old_things(
    run_in_time: Run,
) -> None:
    test = """
    def test_first():
        app.POOL.submit(app.handle, 0).result()
        app.start = app.hold_a_task()

    def test_next():
        with app.LOCK:
            seen = app.start()
        assert seen == (0 if app.FREE_THREADED else 1)
        assert app.hold_a_task()() == 1
    """
    run_in_time(items("dict"), test).assert_outcomes(passed=2)


def test_a_lock_that_is_held_all_along_does_not_hold_up_old_things(
    run_in_time: Run,
) -> None:
    """Such as one that a service holds as long as it runs."""
    test = """
    @pytest.fixture(scope="module")
    def service():
        with app.LOCK:
            yield

    def test_start(service):
        pass

    def test_drop(service):
        app.POOL.submit(app.handle, 0).result()
        app.start = app.hold_a_task()

    def test_next(service):
        assert app.start() == 1
    """
    run_in_time(items("dict"), test).assert_outcomes(passed=3)


def test_a_held_rlock_that_is_taken_again_does_not_hold_up_what_a_test_dropped(
    run_in_time: Run,
) -> None:
    app = f"{items('dict')}\nSERVICE = threading.RLock()\n"
    test = """
    @pytest.fixture(scope="module")
    def service():
        with app.SERVICE:
            yield

    def test_start(service):
        pass

    def test_drop(service):
        with app.SERVICE:
            app.handle(0)

    def test_next(service):
        assert app.finalized == [1]
    """
    run_in_time(app, test).assert_outcomes(passed=3)


# A plugin that runs one test at a time: it holds a lock of its own around each of them.
ONE_AT_A_TIME = """
import pytest, threading

lock = threading.Lock()

@pytest.hookimpl(wrapper=True)
def pytest_runtest_protocol(item):
    with lock:
        return (yield)
"""


def test_a_plugins_own_lock_around_each_test_is_not_one_that_the_test_leaves_taken(
    pytester: pytest.Pytester, run_in_time: Run
) -> None:
    pytester.makeconftest(ONE_AT_A_TIME)
    test = """
    def test_drop():
        app.drop(3)

    def test_next():
        assert len(app.finalized) == 3
    """
    run_in_time(items("dict"), test).assert_outcomes(passed=2)


def test_a_fixtures_lock_holds_up_what_the_test_that_takes_it_drops(
    pytester: pytest.Pytester, run_in_time: Run
) -> None:
    """Also one that is taken as the test is set up, unlike one that is taken before."""
    pytester.makeconftest(ONE_AT_A_TIME)
    test = """
    @pytest.fixture(scope="module")
    def service():
        with app.LOCK:
            yield

    def test_drop(service):
        app.drop(3)

    def test_next(service):
        assert app.finalized == []
    """
    run_in_time(items("dict"), test).assert_outcomes(passed=2)


def test_a_lock_that_another_thread_takes_as_a_test_begins_holds_up_what_it_drops(
    pytester: pytest.Pytester, run_in_time: Run
) -> None:
    pytester.makeconftest("""
    import pytest, threading

    taken, done = threading.Event(), threading.Event()

    def work():
        import app
        with app.LOCK:
            taken.set()
            done.wait(10)

    worker = threading.Thread(target=work)

    @pytest.hookimpl(wrapper=True)
    def pytest_runtest_protocol(item):
        if item.name == "test_drop":  # before the test is set up
            worker.start()
            taken.wait(10)
        return (yield)
    """)
    test = """
    import conftest

    def test_drop():
        app.drop(3)

    def test_next():
        assert app.finalized == []  # a finalizer could need that lock
        conftest.done.set()
        conftest.worker.join()

    def test_last():
        assert len(app.finalized) == 3
    """
    run_in_time(items("dict"), test).assert_outcomes(passed=3)


# A thread that lives from test to test. To hand it a job takes only locks.
WORKER = """
import queue, sysconfig, threading

FREE_THREADED = bool(sysconfig.get_config_var("Py_GIL_DISABLED"))
finalized = []
semaphore, bounded = threading.Semaphore(1), threading.BoundedSemaphore(1)
jobs, mail = queue.Queue(), queue.SimpleQueue()
lock = threading.Lock()

class Item:
    __slots__ = ()

    def __del__(self):
        finalized.append(1)

def keep():
    info = {"item": Item()}
    if "n" not in info:
        info["n"] = 0

def release_a_semaphore():
    semaphore.acquire()
    semaphore.release()

def release_a_bounded_semaphore():
    bounded.acquire()
    bounded.release()

def put_into_a_queue():
    jobs.put(2)

def take_from_a_queue():
    jobs.get()

def take_from_a_simple_queue():
    mail.get()

def take_from_a_simple_queue_at_once():
    mail.get_nowait()

def put_into_a_simple_queue():
    mail.put(2)

def put_into_a_simple_queue_at_once():
    mail.put_nowait(2)

def release_a_lock():
    with lock:
        pass

class Worker(threading.Thread):
    def __init__(self):
        super().__init__(daemon=True)
        self.job = None
        self.ready, self.done = threading.Event(), threading.Event()
        self.start()

    def run(self):
        while True:
            self.ready.wait()
            self.ready.clear()
            self.job()
            self.done.set()

    def do(self, job):
        self.job = job
        self.done.clear()
        self.ready.set()
        assert self.done.wait(10)
"""

# What the thread does in a later test, and whether what it kept for an earlier one goes
# then. A finalizer may put into a `SimpleQueue`, so that must not run another. A lock
# may just have guarded the taking of something.
GIVING_BACK = {
    "release_a_semaphore": True,
    "release_a_bounded_semaphore": True,
    "put_into_a_queue": True,
    "take_from_a_queue": True,
    "take_from_a_simple_queue": True,
    "take_from_a_simple_queue_at_once": True,
    "put_into_a_simple_queue": False,
    "put_into_a_simple_queue_at_once": False,
    "release_a_lock": False,
}


@pytest.mark.parametrize("job", GIVING_BACK)
def test_what_a_thread_kept_for_an_ended_test_goes_as_it_gives_something_back(
    run_in_time: Run, job: str
) -> None:
    """Only without the GIL does it wait for that thread."""
    test = f"""
    @pytest.fixture(scope="module")
    def worker():
        return app.Worker()

    def test_first(worker):
        worker.do(app.keep)

    def test_next(worker):
        app.jobs.put(1)
        app.mail.put(1)
        worker.do(app.{job})
        assert app.finalized == ([1] if {GIVING_BACK[job]} or not app.FREE_THREADED
                                 else [])
    """
    run_in_time(WORKER, test).assert_outcomes(passed=2)


def test_plain_data_that_is_dropped_goes_at_once(run_in_time: Run) -> None:
    """Freeing it runs no code, so it can go while a lock is taken too."""
    app = """
    import enum, threading

    class Color(enum.Enum):
        RED = 1

    class Thing:
        pass

    def handle(i):
        info = {"a": [(i, "x"), {i}, frozenset({i})], "b": Color.RED, "c": Thing}
        info["d"] = {"e": 1.5, "f": [None, b"y", (1, 2)]}
        if "n" not in info:
            info["n"] = i

    def drop(n):
        with threading.Lock():
            for i in range(n):
                handle(i)
    """
    test = """
    def test_drop():
        app.drop(3_000)
    """
    result = run_in_time(app, test)
    result.assert_outcomes(passed=1)
    result.stdout.no_fnmatch_line("Some dicts, lists and the like were not tracked*")


@pytest.mark.parametrize("drop", ["drop", "drop_under_a_lock"])
def test_a_thread_that_idles_with_much_dropped_does_not_end_the_tracking(
    run_in_time: Run, drop: str
) -> None:
    app = (
        items("dict")
        + """
def drop_under_a_lock(n):
    with threading.Lock():
        drop(n)

def reserve(stock):
    if stock["a"] > 0:
        stock["a"] -= 1
"""
    )
    test = f"""
    def test_first():
        app.POOL.submit(app.{drop}, 900).result()

    @pytest.mark.parametrize("n", range(3))
    def test_race(n):
        stock = {{"a": 100}}
        together(lambda: app.reserve(stock), lambda: app.reserve(stock))
    """
    run_in_time(app, test).assert_outcomes(passed=1, failed=3)


# Each garbage list is a cycle, which only a collection frees.
GARBAGE = """
def garbage(n=50_000):
    for _ in range(n):
        cycle = []
        cycle.append(cycle)
"""


def test_a_lock_that_was_taken_before_the_last_test_ended_is_not_new(
    run_in_time: Run,
) -> None:
    app = """
    import threading
    from frayed import collector

    lock = threading.Lock()
    """
    test = """
    def test_old_locks():
        app.lock.acquire()
        assert app.collector.test_ended()  # taken during the test
        assert not app.collector.test_ended()  # it was there before
        app.lock.release()
        app.lock.acquire()
        assert app.collector.test_ended()  # taken anew
        app.lock.release()
        assert not app.collector.test_ended()
    """
    run_in_time(app, test).assert_outcomes(passed=1)


@pytest.mark.parametrize("off_by", ["gc.disable()", "gc.set_threshold(0)"])
def test_frayed_does_not_collect_while_the_program_has_the_collector_off(
    run_in_time: Run, off_by: str
) -> None:
    app = f"""
    import gc, threading
    from frayed import collector

    {indent(GARBAGE, "    ").strip()}

    def collections():
        lock, seen = threading.Lock(), []
        # A collection of the valve, so that frayed knows how large the heap is
        with lock:
            garbage()
        {off_by}
        gc.callbacks.append(lambda phase, info: seen.append(phase))
        try:
            for _ in range(3):
                with lock:
                    garbage()
                    set_to = collector._get_threshold()[0]
        finally:
            gc.enable()
        return set_to, seen
    """
    test = """
    def test_off():
        set_to, seen = app.collections()
        assert seen == []
        if app.gc.get_threshold()[0] == 0:
            assert set_to == 0
    """
    run_in_time(app, test).assert_outcomes(passed=1)


@pytest.mark.parametrize("value", ["3_000", "gc.get_threshold()[0]"])
def test_the_program_setting_its_threshold_under_a_lock_does_not_lower_it(
    run_in_time: Run, value: str
) -> None:
    app = f"""
    import gc, threading
    from frayed import collector

    def set_under_a_lock():
        with threading.Lock():
            value = {value}  # also the one that is set already, as to put it back
            gc.set_threshold(value)
            return value, gc.get_threshold()[0], collector._get_threshold()[0]
    """
    test = """
    def test_set():
        value, shown, real = app.set_under_a_lock()
        assert shown == value
        assert real > value
    """
    run_in_time(app, test).assert_outcomes(passed=1)


def test_with_the_gil_a_full_collection_runs_now_and_then(run_in_time: Run) -> None:
    app = f"""
    import gc, threading

    {indent(GARBAGE, "    ").strip()}

    def collections():
        lock, generations = threading.Lock(), []
        seen = lambda phase, info: generations.append(info["generation"])
        gc.callbacks.append(seen)
        for _ in range(40):
            with lock:
                garbage(25_000)
        gc.callbacks.remove(seen)
        return generations
    """
    test = """
    def test_full():
        assert 2 in app.collections()
    """
    run_in_time(app, test).assert_outcomes(passed=1)


def test_a_large_heap_of_an_earlier_test_does_not_keep_the_limit_large(
    run_in_time: Run,
) -> None:
    app = f"""
    import threading
    from frayed import collector

    lock = threading.Lock()

    {indent(GARBAGE, "    ").strip()}

    def raised():
        with lock:
            return collector._get_threshold()[0]
    """
    test = """
    def test_large():
        heap = [[] for _ in range(1_000_000)]
        with app.lock:
            app.garbage()
        del heap

    def test_next():
        assert app.raised() < 200_000
    """
    run_in_time(app, test).assert_outcomes(passed=2)


def test_the_threshold_stays_raised_if_another_thread_is_about_to_raise_it(
    run_in_time: Run,
) -> None:
    app = """
    import threading
    from frayed import collector

    def end_while_another_raises():
        with threading.Lock():
            pass
        original = collector._set_threshold

        def set_threshold(*thresholds):
            collector._set_threshold = original
            # What another thread does in `_raise`, just before this
            collector._is_raised = True
            original(collector._raised)
            original(*thresholds)

        collector._set_threshold = set_threshold
        collector.test_ended()
        return collector._is_raised, collector._get_threshold()[0] == collector._raised
    """
    test = """
    def test_end():
        assert app.end_while_another_raises() == (True, True)
    """
    run_in_time(app, test).assert_outcomes(passed=1)


@pytest.mark.parametrize("how", ["with", "release", "Condition.wait"])
def test_an_exception_in_the_event_of_a_release_leaves_the_record_right(
    run_in_time: Run, how: str
) -> None:
    """A signal handler can raise there. `with` and `release` then let go of the lock
    all the same. `Condition.wait` must keep it, as its caller expects.
    """
    app = """
    import threading
    from frayed import collector, runtime

    class Stop(BaseException):
        pass

    def stop(channel):
        runtime.releasing = releasing
        raise Stop

    releasing = runtime.releasing

    def interrupted(how):
        lock = threading.Lock()
        condition = threading.Condition(lock)
        try:
            if how == "with":
                with lock:
                    runtime.releasing = stop
            else:
                lock.acquire()
                runtime.releasing = stop
                lock.release() if how == "release" else condition.wait(0.01)
        except Stop:
            pass
        held, recorded = lock.locked(), len(collector._taken)
        if held:
            lock.release()
        return held, recorded, len(collector._taken)
    """
    held = int(how == "Condition.wait")
    test = f"""
    def test_interrupted():
        assert app.interrupted({how!r}) == ({bool(held)}, {held}, 0)
    """
    run_in_time(app, test).assert_outcomes(passed=1)


def test_objects_that_the_program_holds_on_to_for_a_while_go_as_well(
    run_in_time: Run,
) -> None:
    """3,000 dicts of 100 kB, of which the program always holds the last 300."""
    pytest.importorskip("resource")
    app = """
    from collections import deque

    window = deque(maxlen=300)

    def handle(i):
        info = {"body": bytearray(b"x") * 100_000}
        if "user" not in info:
            info["user"] = i
        window.append(info)
    """
    test = """
    def test_window():
        for i in range(3_000):
            app.handle(i)
        assert peak() < 250
    """
    run_in_time(app, dedent(PEAK) + dedent(test)).assert_outcomes(passed=1)


def test_a_finalizer_inside_frayed_that_waits_for_a_lock_is_named(
    run_in_time: Run,
) -> None:
    app = """
    import os, threading
    from frayed import collector

    lock = threading.Lock()

    class Connection:
        def __del__(self):
            with lock:
                pass

    def interrupt_the_core():
        # As a finalizer does that CPython runs in the middle of frayed's core.
        core = os.path.join(os.path.dirname(collector.__file__), "core", "it.py")
        inside = {}
        exec(compile("def run(owner):\\n    owner.pop()", core, "exec"), inside)
        inside["run"]([Connection()])
    """
    test = """
    def test_named():
        app.collector.PATIENCE = 0.2
        app.lock.acquire()
        threading.Timer(1, app.lock.release).start()
        app.interrupt_the_core()
    """
    result = run_in_time(app, test)
    result.assert_outcomes(passed=1)
    result.stderr.fnmatch_lines(
        ["frayed: a finalizer has waited 0.2 s for a lock: Connection.__del__ (*"]
    )


# Who holds a lock while the test drops its objects, as a fixture of the module
HOLDERS = {
    "nobody": "yield",
    "the test": "with threading.Lock():\n        yield",
    "another thread": """on, end = threading.Event(), threading.Event()
    def hold():
        with threading.Lock():
            on.set()
            end.wait()
    thread = threading.Thread(target=hold, daemon=True)
    thread.start()
    on.wait()
    yield
    end.set()
    thread.join()""",
}

# Each call drops a dict, with what `{value}` makes in it.
DROPPING = """
import os, threading

def handle(i):
    info = {{"value": {value}}}
    if "user" not in info:
        info["user"] = i

def drop(n, threads):
    for i in range(n):
        if threads:
            thread = threading.Thread(target=handle, args=(i,))
            thread.start()
            thread.join()
        else:
            handle(i)
"""


def dropping(value: str, holder: str, test: str) -> tuple[str, str]:
    fixture = f"""
@pytest.fixture(scope="module", autouse=True)
def holder():
    {HOLDERS[holder]}
"""
    return DROPPING.format(value=value), fixture + dedent(test)


@pytest.mark.parametrize("threads", [False, True], ids=["one", "one each"])
@pytest.mark.parametrize("holder", HOLDERS)
def test_dropped_objects_are_limited_in_number(
    run_in_time: Run, holder: str, threads: bool
) -> None:
    """5,000 dicts with an open file each, with 1,024 files at most."""
    pytest.importorskip("resource")
    test = f"""
    import resource

    def test_drop():
        _, most = resource.getrlimit(resource.RLIMIT_NOFILE)
        resource.setrlimit(resource.RLIMIT_NOFILE, (1024, most))
        app.drop(5_000 if not {threads} else 2_000, {threads})
    """
    result = run_in_time(*dropping("open(os.devnull)", holder, test))
    result.assert_outcomes(passed=1)
    result.stdout.fnmatch_lines(["Some dicts, lists and the like were not tracked*"])


# Takes the peak of the memory of the process, in MB.
PEAK = """
import resource, sys

def peak():
    used = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return used * (1 if sys.platform == "darwin" else 1024) / 2**20
"""


@pytest.mark.parametrize("holder", HOLDERS)
def test_dropped_objects_are_limited_in_size(run_in_time: Run, holder: str) -> None:
    """3,000 dicts of 1 MB. The released alpha takes about 900 MB for them."""
    pytest.importorskip("resource")
    test = """
    def test_drop():
        app.drop(3_000, False)
        assert peak() < 600
    """
    result = run_in_time(
        *dropping('bytearray(b"x") * 1_000_000', holder, PEAK + dedent(test))
    )
    result.assert_outcomes(passed=1)


@pytest.mark.parametrize("threads", [False, True], ids=["one thread", "short threads"])
def test_what_waits_for_the_end_of_a_test_is_limited_in_size(
    run_in_time: Run, threads: bool
) -> None:
    """600 objects of 2 MB with something in each that is not plain data."""
    pytest.importorskip("resource")
    test = f"""
    def test_drop():
        if {threads}:
            for _ in range(15):
                together(lambda: app.drop(40, False))
        else:
            app.drop(600, False)
        assert peak() < 750
    """
    value = '(bytearray(b"x") * 2_000_000, object())'
    result = run_in_time(*dropping(value, "nobody", PEAK + dedent(test)))
    result.assert_outcomes(passed=1)
    result.stdout.fnmatch_lines(["Some dicts, lists and the like were not tracked*"])


def test_a_warning_of_a_kept_object_counts_for_the_test_that_made_it(run: Run) -> None:
    app = """
    def read(path):
        info = {"file": open(path)}  # never closed
        if "name" not in info:
            info["name"] = path
    """
    test = """
    def test_reads():
        app.read(__file__)

    def test_other():
        pass
    """
    result = run(app, test, "-W", "error")
    result.assert_outcomes(passed=2, errors=1)
    result.stdout.fnmatch_lines(["*ERROR at teardown of test_reads*"])


@pytest.mark.parametrize("warns", [False, True], ids=["pytest.exit", "and it warns"])
def test_what_a_teardown_raises_is_not_replaced_by_a_warning_of_a_kept_object(
    run: Run, warns: bool
) -> None:
    app = f"""
    class Item:
        def __del__(self):
            if {warns}:
                raise ValueError("in the finalizer")

    def keep():
        info = {{"item": Item()}}
        if "n" not in info:
            info["n"] = 1
    """
    test = """
    @pytest.fixture
    def leaves():
        yield
        pytest.exit("stop here")

    def test_exit(leaves):
        app.keep()

    def test_never_runs():
        raise AssertionError
    """
    result = run(app, test, "-W", "error")
    result.stdout.fnmatch_lines(["*Exit: stop here*"])
    result.assert_outcomes(passed=1)


def test_a_subclass_of_rlock_that_compares_in_its_own_way(run: Run) -> None:
    app = """
    import threading

    class Named(type(threading.RLock())):
        def __init__(self, name):
            super().__init__()
            self.name = name

        def __eq__(self, other):  # and so it has no hash
            return self.name == other.name

    class Hashed(Named):
        def __hash__(self):
            return hash(self.name)
    """
    test = """
    from frayed import collector

    @pytest.mark.parametrize("make", [app.Named, app.Hashed])
    def test_two_equal_ones_are_two_locks(make):
        first, second = make("a"), make("a")
        with first:
            second.acquire()
        assert not collector.idle()  # the second is still taken
        second.release()
        assert collector.idle()
    """
    run(app, test).assert_outcomes(passed=2)


def test_a_subclass_of_rlock_with_a_key_of_its_own(run: Run) -> None:
    app = """
    import threading

    class Keyed(type(threading.RLock())):
        def __init__(self, key):
            super().__init__()
            self._key = key
    """
    test = """
    def test_two_of_the_same_key():
        from frayed import collector

        first, second = app.Keyed("a"), app.Keyed("a")
        with first:
            with second:
                pass
            assert not collector.idle()  # the first is still taken
        assert first._key == "a"
    """
    run(app, test).assert_outcomes(passed=1)

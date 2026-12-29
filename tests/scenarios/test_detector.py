"""Correct programs finish under frayed, and are not reported."""

from collections.abc import Callable
from textwrap import dedent, indent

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
            # Reentrant: a collection can start in the thread that holds the lock,
            # also while frayed makes its own objects there. Then a `Lock` hangs.
            self.lock = threading.RLock()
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


def test_a_test_ends_while_a_service_keeps_dropping_objects(run_in_time: Run) -> None:
    # With the GIL, freeing what waits used to run for as long as the service did.
    app = """
    import threading
    class Handle:
        def __init__(self, path):
            self.path = path
        def __del__(self):  # takes a while, like closing a log
            with open(self.path, "w") as file:
                file.write("done")
    class Service:
        def __init__(self, path):
            self.path = path
            self.stop = False
            self.done = 0
            self.lock = threading.Lock()
        def run(self):
            while not self.stop:
                job = {"handle": Handle(self.path), "n": 0}
                job["n"] += 1
                with self.lock:
                    self.done += 1
    class Stats:
        def __init__(self):
            self.total = 0
        def add(self):
            self.total += 1
    """
    test = """
    @pytest.fixture(scope="session")
    def service(tmp_path_factory):
        service = app.Service(str(tmp_path_factory.mktemp("jobs") / "last"))
        workers = [threading.Thread(target=service.run, daemon=True) for _ in "ab"]
        for worker in workers:
            worker.start()
        yield service
        service.stop = True
        for worker in workers:
            worker.join()

    @pytest.mark.parametrize("run", range(3))
    def test_service(service, run):
        before = service.done
        while service.done < before + 3000:
            time.sleep(0.01)

    def test_unlocked(service):
        stats = app.Stats()
        together(stats.add, stats.add)
    """
    # The service is correct. The update next to it is not.
    run_in_time(app, test).assert_outcomes(passed=3, failed=1)


def test_a_fixture_that_keeps_a_lock_held_does_not_end_the_tracking_of_dicts(
    run_in_time: Run,
) -> None:
    app = """
    class Cache:
        def __init__(self):
            self.items = {}
        def get(self, key):
            if key not in self.items:
                self.items[key] = key * 2
            return self.items[key]
    """
    test = """
    ONLY_ONE = threading.Lock()

    @pytest.fixture(scope="session", autouse=True)
    def exclusive():
        with ONLY_ONE:
            yield

    @pytest.mark.parametrize("run", range(200))
    def test_something_else(run):
        pass

    def test_cache():
        cache = app.Cache()
        together(lambda: cache.get(1), lambda: cache.get(1))
    """
    run_in_time(app, test).assert_outcomes(passed=200, failed=1)


@pytest.mark.parametrize(
    "ending", ["pass", "pytest.exit('enough')", "raise KeyboardInterrupt"]
)
def test_finalizers_can_still_work_when_the_session_is_cut_short(
    run_in_time: Run, pytester: pytest.Pytester, ending: str
) -> None:
    app = """
    class Out:
        def __init__(self, path):
            self.path = path
        def __del__(self):
            with open(self.path, "a") as file:  # gone once Python shuts down
                file.write("x")
    def use(path):
        job = {"out": Out(path), "n": 0}
        job["n"] += 1
    """
    test = f"""
    def test_jobs():
        for _ in range(3000):
            app.use("written")
        {ending}
    """
    run_in_time(app, test)
    assert pytester.path.joinpath("written").read_text() == "x" * 3000


def test_a_session_ends_though_a_lock_is_never_released(run_in_time: Run) -> None:
    app = """
    import threading
    class Pool:
        def __init__(self):
            self.lock = threading.Lock()
            self.free = 0
    class Slot:
        __slots__ = ("pool", "uses")  # so frayed keeps it until the end of the test
        def __init__(self, pool):
            self.pool = pool
            self.uses = 0
        def use(self):
            self.uses += 1
        def __del__(self):
            with self.pool.lock:
                self.pool.free += 1
    """
    test = """
    def test_first():
        pool = app.Pool()
        app.Slot(pool).use()  # without frayed, the finalizer runs here
        pool.lock.acquire()

    def test_next():
        pass
    """
    run_in_time(app, test).assert_outcomes(passed=2)


def test_a_lock_that_was_used_as_a_signal_counts_as_held(run_in_time: Run) -> None:
    app = """
    import threading
    LOCK = threading.Lock()
    hung = []
    class Connection:
        def __del__(self):
            if LOCK.acquire(timeout=5):
                LOCK.release()
            else:
                hung.append(True)  # without the timeout, the run would hang here
    def peek(stock):
        if "c" in stock:
            return stock["c"]
    """
    test = """
    def test_first():
        app.LOCK.acquire()
        together(app.LOCK.release)  # a signal that the thread is done
        app.peek({"c": app.Connection()})  # dropped before the lock is taken again
        app.LOCK.acquire()

    def test_second():
        app.LOCK.release()
        assert not app.hung
    """
    run_in_time(app, test).assert_outcomes(passed=2)


def test_dead_dicts_with_objects_for_keys_do_not_end_the_tracking(
    run_in_time: Run,
) -> None:
    app = """
    from enum import Enum
    class Field(Enum):
        NAME = 1
        PRICE = 2
        COUNT = 3
        PLACE = 4
    def tidy(event):
        if Field.NAME in event:
            event[Field.NAME] = event[Field.NAME].strip()
        if Field.PLACE in event:
            event[Field.PLACE] = event[Field.PLACE].strip()
        if Field.PRICE in event:
            event[Field.PRICE] += 1
        if Field.COUNT in event:
            event[Field.COUNT] += 1
    def reserve(stock):
        stock["a"] -= 1
    """
    test = """
    def test_events():
        def feed():
            for _ in range(6000):
                event = {field: "a " for field in app.Field}
                event[app.Field.PRICE] = event[app.Field.COUNT] = 1
                app.tidy(event)
        together(feed)
        stock = {"a": 100}
        together(lambda: app.reserve(stock), lambda: app.reserve(stock))
    """
    run_in_time(app, test).assert_outcomes(failed=1)


def test_a_key_that_frayed_keeps_alive_is_not_freed_inside_an_event(
    run_in_time: Run,
) -> None:
    app = """
    import threading
    LOCK = threading.Lock()
    class Key:
        __slots__ = ()  # no weak references, so frayed keeps it alive
        def __del__(self):
            with LOCK:
                pass
    def one():
        seen = {}
        key = Key()
        if key not in seen:
            seen[key] = 1
        del seen[key]  # only frayed holds the key from here on
    def busy():
        with LOCK:
            for _ in range(10):
                seen = {}
                if 1 not in seen:
                    seen[1] = 1
    """
    test = """
    def test_keys():
        def work():
            for _ in range(2000):
                app.one()
                app.busy()
        together(work)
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
        with pytest.raises(Stop):  # entered before the signal can come
            signal.setitimer(signal.ITIMER_REAL, 0.002 + run % 20 / 10000)
            counter.spin()
        counter.hit()
    """
    result = run_in_time(app, test)
    result.assert_outcomes(passed=100)


def test_threads_that_outlive_a_test_race_with_nothing_before_it(
    run_in_time: Run,
) -> None:
    app = """
    import threading
    class Counter:
        def __init__(self):
            self.n = 0
            self.lock = threading.Lock()
        def run(self, stop):
            while not stop.is_set():
                with self.lock:
                    self.n += 1
    """
    test = """
    @pytest.fixture(scope="module", autouse=True)
    def counting():
        counter, stop = app.Counter(), threading.Event()
        threads = [threading.Thread(target=counter.run, args=(stop,)) for _ in range(2)]
        for thread in threads:
            thread.start()
        yield
        stop.set()
        for thread in threads:
            thread.join()

    @pytest.mark.parametrize("run", range(200))
    def test_something_else(run):
        time.sleep(0.001)
    """
    run_in_time(app, test).assert_outcomes(passed=200)


def test_many_threads_finalizers_and_collections_under_stress(
    run_in_time: Run,
) -> None:
    # Correct: one reentrant lock protects everything that is shared.
    app = """
    import gc, queue, threading
    lock = threading.RLock()
    returned = queue.SimpleQueue()
    stats = {"cycles": 0, "plain": 0}
    class Total:
        n = 0
    class Handle:
        def __init__(self):
            self.me = self  # only a collection frees this
            self.uses = 0
        def __del__(self):
            with lock:
                stats["cycles"] += 1
            returned.put(self.uses)
    class Plain:
        __slots__ = ()  # in a dict, frayed keeps this until the test ends
        def __del__(self):
            with lock:
                stats["plain"] += 1
    def helper(total):
        with lock:
            total.n += 1
    def work(total, cache, rounds):
        for i in range(rounds):
            Handle().uses += 1
            local = {"plain": Plain(), "n": 0}
            local["n"] += 1
            with lock:
                total.n += 1
                if i % 7 not in cache:
                    cache[i % 7] = local
                cache.pop((i + 3) % 7, None)
                if i % 31 == 0:
                    cache.clear()
            if i % 40 == 0:
                gc.collect()
            if i % 100 == 0:
                thread = threading.Thread(target=helper, args=(total,))
                thread.start()
                thread.join()
            while not returned.empty():
                returned.get_nowait()
    """
    test = """
    import signal

    class Ticks:
        n = 0

    def tick(*_):
        app.helper(Ticks)
        # Only now, or on a slow machine the ticks would pile up inside each other.
        signal.setitimer(signal.ITIMER_REAL, 0.002)

    @pytest.fixture(scope="module", autouse=True)
    def surroundings():
        total, stop = app.Total(), threading.Event()
        def outlive():
            while not stop.is_set():
                app.work(total, {}, 20)
        thread = threading.Thread(target=outlive)
        thread.start()
        if hasattr(signal, "setitimer"):
            signal.signal(signal.SIGALRM, tick)
            signal.setitimer(signal.ITIMER_REAL, 0.002)
        yield
        if hasattr(signal, "setitimer"):
            signal.signal(signal.SIGALRM, signal.SIG_IGN)
        stop.set()
        thread.join()

    @pytest.mark.parametrize("run", range(6))
    def test_stress(run):
        total, cache = app.Total(), {}
        together(*[lambda: app.work(total, cache, 250) for _ in range(8)])
    """
    run_in_time(app, test).assert_outcomes(passed=6)


# Each thread does `mine`, then the other does `theirs`, then the first does `again`.
# Events don't put accesses in order for frayed.
IN_TURNS = """
def in_turns(mine, theirs, again):
    first, second = threading.Event(), threading.Event()
    def one():
        mine()
        first.set()
        second.wait()
        again()
    def two():
        first.wait()
        theirs()
        second.set()
    together(one, two)
"""

# Every method holds one lock from start to end, and reads at some line what frayed does
# not track. The same line has read a tracked place in an earlier call.
UNTRACKED_READS = """
import threading
from collections import UserDict
from types import MappingProxyType

class Node:
    def __init__(self, **values):
        self.__dict__.update(values)

class Computed:
    @property
    def depth(self):
        return 0

class Shadowed(dict):
    pass

def shadowed():
    made = Shadowed()
    made.get = lambda key, default=None: 1
    return made

lock = threading.Lock()

def attach(parent, child):
    with lock:
        child.depth = parent.depth + 1

def copy(source, target, key):
    with lock:
        value = source[key]
        target[key] = value

def ensure(first, second, key):
    with lock:
        if key not in first:
            second[key] = 1

def look_up(source, target, key):
    with lock:
        value = source.get(key)
        target[key] = value

def take(source, target, key):
    with lock:
        try:
            value = source.pop(key)
        except KeyError:
            value = 0
        target[key] = value

def copy_in_two_steps(target, key):
    with lock:
        value = target[key]
    with lock:
        target[key] = value + 1
"""

QUIET_UNTRACKED = {
    "a property": """
    a, b, root = app.Node(depth=0), app.Node(depth=0), app.Computed()
    def work():
        app.attach(b, a)
        app.attach(root, b)
    """,
    "a mapping that is no dict": """
    defaults, settings, backup = app.MappingProxyType({"k": 1}), {"k": 0}, {}
    def work():
        app.copy(settings, backup, "k")
        app.copy(defaults, settings, "k")
    """,
    "a check of a mapping that is no dict": """
    empty, d, e = app.UserDict(), {}, {}
    def work():
        app.ensure(d, e, "k")
        app.ensure(empty, d, "k")
    """,
    "a method of a mapping that is no dict": """
    defaults, settings, backup = app.MappingProxyType({"k": 1}), {"k": 0}, {}
    def work():
        app.look_up(settings, backup, "k")
        app.look_up(defaults, settings, "k")
    """,
    "a dict with a function of its own in place of a method": """
    own, settings, backup = app.shadowed(), {"k": 0}, {}
    def work():
        app.look_up(settings, backup, "k")
        app.look_up(own, settings, "k")
    """,
}


@pytest.mark.parametrize("name", QUIET_UNTRACKED)
def test_an_untracked_read_ends_what_an_earlier_call_read(
    run_in_time: Run, name: str
) -> None:
    body = indent(dedent(QUIET_UNTRACKED[name]), "    ")
    test = f"""
def test_locked():
{body}
    def often():
        for _ in range(200):
            work()
    together(often, often)

def test_unlocked():
    settings = {{"k": 0}}
    together(
        lambda: app.copy_in_two_steps(settings, "k"),
        lambda: app.copy_in_two_steps(settings, "k"),
    )
"""
    run_in_time(UNTRACKED_READS, test).assert_outcomes(passed=1, failed=1)


# Every method holds one lock from start to end, and reads at some line an object that
# it wrote at that place in an earlier call.
EARLIER_CALLS = """
import threading

class Link:
    def __init__(self):
        self.prev = self.next = self

class LRU:
    def __init__(self):
        self.lock = threading.Lock()
        self.links = {}
        self.root = Link()
    def _unlink(self, link):
        next = link.next
        prev = link.prev
        prev.next = next
        next.prev = prev
    def _append(self, link):
        root = self.root
        last = root.prev
        link.prev = last
        link.next = root
        last.next = root.prev = link
    def touch(self, *keys):
        for key in keys:
            with self.lock:
                link = self.links.get(key)
                if link is None:
                    link = self.links[key] = Link()
                else:
                    self._unlink(link)
                self._append(link)

class Node:
    def __init__(self):
        self.depth = 0
        self.active = True

class Tree:
    def __init__(self):
        self.lock = threading.Lock()
        self.owners = {}
    def attach(self, child, parent):
        with self.lock:
            child.depth = parent.depth + 1
    def activate(self, old, new):
        with self.lock:
            if old.active:
                old.active = False
                new.active = True
    def rename(self, name, new):
        with self.lock:
            if name in self.owners:
                owner = self.owners.pop(name)
                name = new
                self.owners[name] = owner
"""

QUIET = {
    "linked list": """
    lru = app.LRU()
    touch = lambda: lru.touch(1, 2, 3, 1, 2, 3)
    in_turns(touch, touch, touch)
    """,
    "another object's attribute": """
    tree, a, b, c = app.Tree(), app.Node(), app.Node(), app.Node()
    in_turns(
        lambda: tree.attach(c, b),
        lambda: tree.attach(b, a),
        lambda: tree.attach(b, a),
    )
    """,
    "another object's check": """
    tree, a, b, c = app.Tree(), app.Node(), app.Node(), app.Node()
    a.active = False
    in_turns(
        lambda: tree.activate(a, b),  # only checks `a`
        lambda: tree.activate(b, a),
        lambda: tree.activate(c, a),
    )
    """,
    "another key's check": """
    tree = app.Tree()
    tree.owners.update(b=1, c=2)
    in_turns(
        lambda: tree.rename("a", "z"),  # only checks "a"
        lambda: tree.rename("b", "a"),
        lambda: tree.rename("c", "a"),
    )
    """,
}


@pytest.mark.parametrize("name", QUIET)
def test_a_read_of_an_earlier_call_starts_no_sequence(
    run_in_time: Run, name: str
) -> None:
    test = f"""
@pytest.mark.parametrize("run", range({RUNS}))
def test_locked(run):
{indent(dedent(QUIET[name]), "    ")}
"""
    run_in_time(EARLIER_CALLS, IN_TURNS + test).assert_outcomes(passed=RUNS)


def test_clearing_a_dict_writes_none_of_its_attributes(run_in_time: Run) -> None:
    app = """
    import threading
    class Cache(dict):
        def __init__(self):
            self.hits = 0
            self.lock = threading.Lock()
        def hit(self):
            with self.lock:
                self.hits += 1
        def reset(self):
            self.clear()
    """
    test = f"""
@pytest.mark.parametrize("run", range({RUNS}))
def test_cleared(run):
    cache = app.Cache()
    in_turns(cache.hit, cache.reset, lambda: None)
"""
    run_in_time(app, IN_TURNS + test).assert_outcomes(passed=RUNS)


HELPER = """
import threading
import time

class Service:
    def __init__(self):
        self.state = None
        self.done = []
    def _load(self):
        if self.state is None:  # the same check, and a write of its own
            self.state = "loaded"
        self.done.append(True)
    def start(self, join):
        if self.state is None:
            helper = threading.Thread(target=self._load)
            helper.start()
            if join:
                helper.join()
            while not self.done:  # the helper is first in every run, joined or not
                time.sleep(0.001)
            self.state = "running"
            helper.join()
"""


@pytest.mark.parametrize("join", [True, False])
def test_a_helper_thread_that_is_joined_inside_a_sequence(
    run_in_time: Run, join: bool
) -> None:
    test = f"""
@pytest.mark.parametrize("run", range({RUNS}))
def test_service(run):
    service = app.Service()
    together(lambda: service.start({join}))
"""
    result = run_in_time(HELPER, test)
    # Without the join, the helper can write after the check and before the write.
    result.assert_outcomes(**({"passed": RUNS} if join else {"failed": RUNS}))


# A thread that is started and joined inside a sequence counts like a function call. So
# what it writes and the sequence then overwrites is not reported, which misses the lost
# update of `add`. The guide says so. A rule for checks alone would accuse `restore`,
# which drops that write on purpose.
HELPER_AS_A_CALL = """
import threading

class Counter:
    def __init__(self):
        self.n = 0

    def _bump(self):
        self.n += 1

    def _in_a_thread(self):
        helper = threading.Thread(target=self._bump)
        helper.start()
        helper.join()

    def load(self):
        self._in_a_thread()
        return 10

    def add(self):
        self.n += self.load()

    def restore(self):
        old = self.n
        self._in_a_thread()
        self.n = old
"""


@pytest.mark.parametrize("method, value", [("add", 10), ("restore", 0)])
def test_an_update_of_a_joined_helper_that_is_overwritten_is_not_reported(
    run_in_time: Run, method: str, value: int
) -> None:
    test = f"""
@pytest.mark.parametrize("run", range({RUNS}))
def test_counter(run):
    counter = app.Counter()
    together(counter.{method})
    assert counter.n == {value}  # the update of the helper is gone
"""
    run_in_time(HELPER_AS_A_CALL, test).assert_outcomes(passed=RUNS)


@pytest.mark.parametrize("second", ["the main thread", "a thread that it starts"])
def test_an_update_by_a_thread_that_the_reader_did_not_start_is_reported(
    run_in_time: Run, second: str
) -> None:
    app = """
    class Account:
        def __init__(self):
            self.balance = 0
        def add(self, amount, pause=lambda: None):
            balance = self.balance
            pause()
            self.balance = balance + amount
    """
    test = f"""
    import queue

    @pytest.mark.parametrize("run", range({RUNS}))
    def test_lost_update(run):
        account, asked, answered = app.Account(), queue.Queue(), queue.Queue()

        def pause():
            asked.put(1)
            answered.get()

        first = threading.Thread(target=account.add, args=(1, pause))
        first.start()
        asked.get()  # `first` has read the balance, and waits
        if {second == "the main thread"}:
            account.add(10)
        else:
            together(lambda: account.add(10))
        answered.put(1)
        first.join()
        assert account.balance == 1  # the update of 10 is lost
    """
    run_in_time(app, test).assert_outcomes(failed=RUNS)


# The read and the write belong to one call, however much happens in between.
ONE_CALL = """
import threading

class Node:
    def __init__(self, *children):
        self.count = 0
        self.children = list(children)

class Tree:
    def visit(self, node):
        seen = node.count
        for child in node.children:  # reads at the same lines, in calls of their own
            self.visit(child)
        node.count = seen + 1

class Memo:
    def __init__(self):
        self.memo = {i: i for i in range(2)}
    def get(self, n):
        if n not in self.memo:
            self.memo[n] = self.get(n - 1) + self.get(n - 2)
        return self.memo[n]

def bump(nodes):
    for node in nodes:
        seen = node.count
        yield
        node.count = seen + 1

def add(nodes):
    for node in nodes:
        seen = node.count
        node.count = seen + 1
"""

REPORTED = {
    "recursion": """
    tree, root = app.Tree(), app.Node(app.Node())
    together(lambda: tree.visit(root), lambda: tree.visit(root))
    """,
    "recursive memoization": """
    memo = app.Memo()
    together(lambda: memo.get(6), lambda: memo.get(6))
    """,
    "two generators at one line": """
    x, y = app.Node(), app.Node()
    def interleave():
        first, second = app.bump([x]), app.bump([y])
        next(first)
        next(second)
        next(first, None)
        next(second, None)
    together(interleave, lambda: list(app.bump([x])))
    """,
    "loop": """
    nodes = [app.Node(), app.Node()]
    together(lambda: app.add(nodes), lambda: app.add(nodes))
    """,
}


@pytest.mark.parametrize("name", REPORTED)
def test_a_read_of_the_same_call_starts_a_sequence(run_in_time: Run, name: str) -> None:
    test = f"""
@pytest.mark.parametrize("run", range({RUNS}))
def test_unlocked(run):
{indent(dedent(REPORTED[name]), "    ")}
"""
    run_in_time(ONE_CALL, test).assert_outcomes(failed=RUNS)


@pytest.mark.parametrize("lock", ["gone", "still there"])
def test_only_a_lock_that_still_exists_holds_back_what_a_test_dropped(
    run_in_time: Run, lock: str
) -> None:
    app = """
    import threading

    KEPT = threading.Lock()
    closed = []

    class Handle:
        def __del__(self):
            with KEPT:
                closed.append(1)

    class Worker:
        def __init__(self, lock):
            self.lock = lock

        def try_run(self):
            if not self.lock.acquire(blocking=False):
                return False
            self.lock.release()
            return True

    def job():
        context = {"handle": Handle(), "n": 0}
        context["n"] += 1
    """
    # A lock of the test's own is garbage after the test. `KEPT` is not, and the
    # finalizer needs it.
    made = "threading.Lock()" if lock == "gone" else "app.KEPT"
    closed = 50 if lock == "gone" else 0
    test = f"""
    def test_busy():
        worker = app.Worker({made})
        worker.lock.acquire()  # somebody else is at work
        assert not worker.try_run()
        for _ in range(50):
            app.job()

    def test_after():
        assert len(app.closed) == {closed}
    """
    run_in_time(app, test).assert_outcomes(passed=2)


@pytest.mark.parametrize("join", [True, False])
def test_what_a_helper_does_before_its_start_is_seen_does_not_count_against_it(
    run_in_time: Run, join: bool
) -> None:
    app = """
    import threading

    class Node:
        def __init__(self):
            self.me = self

        def drop(self):
            self.me = None

    class Job:
        def __init__(self):
            self.state = "new"

        def load(self):
            self.state = "loading"

        def run(self, join):
            if self.state == "new":
                helper = threading.Thread(target=self.load)
                helper.start()
                if join:
                    helper.join()
                self.state = "ready"
                helper.join()
    """
    test = f"""
    @pytest.fixture(autouse=True)
    def work_before_the_start_is_seen(monkeypatch):
        bootstrap = threading.Thread._bootstrap_inner

        def early(thread):
            app.Node().drop()  # as a finalizer that a collection runs here would
            bootstrap(thread)

        monkeypatch.setattr(threading.Thread, "_bootstrap_inner", early)

    @pytest.mark.parametrize("run", range({RUNS}))
    def test_job(run):
        together(lambda: app.Job().run({join}))
    """
    result = run_in_time(app, test)
    result.assert_outcomes(**({"passed": RUNS} if join else {"failed": RUNS}))


def test_a_read_of_an_object_that_is_not_kept_ends_an_earlier_read(
    run_in_time: Run,
) -> None:
    app = """
    import threading

    lock = threading.Lock()

    def copy(source, target, key):
        with lock:  # one lock from start to end: correct
            value = source[key]
            target[key] = value

    def job():
        context = {"n": 0}
        context["n"] += 1

    def copy_in_two_steps(target, key):
        with lock:
            value = target[key]
        with lock:
            target[key] = value + 1
    """
    test = """
    def test_locked():
        settings, backup = {"k": 0}, {}

        def work():
            for _ in range(200):
                app.copy(settings, backup, "k")
                app.copy({"k": 1}, settings, "k")

        together(work)
        # Above the limit of what waits, so that the new `dict`s are not kept
        together(lambda: [app.job() for _ in range(13_000)])
        together(work, work)

    def test_unlocked():
        settings = {"k": 0}
        together(
            lambda: app.copy_in_two_steps(settings, "k"),
            lambda: app.copy_in_two_steps(settings, "k"),
        )
    """
    run_in_time(app, test).assert_outcomes(passed=1, failed=1)


def test_the_keys_of_a_dead_object_wait_while_a_lock_is_left_held(
    run_in_time: Run,
) -> None:
    app = """
    import threading

    LOCK = threading.Lock()

    class Key:
        __slots__ = ()  # no weak references, so frayed keeps it

        def __del__(self):
            with LOCK:
                pass

    def fill():
        seen = {}
        key = Key()
        seen[key] = 1
        del seen[key]
    """
    test = """
    def test_first():
        together(app.fill)
        app.fill()
        app.LOCK.acquire()  # left held

    def test_second():
        pass
    """
    run_in_time(app, test).assert_outcomes(passed=2)


def test_finalizer_that_a_nonlocal_holds_takes_a_lock_that_is_in_use(
    run_in_time: Run,
) -> None:
    # A cell can't be referenced weakly, so frayed has to keep it, with the connection
    # in it, and must not free the two while the program holds the lock.
    app = """
    import threading
    class Pool:
        def __init__(self):
            self.lock = threading.Lock()
            self.closed = 0
    class Connection:
        def __init__(self, pool):
            self.pool = pool
        def __del__(self):
            with self.pool.lock:
                self.pool.closed += 1
    def request(pool):
        connection = None
        def connect():
            nonlocal connection
            if connection is None:
                connection = Connection(pool)
        connect()
    def count():
        # A variable of its own each time, which frayed sees first under the lock.
        served = 0
        def add():
            nonlocal served
            served += 1
        add()
        return served
    def serve(pool):
        total = 0
        for _ in range(5000):
            request(pool)
            with pool.lock:
                total = total + count()
        return total
    """
    test = """
    def test_requests():
        idle = threading.Event()
        other = threading.Thread(target=idle.wait)
        other.start()
        assert app.serve(app.Pool()) == 5000
        idle.set()
        other.join()
    """
    run_in_time(app, test).assert_outcomes(passed=1)


def test_a_value_that_is_put_back_is_no_race(run_in_time: Run) -> None:
    app = """
    import threading
    lock = threading.Lock()
    level = 0
    def bump():
        global level
        with lock:
            level += 1
    class Counter:
        n = 0
    counter = Counter()
    def count():
        with lock:
            counter.n += 1
    def saved(call):
        old = counter.n
        call()
        counter.n = old
    """
    test = f"""
    level = 0

    def bump():
        global level
        with app.lock:
            level += 1

    @pytest.fixture
    def restore():
        global level
        old = level
        yield
        level = old

    @pytest.fixture
    def restore_app():
        old = app.level
        yield
        app.level = old

    @pytest.mark.parametrize("run", range({RUNS}))
    def test_a_global_of_the_test_file(run, restore):
        together(bump, bump)
        assert level == 2

    @pytest.mark.parametrize("run", range({RUNS}))
    def test_a_global_of_a_module(run, restore_app):
        together(app.bump, app.bump)
        assert app.level == 2

    @pytest.mark.parametrize("run", range({RUNS}))
    def test_an_attribute(run):
        app.saved(lambda: together(app.count, app.count))

    @pytest.mark.parametrize("run", range({RUNS}))
    def test_a_nonlocal(run):
        n = 0
        def hit():
            nonlocal n
            with app.lock:
                n += 1
        for _ in range(2):
            before = n
            together(hit, hit)
            assert n == before + 2
            n = before
    """
    result = run_in_time(app, test)
    result.assert_outcomes(passed=4 * RUNS)
    result.stdout.fnmatch_lines(["*0 race(s) found*"])

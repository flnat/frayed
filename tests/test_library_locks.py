"""The standard library's own locks protect what runs under them, and order nothing."""

import ast
import inspect
import queue
import textwrap
import threading

import pytest

from tests.conftest import LOST, Run

APP = """
import logging, queue, threading

class Counter:
    n = 0

    def hit(self):
        self.n += 1

class Counting(logging.Handler):
    seen = 0

    def emit(self, record):
        self.seen += 1

    def reset(self):  # not under the handler's lock
        self.seen = 0

class Cache(queue.Queue):
    def _init(self, maxsize):
        super()._init(maxsize)
        self.kept = {}

    def _put(self, item):
        if item not in self.kept:
            self.kept[item] = True
        super()._put(item)

def logger(handler):
    log = logging.getLogger("app")
    log.addHandler(handler)
    return log
"""


def test_a_library_lock_protects_what_runs_under_it(run: Run) -> None:
    # BUG-04, C10, F29
    test = """
    import queue

    def emit():
        log = app.logger(app.Counting())
        return lambda: log.warning("x")

    def put():
        jobs = app.Cache()
        return lambda: jobs.put("x")

    def under_the_mutex():
        jobs, counter = queue.Queue(), app.Counter()

        def hit():
            with jobs.mutex:
                counter.hit()

        return hit

    @pytest.mark.parametrize("make", [emit, put, under_the_mutex])
    def test_correct(make):
        call = make()
        together(call, call)
    """
    run(APP, test).assert_outcomes(passed=3)


def test_a_write_without_the_library_lock_is_reported(run: Run) -> None:
    test = """
    def test_handler():
        handler = app.Counting()
        log = app.logger(handler)
        together(lambda: log.warning("x"), handler.reset)
    """
    result = run(APP, test)
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(["*1 race(s) found*"])


def test_a_library_lock_does_not_order_those_who_share_it(run: Run) -> None:
    # BUG-05, C18
    test = """
    import io, logging, queue
    from unittest import mock

    def handler():
        log = app.logger(logging.StreamHandler(io.StringIO()))
        return lambda: log.warning("x")

    def queue_lock():
        return queue.Queue().qsize

    def mock_call():
        client = mock.MagicMock()
        return lambda: client.send()  # the lock is taken to fetch `send`

    @pytest.mark.parametrize("make", [handler, queue_lock, mock_call])
    def test_share(make):
        call, counter = make(), app.Counter()

        def hit():
            call()
            counter.hit()
            call()

        together(hit, hit, pause=0.05)
    """
    run(APP, test).assert_outcomes(failed=3)


@pytest.mark.skipif(not hasattr(threading, "serialize_iterator"), reason="needs 3.15")
def test_an_iterator_made_safe_by_threading_is_quiet(run: Run) -> None:
    # S3
    app = """
    class Numbers:
        n = 0

        def count(self):
            while True:
                self.n += 1
                yield self.n
    """
    test = """
    import threading

    def test_share():
        numbers = threading.serialize_iterator(app.Numbers().count())
        together(lambda: next(numbers), lambda: next(numbers))
    """
    run(app, test).assert_outcomes(passed=1)


# The queue's lock orders nothing between threads that put and get. A program that takes
# it does so to learn how the queue stands.
TAKES = """
import queue, threading

class Counter:
    n = 0

    def hit(self):
        self.n += 1

class Item:
    def __init__(self):
        self.lock = threading.Lock()
        self.n = 0

    def put(self):
        with self.lock:
            self.n = 5

    def split_hit(self):
        with self.lock:
            value = self.n
        with self.lock:
            self.n = value + 1

class Named(queue.Queue):
    name = "a subclass that runs nothing under the lock"

class Drain(queue.Queue):
    def get_all(self):
        with self.not_empty:
            while not self._qsize():
                self.not_empty.wait()
            items = list(self.queue)
            self.queue.clear()
            return items
"""


def test_a_program_that_takes_a_queues_lock_receives_from_it(run: Run) -> None:
    # BUG-14, S5
    test = """
    import _thread, queue

    def in_turn(first, second):
        done = _thread.allocate_lock()  # unknown to frayed, so it orders nothing
        done.acquire()
        def one():
            first()
            done.release()
        def two():
            done.acquire()
            second()
        together(two, one)

    def put(jobs, counter):
        counter.hit()
        jobs.put(1)

    def done(jobs, counter):
        jobs.put(1)
        jobs.get()
        counter.hit()
        jobs.task_done()

    def with_mutex(jobs):
        with jobs.mutex:
            pass

    def acquire_condition(jobs):
        jobs.not_full.acquire()
        jobs.not_full.release()

    def looked_after(give, take):
        jobs, counter = queue.Queue(), app.Counter()
        def look():
            take(jobs)
            counter.hit()
        in_turn(lambda: give(jobs, counter), look)

    @pytest.mark.parametrize("take", [with_mutex, acquire_condition])
    def test_correct_looked_after_a_put(take):
        looked_after(put, take)

    # Only who waits for the tasks, with `all_tasks_done`, comes after `task_done`.
    @pytest.mark.parametrize("take", [with_mutex, acquire_condition])
    def test_racy_looked_after_a_task_was_done(take):
        looked_after(done, take)

    def test_correct_wait_for_all_tasks():
        jobs, counter = queue.Queue(), app.Counter()
        def wait():
            with jobs.all_tasks_done:
                while jobs.unfinished_tasks:
                    jobs.all_tasks_done.wait(5)
            counter.hit()
        in_turn(lambda: done(jobs, counter), wait)

    # The lock is taken back inside `wait`, after the put.
    def test_correct_woken_by_a_put():
        jobs, counter = app.Drain(), app.Counter()
        def drain():
            jobs.get_all()
            counter.hit()
        def give():
            while not jobs.not_empty._waiters:
                time.sleep(0.01)
            put(jobs, counter)
        together(drain, give)

    # The items are handed over, so what the consumer then does with one of them in two
    # locked steps is not split.
    def test_correct_items_taken_at_once():
        jobs = app.Drain()
        def give():
            item = app.Item()
            item.put()
            jobs.put(item)
        def take():
            for item in jobs.get_all():
                item.split_hit()
        in_turn(give, take)

    def test_racy_taken_before_the_put():
        jobs, counter = queue.Queue(), app.Counter()
        def look():
            with jobs.mutex:
                pass
        looked = _thread.allocate_lock()  # unknown to frayed
        looked.acquire()
        given = _thread.allocate_lock()
        given.acquire()
        def first():
            look()
            looked.release()
            given.acquire()
            counter.hit()
        def second():
            looked.acquire()
            put(jobs, counter)
            given.release()
        together(first, second)

    # `queue` takes its lock in every call, directly or through a condition.
    @pytest.mark.parametrize("use", [
        lambda jobs: jobs.qsize(),
        lambda jobs: jobs.put(2),
    ])
    def test_racy_only_calls_the_queue(use):
        jobs, counter = queue.Queue(), app.Counter()
        def other():
            use(jobs)
            counter.hit()
        in_turn(lambda: put(jobs, counter), other)

    def test_racy_another_queue():
        jobs, other, counter = queue.Queue(), queue.Queue(), app.Counter()
        def look():
            with other.mutex:
                pass
            counter.hit()
        in_turn(lambda: put(jobs, counter), look)
    """
    result = run(TAKES, test)
    result.assert_outcomes(passed=5, failed=6)
    result.stdout.fnmatch_lines(["*race on Counter.n*"])


def test_a_call_of_a_queue_that_waits_receives_nothing(run: Run) -> None:
    # `queue` takes its lock back after waiting, by way of a wrapper of frayed's.
    test = """
    import _thread, queue

    @pytest.mark.parametrize("timeout", [None, 0.05])
    def test_racy_put_that_waits_for_room(timeout):
        jobs, counter = queue.Queue(2), app.Counter()
        jobs.put(0)
        given = _thread.allocate_lock()  # unknown to frayed, so it orders nothing
        given.acquire()

        def first():
            counter.hit()
            jobs.put(1)
            given.release()

        def second():
            given.acquire()
            try:
                jobs.put(2, timeout=timeout)  # there is no room
            except queue.Full:
                pass
            counter.hit()

        def make_room():
            if timeout is None:
                while not jobs.not_full._waiters:
                    time.sleep(0.01)
                jobs.get()

        together(first, second, make_room)

    def test_correct_put_gives_up():
        jobs, gave_up = queue.Queue(1), []
        jobs.put(0)

        def put():
            try:
                jobs.put(1, timeout=0.01)
            except queue.Full:
                gave_up.append(True)

        waiting = threading.Thread(target=put, daemon=True)
        waiting.start()
        waiting.join(5)
        if waiting.is_alive():
            jobs.get()  # let it end
        assert gave_up
    """
    result = run(TAKES, test, timeout=60)
    result.assert_outcomes(passed=1, failed=2)


def test_a_queue_that_is_emptied_by_hand_still_ends_join(run: Run) -> None:
    test = """
    import queue

    def clear(jobs):  # the usual way to empty a queue
        with jobs.mutex:
            jobs.queue.clear()
            jobs.unfinished_tasks = 0
            jobs.all_tasks_done.notify_all()
            jobs.not_full.notify_all()

    @pytest.mark.parametrize("joins", [True, False], ids=["correct", "racy"])
    def test_cleared(joins):
        jobs, counter = queue.Queue(), app.Counter()
        jobs.put(1)

        def end():
            counter.hit()
            clear(jobs)

        def wait():
            if joins:
                jobs.join()
            counter.hit()

        together(wait, end)
    """
    result = run(TAKES, test, timeout=60)
    result.assert_outcomes(passed=1, failed=1)
    result.stdout.fnmatch_lines(["FAILED test_app.py::test_cleared?racy*"])


def test_a_look_at_a_queue_runs_none_of_frayeds_code_under_its_lock(run: Run) -> None:
    # Where Python code runs under a lock, a signal handler that raises can leave it
    # locked, and a test's teardown then hangs as it puts something into the queue.
    test = """
    import queue, sys

    @pytest.mark.parametrize("look", ["qsize", "empty", "full"])
    @pytest.mark.parametrize("make", ["Queue", "LifoQueue", "PriorityQueue"])
    def test_look(make, look):
        jobs = getattr(queue, make)(1)
        under_the_lock = set()

        def note(frame, event, arg):
            if event in ("call", "return") and jobs.mutex.locked():
                under_the_lock.add(frame.f_globals.get("__name__", ""))

        sys.setprofile(note)
        try:
            getattr(jobs, look)()
        finally:
            sys.setprofile(None)
        assert "queue" in under_the_lock  # `_qsize`, so the lock was seen held
        assert not [name for name in under_the_lock if name.startswith("frayed")]
    """
    run(TAKES, test).assert_outcomes(passed=9)


@pytest.mark.parametrize(
    ("name", "result"),
    [
        ("qsize", "self._qsize()"),
        ("empty", "not self._qsize()"),
        ("full", "0 < self.maxsize <= self._qsize()"),
    ],
)
def test_queue_does_no_more_in_a_look_than_frayed_does(name: str, result: str) -> None:
    # frayed does these three in place of `queue`, so a Python that changes one of
    # them must not go unnoticed.
    source = textwrap.dedent(inspect.getsource(getattr(queue.Queue, name)))
    function = ast.parse(source).body[0]
    assert isinstance(function, ast.FunctionDef)
    body = [ast.unparse(node) for node in function.body[1:]]  # after the docstring
    assert body == [f"with self.mutex:\n    return {result}"]


def test_a_look_at_a_queue_records_what_the_program_does_there(run: Run) -> None:
    app = """
    import queue

    class Counting(queue.Queue):
        looks = 0

        def _qsize(self):
            self.looks += 1
            return super()._qsize()

    class Counter:
        n = 0

        def hit(self):
            self.n += 1
    """
    test = """
    import _thread, queue, threading

    @pytest.mark.parametrize("look", ["qsize", "empty", "full"])
    def test_correct_own_qsize(look):
        jobs = app.Counting(1)
        together(getattr(jobs, look), getattr(jobs, look))

    @pytest.mark.parametrize("look", ["qsize", "empty", "full"])
    @pytest.mark.parametrize("make", [threading.Lock, threading.RLock])
    def test_correct_a_lock_of_the_programs_in_place_of_the_queues(make, look):
        jobs, counter = queue.Queue(1), app.Counter()
        jobs.mutex = make()
        given = _thread.allocate_lock()  # unknown to frayed, so it orders nothing
        given.acquire()

        def first():
            counter.hit()
            with jobs.mutex:
                pass
            given.release()

        def second():
            given.acquire()
            getattr(jobs, look)()  # takes the program's lock, after `first` had it
            counter.hit()

        together(first, second)

    def test_correct_a_lock_that_frayed_does_not_know():
        jobs = queue.Queue(1)
        jobs.mutex = _thread.allocate_lock()
        assert (jobs.qsize(), jobs.empty(), jobs.full()) == (0, True, False)
    """
    run(app, test).assert_outcomes(passed=10)


def test_frayed_takes_no_memory_under_a_queues_lock(run: Run) -> None:
    # A garbage collection can start wherever memory is taken, and can run a finalizer
    # that needs the queue's lock, such as one that puts something back.
    test = """
    import gc, queue, threading
    from frayed import runtime

    class Finalized:
        def __init__(self, jobs):
            self.jobs, self.me = jobs, self

        def __del__(self):
            self.jobs.qsize()  # takes the lock, as a `put` would

    def collecting(real, jobs, busy=threading.local()):
        def call(*args, **kwargs):
            if not getattr(busy, "now", False):
                busy.now = True
                try:
                    Finalized(jobs)
                    gc.collect()
                finally:
                    busy.now = False
            return real(*args, **kwargs)

        return call

    def when(condition, call):
        def later():
            while not condition():
                time.sleep(0.01)
            call()

        return later

    @pytest.mark.parametrize("limit", [0, 1])
    @pytest.mark.parametrize("make", ["Queue", "LifoQueue", "Named"])
    def test_use(make, limit, monkeypatch):
        jobs = getattr(queue, make, app.Named)(limit)
        # All that takes memory, which `passing` does not.
        takes = ["new_channel", "acquired", "releasing", "sending", "preparing"]
        for name in [*takes, "received"]:
            monkeypatch.setattr(runtime, name, collecting(getattr(runtime, name), jobs))
        jobs.put(1)
        jobs.get()
        jobs.task_done()  # the last task, which wakes whoever joins
        jobs.join()
        jobs.put_nowait(2)
        jobs.get_nowait()
        jobs.task_done()
        jobs.put(3, timeout=1)
        jobs.get(timeout=1)
        jobs.task_done()
        jobs.qsize(), jobs.empty(), jobs.full()
        with pytest.raises(queue.Empty):
            jobs.get(timeout=0.01)
        # A call of each kind that has to wait.
        together(jobs.get, when(lambda: jobs.not_empty._waiters, lambda: jobs.put(4)))
        jobs.task_done()
        if limit:
            jobs.put(5)
            together(
                lambda: jobs.put(6),
                when(lambda: jobs.not_full._waiters, jobs.get),
            )
            jobs.task_done()  # of 5, while 6 stays for `shutdown` to drop
        jobs.shutdown(immediate=True)
        jobs.join()
    """
    run(TAKES, test, timeout=60).assert_outcomes(passed=6)


def test_only_the_locks_of_a_few_library_modules_order_nothing(
    run: Run, pytester: pytest.Pytester
) -> None:
    # A project's module can be named like one of the standard library.
    pytester.makepyfile(
        statistics="""
        import threading

        class Batch:
            jobs = 0

        class Service:
            def __init__(self):
                self.lock = threading.Lock()
                self.batch = Batch()

            def add(self):
                with self.lock:
                    self.batch.jobs += 1

            def flush(self):
                with self.lock:
                    batch, self.batch = self.batch, Batch()
                batch.jobs += 1

        class Cache:
            def __init__(self):
                self.lock = threading.Lock()
                self.kept = {}

            def fill(self):
                with self.lock:
                    missing = "key" not in self.kept
                if missing:
                    with self.lock:
                        self.kept["key"] = 1
        """
    )
    app = """
    import threading

    class Page:
        hits = 0

        def hit(self):
            self.hits += 1

    def load(number):
        page = Page()
        page.hit()
        return page

    class Service:
        def __init__(self):
            self.lock = threading.Lock()
            self.page = Page()

        def add(self):
            with self.lock:
                self.page.hit()

        def flush(self):
            with self.lock:
                page, self.page = self.page, Page()
            page.hit()
    """
    test = """
    import sched, statistics, threading
    from multiprocessing.pool import ThreadPool
    from unittest import mock

    @pytest.mark.parametrize("how", ["imap", "imap_unordered"])
    def test_correct_results_of_a_pool(how):
        with ThreadPool(3) as pool:
            pages = getattr(pool, how)(app.load, range(10))
            time.sleep(0.05)  # they are there before anyone asks
            for page in pages:
                page.hit()

    def test_correct_hand_over_through_a_scheduler():
        page, scheduler = app.Page(), sched.scheduler()

        def give():
            page.hit()
            scheduler.enter(0, 1, page.hit)

        together(give, scheduler.run, pause=0.05)

    def test_correct_lock_that_a_mock_passes_on():
        with mock.patch("app.threading.Lock", wraps=threading.Lock):
            service = app.Service()
        together(service.add, service.flush, pause=0.05)

    def test_correct_lock_that_patch_makes():
        service = app.Service()
        with mock.patch.object(service, "lock", new_callable=threading.Lock):
            together(service.add, service.flush, pause=0.05)

    def test_correct_lock_of_a_module_of_the_project():
        service = statistics.Service()
        together(service.add, service.flush, pause=0.05)

    def test_racy_split_in_a_module_of_the_project():
        cache = statistics.Cache()
        together(cache.fill, cache.fill, pause=0.05)
    """
    result = run(app, test, timeout=60)
    result.assert_outcomes(passed=6, failed=1)
    result.stdout.fnmatch_lines(["*split-lock check-then-act race on dict*"])


def test_nothing_is_recorded_for_the_lock_of_each_future(run: Run) -> None:
    app = """
    from concurrent.futures import Future

    class Page:
        hits = 0

        def hit(self):
            self.hits += 1

    class Counted(Future):
        hits = 0

        def hit(self):
            with self._condition:
                self.hits += 1
    """
    test = """
    from concurrent.futures import ThreadPoolExecutor, as_completed, wait
    from frayed import runtime

    def test_correct_wait_for_many(monkeypatch):
        with ThreadPoolExecutor(4) as pool:
            jobs = [pool.submit(app.Page) for _ in range(100)]
        taken, acquired = [], runtime.acquired

        def count(channel):
            taken.append(channel)
            acquired(channel)

        monkeypatch.setattr(runtime, "acquired", count)
        wait(jobs)
        for job in as_completed(jobs):
            job.result().hit()
        assert len(taken) < len(jobs)

    def test_correct_lock_of_a_subclass_of_future():
        job = app.Counted()
        together(job.hit, job.hit, pause=0.05)

    def test_racy_tasks_whose_futures_are_waited_for():
        page, both = app.Page(), threading.Barrier(2)

        def hit():
            both.wait()
            page.hit()

        with ThreadPoolExecutor(2) as pool:
            wait([pool.submit(hit), pool.submit(hit)])
    """
    result = run(app, test, timeout=60)
    result.assert_outcomes(passed=2, failed=1)
    result.stdout.fnmatch_lines(["*race on Page.hits*"])


def test_a_queue_that_takes_its_own_lock_does_not_order_its_workers(run: Run) -> None:
    app = """
    import queue

    class Page:
        hits = 0

        def hit(self):
            self.hits += 1

    class Counted(queue.Queue):
        taken = 0

        def get(self, *args, **kwargs):
            item = super().get(*args, **kwargs)
            with self.mutex:
                self.taken += 1
            return item

    class Unique(queue.Queue):
        def put(self, item, *args, **kwargs):
            with self.mutex:
                if item in self.queue:
                    return
            super().put(item, *args, **kwargs)
    """
    test = """
    import queue

    @pytest.mark.parametrize("kind", [queue.Queue, app.Counted, app.Unique])
    def test_racy_workers(kind):
        jobs, page = kind(), app.Page()

        def work():
            jobs.get()
            page.hit()
            jobs.task_done()

        together(
            lambda: jobs.put(1), work, lambda: jobs.put(2), work, pause=0.05
        )
    """
    run(app, test, timeout=60).assert_outcomes(failed=3)


def test_what_the_program_runs_under_a_lock_of_threading_is_protected(
    run: Run,
) -> None:
    app = """
    import threading

    class Counter:
        n = 0

        def hit(self):
            self.n += 1

    class Slots(threading.Semaphore):
        added = 0

        def grow(self):
            with self._cond:
                self.added += 1
                self._value += 1
                self._cond.notify()

    class Flag(threading.Event):
        raised = 0

        def bump(self):
            with self._cond:
                self.raised += 1

    class Gate(threading.BoundedSemaphore):
        passed = 0

        def count(self):
            with self._cond:
                self.passed += 1
    """
    test = """
    def arrive(action):
        barrier = threading.Barrier(2, action=action)
        # Two rounds, of which the second has nothing to do with the first
        together(*[barrier.wait] * 4, pause=0.05)

    def test_correct_action_of_a_barrier():
        arrive(app.Counter().hit)

    def test_racy_action_of_a_barrier():
        counter = app.Counter()

        def later():
            time.sleep(0.3)
            counter.hit()

        together(later, lambda: arrive(counter.hit))

    @pytest.mark.parametrize("kind, call", [
        (app.Slots, "grow"), (app.Flag, "bump"), (app.Gate, "count"),
    ])
    def test_correct_subclass(kind, call):
        shared = kind()
        together(getattr(shared, call), getattr(shared, call), pause=0.05)

    def test_racy_after_the_lock_of_a_subclass():
        slots, counter = app.Slots(), app.Counter()

        def work():
            slots.grow()
            counter.hit()

        together(work, work, pause=0.05)
    """
    result = run(app, test, timeout=60)
    result.assert_outcomes(passed=4, failed=2)
    result.stdout.fnmatch_lines(["*race on Counter.n*"])


def test_a_lock_released_without_stack_left_is_reported_as_a_fault(run: Run) -> None:
    app = """
    import threading

    class Tree:
        n = 0

        def __init__(self, lock):
            self.lock = lock

        def deep(self):
            with self.lock:
                self.n += 1
            self.deep()

        def hit(self):
            with self.lock:
                self.n += 1
    """
    test = """
    @pytest.mark.parametrize("lock", [threading.Lock, threading.RLock])
    def test_correct(lock):
        tree = app.Tree(lock())

        def deep():
            try:
                tree.deep()
            except RecursionError:
                pass

        together(deep, tree.hit, pause=0.05)
    """
    result = run(app, test, timeout=60, incomplete=True)
    # Whether an event is lost depends on where the stack ends. A run that reports
    # this correct code has to say that the analysis is incomplete.
    if "analysis is incomplete" in result.stdout.str():
        result.stdout.fnmatch_lines(LOST, consecutive=True)
    else:
        assert result.ret == 0


def test_a_lock_that_could_not_be_taken_is_not_held_for_ever(run: Run) -> None:
    app = """
    import threading

    freed = []

    class Conn:
        def __del__(self):
            freed.append(1)

    def fill(kept):
        if "a" not in kept:
            kept["a"] = Conn()

    class Box:
        def __init__(self):
            self.lock = threading.RLock()

        def walk(self):
            with self.lock:
                self.walk()
    """
    test = """
    def fill():
        idle = threading.Event()
        thread = threading.Thread(target=idle.wait)
        thread.start()  # so that frayed records
        app.fill({})
        idle.set()
        thread.join()

    def test_correct_stack_that_runs_out_while_locks_are_taken():
        box = app.Box()
        with box.lock:
            pass
        with pytest.raises(RecursionError):
            box.walk()

    def test_correct_fill():
        fill()

    def test_correct_finalizer_ran_when_its_test_ended():
        assert app.freed == [1]
    """
    result = run(app, test, timeout=60, incomplete=True)
    result.assert_outcomes(passed=3)
    result.stdout.fnmatch_lines(LOST, consecutive=True)


def test_an_exception_as_a_wait_lets_go_of_the_lock_is_the_programs_own(
    run: Run,
) -> None:
    test = """
    from frayed import runtime

    class Ring(BaseException):
        pass

    # As if a signal handler raised in frayed's part of `wait`.
    @pytest.mark.parametrize("make", [threading.Lock, threading.RLock])
    def test_correct(make, monkeypatch):
        condition = threading.Condition(make())
        releasing = runtime.releasing

        def ring(channel):
            monkeypatch.setattr(runtime, "releasing", releasing)
            raise Ring

        with pytest.raises(Ring):
            with condition:
                monkeypatch.setattr(runtime, "releasing", ring)
                condition.wait(0.01)
        assert condition.acquire(blocking=False)
        condition.release()
    """
    run("", test, timeout=60).assert_outcomes(passed=2)


def test_a_call_that_no_python_code_makes(run: Run) -> None:
    test = """
    import _thread, queue, sys

    @pytest.mark.parametrize("what", [
        lambda: threading.Lock,
        lambda: threading._CRLock,  # what `threading.RLock` makes its locks with
        lambda: threading.Lock().acquire,
        lambda: queue.Queue().mutex.acquire,
        lambda: threading.Event,
        lambda: queue.Queue,
        lambda: queue.SimpleQueue,
    ], ids=["Lock", "RLock", "acquire", "mutex", "Event", "Queue", "SimpleQueue"])
    def test_correct(what, monkeypatch):
        failed = []
        monkeypatch.setattr(sys, "unraisablehook", failed.append)
        _thread.start_joinable_thread(what()).join()
        assert not failed, failed[0].exc_value
    """
    result = run("", test, timeout=60)
    result.assert_outcomes(passed=7)
    assert "analysis is incomplete" not in result.stdout.str()


def test_a_shutdown_that_is_seen_under_the_queues_lock_comes_first(run: Run) -> None:
    test = """
    import queue

    @pytest.mark.parametrize("looks", [True, False], ids=["correct", "racy"])
    def test_shutdown(looks):
        jobs, counter = queue.Queue(), app.Counter()

        def end():
            counter.hit()
            jobs.shutdown()

        def look():
            if looks:
                with jobs.mutex:
                    assert jobs.is_shutdown
            counter.hit()

        together(end, look, pause=0.05)
    """
    result = run(TAKES, test, timeout=60)
    result.assert_outcomes(passed=1, failed=1)
    result.stdout.fnmatch_lines(["FAILED test_app.py::test_shutdown?racy*"])


def test_the_lock_of_a_bare_condition_is_the_programs(run: Run) -> None:
    test = """
    def test_correct_ordered_by_a_condition_alone():
        counter, lock = app.Counter(), threading.Condition()

        def first():
            counter.hit()
            with lock:
                pass

        def second():
            with lock:
                pass
            counter.hit()

        together(first, second, pause=0.05)
    """
    run(TAKES, test, timeout=60).assert_outcomes(passed=1)


PARTS = """
import collections, queue, threading

class Counter:
    n = 0

    def hit(self):
        self.n += 1

class Recent(collections.deque):
    added = looked = taken = 0

    def append(self, item):
        self.added += 1
        super().append(item)

    def popleft(self):
        self.taken += 1
        return super().popleft()

    def __len__(self):
        self.looked += 1
        return super().__len__()

class Recording(queue.Queue):
    def _init(self, maxsize):
        self.queue = Recent()

class Filled(queue.Queue):
    def _init(self, maxsize):
        self.queue = Recent(["a", "b"])

class Waker(threading.Condition):
    woken = 0

    def notify(self, n=1):
        self.woken += 1
        super().notify(n)
"""


def test_the_programs_own_parts_of_a_queue_are_protected_by_its_lock(run: Run) -> None:
    # Its container and its condition run under the lock, also in a plain queue.
    test = """
    import queue

    @pytest.mark.parametrize("limit", [0, 5])
    def test_correct_own_container(limit):
        jobs = app.Recording(limit)
        together(lambda: jobs.put(1), lambda: jobs.put(2), pause=0.05)

    def test_correct_get_of_what_init_left_there():
        jobs = app.Filled()
        together(jobs.get, jobs.get, pause=0.05)

    def set_from_outside():
        jobs = queue.Queue(5)
        jobs.queue = app.Recent()
        return jobs

    @pytest.mark.parametrize("look", ["qsize", "empty", "full"])
    @pytest.mark.parametrize("make", [lambda: app.Recording(5), set_from_outside])
    def test_correct_look_at_an_own_container(make, look):
        jobs = make()
        together(getattr(jobs, look), getattr(jobs, look), pause=0.05)

    @pytest.mark.parametrize("limit", [0, 5])
    def test_correct_container_set_from_outside(limit):
        jobs = queue.Queue(limit)
        jobs.queue = app.Recent()
        together(lambda: jobs.put(1), lambda: jobs.put(2), pause=0.05)

    @pytest.mark.parametrize("limit", [0, 5])
    def test_correct_own_condition(limit):
        jobs = queue.Queue(limit)
        jobs.not_empty = app.Waker(jobs.mutex)
        together(lambda: jobs.put(1), lambda: jobs.put(2), pause=0.05)

    def test_racy_count_without_the_lock():
        jobs = app.Recording()
        together(lambda: jobs.put(1), lambda: jobs.queue.append(2), pause=0.05)
    """
    result = run(PARTS, test, timeout=60)
    result.assert_outcomes(passed=13, failed=1)
    result.stdout.fnmatch_lines(["FAILED test_app.py::test_racy*"])


def test_an_own_condition_of_a_queue_is_protected_by_its_lock(run: Run) -> None:
    # Each part can be the only one that runs the program's code under the lock. All of
    # them count there, so each test that is correct would else be reported.
    app = """
    import queue, threading

    class Counting(threading.Condition):
        woken = waited = 0

        def notify(self, n=1):
            self.woken += 1
            super().notify(n)

        def notify_all(self):
            self.woken += 1
            super().notify_all()

        def wait(self, timeout=None):
            self.waited += 1
            return super().wait(timeout)

    class Relay:
        # Stands in for `not_empty` and is no `Condition`. A `put` only notifies it.
        woken = 0

        def notify(self, n=1):
            self.woken += 1

    class Handled(queue.Queue):
        def __init__(self, maxsize=0):
            super().__init__(maxsize)
            self.not_full = Counting(self.mutex)

    def bump(part):
        part.woken += 1
    """
    test = """
    import queue, threading, time

    def with_own(name, limit=0):
        jobs = queue.Queue(limit)
        setattr(jobs, name, app.Counting(jobs.mutex))
        return jobs

    @pytest.mark.parametrize("make", [
        lambda: with_own("not_full"), lambda: with_own("not_full", 5), app.Handled,
    ])
    def test_correct_get_notifies_not_full(make):
        jobs = make()
        jobs.put(1)
        jobs.put(2)
        together(jobs.get, jobs.get, pause=0.05)

    def test_correct_put_waits_for_not_full():
        jobs = with_own("not_full", 1)
        jobs.put(0)
        threads = [threading.Thread(target=jobs.put, args=(i,)) for i in (1, 2)]
        for thread in threads:
            thread.start()
            time.sleep(0.05)
        for _ in range(3):
            jobs.get()
        for thread in threads:
            thread.join()

    @pytest.mark.parametrize("limit", [0, 5])
    def test_correct_task_done_notifies_all_tasks_done(limit):
        jobs = with_own("all_tasks_done", limit)
        jobs.put(1)

        def work():
            jobs.get()
            jobs.task_done()

        together(work, lambda: (jobs.put(2), work()), pause=0.05)

    def test_correct_join_waits_for_all_tasks_done():
        jobs = with_own("all_tasks_done")
        jobs.put(1)
        finish = lambda: (jobs.get(), jobs.task_done())
        together(jobs.join, jobs.join, finish, pause=0.05)

    @pytest.mark.parametrize("limit", [0, 5])
    def test_correct_get_waits_for_not_empty_before_any_put(limit):
        jobs = with_own("not_empty", limit)
        put = lambda: (jobs.put(1), jobs.put(2))
        together(jobs.get, jobs.get, put, pause=0.05)

    @pytest.mark.parametrize("limit", [0, 5])
    def test_correct_shutdown_before_any_put(limit):
        jobs = with_own("not_empty", limit)
        together(jobs.shutdown, jobs.shutdown, pause=0.05)

    def test_correct_condition_class_replaced_before_the_queue_is_made(monkeypatch):
        with monkeypatch.context() as patch:
            patch.setattr(threading, "Condition", app.Counting)
            jobs = queue.Queue()
        put = lambda: (jobs.put(1), jobs.put(2))
        together(jobs.get, jobs.get, put, pause=0.05)

    def test_correct_stand_in_that_is_no_condition():
        jobs = queue.Queue()
        jobs.not_empty = app.Relay()
        together(lambda: jobs.put(1), lambda: jobs.put(2), pause=0.05)

    def test_racy_own_condition_used_without_the_lock():
        jobs = with_own("not_full")
        jobs.put(1)
        together(jobs.get, lambda: app.bump(jobs.not_full), pause=0.05)
    """
    result = run(app, test, timeout=60)
    result.assert_outcomes(passed=13, failed=1)
    result.stdout.fnmatch_lines(["FAILED test_app.py::test_racy*"])


def test_making_a_queue_runs_no_code_of_the_program(run: Run) -> None:
    app = """
    import queue

    class Lazy:
        # Stands in for a value that is made on first use, and passes `__module__` on,
        # as the proxies of some packages do.
        def __init__(self, make):
            self._make = make

        @property
        def __module__(self):
            return self._make().__module__

    class Bound:
        # A method that can only be looked up on a queue
        def __init__(self, method):
            self.method = method

        def __get__(self, jobs, owner):
            if jobs is None:
                raise ConnectionError
            return self.method.__get__(jobs)

    def connect():
        raise ConnectionError

    class Rows(queue.Queue):
        database = Lazy(connect)

    class Looked(queue.Queue):
        _put = Bound(queue.Queue._put)

    class Jobs(queue.Queue):
        pass
    """
    test = """
    import sys

    @pytest.mark.parametrize("make", [app.Rows, app.Looked])
    def test_correct_class_whose_attributes_run_code(make):
        jobs = make()
        jobs.put(1)
        assert jobs.get() == 1

    def test_correct_class_that_changes_while_a_queue_is_made():
        added = []

        # What another thread can do at any moment, here between any two lines.
        def change(frame, event, arg):
            if "_runs_no_code_of_the_programs" in frame.f_code.co_qualname:
                setattr(app.Jobs, f"added_{len(added)}", 0)
                added.append(event)
            return change

        before = sys.gettrace()
        sys.settrace(change)
        try:
            app.Jobs()
        finally:
            sys.settrace(before)
        assert added
    """
    run(app, test, timeout=60).assert_outcomes(passed=3)


def test_a_lost_notification_is_reported(run: Run) -> None:
    test = """
    import threading
    from frayed import runtime

    def lost(*args, **kwargs):
        raise RecursionError

    @pytest.mark.parametrize("notify", ["notify", "notify_all"])
    def test_correct(notify, monkeypatch):
        ready = threading.Condition()
        with ready, monkeypatch.context() as patch:
            patch.setattr(runtime, "sending", lost)
            getattr(ready, notify)()
        assert runtime.faults()
    """
    result = run("", test, timeout=60, incomplete=True)
    result.assert_outcomes(passed=2)
    result.stdout.fnmatch_lines(LOST, consecutive=True)


def test_what_the_program_runs_in_a_put_is_handed_over(run: Run) -> None:
    app = """
    class Job:
        compared = 0

        def __init__(self, rank):
            self.rank = rank

        def __lt__(self, other):
            self.compared += 1
            return self.rank < other.rank

    class Broken(Job):
        def __lt__(self, other):
            raise TypeError("can't compare")
    """
    test = """
    import queue

    @pytest.mark.parametrize("limit", [0, 5])
    def test_correct_compared_while_put(limit):
        jobs = queue.PriorityQueue(limit)

        def give():
            jobs.put(app.Job(2))
            jobs.put(app.Job(1))

        def take():
            for job in (jobs.get(), jobs.get()):
                job.compared += 1

        together(give, take, pause=0.05)

    def test_correct_put_that_raised_with_the_item_in():
        jobs = queue.PriorityQueue()

        def give():
            jobs.put(app.Job(1))
            broken = app.Broken(2)
            broken.compared += 1
            with pytest.raises(TypeError):
                jobs.put(broken)

        def take():
            for job in (jobs.get(), jobs.get()):
                job.compared += 1

        together(give, take, pause=0.05)

    def test_racy_changed_after_put():
        jobs = queue.PriorityQueue()

        def give():
            job = app.Job(1)
            jobs.put(job)
            job.compared += 1

        def take():
            jobs.get().compared += 1

        together(give, take, pause=0.05)
    """
    result = run(app, test, timeout=60)
    result.assert_outcomes(passed=3, failed=1)
    result.stdout.fnmatch_lines(["FAILED test_app.py::test_racy*"])


def test_a_hand_over_is_not_passed_on_twice(run: Run) -> None:
    app = """
    import queue

    class Page:
        hits = 0

        def hit(self):
            self.hits += 1

    class Batches(queue.Queue):
        # `put` takes a list and wakes a reader for each page of it.
        between = staticmethod(lambda: None)

        def _put(self, pages):
            for page in pages:
                page.hit()
                self.queue.append(page)
                self.not_empty.notify()
                self.between()
    """
    test = """
    import _thread
    from frayed import runtime

    def gate():  # unknown to frayed, so it orders nothing
        lock = _thread.allocate_lock()
        lock.acquire()
        return lock

    @pytest.mark.parametrize("others", [0, 1])
    def test_correct(others, monkeypatch):
        jobs, pages = app.Batches(), [app.Page(), app.Page()]
        prepared, done, begun = gate(), gate(), []

        def other():
            jobs.put([])
            done.release()

        def between():
            # Once, after the first page: another `put` begins and waits for the lock.
            if others and not begun:
                begun.append(threading.Thread(target=other))
                begun[0].start()
                assert prepared.acquire(timeout=5)

        preparing = runtime.preparing

        def noted(channel):
            result = preparing(channel)
            if threading.current_thread() in begun:
                prepared.release()
            return result

        def read():
            if others:
                assert done.acquire(timeout=5)
            for _ in pages:
                jobs.get().hit()

        monkeypatch.setattr(runtime, "preparing", noted)
        jobs.between = between
        together(lambda: jobs.put(pages), read)
        for thread in begun:
            thread.join()

    def test_racy_changed_after_put():
        jobs, page, given = app.Batches(), app.Page(), gate()

        def give():
            jobs.put([page])
            page.hit()
            given.release()

        def take():
            assert given.acquire(timeout=5)
            jobs.get().hit()

        together(take, give)
    """
    result = run(app, test, timeout=60)
    result.assert_outcomes(passed=2, failed=1)
    result.stdout.fnmatch_lines(["FAILED test_app.py::test_racy*"])


def test_a_function_named_after_one_of_queue_is_not_taken_for_it(run: Run) -> None:
    app = """
    import functools, queue

    class Counter:
        n = 0

        def hit(self):
            self.n += 1

    class Counted(queue.Queue):
        taken = 0

        @functools.wraps(queue.Queue.get)
        def get(self, *args, **kwargs):
            item = super().get(*args, **kwargs)
            with self.mutex:
                self.taken += 1
            return item

    class Drain(queue.Queue):
        @functools.wraps(queue.Queue.get)
        def get_all(self):
            with self.mutex:
                items = list(self.queue)
                self.queue.clear()
            return items

    class Peeked(queue.Queue):
        peeks = 0

        @property
        @functools.wraps(queue.Queue.qsize)
        def size(self):
            with self.mutex:
                self.peeks += 1
                return len(self.queue)
    """
    test = """
    def test_correct_count_under_the_lock():
        jobs = app.Counted()
        jobs.put(1)
        jobs.put(2)
        together(jobs.get, jobs.get, pause=0.05)

    def test_correct_count_in_a_property():
        jobs = app.Peeked()
        together(lambda: jobs.size, lambda: jobs.size, pause=0.05)

    def test_correct_received_under_the_lock():
        jobs, counter = app.Drain(), app.Counter()

        def give():
            counter.hit()
            jobs.put(counter)

        def take():
            for each in jobs.get_all():
                each.hit()

        together(give, take, pause=0.05)

    def test_racy_count_without_the_lock():
        jobs = app.Counted()
        jobs.put(1)

        def count():
            jobs.taken += 1

        together(jobs.get, count, pause=0.05)
    """
    result = run(app, test, timeout=60)
    result.assert_outcomes(passed=3, failed=1)
    result.stdout.fnmatch_lines(["FAILED test_app.py::test_racy*"])


def test_a_lost_event_of_a_queue_is_reported(run: Run) -> None:
    test = """
    import queue
    from frayed import runtime

    def lost(*args, **kwargs):
        raise RecursionError

    def limited():
        return queue.Queue(1)

    def filled(make=queue.Queue):
        jobs = make()
        jobs.put(1)
        return jobs

    def simple():
        return filled(queue.SimpleQueue)

    def shut():
        jobs = queue.Queue()
        jobs.shutdown()
        return jobs

    # A queue, the event that finds no stack, and the call that sends it.
    CASES = [
        (queue.Queue, "sending", lambda jobs: jobs.put(1)),
        (limited, "preparing", lambda jobs: jobs.put(1)),
        (limited, "passing", lambda jobs: jobs.put(1)),
        (filled, "received", lambda jobs: jobs.get()),
        (filled, "sending", lambda jobs: jobs.task_done()),
        (queue.Queue, "sending", lambda jobs: jobs.shutdown()),
        (shut, "received", lambda jobs: pytest.raises(queue.ShutDown, jobs.get)),
        (shut, "received", lambda jobs: pytest.raises(queue.ShutDown, jobs.put, 1)),
        (queue.SimpleQueue, "sending", lambda jobs: jobs.put(1)),
        (queue.SimpleQueue, "sending", lambda jobs: jobs.put_nowait(1)),
        (simple, "received", lambda jobs: jobs.get()),
        (simple, "received", lambda jobs: jobs.get_nowait()),
    ]

    @pytest.mark.parametrize("make, event, call", CASES)
    def test_lost(make, event, call, monkeypatch):
        jobs, known = make(), len(runtime.faults())
        with monkeypatch.context() as patch:
            patch.setattr(runtime, event, lost)
            call(jobs)
        assert len(runtime.faults()) > known
    """
    result = run("", test, timeout=60, incomplete=True)
    result.assert_outcomes(passed=12)
    result.stdout.fnmatch_lines(LOST, consecutive=True)


def test_a_queue_of_the_programs_own_holds_its_lock_after_a_wait(run: Run) -> None:
    app = """
    import queue

    class Counted(queue.Queue):
        added = 0

        def _put(self, item):
            self.added += 1  # under the queue's lock
            super()._put(item)
    """
    test = """
    def test_correct_puts_that_wait_for_room():
        jobs = app.Counted(1)
        jobs.put(0)
        puts = [threading.Thread(target=jobs.put, args=(n,)) for n in (1, 2)]
        for put in puts:
            put.start()
        while len(jobs.not_full._waiters) < 2:
            time.sleep(0.01)
        for _ in range(3):
            jobs.get()
        for put in puts:
            put.join()
    """
    run(app, test, timeout=60).assert_outcomes(passed=1)


def test_a_get_that_waits_leaves_nothing_behind_on_its_lock(run: Run) -> None:
    # Else frayed would think that whoever takes the lock next never lets go of it.
    test = """
    import _thread, queue

    def test_racy_after_the_lock_was_taken_while_a_get_waits():
        jobs, counter = queue.Queue(), app.Counter()
        getter = threading.Thread(target=jobs.get)
        getter.start()
        taken = _thread.allocate_lock()  # unknown to frayed, so it orders nothing
        taken.acquire()

        def outside():
            while not jobs.not_empty._waiters:
                time.sleep(0.01)
            with jobs.mutex:
                pass
            taken.release()
            counter.hit()

        def inside():
            assert taken.acquire(timeout=5)
            with jobs.mutex:
                counter.hit()

        together(outside, inside)
        jobs.put(1)
        getter.join()
    """
    run(TAKES, test, timeout=60).assert_outcomes(failed=1)


def test_a_put_replaced_on_one_queue_is_protected_by_its_lock(run: Run) -> None:
    app = """
    class Log:
        n = 0

        def note(self):
            self.n += 1
    """
    test = """
    import queue

    def noting(jobs, log):
        put = jobs._put

        def noted(item):
            log.note()
            put(item)

        return noted

    def test_correct(monkeypatch):
        jobs, log = queue.Queue(), app.Log()
        monkeypatch.setattr(jobs, "_put", noting(jobs, log))
        together(lambda: jobs.put(1), lambda: jobs.put(2), pause=0.05)

    def test_racy_note_without_the_lock(monkeypatch):
        jobs, log = queue.Queue(), app.Log()
        monkeypatch.setattr(jobs, "_put", noting(jobs, log))
        together(lambda: jobs.put(1), log.note, pause=0.05)
    """
    result = run(app, test, timeout=60)
    result.assert_outcomes(passed=1, failed=1)
    result.stdout.fnmatch_lines(["FAILED test_app.py::test_racy*"])

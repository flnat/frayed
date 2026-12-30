"""Tasks of a pool are compared, whether one worker runs them or two.

A task is in order with those before it on its worker only if it reaches what belongs to
that worker. No schedule depends on luck: where two tasks have to run on one worker, the
other workers are held, and where two threads have to take turns, one of them sleeps,
which hands nothing over.
"""

import re
from textwrap import dedent

import pytest

from tests.conftest import Run

APP = """
import contextlib, threading, time
from concurrent.futures import ThreadPoolExecutor

PAUSE = 0.02

class Counter:
    def __init__(self):
        self.n = 0

    def hit(self):
        self.n += 1

class Box:
    def __init__(self):
        self.value = None

def noop():
    pass

def side_by_side(*targets, pause=PAUSE):
    threads = [threading.Thread(target=target) for target in targets]
    for thread in threads:
        thread.start()
        time.sleep(pause)
    for thread in threads:
        thread.join()

@contextlib.contextmanager
def one_free(workers=2, **kwargs):
    '''A pool of which all workers but one are held, so that the tasks run on it.'''
    gate = threading.Event()
    pool = ThreadPoolExecutor(workers, **kwargs)
    for _ in range(workers - 1):
        pool.submit(gate.wait, 30)
    try:
        yield pool
    finally:
        gate.set()
        pool.shutdown()

def on_one_worker(*tasks, **kwargs):
    with one_free(**kwargs) as pool:
        for future in [pool.submit(task) for task in tasks]:
            future.result()
"""


@pytest.fixture
def judged(run: Run, monkeypatch: pytest.MonkeyPatch) -> Run:
    """Run `tests`: exactly those whose name starts with `test_racy` are reported,
    with each of their parameters.
    """
    monkeypatch.setenv("COLUMNS", "300")

    def judged(tests: str, app: str = APP, *options: str) -> pytest.RunResult:
        tests = dedent(tests)
        # With a line in the summary for each test that passes, too
        test = "from app import *\n" + tests
        result = run(app, test, "-rfp", *options, timeout=60)
        shown = result.stdout.str()
        ran = re.findall(
            r"^(PASSED|FAILED) test_app\.py::(\S+)(?: - (.*))?$", shown, re.M
        )
        defined = set(re.findall(r"^def (test_\w+)", tests, re.M))
        assert {name.partition("[")[0] for _, name, _ in ran} == defined, shown
        for outcome, name, why in ran:
            assert (outcome == "FAILED") == name.startswith("test_racy"), shown
            assert outcome == "PASSED" or why.startswith("Failed: frayed:"), shown
        outcomes = result.parseoutcomes()
        assert outcomes.keys() <= {"passed", "failed", "warnings"}, shown
        assert len(ran) == sum(outcomes.get(k, 0) for k in ("passed", "failed")), shown
        return result

    return judged


# TSK-01


def test_tasks_of_one_worker_are_compared(judged: Run) -> None:
    judged(
        """
        def test_racy_two_quick_tasks():
            c = Counter()
            with ThreadPoolExecutor(4) as pool:
                first, second = pool.submit(c.hit), pool.submit(c.hit)
                first.result(), second.result()

        def test_racy_two_tasks_on_one_worker():
            c = Counter()
            on_one_worker(c.hit, c.hit)

        def test_locked():
            c, lock = Counter(), threading.Lock()

            def hit():
                with lock:
                    c.n += 1

            on_one_worker(hit, hit)

        def test_racy_split_lock():
            c, lock = Counter(), threading.Lock()

            def hit():
                with lock:
                    n = c.n
                with lock:
                    c.n = n + 1

            on_one_worker(hit, hit)

        def test_racy_check_then_act():
            box = Box()

            def make():
                if box.value is None:
                    box.value = object()

            on_one_worker(make, make)

        COUNTS = {"x": 0}

        def test_racy_global_dict():
            def hit():
                COUNTS["x"] += 1

            on_one_worker(hit, hit)

        def test_racy_map():
            c = Counter()
            with one_free() as pool:
                list(pool.map(lambda _: c.hit(), range(2)))

        def test_racy_two_done_callbacks():
            c, gate = Counter(), threading.Event()
            with one_free() as pool:
                made = [pool.submit(gate.wait, 30), pool.submit(noop)]
                for future in made:
                    future.add_done_callback(lambda _: c.hit())
                gate.set()

        def test_racy_two_children_of_a_task():
            c = Counter()

            def parent(pool):
                for child in [pool.submit(c.hit), pool.submit(c.hit)]:
                    child.result()

            with ThreadPoolExecutor(3) as pool:
                pool.submit(parent, pool).result()

        def test_racy_tasks_that_log():
            import logging
            c = Counter()

            def hit():
                logging.getLogger("tasks").warning("counting")
                c.hit()

            on_one_worker(hit, hit)

        def test_racy_two_kinds_far_apart():
            c = Counter()

            def reset():
                c.n = 0

            def other():
                Counter().hit()

            on_one_worker(c.hit, *[other] * 9, reset)

        def test_racy_another_kind_between_two_of_one():
            c = Counter()

            def other():
                Counter().hit()

            on_one_worker(c.hit, other, c.hit)

        def test_racy_ordered_tasks_between_two_racy_ones():
            c = Counter()
            with one_free() as pool:
                first = pool.submit(Counter.hit, c)
                for _ in range(15):
                    pool.submit(Counter.hit, Counter()).result()
                second = pool.submit(Counter.hit, c)
                first.result(), second.result()

        def test_racy_two_functions_through_to_thread():
            import asyncio
            c = Counter()

            def add():
                c.n += 1

            def other():
                Counter().hit()

            async def main():
                loop, ready = asyncio.get_running_loop(), threading.Event()
                with one_free() as pool:
                    loop.set_default_executor(pool)
                    pool.submit(ready.wait, 30)  # until all have been submitted
                    loop.call_later(PAUSE, ready.set)
                    tasks = map(asyncio.to_thread, [add, other, add])
                    await asyncio.gather(*tasks)

            asyncio.run(main())

        def test_racy_after_a_task_inside_a_task():
            from concurrent.futures import Future
            from concurrent.futures.thread import WorkerContext, _WorkItem
            c = Counter()

            def helping():
                item = _WorkItem(Future(), (noop, (), {}))
                item.run(WorkerContext(None, ()))
                c.n += 1

            on_one_worker(helping, c.hit)

        def test_missed_runs_of_one_function_two_apart():
            from functools import partial
            x, y = Counter(), Counter()

            def add(counter):
                counter.n += 1

            on_one_worker(partial(add, x), partial(add, y), partial(add, x))
        """
    )


# TSK-02, TSK-03, TSK-07


def test_threads_that_share_a_pool_are_compared(judged: Run) -> None:
    judged(
        """
        from concurrent.futures import InterpreterPoolExecutor

        def test_racy_shared_executor():
            c = Counter()
            with ThreadPoolExecutor(4) as pool:

                def first():
                    c.hit()
                    pool.submit(noop).result()

                def second():
                    pool.submit(noop).result()
                    c.hit()

                side_by_side(first, second)

        def test_racy_shared_interpreter_pool():
            c = Counter()
            with InterpreterPoolExecutor(2) as pool:

                def first():
                    c.hit()
                    pool.submit(pow, 2, 3).result()

                def second():
                    pool.submit(pow, 2, 3).result()
                    c.hit()

                side_by_side(first, second, pause=PAUSE * 8)

        def test_racy_task_on_a_worker_started_in_the_middle_of_a_sequence():
            c, gate = Counter(), threading.Event()

            def hold_the_first():
                if threading.current_thread().name.endswith("_0"):
                    gate.wait(30)

            def reset():
                c.n = 0

            with ThreadPoolExecutor(
                2, thread_name_prefix="w", initializer=hold_the_first
            ) as pool:
                other = threading.Thread(target=lambda: pool.submit(reset))
                other.start()
                other.join()  # `reset` waits in the queue: the only worker is held
                n = c.n
                pool.submit(noop).result()  # starts the second, which runs `reset` too
                c.n = n + 1
                gate.set()

        def test_racy_task_of_another_thread_inside_a_sequence():
            box = Box()

            def load():
                box.value = 1

            with ThreadPoolExecutor(2) as pool:

                def check():
                    if box.value is None:
                        time.sleep(PAUSE * 2)
                        box.value = 2

                side_by_side(check, lambda: pool.submit(load).result())

        def test_racy_task_and_its_submitter():
            c = Counter()
            with ThreadPoolExecutor(2) as pool:
                future = pool.submit(c.hit)
                time.sleep(PAUSE)
                c.hit()
                future.result()

        @pytest.mark.parametrize("before", [False, True], ids=["new", "there"])
        def test_submit_and_wait_inside_a_sequence(before):
            box = Box()

            def load():
                box.value = 1

            with ThreadPoolExecutor(1) as pool:
                if before:
                    pool.submit(noop).result()
                if box.value is None:
                    pool.submit(load).result()
                    box.value = 2

        def test_threads_with_tasks_and_objects_of_their_own():
            with ThreadPoolExecutor(2) as pool:

                def use():
                    c = Counter()
                    pool.submit(c.hit).result()
                    c.hit()

                side_by_side(use, use)
        """
    )


# TSK-04

# Not analysed, as it is outside the root directory
PERTHREAD = """
import threading

_local = threading.local()

def stats(make):
    found = getattr(_local, "stats", None)
    if found is None:
        found = _local.stats = make()
    return found
"""

# Imported before frayed starts, as a plugin that is loaded first
EARLY = """
import threading

class Context(threading.local):
    stats = None

context = Context()
"""


def test_what_only_the_worker_can_reach_is_not_reported(
    judged: Run,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    outside = tmp_path_factory.mktemp("libraries")
    (outside / "perthread.py").write_text(PERTHREAD)
    (outside / "early.py").write_text(EARLY)
    monkeypatch.setenv("PYTHONPATH", str(outside))
    judged(
        """
        import asyncio, contextvars, decimal, perthread, early, warnings

        local = threading.local()

        def test_local_made_on_first_use():
            def use():
                stats = getattr(local, "stats", None)
                if stats is None:
                    stats = local.stats = Counter()
                stats.hit()

            on_one_worker(use, use, use)

        def test_local_made_by_the_initializer():
            conns = threading.local()

            def connect():
                conns.conn = Counter()

            def use():
                conns.conn.hit()

            on_one_worker(use, use, initializer=connect)

        def test_subclass_of_local():
            class Context(threading.local):
                def __init__(self):
                    self.stats = Counter()

            context = Context()

            def use():
                context.stats.hit()

            on_one_worker(use, use)

        def test_subclass_made_before_frayed():
            def use():
                if early.context.stats is None:
                    early.context.stats = Counter()
                early.context.stats.hit()

            on_one_worker(use, use)

        def test_local_of_the_thread_module():
            from _thread import _local
            conns = _local()

            def use():
                if not hasattr(conns, "conn"):
                    conns.conn = Counter()
                conns.conn.hit()

            on_one_worker(use, use)

        def test_local_in_a_library():
            def use():
                perthread.stats(Counter).hit()

            on_one_worker(use, use)

        def test_objects_of_the_initializer_summed_later():
            conns, made = threading.local(), []

            def connect():
                conns.conn = Counter()
                made.append(conns.conn)

            def use():
                conns.conn.hit()

            on_one_worker(use, use, initializer=connect)
            for conn in made:
                conn.hit()

        def test_dict_by_get_ident():
            per = {}

            def use():
                per.setdefault(threading.get_ident(), Counter()).n += 1

            on_one_worker(use, use)

        def test_dict_by_get_ident_imported_by_name():
            from _thread import get_ident
            per = {}

            def use():
                key = get_ident()
                if key not in per:
                    per[key] = Counter()
                per[key].hit()

            on_one_worker(use, use)

        def test_get_ident_as_a_class_attribute():
            class Cache:
                ident = threading.get_ident
                native = threading.get_native_id

            per, cache = {}, Cache()

            def use():
                per.setdefault((cache.ident(), cache.native()), Counter()).n += 1

            on_one_worker(use, use)

        def test_dict_by_thread_name():
            per = {}

            def connect():
                per[threading.current_thread().name] = Counter()

            def use():
                per[threading.current_thread().name].hit()

            on_one_worker(use, use, initializer=connect)

        def test_dict_by_thread_name_under_the_old_name():
            per = {}

            def use():
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore")
                    name = threading.currentThread().name
                per.setdefault(name, Counter()).n += 1

            on_one_worker(use, use)

        def test_local_written_in_python():
            from _threading_local import local
            conns = local()

            def use():
                if not hasattr(conns, "conn"):
                    conns.conn = Counter()
                conns.conn.hit()

            on_one_worker(use, use)

        def test_attribute_of_the_current_thread():
            def use():
                me = threading.current_thread()
                if not hasattr(me, "stats"):
                    me.stats = Counter()
                me.stats.hit()

            on_one_worker(use, use)

        cache = contextvars.ContextVar("cache")

        def test_context_variable_set_by_a_task():
            def use():
                stats = cache.get(None)
                if stats is None:
                    stats = Counter()
                    cache.set(stats)
                stats.hit()

            on_one_worker(use, use, use)

        def test_context_variable_set_by_the_initializer():
            stats = contextvars.ContextVar("stats")

            def use():
                stats.get().hit()

            on_one_worker(use, use, initializer=lambda: stats.set(Counter()))

        def test_event_loop_of_the_worker():
            def connect():
                asyncio.set_event_loop(asyncio.new_event_loop())

            def use():
                loop = asyncio.get_event_loop()
                loop.served = getattr(loop, "served", 0) + 1

            def close():
                asyncio.get_event_loop().close()

            on_one_worker(use, use, close, initializer=connect)

        def test_decimal_context_of_the_worker():
            def use():
                context = decimal.getcontext()
                context.prec += 1

            on_one_worker(use, use)
        """,
        APP,
        "-p",
        "early",
    )


# TSK-05


def test_a_pool_of_one_worker_runs_its_tasks_in_order(judged: Run) -> None:
    judged(
        """
        def test_one_worker_as_a_lock():
            c = Counter()
            with ThreadPoolExecutor(1) as pool:

                def use():
                    for future in [pool.submit(c.hit) for _ in range(3)]:
                        future.result()

                side_by_side(use, use)

        def test_what_an_earlier_task_was_given():
            # The one worker owns what it is given. Nothing else orders the threads.
            owned = []
            with ThreadPoolExecutor(1) as owner:

                def give():
                    c = Counter()
                    c.hit()
                    owner.submit(owned.append, c)

                def use():
                    owner.submit(lambda: [c.hit() for c in owned])
                    owner.submit(owned.copy).result()[0].hit()

                side_by_side(give, use)

        def test_missed_threads_that_share_one_worker():
            c = Counter()
            with ThreadPoolExecutor(1) as pool:

                def first():
                    c.hit()
                    pool.submit(noop).result()

                def second():
                    pool.submit(noop).result()
                    c.hit()

                side_by_side(first, second)

        def test_check_then_act_on_one_worker():
            box = Box()

            def make():
                if box.value is None:
                    box.value = object()

            with ThreadPoolExecutor(1) as pool:
                side_by_side(
                    lambda: pool.submit(make).result(),
                    lambda: pool.submit(make).result(),
                )

        def test_racy_only_one_worker_started_of_four():
            c = Counter()
            with ThreadPoolExecutor(4) as pool:
                pool.submit(noop).result()
                first, second = pool.submit(c.hit), pool.submit(c.hit)
                first.result(), second.result()

        def test_racy_one_worker_and_a_write_outside_it():
            c = Counter()
            with ThreadPoolExecutor(1) as pool:
                future = pool.submit(c.hit)
                time.sleep(PAUSE)
                c.hit()
                future.result()
        """
    )


# TSK-06


def test_what_is_ordered_through_the_pool_is_not_reported(judged: Run) -> None:
    judged(
        """
        import asyncio, queue
        from concurrent.futures import as_completed, wait

        def test_map_then_update():
            with one_free() as pool:
                for c in list(pool.map(lambda _: Counter(), range(3))):
                    c.hit()

        def test_as_completed_then_update():
            counters = [Counter(), Counter()]
            with one_free() as pool:
                made = {pool.submit(c.hit): c for c in counters}
                for future in as_completed(made):
                    made[future].hit()

        def test_wait_then_next_stage():
            counters = [Counter(), Counter()]
            with one_free() as pool:
                wait([pool.submit(c.hit) for c in counters])
                wait([pool.submit(c.hit) for c in counters])

        def test_callback_updates_what_its_task_wrote():
            c = Counter()
            with one_free() as pool:
                future = pool.submit(c.hit)
                future.add_done_callback(lambda _: c.hit())

        def test_callback_submits_the_next_stage():
            c, done = Counter(), threading.Event()
            with one_free() as pool:

                def then(_):
                    pool.submit(c.hit).add_done_callback(lambda _: done.set())

                pool.submit(c.hit).add_done_callback(then)
                done.wait(30)

        def test_shutdown_then_update():
            c = Counter()
            with one_free() as pool:
                pool.submit(c.hit)
            c.hit()

        def test_cancel_then_update():
            c, gate = Counter(), threading.Event()
            with ThreadPoolExecutor(1) as pool:
                pool.submit(gate.wait, 30)
                future = pool.submit(c.hit)
                if future.cancel():
                    c.hit()
                gate.set()

        def test_task_submits_and_waits():
            c = Counter()

            def outer(pool):
                c.hit()
                pool.submit(c.hit).result()
                c.hit()

            with ThreadPoolExecutor(2) as pool:
                pool.submit(outer, pool).result()

        def test_semaphore_fed_by_an_earlier_task():
            c, ready = Counter(), threading.Semaphore(0)

            def first():
                c.hit()
                ready.release()

            def second():
                ready.acquire()
                c.hit()

            on_one_worker(first, second)

        def test_queue_fed_by_an_earlier_task():
            jobs = queue.Queue()

            def first():
                made = Counter()
                made.hit()
                jobs.put(made)

            def second():
                jobs.get().hit()

            on_one_worker(first, second)

        def test_event_set_by_an_earlier_task():
            c, ready = Counter(), threading.Event()

            def first():
                c.hit()
                ready.set()

            def second():
                ready.wait(30)
                c.hit()

            on_one_worker(first, second)

        def test_result_given_to_the_next_task():
            with one_free() as pool:

                def make():
                    made = Counter()
                    made.hit()
                    return made

                made = pool.submit(make).result()
                pool.submit(made.hit).result()

        def test_lock_taken_by_one_task_and_released_by_the_next():
            c, lock = Counter(), threading.Lock()

            def take():
                lock.acquire()
                c.hit()

            def release():
                time.sleep(PAUSE * 4)  # until the other thread waits for the lock
                c.hit()
                lock.release()

            def outside():
                time.sleep(PAUSE * 2)  # after `take`
                with lock:
                    c.hit()

            other = threading.Thread(target=outside)
            with one_free() as pool:
                other.start()
                made = [pool.submit(take), pool.submit(release)]
                other.join()
                wait(made)

        def test_finalizer_on_the_worker_after_its_task():
            class Resource:
                def __init__(self, stats):
                    self.stats = stats

                def __del__(self):
                    threads.append(threading.current_thread().name)
                    self.stats.n += 1

            def use(resource):
                resource.stats.n += 1

            stats, threads = [Counter(), Counter()], []
            with one_free(thread_name_prefix="w") as pool:

                # Made on the worker, which also drops the last reference after `use`
                def make():
                    return [pool.submit(use, Resource(s)) for s in stats]

                wait(pool.submit(make).result())
            assert threads == ["w_1", "w_1"], threads

        def test_asyncio_between_two_tasks():
            async def main():
                c, loop = Counter(), asyncio.get_running_loop()
                await loop.run_in_executor(None, c.hit)
                c.hit()
                await asyncio.to_thread(c.hit)

            asyncio.run(main())
        """
    )


# TSK-13


def test_what_a_task_takes_out_of_a_list_deque_or_set(judged: Run) -> None:
    judged(
        """
        from collections import deque

        class Stack(list):
            pass

        def resources(free, take):
            give = free.add if isinstance(free, set) else free.append

            def use():
                conn = take(free)
                conn.hit()
                give(conn)

            with one_free() as pool:
                one, two = pool.submit(use), pool.submit(use)
                one.result(), two.result()

        def test_pop_of_a_list():
            resources([Counter()], lambda free: free.pop())

        def test_pop_at_an_index():
            resources(Stack([Counter()]), lambda free: free.pop(0))

        def test_pop_of_a_deque():
            resources(deque([Counter()]), lambda free: free.pop())

        def test_popleft_of_a_deque():
            resources(deque([Counter()]), lambda free: free.popleft())

        def test_pop_of_a_set():
            resources({Counter()}, lambda free: free.pop())

        def test_racy_pop_of_a_dict():
            # A dict hands nothing on: taking from one orders nothing.
            c = Counter()

            def use():
                {"a": 1}.pop("a")
                c.hit()

            on_one_worker(use, use)
        """
    )


# TSK-08

SAME = """
import _thread, inspect, pickle, threading
from collections import deque
from concurrent.futures import ThreadPoolExecutor

class Holder:
    ident = threading.get_ident
    native = _thread.get_native_id

class Context(threading.local):
    def __init__(self, n=1):
        self.n = n

    def __getattr__(self, name):
        return name.upper()

class Slots(threading.local):
    __slots__ = ("kept",)

class Own:
    def popleft(self):
        return "own"

def raised(call):
    try:
        call()
    except BaseException as error:
        return type(error).__name__
    return None

def in_a_new_thread(call):
    found = []
    thread = threading.Thread(target=lambda: found.append(call()))
    thread.start()
    thread.join()
    return found[0]

def same():
    plain = threading.local()
    assert threading.local is _thread._local
    assert threading.local.__name__ == threading.local.__qualname__ == "_local"
    assert threading.local.__module__ == "_thread"
    assert repr(plain).startswith("<_thread._local object at 0x")
    assert isinstance(plain, threading.local)
    assert raised(lambda: threading.local(1)) == "TypeError"
    assert raised(lambda: pickle.dumps(plain)) == "TypeError"
    assert raised(lambda: plain.nothing) == "AttributeError"
    assert not hasattr(plain, "nothing") and getattr(plain, "nothing", 2) == 2
    plain.a = 1
    assert plain.__dict__ == {"a": 1}
    del plain.a
    assert raised(lambda: plain.a) == "AttributeError"

    context = Context(5)
    assert (context.n, context.missing) == (5, "MISSING")
    context.n = 6
    assert in_a_new_thread(lambda: context.n) == 5
    assert context.n == 6
    slots = Slots()
    slots.kept = 1
    assert (slots.kept, slots.__dict__) == (1, {})
    assert in_a_new_thread(lambda: slots.kept) == 1  # a slot is not of one thread

    ident = threading.get_ident
    assert ident is _thread.get_ident
    assert Holder.ident is ident and Holder().ident() == ident()
    assert Holder().native() == threading.get_native_id()
    assert ident() == threading.current_thread().ident
    assert in_a_new_thread(ident) != ident()
    assert pickle.loads(pickle.dumps(ident)) is ident
    assert repr(ident) == "<built-in function get_ident>"
    assert (ident.__name__, ident.__qualname__) == ("get_ident", "get_ident")
    assert ident.__module__ == "_thread" and ident.__doc__
    assert raised(lambda: ident(1)) == "TypeError"
    assert threading.current_thread.__name__ == "current_thread"

    assert deque([1, 2]).popleft() == 1
    assert [1, 2].pop(0) == 1
    assert raised(lambda: deque().popleft()) == "IndexError"
    assert raised(lambda: [].pop()) == "IndexError"
    assert raised(lambda: deque().popleft(1)) == "TypeError"
    assert raised(lambda: 1 .popleft()) == "AttributeError"
    assert Own().popleft() == "own"
    return "same"
"""


def test_a_further_worker_takes_no_lock_to_put_the_hooks_in(run: Run) -> None:
    # The child of a fork can inherit the lock taken.
    test = """
    from frayed.sync import tasks

    def test_hooks_in():
        with app.ThreadPoolExecutor(1) as first:
            first.submit(int).result()
        with app.ThreadPoolExecutor(1) as further, tasks._hooking:
            assert further.submit(int, "5").result(timeout=20) == 5
    """
    run(SAME, test, timeout=60).assert_outcomes(passed=1)


def test_a_fault_of_frayed_before_a_task_does_not_stop_it(run: Run) -> None:
    # Nobody else would end the future of a task that has not started.
    test = """
    import pytest
    from frayed.core.python import PythonCore
    from frayed.sync import tasks

    # The last is the core's own step before a task.
    @pytest.mark.parametrize("part", ["_work", "_changed_context", "on_begin_task"])
    def test_faulty(monkeypatch, part):
        def fail(*args):
            raise AttributeError("a fault of frayed")

        owner = PythonCore if part == "on_begin_task" else tasks
        monkeypatch.setattr(owner, part, fail)
        with app.ThreadPoolExecutor(1) as pool:
            assert pool.submit(int, "5").result(timeout=20) == 5
    """
    run(SAME, test, incomplete=True, timeout=60).assert_outcomes(passed=3)


@pytest.mark.parametrize("frayed", [False, True], ids=["plain", "frayed"])
def test_the_stand_ins_behave_like_the_originals(run: Run, frayed: bool) -> None:
    test = """
    def test_outside_a_pool():
        assert app.same() == "same"

    def test_in_a_task():
        with app.ThreadPoolExecutor(1) as pool:
            assert pool.submit(app.same).result() == "same"
            assert pool.submit(app.threading.get_ident).result()

    def test_after_a_pool_has_started():
        assert app.same() == "same"
    """
    run(SAME, test, frayed=frayed, timeout=60).assert_outcomes(passed=3)


def test_the_stand_ins_are_put_back(pytester: pytest.Pytester) -> None:
    # Also the hooks, which go in as a pool starts its first worker, not before
    # (TSK-09: a program without a pool does not pay for them).
    result = pytester.runpython_c(
        dedent("""
        import _thread, threading
        from concurrent.futures import ThreadPoolExecutor, thread
        from frayed import runtime, sync
        from frayed.core import create_core

        class Early(threading.local):
            pass

        class Own(threading.local):
            def __getattribute__(self, name):
                return super().__getattribute__(name)

        class Watching(type):
            ran = []

            def __getattribute__(cls, name):
                Watching.ran.append(name)
                return super().__getattribute__(name)

            def __setattr__(cls, name, value):
                Watching.ran.append(name)
                super().__setattr__(name, value)

        class Watched(threading.local, metaclass=Watching):
            pass

        Watching.ran.clear()

        def state():
            found = [threading.local, _thread._local, thread._worker]
            found += [threading.current_thread]
            for name in ("get_ident", "get_native_id"):
                found += [getattr(threading, name), getattr(_thread, name)]
            found += [Early.__dict__.get("__getattribute__")]
            found += [Own.__dict__["__getattribute__"]]
            return found

        def hooks():
            found = [threading.local.__dict__.get("__getattribute__")]
            found += [Early.__dict__.get("__getattribute__")]
            found += [vars(type(threading.get_ident)).get("__call__")]
            return found

        before = state()
        core = create_core()
        deactivate = runtime.activate(core)
        patches = sync.install()
        local, ident, unhooked = threading.local, threading.get_ident, hooks()
        assert unhooked[:2] == [None, None], unhooked
        assert unhooked[2].__func__ is before[4]
        with ThreadPoolExecutor(1) as pool:
            pool.submit(print, "a task").result()
        hooked = hooks()
        assert all(new is not old for new, old in zip(hooked, unhooked)), hooked
        patches.undo()
        deactivate()
        assert all(a is b for a, b in zip(state(), before)), (state(), before)
        assert "__getattribute__" not in local.__dict__
        assert vars(type(ident))["__call__"].__func__ is before[4]
        assert Watching.ran == [], Watching.ran  # no code of a metaclass of the program
        print("all put back")
        """)
    )
    result.stdout.fnmatch_lines(["a task", "all put back"])


def test_a_pool_in_a_run_inside_a_run(run: Run, pytester: pytest.Pytester) -> None:
    pytester.mkdir("inner").joinpath("test_inner.py").write_text(
        dedent("""
        from concurrent.futures import ThreadPoolExecutor

        def test_inner():
            with ThreadPoolExecutor(1, initializer=print, initargs=("ready",)) as pool:
                assert pool.submit(pow, 2, 3).result() == 8
        """)
    )
    test = """
    def test_inside():
        assert pytest.main(["--frayed", "-p", "no:xdist", "inner"]) == 0
    """
    run("", test, "--ignore=inner", timeout=60).assert_outcomes(passed=1)

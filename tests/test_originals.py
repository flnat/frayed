"""Code cannot tell frayed's locks, threads and queues from the real ones."""

import pytest

from tests.conftest import LOST, Run

# What a signal handler, or the stack running out, can do to frayed's part of a call.
FAULTS = """
import threading

class Stop(BaseException):
    pass

def stop(channel):
    raise Stop

def too_deep(channel):
    raise RecursionError

def once(fault):
    done = []

    def raise_once(channel):
        if not done:
            done.append(True)
            fault(channel)

    return raise_once

def free(lock):
    # From another thread, because the owner of an `RLock` can always take it again.
    got = []

    def probe():
        got.append(lock.acquire(blocking=False))
        if got[0]:
            lock.release()

    thread = threading.Thread(target=probe)
    thread.start()
    thread.join()
    return got[0]

class Box:
    def __init__(self):
        self.lock = threading.RLock()

    def walk(self):
        with self.lock:
            self.walk()

def descend(depth, call):
    return descend(depth - 1, call) if depth else call()

def with_block(lock):
    with lock:
        pass

def two_calls(lock):
    lock.acquire()
    try:
        pass
    finally:
        lock.release()
"""


def test_recursion_leaves_no_lock_held(run: Run) -> None:
    # F6 and C4
    test = """
    def test_walk():
        box = app.Box()
        with pytest.raises(RecursionError):
            box.walk()
        assert app.free(box.lock)
    """
    result = run(FAULTS, test, incomplete=True)
    result.assert_outcomes(passed=1)
    result.stdout.fnmatch_lines(LOST, consecutive=True)


def test_no_lock_stays_held_when_the_stack_runs_out(run: Run) -> None:
    # At every depth, so also with room for a call and none for what it calls.
    test = """
    import sys

    @pytest.mark.parametrize("use", [app.with_block, app.two_calls])
    @pytest.mark.parametrize("make", ["Lock", "RLock"])
    def test_depths(make, use):
        limit = sys.getrecursionlimit()
        for depth in range(limit - 200, limit):
            lock = getattr(app.threading, make)()
            try:
                app.descend(depth, lambda: use(lock))
            except RecursionError:
                pass
            assert app.free(lock), depth
    """
    result = run(FAULTS, test, incomplete=True)
    result.assert_outcomes(passed=4)
    result.stdout.fnmatch_lines(LOST, consecutive=True)


@pytest.mark.parametrize("make", ["Lock", "RLock"])
def test_interrupted_lock_is_left_free(run: Run, make: str) -> None:
    test = f"""
    from frayed import runtime

    @pytest.mark.parametrize("fault", [app.stop, app.too_deep])
    @pytest.mark.parametrize("use", [app.with_block, app.two_calls])
    def test_acquire(use, fault, monkeypatch):
        lock = app.threading.{make}()
        with monkeypatch.context() as patch:
            patch.setattr(runtime, "acquired", fault)
            with pytest.raises((app.Stop, RecursionError)):
                use(lock)
        assert app.free(lock)

    @pytest.mark.parametrize("use", [app.with_block, app.two_calls])
    def test_release_by_a_signal(use, monkeypatch):
        lock = app.threading.{make}()
        with monkeypatch.context() as patch:
            patch.setattr(runtime, "releasing", app.stop)
            with pytest.raises(app.Stop):
                use(lock)
        assert app.free(lock)

    # Without the stack for its event, a release still works, as the real one would.
    @pytest.mark.parametrize("use", [app.with_block, app.two_calls])
    def test_release_on_a_full_stack(use, monkeypatch):
        lock = app.threading.{make}()
        with monkeypatch.context() as patch:
            patch.setattr(runtime, "releasing", app.too_deep)
            use(lock)
        assert app.free(lock)
    """
    result = run(FAULTS, test, incomplete=True)
    result.assert_outcomes(passed=8)
    # The releases without stack have to be told, also in the run of a test of frayed's.
    result.stdout.fnmatch_lines(
        ["The analysis is incomplete: 2 error(s)*", LOST[1]], consecutive=True
    )


@pytest.mark.parametrize("make", ["Lock", "RLock"])
def test_interrupted_wait_still_holds_the_lock(run: Run, make: str) -> None:
    test = f"""
    from frayed import runtime

    def test_wait(monkeypatch):
        changed = app.threading.Condition(app.threading.{make}())
        with changed:
            with monkeypatch.context() as patch:
                patch.setattr(runtime, "acquired", app.stop)
                with pytest.raises(app.Stop):
                    changed.wait(timeout=0)
            assert not app.free(changed._lock)
        assert app.free(changed._lock)
    """
    run(FAULTS, test).assert_outcomes(passed=1)


def test_interrupted_release_of_a_semaphore_or_barrier(run: Run) -> None:
    test = """
    from frayed import runtime

    @pytest.mark.parametrize("make", ["Semaphore", "BoundedSemaphore"])
    def test_semaphore(make, monkeypatch):
        semaphore = getattr(app.threading, make)()
        with monkeypatch.context() as patch:
            patch.setattr(runtime, "sending", app.stop)
            with pytest.raises(app.Stop):
                with semaphore:
                    pass
        assert semaphore.acquire(blocking=False)

    def test_barrier(monkeypatch):
        barrier = app.threading.Barrier(2)
        other = app.threading.Thread(target=barrier.wait, daemon=True)
        other.start()
        while not barrier.n_waiting:
            pass
        monkeypatch.setattr(runtime, "received", app.once(app.stop))
        with pytest.raises(app.Stop):
            barrier.wait()
        other.join(timeout=5)
        assert not other.is_alive()
    """
    run(FAULTS, test).assert_outcomes(passed=3)


def test_locks_show_the_original_classes(run: Run) -> None:
    # F2, C27 and S4
    test = """
    import _thread, collections, copy, pickle, threading

    CASES = [
        (threading.Lock, _thread.allocate_lock, _thread.LockType, "lock"),
        (threading.RLock, _thread.RLock, _thread.RLock, "RLock"),
    ]

    @pytest.mark.parametrize("make, real, original, name", CASES)
    def test_class(make, real, original, name):
        lock = make()
        for cls in (lock.__class__, type(lock)):
            assert (cls.__module__, cls.__qualname__) == ("_thread", name)
            assert cls.__name__ == name
        assert lock.__class__ is original
        assert isinstance(lock, original)
        assert isinstance(lock, type(make())) and isinstance(real(), type(make()))
        assert not isinstance(object(), type(make()))

    def test_lock_is_a_type():
        assert isinstance(_thread.allocate_lock(), threading.Lock)
        assert issubclass(_thread.LockType, threading.Lock)
        assert not isinstance(threading.RLock(), threading.Lock)
        assert not isinstance(threading.Lock(), _thread.RLock)

    @pytest.mark.parametrize("make, real, original, name", CASES)
    def test_pickle(make, real, original, name):
        for cls in (make().__class__, type(make())):
            for protocol in range(pickle.HIGHEST_PROTOCOL + 1):
                assert pickle.loads(pickle.dumps(cls, protocol)) is cls
            assert copy.deepcopy(cls) is cls
        kept = pickle.loads(pickle.dumps(collections.defaultdict(type(make()))))
        assert kept.default_factory is type(make())
        with pytest.raises(TypeError, match=f"cannot pickle '_thread.{name}'"):
            pickle.dumps(make())

    def test_no_subclass():
        with pytest.raises(TypeError, match="not an acceptable base type"):
            class Mine(threading.Lock):
                pass
        with pytest.raises(TypeError):
            class Other(threading.RLock):
                pass

    # What `threading` itself keeps for subclasses, and CPython's own tests use.
    def test_subclass_of_the_c_class():
        class Mine(threading._CRLock):
            def __init__(self, name):
                super().__init__()
                self.name = name

        lock = Mine("mine")
        with lock:
            assert lock._is_owned()
        assert lock.__class__ is Mine and isinstance(lock, Mine)
        assert not isinstance(threading.RLock(), Mine)
        assert not isinstance(_thread.RLock(), Mine)
    """
    run(FAULTS, test).assert_outcomes(passed=7)


def test_locks_take_the_same_calls(run: Run) -> None:
    # F28, C27 and S4
    test = """
    import _thread, sys, threading, warnings

    @pytest.mark.parametrize("make, real", [
        (threading.Lock, _thread.allocate_lock), (threading.RLock, _thread.RLock),
    ])
    @pytest.mark.parametrize("count", range(5))
    def test_exit(make, real, count):
        def leave(lock):
            lock.acquire()
            try:
                lock.__exit__(*[None] * count)
            except TypeError as error:
                said = str(error)
            else:
                said = None
            return said, app.free(lock)

        assert leave(make()) == leave(real())

    # What `lock.__class__` is, and every name of the original without a `_`.
    @pytest.mark.parametrize("make, real", [
        (threading.Lock, _thread.allocate_lock), (threading.RLock, _thread.RLock),
    ])
    def test_names(make, real):
        lock = make()  # `dir` would look at its `__class__`, which is the original
        assert all(hasattr(lock, name) for name in dir(real()) if name[0] != "_")

    def test_arguments():
        if sys.version_info >= (3, 15):
            with pytest.raises(TypeError):
                threading.RLock(1)
            return
        with pytest.warns(DeprecationWarning) as seen:
            lock = threading.RLock(1)
        # The warning points at the caller, and the lock is one like any other.
        assert seen[0].filename == __file__
        assert type(lock) is type(threading.RLock())
        assert threading.RLock.__module__ == "threading"
    """
    run(FAULTS, test).assert_outcomes(passed=13)


def test_join_does_not_ask_the_thread(run: Run) -> None:
    # F28 and C27
    app = """
    import threading

    class Says(threading.Thread):
        answer = True

        def is_alive(self):
            if isinstance(self.answer, type):
                raise self.answer
            return self.answer

    class Box:
        n = 0

        def hit(self):
            self.n += 1
    """
    test = """
    @pytest.mark.parametrize("answer", [True, False, KeyError])
    def test_join(answer):
        box = app.Box()
        thread = app.Says(target=box.hit)
        thread.answer = answer
        thread.start()
        thread.join()
        box.hit()

    def test_nothing_is_added_to_a_thread():
        thread = app.threading.Thread(target=int)
        thread.start()
        thread.join()
        assert not [name for name in vars(thread) if "frayed" in name]
    """
    run(app, test).assert_outcomes(passed=4)


BOX = """
import queue

class Box:
    n = 0

    def hit(self):
        self.n += 1
"""


def test_a_failed_put_orders_nothing(run: Run) -> None:
    # S1
    test = """
    import queue

    class Refuses(queue.Queue):
        def _put(self, item):
            if item == "no":
                raise KeyError(item)
            super()._put(item)

    def put_nowait(items):
        with pytest.raises(queue.Full):
            items.put_nowait("no")

    def put_and_wait(items):
        with pytest.raises(queue.Full):
            items.put("no", timeout=0.01)

    def put_refused(items):
        with pytest.raises(KeyError):
            items.put("no")

    def put_shut_down(items):
        items.shutdown()
        with pytest.raises(queue.ShutDown):
            items.put("no")

    CASES = [
        (queue.Queue, 1, put_nowait),
        (queue.Queue, 1, put_and_wait),
        (Refuses, 0, put_refused),
        (queue.Queue, 0, put_shut_down),
    ]

    @pytest.mark.parametrize("make, size, fail", CASES)
    def test_put(make, size, fail):
        box, items = app.Box(), make(size)
        items.put(1)

        def first():
            box.hit()
            fail(items)

        def second():
            items.get()
            box.hit()

        together(first, second, pause=0.05)
    """
    run(BOX, test).assert_outcomes(failed=4)


def test_a_put_that_succeeds_still_orders(run: Run) -> None:
    test = """
    import queue

    log = queue.Queue()

    # `put` within `put`: each must order its own queue.
    class Logged(queue.Queue):
        def _put(self, item):
            log.put(item)
            super()._put(item)

    @pytest.mark.parametrize("make", [queue.Queue, queue.LifoQueue, Logged])
    def test_put(make):
        box, items = app.Box(), make()

        def first():
            box.hit()
            items.put(1)

        def second():
            items.get()
            box.hit()

        together(first, second)
    """
    run(BOX, test).assert_outcomes(passed=3)


def test_what_frayed_cannot_record_is_not_lost(run: Run) -> None:
    # S2
    test = """
    import queue

    from frayed import runtime

    def too_deep(channel):
        raise RecursionError

    @pytest.mark.parametrize("make", ["Queue", "SimpleQueue"])
    def test_items(make, monkeypatch):
        items = getattr(queue, make)()
        with monkeypatch.context() as patch:
            patch.setattr(runtime, "sending", too_deep)
            patch.setattr(runtime, "received", too_deep)
            items.put(1)
            assert items.get(timeout=1) == 1
            items.put_nowait(2)
            assert items.get_nowait() == 2

    def test_tasks(monkeypatch):
        items = queue.Queue()
        items.put(1)
        items.get()
        with monkeypatch.context() as patch:
            patch.setattr(runtime, "sending", too_deep)
            items.task_done()
        assert items.unfinished_tasks == 0

    def test_shutdown(monkeypatch):
        items = queue.Queue()
        with monkeypatch.context() as patch:
            patch.setattr(runtime, "sending", too_deep)
            patch.setattr(runtime, "received", too_deep)
            items.shutdown()
            with pytest.raises(queue.ShutDown):
                items.put(1)
            with pytest.raises(queue.ShutDown):
                items.get()
    """
    result = run(BOX, test, incomplete=True)
    result.assert_outcomes(passed=4)
    result.stdout.fnmatch_lines(LOST, consecutive=True)


def test_shutdown_comes_before_what_it_causes(run: Run) -> None:
    # C15
    test = """
    import queue

    def raises(call, *args):
        with pytest.raises(queue.ShutDown):
            call(*args)

    # Blocked until the queue shuts down, or finding it shut down already.
    CASES = [
        (lambda items: raises(items.get), 0, []),
        (lambda items: raises(items.put, 2), 1, [1]),
        (lambda items: raises(items.get_nowait), 0, None),
    ]

    @pytest.mark.parametrize("wait, size, content", CASES)
    def test_shut_down(wait, size, content):
        box, items = app.Box(), queue.Queue(size)
        for item in content or []:
            items.put(item)

        def first():
            box.hit()
            items.shutdown()

        def second():
            wait(items)
            box.hit()

        together(first, second, pause=0.05 if content is None else 0)

    def test_immediate_shutdown_ends_join():
        box, items = app.Box(), queue.Queue()
        items.put(1)

        def first():
            box.hit()
            items.shutdown(immediate=True)

        def second():
            items.join()
            box.hit()

        together(first, second)
    """
    run(BOX, test).assert_outcomes(passed=4)


def test_only_an_immediate_shutdown_orders_join(run: Run) -> None:
    test = """
    import queue

    def test_join():
        box, items = app.Box(), queue.Queue()

        def first():
            box.hit()
            items.shutdown()

        def second():
            items.join()
            box.hit()

        together(first, second, pause=0.05)
    """
    result = run(BOX, test)
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(["*1 race(s) found*"])

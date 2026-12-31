"""The patched classes behave like the originals, also when frayed itself fails."""

import _queue
import _thread
import signal
from annotationlib import Format, get_annotations
from collections import deque
from importlib.machinery import SourceFileLoader
from textwrap import dedent

import pytest

from frayed import sync
from frayed.rewrite import hook
from frayed.sync import locks, queues
from tests.conftest import LOST, Run

# Each function returns what a program can see. `log` collects side effects.
PROGRAM = """
import _queue, copy, gc, logging, pickle, queue, re, threading, weakref
from concurrent import futures

def outcome(call):
    try:
        value = repr(call())
    except BaseException as error:
        value = f"raised {type(error).__name__}: {error}"
    return re.sub("0x[0-9a-f]+", "0x?", value)

def subclasses():
    log = []

    class Ready(threading.Event):
        def set(self):
            log.append("set")
            super().set()

    class Gate(threading.Condition):
        def notify(self, n=1):
            log.append(f"notify {n}")
            super().notify(n)

    class Slots(threading.Semaphore):
        def acquire(self, *args):
            log.append("acquire")
            return super().acquire(*args)

    class Bounded(threading.BoundedSemaphore):
        def release(self, n=1):
            log.append("release")
            super().release(n)

    class Meet(threading.Barrier):
        def wait(self, timeout=None):
            log.append("meet")
            return super().wait(timeout)

    class Mail(queue.SimpleQueue):
        def put(self, item):
            log.append("put")
            super().put(item)

    class Later(futures.Future):
        def result(self, timeout=None):
            log.append("result")
            return super().result(timeout)

    class Pool(futures.ThreadPoolExecutor):
        def submit(self, fn, /, *args):
            log.append("submit")
            return super().submit(fn, *args)

    ready = Ready()
    ready.set()
    gate = Gate()
    with gate:
        gate.notify_all()
    slots = Slots()
    with slots:  # the class itself calls the original `acquire`
        log.append(slots.acquire(False))
    with Bounded():
        pass
    log.append(Meet(1).wait())
    mail = Mail()
    mail.put(1)
    mail.put_nowait(2)
    log.append((mail.get(), mail.get_nowait()))
    later = Later()
    later.set_result(3)
    log.append((later.result(), ready.wait(), ready.isSet()))
    with Pool(1) as pool:
        log.append(list(pool.map(abs, [-1, -2])))
    return log

def instances():
    class Mail(queue.SimpleQueue):
        pass

    # A pool makes its queue for itself, so that one is of the original type.
    ours, theirs = queue.SimpleQueue(), futures.ThreadPoolExecutor(1)._work_queue
    return [
        queue.SimpleQueue is _queue.SimpleQueue,
        ours.__class__ is _queue.SimpleQueue,
        queue.SimpleQueue.__module__,
        type(ours).__module__,
        repr(queue.SimpleQueue),
        isinstance(ours, queue.SimpleQueue),
        isinstance(theirs, queue.SimpleQueue),
        isinstance(ours, _queue.SimpleQueue),
        isinstance(Mail(), queue.SimpleQueue),
        isinstance(ours, Mail),
        isinstance(theirs, Mail),
        isinstance(1, queue.SimpleQueue),
        issubclass(_queue.SimpleQueue, queue.SimpleQueue),
        issubclass(type(theirs), queue.SimpleQueue),
        issubclass(type(theirs), Mail),
        issubclass(Mail, queue.SimpleQueue),
        issubclass(int, queue.SimpleQueue),
        type(ours) is queue.SimpleQueue,
        queue.SimpleQueue.__name__,
        type(queue.SimpleQueue[int]()).__name__,
        isinstance(threading.Semaphore(), threading.BoundedSemaphore),
        isinstance(threading.BoundedSemaphore(), threading.Semaphore),
    ]

def texts():
    class Mail(queue.SimpleQueue):
        pass

    ready, gate = threading.Event(), threading.Condition()
    broken = threading.Barrier(2)
    broken.abort()
    pending, done, failed, gone = [futures.Future() for _ in range(4)]
    done.set_result(1)
    failed.set_exception(OSError("x"))
    gone.cancel()
    shown = [ready, gate, threading.Semaphore(), threading.BoundedSemaphore(2)]
    shown += [threading.Barrier(2), broken, pending, done, failed, gone]
    text = [repr(thing) for thing in shown]
    ready.set()
    text += [repr(ready), repr(queue.SimpleQueue()), repr(Mail()).split()[0][-4:]]
    return text

def copies():
    class Mail(queue.SimpleQueue):
        pass

    things = [threading.Event(), threading.Condition(), threading.Semaphore()]
    things += [threading.BoundedSemaphore(), threading.Barrier(1), futures.Future()]
    things += [queue.SimpleQueue(), Mail()]
    seen = []
    for thing in things:
        for copier in (pickle.dumps, copy.copy, copy.deepcopy):
            try:
                copier(thing)
                seen.append("copied")
            except Exception as error:
                seen.append(f"{type(error).__name__}: {error}")
    seen.append(pickle.loads(pickle.dumps(queue.SimpleQueue)) is queue.SimpleQueue)
    return seen

def attributes():
    ready, changed = threading.Event(), threading.Condition()
    slots, meet = threading.BoundedSemaphore(), threading.Barrier(1)
    later, mail = futures.Future(), queue.Queue()
    ready.set()
    ready.wait()
    with changed:
        changed.notify()
        changed.wait_for(lambda: True)
    with slots:
        pass
    meet.wait()
    later.set_result(1)
    later.result()
    mail.put(1)
    mail.get()
    mail.task_done()
    mail.join()
    # A subclass may copy or pickle all of this, so there is nothing of frayed's in it.
    return [sorted(vars(t)) for t in (ready, changed, slots, meet, later, mail)]

def arguments():
    mail, semaphore = queue.SimpleQueue(), threading.Semaphore()
    changed = threading.Condition()
    calls = [
        lambda: threading.Semaphore(-1),
        lambda: semaphore.acquire(False, 1),
        lambda: semaphore.release(0),
        lambda: semaphore.release("1"),
        lambda: threading.BoundedSemaphore().release(),
        lambda: threading.BoundedSemaphore().release(0),
        changed.wait,
        changed.notify,
        changed.notify_all,
        lambda: threading.Barrier(0),
        mail.get_nowait,
        lambda: mail.get(timeout=-1),
        lambda: mail.get(False),
        lambda: queue.SimpleQueue(1),
        lambda: threading.Event().wait("soon"),
        lambda: futures.Future().result(timeout=0),
        lambda: futures.Future().exception(timeout=0),
        lambda: futures.wait([futures.Future()], return_when="soon"),
        lambda: list(futures.as_completed([futures.Future()], timeout=0)),
        lambda: futures.ThreadPoolExecutor(0),
    ]
    # The text of a missing argument is Python's here and C's there.
    missing = outcome(mail.put).split(":")[0]
    return [outcome(call) for call in calls] + [missing]

def broken_barriers():
    log = []

    def fail():
        raise OSError("action")

    barrier = threading.Barrier(2)
    log += [outcome(lambda: barrier.wait(timeout=0.001)), barrier.broken]
    log.append(outcome(barrier.wait))
    barrier.reset()
    log.append(barrier.broken)
    failing = threading.Barrier(1, action=fail)
    log += [outcome(failing.wait), failing.broken, outcome(failing.wait)]
    for stop in ("reset", "abort"):
        barrier = threading.Barrier(2)
        thread = threading.Thread(target=lambda: log.append(outcome(barrier.wait)))
        thread.start()
        while not barrier.n_waiting:
            pass
        getattr(barrier, stop)()
        thread.join()
        log.append(barrier.broken)
    return log

def cancelled():
    log = []
    future = futures.Future()
    future.add_done_callback(lambda f: log.append(("first", f.cancelled())))
    log += [future.cancel(), future.cancel(), future.done(), future.running()]
    future.add_done_callback(lambda f: log.append(("later", f.done())))
    log += [outcome(future.result), outcome(future.exception)]
    log += [outcome(lambda: future.set_result(1)).split(":")[0]]
    log.append(future.set_running_or_notify_cancel())
    done, rest = futures.wait([future])
    log.append((len(done), len(rest)))
    return log

def failures():
    log = []

    class Keep(logging.Handler):
        def emit(self, record):
            error = record.exc_info[1] if record.exc_info else None
            log.append((record.getMessage().split(" for ")[0], type(error).__name__))

    handler, logger = Keep(), logging.getLogger("concurrent.futures")
    logger.addHandler(handler)
    try:
        future = futures.Future()
        future.add_done_callback(lambda _: 1 / 0)
        future.set_result(1)
        future.add_done_callback(None)

        def broken():
            raise OSError("initializer")

        pool = futures.ThreadPoolExecutor(1, initializer=broken)
        log.append(outcome(lambda: pool.submit(int).result()).split(":")[0])
        pool.shutdown()
        log.append(outcome(lambda: pool.submit(int)).split(":")[0])
        closed = futures.ThreadPoolExecutor(1)
        closed.shutdown()
        log.append(outcome(lambda: closed.submit(int)))
        with futures.ThreadPoolExecutor(1) as pool:
            task = pool.submit(int, "x")
            log += [outcome(task.result), type(task.exception()).__name__]
        log.append(outcome(threading.Thread.__new__(threading.Thread).start))
    finally:
        logger.removeHandler(handler)
    return log

def laziness():
    log = []

    def numbers():
        for number in range(4):
            log.append(f"read {number}")
            yield number

    with futures.ThreadPoolExecutor(1) as pool:
        results = pool.map(abs, numbers(), buffersize=2)
        log.append("mapped")
        for result in results:
            log.append(f"got {result}")
        ahead = futures.as_completed([pool.submit(int)])
        log.append(type(ahead).__name__)
        log += [future.result() for future in ahead]
    return log

def freed():
    seen, held = [], []

    # A traceback keeps its frames, so the one that catches must not hold the future.
    def catch(call):
        try:
            getattr(held[0], call)()
        except (OSError, ValueError):
            pass

    gc.disable()
    try:
        for call in ("result", "exception"):
            held.append(futures.Future())
            held[0].set_exception(OSError())
            catch(call)
            gone = weakref.ref(held.pop())
            seen.append(gone() is None)
        with futures.ThreadPoolExecutor(1) as pool:
            held.append(pool.submit(int, "x"))
        catch("result")
        gone = weakref.ref(held.pop())
        seen.append(gone() is None)
    finally:
        gc.enable()
    return seen

PROGRAMS = [
    subclasses, instances, texts, copies, attributes, arguments, broken_barriers,
    cancelled, failures, laziness, freed,
]
"""


def test_classes_behave_the_same(run: Run, pytester: pytest.Pytester) -> None:
    test = """
    def test_record():
        with open("outcomes", "w") as file:
            for program in app.PROGRAMS:
                print(program.__name__, app.outcome(program), file=file)
    """
    run(PROGRAM, test, frayed=False).assert_outcomes(passed=1)
    expected = (pytester.path / "outcomes").read_text()
    # A failed future goes away without the garbage collector.
    assert "freed [True, True, True]" in expected
    result = run(PROGRAM, test, "--frayed-report=warn")
    result.assert_outcomes(passed=1)
    result.stdout.no_fnmatch_line("*incomplete*")
    assert (pytester.path / "outcomes").read_text() == expected
    # None of the programs may end early, or there is little left to compare.
    assert not [
        line for line in expected.splitlines() if line.split()[1] == "raised"
    ], expected


# Uses every patch from one thread, apart from what a pool does in its own.
USES = """
import queue, threading
from concurrent import futures

def use():
    held = threading.Condition()
    assert held.acquire()
    held.notify()
    held.release()
    ready = threading.Event()
    ready.set()
    assert ready.wait() and ready.is_set()
    changed = threading.Condition()
    with changed:
        changed.notify()
        assert changed.wait_for(lambda: True)
        assert not changed.wait(0)
    waker = threading.Condition()
    woken = threading.Thread(target=lambda: _notify(waker))
    with waker:
        woken.start()
        assert waker.wait()
    woken.join()
    for semaphore in (threading.Semaphore(), threading.BoundedSemaphore()):
        with semaphore:
            assert not semaphore.acquire(blocking=False)
        assert semaphore.acquire(blocking=False)
        semaphore.release()
    meet, arrived = threading.Barrier(2), []
    other = threading.Thread(target=lambda: arrived.append(meet.wait()))
    other.start()
    arrived.append(meet.wait())
    other.join()
    assert sorted(arrived) == [0, 1] and not other.is_alive() and not meet.broken
    jobs = queue.Queue()
    jobs.put(1)
    assert jobs.get() == 1
    jobs.task_done()
    jobs.join()
    assert jobs.empty() and not jobs.unfinished_tasks
    mail = queue.SimpleQueue()
    mail.put(1)
    mail.put_nowait(2)
    assert (mail.get(), mail.get_nowait()) == (1, 2)
    # With a limit, and with a `_put` of one's own, `put` hands over in other places.
    for jobs in (queue.Queue(2), Own()):
        jobs.put(1)
        assert jobs.get() == 1
    jobs = queue.Queue()
    jobs.put(1)
    assert jobs.get() == 1
    jobs.task_done()
    jobs.join()
    jobs.shutdown(immediate=True)
    for call in (jobs.get, lambda: jobs.put(2)):
        try:
            call()
        except queue.ShutDown:
            continue
        raise AssertionError("still open")
    done, failed, gone = futures.Future(), futures.Future(), futures.Future()
    done.set_result(3)
    failed.set_exception(OSError())
    assert gone.cancel() and gone.cancelled()
    assert not gone.set_running_or_notify_cancel()
    assert done.done() and done.result() == 3 and failed.exception()
    done.add_done_callback(lambda _: None)
    later = futures.Future()
    later.add_done_callback(lambda _: None)
    later.set_result(1)
    assert futures.wait([done]).done == {done}
    assert list(futures.as_completed([done])) == [done]
    with futures.ThreadPoolExecutor(1) as pool:
        assert pool.submit(int).result() == 0
    with futures.ProcessPoolExecutor(1) as pool:
        assert pool.submit(abs, -1).result() == 1
        assert pool.submit(abs, -2) is not None
        pool.shutdown(cancel_futures=True)
    return "used"

def _notify(condition):
    with condition:
        condition.notify()

class Own(queue.Queue):
    def _put(self, item):
        super()._put(item)
"""

# By qualified name: several patches share their own names.
PATCHES = {
    "RLock._release_save",
    "SimpleQueue.get",
    "SimpleQueue.get_nowait",
    "SimpleQueue.put",
    "SimpleQueue.put_nowait",
    "_Tracked.__exit__",
    "_Tracked.release",
    "_Tracked._frayed_send_notified",
    "_install_barrier.<locals>.tracked_release",
    "_install_barrier.<locals>.tracked_wait",
    "_install_callbacks.<locals>.callback",
    "_install_callbacks.<locals>.tracked_add_done_callback",
    "_install_condition.<locals>.tracked_notify",
    "_install_condition.<locals>.tracked_wait",
    "_install_condition.<locals>.tracked_wait_for",
    "_install_event.<locals>.tracked_is_set",
    "_install_event.<locals>.tracked_set",
    "_install_event.<locals>.tracked_wait",
    "_install_process_submission.<locals>.tracked_init",
    "_install_process_submission.<locals>.tracked_shutdown",
    "_install_queries.<locals>.tracked_cancel",
    "_install_queries.<locals>.tracked_cancelled",
    "_install_queries.<locals>.tracked_done",
    "_install_queries.<locals>.tracked_exception",
    "_install_queries.<locals>.tracked_result",
    "_install_queries.<locals>.tracked_start_or_drop",
    "_install_queue.<locals>.tracked_get",
    "_install_queue.<locals>.tracked_join",
    "_install_put.<locals>.tracked_notify",
    "_install_put.<locals>.tracked_put",
    "_install_queue.<locals>.tracked_shutdown",
    "_receive_shutdown",
    "_install_queue.<locals>.tracked_task_done",
    "_install_semaphores.<locals>.tracked_acquire",
    "_install_semaphores.<locals>.tracked_bounded_release",
    "_install_semaphores.<locals>.tracked_release",
    "_install_submission.<locals>.tracked_init",
    "_install_submission.<locals>.tracked_run",
    "_install_waiting.<locals>.tracked_as_completed",
    "_install_waiting.<locals>.tracked_wait",
    "install.<locals>.tracked_bootstrap",
    "install.<locals>.tracked_join",
    "install.<locals>.tracked_start",
}


@pytest.mark.parametrize(
    "broken, expected",
    [
        (["on_send", "on_receive", "on_exit", "on_pass"], PATCHES),
        # Only asked for where a clock is first needed
        (["new_channel"], {"channel_of"}),
        (["on_exit"], {"install.<locals>.tracked_bootstrap"}),
    ],
)
def test_own_fault_in_a_patch_does_not_change_results(
    run: Run, pytester: pytest.Pytester, broken: list[str], expected: set[str]
) -> None:
    pytester.makeconftest(
        f"""
        import builtins, sys
        from pathlib import Path
        from frayed.core.python import PythonCore

        builtins.faulted = set()

        def broken(self, *args):
            frame = sys._getframe()
            while frame:
                if Path(frame.f_code.co_filename).parent.name == "sync":
                    builtins.faulted.add(frame.f_code.co_qualname)
                frame = frame.f_back
            raise RuntimeError("injected")

        for name in {broken}:
            setattr(PythonCore, name, broken)
        """
    )
    test = f"""
    def test_use():
        assert app.use() == "used"
        assert {expected!r} <= faulted, {expected!r} - faulted
    """
    result = run(USES, dedent(test), incomplete=True)
    result.assert_outcomes(passed=1)
    result.stdout.fnmatch_lines(["The analysis is incomplete: *", "*injected*"])


# A signal handler, or the stack running out, can end frayed's event after the real
# operation is done. The object must not be left in a state the program cannot get into.
INTERRUPTED = """
import queue, threading

class Stop(BaseException):
    pass

def stop(channel):
    raise Stop

def too_deep(channel):
    raise RecursionError
"""


def test_interrupted_acquisition_keeps_the_permit(run: Run) -> None:
    test = """
    import pytest
    from frayed import runtime

    @pytest.mark.parametrize("make", ["Semaphore", "BoundedSemaphore"])
    @pytest.mark.parametrize("fault", [app.stop, app.too_deep])
    def test_acquire(make, fault, monkeypatch):
        semaphore = getattr(app.threading, make)()
        with monkeypatch.context() as patch:
            patch.setattr(runtime, "received", fault)
            with pytest.raises((app.Stop, RecursionError)):
                with semaphore:
                    pass
        assert semaphore.acquire(blocking=False)
    """
    run(INTERRUPTED, test).assert_outcomes(passed=4)


@pytest.mark.parametrize("take", ["get()", "get_nowait()"])
def test_item_taken_from_a_simple_queue_arrives(run: Run, take: str) -> None:
    test = f"""
    from frayed import runtime

    def test_get(monkeypatch):
        mail = app.queue.SimpleQueue()
        mail.put(1)
        monkeypatch.setattr(runtime, "received", app.too_deep)
        assert mail.{take} == 1
    """
    result = run(INTERRUPTED, test, incomplete=True)
    result.assert_outcomes(passed=1)
    result.stdout.fnmatch_lines(LOST, consecutive=True)


# The same with a stack that really runs out, at whichever depth that happens.
DEEP = """
import queue, sys, threading

def descend(depth, call):
    return descend(depth - 1, call) if depth else call()

def depths(make):
    for depth in range(sys.getrecursionlimit()):
        thing, got = make(), []
        try:
            descend(depth, lambda: got.append(thing.take()))
        except RecursionError:
            yield thing, got
            if not got and depth > sys.getrecursionlimit() - 5:
                return
        else:
            yield thing, got

class Mail:
    def __init__(self):
        self.queue = queue.SimpleQueue()
        self.queue.put(1)
        self.take = self.queue.get

class Permit:
    def __init__(self):
        self.semaphore = threading.Semaphore()
        self.take = self.semaphore.acquire
"""


def test_nothing_is_lost_when_the_stack_runs_out(run: Run) -> None:
    test = """
    def test_item():
        for mail, got in app.depths(app.Mail):
            assert got == [1] or mail.queue.qsize() == 1

    def test_permit():
        for permit, got in app.depths(app.Permit):
            assert got == [True] or permit.semaphore.acquire(blocking=False)
    """
    result = run(DEEP, test, incomplete=True)
    result.assert_outcomes(passed=2)
    # The item arrives, and frayed says that it lost the event that orders it.
    result.stdout.fnmatch_lines(LOST, consecutive=True)


def test_a_deep_stack_that_loses_no_event_is_not_incomplete(run: Run) -> None:
    test = """
    import queue, sys

    def test_deep():
        frames, frame = 0, sys._getframe()
        while frame:
            frames, frame = frames + 1, frame.f_back

        def use():
            for thing in (app.Mail(), app.Permit()):
                assert thing.take()
            jobs, lock = queue.Queue(1), threading.Lock()
            with lock:
                jobs.put(1)
            assert jobs.get() == 1
            jobs.task_done()
            jobs.shutdown()

        def endless():
            endless()

        app.descend(sys.getrecursionlimit() - frames - 100, use)
        with pytest.raises(RecursionError):
            endless()
    """
    result = run(DEEP, test)
    result.assert_outcomes(passed=1)
    assert "analysis is incomplete" not in result.stdout.str()


def test_clocks_die_with_their_objects(run: Run) -> None:
    app = """
    import queue, threading
    from concurrent import futures

    class Stopped:
        def __init__(self):
            self.stopped = threading.Event()
            self.on_stop = self.stop  # a cycle, so the cycle collector frees it
        def stop(self):
            self.stopped.set()
        def __del__(self):
            self.stop()

    def use():
        ready, mail = threading.Event(), queue.SimpleQueue()
        ready.set()
        mail.put(1)
        jobs = queue.Queue()
        jobs.put(1)
        with threading.Semaphore():
            pass
        condition = threading.Condition()
        with condition:
            condition.notify()
        barrier = threading.Barrier(1)
        barrier.wait()
        future = futures.Future()
        future.set_result(1)
        thread = threading.Thread(target=int)
        thread.start()
        thread.join()
        return ready, mail, jobs, condition, barrier, future, thread, Stopped()
    """
    test = """
    import gc
    from frayed import sync

    def alive():
        gc.collect()
        return sum(isinstance(thing, sync.Clocks) for thing in gc.get_objects())

    def test_use():
        before = alive()
        held = [app.use() for _ in range(20)]
        assert alive() >= before + 20 * len(held[0])
        del held
        assert alive() <= before
    """
    run(app, test).assert_outcomes(passed=1)


# The cycle collector clears weak references before it runs finalizers. An object that
# uses its event then must not leave a clock behind for the next one at that address.
STOPS_ITSELF = """
import threading

class Worker:
    def __init__(self):
        self.stopped = threading.Event()
        self.on_stop = self.stop          # a reference cycle
    def stop(self):
        self.stopped.set()
    def __del__(self):
        self.stop()

class Counter:
    n = 0
    def hit(self):
        self.n += 1
"""


def test_nothing_of_a_collected_object_passes_to_the_next(run: Run) -> None:
    test = """
    import gc, threading, pytest

    def test_workers():
        for _ in range(300):
            app.Worker()
        gc.collect()

    # Correct code: every counter is handed over through its own event.
    @pytest.mark.parametrize("i", range(20))
    def test_correct(i):
        jobs = [(app.Counter(), threading.Event()) for _ in range(50)]
        def first():
            for counter, ready in jobs:
                counter.hit()
                ready.set()
        def second():
            for counter, ready in jobs:
                ready.wait()
                counter.hit()
        threads = [threading.Thread(target=f) for f in (second, first)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
    """
    run(STOPS_ITSELF, test).assert_outcomes(passed=21)


SHARED = """
import queue

class Counter:
    n = 0
    def hit(self):
        self.n += 1

class Borg(queue.Queue):
    state = {}

    def __init__(self):
        self.__dict__ = self.state
        if not self.state:
            super().__init__()
"""


def test_copies_of_a_queue_share_its_clocks(run: Run) -> None:
    test = """
    import copy, queue, threading, pytest

    def copied():
        first = queue.Queue()
        return first, copy.copy(first)

    def copied_after_use():
        first = queue.Queue()
        first.put(0)
        first.get()
        return first, copy.copy(first)

    def shared():
        return app.Borg(), app.Borg()

    @pytest.mark.parametrize("make", [copied, copied_after_use, shared])
    def test_correct(make):
        put, get = make()
        counter = app.Counter()
        def first():
            counter.hit()
            put.put(1)
        def second():
            get.get()
            counter.hit()
        threads = [threading.Thread(target=f) for f in (second, first)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
    """
    run(SHARED, test).assert_outcomes(passed=3)


# `join` in the finalizer of an object that the cycle collector frees.
CLOSES = """
import queue

class Counter:
    n = 0
    def hit(self):
        self.n += 1

class Owner:
    def __init__(self, counter):
        self.counter = counter
        self.jobs = queue.Queue()
        self.me = self

    def __del__(self):
        self.jobs.join()
        self.counter.hit()
"""


def test_a_queue_keeps_its_clocks_for_finalizers(run: Run) -> None:
    test = """
    import _thread, gc, threading

    def test_correct():
        counter = app.Counter()
        owner = app.Owner(counter)
        owner.jobs.put(1)
        box = [owner.jobs]
        # Unknown to frayed, so they order nothing.
        dropped, stay = _thread.allocate_lock(), _thread.allocate_lock()
        dropped.acquire()
        stay.acquire()

        def work():
            jobs = box.pop()
            jobs.get()
            counter.hit()
            jobs.task_done()
            del jobs
            dropped.release()
            stay.acquire()

        worker = threading.Thread(target=work)
        worker.start()
        dropped.acquire()
        del owner
        gc.collect()
        stay.release()
    """
    run(CLOSES, test).assert_outcomes(passed=1)


def test_no_clock_is_made_once_frayed_has_stopped(run: Run) -> None:
    # A forked child stops it, and could find the clocks of an object locked.
    test = """
    import threading
    from frayed import runtime, sync

    def test_stopped():
        semaphore, event = threading.Semaphore(), threading.Event()
        runtime.deactivate()
        with semaphore:
            event.set()
        for thing in (semaphore, event):
            clocks = getattr(thing._cond._waiters, sync.CLOCKS)
            assert set(clocks) == {"condition"}, clocks
    """
    run("", test).assert_outcomes(passed=1)


def test_objects_show_nothing_of_their_clocks(run: Run) -> None:
    app = """
    import queue, threading
    from concurrent import futures

    def use():
        event, jobs = threading.Event(), queue.Queue()
        future, thread = futures.Future(), threading.Thread(target=int)
        event.set()
        jobs.put(1)
        future.set_result(1)
        thread.start()
        thread.join()
        with threading.Semaphore() as _:
            pass
        return event, jobs, future, thread

    def notified():
        condition = threading.Condition()
        with condition:
            condition.notify()
        return condition
    """
    test = """
    import collections, copy, pickle

    def test_attributes():
        event, jobs, future, thread = app.use()
        parts = [event._cond, jobs.not_empty, future._condition, thread._started._cond]
        for thing in (event, jobs, future, thread, app.notified(), *parts):
            assert not [name for name in vars(thing) if "frayed" in name], thing

    def test_waiters():
        # Where the clocks of a condition are. A subclass that keeps them gets a deque.
        waiters = app.notified()._waiters
        for copied in (copy.copy, copy.deepcopy):
            assert isinstance(copied(waiters), collections.deque)
        assert type(pickle.loads(pickle.dumps(waiters))) is collections.deque
        assert b"frayed" not in pickle.dumps(waiters)
    """
    run(app, test).assert_outcomes(passed=2)


# A class of one's own can bring a metaclass, which one of the standard library's must
# not stand in the way of.
MIXED = """
import abc, queue, typing

class Source(abc.ABC):
    @abc.abstractmethod
    def read(self): ...

class Named(typing.Protocol):
    name: str

class Singleton(type):
    made = {}

    def __call__(cls):
        return cls.made.setdefault(cls, super().__call__())

class Inbox(queue.SimpleQueue, Source):
    def read(self):
        return self.get()

class Outbox(queue.SimpleQueue, Named):
    name = "out"

class Bus(queue.SimpleQueue, metaclass=Singleton):
    pass
"""


def test_a_simple_queue_takes_a_metaclass_along(run: Run) -> None:
    test = """
    def test_classes():
        for cls in (app.Inbox, app.Outbox, app.Bus):
            box = cls()
            box.put(1)
            assert box.get() == 1
        assert app.Bus() is app.Bus()
    """
    run(MIXED, test).assert_outcomes(passed=1)


# A class of the program's with every name that frayed once had on its classes, as
# attributes of its objects, as attributes of the class, and as methods.
OWN_NAMES = """
import importlib.util, pathlib, queue, threading

NAMES = (
    "_lock", "_channel", "_notified", "_told", "_plain", "_skipped", "_key_class",
    "_exits_with_three", "_lets_go", "_learn", "_send_notified", "core", "asked",
    "compiled", "rewritten", "compiles", "pytest_loader", "config",
)


def classes(base):
    def init(self, *args):
        if args:  # of a loader
            base.__init__(self, *args)
        for name in NAMES:
            setattr(self, name, name)

    def method(name):
        return lambda self: name

    return [
        (type("OfTheObject", (base,), {"__init__": init}), getattr),
        (type("OfTheClass", (base,), dict.fromkeys(NAMES, 0)), getattr),
        (
            type("Methods", (base,), {name: method(name) for name in NAMES}),
            lambda thing, name: getattr(thing, name)(),
        ),
    ]


class Jobs(queue.Queue):
    '''A queue with a lock of the program's in the place of its own.'''

    def __init__(self, lock):
        self.own = lock
        super().__init__()

    mutex = property(lambda self: self.own, lambda self, value: None)


def outcome(call):
    try:
        return repr(call())
    except BaseException as error:
        return f"raised {type(error).__name__}: {error}"


def use_lock(lock):
    changed, told = threading.Condition(lock), []

    def tell():
        with changed:
            told.append(lock._is_owned())
            changed.notify()

    with lock:
        with changed:
            thread = threading.Thread(target=tell)
            thread.start()
            changed.wait_for(lambda: told)
    thread.join()
    did = [told, lock.acquire(False), lock.locked(), lock._recursion_count()]
    did.append(lock.__exit__(None, None, None))
    lock.acquire()
    did.append(outcome(lambda: lock.__exit__(None)))  # 3.15 wants three arguments
    if lock.locked():
        lock.release()
    did.append(outcome(lock.release))
    jobs = Jobs(lock)
    jobs.put(1)
    with jobs.mutex:
        did.append(len(jobs.queue))
    return did + [jobs.qsize(), jobs.get(), jobs.empty(), lock.locked()]


def use_queue(mail):
    mail.put(1)
    mail.put_nowait(2)
    return [mail.qsize(), mail.get(), mail.get_nowait(), mail.empty()]


def use_loader(loader):
    spec = importlib.util.spec_from_loader("plugin", loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module.VALUE


def lock_classes():
    did = []
    for cls, read in classes(type(threading.RLock())):
        lock = cls()
        did.append((use_lock(lock), [read(lock, name) for name in NAMES]))
    return did


def real_names():
    '''How often a method that the real lock has too is called, if it is overridden.'''
    calls = []

    class Counted(type(threading.RLock())):
        def _recursion_count(self):
            calls.append(1)
            return super()._recursion_count()

    use_lock(Counted())
    return len(calls)


def queue_classes():
    did = []
    for cls, read in classes(queue.SimpleQueue):
        mail = cls()
        did.append((use_queue(mail), [read(mail, name) for name in NAMES]))
    return did


def loader_classes():
    file = pathlib.Path(__file__).with_name("plugin.py")
    file.write_text("VALUE = 1")
    did = []
    for cls, read in classes(type(__loader__)):
        loader = cls("plugin", str(file))
        did.append((use_loader(loader), [read(loader, name) for name in NAMES]))
    return did
"""


def test_a_class_of_the_programs_can_use_any_name(
    run: Run, pytester: pytest.Pytester
) -> None:
    test = """
    def test_record():
        with open("outcomes", "w") as file:
            for name in ("lock_classes", "real_names", "queue_classes",
                         "loader_classes"):
                print(name, app.outcome(getattr(app, name)), file=file)
    """
    run(OWN_NAMES, test, frayed=False).assert_outcomes(passed=1)
    expected = (pytester.path / "outcomes").read_text()
    # None of the programs may end early, or there is little left to compare.
    assert not [
        line for line in expected.splitlines() if line.split()[1] == "raised"
    ], expected
    result = run(OWN_NAMES, test)
    result.assert_outcomes(passed=1)
    assert (pytester.path / "outcomes").read_text() == expected


# Also a name that nothing uses yet, such as one that is added later
@pytest.mark.parametrize(
    ("ours", "original"),
    [
        (locks.Lock, _thread.LockType),
        (locks.RLock, _thread.RLock),
        (queues.SimpleQueue, _queue.SimpleQueue),
        (queues.EarlierSimpleQueue, _queue.SimpleQueue),
        (hook.Loader, SourceFileLoader),
        (hook.TestFileLoader, SourceFileLoader),
        (sync.Waiters, deque),
        (sync.Clocks, dict),
    ],
)
def test_frayeds_classes_add_no_name_that_a_program_would_use(
    ours: type, original: type
) -> None:
    names = set(dir(ours)) - set(dir(original))
    # Attributes of the objects that are in no slot
    for cls in set(ours.__mro__) - set(original.__mro__):
        names |= set(get_annotations(cls, format=Format.STRING))
    assert not sorted(
        name
        for name in names
        if not name.startswith("_frayed_")
        and not (name.startswith("__") and name.endswith("__"))
    )


def test_a_simple_queue_works_while_the_interpreter_shuts_down(
    pytester: pytest.Pytester,
) -> None:
    result = pytester.runpython_c(
        dedent("""
        import os, queue, sys
        from frayed import sync

        patches = sync.install()

        class Box(queue.SimpleQueue):
            pass

        class Client:
            def __init__(self):
                self.jobs, self.kind = queue.SimpleQueue(), queue.SimpleQueue

            def __del__(self, write=os.write, box=Box):
                for jobs in (self.jobs, self.kind(), box()):
                    jobs.put(1)
                    jobs.put_nowait(2)
                    write(2, b"got %d%d\\n" % (jobs.get(), jobs.get_nowait()))

        sys.client = Client()
        patches.undo()
        """)
    )
    assert result.ret == 0
    assert result.errlines == ["got 12"] * 3


def test_results_of_as_completed_are_not_kept(run: Run) -> None:
    test = """
    import gc, weakref
    from concurrent import futures

    class Big:
        pass

    def test_freed():
        kept = []
        with futures.ThreadPoolExecutor(2) as pool:
            for future in futures.as_completed([pool.submit(Big) for _ in range(5)]):
                kept.append(weakref.ref(future.result()))
                del future
                gc.collect()
                assert [ref() for ref in kept[:-1]] == [None] * (len(kept) - 1)
    """
    run("", test).assert_outcomes(passed=1)


# Each callback ends the next future, which runs that one's callback, and so on. What
# frayed adds to each link shortens the longest chain that fits on the stack.
CHAINS = """
from concurrent import futures

def chain(end, length=200):
    links = [futures.Future() for _ in range(length)]
    for this, following in zip(links, links[1:]):
        this.add_done_callback(lambda _, following=following: end(following))
    end(links[0])
    return sum(link.done() for link in links)

class Truth:
    asked = 0

    def __bool__(self):
        self.asked += 1
        return True
"""


def test_nothing_of_frayed_shows_in_what_a_program_does(run: Run) -> None:
    test = """
    import threading
    from concurrent import futures
    from concurrent.futures import thread

    @pytest.mark.parametrize("end", [
        lambda future: future.set_result(1),
        lambda future: future.set_exception(OSError()),
        futures.Future.cancel,
    ])
    def test_chain(end):
        assert app.chain(end) == 200

    def test_predicate():
        truth, changed = app.Truth(), threading.Condition()
        with changed:
            assert changed.wait_for(lambda: truth) is truth
        assert truth.asked == 1

    def test_arguments_by_name():
        item = thread._WorkItem(futures.Future(), task=None)
        assert item.task is None
    """
    run(CHAINS, test).assert_outcomes(passed=5)


# What a thread does after `notify`, still under the lock, comes before every waiter's
# return, which needs that lock.
NOTIFIES = """
import threading

class Box:
    def __init__(self, changed):
        self.changed = changed
        self.ready = self.done = False
        self.n = 0

    def put(self):
        with self.changed:
            self.changed.notify_all()
            self.ready = True
            self.n = 5

    def put_by_hand(self):
        self.changed.acquire()
        self.changed.notify_all()
        self.ready = True
        self.n = 5
        self.changed.release()

    def put_nested(self):
        with self.changed:
            with self.changed:
                self.changed.notify_all()
            self.ready = True
            self.n = 5

    def put_and_wait(self):  # lets go of the lock by waiting
        with self.changed:
            self.changed.notify_all()
            self.ready = True
            self.n = 5
            self.changed.wait_for(lambda: self.done)

    def put_later(self):  # in a block of its own, which nothing hands over
        with self.changed:
            self.ready = True
            self.changed.notify_all()
        with self.changed:
            self.n = 5

    def take(self):
        with self.changed:
            self.changed.wait_for(lambda: self.ready)
        with self.changed:
            v = self.n
        with self.changed:
            self.n = v + 1
            self.done = True
            self.changed.notify_all()
"""


def test_a_notifier_hands_over_what_it_does_until_it_lets_go(run: Run) -> None:
    test = """
    import threading

    def lock():
        return threading.Condition(threading.Lock())

    @pytest.mark.parametrize("make,put", [
        (threading.Condition, "put"),
        (lock, "put"),
        (threading.Condition, "put_by_hand"),
        (lock, "put_by_hand"),
        (threading.Condition, "put_nested"),
        (threading.Condition, "put_and_wait"),
        (lock, "put_and_wait"),
    ])
    def test_correct(make, put):
        box = app.Box(make())
        together(box.take, getattr(box, put))

    @pytest.mark.parametrize("make", [threading.Condition, lock])
    def test_racy(make):
        box = app.Box(make())
        together(box.take, box.put_later)
    """
    result = run(NOTIFIES, test)
    result.assert_outcomes(passed=7, failed=2)
    result.stdout.fnmatch_lines(["*FAILED*test_racy*", "*FAILED*test_racy*"])


def test_a_result_that_raises_a_class_of_exception_is_received(run: Run) -> None:
    test = """
    import _thread
    from concurrent import futures

    def test_correct():
        counter, future = app.Counter(), futures.Future()
        ended = _thread.allocate_lock()  # unknown to frayed, so it orders nothing
        ended.acquire()
        def first():
            counter.hit()
            future.set_exception(ValueError)
            ended.release()
        def second():
            ended.acquire()  # so that `result` has nothing to wait for
            try:
                future.result()
            except ValueError:
                counter.hit()
        together(second, first)
    """
    run(SHARED, test).assert_outcomes(passed=1)


def test_what_a_task_makes_is_not_the_librarys_own(run: Run) -> None:
    test = """
    import threading
    from concurrent import futures

    def test_correct():
        with futures.ThreadPoolExecutor(1) as pool:
            event = pool.submit(threading.Event).result()
            lock = pool.submit(threading.Lock).result()
        counter = app.Counter()
        def first():
            counter.hit()
            event.set()
        def second():
            event.wait()
            counter.hit()
        together(second, first)
        def locked():
            with lock:
                counter.hit()
        together(locked, locked)
    """
    run(SHARED, test).assert_outcomes(passed=1)


def test_a_wait_for_all_tasks_of_a_queue_receives_them(run: Run) -> None:
    test = """
    import _thread, queue

    def test_correct():
        counter, jobs = app.Counter(), queue.Queue()
        jobs.put(1)
        waiting = _thread.allocate_lock()  # unknown to frayed, so it orders nothing
        waiting.acquire()
        def work():
            waiting.acquire()  # the queue's lock is free once the other thread waits
            jobs.get()
            counter.hit()
            jobs.task_done()
        def wait():
            with jobs.all_tasks_done:
                waiting.release()
                while jobs.unfinished_tasks:
                    jobs.all_tasks_done.wait(5)
            counter.hit()
        together(wait, work)
    """
    run(SHARED, test).assert_outcomes(passed=1)


# The thread that manages a process pool hears from everybody who submits a task. A task
# comes after what its submitter did, and after nothing else that goes through the pool.
def test_a_process_pool_does_not_order_those_who_share_it(run: Run) -> None:
    test = """
    import _thread
    from concurrent import futures

    def test_racy():
        counter = app.Counter()
        ended = _thread.allocate_lock()  # unknown to frayed, so it orders nothing
        ended.acquire()
        with futures.ProcessPoolExecutor(2) as pool:
            def first():
                counter.hit()
                pool.submit(abs, 1).result()
                ended.release()
            def second():
                ended.acquire()
                pool.submit(abs, 2).result()
                counter.hit()
            together(first, second)
    """
    result = run(SHARED, test)
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(["*race on Counter.n*"])


def test_a_process_task_comes_after_its_submission(run: Run) -> None:
    test = """
    import _thread, queue, time
    from concurrent import futures

    def hand_over(pool, work, counter, wait):
        handed, passed = [], _thread.allocate_lock()  # which orders nothing
        passed.acquire()
        def first():
            counter.hit()
            handed.append(pool.submit(work, 1))
            passed.release()
        def second():
            passed.acquire()
            wait(handed[0])
            counter.hit()
        together(first, second)

    @pytest.mark.parametrize("wait", [
        lambda future: future.result(),
        lambda future: futures.wait([future]).done.pop().result(),
        lambda future: list(futures.as_completed([future])),
    ])
    def test_correct(wait):
        with futures.ProcessPoolExecutor(1) as pool:
            hand_over(pool, abs, app.Counter(), wait)

    def test_cancel():
        counter = app.Counter()
        with futures.ProcessPoolExecutor(1) as pool:
            # Enough work that the last task has not started yet.
            tasks = [pool.submit(time.sleep, 0.1) for _ in range(6)]
            def first():
                counter.hit()
                assert tasks[-1].cancel()
            def second():
                with pytest.raises(futures.CancelledError):
                    tasks[-1].result()
                counter.hit()
            together(second, first)

    def test_shutdown():
        # The pool's thread cancels for whoever shuts the pool down.
        counter = app.Counter()
        pool = futures.ProcessPoolExecutor(1)
        tasks = [pool.submit(time.sleep, 0.1) for _ in range(6)]
        def first():
            counter.hit()
            pool.shutdown(wait=False, cancel_futures=True)
        def second():
            with pytest.raises(futures.CancelledError):
                tasks[-1].result()
            counter.hit()
        together(second, first)

    def test_callbacks():
        before, inside, chained = app.Counter(), app.Counter(), futures.Future()
        before.hit()
        def done(future):
            before.hit()
            inside.hit()
            chained.set_result(None)
        with futures.ProcessPoolExecutor(1) as pool:
            pool.submit(abs, 1).add_done_callback(done)
            chained.result()
            inside.hit()
    """
    run(SHARED, test).assert_outcomes(passed=6)


# The thread of a process pool runs the done callbacks of the program as well. What one
# of those cancels, it cancels for itself.
def test_a_done_callback_hands_over_the_tasks_it_cancels(run: Run) -> None:
    app = """
    class Group:
        '''Cancels the other tasks once one is done, as a batch runner does.'''

        failed = 0

        def __init__(self):
            self.others = []

        def note(self):
            self.failed += 1

        def cancel_others(self):
            for other in self.others:
                other.cancel()

        def note_and_cancel(self, future):
            self.note()
            self.cancel_others()

        def cancel_and_note(self, future):
            self.cancel_others()
            self.note()
    """
    test = """
    import time
    from concurrent import futures

    def run_batch(done):
        group = app.Group()
        with futures.ProcessPoolExecutor(1) as pool:
            first = pool.submit(time.sleep, 0.5)  # still runs when `done` is added
            group.others = [pool.submit(time.sleep, 0.01) for _ in range(6)][-1:]
            first.add_done_callback(done(group))
            with pytest.raises(futures.CancelledError):
                group.others[0].result()
            group.note()

    def test_correct():
        run_batch(lambda group: group.note_and_cancel)

    def test_racy():
        run_batch(lambda group: group.cancel_and_note)
    """
    result = run(app, test, "-rf")
    result.assert_outcomes(passed=1, failed=1)
    result.stdout.fnmatch_lines(
        ["*race on Group.failed*", "FAILED test_app.py::test_racy*"]
    )


# A shutdown ends what it cancels, and nothing that has started. `terminate_workers` and
# `kill_workers` end that too.
def test_a_shutdown_of_a_process_pool_hands_over_what_it_ends(run: Run) -> None:
    test = """
    import time
    from concurrent import futures

    def stop(seconds, how, outcome):
        counter = app.Counter()
        pool = futures.ProcessPoolExecutor(1)
        # With one worker, the last one has not started when the first one has.
        tasks = [pool.submit(time.sleep, seconds) for _ in range(6)]
        while not tasks[0].running():
            time.sleep(0.01)
        def first():
            counter.hit()
            how(pool)
        def second():
            outcome(tasks)
            counter.hit()
        together(second, first)

    def test_cancelling_leaves_what_runs():
        stop(
            0.1,
            lambda pool: pool.shutdown(wait=False, cancel_futures=True),
            lambda tasks: tasks[0].result(),
        )

    def test_a_plain_shutdown_cancels_nothing():
        stop(
            0.1,
            lambda pool: pool.shutdown(wait=False),
            lambda tasks: tasks[-1].result(),
        )

    @pytest.mark.parametrize("end", ["kill_workers", "terminate_workers"])
    def test_ending_the_workers(end):
        def broken(tasks):
            with pytest.raises(futures.BrokenExecutor):
                tasks[0].result()

        stop(30, lambda pool: getattr(pool, end)(), broken)
    """
    result = run(SHARED, test, "-rf")
    result.assert_outcomes(passed=2, failed=2)
    result.stdout.fnmatch_lines(
        [
            "*race on Counter.n*",
            "FAILED test_app.py::test_cancelling_leaves_what_runs*",
            "FAILED test_app.py::test_a_plain_shutdown_cancels_nothing*",
        ]
    )


# A signal handler can run while frayed is at work in a patch, as when a test times out.
# What it raises has to arrive.
def test_what_a_signal_handler_raises_comes_out_of_a_patch(
    run: Run, pytester: pytest.Pytester
) -> None:
    pytester.makeconftest(
        """
        import builtins, signal
        from frayed.core.python import PythonCore

        received = PythonCore.on_receive
        builtins.alarm = False

        def interrupted(self, channel, start=False):
            if builtins.alarm:
                builtins.alarm = False
                signal.raise_signal(signal.SIGINT)
            received(self, channel, start)

        PythonCore.on_receive = interrupted

        acquired = PythonCore.on_acquire

        def interrupted_acquire(self, lock):
            if builtins.alarm:
                builtins.alarm = False
                signal.raise_signal(signal.SIGINT)
            acquired(self, lock)

        PythonCore.on_acquire = interrupted_acquire
        """
    )
    app = """
    import queue, threading
    from concurrent import futures

    def taken(held):
        def use():
            try:
                with held:
                    pass
            finally:
                assert not held.locked()  # as if the handler had run before
        return use

    def lock():
        return taken(threading.Lock())

    def rlock():
        return taken(threading.RLock())

    def event():
        ready = threading.Event()
        ready.set()
        return ready.is_set

    def future():
        done = futures.Future()
        done.set_result(1)
        return done.done

    def semaphore():
        permit = threading.Semaphore()
        def use():
            with permit:
                pass
        return use

    def simple_queue():
        mail = queue.SimpleQueue()
        mail.put(1)
        return mail.get
    """
    test = """
    import builtins, signal
    from frayed import runtime

    def ring(number, frame):
        raise TimeoutError

    def ring_of_any(*args):
        raise TimeoutError

    @pytest.fixture(autouse=True, params=[ring, ring_of_any])
    def handler(request):
        previous = signal.signal(signal.SIGINT, request.param)
        yield
        signal.signal(signal.SIGINT, previous)

    @pytest.mark.parametrize(
        "make",
        [app.event, app.future, app.semaphore, app.simple_queue, app.lock, app.rlock],
    )
    def test_arrives(make):
        call = make()
        builtins.alarm = True
        with pytest.raises(TimeoutError):
            call()
        assert not runtime.faults()
    """
    run(app, test).assert_outcomes(passed=12)


# A hand-off sent after its effect can be seen is received too early now and then.
def test_a_hand_off_is_sent_before_anyone_can_see_it(run: Run) -> None:
    app = """
    import queue, threading
    from concurrent import futures

    # Each returns whether its effect can be seen by others, and what brings it about.
    def event():
        ready = threading.Event()
        return lambda: ready._flag, ready.set

    def semaphore():
        permits = threading.Semaphore(0)
        return lambda: permits._value > 0, permits.release

    def bounded():
        permits = threading.BoundedSemaphore()
        permits.acquire()
        return lambda: permits._value > 0, permits.release

    def lock():
        held = threading.Lock()
        held.acquire()
        return lambda: not held.locked(), held.release

    def simple_put():
        mail = queue.SimpleQueue()
        return lambda: not mail.empty(), lambda: mail.put(1)

    def simple_put_nowait():
        mail = queue.SimpleQueue()
        return lambda: not mail.empty(), lambda: mail.put_nowait(1)

    def queue_put():
        jobs = queue.Queue()
        # Others look at the items under the queue's lock.
        return lambda: bool(jobs.queue) and not jobs.mutex.locked(), lambda: (
            jobs.put(1)
        )

    def task_done():
        jobs = queue.Queue()
        jobs.put(1)
        jobs.get()
        return lambda: not jobs.unfinished_tasks, jobs.task_done

    def shutdown():
        jobs = queue.Queue()
        return lambda: jobs.is_shutdown and not jobs.mutex.locked(), jobs.shutdown

    def thread():
        worker = threading.Thread(target=int)
        return worker.is_alive, worker.start

    # These change their state first, under a lock that everyone needs to look at it.
    def shows(future):
        return lambda: future.done() and not future._condition._is_owned()

    def result():
        future = futures.Future()
        return lambda: future._state == "FINISHED" and not held(future), lambda: (
            future.set_result(1)
        )

    def exception():
        future = futures.Future()
        return lambda: future._state == "FINISHED" and not held(future), lambda: (
            future.set_exception(OSError())
        )

    def cancel():
        future = futures.Future()
        return lambda: future._state == "CANCELLED" and not held(future), future.cancel

    def held(future):
        return future._condition._is_owned()
    """
    test = """
    from frayed import runtime

    @pytest.mark.parametrize("make", [
        app.event, app.semaphore, app.bounded, app.lock, app.simple_put,
        app.simple_put_nowait, app.queue_put, app.task_done, app.shutdown,
        app.thread, app.result, app.exception, app.cancel,
    ])
    def test_sent_first(make, monkeypatch):
        visible, act = make()
        seen = []

        def recording(real):
            def record(channel):
                if channel is not None:
                    seen.append(visible())
                real(channel)
            return record

        monkeypatch.setattr(runtime, "sending", recording(runtime.sending))
        monkeypatch.setattr(runtime, "releasing", recording(runtime.releasing))
        act()
        assert seen and not seen[0], seen
    """
    run(app, test).assert_outcomes(passed=13)


# Each of these is correct code that a rule of its own keeps quiet.
RULES = """
import queue, threading
from concurrent import futures

class Counter:
    n = 0
    def hit(self):
        self.n += 1
"""


def test_whoever_sees_a_future_end_receives_it(run: Run) -> None:
    test = """
    import _thread
    from concurrent import futures

    # `_get_snapshot`, which 3.15 added, can see the end without taking the lock.
    @pytest.mark.skipif(
        not hasattr(futures.Future, "_get_snapshot"), reason="needs 3.15"
    )
    def test_correct():
        future, counter = futures.Future(), app.Counter()
        ended = _thread.allocate_lock()  # unknown to frayed, so it orders nothing
        ended.acquire()

        class Slow:  # holds up the thread that ends the future, before it notifies
            def add_result(self, future):
                ended.release()
                time.sleep(0.2)

        future._waiters.append(Slow())

        def first():
            counter.hit()
            future.set_result(1)

        def second():
            ended.acquire()
            assert future._get_snapshot()[0]
            counter.hit()

        together(second, first)
    """
    result = run(RULES, test)
    assert result.ret == 0
    assert not result.parseoutcomes().get("failed")


def test_a_cancellation_that_is_raised_is_received(run: Run) -> None:
    test = """
    import _thread
    from concurrent import futures

    @pytest.mark.parametrize("ask", ["result", "exception"])
    def test_correct(ask):
        counter, future = app.Counter(), futures.Future()
        cancelled = _thread.allocate_lock()  # unknown to frayed, so it orders nothing
        cancelled.acquire()
        def first():
            counter.hit()
            assert future.cancel()
            cancelled.release()
        def second():
            cancelled.acquire()
            with pytest.raises(futures.CancelledError):
                getattr(future, ask)()
            counter.hit()
        together(second, first)
    """
    run(RULES, test).assert_outcomes(passed=2)


def test_a_callback_that_is_added_as_the_future_ends_is_called(run: Run) -> None:
    test = """
    import _thread
    from concurrent import futures

    def test_correct():
        counter, future, called = app.Counter(), futures.Future(), []
        adding = _thread.allocate_lock()  # unknown to frayed
        adding.acquire()

        class Slow(list):  # holds up the thread that adds, in the middle of that
            def __iadd__(self, more):
                adding.release()
                time.sleep(0.2)
                return super().__iadd__(more)

        future._done_callbacks = Slow()

        def done(future):
            counter.hit()
            called.append(future)

        def first():
            counter.hit()
            future.add_done_callback(done)

        def second():
            adding.acquire()
            future.set_result(1)

        together(second, first)
        assert called == [future]
    """
    run(RULES, test).assert_outcomes(passed=1)


# `_condition` is private, but a future with a lock that can be taken only once works
# without frayed.
def test_a_callback_can_be_added_whatever_lock_the_future_has(run: Run) -> None:
    test = """
    import threading
    from concurrent import futures

    class Plain(futures.Future):
        def __init__(self):
            super().__init__()
            self._condition = threading.Condition(threading.Lock())

    def test_correct():
        future, called = Plain(), []
        add = lambda: future.add_done_callback(called.append)
        adder = threading.Thread(target=add, daemon=True)
        adder.start()
        adder.join(5)
        assert not adder.is_alive()
        future.set_result(1)
        assert called == [future]
    """
    run(RULES, test).assert_outcomes(passed=1)


# Only a condition on a lock of one's own can be pickled at all. A copy has its clocks
# in its attributes, which must not stand in the way of copying it again.
def test_a_condition_can_be_copied_again_and_again(run: Run) -> None:
    test = """
    import _thread, copy, pickle, threading

    class Lock:
        def __init__(self):
            self._lock = threading.Lock()
        def __reduce__(self):
            return Lock, ()
        def acquire(self, *args):
            return self._lock.acquire(*args)
        def release(self):
            self._lock.release()
        def locked(self):
            return self._lock.locked()
        def __enter__(self):
            return self.acquire()
        def __exit__(self, *args):
            self.release()

    @pytest.mark.parametrize(
        "again", [lambda c: pickle.loads(pickle.dumps(c)), copy.deepcopy]
    )
    def test_correct(again):
        counter, changed, flag = app.Counter(), threading.Condition(Lock()), []
        for _ in range(3):
            with changed:
                changed.notify_all()
            changed = again(changed)
        # The last copy still hands over.
        notified = _thread.allocate_lock()  # unknown to frayed
        notified.acquire()
        def first():
            counter.hit()
            with changed:
                flag.append(1)
                changed.notify_all()
            notified.release()
        def second():
            notified.acquire()
            with changed:
                changed.wait_for(lambda: flag)
            counter.hit()
        together(second, first)
    """
    run(RULES, test).assert_outcomes(passed=2)


def test_notifying_nobody_hands_over_to_whoever_looks_later(run: Run) -> None:
    test = """
    import _thread, threading

    def test_correct():
        counter, changed, flag = app.Counter(), threading.Condition(), []
        notified = _thread.allocate_lock()  # unknown to frayed
        notified.acquire()
        def first():
            counter.hit()
            with changed:
                flag.append(1)
                changed.notify_all()
            notified.release()
        def second():
            notified.acquire()
            with changed:
                changed.wait_for(lambda: flag)
            counter.hit()
            counter.hit()
        together(second, first)
    """
    run(RULES, test).assert_outcomes(passed=1)


# What must not order anything, or a race would be hidden.
def test_what_hands_nothing_over(run: Run) -> None:
    test = """
    import _thread, io, logging, threading
    from concurrent import futures

    def in_turn(first, second):
        done = _thread.allocate_lock()  # unknown to frayed, so it orders nothing
        done.acquire()
        def one():
            first()
            done.release()
        def two():
            done.acquire()
            second()
        together(one, two)

    def test_a_round_of_a_barrier_that_is_over():
        counter, meet = app.Counter(), threading.Barrier(2)
        over = _thread.allocate_lock()
        over.acquire()
        def early():
            counter.hit()
            meet.wait()
        def late():
            meet.wait()
            counter.hit()
        def one():
            together(early, meet.wait)
            over.release()
        def two():
            over.acquire()
            together(late, meet.wait)
        together(one, two)

    def test_a_cancel_that_fails():
        counter, future = app.Counter(), futures.Future()
        assert future.set_running_or_notify_cancel()
        def first():
            counter.hit()
            assert not future.cancel()
        def second():
            future.set_result(1)
            future.result()
            counter.hit()
        in_turn(first, second)

    @pytest.mark.parametrize("make", ["Semaphore", "BoundedSemaphore"])
    def test_a_release_of_nothing(make):
        counter, permits = app.Counter(), getattr(threading, make)()
        def first():
            counter.hit()
            with pytest.raises(ValueError):
                permits.release(0)
        def second():
            with permits:
                pass
            counter.hit()
        in_turn(first, second)

    def test_two_log_calls():
        counter = app.Counter()
        log = logging.getLogger("app")
        log.addHandler(logging.StreamHandler(io.StringIO()))
        def first():
            counter.hit()
            log.warning("first")
        def second():
            log.warning("second")
            counter.hit()
        in_turn(first, second)
    """
    run(RULES, test).assert_outcomes(failed=5)


def test_a_module_named_like_one_of_the_library_is_not_part_of_it(
    run: Run, pytester: pytest.Pytester
) -> None:
    pytester.makepyfile(
        queues="""
        import threading

        def event():
            return threading.Event()
        """
    )
    test = """
    import queues

    def test_correct():
        counter, ready = app.Counter(), queues.event()
        def first():
            counter.hit()
            ready.set()
        def second():
            ready.wait()
            counter.hit()
        together(second, first)
    """
    run(RULES, test).assert_outcomes(passed=1)


def test_a_clock_is_made_once(run: Run) -> None:
    # Two threads that need it at the same time get the same one.
    test = """
    import threading
    from frayed import runtime, sync

    def test_clock(monkeypatch):
        holder, other = threading.Condition(), []
        real = runtime.new_channel

        def new_channel():
            if not other:  # another thread gets there in between
                other.append(None)
                other[0] = sync.channel_of(holder, "x")
            return real()

        monkeypatch.setattr(runtime, "new_channel", new_channel)
        assert sync.channel_of(holder, "x") is other[0]

    def test_clocks_of_an_older_condition(monkeypatch):
        class Old:  # as one made before frayed started: its waiters carry nothing
            pass

        holder, other = Old(), []

        class Clocks(sync.Clocks):
            def __init__(self):
                super().__init__()
                if not other:
                    other.append(None)
                    other[0] = sync._clocks_of(holder)

        monkeypatch.setattr(sync, "Clocks", Clocks)
        assert sync._clocks_of(holder) is other[0]
    """
    run("", test).assert_outcomes(passed=2)


# `send` and `receive` record their own faults. What the patches do besides has to too.
def test_own_fault_beside_an_event_does_not_change_results(
    run: Run, pytester: pytest.Pytester
) -> None:
    pytester.makeconftest(
        """
        import builtins, sys
        from frayed.sync import futures, handoffs, queues

        builtins.faulted = set()

        def failing(module, name, caller):
            real = getattr(module, name)

            def fail(*args):
                if sys._getframe(1).f_code.co_name == caller:
                    builtins.faulted.add(caller)
                    raise RuntimeError("injected")
                return real(*args)

            setattr(module, name, fail)

        failing(handoffs, "made_internally", "tracked_init")
        failing(queues, "made_internally", "__new__")
        failing(futures, "receive", "_observe")
        """
    )
    test = """
    def test_use():
        assert app.use() == "used"
        assert faulted == {"tracked_init", "__new__", "_observe"}, faulted
    """
    result = run(USES, dedent(test), incomplete=True)
    result.assert_outcomes(passed=1)
    result.stdout.fnmatch_lines(["The analysis is incomplete: *", "*injected*"])


def test_patches_are_taken_out_again(pytester: pytest.Pytester) -> None:
    result = pytester.runpython_c(
        dedent("""
        import _queue, _thread, queue, threading
        from concurrent import futures
        from concurrent.futures import _base, process, thread
        from frayed import sync

        targets = [
            _queue, queue, queue.Queue, threading, threading.Thread, threading.Event,
            threading.Condition, threading.Semaphore, threading.BoundedSemaphore,
            threading.Barrier, futures, _base, _base.Future, thread._WorkItem,
            process._WorkItem, process.ProcessPoolExecutor, _thread, thread,
        ]
        before = [dict(vars(target)) for target in targets]
        patches = sync.install()
        # By identity: frayed's classes are equal to the ones that they stand for.
        changed = [
            len(vars(t)) > len(b) or any(vars(t).get(n) is not b[n] for n in b)
            for t, b in zip(targets, before)
        ]
        assert all(changed), changed
        patches.undo()
        for target, old in zip(targets, before):
            new = dict(vars(target))
            assert new.keys() == old.keys(), target
            assert [n for n in old if new[n] is not old[n]] == [], target
        print("all put back")
        """)
    )
    result.stdout.fnmatch_lines(["all put back"])


# Programs of the review of 3.1. Its core took locks of its own, which a signal handler
# or a finalizer could find taken.

ALARMS = """
import queue, threading
from concurrent import futures

def event():
    ready = threading.Event()
    ready.set()
    return ready.is_set

def future():
    done = futures.Future()
    done.set_result(1)
    return done.done

def semaphore():
    permit = threading.Semaphore()
    def use():
        with permit:
            pass
    return use

def simple_queue():
    mail = queue.SimpleQueue()
    return lambda: (mail.put(1), mail.get())
"""


@pytest.mark.skipif(not hasattr(signal, "setitimer"), reason="needs setitimer")
def test_a_time_limit_ends_tests_that_spin_on_an_event(run: Run) -> None:
    test = """
    import signal

    def ring(*_):
        pytest.fail("Timeout")

    @pytest.fixture
    def running():
        ready = app.threading.Event()
        ready.set()
        signal.signal(signal.SIGALRM, ring)
        yield ready
        signal.setitimer(signal.ITIMER_REAL, 0)
        ready.is_set()  # the program hung here

    @pytest.mark.parametrize("i", range(150))
    def test_spins(running, i):
        # Armed in here: under load, setting up can take longer than the alarm does.
        signal.setitimer(signal.ITIMER_REAL, 0.015)
        while running.is_set():
            pass
    """
    result = run(ALARMS, test, timeout=120)
    result.assert_outcomes(failed=150)
    result.stdout.fnmatch_lines(["*Failed: Timeout*"])


@pytest.mark.skipif(not hasattr(signal, "setitimer"), reason="needs setitimer")
def test_no_alarm_is_lost_in_a_patched_class(run: Run) -> None:
    test = """
    import signal

    class Late(TimeoutError):
        pass

    def ring(*_):
        raise Late

    @pytest.mark.parametrize("i", range(25))
    @pytest.mark.parametrize(
        "make", [app.event, app.future, app.semaphore, app.simple_queue]
    )
    def test_alarm(make, i):
        call = make()
        signal.signal(signal.SIGALRM, ring)
        end = time.monotonic() + 5
        with pytest.raises(Late):
            signal.setitimer(signal.ITIMER_REAL, 0.02)
            while time.monotonic() < end:
                call()
    """
    run(ALARMS, test, timeout=120).assert_outcomes(passed=100)


def test_a_finalizer_with_a_lock_does_not_deadlock_a_simple_queue(run: Run) -> None:
    app = """
    import queue, threading

    lock = threading.RLock()  # re-entrant, because a finalizer takes it
    items = queue.SimpleQueue()  # documented as safe to use in and around finalizers

    class Connection:
        def __init__(self):
            self.me = self  # only the garbage collector frees it

        def __del__(self):
            with lock:
                pass
    """
    test = """
    import threading

    def test_both_end():
        stop = time.monotonic() + 3

        def first():
            while time.monotonic() < stop:
                app.Connection()
                app.items.put(1)
                app.items.get()

        def second():
            while time.monotonic() < stop:
                with app.lock:
                    app.items.put(1)
                    app.items.get()

        threads = [threading.Thread(target=f, daemon=True) for f in (first, second)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(30)
        assert not any(thread.is_alive() for thread in threads)
    """
    run(app, test, timeout=120).assert_outcomes(passed=1)


# The finalizers of thread-local data run when a thread's code is over, after everything
# that frayed does in the thread has ended too.
def test_a_finalizer_of_thread_local_data_is_part_of_its_thread(run: Run) -> None:
    app = """
    import threading

    class Stats:
        closed = 0

        def close(self):
            self.closed += 1

    class Connection:
        def __init__(self, stats, done=None):
            self.stats, self.done, self.queries = stats, done, 0
            self.lock = threading.Lock()

        def query(self):
            self.queries += 1

        def __del__(self):
            with self.lock:  # to let go of it is a step of the thread, like any
                self.queries = 0
            if self.stats:
                self.stats.close()
            if self.done:
                self.done.release()

    local = threading.local()

    def work(stats=None, done=None):
        local.connection = Connection(stats, done)
        local.connection.query()
        local.connection.query()
    """
    test = """
    import _thread, threading
    from concurrent import futures

    @pytest.fixture(autouse=True)
    def another_thread():  # or frayed keeps nothing while there is only one
        over = threading.Event()
        thread = threading.Thread(target=over.wait)
        thread.start()
        yield
        over.set()
        thread.join()

    def test_correct_its_own_connection():
        together(app.work, app.work)

    def test_correct_after_join():
        stats = app.Stats()
        together(lambda: app.work(stats), pause=0)
        together(lambda: app.work(stats), pause=0)
        stats.close()

    def test_correct_after_the_pool():
        stats = app.Stats()
        with futures.ThreadPoolExecutor(1) as pool:
            pool.submit(app.work, stats).result()
        stats.close()

    def test_racy_two_that_end_on_their_own():
        stats = app.Stats()
        together(lambda: app.work(stats), lambda: app.work(stats))

    def test_racy_without_a_join():
        stats, done = app.Stats(), _thread.allocate_lock()  # unknown to frayed
        done.acquire()
        thread = threading.Thread(target=app.work, args=(stats, done))
        thread.start()
        done.acquire()
        stats.close()
        thread.join()
    """
    result = run(app, test, "-rf")
    result.assert_outcomes(passed=3, failed=2)
    result.stdout.fnmatch_lines(
        [
            "FAILED test_app.py::test_racy_two_that_end_on_their_own*",
            "FAILED test_app.py::test_racy_without_a_join*",
        ]
    )

"""Modules that were imported before frayed started, as by a pytest plugin."""

import os
import re

import pytest

from tests.conftest import Run

# A thread that is woken by releasing a lock, like Trio's thread cache
WORKER = """
from threading import Lock, Thread

class Worker:
    def __init__(self):
        self.go = Lock()
        self.go.acquire()
        self.job = None
        Thread(target=self.loop, daemon=True).start()

    def loop(self):
        while True:
            self.go.acquire()
            job, done = self.job
            job()
            done.release()

    def run(self, job):
        done = Lock()
        done.acquire()
        self.job = job, done
        self.go.release()
        done.acquire()
"""

# Every class and function that frayed replaces in a module of the standard library, and
# that a module can hold under a name of its own
NAMES = """
from _thread import RLock as Recursive
from concurrent.futures import as_completed, wait
from queue import SimpleQueue
from threading import Lock as Mutex

class Box:
    def __init__(self):
        self.lock = Mutex()
        self.recursive = Recursive()

def mailbox():
    return SimpleQueue()

def finished(pool, job):
    wait([pool.submit(job)])

def completed(pool, job):
    list(as_completed([pool.submit(job)]))
"""


@pytest.mark.parametrize("plugin", ["app", "plug"])
def test_a_lock_of_a_module_imported_early_hands_over(
    run: Run, pytester: pytest.Pytester, plugin: str
) -> None:
    pytester.makepyfile(plug="import app")
    test = """
    import types

    W = app.Worker()

    def test_correct_state():
        for _ in range(3):
            state = types.SimpleNamespace(ran=0)

            def job():
                state.ran += 1

            state.ran = 0
            W.run(job)
            W.run(job)
            assert state.ran == 2
    """
    result = run(WORKER, test, "-p", plugin)
    result.assert_outcomes(passed=1)
    result.stdout.fnmatch_lines(["Not analysed, imported too early: *app*"])


def test_every_name_of_a_replacement_is_seen(run: Run) -> None:
    test = """
    from concurrent.futures import ThreadPoolExecutor
    from types import SimpleNamespace

    def test_correct_lock():
        box, state = app.Box(), SimpleNamespace(n=0)

        def add():
            with box.lock:
                state.n += 1

        together(add, add, pause=0.05)

    def test_correct_rlock():
        box, state = app.Box(), SimpleNamespace(n=0)

        def add():
            with box.recursive, box.recursive:
                state.n += 1

        together(add, add, pause=0.05)

    def test_correct_simple_queue():
        mail = app.mailbox()

        def give():
            data = SimpleNamespace(n=0)
            data.n += 1
            mail.put(data)

        def take():
            data = mail.get()
            data.n += 1

        together(give, take, pause=0.05)

    @pytest.mark.parametrize("wait_for", [app.finished, app.completed])
    def test_correct_task(wait_for):
        state = SimpleNamespace(n=0)

        def add():
            state.n += 1

        pool = ThreadPoolExecutor(1)
        wait_for(pool, add)
        state.n += 1
        pool.shutdown()
    """
    run(NAMES, test, "-p", "app").assert_outcomes(passed=5)


def test_a_race_next_to_such_a_lock_is_still_found(run: Run) -> None:
    test = """
    from types import SimpleNamespace

    def counting(*adds):
        box, state = app.Box(), SimpleNamespace(n=0)

        def locked():
            with box.lock:
                state.n += 1

        def unlocked():
            state.n += 1

        calls = {"locked": locked, "unlocked": unlocked}
        together(*(calls[add] for add in adds), pause=0.05)

    def test_correct_both_locked():
        counting("locked", "locked")

    def test_racy_one_unlocked():
        counting("locked", "unlocked")
    """
    result = run(NAMES, test, "-p", "app")
    result.assert_outcomes(passed=1, failed=1)
    result.stdout.fnmatch_lines(["FAILED test_app.py::test_racy*"])


# Modules that frayed can't see every lock or queue of, then two that it can
UNSEEN = {
    "global_lock": "import threading\nLOCK = threading.Lock()",
    "global_queue": "import queue\nMAIL = queue.SimpleQueue()",
    "global_condition": "import threading\nREADY = threading.Condition()",
    "class_lock": "import threading\nclass Box:\n    lock = threading.RLock()",
    "class_factory": (
        "from threading import Lock\nclass Box:\n    factory = staticmethod(Lock)"
    ),
    "default_factory": (
        "from threading import Lock\ndef make(factory=Lock):\n    return factory()"
    ),
    "keyword_factory": (
        "from threading import Lock\ndef make(*, factory=Lock):\n    return factory()"
    ),
    "closure_factory": (
        "from threading import Lock\n"
        "def maker(factory):\n    return lambda: factory()\n"
        "make = maker(Lock)"
    ),
    "field_factory": (
        "import dataclasses\nfrom threading import Lock\n"
        "@dataclasses.dataclass\nclass Box:\n"
        "    lock: object = dataclasses.field(default_factory=Lock)"
    ),
    "nested_class": (
        "import threading\nclass Outer:\n    class Inner:\n"
        "        lock = threading.Lock()"
    ),
    "derived_queue": "import queue\nclass Mail(queue.SimpleQueue):\n    pass",
    "derived_rlock": "from _thread import RLock\nclass Owned(RLock):\n    pass",
    "derived_in_a_registry": (
        "import queue\nKINDS = {}\ndef register():\n"
        "    class Mail(queue.SimpleQueue):\n        pass\n"
        "    KINDS['mail'] = Mail\n"
        "register()"
    ),
    "derived_condition": (
        "import threading\nclass Ready(threading.Condition):\n    pass\nREADY = Ready()"
    ),
    "wait_default": (
        "from concurrent.futures import wait\ndef waiting(how=wait):\n    return how"
    ),
    "each_default": (
        "from concurrent.futures import as_completed\n"
        "def waiting(how=as_completed):\n    return how"
    ),
    "class_method": (
        "from threading import Lock\nclass Box:\n    @classmethod\n"
        "    def make(cls, factory=Lock):\n        return factory()"
    ),
    "property_default": (
        "from threading import Lock\nclass Box:\n    @property\n"
        "    def lock(self, factory=Lock):\n        return factory()"
    ),
}
SEEN = {
    "seen_by_name": "from queue import SimpleQueue\nfrom threading import Lock",
    "no_lock": "import threading\ndef start(kind=threading.Thread):\n    return kind",
    # What a function of another module keeps is that module's.
    "borrowed": "from default_factory import make",
}
WRONG = "Reports about code that uses these may be wrong, as frayed can't see"


def make_library(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch, sources: dict[str, str]
) -> None:
    """Make modules that can be imported and that frayed does not analyse."""
    library = pytester.mkdir("library")
    # What is in a virtual environment is not analysed.
    (library / "pyvenv.cfg").write_text("")
    for name, source in sources.items():
        (library / f"{name}.py").write_text(source)
    path = [str(library), os.environ.get("PYTHONPATH")]
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join(filter(None, path)))


@pytest.mark.parametrize("workers", [0, 1])
def test_modules_with_a_lock_that_frayed_cannot_see_are_named(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch, workers: int
) -> None:
    make_library(pytester, monkeypatch, UNSEEN | SEEN)
    # This run can be in a worker itself.
    monkeypatch.delenv("PYTEST_XDIST_WORKER", raising=False)
    # With workers only they import these, so the run has to learn of them from there.
    pytester.makepyfile(
        plug=f"""
            import os

            if not {workers} or "PYTEST_XDIST_WORKER" in os.environ:
                import {", ".join(UNSEEN | SEEN)}
        """,
        test_app="""
            import global_lock, threading, time
            from types import SimpleNamespace

            def test_reported_although_correct():
                state = SimpleNamespace(n=0)

                def add():
                    with global_lock.LOCK:
                        state.n += 1

                threads = [threading.Thread(target=add) for _ in range(2)]
                for thread in threads:
                    thread.start()
                    time.sleep(0.05)
                for thread in threads:
                    thread.join()
        """,
    )
    spread = ["-n", str(workers)] if workers else ["-p", "no:xdist"]
    result = pytester.runpytest_subprocess("--frayed", "-p", "plug", *spread)
    result.assert_outcomes(failed=1)
    text = result.stdout.str()
    pattern = f"^{WRONG} every lock and queue [a-z ]+: (.*?)\\. See "
    [named] = re.findall(pattern, text, re.M)
    assert set(UNSEEN) <= set(named.split(", "))
    assert not set(SEEN) & set(named.split(", "))


def test_a_run_without_reports_names_no_module_for_them(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch, run: Run
) -> None:
    make_library(pytester, monkeypatch, {"global_lock": UNSEEN["global_lock"]})
    pytester.makepyfile(plug="import global_lock")
    result = run("", "def test_nothing(): pass", "-p", "plug")
    result.stdout.no_fnmatch_line(f"{WRONG}*")


# Data of one thread, found by each of the four through a name of the module
PER_THREAD = """
from threading import current_thread, get_ident, get_native_id, local
from types import SimpleNamespace

def by_local():
    kept = local()

    def mine():
        if not hasattr(kept, "box"):
            kept.box = SimpleNamespace(n=0)
        return kept.box

    return mine

def by_ident():
    boxes = {}
    return lambda: boxes.setdefault(get_ident(), SimpleNamespace(n=0))

def by_native_id():
    boxes = {}
    return lambda: boxes.setdefault(get_native_id(), SimpleNamespace(n=0))

def by_current_thread():
    boxes = {}
    return lambda: boxes.setdefault(current_thread(), SimpleNamespace(n=0))
"""


@pytest.mark.parametrize("by", ["local", "ident", "native_id", "current_thread"])
def test_thread_data_of_a_module_imported_early_is_seen(run: Run, by: str) -> None:
    test = f"""
    from concurrent.futures import ThreadPoolExecutor
    from types import SimpleNamespace

    def test_correct():
        mine, gate = app.by_{by}(), threading.Event()

        def add():
            mine().n += 1

        # Both tasks on the one worker that the gate leaves free
        with ThreadPoolExecutor(2) as pool:
            pool.submit(gate.wait, 30)
            first, second = pool.submit(add), pool.submit(add)
            first.result(), second.result()
            gate.set()

    def test_racy():
        mine, shared = app.by_{by}(), SimpleNamespace(n=0)

        def add():
            mine().n += 1
            shared.n += 1

        with ThreadPoolExecutor(1) as pool:
            task = pool.submit(add)
            shared.n += 1
            task.result()
    """
    result = run(PER_THREAD, test, "-p", "app")
    result.assert_outcomes(passed=1, failed=1)
    result.stdout.fnmatch_lines(
        [
            "frayed: read-modify-write race on SimpleNamespace.n",
            "FAILED test_app.py::test_racy - *",
        ]
    )


def test_the_thread_local_class_in_python_is_seen_if_imported_early(run: Run) -> None:
    test = """
    from concurrent.futures import ThreadPoolExecutor
    from types import SimpleNamespace

    def test_correct():
        kept, gate = app.local(), threading.Event()

        def add():
            if not hasattr(kept, "box"):
                kept.box = SimpleNamespace(n=0)
            kept.box.n += 1

        with ThreadPoolExecutor(2) as pool:
            pool.submit(gate.wait, 30)
            first, second = pool.submit(add), pool.submit(add)
            first.result(), second.result()
            gate.set()
    """
    app = "from _threading_local import local"
    run(app, test, "-p", "app").assert_outcomes(passed=1)


# Modules that keep something for each thread that frayed can't see, then two that don't
DATA_UNSEEN = {
    "plain_local": "import threading\nDATA = threading.local()",
    "class_data": "import threading\nclass Box:\n    data = threading.local()",
    "local_default": (
        "from threading import local\ndef make(kind=local):\n    return kind()"
    ),
    "ident_default": (
        "from threading import get_ident\ndef key(how=get_ident):\n    return how()"
    ),
    "native_attribute": (
        "import threading\nclass Box:\n    key = threading.get_native_id"
    ),
    "asking_closure": (
        "from threading import current_thread\n"
        "def maker(how):\n    return lambda: how()\n"
        "who = maker(current_thread)"
    ),
    "derived_local": "from threading import local\nclass Mine(local):\n    pass",
}
DATA_SEEN = {
    "data_by_name": "from threading import current_thread, get_ident, local",
    # The hooks go on a class that was derived from the thread-local class before.
    "subclass_only": (
        "import threading\nclass Mine(threading.local):\n    pass\nMINE = Mine()"
    ),
}
DATA_DOUBT = "Reports about tasks of pools that use these may be wrong, as frayed can't"


@pytest.mark.parametrize("workers", [0, 1])
@pytest.mark.parametrize("pool", [False, True], ids=["threads", "pool"])
def test_modules_with_thread_data_that_frayed_cannot_see_are_named(
    pytester: pytest.Pytester,
    monkeypatch: pytest.MonkeyPatch,
    pool: bool,
    workers: int,
) -> None:
    make_library(pytester, monkeypatch, DATA_UNSEEN | DATA_SEEN)
    # This run can be in a worker itself.
    monkeypatch.delenv("PYTEST_XDIST_WORKER", raising=False)
    pytester.makepyfile(
        plug=f"import {', '.join(DATA_UNSEEN | DATA_SEEN)}",
        test_app=f"""
            import threading, time
            from concurrent.futures import ThreadPoolExecutor
            from types import SimpleNamespace

            def test_racy():
                state = SimpleNamespace(n=0)

                def add():
                    state.n += 1

                threads = [threading.Thread(target=add) for _ in range(2)]
                for thread in threads:
                    thread.start()
                for thread in threads:
                    thread.join()
                if {pool}:
                    with ThreadPoolExecutor(1) as made:
                        made.submit(int).result()
        """,
    )
    spread = ["-n", str(workers)] if workers else ["-p", "no:xdist"]
    result = pytester.runpytest_subprocess("--frayed", "-p", "plug", *spread)
    result.assert_outcomes(failed=1)
    text = result.stdout.str()
    if not pool:
        assert DATA_DOUBT not in text
        return
    pattern = f"^{DATA_DOUBT} see all that they keep for each thread: (.*?)\\. See "
    [named] = re.findall(pattern, text, re.M)
    assert set(named.split(", ")) == set(DATA_UNSEEN)


def test_modules_that_are_named_as_too_early_are_said_to_be_in_doubt(run: Run) -> None:
    test = """
    from types import SimpleNamespace

    def test_racy():
        state = SimpleNamespace(n=0)

        def add():
            state.n += 1

        together(add, add, pause=0.05)
    """
    result = run(WORKER, test, "-p", "app")
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(
        [
            "Not analysed, imported too early: app",
            "Reports about code that uses them may be wrong, as frayed may not see"
            ' their locks. See "Modules that are imported early" in frayed\'s guide.',
        ],
        consecutive=True,
    )


def test_without_a_report_nothing_is_said_to_be_in_doubt(run: Run) -> None:
    result = run(WORKER, "def test_nothing(): pass", "-p", "app")
    result.stdout.fnmatch_lines(["Not analysed, imported too early: app"])
    result.stdout.no_fnmatch_line("Reports about*")


# A script that has modules imported before it starts frayed, and looks at their names
# before and after
BEFORE_AND_AFTER = """
import sys, threading, pytest
import other, app

def names():
    return {(module.__name__, name): value
            for module in (other, app) for name, value in vars(module).items()}

def same(before, after):
    assert before.keys() == after.keys(), before.keys() ^ after.keys()
    changed = [name for name in before if before[name] is not after[name]]
    assert not changed, changed
"""
OTHER = "from threading import Lock\nfrom concurrent.futures import wait\n"
EARLY = """
from _thread import RLock
from concurrent.futures import as_completed
from queue import SimpleQueue
from threading import Lock, Lock as Mutex
from threading import current_thread, get_ident, get_native_id, local

rebound, deleted = Lock, Lock
"""


def test_every_name_is_put_back(pytester: pytest.Pytester) -> None:
    pytester.makepyfile(
        other=OTHER,
        app=EARLY,
        test_app="""
            import pytest, threading, app

            def test_the_names_are_frayeds():
                assert app.Mutex is threading.Lock and app.Lock is threading.Lock
                for name in ["current_thread", "get_ident", "get_native_id", "local"]:
                    assert getattr(app, name) is getattr(threading, name), name
                app.rebound = "the program's"
                del app.deleted

            def test_a_run_inside_the_run():
                before = dict(vars(app))
                code = pytest.main(["--frayed", "-p", "no:xdist", "inner.py"])
                assert code == 0
                changed = [n for n in before if vars(app)[n] is not before[n]]
                assert vars(app).keys() == before.keys() and not changed, changed
                assert app.Mutex is threading.Lock
        """,
        inner="""
            import threading, app

            def test_inside():
                assert app.Mutex is threading.Lock
        """,
        script=BEFORE_AND_AFTER
        + """
before = names()
assert pytest.main(["--frayed", "-p", "no:xdist", "test_app.py"]) == 0
after = names()
# What the program has changed itself stays as it left it.
assert after.pop(("app", "rebound")) == "the program's"
assert ("app", "deleted") not in after
del before["app", "rebound"], before["app", "deleted"]
same(before, after)
print("put back")
""",
    )
    result = pytester.runpython(pytester.path / "script.py")
    result.stdout.fnmatch_lines(["put back"])


@pytest.mark.parametrize("fails", ["while looking through", "after the patches"])
def test_every_name_is_put_back_after_a_start_that_failed(
    pytester: pytest.Pytester, fails: str
) -> None:
    pytester.makepyfile(
        other=OTHER,
        app=EARLY,
        test_app="def test_nothing(): pass",
        script=BEFORE_AND_AFTER
        + f"FAILS = {fails!r}\n"
        + """
from frayed import runtime
from frayed.sync import earlier

kept = earlier._kept

# Fails when `other` has its new names already, and `app` too.
def broken(module, names):
    if module == "app":
        raise RuntimeError("injected")
    return kept(module, names)

def inactive(core):
    raise RuntimeError("injected")

if FAILS == "after the patches":
    runtime.activate = inactive
else:
    earlier._kept = broken
before = names()
pytest.main(["--frayed", "-p", "no:xdist", "test_app.py"])
same(before, names())
print("put back")
""",
    )
    result = pytester.runpython(pytester.path / "script.py")
    result.stdout.fnmatch_lines(["*frayed could not start*", "*injected*", "put back"])


def test_looking_through_the_modules_runs_nothing_of_the_program(
    pytester: pytest.Pytester,
) -> None:
    pytester.makepyfile(
        lazy="import pathlib\npathlib.Path('loaded').write_text('')",
        asked="""
            from threading import Lock

            CALLS = []

            def __getattr__(name):
                CALLS.append(name)
                raise AttributeError(name)
        """,
        odd="""
            from threading import Lock

            CALLS = []

            class Meta(type):
                def __getattribute__(cls, name):
                    CALLS.append(name)
                    return super().__getattribute__(name)

                def __eq__(cls, other):
                    CALLS.append("eq")
                    return False

                __hash__ = type.__hash__

            class Odd(metaclass=Meta):
                pass

            class Holder:
                member = Odd()

            class Claims:
                @property
                def __class__(self):
                    CALLS.append("class")
                    return type

                def __eq__(self, other):
                    CALLS.append("eq")
                    return False

                __hash__ = object.__hash__

            value = Claims()
        """,
        # Apart from `odd`, as the look through a module ends at a lock that it finds
        named_oddly="""
            import threading

            CALLS = []

            class Ready(threading.Condition):
                @property
                def __dict__(self):
                    CALLS.append("dict")
                    return {}

            READY = Ready()

            class Name(str):
                def __hash__(self):
                    CALLS.append("hash")
                    return super().__hash__()

            globals()[Name("alias")] = threading.Lock
        """,
        script="""
            import importlib.util, pathlib, sys, threading
            import asked, named_oddly, odd
            from frayed import sync

            spec = importlib.util.find_spec("lazy")
            spec.loader = importlib.util.LazyLoader(spec.loader)
            module = importlib.util.module_from_spec(spec)
            sys.modules["lazy"] = module
            spec.loader.exec_module(module)
            # Anything can be in there, under anything.
            sys.modules["not_a_module"] = odd.value
            sys.modules[42] = asked
            odd.CALLS.clear()
            named_oddly.CALLS.clear()

            patches = sync.install()
            assert asked.Lock is threading.Lock and odd.Lock is threading.Lock
            patches.undo()
            assert not pathlib.Path("loaded").exists()
            calls = [asked.CALLS, odd.CALLS, named_oddly.CALLS]
            assert calls == [[], [], []], calls
            print("quiet")
        """,
    )
    result = pytester.runpython(pytester.path / "script.py")
    result.stdout.fnmatch_lines(["quiet"])


def test_modules_that_change_meanwhile_are_left_as_they_are(
    pytester: pytest.Pytester,
) -> None:
    pytester.makepyfile(
        app="""
            from threading import Lock, Lock as Mutex

            class Box:
                factory = Lock
        """,
        script="""
            import sys, threading, types
            import app
            from frayed import modules, sync
            from frayed.sync import earlier

            steps = []

            # What another thread can do at any moment, here between any two lines
            def change(frame, event, arg):
                code = frame.f_code
                if code.co_name == "set_item" and event == "call":
                    if frame.f_locals["name"] == "Mutex":
                        app.Mutex = "the program's"
                elif code.co_filename not in (earlier.__file__, modules.__file__):
                    return None
                sys.modules[f"made_{len(steps)}"] = types.ModuleType("made")
                setattr(app, f"added_{len(steps)}", 0)
                setattr(app.Box, f"added_{len(steps)}", 0)
                steps.append(event)
                return change

            sys.settrace(change)
            try:
                patches = sync.install()
            finally:
                sys.settrace(None)
            assert steps and app.Lock is threading.Lock and app.Mutex == "the program's"
            patches.undo()
            assert app.Mutex == "the program's"
            print("left alone")
        """,
    )
    result = pytester.runpython(pytester.path / "script.py")
    result.stdout.fnmatch_lines(["left alone"])


# Classes that are derived from the originals while the module is imported, which call
# their originals by name, and one that is only kept in a registry
DERIVED = """
from _thread import RLock
from queue import SimpleQueue
from threading import Lock

class Mail(SimpleQueue):
    def __init__(self):
        super(SimpleQueue, self).__init__()

    def put(self, item):
        SimpleQueue.put(self, ("mail", item))

def made():
    return SimpleQueue.__new__(Mail)

def register(kinds):
    class Owned(RLock):
        def acquire(self, *args):
            return RLock.acquire(self, *args)

    kinds["owned"] = Owned

KINDS = {}
register(KINDS)
"""


def test_a_name_stays_where_a_class_is_derived_from_it(run: Run) -> None:
    test = """
    import threading

    def test_derived_classes_work():
        mail = app.made()
        mail.put(1)
        assert mail.get() == ("mail", 1)
        app.Mail().put(2)
        owned = app.KINDS["owned"]()
        owned.acquire()
        owned.release()

    def test_other_names_are_replaced():
        assert app.Lock is threading.Lock
    """
    run(DERIVED, test, "-p", "app").assert_outcomes(passed=2)


def test_a_name_stays_where_a_derived_class_of_another_module_is(
    run: Run, pytester: pytest.Pytester
) -> None:
    pytester.makepyfile(
        base="""
            from queue import SimpleQueue

            class Mail(SimpleQueue):
                pass
        """
    )
    app = """
    from queue import SimpleQueue
    from base import Mail

    def made():
        return SimpleQueue.__new__(Mail)
    """
    test = """
    def test_made():
        assert app.made().empty()
    """
    run(app, test, "-p", "app").assert_outcomes(passed=1)


def test_a_name_stays_where_a_class_is_derived_from_a_derived_one(
    run: Run, pytester: pytest.Pytester
) -> None:
    pytester.makepyfile(
        base="""
            from queue import SimpleQueue

            class Mail(SimpleQueue):
                pass
        """
    )
    # Only in a registry, so that no name of the module gives the class away
    app = """
    from queue import SimpleQueue
    import base

    def register(kinds):
        class Loud(base.Mail):
            def __init__(self):
                super(SimpleQueue, self).__init__()

        kinds["loud"] = Loud

    KINDS = {}
    register(KINDS)
    """
    test = """
    def test_made():
        assert app.KINDS["loud"]().empty()
    """
    run(app, test, "-p", "app").assert_outcomes(passed=1)


def test_queues_from_before_are_instances_of_what_the_name_means(run: Run) -> None:
    app = """
    from queue import SimpleQueue

    EARLY = SimpleQueue()
    """
    test = """
    import pickle, queue

    def test_instances():
        assert app.SimpleQueue is not queue.SimpleQueue
        assert isinstance(app.EARLY, app.SimpleQueue)
        assert issubclass(type(app.EARLY), app.SimpleQueue)
        assert isinstance(queue.SimpleQueue(), app.SimpleQueue)
        assert type(app.SimpleQueue()) is app.SimpleQueue

    def test_pickle():
        assert pickle.loads(pickle.dumps(app.SimpleQueue)) is app.SimpleQueue
        with pytest.raises(TypeError, match="cannot pickle '_queue.SimpleQueue'"):
            pickle.dumps(app.SimpleQueue())
    """
    run(app, test, "-p", "app").assert_outcomes(passed=2)


def test_a_queue_of_the_original_can_be_used_by_the_name_of_the_class(
    run: Run, pytester: pytest.Pytester
) -> None:
    # `queue.SimpleQueue` is frayed's also for a class that was derived from the real
    pytester.makepyfile(
        base="""
            import queue

            class Mail(queue.SimpleQueue):
                def put(self, item):
                    queue.SimpleQueue.put(self, item)
        """
    )
    app = """
    import base
    from queue import SimpleQueue

    EARLY = SimpleQueue()

    def use(mail):
        SimpleQueue.put(mail, 1)
        SimpleQueue.put_nowait(mail, 2)
        return [SimpleQueue.get(mail), SimpleQueue.get_nowait(mail)]
    """
    test = """
    import base

    def test_early():
        assert app.use(app.EARLY) == [1, 2]

    def test_derived():
        mail = base.Mail()
        mail.put(0)
        assert mail.get() == 0
    """
    run(app, test, "-p", "app").assert_outcomes(passed=2)


def test_a_table_keyed_by_the_originals_finds_frayeds_classes(run: Run) -> None:
    app = """
    from _thread import RLock
    from queue import SimpleQueue
    from threading import Lock

    KINDS = {Lock: "lock", RLock: "rlock", SimpleQueue: "queue"}
    """
    test = """
    import threading

    def test_found():
        assert app.KINDS[app.Lock] == app.KINDS[type(app.Lock())] == "lock"
        assert app.KINDS[app.RLock] == app.KINDS[type(threading.RLock())] == "rlock"
        assert app.KINDS[app.SimpleQueue] == "queue"
        assert app.KINDS[type(app.SimpleQueue())] == "queue"
        assert app.KINDS[threading.Lock().__class__] == "lock"
        assert type(app.Lock()) in (app.RLock, app.Lock)

    def test_a_class_of_the_programs_stands_for_itself():
        class Own(type(threading.RLock())):
            original = reduced = "the program's"

        assert Own == Own and Own != app.RLock and Own not in app.KINDS
        assert Own != "the program's" and isinstance(Own(), Own)
    """
    run(app, test, "-p", "app").assert_outcomes(passed=2)


def test_a_tool_keeps_its_own_classes(run: Run, pytester: pytest.Pytester) -> None:
    pytester.makepyfile(
        tool="""
            import functools, queue, threading
            from concurrent import futures

            _real, _real_rlock = threading.Lock, threading._CRLock

            class CountedLock:
                def __init__(self):
                    self._lock = _real()

                def acquire(self, *args):
                    return self._lock.acquire(*args)

                def release(self):
                    self._lock.release()

                def locked(self):
                    return self._lock.locked()

                def _at_fork_reinit(self):
                    self._lock._at_fork_reinit()

                def __enter__(self):
                    return self._lock.__enter__()

                def __exit__(self, *args):
                    return self._lock.__exit__(*args)

            class CountedQueue(queue.SimpleQueue):
                pass

            def counted_rlock(*args, **kwargs):
                return _real_rlock(*args, **kwargs)

            CALLS = []
            _wait = futures.wait

            @functools.wraps(_wait)
            def counting_wait(*args, **kwargs):
                CALLS.append(1)
                return _wait(*args, **kwargs)

            threading.Lock, threading._CRLock = CountedLock, counted_rlock
            queue.SimpleQueue, futures.wait = CountedQueue, counting_wait
        """,
        late="""
            from concurrent.futures import wait
            from queue import SimpleQueue
            from threading import Lock, _CRLock

            KEPT = (Lock, _CRLock, SimpleQueue, wait)
        """,
    )
    app = "from threading import Lock"
    test = """
    import threading
    from concurrent.futures import ThreadPoolExecutor
    from types import SimpleNamespace
    import late, tool

    def test_its_classes_stay():
        kept = (late.Lock, late._CRLock, late.SimpleQueue)
        assert kept == (tool.CountedLock, tool.counted_rlock, tool.CountedQueue)
        assert (tool.CountedLock, tool.counted_rlock) == kept[:2]

    def test_the_real_class_is_replaced_although_the_tool_came_later():
        assert app.Lock is threading.Lock

    def test_correct_wait_that_the_tool_counts():
        state = SimpleNamespace(n=0)

        def add():
            state.n += 1

        pool = ThreadPoolExecutor(1)
        late.wait([pool.submit(add)])
        state.n += 1
        pool.shutdown()
        assert tool.CALLS
    """
    result = run(app, test, "-p", "app", "-p", "tool", "-p", "late")
    result.assert_outcomes(passed=3)


def test_a_module_that_the_program_drops_is_freed(
    run: Run, pytester: pytest.Pytester
) -> None:
    pytester.makepyfile(plug="import app\ndel app")
    app = """
    from threading import Lock

    class Connection:
        pass

    CONNECTION = Connection()
    """
    test = """
    import gc, sys, weakref

    def test_dropped():
        global app
        held = weakref.ref(app.CONNECTION)
        del sys.modules["app"], app
        gc.collect()
        assert held() is None  # as without frayed
    """
    run(app, test, "-p", "plug").assert_outcomes(passed=1)


def test_the_standard_library_under_a_second_name_is_left_alone(run: Run) -> None:
    app = """
    import _thread, sys

    sys.modules["app.moves._thread"] = _thread
    """
    test = """
    import _thread

    def test_names():
        assert type(_thread.allocate_lock()) is _thread.LockType is _thread.lock
        assert type(_thread.RLock()) is _thread.RLock
    """
    run(app, test, "-p", "app").assert_outcomes(passed=1)


def test_modules_that_hold_unusual_things_are_looked_through(run: Run) -> None:
    app = """
    def maker():
        def make():
            return lock

        if False:
            lock = None
        return make

    empty_cell = maker()

    class Box:
        pass

    Box.itself = Box
    """
    test = "def test_nothing(): pass"
    result = run(app, test, "-p", "app", timeout=60)
    result.assert_outcomes(passed=1)


def test_a_class_derived_from_an_early_name_need_not_call_init(run: Run) -> None:
    # Derived only when the module is asked to, so nothing shows it as frayed starts.
    # The real `RLock` needs no `__init__`, and takes these arguments in `__new__`.
    app = """
    from _thread import RLock

    def guard():
        class Guard(RLock):
            def __init__(self, name):
                self.name = name

        return Guard("x")

    def made():
        class Made(RLock):
            def __new__(cls, name):
                return super().__new__(cls)

        return Made("x")
    """
    test = """
    import threading
    from frayed import collector

    @pytest.mark.parametrize("make", [app.guard, app.made])
    def test_it_is_a_lock_like_any_other(make):
        lock = make()
        with lock:
            assert lock._is_owned() and not collector.idle()
        assert collector.idle()
        condition = threading.Condition(lock)
        with condition:
            assert not condition.wait(0)
        assert collector.idle()
    """
    run(app, test, "-p", "app").assert_outcomes(passed=2)


def test_the_original_judges_the_arguments_of_a_lock(run: Run) -> None:
    test = """
    import _thread, threading

    def outcome(cls, *args):
        class Own(cls):
            def __init__(self, *given):
                super().__init__(*given)

        for kind in (cls, Own):
            try:
                kind(*args)
            except TypeError:
                yield "refused"
            else:
                yield "taken"

    @pytest.mark.parametrize("args", [(), (1,)])
    def test_as_without_frayed(args):
        ours, real = outcome(threading._CRLock, *args), outcome(app.real[0], *args)
        assert list(ours) == list(real)
    """
    # In a tuple, where frayed doesn't look: this stays the real class
    app = """
    import threading

    real = (threading._CRLock,)
    """
    run(app, test, "-p", "app").assert_outcomes(passed=2)


def test_a_lock_from_before_can_be_used_by_the_name_of_the_class(run: Run) -> None:
    app = """
    from _thread import RLock
    from threading import Condition, Lock

    LOCK, RECURSIVE = Lock(), RLock()

    def use(kind, lock):
        kind.acquire(lock)
        kind.release(lock)
        kind.__enter__(lock)
        kind.__exit__(lock, None, None, None)
        return kind.__repr__(lock)
    """
    test = """
    import threading
    from frayed import collector

    def test_from_before():
        assert "unlocked" in app.use(app.Lock, app.LOCK)
        assert "unlocked" in app.use(app.RLock, app.RECURSIVE)
        assert not app.Lock.locked(app.LOCK)
        assert not app.RLock._is_owned(app.RECURSIVE)
        for lock in (app.LOCK, app.RECURSIVE):
            with threading.Condition(lock) as held:
                assert held
        assert collector.idle()

    def test_from_after():
        for kind in (app.Lock, app.RLock):
            lock = kind()
            kind.acquire(lock)
            assert not collector.idle()
            kind.release(lock)
            assert collector.idle()
            assert kind.acquire is kind.acquire

    def test_refused():
        for wrong in (app.LOCK, object()):
            with pytest.raises(TypeError, match="descriptor"):
                app.RLock.acquire(wrong)
    """
    run(app, test, "-p", "app").assert_outcomes(passed=3)


def test_queues_and_semaphores_from_before_say_what_is_given_back(run: Run) -> None:
    # On free-threaded Python, old objects go where a thread gives something back.
    app = """
    from concurrent.futures import ThreadPoolExecutor
    from queue import Queue, SimpleQueue
    from threading import Semaphore

    QUEUE, SEMAPHORE, POOL = Queue(), Semaphore(), ThreadPoolExecutor(1)
    SIMPLE = SimpleQueue()
    """
    test = """
    import sys
    from frayed import runtime

    def test_told(monkeypatch):
        given = []
        by = lambda: given.append(sys._getframe(1).f_code.co_name)
        monkeypatch.setattr(runtime, "given_back", by)

        def told(*calls):
            given.clear()
            for call in calls:
                call()
            return set(given)

        assert told(lambda: app.QUEUE.put(1)) == {"tracked_put"}
        assert told(app.QUEUE.get) == {"tracked_get"}
        take = app.SEMAPHORE.acquire, app.SEMAPHORE.release
        assert told(*take) == {"tracked_release"}
        assert "tracked_run" in told(lambda: app.POOL.submit(int).result())
        app.POOL.shutdown()  # its thread gives a semaphore back after the result
        mail = app.SimpleQueue()
        assert told(lambda: mail.put(1), mail.get) == {"get"}
        # A real one, of which frayed sees nothing
        assert told(lambda: app.SIMPLE.put(1), app.SIMPLE.get) == set()
    """
    run(app, test, "-p", "app").assert_outcomes(passed=1)


def test_a_module_imported_early_keeps_setting_the_collectors_threshold(
    run: Run,
) -> None:
    app = """
    from gc import get_threshold, set_threshold
    """
    test = """
    import gc, threading

    def test_set():
        with threading.Lock():  # frayed has the threshold raised meanwhile
            app.set_threshold(5000)
            assert app.get_threshold()[0] == gc.get_threshold()[0] == 5000

    def test_still_set():
        assert app.get_threshold()[0] == gc.get_threshold()[0] == 5000
    """
    run(app, test, "-p", "app").assert_outcomes(passed=2)


@pytest.mark.skipif(not hasattr(os, "fork"), reason="needs os.fork")
def test_a_module_that_outlives_frayeds_can_go_on(run: Run) -> None:
    # Python empties the modules that are still there at the end in turn, those that
    # were imported last first. A hook for forks keeps this one, which was imported
    # before frayed.
    app = """
    import os
    from queue import SimpleQueue
    from threading import _CRLock

    import app

    os.register_at_fork(before=lambda: app)
    EARLY = SimpleQueue()

    class Last:
        def __init__(self, kind, lock, mail):
            self.kind, self.lock, self.mail = kind, lock, mail
            self.early = EARLY

        def __del__(self, write=os.write):
            self.kind.put(self.early, 1)
            self.kind.put_nowait(self.early, 2)
            self.mail().put(3)
            got = self.kind.get(self.early), self.kind.get_nowait(self.early)
            done = *got, self.mail().empty(), self.lock().acquire()
            write(1, f"at the end: {done}".encode())

    def make():
        global LAST

        class OwnLock(_CRLock):
            pass

        class Mail(SimpleQueue):
            pass

        LAST = Last(SimpleQueue, OwnLock, Mail)
    """
    test = """
    def test_make():
        app.make()
    """
    result = run(app, test, "-p", "app")
    assert "at the end: (1, 2, True, True)" in result.stdout.str()


# A plugin given by `-p` is imported before frayed starts, unlike a `conftest.py`
def test_what_a_test_drops_goes_under_a_plugins_own_lock(run: Run) -> None:
    app = """
    from threading import Lock
    import pytest

    class OneAtATime:
        def __init__(self):
            self.lock = Lock()

        @pytest.hookimpl(wrapper=True)
        def pytest_runtest_protocol(self):
            with self.lock:
                return (yield)

    def pytest_configure(config):
        config.pluginmanager.register(OneAtATime())
    """
    test = """
    class Connection:
        open = 0

        def __init__(self):
            Connection.open += 1

        def __del__(self):
            Connection.open -= 1

    def test_drops():
        held = {"connection": Connection()}
        if "used" not in held:
            held["used"] = True

    def test_dropped():
        assert Connection.open == 0
    """
    run(app, test, "-p", "app").assert_outcomes(passed=2)

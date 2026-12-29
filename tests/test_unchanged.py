"""What a program can see of itself is the same under frayed."""

import pytest

from tests.conftest import Run

NAMES = """
import types

class Box:
    n = 0

box = Box()
cache = {"k": 1}

def add():
    box.n += 1

class Recording(dict):
    def __missing__(self, key):
        return f"made up {key}"

class Meta(type):
    @classmethod
    def __prepare__(mcs, name, bases):
        return Recording()

    def __new__(mcs, name, bases, namespace):
        return super().__new__(mcs, name, bases, dict(namespace))

class Config(metaclass=Meta):
    'The docstring stays one.'
    global cache
    size = cache.pop("k", 0)
"""

NAMES_TEST = """
OWN = ["Box", "Config", "Meta", "Recording", "add", "box", "cache", "types"]

def test_a_module_has_only_its_own_names():
    public = {}
    exec("from app import *", public)
    del public["__builtins__"]
    assert sorted(public) == OWN
    assert [name for name in dir(app) if not name.startswith("__")] == OWN

def test_a_function_runs_with_other_globals():
    elsewhere = {"box": app.box, "__builtins__": {}}
    types.FunctionType(app.add.__code__, elsewhere)()
    assert app.box.n == 1

def test_a_class_body_with_a_namespace_that_makes_up_names():
    assert app.Config.size == 1
    assert app.Config.__doc__ == "The docstring stays one."
"""


def test_a_module_has_exactly_the_names_of_its_source(run: Run) -> None:
    result = run(NAMES, "import types\n" + NAMES_TEST)
    result.assert_outcomes(passed=3)
    result.stdout.fnmatch_lines(["0 race(s) found, 2 module(s) analysed"])


# Every kind of access, in code that runs while the interpreter shuts down. Python has
# set the names of the modules that are still alive to None by then, frayed's as well,
# so this code must not use names of its own module.
LATE = """
import atexit, os, sys, weakref

def every_access(self):
    self.n += 1
    if self.last is None:
        self.last = "x"
    if "k" not in self.notes:
        self.notes["k"] = 1
    self.notes["k"] += self.notes.get("k", 0)
    if "k" in self.notes:
        self.notes["k"]
    del self.notes["k"]
    self.notes.pop("k", None)
    del self.last
    self.last = None
    count = 0

    def add():
        nonlocal count
        count += 1
        if (count := count + 1):
            count = (other := count) + 1
        del count

    add()

class Late:
    def __init__(self, name, run):
        self.n, self.last, self.notes = 0, None, {}
        self.name, self.run, self.log = name, run, open(LOG, "a")

    def __call__(self, *ignored):
        self.run(self)
        self.log.write(self.name + "\\n")
        self.log.flush()

class Finalized(Late):
    def __del__(self):
        self()

class Thing:
    pass

LOG = os.path.join(os.path.dirname(__file__), "notes")
atexit.register(Late("atexit", every_access))
# `os` was imported before frayed, so Python wipes it after frayed's own modules, and
# only then lets go of these.
sys.frayed_module = sys.modules["os"]
os.frayed_finalized = Finalized("__del__", every_access)
os.frayed_thing = Thing()
sys.frayed_callback = weakref.ref(os.frayed_thing, Late("weakref", every_access))
"""


@pytest.mark.parametrize("frayed", [False, True], ids=["plain", "frayed"])
def test_code_that_runs_at_shutdown(
    run: Run, pytester: pytest.Pytester, frayed: bool
) -> None:
    result = run(LATE, "def test_nothing(): pass", frayed=frayed)
    result.assert_outcomes(passed=1)
    assert result.stderr.str() == ""
    ran = sorted((pytester.path / "notes").read_text().split())
    assert ran == ["__del__", "atexit", "weakref"]


REFERENCES = """
import sys

class Registry:
    current = None

def references_left():
    value, cache, registry = [], {}, Registry()
    before = sys.getrefcount(value)
    cache["k"] = value
    del cache["k"]
    registry.current = value
    registry.current = None
    cache.setdefault("k", value)
    cache.clear()
    return sys.getrefcount(value) - before
"""


@pytest.mark.parametrize("frayed", [False, True], ids=["plain", "frayed"])
def test_reference_counts_stay(run: Run, frayed: bool) -> None:
    test = "def test_one(): assert app.references_left() == 0"
    run(REFERENCES, test, frayed=frayed).assert_outcomes(passed=1)


USES_WHAT_FRAYED_WATCHES = """
import queue, threading

class Counter:
    def __init__(self):
        self.n = 0

    def add(self):
        n = self.n
        self.n = n + 1

def use():
    Counter().add()
    with threading.Lock(), threading.RLock(), threading.Semaphore():
        queue.Queue()
        queue.SimpleQueue()
"""


@pytest.mark.parametrize("frayed", [False, True], ids=["plain", "frayed"])
def test_what_a_test_replaces_is_not_called(run: Run, frayed: bool) -> None:
    test = """
    import sys, weakref

    def test_one(monkeypatch):
        calls = []
        def replaced(*args):
            calls.append(args)
            raise AssertionError("called")
        with monkeypatch.context() as patch:
            patch.setattr(sys, "_getframe", replaced)
            patch.setattr(weakref, "ref", replaced)
            app.use()
        assert calls == []
    """
    run(USES_WHAT_FRAYED_WATCHES, test, frayed=frayed).assert_outcomes(passed=1)


@pytest.mark.parametrize("frayed", [False, True], ids=["plain", "frayed"])
def test_a_replaced_current_thread_is_not_called_for_a_process_pool(
    run: Run, frayed: bool
) -> None:
    test = """
    import os, sys, threading
    from concurrent.futures import ProcessPoolExecutor
    import frayed

    def test_one(monkeypatch):
        current, callers = threading.current_thread, []

        def replaced():
            callers.append(sys._getframe(1).f_code.co_filename)
            return current()

        with ProcessPoolExecutor(1) as pool:
            monkeypatch.setattr(threading, "current_thread", replaced)
            assert pool.submit(abs, -1).result() == 1
        own = os.path.dirname(frayed.__file__) + os.sep
        assert callers  # the standard library calls it
        assert not [name for name in callers if name.startswith(own)]
    """
    run("", test, frayed=frayed).assert_outcomes(passed=1)


def test_compiling_rewritten_code_draws_no_warning(run: Run) -> None:
    app = """
    count = 0

    def hit():
        global count
        count += 1
    """
    test = "def test_one(): app.hit()"
    run(app, test, "-W", "error").assert_outcomes(passed=1)

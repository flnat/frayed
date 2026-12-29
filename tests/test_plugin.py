"""What a user of `pytest --frayed` sees."""

import os
import re
from textwrap import dedent

import pytest

from tests.conftest import Run
from tests.scenarios.test_counters import counter

RACY = counter("self.n += 1")
# With a pause the threads never overlap, so no update is lost and the count is right.
# frayed reports the race all the same.
TEST = """
def test_counter():
    c = app.Counter()
    together(c.hit, c.hit, pause=0.01)
    assert c.n == 2
"""


def test_report_names_both_places(run: Run) -> None:
    result = run(RACY, TEST)
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(
        [
            "frayed: read-modify-write race on Counter.n",
            "*one thread runs:",
            "*app.py:9 in Counter.hit",
            "*self.n += 1",
            "*another can write in between:",
            "*app.py:9 in Counter.hit",
            "*self.n += 1",
        ]
    )


def test_warn_mode_lists_races_without_failing(run: Run) -> None:
    result = run(RACY, TEST, "--frayed-report=warn")
    result.assert_outcomes(passed=1)
    assert result.ret == 0
    result.stdout.fnmatch_lines(
        [
            "*read-modify-write race on Counter.n",
            "*app.py:9 in Counter.hit",
            "*Seen in 1 test.",
        ]
    )


@pytest.mark.parametrize("function", ["os.path.abspath", "os.path.relpath", "os.stat"])
def test_races_are_reported_while_a_test_replaces_how_files_are_found(
    run: Run, function: str
) -> None:
    test = f"""
    def gone(*args, **kwargs):
        raise LookupError("replaced by the test")

    def test_counter(monkeypatch):
        c = app.Counter()
        together(c.hit, c.hit)
        monkeypatch.setattr("{function}", gone)
    """
    result = run(RACY, test, "--frayed-report=warn")
    result.assert_outcomes(passed=1)
    result.stdout.fnmatch_lines(
        [
            "*read-modify-write race on Counter.n",
            "*one thread runs:",
            "*app.py:9 in Counter.hit",
            "*self.n += 1",
        ]
    )


def test_failing_assert_is_still_shown(run: Run) -> None:
    result = run(RACY, TEST.replace("== 2", "== 3"))
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(["*assert 2 == 3*", "*race on Counter.n"])


def test_ignore_comment_hides_a_race(run: Run) -> None:
    app = counter("self.n += 1  # frayed: ignore")
    run(app, TEST).assert_outcomes(passed=1)


def test_race_in_a_fixture_is_an_error(run: Run) -> None:
    test = """
    @pytest.fixture
    def c():
        c = app.Counter()
        yield c
        together(c.hit, c.hit)

    def test_counter(c):
        pass
    """
    run(RACY, test).assert_outcomes(passed=1, errors=1)


def test_accesses_in_different_tests_do_not_race(run: Run) -> None:
    test = """
    c = app.Counter()

    @pytest.mark.parametrize("run", range(2))
    def test_counter(run):
        # Never joined within the test, so nothing orders the two threads.
        done = []
        def work():
            c.hit()
            done.append(1)
        threading.Thread(target=work, daemon=True).start()
        while not done:
            time.sleep(0.001)
    """
    run(RACY, test).assert_outcomes(passed=2)


def test_off_means_off(run: Run) -> None:
    test = """
    def test_nothing_changed():
        import _thread, sys
        assert threading.Lock is _thread.LockType
        assert type(threading.RLock()) is _thread.RLock
        assert not any(name.startswith("frayed.sync") for name in sys.modules)
        assert not any("frayed" in type(f).__module__ for f in sys.meta_path)
        assert not any("frayed" in name for name in vars(app))
        c = app.Counter()
        together(c.hit, c.hit)
    """
    result = run(RACY, test, frayed=False)
    result.assert_outcomes(passed=1)
    result.stdout.no_fnmatch_line("*analysed*")


def test_everything_is_put_back_after_the_run(
    run: Run, pytester: pytest.Pytester
) -> None:
    run(RACY, TEST)
    script = pytester.makepyfile(
        script="""
        import sys, threading, queue, pytest
        def state():
            t, q = threading.Thread, queue.Queue
            return [threading.Lock, threading.RLock, threading._CRLock, t.start, t.join,
                    t._bootstrap_inner, q.put, q.get, q.task_done, q.join,
                    len(sys.meta_path)]
        before = state()
        pytest.main(["--frayed", "-p", "no:xdist", "test_app.py"])
        assert "app" in sys.modules
        assert state()[:-1] == before[:-1]
        assert not any("frayed" in type(f).__module__ for f in sys.meta_path)
        sys.modules["app"].Counter().hit()
        print("still works")
        """
    )
    result = pytester.runpython(script)
    result.stdout.fnmatch_lines(["still works"])


def test_rewritten_code_is_never_cached(run: Run, pytester: pytest.Pytester) -> None:
    run(RACY, TEST)
    cached = list(pytester.path.rglob("app.*.pyc"))
    assert not [path for path in cached if b"frayed" in path.read_bytes()]


def test_own_fault_does_not_change_results(run: Run, pytester: pytest.Pytester) -> None:
    pytester.makeconftest(
        """
        from frayed.core.python import PythonCore
        def broken(self, *args):
            raise RuntimeError("injected")
        PythonCore.on_write = broken
        """
    )
    result = run(RACY, TEST, incomplete=True)
    result.assert_outcomes(passed=1)
    # Two updates, and the assignment in the conftest, which is analysed as well.
    result.stdout.fnmatch_lines(
        ["The analysis is incomplete: 3 error(s) inside frayed*", "*injected*"]
    )


def test_a_fault_while_a_dict_method_is_reported_changes_nothing(run: Run) -> None:
    app = """
    settings = {}

    def configure(new):
        settings.update(new)
        return settings.pop("k")
    """
    test = """
    def replaced(*args):
        raise ValueError("replaced by the test")

    def test_configure(monkeypatch):
        with monkeypatch.context() as patch:
            patch.setattr("builtins.list", replaced)
            value = app.configure({"k": 1})
        assert value == 1
    """
    result = run(app, test, incomplete=True)
    result.assert_outcomes(passed=1)
    result.stdout.fnmatch_lines(["The analysis is incomplete: 1 error(s)*"])


def test_a_module_that_frayed_cannot_rewrite_runs_and_is_reported(
    run: Run, pytester: pytest.Pytester
) -> None:
    pytester.makeconftest(
        """
        from frayed.rewrite import hook
        rewrite = hook.rewrite

        def broken(tree, path, *args):
            if path.endswith("other.py"):
                raise RecursionError("too deep to rewrite")
            return rewrite(tree, path, *args)

        hook.rewrite = broken
        """
    )
    pytester.makepyfile(other="value = 1")
    test = """
    def test_import():
        import other
        assert other.value == 1
    """
    result = run("", test, incomplete=True)
    result.assert_outcomes(passed=1)
    result.stdout.fnmatch_lines(
        ["The analysis is incomplete: 1 error(s)*", "*too deep to rewrite*"]
    )


# As a handler or another thread can while frayed compiles.
def test_what_is_not_frayeds_reaches_the_program_through_an_import(
    run: Run, pytester: pytest.Pytester
) -> None:
    pytester.makeconftest(
        """
        from frayed.rewrite import hook
        rewrite = hook.rewrite

        def interrupted(tree, path, *args):
            if path.endswith("slow.py"):
                raise TimeoutError("too slow")
            return rewrite(tree, path, *args)

        hook.rewrite = interrupted
        """
    )
    pytester.makepyfile(slow="value = 1", test_slow="value = 1")
    test = """
    @pytest.mark.parametrize("name", ["slow", "test_slow"])
    def test_import(name):
        with pytest.raises(TimeoutError, match="too slow"):
            __import__(name)
    """
    # pytest would rewrite `test_slow`, so it has the other loader.
    run("", test, "--ignore=test_slow.py").assert_outcomes(passed=2)


# Nobody can replace a method of `dict` itself, so what a test puts in place of a
# builtin that looks one up isn't called for a plain dict.
def test_nothing_is_looked_up_for_a_plain_dict(run: Run) -> None:
    app = """
    counts = {}

    def add(key):
        if key not in counts:
            counts[key] = 0
        counts[key] = counts[key] + 1
    """
    test = """
    def replaced(*args):
        raise ValueError("replaced by the test")

    def test_add(monkeypatch):
        with monkeypatch.context() as patch:
            patch.setattr("builtins.issubclass", replaced)
            app.add("k")
    """
    run(app, test).assert_outcomes(passed=1)


def test_a_fault_before_a_run_inside_is_still_reported(
    run: Run, pytester: pytest.Pytester
) -> None:
    pytester.mkdir("inner").joinpath("test_inner.py").write_text(
        "def test_inner(): pass"
    )
    # A subclass: frayed looks nothing up for a plain dict.
    app = """
    class Cache(dict):
        pass

    cache = Cache()

    def put(key):
        cache[key] = 1
    """
    test = """
    def replaced(*args):
        raise ValueError("replaced by the test")

    def test_a_fault_of_frayed(monkeypatch):
        with monkeypatch.context() as patch:
            patch.setattr("builtins.issubclass", replaced)
            app.put("k")

    def test_inner_run():
        assert pytest.main(["--frayed", "-p", "no:xdist", "inner"]) == 0
    """
    result = run(app, test, "--ignore=inner", incomplete=True)
    result.assert_outcomes(passed=2)
    result.stdout.fnmatch_lines(["The analysis is incomplete: 1 error(s)*"])


def test_a_run_inside_another_keeps_the_order_of_what_both_use(
    run: Run, pytester: pytest.Pytester
) -> None:
    # The inner run can report only what its own modules do, so its test has a sequence
    # of its own that it locks with the lock of the outer run.
    inner = """
    import app, pytest, threading

    @pytest.mark.parametrize("i", range(6))
    def test_inner(i):
        n = 0

        def add():
            nonlocal n
            with app.shared.lock:
                n += 1

        threads = [threading.Thread(target=add) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        app.use()
    """
    pytester.mkdir("inner").joinpath("test_inner.py").write_text(dedent(inner))
    app = """
    import queue, threading

    class Counter:
        def __init__(self):
            self.lock = threading.Lock()
            self.jobs = queue.Queue()
            self.n = 0

        def add(self):
            with self.lock:
                self.n += 1

        def give(self):
            self.n += 1
            self.jobs.put(1)

        def take(self):
            self.jobs.get()
            self.n += 1

    shared = Counter()

    def use():
        for targets in ((shared.add, shared.add), (shared.give, shared.take)):
            threads = [threading.Thread(target=target) for target in targets]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
    """
    # The outer run is a few tests further than the inner one when that one starts, and
    # fewer than it has run when it ends. Its test goes on after the inner run.
    test = """
    @pytest.mark.parametrize("i", range(3))
    def test_before(i):
        app.use()

    def test_inside():
        assert pytest.main(["--frayed", "-p", "no:xdist", "inner"]) == 0
        app.use()
    """
    run(app, test, "--ignore=inner").assert_outcomes(passed=4)


def test_a_fault_while_starting_leaves_the_tests_to_run(
    pytester: pytest.Pytester,
) -> None:
    pytester.syspathinsert()
    pytester.makepyfile(
        broken="""
        from frayed.rewrite import hook

        def broken(*args):
            raise RuntimeError("injected")

        hook.Finder.imported_too_early = broken
        """,
        test_one="""
        import sys, threading

        def test_nothing_of_frayed_is_in_place():
            assert type(threading.Lock()).__module__ == "_thread"
            assert not [f for f in sys.meta_path if "frayed" in type(f).__module__]
        """,
    )
    result = pytester.runpytest_subprocess("-p", "no:xdist", "-p", "broken", "--frayed")
    result.assert_outcomes(passed=1)
    result.stdout.fnmatch_lines(
        [
            "The analysis is incomplete: frayed could not start*",
            "*RuntimeError: injected",
        ]
    )


def test_a_setting_of_the_wrong_type_stops_the_run(
    run: Run, pytester: pytest.Pytester
) -> None:
    pytester.makepyprojecttoml('[tool.pytest]\nfrayed_packages = "app"\n')
    result = run("", "def test_nothing(): pass")
    assert result.ret == pytest.ExitCode.USAGE_ERROR
    result.stderr.fnmatch_lines(["*expects a list for type 'args'*"])


def test_module_imported_too_early_is_named(
    run: Run, pytester: pytest.Pytester
) -> None:
    result = run(RACY, TEST, "-p", "app")
    text = result.stdout.str()
    # `-p app` is loaded by pytest's own rewriter, before frayed can start.
    assert re.search(r"Not analysed, imported too early: .*\bapp\b", text)


def test_only_configured_packages_are_analysed(
    run: Run, pytester: pytest.Pytester
) -> None:
    pytester.makeini("[pytest]\nfrayed_packages = other")
    result = run(RACY, TEST)
    result.assert_outcomes(passed=1)
    result.stdout.fnmatch_lines(["0 race(s) found, 0 module(s) analysed"])


def test_races_fail_tests_under_xdist(pytester: pytest.Pytester, run: Run) -> None:
    run(RACY, TEST)
    result = pytester.runpytest_subprocess("--frayed", "-n", "2")
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(["*race on Counter.n"])


def test_xdist_run_ends_with_one_summary(pytester: pytest.Pytester, run: Run) -> None:
    test = """
    @pytest.mark.parametrize("run", range(6))
    def test_counter(run):
        c = app.Counter()
        together(c.hit, c.hit)
    """
    run(RACY, test)
    result = pytester.runpytest_subprocess("--frayed", "--frayed-report=warn", "-n2")
    result.assert_outcomes(passed=6)
    result.stdout.fnmatch_lines(
        [
            "*race on Counter.n",
            "*Seen in 6 tests.",
            "1 race(s) found, 2 module(s) analysed",
        ]
    )


def test_xdist_workers_say_which_modules_ran_without_frayed(
    pytester: pytest.Pytester,
) -> None:
    pytester.makepyfile(
        other="value = 1",
        test_app="""
        import importlib.util, pathlib, sys

        def test_load():
            path = pathlib.Path(__file__).with_name("other.py")
            spec = importlib.util.spec_from_file_location("other", path)
            sys.modules["other"] = module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
        """,
    )
    result = pytester.runpytest_subprocess("--frayed", "-n", "2")
    result.assert_outcomes(passed=1)
    result.stdout.fnmatch_lines(["Not analysed, loaded by another loader: other"])


def test_xdist_workers_say_that_not_everything_was_tracked(
    pytester: pytest.Pytester, run: Run
) -> None:
    app = """
    class Thing:
        pass

    def handle(i):
        info = {"thing": Thing()}
        if "n" not in info:
            info["n"] = i
    """
    test = """
    def test_drop():
        for i in range(1_000):
            app.handle(i)
    """
    run(app, test)
    result = pytester.runpytest_subprocess("--frayed", "-n", "2")
    result.assert_outcomes(passed=1)
    result.stdout.fnmatch_lines(["Some dicts, lists and the like were not tracked*"])


def test_module_can_also_be_run_as_a_script(run: Run) -> None:
    app = RACY + "\nc = Counter()\nc.hit()\nc.n += 1\nresult = c.n\n"
    test = """
    def test_run():
        import runpy
        assert runpy.run_module("app")["result"] == 2
    """
    run(app, test).assert_outcomes(passed=1)


def test_objects_are_freed_when_their_test_ends(run: Run) -> None:
    app = """
    freed = []
    class Slotted:
        __slots__ = ("n",)
        def __init__(self):
            self.n = 0
        def hit(self):
            self.n += 1
        def __del__(self):
            freed.append(1)
    """
    test = """
    def test_use():
        app.Slotted().hit()

    def test_freed():
        import gc
        gc.collect()
        assert app.freed == [1]
    """
    run(app, test).assert_outcomes(passed=2)


def test_thread_subclass_sees_no_extra_attributes_being_set(run: Run) -> None:
    app = """
    import threading
    class Strict(threading.Thread):
        def __setattr__(self, name, value):
            assert "frayed" not in name
            super().__setattr__(name, value)
    """
    test = """
    def test_strict():
        thread = app.Strict()
        thread.start()
        thread.join()
    """
    run(app, test).assert_outcomes(passed=1)


@pytest.mark.skipif(not hasattr(os, "fork"), reason="needs fork")
def test_frayed_stops_in_a_forked_child(run: Run) -> None:
    test = """
    def test_fork():
        import os, warnings
        from frayed import runtime
        with warnings.catch_warnings(action="ignore"):
            pid = os.fork()
        if pid == 0:
            os._exit(0 if runtime._core is None else 1)
        assert os.waitpid(pid, 0)[1] == 0
        assert runtime._core is not None
    """
    run(RACY, test).assert_outcomes(passed=1)


@pytest.mark.skipif(not hasattr(os, "fork"), reason="needs fork")
def test_pytest_can_go_on_in_a_forked_child(run: Run) -> None:
    # As with pytest-forked. Threads that the child lacks may hold mutexes of the core.
    test = """
    import os, sys, warnings
    from frayed import runtime

    CHILD = []

    def test_fork():
        core = runtime._core
        with warnings.catch_warnings(action="ignore"):
            pid = os.fork()
        if pid:
            assert os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]) == 0
            return
        assert not [f for f in sys.meta_path if "frayed" in type(f).__module__]
        # Nothing of the session may call into the core any more.
        core.take_races = core.end_test = lambda: os._exit(3)
        CHILD.append(True)

    def test_next():
        if CHILD:
            os._exit(0)
    """
    run(RACY, test).assert_outcomes(passed=2)


@pytest.mark.skipif(not hasattr(os, "fork"), reason="needs fork")
@pytest.mark.parametrize("ending", ["os._exit", "sys.exit", "pytest.exit"])
@pytest.mark.parametrize("holder", ["forking thread", "other thread"])
def test_a_forked_child_can_end_while_a_finalizer_needs_a_lock(
    run: Run, monkeypatch: pytest.MonkeyPatch, holder: str, ending: str
) -> None:
    monkeypatch.setenv("HOLDER", holder)
    monkeypatch.setenv("ENDING", ending)
    # frayed keeps the slot, which the parent has dropped. Freed in the child, even as
    # Python shuts down there, it would wait for the lock for good.
    app = """
    import threading

    class Pool:
        def __init__(self):
            self.lock = threading.Lock()
            self.free = 0

    class Slot:
        __slots__ = ("pool", "uses")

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
    import os, signal, sys, warnings

    def test_fork():
        pool = app.Pool()
        app.Slot(pool).use()
        held, done = threading.Event(), threading.Event()

        def hold():
            pool.lock.acquire()
            held.set()
            done.wait()
            pool.lock.release()

        holder = threading.Thread(target=hold)
        if os.environ["HOLDER"] == "other thread":
            holder.start()
            held.wait()
        else:
            pool.lock.acquire()
        with warnings.catch_warnings(action="ignore"):
            pid = os.fork()
        if pid == 0:
            signal.alarm(10)  # ends a child that waits
            if os.environ["ENDING"] == "os._exit":
                os._exit(0)
            if os.environ["ENDING"] == "sys.exit":
                sys.exit(0)  # a failed test for pytest, which goes on in the child
            pytest.exit("child", 0)
        status = os.waitpid(pid, 0)[1]
        # Let go of first, so that a failure can't leave the other thread waiting.
        if holder.ident:
            done.set()
            holder.join()
        else:
            pool.lock.release()
        assert os.waitstatus_to_exitcode(status) in (0, 1)  # 1 for the failed test
    """
    run(app, test).assert_outcomes(passed=1)


# Says goodbye over a pipe. frayed can't watch it without keeping it alive.
LEASE = """
import os

class Lease:
    __slots__ = ("log", "uses")

    def __init__(self, log):
        self.log = log
        self.uses = 0

    def use(self):
        self.uses += 1

    def __del__(self):
        os.write(self.log, b"goodbye\\n")
"""


@pytest.mark.skipif(not hasattr(os, "fork"), reason="needs fork")
@pytest.mark.parametrize("children", [1, 2], ids=["child", "child of a child"])
def test_a_forked_child_runs_no_finalizer_of_the_parent(
    run: Run, monkeypatch: pytest.MonkeyPatch, children: int
) -> None:
    monkeypatch.setenv("CHILDREN", str(children))
    test = """
    import os, signal, warnings

    READ, WRITE = os.pipe()

    def test_fork():
        app.Lease(WRITE).use()
        child = False
        for _ in range(int(os.environ["CHILDREN"])):
            with warnings.catch_warnings(action="ignore"):
                pid = os.fork()
            if pid:
                assert os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]) == 0
                break
            child = True
            signal.alarm(10)  # ends a child that waits
        if child:
            pytest.exit("child", 0)

    def test_how_often():
        assert os.read(READ, 100) == b"goodbye\\n"
    """
    run(LEASE, test).assert_outcomes(passed=2)


@pytest.mark.skipif(not hasattr(os, "fork"), reason="needs fork")
@pytest.mark.parametrize("frayed", [False, True], ids=["plain", "frayed"])
def test_a_forked_child_finalizes_what_it_drops_at_once(run: Run, frayed: bool) -> None:
    test = """
    import os, signal, warnings

    READ, WRITE = os.pipe()

    def test_fork():
        lease = app.Lease(WRITE)
        lease.use()
        with warnings.catch_warnings(action="ignore"):
            pid = os.fork()
        if pid == 0:
            signal.alarm(10)  # ends a child that waits
            del lease
            os.write(WRITE, b"dropped\\n")
            pytest.exit("child", 0)
        assert os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]) == 0
        assert os.read(READ, 100) == b"goodbye\\ndropped\\n"
    """
    run(LEASE, test, frayed=frayed).assert_outcomes(passed=1)


@pytest.mark.skipif(not hasattr(os, "fork"), reason="needs fork")
def test_a_forked_child_waits_for_no_mutex_of_the_sites(run: Run) -> None:
    test = """
    import os, signal, warnings
    from frayed.rewrite import sites

    def test_fork():
        with sites._mutex, warnings.catch_warnings(action="ignore"):
            pid = os.fork()
            if pid == 0:
                signal.alarm(10)  # ends a child that waits
                sites.add(sites.Site("x", 1, "f"))
                os._exit(0)
            assert os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]) == 0
    """
    run(RACY, test).assert_outcomes(passed=1)


# Says goodbye over a pipe. The dict of its handlers refers back to it, so only the
# garbage collector frees it, and frayed keeps that dict alive.
WIDGET = """
import os

class Widget:
    def __init__(self, log):
        self.log, self.handlers = log, {}

    def use(self):
        if "click" not in self.handlers:
            self.handlers["click"] = self.on_click

    def on_click(self): ...

    def __del__(self):
        os.write(self.log, b"goodbye\\n")
"""


@pytest.mark.skipif(not hasattr(os, "fork"), reason="needs fork")
@pytest.mark.parametrize("ending", ["os._exit", "pytest.exit"])
def test_a_forked_child_leaves_a_cycle_that_the_parent_dropped(
    run: Run, monkeypatch: pytest.MonkeyPatch, ending: str
) -> None:
    monkeypatch.setenv("ENDING", ending)
    test = """
    import gc, os, signal, warnings

    READ, WRITE = os.pipe()

    def test_fork():
        app.Widget(WRITE).use()
        gc.collect()  # finalizes it here, without frayed
        with warnings.catch_warnings(action="ignore"):
            pid = os.fork()
        if pid == 0:
            signal.alarm(10)  # ends a child that waits
            gc.collect()
            if os.environ["ENDING"] == "os._exit":
                os._exit(0)
            pytest.exit("child", 0)
        assert os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]) == 0

    def test_how_often():
        gc.collect()  # finalizes it here, under frayed
        assert os.read(READ, 100) == b"goodbye\\n"
    """
    run(WIDGET, test).assert_outcomes(passed=2)


@pytest.mark.skipif(not hasattr(os, "fork"), reason="needs fork")
def test_a_process_of_multiprocessing_leaves_a_cycle_that_the_parent_dropped(
    run: Run,
) -> None:
    test = """
    import gc, multiprocessing, os, warnings

    READ, WRITE = os.pipe()

    def test_process():
        app.Widget(WRITE).use()
        gc.collect()
        # As a process does at some point, when it makes enough objects
        process = multiprocessing.get_context("fork").Process(target=gc.collect)
        with warnings.catch_warnings(action="ignore"):
            process.start()
        process.join(10)
        if process.is_alive():
            process.kill()  # one that waits
            process.join()
        assert process.exitcode == 0

    def test_how_often():
        gc.collect()
        assert os.read(READ, 100) == b"goodbye\\n"
    """
    run(WIDGET, test).assert_outcomes(passed=2)

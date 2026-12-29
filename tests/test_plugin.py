"""What a user of `pytest --frayed` sees."""

import os
import re

import pytest

from tests.conftest import Run
from tests.scenarios.test_counters import counter

RACY = counter("self.n += 1")
TEST = """
def test_counter():
    c = app.Counter()
    together(c.hit, c.hit)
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
            return [threading.Lock, threading.RLock, t.start, t.join,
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
    result = run(RACY, TEST)
    result.assert_outcomes(passed=1)
    # Two updates, and the assignment in the conftest, which is analysed as well.
    result.stdout.fnmatch_lines(
        ["The analysis is incomplete: 3 error(s) inside frayed*", "*injected*"]
    )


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

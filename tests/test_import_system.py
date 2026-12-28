"""The import system does what it does without frayed."""

from textwrap import dedent

import pytest

from tests.conftest import Run

# Each program passes without frayed, and has to pass with it.
BOTH = pytest.mark.parametrize("frayed", [False, True], ids=["plain", "frayed"])


@BOTH
def test_specs_and_loaders_can_be_pickled_and_copied(run: Run, frayed: bool) -> None:
    test = """
    import copy, importlib.util, pickle

    def test_pickle_and_copy():
        spec = pickle.loads(pickle.dumps(app.__spec__))
        assert spec == app.__spec__ and app.__spec__ == spec
        assert hash(spec.loader) == hash(app.__loader__)
        assert spec.loader.get_filename("app") == app.__file__
        assert copy.deepcopy(app.__loader__).get_filename("app") == app.__file__
        assert copy.deepcopy(app.__spec__).origin == app.__file__
        again = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(again)
        assert again.value == 1
        assert app.__loader__ != None and app.__loader__ != 5
    """
    run("value = 1", test, frayed=frayed).assert_outcomes(passed=1)


FINDERS = """
import sys

class Recording:
    calls = []

    def find_spec(self, name, path=None, target=None):
        self.calls.append(name)

class Delegating:
    def find_spec(self, name, path=None, target=None):
        for finder in sys.meta_path:
            if finder is not self and hasattr(finder, "find_spec"):
                if spec := finder.find_spec(name, path, target):
                    return spec
"""


@BOTH
@pytest.mark.parametrize("position", [0, 1], ids=["first", "second"])
def test_each_finder_is_asked_once(
    run: Run, pytester: pytest.Pytester, position: int, frayed: bool
) -> None:
    pytester.makepyfile(other="value = 1")
    test = f"""
    def test_import(monkeypatch):
        sys.meta_path.insert({position}, app.Recording())
        import other
        sys.meta_path.pop({position})
        assert app.Recording.calls == ["other"]
    """
    run(FINDERS, "import sys\n" + dedent(test), frayed=frayed).assert_outcomes(passed=1)


@BOTH
@pytest.mark.parametrize("position", [0, 1], ids=["first", "second"])
def test_a_finder_that_asks_all_others_finds_modules(
    run: Run, pytester: pytest.Pytester, position: int, frayed: bool
) -> None:
    pytester.makepyfile(other="value = 1")
    test = f"""
    def test_import():
        sys.meta_path.insert({position}, app.Delegating())
        try:
            import other
            with pytest.raises(ModuleNotFoundError):
                import nothing_of_this_name
        finally:
            sys.meta_path.pop({position})
        assert other.value == 1
    """
    run(FINDERS, "import sys\n" + dedent(test), frayed=frayed).assert_outcomes(passed=1)


COUNTER = """
count = 0

def hit():
    global count
    count += 1
"""


def test_a_module_that_is_imported_again_is_analysed(
    run: Run, pytester: pytest.Pytester
) -> None:
    pytester.makepyfile(other=COUNTER)
    test = """
    def test_import():
        import other
        del sys.modules["other"]
        import other
        together(other.hit, other.hit)
    """
    result = run("", "import sys\n" + dedent(test))
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(["frayed: read-modify-write race on other.count"])


def test_a_run_inside_a_run_leaves_the_outer_one_on(
    run: Run, pytester: pytest.Pytester
) -> None:
    pytester.mkdir("inner").joinpath("test_inner.py").write_text(
        "def test_inner(): pass"
    )
    test = """
    def test_inner_run():
        assert pytest.main(["--frayed", "-p", "no:xdist", "inner/test_inner.py"]) == 0

    def test_outer_run_still_looks():
        together(app.hit, app.hit)
    """
    result = run(COUNTER, test, "--ignore=inner")
    result.assert_outcomes(passed=1, failed=1)
    result.stdout.fnmatch_lines(["frayed: read-modify-write race on app.count"])


LAZY = """
import importlib.util, sys

spec = importlib.util.find_spec("needy")
spec.loader = importlib.util.LazyLoader(spec.loader)
sys.modules["needy"] = module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
"""


@BOTH
def test_a_lazy_module_stays_unloaded(
    run: Run, pytester: pytest.Pytester, frayed: bool
) -> None:
    # Loading `needy` would fail.
    pytester.syspathinsert()
    pytester.makepyfile(needy="import nothing_of_this_name", lazy_plugin=LAZY)
    result = run("", "def test_one(): pass", "-p", "lazy_plugin", frayed=frayed)
    result.assert_outcomes(passed=1)


# A tracing tool asks the import system again and wraps the loader that it gets. With
# `again`, it asks all finders, and else one of Python's own.
WRAPPING = """
import importlib.machinery, importlib.util, sys

class Wrapped:
    def __init__(self, loader):
        self.loader = loader

    def __getattr__(self, name):
        return getattr(self.loader, name)

    def exec_module(self, module):
        self.loader.exec_module(module)
        module.wrapped = True

class Wrapping:
    busy = False

    def __init__(self, again):
        self.again = again

    def find_spec(self, name, path=None, target=None):
        if name != "other" or self.busy:
            return None
        self.busy = True
        try:
            if self.again:
                spec = importlib.util.find_spec(name)
            else:
                spec = importlib.machinery.PathFinder.find_spec(name, path)
        finally:
            self.busy = False
        spec.loader = Wrapped(spec.loader)
        return spec
"""


@pytest.mark.parametrize("position", [0, 1], ids=["first", "second"])
def test_a_module_whose_loader_is_wrapped_is_analysed(
    run: Run, pytester: pytest.Pytester, position: int
) -> None:
    pytester.makepyfile(other=COUNTER)
    test = f"""
    def test_import():
        sys.meta_path.insert({position}, app.Wrapping(again=True))
        import other
        sys.meta_path.pop({position})
        assert other.wrapped
        together(other.hit, other.hit)
    """
    result = run(WRAPPING, "import sys\n" + dedent(test))
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(["frayed: read-modify-write race on other.count"])
    result.stdout.no_fnmatch_line("Not analysed*")


def test_a_module_that_another_loader_imports_is_named(
    run: Run, pytester: pytest.Pytester
) -> None:
    pytester.makepyfile(other=COUNTER)
    test = """
    def test_import():
        sys.meta_path.insert(0, app.Wrapping(again=False))
        import other
        sys.meta_path.pop(0)
        together(other.hit, other.hit)
    """
    result = run(WRAPPING, "import sys\n" + dedent(test))
    result.assert_outcomes(passed=1)
    result.stdout.fnmatch_lines(["Not analysed, loaded by another loader: other"])


# What looks as if it had run without frayed: a module that sets its own `__file__`, a
# lazy one that nothing has loaded, and one that was made by hand.
def test_only_a_module_that_ran_without_frayed_is_named(
    run: Run, pytester: pytest.Pytester
) -> None:
    pytester.syspathinsert()
    pytester.makepyfile(
        moved="import os\n"
        '__file__ = os.path.join(os.path.dirname(__file__), ".", "moved.py")\n'
        + dedent(COUNTER),
        lazy_one="value = 1",
        by_hand="value = 1",
    )
    test = """
    import importlib.util, sys, types

    def test_lazy():
        spec = importlib.util.find_spec("lazy_one")
        spec.loader = importlib.util.LazyLoader(spec.loader)
        sys.modules["lazy_one"] = module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)

    def test_by_hand():
        sys.modules["by_hand"] = module = types.ModuleType("by_hand")
        module.__file__ = app.__file__.replace("app.py", "by_hand.py")

    def test_moved():
        import moved
        together(moved.hit, moved.hit)
    """
    result = run("", test)
    result.assert_outcomes(passed=2, failed=1)
    result.stdout.fnmatch_lines(["frayed: read-modify-write race on moved.count"])
    result.stdout.no_fnmatch_line("Not analysed*")


# Python doesn't open the source of a module whose compiled copy is up to date.
def test_a_module_whose_source_frayed_cannot_read_runs_and_is_named(
    run: Run, pytester: pytest.Pytester
) -> None:
    pytester.makeconftest(
        """
        import py_compile
        from pathlib import Path
        from frayed.rewrite import hook

        py_compile.compile(str(Path(__file__).with_name("app.py")))
        get_data = hook.Loader.get_data

        # As if the source of the module and of the test file could not be opened.
        def unreadable(self, path):
            if path.endswith("app.py"):
                raise PermissionError(13, "Permission denied", path)
            return get_data(self, path)

        hook.Loader.get_data = unreadable
        """
    )
    test = """
    def test_import():
        assert app.value == 1
    """
    result = run("value = 1", test, incomplete=True)
    result.assert_outcomes(passed=1)
    result.stdout.fnmatch_lines(
        [
            "The analysis is incomplete: 2 error(s)*",
            "*frayed could not read *app.py, so it didn't analyse it: *",
        ]
    )


# The way `apipkg` does it: asking for `__dict__` loads every part of the package.
SELF_LOADING = """
import sys, types

class ApiModule(types.ModuleType):
    @property
    def __dict__(self):
        import nothing_of_this_name

sys.modules["lazy_package"] = ApiModule("lazy_package")
"""


@BOTH
def test_a_module_with_a_dict_of_its_own_is_left_alone(
    run: Run, pytester: pytest.Pytester, frayed: bool
) -> None:
    pytester.syspathinsert()
    pytester.makepyfile(self_loading_plugin=SELF_LOADING)
    test = "def test_hits(): together(app.hit, app.hit)"
    result = run(COUNTER, test, "-p", "self_loading_plugin", frayed=frayed)
    result.assert_outcomes(passed=int(not frayed), failed=int(frayed))
    result.stdout.no_fnmatch_line("*could not start*")
    result.stdout.no_fnmatch_line("*incomplete*")


def test_a_module_that_is_imported_while_a_test_replaces_functions_is_analysed(
    run: Run, pytester: pytest.Pytester
) -> None:
    pytester.makepyfile(other=COUNTER)
    test = """
    class Down(Exception):
        pass

    def down(*args, **kwargs):
        raise Down

    # Python's own import calls none of these.
    REPLACED = [
        "ast.parse",
        "os.getcwd",
        "os.lstat",
        "os.path.exists",
        "os.path.realpath",
        "os.readlink",
        "os.stat",
        "pathlib.Path.exists",
        "pathlib.Path.resolve",
        "sysconfig.get_path",
    ]

    def test_import(monkeypatch):
        with monkeypatch.context() as patch:
            for name in REPLACED:
                patch.setattr(name, down)
            import other
        together(other.hit, other.hit)
    """
    result = run("", test)
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(["frayed: read-modify-write race on other.count"])
    result.stdout.no_fnmatch_line("*incomplete*")


LOCKED = """
import threading

lock = threading.Lock()
count = 0

def hit():
    global count
    with lock:
        count += 1
"""


def test_after_a_run_inside_a_run_the_outer_one_starts_afresh(
    run: Run, pytester: pytest.Pytester
) -> None:
    pytester.mkdir("inner").joinpath("test_inner.py").write_text(
        "import app\ndef test_inner(): app.hit()"
    )
    # Every use of `count` holds the lock. The outer run doesn't see what puts the
    # threads in order while the inner one is on.
    test = """
    def test_first():
        pass

    def test_threads_around_an_inner_run():
        hit, ran, go, done = (threading.Event() for _ in range(4))

        def early():
            app.hit()
            hit.set()
            done.wait()

        def late():
            go.wait()
            app.hit()
            done.set()

        threads = [threading.Thread(target=target) for target in (early, late)]
        for thread in threads:
            thread.start()
        hit.wait()
        assert pytest.main(["--frayed", "-p", "no:xdist", "inner"]) == 0
        go.set()
        for thread in threads:
            thread.join()
    """
    run(LOCKED, test, "--ignore=inner").assert_outcomes(passed=2)


def test_a_run_that_has_ended_is_let_go(run: Run, pytester: pytest.Pytester) -> None:
    pytester.mkdir("inner").joinpath("test_inner.py").write_text(
        "def test_inner(): pass"
    )
    test = """
    import gc
    from frayed.session import Session

    def sessions():
        gc.collect()
        return sum(type(found) is Session for found in gc.get_objects())

    def test_inner_runs():
        for _ in range(5):
            assert pytest.main(["--frayed", "-p", "no:xdist", "inner"]) == 0
        # This run's, and at most one that something of pytest still holds.
        assert sessions() <= 2
    """
    run("", test, "--ignore=inner").assert_outcomes(passed=1)


@BOTH
def test_a_finder_of_the_old_kind_is_passed_over(
    run: Run, pytester: pytest.Pytester, frayed: bool
) -> None:
    pytester.makepyfile(other="value = 1")
    test = """
    class Old:
        def find_module(self, name, path=None):
            return None

    def test_import(monkeypatch):
        finders = [sys.meta_path[0], Old(), *sys.meta_path[1:]]
        monkeypatch.setattr(sys, "meta_path", finders)
        import other
        assert other.value == 1
    """
    run("", "import sys\n" + dedent(test), frayed=frayed).assert_outcomes(passed=1)


# As an import profiler does it, so that no finder is in `sys.meta_path` itself.
def test_finders_that_are_each_wrapped_still_find(
    run: Run, pytester: pytest.Pytester
) -> None:
    pytester.makepyfile(other=COUNTER)
    test = """
    class Timed:
        def __init__(self, finder):
            self.finder = finder

        def find_spec(self, name, path=None, target=None):
            return self.finder.find_spec(name, path, target)

    def test_import(monkeypatch):
        finders = [Timed(finder) for finder in sys.meta_path]
        monkeypatch.setattr(sys, "meta_path", finders)
        import other
        together(other.hit, other.hit)
    """
    result = run("", "import sys\n" + dedent(test))
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(["frayed: read-modify-write race on other.count"])


# Things that are not as frayed expects them: a loader of a class that compares in a
# way of its own, and in `sys.modules` what is no module.
ODD = """
import importlib.util, os, sys
from importlib.machinery import SourceFileLoader

class Meta(type):
    def __eq__(cls, other):
        raise TypeError("not comparable")

    __hash__ = type.__hash__

class Loader(SourceFileLoader, metaclass=Meta):
    pass

class Finder:
    def find_spec(self, name, path=None, target=None):
        if name == "other":
            file = os.path.join(os.getcwd(), "other.py")
            loader = Loader(name, file)
            return importlib.util.spec_from_file_location(name, file, loader=loader)

class NoDict:
    __dict__ = None

sys.meta_path.insert(0, Finder())
sys.modules["nothing_at_all"] = None
sys.modules["an_odd_object"] = NoDict()
"""


def test_what_is_not_as_expected_is_left_alone(
    run: Run, pytester: pytest.Pytester
) -> None:
    pytester.syspathinsert()
    pytester.makepyfile(other="value = 1", odd_plugin=ODD)
    test = """
    def test_import():
        import other
        assert other.value == 1
    """
    result = run("", test, "-p", "odd_plugin")
    result.assert_outcomes(passed=1)
    result.stdout.fnmatch_lines(["Not analysed, loaded by another loader: other"])


@BOTH
def test_a_syntax_error_of_a_module_is_as_without_frayed(
    run: Run, pytester: pytest.Pytester, frayed: bool
) -> None:
    pytester.makepyfile(broken="def f(:")
    test = """
    def test_import():
        with pytest.raises(SyntaxError) as caught:
            import broken
        assert caught.value.__context__ is None
    """
    run("", test, frayed=frayed).assert_outcomes(passed=1)


# A run inside a run takes over from the loaders of the outer one, also from those of
# the modules whose asserts are rewritten.
@pytest.mark.parametrize("rewritten", [False, True], ids=["module", "with asserts"])
def test_a_run_inside_a_run_analyses_what_it_imports(
    run: Run, pytester: pytest.Pytester, rewritten: bool
) -> None:
    pytester.makepyfile(counter=COUNTER)
    pytester.mkdir("inner").joinpath("check_inner.py").write_text(
        "import threading\n"
        "import counter\n"
        "def test_hits():\n"
        "    threads = [threading.Thread(target=counter.hit) for _ in range(2)]\n"
        "    [thread.start() for thread in threads]\n"
        "    [thread.join() for thread in threads]\n"
    )
    # Only the outer run's pytest rewrites the asserts of `counter`, so the inner one
    # gets the outer run's loader for test files.
    register = 'pytest.register_assert_rewrite("counter")' if rewritten else "pass"
    test = f"""
    def test_the_inner_run_finds_the_race():
        {register}
        arguments = ["--frayed", "-p", "no:xdist", "--rootdir=."]
        arguments.append("inner/check_inner.py")
        assert pytest.main(arguments) == 1
    """
    run("", test, "--ignore=inner").assert_outcomes(passed=1)

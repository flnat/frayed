"""Test files and `conftest.py`, which pytest rewrites as well."""

import ast
import re
import sys
from pathlib import Path
from textwrap import dedent
from typing import Any

import _pytest.assertion
import pytest
from _pytest.assertion.rewrite import rewrite_asserts

from frayed import runtime
from frayed.rewrite import hook
from frayed.rewrite.transform import rewrite

COUNTER = """\
import threading

class Counter:
    def __init__(self):
        self.n = 0

    def hit(self):
        self.n += 1

def test_counter():
    c = Counter()
    threads = [threading.Thread(target=c.hit) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert c.n == 2
"""

NONLOCAL = """\
import threading

def test_counter():
    count = 0

    def work():
        nonlocal count
        count += 1

    threads = [threading.Thread(target=work) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert count == {expected}
"""

# Tracked reads and writes inside `assert` statements, all of them failing.
ASSERTS = """\
cache = {"a": 1}
value = None

class Box:
    def __init__(self):
        self.items = {"a": 1}
        self.n = None

def test_item_after_check():
    if "a" in cache:
        assert cache["a"] == 2

def test_check_and_use():
    box = Box()
    assert "a" in box.items and box.items["a"] == 2

def test_not_in():
    d = {"k": 1}
    assert "k" not in d or d.setdefault("k", 2) == 2
    d["k"] = 3

def test_pop():
    d = {"a": 1}
    assert d.pop("a") == 2

def test_get():
    d = {}
    found = d.get("k")
    if found is None:
        assert d.get("k") is not None
        d["k"] = 1

def test_attribute():
    box = Box()
    if box.n is None:
        assert box.n is not None, f"nothing: {box.n}"
        box.n = 1

def test_walrus():
    global value
    assert (value := len(cache)) == 2

def test_variable():
    global value
    value = None
    if value is None:
        assert value is not None and value > 0
        value = 1

def test_comparison_chain():
    d = {"a": 1}
    if "a" in d:
        assert 0 < d["a"] < 1
"""


def messages(output: str) -> list[str]:
    """The lines that pytest explains failures with, without memory addresses."""
    return [
        re.sub(r"0x[0-9a-f]+", "0x?", line)
        for line in output.splitlines()
        if line.startswith(("E ", ">"))
    ]


def test_race_written_in_a_test_file_is_reported(pytester: pytest.Pytester) -> None:
    pytester.makepyfile(test_one=COUNTER)
    result = pytester.runpytest_subprocess("-p", "no:xdist", "--frayed")
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(
        [
            "frayed: read-modify-write race on Counter.n",
            "*test_one.py:8 in Counter.hit",
            "*self.n += 1",
            "*test_one.py:8 in Counter.hit",
            "1 race(s) found, 1 module(s) analysed",
        ]
    )


# What usually stands above the first statement. pytest puts imports of its own there.
HEADER = '''# A comment.
"""A docstring, over
two lines."""

from __future__ import annotations

# Another comment.

'''


def test_a_file_with_a_header_is_analysed(pytester: pytest.Pytester) -> None:
    pytester.makepyfile(test_one=HEADER + NONLOCAL.format(expected=3))
    result = pytester.runpytest_subprocess("-p", "no:xdist", "--frayed")
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(
        ["E*assert 2 == 3", "1 race(s) found, 1 module(s) analysed"]
    )
    result.stdout.no_fnmatch_line("*incomplete*")


# Another thread is alive, so the core records the accesses, and calls `len` to do it.
REPLACES_A_BUILTIN = """
import builtins
import functools
import threading

class Box:
    n = 0

def test_replaced_len():
    stop = threading.Event()
    other = threading.Thread(target=stop.wait)
    other.start()
    real = builtins.len
    box = Box()
    try:
        builtins.len = functools.lru_cache(4)(real)
        box.n += 1
        assert len("abc") == 3 and box.n == 1
    finally:
        builtins.len = real
        stop.set()
        other.join()
"""


def test_a_builtin_that_the_test_replaces_does_not_break_it(
    pytester: pytest.Pytester,
) -> None:
    pytester.makepyfile(test_one=REPLACES_A_BUILTIN)
    result = pytester.runpytest_subprocess("-p", "no:xdist", "--frayed")
    result.assert_outcomes(passed=1)
    result.stdout.fnmatch_lines(["The analysis is incomplete: * inside frayed*"])


def test_nonlocal_race_fails_and_the_assert_shows_both_values(
    pytester: pytest.Pytester,
) -> None:
    pytester.makepyfile(test_one=NONLOCAL.format(expected=3))
    result = pytester.runpytest_subprocess("-p", "no:xdist", "--frayed")
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(
        ["E*assert 2 == 3", "frayed: read-modify-write race on nonlocal count"]
    )


def test_race_in_a_conftest_is_reported(pytester: pytest.Pytester) -> None:
    pytester.makeconftest(
        """
        import threading
        import pytest

        hits = 0

        @pytest.fixture
        def hit():
            def hit():
                global hits
                hits += 1

            def twice():
                threads = [threading.Thread(target=hit) for _ in range(2)]
                for thread in threads:
                    thread.start()
                for thread in threads:
                    thread.join()

            return twice
        """
    )
    pytester.makepyfile(test_one="def test_one(hit):\n    hit()\n")
    result = pytester.runpytest_subprocess("-p", "no:xdist", "--frayed")
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(
        ["*race on conftest.hits", "1 race(s) found, 2 module(s) analysed"]
    )


@pytest.mark.parametrize("options", [[], ["--import-mode=importlib"]])
def test_assert_messages_are_those_of_pytest(
    pytester: pytest.Pytester, options: list[str]
) -> None:
    pytester.makepyfile(test_one=ASSERTS)
    plain = pytester.runpytest_subprocess("-p", "no:xdist", *options)
    frayed = pytester.runpytest_subprocess("-p", "no:xdist", "--frayed", *options)
    plain.assert_outcomes(failed=9)
    frayed.assert_outcomes(failed=9)
    assert messages(frayed.stdout.str()) == messages(plain.stdout.str())
    frayed.stdout.fnmatch_lines(["0 race(s) found, 1 module(s) analysed"])
    frayed.stdout.no_fnmatch_line("*incomplete*")


def test_accesses_inside_an_assert_are_analysed(pytester: pytest.Pytester) -> None:
    pytester.makepyfile(
        test_one="""
        import threading
        import time

        def test_pop():
            d, taken = {"k": 1}, []

            def take():
                if "k" in d:
                    assert d["k"] == 1
                taken.append(1)

            def drop():
                # A list doesn't order the two threads.
                while not taken:
                    time.sleep(0.001)
                assert d.pop("k") == 1

            threads = [threading.Thread(target=target) for target in (take, drop)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
        """
    )
    result = pytester.runpytest_subprocess("-p", "no:xdist", "--frayed")
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(
        [
            "frayed: check-then-use race on dict?'k'?",
            '*assert d?"k"?*',
            "*assert d.pop*",
        ]
    )


# pytest keeps the pyc files of test files. `--assert=plain` uses Python's own.
@pytest.mark.parametrize("options", [[], ["--assert=plain"]])
def test_no_cache_is_shared_between_runs(
    pytester: pytest.Pytester, options: list[str]
) -> None:
    pytester.makeconftest("seen = 0\n")
    pytester.makepyfile(
        test_one=NONLOCAL.format(expected=2)
        + dedent("""
        def test_is_not_rewritten():
            inside = test_counter.__code__.co_consts
            work = next(c for c in inside if getattr(c, "co_name", "") == "work")
            used = [getattr(c, "__module__", "") for c in work.co_consts]
            assert "frayed.runtime" not in used
        """)
    )

    def run(*more: str) -> pytest.RunResult:
        return pytester.runpytest_subprocess("-p", "no:xdist", *options, *more)

    def cached() -> dict[Path, bytes]:
        return {path: path.read_bytes() for path in pytester.path.rglob("*.pyc")}

    # A normal run first, so that there is a normal version to pick up.
    run().assert_outcomes(passed=2)
    normal = cached()
    assert normal
    result = run("--frayed")
    result.assert_outcomes(failed=2)
    result.stdout.fnmatch_lines(["*race on nonlocal count"])
    assert cached() == normal
    # And the other way round.
    run().assert_outcomes(passed=2)
    for path in pytester.path.rglob("*.pyc"):
        path.unlink()
    run("--frayed").assert_outcomes(failed=2)
    assert not [data for data in cached().values() if b"frayed_" in data]
    run().assert_outcomes(passed=2)


def test_xdist_workers_analyse_test_files(pytester: pytest.Pytester) -> None:
    pytester.makeconftest("shared = 0\n")
    pytester.makepyfile(
        test_one=NONLOCAL.format(expected=2), test_two=NONLOCAL.format(expected=2)
    )
    result = pytester.runpytest_subprocess("--frayed", "-n", "2")
    result.assert_outcomes(failed=2)
    result.stdout.fnmatch_lines(["2 race(s) found, 3 module(s) analysed"])


def test_only_configured_test_packages_are_analysed(
    pytester: pytest.Pytester,
) -> None:
    pytester.makeini("[pytest]\nfrayed_packages = test_one")
    pytester.makepyfile(
        test_one=NONLOCAL.format(expected=2), test_two=NONLOCAL.format(expected=2)
    )
    result = pytester.runpytest_subprocess("-p", "no:xdist", "--frayed")
    result.assert_outcomes(passed=1, failed=1)
    result.stdout.fnmatch_lines(["1 race(s) found, 1 module(s) analysed"])


def test_marking_an_imported_test_file_for_rewriting_warns_as_little_as_ever(
    pytester: pytest.Pytester,
) -> None:
    pytester.makepyfile(
        test_one="""
        import pytest

        def test_register():
            pytest.register_assert_rewrite(__name__)
        """
    )
    result = pytester.runpytest_subprocess(
        "-p", "no:xdist", "--frayed", "-W", "error::pytest.PytestAssertRewriteWarning"
    )
    result.assert_outcomes(passed=1)


# Loaded with `-p`, before frayed starts, to stand in for another version of pytest.
OTHER_SIGNATURE = """
from _pytest.assertion import rewrite

original = rewrite.rewrite_asserts

def rewrite_asserts(mod, source, module_path=None, config=None, extra=None):
    original(mod, source, module_path, config)

rewrite.rewrite_asserts = rewrite_asserts
"""

OTHER_POSITIONS = """
import ast
from _pytest.assertion import rewrite

original = rewrite.rewrite_asserts

def rewrite_asserts(mod, source, module_path=None, config=None):
    original(mod, source, module_path, config)
    for node in ast.walk(mod):
        if isinstance(node, ast.Subscript):
            node.end_col_offset += 1

rewrite.rewrite_asserts = rewrite_asserts
"""


@pytest.mark.parametrize("workers", [["-p", "no:xdist"], ["-n", "2"]])
def test_test_files_are_skipped_if_pytest_has_changed(
    pytester: pytest.Pytester, workers: list[str]
) -> None:
    pytester.syspathinsert()
    pytester.makepyfile(
        other_pytest=OTHER_SIGNATURE, test_one=NONLOCAL.format(expected=3)
    )
    result = pytester.runpytest_subprocess("-p", "other_pytest", "--frayed", *workers)
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(
        [
            "E*assert 2 == 3",
            "0 race(s) found, 0 module(s) analysed",
            "Test files skipped, because this version of pytest has changed its"
            " assert rewriter: test_one",
        ]
    )


MOVED_LOADER = """
from _pytest.assertion import rewrite

rewrite.AssertionRewritingHook.__module__ = "_pytest.assertion.rewriting"
"""


@pytest.mark.parametrize(
    "plugin, expected",
    [
        (MOVED_LOADER, ["1 race(s) found, 1 module(s) analysed"]),
        (
            MOVED_LOADER + OTHER_SIGNATURE,
            ["0 race(s) found, 0 module(s) analysed", "Test files skipped*: test_one"],
        ),
    ],
    ids=["rewriter as before", "rewriter changed too"],
)
def test_test_files_are_not_left_out_in_silence_if_pytest_moves_its_loader(
    pytester: pytest.Pytester, plugin: str, expected: list[str]
) -> None:
    pytester.syspathinsert()
    pytester.makepyfile(other_pytest=plugin, test_one=NONLOCAL.format(expected=2))
    arguments = ["-p", "other_pytest", "-p", "no:xdist", "--frayed"]
    result = pytester.runpytest_subprocess(*arguments)
    result.stdout.fnmatch_lines(expected)


def test_nothing_is_said_to_be_skipped_if_pytest_rewrites_no_asserts(
    pytester: pytest.Pytester,
) -> None:
    pytester.syspathinsert()
    pytester.makepyfile(
        other_pytest=OTHER_SIGNATURE, test_one=NONLOCAL.format(expected=3)
    )
    arguments = ["-p", "other_pytest", "-p", "no:xdist", "--frayed", "--assert=plain"]
    result = pytester.runpytest_subprocess(*arguments)
    result.stdout.fnmatch_lines(["1 race(s) found, 1 module(s) analysed"])
    result.stdout.no_fnmatch_line("Test files skipped*")


def test_assert_that_cannot_be_matched_is_left_alone_and_counted(
    pytester: pytest.Pytester,
) -> None:
    pytester.syspathinsert()
    pytester.makepyfile(other_pytest=OTHER_POSITIONS, test_one=ASSERTS)
    plain = pytester.runpytest_subprocess("-p", "no:xdist")
    frayed = pytester.runpytest_subprocess(
        "-p", "no:xdist", "-p", "other_pytest", "--frayed"
    )
    frayed.assert_outcomes(failed=9)
    assert messages(frayed.stdout.str()) == messages(plain.stdout.str())
    frayed.stdout.fnmatch_lines(
        [
            "The analysis is incomplete: 3 error(s) inside frayed*",
            "*test_one.py:11: this assert was not analysed*",
        ]
    )


@pytest.mark.parametrize("twice", [False, True])
def test_assert_is_only_rewritten_if_each_part_is_found_once(twice: bool) -> None:
    source = b"def f(d):\n    if 'k' in d:\n        assert d['k'] == 1\n"

    def change(tree: ast.Module) -> None:
        rewrite_asserts(tree, source)
        for node in ast.walk(tree):
            match node:
                case ast.Assign(value=ast.Subscript() as part):
                    if twice:
                        node.value = ast.Tuple(
                            [part, ast.Subscript(**vars(part))], ast.Load()
                        )
                        node.value = ast.copy_location(node.value, part)
                        node.value = ast.copy_location(
                            ast.Subscript(node.value, ast.Constant(0), ast.Load()), part
                        )
                        ast.fix_missing_locations(node)
                    else:
                        part.col_offset += 1

    tree = ast.parse(source)
    rewrite(tree, "moved.py", change)
    assert [fault for fault in runtime.faults() if "moved.py:3" in fault]
    assert "frayed_item" not in ast.dump(tree)
    names: dict[str, Any] = dict(runtime.HELPERS)
    exec(compile(tree, "moved.py", "exec"), names)
    names["f"]({"k": 1})


def test_a_node_that_pytest_uses_twice_is_rewritten_once() -> None:
    source = b"def f():\n    global n\n    assert (n := n + 1)\n"

    def change(tree: ast.Module) -> None:
        # pytest puts a walrus into several places of what it explains a failure with.
        rewrite_asserts(tree, source)
        function = next(n for n in tree.body if isinstance(n, ast.FunctionDef))
        walrus = next(n for n in ast.walk(function) if isinstance(n, ast.NamedExpr))
        function.body.append(ast.fix_missing_locations(ast.Expr(walrus)))

    tree = ast.parse(source)
    rewrite(tree, "twice.py", change)
    assert "@frayed_read(@frayed_read(" not in ast.unparse(tree)
    assert not runtime.faults()


@pytest.fixture(autouse=True)
def no_faults_left_over() -> Any:
    yield
    runtime._faults.clear()


def test_own_fault_leaves_a_test_file_to_pytest(pytester: pytest.Pytester) -> None:
    pytester.syspathinsert()
    pytester.makepyfile(
        broken="""
        from frayed.rewrite import transform

        def broken(*args):
            raise RuntimeError("injected")

        transform.find_sequences = broken
        """,
        test_one=NONLOCAL.format(expected=3),
    )
    result = pytester.runpytest_subprocess("-p", "no:xdist", "-p", "broken", "--frayed")
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(
        ["E*assert 2 == 3", "The analysis is incomplete: 1 error(s)*", "*injected*"]
    )


def test_syntax_error_in_a_test_file_is_reported_as_usual(
    pytester: pytest.Pytester,
) -> None:
    pytester.makepyfile(test_one="def test_one(:\n    pass\n")
    result = pytester.runpytest_subprocess("-p", "no:xdist", "--frayed")
    result.assert_outcomes(errors=1)
    result.stdout.fnmatch_lines(["*SyntaxError*"])
    result.stdout.no_fnmatch_line("*incomplete*")


FAILING_FILES = {
    "a syntax error": "def test_one(:\n    pass\n",
    "a missing import": "import nothing_here\n",
}


@pytest.mark.parametrize("source", FAILING_FILES.values(), ids=FAILING_FILES.keys())
def test_a_file_that_fails_to_import_shows_nothing_of_frayed(
    pytester: pytest.Pytester, source: str
) -> None:
    pytester.makepyfile(test_one=source)

    def shown(*options: str) -> list[str]:
        result = pytester.runpytest_subprocess("-p", "no:xdist", *options)
        result.assert_outcomes(errors=1)
        lines = result.stdout.str().splitlines()
        lines = lines[: next(i for i, line in enumerate(lines) if "short test" in line)]
        # The line with the plugins, and the time.
        return [line for line in lines if line.startswith(("E ", "test_one", "  "))]

    assert shown("--frayed") == shown()
    result = pytester.runpytest_subprocess("-p", "no:xdist", "--frayed")
    result.stdout.no_fnmatch_line("*hook.py*")
    result.stdout.no_fnmatch_line("*During handling*")


@pytest.mark.parametrize(
    "source",
    ["import nothing_here\n", "import pytest\npytest.skip(allow_module_level=True)\n"],
    ids=["a missing import", "a skipped module"],
)
def test_own_fault_is_counted_if_the_file_then_fails(
    pytester: pytest.Pytester, source: str
) -> None:
    pytester.syspathinsert()
    pytester.makepyfile(
        broken="""
        from frayed.rewrite import transform

        def broken(*args):
            raise RuntimeError("injected")

        transform.find_sequences = broken
        """,
        test_one=source,
    )
    result = pytester.runpytest_subprocess("-p", "no:xdist", "-p", "broken", "--frayed")
    result.stdout.fnmatch_lines(["The analysis is incomplete: 1 error(s)*"])


def test_every_conftest_is_a_module_of_its_own(pytester: pytest.Pytester) -> None:
    for folder in (".", "first", "second"):
        path = pytester.mkdir(folder) if folder != "." else pytester.path
        (path / "conftest.py").write_text("")
        if folder != ".":
            (path / f"test_{folder}.py").write_text("def test_one():\n    pass\n")
    result = pytester.runpytest_subprocess("-p", "no:xdist", "--frayed")
    result.assert_outcomes(passed=2)
    result.stdout.fnmatch_lines(["0 race(s) found, 5 module(s) analysed"])


@pytest.mark.parametrize("gone", ["module", "function"])
def test_frayed_starts_without_pytests_rewriter(
    monkeypatch: pytest.MonkeyPatch, gone: str
) -> None:
    if gone == "module":
        # What an import finds: nothing.
        monkeypatch.delattr(_pytest.assertion, "rewrite")
        monkeypatch.setitem(sys.modules, hook.PYTEST_REWRITE, None)
    else:
        monkeypatch.delattr("_pytest.assertion.rewrite.rewrite_asserts")
    assert not hook.can_rewrite_test_files()


def test_long_expression_is_analysed(pytester: pytest.Pytester) -> None:
    total = " + ".join(["1"] * 400)
    pytester.makepyfile(
        app=f"total = {total}\n", test_one="import app\n" + NONLOCAL.format(expected=2)
    )
    result = pytester.runpytest_subprocess("-p", "no:xdist", "--frayed")
    result.stdout.fnmatch_lines(["1 race(s) found, 2 module(s) analysed"])
    result.stdout.no_fnmatch_line("*incomplete*")


def test_asserts_in_the_same_column_are_told_apart(pytester: pytest.Pytester) -> None:
    pytester.makepyfile(
        test_one="""
        def test_one():
            jobs = {}
            assert jobs.pop("job", 1)
            assert jobs.pop("job", 1)
        """
    )
    result = pytester.runpytest_subprocess("-p", "no:xdist", "--frayed")
    result.assert_outcomes(passed=1)
    result.stdout.fnmatch_lines(["0 race(s) found, 1 module(s) analysed"])
    result.stdout.no_fnmatch_line("*incomplete*")


def test_pytests_hook_for_passed_asserts_is_called(pytester: pytest.Pytester) -> None:
    pytester.makeini("[pytest]\nenable_assertion_pass_hook = true\n")
    pytester.makeconftest(
        """
        def pytest_assertion_pass(item, lineno, orig, expl):
            print("passed:", orig)
        """
    )
    pytester.makepyfile(test_one="def test_one():\n    assert 1 < 2\n")
    result = pytester.runpytest_subprocess("-p", "no:xdist", "--frayed", "-s")
    result.stdout.fnmatch_lines(["*passed: 1 < 2*"])

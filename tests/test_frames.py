"""A warning, a traceback and `sys._getframe` name the same file and line."""

from textwrap import dedent

import pytest

from tests.conftest import Run

OLD = """
import warnings

warnings.warn("old is deprecated", DeprecationWarning, stacklevel=2)
"""

IMPORTS_OLD = """
import old  # this line
"""

IMPORT_TEST = """
import importlib, sys, warnings

def test_the_warning_of_an_import_names_the_line_that_imports():
    del sys.modules["old"]
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        importlib.reload(app)
    [warning] = caught
    assert warning.filename == app.__file__
    line = open(app.__file__).readlines()[warning.lineno - 1]
    assert line.rstrip().endswith("# this line")
"""


# Each program passes without frayed, and has to pass with it.
BOTH = pytest.mark.parametrize("frayed", [False, True], ids=["plain", "frayed"])


@BOTH
def test_an_import_adds_no_frame(
    run: Run, pytester: pytest.Pytester, frayed: bool
) -> None:
    pytester.makepyfile(old=dedent(OLD))
    run(IMPORTS_OLD, IMPORT_TEST, frayed=frayed).assert_outcomes(passed=1)


FRAMES = """
import sys, warnings
from collections import UserDict, defaultdict

def old_default():
    warnings.warn("the default is deprecated", DeprecationWarning, stacklevel=2)
    return 0

def count_up(table, key):
    value = table[key]
    table[key] = value + 1

class Noted(UserDict):
    def __missing__(self, key):
        self.by = sys._getframe(2).f_code.co_name
        return 0

class Box:
    def __init__(self):
        self.n = 0

    @property
    def size(self):
        warnings.warn("size is deprecated", DeprecationWarning, stacklevel=2)
        return self.n

    @size.setter
    def size(self, value):
        warnings.warn("size is deprecated", DeprecationWarning, stacklevel=2)
        self.n = value

def use_size(box):
    if box.size >= 0:
        box.size = 1
    box.size += 1

class Recorder:
    "A container that notes who calls it, and from which line of the function."

    def __init__(self):
        self.__dict__.update(seen=[], items={})

    def note(self):
        frame = sys._getframe(2)
        line = frame.f_lineno - frame.f_code.co_firstlineno
        self.seen.append((frame.f_code.co_name, line))

    def __contains__(self, key):
        self.note()
        return key in self.items

    def __getitem__(self, key):
        self.note()
        return self.items[key]

    def __setitem__(self, key, value):
        self.note()
        self.items[key] = value

    def __delitem__(self, key):
        self.note()
        del self.items[key]

    def __setattr__(self, name, value):
        self.note()

def use_recorder(r):
    if "k" not in r:
        r["k"] = 1
    r["k"] += 1
    del r["k"]
    r.name = 1

class Node:
    def __init__(self, parent):
        self.parent, self.kept = parent, 0

    @property
    def value(self):
        return self.kept

    @value.setter
    def value(self, value):
        self.kept = value
        if self.parent:
            self.parent.value = value

def set_a_chain(length):
    node = None
    for _ in range(length):
        node = Node(node)
    node.value = 1

def read_a_missing_item(cache):
    if "k" not in cache:
        return cache["k"]

def read_over_lines(cache):
    if "k" not in cache:
        return cache[
            "k"
        ]

def pop_over_lines(cache):
    return (cache
        .pop("k"))

class Legacy:
    @property
    def pop(self):
        warnings.warn("pop is deprecated", DeprecationWarning, stacklevel=2)
        return lambda key: key

def pop_from_a_legacy_object(legacy):
    return legacy.pop(1)

def clear_over_lines(thing):
    return (thing
        .clear())

class Audited(dict):
    def __delitem__(self, key):
        self.by = sys._getframe(1).f_code.co_name
        super().__delitem__(key)

def forget(cache, key):
    del cache[key]

counted = {}

def count(key):
    if key not in counted:
        counted[key] = 0
    counted[key] += 1
    return counted.pop(key)

def take(cache):
    return cache.pop("k")
"""

FRAMES_TEST = """
import linecache, sys, traceback, warnings

def test_a_property_warns_at_the_line_that_uses_it():
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        app.use_size(app.Box())
    first = app.use_size.__code__.co_firstlineno
    assert {w.filename for w in caught} == {app.__file__}
    assert [w.lineno - first for w in caught] == [1, 2, 3, 3]

def test_a_container_is_called_by_the_function_that_uses_it():
    r = app.Recorder()
    app.use_recorder(r)
    assert r.seen == [("use_recorder", line) for line in (1, 2, 3, 3, 4, 5)]

def test_a_setter_recurses_as_deep_as_without_frayed():
    app.set_a_chain(700)

@pytest.mark.parametrize(
    "name", ["read_a_missing_item", "read_over_lines", "pop_over_lines"]
)
def test_a_traceback_names_the_line_that_fails(name):
    function = getattr(app, name)
    with pytest.raises(KeyError) as caught:
        function({})
    steps = traceback.extract_tb(caught.value.__traceback__)
    own = [step for step in steps if step.filename == app.__file__]
    assert own[-1].lineno - function.__code__.co_firstlineno == 2
    # A dict's method that is called to write is called by frayed.
    if name != "pop_over_lines":
        assert steps[-1] == own[-1]

# What is not a dict looks up and calls its own methods.
def test_a_method_of_another_object_is_looked_up_by_the_program():
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        assert app.pop_from_a_legacy_object(app.Legacy()) == 1
    [warning] = caught
    assert warning.filename == app.__file__
    assert warning.lineno - app.pop_from_a_legacy_object.__code__.co_firstlineno == 1

def test_a_method_that_is_not_there_fails_on_its_line():
    with pytest.raises(AttributeError) as caught:
        app.clear_over_lines(5)
    last = traceback.extract_tb(caught.value.__traceback__)[-1]
    assert last.filename == app.__file__
    assert last.lineno - app.clear_over_lines.__code__.co_firstlineno == 2

def test_a_delete_is_done_by_the_function_that_deletes():
    cache = app.Audited(k=1)
    app.forget(cache, "k")
    assert cache.by == "forget"

def test_a_trace_sees_each_line_of_the_function():
    lines = []

    def trace(frame, event, argument):
        if frame.f_code is not app.count.__code__:
            return None
        if event == "line":
            lines.append(frame.f_lineno - frame.f_code.co_firstlineno)
        return trace

    previous = sys.gettrace()
    sys.settrace(trace)
    try:
        app.count("k")
    finally:
        sys.settrace(previous)
    assert lines == [1, 2, 3, 4]

# Only a dict's own `__missing__` in Python can wait, so only that one is called by
# frayed to report the read afterwards.
def test_the_factory_of_a_default_warns_at_the_line_that_reads():
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        app.count_up(app.defaultdict(app.old_default), "k")
    [warning] = caught
    assert warning.filename == app.__file__
    assert warning.lineno - app.count_up.__code__.co_firstlineno == 1

def test_a_missing_item_of_another_mapping_is_read_by_the_function_that_reads():
    table = app.Noted()
    app.count_up(table, "k")
    assert table.by == "count_up"

def test_the_marks_of_a_traceback_are_under_the_call():
    with pytest.raises(KeyError) as caught:
        app.take({})
    steps = traceback.extract_tb(caught.value.__traceback__)
    step = [step for step in steps if step.filename == app.__file__][-1]
    line = linecache.getline(app.__file__, step.lineno)
    assert line[step.colno : step.end_colno] == 'cache.pop("k")'
"""


@BOTH
def test_code_of_the_program_sees_the_frames_it_would_see(
    run: Run, frayed: bool
) -> None:
    result = run(FRAMES, "import pytest\n" + FRAMES_TEST, frayed=frayed)
    result.assert_outcomes(passed=13)

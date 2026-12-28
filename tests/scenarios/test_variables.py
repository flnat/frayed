"""Races on global and `nonlocal` variables are reported, written in a test file."""

import sys
from textwrap import dedent, indent

import pytest

from tests.conftest import Run

RUNS = 30

# Both define `hit`, which runs `body` on a variable that starts out as `start`.
HOLDERS = {
    "global": """\
x = {start}

def make_hit():
    global x
    x = {start}

    def hit():
        global x
{body}

    return hit
""",
    "nonlocal": """\
def make_hit():
    x = {start}

    def hit():
        nonlocal x
{body}

    return hit
""",
}
NAMES = {"global": "test_app.x", "nonlocal": "nonlocal x"}

UPDATES = {
    "augmented": "x += 1",
    "plain": "x = x + 1",
    "local": "v = x\nx = v + 1",
    "walrus": "(x := x + 1)",
}

# Each sets `x` only if there is nothing yet.
CHECKS = {
    "is None": "if x is None:\n    x = make()",
    "truth": "if not x:\n    x = make()",
    "early return": "if x:\n    return x\nx = make()",
    "walrus": "if (v := x) is None:\n    x = make()",
    "local": "v = x\nif v is None:\n    x = make()",
    "walrus write": "if x is None:\n    (x := make())",
    "def": "if x is None:\n    def x():\n        pass",
    "class": "if x is None:\n    class x:\n        pass",
    "for": "if x is None:\n    for x in [make()]:\n        pass",
    "with": "if x is None:\n    with contextlib.nullcontext(1) as x:\n        pass",
    "unpacking": "if x is None:\n    x, _ = make(), 1",
    "match": "if x is None:\n    match make():\n        case x:\n            pass",
    "guard": "if x is None:\n    match 1:\n        case x if False:\n            pass",
    "type alias": "if x is None:\n    type x = int",
}

LOCK = "lock = threading.Lock()\nmake = object\nimport contextlib\n"


def program(holder: str, body: str, start: str, *, locked: bool) -> str:
    if locked:
        body = "with lock:\n" + indent(body, "    ")
    code = HOLDERS[holder].format(start=start, body=indent(body, " " * 8))
    return f"""{LOCK}
{code}
@pytest.mark.parametrize("run", range({RUNS}))
def test_variable(run):
    hit = make_hit()
    together(hit, hit)
"""


@pytest.mark.parametrize("update", UPDATES.values(), ids=UPDATES.keys())
@pytest.mark.parametrize("holder", HOLDERS)
def test_unlocked_update_is_reported(run: Run, holder: str, update: str) -> None:
    result = run("", program(holder, update, "0", locked=False))
    result.assert_outcomes(failed=RUNS)
    result.stdout.fnmatch_lines(
        [f"frayed: read-modify-write race on {NAMES[holder]}", "*1 race(s) found*"]
    )


@pytest.mark.parametrize("update", UPDATES.values(), ids=UPDATES.keys())
@pytest.mark.parametrize("holder", HOLDERS)
def test_locked_update_is_quiet(run: Run, holder: str, update: str) -> None:
    result = run("", program(holder, update, "0", locked=True))
    result.assert_outcomes(passed=RUNS)
    result.stdout.fnmatch_lines(["*0 race(s) found*"])


@pytest.mark.parametrize("check", CHECKS.values(), ids=CHECKS.keys())
@pytest.mark.parametrize("holder", HOLDERS)
def test_unlocked_check_is_reported(run: Run, holder: str, check: str) -> None:
    result = run("", program(holder, check, "None", locked=False))
    result.assert_outcomes(failed=RUNS)
    result.stdout.fnmatch_lines(
        [f"frayed: check-then-act race on {NAMES[holder]}", "*1 race(s) found*"]
    )


@pytest.mark.parametrize("check", CHECKS.values(), ids=CHECKS.keys())
@pytest.mark.parametrize("holder", HOLDERS)
def test_locked_check_is_quiet(run: Run, holder: str, check: str) -> None:
    result = run("", program(holder, check, "None", locked=True))
    result.assert_outcomes(passed=RUNS)
    result.stdout.fnmatch_lines(["*0 race(s) found*"])


# Nothing can go wrong where all threads store what an import gives them.
IMPORTS = {
    "import": "if x is None:\n    import math as x",
    "from import": "if x is None:\n    from math import pi as x",
}


@pytest.mark.parametrize("locked", [False, True], ids=["unlocked", "locked"])
@pytest.mark.parametrize("check", IMPORTS.values(), ids=IMPORTS.keys())
@pytest.mark.parametrize("holder", HOLDERS)
def test_lazy_import_is_quiet(run: Run, holder: str, check: str, locked: bool) -> None:
    result = run("", program(holder, check, "None", locked=locked))
    result.assert_outcomes(passed=RUNS)
    result.stdout.fnmatch_lines(["*0 race(s) found*"])


def repeated(code: str, body: str) -> str:
    return f"""{LOCK}
{dedent(code)}
@pytest.mark.parametrize("run", range({RUNS}))
def test_variable(run):
{indent(dedent(body), "    ")}
"""


QUIET = {
    "each call has its own variable": (
        """
        def counter():
            n = 0

            def hit():
                nonlocal n
                n += 1

            return hit
        """,
        "together(counter(), counter())",
    ),
    "a parameter with the name of a nonlocal": (
        """
        def outer():
            n = 0

            def change():
                nonlocal n
                n = 1

            def add(n):
                n += 1
                return n

            return add
        """,
        "add = outer()\ntogether(lambda: add(1), lambda: add(2))",
    ),
    "a local of the same name as a global": (
        """
        n = 0

        def reset():
            global n
            n = 0

        def hit():
            n = 1
            n += 1
        """,
        "together(hit, hit)",
    ),
    "names in a class body and a comprehension": (
        """
        def hit():
            n = 0

            def change():
                nonlocal n
                n = 1

            class Box:
                n = 0
                n += 1

            [n for n in range(3)]
        """,
        "together(hit, hit)",
    ),
    "a check before the function that shares it": (
        # Python writes `limit` before `shrink` exists, which settles the check.
        """
        def spend(limit):
            own = threading.Lock()
            if limit is None:
                raise ValueError
            limit = int(limit)

            def shrink():
                nonlocal limit
                with own:
                    limit -= 1

            thread = threading.Thread(target=shrink)
            thread.start()
            with own:
                limit = 0
            thread.join()
        """,
        "spend(3)",
    ),
    "a list that is extended in place": (
        # The list that each write stores is the one it read, so nothing is lost.
        """
        items = []
        box = type("Box", (), {})()
        box.items = []
        table = {"k": []}

        def make():
            own = []

            def add():
                nonlocal own
                own += [1]

            return add

        def add():
            global items
            items += [1]
            box.items += [1]
            table["k"] += [1]
        """,
        "shared = make()\ntogether(shared, shared)\ntogether(add, add)",
    ),
    "a variable made before the function that shares it": (
        # `n = 0` happens before anything else can have `n`, like a write to `self`
        # in `__init__`. Nothing orders the two threads: the lists aren't tracked.
        """
        def make():
            n = 0

            def hit():
                nonlocal n
                with lock:
                    n += 1

            return hit
        """,
        """
        published, done = [], []

        def first():
            published.append(make())
            while not done:
                time.sleep(0.001)
            published[0]()

        def second():
            while not published:
                time.sleep(0.001)
            published[0]()
            done.append(1)

        together(first, second)
        """,
    ),
}


@pytest.mark.parametrize("code, body", QUIET.values(), ids=QUIET.keys())
def test_what_is_not_shared_is_quiet(run: Run, code: str, body: str) -> None:
    result = run("", repeated(code, body))
    result.assert_outcomes(passed=RUNS)
    result.stdout.fnmatch_lines(["*0 race(s) found*"])


def test_one_call_shared_by_two_threads_is_reported(run: Run) -> None:
    code, _ = QUIET["each call has its own variable"]
    body = "hit = counter()\ntogether(hit, hit)"
    run("", repeated(code, body)).assert_outcomes(failed=RUNS)


def test_write_in_a_loop_with_the_function_is_reported(run: Run) -> None:
    # In the second pass, `n = 0` runs while the thread from the first pass may, too.
    body = """
    n = 0
    for attempt in range(2):
        n = 0
        if attempt == 0:

            def work():
                nonlocal n
                n += 1

            thread = threading.Thread(target=work)
            thread.start()
    thread.join()
    """
    result = run("", repeated("", body))
    result.assert_outcomes(failed=RUNS)
    result.stdout.fnmatch_lines(
        ["frayed: read-modify-write race on nonlocal n", "*n += 1", "*n = 0"]
    )


@pytest.mark.parametrize(
    "start",
    ["count = 0", "def reset():\n    global count\n    count = 0\n\nreset()"],
    ids=["in the module", "through a function"],
)
def test_import_time_values_do_not_interrupt(
    run: Run, pytester: pytest.Pytester, start: str
) -> None:
    # The import lock orders what runs during the import before every use, and frayed
    # can't see it.
    module = """
import threading

lock = threading.Lock()
{start}

def hit():
    global count
    with lock:
        count += 1
"""
    pytester.makepyfile(lazy=module.format(start=start))
    body = """
    import sys

    sys.modules.pop("lazy", None)
    imported, done = [], []

    def first():
        import lazy

        imported.append(lazy)
        while not done:
            time.sleep(0.001)
        lazy.hit()

    def second():
        while not imported:
            time.sleep(0.001)
        imported[0].hit()
        done.append(1)

    together(first, second)
    """
    run("", repeated("", body)).assert_outcomes(passed=RUNS)


APP = """
cache = None

def get():
    global cache
    if cache is None:
        cache = object()
    return cache
"""


def test_module_attribute_is_the_global_variable(run: Run) -> None:
    test = """
    def reset():
        app.cache = None

    @pytest.mark.parametrize("run", range(30))
    def test_reset(run):
        app.cache = None
        together(app.get, reset)
    """
    result = run(APP, test)
    result.assert_outcomes(failed=RUNS)
    result.stdout.fnmatch_lines(
        ["frayed: check-then-act race on app.cache", "*1 race(s) found*"]
    )


def test_a_list_that_is_replaced_on_every_write_is_reported(run: Run) -> None:
    code = """
    items = []

    def add():
        global items
        items = items + [1]
    """
    result = run("", repeated(code, "together(add, add)"))
    result.assert_outcomes(failed=RUNS)
    result.stdout.fnmatch_lines(["frayed: read-modify-write race on test_app.items"])


def test_a_write_in_place_can_still_break_a_check(run: Run) -> None:
    # What `add` appends is lost if it comes between the check and the write.
    code = """
    items = []

    def start():
        global items
        if not items:
            items = ["first"]

    def add():
        global items
        items += [1]
    """
    body = "global items\nitems = []\ntogether(start, add)"
    result = run("", repeated(code, body))
    result.assert_outcomes(failed=RUNS)
    result.stdout.fnmatch_lines(["frayed: check-then-act race on test_app.items"])


# The value of each goes through a shared variable on its way.
THROUGH = {
    "read-modify-write": (
        """
        class Counter:
            n = 0

            def hit(self):
                global last
                last = self.n
                self.n = last + 1
        """,
        "c = Counter()\ntogether(c.hit, c.hit)",
        "Counter.n",
    ),
    "check-then-act": (
        """
        cache = {}

        def fill():
            global found
            found = cache.get("k")
            if found is None:
                cache["k"] = 1
        """,
        "cache.clear()\ntogether(fill, fill)",
        "dict['k']",
    ),
}


@pytest.mark.parametrize("code, body, name", THROUGH.values(), ids=THROUGH.keys())
def test_value_is_followed_through_a_shared_variable(
    run: Run, code: str, body: str, name: str
) -> None:
    result = run("", repeated(code, body))
    result.assert_outcomes(failed=RUNS)
    kind = "read-modify-write" if "Counter" in name else "check-then-act"
    result.stdout.fnmatch_lines([f"frayed: {kind} race on {name.replace('[', '?')}*"])


def test_a_walrus_outside_a_function_belongs_to_where_it_is(run: Run) -> None:
    # The default value is evaluated outside `outer`, so it names the module's
    # `default`, and not the one of `outer` that `bump` shares.
    code = """
    def outer(size=(default := 3)):
        default = size

        def bump():
            nonlocal default
            default += 1

        together(bump, bump)
    """
    result = run("", repeated(code, "outer()"))
    result.assert_outcomes(failed=RUNS)
    result.stdout.fnmatch_lines(["*race on nonlocal default", "*1 race(s) found*"])
    result.stdout.no_fnmatch_line("*analysis is incomplete*")


@pytest.mark.skipif(sys.version_info < (3, 15), reason="new in Python 3.15")
def test_unpacking_in_a_comprehension_leaves_nothing_out(run: Run) -> None:
    code = """
    class Box:
        n = 0

        def hit(self):
            {**d for d in [{}]}
            self.n += 1
    """
    result = run("", repeated(code, "box = Box()\ntogether(box.hit, box.hit)"))
    result.assert_outcomes(failed=RUNS)
    result.stdout.no_fnmatch_line("*analysis is incomplete*")


def test_a_module_is_released_when_the_program_drops_it(
    run: Run, pytester: pytest.Pytester
) -> None:
    pytester.makepyfile(
        plug="""
        class Thing:
            pass

        current = None
        made = None

        def make():
            global made
            made = Thing()
        """
    )
    app = """
    import plug

    def fill():
        if plug.current is None:
            plug.current = plug.Thing()
        plug.make()
    """
    test = """
    import gc, sys, weakref

    def test_release():
        app.fill()
        refs = [weakref.ref(app.plug.current), weakref.ref(app.plug.made)]
        del sys.modules["plug"], app.plug
        gc.collect()
        assert [ref() for ref in refs] == [None, None]
    """
    run(app, test).assert_outcomes(passed=1)


def test_three_nested_functions_share_the_outermost_variable(run: Run) -> None:
    # `middle` passes `n` on. What it writes before `inner` exists is shared already.
    code = """
    def make():
        n = 0

        def middle():
            nonlocal n
            n += 1

            def inner():
                nonlocal n
                n += 1

            return inner

        return middle
    """
    result = run("", repeated(code, "middle = make()\ntogether(middle, middle)"))
    result.assert_outcomes(failed=RUNS)
    result.stdout.fnmatch_lines(["*race on nonlocal n", "*n += 1"])

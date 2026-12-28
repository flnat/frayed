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
    "star pattern": (
        "if x is None:\n    match [make()]:\n        case [*x]:\n            pass"
    ),
    "mapping pattern": (
        'if x is None:\n    match {"k": make()}:\n        case {**x}:\n            pass'
    ),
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
    "a parameter that a function inside changes": (
        # Each call has its own `n`, which a parameter holds like any local.
        """
        def counter(n):
            def hit():
                nonlocal n
                n += 1

            return hit
        """,
        "together(counter(0), counter(0))",
    ),
    "a local parameter with the name of a nonlocal": (
        # The `n` of `add` is its own, and not the one that `change` writes.
        """
        def outer():
            n = 0

            def change():
                nonlocal n
                n = 1

            def add(n):
                def inner():
                    nonlocal n
                    n += 1

                inner()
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
    "a write that fails": (
        # AD-5: what raises writes nothing.
        """
        def make():
            n = 0

            def bad():
                nonlocal n
                with contextlib.suppress(ValueError):
                    n += int("no")

            def good():
                nonlocal n
                with lock:
                    n += 1

            return bad, good
        """,
        "together(*make())",
    ),
    "a deletion that fails": (
        """
        def good():
            global gone
            with lock:
                gone = 1
                gone += 1
                del gone

        def bad():
            global gone
            with contextlib.suppress(NameError):
                del gone
        """,
        """
        failed = []

        def first():
            bad()
            failed.append(1)

        def second():
            while not failed:
                time.sleep(0.001)
            good()

        together(first, second)
        """,
    ),
    "a value that a queue hands over": (
        # The write runs after `get`, so it is after what the other thread did before.
        """
        import queue

        def make():
            n = 0
            handed = queue.Queue()

            def work():
                nonlocal n
                n += 1
                handed.put(5)

            def take():
                nonlocal n
                n = handed.get()

            return work, take
        """,
        "together(*make())",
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
    "a name that each call binds with import": (
        """
        together_later = []

        def counter():
            from string import digits as n
            def hit():
                nonlocal n
                n = 0
                n += 1

            together_later.append(hit)
        """,
        "counter()\ncounter()\ntogether(*together_later[-2:])",
    ),
    "a name that each call binds with except": (
        """
        together_later = []

        def counter():
            try:
                raise ValueError
            except ValueError as n:
                def hit():
                    nonlocal n
                    n = 0
                    n += 1

                together_later.append(hit)
        """,
        "counter()\ncounter()\ntogether(*together_later[-2:])",
    ),
    "a name that each call binds with star pattern": (
        """
        together_later = []

        def counter():
            match [1, 2]:
                case [_, *n]:
                    def hit():
                        nonlocal n
                        n = 0
                        n += 1

                    together_later.append(hit)
        """,
        "counter()\ncounter()\ntogether(*together_later[-2:])",
    ),
    "a name that each call binds with mapping pattern": (
        """
        together_later = []

        def counter():
            match {"a": 1}:
                case {**n}:
                    def hit():
                        nonlocal n
                        n = 0
                        n += 1

                    together_later.append(hit)
        """,
        "counter()\ncounter()\ntogether(*together_later[-2:])",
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
    "an augmented assignment that runs again inside itself": (
        # Each level adds to the list that it read, whichever level stores it.
        """
        tree = (1, [(2, [(4, []), (5, [])]), (3, [(6, [])])])
        found = []

        def walk(node):
            global found
            value, children = node
            for child in children:
                found += walk(child)
            return [value]

        def make():
            seen = []

            def walk(node):
                nonlocal seen
                value, children = node
                for child in children:
                    seen += walk(child)
                return [value]

            return walk
        """,
        """
        shared = make()
        together(lambda: walk(tree), lambda: walk(tree))
        together(lambda: shared(tree), lambda: shared(tree))
        """,
    ),
    "a value that is converted before it is shared": (
        "",
        """
        limit = "5"
        if limit is None:
            return
        if isinstance(limit, str):
            limit = int(limit)

        def add():
            nonlocal limit
            with lock:
                limit += 1

        thread = threading.Thread(target=add)
        thread.start()
        with lock:
            limit = 0
        thread.join()
        """,
    ),
    "a value that is converted either way before it is shared": (
        "",
        """
        limit = "5"
        if limit is None:
            return
        if isinstance(limit, str):
            limit = int(limit)
        else:
            limit = limit * 2

        def add():
            nonlocal limit
            with lock:
                limit += 1

        thread = threading.Thread(target=add)
        thread.start()
        with lock:
            limit = 0
        thread.join()
        """,
    ),
    "a shared variable that a called function replaces": (
        # What counts is the read in `refresh`, which the lock protects with the write.
        """
        box = type("Box", (), {"n": 0})()

        def make():
            current = None

            def refresh():
                nonlocal current
                current = box.n

            def hit():
                nonlocal current
                with lock:
                    current = box.n
                with lock:
                    refresh()
                    box.n = current + 1

            return hit
        """,
        "hit = make()\ntogether(hit, hit, hit)",
    ),
    "a private global that try replaces": (
        """
        box = type("Box", (), {"n": 0})()

        class Keeper:
            def keep(self):
                global __last
                with lock:
                    __last = box.n
                with lock:
                    try:
                        __last = 7
                        raise KeyError
                    except KeyError:
                        pass
                    box.n = __last
        """,
        "together(Keeper().keep, Keeper().keep)",
    ),
}


@pytest.mark.parametrize("code, body", QUIET.values(), ids=QUIET.keys())
def test_what_is_not_shared_is_quiet(run: Run, code: str, body: str) -> None:
    result = run("", repeated(code, body))
    result.assert_outcomes(passed=RUNS)
    result.stdout.fnmatch_lines(["*0 race(s) found*"])


# Close to programs that are quiet above, but with something that can go wrong.
TWINS = {
    "a check after the variable is shared": (
        "",
        """
        limit = "5"
        if limit is None:
            return
        written = []

        def add():
            nonlocal limit
            while not written:
                time.sleep(0.001)
            limit = 7

        thread = threading.Thread(target=add)
        thread.start()
        if limit != 7:
            limit = 0
        written.append(1)
        thread.join()
        """,
        "check-then-act race on nonlocal limit",
    ),
    "a check around an import that one path makes": (
        """
        cache = None

        def get(fast=False):
            global cache
            if cache is None:
                if fast:
                    from math import pi as cache
                cache = object()
        """,
        "global cache\ncache = None\ntogether(get, get)",
        "check-then-act race on test_app.cache",
    ),
    "a private global that only its method writes": (
        """
        box = type("Box", (), {"n": 0})()

        class Keeper:
            def keep(self):
                global __last
                with lock:
                    __last = box.n
                with lock:
                    box.n = __last + 1
        """,
        "together(Keeper().keep, Keeper().keep)",
        "split-lock read-modify-write race on Box.n",
    ),
    "a shared variable that no other function replaces": (
        """
        box = type("Box", (), {"n": 0})()

        def make():
            current = None

            def hit():
                nonlocal current
                with lock:
                    current = box.n
                with lock:
                    box.n = current + 1

            return hit
        """,
        "hit = make()\ntogether(hit, hit, hit)",
        "split-lock read-modify-write race on Box.n",
    ),
}


@pytest.mark.parametrize("code, body, race", TWINS.values(), ids=TWINS.keys())
def test_the_racy_neighbour_of_a_quiet_program_is_reported(
    run: Run, code: str, body: str, race: str
) -> None:
    result = run("", repeated(code, body))
    result.assert_outcomes(failed=RUNS)
    result.stdout.fnmatch_lines([f"frayed: {race}"])


# `settings` calls its own `load` when it is imported.
SETTINGS = """
import time

config = None

def load(name="default"):
    global config
    if config is None or config != name:
        config = name

load()
time.sleep(0.01)
"""


def test_a_check_during_an_import_does_not_count(run: Run) -> None:
    # The import lock orders what runs during the import before every use.
    test = f"""
    import sys

    @pytest.mark.parametrize("run", range({RUNS}))
    def test_load(run):
        sys.modules.pop("app", None)

        def user():
            import app
            app.config

        def admin():
            time.sleep(0.003)
            import app
            app.load("other")

        together(user, admin)
    """
    result = run(SETTINGS, test)
    result.assert_outcomes(passed=RUNS)
    result.stdout.fnmatch_lines(["0 race(s) found, 2 module(s) analysed"])


def test_the_same_check_after_an_import_counts(run: Run) -> None:
    test = f"""
    @pytest.mark.parametrize("run", range({RUNS}))
    def test_load(run):
        together(lambda: app.load("one"), lambda: app.load("other"))
    """
    result = run(SETTINGS, test)
    result.assert_outcomes(failed=RUNS)
    result.stdout.fnmatch_lines(["frayed: check-then-act race on app.config"])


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
    # What `add` appends is lost if it comes between the check and the write, and
    # `add` stores what it read over what `start` wrote. The same two lines name both,
    # so one is listed: the one that the later thread finds in its own sequence.
    code = """
    items = []
    started = []

    def start():
        global items
        if not items:
            items = ["first"]
        started.append(1)

    def add():
        global items
        while not started:
            time.sleep(0.001)
        items += [1]
    """
    body = "global items\nitems, started[:] = [], []\ntogether(start, add)"
    result = run("", repeated(code, body))
    result.assert_outcomes(failed=RUNS)
    result.stdout.fnmatch_lines(
        ["frayed: read-modify-write race on test_app.items", "*1 race(s) found*"]
    )


# Each stores what it read while another thread replaces it, so that one is lost. Both
# `False | False` and `+=` on a list give the object that was read.
IN_PLACE = {
    "an attribute": (
        """
        box = type("Box", (), {"failed": False})()

        def note():
            box.failed |= bool(0)

        def fail():
            box.failed = True
        """,
        "together(note, fail)",
        "Box.failed",
    ),
    "an item": (
        """
        stats = {"failed": False}

        def note():
            stats["failed"] |= bool(0)

        def fail():
            stats["failed"] = True
        """,
        "together(note, fail)",
        "dict['failed']",
    ),
    "a list that is replaced": (
        """
        box = type("Box", (), {})()
        box.items = []

        def add():
            box.items += [1]

        def flush():
            batch, box.items = box.items, []
        """,
        "together(add, flush)",
        "Box.items",
    ),
    "a global": (
        """
        failed = False

        def note():
            global failed
            failed |= bool(0)

        def fail():
            global failed
            failed = True
        """,
        "together(note, fail)",
        "test_app.failed",
    ),
    "a nonlocal": (
        """
        def make():
            items = []

            def add():
                nonlocal items
                items += [1]

            def flush():
                nonlocal items
                batch, items = items, []

            return add, flush
        """,
        "together(*make())",
        "nonlocal items",
    ),
    "a total of a function that calls itself": (
        # The number that each level read is replaced, unlike a list.
        """
        total = 0

        def walk(depth):
            global total
            if depth:
                total += walk(depth - 1)
            return 1
        """,
        "together(lambda: walk(3), lambda: walk(3))",
        "test_app.total",
    ),
}


@pytest.mark.parametrize("code, body, name", IN_PLACE.values(), ids=IN_PLACE.keys())
def test_an_update_in_place_that_loses_a_write_is_reported(
    run: Run, code: str, body: str, name: str
) -> None:
    result = run("", repeated(code, body))
    result.assert_outcomes(failed=RUNS)
    result.stdout.fnmatch_lines(
        [f"frayed: read-modify-write race on {name}", "*1 race(s) found*"]
    )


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


NESTED = {
    "middle": "middle = make()\ntogether(middle, middle)",
    "inner": "inner = make()()\ntogether(inner, inner)",
}


@pytest.mark.parametrize("body", NESTED.values(), ids=NESTED.keys())
def test_three_nested_functions_share_the_outermost_variable(
    run: Run, body: str
) -> None:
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
    result = run("", repeated(code, body))
    result.assert_outcomes(failed=RUNS)
    result.stdout.fnmatch_lines(["*race on nonlocal n", "*n += 1"])


def test_a_private_name_is_renamed_as_python_does(run: Run) -> None:
    code = """
    _Box__count = 0

    class Box:
        def add(self):
            global __count
            __count += 1

    def reset():
        global _Box__count
        _Box__count = 0
    """
    result = run("", repeated(code, "together(Box().add, reset)"))
    result.assert_outcomes(failed=RUNS)
    result.stdout.fnmatch_lines(
        ["frayed: read-modify-write race on test_app._Box__count"]
    )


def test_an_augmented_assignment_reads_before_the_value_is_made(run: Run) -> None:
    # `wait` returns once the other thread has written what `add` read before. The
    # thread runs before the read, so that its write is not the work of a helper.
    code = """
    n = 0

    def other():
        global n
        n += 1

    def add():
        global n
        thread = threading.Thread(target=other)
        thread.start()

        def wait():
            thread.join()
            return 1

        n += wait()
    """
    result = run("", repeated(code, "add()"))
    result.assert_outcomes(failed=RUNS)
    result.stdout.fnmatch_lines(["frayed: read-modify-write race on test_app.n"])


AUGMENTED = {
    "attribute": "box.done",
    "item": 'table["done"]',
    "variable": "done",
}


@pytest.mark.parametrize("target", AUGMENTED.values(), ids=AUGMENTED.keys())
def test_the_value_of_an_augmented_assignment_is_analysed(
    run: Run, target: str
) -> None:
    code = f"""
    jobs, table, done = {{}}, {{"done": 0}}, 0
    box = type("Box", (), {{}})()
    box.done = 0

    def count():
        global done
        {target} += jobs.pop("job", 0)

    def add():
        if "job" not in jobs:
            jobs["job"] = 1
    """
    result = run("", repeated(code, "jobs.clear()\ntogether(count, add)"))
    result.assert_outcomes(failed=RUNS)
    result.stdout.fnmatch_lines(["frayed: check-then-act race on *"])


DELETIONS = {
    "variable": ("x", "x is not None", "del x", "x = 1"),
    "item": ("table", '"k" in table', 'del table["k"]', 'table["k"] = 1'),
    "attribute": ("box", "box.n is not None", "del box.n", "box.n = 1"),
}


@pytest.mark.parametrize(
    "name, check, delete, put", DELETIONS.values(), ids=DELETIONS.keys()
)
def test_a_check_that_ends_in_a_deletion_is_reported(
    run: Run, name: str, check: str, delete: str, put: str
) -> None:
    code = f"""
    x, table, box = None, {{}}, type("Box", (), {{}})()

    def drop():
        global {name}
        if {check}:
            {delete}

    def put():
        global {name}
        {put}
    """
    # Only `drop` deletes, so it never finds nothing to delete.
    result = run("", repeated(code, "put()\ntogether(drop, put)"))
    result.assert_outcomes(failed=RUNS)
    result.stdout.fnmatch_lines(["frayed: check-then-act race on *"])


ASYNC = {
    "for": "async for x in numbers():\n    pass",
    "with": "async with number() as x:\n    pass",
}


@pytest.mark.parametrize("act", ASYNC.values(), ids=ASYNC.keys())
def test_a_target_of_an_asynchronous_statement_is_written(run: Run, act: str) -> None:
    code = f"""
x = None

async def numbers():
    yield 1

@contextlib.asynccontextmanager
async def number():
    yield 1

def reset():
    global x
    x = None

async def fill():
    global x
    if x is None:
{indent(act, " " * 8)}

def hit():
    with contextlib.suppress(StopIteration):
        fill().send(None)
"""
    result = run("", repeated(code, "reset()\ntogether(hit, hit)"))
    result.assert_outcomes(failed=RUNS)
    result.stdout.fnmatch_lines(["frayed: check-then-act race on test_app.x"])


def test_a_write_by_except_is_reported(run: Run) -> None:
    code = """
    x = None

    def reset():
        global x
        x = None

    def fill():
        global x
        if x is None:
            x = make()

    def fail():
        global x
        try:
            raise ValueError
        except ValueError as x:
            pass
    """
    # `fail` unbinds `x` when it is done, so it must not run first. Lists order nothing.
    body = """
    reset()
    filled = []

    def first():
        fill()
        filled.append(1)

    def second():
        while not filled:
            time.sleep(0.001)
        fail()

    together(first, second)
    """
    result = run("", repeated(code, body))
    result.assert_outcomes(failed=RUNS)
    result.stdout.fnmatch_lines(["frayed: check-then-act race on test_app.x"])


def test_a_write_after_the_functions_that_share_it_is_reported(run: Run) -> None:
    code = """
    def start():
        n = 0

        def skip():
            pass

        def work():
            nonlocal n
            n += 1

        thread = threading.Thread(target=work)
        thread.start()
        n = 0
        thread.join()
    """
    result = run("", repeated(code, "start()"))
    result.assert_outcomes(failed=RUNS)
    result.stdout.fnmatch_lines(["frayed: read-modify-write race on nonlocal n"])


def test_a_read_through_the_module_is_a_read_of_the_global(run: Run) -> None:
    app = """
    count = 0

    def reset():
        global count
        count = 0
    """
    test = f"""
    def add():
        app.count += 1

    @pytest.mark.parametrize("run", range({RUNS}))
    def test_count(run):
        together(add, app.reset)
    """
    result = run(app, test)
    result.assert_outcomes(failed=RUNS)
    result.stdout.fnmatch_lines(["frayed: read-modify-write race on app.count"])


def test_an_assert_in_the_program_is_analysed(run: Run) -> None:
    app = """
    jobs = {}

    def drop():
        assert jobs.pop("job", 1)

    def add():
        if "job" not in jobs:
            jobs["job"] = 1
    """
    test = f"""
    @pytest.mark.parametrize("run", range({RUNS}))
    def test_jobs(run):
        app.jobs.clear()
        together(app.drop, app.add)
    """
    result = run(app, test)
    result.assert_outcomes(failed=RUNS)
    result.stdout.fnmatch_lines(["frayed: check-then-act race on *"])


def test_a_class_body_writes_a_global_that_a_local_is_named_after(run: Run) -> None:
    # `reset` has its own `n` to itself there, but not the module's.
    code = """
    n = 0

    def add():
        global n
        n += 1

    def reset():
        n = 1

        class Reset:
            global n
            n = 0

        def keep():
            nonlocal n
    """
    result = run("", repeated(code, "together(add, reset)"))
    result.assert_outcomes(failed=RUNS)
    result.stdout.fnmatch_lines(["frayed: read-modify-write race on test_app.n"])


def test_a_generator_writes_once_others_may_have_the_variable(run: Run) -> None:
    # Where the generator is made, `n` is not shared yet.
    code = """
    def start():
        n = 0
        later = ((n := 0) for _ in range(1))

        def add():
            nonlocal n
            n += 1

        thread = threading.Thread(target=add)
        thread.start()
        next(later)
        thread.join()
    """
    result = run("", repeated(code, "start()"))
    result.assert_outcomes(failed=RUNS)
    result.stdout.fnmatch_lines(["frayed: read-modify-write race on nonlocal n"])


def test_an_item_checked_and_used_in_an_augmented_assignment(run: Run) -> None:
    code = """
    def make():
        cache, checked = {"k": 1}, []

        def add():
            total = 0
            if "k" in cache:
                total += cache["k"]
            checked.append(1)

        def drop():
            while not checked:
                time.sleep(0.001)
            cache.pop("k")

        return add, drop
    """
    result = run("", repeated(code, "together(*make())"))
    result.assert_outcomes(failed=RUNS)
    result.stdout.fnmatch_lines(["frayed: check-then-use race on *"])


def test_a_module_with_a_class_of_its_own_owns_its_variables(run: Run) -> None:
    app = """
    import sys, types

    class Module(types.ModuleType):
        pass

    sys.modules[__name__].__class__ = Module
    cache = None

    def get():
        global cache
        if cache is None:
            cache = object()
    """
    test = f"""
    def reset():
        app.cache = None

    @pytest.mark.parametrize("run", range({RUNS}))
    def test_reset(run):
        app.cache = None
        together(app.get, reset)
    """
    result = run(app, test)
    result.assert_outcomes(failed=RUNS)
    result.stdout.fnmatch_lines(
        ["frayed: check-then-act race on app.cache", "*1 race(s) found*"]
    )


def test_an_item_of_a_dict_with_a_name_is_not_a_variable(run: Run) -> None:
    code = """
    counts = {"__name__": "shop", "n": 0}

    def hit():
        counts["n"] += 1
    """
    result = run("", repeated(code, "together(hit, hit)"))
    result.assert_outcomes(failed=RUNS)
    result.stdout.fnmatch_lines(["frayed: read-modify-write race on dict*"])
    result.stdout.no_fnmatch_line("*race on shop*")

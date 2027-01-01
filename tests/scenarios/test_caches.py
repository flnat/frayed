"""Unsafe checks are reported, and correctly protected ones are not."""

from textwrap import indent

import pytest

from tests.conftest import Run

RUNS = 30

# Each looks up `self.d[k]` or `self.x`, and calls `make` if there is nothing.
CHECKS = {
    "not in": "if k not in self.d:\n    self.d[k] = make()",
    "in, else": "if k in self.d:\n    pass\nelse:\n    self.d[k] = make()",
    "and": "if make and k not in self.d:\n    self.d[k] = make()",
    "is None": "if self.x is None:\n    self.x = make()",
    "truth": "if not self.x:\n    self.x = make()",
    "get": "v = self.d.get(k)\nif v is None:\n    v = self.d[k] = make()",
    "walrus": "if (v := self.d.get(k)) is None:\n    self.d[k] = make()",
    "early return": "if k in self.d:\n    return self.d[k]\nself.d[k] = make()",
    "early return, attribute": "if self.x:\n    return\nself.x = make()",
    "continue": (
        "for _ in range(1):\n    if k in self.d:\n        continue\n"
        "    self.d[k] = make()"
    ),
    "KeyError": "try:\n    return self.d[k]\nexcept KeyError:\n    self.d[k] = make()",
    "KeyError, then on": (
        "try:\n    return self.d[k]\nexcept KeyError:\n    pass\nself.d[k] = make()"
    ),
    "other name": "d = self.d\nif k not in d:\n    v = make()\n    d[k] = v",
}


def cache(body: str) -> str:
    return f"""\
import collections, threading

class Cache:
    def __init__(self):
        self.d = {{}}
        self.pending = {{}}
        self.x = None
        self.lock = threading.RLock()

    def get(self, k, make=object):
{indent(body, " " * 8)}

    def use(self, k):
        if k in self.d:
            return self.d[k]

    def set(self, k):
        self.d[k] = 1

    def drop(self, k):
        self.d.pop(k, None)

    def delete(self, k):
        del self.d[k]

    def clear(self):
        self.d.clear()
"""


def locked(body: str) -> str:
    return "with self.lock:\n" + indent(body, "    ")


def repeated(body: str) -> str:
    return f"""
@pytest.mark.parametrize("run", range({RUNS}))
def test_cache(run):
    c = app.Cache()
    {body}
"""


FILL = "together(lambda: c.get(1), lambda: c.get(1))"
FILL_BOTH = """both = threading.Barrier(2)
    def make():
        both.wait()
        return 5
    together(lambda: c.get(1, make), lambda: c.get(1, make))"""
FILL_APART = "together(lambda: c.get(1), lambda: c.get(1), pause=0.005)"


@pytest.mark.parametrize("fill", [FILL, FILL_BOTH, FILL_APART])
@pytest.mark.parametrize("name", ["not in", "is None"])
def test_two_fills_are_reported_whatever_the_timing(
    run: Run, name: str, fill: str
) -> None:
    result = run(cache(CHECKS[name]), repeated(fill))
    result.assert_outcomes(failed=RUNS)
    result.stdout.fnmatch_lines(
        ["*frayed: check-then-act race on *", "*1 race(s) found*"]
    )


@pytest.mark.parametrize("body", CHECKS.values(), ids=CHECKS.keys())
def test_every_form_of_check(run: Run, body: str) -> None:
    result = run(cache(body), repeated(FILL))
    result.assert_outcomes(failed=RUNS)
    result.stdout.fnmatch_lines(["*1 race(s) found*"])


@pytest.mark.parametrize("body", CHECKS.values(), ids=CHECKS.keys())
def test_locked_checks_are_quiet(run: Run, body: str) -> None:
    run(cache(locked(body)), repeated(FILL)).assert_outcomes(passed=RUNS)


@pytest.mark.parametrize("remove", ["drop", "delete"])
@pytest.mark.parametrize("removed_first", [False, True])
def test_removal_between_check_and_use(
    run: Run, remove: str, removed_first: bool
) -> None:
    steps = [f"lambda: c.{remove}(1)", "lambda: c.use(1)"]
    if removed_first:
        # Something puts the key back, in the thread that removed it.
        steps[0] = f"lambda: (c.{remove}(1), c.set(1))"
    else:
        steps.reverse()
    test = repeated(f"c.set(1)\n    together({', '.join(steps)}, pause=0.005)")
    result = run(cache("pass"), test)
    result.assert_outcomes(failed=RUNS)
    result.stdout.fnmatch_lines(
        [
            "*frayed: check-then-use race on dict[[]1[]]",
            "*one thread checks:",
            "*app.py:* in Cache.use",
            "*and then uses it:",
            "*app.py:* in Cache.use",
            "*another can remove it in between:",
            f"*app.py:* in Cache.{remove}",
            "*1 race(s) found*",
        ]
    )


def test_clear_between_check_and_use(run: Run) -> None:
    test = repeated("c.set(1)\n    together(lambda: c.use(1), c.clear, pause=0.005)")
    run(cache("pass"), test).assert_outcomes(failed=RUNS)


def test_two_lookups_are_not_a_check(run: Run) -> None:
    body = "if self.d[k]:\n    return self.d[k]"
    test = repeated(
        "c.set(1)\n    together(lambda: c.get(1), lambda: c.drop(1), pause=0.005)"
    )
    run(cache(body), test).assert_outcomes(passed=RUNS)


def test_setting_between_check_and_use_is_quiet(run: Run) -> None:
    test = repeated("c.set(1)\n    together(lambda: c.use(1), lambda: c.set(1))")
    run(cache("pass"), test).assert_outcomes(passed=RUNS)


SPLIT = {
    "item": (
        "with self.lock:\n    missing = k not in self.d\n"
        "if missing:\n    v = make()\n    with self.lock:\n        self.d[k] = v"
    ),
    "attribute": (
        "with self.lock:\n    x = self.x\n"
        "if x is None:\n    x = make()\n    with self.lock:\n        self.x = x"
    ),
    "early return": (
        "with self.lock:\n    if k in self.d:\n        return self.d[k]\n"
        "with self.lock:\n    self.d[k] = make()"
    ),
}


@pytest.mark.parametrize("fill", [FILL, FILL_APART])
@pytest.mark.parametrize("body", SPLIT.values(), ids=SPLIT.keys())
def test_split_lock_is_reported(run: Run, body: str, fill: str) -> None:
    result = run(cache(body), repeated(fill))
    result.assert_outcomes(failed=RUNS)
    result.stdout.fnmatch_lines(
        [
            "*frayed: split-lock check-then-act race on *",
            "*The lock is released between the two steps.",
            "*1 race(s) found*",
        ]
    )


def test_split_update_is_reported(run: Run) -> None:
    body = "with self.lock:\n    x = self.x\nwith self.lock:\n    self.x = (x or 0) + 1"
    result = run(cache(body), repeated(FILL_APART))
    result.assert_outcomes(failed=RUNS)
    result.stdout.fnmatch_lines(["*split-lock read-modify-write race on Cache.x"])


CORRECT = {
    "double-checked item": (
        "if k not in self.d:\n    with self.lock:\n        if k not in self.d:\n"
        "            self.d[k] = make()\nreturn self.d[k]"
    ),
    "double-checked attribute": (
        "if self.x is None:\n    with self.lock:\n        if self.x is None:\n"
        "            self.x = make()\nreturn self.x"
    ),
    "double-checked early return": (
        "v = self.d.get(k)\nif v is not None:\n    return v\nwith self.lock:\n"
        "    v = self.d.get(k)\n    if v is None:\n        v = self.d[k] = make()\n"
        "return v"
    ),
    "double-checked KeyError": (
        "try:\n    return self.d[k]\nexcept KeyError:\n    with self.lock:\n"
        "        try:\n            return self.d[k]\n        except KeyError:\n"
        "            v = self.d[k] = make()\n            return v"
    ),
    "checked again after computing": (
        "with self.lock:\n    if k in self.d:\n        return\nv = make()\n"
        "with self.lock:\n    if k not in self.d:\n        self.d[k] = v"
    ),
    "compare and swap": (
        "while True:\n    old = self.x\n    new = (old or 0) + 1\n    with self.lock:\n"
        "        if self.x is old:\n            self.x = new\n            return"
    ),
    "setdefault": "return self.d.setdefault(k, make())",
    "get, then setdefault": (
        "v = self.d.get(k)\nif v is None:\n    v = self.d.setdefault(k, make())\n"
        "return v"
    ),
    "claimed under a lock": (
        "with self.lock:\n    if self.x:\n        return\n    self.x = True\nmake()\n"
        "with self.lock:\n    self.x = False"
    ),
    "claimed by a method": (
        "with self.lock:\n    if k in self.d:\n        return\n    self.set(k)\n"
        "make()\nwith self.lock:\n    del self.d[k]"
    ),
    "pending calls, as in cachetools": (
        "with self.lock:\n    while k in self.pending:\n"
        "        if self.pending[k]:\n            again = True\n            break\n"
        "    else:\n        try:\n            return self.d[k]\n"
        "        except KeyError:\n            self.pending[k] = True\n"
        "            again = False\n"
        "if again:\n    return\nself.get(k)\n"
        "with self.lock:\n    self.d[k] = 1\n    del self.pending[k]"
    ),
    "unrelated write after a check": (
        "with self.lock:\n    if self.x is None:\n        make()\n"
        "with self.lock:\n    self.x = 1"
    ),
    "taken with a default": "if k in self.d:\n    self.d.pop(k, None)\nself.set(k)",
}


@pytest.mark.parametrize("body", CORRECT.values(), ids=CORRECT.keys())
def test_correct_patterns_are_quiet(run: Run, body: str) -> None:
    test = repeated("together(*[lambda: c.get(1)] * 4)")
    run(cache(body), test).assert_outcomes(passed=RUNS)


SEPARATE = {
    "different keys": "together(*[lambda k=k: c.get(k) for k in (1, '1', 2)])",
    "different objects as keys": "together(*[lambda: c.get(object())] * 3)",
    "passed through a locked list": """
    lock, shared = threading.Lock(), []
    def first():
        c.get(1)
        with lock:
            shared.append(c)
    def second():
        while True:
            with lock:
                if shared:
                    break
        shared[0].get(1)
    together(first, second)""",
    "short-lived": """
    def work():
        for _ in range(500):
            app.Cache().get(1)
    together(work, work, work)""",
}


@pytest.mark.parametrize("body", SEPARATE.values(), ids=SEPARATE.keys())
def test_separate_locations_are_quiet(run: Run, body: str) -> None:
    app = cache(CHECKS["not in"])
    run(app, repeated(body.strip())).assert_outcomes(passed=RUNS)


@pytest.mark.parametrize(
    "key", ["'k'", "('a', 1)", "('a', shared)", "shared", "None", "1.5"]
)
def test_equal_keys_are_the_same_location(run: Run, key: str) -> None:
    test = repeated(f"shared = app.Cache\n    together(*[lambda: c.get({key})] * 2)")
    run(cache(CHECKS["not in"]), test).assert_outcomes(failed=RUNS)


@pytest.mark.parametrize("kind", ["dict", "collections.Counter"])
def test_unlocked_item_update_is_reported(run: Run, kind: str) -> None:
    app = f"""
    import collections
    class Cache:
        def __init__(self):
            self.d = {kind}(n=0)
        def get(self, k):
            self.d['n'] += 1
    """
    result = run(app, repeated(FILL))
    result.assert_outcomes(failed=RUNS)
    result.stdout.fnmatch_lines([f"*read-modify-write race on {kind[-7:]}*'n'*"])


@pytest.mark.parametrize("frayed", [False, True])
def test_keys_that_lock_or_raise_behave_the_same(run: Run, frayed: bool) -> None:
    app = """
    import threading
    lock = threading.Lock()
    class Key:
        def __init__(self, bad=False):
            self.bad = bad
        def __hash__(self):
            with lock:
                return 1
        def __eq__(self, other):
            with lock:
                if self.bad or other.bad:
                    raise ValueError("bad key")
                return self is other
    class Cache:
        def __init__(self):
            self.d = {}
        def get(self, k):
            if k not in self.d:
                self.d[k] = 1
            return self.d[k]
    """
    test = """
    def test_keys():
        c = app.Cache()
        together(*[lambda: c.get(app.Key())] * 4)
        assert len(c.d) == 4
        with pytest.raises(ValueError, match="bad key"):
            c.get(app.Key(bad=True))
        with pytest.raises(TypeError, match="unhashable"):
            c.get([])
    """
    result = run(app, test, frayed=frayed)
    result.assert_outcomes(passed=1)
    result.stdout.no_fnmatch_line("*incomplete*")


def test_waiting_on_a_condition_splits_the_lock(run: Run) -> None:
    app = """
    import threading
    class Cache:
        def __init__(self):
            self.x = 0
            self.ready = False
            self.changed = threading.Condition(threading.RLock())
        def slow(self):
            with self.changed, self.changed:
                x = self.x
                self.changed.wait_for(lambda: self.ready, timeout=5)
                self.x = x + 1
        def fast(self):
            with self.changed:
                self.x = 5
                self.ready = True
                self.changed.notify_all()
    """
    test = repeated("together(c.slow, c.fast, pause=0.005)")
    result = run(app, test)
    result.assert_outcomes(failed=RUNS)
    result.stdout.fnmatch_lines(["*split-lock read-modify-write race on Cache.x"])


# A second look at `self.n` stands in an `and` or `or`, under the lock. What it finds is
# what decides, also in a run that skips it, which then has no check there.
LOOKED_AGAIN = {
    "or, later half": (
        "if self.value is None or n != self.n:\n"
        "    self.value = object()\n    self.n = n"
    ),
    "or, first half": (
        "if n != self.n or self.value is None:\n"
        "    self.value = object()\n    self.n = n"
    ),
    "and, early return": (
        "if self.value is not None and n == self.n:\n    return\n"
        "self.value = object()\nself.n = n"
    ),
    "while": (
        "while self.value is None or n != self.n:\n"
        "    self.value = object()\n    self.n = n\n    break"
    ),
    "nested": (
        "if self.value is None or (self.n is None or n != self.n):\n"
        "    self.value = object()\n    self.n = n"
    ),
    "conditional expression": (
        "self.d.pop(n) if self.value is None or n in self.d else None"
    ),
}


def looked_again(body: str) -> str:
    return f"""
import threading

class Cache:
    def __init__(self):
        self.lock = threading.Lock()
        self.value = object()
        self.n = 3
        self.d = {{3: 0}}

    def get(self, n=3):
        if n == self.n and self.value is not None:
            return
        if n in self.d and self.value is not None:
            return
        with self.lock:
{indent(body, " " * 12)}

    def reset(self):
        with self.lock:
            self.value = None
            self.n = 0
            self.d[3] = 0
"""


@pytest.mark.parametrize("body", LOOKED_AGAIN.values(), ids=LOOKED_AGAIN.keys())
def test_a_later_look_settles_an_earlier_one(run: Run, body: str) -> None:
    # The reset comes first, so that the look under the lock skips its second half.
    test = repeated("together(c.reset, c.get, pause=0.005)")
    run(looked_again(body), test).assert_outcomes(passed=RUNS)


def test_a_later_look_at_a_global_settles_an_earlier_one(run: Run) -> None:
    app = """
    import threading

    lock = threading.Lock()
    box = object()
    size = 3

    def get(now=3):
        global box, size
        mine = box
        if size == now and mine is not None:
            return mine
        with lock:
            if box is None or now != size:
                box = object()
                size = now
            return box

    def reset():
        global box, size
        with lock:
            box = None
            size = 0
    """
    test = f"""
    @pytest.mark.parametrize("run", range({RUNS}))
    def test_cache(run):
        app.box, app.size = object(), 3
        together(app.reset, app.get, pause=0.005)
    """
    run(app, test).assert_outcomes(passed=RUNS)


def test_a_later_look_that_runs_without_a_lock_is_reported(run: Run) -> None:
    body = (
        "if self.x is None:\n    if not k or self.x is None:\n        self.x = make()"
    )
    result = run(cache(body), repeated(FILL_BOTH))
    result.assert_outcomes(failed=RUNS)
    result.stdout.fnmatch_lines(
        ["*check-then-act race on Cache.x", "*1 race(s) found*"]
    )


def test_a_skipped_later_look_still_settles_an_earlier_one(run: Run) -> None:
    # The price of the rule: the first look no longer counts, so this race is missed.
    body = "if self.x is None:\n    if k or self.x is None:\n        self.x = make()"
    run(cache(body), repeated(FILL_BOTH)).assert_outcomes(passed=RUNS)

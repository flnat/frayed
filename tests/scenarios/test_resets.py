"""A value that another thread resets between a check and its use is reported, and what
leaves the finding true, or only asks again, is not.
"""

from collections import OrderedDict, deque
from textwrap import dedent, indent

import pytest

from frayed import runtime
from frayed.core.events import Effect
from tests.conftest import Run

RUNS = 30

CHECKS = {
    "is not None": "if {x} is not None:\n    sink({x})",
    "not": "if not {x}:\n    return\nsink({x})",
    "not, an item": "if not {x}:\n    return\nsink({x}[0])",
}
RESETS = {
    "None": "{x} = None",
    "empty": '{x} = ""',
    "False": "{x} = False",
    "del": "del {x}",
}
# Which resets undo what a check found. The others leave the use working: an empty value
# or `False` breaks only what needs an item.
UNDOES = {
    "is not None": ["None", "del"],
    "not": ["None", "del"],
    "not, an item": ["None", "empty", "False", "del"],
}
UNDOING = [(check, reset) for check, resets in UNDOES.items() for reset in resets]
LEAVING = [
    (check, reset)
    for check, resets in UNDOES.items()
    for reset in RESETS
    if reset not in resets
]


def holder(kind: str, use: str, reset: str) -> str:
    """A module where `use` and `reset` share a value in an attribute, a global variable
    or a `nonlocal` one. `make` returns the two for a new value.
    """
    name = {"attribute": "self.x", "global": "x", "nonlocal": "x"}[kind]
    use, reset = use.format(x=name), reset.format(x=name)
    if kind == "attribute":
        return f"""
class Box:
    def __init__(self):
        self.x = "value"

    def use(self):
{indent(use, " " * 8)}

    def reset(self):
{indent(reset, " " * 8)}

def sink(value):
    pass

def make():
    box = Box()
    return box.use, box.reset
"""
    if kind == "global":
        return f"""
x = "value"

def use():
    global x
{indent(use, " " * 4)}

def reset():
    global x
{indent(reset, " " * 4)}

def sink(value):
    pass

def make():
    global x
    x = "value"
    return use, reset
"""
    return f"""
def sink(value):
    pass

def make():
    x = "value"

    def use():
        nonlocal x
{indent(use, " " * 8)}

    def reset():
        nonlocal x
{indent(reset, " " * 8)}

    return use, reset
"""


def repeated(body: str) -> str:
    return f"""
@pytest.mark.parametrize("run", range({RUNS}))
def test_value(run):
{indent(dedent(body), " " * 4)}
"""


# The second thread starts once the first has finished. On a busy machine that can take
# a while, and a reset that comes too early leaves nothing to report.
PAUSE = 5
# For a program that sleeps or waits between two looks: the reset comes in between.
SHORT = 0.02
# The use runs first, and nothing puts the reset after it.
TOGETHER = f"use, reset = app.make()\ntogether(use, reset, pause={PAUSE})"


@pytest.mark.parametrize("kind", ["attribute", "global", "nonlocal"])
@pytest.mark.parametrize(("check", "reset"), UNDOING)
def test_a_reset_is_reported(run: Run, kind: str, check: str, reset: str) -> None:
    result = run(holder(kind, CHECKS[check], RESETS[reset]), repeated(TOGETHER))
    result.assert_outcomes(failed=RUNS)
    name = {"attribute": "Box.x", "global": "app.x", "nonlocal": "nonlocal x"}[kind]
    result.stdout.fnmatch_lines(
        [
            f"*frayed: check-then-use race on {name}",
            "*one thread checks:",
            "*app.py:* in *use*",
            "*and then reads it again:",
            "*app.py:* in *use*",
            "*another can reset it in between:",
            "*app.py:* in *reset*",
            "*No lock or hand-off puts these in order.*",
            "Read the value once into a local variable, or hold one lock for both.*",
            "*1 race(s) found*",
        ]
    )


@pytest.mark.parametrize("kind", ["attribute", "global", "nonlocal"])
@pytest.mark.parametrize(("check", "reset"), LEAVING)
def test_a_reset_that_leaves_the_finding_true_is_quiet(
    run: Run, kind: str, check: str, reset: str
) -> None:
    program = holder(kind, CHECKS[check], RESETS[reset])
    run(program, repeated(TOGETHER)).assert_outcomes(passed=RUNS)


@pytest.mark.parametrize("kind", ["attribute", "global", "nonlocal"])
@pytest.mark.parametrize("check", CHECKS)
def test_one_lock_on_both_sides_is_quiet(run: Run, kind: str, check: str) -> None:
    use = "with lock:\n" + indent(CHECKS[check], "    ")
    reset = "with lock:\n    {x} = None"
    program = "import threading\nlock = threading.Lock()\n" + holder(kind, use, reset)
    run(program, repeated(TOGETHER)).assert_outcomes(passed=RUNS)


@pytest.mark.parametrize("kind", ["attribute", "global", "nonlocal"])
@pytest.mark.parametrize("check", CHECKS)
def test_a_value_read_once_is_quiet(run: Run, kind: str, check: str) -> None:
    use = "value = {x}\n" + CHECKS[check].format(x="value")
    run(holder(kind, use, "{x} = None"), repeated(TOGETHER)).assert_outcomes(
        passed=RUNS
    )


@pytest.mark.parametrize("kind", ["attribute", "global", "nonlocal"])
@pytest.mark.parametrize("check", CHECKS)
def test_a_reset_after_a_join_is_quiet(run: Run, kind: str, check: str) -> None:
    test = "use, reset = app.make()\ntogether(use)\ntogether(reset)"
    program = holder(kind, CHECKS[check], "{x} = None")
    run(program, repeated(test)).assert_outcomes(passed=RUNS)


# Each uses a `Box`, and `reset` sets its `x` to `None`.
def box(use: str, reset: str = "self.x = None", extra: str = "") -> str:
    return f"""
import threading, time
from contextlib import suppress

class Conn:
    open = True

    def send(self):
        pass

def sink(*values):
    pass

class Box:
    def __init__(self):
        self.x = Conn()
        self.y = Conn()
        self.d = {{}}
        self.running = True
        self.lock = threading.Lock()
        self.done = threading.Event()
        self.changed = threading.Condition()
        self.finished = False
{indent(extra, " " * 8)}

    def use(self):
{indent(use, " " * 8)}

    def reset(self):
{indent(reset, " " * 8)}

def make():
    box = Box()
    return box.use, box.reset
"""


# Code where a second read relies on what the check before it found
RELIES = {
    "and": "return self.x and self.x.open",
    "is not None, and": "return self.x is not None and self.x.open",
    "is None, or": "return self.x is None or self.x.open",
    "not, or": "return not self.x or self.x.open",
    "early return": "if self.x is None:\n    return\nreturn self.x",
    "early raise": ("if not self.x:\n    raise ValueError\nsink(1)\nreturn self.x"),
    "else": "if self.x is None:\n    pass\nelse:\n    self.x.send()",
    "a method": "if self.x is not None:\n    self.x.send()",
    "a method of the value": "if self.x:\n    self.x()",
    "an item": "if self.x:\n    sink(self.x.open)",
    "iteration": "if self.x:\n    for item in ():\n        pass\n    sink(self.x)",
    "a loop": "while self.x:\n    self.x.send()\n    break",
    "after a loop": ("while self.x is None:\n    time.sleep(0.001)\nself.x.send()"),
    "conditional expression": "return self.x.open if self.x is not None else None",
    "nested": "if self.x:\n    if self.y:\n        self.x.send()",
    "after another if": (
        "if self.x:\n    if self.y:\n        sink(1)\n    self.x.send()"
    ),
    "try": "if self.x:\n    try:\n        self.x.send()\n    finally:\n        sink(1)",
    "continue": (
        "for _ in range(1):\n    if self.x is None:\n        continue\n"
        "    self.x.send()"
    ),
    "on one line": "if self.x: self.x.send()",
    "an argument": "if self.x:\n    sink(self.x)",
    "ordered comparison": "if self.x is not None and self.x > 0:\n    pass",
    "None on the left": "if None is not self.x:\n    self.x.send()",
    "not equal to None": "if self.x != None:\n    self.x.send()",
    "a walrus": "if (conn := self.x) is not None:\n    self.x.send()",
    "a local variable": "if self.x is None:\n    return\nconn = self.x\nconn.send()",
    "a local variable that is asked about elsewhere": (
        "if self.x is None:\n    return\nconn = self.y\nif conn is None:\n    return\n"
        "other = self.x\nother.send()"
    ),
    "the attribute again, after a look at a copy": (
        "if self.x is None:\n    return\nconn = self.x\nif conn is None:\n    return\n"
        "self.x.send()"
    ),
    "outside of the try": (
        "if self.x:\n    try:\n        sink(1)\n    except AttributeError:\n"
        "        pass\n    self.x.send()"
    ),
    "where only an index error is handled": (
        "if self.x:\n    try:\n        self.x[0]\n    except IndexError:\n        pass"
    ),
    "where any error is handled": (
        "if self.x:\n    try:\n        self.x.send()\n"
        "    except Exception:\n        pass"
    ),
    "in the else of the try": (
        "if self.x:\n    try:\n        sink(1)\n    except AttributeError:\n"
        "        pass\n    else:\n        self.x.send()"
    ),
    "after an or that is false": (
        "if not self.x or self.done is None:\n    return\nself.x.send()"
    ),
    "the second half of an and": "if self.done and self.x:\n    self.x.send()",
    "used in the third part of an and": (
        "if self.x and self.done and self.x.open:\n    pass"
    ),
    "found by the second of three operands": "sink(self.done and self.x and self.x())",
    "the second half of a conditional expression": (
        "sink(0) if self.x is None else self.x.send()"
    ),
    "getattr without a default": "if self.x:\n    sink(getattr(self.x, 'open'))",
    "compared after the check": "if self.x:\n    sink(self.x > 0)",
    "measured after the check": "if self.x is not None:\n    sink(len(self.x) > 0)",
    "the same of another object": (
        "other = Box()\nif self.x is not None and other.x is not None:\n"
        "    self.x.send()"
    ),
    "an operand whose value is used, in a loop": (
        "for _ in range(1):\n    if self.x:\n"
        "        if (self.finished or self.x).send():\n            pass"
    ),
}


@pytest.mark.parametrize("name", RELIES)
def test_what_relies_on_a_finding_is_reported(run: Run, name: str) -> None:
    extra = ""
    if name in ("ordered comparison", "compared after the check"):
        extra = "self.x = 1"
    if name == "measured after the check":
        extra = "self.x = []"
    if name == "a method of the value":
        extra = "self.x = lambda: None"
    program = box(RELIES[name], extra=extra)
    result = run(program, repeated(TOGETHER))
    result.assert_outcomes(failed=RUNS)
    result.stdout.fnmatch_lines(["*frayed: check-then-use race on Box.x"])


# Correct code that a rule for "checked, reset, read again" must not report
ALONE = {
    "a flag that is only asked": (
        "for _ in range(3):\n    if not self.running:\n        return\n"
        "    if self.running:\n        pass",
        "self.running = False",
    ),
    "a loop on a flag": (
        "count = 0\nwhile self.running:\n    count += 1\n"
        "    if count > 2 or not self.running:\n        break",
        "self.running = False",
    ),
    "a default": ("value = self.x or 1\nsink(value)", "self.x = None"),
    "a default after a check": ("if self.x:\n    sink(self.x or 1)", "self.x = None"),
    "a walrus": (
        "if (conn := self.x) is not None:\n    conn.send()\n"
        "if other := self.x:\n    other.send()",
        "self.x = None",
    ),
    "compared with a value": (
        "if self.x is not None and self.x == 1:\n    pass\n"
        "if self.x and self.x != 2:\n    pass\n"
        "if self.x is not None:\n    sink(self.x == 3, self.x is None, 1 == self.x)",
        "self.x = None",
    ),
    "asked again": (
        "if self.x:\n    sink(bool(self.x), callable(self.x), type(self.x))\n"
        "    sink(not self.x, isinstance(self.x, Conn), hasattr(self.x, 'send'))\n"
        "    sink(getattr(self.x, 'open', None), self.x in ())",
        "self.x = None",
    ),
    "a check with ==": (
        "if self.x == 1:\n    sink(self.x)",
        "self.x = None",
    ),
    "a second look under the lock": (
        "if self.x is None:\n    return\nwith self.lock:\n"
        "    if self.x is None:\n        return\n    self.x.send()",
        "with self.lock:\n    self.x = None",
    ),
    "a second look with == under the lock": (
        "if self.x:\n    with self.lock:\n        if self.x == 1:\n"
        "            sink(self.x)",
        "with self.lock:\n    self.x = None",
    ),
    "a second look with a match under the lock": (
        "if self.x is None:\n    return\nwith self.lock:\n    match self.x:\n"
        "        case None:\n            return\n        case _:\n"
        "            self.x.send()",
        "with self.lock:\n    self.x = None",
    ),
    "a match": (
        "match self.x:\n    case None:\n        return\n    case found:\n"
        "        found.send()\nif self.x is not None:\n    match self.x:\n"
        "        case None:\n            pass\n        case _:\n            pass",
        "self.x = None",
    ),
    "another value": (
        "if self.x is not None:\n    self.x.send()",
        "self.x = Conn()",
    ),
    "zero after a check for None": (
        "if self.x is not None:\n    sink(self.x)",
        "self.x = 0",
    ),
    "a value that tells its own truth": (
        "if self.x:\n    sink(self.x)",
        "self.x = Truth()",
    ),
    # Two threads that create it: the second look under the lock settles the first
    "lazy creation": (
        "if self.x is None:\n    with self.lock:\n        if self.x is None:\n"
        "            self.x = Conn()\nreturn self.x",
        "if self.x is None:\n    with self.lock:\n        if self.x is None:\n"
        "            self.x = Conn()",
    ),
    "a reset by the same thread": (
        "if self.x is None:\n    return\ndef clear():\n    self.x = None\nclear()\n"
        "sink(self.x)",
        "self.x = None",
    ),
    "a reset between own write and read": (
        "if self.x is None:\n    return\nwith self.lock:\n    self.x = Conn()\n"
        "self.x.send()",
        "with self.lock:\n    self.x = None",
    ),
    "an Event in between": (
        "if self.x is not None:\n    self.x.send()\nself.done.set()",
        "self.done.wait()\nself.x = None",
    ),
    "a Condition in between": (
        "if self.x is not None:\n    self.x.send()\nwith self.changed:\n"
        "    self.finished = True\n    self.changed.notify_all()",
        "with self.changed:\n"
        "    self.changed.wait_for(lambda: self.finished)\nself.x = None",
    ),
    # The second look settles the first, which was made without the lock
    "a second look at the length": (
        "if self.items:\n    time.sleep(0.05)\n    with self.lock:\n"
        "        if len(self.items) > 0:\n            self.items.pop()",
        "with self.lock:\n    self.items = []\n    self.items = [1]",
    ),
    "a second look at the length with ==": (
        "if self.items:\n    time.sleep(0.05)\n    with self.lock:\n"
        "        if len(self.items) == 0:\n            return\n        self.items[0]",
        "with self.lock:\n    self.items = []\n    self.items = [1]",
    ),
    "a second look with >": (
        "if self.count:\n    time.sleep(0.05)\n    with self.lock:\n"
        "        if self.count > 0:\n            sink(1 / self.count)",
        "with self.lock:\n    self.count = 0\n    self.count = 3",
    ),
    # A local variable that is asked about is the later look
    "a second look through a local variable": (
        "if self.x is None:\n    return\ntime.sleep(0.05)\n"
        "with self.lock:\n    conn = self.x\n"
        "    if conn is None:\n        return\n    conn.send()",
        "with self.lock:\n    self.x = None",
    ),
    "a second look through a local variable without a lock": (
        "if self.x:\n    conn = self.x\n    if conn:\n        conn.send()",
        "self.x = None",
    ),
    "a second look through an unpacked and an annotated one": (
        "if self.x and self.y:\n    conn: object\n    conn, other = self.x, self.y\n"
        "    last: object = self.y\n    if conn and other is not None and last:\n"
        "        sink(conn, other, last)",
        "self.x = self.y = None",
    ),
    "a reset that is handled": (
        "import contextlib\nif self.x:\n    try:\n        self.x.send()\n"
        "    except (OSError, AttributeError):\n        pass\n"
        "    with contextlib.suppress(TypeError):\n        self.x.send()",
        "self.x = None",
    ),
    "an emptied container that is handled": (
        "from contextlib import suppress\nif self.items:\n    try:\n"
        "        sink(self.items[0])\n"
        "    except (IndexError, KeyError):\n        pass\n"
        "    with suppress(ValueError):\n        sink(max(self.items))",
        "self.items = []",
    ),
    "a second look that is only noted": (
        "if self.x:\n    ok = bool(self.x)\n    sink(self.x)",
        "self.x = None",
    ),
    "a second look with a walrus": (
        "if self.x:\n    if conn := self.x:\n        conn.send()",
        "self.x = None",
    ),
    "one of two that may be the other": (
        "if self.x or self.finished is None:\n    pass\n"
        "if self.finished is None or self.x:\n    sink(self.x)",
        "self.x = None",
    ),
    "a value that was found false": (
        "if not self.x:\n    sink(self.x)\nif self.x:\n    return\nsink(self.x)",
        "self.x = None",
    ),
    "asked on the right and in a tuple": (
        "if self.x is not None:\n    sink(1 == self.x)\n"
        "if self.x is not None:\n    sink(self.x in ())",
        "self.x = None",
    ),
    "a comparison after the check": (
        "if self.items:\n    ok = len(self.items) > 0\n    sink(self.items[0])",
        "self.items = []",
    ),
    "a comparison in a later test": (
        "if self.items:\n    if self.running and len(self.items) > 0:\n"
        "        sink(self.items[0])",
        "self.items = []",
    ),
    "asked again behind another condition": (
        "if self.x:\n    if self.running and isinstance(self.x, Conn):\n"
        "        self.x.send()",
        "self.x = None",
    ),
    "all of it unpacked into a list": (
        "if self.items:\n    *rest, = self.items",
        "self.items = []",
    ),
    "a default for what is empty": (
        "if self.items:\n    max(self.items, default=None)\n"
        "    next(iter(self.items), None)",
        "self.items = []",
    ),
    "a second look that a round skips": (
        "for force in (False, True):\n    with self.lock:\n        if self.count > 0:\n"
        "            if force or self.count > 5:\n                self.count = 0",
        "with self.lock:\n    self.count += 1",
    ),
    "a poll until the value is there": (
        "while self.y is None:\n    time.sleep(0.001)\nreturn self.y",
        "self.y = Conn()",
    ),
    "a lock that is let go of in finally": (
        "self.lock.acquire()\ntry:\n    if self.x is not None:\n        self.x.send()\n"
        "finally:\n    self.lock.release()",
        "with self.lock:\n    self.x = None",
    ),
    "a lock inside the try": (
        "if self.x:\n    try:\n        with self.lock:\n            self.x.send()\n"
        "    except AttributeError:\n        pass",
        "self.x = None",
    ),
    "a try inside the try": (
        "if self.x:\n    try:\n        try:\n            self.x.send()\n"
        "        finally:\n            sink(1)\n"
        "    except AttributeError:\n        pass",
        "self.x = None",
    ),
    "handled by the second handler": (
        "if self.x:\n    try:\n        self.x.send()\n    except OSError:\n"
        "        pass\n    except AttributeError:\n        pass",
        "self.x = None",
    ),
    "a length that is compared from the left": (
        "if self.items:\n    with self.lock:\n        if 0 < len(self.items):\n"
        "            self.items[0]",
        "with self.lock:\n    self.items = []\n    self.items = [1]",
    ),
    "a value that is compared from the left": (
        "if self.count:\n    with self.lock:\n        if 0 < self.count:\n"
        "            1 / self.count",
        "with self.lock:\n    self.count = 0\n    self.count = 1",
    ),
    "a division by zero that is handled": (
        "if self.count:\n    try:\n        1 / self.count\n"
        "    except ZeroDivisionError:\n        pass",
        "self.count = 0",
    ),
    "a next that is handled": (
        "if self.items:\n    try:\n        next(iter(self.items))\n"
        "    except StopIteration:\n        pass",
        "self.items = []",
    ),
    "a sum, which needs no number": (
        "if self.count:\n    sink(1 + self.count)",
        "self.count = 0",
    ),
    "a function of it": (
        "if self.items:\n    str(self.items)[0]",
        "self.items = []",
    ),
    "a value of a dict display": (
        "if self.items:\n    {'a': self.items}['a']",
        "self.items = []",
    ),
    "an assert, which only asks": (
        "if self.x:\n    try:\n        assert self.x\n"
        "    except AssertionError:\n        pass",
        "self.x = None",
    ),
    "a comparison, which is no check": (
        "with self.lock:\n    if not self.count > 0:\n        return\n"
        "with self.lock:\n    str(self.count)",
        "with self.lock:\n    self.count = None\n    self.count = 1",
    ),
    "a second look that a loop skips": (
        "for force in (False, True):\n    with self.lock:\n        if self.count > 0:\n"
        "            while force or self.count > 5:\n                self.count = 1\n"
        "                break",
        "with self.lock:\n    self.count = 2",
    ),
    "a second look that a conditional skips": (
        "for force in (False, True):\n    with self.lock:\n        if 1 in self.d:\n"
        "            self.d.pop(1) if force or 1 not in self.d else None",
        "with self.lock:\n    self.d[1] = 2",
    ),
    "two second looks that a round skips": (
        "for force in (False, True):\n    with self.lock:\n"
        "        if self.count > 0 and self.items is not None:\n"
        "            if force or self.count > 5 or self.items is None:\n"
        "                self.count = 1\n                self.items = [2]",
        "with self.lock:\n    self.count = 2\n    self.items = [3]",
    ),
    # The second look that counts is a comparison, which a run can skip.
    "a condition that a round skips": (
        "for force in (False, True):\n    with self.lock:\n"
        "        if self.count is None:\n            continue\n"
        "        (force or self.count > 0) and sink(self.count)",
        "with self.lock:\n    self.count = None\n    self.count = 1",
    ),
    "a limit of a loop that a round skips": (
        "for force in (False, True):\n    with self.lock:\n"
        "        if self.count is None:\n            return\n"
        "        tries = 0 if force else 1\n"
        "        while tries and self.count > 0:\n            tries -= 1\n"
        "        sink(self.count)",
        "with self.lock:\n    self.count = None\n    self.count = 1",
    ),
    "uses that work without an item": (
        "import pathlib\nif self.count:\n    sink(self.style % self.count)\n"
        "if self.name:\n    sink(pathlib.Path() / self.name)\n"
        "if self.d:\n    sink({'a': 0, **self.d}['a'])\n"
        "if self.items:\n    sink(1 / sum(self.items, 1))",
        "self.count = 0\nself.name = ''\nself.d = {}\nself.items = []",
    ),
    "second looks of other kinds": (
        "if not self.items:\n    return\nwith self.lock:\n    if any(self.items):\n"
        "        sink(self.items[0])\n"
        "if self.items:\n    with self.lock:\n        if len(self.items):\n"
        "            sink(self.items[0])\n"
        "if self.items:\n    with self.lock:\n"
        "        for index in range(len(self.items)):\n"
        "            sink(self.items[index])\n"
        "if self.items:\n    with self.lock:\n        for item in self.items:\n"
        "            sink(self.items[0])\n"
        "if self.items:\n    with self.lock:\n        match self.running:\n"
        "            case True if self.items:\n                sink(self.items[0])\n"
        "if self.x is not None:\n    with self.lock:\n"
        "        usable = self.running and self.x is not None\n"
        "        if usable:\n            self.x.send()\n"
        "if self.d:\n    with self.lock:\n        if 1 in self.d:\n"
        "            sink(self.d[1])",
        "with self.lock:\n    self.items = []\n    self.items = [1]\n"
        "    self.x = None\n    self.x = Conn()\n    self.d = {}\n    self.d = {1: 1}",
    ),
    "copies made in other ways": (
        "import typing\nif self.x is None:\n    return\n"
        "conn = self.x if self.running else None\n"
        "if conn is not None:\n    conn.send()\n"
        "given = None\nother = given or self.x\n"
        "if other is not None:\n    other.send()\n"
        "third = typing.cast(Conn, self.x)\n"
        "if third is not None:\n    third.send()",
        "self.x = None",
    ),
}


# A second look at `self.items`, and the use that it guards
LATER_LOOKS = {
    "a loop": "for _ in self.items:\n    self.items[0]",
    "a loop over the indexes": (
        "for index in range(len(self.items)):\n    self.items[index]"
    ),
    "any": "if any(self.items):\n    self.items[0]",
    "the length": "if len(self.items):\n    self.items[0]",
    "a guard": (
        "match self.running:\n    case True if self.items:\n        self.items[0]"
    ),
}


@pytest.mark.parametrize("name", LATER_LOOKS)
def test_a_reset_before_a_later_look_is_quiet(run: Run, name: str) -> None:
    use = (
        "if self.items:\n    self.between()\n    with self.lock:\n"
        f"{indent(LATER_LOOKS[name], ' ' * 8)}"
    )
    reset = "with self.lock:\n    self.items = []\n    self.items = [1]"
    # A pipe puts the reset exactly there, as frayed sees no order in it.
    test = """
        box = app.Box()
        go, done = os.pipe(), os.pipe()

        def between():
            os.write(go[1], b".")
            os.read(done[0], 1)

        def reset():
            os.read(go[0], 1)
            box.reset()
            os.write(done[1], b".")

        box.between = between
        together(box.use, reset)
    """
    run(box(use, reset, STATE), repeated(test)).assert_outcomes(passed=RUNS)


# What `Box` has beside what `box` gives it
STATE = (
    "self.count = 3\nself.items = [1]\nself.d = {1: 1}\n"
    "self.style = '%s!'\nself.name = 'a.txt'\n"
)


@pytest.mark.parametrize("name", ALONE)
def test_what_is_correct_is_quiet(run: Run, name: str) -> None:
    use, reset = ALONE[name]
    extra = STATE
    if name == "a poll until the value is there":
        extra += "self.y = None"
    if name == "lazy creation":
        extra += "self.x = None"
    program = box(use, reset, extra) + dedent("""
        class Truth:
            def __bool__(self):
                raise AssertionError("frayed asked for the truth")

            def __len__(self):
                raise AssertionError("frayed asked for the length")
    """)
    # The other order as well, where the second look sees the reset.
    for together in (f"together(use, reset, pause={SHORT})", "together(reset, use)"):
        test = f"use, reset = app.make()\n{together}"
        run(program, repeated(test)).assert_outcomes(passed=RUNS)


@pytest.mark.parametrize(
    "reset",
    [
        # Nothing reads it before the threads are there.
        "self.x = None",
        "del self.x",
    ],
)
def test_a_reset_before_the_threads_is_quiet(run: Run, reset: str) -> None:
    program = box("if self.x is not None:\n    self.x.send()", reset)
    test = """
    box = app.Box()
    box.reset()
    box.x = app.Conn()
    together(box.use, box.use)
    """
    run(program, repeated(test)).assert_outcomes(passed=RUNS)


def test_a_reset_in_init_is_quiet(run: Run) -> None:
    program = box("if self.x is not None:\n    self.x.send()", "pass", "self.x = None")
    test = "use, _ = app.make()\ntogether(use, app.make)"
    run(program, repeated(test)).assert_outcomes(passed=RUNS)


def test_a_shutdown_after_a_join_is_quiet(run: Run) -> None:
    program = box(
        "while self.running:\n    if self.x is not None:\n        self.x.send()\n"
        "    break"
    )
    test = """
    box = app.Box()
    workers = [threading.Thread(target=box.use) for _ in range(2)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join()
    box.running = box.x = None
    """
    run(program, repeated(test)).assert_outcomes(passed=RUNS)


def test_a_reset_between_two_locked_steps_is_reported(run: Run) -> None:
    use = (
        "with self.lock:\n    if self.x is None:\n        return\n"
        "with self.lock:\n    self.x.send()"
    )
    program = box(use, "with self.lock:\n    self.x = None")
    result = run(program, repeated(TOGETHER))
    result.assert_outcomes(failed=RUNS)
    result.stdout.fnmatch_lines(["*frayed: split-lock check-then-use race on Box.x"])


@pytest.mark.parametrize(
    "reset",
    [
        "self.x = None",
        "self.x = None if self.running else Conn()",
        "self.x, self.y = None, None",
        "self.x = self.y = None",
        "del self.x",
        "for self.x in [None]:\n    pass",
    ],
)
def test_every_form_of_reset_of_an_attribute(run: Run, reset: str) -> None:
    program = box("if self.x is not None:\n    self.x.send()", reset)
    result = run(program, repeated(TOGETHER))
    result.assert_outcomes(failed=RUNS)


@pytest.mark.parametrize(
    "reset",
    [
        "x = None",
        "x = None if x else 1",
        "(x := None)",
        "del x",
        'x = "".join([])',
    ],
)
@pytest.mark.parametrize("kind", ["global", "nonlocal"])
def test_every_form_of_reset_of_a_variable(run: Run, kind: str, reset: str) -> None:
    run(two_variables(kind, reset), repeated(TOGETHER)).assert_outcomes(failed=RUNS)


# Writes whose value is not at hand. Reading the variable back would show what another
# thread has stored since, so what they leave is not told.
@pytest.mark.parametrize(
    "reset", ["x, y = None, None", "x = y = None", "for x in [None]:\n    pass"]
)
@pytest.mark.parametrize("kind", ["global", "nonlocal"])
def test_a_reset_whose_value_is_not_at_hand_is_missed(
    run: Run, kind: str, reset: str
) -> None:
    run(two_variables(kind, reset), repeated(TOGETHER)).assert_outcomes(passed=RUNS)


def two_variables(kind: str, reset: str) -> str:
    program = holder(kind, "if {x}:\n    sink({x}[0])", reset.replace("x", "{x}"))
    if kind == "nonlocal":
        program = program.replace('    x = "value"\n', '    x = y = "value"\n')
        program = program.replace("nonlocal x", "nonlocal x, y")
    else:
        program = program.replace("global x", "global x, y")
    return program


# Ways in which a value is only looped over, or asked what it holds, after `CHECK`. An
# empty container in its place does no harm.
LOOPS = {
    "for": "if CHECK:\n    for item in self.x:\n        sink(item)",
    "async for": (
        "async def poll():\n    if CHECK:\n        async for item in self.x:\n"
        "            sink(item)\nasyncio.run(poll())"
    ),
    "a list comprehension": "if CHECK:\n    sink([item for item in self.x])",
    "a set comprehension": "if CHECK:\n    sink({item for item in self.x})",
    "a dict comprehension": "if CHECK:\n    sink({item: 1 for item in self.x})",
    "a generator": "if CHECK:\n    sink(sum(item for item in self.x))",
    "yield from": (
        "def items():\n    if CHECK:\n        yield from self.x\nsink(*items())"
    ),
    "* in a call": "if CHECK:\n    sink(*self.x)",
    "* in a list": "if CHECK:\n    sink([0, *self.x])",
    "* in a tuple": "if CHECK:\n    sink((*self.x, 0))",
    "* in a set": "if CHECK:\n    sink({*self.x})",
    "in": "if CHECK:\n    sink(1 in self.x)",
    "not in": "if CHECK and 1 not in self.x:\n    sink(1)",
    "len": "if CHECK:\n    sink(len(self.x))",
    "one of two": (
        "if CHECK:\n    for item in self.x if self.running else ():\n        sink(item)"
    ),
    "after or": "if CHECK:\n    for item in self.d or self.x:\n        sink(item)",
    "list": "if CHECK:\n    for item in list(self.x):\n        sink(item)",
    "tuple": "if CHECK:\n    sink(tuple(self.x))",
    "set": "if CHECK:\n    sink(set(self.x))",
    "frozenset": "if CHECK:\n    sink(frozenset(self.x))",
    "sorted": "if CHECK:\n    sink(sorted(self.x, key=str))",
    "reversed": "if CHECK:\n    sink(reversed(self.x))",
    "enumerate": "if CHECK:\n    for n, item in enumerate(self.x, 1):\n        sink(n)",
    "sum": "if CHECK:\n    sink(sum(self.x))",
    "any": "if CHECK:\n    sink(any(self.x))",
    "all": "if CHECK:\n    sink(all(self.x))",
    "items": (
        "if CHECK:\n    for name, value in self.x.items():\n        sink(name, value)"
    ),
    "keys": "if CHECK:\n    sink(self.x.keys())",
    "values": "if CHECK:\n    for value in self.x.values():\n        sink(value)",
    "copy": "if CHECK:\n    sink(self.x.copy())",
    "a copy of values": "if CHECK:\n    sink(list(self.x.values()))",
    "** in a call": "if CHECK:\n    sink(dict(**self.x))",
    "** in a dict": "if CHECK:\n    sink({**self.x, 'b': 2})",
    "join": "if CHECK:\n    sink(', '.join(self.x))",
    "join of bytes": "if CHECK:\n    sink(b', '.join(self.x))",
    "a slice of a copy": "if CHECK:\n    sink(sorted(self.x)[:3])",
    "max with a default": "if CHECK:\n    sink(max(self.x.values(), default=0))",
    "next with a default": "if CHECK:\n    sink(next(iter(self.x.values()), None))",
    "max of two": "if CHECK:\n    sink(max(len(self.x), 1))",
}
# What `x` holds before the reset, where a list of numbers will not do
MAPPING = "{'a': 1, 'b': 2}"
INITIAL = {
    "async for": "Stream()",
    "join": "['a']",
    "join of bytes": "[b'a']",
    **dict.fromkeys(
        ("items", "keys", "values", "a copy of values", "** in a call"), MAPPING
    ),
    **dict.fromkeys(
        ("** in a dict", "max with a default", "next with a default"), MAPPING
    ),
}

# What fails if the container is empty, so that an empty one in its place is a reset
NEEDS = {
    "max": "sink(max(self.x))",
    "min": "sink(min(self.x))",
    "next": "sink(next(iter(self.x)))",
    "an item": "sink(self.x[0])",
    "pop": "sink(self.x.pop())",
    "max of a copy": "sink(max(list(self.x)))",
    "max of values": "sink(max(self.x.values()))",
    "max of items by a key": "sink(max(self.x.items(), key=str))",
    "min of sorted keys": "sink(min(sorted(self.x.keys())))",
    "min of a generator": "sink(min(item for item in self.x))",
    "max of *": "sink(max(*self.x))",
    "max of one of two": "sink(max(list(self.x) if self.running else [0]))",
    "max after or": "sink(max(self.d.values() or list(self.x)))",
    "the first of a sorted copy": "sink(sorted(self.x)[0])",
    "the last of values": "sink(list(self.x.values())[-1])",
    "the first of a join": "sink(''.join(self.x)[0])",
    "next of values": "sink(next(iter(self.x.values())))",
    "next of a reversed one": "sink(next(reversed(self.x)))",
    "pop of a copy": "sink(self.x.copy().pop())",
    "unpacked": "first, second = list(self.x)\nsink(first, second)",
    "a random choice": "sink(random.choice(list(self.x)))",
    "an average": "sink(sum(self.x) / len(self.x))",
    "a remainder by a length": "sink(7 % len(self.x))",
}
NEEDS_INITIAL = {
    "the first of a join": "['a', 'b']",
    **dict.fromkeys(("max of values", "max of items by a key"), MAPPING),
    **dict.fromkeys(("the last of values", "next of values"), MAPPING),
}


def looping(form: str, check: str, reset: str) -> str:
    value = INITIAL.get(form, "[1]")
    use = LOOPS[form].replace("CHECK", check)
    program = box(use, reset, f"self.x = {value}") + dedent("""
        class Stream:
            def __aiter__(self):
                return nothing()

        async def nothing():
            for item in ():
                yield item
    """)
    return "import asyncio" + program


@pytest.mark.parametrize(
    "reset", ["self.x = []", "self.x = {}", "self.x = 0", "self.x = False"]
)
@pytest.mark.parametrize("form", LOOPS)
def test_an_empty_value_is_no_reset_for_a_loop(run: Run, form: str, reset: str) -> None:
    run(looping(form, "self.x", reset), repeated(TOGETHER)).assert_outcomes(passed=RUNS)


@pytest.mark.parametrize("reset", ["self.x = None", "del self.x"])
@pytest.mark.parametrize("form", LOOPS)
def test_what_can_not_be_looped_over_is_a_reset(
    run: Run, form: str, reset: str
) -> None:
    result = run(looping(form, "self.x", reset), repeated(TOGETHER))
    result.assert_outcomes(failed=RUNS)
    result.stdout.fnmatch_lines(["*frayed: check-then-use race on Box.x"])


@pytest.mark.parametrize("name", NEEDS)
def test_an_empty_container_is_a_reset_for_what_needs_something(
    run: Run, name: str
) -> None:
    use = "if self.x:\n" + indent(NEEDS[name], " " * 4)
    value = NEEDS_INITIAL.get(name, "[1, 2]")
    empty = "{}" if value == MAPPING else "[]"
    program = "import random" + box(use, f"self.x = {empty}", f"self.x = {value}")
    result = run(program, repeated(TOGETHER))
    result.assert_outcomes(failed=RUNS)
    result.stdout.fnmatch_lines(["*frayed: check-then-use race on Box.x"])


@pytest.mark.parametrize(
    ("reset", "passes"),
    [("self.x = None", 0), ("del self.x", 0), ("self.x = []", RUNS)],
)
def test_a_loop_after_a_check_for_none(run: Run, reset: str, passes: int) -> None:
    program = looping("for", "self.x is not None", reset)
    run(program, repeated(TOGETHER)).assert_outcomes(
        passed=passes, failed=RUNS - passes
    )


def test_another_read_next_to_a_loop_is_still_reported(run: Run) -> None:
    use = "if self.x:\n    for item in self.x:\n        pass\n    sink(self.x[0])"
    program = box(use, "self.x = []", "self.x = [1]")
    result = run(program, repeated(TOGETHER))
    result.assert_outcomes(failed=RUNS)
    result.stdout.fnmatch_lines(["*and then reads it again:", "*", "*sink(self.x*"])


@pytest.mark.parametrize("kind", ["global", "nonlocal"])
@pytest.mark.parametrize(("reset", "passes"), [("{x} = []", RUNS), ("{x} = None", 0)])
def test_a_loop_over_a_variable(run: Run, kind: str, reset: str, passes: int) -> None:
    program = holder(kind, "if {x}:\n    for item in {x}:\n        sink(item)", reset)
    run(program, repeated(TOGETHER)).assert_outcomes(
        passed=passes, failed=RUNS - passes
    )


# Other values that are false, and ones that only the program could ask
@pytest.mark.parametrize(
    "value",
    ["0", "0.0", "0j", "b''", "()", "[]", "{}", "set()", "frozenset()", "range(0)"],
)
def test_a_value_that_is_plainly_false_is_a_reset(run: Run, value: str) -> None:
    program = box(
        "if self.x:\n    sink(self.x[0])", f"self.x = {value}", "self.x = [1]"
    )
    run(program, repeated(TOGETHER)).assert_outcomes(failed=RUNS)


DIVISIONS = {
    "by": "sink(7 / self.x)",
    "whole": "sink(7 // self.x)",
    "remainder": "sink(7 % self.x)",
    "both": "sink(divmod(7, self.x))",
    "augmented": "self.y = 7\nself.y /= self.x",
}


@pytest.mark.parametrize("name", DIVISIONS)
def test_a_zero_is_a_reset_for_a_division(run: Run, name: str) -> None:
    use = "if self.x:\n" + indent(DIVISIONS[name], " " * 4)
    program = box(use, "self.x = 0", "self.x = 1")
    run(program, repeated(TOGETHER)).assert_outcomes(failed=RUNS)


@pytest.mark.parametrize("value", ["0", "False", "''", "[]"])
@pytest.mark.parametrize(
    "use",
    [
        "sink(self.x)",
        "return self.x",
        "self.done.write(self.x)",
        # Not a division: something is put into a text
        "sink('%r' % self.x)",
        "sink(b'%a' % self.x)",
        "sink(f'{self.y}: %r' % self.x)",
    ],
)
def test_a_false_value_is_no_reset_for_what_needs_no_item(
    run: Run, use: str, value: str
) -> None:
    program = box(f"if self.x:\n    {use}", f"self.x = {value}", "self.x = [1]")
    program = program.replace("self.done = threading.Event()", "self.done = Sink()")
    program += "\nclass Sink:\n    def write(self, value):\n        pass\n"
    run(program, repeated(TOGETHER)).assert_outcomes(passed=RUNS)


@pytest.mark.parametrize(
    "value", ["1", "' '", "[0]", "Truth()", "Sized()", "Empty()", "Zero(0)"]
)
def test_a_value_that_may_be_true_is_no_reset(run: Run, value: str) -> None:
    use = "if self.x:\n    sink(self.x[0])"
    program = box(use, f"self.x = {value}", "self.x = [1]") + dedent("""
        asked = []

        class Truth:
            def __bool__(self):
                asked.append("bool")
                return False

        class Sized:
            def __len__(self):
                asked.append("len")
                return 0

        # Subclasses of builtins: their truth is not asked either.
        class Empty(list):
            pass

        class Zero(int):
            def __bool__(self):
                asked.append("bool")
                return False
    """)
    test = f"{TOGETHER}\n"
    test += "assert app.asked == []"
    run(program, repeated(test)).assert_outcomes(passed=RUNS)


def test_a_cached_property_that_is_deleted_is_computed_again(run: Run) -> None:
    program = """
    import functools

    class Box:
        @functools.cached_property
        def x(self):
            return "value"

        def use(self):
            if self.x:
                return self.x

        def reset(self):
            del self.x

    def make():
        box = Box()
        box.x
        return box.use, box.reset
    """
    run(program, repeated(TOGETHER)).assert_outcomes(passed=RUNS)


@pytest.mark.parametrize(
    ("default", "passes"), [("None", 0), ("'value'", RUNS), ("Box", RUNS)]
)
def test_a_deletion_shows_what_the_class_has(
    run: Run, default: str, passes: int
) -> None:
    program = f"""
    class Box:
        pass

    class Holder:
        x = {default}

        def __init__(self):
            self.x = "own"

        def use(self):
            if self.x is not None:
                return self.x

        def reset(self):
            del self.x

    def make():
        holder = Holder()
        return holder.use, holder.reset
    """
    run(program, repeated(TOGETHER)).assert_outcomes(
        passed=passes, failed=RUNS - passes
    )


def test_a_deletion_that_getattr_makes_up_for_is_quiet(run: Run) -> None:
    program = """
    class Box:
        def __init__(self):
            self.x = "own"

        def __getattr__(self, name):
            return "made"

        def use(self):
            if self.x:
                return self.x

        def reset(self):
            del self.x

    def make():
        box = Box()
        return box.use, box.reset
    """
    run(program, repeated(TOGETHER)).assert_outcomes(passed=RUNS)


def test_the_truth_of_a_value_is_told_without_code_of_the_program() -> None:
    class Asked(type):
        def __eq__(cls, other: object) -> bool:
            raise AssertionError("frayed compared a class")

        def __hash__(cls) -> int:
            raise AssertionError("frayed hashed a class")

    class Own(metaclass=Asked):
        def __bool__(self) -> bool:
            raise AssertionError("frayed asked for the truth")

        def __len__(self) -> int:
            raise AssertionError("frayed asked for the length")

    class Empty(list[int]):
        def __len__(self) -> int:
            raise AssertionError("frayed asked for the length")

    assert runtime._effect_of(None) is Effect.NONE
    for number in [False, 0, 0.0, 0j]:
        assert runtime._effect_of(number) is Effect.FALSE, number
    empty: list[object] = ["", b"", bytearray(), (), [], {}]
    for container in [*empty, set(), frozenset(), range(0), deque()]:
        assert runtime._effect_of(container) is Effect.EMPTY, container
    # An empty one of a subclass of a builtin, or of another class, is left alone.
    others: list[object] = [Own(), Empty(), OrderedDict(), True, 1, "0", [0], object()]
    for value in others:
        assert runtime._effect_of(value) is Effect.SET, type(value)


def test_a_flag_with_the_name_of_a_method_leaves_the_method_a_write(run: Run) -> None:
    program = box(
        "if self.clear:\n    self.items.clear()",
        "if 1 in self.items:\n    self.items[1]",
        "self.clear = True\nself.items = {1: 1}",
    )
    test = f"use, reset = app.make()\ntogether(reset, use, pause={PAUSE})"
    result = run(program, repeated(test))
    result.assert_outcomes(failed=RUNS)
    result.stdout.fnmatch_lines(["*frayed: check-then-use race on dict*"])


# A use and a reset that breaks it
BROKEN = {
    "a copy of an item": (
        "if 1 in self.d:\n    value = self.d[1]\n    if value is None:\n        return",
        "self.d.pop(1, None)",
    ),
    "after a suppress": (
        "if self.x:\n    with suppress(AttributeError):\n        sink(1)\n"
        "    self.x.send()",
        "self.x = None",
    ),
    "pop with an index": ("if self.items:\n    self.items.pop(0)", "self.items = []"),
    "first and rest": (
        "if self.items:\n    first, *rest = self.items",
        "self.items = []",
    ),
    "a use after a comparison": (
        "with self.lock:\n    if self.count is None:\n        return\n"
        "    if self.count < 1:\n        return\nstr(self.count)",
        "with self.lock:\n    self.count = None",
    ),
    # The list stands there empty, but it had an item when the check saw it.
    "a list that is emptied in place, then replaced": (
        "if self.items:\n    sink(self.items[0])",
        "self.items.pop()\nself.items = []",
    ),
    "a zero that is set to None": (
        "if self.count is not None:\n    sink(self.count + 1)",
        "self.count = None",
    ),
    "a divisor that is set to None": (
        "if self.count:\n    sink(1 / self.count)",
        "self.count = None",
    ),
    "a division by a sum": (
        "if self.items:\n    sink(1 / sum(self.items))",
        "self.items = []",
    ),
    "a check by the length": (
        "if len(self.items):\n    sink(self.items[0])",
        "self.items = []",
    ),
}


@pytest.mark.parametrize("name", BROKEN)
def test_what_a_reset_breaks_is_reported(run: Run, name: str) -> None:
    use, reset = BROKEN[name]
    extra = STATE
    if name == "a zero that is set to None":
        extra += "self.count = 0\n"
    result = run(box(use, reset, extra), repeated(TOGETHER))
    result.assert_outcomes(failed=RUNS)
    result.stdout.fnmatch_lines(["*frayed: check-then-use race on *"])


# Made on first use and found by others without a lock, which sets the start values that
# nobody but its maker sees
PUBLISHED = """
    import threading

    lock = threading.Lock()
    service = None

    class Conn:
        def send(self):
            pass

    class Service:
        def __init__(self):
            self.reset()  # which can be called again later
            self.conn = Conn()
            self.items = [1]

        def reset(self):
            self.conn = None
            self.items = []

    def use():
        global service
        if service is None:
            with lock:
                if service is None:
                    service = Service()
        if service.conn is not None:
            service.conn.send()
        if service.items:
            service.items[0]
"""


def test_a_start_value_is_no_reset_for_who_finds_the_object_later(run: Run) -> None:
    test = f"app.service = None\ntogether(app.use, app.use, pause={PAUSE})"
    run(PUBLISHED, repeated(test)).assert_outcomes(passed=RUNS)


def test_the_lost_update_is_named_where_the_same_lines_undo_a_check(run: Run) -> None:
    use = "if self.count is not None:\n    self.count = self.count - 1"
    program = box(use, "self.count = None", STATE)
    result = run(program, repeated(TOGETHER))
    result.assert_outcomes(failed=RUNS)
    result.stdout.fnmatch_lines(["*frayed: read-modify-write race on Box.count"])
    result.stdout.no_fnmatch_line("*check-then-use*")


def test_a_thread_that_ended_before_the_first_look_is_not_missed(run: Run) -> None:
    app = """
        class Box:
            def __init__(self):
                self.x = "value"

            def use(self):
                if self.x is not None:
                    print(self.x)

            def reset(self):
                self.x = None
                self.x = "new"
    """
    test = """
        import _thread

        def test_reset():
            box = app.Box()
            other = threading.Thread(target=box.reset)
            other.start()
            while _thread._count():  # gone, and nothing says that it was joined
                time.sleep(0.001)
            box.use()
            other.join()
    """
    result = run(app, test)
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(["*frayed: check-then-use race on Box.x*"])


def test_a_pool_of_a_fixture_can_undo_a_look(run: Run) -> None:
    # Its worker is older than the test and does nothing in it before the look: only
    # the task that it is handed says that it has a part.
    app = """
        class Box:
            def __init__(self):
                self.x = "value"

            def use(self, meanwhile):
                if self.x is not None:
                    meanwhile()
                    print(self.x)

            def reset(self):
                self.x = None
                self.x = "new"
    """
    test = """
        from concurrent.futures import ThreadPoolExecutor

        @pytest.fixture(scope="module")
        def busy():
            gate, release = os.pipe()
            started, begun = os.pipe()
            with ThreadPoolExecutor(1) as pool:
                pool.submit(lambda: (os.write(begun, b"."), os.read(gate, 1)))
                os.read(started, 1)
                yield pool, release
                os.write(release, b".")  # in case no test did

        def test_start(busy):
            pass

        def test_reset(busy):
            pool, release = busy
            box = app.Box()
            done, told = os.pipe()

            def reset():
                box.reset()
                os.write(told, b".")

            def meanwhile():
                os.write(release, b".")
                os.read(done, 1)

            task = pool.submit(reset)
            box.use(meanwhile)
            task.result()
    """
    result = run(app, test)
    result.assert_outcomes(passed=1, failed=1)
    result.stdout.fnmatch_lines(["*frayed: check-then-use race on Box.x*"])


def test_the_only_other_thread_can_end_before_the_use(run: Run) -> None:
    app = """
        import _thread, threading, time

        class Box:
            def __init__(self):
                self.x = "value"
                self.checked = threading.Event()

            def use(self):
                if self.x:
                    self.checked.set()
                    while _thread._count():  # until the other thread has ended
                        time.sleep(0.001)
                    print(self.x)

            def reset(self):
                self.checked.wait()
                self.x = None
    """
    test = """
        def test_reset():
            box = app.Box()
            box.use()  # with no other thread yet
            box.checked.clear()
            other = threading.Thread(target=box.reset)
            other.start()
            box.use()
            other.join()
    """
    result = run(app, test)
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(["*frayed: check-then-use race on Box.x*"])


# Objects without weak references, many more than are kept alive for a test
SLOTS = """
    class Slot:
        __slots__ = ("x",)
        freed = 0

        def __init__(self):
            self.x = 1

        def __del__(self):
            Slot.freed += 1

        def use(self):
            if self.x:
                return self.x + 1

    table = {}

    def add():
        table["n"] = table.get("n", 0) + 1
"""


def test_a_look_keeps_no_object_alive_without_other_threads(run: Run) -> None:
    test = """
        def test_freed():
            for _ in range(3):
                app.Slot().use()
            assert app.Slot.freed == 3
    """
    run(SLOTS, test).assert_outcomes(passed=1)


def test_objects_that_are_only_looked_at_leave_room_for_others(run: Run) -> None:
    # With another thread around, as there is in every worker of pytest-xdist
    test = """
        def test_race():
            stop = threading.Event()
            waiting = threading.Thread(target=stop.wait)
            waiting.start()
            for _ in range(2000):
                app.Slot().use()
            stop.set()
            waiting.join()
            together(app.add, app.add)
    """
    result = run(SLOTS, test, incomplete=True)
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(["*frayed: read-modify-write race on dict*"])


def test_objects_that_are_looked_at_while_in_use_leave_room_too(run: Run) -> None:
    test = """
        def test_race():
            stop = threading.Event()
            waiting = threading.Thread(target=stop.wait)
            waiting.start()
            slots = [app.Slot() for _ in range(1000)]
            for slot in slots:
                slot.use()
            del slot
            slots.clear()  # all dropped at once
            slots = [app.Slot() for _ in range(100)]  # what is kept next finds that
            for slot in slots:
                slot.use()
            stop.set()
            waiting.join()
            together(app.add, app.add)
    """
    result = run(SLOTS, test, incomplete=True)
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(["*frayed: read-modify-write race on dict*"])


def test_a_use_in_a_test_leaves_what_was_found(run: Run) -> None:
    use = "if self.x:\n    if self.x.open:\n        self.x.send()"
    result = run(box(use), repeated(TOGETHER))
    result.assert_outcomes(failed=RUNS)
    result.stdout.fnmatch_lines(["      self.x.send()"])  # reported for itself


# Two threads that create a value without a lock. A look that a test can skip is no
# check by itself, and it settles only what was found of the same object.
@pytest.mark.parametrize(
    ("body", "passes"),
    [
        ("if self.running or self.y is None:\n    self.y = Conn()", RUNS),
        (
            "other = Box()\nother.y = None\nif self.y is None:\n"
            "    if self.running or other.y is None:\n        self.y = Conn()",
            0,
        ),
        # Double-checked locking: only the second look is under the lock.
        (
            "if self.y is None and self.lock.acquire() and (\n"
            "    self.finished or self.y is None\n):\n"
            "    self.y = Conn()\n    self.lock.release()",
            RUNS,
        ),
        (
            "if self.y is None:\n    with self.lock:\n"
            "        if self.finished or self.running or self.y is None:\n"
            "            self.y = Conn()",
            RUNS,
        ),
        # What an operand only gets from a local variable is no look of its own.
        (
            "conn = self.y\nif self.y is None:\n"
            "    if self.running or conn is None:\n        self.y = Conn()",
            0,
        ),
    ],
    ids=[
        "skipped",
        "another object",
        "in one test",
        "in the third operand",
        "carried by a local",
    ],
)
def test_what_a_look_that_can_be_skipped_counts_for(
    run: Run, body: str, passes: int
) -> None:
    program = box(body, extra="self.y = None\nself.running = False")
    # Both run the same lines, so that the two have made the same check.
    test = f"use, _ = app.make()\ntogether(use, use, pause={PAUSE})"
    result = run(program, repeated(test))
    result.assert_outcomes(passed=passes, failed=RUNS - passes)

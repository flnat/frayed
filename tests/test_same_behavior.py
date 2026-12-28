"""Rewritten code does what the original does."""

import ast
import contextlib
from collections.abc import Iterator
from typing import Any

import pytest

from frayed import runtime
from frayed.rewrite.transform import rewrite

PRELUDE = """
import dataclasses, enum
log = []
def show(value):
    log.append(value)
    return value
class Box:
    def __init__(self, n=0):
        self.n = n
    def __repr__(self):
        return f"Box({self.n})"
"""

PROGRAMS = {
    "order of an update": """
        b = Box(1)
        def f(): show("owner"); return b
        def g(): show("value"); b.n = 10; return 5
        f().n += g()
        show(b.n)
    """,
    "order of an assignment": """
        b = Box()
        def f(): show("owner"); return b
        def g(): show("value"); return 5
        f().n = g()
        a = f().n = b.n
        show((a, b))
    """,
    "private names": """
        class Account:
            __slots__ = ("__total", "_Account__other")
            def __init__(self): self.__total = 1
            def add(self): self.__total += 1; return self.__total
            class _Inner:
                def set(self): self.__x = 1; self.__x += 1; return vars(self)
        class __Odd:
            def set(self): self.__x = 1; self.__y__ = 2; return vars(self)
        class __:
            def set(self): self.__x = 1; return vars(self)
        a = Account()
        show((a.add(), a.add(), a._Account__total))
        show((Account._Inner().set(), __Odd().set(), globals()["__"]().set()))
    """,
    "properties": """
        class P:
            def __init__(self): self.v = 1
            @property
            def n(self): show("get"); return self.v
            @n.setter
            def n(self, value): show("set"); self.v = value
            @n.deleter
            def n(self): show("delete")
        p = P()
        p.n += 1
        p.n = p.n * 2
        del p.n
        show(p.v)
    """,
    "exception on the right": """
        b = Box(1)
        def f(): b.n += 1 / 0
        f()
    """,
    "missing attribute": """
        class Empty: __slots__ = ()
        def f(): Empty().n += 1
        f()
    """,
    "in-place operators": """
        b = Box([1]); same = b.n
        b.n += [2]; b.n *= 2
        show((b.n, same is b.n))
        b.n = 7; b.n //= 2; b.n **= 2; b.n <<= 1; b.n |= 1
        show(b.n)
        b.n += "x"
    """,
    "every kind of target": """
        a, b = Box(), Box()
        a.n, (b.n, *a.rest), c = 1, (2, 3, 4), 5
        show((a, b, a.rest, c))
        for a.n in range(3): show(a.n)
        [0 for b.n in range(4)]
        import contextlib
        with contextlib.nullcontext(9) as a.n: show(a.n)
        a.n, b.n = b.n, a.n
        show((a, b))
        a, a.n = Box(), 6
        show(a)
        del b.n
        show(hasattr(b, "n"))
        b.n: int = 3
        show(b.n)
        b.other: int
        show(hasattr(b, "other"))
    """,
    "class bodies": """
        class Base: total = 0
        class Child(Base):
            Base.total += 1
            names = 1
        show((Base.total, [n for n in vars(Child) if not n.startswith("__")]))
        class Color(enum.Enum):
            RED = 1
            def __init__(self, value): self.extra = value; self.extra += 1
        show((list(Color), Color.RED.extra))
        @dataclasses.dataclass(frozen=True)
        class Frozen: n: int = 0
        def f(): Frozen().n += 1
        f()
    """,
    "generators": """
        b = Box()
        def f():
            b.n += yield b.n
            b.n = b.n + (yield "second")
            return b.n
        g = f()
        show(next(g)); show(g.send(5)); b.n = 100
        try: g.send(1)
        except StopIteration as stop: show(stop.value)
    """,
    "super": """
        class A:
            n = 1
        class B(A):
            n = 2
            def f(self):
                self.n = super().n + 1
                self.n = self.n + super().n
                return self.n
        show(B().f())
    """,
    "order of item access": """
        d = {}
        def at(name, value): show(name); return value
        at("d", d)[at("k", 1)] = at("v", 2)
        at("d", d)[at("k", 1)] += at("v", 3)
        at("d", d)[at("k", 5)], x = at("v", (1, 2))
        def f(d, k):
            if at("k", k) in at("d", d): return at("d", d)[at("k", k)]
            at("d", d)[at("k", k)] = 9
        f(d, 1); f(d, 2)
        show(at("d", d).pop(at("k", 1), at("default", 0)))
        del at("d", d)[at("k", 2)]
        show(d)
    """,
    "every kind of item": """
        l = [1, 2, 3, 4]
        l[0] += 1; l[1:3] = [7]; l[-1:] += [8]; del l[0]; l.pop(); l.clear()
        l[:] = "abc"
        show(l)
        class Grid:
            def __getitem__(self, k): show(("get", k)); return 1
            def __setitem__(self, k, v): show(("set", k, v))
            def __delitem__(self, k): show(("del", k))
            def __contains__(self, k): return "yes"
        g = Grid()
        g[1, 2] += 1; g[1:2, ...] = 3; g[*l] = 4; del g[0], g[1:]
        if 1 in g: g[1] = g[1]
        if 1 not in g: show("never")
        for g[7] in range(2): pass
        d = {}
        d["n"]: int = 3
        d["m"]: int
        show(d)
        import contextlib
        with contextlib.nullcontext(9) as d["w"]: show(d)
        d |= {1: 2}
        show(d)
    """,
    "dict methods": """
        import collections
        for d in ({}, collections.OrderedDict(), collections.Counter()):
            d.update({"a": 1}, b=2); d.update([("c", 3)]); d.update()
            show((d.setdefault("d", 4), d.setdefault("a", 5)))
            show((d.pop("a"), d.pop("z", 6)))
            show((d.get("b"), d.get("z"), d.popitem(), d))
            if "b" in d: del d["b"]
            show((d.clear(), d))
        o = collections.OrderedDict(a=1)
        show((o.setdefault(key="b", default=2), o.pop(key="a"), o))
        dd = collections.defaultdict(list)
        dd["x"].append(1); dd["y"] += [2]
        show(dd)
        update = dd.update; update(z=1); show(dd)
    """,
    "checks": """
        d = {1: None, 2: "x"}
        def f(d, k, flag):
            if flag and k not in d: d[k] = 0
            if not (k in d) or d[k] is None: d[k] = 1
            v = d.get(k)
            if (w := d.get(k, 5)) and v: d[k] = w * 2
            try: return d[k + 1]
            except (KeyError, IndexError) as error: d[k] = repr(error)
            return d[k] if k in d else None
        show([f(d, k, flag) for k in (0, 1, 2, 9) for flag in (0, 1)])
        show(d)
        show([k for k in d if k in d and d[k]])
    """,
    "missing key": """
        def f(d, k):
            if k not in d: show("missing")
            d[k] += 1
        f({}, "k")
    """,
    "unhashable key": """
        def f(d, k):
            if k not in d: d[k] = 1
        f({}, [])
    """,
    "keys that raise": """
        class Bad:
            def __hash__(self): show("hash"); return 1
            def __eq__(self, other): show("eq"); raise ValueError("no")
        def f(d, k):
            if k not in d: d[k] = 1
        d = {}
        f(d, Bad()); f(d, Bad())
    """,
    "proxies": """
        class Proxy:
            @property
            def __class__(self): show("class"); raise RuntimeError("unbound")
            def pop(self): return 1
            def __getitem__(self, k): return 2
            def __setitem__(self, k, v): show((k, v))
        p = Proxy()
        show(p.pop()); p[1] += 1
    """,
    "overridden methods": """
        class Loud(dict):
            def __setitem__(self, k, v): show(("set", k)); super().__setitem__(k, v)
            def pop(self, k): show(("pop", k)); return super().pop(k)
            def __missing__(self, k): self[k] = 0; return 0
        d = Loud()
        d["a"] += 1; show(d.pop("a")); show(d)
    """,
    "locals": """
        def f(b):
            v = b.n
            b.n = v + 1
            return locals()
        show(sorted(f(Box())))
    """,
}


def outcome(source: str, rewritten: bool) -> tuple[list[str], str]:
    tree = ast.parse(PRELUDE + "\n" + source)
    names: dict[str, Any] = {"__name__": "program"}
    if rewritten:
        rewrite(tree, "program.py")
        names.update(runtime.HELPERS)
    error = ""
    try:
        exec(compile(tree, "program.py", "exec"), names)
    except Exception as raised:
        error = f"{type(raised).__name__}: {raised}"
    return [repr(value) for value in names["log"]], error


@pytest.fixture(params=["idle", "active"])
def core(request: pytest.FixtureRequest) -> Iterator[None]:
    from frayed.core import create_core

    if request.param == "active":
        runtime.activate(create_core())
    yield
    assert not runtime.faults()
    runtime.deactivate()


@pytest.mark.parametrize("source", PROGRAMS.values(), ids=PROGRAMS.keys())
def test_program_behaves_the_same(source: str, core: None) -> None:
    from textwrap import dedent

    expected = outcome(dedent(source), rewritten=False)
    assert expected[0] or expected[1]
    assert outcome(dedent(source), rewritten=True) == expected


def test_rewritten_lock_types_pass_for_the_originals() -> None:
    import _thread
    import copy

    from frayed.sync.locks import Lock, RLock

    for tracked, original in ((Lock, _thread.LockType), (RLock, _thread.RLock)):
        lock = tracked()
        assert isinstance(lock, tracked) and isinstance(original(), tracked)
        assert not isinstance(object(), tracked)
        assert lock.acquire() is True and lock.locked()
        lock.release()
        assert not lock.locked()
        with pytest.raises(TypeError, match="cannot pickle"):
            copy.deepcopy(lock)
        with pytest.raises(RuntimeError) as ours:
            lock.release()
        with pytest.raises(RuntimeError) as theirs:
            original().release()
        assert str(ours.value) == str(theirs.value)
    plain = Lock()
    with plain:
        assert plain.acquire(blocking=False) is False
        assert plain.acquire(timeout=0.01) is False
    with contextlib.suppress(ValueError):
        plain.acquire(False, 1)
        pytest.fail("an invalid timeout was accepted")

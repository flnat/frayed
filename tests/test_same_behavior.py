"""Rewritten code does what the original does."""

import ast
import contextlib
import signal
import sys
import threading
from collections.abc import Callable, Iterator
from textwrap import dedent
from types import ModuleType
from typing import Any, cast

import pytest

from frayed import runtime
from frayed.core.events import Core, Effect
from frayed.rewrite.transform import compile_rewritten, rewrite
from tests.conftest import TimedOut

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
    "a key called self": """
        d = {}
        d.update(self=1, name=2, site=3)
        show(d)
    """,
    "a function in an except block": """
        try:
            raise ValueError("no")
        except ValueError as error:
            def f(): return str(error)
            show(f())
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
    "a proxy that is written to": """
        class Proxy:
            @property
            def __class__(self): show("class"); raise TimeoutError("unbound")
        p = Proxy()
        p.n = None
        show(p.n)
    """,
    # As the `cached_property` of a library that is compiled
    "a property that no Python function gives": """
        import functools
        def give(*args): show("given"); raise TimeoutError("unbound")
        class Given:
            __get__ = functools.partial(give)
        class A:
            n = Given()
        a = A()
        a.n = None
        show(a.n)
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
    "global variables": """
        count, cache = 0, None
        def update():
            global count, cache
            count += 1
            count = count + 1
            v = count; count = v * 2
            if cache is None: cache = []
            cache = cache or [1]
            if not cache: cache = [2]
            return count, cache
        show(update()); show(update())
        show((count, cache))
    """,
    "nonlocal variables": """
        def outer(start):
            count, seen = start, None
            def hit(step=1):
                nonlocal count, seen
                count += step
                count = count + step
                v = count; count = v + 1
                if seen is None: seen = count
                return count
            def read(): return count, seen
            show((hit(), hit(2), read()))
            return count
        show(outer(1)); show(outer(10))
    """,
    "every way to bind a variable": """
        import contextlib
        def f():
            global a, b, c, d, e, g, h, i, j, k, m, n, o, w, T, os, join, Nested, inner
            a = b = 1
            (c, [d, *e]) = 1, [2, 3, 4]
            for g in range(2): show(g)
            with contextlib.nullcontext(5) as h: show(h)
            with contextlib.nullcontext((1, 2)) as (i, j): show((i, j))
            try: raise ValueError("boom")
            except ValueError as k: show(k)
            show("k" in globals())
            match {"x": 1, "y": 2}:
                case {"x": m, **n}: show((m, n))
            match [1, 2, 3]:
                case [o, *w] if o: show((o, w))
            class Nested: pass
            def inner(): return 1
            type T = int
            import os
            from os.path import join
            show((a, b, c, d, e, h, i, j, Nested.__name__, inner(), T.__value__))
            show((os.sep, join("x", "y")))
            del a, (b, [c])
            show(sorted(name for name in ("a", "b", "c", "d") if name in globals()))
        f()
    """,
    "errors from variables": """
        def attempt(function):
            try: function()
            except (NameError, ZeroDivisionError) as error:
                show((type(error).__name__, str(error)))
        def check():
            global nothing
            if nothing is None: nothing = 1
        def augment():
            global nothing
            nothing += 1
        def remove():
            global nothing
            del nothing
        def divide():
            global kept
            kept = 1
            kept += 1 / 0
        for function in (check, augment, remove, divide):
            attempt(function)
        show(kept)
        def outer():
            def set():
                nonlocal x
                x = 1
            def update():
                nonlocal x
                x += 1
            def drop():
                nonlocal x
                del x
            def early():
                if x is None: show("never")
            def augment():
                nonlocal x
                x += 1
            attempt(early); attempt(update); attempt(drop)
            set(); update(); show(x); drop(); attempt(drop); attempt(augment)
            x = 0
        outer()
        def unbound():
            def set():
                nonlocal x
                x = 1
            if x is None: x = 2
            x = 3
        attempt(unbound)
    """,
    "a failure half way through": """
        def f():
            global first, second
            first, [][0] = 1, 2
        def g():
            global first, second
            del first, second
        for function in (f, g):
            try: function()
            except (IndexError, NameError) as error: show(str(error))
        show("first" in globals())
    """,
    "walrus": """
        def f():
            global total
            total = 0
            show([(total := total + n) for n in range(4)])
            show(total)
            if (total := total * 2) > 1: show(total)
            show(((lambda: (total := 99))(), total))
            def h():
                seen = 0
                def i():
                    nonlocal seen
                    show((seen := seen + 1, [seen for _ in range(2)]))
                    show(list((seen := seen + n) for n in range(3)))
                i(); show(seen)
            h()
        f()
    """,
    "class bodies with variables": """
        def f():
            x, y = 1, 2
            def g():
                nonlocal x, y
                x += 1
                class C:
                    z = x
                    pass
                class D:
                    x = 10
                    show(x)
                class E:
                    nonlocal y
                    y += 5
                    v = y
                    u = [y for _ in range(2)]
                show((C.z, D.x, E.v, E.u, y, "y" in vars(E)))
            g()
            show((x, y))
        f()
    """,
    "parameters and variables of the same name": """
        def f(v):
            def change():
                nonlocal v
                v += 1
            def other(v):
                v += 100
                return v
            def shadow():
                v = 5
                def deeper():
                    nonlocal v
                    v += 1
                deeper()
                return v
            change(); show((other(v), shadow(), v))
        f(1)
    """,
    "private variables": """
        class C:
            def go(self):
                global __count
                __count = 0
                __count += 1
                def inner():
                    __v = 1
                    def deeper():
                        nonlocal __v
                        __v += 1
                        return __v
                    return deeper()
                return __count, inner()
        show(C().go())
        show(sorted(name for name in globals() if "count" in name))
    """,
    "closures": """
        def f():
            a = 0
            def g():
                nonlocal a
                a += 1
                b = 2
                return sorted(locals())
            show(g()); show(sorted(locals()))
            show((g.__closure__[0].cell_contents, g.__code__.co_freevars))
        f()
    """,
    "generators and coroutines": """
        import asyncio
        def f():
            total = 0
            def gen():
                nonlocal total
                for total in range(3): yield total
                total = yield "more"
                yield total
            g = gen()
            show([next(g) for _ in range(4)]); show(g.send(7)); show(total)
            class Manager:
                async def __aenter__(self): return 8
                async def __aexit__(self, *error): return None
            async def numbers():
                yield 9
            async def run():
                nonlocal total
                async with Manager() as total: show(total)
                async for total in numbers(): show(total)
                total += await asyncio.sleep(0, 1)
            asyncio.run(run()); show(total)
        f()
    """,
    "variables at module level": """
        global x
        x = 1
        x += 1
        if x: x = x + 1
        [(y := n) for n in range(2)]
        show((x, y))
        del x
        show("x" in globals())
    """,
    "order of an update of a variable": """
        def f():
            global n
            n = 1
            def g():
                global n
                show(("g", n)); n = 10; return 5
            n += g()
            show(n)
            d = {}
            def at(value): show(value); return value
            x = d[at("k")] = at("v")
            show((x, d))
        f()
    """,
    "a later look that a test can skip": """
        def f(box, force):
            out = []
            while box.n and (force or box.n > 1):
                if box.n and (show(force) or box.n > 2):
                    out.append(box.n if force or box.n > 3 else -box.n)
                box.n -= 1
            return out, box.n
        show(f(Box(4), False)); show(f(Box(4), True))
    """,
    "a builtin read as a global": """
        def f(set_it):
            global len
            if set_it: len = None
            if len is None: del len
            return len("ab")
        show(f(False)); show(f(True))
    """,
}


class Recorder:
    """Stands in for a core, and notes what happens to variables."""

    def __init__(self) -> None:
        self.events: list[tuple[str, object]] = []
        self.owners: list[object] = []

    def register(self, sequences: object) -> None:
        pass

    def leaves_out(self, site: int) -> bool:
        return False

    def on_read(self, owner: object, key: str, site: int) -> None:
        self.events.append(("read", key))
        self.owners.append(owner)

    def on_write(self, owner: object, key: str, site: int, effect: Effect) -> None:
        if isinstance(key, str):
            self.events.append((effect.value, key))
            self.owners.append(owner)


def events(source: str) -> Recorder:
    recorder = Recorder()
    runtime.activate(cast(Core, recorder))
    try:
        outcome(dedent(source), rewritten=True)
        assert not runtime.faults()
    finally:
        runtime.deactivate()
    return recorder


def outcome(source: str, rewritten: bool) -> tuple[list[str], str]:
    tree = ast.parse(PRELUDE + "\n" + source)
    names: dict[str, Any] = {"__name__": "program"}
    if rewritten:
        rewrite(tree, "program.py")
        code = compile_rewritten(tree, "program.py")
    else:
        code = compile(tree, "program.py", "exec")
    error = ""
    try:
        exec(code, names)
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
    expected = outcome(dedent(source), rewritten=False)
    assert expected[0] or expected[1]
    assert outcome(dedent(source), rewritten=True) == expected


def test_every_write_to_a_variable_is_reported() -> None:
    recorder = events(
        """
        import contextlib
        def f():
            global a, b, c, d, e, g, h, i, j, k, m, n, o, T, os, join, Nested, inner
            a = b = 1
            (c, [d, *e]) = 1, [2, 3]
            for g in range(2): pass
            with contextlib.nullcontext(5) as h: pass
            try: raise ValueError
            except ValueError as i: pass
            match {"x": 1}:
                case {"x": j, **k}: pass
            match [1, 2]:
                case [m, *n]: pass
            match 1:
                case o: pass
            class Nested: pass
            def inner(): pass
            type T = int
            import os
            from os.path import join
            a += 1
            del a, (b, c)
            (d := 2)
        f()
        """
    )
    written = [
        str(name)
        for effect, name in recorder.events
        if effect in ("set", "false", "empty")
    ]
    # `g` starts at 0 and `k` is an empty dict, which is not read back to see.
    assert not {"false", "empty"} & {effect for effect, _ in recorder.events}
    # Not what an import binds: an import can't lose an update.
    assert sorted(written) == sorted(
        [
            *("a", "b", "c", "d", "e", "g", "g", "h", "i", "j", "k", "m", "n", "o"),
            *("Nested", "inner", "T", "a", "d"),
        ]
    )
    assert [name for effect, name in recorder.events if effect == "remove"] == [
        "a",
        "b",
        "c",
    ]


def test_what_is_not_shared_is_not_reported() -> None:
    recorder = events(
        """
        x = 1
        x += 1
        class C:
            y = 2
            y += 1
        class D:
            global z
            z = 1
            z += 1
        def f(p):
            a = p
            a += 1
            def g():
                return a
            (lambda: (b := 1))()
            return [c for c in range(2)], g()
        f(1)
        """
    )
    assert recorder.events == []


def test_a_name_means_the_variable_that_python_means_by_it() -> None:
    recorder = events(
        """
        def outer():
            x = 0
            class C:
                x = "of the class"
                def hit(self):
                    nonlocal x
                    x += 1
            C().hit()
        def walrus():
            global y
            [y := value for value in range(2)]
        def comprehension():
            global n
            n = [0]
            n = [n + 1 for n in n]
        outer(); walrus(); comprehension()
        """
    )
    assert recorder.events == [
        # A function in a class body doesn't see the names of the class.
        *[("read", "x"), ("set", "x")],
        # A walrus in a comprehension assigns where the function declares it.
        *[("false", "y"), ("set", "y")],
        # The first iterable is outside the comprehension, where `n` is the global.
        *[("set", "n"), ("read", "n"), ("set", "n")],
    ]


def test_a_write_that_runs_late_is_reported() -> None:
    recorder = events(
        """
        def f():
            n = 0
            late = ((n := n + x) for x in range(2))
            def change():
                nonlocal n
                n = 1
            list(late)
        f()
        """
    )
    # The generator writes after `change` exists, although it stands above it.
    assert [effect for effect, _ in recorder.events] == ["false", "set"]


def test_each_call_has_variables_of_its_own() -> None:
    recorder = events(
        """
        def counter():
            n = 0
            def hit():
                nonlocal n
                n += 1
                n = n
            def reset():
                nonlocal n
                del n
                n = 0
            hit(); reset()
            n: int = 5
        counter(); counter()
        """
    )
    # `hit` reads and writes twice, `reset` deletes and sets, `counter` sets. Its
    # write before `hit` exists is not reported.
    one_call = ["read", "set", "read", "set", "remove", "false", "set"]
    assert [effect for effect, _ in recorder.events] == one_call * 2
    first, second = recorder.owners[:7], recorder.owners[7:]
    assert len({id(owner) for owner in first}) == 1
    assert len({id(owner) for owner in second}) == 1
    assert first[0] is not second[0]


class Failing(Recorder):
    """A core that fails at every event with what `fail` raises."""

    def __init__(self, fail: Callable[[], object]) -> None:
        super().__init__()
        self.fail = fail

    def on_read(self, owner: object, key: str, site: int) -> None:
        self.fail()

    def on_write(self, owner: object, key: str, site: int, effect: Effect) -> None:
        self.fail()


class Alarm:
    def handle(self, number: int, frame: object) -> None:
        raise TimedOut


def time_out(number: int, frame: object) -> None:
    raise TimedOut


def broken() -> None:
    raise ValueError("frayed's own")


# A timeout can use any signal, not only the one of an interrupt.
@pytest.mark.parametrize("number", [signal.SIGINT, signal.SIGTERM])
@pytest.mark.parametrize("handler", [time_out, Alarm().handle], ids=["def", "method"])
@pytest.mark.parametrize(
    "helper",
    [
        lambda: runtime.read(1, None, "x", 0),
        lambda: runtime.written(None, "x", 0),
        lambda: runtime.held(1, None, "x", 0, 1),
        lambda: runtime.updated(1, None, "x", 0, 1),
    ],
    ids=["read", "write", "held", "updated"],
)
def test_what_a_signal_handler_raises_is_not_swallowed(
    handler: Callable[[int, object], None],
    helper: Callable[[], object],
    number: signal.Signals,
) -> None:
    previous = signal.signal(number, handler)
    try:
        # The signal arrives while frayed is at work.
        runtime.activate(cast(Core, Failing(lambda: signal.raise_signal(number))))
        with pytest.raises(TimedOut):
            helper()
        assert not runtime.faults()
        # With the handler in place, frayed's own failures are still only recorded.
        runtime.activate(cast(Core, Failing(broken)))
        helper()
        assert "frayed's own" in runtime.faults()[0]
    finally:
        runtime.deactivate()
        signal.signal(number, previous)


def test_a_signal_while_a_fault_is_described(monkeypatch: pytest.MonkeyPatch) -> None:
    previous = signal.signal(signal.SIGINT, time_out)
    try:
        runtime.activate(cast(Core, Failing(broken)))
        with monkeypatch.context() as patch:
            patch.setattr(
                "frayed.runtime._format_exc",
                lambda: signal.raise_signal(signal.SIGINT),
            )
            with pytest.raises(TimedOut):
                runtime.written(None, "x", 0)
    finally:
        runtime.deactivate()
        signal.signal(signal.SIGINT, previous)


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


def effects(source: str, key: str) -> list[str]:
    """What the writes of `key` are said to leave true, in the order of the program."""
    return [effect for effect, name in events(source).events if name == key]


def test_a_value_that_is_not_at_hand_is_not_read_back() -> None:
    # Another thread may have reset the variable by then, and this line would be blamed.
    source = """
        x = y = 1
        def f():
            global x, y
            x, y = None, []
            for x in [0]: pass
        f()
    """
    assert effects(source, "x") == ["set", "set"]
    assert effects(source, "y") == ["set"]


def test_an_augmented_assignment_to_an_attribute_is_judged_by_its_result() -> None:
    source = """
        class Box:
            pass
        def f(box):
            box.count = 1
            box.count -= 1
            box.items = []
            box.items += [1]
        f(Box())
    """
    assert effects(source, "count") == ["set", "read", "false"]
    # A start value takes nothing away.
    assert effects(source, "items") == ["set", "read", "same"]


@pytest.mark.parametrize(
    ("stands", "effect"),
    [
        ("class A: pass\na = A()", "set"),
        ("class A: n = None\na = A()", "set"),
        ("class A: n = 1\na = A()", "none"),
        ("class A:\n    def n(self): pass\na = A()", "none"),
        ("class A: __slots__ = ('n',)\na = A()", "set"),
        ("class A: __slots__ = ('n',)\na = A(); vars(A)['n'].__set__(a, 1)", "none"),
        ("class B: n = 1\nclass a(B): pass", "none"),
        ("class M(type): n = 1\nclass a(metaclass=M): pass", "none"),
        ("class M(type): pass\nclass a(metaclass=M): pass", "set"),
    ],
)
def test_a_none_takes_away_only_what_stands_there(stands: str, effect: str) -> None:
    assert effects(f"{stands}\na.n = None", "n")[-1] == effect


def test_an_augmented_assignment_is_not_blamed_for_a_none() -> None:
    # Only another thread leaves one behind, before the value is read back.
    source = """
        class Gone:
            def __iadd__(self, other):
                return None
        x = Gone()
        def f():
            global x
            x += 1
        f()
    """
    assert effects(source, "x") == ["read", "set"]


class Resetting(Recorder):
    """Resets the variable `shared` in another thread, as the program can do while
    frayed is being told of a write of it.
    """

    def on_write(self, owner: object, key: str, site: int, effect: Effect) -> None:
        super().on_write(owner, key, site, effect)
        if key == "shared" and effect is Effect.SET:
            module = cast(Any, owner)
            other = threading.Thread(target=setattr, args=(module, "shared", None))
            other.start()
            other.join()


@pytest.mark.skipif(
    not sys._is_gil_enabled(),
    reason="without the GIL, the thread that made an object finalizes it",
)
def test_the_new_value_of_a_variable_is_not_kept_while_it_is_reported() -> None:
    # Kept, its finalizer would run where the program has not let go of it, and could
    # wait for a lock that is held there.
    source = """
import threading
where = []

class Value:
    def __del__(self):
        where.append(threading.current_thread() is threading.main_thread())

def put():
    global shared
    shared = Value()

put()
log.append(where)
"""
    module = ModuleType("program")
    names = module.__dict__
    runtime.activate(cast(Core, Resetting()))
    sys.modules["program"] = module
    try:
        tree = ast.parse(PRELUDE + "\n" + source)
        rewrite(tree, "program.py")
        exec(compile_rewritten(tree, "program.py"), names)
        assert not runtime.faults()
    finally:
        del sys.modules["program"]
        runtime.deactivate()
    assert names["where"] == [False]


def test_the_value_of_an_attribute_is_judged_before_it_is_stored() -> None:
    # Another thread can empty it as soon as it has it. Here the finalizer of the old
    # value does, which runs while the new one is stored.
    source = """
        class Emptying:
            def __init__(self, new):
                self.new = new
            def __del__(self):
                self.new.clear()
        def f(box, new):
            box.items = Emptying(new)
            box.items = new
        f(Box(), [1])
    """
    assert effects(source, "items") == ["set", "set"]


DELETIONS = {
    "a slot that `__getattr__` fills again": """
        class Owner:
            __slots__ = ("x",)
            def __getattr__(self, name):
                return "made"
        owner = Owner()
    """,
    "a class with its own `__getattribute__`": """
        class Owner:
            def __getattribute__(self, name):
                return object.__getattribute__(self, name)
        owner = Owner()
    """,
    "a subclass of module with a `__getattr__`": """
        import types
        class Owner(types.ModuleType):
            def __getattr__(self, name):
                return "made"
        owner = Owner("owner")
    """,
}


@pytest.mark.parametrize("name", DELETIONS)
def test_a_deletion_that_code_can_make_up_for_is_no_removal(name: str) -> None:
    source = dedent(DELETIONS[name]) + dedent("""
        def f(owner):
            owner.x = 1
            del owner.x
        f(owner)
    """)
    assert effects(source, "x") == ["set", "set"]


DELETED = {
    "an attribute of a plain object": ("owner = Box()", "remove"),
    "a slot": (
        "class Owner:\n    __slots__ = ('x',)\nowner = Owner()",
        "remove",
    ),
    "an attribute of a module": (
        "import types\nowner = types.ModuleType('owner')",
        "remove",
    ),
    "one of a module with `__getattr__`": (
        "import types\nowner = types.ModuleType('owner')\nowner.__getattr__ = show",
        "set",
    ),
    "a default of the class that is `None`": (
        "class Holder:\n    x = None\nowner = Holder()",
        "none",
    ),
    "a default of a base class": (
        "class Base:\n    x = None\nclass owner(Base):\n    pass",
        "none",
    ),
    "a default of the metaclass": (
        "class Meta(type):\n    x = None\nclass owner(metaclass=Meta):\n    pass",
        "none",
    ),
}


@pytest.mark.parametrize("name", DELETED)
def test_a_deletion_leaves_what_shows_through(name: str) -> None:
    setup, left = DELETED[name]
    source = f"{setup}\ndef f(owner):\n    owner.x = 1\n    del owner.x\nf(owner)\n"
    assert effects(source, "x") == ["set", left]

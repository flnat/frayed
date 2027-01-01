"""Test files whose verdict depends on one rule of the analysis each.

The programs of one kind share a file and a run. A verdict doesn't depend on whether
threads overlap: two that nothing puts in order can race.
"""

import ast
import time
from textwrap import dedent

import pytest

from frayed.core.events import CHECKED_VALUE
from frayed.rewrite.transform import rewrite
from tests.conftest import THREADS

# A lambda or a comprehension in every place that has a scope of its own to get wrong.
NESTED = """
from typing import Annotated


class Counter:
    n = 0


counter = Counter()


def hit():
    counter.n = counter.n + 1


def base(function):
    return object


class Derived(base(lambda: 1)):
    pass


def order(rows, key=lambda row: row):
    return sorted(rows, key=key)


def positive() -> Annotated[int, lambda value: value > 0]:
    return 1


def typed[T: (lambda: 1)](value: T) -> T:
    return value


nothing = lambda value, default=lambda: 1: default()


def flat(rows):
    return [x for x in [y for y in rows]]


def some(rows):
    if found := [y for y in rows]:
        return found


in_a_condition = [x for x in range(3) if any(y == x for y in range(2))]
in_an_element = [[y for y in range(x)] for x in range(3)]
in_a_value = {x: [y for y in range(x)] for x in range(3)}
in_a_later_loop = [y for x in range(3) for y in [z for z in range(x)]]
unpacked = {**{x: x for x in "ab"}}


@pytest.mark.parametrize("number", [1], ids=lambda number: "one")
def test_race(number):
    together(hit, hit)
"""

# Each test has one race.
RACY = """
import abc, asyncio, contextlib, functools, types


class Cell:
    n = 0


def test_a_local_that_is_augmented_keeps_where_its_value_is_from():
    class Local(Cell):
        def hit(self):
            n = self.n
            n += 1
            self.n = n

    box = Local()
    together(box.hit, box.hit)


total = 0


def test_a_shared_variable_that_is_augmented_keeps_it_too():
    box = Cell()

    def hit():
        global total
        total = box.n
        total += 1
        box.n = total

    together(hit, hit)


def test_a_walrus_reads():
    box = Cell()

    def hit():
        if (seen := box.n) is not None:
            box.n = seen + 1

    together(hit, hit)


def test_a_check_of_a_missing_key():
    table = {}

    def fill():
        if "k" not in table:
            table["k"] = 1

    together(fill, fill)


def test_init_writes_to_another_object():
    class Other:
        def __init__(self, box):
            if box.n is None:
                box.n = 1

    box = Cell()
    box.n = None
    together(lambda: Other(box), lambda: Other(box))


def test_an_assert_reads_twice():
    table, seen = {"a": 1}, []

    def use():
        if "a" in table:
            assert table["a"] == 1
            assert table["a"] == 1
        seen.append(1)

    def drop():
        while not seen:
            time.sleep(0.001)
        table.pop("a")

    together(use, drop)


def test_the_message_of_an_assert_reads():
    table, seen = {"a": 1}, []

    def use():
        if "a" in table:
            try:
                assert not table, table["a"]
            except AssertionError:
                pass
        seen.append(1)

    def drop():
        while not seen:
            time.sleep(0.001)
        table.pop("a")

    together(use, drop)


count = 0


def bump():
    global count
    count += 1


def test_a_walrus_in_a_default_writes():
    def hit():
        global count

        def inner(value=(count := 5)):
            pass

    together(bump, hit)


def test_a_walrus_in_a_decorator_writes():
    def hit():
        global count

        @(lambda function, value=(count := 5): function)
        def inner():
            pass

    together(bump, hit)


class Private:
    def counter(self):
        __n = 0

        def hit():
            nonlocal __n
            __n += 1

        return hit

    def run(self):
        __last = 0

        def hit():
            nonlocal __last
            __last += 1

        thread = threading.Thread(target=hit)
        thread.start()
        __last += 1
        thread.join()


def test_a_private_variable_is_shared():
    hit = Private().counter()
    together(hit, hit)


def test_a_private_variable_is_shared_with_the_outer_function():
    Private().run()


@pytest.mark.parametrize("kind", ["keyword", "positional"])
def test_a_parameter_is_shared(kind):
    def keyword(*, n):
        def hit():
            nonlocal n
            n += 1

        return hit

    def positional(n, /):
        def hit():
            nonlocal n
            n += 1

        return hit

    hit = keyword(n=0) if kind == "keyword" else positional(0)
    together(hit, hit)


def test_a_function_that_shares_nothing_is_made_first():
    def helper():
        pass

    total = 0

    def work():
        nonlocal total
        total += 1

    thread = threading.Thread(target=work)
    thread.start()
    total += 1
    thread.join()


def test_a_lambda_that_shares_nothing_is_made_between():
    total = 0

    def work():
        nonlocal total
        total += 1

    key = lambda: 1
    thread = threading.Thread(target=work)
    thread.start()
    total += 1
    thread.join()


def test_the_function_around_writes_before_it_shares_again():
    total = 0

    def make():
        nonlocal total
        total = 0

        def hit():
            nonlocal total
            total += 1

        return hit

    hit = make()
    together(hit, hit)


def test_import_binds_the_first_name():
    import os.path

    def forget():
        nonlocal os
        if os is not None:
            os = None

    together(forget, forget)


shared = 1


def test_a_variable_that_is_deleted_after_a_check():
    def drop():
        global shared
        if shared:
            del shared

    def fill():
        global shared
        shared = None

    together(drop, fill)


found = conn = None


async def numbers():
    yield 1


async def scan():
    global found
    if found is None:
        async for found in numbers():
            pass


@contextlib.asynccontextmanager
async def connect():
    yield 1


async def open_once():
    global conn
    if conn is None:
        async with connect() as conn:
            pass


@pytest.mark.parametrize("function", [scan, open_once])
def test_an_asynchronous_statement_writes(function):
    together(*[lambda: asyncio.run(function())] * 2)


# The value of each comes from code of the program, or reading a missing item stores it.
def test_a_default_of_getattr_is_checked():
    class Config:
        def __getattr__(self, name):
            return None

        def fill(self):
            if self.value is None:
                self.value = 1

    config = Config()
    together(config.fill, config.fill)


def test_an_attribute_of_an_own_getattribute_is_updated():
    class Traced:
        n = 0

        def __getattribute__(self, name):
            return super().__getattribute__(name)

        def hit(self):
            n = self.n
            self.n = n + 1

    traced = Traced()
    together(traced.hit, traced.hit)


def test_a_cached_property_is_checked():
    class Lazy:
        @functools.cached_property
        def level(self):
            return None

        def fill(self):
            if self.level is None:
                self.level = 1

    lazy = Lazy()
    together(lazy.fill, lazy.fill)


def test_a_value_of_a_descriptor_is_checked():
    class Default:
        def __get__(self, owner, cls=None):
            return None

    class Holder:
        conn = Default()

        def connect(self):
            if self.conn is None:
                self.conn = 1

    holder = Holder()
    together(holder.connect, holder.connect)


def test_a_default_that_a_missing_item_stores_is_checked():
    class Registry(dict):
        def __missing__(self, key):
            self[key] = 0
            return 0

    registry = Registry()

    def claim():
        if registry["k"] == 0:
            registry["k"] = 1

    together(claim, claim)



def test_a_slot_is_updated():
    class Box:
        __slots__ = ("n",)

    box = Box()
    box.n = 0

    def hit():
        box.n += 1

    together(hit, hit)


def test_a_private_attribute_is_checked():
    class Lazy:
        def __init__(self):
            self.__value = None

        def get(self):
            if self.__value is None:
                self.__value = 1

    lazy = Lazy()
    together(lazy.get, lazy.get)


def test_a_compiled_function_is_made_once():
    def njit(function):
        return function

    kernel = None

    def get():
        nonlocal kernel
        if kernel is None:

            @njit
            def kernel(x):
                return x + 1

    together(get, get)


# Each of these stores the default when it is first asked for it. A read that was
# reported before that write would be followed by a write of the thread's own.
def from_getattr():
    class Client:
        def __getattr__(self, name):
            if name != "conn":
                raise AttributeError(name)
            self.conn = None
            return None

    return Client()


def from_getattr_of_an_abstract_class():
    class Client(abc.ABC):
        def __getattr__(self, name):
            if name != "conn":
                raise AttributeError(name)
            self.conn = None
            return None

    return Client()


def from_getattribute():
    class Client:
        def __getattribute__(self, name):
            if name == "conn" and name not in vars(self):
                self.conn = None
            return super().__getattribute__(name)

    return Client()


def from_a_descriptor():
    class Default:
        def __get__(self, owner, cls=None):
            owner.conn = None
            return None

    class Client:
        conn = Default()

    return Client()


def from_a_slot():
    class Client:
        __slots__ = ("conn",)

        def __getattr__(self, name):
            if name != "conn":
                raise AttributeError(name)
            self.conn = None
            return None

    return Client()


def of_a_module():
    module = types.ModuleType("settings")

    def lazy(name):
        if name != "conn":
            raise AttributeError(name)
        module.conn = None
        return None

    module.__getattr__ = lazy
    return module


def of_a_class():
    class Default:
        def __get__(self, owner, cls):
            cls.conn = None
            return None

    class Client:
        conn = Default()

    return Client


@pytest.mark.parametrize(
    "make",
    [
        from_getattr,
        from_getattr_of_an_abstract_class,
        from_getattribute,
        from_a_descriptor,
        from_a_slot,
        of_a_module,
        of_a_class,
    ],
)
def test_a_default_that_a_getter_stores_is_checked(make):
    client = make()

    def connect():
        if client.conn is None:
            client.conn = object()

    together(connect, connect)


# One that a getter fails to provide counts as read too, whatever it raises.
@pytest.mark.parametrize("error", [AttributeError, KeyError])
def test_a_check_of_an_attribute_that_a_getter_fails_to_provide(error):
    class Once:
        def __getattr__(self, name):
            raise error(name)

        def run(self):
            with contextlib.suppress(error):
                if self.done:
                    return
            self.done = True

    once = Once()
    together(once.run, once.run)


# frayed looks the method up on a dict, also when the dict has a say in that.
class Settings(dict):
    def __getattribute__(self, name):
        return super().__getattribute__(name)


def test_a_check_before_a_method_of_a_dict_that_looks_up_itself():
    settings = Settings()

    def fill():
        if settings.get("k") is None:
            settings["k"] = 1

    together(fill, fill)


def test_a_method_that_removes_from_a_dict_that_looks_up_itself():
    settings = Settings(k=1)

    def take():
        if "k" in settings:
            return settings.pop("k")

    together(take, take)


# The read fails, in exactly the run in which the check has gone wrong.
def test_a_missing_item_that_is_gone_when_it_is_read():
    class Strict(dict):
        def __missing__(self, key):
            raise KeyError(key)

    data = Strict(k=1)
    checked, gone = threading.Event(), threading.Event()

    def take():
        if "k" in data:
            checked.set()
            gone.wait()
            with pytest.raises(KeyError):
                data["k"]

    def drop():
        checked.wait()
        del data["k"]
        gone.set()

    together(take, drop)
"""

# Nothing can go wrong here.
CORRECT = """
import asyncio, functools, types, weakref

lock = threading.Lock()


class Cell:
    n = 0


def published(make):
    \"\"\"Run what `make` makes in a second thread, which frayed can't see it get.\"\"\"
    made = []

    def first():
        made.append(make())

    def second():
        while not made:
            time.sleep(0.001)
        made[0]()

    together(first, second)


def test_an_annotation_writes_nothing():
    n = 0

    def hit():
        nonlocal n
        if n is None:
            pass
        box = Cell()
        box.n: int

    together(hit, hit)


def plain(n):
    def hit():
        nonlocal n
        n += 1

    return hit


def keyword(*, n):
    def hit():
        nonlocal n
        n += 1

    return hit


def positional(n, /):
    def hit():
        nonlocal n
        n += 1

    return hit


def many(*n):
    def hit():
        nonlocal n
        n += (1,)

    return hit


def named(**n):
    def hit():
        nonlocal n
        n = {**n, "a": 1}

    return hit


@pytest.mark.parametrize(
    "make",
    [
        lambda: plain(0),
        lambda: keyword(n=0),
        lambda: positional(0),
        lambda: many(1),
        lambda: named(b=1),
    ],
    ids=["plain", "keyword", "positional", "many", "named"],
)
def test_each_call_has_parameters_of_its_own(make):
    together(make(), make())


count = 0


def bump():
    global count
    count += 1


def simple():
    match 1:
        case count:
            return count


def nested():
    match [1]:
        case [count] as whole:
            return count


def mapping():
    match {"a": 1}:
        case {"a": count}:
            return count


def alternative():
    match 1:
        case (1 | 2) as count:
            return count


@pytest.mark.parametrize("capture", [simple, nested, mapping, alternative])
def test_a_captured_name_is_a_local(capture):
    together(bump, capture)


def local(value):
    match value:
        case [x, *rest]:
            x = x + 1
            rest = rest + [1]
            return x
        case {"a": x, **rest}:
            x += 1
            return x
        case (int() | str()) as x:
            x += 1
            return x
        case x:
            x = [x]
            return x


def test_captured_names_are_locals_in_every_pattern():
    def all_of_them():
        return [local(value) for value in ([1, 2], {"a": 1}, 5, 1.5)]

    together(all_of_them, all_of_them)


def test_a_star_pattern_makes_a_variable_for_each_call():
    def make():
        value = [1, 2]
        match value:
            case [_, *rest]:
                pass

        def hit():
            nonlocal rest
            rest = rest + [1]

        return hit

    together(make(), make())


def take_by_case(box):
    with lock:
        value = box.a
    match [1, 2]:
        case [value, _]:
            pass
    with lock:
        box.a = value


def take_by_import(box):
    with lock:
        module = box.a
    import threading as module
    with lock:
        box.a = module


def take_by_def(box):
    with lock:
        function = box.a

    def function():
        pass

    with lock:
        box.a = function


@pytest.mark.parametrize("take", [take_by_case, take_by_import, take_by_def])
def test_a_value_is_not_followed_past_a_new_binding(take):
    box = type("Box", (), {"a": 1})()
    together(lambda: take(box), lambda: take(box))


def test_a_generator_expression_shares_nothing():
    def make(values=(1, 2)):
        n = sum(value for value in values)

        def hit():
            nonlocal n
            with lock:
                n += 1

        return hit

    published(make)


def test_a_lambda_shares_nothing():
    def make():
        n = (lambda: 1)()

        def hit():
            nonlocal n
            with lock:
                n += 1

        return hit

    published(make)


def test_an_asynchronous_function_has_a_variable_of_its_own():
    async def make():
        n = 0

        def hit():
            nonlocal n
            with lock:
                n += 1

        return hit

    published(lambda: asyncio.run(make()))


def test_init_updates_what_only_it_has():
    class Box:
        def __init__(self):
            self.n = 0
            self.n += 1

        def hit(self):
            with lock:
                self.n += 1

    published(lambda: Box().hit)


def test_a_helper_inside_a_branch_shares_nothing():
    def make(deep=True):
        n = 0
        if deep:

            def helper():
                pass

            n = 1

        def hit():
            nonlocal n
            with lock:
                n += 1

        return hit

    published(make)


class Private:
    def counter(self):
        __n = 0

        def hit():
            nonlocal __n
            __n += 1

        return hit

    def convert(self, __limit="3"):
        if __limit is None:
            return
        __limit = int(__limit)

        def hit():
            nonlocal __limit
            with lock:
                __limit += 1

        def last():
            nonlocal __limit
            with lock:
                __limit = 0

        together(hit, last)
        __limit = 1


def test_each_call_has_private_variables_of_its_own():
    together(Private().counter(), Private().counter())


def test_a_private_variable_that_is_converted_before_it_is_shared():
    Private().convert()


def test_a_name_that_except_bound_is_a_local_until_it_is_shared():
    def make():
        try:
            raise KeyError
        except KeyError as error:
            pass
        error = 0

        def hit():
            nonlocal error
            error += 1

        return hit

    together(make(), make())


def test_an_augmented_assignment_before_sharing_settles_a_check(limit=3):
    if limit is None:
        return
    limit += 1

    def work():
        nonlocal limit
        with lock:
            limit += 1

    thread = threading.Thread(target=work)
    thread.start()
    with lock:
        limit = 0
    thread.join()


json = None


def test_an_import_that_a_check_guards_is_not_a_write_that_counts():
    def load():
        global json
        if json is None:
            import json
        with lock:
            json = 1

    global json
    json = None
    together(load, load)


def test_a_value_that_try_replaced_is_not_followed():
    box = Cell()

    def hit():
        global last
        with lock:
            last = box.n
        with lock:
            try:
                last = 7
                raise KeyError
            except KeyError:
                pass
            box.n = last

    together(hit, hit, hit)


def test_threads_are_in_the_same_augmented_assignment():
    global items

    def make():
        time.sleep(0.002)
        return [1]

    def add():
        global items
        items += make()

    for _ in range(10):
        items = []
        together(add, add, add)
        assert len(items) == 3


def test_the_later_of_two_reads_is_the_one_that_counts():
    box = Cell()

    def hit():
        seen = box.n
        with lock:
            seen = box.n
            box.n = seen + 1

    together(hit, hit)


def test_two_reads_on_one_line():
    box = Cell()

    def hit():
        if box.n == 0 or box.n > 0:
            pass
        with lock:
            box.n = box.n + 1

    together(hit, hit)


def test_a_variable_of_the_same_name_further_out():
    n = 0

    def make():
        n = 0

        def hit():
            nonlocal n
            n += 1

        return hit

    def outer():
        nonlocal n
        n += 1

    together(make(), make())
    outer()


def test_a_value_that_is_converted_before_it_is_shared_in_a_coroutine():
    async def convert(limit):
        if limit is None:
            return
        limit = int(limit)

        def hit():
            nonlocal limit
            with lock:
                limit += 1

        threads = [threading.Thread(target=hit) for _ in range(2)]
        for thread in threads:
            thread.start()
        with lock:
            limit = 0
        for thread in threads:
            thread.join()

    asyncio.run(convert("3"))


first = second = 1


def test_a_delete_that_fails_stops_where_it_did():
    def delete():
        global first, second
        del first, {}["k"], second

    with pytest.raises(KeyError):
        delete()
    assert "first" not in globals() and second == 1


# Reading is left to the program, which runs the code that gives a value once.
def test_a_property_that_is_read_through_super_runs_once():
    class Base:
        asked = 0

        @property
        def total(self):
            self.asked += 1
            return 1

        @total.setter
        def total(self, value):
            self.set_to = value

    class Box(Base):
        def grow(self):
            self.total = super().total + 1

    box = Box()
    box.grow()
    assert (box.asked, box.set_to) == (1, 2)


def test_what_a_property_raises_through_super_reaches_the_program():
    class Base:
        failed = False

        @property
        def total(self):
            if not self.failed:
                self.failed = True
                raise ConnectionError("not connected")
            return 1

    class Box(Base):
        def ensure(self):
            if super().total is None:
                self.total = 0

    with pytest.raises(ConnectionError):
        Box().ensure()


def test_a_read_through_super_keeps_nothing_alive():
    class Base:
        n = None

    class Box(Base):
        def fill(self):
            if super().n is None:
                self.n = 1

    box = Box()
    box.fill()
    kept = weakref.ref(box)
    del box
    assert kept() is None


def test_nothing_is_read_from_none():
    def claim(job):
        try:
            if job.owner is None:
                job.owner = 1
        except AttributeError:
            return "no job"

    assert claim(None) == "no job"


def around_another_thread(use, between):
    # A thread uses twice, another one does `between`, and the first uses again.
    used, done = threading.Event(), threading.Event()

    def user():
        use()
        use()
        used.set()
        done.wait()
        use()

    thread = threading.Thread(target=user)
    thread.start()
    used.wait()
    together(between)
    done.set()
    thread.join()


# The value that code gives is read anew each time, so no read from an earlier time
# that the lock was held has a say in the write.
def test_a_cached_property_is_deleted_under_the_lock():
    class Catalog:
        @functools.cached_property
        def total(self):
            return 10

        def add(self):
            with lock:
                total = self.total
                self.total = total + 1

        def invalidate(self):
            with lock:
                del self.total

    catalog = Catalog()
    around_another_thread(catalog.add, catalog.invalidate)
    assert catalog.total == 11


def test_a_default_of_getattr_is_deleted_under_the_lock():
    class Client:
        def __getattr__(self, name):
            if name == "conn":
                return None
            raise AttributeError(name)

        def connect(self):
            with lock:
                if self.conn is None:
                    self.conn = 1

        def close(self):
            with lock:
                if "conn" in vars(self):
                    del self.conn

    client = Client()
    around_another_thread(client.connect, client.close)
    assert client.conn == 1


@pytest.mark.parametrize("augmented", [False, True])
def test_a_missing_item_waits_for_the_thread_that_stores_it(augmented):
    class Results(dict):
        def __missing__(self, key):
            self.asked.set()
            self.thread.join()
            return dict.__getitem__(self, key)

    results = Results()
    results.asked = threading.Event()

    def compute():
        # Not before the read has missed it.
        results.asked.wait()
        results["k"] = -1

    def use():
        if augmented:
            results["k"] += 1
        else:
            value = results["k"]
            results["k"] = value + 1

    results.thread = threading.Thread(target=compute)
    results.thread.start()
    use()
    assert results["k"] == 0


def test_a_private_name_can_be_a_property():
    class Counter:
        def __init__(self):
            self.local = threading.local()

        @property
        def __n(self):
            return getattr(self.local, "n", 0)

        @__n.setter
        def __n(self, value):
            self.local.n = value

        def hit(self):
            self.__n += 1

    counter = Counter()
    together(counter.hit, counter.hit)


def test_a_dict_with_methods_of_its_own_is_left_to_them():
    class PerThread(dict):
        def __init__(self):
            self.local = threading.local()

        def __getitem__(self, key):
            return self.local.__dict__[key]

        def __setitem__(self, key, value):
            self.local.__dict__[key] = value

        def __contains__(self, key):
            return key in self.local.__dict__

    data = PerThread()

    def hit():
        if "n" not in data:
            data["n"] = 0
        data["n"] += 1

    together(hit, hit)


def test_a_method_of_another_dict_on_the_object_is_not_its_own():
    class Cache(dict):
        pass

    shared = {"k": 1}
    cache = Cache()
    cache.pop = shared.pop

    def fill():
        if "k" not in cache:
            cache["k"] = 1

    def forget():
        cache.pop("k", None)

    together(fill, forget)


def test_a_test_can_spy_on_a_method_of_a_dict():
    class Cache(dict):
        pass

    cache, asked = Cache(), []
    cache.pop = lambda *args: asked.append(args)
    cache.pop("k", None)
    assert asked == [("k", None)]


# What fails writes nothing. Each of these comes before the check that would otherwise
# be paired with it.
def test_a_delete_of_an_attribute_that_fails_writes_nothing():
    class Client:
        connection = None

        def connect(self):
            if self.connection is None:
                self.connection = 1

        def close(self):
            try:
                del self.connection
            except AttributeError:
                pass

    client = Client()
    together(client.close, client.connect, pause=0.01)


def test_a_delete_of_an_item_that_fails_writes_nothing():
    table = {}

    def fill():
        if "k" not in table:
            table["k"] = 0

    def drop():
        try:
            del table["k"]
        except KeyError:
            pass

    together(drop, fill, pause=0.01)


def test_a_write_of_an_item_that_fails_writes_nothing():
    class Key:
        closed = False

        def __hash__(self):
            if self.closed:
                raise TypeError("closed")
            return 1

    table, key = {}, Key()

    def fill():
        if key not in table:
            table[key] = 0

    def put():
        key.closed = True
        try:
            table[key] = 1
        except TypeError:
            pass
        key.closed = False

    together(put, fill, pause=0.01)


# Like an array, whose comparison has no truth.
def test_a_value_is_not_compared_to_tell_that_it_was_kept():
    class Vector:
        def __init__(self, x):
            self.x = x

        def __add__(self, other):
            return Vector(self.x + other.x)

        def __eq__(self, other):
            raise ValueError("the truth value of a vector is ambiguous")

        __hash__ = object.__hash__

    class Ball:
        place = Vector(0)

    ball, places = Ball(), {"ball": Vector(0)}
    ball.place += Vector(1)
    places["ball"] += Vector(1)
    assert ball.place.x == places["ball"].x == 1


# Each of these waits for a thread that was running before, which stores the value. A
# read that was reported before the wait would come before that write.
def loaded_by_a_thread(load):
    \"\"\"Return a wait for a thread that runs `load` once somebody waits for it.\"\"\"
    asked = threading.Event()

    def loader():
        asked.wait()
        load()

    thread = threading.Thread(target=loader)
    thread.start()

    def wait():
        asked.set()
        thread.join()

    return wait


def from_getattr():
    class Report:
        def __getattr__(self, name):
            if name != "rows":
                raise AttributeError(name)
            wait()
            return vars(self)[name]

    def load():
        report.rows = 5

    report = Report()
    wait = loaded_by_a_thread(load)
    return report


def from_getattribute():
    class Report:
        def __getattribute__(self, name):
            if name == "rows":
                wait()
            return super().__getattribute__(name)

    def load():
        report.rows = 5

    report = Report()
    wait = loaded_by_a_thread(load)
    return report


def from_a_descriptor():
    class Loaded:
        def __get__(self, owner, cls=None):
            wait()
            return vars(owner)["rows"]

    class Report:
        rows = Loaded()

    def load():
        report.rows = 5

    report = Report()
    wait = loaded_by_a_thread(load)
    return report


def from_a_slot():
    class Report:
        __slots__ = ("rows",)

        def __getattr__(self, name):
            if name != "rows":
                raise AttributeError(name)
            wait()
            return object.__getattribute__(self, name)

    def load():
        report.rows = 5

    report = Report()
    wait = loaded_by_a_thread(load)
    return report


def of_a_module():
    module = types.ModuleType("report")

    def lazy(name):
        if name != "rows":
            raise AttributeError(name)
        wait()
        return vars(module)[name]

    def load():
        module.rows = 5

    module.__getattr__ = lazy
    wait = loaded_by_a_thread(load)
    return module


def of_a_class():
    class Loaded:
        def __get__(self, owner, cls):
            wait()
            return vars(cls)["rows"]

    class Report:
        rows = Loaded()

    def load():
        Report.rows = 5

    wait = loaded_by_a_thread(load)
    return Report


@pytest.mark.parametrize(
    "make",
    [
        from_getattr,
        from_getattribute,
        from_a_descriptor,
        from_a_slot,
        of_a_module,
        of_a_class,
    ],
)
def test_a_getter_that_waits_for_a_running_thread_is_quiet(make):
    report = make()
    rows = report.rows
    report.rows = rows * 2
    assert report.rows == 10


def test_a_method_is_looked_up_once_on_a_dict_that_looks_up_itself():
    asked = []

    class Settings(dict):
        def __getattribute__(self, name):
            asked.append(name)
            return super().__getattribute__(name)

    settings = Settings(k=1)
    assert settings.pop("k") == 1
    assert settings.get("k") is None
    assert asked == ["pop", "get"]
    # A function that the test put there in place of the method is looked up once too.
    calls = []
    settings.pop = calls.append
    settings.pop("x")
    assert (asked[2:], calls) == (["pop"], ["x"])
"""


def run(pytester: pytest.Pytester, program: str) -> pytest.RunResult:
    pytester.makepyfile(test_app=f"import pytest\n{THREADS}\n{dedent(program)}")
    return pytester.runpytest_subprocess("-p", "no:xdist", "--frayed")


def test_a_file_with_every_form_of_nested_scope_is_analysed(
    pytester: pytest.Pytester,
) -> None:
    result = run(pytester, NESTED)
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(["1 race(s) found, 1 module(s) analysed"])
    result.stdout.no_fnmatch_line("*incomplete*")


def test_what_is_racy_is_reported(pytester: pytest.Pytester) -> None:
    result = run(pytester, RACY)
    # A test that passes is a race that was missed. Its name says which.
    outcomes = result.parseoutcomes()
    assert not outcomes.get("passed"), result.stdout.str()
    assert outcomes["failed"] == 40
    result.stdout.no_fnmatch_line("*incomplete*")


def test_a_read_that_is_part_of_another_read_is_seen(
    pytester: pytest.Pytester,
) -> None:
    program = """
    def test_advance():
        class Ring:
            def __init__(self):
                self.links = {"a": "b", "b": "a"}
                self.head = "a"

            def advance(self):
                if self.head in self.links:
                    self.head = self.links[self.head]

        ring = Ring()
        together(ring.advance, ring.advance)
    """
    result = run(pytester, program)
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(["frayed: read-modify-write race on *Ring.head"])


def test_what_is_correct_is_quiet(pytester: pytest.Pytester) -> None:
    result = run(pytester, CORRECT)
    result.assert_outcomes(passed=55)
    result.stdout.fnmatch_lines(["0 race(s) found, 1 module(s) analysed"])
    result.stdout.no_fnmatch_line("*incomplete*")


def test_nested_conditions_are_analysed_once() -> None:
    # Walked again for every look that can be skipped, this takes hours.
    expression = "self.x"
    for _ in range(14):
        expression = f"(self.a if self.b or {expression} else self.c)"
    source = f"class Box:\n    def use(self):\n        return {expression}\n"
    started = time.monotonic()
    rewrite(ast.parse(source), "program.py")
    assert time.monotonic() - started < 5


# What a write leaves of what a test found before it
@pytest.mark.parametrize(
    "write",
    [
        "self.x = make()",
        "self.x += 1",
        "del self.x",
        "for self.x in make(): pass",
        "shared = make()",
        "shared += 1",
        "del shared",
    ],
)
def test_nothing_is_left_of_a_finding_after_a_write(write: str) -> None:
    name = "self.x" if "self.x" in write else "shared"
    source = f"""
        class Box:
            def use(self):
                global shared
                if {name}:
                    {write}
                    {name}.send()
    """
    found = rewrite(ast.parse(dedent(source)), "program.py")
    kinds = {kind for starts in found.values() for kind in starts.values()}
    assert not kinds & set(CHECKED_VALUE)

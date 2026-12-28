"""Test files whose verdict depends on one rule of the analysis each.

The programs of one kind share a file and a run. A verdict doesn't depend on whether
threads overlap: two that nothing puts in order can race.
"""

from textwrap import dedent

import pytest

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
import asyncio, contextlib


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
"""

# Nothing can go wrong here.
CORRECT = """
import asyncio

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
    assert outcomes["failed"] == 20
    result.stdout.no_fnmatch_line("*incomplete*")


def test_what_is_correct_is_quiet(pytester: pytest.Pytester) -> None:
    result = run(pytester, CORRECT)
    result.assert_outcomes(passed=32)
    result.stdout.fnmatch_lines(["0 race(s) found, 1 module(s) analysed"])

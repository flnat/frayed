"""An exception that isn't frayed's own reaches the program, wherever it arrives."""

import functools
import signal
from collections.abc import Callable, Iterator
from types import FrameType
from typing import Any, cast

import pytest

from frayed import runtime
from frayed.core import create_core
from frayed.core.events import Core, Effect
from tests.conftest import TimedOut, as_frayed

# What a core does while the program runs: fail, or be interrupted by a signal.
CORE = as_frayed(
    """
import signal

def interrupted(*args):
    signal.raise_signal(signal.SIGINT)

def broken(*args):
    raise ValueError("frayed's own")
"""
)


def time_out(number: int, frame: object) -> None:
    raise TimedOut


class Alarm:
    def handle(self, number: int, frame: object) -> None:
        raise TimedOut

    __call__ = handle


def raise_it(error: type[Exception], number: int, frame: object) -> None:
    raise error


def fail() -> None:
    raise TimedOut


# `del signum, frame` for what a handler doesn't use is a common habit.
def drops_the_frame(number: int, frame: object) -> None:
    del number, frame
    fail()


def walks_the_stack(number: int, frame: FrameType | None) -> None:
    while frame is not None:
        frame = frame.f_back
    raise TimedOut


class Starred:
    def __call__(self, *args: object) -> None:
        fail()


class Dropping:
    def handle(self, number: int, frame: object) -> None:
        frame = None  # noqa: F841
        fail()


# The kinds of handler there are.
HANDLERS = {
    "function": time_out,
    "method": Alarm().handle,
    "partial": functools.partial(raise_it, TimedOut),
    "object": Alarm(),
    "star arguments": lambda *_: fail(),
    "object with star arguments": Starred(),
    "function that drops its frame": drops_the_frame,
    "function that walks the stack": walks_the_stack,
    "method that drops its frame": Dropping().handle,
}


class Box:
    def __init__(self) -> None:
        self.n = 0


def attribute_read() -> None:
    runtime.seen(Box(), "n", 0)


def attribute_write() -> None:
    runtime.attribute(Box(), "n", -1, 0).n = 1


def item_read() -> None:
    runtime.seen_item({1: 2}, 1, 0)


def item_write() -> None:
    runtime.item({}, "__setitem__", -1, 0)[1] = 1


# Every way into the core from the code of the program.
ENTRIES: dict[str, Callable[[], object]] = {
    "attribute read": attribute_read,
    "attribute write": attribute_write,
    "item read": item_read,
    "item write": item_write,
    "contains": lambda: runtime.seen_in(1, {}, 0),
    "dict method": lambda: runtime.method({1: 2}, "pop", 0).pop(1),
    "clear": lambda: runtime.method({}, "clear", 0).clear(),
    "variable read": lambda: runtime.read(1, None, "x", 0),
    "variable write": lambda: runtime.written(None, "x", 0),
    "variable assignment": lambda: runtime.stored(Effect.SET, None, "x", 0),
    "assignment expression": lambda: runtime.assigned(1, None, "x", 0),
    "new channel": runtime.new_channel,
    "acquire": lambda: runtime.acquired(cast(Any, object())),
    "release": lambda: runtime.releasing(cast(Any, object())),
    "send": lambda: runtime.sending(cast(Any, object())),
    "receive": lambda: runtime.received(cast(Any, object())),
    "given back": runtime.given_back,
}


class FakeCore:
    """A core of which every method does `act`."""

    def __init__(self, act: Callable[..., None]) -> None:
        for name in (
            "leaves_out",
            "new_channel",
            "on_acquire",
            "on_given_back",
            "on_read",
            "on_receive",
            "on_release",
            "on_send",
            "on_write",
        ):
            setattr(self, name, act)


@pytest.fixture
def handler(request: pytest.FixtureRequest) -> Iterator[None]:
    previous = signal.signal(signal.SIGINT, request.param)
    yield
    runtime.deactivate()
    runtime._faults.clear()
    signal.signal(signal.SIGINT, previous)


@pytest.mark.parametrize("handler", HANDLERS.values(), ids=HANDLERS, indirect=True)
@pytest.mark.parametrize("entry", ENTRIES.values(), ids=ENTRIES)
def test_what_a_signal_handler_raises_reaches_the_program(
    handler: None, entry: Callable[[], object]
) -> None:
    runtime.activate(cast(Core, FakeCore(CORE["interrupted"])))
    with pytest.raises(TimedOut):
        entry()
    assert not runtime.faults()


@pytest.mark.parametrize("handler", [time_out], indirect=True)
@pytest.mark.parametrize("entry", ENTRIES.values(), ids=ENTRIES)
def test_a_fault_of_frayed_is_only_recorded(
    handler: None, entry: Callable[[], object]
) -> None:
    runtime.activate(cast(Core, FakeCore(CORE["broken"])))
    entry()
    assert "frayed's own" in runtime.faults()[0]


# What frayed does reads no more than Python would, so an `OSError` is not its own.
# Another thread can set one in this one, which leaves no frame behind.
@pytest.mark.parametrize("error", [TimeoutError, PermissionError])
@pytest.mark.parametrize("entry", ENTRIES.values(), ids=ENTRIES)
def test_an_os_error_is_passed_on(
    error: type[OSError], entry: Callable[[], object]
) -> None:
    def interrupted(*args: object) -> None:
        raise error

    runtime.activate(cast(Core, FakeCore(interrupted)))
    try:
        with pytest.raises(error):
            entry()
        assert not runtime.faults()
    finally:
        runtime.deactivate()


# frayed looks for a handler while a test can have replaced any of these.
@pytest.mark.parametrize(
    "function",
    ["sys._getframe", "sys.exception", "signal.getsignal", "signal.valid_signals"],
)
@pytest.mark.parametrize("entry", ENTRIES.values(), ids=ENTRIES)
def test_what_a_test_puts_in_place_of_a_function_is_not_called(
    function: str, entry: Callable[[], object], monkeypatch: pytest.MonkeyPatch
) -> None:
    def replaced(*args: object) -> None:
        raise AssertionError("called by frayed")

    runtime.activate(cast(Core, FakeCore(CORE["broken"])))
    try:
        with monkeypatch.context() as patch:
            patch.setattr(function, replaced)
            entry()
        # The fault of the core is recorded, and none from a call of what was put there.
        faults = runtime.faults()
        assert faults and not any("called by frayed" in fault for fault in faults)
    finally:
        runtime.deactivate()
        runtime._faults.clear()


class CustomError(Exception):
    pass


def test_an_exception_that_frayed_does_not_define_is_passed_on() -> None:
    # Such as one that another thread sets to interrupt this one. No frame shows that.
    def interrupted(*args: object) -> None:
        raise CustomError

    runtime.activate(cast(Core, FakeCore(interrupted)))
    try:
        with pytest.raises(CustomError):
            runtime.written(None, "x", 0)
    finally:
        runtime.deactivate()


def test_a_give_back_without_stack_left_is_no_fault() -> None:
    def too_deep(*args: object) -> None:
        raise RecursionError

    runtime.activate(cast(Core, FakeCore(too_deep)))
    try:
        runtime.given_back()
        assert not runtime.faults()
    finally:
        runtime.deactivate()


def test_a_fault_with_a_text_leaves_what_the_program_handles_alone() -> None:
    # An import inside an `except` block, for example.
    try:
        raise CustomError
    except CustomError:
        runtime.record_fault("not analysed")
    assert runtime.faults() == ["not analysed"]
    runtime._faults.clear()


def test_frayed_runs_no_code_of_the_program_to_look_at_an_object() -> None:
    class Meta(type):
        def __getattribute__(cls, name: str) -> Any:
            raise CustomError(name)

        def __eq__(cls, other: object) -> bool:
            raise CustomError

        def __hash__(cls) -> int:
            raise CustomError

    class Key(metaclass=Meta):
        pass

    class Plain(metaclass=Meta):
        n = 0

    class Cache(dict, metaclass=Meta):  # type: ignore[type-arg]
        pass

    runtime.activate(create_core())
    try:
        box, cache, key = Plain(), Cache(), Key()
        runtime.attribute(box, "n", -1, 0).n = runtime.seen(box, "n", 0).n
        runtime.attribute(box, "n", 0, 0).n += 1
        # Nothing has this name, so frayed looks for a `__getattr__`.
        assert runtime.seen(box, "unset", 0) is box
        runtime.item(cache, "__setitem__", -1, 0)[key] = 1
        assert runtime.seen_in(key, cache, 0) == (cache, key)
        runtime.seen_item(cache, key, 0)
        runtime.method(cache, "pop", 0).pop(key)
        assert not runtime.faults()
    finally:
        runtime.deactivate()


def test_a_class_attribute_that_disappears_is_no_fault_of_frayed() -> None:
    class Vanishing(str):
        """A name in a class that another thread removes between two looks at it."""

        looks = 0
        __hash__ = str.__hash__

        def __eq__(self, other: object) -> bool:
            Vanishing.looks += 1
            if Vanishing.looks == 2:
                delattr(Box, "n")
            return str.__eq__(self, other)

    Box = type("Box", (), {Vanishing("n"): 0})
    box = Box()
    box.__dict__["n"] = 1
    Vanishing.looks = 0
    assert runtime._is_plain(box, "n")

from collections.abc import Callable
from textwrap import dedent
from typing import Any

import pytest

from frayed import runtime

pytest_plugins = ["pytester"]

type Run = Callable[..., pytest.RunResult]

# The `consecutive` lines of a run whose first fault inside frayed is an event that was
# lost for want of stack
LOST = ["*The analysis is incomplete*", "an event was lost at the recursion limit"]


# Built in and no `OSError`: only how it was raised tells that it isn't frayed's.
class TimedOut(Exception):
    pass


TimedOut.__module__ = "builtins"


def as_frayed(source: str) -> dict[str, Any]:
    """Run `source` as if it were frayed's own code, to make faults that are its own."""
    names: dict[str, Any] = {}
    exec(compile(source, runtime.__file__, "exec"), names)
    return names


THREADS = '''
import threading, time

def together(*targets, pause=0):
    """Run each target in a thread. With a pause, they never overlap."""
    threads = [threading.Thread(target=target) for target in targets]
    for thread in threads:
        thread.start()
        time.sleep(pause)
    for thread in threads:
        thread.join()
'''


@pytest.fixture
def run(pytester: pytest.Pytester) -> Run:
    """Run a test file against a module `app`, in a process of its own.

    A run in which frayed did not start, or missed something, fails the test unless
    that is what the test is about.
    """

    def run(
        app: str,
        test: str,
        *options: str,
        frayed: bool = True,
        incomplete: bool = False,
        timeout: float | None = None,
    ) -> pytest.RunResult:
        files = {
            "app": dedent(app),
            "test_app": f"import app, pytest\n{THREADS}\n{dedent(test)}",
        }
        pytester.makepyfile(**files)
        flags = ["--frayed"] if frayed else []
        # With a time limit, a run that hangs fails the test instead of the session.
        result = pytester.runpytest_subprocess(
            "-p", "no:xdist", *flags, *options, timeout=timeout
        )
        if not incomplete:
            result.stdout.no_fnmatch_line("*The analysis is incomplete*")
        return result

    return run

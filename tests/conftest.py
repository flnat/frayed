import os
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from textwrap import dedent
from typing import Any

import pytest

from frayed import runtime

pytest_plugins = ["pytester"]

type Run = Callable[..., pytest.RunResult]

# A fault in frayed can make a program hang, or take memory without end. On a laptop, no
# test needs more than 15 s and 500 MB.
MOST_SECONDS = 120
MOST_MEMORY = 2 * 2**30


def pytest_configure(config: pytest.Config) -> None:
    if hasattr(config, "workerinput") or shutil.which("ps") is None:
        return  # the first process looks after its workers as well
    script = str(Path(__file__).with_name("memory_limit.py"))
    command = [sys.executable, "-I", script, str(os.getpid()), str(MOST_MEMORY)]
    watcher = subprocess.Popen(command)

    def stop() -> None:
        watcher.kill()
        watcher.wait()

    config.add_cleanup(stop)


@pytest.fixture
def pytester(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> pytest.Pytester:
    """A program that hangs fails its test, and doesn't stop the session."""
    start = pytester.run

    def run(
        *command: Any, timeout: float | None = None, **options: Any
    ) -> pytest.RunResult:
        return start(*command, timeout=timeout or MOST_SECONDS, **options)

    monkeypatch.setattr(pytester, "run", run)
    return pytester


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
import os, select, threading, time

def together(*targets, pause=0):
    """Run each target in a thread. With a pause, they never overlap: each starts once
    the one before has finished, or after the pause if that one waits for something.
    So make it long, unless a target does wait: a busy machine can hold one up.
    A pipe tells, because frayed doesn't take what is sent there for an order.
    """
    if not pause:
        threads = [threading.Thread(target=target) for target in targets]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        return
    pipes = [os.pipe() for _ in targets]

    def finish(target, end):
        try:
            target()
        finally:
            os.write(end, b".")

    threads = [
        threading.Thread(target=finish, args=(target, end))
        for target, (_, end) in zip(targets, pipes)
    ]
    for number, thread in enumerate(threads):
        if number:
            select.select([pipes[number - 1][0]], [], [], pause)
        thread.start()
    for thread in threads:
        thread.join()
    for pipe in pipes:
        for end in pipe:
            os.close(end)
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

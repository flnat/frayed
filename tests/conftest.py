from collections.abc import Callable
from textwrap import dedent

import pytest

pytest_plugins = ["pytester"]

type Run = Callable[..., pytest.RunResult]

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
    """Run a test file against a module `app`, in a process of its own."""

    def run(
        app: str, test: str, *options: str, frayed: bool = True
    ) -> pytest.RunResult:
        files = {
            "app": dedent(app),
            "test_app": f"import app, pytest\n{THREADS}\n{dedent(test)}",
        }
        pytester.makepyfile(**files)
        flags = ["--frayed"] if frayed else []
        return pytester.runpytest_subprocess("-p", "no:xdist", *flags, *options)

    return run

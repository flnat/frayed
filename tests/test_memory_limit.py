import os
import signal
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).with_name("memory_limit.py")


def test_only_a_process_that_takes_too_much_is_killed(
    capfd: pytest.CaptureFixture[str],
) -> None:
    """The large one is started by a process between, as pytest starts a program."""
    take = "import time; taken = b'x' * {} * 2**20; time.sleep(60)"
    between = "import subprocess, sys; sys.exit(subprocess.call(sys.argv[1:]))"
    python = [sys.executable, "-I", "-c"]
    small = subprocess.Popen([*python, take.format(1)])
    large = subprocess.Popen([*python, between, *python, take.format(300)])
    limit = [str(os.getpid()), str(250 * 2**20)]
    watcher = subprocess.Popen([sys.executable, "-I", SCRIPT, *limit])
    try:
        assert large.wait(30) == 256 - signal.SIGKILL
        assert small.poll() is None
    finally:
        for process in (watcher, small, large):
            process.kill()
            process.wait()
    assert "of the tests: it took 3" in capfd.readouterr().err

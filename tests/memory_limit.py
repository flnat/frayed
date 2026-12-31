"""Stops what a test run has started before it takes all the memory of the computer.

`conftest.py` runs this as `python -I memory_limit.py <pid> <bytes>`. macOS can't limit
the memory of a process, so this looks at all that come from `pid` twice a second, and
kills those that are above. It ends with `pid`.
"""

import contextlib
import os
import signal
import subprocess
import sys
import time


def processes() -> dict[int, tuple[int, int]]:
    """The parent and the memory in bytes of each process."""
    command = ["ps", "-axo", "pid=,ppid=,rss="]
    lines = subprocess.run(command, capture_output=True, text=True).stdout.splitlines()
    rows = [[int(n) for n in line.split()] for line in lines]
    return {pid: (parent, size * 1024) for pid, parent, size in rows}


def comes_from(pid: int, root: int, rows: dict[int, tuple[int, int]]) -> bool:
    while pid in rows and pid != root:
        pid = rows[pid][0]
    return pid == root


def main(root: int, limit: int) -> None:
    while os.getppid() == root:
        rows = processes()
        for pid, (_, size) in rows.items():
            if size > limit and comes_from(pid, root, rows):
                with contextlib.suppress(ProcessLookupError):  # it has ended by itself
                    os.kill(pid, signal.SIGKILL)
                message = (
                    f"\nKilled process {pid} of the tests: it took {size >> 20} MB\n"
                )
                sys.stderr.write(message)
                sys.stderr.flush()
        time.sleep(0.5)


if __name__ == "__main__":
    main(int(sys.argv[1]), int(sys.argv[2]))

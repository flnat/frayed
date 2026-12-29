"""A pytest plugin that records which threads run the lines that a fix changed.

check.py --lines loads it next to bench_probe.py, on the commit before the fix, inside
the container. It looks for no races. Watching lines slows the faulty code and so
changes its timing, which is why the normal runs do without it.

Two threads run at the same time if both were alive at one moment. That follows from how
a test starts and joins its threads. Whether two threads were between their first and
last changed line at one moment is recorded too, but depends on timing.
"""

import json
import os
import re
import subprocess
import sys
import threading
import time
import types
from pathlib import Path

import pytest

TOOL = 3  # sys.monitoring: bench_probe.py has 4
CONFIG = json.loads(os.environ["BENCH_LINES"])  # root, before, after, faulty
ROOT = CONFIG["root"]
TARGETS = {
    (os.path.join(ROOT, name.split("::")[0]), name.split("::")[1]): name
    for name in CONFIG["faulty"]
}
Span = tuple[float, float]


def changed(path: str) -> set[int]:
    """The lines of the old file that the fix changed. Where it only added lines, the
    two around the place."""
    diff = subprocess.run(
        ["git", "-C", "/work/after", "diff", "-U0", "--no-ext-diff", "--no-textconv"]
        + [CONFIG["before"], CONFIG["after"], "--", path],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    lines: set[int] = set()
    for first, count in re.findall(r"(?m)^@@ -(\d+)(?:,(\d+))? ", diff):
        start, length = int(first), int(count or 1)
        lines |= set(range(start, start + length)) if length else {start, start + 1}
    return lines


def target(code: types.CodeType) -> str | None:
    """The faulty function that a code object is, or is a lambda or generator of."""
    return TARGETS.get((code.co_filename, code.co_qualname.split(".<locals>.<")[0]))


def faulty_lines() -> dict[str, set[int]]:
    """The changed lines of each faulty function, whether a test runs them or not."""
    found: dict[str, set[int]] = {name: set() for name in CONFIG["faulty"]}
    for path in {name.split("::")[0] for name in CONFIG["faulty"]}:
        file = os.path.join(ROOT, path)
        codes = [compile(Path(file).read_bytes(), file, "exec", dont_inherit=True)]
        while codes:
            code = codes.pop()
            codes += [c for c in code.co_consts if isinstance(c, types.CodeType)]
            if name := target(code):
                lines = {line for _, _, line in code.co_lines() if line}
                if not code.co_name.startswith("<"):
                    lines.discard(code.co_firstlineno)  # where the function is defined
                found[name] |= lines & changed(path)
    return found


LINES = faulty_lines()
lock = threading.Lock()
local = threading.local()
threads: list[threading.Thread] = []  # those that ran a faulty line, by number
moments: list[list[float]] = []  # when each of them did: first and last, or all
runs: dict[tuple[str, int], set[int]] = {}
born: dict[threading.Thread, float] = {}
died: dict[threading.Thread, float] = {}
names: dict[types.CodeType, str] = {}


def on_start(code: types.CodeType, offset: int) -> object:
    if name := target(code):
        names[code] = name
        sys.monitoring.set_local_events(TOOL, code, sys.monitoring.events.LINE)
    return sys.monitoring.DISABLE


def on_line(code: types.CodeType, line: int) -> object:
    name = names[code]
    if line not in LINES[name]:
        return sys.monitoring.DISABLE
    now = time.monotonic()
    with lock:
        if not hasattr(local, "number"):
            local.number = len(threads)
            threads.append(threading.current_thread())
            moments.append([])
        times = moments[local.number]
        # For a thread with a known life, the first and last moment are enough.
        if len(times) == 2 and threads[local.number] in born:
            times[1] = now
        else:
            times.append(now)
        runs.setdefault((name, line), set()).add(local.number)
    return None


def most_at_once(numbers: set[int], spans: dict[int, Span]) -> int:
    """The most of these threads that were there at one moment.

    A thread with a span is there from its start to its end. One without, such as the
    main thread, which outlives all others and only sets up and cleans up around them,
    is there only at the moments at which it ran a faulty line.
    """
    with_span = [spans[n] for n in numbers if n in spans]
    moments_of_others = [m for n in numbers if n not in spans for m in moments[n]]
    there = [sum(a <= start <= b for a, b in with_span) for start, _ in with_span]
    there += [1 + sum(a <= m <= b for a, b in with_span) for m in moments_of_others]
    return max(there, default=0)


bootstrap = threading.Thread._bootstrap_inner  # type: ignore[attr-defined]


def timed_bootstrap(thread: threading.Thread) -> None:
    born[thread] = time.monotonic()
    try:
        bootstrap(thread)
    finally:
        died[thread] = time.monotonic()


threading.Thread._bootstrap_inner = timed_bootstrap  # type: ignore[attr-defined]
sys.monitoring.use_tool_id(TOOL, "frayed-bench-lines")
sys.monitoring.register_callback(TOOL, sys.monitoring.events.PY_START, on_start)
sys.monitoring.register_callback(TOOL, sys.monitoring.events.LINE, on_line)
sys.monitoring.set_events(TOOL, sys.monitoring.events.PY_START)


def pytest_unconfigure(config: pytest.Config) -> None:
    # The interpreter empties this module while it shuts down.
    sys.monitoring.set_events(TOOL, sys.monitoring.events.NO_EVENTS)
    for code in names:
        sys.monitoring.set_local_events(TOOL, code, sys.monitoring.events.NO_EVENTS)
    end = time.monotonic()
    alive: dict[int, Span] = {
        number: (born[thread], died.get(thread, end))
        for number, thread in enumerate(threads)
        if thread in born
    }
    inside: dict[int, Span] = {
        number: (moments[number][0], moments[number][-1]) for number in alive
    }
    everybody = set(range(len(threads)))
    functions = {}
    for name, lines in LINES.items():
        ran = {line: runs.get((name, line), set()) for line in sorted(lines)}
        functions[name] = {
            "changed": sorted(lines),
            "never": [line for line, who in ran.items() if not who],
            "by_two": [n for n, who in ran.items() if most_at_once(who, alive) > 1],
        }
    result = {
        "threads": len(threads),
        "at_once": most_at_once(everybody, alive),
        "inside": most_at_once(everybody, inside),
        "functions": functions,
    }
    print("\nBENCH-LINES " + json.dumps(result), file=sys.__stdout__, flush=True)

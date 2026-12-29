"""A pytest plugin that records which threads run the functions a fix changed.

It only shows that an entry's test reaches the faulty code. It looks for no races.
"""

import json
import os
import sys
import threading
import types

import pytest

TOOL = 4  # sys.monitoring: not an id that debuggers or coverage take
CONFIG = json.loads(os.environ["BENCH_PROBE"])
TARGETS = {
    (os.path.join(CONFIG["root"], name.split("::")[0]), name.split("::")[1]): name
    for name in CONFIG["functions"]
}

# A constructor run by the thread that sets the test up says nothing about threads,
# so it only counts when the fix changed nothing but constructors.
ONLY_CONSTRUCTORS = all(name.endswith(".__init__") for name in TARGETS.values())

lock = threading.Lock()
local = threading.local()
numbers: list[None] = []
threads: set[int] = set()
runs: dict[str, set[int]] = {}
tests: dict[str, str] = {}


def on_start(code: types.CodeType, offset: int) -> object:
    name = TARGETS.get((code.co_filename, code.co_qualname))
    if name is None:
        return sys.monitoring.DISABLE
    with lock:
        # Thread identifiers are reused once a thread ends, so number them.
        if not hasattr(local, "number"):
            local.number = len(numbers)
            numbers.append(None)
        runs.setdefault(name, set()).add(local.number)
        if ONLY_CONSTRUCTORS or not name.endswith(".__init__"):
            threads.add(local.number)
    return None


sys.monitoring.use_tool_id(TOOL, "frayed-bench")
sys.monitoring.register_callback(TOOL, sys.monitoring.events.PY_START, on_start)
sys.monitoring.set_events(TOOL, sys.monitoring.events.PY_START)


def pytest_runtest_logreport(report: pytest.TestReport) -> None:
    if report.when == "call" or report.outcome != "passed":
        tests.setdefault(f"{report.nodeid} [{report.when}]", report.outcome)


def pytest_unconfigure(config: pytest.Config) -> None:
    # The interpreter empties this module while it shuts down.
    sys.monitoring.set_events(TOOL, sys.monitoring.events.NO_EVENTS)
    result = {
        "gil": sys._is_gil_enabled(),
        "tests": tests,
        "threads": len(threads),
        "functions": {name: sorted(who) for name, who in sorted(runs.items())},
    }
    print("\nBENCH-RESULT " + json.dumps(result), file=sys.__stdout__, flush=True)

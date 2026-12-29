"""A pytest plugin that tells score.py what a run showed, on one line.

frayed turns each race it reports into text, after it has dropped those marked
`# frayed: ignore`. This takes the races at that point, with all three places. It
reaches into frayed: the setup check of score.py fails if that stops working.

It also counts the threads that ended with an exception. pytest only warns about them,
and a project can silence that warning or bring its own hook, so this takes them where
`threading` hands each one to whatever hook there is.
"""

import json
import os
import sys
import threading
from collections.abc import Callable

import pytest

ROOT = os.environ["BENCH_ROOT"]
TEXT = 2000  # characters of an error that are handed on
# Each race once, as its three places, in the order found.
races: dict[tuple[tuple[str, int, str], ...], None] = {}
# How each test ended, by name and phase. A subtest reports under the name of its test,
# so the first that did not pass stays.
tests: dict[str, str] = {}
# The threads that ended with an exception.
thread_errors: list[str] = []


def watch_threads() -> None:
    """Note every `threading.Thread` made from now on that ends with an exception."""
    make = threading._make_invoke_excepthook  # type: ignore[attr-defined]

    def watched() -> Callable[[threading.Thread], None]:
        invoke = make()

        def noted(thread: threading.Thread) -> None:
            kind, error, _ = sys.exc_info()
            # A thread may end itself with `sys.exit`, which `threading` ignores too.
            if kind is not None and not issubclass(kind, SystemExit):
                try:
                    text = f"{kind.__name__}: {error}"
                except Exception:  # the error cannot even be turned into text
                    text = kind.__name__
                thread_errors.append(text[:TEXT])
            invoke(thread)

        return noted

    threading._make_invoke_excepthook = watched  # type: ignore[attr-defined]


watch_threads()  # as soon as this is loaded, before anything of the project runs


def pytest_configure(config: pytest.Config) -> None:
    # Imported here: at the top, pytest would not yet have prepared frayed for its
    # assert rewriting, and would warn, which a project may turn into an error.
    from frayed.core.events import Race
    from frayed.report import Report
    from frayed.rewrite import sites

    describe = Report._describe

    def recording(self: Report, race: Race) -> str:
        used = map(sites.get, (race.start, race.end, race.other))
        races[
            tuple((os.path.relpath(s.file, ROOT), s.line, s.function) for s in used)
        ] = None
        return describe(self, race)

    Report._describe = recording  # type: ignore[method-assign]


def pytest_runtest_logreport(report: pytest.TestReport) -> None:
    name = f"{report.nodeid} [{report.when}]"
    if report.when == "call" or report.outcome != "passed":
        if tests.get(name, "passed") == "passed":
            tests[name] = report.outcome


def pytest_unconfigure(config: pytest.Config) -> None:
    from frayed import runtime

    session = config.pluginmanager.get_plugin("frayed-session")
    assert session, "frayed is not active"
    analysed = session.finder.analysed
    faults = runtime.faults()
    result = {
        "gil": sys._is_gil_enabled(),
        "tests": tests,
        "races": list(races),
        "reports": len(session.report.races),
        "analysed": sorted(os.path.relpath(file, ROOT) for file in analysed),
        "too_early": session.too_early,
        "errors": len(faults),
        # A traceback says at its end what happened.
        "first_error": faults[0][-TEXT:] if faults else "",
        "thread_errors": len(thread_errors),
        "first_thread_error": thread_errors[0] if thread_errors else "",
    }
    print("\nBENCH-SCORE " + json.dumps(result), file=sys.__stdout__, flush=True)

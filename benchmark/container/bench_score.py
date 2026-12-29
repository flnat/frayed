"""A pytest plugin that hands the races frayed reports to score.py, on one line.

frayed turns each race it reports into text, after it has dropped those marked
`# frayed: ignore`. This takes the races at that point, with all three places. It
reaches into frayed: the setup check of score.py fails if that stops working.
"""

import json
import os
import sys

import pytest

ROOT = os.environ["BENCH_ROOT"]
# Each race once, as its three places, in the order found.
races: dict[tuple[tuple[str, int, str], ...], None] = {}
tests: dict[str, str] = {}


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
    if report.when == "call" or report.outcome != "passed":
        tests.setdefault(f"{report.nodeid} [{report.when}]", report.outcome)


def pytest_unconfigure(config: pytest.Config) -> None:
    from frayed import runtime

    session = config.pluginmanager.get_plugin("frayed-session")
    assert session, "frayed is not active"
    analysed = session.finder.analysed
    result = {
        "gil": sys._is_gil_enabled(),
        "tests": tests,
        "races": list(races),
        "reports": len(session.report.races),
        "analysed": sorted(os.path.relpath(file, ROOT) for file in analysed),
        "too_early": session.too_early,
        "errors": len(runtime.faults()),
    }
    print("\nBENCH-SCORE " + json.dumps(result), file=sys.__stdout__, flush=True)

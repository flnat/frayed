"""The pytest plugin. Without `--frayed` it only adds its options."""

import traceback
from argparse import Namespace
from collections.abc import Generator

import pytest

_NAME = "frayed-session"


def pytest_addoption(parser: pytest.Parser) -> None:
    group = parser.getgroup("frayed", "thread-safety bugs")
    group.addoption(
        "--frayed", action="store_true", help="Look for races while the tests run."
    )
    group.addoption(
        "--frayed-report",
        choices=["fail", "warn"],
        default="fail",
        help="Fail the tests that race (default), or only list the races.",
    )
    parser.addini(
        "frayed_packages",
        "Packages to analyse. Default: everything under the root directory.",
        type="args",
        default=[],
    )


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_load_initial_conftests(
    early_config: pytest.Config,
) -> Generator[None]:
    # As early as possible, so that user code imports the tracked classes.
    if early_config.known_args_namespace.frayed:
        _start(early_config, early_config.known_args_namespace)
    return (yield)


@pytest.hookimpl(tryfirst=True)
def pytest_configure(config: pytest.Config) -> None:
    # pytest-xdist workers learn about the option only here.
    if config.option.frayed and not config.pluginmanager.has_plugin(_NAME):
        _start(config, config.option)


def _start(config: pytest.Config, options: Namespace) -> None:
    try:
        from frayed.session import Session

        session = Session(config, warn_only=options.frayed_report == "warn")
    except pytest.UsageError:
        # A setting of the user's that pytest refuses, which stops the run as always.
        raise
    except Exception:
        # The tests run without frayed, and the summary says so.
        not_started = _NotStarted(traceback.format_exc())
        config.pluginmanager.register(not_started, _NAME)
        return
    config.pluginmanager.register(session, _NAME)
    config.add_cleanup(session.stop)


class _NotStarted:
    """Takes the session's place if frayed could not start."""

    def __init__(self, fault: str) -> None:
        self.fault = fault

    def pytest_terminal_summary(
        self, terminalreporter: pytest.TerminalReporter
    ) -> None:
        terminalreporter.section("frayed")
        terminalreporter.write_line(
            "The analysis is incomplete: frayed could not start. This is why:",
            red=True,
        )
        terminalreporter.write_line(self.fault)

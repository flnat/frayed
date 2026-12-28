"""One pytest run with `--frayed`."""

import os
import sys
from collections.abc import Generator
from typing import Any

import pytest

from frayed import runtime, sync
from frayed.core import create_core
from frayed.report import Report
from frayed.rewrite.hook import Finder, Scope

OUTSIDE = "outside a test"


class Session:
    def __init__(self, config: pytest.Config, warn_only: bool) -> None:
        self.warn_only = warn_only
        self.report = Report(config.rootpath)
        # From pytest-xdist workers
        self.faults: list[str] = []
        self.core = create_core()
        scope = Scope(config.rootpath, config.getini("frayed_packages"))
        self.finder = Finder(scope, self.core, config)
        self.too_early = self.finder.imported_too_early()
        self.patches = sync.install()
        runtime.activate(self.core)
        sys.meta_path.insert(0, self.finder)
        if hasattr(os, "register_at_fork"):
            # A child gets the locks as they are, and another thread may hold the one
            # that faults are recorded with.
            os.register_at_fork(after_in_child=runtime.deactivate)

    def stop(self) -> None:
        runtime.deactivate()
        # After Ctrl-C or `pytest.exit` no test has ended, and objects still wait. Their
        # finalizers have to run now: while Python shuts down, much of it is gone.
        try:
            self.core.close()
        except Exception:
            runtime.record_fault()
        if self.finder in sys.meta_path:
            sys.meta_path.remove(self.finder)
        self.patches.undo()

    @pytest.hookimpl(wrapper=True, tryfirst=True)
    def pytest_runtest_setup(self, item: pytest.Item) -> Generator[None]:
        return (yield from self._phase(item, "setup"))

    @pytest.hookimpl(wrapper=True, tryfirst=True)
    def pytest_runtest_call(self, item: pytest.Item) -> Generator[None]:
        return (yield from self._phase(item, "call"))

    @pytest.hookimpl(wrapper=True, tryfirst=True)
    def pytest_runtest_teardown(self, item: pytest.Item) -> Generator[None]:
        try:
            return (yield from self._phase(item, "teardown"))
        finally:
            try:
                self.core.end_test()
            except Exception:
                runtime.record_fault()

    def _phase(self, item: pytest.Item, phase: str) -> Generator[None]:
        try:
            result = yield
        except BaseException:
            if text := self._races(item.nodeid):
                item.add_report_section(phase, "frayed", text)
            raise
        text = self._races(item.nodeid)
        if text and not self.warn_only:
            pytest.fail(text, pytrace=False)
        return result

    def _races(self, test: str) -> str:
        try:
            races = self.report.add(self.core.take_races(), test)
            return "\n\n".join(f"frayed: {race}" for race in races)
        except Exception:
            runtime.record_fault()
            return ""

    def pytest_sessionfinish(self, session: pytest.Session) -> None:
        self._races(OUTSIDE)
        # Only pytest-xdist workers have this. The main process prints the summary.
        output = getattr(session.config, "workeroutput", None)
        if output is not None:
            output["frayed"] = {
                "races": self.report.export(),
                "analysed": sorted(self.finder.analysed),
                "skipped": sorted(self.finder.skipped),
                "too_early": self.too_early,
                "faults": runtime.faults(),
            }

    @pytest.hookimpl(optionalhook=True)
    def pytest_testnodedown(self, node: Any) -> None:
        # A worker that crashed has no output.
        output = getattr(node, "workeroutput", {}).get("frayed")
        if output is None:
            self.faults.append(f"No results from worker {node.gateway.id}.")
            return
        self.report.merge(output["races"])
        self.finder.analysed.update(output["analysed"])
        self.finder.skipped.update(output["skipped"])
        self.too_early = sorted({*self.too_early, *output["too_early"]})
        self.faults += output["faults"]

    def pytest_terminal_summary(
        self, terminalreporter: pytest.TerminalReporter
    ) -> None:
        write = terminalreporter.write_line
        terminalreporter.section("frayed")
        seen = [tests for _, tests in self.report.races.values()]
        # Failed tests already show their races.
        if self.warn_only or any(OUTSIDE in tests for tests in seen):
            for line in self.report.summary():
                write(line)
        races, modules = len(seen), len(self.finder.analysed)
        write(f"{races} race(s) found, {modules} module(s) analysed")
        if skipped := ", ".join(sorted(self.finder.skipped)):
            write(
                "Test files skipped, because this version of pytest has changed its"
                f" assert rewriter: {skipped}",
                yellow=True,
            )
        if self.too_early:
            write(f"Not analysed, imported too early: {', '.join(self.too_early)}")
        if faults := [*runtime.faults(), *self.faults]:
            write(
                f"The analysis is incomplete: {len(faults)} error(s) inside frayed."
                " This is the first:",
                red=True,
            )
            write(faults[0])

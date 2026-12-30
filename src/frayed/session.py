"""One pytest run with `--frayed`."""

import os
import sys
from collections.abc import Callable, Generator
from typing import Any

import pytest

from frayed import collector, runtime, sync
from frayed.core import create_core
from frayed.report import Report
from frayed.rewrite.hook import Finder, Scope

OUTSIDE = "outside a test"
LIMITED = (
    "Some dicts, lists and the like were not tracked, so their races are missed:"
    " frayed keeps only so much of what tests have dropped and it can't free yet,"
    " because freeing it could run code of your program."
)

# The sessions that are on. Python can't take back what it runs in the child of a fork,
# so that is one function of this module, which keeps no session once it has stopped.
_running: list[Session] = []


def _turn_off_in_the_child() -> None:
    for session in _running:
        session.turn_off()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_turn_off_in_the_child)


class Session:
    def __init__(self, config: pytest.Config, warn_only: bool) -> None:
        self.warn_only = warn_only
        self.report = Report(config.rootpath)
        # From pytest-xdist workers
        self.faults: list[str] = []
        self.limited = False
        self.core = create_core()
        scope = Scope(config.rootpath, config.getini("frayed_packages"))
        self.finder = Finder(scope, self.core, config)
        self.too_early = self.finder.imported_too_early()
        self.left_out: list[str] = []
        # Set at the end of a run whose pools started workers
        self.unseen_data: list[str] = []
        self.patches = sync.install()
        try:
            self.unseen = sorted(self.patches.unseen)
            self.restore = runtime.activate(self.core)
        except BaseException:
            # Nothing else would put back what was replaced, also in the program.
            self.patches.undo()
            raise
        sys.meta_path.insert(0, self.finder)
        # Whether this is the child of a fork, where frayed does nothing more.
        self.forked = False
        _running.append(self)

    def turn_off(self) -> None:
        """Stop in the child of a fork, also if pytest goes on there.

        What the core knows is of threads that the child didn't inherit.
        """
        self.forked = True
        runtime.deactivate()
        self._remove_finder()
        try:
            self.core.on_fork()
        except Exception:
            runtime.record_fault()
        # Last: with the usual threshold, a collection can start at once.
        collector.turn_off()

    def _remove_finder(self) -> None:
        sys.meta_path[:] = [f for f in sys.meta_path if f is not self.finder]

    def stop(self) -> None:
        _running.remove(self)
        runtime.deactivate()
        # After Ctrl-C or `pytest.exit` no test has ended, and objects still wait. Their
        # finalizers have to run now: while Python shuts down, much of it is gone. In
        # the child of a fork the core frees nothing, and makes sure that shutting down
        # doesn't either.
        try:
            self.core.close()
        except Exception:
            runtime.record_fault()
        # In a child, no run around this one is to be put back.
        if not self.forked:
            self.restore()
        self._remove_finder()
        self.patches.undo()

    @pytest.hookimpl(wrapper=True, tryfirst=True)
    def pytest_runtest_setup(self, item: pytest.Item) -> Generator[None]:
        try:
            if not self.forked:
                self.core.begin_test()
        except Exception:
            runtime.record_fault()
        return (yield from self._phase(item, "setup"))

    @pytest.hookimpl(wrapper=True, tryfirst=True)
    def pytest_runtest_call(self, item: pytest.Item) -> Generator[None]:
        return (yield from self._phase(item, "call"))

    @pytest.hookimpl(wrapper=True, tryfirst=True)
    def pytest_runtest_teardown(self, item: pytest.Item) -> Generator[None]:
        raised = True
        try:
            yield from self._phase(item, "teardown")
            raised = False
        finally:
            try:
                if not self.forked:
                    self.core.end_test()
            except Exception:
                runtime.record_fault()
            # What objects raise as they go here belongs to this test, and pytest has
            # collected its unraisable errors already. With `-W error` the plugin raises
            # them, which must not replace what the teardown raised, such as a
            # `pytest.exit`: pytest then collects them later.
            plugin = item.config.pluginmanager.get_plugin("unraisableexception")
            if plugin is not None and not raised:
                plugin.pytest_runtest_teardown(item)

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
        if self.forked:
            return ""
        try:
            races = self.report.add(self.core.take_races(), test)
            return "\n\n".join(f"frayed: {race}" for race in races)
        except Exception:
            runtime.record_fault()
            return ""

    def pytest_sessionfinish(self, session: pytest.Session) -> None:
        self._races(OUTSIDE)
        try:
            left_out = self.finder.left_out(self.too_early)
            self.left_out = sorted({*self.left_out, *left_out})
        except Exception:
            runtime.record_fault()
        if self.patches.used_a_pool:
            found = self.patches.unseen_data
            self.unseen_data = sorted({*self.unseen_data, *found})
        # Only pytest-xdist workers have this. The main process prints the summary.
        output = getattr(session.config, "workeroutput", None)
        if output is not None:
            output["frayed"] = {
                "races": self.report.export(),
                "analysed": sorted(self.finder.analysed),
                "skipped": sorted(self.finder.skipped),
                "too_early": self.too_early,
                "left_out": self.left_out,
                "unseen": self.unseen,
                "unseen_data": self.unseen_data,
                "limited": self.core.reached_a_limit(),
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
        self.left_out = sorted({*self.left_out, *output["left_out"]})
        self.unseen = sorted({*self.unseen, *output["unseen"]})
        self.unseen_data = sorted({*self.unseen_data, *output["unseen_data"]})
        self.faults += output["faults"]
        self.limited = self.limited or output["limited"]

    def _write_doubts(self, write: Callable[[str], None]) -> None:
        """Say which reports may be wrong."""
        more = 'See "Modules that are imported early" in frayed\'s guide.'
        if self.too_early:
            write(
                "Reports about code that uses them may be wrong, as frayed may not see"
                f" their locks. {more}"
            )
        if others := sorted({*self.unseen} - {*self.too_early}):
            write(
                "Reports about code that uses these may be wrong, as frayed can't see"
                f" every lock and queue that they have: {', '.join(others)}. {more}"
            )
        if self.unseen_data:
            write(
                "Reports about tasks of pools that use these may be wrong, as frayed"
                " can't see all that they keep for each thread:"
                f" {', '.join(self.unseen_data)}. {more}"
            )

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
        # Only a report can be wrong, so without one there is nothing to doubt.
        if seen:
            self._write_doubts(write)
        if self.left_out:
            write(f"Not analysed, loaded by another loader: {', '.join(self.left_out)}")
        if self.limited or self.core.reached_a_limit():
            write(LIMITED)
        if faults := [*runtime.faults(), *self.faults]:
            write(
                f"The analysis is incomplete: {len(faults)} error(s) inside frayed."
                " This is the first:",
                red=True,
            )
            write(faults[0])

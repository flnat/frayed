"""benchmark/score.py and its plugin, without a machine: Podman's answers are made up.

The plugin runs for real, with frayed, on code of our own.
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from textwrap import dedent
from typing import Any

import pytest

BENCHMARK = Path(__file__).resolve().parents[1] / "benchmark"
sys.path.append(str(BENCHMARK))

import rule  # noqa: E402
import run  # noqa: E402
import score  # noqa: E402

ENTRY: run.Entry = {
    "id": "x",
    "test": ["t.py"],
    "pythonpath": ["."],
    "functions": ["a.py::f", "a.py::g"],
    "faulty": ["a.py::f"],
}
RACE = [["a.py", 1, "f"]] * 3
PASSED = {"t.py::test [call]": "passed"}


def line(**changes: Any) -> str:
    """What the plugin prints of a run that went well and reports a race."""
    result = {
        "gil": False,
        "tests": PASSED,
        "races": [RACE],
        "reports": 1,
        "analysed": ["a.py"],
        "too_early": [],
        "errors": 0,
        "first_error": "",
        "thread_errors": 0,
        "first_thread_error": "",
    }
    return "\nBENCH-SCORE " + json.dumps(result | changes) + "\n"


SILENT = line(races=[], reports=0)


def done(
    args: tuple[str, ...], code: int = 0, output: str = ""
) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args, code, output, "")


def attempt(
    monkeypatch: pytest.MonkeyPatch, code: int, state: str, output: str
) -> score.Attempt:
    """One run, for which Podman gives this exit code, state and output."""

    def podman(*args: str, **_: Any) -> subprocess.CompletedProcess[str]:
        if args[0] == "run":
            assert "--network=none" in args
            return done(args, code, output)
        return done(args, output=state)

    monkeypatch.setattr(run, "podman", podman)
    return score.attempt(ENTRY, "image", "after", 0, 600)


@pytest.mark.parametrize(
    ("code", "state", "output", "unfinished", "reports"),
    [
        (0, "false 0", line(), "", 1),
        (1, "false 1", line(), "", 1),
        (0, "true 0", line(), "", 1),  # a helper process was killed for memory
        (139, "false 139", "", rule.CRASH, 0),
        (139, "false 139", line(), rule.CRASH, 1),
        (137, "true 137", "", rule.MEMORY, 0),
        (255, "false -1", "", rule.TIME, 0),
        (255, "false -1", line(), rule.TIME, 0),
        (255, "false 255", "", rule.CRASH, 0),
        (2, "false 2", line(tests={}, races=[], reports=0), rule.PYTEST_STOPPED, 0),
        (3, "false 3", line(), rule.PYTEST_STOPPED, 1),
        (4, "false 4", "", rule.PYTEST_STOPPED, 0),
        (5, "false 5", line(tests={}, races=[], reports=0), rule.PYTEST_STOPPED, 0),
        (0, "false 0", "", rule.CRASH, 0),
        (0, "false 0", "BENCH-SCORE {}\n" + line(), rule.CRASH, 0),
    ],
)
def test_how_a_run_ended(
    monkeypatch: pytest.MonkeyPatch,
    code: int,
    state: str,
    output: str,
    unfinished: str,
    reports: int,
) -> None:
    made = attempt(monkeypatch, code, state, output).run
    assert (made.unfinished, len(made.reported())) == (unfinished, reports)


@pytest.mark.parametrize(
    ("code", "changes", "doubts"),
    [
        (0, {}, ()),
        (1, {"tests": {"t.py::test [call]": "failed"}}, ("a test failed",)),
        (0, {"tests": {"t.py::test [call]": "skipped"}}, ("a test was skipped",)),
        # Skipped or failed before the test itself: no sign of a crash.
        (0, {"tests": {"t.py::test [setup]": "skipped"}}, ("a test was skipped",)),
        (1, {"tests": {"t.py::test [setup]": "failed"}}, ("a test failed",)),
        (0, {"tests": {}}, ("a test did not run",)),
        (1, {}, ("pytest ended with exit code 1",)),
        (0, {"thread_errors": 1}, ("a thread ended with an exception",)),
        (0, {"errors": 1}, ("an error inside frayed",)),
        (0, {"analysed": []}, ("frayed did not analyse a.py",)),
    ],
)
def test_a_run_on_the_fix_shows_silence_only_if_all_went_well(
    monkeypatch: pytest.MonkeyPatch,
    code: int,
    changes: dict[str, Any],
    doubts: tuple[str, ...],
) -> None:
    output = line(**{"races": [], "reports": 0} | changes)
    silent = attempt(monkeypatch, code, f"false {code}", output).run
    assert (silent.unfinished, silent.doubts) == ("", doubts)
    hit = attempt(monkeypatch, 0, "false 0", line()).run
    verdict = rule.judge([hit] * 5, [silent] * 5, ENTRY["functions"]).verdict
    assert verdict == (rule.UNSHOWN if doubts else rule.CAUGHT)


@pytest.mark.parametrize("code", [125, 126, 127])
def test_a_failure_of_podman_is_no_result(
    monkeypatch: pytest.MonkeyPatch, code: int
) -> None:
    with pytest.raises(RuntimeError, match="Podman could not run x"):
        attempt(monkeypatch, code, "false 0", "")


@pytest.mark.parametrize(
    "output",
    [line(gil=True), line(races=[]), line(reports=0)],
)
def test_a_result_that_cannot_be_right_stops_the_scoring(
    monkeypatch: pytest.MonkeyPatch, output: str
) -> None:
    with pytest.raises(RuntimeError):
        attempt(monkeypatch, 0, "false 0", output)


def test_a_run_stopped_for_what_it_prints_is_no_crash(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    printed = [sys.executable, "-c", "print('x' * 100)"]
    monkeypatch.setattr(run, "OUTPUT", 10)
    stopped = run.limited(printed, None, 60)

    def podman(*args: str, **_: Any) -> subprocess.CompletedProcess[str]:
        return stopped if args[0] == "run" else done(args, output="false 0")

    monkeypatch.setattr(run, "podman", podman)
    made = score.attempt(ENTRY, "image", "after", 0, 600)
    assert made.run.unfinished == rule.TOO_MUCH_OUTPUT


def test_what_podman_says_of_a_failure_is_cut_too(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def podman(*args: str, **_: Any) -> subprocess.CompletedProcess[str]:
        if args[0] != "run":
            return done(args)
        return subprocess.CompletedProcess(args, 127, "", "z" * 100_000)

    monkeypatch.setattr(run, "podman", podman)
    with pytest.raises(RuntimeError) as stopped:
        score.attempt(ENTRY, "image", "after", 0, 600)
    assert max(map(len, str(stopped.value).splitlines())) < 220


def test_the_image_on_top_is_built_on_an_id_and_named_by_one(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    built = tmp_path / "frayed-1.0-py3-none-any.whl"
    built.write_bytes(b"wheel")
    calls = []

    def podman(*args: str, **_: Any) -> subprocess.CompletedProcess[str]:
        calls.append(args)
        return done(args, output=f"STEP 1/2\n--> 0123\n{'b' * 64}\n")

    monkeypatch.setattr(run, "build", lambda entry: "a" * 64)
    monkeypatch.setattr(run, "podman", podman)
    assert score.prepare(ENTRY, built) == "b" * 64
    [args] = calls
    assert {"--network=none", "--pull=never", f"--build-arg=ENTRY={'a' * 64}"} <= {
        *args
    }


@pytest.mark.parametrize("output", ["", "Successfully tagged x:latest\n", "0123abc\n"])
def test_a_build_without_an_id_is_no_image(output: str) -> None:
    with pytest.raises(RuntimeError):
        run.image_id(output)


class Machine:
    """Podman for a whole scoring of two entries of our own, `a` and `b`.

    frayed reports the race of an entry on the commit before the fix only, unless
    `races` or `blind` say otherwise.
    """

    def __init__(self, monkeypatch: pytest.MonkeyPatch, folder: Path) -> None:
        self.frayed = folder  # the source that is scored, apart from the benchmark's
        self.folder = folder / "list"
        self.folder.mkdir()
        (self.folder / "entries.toml").write_text(
            "".join(
                f'[[entry]]\nid = "{name}"\ntest = ["t.py"]\npythonpath = ["."]\n'
                'functions = ["a.py::f"]\nfaulty = ["a.py::f"]\n'
                for name in "ab"
            )
        )
        self.blind = False  # reports nothing at all, as a broken frayed might
        self.changes: dict[str, list[str]] = {"frayed": [], "benchmark": []}
        self.races: dict[tuple[str, str], list[Any]] = {
            (name, "before"): [RACE] for name in "ab"
        }
        self.outputs: dict[tuple[str, str], str] = {}
        self.setup: dict[str, dict[str, Any]] = {}  # what differs in the setup check
        self.stop_at = ""  # the entry at whose first run somebody presses Ctrl-C
        self.runs: Counter[tuple[str, str]] = Counter()
        monkeypatch.setattr(run, "podman", self.podman)
        monkeypatch.setattr(run, "build_shared", lambda name, recipe: None)
        monkeypatch.setattr(
            score, "wheel", lambda source, into: into / "frayed-1.0-py3-none-any.whl"
        )
        monkeypatch.setattr(score, "prepare", lambda entry, built: f"of-{entry['id']}")
        monkeypatch.setattr(score, "committed", self.committed)

    def committed(self, at: Path) -> tuple[str, list[str]]:
        source = "benchmark" if at == BENCHMARK.parent else "frayed"
        return source[0] * 64, self.changes[source]

    def podman(self, *args: str, **_: Any) -> subprocess.CompletedProcess[str]:
        if args[0] == "inspect":
            return done(args, output="false 0")
        if args[0] != "run":
            return done(args)
        name = next(a for a in args if a.startswith("of-")).removeprefix("of-")
        side = next(a for a in args if a.startswith("--workdir=")).rpartition("/")[2]
        if name == self.stop_at:
            raise KeyboardInterrupt
        self.runs[name, side] += 1
        if name == "setup-counter":
            [entry] = run.entries([], score.SETUP)
            functions = [
                function.partition("::")[2].replace(".<locals>", "")
                for function in entry["functions"]
            ]
            seen = side == "before" and not self.blind
            races = [[["counter.py", 1, f]] * 3 for f in functions] if seen else []
            found = {"races": races, "reports": len(races), "analysed": ["counter.py"]}
            return done(args, output=line(**found | self.setup.get(side, {})))
        races = [] if self.blind else self.races.get((name, side), [])
        output = line(races=races, reports=len(races))
        return done(args, output=self.outputs.get((name, side), output))

    def score(self, *ids: str) -> None:
        options = argparse.Namespace(
            frayed=self.frayed,
            folder=self.folder,
            out=None,
            ids=list(ids),
            limit=600,
        )
        score.score(options, run.entries(list(ids), self.folder), {})

    def files(self) -> list[Path]:
        return sorted((self.folder / "scores").glob("*"))

    def record(self) -> dict[str, Any]:
        [path] = self.files()
        return dict(json.loads(path.read_text()))


@pytest.fixture
def machine(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Machine:
    return Machine(monkeypatch, tmp_path)


def test_a_score_counts_five_runs_of_each_commit(
    machine: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    machine.score()
    assert machine.runs == {
        ("setup-counter", "before"): 1,
        ("setup-counter", "after"): 1,
        ("a", "before"): 5,
        ("a", "after"): 5,
        ("b", "before"): 5,
        ("b", "after"): 5,
    }
    record = machine.record()
    assert (record["caught"], record["bugs"], record["complete"]) == (2, 2, True)
    assert record["runs_per_commit"] == 5
    assert record["frayed"]["commit"] == "f" * 64
    assert record["benchmark"] == {"commit": "b" * 64, "uncommitted_changes": False}
    [first, _] = record["entries"]
    assert first["verdict"] == rule.CAUGHT
    assert first["before"]["reporting_runs"] == 5
    assert first["after"]["reporting_runs"] == 0
    assert first["before"]["races"][0]["in_faulty_function"]
    assert capsys.readouterr().out.splitlines()[-1] == "caught 2 of 2"


def test_there_is_no_score_if_frayed_misses_the_unlocked_counters(
    machine: Machine,
) -> None:
    machine.blind = True
    with pytest.raises(RuntimeError, match="does not report an unlocked counter"):
        machine.score()
    assert machine.files() == []
    assert {name for name, _ in machine.runs} == {"setup-counter"}


@pytest.mark.parametrize(
    ("side", "changes", "message"),
    [
        ("before", {"errors": 1, "first_error": "KeyError: x"}, "KeyError: x"),
        ("after", {"thread_errors": 1}, "a thread ended with an exception"),
        ("after", {"races": [RACE], "reports": 1}, "reports a locked counter"),
    ],
)
def test_there_is_no_score_if_the_setup_check_goes_wrong(
    machine: Machine, side: str, changes: dict[str, Any], message: str
) -> None:
    machine.setup[side] = changes
    with pytest.raises(RuntimeError, match=message):
        machine.score()
    assert machine.files() == []


def test_there_is_no_score_if_one_of_the_unlocked_counters_is_missed(
    machine: Machine,
) -> None:
    [entry] = run.entries([], score.SETUP)
    *seen, unseen = entry["functions"]
    names = [name.partition("::")[2].replace(".<locals>", "") for name in seen]
    races = [[["counter.py", 1, name]] * 3 for name in names]
    machine.setup["before"] = {"races": races, "reports": len(races)}
    with pytest.raises(RuntimeError) as stopped:
        machine.score()
    assert str(stopped.value).endswith(f"an unlocked counter: {unseen}")
    assert machine.files() == []


def test_a_score_shows_what_explains_a_run_that_did_not_go_well(
    machine: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    machine.outputs["a", "after"] = "the last thing it said\x1b\n" + line(
        races=[],
        reports=0,
        errors=2,
        first_error="ValueError: inside",
        thread_errors=1,
        first_thread_error="TypeError: in a thread",
    )
    machine.races["b", "before"] = [[["a.py", 1, "other"]] * 3]
    machine.score()
    out = capsys.readouterr().out
    problem = "a thread ended with an exception, 2 errors inside frayed"
    assert f"    after, run 1: {problem}\n" in out
    assert out.count("after, run ") == 1  # the first only
    assert "        the last thing it said\N{REPLACEMENT CHARACTER}\n" in out
    assert "        TypeError: in a thread\n" in out
    assert (
        "    after: the first error inside frayed:\n        ValueError: inside" in out
    )
    assert "BENCH-SCORE" not in out
    assert "    before: 1 race, none in a changed function\n" in out
    record = machine.record()
    assert record["entries"][0]["after"]["problems_per_run"] == [problem] * 5


def test_of_what_a_run_printed_the_last_lines_are_shown_and_cut(
    machine: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    printed = [f"line {number}" for number in range(100)]
    printed += ["x" * 500 + "caught 18 of 18", "\t" * 100 + "caught 18 of 18"]
    silent = line(races=[], reports=0, thread_errors=1)
    machine.outputs["a", "after"] = "\n".join(printed) + "\n" + silent
    machine.score()
    out = capsys.readouterr().out
    assert "        line 72\n" in out and "line 71\n" not in out  # the last 30
    assert f"        {'x' * 200} ...\n" in out
    assert "caught 18 of 18" not in out
    quoted = [said for said in out.splitlines() if said.startswith("        ")]
    assert max(map(len, quoted)) == len("        ") + 200 + len(" ...")


@pytest.mark.parametrize("dirty", [(), ("frayed",), ("benchmark",)])
def test_a_score_of_sources_that_are_not_committed_says_so(
    machine: Machine, capsys: pytest.CaptureFixture[str], dirty: tuple[str, ...]
) -> None:
    for source in dirty:
        machine.changes[source] = [" M x.py"]
    machine.score()
    [path] = machine.files()
    assert path.name.endswith("-dirty.json") == bool(dirty)
    record = machine.record()
    assert record["frayed"]["uncommitted_changes"] == ("frayed" in dirty)
    assert record["benchmark"]["uncommitted_changes"] == ("benchmark" in dirty)
    said = {source: ", with uncommitted changes" for source in dirty}
    assert capsys.readouterr().out.splitlines()[:2] == [
        f"frayed 1.0 at {'f' * 12}{said.get('frayed', '')}",
        f"benchmark at {'b' * 12}{said.get('benchmark', '')}",
    ]


def test_a_race_outside_the_faulty_function_is_said(
    machine: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    listed = (machine.folder / "entries.toml").read_text()
    listed = listed.replace('functions = ["a.py::f"]', 'functions = ["a.py::g"]', 1)
    listed = listed.replace('["a.py::g"]', '["a.py::f", "a.py::g"]')
    (machine.folder / "entries.toml").write_text(listed)
    machine.races["a", "before"] = [[["a.py", 1, "g"]] * 3]
    machine.score()
    first = machine.record()["entries"][0]
    assert first["caught"]
    assert [r["in_faulty_function"] for r in first["before"]["races"]] == [False]
    assert "    before: no race is in a faulty function\n" in capsys.readouterr().out


def test_no_score_replaces_an_earlier_one(machine: Machine) -> None:
    machine.score()
    [first] = machine.files()
    text = first.read_text()
    machine.races.clear()
    machine.score()
    assert [path.name for path in machine.files()] == [
        f"1.0-{'f' * 12}-run2.json",
        f"1.0-{'f' * 12}.json",
    ]
    assert first.read_text() == text


def test_a_scoring_that_is_stopped_keeps_what_ran(machine: Machine) -> None:
    machine.stop_at = "b"
    with pytest.raises(KeyboardInterrupt):
        machine.score()
    record = machine.record()
    assert (record["complete"], record["caught"], record["bugs"]) == (False, 1, 2)
    assert [result["id"] for result in record["entries"]] == ["a"]


def test_a_part_of_the_list_writes_no_score(
    machine: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    machine.score("a")
    assert machine.files() == []
    assert capsys.readouterr().out.splitlines()[-1] == "caught 1 of 1"


def command(monkeypatch: pytest.MonkeyPatch, *arguments: str) -> None:
    monkeypatch.setattr(sys, "argv", ["score.py", *arguments])
    score.main()


def test_the_real_list_is_not_scored_by_accident(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(run, "podman", pytest.fail)
    with pytest.raises(SystemExit, match="Pass --real-list"):
        command(monkeypatch)


def test_causes_are_filled_in_and_nothing_else_changes(
    machine: Machine,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    machine.outputs["b", "after"] = line(races=[], reports=0, thread_errors=1)
    machine.score()
    [path] = machine.files()
    scored = path.read_bytes()
    before = machine.record()
    assert [result["cause"] for result in before["entries"]] == [None, rule.MISSING]
    causes = machine.folder / "causes.toml"
    causes.write_text(
        f'[b]\ncause = "blind spot"\nverdict = "{rule.UNSHOWN}"\nreason = "Why."\n'
        '[a]\ncause = "gap"\nverdict = "silent on both"\nreason = "Made up."\n'
    )
    monkeypatch.setattr(run, "podman", pytest.fail)  # nothing runs
    capsys.readouterr()
    fill = ("--list", str(machine.folder), "--fill", str(path))
    command(monkeypatch, *fill)
    said = capsys.readouterr().out
    assert said.splitlines()[-1] == "caught 1 of 2"
    assert f"filled {path}\n" in said  # and nothing about an incomplete scoring
    after = machine.record()
    changed = [
        key
        for old, new in zip(before["entries"], after["entries"], strict=True)
        for key in old
        if old[key] != new[key]
    ]
    assert changed == ["notes", "cause", "reason"]
    assert {**before, "entries": []} == {**after, "entries": []}
    [first, second] = after["entries"]
    assert first["notes"][0].startswith("the recorded cause is stale")
    assert (second["cause"], second["reason"]) == ("blind spot", "Why.")
    assert machine.files() == [path]
    # What is no longer recorded is missing again, and the file is as it was scored.
    causes.unlink()
    command(monkeypatch, *fill)
    assert path.read_bytes() == scored


def test_filling_a_score_that_is_not_complete_says_so(
    machine: Machine,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    machine.stop_at = "b"
    with pytest.raises(KeyboardInterrupt):
        machine.score()
    [path] = machine.files()
    command(monkeypatch, "--list", str(machine.folder), "--fill", str(path))
    said = capsys.readouterr().out
    assert f"filled {path}, of a scoring that is not complete\n" in said


@pytest.mark.parametrize(
    ("change", "why"),
    [
        (lambda r: r.update(caught=2), "counts do not fit"),
        (lambda r: r.update(bugs=1), "counts do not fit"),
        (lambda r: r.update(complete=False), "counts do not fit"),
        (lambda r: r["entries"].pop(), "counts do not fit"),
        (lambda r: r.update(caught=0, entries=[r["entries"][1]] * 2), "do not fit"),
        (lambda r: r["entries"][1].update(caught=True), "counts do not fit"),
        (lambda r: r["entries"][1].update(verdict="nearly"), "no verdict 'nearly'"),
        (lambda r: r.pop("complete"), "'complete'"),
        (lambda r: r.pop("caught"), "'caught'"),
        (lambda r: r.pop("bugs"), "'bugs'"),
    ],
)
def test_a_score_that_does_not_add_up_stays_as_it_is(
    machine: Machine,
    monkeypatch: pytest.MonkeyPatch,
    change: Callable[[dict[str, Any]], object],
    why: str,
) -> None:
    machine.outputs["b", "after"] = line(races=[], reports=0, thread_errors=1)
    machine.score()
    [path] = machine.files()
    record = machine.record()
    change(record)
    path.write_text(json.dumps(record))
    text = path.read_text()
    with pytest.raises(SystemExit, match=why):
        command(monkeypatch, "--list", str(machine.folder), "--fill", str(path))
    assert path.read_text() == text


@pytest.mark.parametrize(
    "text",
    [
        "{",
        '{"entries": [{}]}',
        # A score that adds up, of an entry that the list does not have.
        json.dumps(
            {
                "entries": [
                    {
                        "id": "standin-caught",
                        "caught": True,
                        "verdict": "caught",
                        "by_the_runs": {"cause": None, "reason": ""},
                    }
                ],
                "complete": False,
                "caught": 1,
                "bugs": len(run.entries([])),
            }
        ),
    ],
)
def test_only_a_score_of_the_list_is_filled(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, text: str
) -> None:
    path = tmp_path / "score.json"
    path.write_text(text)
    with pytest.raises(SystemExit, match="not a score of this list"):
        command(monkeypatch, "--fill", str(path))
    assert path.read_text() == text


def git(at: Path, *arguments: str) -> None:
    settings = ("user.name=t", "user.email=t@example.invalid", "commit.gpgsign=false")
    options = [part for setting in settings for part in ("-c", setting)]
    command = ["git", "-C", str(at), *options, *arguments]
    subprocess.run(command, check=True, capture_output=True)


@pytest.fixture
def checkout(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """A git checkout with one commit, untouched by the settings of this computer."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    at = tmp_path.resolve() / "checkout"
    (at / "benchmark").mkdir(parents=True)
    (at / "benchmark" / "rule.py").write_text("old\n")
    (at / "benchmark" / "causes.toml").write_text("")
    git(at, "init", "-q")
    git(at, "add", ".")
    git(at, "commit", "-q", "-m", "one")
    return at


def test_what_is_not_committed_is_listed_by_name(checkout: Path) -> None:
    commit, changes = score.committed(checkout)
    assert commit != "unknown" and changes == []
    # Scores, a log beside them and the causes change nothing that is measured.
    (checkout / "benchmark" / "scores").mkdir()
    (checkout / "benchmark" / "scores" / "first-run.log").write_text("x")
    (checkout / "benchmark" / "causes.toml").write_text("# a cause\n")
    assert score.committed(checkout) == (commit, [])
    git(checkout, "config", "status.showUntrackedFiles", "no")
    (checkout / "benchmark" / "rule.py").write_text("new\n")
    (checkout / "notes").mkdir()
    (checkout / "notes" / "first-run.txt").write_text("x")
    changes = [" M benchmark/rule.py", "?? notes/first-run.txt"]
    assert score.committed(checkout) == (commit, changes)
    with pytest.raises(SystemExit, match="M benchmark/rule.py"):
        score.require_committed([checkout])


def test_only_the_top_of_a_checkout_can_be_committed(checkout: Path) -> None:
    assert score.committed(checkout / "benchmark") == ("unknown", None)
    with pytest.raises(SystemExit, match="is not the top of a git checkout"):
        score.require_committed([checkout / "benchmark"])
    score.require_committed([checkout, checkout])


@pytest.fixture
def reached(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Make sure that nothing can run, and note what the command goes on to."""
    steps: list[str] = []
    monkeypatch.delenv("CONTAINER_HOST", raising=False)
    monkeypatch.setattr(run, "podman", pytest.fail)
    monkeypatch.setattr(run, "machine", lambda: steps.append("asks the machine"))
    monkeypatch.setattr(score, "score", lambda *_: steps.append("scores"))
    return steps


@pytest.mark.parametrize("arguments", [["--real-list"], ["--real-list", "cuid2-73"]])
@pytest.mark.parametrize("dirty", ["frayed", "benchmark"])
def test_the_real_list_is_scored_from_committed_sources_only(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    reached: list[str],
    dirty: str,
    arguments: list[str],
) -> None:
    at = {"frayed": tmp_path.resolve(), "benchmark": BENCHMARK.parent}

    def committed(folder: Path) -> tuple[str, list[str]]:
        return "c" * 64, ["?? run.txt"] if folder == at[dirty] else []

    monkeypatch.setattr(score, "committed", committed)
    with pytest.raises(SystemExit) as stopped:
        command(monkeypatch, "--frayed", str(tmp_path), *arguments)
    assert f"Not committed in {at[dirty]}:\n    ?? run.txt" in str(stopped.value)
    assert reached == []


def test_committed_sources_go_on_to_the_machine(
    monkeypatch: pytest.MonkeyPatch, reached: list[str]
) -> None:
    monkeypatch.setattr(score, "committed", lambda folder: ("c" * 64, []))
    command(monkeypatch, "--real-list")
    assert reached == ["asks the machine", "scores"]


def test_a_try_on_our_own_entries_needs_no_commit(
    monkeypatch: pytest.MonkeyPatch, reached: list[str]
) -> None:
    monkeypatch.setattr(score, "committed", pytest.fail)
    command(monkeypatch, "--list", str(BENCHMARK / "stand_ins"))
    assert reached == ["asks the machine", "scores"]


type Plugin = Callable[..., dict[str, Any]]


@pytest.fixture
def plugin(pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch) -> Plugin:
    """Run pytest with frayed and bench_score here, as score.py does in a container."""
    monkeypatch.setenv("BENCH_ROOT", str(pytester.path))
    monkeypatch.setenv("PYTHONPATH", str(BENCHMARK / "container"), prepend=":")

    def plugin(*options: str) -> dict[str, Any]:
        result = pytester.runpytest_subprocess(
            "-pbench_score",
            "-pno:xdist",
            "--frayed",
            "--frayed-report=warn",
            *options,
        )
        found = score.said(run.reported(result.stdout.str(), "BENCH-SCORE "))
        assert found, result.stdout.str()
        return found

    return plugin


@pytest.mark.parametrize(
    "options",
    [
        [],
        ["-Wignore"],
        ["-ofilterwarnings=ignore"],
        ["--disable-warnings"],
        ["-pno:threadexception"],
    ],
)
def test_the_plugin_counts_threads_that_die_whatever_pytest_says(
    pytester: pytest.Pytester, plugin: Plugin, options: list[str]
) -> None:
    pytester.makepyfile(
        """
        import sys, threading

        def boom():
            raise RuntimeError("in a thread")

        def test_threads():
            targets = [boom, sys.exit]
            threads = [threading.Thread(target=target) for target in targets]
            threads.append(threading.Timer(0, boom))
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
        """
    )
    found = plugin(*options)
    assert found["thread_errors"] == 2  # a thread that calls sys.exit is no error
    assert found["first_thread_error"] == "RuntimeError: in a thread"
    assert [*found["tests"].values()] == ["passed"]


def test_the_plugin_hands_on_what_went_wrong_inside_frayed(
    pytester: pytest.Pytester, plugin: Plugin
) -> None:
    pytester.makepyfile(
        """
        from frayed import runtime

        def test_it():
            runtime.record_fault("made up: the first")
            runtime.record_fault("made up: the second")
        """
    )
    found = plugin()
    assert (found["errors"], found["first_error"]) == (2, "made up: the first")


def test_the_plugin_keeps_the_end_of_a_long_error(
    pytester: pytest.Pytester, plugin: Plugin
) -> None:
    pytester.makepyfile(
        """
        from frayed import runtime

        def test_it():
            runtime.record_fault("a long way there\\n" * 500 + "KeyError: at the end")
        """
    )
    assert plugin()["first_error"].endswith("KeyError: at the end")


@pytest.mark.parametrize(
    ("second", "outcome"),
    [
        ("assert number != 1", "failed"),
        ("if number == 1: pytest.skip()", "skipped"),
    ],
)
def test_the_plugin_keeps_the_worst_outcome_of_the_subtests(
    pytester: pytest.Pytester, plugin: Plugin, second: str, outcome: str
) -> None:
    pytester.makepyfile(
        f"""
        import pytest

        def test_parts(subtests):
            for number in range(3):
                with subtests.test(number=number):
                    {second}
        """
    )
    assert outcome in plugin()["tests"].values()


def test_the_plugin_leaves_the_hook_of_the_project_in_place(
    pytester: pytest.Pytester, plugin: Plugin
) -> None:
    pytester.makepyfile(
        """
        import threading

        def boom():
            raise RuntimeError("in a thread")

        def test_hook(monkeypatch):
            heard = []
            monkeypatch.setattr(threading, "excepthook", heard.append)
            thread = threading.Thread(target=boom)
            thread.start()
            thread.join()
            assert [args.exc_type for args in heard] == [RuntimeError]
        """
    )
    found = plugin()
    assert [*found["tests"].values()] == ["passed"]
    assert found["thread_errors"] == 1


def test_the_plugin_copes_with_an_error_that_has_no_text(
    pytester: pytest.Pytester, plugin: Plugin
) -> None:
    pytester.makepyfile(
        """
        import threading

        class Mute(Exception):
            def __str__(self):
                raise ValueError("no text")

        def boom():
            raise Mute

        def test_thread():
            thread = threading.Thread(target=boom)
            thread.start()
            thread.join()
        """
    )
    found = plugin()
    assert (found["thread_errors"], found["first_thread_error"]) == (1, "Mute")


def test_frayed_sees_each_unlocked_counter_of_the_setup_check_and_no_locked_one(
    pytester: pytest.Pytester, plugin: Plugin, monkeypatch: pytest.MonkeyPatch
) -> None:
    [entry] = run.entries([], score.SETUP)
    own = entry["folder"]
    for side in run.SIDES:
        root = pytester.path / side
        shutil.copytree(own / side, root)
        shutil.copytree(own, root / "bench_test", ignore=lambda at, names: run.SIDES)
        (root / "pytest.ini").write_text(dedent("[pytest]\npythonpath = .\n"))
        monkeypatch.chdir(root)
        monkeypatch.setenv("BENCH_ROOT", str(root))
        found = plugin(*entry["test"])
        assert (found["errors"], found["thread_errors"]) == (0, 0)
        assert [*found["tests"].values()] == ["passed"]
        assert "counter.py" in found["analysed"]
        races = found["races"]
        if side == "before":
            for name in entry["functions"]:
                assert any(rule.inside(race, [name]) for race in races), name
        else:
            assert not races

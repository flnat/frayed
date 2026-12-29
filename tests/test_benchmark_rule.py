"""The rules by which the benchmark counts the runs of frayed (benchmark/rule.py)."""

import sys
from pathlib import Path
from typing import Any

import pytest

sys.path.append(str(Path(__file__).resolve().parents[1] / "benchmark"))

import rule  # noqa: E402

CHANGED = ["pool.py::Pool.get", "utils.py::create_counter.<locals>.counter"]


def place(function: str = "Pool.get", file: str = "pool.py") -> rule.Place:
    return file, 1, function


def race(function: str = "Pool.get", file: str = "pool.py") -> rule.Race:
    return place(function, file), place(function, file), place(function, file)


HIT = rule.Run((race(),))
SILENT = rule.Run()
CRASHED = rule.Run(unfinished="crash")


@pytest.mark.parametrize(
    ("before", "after", "verdict"),
    [
        (HIT, SILENT, rule.CAUGHT),
        (HIT, HIT, rule.BOTH),
        (SILENT, SILENT, rule.NEITHER),
        (SILENT, HIT, rule.ONLY_AFTER),
    ],
)
def test_caught_needs_a_report_before_and_none_after(
    before: rule.Run, after: rule.Run, verdict: str
) -> None:
    assert rule.judge([before] * 5, [after] * 5, CHANGED).verdict == verdict


def test_one_reporting_run_of_five_counts_on_either_side() -> None:
    once = [SILENT, SILENT, HIT, SILENT, SILENT]
    assert rule.judge(once, [SILENT] * 5, CHANGED).verdict == rule.CAUGHT
    assert rule.judge([HIT] * 5, once, CHANGED).verdict == rule.BOTH


def test_a_race_outside_the_changed_functions_does_not_count() -> None:
    elsewhere = rule.Run((race("Pool.put"), race("Pool.get", file="other.py")))
    assert rule.judge([elsewhere] * 5, [SILENT] * 5, CHANGED).verdict == rule.NEITHER


@pytest.mark.parametrize("which", [0, 1, 2])
def test_any_of_the_three_places_is_enough(which: int) -> None:
    places = [place("Pool.put")] * 3
    places[which] = place()
    assert rule.inside((places[0], places[1], places[2]), CHANGED)


def test_a_function_inside_a_function_matches_without_locals() -> None:
    assert rule.inside(race("create_counter.counter", file="utils.py"), CHANGED)
    assert not rule.inside(race("counter", file="utils.py"), CHANGED)


def test_a_run_stopped_for_time_counts_as_silent() -> None:
    stopped = rule.Run((race(),), unfinished="time")
    assert rule.judge([stopped] * 5, [SILENT] * 5, CHANGED).verdict == rule.NEITHER
    assert rule.judge([HIT] * 5, [stopped] * 5, CHANGED).verdict == rule.UNSHOWN


@pytest.mark.parametrize("how", ["crash", "memory", "time"])
def test_one_run_after_the_fix_that_did_not_finish_is_no_catch(how: str) -> None:
    after = [SILENT] * 4 + [rule.Run(unfinished=how)]
    judgement = rule.judge([HIT] * 5, after, CHANGED)
    assert (judgement.verdict, judgement.cause) == (rule.UNSHOWN, "gap")
    assert judgement.reason == (
        f"1 of 5 runs after the fix do not show silence: run 5: {how}"
    )
    assert judgement.notes == ()


def test_the_reason_names_each_run_that_shows_no_silence() -> None:
    doubted = rule.Run(doubts=("a test failed", "an error inside frayed"))
    after = [SILENT, CRASHED, rule.Run(unfinished="time"), doubted, SILENT]
    assert rule.judge([HIT] * 5, after, CHANGED).reason == (
        "3 of 5 runs after the fix do not show silence: run 2: crash; run 3: time; "
        "run 4: a test failed, an error inside frayed"
    )


@pytest.mark.parametrize(
    "bad",
    [
        rule.Run(doubts=("a test failed",)),
        rule.Run(unfinished=rule.PYTEST_STOPPED),
        rule.Run(unfinished=rule.TOO_MUCH_OUTPUT),
    ],
)
def test_the_cause_is_a_gap_by_itself_only_if_each_run_crashed_or_ran_out(
    bad: rule.Run,
) -> None:
    for after in ([SILENT] * 4 + [bad], [SILENT] * 3 + [CRASHED, bad]):
        judgement = rule.judge([HIT] * 5, after, CHANGED)
        assert (judgement.verdict, judgement.cause) == (rule.UNSHOWN, rule.MISSING)
        assert judgement.reason.startswith(f"{len(after) - after.count(SILENT)} of 5")
    recorded = rule.Recorded("noise", rule.UNSHOWN, "Looked at it.")
    judgement = rule.judge([HIT] * 5, after, CHANGED, recorded)
    assert (judgement.cause, judgement.reason) == ("noise", "Looked at it.")


def test_a_doubt_matters_only_after_the_fix() -> None:
    doubted = rule.Run((race(),), doubts=("a test failed",))
    assert rule.judge([doubted] * 5, [SILENT] * 5, CHANGED).verdict == rule.CAUGHT


def test_a_report_after_the_fix_is_noise_whatever_else_the_run_did() -> None:
    after = [SILENT] * 4 + [rule.Run((race(),), doubts=("a test failed",))]
    judgement = rule.judge([HIT] * 5, after, CHANGED)
    assert (judgement.verdict, judgement.cause) == (rule.BOTH, "noise")


def test_a_bug_reported_only_on_the_fix_waits_for_a_person() -> None:
    judgement = rule.judge([SILENT] * 5, [HIT] * 5, CHANGED)
    assert (judgement.verdict, judgement.cause, judgement.reason) == (
        rule.ONLY_AFTER,
        rule.MISSING,
        "",
    )


@pytest.mark.parametrize(
    "before",
    [
        [rule.Run(unfinished=rule.PYTEST_STOPPED)] * 5,
        [CRASHED] * 4 + [rule.Run(unfinished=rule.PYTEST_STOPPED)],
    ],
)
def test_no_gap_by_itself_if_pytest_stopped_before_the_fix(
    before: list[rule.Run],
) -> None:
    judgement = rule.judge(before, [SILENT] * 5, CHANGED)
    assert judgement.cause == rule.MISSING
    assert judgement.reason.startswith("no run before the fix finished (")


GOOD_RUN: dict[str, Any] = {
    "outcomes": ["passed", "passed"],
    "all_ran": True,
    "exit_code": 0,
    "thread_errors": 0,
    "frayed_errors": 0,
    "not_analysed": [],
}


@pytest.mark.parametrize(
    ("changes", "doubts"),
    [
        ({}, ()),
        ({"outcomes": ["passed", "failed"], "exit_code": 1}, ("a test failed",)),
        ({"outcomes": ["skipped"], "all_ran": False}, ("a test was skipped",)),
        ({"outcomes": ["rerun"]}, ("a test ended as rerun",)),
        ({"outcomes": [], "all_ran": False}, ("a test did not run",)),
        ({"exit_code": 1}, ("pytest ended with exit code 1",)),
        ({"thread_errors": 1}, ("a thread ended with an exception",)),
        ({"thread_errors": 2}, ("2 threads ended with an exception",)),
        ({"frayed_errors": 1}, ("an error inside frayed",)),
        ({"frayed_errors": 3}, ("3 errors inside frayed",)),
        ({"not_analysed": ["a.py", "b.py"]}, ("frayed did not analyse a.py, b.py",)),
    ],
)
def test_what_a_finished_run_has_to_prove(
    changes: dict[str, Any], doubts: tuple[str, ...]
) -> None:
    assert rule.doubts(**GOOD_RUN | changes) == doubts


def test_a_cause_recorded_later_gives_what_judging_with_it_gives() -> None:
    after = [SILENT] * 4 + [rule.Run(doubts=("a test failed",))]
    recorded = rule.Recorded("blind spot", rule.UNSHOWN, "Looked at it.")
    by_the_runs = rule.judge([HIT] * 5, after, CHANGED)
    at_once = rule.judge([HIT] * 5, after, CHANGED, recorded)
    assert rule.explain(by_the_runs, recorded) == at_once
    assert rule.explain(by_the_runs, None) == by_the_runs


@pytest.mark.parametrize(
    ("how", "verdict"),
    [("crash", rule.BOTH), ("memory", rule.BOTH), ("time", rule.UNSHOWN)],
)
def test_a_report_of_an_unfinished_run_after_the_fix_counts_unless_out_of_time(
    how: str, verdict: str
) -> None:
    after = [SILENT] * 4 + [rule.Run((race(),), unfinished=how)]
    assert rule.judge([HIT] * 5, after, CHANGED).verdict == verdict


def test_one_reporting_run_before_the_fix_is_enough_if_others_did_not_finish() -> None:
    before = [CRASHED, HIT, rule.Run(unfinished="time"), CRASHED, CRASHED]
    assert rule.judge(before, [SILENT] * 5, CHANGED).verdict == rule.CAUGHT


def test_unfinished_runs_after_the_fix_change_nothing_without_a_report() -> None:
    judgement = rule.judge([SILENT] * 5, [SILENT] * 4 + [CRASHED], CHANGED)
    assert (judgement.verdict, judgement.cause) == (rule.NEITHER, rule.MISSING)


def test_a_cause_is_stale_once_the_fix_is_no_longer_shown_silent() -> None:
    after = [SILENT] * 4 + [CRASHED]
    recorded = rule.Recorded("blind spot", rule.NEITHER, "No.")
    judgement = rule.judge([HIT] * 5, after, CHANGED, recorded)
    assert judgement.cause == "gap"
    assert judgement.notes[0].startswith("the recorded cause is stale")
    # The other way round: written while runs did not finish, and now they do.
    recorded = rule.Recorded("gap", rule.UNSHOWN, "No.")
    judgement = rule.judge([HIT] * 5, [SILENT] * 5, CHANGED, recorded)
    assert judgement.verdict == rule.CAUGHT
    assert judgement.notes[0].startswith("the recorded cause is stale")


def test_noise_is_set_when_both_sides_are_reported() -> None:
    judgement = rule.judge([HIT] * 5, [HIT] * 5, CHANGED)
    assert (judgement.cause, judgement.notes) == ("noise", ())
    recorded = rule.Recorded("blind spot", rule.BOTH, "No.")
    judgement = rule.judge([HIT] * 5, [HIT] * 5, CHANGED, recorded)
    assert judgement.cause == "noise"
    assert judgement.notes == ("the recorded cause is not used: the runs show noise",)


def test_a_gap_is_set_when_no_run_before_the_fix_finished() -> None:
    before = [CRASHED, rule.Run(unfinished="memory"), rule.Run(unfinished="time")]
    judgement = rule.judge(before, [SILENT] * 3, CHANGED)
    assert judgement.cause == "gap"
    assert judgement.reason == "no run before the fix finished (crash, memory, time)"
    # One run that finished, and the runs no longer show why nothing was reported.
    judgement = rule.judge([*before, SILENT], [SILENT] * 4, CHANGED)
    assert (judgement.cause, judgement.reason) == (rule.MISSING, "")


def test_any_other_miss_takes_the_recorded_cause_and_is_missing_without_one() -> None:
    silent = [SILENT] * 5
    assert rule.judge(silent, silent, CHANGED).cause == rule.MISSING
    recorded = rule.Recorded("blind spot", rule.NEITHER, "A race on a file.")
    judgement = rule.judge(silent, silent, CHANGED, recorded)
    assert (judgement.cause, judgement.reason) == ("blind spot", "A race on a file.")
    assert judgement.notes == ()


@pytest.mark.parametrize("before", [SILENT, HIT])
def test_a_cause_is_stale_when_the_verdict_changes(before: rule.Run) -> None:
    recorded = rule.Recorded("blind spot", rule.ONLY_AFTER, "No.")
    judgement = rule.judge([before] * 5, [SILENT] * 5, CHANGED, recorded)
    assert judgement.cause in (None, rule.MISSING)
    assert judgement.notes[0].startswith("the recorded cause is stale")


GOOD = 'cause = "gap"\nverdict = "silent on both"\nreason = "Because."\n'


def test_a_cause_may_name_the_verdict_of_an_unfinished_fix() -> None:
    text = f"[a]\n{GOOD.replace('silent on both', rule.UNSHOWN)}"
    assert rule.recorded_causes(text, ["a"])["a"].verdict == rule.UNSHOWN


def test_causes_are_read_from_toml() -> None:
    assert rule.recorded_causes(f"# none yet\n[a]\n{GOOD}", ["a", "b"]) == {
        "a": rule.Recorded("gap", rule.NEITHER, "Because.")
    }


@pytest.mark.parametrize(
    "text",
    [
        f"[c]\n{GOOD}",
        f"[a]\n{GOOD.replace('gap', 'luck')}",
        f"[a]\n{GOOD.replace('silent on both', 'caught')}",
        f"[a]\n{GOOD.replace('Because.', ' ')}",
        f"[a]\n{GOOD}by = 'me'\n",
        "[a]\ncause = 'gap'\n",
        "a = 1\n",
        "[a\n",
    ],
)
def test_a_wrong_causes_file_is_refused(text: str) -> None:
    with pytest.raises(ValueError):
        rule.recorded_causes(text, ["a"])

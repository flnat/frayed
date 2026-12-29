"""The rules by which the benchmark counts the runs of frayed (benchmark/rule.py)."""

import sys
from pathlib import Path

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
    assert rule.judge([HIT] * 5, [stopped] * 5, CHANGED).verdict == rule.CAUGHT


def test_a_catch_says_that_runs_after_the_fix_did_not_finish() -> None:
    judgement = rule.judge([HIT] * 5, [SILENT] * 3 + [CRASHED] * 2, CHANGED)
    assert judgement.verdict == rule.CAUGHT
    assert judgement.notes == ("caught, but 2 of 5 runs after the fix did not finish",)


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
    assert judgement.cause == rule.MISSING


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

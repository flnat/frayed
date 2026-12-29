"""What the runs of frayed on a bug count as (E02-REQ-08 and E02-REQ-10). No Podman.

A race is its three places: where a thread's sequence starts and ends, and the write of
another thread that gets in between. A place is a file, relative to the checkout, a line
and the function as frayed names it.
"""

import tomllib
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace

Place = tuple[str, int, str]
Race = tuple[Place, Place, Place]

CAUGHT = "caught"
BOTH = "reported on both"
NEITHER = "silent on both"
ONLY_AFTER = "reported only on the fix"
# Reported before the fix and not after it, but not every run after it shows silence.
UNSHOWN = "reported before, fix not shown silent"
MISSES = (BOTH, NEITHER, ONLY_AFTER, UNSHOWN)
VERDICTS = {
    (True, False): CAUGHT,
    (True, True): BOTH,
    (False, False): NEITHER,
    (False, True): ONLY_AFTER,
}
CAUSES = ("gap", "noise", "blind spot")
MISSING = "missing"  # a miss for which no cause is recorded

# The ways in which a run does not finish.
CRASH = "crash"
TIME = "time"
MEMORY = "memory"
# It was stopped because of what it printed, which is our limit and no crash.
TOO_MUCH_OUTPUT = "too much output"
# pytest gave up by itself: a wrong option, a test that is not there, a failed import.
# That can well be a mistake of ours, so a person has to look.
PYTEST_STOPPED = "pytest stopped"
# The ways that are a gap of frayed's without anybody looking.
GAPS = frozenset({CRASH, TIME, MEMORY})

# What a test that did not pass is called, by pytest's word for it.
OUTCOMES = {"failed": "a test failed", "skipped": "a test was skipped"}


@dataclass(frozen=True)
class Run:
    """One run of an entry's test with frayed."""

    races: tuple[Race, ...] = ()
    unfinished: str = ""  # one of the ways above; empty if it ran to the end
    doubts: tuple[str, ...] = ()  # what a finished run did not prove; see `doubts`

    def reported(self) -> tuple[Race, ...]:
        """What counts as reported. A run stopped for time counts as silent."""
        return () if self.unfinished == TIME else self.races

    def problem(self) -> str:
        """Why this run does not show silence after the fix, or nothing."""
        return self.unfinished or ", ".join(self.doubts)


def doubts(
    *,
    outcomes: Iterable[str],
    all_ran: bool,
    exit_code: int,
    thread_errors: int,
    frayed_errors: int,
    not_analysed: Sequence[str],
) -> tuple[str, ...]:
    """What a finished run did not prove. Without any of this its silence counts.

    `outcomes` are pytest's words for how its tests ended, subtests included, and
    `not_analysed` the files with a faulty function that frayed did not analyse.
    """
    bad = sorted(set(outcomes) - {"passed"})
    found = [OUTCOMES.get(outcome, f"a test ended as {outcome}") for outcome in bad]
    if not bad and not all_ran:
        found.append("a test did not run")
    elif not bad and exit_code:
        found.append(f"pytest ended with exit code {exit_code}")
    if thread_errors:
        one = "a thread" if thread_errors == 1 else f"{thread_errors} threads"
        found.append(f"{one} ended with an exception")
    if frayed_errors:
        one = "an error" if frayed_errors == 1 else f"{frayed_errors} errors"
        found.append(f"{one} inside frayed")
    if not_analysed:
        found.append(f"frayed did not analyse {', '.join(not_analysed)}")
    return tuple(found)


@dataclass(frozen=True)
class Recorded:
    """The cause of a miss, as a person wrote it down."""

    cause: str
    verdict: str  # what the runs showed when it was written
    reason: str


@dataclass(frozen=True)
class Judgement:
    verdict: str
    cause: str | None  # None for a bug that is caught
    reason: str
    notes: tuple[str, ...]  # what a reader of the score has to know as well


def inside(race: Race, changed: Iterable[str]) -> bool:
    """Whether one of the three places is in a function that the fix changed.

    An entry names a function `path::co_qualname`. frayed leaves the `<locals>` out.
    """
    names = {tuple(name.replace(".<locals>", "").split("::")) for name in changed}
    return any((file, function) in names for file, _, function in race)


def reporting(runs: Sequence[Run], changed: Iterable[str]) -> int:
    """How many runs report a race inside a changed function."""
    names = list(changed)
    return sum(any(inside(race, names) for race in run.reported()) for run in runs)


def explain(judgement: Judgement, recorded: Recorded | None) -> Judgement:
    """Add what a person recorded to what the runs show by themselves.

    `judgement` is the one without a recorded cause. The verdict is never changed.
    """
    if recorded is None:
        return judgement
    if recorded.verdict != judgement.verdict:
        stale = (
            f"the recorded cause is stale: it was written for '{recorded.verdict}', "
            f"the runs now show '{judgement.verdict}'"
        )
        return replace(judgement, notes=(stale,))
    if judgement.cause == MISSING:
        return replace(judgement, cause=recorded.cause, reason=recorded.reason)
    if recorded.cause != judgement.cause:
        unused = f"the recorded cause is not used: the runs show {judgement.cause}"
        return replace(judgement, notes=(unused,))
    return judgement


def judge(
    before: Sequence[Run],
    after: Sequence[Run],
    changed: Sequence[str],
    recorded: Recorded | None = None,
) -> Judgement:
    """Count one bug: caught only if reported before the fix and silent after it.

    Before the fix one reporting run is enough, whatever the others did. After it every
    run has to show silence: with one that does not, there is no catch.
    """
    seen = reporting(before, changed) > 0, reporting(after, changed) > 0
    verdict = VERDICTS[seen]
    unproven = {n: run for n, run in enumerate(after, 1) if run.problem()}
    if verdict == CAUGHT and unproven:
        verdict = UNSHOWN

    # Three causes the runs show by themselves. Any other takes a person.
    cause: str | None = MISSING
    reason = ""
    if verdict == CAUGHT:
        cause = None
    elif verdict == BOTH:
        cause, reason = "noise", "frayed reports both versions"
    elif verdict == UNSHOWN:
        each = "; ".join(f"run {n}: {run.problem()}" for n, run in unproven.items())
        left = f"{len(unproven)} of {len(after)} runs after the fix"
        reason = f"{left} do not show silence: {each}"
        if all(run.unfinished in GAPS for run in unproven.values()):
            cause = "gap"
    elif all(run.unfinished for run in before):
        kinds = ", ".join(sorted({run.unfinished for run in before}))
        reason = f"no run before the fix finished ({kinds})"
        if all(run.unfinished in GAPS for run in before):
            cause = "gap"
    return explain(Judgement(verdict, cause, reason, ()), recorded)


def recorded_causes(text: str, ids: Iterable[str]) -> dict[str, Recorded]:
    """The causes in a causes.toml, or a ValueError that says what is wrong with it."""
    known = set(ids)
    causes = {}
    for name, table in tomllib.loads(text).items():
        if name not in known:
            raise ValueError(f"[{name}]: no entry has this id")
        match table:
            case {"cause": str(cause), "verdict": str(verdict), "reason": str(reason)}:
                complete = len(table) == 3 and reason.strip() != ""
                if complete and cause in CAUSES and verdict in MISSES:
                    causes[name] = Recorded(cause, verdict, reason.strip())
                    continue
        raise ValueError(
            f"[{name}]: give cause ({', '.join(CAUSES)}), "
            f"verdict ({', '.join(MISSES)}) and reason, and nothing else"
        )
    return causes

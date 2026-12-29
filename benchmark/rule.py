"""What the runs of frayed on a bug count as (E02-REQ-08 and E02-REQ-10). No Podman.

A race is its three places: where a thread's sequence starts and ends, and the write of
another thread that gets in between. A place is a file, relative to the checkout, a line
and the function as frayed names it.
"""

import tomllib
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

Place = tuple[str, int, str]
Race = tuple[Place, Place, Place]

CAUGHT = "caught"
BOTH = "reported on both"
NEITHER = "silent on both"
ONLY_AFTER = "reported only on the fix"
# Reported before the fix and not after it, but a run after it did not finish.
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


@dataclass(frozen=True)
class Run:
    """One run of an entry's test with frayed."""

    races: tuple[Race, ...] = ()
    unfinished: str = ""  # "time", "memory" or "crash"; empty if it ran to the end

    def reported(self) -> tuple[Race, ...]:
        """What counts as reported. A run stopped for time counts as silent."""
        return () if self.unfinished == "time" else self.races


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


def judge(
    before: Sequence[Run],
    after: Sequence[Run],
    changed: Sequence[str],
    recorded: Recorded | None = None,
) -> Judgement:
    """Count one bug: caught only if reported before the fix and silent after it.

    Only runs that finished show silence: one that did not after the fix, and there is
    no catch. Before the fix one reporting run is enough, whatever the others did.
    """
    seen = reporting(before, changed) > 0, reporting(after, changed) > 0
    verdict = VERDICTS[seen]
    stopped = Counter(run.unfinished for run in after if run.unfinished)
    if verdict == CAUGHT and stopped:
        verdict = UNSHOWN
    notes = []
    if recorded and recorded.verdict != verdict:
        notes.append(
            f"the recorded cause is stale: it was written for '{recorded.verdict}', "
            f"the runs now show '{verdict}'"
        )
        recorded = None
    if verdict == CAUGHT:
        return Judgement(verdict, None, "", tuple(notes))

    # Two causes the runs show by themselves. Any other takes a person.
    cause, reason = MISSING, ""
    if verdict == BOTH:
        cause, reason = "noise", "frayed reports both versions"
    elif verdict == UNSHOWN:
        ways = ", ".join(f"{count} {how}" for how, count in sorted(stopped.items()))
        left = f"{stopped.total()} of {len(after)} runs after the fix"
        cause, reason = "gap", f"{left} did not finish ({ways})"
    elif all(run.unfinished for run in before):
        kinds = ", ".join(sorted({run.unfinished for run in before}))
        cause, reason = "gap", f"no run before the fix finished ({kinds})"
    if recorded and cause == MISSING:
        cause, reason = recorded.cause, recorded.reason
    elif recorded and recorded.cause != cause:
        notes.append(f"the recorded cause is not used: the runs show {cause}")
    return Judgement(verdict, cause, reason, tuple(notes))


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

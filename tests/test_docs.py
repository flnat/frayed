"""The example in the README and the docs really gives the report shown there."""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent


@pytest.mark.parametrize("page", ["README.md", "docs/site/index.md"])
def test_example_gives_the_report_shown(page: str, pytester: pytest.Pytester) -> None:
    text = (ROOT / page).read_text()
    files = re.findall(r"```python\n# (\w+\.py)\n(.*?)```", text, re.DOTALL)
    assert [name for name, _ in files] == ["counter.py", "test_counter.py"]
    for name, code in files:
        (pytester.path / name).write_text(f"# {name}\n{code}")
    shown = re.search(r"```text\n(frayed: .*?)\n```", text, re.DOTALL)
    assert shown

    pytester.runpytest_subprocess().assert_outcomes(passed=1)
    result = pytester.runpytest_subprocess("--frayed")
    result.assert_outcomes(failed=1)
    assert shown[1] in result.stdout.str()


def test_guide_shows_the_report_for_separate_lines(pytester: pytest.Pytester) -> None:
    text = (ROOT / "docs/site/guide.md").read_text()
    shown = re.search(r"```text\n(frayed: .*?)\n```", text, re.DOTALL)
    assert shown
    pytester.makepyfile(
        counter="""\
        # counter.py
        class Counter:
            def __init__(self):
                self.count = 0

            def hit(self):
                count = self.count
                self.count = count + 1

            def reset(self):
                self.count = 0
        """,
        test_counter="""
        from threading import Thread
        from counter import Counter

        def test_reset():
            counter = Counter()
            threads = [Thread(target=counter.hit), Thread(target=counter.reset)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
        """,
    )
    assert shown[1] in pytester.runpytest_subprocess("--frayed").stdout.str()


def test_licenses_are_the_ones_named() -> None:
    assert "MIT License" in (ROOT / "LICENSE-MIT").read_text()
    assert "Apache License" in (ROOT / "LICENSE-APACHE").read_text()


def test_guide_says_what_holds_for_the_tasks_of_pools() -> None:
    text = (ROOT / "docs/site/guide.md").read_text()
    assert "sees threads, not tasks" not in text
    assert "Races between threads that share a thread pool" not in text
    # What is missed, and what is reported though it is correct
    for said in (
        "`add(x)`, `add(y)` and `add(x)`",
        "8 functions",
        "Tasks that have reached what belongs to their worker",
        "`multiprocessing.pool.ThreadPool`",
        "looking at a plain variable",
        "extension module",
        "made before frayed started",
        "in a later task of an executor",
        "Threads that share such a pool",
        "`dict.pop`",
        "comes from a log record",
        "a `threading.local()` object that was made before frayed started",
    ):
        assert said in text, said

# frayed

Find thread-safety bugs in Python with the tests you already have.

Without the GIL, code such as `self.count += 1` loses updates when two threads run it at once. A normal test rarely fails because of it. frayed watches which thread reads and writes what, and reports the bug even if the threads never overlapped during the run.

!!! warning "Early development"

    frayed is not on PyPI yet. It finds unlocked updates of attributes. Caches and other checks come next. See [what it can't see yet](guide.md#what-frayed-cant-see-yet).

## Install

frayed needs Python 3.14 or later, with or without the GIL, and pytest 9.2 or later.

```sh
pip install git+https://github.com/flnat/frayed
```

## Your first report

```python
# counter.py
class Counter:
    def __init__(self):
        self.count = 0

    def hit(self):
        self.count += 1
```

```python
# test_counter.py
from threading import Thread

from counter import Counter


def test_two_threads():
    counter = Counter()
    threads = [Thread(target=counter.hit) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert counter.count == 2
```

`pytest` passes. `pytest --frayed` fails the test:

```text
frayed: read-modify-write race on Counter.count

  one thread runs:
    counter.py:7 in Counter.hit
      self.count += 1
  another can write in between:
    counter.py:7 in Counter.hit
      self.count += 1

No lock or hand-off puts these in order.
```

Put the update inside `with self.lock:` and the report is gone.

The [guide](guide.md) explains how to read a report, fix the bug and set up frayed for your project.

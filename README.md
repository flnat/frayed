# frayed

Find thread-safety bugs in Python with the tests you already have: `pytest --frayed`.

**[Documentation](https://flnat.github.io/frayed/)**

> **Early development.** This is an alpha version. It finds unlocked updates such as `self.count += 1`, unsafe caches such as `if key not in cache: cache[key] = ...`, and values that are reset between a check and their use, as with `if self.conn is not None: self.conn.send()`.

Without the GIL, code such as `self.count += 1` loses updates when two threads run it at once. A normal test rarely fails because of it. frayed watches which thread reads and writes what, and can report the bug even if the threads never overlapped during the run.

## Example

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

## Install

frayed needs Python 3.14 or later, with or without the GIL, and pytest 9.2 or later.

```sh
pip install frayed
```

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md).

## License

MIT or Apache-2.0, at your option.

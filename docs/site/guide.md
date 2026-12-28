# Guide

## Read a report

A report shows a *sequence*, a read and a write that depends on it, and another write that can land between the two:

```text
frayed: read-modify-write race on Counter.count

  one thread reads:
    counter.py:7 in Counter.hit
      count = self.count
  and then writes:
    counter.py:8 in Counter.hit
      self.count = count + 1
  another can write in between:
    counter.py:11 in Counter.reset
      self.count = 0

No lock or hand-off puts these in order.
```

It does not say that the write landed there during this run. It says that nothing prevents it.

A single write such as `self.done = True` is not reported by itself, because Python already keeps single reads and writes intact.

## Fix the bug

Hold one lock for the whole sequence, and the same lock for the other write:

```python
def hit(self):
    with self.lock:
        self.count += 1
```

frayed also accepts an order that comes from `Thread.start`, `Thread.join`, or handing an object over through a `queue.Queue`.

## Options

| Option | Effect |
|---|---|
| `--frayed` | Look for races. Without it, frayed does nothing. |
| `--frayed-report=warn` | List races at the end instead of failing the tests. |

frayed analyses the modules under pytest's root directory, except virtual environments. To choose the packages yourself, name them in your pytest configuration:

```toml
[tool.pytest.ini_options]
frayed_packages = ["myproject"]
```

To accept a race, add a comment to one of the lines in the report:

```python
self.hits += 1  # frayed: ignore
```

## What frayed can't see yet

- **Test files.** Only modules that your tests import are analysed.
- **Checks before writes**, such as `if key not in cache: cache[key] = ...`.
- **Global variables, items and mutating methods**, such as `d[k] += 1`.
- **Properties, thread-local objects and classes with their own `__setattr__`.** Their data can live somewhere else, so frayed leaves them out.
- **Code that your tests never run from several threads.**

## False alarms

frayed knows `Lock`, `RLock`, `Thread` and `queue.Queue`. If your code relies on something else, such as a future, an `Event`, a semaphore, or a `Condition` that creates its own lock, frayed can report a race that isn't one. Support for these is planned.

## Side effects

Results stay the same under frayed, but tests run slower, and an object without weak-reference support can be freed later, at the latest when its test ends.

# frayed: a race detector for free-threaded Python

**Problem:** Without the GIL, hidden thread-safety bugs start to surface. Existing tools are early-stage, miss common kinds of synchronization, or require rebuilding CPython and every native dependency.

**Idea:** A pytest plugin that finds races in the tests you already have: `pytest --frayed`.

**What sets it apart**
1. **Bug-level reports:** it targets unsafe sequences such as `if key not in cache: cache[key] = ...` or `self.count += 1`, not every unsynchronized access.
2. **Checks at the C boundary:** it flags two threads using the same object (e.g. a NumPy array) without synchronization when at least one writes. Small rule files say which calls read and which write.

**How it works**
1. An import hook rewrites modules with `ast` to insert tracking calls.
2. Locks, `Queue`, futures, `join()`, `Event` and `Condition` are tracked to establish what must happen before what.
3. Conflicting accesses with no such ordering are reported with both code locations.

**Architecture**
- **Python:** plugin, code rewriting, rule files, reports
- **Tracking core:** Python first, then Rust (PyO3 and maturin) as `frayed._core`
- **Interface between them:** `on_read`, `on_write`, `on_acquire`, `on_release`, plus thread start/join and similar hand-offs

**Roadmap**
1. **Validate:** collect 15 to 20 fixed thread-safety bugs and run the existing tools on the versions before each fix. If they catch most of them, stop and contribute to PyVFT instead.
2. **Prototype:** in pure Python, catch the `cache` and `count` bugs and stay quiet once they're properly locked.
3. **Accuracy:** cover all common synchronization and get false alarms close to zero on real projects.
4. **Speed:** move the core to Rust.
5. **C boundary:** add rule files, starting with NumPy.

**Main risks**
- False alarms from missed synchronization
- Slow test runs
- It only finds races in code your tests actually run from several threads
- CPython or a funded team releasing something similar

**Next step:** step 1, because it's cheap, can end the project early, and its bug collection becomes your benchmark and test suite.

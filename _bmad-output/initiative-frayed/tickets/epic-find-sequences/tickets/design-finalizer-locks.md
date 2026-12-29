# Design: finalizers that take a lock (ticket 10)

## Decision

**frayed keeps the garbage collector from starting while a tracked lock is taken, up to a limit** (AD-14 of the architecture). It ended every hang that a collection causes on the programs below, also for finalizers that frayed never rewrites, and it moves no finalizer to another thread.

No way of doing this keeps INV-1 in every case. These are left:

- **Free-threaded 3.15, another thread drops the last reference.** The program itself drops it: CPython then gives the finalizer to the thread that made the object and runs it at any check point, also in frayed's Python code under a lock. No collection is involved. frayed names the finalizer if it started in frayed's code, not if it started on a line of the program. Only code without check points closes it, such as wrappers without Python code and a core in Rust (E04). On 3.14t the same program hangs without frayed too, and the build with the GIL has no such path.
- **Free-threaded, frayed drops the last reference at the end of a test.** A thread that runs on past the test made an object, and a short-lived thread used it first and so kept it for frayed. The thread that ends the test lets go of it, and CPython hands the finalizer to the maker, which can be under its lock (`runson` of the second review: 5 or 6 of 6 runs hang on 3.14t and 3.15t).
- **Something else than a `Lock` or `RLock` serves as one,** such as a `Semaphore`, and a finalizer in a reference cycle takes it. Only tracked locks raise the threshold (`semcycle2`, 3.14t).
- **A thread gives something back, takes from a queue or starts a task,** and a finalizer of an ended test runs there that needs what this thread still holds, or what a thread holds that waits for it (see below).
- **A fork without the GIL while threads start and end** can hang the child inside CPython, which is more likely with frayed, because frayed keeps thread-local data for every thread.
- **The limit is reached.** Once very much has piled up while a lock stays taken, the collector starts after all.
- **A program that waits under a lock for a collection** to free something can wait much longer (from the code, not tried).

## What was tried

The first round compared ways to keep a finalizer away from a lock.

| Way | What it does | What it reaches | What it breaks |
| --- | --- | --- | --- |
| put the finalizer off | it waits until its thread holds no lock. Seen by `gc.callbacks`, or because it starts in a frame of frayed | `__del__` of analysed classes, `weakref.finalize` | order in a cycle (a library's finalizer can run first), a waiting one never runs if the process ends, and the frame test moves finalizers of replaced values |
| run it on a thread of frayed | | the same | also thread-locals, `current_thread`, an `RLock` that the thread already has |
| hold the collector back | no collection starts while a lock is taken | everything that a collection runs | see below |
| allocate nothing under a lock | | | ruled out: a Python `__exit__` that allocates nothing still hung 12 of 12 (3.14 with the GIL, the locked block allocating), 0 of 12 with a plain `Lock` |

Holding the collector back was tried by switching it off before a lock is taken. That needs a limit: a lock used as a signal (one thread takes it, starts a worker and waits, the worker makes garbage and releases it) then peaked at 1,206 MB instead of 77. So the built form raises the collector's first threshold instead.

## What was built

- **Raise, once per test.** The first tracked lock that a test takes raises the first threshold, before the lock is taken. The end of a test puts it back, unless a lock is still taken. Once per test, not per lock: `gc.set_threshold` stops all threads without the GIL, about 150 µs with four busy threads. With it per lock, four threads with their own locks and 1,000,000 live lists took 4.9 s instead of 0.2.
- **The valve.** A thread that lets go of its last tracked lock collects by hand once 20,000 objects (ten times the threshold) have piled up, and without the GIL also more than an eighth of the memory blocks that the last collection left in use. With the GIL it collects the young objects, and everything after allocations of a quarter of the blocks.
- **The limit.** While a lock stays taken, the collector starts by itself at one and a half times the valve. Ten times the valve was not possible: free-threaded 3.14 does not use again at once what an automatic collection with a raised threshold frees, so that the memory grows with the threshold (plain Python at 40,000: a plateau of 337 MB, against 37 MB).
- **What the program sees.** `gc.get_threshold` and `gc.set_threshold` answer as before. frayed never enables or disables the collector. A forked child gets its threshold back.
- **Visible.** A finalizer that runs inside the core and has waited 5 s for a tracked lock is named. That needs no record of who holds the lock, and it names the 3.15 case too where the finalizer started there.
- **The end of a test** frees nothing while a lock that was taken during it still is. With the GIL it lets go for all threads; without it for the ending thread and for those that have ended, and the others let go where they give something back, see below. Without the GIL no other thread looks at what a thread keeps: the reference that a look holds for a moment can be the last one, and the thread that looked is then left with the object.
- **Dead objects (BUG-12).** While a test runs, only plain data is freed. Everything else waits for the end of the test, up to 500 objects or about 256 MB; above that no more objects are kept until the test ends, and the summary says that races were missed. See the next section.
- **Warnings (BUG-08).** After freeing, pytest collects unraisable errors again, so they count for the test that opened the file.
- The lock side is `frayed/collector.py`, with a few lines in `sync/locks.py`. No `__del__` is rewritten.

## What the review changed: nothing is freed during a test that could run code

The first build freed every dropped object while its test ran, whenever no tracked lock was taken. The review found six correct programs that hang or fail under it and pass without frayed: a finalizer that borrows from a `queue.Queue` used as a pool while the thread has the one connection; one that calls `ThreadPoolExecutor.submit` while the executor holds its lock; the same with a `Semaphore`; a loop over a set that the finalizer changes; and two on free-threaded Python where another thread made the object, so that CPython handed its finalizer back into a locked block. A tracked lock is one of many things that a finalizer can need, and frayed can't see the others.

So during a test frayed now frees only **plain data**: built-in containers and values all through, classes and members of an enum, within the values that are looked at. Not a set or frozenset with a weak reference, whose callback runs as it goes, and not a member of an enum with its own `_missing_`, which can make members that nothing holds. Classes are compared by address, because looking one up in a set runs the `__hash__` and `__eq__` of its metaclass. That runs no code, so it needs no lock and no thread of its own, and it works while a lock is taken too. Everything else waits for the end of the test, as before the ticket. So nothing that frayed lets go of during a test is handed back to another thread; at the end of a test it still can be (`runson` above). At the limit (500 objects or 256 MB in one test) frayed stops keeping new objects instead of freeing old ones, because a risk of a hang weighs more than one more race (INV-1 over INV-4).

The price: a test that drops more than 500 dicts with an object in each no longer finds races on dicts, slotted objects and closure variables that it makes after that. Races on instances, globals and what is already in use are still found, and the next test tracks everything again.

When the program takes a plain queue's lock itself, as with `with q.all_tasks_done:`, frayed records under it. A collection that is nearly due is put off until the lock is released, because a finalizer that puts into the queue needs it.

## What a thread kept of ended tests (second review)

Without the GIL only the keeping thread lets go of what it kept for an ended test. It did so at its next event of any kind at which no lock was taken, which can be right after it has taken a semaphore or a pooled connection: the finalizer then waits for its own thread (`poolworker`, `idleworker`, `tokenworker`: all runs hung).

So there is a new event of the core, `on_given_back`, and old objects go only there: after a semaphore release and a `queue.Queue.put`, before a thread takes its next item from a queue (`get` of `queue.Queue` and `SimpleQueue`), and as an executor's worker starts a task.

- **Not at a lock release,** which the second review's patch counted. A pool releases its lock right after it has handed something out. Two home-made pools, one of a condition and a list, one of a semaphore, a lock and a deque, hung 6 of 6 runs on 3.14t with it, and 0 of 12 without.
- **Not at `SimpleQueue.put`,** which finalizers may call.
- **A thread that is never there,** such as one that only takes locks, keeps what it used in ended tests until it ends. Once that is 500 objects or about 256 MB, no more objects are kept for that thread, so the pile doesn't grow with every test. The price is missed races on what that thread uses first, and the summary says so.
- **Locks of earlier tests don't count.** Only a lock that was taken since the last test ended holds up what is old, or any lock of the thread itself. A lock that a service holds as long as it runs kept the objects of every worker for the whole run (`oldlock`: 3,000 alive, now 100).
- **Left:** a thread that gives back an inner thing while it still holds an outer one, which a finalizer needs.

## Not built: BUG-07

A finalizer that a collection runs in one thread can still be reported against what another thread did with the same object before. The rule of the first round, to record nothing that such a finalizer touches, would also miss a real lost update (`self.pool.count += 1` without a lock in `__del__`). The narrow rule, to skip the finalized object and what only it refers to, needs to know what only it refers to. A reference count does not tell: during a collection on 3.14t, a dict that only the object refers to and one with a single reference from outside both read 3, because the collector holds one itself for what it is about to free. Asking for the referrers looks at the whole heap. Skipping the object's own attributes alone would be sound, but needs a hook at the start of every `__del__` and leaves `self.stats["open"] -= 1` reported. BUG-07 gets its own ticket.

## Hung runs

Of 12 runs each, on 3.14.10t / 3.14.1 with the GIL / 3.15.2t. One number means the same on all three. "Before" is `587679a`, measured on `dbb0043` in the first round.

| Program | Without frayed | Before | Built |
| --- | --- | --- | --- |
| pool of the ticket, 40 tests of 600 objects | 0 | 12 | 0 |
| `__del__` in a library | 0 | 3 / 4 / 4 of 4 | 0 |
| weak reference callback | 0 | 4 of 4 | 0 |
| `weakref.finalize` | 0 | 4 of 4 | 0 |
| generator with a lock in `finally` | 0 | 4 of 4 | 0 |
| locked block with nothing tracked in it | 0 | 3 / 4 / 4 of 4 | 0 |
| last reference dropped by another thread | 6 / 0 / 0 of 6 | 4 / 0 / 4 of 4 | 6 / 0 / 6 of 6 |

## Memory and time

Peak memory or time of one test: without frayed, before, and built.

| Program | 3.14.10t | 3.14.1 with the GIL |
| --- | --- | --- |
| lock as a signal, worker makes garbage | 77 / 75 / 246 MB | 58 / 59 / 65 MB |
| one lock held all along | 207 / 189 / 248 MB | 162 / 167 / 114 MB |
| 4 threads with own locks, 1,000,000 live lists, median of 12 | 0.08 / 0.18 / 0.18 s | 0.13 / 0.35 / 0.40 s |
| 3,000 dicts of 1 MB, no lock | 54 / 2,967 / 160 MB | 48 / 2,967 / 154 MB |
| the same, in a lock of the test | 54 / 2,968 / 366 MB | 49 / 2,967 / 361 MB |

The released alpha took about 892 MB for the dicts. 5,000 dicts with an open file each pass at `ulimit -n 1024`, whoever holds a lock.

Cost per `+=` in ns, fastest of 12 (3.14t) and 10 (GIL), before and built:

| | 3.14.10t | 3.14.1 with the GIL |
| --- | --- | --- |
| 1 thread | 2,084 / 2,113 (+1 %) | 1,929 / 1,939 (+1 %) |
| 1 thread, locked | 4,266 / 4,441 (+4 %) | 3,571 / 3,810 (+7 %) |
| 4 threads, own objects | 1,237 / 1,230 (−1 %) | 2,149 / 1,933 (−10 %) |
| 4 threads, one locked counter | 8,268 / 9,274 (+12 %) | 6,655 / 6,363 (−4 %) |

## What it changes for a program

- Cyclic garbage and weak references to it die later, and memory grows while a lock stays taken.
- `gc.get_count` grows further and `gc.callbacks` fire at other moments.
- A test that leaves a lock taken keeps the threshold raised until a test ends with none.
- Order, resurrection, `gc.garbage`, `sys.unraisablehook` and shutdown stay.

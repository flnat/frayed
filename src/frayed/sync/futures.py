"""Submitting a task comes before the task, and its end before anyone learns of it.

Setting a result or an exception and cancelling all notify the condition of the future,
and that is where the hand-over is sent. Only what has happened to the future is
received, so a call that times out or reports "not yet" orders nothing. Adding a
callback is a hand-off too.

What an executor uses for its own bookkeeping, such as the queue of its workers, is made
by `concurrent.futures` and orders nothing. The future of a task for a process pool is
handed over when the task is submitted, and again only if a thread of the program
cancels it.
"""

from collections.abc import Callable, Iterable, Iterator
from concurrent import futures
from concurrent.futures import _base, process, thread
from functools import partial, wraps
from typing import Any

from frayed import runtime
from frayed.sync import Patches, channel_of, receive, send, set_clock, tasks
from frayed.sync.handoffs import CONDITION, PROCESS_TASK

# On the condition of a future, next to the condition's own clock
SUBMITTED = "submitted"

_ENDED = (_base.FINISHED, _base.CANCELLED, _base.CANCELLED_AND_NOTIFIED)


def _observe(future: Any) -> None:
    """Receive from whoever ended `future`, if anyone has."""
    try:
        if future._state in _ENDED:
            # Whoever ends a future holds this lock until it has notified. Those who
            # wait for one of several futures are woken before that.
            with future._condition:
                receive(future._condition, CONDITION)
    except Exception:
        runtime.record_fault()


def _install_queries(patches: Patches, future_class: Any) -> None:
    """The calls that tell how a future ended."""
    result = future_class.result
    exception = future_class.exception
    cancel = future_class.cancel
    done, cancelled = future_class.done, future_class.cancelled
    start_or_drop = future_class.set_running_or_notify_cancel
    live = patches.live

    @wraps(result)
    def tracked_result(self: Any, timeout: float | None = None) -> object:
        __tracebackhide__ = True
        try:
            try:
                value = result(self, timeout)
            except BaseException as error:
                if live[0]:
                    # The task's own `TimeoutError` arrives here as well, which is not
                    # the same as giving up on waiting. `raise` makes an instance of an
                    # exception that was given as a class.
                    raised = error is self._exception or type(error) is self._exception
                    if raised or isinstance(error, _base.CancelledError):
                        _observe(self)
                raise
            if live[0]:
                _observe(self)
            return value
        finally:
            self = None  # the same reference cycle that `Future.result` breaks

    @wraps(exception)
    def tracked_exception(
        self: Any, timeout: float | None = None
    ) -> BaseException | None:
        __tracebackhide__ = True
        try:
            raised: BaseException | None = exception(self, timeout)
        except BaseException as error:
            if live[0] and isinstance(error, _base.CancelledError):
                _observe(self)
            raise
        if live[0]:
            _observe(self)
        return raised

    # For executors of one's own: False reports that the future was cancelled.
    @wraps(start_or_drop)
    def tracked_start_or_drop(self: Any) -> bool:
        __tracebackhide__ = True
        wanted: bool = start_or_drop(self)
        if not wanted and live[0]:
            _observe(self)
        return wanted

    @wraps(cancel)
    def tracked_cancel(self: Any) -> bool:
        __tracebackhide__ = True
        gone: bool = cancel(self)
        if gone and live[0]:
            _observe(self)  # it may have been cancelled before
        return gone

    @wraps(done)
    def tracked_done(self: Any) -> bool:
        finished: bool = done(self)
        if finished and live[0]:
            _observe(self)
        return finished

    @wraps(cancelled)
    def tracked_cancelled(self: Any) -> bool:
        gone: bool = cancelled(self)
        if gone and live[0]:
            _observe(self)
        return gone

    patches.set(future_class, "result", tracked_result)
    patches.set(future_class, "exception", tracked_exception)
    patches.set(future_class, "cancel", tracked_cancel)
    patches.set(future_class, "done", tracked_done)
    patches.set(future_class, "cancelled", tracked_cancelled)
    patches.set(future_class, "set_running_or_notify_cancel", tracked_start_or_drop)

    # New in 3.15, and what `asyncio` reads a future with.
    if snapshot := getattr(future_class, "_get_snapshot", None):

        @wraps(snapshot)
        def tracked_snapshot(self: Any) -> tuple[bool, bool, object, object]:
            state: tuple[bool, bool, object, object] = snapshot(self)
            if state[0]:
                _observe(self)
            return state

        patches.set(future_class, "_get_snapshot", tracked_snapshot)


def _install_callbacks(patches: Patches, future_class: Any) -> None:
    add_done_callback = future_class.add_done_callback
    live = patches.live

    # Runs in the thread that ends the future, just before the callback it stands for.
    def callback(added: Any, future: object) -> None:
        if live[0]:
            runtime.received(added)

    @wraps(add_done_callback)
    def tracked_add_done_callback(self: Any, fn: Callable[[Any], object]) -> None:
        __tracebackhide__ = True
        if not live[0]:
            add_done_callback(self, fn)
            return
        added = runtime.new_channel()
        runtime.sending(added)
        # `fn` runs in the thread that ends the future, or right here if that has
        # happened. It is called as it is, so that a chain of callbacks gets no deeper.
        with self._condition:
            ended = self._state in _ENDED
            if not ended:
                # Both in one step. The original would take the condition again, which
                # not every lock allows.
                self._done_callbacks += [partial(callback, added), fn]
        if ended:
            _observe(self)
            add_done_callback(self, fn)

    patches.set(future_class, "add_done_callback", tracked_add_done_callback)


def _install_waiting(patches: Patches) -> None:
    wait, as_completed = _base.wait, _base.as_completed
    live = patches.live

    def observed(future: Any) -> Any:
        if live[0]:
            _observe(future)
        return future

    @wraps(wait)
    def tracked_wait(
        fs: Iterable[Any],
        timeout: float | None = None,
        return_when: str = _base.ALL_COMPLETED,
    ) -> Any:
        __tracebackhide__ = True
        outcome = wait(fs, timeout, return_when)
        if live[0]:
            for future in outcome.done:
                _observe(future)
        return outcome

    @wraps(as_completed)
    def tracked_as_completed(
        fs: Iterable[Any], timeout: float | None = None
    ) -> Iterator[Any]:
        __tracebackhide__ = True
        # Neither this frame nor `map` keeps a future that has been handed out.
        ended = as_completed(fs, timeout)
        del fs
        yield from map(observed, ended)

    for module in (futures, _base):
        patches.set(module, "wait", tracked_wait)
        patches.set(module, "as_completed", tracked_as_completed)


def _install_submission(patches: Patches) -> None:
    """`ThreadPoolExecutor` and `InterpreterPoolExecutor` wrap every task in one."""
    work_item: Any = thread._WorkItem
    init, run = work_item.__init__, work_item.run
    live = patches.live

    @wraps(init)
    def tracked_init(self: Any, *args: Any, **kwargs: Any) -> None:
        init(self, *args, **kwargs)
        send(self.future._condition, SUBMITTED)  # before `submit` puts it in the queue

    @wraps(run)
    def tracked_run(self: Any, *args: Any, **kwargs: Any) -> None:
        running = live[0] and runtime.active()
        told = False
        if running:
            # Done with the task before. Finalizers that run here are the worker's,
            # not the next task's.
            runtime.given_back()
            told = tasks.begin(channel_of(self.future._condition, SUBMITTED), self)
        try:
            run(self, *args, **kwargs)
        finally:
            if running:
                tasks.end(told)
            # The task's exception can reach this frame, and `run` breaks the same
            # reference cycle.
            self = None

    patches.set(work_item, "__init__", tracked_init)
    patches.set(work_item, "run", tracked_run)


def _install_process_submission(patches: Patches) -> None:
    """A process task comes after what its submitter did, and its outcome hands on that
    and nothing from the pool."""
    work_item: Any = process._WorkItem
    init = work_item.__init__

    @wraps(init)
    def tracked_init(self: Any, *args: Any, **kwargs: Any) -> None:
        init(self, *args, **kwargs)
        send(self.future._condition, CONDITION)  # before `submit` returns the future
        set_clock(self.future._condition, PROCESS_TASK, None)

    patches.set(work_item, "__init__", tracked_init)

    executor: Any = process.ProcessPoolExecutor
    shutdown = executor.shutdown
    live = patches.live

    @wraps(shutdown)
    def tracked_shutdown(
        self: Any, wait: bool = True, *, cancel_futures: bool = False
    ) -> None:
        __tracebackhide__ = True
        if cancel_futures and live[0]:
            # The pool's thread cancels what has not started, for this one. A task that
            # has started goes on, and its end says nothing about this thread.
            _send_to_tasks(self, but=_base.RUNNING)
        shutdown(self, wait, cancel_futures=cancel_futures)

    force = executor._force_shutdown

    # `terminate_workers` and `kill_workers` also end what has started.
    @wraps(force)
    def tracked_force(self: Any, operation: str) -> None:
        __tracebackhide__ = True
        if live[0]:
            _send_to_tasks(self)
        force(self, operation)

    patches.set(executor, "shutdown", tracked_shutdown)
    patches.set(executor, "_force_shutdown", tracked_force)


def _send_to_tasks(pool: Any, but: str | None = None) -> None:
    """Hand over to everyone who asks how one of the tasks that `pool` still has
    ended, leaving out those in state `but`."""
    try:
        for item in list((pool._pending_work_items or {}).values()):
            if item.future._state != but:
                send(item.future._condition, CONDITION)
    except Exception:
        runtime.record_fault()


def install(patches: Patches) -> None:
    future_class: Any = _base.Future
    _install_queries(patches, future_class)
    _install_callbacks(patches, future_class)
    _install_waiting(patches)
    _install_submission(patches)
    _install_process_submission(patches)

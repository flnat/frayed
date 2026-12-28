"""Submitting a task comes before the task, and its end before anyone learns of it.

A future has one clock for the thread that set its result, and one for the thread that
cancelled it. Only what has happened to the future is received, so a call that times out
or reports "not yet" orders nothing. Cancelling and adding a callback are hand-offs too.

What an executor uses for its own bookkeeping, such as the queue of its workers, is made
by `concurrent.futures` and orders nothing.
"""

from collections.abc import Callable, Iterable, Iterator
from concurrent import futures
from concurrent.futures import _base, thread
from functools import wraps
from typing import Any

from frayed import runtime
from frayed.sync import Patches, receive, send

# A future keeps these clocks on its `_condition`.
DONE = "done"
CANCELLED = "cancelled"
SUBMITTED = "submitted"


def _observe(future: Any) -> None:
    """Receive from whoever ended `future`, if anyone has."""
    try:
        state = future._state
        if state == _base.FINISHED:
            receive(future._condition, DONE)
        elif state in (_base.CANCELLED, _base.CANCELLED_AND_NOTIFIED):
            receive(future._condition, CANCELLED)
    except Exception:
        runtime.record_fault()


def _observed(future: Any) -> Any:
    _observe(future)
    return future


def _install_ends(patches: Patches, future_class: Any) -> None:
    """The calls that end a future."""
    set_result = future_class.set_result
    set_exception = future_class.set_exception
    cancel = future_class.cancel
    unfinished = (_base.PENDING, _base.RUNNING)

    @wraps(set_result)
    def tracked_set_result(self: Any, result: object) -> None:
        __tracebackhide__ = True
        # Otherwise it raises, and hands nothing over.
        if self._state in unfinished:
            send(self._condition, DONE)
        set_result(self, result)

    @wraps(set_exception)
    def tracked_set_exception(self: Any, exception: BaseException | None) -> None:
        __tracebackhide__ = True
        if self._state in unfinished:
            send(self._condition, DONE)
        set_exception(self, exception)

    @wraps(cancel)
    def tracked_cancel(self: Any) -> bool:
        __tracebackhide__ = True
        # Only a pending future can still be cancelled. Should it start right now, its
        # clock is never received.
        if self._state == _base.PENDING:
            send(self._condition, CANCELLED)
        cancelled: bool = cancel(self)
        if cancelled:
            _observe(self)  # it may have been cancelled before
        return cancelled

    patches.set(future_class, "set_result", tracked_set_result)
    patches.set(future_class, "set_exception", tracked_set_exception)
    patches.set(future_class, "cancel", tracked_cancel)


def _install_queries(patches: Patches, future_class: Any) -> None:
    """The calls that tell how a future ended."""
    result = future_class.result
    exception = future_class.exception
    done, cancelled = future_class.done, future_class.cancelled
    start_or_drop = future_class.set_running_or_notify_cancel

    @wraps(result)
    def tracked_result(self: Any, timeout: float | None = None) -> object:
        __tracebackhide__ = True
        try:
            try:
                value = result(self, timeout)
            except BaseException as error:
                # The task's own `TimeoutError` arrives here as well, which is not the
                # same as giving up on waiting.
                if error is self._exception or isinstance(error, _base.CancelledError):
                    _observe(self)
                raise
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
        except _base.CancelledError:
            _observe(self)
            raise
        _observe(self)
        return raised

    # For executors of one's own: False reports that the future was cancelled.
    @wraps(start_or_drop)
    def tracked_start_or_drop(self: Any) -> bool:
        __tracebackhide__ = True
        wanted: bool = start_or_drop(self)
        if not wanted:
            _observe(self)
        return wanted

    @wraps(done)
    def tracked_done(self: Any) -> bool:
        finished: bool = done(self)
        if finished:
            _observe(self)
        return finished

    @wraps(cancelled)
    def tracked_cancelled(self: Any) -> bool:
        gone: bool = cancelled(self)
        if gone:
            _observe(self)
        return gone

    patches.set(future_class, "result", tracked_result)
    patches.set(future_class, "exception", tracked_exception)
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

    @wraps(add_done_callback)
    def tracked_add_done_callback(self: Any, fn: Callable[[Any], object]) -> None:
        __tracebackhide__ = True
        added = runtime.new_channel()
        runtime.sending(added)

        # Runs here or in the thread that ends the future, whichever comes later.
        def callback(future: Any) -> None:
            runtime.received(added)
            _observe(future)
            fn(future)

        add_done_callback(self, callback)

    patches.set(future_class, "add_done_callback", tracked_add_done_callback)


def _install_waiting(patches: Patches) -> None:
    wait, as_completed = _base.wait, _base.as_completed

    @wraps(wait)
    def tracked_wait(
        fs: Iterable[Any],
        timeout: float | None = None,
        return_when: str = _base.ALL_COMPLETED,
    ) -> Any:
        __tracebackhide__ = True
        outcome = wait(fs, timeout, return_when)
        for future in outcome.done:
            _observe(future)
        return outcome

    @wraps(as_completed)
    def tracked_as_completed(
        fs: Iterable[Any], timeout: float | None = None
    ) -> Iterator[Any]:
        __tracebackhide__ = True
        # `map` keeps no reference to a future that has been handed out.
        yield from map(_observed, as_completed(fs, timeout))

    for module in (futures, _base):
        patches.set(module, "wait", tracked_wait)
        patches.set(module, "as_completed", tracked_as_completed)


def _install_submission(patches: Patches) -> None:
    """`ThreadPoolExecutor` and `InterpreterPoolExecutor` wrap every task in one."""
    work_item: Any = thread._WorkItem
    init, run = work_item.__init__, work_item.run

    @wraps(init)
    def tracked_init(self: Any, *args: Any) -> None:
        init(self, *args)
        send(self.future._condition, SUBMITTED)  # before `submit` puts it in the queue

    @wraps(run)
    def tracked_run(self: Any, *args: Any) -> None:
        receive(self.future._condition, SUBMITTED)
        try:
            run(self, *args)
        finally:
            # The task's exception can reach this frame, and `run` breaks the same
            # reference cycle.
            self = None

    patches.set(work_item, "__init__", tracked_init)
    patches.set(work_item, "run", tracked_run)


def install(patches: Patches) -> None:
    future_class: Any = _base.Future
    _install_ends(patches, future_class)
    _install_queries(patches, future_class)
    _install_callbacks(patches, future_class)
    _install_waiting(patches)
    _install_submission(patches)

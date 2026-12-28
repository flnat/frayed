"""The interface between the core and everything that sends it events."""

from collections.abc import Hashable, Mapping
from dataclasses import dataclass
from enum import Enum
from typing import Protocol

# Hashing or comparing a key must not run user code.
type Key = Hashable


class SequenceKind(Enum):
    READ_MODIFY_WRITE = "read-modify-write"


@dataclass(frozen=True, slots=True)
class SequenceInfo:
    """What ends at a write site: the reads that the write depends on."""

    kind: SequenceKind
    reads: frozenset[int]


@dataclass(frozen=True, slots=True)
class Race:
    """A sequence, and a write in another thread that can interrupt it.

    `read`, `write` and `other` are site ids.
    """

    kind: SequenceKind
    read: int
    write: int
    other: int
    owner: str
    key: Key


class Channel(Protocol):
    """Carries ordering from one thread to another. Only its core looks inside."""


class Core(Protocol):
    def register(self, sequences: Mapping[int, SequenceInfo]) -> None:
        """Add the sequences found in one module, by the site of their write."""

    def new_channel(self) -> Channel: ...

    def on_read(self, owner: object, key: Key, site: int) -> None: ...

    def on_write(self, owner: object, key: Key, site: int) -> None: ...

    def on_acquire(self, lock: Channel) -> None:
        """Call after the real acquire."""

    def on_release(self, lock: Channel) -> None:
        """Call before the real release."""

    def on_send(self, channel: Channel) -> None:
        """Call before the real hand-off, such as `Thread.start` or `Queue.put`."""

    def on_receive(self, channel: Channel) -> None:
        """Call after the real hand-off, such as `Thread.join` or `Queue.get`."""

    def take_races(self) -> list[Race]:
        """Return the races found since the last call."""

    def end_test(self) -> None:
        """Forget every access, so that no race spans two tests."""

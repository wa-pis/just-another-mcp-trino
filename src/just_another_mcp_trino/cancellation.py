from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from threading import Event, Lock


@dataclass(frozen=True, slots=True)
class CancellationTarget:
    """A same-origin Trino next URI validated by the HTTP session."""

    uri: str = field(repr=False)
    query_id: str
    cancel: Callable[[], None] | None = field(default=None, repr=False, compare=False)


class StatementCancellation:
    """Share cancellation progress without sharing a cursor or HTTP session."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._stopped = False
        self._finished = False
        self._terminal = False
        self._query_id: str | None = None
        self._target: CancellationTarget | None = None
        self._previous_uri: str | None = None
        self._claimed_ids: set[str] = set()
        self._delivery_done = Event()
        self._delivery_done.set()

    def set(self) -> None:
        with self._lock:
            self._stopped = True

    def is_set(self) -> bool:
        with self._lock:
            return self._stopped

    @property
    def query_id(self) -> str | None:
        with self._lock:
            return self._query_id

    def publish(self, target: CancellationTarget) -> None:
        with self._lock:
            if self._finished or (self._terminal and target.query_id == self._query_id):
                return
            current = self._target
            if current is None or current.query_id != target.query_id:
                self._previous_uri = None
            elif current.uri != target.uri:
                self._previous_uri = current.uri
            self._target = target
            self._query_id = target.query_id
            self._terminal = False

    def mark_terminal(self, query_id: str) -> None:
        with self._lock:
            if self._finished or (self._target is not None and self._query_id != query_id):
                return
            self._target = None
            self._previous_uri = None
            self._query_id = query_id
            self._terminal = True

    def _available(self) -> CancellationTarget | None:
        target = self._target
        if (
            not self._stopped
            or target is None
            or target.cancel is None
            or target.query_id in self._claimed_ids
        ):
            return None
        return target

    @property
    def ready(self) -> bool:
        with self._lock:
            return self._available() is not None

    def deliver(self) -> None:
        """Claim only after obtaining a worker, then run the independent transport."""
        with self._lock:
            target = self._available()
            if target is None or target.cancel is None:
                return
            self._claimed_ids.add(target.query_id)
            self._delivery_done.clear()
        try:
            target.cancel()
        finally:
            self._delivery_done.set()

    def wait_for_delivery(self, timeout: float) -> None:
        """Allow the in-flight DELETE to finish before managed transaction cleanup."""
        self._delivery_done.wait(timeout)

    def claim_cursor_delete(self, uri: str) -> bool:
        """Reserve the DELETE from cursor.close(), even before a stop signal."""
        with self._lock:
            target = self._target
            if (
                self._finished
                or target is None
                or (uri != target.uri and uri != self._previous_uri)
                or target.query_id in self._claimed_ids
            ):
                return False
            self._claimed_ids.add(target.query_id)
            return True

    def finish(self) -> None:
        """Seal progress once the worker can no longer receive a Trino page."""
        with self._lock:
            self._finished = True

    @property
    def settled(self) -> bool:
        """Let the watcher exit after the worker finishes and claims are exhausted."""
        with self._lock:
            return self._finished and self._available() is None

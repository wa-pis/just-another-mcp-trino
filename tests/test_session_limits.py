"""Deterministic capacity, deadlines and concurrency for managed sessions."""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import Future
from dataclasses import dataclass, field
from threading import Event, Lock, Thread
from typing import TypeVar, cast

import pytest

from just_another_mcp_trino.client import ExecutionError, TrinoClient
from just_another_mcp_trino.config import SessionLimits
from just_another_mcp_trino.sessions import SessionError, SessionManager

WAIT = 5.0
T = TypeVar("T")


def background(call: Callable[[], T]) -> Future[T]:
    """Use a bounded wait even if a regression holds the manager lock."""
    future: Future[T] = Future()

    def run() -> None:
        try:
            future.set_result(call())
        except BaseException as error:
            future.set_exception(error)

    Thread(target=run, daemon=True).start()
    return future


@dataclass
class Gate:
    entered: Event = field(default_factory=Event)
    release: Event = field(default_factory=Event)

    def pause(self) -> None:
        self.entered.set()
        assert self.release.wait(2 * WAIT), "Test never released its controlled operation"


@dataclass
class Clock:
    now: float = 100.0

    def __call__(self) -> float:
        return self.now


@dataclass
class FakeConnection:
    closing: Gate | None = None
    close_calls: int = 0
    closed: bool = False

    def close(self) -> None:
        self.close_calls += 1
        if self.closing is not None:
            self.closing.pause()
        self.closed = True


class FakeClient:
    def __init__(self) -> None:
        self.attempts = 0
        self.connections: list[FakeConnection] = []
        self.before_connect: Callable[[int], None] | None = None
        self._lock = Lock()

    def connect(self, **context: object) -> FakeConnection:
        with self._lock:
            self.attempts += 1
            attempt = self.attempts
        if self.before_connect is not None:
            self.before_connect(attempt)
        connection = FakeConnection()
        with self._lock:
            self.connections.append(connection)
        return connection


def session_system(
    *, max_sessions: int = 4, max_sessions_per_client: int = 2
) -> tuple[SessionManager, FakeClient, Clock]:
    client, clock = FakeClient(), Clock()
    manager = SessionManager(
        cast(TrinoClient, client),
        limits=SessionLimits(
            max_sessions=max_sessions,
            max_sessions_per_client=max_sessions_per_client,
            idle_ttl_seconds=10,
            max_lifetime_seconds=30,
        ),
        clock=clock,
    )
    return manager, client, clock


def lease(manager: SessionManager, owner: object, handle: str) -> object:
    with manager.connection(owner, handle) as connection:
        return connection


def unknown_message(manager: SessionManager, owner: object) -> str:
    with pytest.raises(SessionError) as caught:
        lease(manager, owner, "nonexistent-handle")
    return str(caught.value)


def test_global_and_per_client_limits_count_live_and_active_connections() -> None:
    manager, client, _ = session_system(max_sessions=2, max_sessions_per_client=1)
    first, second, third = object(), object(), object()
    first_id = manager.open(first)
    with manager.connection(first, first_id) as connection:
        with pytest.raises(SessionError, match="(?i)limit"):
            background(lambda: manager.open(first)).result(WAIT)
        second_id = manager.open(second)
        with pytest.raises(SessionError, match="(?i)limit"):
            background(lambda: manager.open(third)).result(WAIT)
        assert client.attempts == 2
        assert connection is client.connections[0]
        assert not any(item.closed for item in client.connections)

    manager.close(second, second_id)
    third_id = manager.open(third)
    assert lease(manager, first, first_id) is client.connections[0]
    assert lease(manager, third, third_id) is client.connections[2]
    assert client.attempts == 3
    manager.close_owner(first)
    manager.close_owner(third)
    assert [item.close_calls for item in client.connections] == [1, 1, 1]


def test_same_id_is_busy_while_another_id_remains_available() -> None:
    manager, client, _ = session_system()
    owner = object()
    first, second = manager.open(owner), manager.open(owner)

    with manager.connection(owner, first) as connection:
        assert connection is client.connections[0]
        with pytest.raises(SessionError, match="(?i)busy"):
            background(lambda: lease(manager, owner, first)).result(WAIT)
        with pytest.raises(SessionError, match="(?i)busy"):
            background(lambda: manager.close(owner, first)).result(WAIT)
        assert (
            background(lambda: lease(manager, owner, second)).result(WAIT) is client.connections[1]
        )
        assert client.attempts == 2
        assert not any(item.closed for item in client.connections)

    assert lease(manager, owner, first) is client.connections[0]
    manager.close_owner(owner)
    assert [item.close_calls for item in client.connections] == [1, 1]


@pytest.mark.parametrize("reap", [False, True], ids=["lookup", "explicit-reaper"])
def test_idle_ttl_starts_at_lease_completion_and_expires_at_exact_deadline(reap: bool) -> None:
    manager, client, clock = session_system(max_sessions=1, max_sessions_per_client=1)
    owner = object()
    handle = manager.open(owner)
    clock.now = 109.0

    with manager.connection(owner, handle):
        clock.now = 119.0
        background(lambda: manager.expire_idle(owner)).result(WAIT)
        assert client.connections[0].close_calls == 0
        with pytest.raises(SessionError, match="(?i)busy"):
            background(lambda: lease(manager, owner, handle)).result(WAIT)

    clock.now = 128.999
    manager.expire_idle(owner)
    assert client.connections[0].close_calls == 0
    clock.now = 129.0
    if reap:
        manager.expire_idle(owner)
        assert client.connections[0].closed
    with pytest.raises(SessionError) as caught:
        lease(manager, owner, handle)
    assert str(caught.value) == unknown_message(manager, owner)
    assert client.connections[0].close_calls == 1
    assert client.attempts == 1

    replacement = manager.open(owner)
    assert replacement != handle
    manager.close(owner, replacement)


def test_owner_reaper_never_closes_another_peers_expired_connection() -> None:
    manager, client, clock = session_system()
    first, second = object(), object()
    manager.open(first)
    manager.open(second)
    clock.now = 110.0

    manager.expire_idle(first)
    assert [item.close_calls for item in client.connections] == [1, 0]
    manager.expire_idle(second)
    assert [item.close_calls for item in client.connections] == [1, 1]


def test_lifetime_deadline_blocks_new_leases_without_interrupting_active_one() -> None:
    manager, client, clock = session_system(max_sessions=1, max_sessions_per_client=1)
    owner, other = object(), object()
    handle = manager.open(owner)
    missing = unknown_message(manager, owner)

    with manager.connection(owner, handle):
        clock.now = 129.999
        with pytest.raises(SessionError, match="(?i)busy"):
            background(lambda: lease(manager, owner, handle)).result(WAIT)
        clock.now = 130.0
        with pytest.raises(SessionError) as caught:
            background(lambda: lease(manager, owner, handle)).result(WAIT)
        assert str(caught.value) == missing
        background(lambda: manager.expire_idle(owner)).result(WAIT)
        assert client.connections[0].close_calls == 0
        with pytest.raises(SessionError, match="(?i)limit"):
            background(lambda: manager.open(other)).result(WAIT)
        assert client.attempts == 1

    assert client.connections[0].close_calls == 1
    replacement = manager.open(other)
    manager.close(other, replacement)


@pytest.mark.parametrize("quota", ["global", "per-client"])
def test_opening_reservation_counts_toward_quota_before_factory_returns(quota: str) -> None:
    manager, client, _ = session_system(
        max_sessions=1 if quota == "global" else 2, max_sessions_per_client=1
    )
    owner, other = object(), object()
    gate = Gate()

    def pause_first(attempt: int) -> None:
        if attempt == 1:
            gate.pause()

    client.before_connect = pause_first
    opening = background(lambda: manager.open(owner))
    try:
        assert gate.entered.wait(WAIT)
        candidate = other if quota == "global" else owner
        with pytest.raises(SessionError, match="(?i)limit"):
            background(lambda: manager.open(candidate)).result(WAIT)
        assert client.attempts == 1
        if quota == "per-client":
            other_id = background(lambda: manager.open(other)).result(WAIT)
            background(lambda: manager.close(other, other_id)).result(WAIT)
    finally:
        gate.release.set()

    handle = opening.result(WAIT)
    manager.close(owner, handle)
    assert len(client.connections) == (1 if quota == "global" else 2)
    assert all(item.close_calls == 1 for item in client.connections)


def test_failed_factory_releases_its_reserved_slot() -> None:
    manager, client, _ = session_system(max_sessions=1, max_sessions_per_client=1)
    owner = object()

    def fail_first(attempt: int) -> None:
        if attempt == 1:
            raise ExecutionError("fixture connect failure")

    client.before_connect = fail_first
    with pytest.raises(ExecutionError):
        manager.open(owner)
    assert client.connections == []
    handle = manager.open(owner)
    assert client.attempts == 2
    manager.close(owner, handle)


def test_closing_reservation_is_held_until_resource_close_finishes() -> None:
    manager, client, _ = session_system(max_sessions=1, max_sessions_per_client=1)
    owner, other = object(), object()
    handle = manager.open(owner)
    gate = Gate()
    client.connections[0].closing = gate
    closing = background(lambda: manager.close(owner, handle))
    try:
        assert gate.entered.wait(WAIT)
        assert not client.connections[0].closed
        with pytest.raises(SessionError, match="(?i)limit"):
            background(lambda: manager.open(other)).result(WAIT)
        assert client.attempts == 1
    finally:
        gate.release.set()

    closing.result(WAIT)
    assert client.connections[0].closed
    replacement = manager.open(other)
    manager.close(other, replacement)
    assert [item.close_calls for item in client.connections] == [1, 1]


def test_close_owner_invalidates_active_handle_and_defers_resource_release() -> None:
    manager, client, _ = session_system(max_sessions=1, max_sessions_per_client=1)
    owner, other = object(), object()
    handle = manager.open(owner)
    missing = unknown_message(manager, owner)

    with manager.connection(owner, handle):
        background(lambda: manager.close_owner(owner)).result(WAIT)
        assert client.connections[0].close_calls == 0
        with pytest.raises(SessionError) as caught:
            background(lambda: lease(manager, owner, handle)).result(WAIT)
        assert str(caught.value) == missing
        with pytest.raises(SessionError, match="(?i)limit"):
            background(lambda: manager.open(other)).result(WAIT)
        assert client.attempts == 1

    manager.close_owner(owner)
    assert client.connections[0].close_calls == 1
    replacement = manager.open(other)
    manager.close(other, replacement)


def test_close_owner_retires_pending_open_and_discards_late_connection() -> None:
    manager, client, _ = session_system(max_sessions=1, max_sessions_per_client=1)
    owner, other = object(), object()
    gate = Gate()

    def pause_first(attempt: int) -> None:
        if attempt == 1:
            gate.pause()

    client.before_connect = pause_first
    opening = background(lambda: manager.open(owner))
    try:
        assert gate.entered.wait(WAIT)
        background(lambda: manager.close_owner(owner)).result(WAIT)
        with pytest.raises(SessionError, match="(?i)limit"):
            background(lambda: manager.open(other)).result(WAIT)
        assert client.attempts == 1
    finally:
        gate.release.set()

    with pytest.raises(SessionError):
        opening.result(WAIT)
    assert len(client.connections) == 1
    assert client.connections[0].closed
    assert client.connections[0].close_calls == 1
    replacement = manager.open(other)
    manager.close(other, replacement)

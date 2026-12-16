"""Ownership, context validation and connection identity for managed sessions."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, cast

import pytest
from pydantic import ValidationError

from just_another_mcp_trino.client import TrinoClient
from just_another_mcp_trino.sessions import SessionContext, SessionError, SessionManager


class FakeConnection:
    def __init__(self) -> None:
        self.close_calls = 0

    def close(self) -> None:
        self.close_calls += 1


class FakeClient:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.connections: list[FakeConnection] = []

    def connect(
        self,
        *,
        catalog: str | None = None,
        schema: str | None = None,
        timezone: str | None = None,
        session_properties: dict[str, str] | None = None,
    ) -> FakeConnection:
        self.calls.append(
            {
                "catalog": catalog,
                "schema": schema,
                "timezone": timezone,
                "session_properties": session_properties or None,
            }
        )
        connection = FakeConnection()
        self.connections.append(connection)
        return connection


@dataclass(frozen=True)
class Peer:
    user: str


@pytest.fixture
def manager_and_client() -> tuple[SessionManager, FakeClient]:
    client = FakeClient()
    return SessionManager(cast(TrinoClient, client)), client


def test_context_overrides_are_validated_and_isolated_between_connections(
    manager_and_client: tuple[SessionManager, FakeClient],
) -> None:
    manager, client = manager_and_client
    owner = object()
    properties = {"join_distribution_type": "BROADCAST", "task_concurrency": "4"}
    fields = {
        "catalog": "memory",
        "schema": "scratch",
        "timezone": "Europe/Paris",
        "session_properties": properties,
    }
    context = SessionContext.model_validate(fields)

    first = manager.open(owner, context)
    assert client.calls == [fields]
    # A connection's mutable property state may change without influencing the
    # initial context or another connection opened with the same context.
    client.calls[0]["session_properties"]["task_concurrency"] = "8"
    assert context.session_properties is not None
    assert context.session_properties["task_concurrency"] == "4"
    second = manager.open(owner, context)
    without_context = manager.open(owner)

    assert client.calls[1] == fields
    assert client.calls[2] == {
        "catalog": None,
        "schema": None,
        "timezone": None,
        "session_properties": None,
    }
    with manager.connection(owner, first) as connection:
        assert connection is client.connections[0]
    with manager.connection(owner, first) as connection:
        assert connection is client.connections[0]
    with manager.connection(owner, second) as connection:
        assert connection is client.connections[1]
    with manager.connection(owner, without_context) as connection:
        assert connection is client.connections[2]
    assert len(client.calls) == 3
    assert [connection.close_calls for connection in client.connections] == [0, 0, 0]

    for session_id in (first, second, without_context):
        manager.close(owner, session_id)
    assert [connection.close_calls for connection in client.connections] == [1, 1, 1]


def test_handles_are_opaque_distinct_and_not_reused_after_close(
    manager_and_client: tuple[SessionManager, FakeClient],
) -> None:
    manager, client = manager_and_client
    owner = "mcp-client-with-private-identity-18473"
    context = SessionContext.model_validate(
        {"catalog": "private_catalog_93170", "schema": "private_schema_13944"}
    )
    handles = set()
    for _ in range(8):
        handle = manager.open(owner, context)
        assert isinstance(handle, str)
        assert re.fullmatch(r"[A-Za-z0-9_-]{22,}", handle)
        assert owner not in handle
        assert "private_catalog_93170" not in handle
        assert "private_schema_13944" not in handle
        assert handle not in handles
        handles.add(handle)
        manager.close(owner, handle)
    assert len(client.connections) == 8
    assert all(connection.close_calls == 1 for connection in client.connections)


def test_unknown_foreign_and_closed_handles_never_connect_or_disclose_ownership(
    manager_and_client: tuple[SessionManager, FakeClient],
) -> None:
    manager, client = manager_and_client
    # Equal metadata does not make two MCP peers the same owner.
    owner, stranger = Peer("analyst"), Peer("analyst")
    known = manager.open(owner)
    unknown = "not-a-registered-session-handle"
    messages = set()

    def rejected(caller: object, session_id: str) -> None:
        with pytest.raises(SessionError) as borrow_error, manager.connection(caller, session_id):
            pytest.fail("Unauthorised connection was yielded")
        with pytest.raises(SessionError) as close_error:
            manager.close(caller, session_id)
        messages.update((str(borrow_error.value), str(close_error.value)))
        assert len(client.calls) == 1

    rejected(owner, unknown)
    rejected(stranger, known)
    assert client.connections[0].close_calls == 0
    with manager.connection(owner, known) as connection:
        assert connection is client.connections[0]
    manager.close(owner, known)
    rejected(owner, known)
    rejected(stranger, known)

    assert len(messages) == 1
    message = messages.pop()
    assert message and known not in message and unknown not in message
    assert client.connections[0].close_calls == 1


def test_closing_one_owner_releases_only_its_connections_exactly_once(
    manager_and_client: tuple[SessionManager, FakeClient],
) -> None:
    manager, client = manager_and_client
    owner, other_owner = object(), object()
    first = manager.open(owner)
    second = manager.open(owner)
    other = manager.open(other_owner)

    manager.close_owner(owner)
    manager.close_owner(owner)
    assert [connection.close_calls for connection in client.connections] == [1, 1, 0]
    for session_id in (first, second):
        with pytest.raises(SessionError), manager.connection(owner, session_id):
            pytest.fail("Closed owner connection was yielded")
    with manager.connection(other_owner, other) as connection:
        assert connection is client.connections[2]
    assert len(client.calls) == 3
    manager.close(other_owner, other)
    assert [connection.close_calls for connection in client.connections] == [1, 1, 1]


def test_unowned_session_is_not_created(
    manager_and_client: tuple[SessionManager, FakeClient],
) -> None:
    manager, client = manager_and_client
    with pytest.raises((SessionError, ValueError)):
        manager.open(None)
    assert client.calls == []


@pytest.mark.parametrize(
    "values",
    [
        {"catalog": ""},
        {"catalog": "memory\r\nX-Trino-User: fake"},
        {"catalog": 12},
        {"schema": "  "},
        {"schema": "default\x00"},
        {"timezone": "Not/A_Real_Zone"},
        {"session_properties": '{"task_concurrency": "4"}'},
        {"session_properties": {"task_concurrency": 4}},
        {"session_properties": {"bad,key": "value"}},
        {"session_properties": {"bad=key": "value"}},
        {"session_properties": {"task_concurrency": "4\nX-Trino-User: fake"}},
        {"session_properties": {"query_max_run_time": "999h"}},
        {"session_properties": {"QUERY_MAX_RUN_TIME": "999h"}},
        {"session_properties": {"time_zone_id": "Europe/Paris"}},
        {"host": "another.example"},
        {"user": "override-user"},
        {"access_mode": "full"},
        {"password": "unique-session-password-marker"},
        {"extra_credentials": {"secret": "unique-session-password-marker"}},
    ],
)
def test_invalid_or_privileged_initial_session_context_is_rejected(
    values: dict[str, Any],
) -> None:
    with pytest.raises(ValidationError) as caught:
        SessionContext.model_validate(values)
    assert "unique-session-password-marker" not in str(caught.value)


def test_mutated_properties_are_revalidated_before_connecting(
    manager_and_client: tuple[SessionManager, FakeClient],
) -> None:
    manager, client = manager_and_client
    context = SessionContext.model_validate({"session_properties": {"task_concurrency": "4"}})
    assert context.session_properties is not None
    context.session_properties["query_max_run_time"] = "999h"
    with pytest.raises((SessionError, ValueError)):
        manager.open(object(), context)
    assert client.calls == []

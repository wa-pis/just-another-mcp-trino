"""Managed session limits at the public MCP boundary."""

from __future__ import annotations

import asyncio
import os
from threading import Event
from typing import Any

import pytest
from mcp import Client
from mcp.types import CallToolResult
from support.mcp import mcp_client
from support.wire import WireCoordinator, WireRequest, WireResponse, column
from trino.dbapi import Connection

from just_another_mcp_trino.config import Settings
from just_another_mcp_trino.server import create_server

_ERROR_FIELDS = {"message", "error_name", "error_code", "query_id", "outcome"}
_PRIVATE = "private-session-limit-fixture"
_MISSING = "A" * 43


def _success(result: CallToolResult) -> dict[str, Any]:
    assert not result.is_error, result.content
    assert isinstance(result.structured_content, dict)
    return result.structured_content


def _local_error(result: CallToolResult, *private: str) -> dict[str, Any]:
    assert result.is_error
    data = result.structured_content
    assert isinstance(data, dict)
    assert set(data) == _ERROR_FIELDS
    assert data["query_id"] is None
    assert data["outcome"] is None
    assert isinstance(data["message"], str) and data["message"]
    wire = result.model_dump_json()
    assert all(value not in wire for value in (_PRIVATE, *private))
    return data


async def _open(client: Client, **context: Any) -> str:
    result = _success(await client.call_tool("open_session", context))
    assert set(result) == {"session_id"}
    handle = result["session_id"]
    assert isinstance(handle, str) and len(handle) == 43 and handle != _MISSING
    return handle


async def _close(client: Client, handle: str) -> None:
    assert _success(await client.call_tool("close_session", {"session_id": handle})) == {
        "closed": True
    }


async def _read(client: Client, number: int, handle: str | None = None) -> None:
    args: dict[str, Any] = {"sql": f"SELECT {number}"}
    if handle is not None:
        args["session_id"] = handle
    result = _success(await client.call_tool("execute", args))
    assert result["rows"] == [[number]]
    assert result["completion"] == "completed"


def _number_response(
    coordinator: WireCoordinator, request: WireRequest, allowed: set[str]
) -> WireResponse:
    assert request.method == "POST"
    assert request.path == "/v1/statement"
    assert request.body in allowed
    number = int(request.body.removeprefix("SELECT "))
    return WireResponse(
        coordinator.page(f"limits-{number}", columns=[column("n", "bigint")], data=[[number]])
    )


@pytest.fixture
def clean_trino_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in os.environ:
        if key.startswith("TRINO_"):
            monkeypatch.delenv(key)


@pytest.mark.usefixtures("clean_trino_environment")
def test_global_and_per_client_session_quotas_over_mcp() -> None:
    def respond(request: WireRequest) -> WireResponse:
        return _number_response(coordinator, request, {"SELECT 11", "SELECT 22"})

    async def run() -> None:
        server = create_server(
            Settings(
                host="127.0.0.1",
                port=coordinator.port,
                http_scheme="http",
                user="wire-tester",
                max_sessions=3,
                max_sessions_per_client=2,
            )
        )
        async with (
            Client(server, cache=None, read_timeout_seconds=8) as first,
            Client(server, cache=None, read_timeout_seconds=8) as second,
        ):
            first_handle = await _open(first)
            first_extra = await _open(first)

            async def expect_limit(client: Client) -> None:
                error = _local_error(await client.call_tool("open_session", {"catalog": _PRIVATE}))
                assert any(
                    term in error["message"].casefold() for term in ("limit", "quota", "maximum")
                )

            # First peer is at its own cap while there is still a global slot.
            await expect_limit(first)
            second_handle = await _open(second)
            # Second peer is below its cap, but all three global slots are in use.
            await expect_limit(second)
            assert coordinator.requests == []

            await _close(first, first_extra)
            replacement = await _open(second)
            assert len({first_handle, first_extra, second_handle, replacement}) == 4
            # Rejected opens and an explicit close must not evict other handles.
            await _read(first, 11, first_handle)
            await _read(second, 22, second_handle)

    with WireCoordinator(respond) as coordinator:
        asyncio.run(run())
    assert [request.body for request in coordinator.requests] == ["SELECT 11", "SELECT 22"]


def test_stdio_busy_handle_does_not_block_independent_calls() -> None:
    started = Event()
    release = Event()
    allowed = {"SELECT 101", "SELECT 201", "SELECT 301", "SELECT 102"}

    def respond(request: WireRequest) -> WireResponse:
        response = _number_response(coordinator, request, allowed)
        if request.body == "SELECT 101":
            started.set()
            assert release.wait(20), "Test did not release its gated response"
        return response

    async def run() -> None:
        async with mcp_client(coordinator, timeout_seconds=15) as client:
            first = await _open(client, catalog=_PRIVATE)
            second = await _open(client)
            active = asyncio.create_task(_read(client, 101, first))
            try:
                assert await asyncio.to_thread(started.wait, 6)
                async with asyncio.timeout(6):
                    for name, args in (
                        ("execute", {"sql": "SELECT 999", "session_id": first}),
                        ("close_session", {"session_id": first}),
                    ):
                        result = _local_error(await client.call_tool(name, args), first)
                        assert "busy" in result["message"].casefold()
                    assert [request.body for request in coordinator.requests] == ["SELECT 101"]
                    await _read(client, 201, second)
                    await _read(client, 301)
                    assert not active.done()
            finally:
                release.set()
                await active
            await _read(client, 102, first)
            await _close(client, first)
            await _close(client, second)

    with WireCoordinator(respond) as coordinator:
        asyncio.run(run())
    assert [request.body for request in coordinator.requests] == [
        "SELECT 101",
        "SELECT 201",
        "SELECT 301",
        "SELECT 102",
    ]


def test_stdio_idle_expiry_frees_capacity_and_rejects_stale_handles() -> None:
    environment = {
        "TRINO_MAX_SESSIONS": "1",
        "TRINO_MAX_SESSIONS_PER_CLIENT": "1",
        "TRINO_SESSION_IDLE_TTL_SECONDS": "2",
        "TRINO_SESSION_MAX_LIFETIME_SECONDS": "60",
    }

    def respond(request: WireRequest) -> WireResponse:
        return _number_response(coordinator, request, {"SELECT 42"})

    async def run() -> None:
        async with mcp_client(coordinator, environment=environment) as client:
            capabilities = _success(await client.call_tool("get_capabilities", {}))
            assert {
                key: capabilities[key]
                for key in (
                    "max_sessions",
                    "max_sessions_per_client",
                    "session_idle_ttl_seconds",
                    "session_max_lifetime_seconds",
                )
            } == {
                "max_sessions": 1,
                "max_sessions_per_client": 1,
                "session_idle_ttl_seconds": 2,
                "session_max_lifetime_seconds": 60,
            }
            expired = await _open(client, catalog=_PRIVATE)
            # No MCP calls during the idle window; allow a full reaper interval.
            await asyncio.sleep(3.2)
            fresh = await _open(client)
            assert fresh != expired

            async def rejected(handle: str) -> dict[str, Any]:
                result = await client.call_tool(
                    "execute", {"sql": "SELECT 999", "session_id": handle}
                )
                return _local_error(result, handle)

            assert await rejected(expired) == await rejected(_MISSING)
            assert _local_error(
                await client.call_tool("close_session", {"session_id": expired}), expired
            ) == await rejected(_MISSING)
            assert coordinator.requests == []

            await _read(client, 42, fresh)
            await _close(client, fresh)

    with WireCoordinator(respond) as coordinator:
        asyncio.run(run())
    assert [request.body for request in coordinator.requests] == ["SELECT 42"]


@pytest.mark.usefixtures("clean_trino_environment")
def test_idle_reaper_closes_driver_without_more_peer_requests(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    closed = Event()
    normal_close = Connection.close

    def observe_close(connection: Connection) -> None:
        normal_close(connection)
        closed.set()

    monkeypatch.setattr(Connection, "close", observe_close)

    def unexpected_wire(request: WireRequest) -> WireResponse:
        raise AssertionError(f"Opening and reaping must not submit SQL: {request.method}")

    async def run() -> None:
        server = create_server(
            Settings(
                host="127.0.0.1",
                port=coordinator.port,
                http_scheme="http",
                user="wire-tester",
                session_idle_ttl_seconds=1,
            )
        )
        async with Client(server, cache=None, read_timeout_seconds=8) as client:
            handle = await _open(client)
            assert not closed.is_set()
            # Wait on a local close signal, not another call that could sweep
            # lazily; this is also before the MCP peer's EOF cleanup can run.
            assert await asyncio.to_thread(closed.wait, 6)
            result = await client.call_tool("close_session", {"session_id": handle})
            _local_error(result, handle)
            assert coordinator.requests == []

    with WireCoordinator(unexpected_wire) as coordinator:
        asyncio.run(run())

"""Prove write ambiguity against a stateful local coordinator over real MCP stdio."""

from __future__ import annotations

import asyncio
import json
import os
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from threading import Event
from typing import Any

import pytest
from mcp import Client
from mcp.types import CallToolResult
from support.mcp import mcp_client
from support.wire import WireCoordinator, WireRequest, WireResponse, column
from test_mcp_statement_cancellation import _Peer

_FULL = {"TRINO_ACCESS_MODE": "full"}
_TIMEOUT = 6
_WRITE = "INSERT INTO memory.default.ambiguity_fixture VALUES (7)"
_AUDIT = "SELECT n FROM memory.default.ambiguity_fixture ORDER BY n"
_ID = "fixture-write-ambiguity"
_PRIVATE_URI = "private-fixture-write-continuation"
_PRIVATE_DELETE = "private-fixture-delete-diagnostic"
_PRIVATE_REASON = "private-fixture-cancel-reason"
_PAGE = f"/v1/statement/executing/{_ID}/1?token={_PRIVATE_URI}"
_NEXT = f"/v1/statement/executing/{_ID}/2?token={_PRIVATE_URI}"
_TX = "8f135be5-4bab-41f0-a378-bb9c82132074"
_FIELDS = {"message", "error_name", "error_code", "query_id", "outcome"}


def _trace(coordinator: WireCoordinator) -> list[tuple[str, str, str]]:
    return [(request.method, request.path, request.body) for request in coordinator.requests]


def _audit_rows(coordinator: WireCoordinator, rows: list[int]) -> WireResponse:
    return WireResponse(
        coordinator.page(
            "independent-fixture-audit", columns=[column("n", "bigint")], data=[[n] for n in rows]
        )
    )


def _success(result: CallToolResult) -> dict[str, Any]:
    assert not result.is_error, result.structured_content
    assert isinstance(result.structured_content, dict)
    return result.structured_content


def _error(
    result: CallToolResult,
    *,
    query_id: str | None,
    name: str = "TRINO_RESPONSE_LOST",
    code: int | None = None,
    outcome: str | None = "outcome_unknown",
) -> dict[str, Any]:
    assert result.is_error, result.structured_content
    error = result.structured_content
    assert isinstance(error, dict) and set(error) == _FIELDS
    assert error["error_name"] == name
    assert error["error_code"] == code
    assert error["query_id"] == query_id
    assert error["outcome"] == outcome
    message = error["message"].casefold()
    assert message
    assert not any(
        claim in message
        for claim in ("successfully rolled back", "rollback confirmed", "no changes were made")
    )
    assert _PRIVATE_URI not in result.model_dump_json()
    return error


async def _execute(client: Client, sql: str, handle: str | None = None) -> CallToolResult:
    args = {"sql": sql} if handle is None else {"sql": sql, "session_id": handle}
    return await client.call_tool("execute", args)


@pytest.mark.parametrize("phase", ["post", "get"])
def test_lost_terminal_insert_reply_does_not_repeat_an_already_applied_write(phase: str) -> None:
    committed: list[int] = []

    def respond(request: WireRequest) -> WireResponse:
        if request.method == "POST":
            assert request.path == "/v1/statement"
            if request.body == _AUDIT:
                return _audit_rows(coordinator, committed)
            assert request.body == _WRITE
            if phase == "post":
                committed.append(7)
                return WireResponse(disconnect=True)
            return WireResponse(coordinator.page(_ID, next_path=_PAGE))
        assert phase == "get"
        assert (request.path, request.body) == (_PAGE, "")
        if request.method == "GET":
            # Make the effect visible before discarding the coordinator's
            # terminal response. A repeated submission would apply it again.
            committed.append(7)
            return WireResponse(disconnect=True)
        assert request.method == "DELETE"
        return WireResponse(status=204)

    async def run() -> None:
        async with mcp_client(coordinator, environment=_FULL) as client:
            response = await _execute(client, _WRITE)
            error = _error(response, query_id=_ID if phase == "get" else None)
            assert "may have run" in error["message"].casefold()
            probe = _success(await _execute(client, _AUDIT))
            assert probe["rows"] == [[7]] and probe["completion"] == "completed"

    with WireCoordinator(respond) as coordinator:
        asyncio.run(run())
    expected = [("POST", "/v1/statement", _WRITE)]
    if phase == "get":
        expected.extend([("GET", _PAGE, ""), ("DELETE", _PAGE, "")])
    expected.append(("POST", "/v1/statement", _AUDIT))
    assert _trace(coordinator) == expected
    assert committed == [7]


def test_lost_commit_confirmation_cannot_undo_a_commit_already_visible_to_another_read() -> None:
    committed: list[int] = []
    staged: list[int] = []
    transaction_open = False

    def respond(request: WireRequest) -> WireResponse:
        nonlocal transaction_open
        tx = request.headers.get("x-trino-transaction-id")
        if request.method != "POST":
            assert (request.path, request.body) == (_PAGE, "")
            if request.method == "GET":
                assert tx == _TX and transaction_open and staged == [7]
                committed.extend(staged)
                staged.clear()
                transaction_open = False
                # COMMIT was applied; its terminal acknowledgment and clear
                # header did not reach the MCP server.
                return WireResponse(disconnect=True)
            assert request.method == "DELETE"
            assert not transaction_open
            return WireResponse(status=204)
        assert request.path == "/v1/statement"
        if request.body == "START TRANSACTION":
            assert tx == "NONE" and not transaction_open
            transaction_open = True
            return WireResponse(
                coordinator.page("begin-fixture", updateType="START TRANSACTION"),
                headers={"X-Trino-Started-Transaction-Id": _TX},
            )
        if request.body == _WRITE:
            assert tx == _TX and transaction_open
            staged.append(7)
            return WireResponse(
                coordinator.page("staged-fixture", updateType="INSERT", updateCount=1)
            )
        if request.body == "COMMIT":
            assert tx == _TX and transaction_open
            return WireResponse(coordinator.page(_ID, next_path=_PAGE))
        if request.body == "ROLLBACK":
            assert tx == _TX and not transaction_open and not staged
            return WireResponse(
                coordinator.page(
                    "cleanup-fixture",
                    stats={"state": "FAILED"},
                    error={
                        "errorName": "UNKNOWN_TRANSACTION",
                        "errorCode": 20,
                        "errorType": "USER_ERROR",
                        "message": "Fixture commit already closed the transaction.",
                    },
                )
            )
        assert request.body == _AUDIT and tx in {None, "NONE"}
        return _audit_rows(coordinator, committed)

    async def run() -> None:
        async with mcp_client(coordinator, environment=_FULL) as client:
            handle = _success(await client.call_tool("open_session", {}))["session_id"]
            assert (
                _success(await _execute(client, "START TRANSACTION", handle))["completion"]
                == "completed"
            )
            insert = _success(await _execute(client, _WRITE, handle))
            assert insert["completion"] == "completed" and insert["update_count"] == 1
            assert _success(await _execute(client, _AUDIT))["rows"] == []
            result = await _execute(client, "COMMIT", handle)
            _error(result, query_id=_ID)
            assert "cleanup-fixture" not in result.model_dump_json()
            stale = await _execute(client, _AUDIT, handle)
            unknown = await _execute(client, _AUDIT, "A" * 43)
            assert stale.is_error and unknown.is_error
            assert stale.structured_content == unknown.structured_content
            assert _success(await _execute(client, _AUDIT))["rows"] == [[7]]

    with WireCoordinator(respond) as coordinator:
        asyncio.run(run())
    assert _trace(coordinator) == [
        ("POST", "/v1/statement", "START TRANSACTION"),
        ("POST", "/v1/statement", _WRITE),
        ("POST", "/v1/statement", _AUDIT),
        ("POST", "/v1/statement", "COMMIT"),
        ("GET", _PAGE, ""),
        ("DELETE", _PAGE, ""),
        ("POST", "/v1/statement", "ROLLBACK"),
        ("POST", "/v1/statement", _AUDIT),
    ]
    assert committed == [7] and staged == [] and not transaction_open


@asynccontextmanager
async def _full_peer(coordinator: WireCoordinator) -> AsyncIterator[_Peer]:
    env = {key: value for key, value in os.environ.items() if not key.startswith("TRINO_")}
    env.update(
        _FULL,
        TRINO_HOST="127.0.0.1",
        TRINO_PORT=str(coordinator.port),
        TRINO_HTTP_SCHEME="http",
        TRINO_USER="wire-tester",
        TRINO_AUTH_MODE="none",
        TRINO_REQUEST_TIMEOUT_SECONDS="20",
        TRINO_QUERY_TIMEOUT_SECONDS="30",
    )
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "just_another_mcp_trino",
        env=env,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        peer = _Peer(process)
        initialization = await peer.call(
            "initialize",
            {
                "protocolVersion": "2025-11-25",
                "capabilities": {},
                "clientInfo": {"name": "write-ambiguity-fixture", "version": "1"},
            },
        )
        assert initialization["protocolVersion"] == "2025-11-25"
        await peer.send("notifications/initialized", {})
        yield peer
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()


def test_failed_delete_after_real_mcp_cancel_does_not_hide_or_repeat_applied_write() -> None:
    committed: list[int] = []
    get_entered = Event()
    delete_seen = Event()
    release_get = Event()

    def respond(request: WireRequest) -> WireResponse:
        if request.method == "POST":
            assert request.path == "/v1/statement"
            if request.body == _AUDIT:
                return _audit_rows(coordinator, committed)
            assert request.body == _WRITE
            committed.append(7)
            return WireResponse(coordinator.page(_ID, next_path=_PAGE))
        assert (request.path, request.body) == (_PAGE, "")
        if request.method == "GET":
            get_entered.set()
            assert release_get.wait(2 * _TIMEOUT), "Test did not release its blocked GET"
            return WireResponse(coordinator.page(_ID, next_path=_NEXT))
        assert request.method == "DELETE"
        assert not release_get.is_set()
        delete_seen.set()
        return WireResponse(status=500, raw_body=_PRIVATE_DELETE.encode())

    async def run() -> None:
        async with _full_peer(coordinator) as peer:
            pending = await peer.start_tool("execute", sql=_WRITE)
            try:
                assert await asyncio.to_thread(get_entered.wait, _TIMEOUT)
                await peer.send(
                    "notifications/cancelled", {"requestId": pending, "reason": _PRIVATE_REASON}
                )
                assert await asyncio.to_thread(delete_seen.wait, _TIMEOUT)
                audit = await peer.tool("execute", sql=_AUDIT)
                assert not audit.get("isError")
                assert audit["structuredContent"]["rows"] == [[7]]
            finally:
                release_get.set()
            remaining, stderr = await peer.finish()
            assert all(frame.get("id") != pending for frame in remaining)
            assert "did not confirm statement cancellation (http 500)" in stderr.casefold()
            assert "rollback confirmed" not in stderr.casefold()
            visible = stderr + json.dumps(remaining)
            for private in (_PRIVATE_URI, _PRIVATE_DELETE, _PRIVATE_REASON, _WRITE):
                assert private not in visible

    with WireCoordinator(respond) as coordinator:
        asyncio.run(run())
    assert _trace(coordinator) == [
        ("POST", "/v1/statement", _WRITE),
        ("GET", _PAGE, ""),
        ("DELETE", _PAGE, ""),
        ("POST", "/v1/statement", _AUDIT),
    ]
    assert committed == [7]


def test_late_native_failure_after_provisional_write_count_does_not_promise_rollback() -> None:
    committed: list[int] = []
    bulk_write = "INSERT INTO memory.default.ambiguity_fixture VALUES (7), (8), (9)"
    message = "Fixture connector stopped during the write."

    def respond(request: WireRequest) -> WireResponse:
        if request.method == "POST":
            assert request.path == "/v1/statement"
            if request.body == _AUDIT:
                return _audit_rows(coordinator, committed)
            assert request.body == bulk_write
            return WireResponse(
                coordinator.page(
                    _ID,
                    columns=[column("rows", "bigint")],
                    data=[[3]],
                    updateType="INSERT",
                    updateCount=3,
                    next_path=_PAGE,
                )
            )
        assert (request.method, request.path, request.body) == ("GET", _PAGE, "")
        committed.append(7)
        return WireResponse(
            coordinator.page(
                _ID,
                stats={"state": "FAILED"},
                error={
                    "errorName": "EXCEEDED_WRITE_LIMIT",
                    "errorCode": 131083,
                    "errorType": "INSUFFICIENT_RESOURCES",
                    "message": message,
                },
            )
        )

    async def run() -> None:
        async with mcp_client(coordinator, environment=_FULL) as client:
            result = await _execute(client, bulk_write)
            error = _error(
                result, query_id=_ID, name="EXCEEDED_WRITE_LIMIT", code=131083, outcome=None
            )
            assert message in error["message"]
            assert _success(await _execute(client, _AUDIT))["rows"] == [[7]]

    with WireCoordinator(respond) as coordinator:
        asyncio.run(run())
    assert _trace(coordinator) == [
        ("POST", "/v1/statement", bulk_write),
        ("GET", _PAGE, ""),
        ("POST", "/v1/statement", _AUDIT),
    ]
    assert committed == [7]

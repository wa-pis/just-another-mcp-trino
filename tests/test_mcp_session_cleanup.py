"""Verify managed transaction cleanup through the real MCP and Trino clients."""

from __future__ import annotations

import asyncio
import json
import os
import sys
from threading import Barrier, Event
from typing import Any, Literal

import pytest
from mcp import Client
from mcp.types import CallToolResult
from support.mcp import mcp_client
from support.wire import WireCoordinator, WireRequest, WireResponse, column

_FULL = {"TRINO_ACCESS_MODE": "full"}
_TIMEOUT = 8
_TX = "8f135be5-4bab-41f0-a378-bb9c82132074"
_NONE = "NONE"
_HEADER = "x-trino-transaction-id"
_STARTED = {"X-Trino-Started-Transaction-Id": _TX}
_CLEARED = {"X-Trino-Clear-Transaction-Id": "true"}
_UNKNOWN = "A" * 43
_ERROR_FIELDS = {"message", "error_name", "error_code", "query_id", "outcome"}


def _success(result: CallToolResult) -> dict[str, Any]:
    assert not result.is_error, result.structured_content
    assert isinstance(result.structured_content, dict)
    return result.structured_content


def _error(result: CallToolResult) -> dict[str, Any]:
    assert result.is_error, result.structured_content
    assert isinstance(result.structured_content, dict)
    assert set(result.structured_content) == _ERROR_FIELDS
    assert result.structured_content["message"]
    return result.structured_content


async def _open(client: Client, catalog: str = "cleanup") -> str:
    payload = _success(await client.call_tool("open_session", {"catalog": catalog}))
    handle = payload["session_id"]
    assert isinstance(handle, str) and len(handle) == 43 and handle != _UNKNOWN
    return handle


async def _execute(client: Client, sql: str, handle: str) -> CallToolResult:
    return await client.call_tool("execute", {"sql": sql, "session_id": handle})


async def _close(client: Client, handle: str) -> CallToolResult:
    return await client.call_tool("close_session", {"session_id": handle})


async def _start(client: Client) -> str:
    handle = await _open(client)
    started = _success(await _execute(client, "START TRANSACTION", handle))
    assert started["completion"] == "completed"
    assert started["update_type"] == "START TRANSACTION"
    return handle


async def _stale(client: Client, handle: str) -> None:
    stale = _error(await _execute(client, "SELECT 999", handle))
    assert stale == _error(await _execute(client, "SELECT 999", _UNKNOWN))
    assert stale == _error(await _close(client, handle))
    assert all(stale[field] is None for field in ("query_id", "error_code", "outcome"))
    assert handle not in stale["message"]


async def _fresh_read(client: Client, *, stale: str) -> None:
    fresh = await _open(client, "fresh")
    assert fresh != stale
    assert _success(await _execute(client, "SELECT 12", fresh))["rows"] == [[12]]
    assert _success(await _close(client, fresh)) == {"closed": True}


def _context(request: WireRequest, tx: str = _TX, catalog: str = "cleanup") -> None:
    assert request.headers.get(_HEADER) == tx
    assert request.headers.get("x-trino-catalog") == catalog


def _post(request: WireRequest, sql: str, tx: str, catalog: str = "cleanup") -> None:
    assert (request.method, request.path, request.body) == ("POST", "/v1/statement", sql)
    _context(request, tx, catalog)


def _start_response(coordinator: WireCoordinator, request: WireRequest) -> WireResponse:
    _post(request, "START TRANSACTION", _NONE)
    return WireResponse(
        coordinator.page("transaction-opened", updateType="START TRANSACTION"), headers=_STARTED
    )


def _rollback_response(
    coordinator: WireCoordinator,
    request: WireRequest,
    *,
    cleared: bool = True,
    catalog: str = "cleanup",
) -> WireResponse:
    _post(request, "ROLLBACK", _TX, catalog)
    return WireResponse(
        coordinator.page("transaction-cleanup", updateType="ROLLBACK"),
        headers=_CLEARED if cleared else {},
    )


def _fresh_response(coordinator: WireCoordinator, request: WireRequest) -> WireResponse:
    _post(request, "SELECT 12", _NONE, "fresh")
    return WireResponse(
        coordinator.page("fresh-read", columns=[column("n", "bigint")], data=[[12]])
    )


def _posts(coordinator: WireCoordinator) -> list[str]:
    return [request.body for request in coordinator.requests if request.method == "POST"]


@pytest.mark.parametrize("response", ["confirmed", "lost", "missing_clear"])
def test_explicit_close_rolls_back_once_and_always_invalidates_the_handle(
    response: Literal["confirmed", "lost", "missing_clear"],
) -> None:
    def respond(request: WireRequest) -> WireResponse:
        if request.body == "START TRANSACTION":
            return _start_response(coordinator, request)
        if request.body == "SELECT 12":
            return _fresh_response(coordinator, request)
        if response == "lost":
            _post(request, "ROLLBACK", _TX)
            return WireResponse(disconnect=True)
        return _rollback_response(coordinator, request, cleared=response == "confirmed")

    async def run() -> None:
        async with mcp_client(coordinator, environment=_FULL) as client:
            handle = await _start(client)
            result = await _close(client, handle)
            if response == "confirmed":
                assert _success(result) == {"closed": True}
            else:
                details = _error(result)
                assert details["outcome"] == "outcome_unknown"
                assert details["query_id"] == (
                    "transaction-cleanup" if response == "missing_clear" else None
                )
                assert handle not in result.model_dump_json()
                assert _TX not in result.model_dump_json()
            await _stale(client, handle)
            await _fresh_read(client, stale=handle)

    with WireCoordinator(respond) as coordinator:
        asyncio.run(run())
    assert _posts(coordinator) == ["START TRANSACTION", "ROLLBACK", "SELECT 12"]


@pytest.mark.parametrize("trigger", ["idle_expiry", "stdio_eof"])
def test_idle_transaction_is_rolled_back_without_a_followup_mcp_call(
    trigger: Literal["idle_expiry", "stdio_eof"],
) -> None:
    observed = Event()

    def respond(request: WireRequest) -> WireResponse:
        if request.body == "START TRANSACTION":
            return _start_response(coordinator, request)
        response = _rollback_response(coordinator, request)
        observed.set()
        return response

    async def run() -> None:
        environment = dict(_FULL)
        if trigger == "idle_expiry":
            environment["TRINO_SESSION_IDLE_TTL_SECONDS"] = "1"
        async with mcp_client(coordinator, environment=environment) as client:
            handle = await _start(client)
            if trigger == "idle_expiry":
                # Wait for the HTTP cleanup itself, without triggering a sweep
                # via an open, close or execute request.
                assert await asyncio.to_thread(observed.wait, _TIMEOUT)
                await _stale(client, handle)
            else:
                assert not observed.is_set()
        assert observed.is_set()

    with WireCoordinator(respond) as coordinator:
        asyncio.run(run())
    assert _posts(coordinator) == ["START TRANSACTION", "ROLLBACK"]


def test_stdio_eof_rolls_back_independent_idle_transactions_in_parallel() -> None:
    transactions = {"first": "fixture-tx-first", "second": "fixture-tx-second"}
    both_rolling_back = Barrier(parties=len(transactions), timeout=3)

    def respond(request: WireRequest) -> WireResponse:
        catalog = request.headers["x-trino-catalog"]
        tx = transactions[catalog]
        if request.body == "START TRANSACTION":
            _post(request, "START TRANSACTION", _NONE, catalog)
            return WireResponse(
                coordinator.page(f"opened-{catalog}", updateType="START TRANSACTION"),
                headers={"X-Trino-Started-Transaction-Id": tx},
            )
        _post(request, "ROLLBACK", tx, catalog)
        # A slow idle rollback in one session must not block starting the other.
        both_rolling_back.wait()
        return WireResponse(
            coordinator.page(f"closed-{catalog}", updateType="ROLLBACK"), headers=_CLEARED
        )

    async def run() -> None:
        async with mcp_client(coordinator, environment=_FULL) as client:
            for catalog in transactions:
                handle = await _open(client, catalog)
                started = _success(await _execute(client, "START TRANSACTION", handle))
                assert started["completion"] == "completed"

    with WireCoordinator(respond) as coordinator:
        asyncio.run(run())
    assert _posts(coordinator) == ["START TRANSACTION"] * 2 + ["ROLLBACK"] * 2
    assert {r.headers[_HEADER] for r in coordinator.requests if r.body == "ROLLBACK"} == set(
        transactions.values()
    )


def test_broken_managed_connection_cancels_then_retires_and_attempts_known_rollback() -> None:
    statement = "INSERT INTO memory.default.fixture VALUES 1"
    query_id = "mutating-response-lost"
    page = f"/v1/statement/{query_id}/1"

    def respond(request: WireRequest) -> WireResponse:
        if request.body == "START TRANSACTION":
            return _start_response(coordinator, request)
        if request.body == "SELECT 12":
            return _fresh_response(coordinator, request)
        if request.body == statement:
            _post(request, statement, _TX)
            return WireResponse(coordinator.page(query_id, next_path=page))
        if request.method == "GET":
            assert request.path == page
            _context(request)
            return WireResponse(disconnect=True)
        if request.method == "DELETE":
            assert request.path == page
            return WireResponse(status=204)
        return _rollback_response(coordinator, request)

    async def run() -> None:
        async with mcp_client(coordinator, environment=_FULL) as client:
            handle = await _start(client)
            failure = _error(await _execute(client, statement, handle))
            assert failure["outcome"] == "outcome_unknown"
            assert failure["query_id"] == query_id
            await _stale(client, handle)
            await _fresh_read(client, stale=handle)

    with WireCoordinator(respond) as coordinator:
        asyncio.run(run())
    assert [(r.method, r.body) for r in coordinator.requests] == [
        ("POST", "START TRANSACTION"),
        ("POST", statement),
        ("GET", ""),
        ("DELETE", ""),
        ("POST", "ROLLBACK"),
        ("POST", "SELECT 12"),
    ]


@pytest.mark.parametrize("cutoff", ["rows", "initial_metadata", "later_metadata"])
def test_unconfirmed_cancel_at_result_limit_retires_the_transaction_before_commit(
    cutoff: Literal["rows", "initial_metadata", "later_metadata"],
) -> None:
    sql = "SELECT n FROM fixture"
    query_id = "transaction-limited-result"
    page = f"/v1/statement/{query_id}/1"
    next_page = f"/v1/statement/{query_id}/2"

    huge_warning = {
        "warningCode": {"code": 1, "name": "LARGE_WARNING"},
        "message": "雪" * 800,
    }
    cancel_path = page if cutoff == "initial_metadata" else next_page

    def respond(request: WireRequest) -> WireResponse:
        if request.method == "GET":
            assert request.path == page
            _context(request)
            return WireResponse(
                coordinator.page(
                    query_id,
                    next_path=next_page,
                    warnings=[huge_warning] if cutoff == "later_metadata" else [],
                )
            )
        if request.method == "DELETE":
            assert request.path == cancel_path
            return WireResponse(status=503)
        if request.body == "START TRANSACTION":
            return _start_response(coordinator, request)
        if request.body == "ROLLBACK":
            _post(request, "ROLLBACK", _TX)
            return WireResponse(status=503)
        _post(request, sql, _TX)
        return WireResponse(
            coordinator.page(
                query_id,
                columns=[column("n", "bigint")],
                data=[[1], [2]],
                next_path=page,
                warnings=[huge_warning] if cutoff == "initial_metadata" else [],
            )
        )

    async def run() -> None:
        async with mcp_client(
            coordinator, environment={**_FULL, "TRINO_MAX_RESULT_BYTES": "1024"}
        ) as client:
            handle = await _start(client)
            result = await client.call_tool(
                "execute", {"sql": sql, "session_id": handle, "max_rows": 1}
            )
            details = _error(result)
            assert details["query_id"] == query_id
            assert details["error_name"] == "TRINO_RESULT_INCOMPLETE"
            assert details["outcome"] == "outcome_unknown"
            assert "rolled back" not in details["message"].casefold()
            if cutoff != "rows":
                assert "metadata exceeds TRINO_MAX_RESULT_BYTES" in details["message"]
                assert huge_warning["message"] not in result.model_dump_json()
            assert _error(await _execute(client, "COMMIT", handle)) == _error(
                await _execute(client, "COMMIT", _UNKNOWN)
            )

    with WireCoordinator(respond) as coordinator:
        asyncio.run(run())
    assert [(r.method, r.path, r.body) for r in coordinator.requests] == [
        ("POST", "/v1/statement", "START TRANSACTION"),
        ("POST", "/v1/statement", sql),
        *([("GET", page, "")] if cutoff != "initial_metadata" else []),
        ("DELETE", cancel_path, ""),
        ("POST", "/v1/statement", "ROLLBACK"),
    ]


def test_explicit_close_does_not_rollback_an_active_lease() -> None:
    active = Event()
    release = Event()
    page = "/v1/statement/active-session/1"

    def respond(request: WireRequest) -> WireResponse:
        if request.body == "START TRANSACTION":
            return _start_response(coordinator, request)
        if request.body == "SELECT 21":
            _post(request, "SELECT 21", _TX)
            return WireResponse(coordinator.page("active-session", next_path=page))
        if request.method == "GET":
            assert request.path == page
            _context(request)
            active.set()
            assert release.wait(_TIMEOUT), "Test did not release its gated response"
            return WireResponse(
                coordinator.page("active-session", columns=[column("n", "bigint")], data=[[21]])
            )
        return _rollback_response(coordinator, request)

    async def run() -> None:
        async with mcp_client(coordinator, environment=_FULL) as client:
            handle = await _start(client)
            pending = asyncio.create_task(_execute(client, "SELECT 21", handle))
            try:
                assert await asyncio.to_thread(active.wait, _TIMEOUT)
                busy = _error(await _close(client, handle))
                assert "busy" in busy["message"].casefold()
                assert busy["outcome"] is None
                assert not pending.done()
                assert _posts(coordinator) == ["START TRANSACTION", "SELECT 21"]
            finally:
                release.set()
                results = await asyncio.gather(pending, return_exceptions=True)
            result = results[0]
            assert isinstance(result, CallToolResult)
            assert _success(result)["rows"] == [[21]]
            assert _success(await _close(client, handle)) == {"closed": True}

    with WireCoordinator(respond) as coordinator:
        asyncio.run(run())
    assert _posts(coordinator) == ["START TRANSACTION", "SELECT 21", "ROLLBACK"]


def test_active_stdio_eof_cancels_the_cursor_before_rolling_back() -> None:
    active = Event()
    release = Event()
    path = "/v1/statement/eof-pending/1"

    def respond(request: WireRequest) -> WireResponse:
        if request.body == "START TRANSACTION":
            return _start_response(coordinator, request)
        if request.body == "SELECT 53":
            _post(request, "SELECT 53", _TX)
            return WireResponse(coordinator.page("eof-pending", next_path=path))
        if request.method == "GET":
            assert request.path == path
            active.set()
            assert release.wait(_TIMEOUT), "Test did not release its gated response"
            return WireResponse(
                coordinator.page("eof-pending", next_path="/v1/statement/eof-pending/2")
            )
        if request.method == "DELETE":
            assert request.path in {path, "/v1/statement/eof-pending/2"}
            return WireResponse(status=204)
        return _rollback_response(coordinator, request)

    async def run() -> None:
        env = {key: val for key, val in os.environ.items() if not key.startswith("TRINO_")}
        env.update(
            _FULL,
            TRINO_HOST="127.0.0.1",
            TRINO_PORT=str(coordinator.port),
            TRINO_HTTP_SCHEME="http",
            TRINO_USER="wire-tester",
        )
        # Drive stdin directly to deliver EOF while a tool call is in flight,
        # without sending a separate MCP cancel notification.
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            "just_another_mcp_trino",
            env=env,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
        )
        stdin, stdout = process.stdin, process.stdout
        assert stdin is not None and stdout is not None

        async def send(method: str, params: dict[str, Any], id_: int | None = None) -> None:
            frame: dict[str, Any] = {"jsonrpc": "2.0", "method": method, "params": params}
            if id_ is not None:
                frame["id"] = id_
            stdin.write((json.dumps(frame) + "\n").encode())
            await stdin.drain()

        async def reply(id_: int) -> dict[str, Any]:
            frame = json.loads(await asyncio.wait_for(stdout.readline(), _TIMEOUT))
            assert frame["id"] == id_
            return frame["result"]

        async def tool(id_: int, name: str, arguments: dict[str, Any]) -> None:
            await send("tools/call", {"name": name, "arguments": arguments}, id_)

        try:
            await send(
                "initialize",
                {
                    "protocolVersion": "2025-11-25",
                    "capabilities": {},
                    "clientInfo": {"name": "cleanup-fixture", "version": "1"},
                },
                1,
            )
            assert (await reply(1))["protocolVersion"] == "2025-11-25"
            await send("notifications/initialized", {})
            await tool(2, "open_session", {"catalog": "cleanup"})
            handle = (await reply(2))["structuredContent"]["session_id"]
            await tool(3, "execute", {"sql": "START TRANSACTION", "session_id": handle})
            assert (await reply(3))["structuredContent"]["completion"] == "completed"
            await tool(4, "execute", {"sql": "SELECT 53", "session_id": handle})
            assert await asyncio.to_thread(active.wait, _TIMEOUT)
            stdin.close()
            await stdin.wait_closed()
            # Give the child a scheduler turn to handle EOF before releasing
            # the already running GET. Keep the network timeout long so this
            # cannot pass because of a transport error.
            await asyncio.sleep(0.25)
            release.set()
            assert await asyncio.wait_for(process.wait(), _TIMEOUT) == 0
        finally:
            release.set()
            if process.returncode is None:
                process.kill()
                await process.wait()

    with WireCoordinator(respond) as coordinator:
        asyncio.run(run())
    assert [(r.method, r.body) for r in coordinator.requests] == [
        ("POST", "START TRANSACTION"),
        ("POST", "SELECT 53"),
        ("GET", ""),
        ("DELETE", ""),
        ("POST", "ROLLBACK"),
    ]


def test_cleanup_clear_does_not_make_a_native_rollback_error_successful() -> None:
    query_id = "rollback-rejected"

    def respond(request: WireRequest) -> WireResponse:
        if request.body == "START TRANSACTION":
            return _start_response(coordinator, request)
        if request.body == "SELECT 12":
            return _fresh_response(coordinator, request)
        _post(request, "ROLLBACK", _TX)
        return WireResponse(
            coordinator.page(
                query_id,
                error={
                    "errorCode": 65536,
                    "errorName": "GENERIC_INTERNAL_ERROR",
                    "errorType": "INTERNAL_ERROR",
                    "message": f"Connector could not confirm rollback of {_TX}",
                },
            ),
            headers=_CLEARED,
        )

    async def run() -> None:
        async with mcp_client(coordinator, environment=_FULL) as client:
            handle = await _start(client)
            result = await _close(client, handle)
            details = _error(result)
            assert details["outcome"] == "outcome_unknown"
            assert details["query_id"] == query_id
            assert (details["error_name"], details["error_code"]) == (
                "GENERIC_INTERNAL_ERROR",
                65536,
            )
            assert _TX not in result.model_dump_json()
            assert "Connector could not confirm" not in result.model_dump_json()
            await _stale(client, handle)
            await _fresh_read(client, stale=handle)

    with WireCoordinator(respond) as coordinator:
        asyncio.run(run())
    assert _posts(coordinator) == ["START TRANSACTION", "ROLLBACK", "SELECT 12"]

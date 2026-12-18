"""Verify Trino statement deadlines and cancellation through real MCP stdio."""

from __future__ import annotations

import asyncio
from pathlib import Path
from threading import Event
from typing import Any

import pytest
from mcp import Client
from mcp.types import CallToolResult
from support.mcp import mcp_client
from support.wire import WireCoordinator, WireRequest, WireResponse, column

_ERROR_FIELDS = {"message", "error_name", "error_code", "query_id", "outcome"}
_QUERY_TIMEOUT = "TRINO_QUERY_TIMEOUT"
_REQUEST_TIMEOUT = "TRINO_REQUEST_TIMEOUT"
_PRIVATE = "fixture-private-sql-value"
_WRITE = f"INSERT INTO memory.default.fixture VALUES ('{_PRIVATE}')"
_READ = "SELECT 12"
_RECOVERY = "SELECT 34"
_PRIVATE_URI = "fixture-private-page-token"
_PRIVATE_DELETE = "fixture-private-delete-response"
_QUERY_ID = "fixture-deadline-query"
_PAGE = f"/v1/statement/executing/{_QUERY_ID}/1?token={_PRIVATE_URI}"
_MISSING_HANDLE = "A" * 43


def _success(result: CallToolResult) -> dict[str, Any]:
    assert not result.is_error, result.structured_content
    assert isinstance(result.structured_content, dict)
    return result.structured_content


def _error(result: CallToolResult, *private: str) -> dict[str, Any]:
    assert result.is_error, result.structured_content
    assert isinstance(result.structured_content, dict)
    assert set(result.structured_content) == _ERROR_FIELDS
    assert result.structured_content["message"]
    serialized = result.model_dump_json()
    assert all(value not in serialized for value in (_PRIVATE, _PRIVATE_URI, *private))
    return result.structured_content


def _post(request: WireRequest, sql: str, query_timeout: int) -> None:
    assert (request.method, request.path, request.body) == ("POST", "/v1/statement", sql)
    assert f"query_max_run_time={query_timeout}s" in request.headers["x-trino-session"].split(",")


async def _open(client: Client) -> str:
    handle = _success(await client.call_tool("open_session", {}))["session_id"]
    assert isinstance(handle, str) and len(handle) == 43 and handle != _MISSING_HANDLE
    return handle


async def _execute(client: Client, sql: str, handle: str | None = None) -> CallToolResult:
    args = {"sql": sql} if handle is None else {"sql": sql, "session_id": handle}
    return await client.call_tool("execute", args)


def _timeout_error(
    result: CallToolResult,
    expected_error: str,
    *,
    query_id: str | None,
    outcome: str | None,
    private: tuple[str, ...] = (),
) -> None:
    details = _error(result, *private)
    assert details["error_name"] == expected_error
    assert details["query_id"] == query_id
    assert details["error_code"] is None
    assert details["outcome"] == outcome
    assert "rolled back" not in details["message"].casefold()
    assert "canceled successfully" not in details["message"].casefold()


@pytest.mark.parametrize("receive_headers", [False, True])
@pytest.mark.parametrize(
    ("query_seconds", "request_seconds", "expected_error"),
    [(1, "6", _QUERY_TIMEOUT), (6, "0.3", _REQUEST_TIMEOUT)],
)
def test_stdio_initial_timeout_does_not_invent_query_id_cancel_or_retry(
    query_seconds: int, request_seconds: str, expected_error: str, receive_headers: bool
) -> None:
    entered = Event()
    release = Event()

    def respond(request: WireRequest) -> WireResponse:
        _post(request, _WRITE, query_seconds)
        entered.set()
        assert release.wait(7), "The test did not release its gated planning response"
        return WireResponse(disconnect=True)

    coordinator = WireCoordinator(respond)
    if receive_headers:
        # Send an incomplete 200 body. A query ID in these bytes is not yet a
        # confirmed coordinator page; Requests must use the same error categories.
        class PartialBodyHandler(coordinator.server.RequestHandlerClass):
            def do_POST(self) -> None:
                request = WireRequest(
                    self.command,
                    self.path,
                    self.rfile.read(int(self.headers["Content-Length"])).decode(),
                    {key.lower(): value for key, value in self.headers.items()},
                )
                coordinator.requests.append(request)
                _post(request, _WRITE, query_seconds)
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", "512")
                self.end_headers()
                self.wfile.write(f'{{"id":"{_QUERY_ID}",'.encode())
                self.wfile.flush()
                entered.set()
                assert release.wait(7), "The test did not release its partial response body"

        coordinator.server.RequestHandlerClass = PartialBodyHandler

    async def run() -> None:
        async with mcp_client(
            coordinator,
            environment={
                "TRINO_ACCESS_MODE": "full",
                "TRINO_QUERY_TIMEOUT_SECONDS": str(query_seconds),
                "TRINO_REQUEST_TIMEOUT_SECONDS": request_seconds,
            },
        ) as client:
            pending = asyncio.create_task(_execute(client, _WRITE))
            try:
                assert await asyncio.to_thread(entered.wait, 4)
                result = await asyncio.wait_for(pending, timeout=4)
                _timeout_error(result, expected_error, query_id=None, outcome="outcome_unknown")
            finally:
                release.set()

    with coordinator:
        asyncio.run(run())
    assert [(request.method, request.body) for request in coordinator.requests] == [
        ("POST", _WRITE),
    ]


@pytest.mark.parametrize(
    "delete_status", [204, 500, None], ids=["delete-confirmed", "delete-rejected", "delete-lost"]
)
def test_stdio_managed_page_timeout_cancels_once_without_blocking_independent_calls(
    delete_status: int | None, tmp_path: Path
) -> None:
    entered = Event()
    release = Event()

    def respond(request: WireRequest) -> WireResponse:
        if request.method == "POST":
            if request.body == _WRITE:
                _post(request, _WRITE, 2)
                return WireResponse(coordinator.page(_QUERY_ID, next_path=_PAGE))
            assert request.body in {_READ, _RECOVERY}
            _post(request, request.body, 2)
            number = int(request.body.removeprefix("SELECT "))
            return WireResponse(
                coordinator.page(f"ok-{number}", columns=[column("n", "bigint")], data=[[number]])
            )
        assert request.path == _PAGE
        if request.method == "GET":
            entered.set()
            assert release.wait(7), "The test did not release its gated page response"
            return WireResponse(disconnect=True)
        assert request.method == "DELETE"
        release.set()
        if delete_status is None:
            return WireResponse(disconnect=True)
        return WireResponse(
            status=delete_status,
            raw_body=_PRIVATE_DELETE.encode() if delete_status != 204 else None,
        )

    async def run() -> None:
        async with mcp_client(
            coordinator,
            environment={
                "TRINO_ACCESS_MODE": "full",
                "TRINO_QUERY_TIMEOUT_SECONDS": "2",
                "TRINO_REQUEST_TIMEOUT_SECONDS": "6",
                "TRINO_MAX_SESSIONS": "2",
                "TRINO_MAX_SESSIONS_PER_CLIENT": "2",
            },
            errlog=errlog,
        ) as client:
            primary = await _open(client)
            other = await _open(client)
            pending = asyncio.create_task(_execute(client, _WRITE, primary))
            try:
                assert await asyncio.to_thread(entered.wait, 4)
                busy = _error(await _execute(client, "SELECT 99", primary), primary)
                assert "busy" in busy["message"].casefold()
                assert busy["query_id"] is None
                assert busy["outcome"] is None
                tools = await client.list_tools()
                assert "execute" in {tool.name for tool in tools.tools}
                assert _success(await _execute(client, _READ, other))["rows"] == [[12]]
                assert not pending.done()
                result = await asyncio.wait_for(pending, timeout=4)
                _timeout_error(
                    result,
                    _QUERY_TIMEOUT,
                    query_id=_QUERY_ID,
                    outcome="outcome_unknown",
                    private=(primary, _PRIVATE_DELETE),
                )
            finally:
                release.set()

            stale = _error(await _execute(client, "SELECT 99", primary), primary)
            assert stale == _error(await _execute(client, "SELECT 99", _MISSING_HANDLE))
            replacement = await _open(client)
            assert replacement not in {primary, other}
            assert _success(await _execute(client, _RECOVERY, replacement))["rows"] == [[34]]
            assert _success(await client.call_tool("close_session", {"session_id": other})) == {
                "closed": True
            }
            assert _success(
                await client.call_tool("close_session", {"session_id": replacement})
            ) == {"closed": True}

    stderr_path = tmp_path / "deadline-cancellation.stderr"
    with WireCoordinator(respond) as coordinator, stderr_path.open("w", encoding="utf-8") as errlog:
        asyncio.run(run())
    assert [(request.method, request.body) for request in coordinator.requests] == [
        ("POST", _WRITE),
        ("GET", ""),
        ("POST", _READ),
        ("DELETE", ""),
        ("POST", _RECOVERY),
    ]
    stderr = stderr_path.read_text(encoding="utf-8")
    assert all(value not in stderr for value in (_PRIVATE, _PRIVATE_URI, _PRIVATE_DELETE))
    assert "rolled back" not in stderr.casefold()
    assert "canceled successfully" not in stderr.casefold()
    warning = "Trino did not confirm statement cancellation"
    if delete_status == 204:
        assert warning not in stderr
    else:
        assert stderr.count(warning) == 1
        if delete_status is not None:
            assert f"{warning} (HTTP {delete_status})" in stderr


def test_stdio_page_request_timeout_preserves_query_id_without_write_uncertainty() -> None:
    entered = Event()
    release = Event()

    def respond(request: WireRequest) -> WireResponse:
        if request.method == "POST":
            _post(request, _READ, 6)
            return WireResponse(coordinator.page(_QUERY_ID, next_path=_PAGE))
        assert request.path == _PAGE
        if request.method == "GET":
            entered.set()
            assert release.wait(7), "The test did not release its gated page response"
            return WireResponse(disconnect=True)
        assert request.method == "DELETE"
        release.set()
        return WireResponse(status=204)

    async def run() -> None:
        async with mcp_client(
            coordinator,
            environment={
                "TRINO_QUERY_TIMEOUT_SECONDS": "6",
                "TRINO_REQUEST_TIMEOUT_SECONDS": "0.3",
            },
        ) as client:
            pending = asyncio.create_task(_execute(client, _READ))
            try:
                assert await asyncio.to_thread(entered.wait, 4)
                result = await asyncio.wait_for(pending, timeout=4)
                _timeout_error(result, _REQUEST_TIMEOUT, query_id=_QUERY_ID, outcome=None)
            finally:
                release.set()

    with WireCoordinator(respond) as coordinator:
        asyncio.run(run())
    assert [(request.method, request.path) for request in coordinator.requests] == [
        ("POST", "/v1/statement"),
        ("GET", _PAGE),
        ("DELETE", _PAGE),
    ]


def test_stdio_query_timeout_budget_is_not_reset_between_pages() -> None:
    release = Event()

    def respond(request: WireRequest) -> WireResponse:
        if request.method == "POST":
            _post(request, _READ, 2)
            assert not release.wait(0.9)
            return WireResponse(coordinator.page(_QUERY_ID, next_path=_PAGE))
        assert request.path == _PAGE
        if request.method == "GET":
            # Both waits fit within two seconds individually. With a reset
            # budget the coordinator would return successfully before expiry.
            if release.wait(1.7):
                return WireResponse(disconnect=True)
            return WireResponse(
                coordinator.page(_QUERY_ID, columns=[column("n", "bigint")], data=[[12]])
            )
        assert request.method == "DELETE"
        release.set()
        return WireResponse(status=204)

    async def run() -> None:
        async with mcp_client(
            coordinator,
            environment={
                "TRINO_QUERY_TIMEOUT_SECONDS": "2",
                "TRINO_REQUEST_TIMEOUT_SECONDS": "6",
            },
        ) as client:
            try:
                result = await asyncio.wait_for(_execute(client, _READ), timeout=5)
                _timeout_error(result, _QUERY_TIMEOUT, query_id=_QUERY_ID, outcome=None)
            finally:
                release.set()

    with WireCoordinator(respond) as coordinator:
        asyncio.run(run())
    assert [(request.method, request.path) for request in coordinator.requests] == [
        ("POST", "/v1/statement"),
        ("GET", _PAGE),
        ("DELETE", _PAGE),
    ]


def test_stdio_parameter_version_probe_timeout_stops_driver_fallback() -> None:
    entered = Event()
    release = Event()
    probe = "EXECUTE IMMEDIATE 'SELECT 1'"

    def respond(request: WireRequest) -> WireResponse:
        _post(request, probe, 6)
        entered.set()
        assert release.wait(7), "The test did not release its gated version probe"
        return WireResponse(disconnect=True)

    async def run() -> None:
        async with mcp_client(
            coordinator,
            environment={
                "TRINO_QUERY_TIMEOUT_SECONDS": "6",
                "TRINO_REQUEST_TIMEOUT_SECONDS": "0.3",
            },
        ) as client:
            pending = asyncio.create_task(
                client.call_tool(
                    "execute", {"sql": "SELECT CAST(? AS VARCHAR)", "parameters": [_PRIVATE]}
                )
            )
            try:
                assert await asyncio.to_thread(entered.wait, 4)
                result = await asyncio.wait_for(pending, timeout=4)
                _timeout_error(result, _REQUEST_TIMEOUT, query_id=None, outcome=None)
            finally:
                release.set()

    with WireCoordinator(respond) as coordinator:
        asyncio.run(run())
    assert [(request.method, request.body) for request in coordinator.requests] == [
        ("POST", probe),
    ]


def test_stdio_coordinator_time_limit_is_not_rewritten_as_local_timeout() -> None:
    def respond(request: WireRequest) -> WireResponse:
        _post(request, _READ, 2)
        return WireResponse(
            coordinator.page(
                _QUERY_ID,
                stats={"state": "FAILED"},
                error={
                    "errorName": "EXCEEDED_TIME_LIMIT",
                    "errorCode": 131075,
                    "errorType": "INSUFFICIENT_RESOURCES",
                    "message": "Query exceeded its coordinator time limit.",
                },
            )
        )

    async def run() -> None:
        async with mcp_client(
            coordinator,
            environment={"TRINO_QUERY_TIMEOUT_SECONDS": "2"},
        ) as client:
            details = _error(await _execute(client, _READ))
            assert details["error_name"] == "EXCEEDED_TIME_LIMIT"
            assert details["error_code"] == 131075
            assert details["query_id"] == _QUERY_ID
            assert details["outcome"] is None

    with WireCoordinator(respond) as coordinator:
        asyncio.run(run())
    assert [(request.method, request.body) for request in coordinator.requests] == [
        ("POST", _READ),
    ]

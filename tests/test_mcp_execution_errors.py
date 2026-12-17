"""Classify execution errors over MCP stdio and a local Trino HTTP fixture."""

from __future__ import annotations

import asyncio
import re
import socket
from types import SimpleNamespace
from typing import Any
from urllib.parse import quote_plus

import pytest
from mcp.types import CallToolResult
from support.mcp import mcp_client
from support.wire import WireCoordinator, WireRequest, WireResponse, column

_FIELDS = {"message", "error_name", "error_code", "query_id", "outcome"}
_QUERY_ID = "fixture-execution-error"
_PRIVATE_URI = "fixture-private-continuation-token"
_PRIVATE_BODY = "fixture-private-coordinator-body"
_PAGE = f"/v1/statement/executing/{_QUERY_ID}/1?token={_PRIVATE_URI}"
_NEXT = f"/v1/statement/executing/{_QUERY_ID}/2?token={_PRIVATE_URI}"
_DML = "INSERT INTO memory.default.fixture VALUES (7)"
_DDL = "CREATE TABLE memory.default.fixture (n BIGINT)"
_CALL = "CALL memory.system.fixture_procedure()"
_STATEFUL = "SET SESSION join_distribution_type = 'BROADCAST'"
_READ = "SELECT n FROM memory.default.fixture"
_FULL_READ = "SELECT 53 AS n FROM memory.default.fixture"
_UNKNOWN = "outcome_unknown"
_HTTP = "TRINO_HTTP_ERROR"
_AUTH = "TRINO_AUTHENTICATION_ERROR"
_LOST = "TRINO_RESPONSE_LOST"
_FULL = {"TRINO_ACCESS_MODE": "full"}


def _error(
    result: CallToolResult,
    *,
    name: str,
    query_id: str | None,
    code: int | None = None,
    outcome: str | None = None,
) -> dict[str, Any]:
    assert result.is_error, result.structured_content
    details = result.structured_content
    assert isinstance(details, dict)
    assert set(details) == _FIELDS
    assert isinstance(details["message"], str) and details["message"]
    assert details["error_name"] == name
    assert details["error_code"] == code
    assert details["query_id"] == query_id
    assert details["outcome"] == outcome
    serialized = result.model_dump_json()
    assert _PRIVATE_URI not in serialized
    assert _PRIVATE_BODY not in serialized
    assert "rolled back" not in details["message"].casefold()
    return details


def _requests(coordinator: WireCoordinator) -> list[tuple[str, str, str]]:
    return [(request.method, request.path, request.body) for request in coordinator.requests]


def test_terminal_native_error_overrides_early_update_metadata() -> None:
    message = "Fixture policy rejected the insert"

    def respond(request: WireRequest) -> WireResponse:
        if request.method == "POST":
            assert (request.path, request.body) == ("/v1/statement", _DML)
            return WireResponse(
                coordinator.page(
                    _QUERY_ID,
                    columns=[column("rows", "bigint")],
                    data=[[1]],
                    updateType="INSERT",
                    updateCount=1,
                    next_path=_PAGE,
                )
            )
        assert (request.method, request.path, request.body) == ("GET", _PAGE, "")
        return WireResponse(
            coordinator.page(
                _QUERY_ID,
                stats={"state": "FAILED"},
                error={
                    "errorName": "PERMISSION_DENIED",
                    "errorCode": 4,
                    "errorType": "USER_ERROR",
                    "message": message,
                },
            )
        )

    async def run() -> None:
        async with mcp_client(coordinator, environment=_FULL) as client:
            response = await client.call_tool("execute", {"sql": _DML})
            details = _error(response, name="PERMISSION_DENIED", code=4, query_id=_QUERY_ID)
            assert message in details["message"]

    with WireCoordinator(respond) as coordinator:
        asyncio.run(run())
    assert _requests(coordinator) == [("POST", "/v1/statement", _DML), ("GET", _PAGE, "")]


@pytest.mark.parametrize(
    ("sql", "after_id", "status", "outcome"),
    [
        pytest.param(_DML, False, 401, None, id="initial-authentication-denial"),
        pytest.param(_DML, False, 403, None, id="initial-explicit-http-denial"),
        pytest.param(_DML, False, 502, _UNKNOWN, id="initial-gateway-error"),
        pytest.param(_DML, False, None, _UNKNOWN, id="initial-lost-dml"),
        pytest.param(_DDL, False, None, _UNKNOWN, id="initial-lost-ddl"),
        pytest.param(_CALL, False, None, _UNKNOWN, id="initial-lost-call"),
        pytest.param(_DML, True, 401, _UNKNOWN, id="late-authentication-denial-write"),
        pytest.param(_DML, True, 403, _UNKNOWN, id="late-http-denial-write"),
        pytest.param(_DML, True, None, _UNKNOWN, id="late-lost-write"),
        pytest.param(_STATEFUL, True, None, _UNKNOWN, id="late-lost-session-update"),
        pytest.param(_READ, True, 403, None, id="late-http-denial-read"),
        pytest.param(_READ, True, None, None, id="late-lost-read"),
        pytest.param(_FULL_READ, True, None, None, id="late-lost-full-mode-read"),
    ],
)
def test_http_denial_gateway_error_and_lost_response_are_distinct(
    sql: str,
    after_id: bool,
    status: int | None,
    outcome: str | None,
) -> None:
    failure = (
        WireResponse(disconnect=True)
        if status is None
        else WireResponse(status=status, raw_body=_PRIVATE_BODY.encode())
    )

    def respond(request: WireRequest) -> WireResponse:
        if request.method == "POST":
            assert (request.path, request.body) == ("/v1/statement", sql)
            if not after_id:
                return failure
            if sql in {_READ, _FULL_READ}:
                # A buffered first row puts the failing request in fetchone(),
                # where the driver can wrap HttpError in OperationalError.
                return WireResponse(
                    coordinator.page(
                        _QUERY_ID, next_path=_PAGE, columns=[column("n", "bigint")], data=[[7]]
                    )
                )
            return WireResponse(coordinator.page(_QUERY_ID, next_path=_PAGE))
        assert after_id
        assert (request.path, request.body) == (_PAGE, "")
        if request.method == "GET":
            return failure
        assert request.method == "DELETE"
        return WireResponse(status=204)

    async def run() -> None:
        async with mcp_client(coordinator, environment={} if sql == _READ else _FULL) as client:
            arguments = {"sql": sql}
            if sql == _STATEFUL:
                opened = await client.call_tool("open_session", {})
                assert not opened.is_error and isinstance(opened.structured_content, dict)
                arguments["session_id"] = opened.structured_content["session_id"]
            response = await client.call_tool("execute", arguments)
            details = _error(
                response,
                name={None: _LOST, 401: _AUTH}.get(status, _HTTP),
                query_id=_QUERY_ID if after_id else None,
                outcome=outcome,
            )
            if status is not None:
                assert f"HTTP {status}" in details["message"]

    with WireCoordinator(respond) as coordinator:
        asyncio.run(run())

    expected = [("POST", "/v1/statement", sql)]
    if after_id:
        expected.extend([("GET", _PAGE, ""), ("DELETE", _PAGE, "")])
    assert _requests(coordinator) == expected


def test_connection_refused_before_any_sql_can_be_sent_has_no_ambiguous_outcome() -> None:
    async def run() -> None:
        # Reserve a loopback port through MCP startup, then release it
        # immediately before execution. A bound but non-listening socket can
        # time out rather than refuse connections on macOS.
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as reservation:
            reservation.bind(("127.0.0.1", 0))
            coordinator = SimpleNamespace(port=reservation.getsockname()[1])
            async with mcp_client(
                coordinator, environment={**_FULL, "TRINO_REQUEST_TIMEOUT_SECONDS": "1"}
            ) as client:
                reservation.close()
                response = await client.call_tool("execute", {"sql": _DML})
                _error(response, name="TRINO_CONNECTION_ERROR", query_id=None)

    asyncio.run(run())


@pytest.mark.parametrize("access_mode", ["read-only", "full"])
def test_row_limit_before_terminal_page_reports_incomplete_with_known_id(access_mode: str) -> None:
    def respond(request: WireRequest) -> WireResponse:
        if request.method == "POST":
            assert (request.path, request.body) == ("/v1/statement", _READ)
            return WireResponse(
                coordinator.page(
                    _QUERY_ID, columns=[column("n", "bigint")], data=[[1], [2]], next_path=_PAGE
                )
            )
        if request.method == "GET":
            assert (request.path, request.body) == (_PAGE, "")
            return WireResponse(coordinator.page(_QUERY_ID, next_path=_NEXT))
        assert (request.method, request.path, request.body) == ("DELETE", _NEXT, "")
        return WireResponse(status=204)

    async def run() -> None:
        async with mcp_client(
            coordinator, environment={"TRINO_ACCESS_MODE": access_mode}
        ) as client:
            response = await client.call_tool("execute", {"sql": _READ, "max_rows": 1})
            _error(
                response,
                name="TRINO_RESULT_INCOMPLETE",
                query_id=_QUERY_ID,
                outcome=_UNKNOWN,
            )

    with WireCoordinator(respond) as coordinator:
        asyncio.run(run())
    assert _requests(coordinator) == [
        ("POST", "/v1/statement", _READ),
        ("GET", _PAGE, ""),
        ("DELETE", _NEXT, ""),
    ]


def test_native_error_for_another_query_does_not_replace_the_accepted_query_id() -> None:
    other_id = "unrelated-fixture-query-id"

    def respond(request: WireRequest) -> WireResponse:
        if request.method == "POST":
            assert (request.path, request.body) == ("/v1/statement", _DML)
            return WireResponse(coordinator.page(_QUERY_ID, next_path=_PAGE))
        assert (request.path, request.body) == (_PAGE, "")
        if request.method == "GET":
            return WireResponse(
                coordinator.page(
                    other_id,
                    stats={"state": "FAILED"},
                    error={
                        "errorName": "PERMISSION_DENIED",
                        "errorCode": 4,
                        "errorType": "USER_ERROR",
                        "message": _PRIVATE_BODY,
                    },
                )
            )
        assert request.method == "DELETE"
        return WireResponse(status=204)

    async def run() -> None:
        async with mcp_client(coordinator, environment=_FULL) as client:
            response = await client.call_tool("execute", {"sql": _DML})
            _error(
                response,
                name="RESULT_ENCODING_ERROR",
                query_id=_QUERY_ID,
                outcome=_UNKNOWN,
            )
            assert other_id not in response.model_dump_json()

    with WireCoordinator(respond) as coordinator:
        asyncio.run(run())
    assert _requests(coordinator) == [
        ("POST", "/v1/statement", _DML),
        ("GET", _PAGE, ""),
        ("DELETE", _PAGE, ""),
    ]


def test_native_deallocate_error_does_not_confirm_a_lost_prepared_write() -> None:
    probe = "EXECUTE IMMEDIATE 'SELECT 1'"
    bound_sql = "INSERT INTO memory.default.fixture VALUES (?)"
    helper_id = "fixture-deallocate-helper-id"
    statement: str | None = None

    def respond(request: WireRequest) -> WireResponse:
        nonlocal statement
        if request.method != "POST":
            assert (request.path, request.body) == (_PAGE, "")
            if request.method == "GET":
                return WireResponse(disconnect=True)
            assert request.method == "DELETE"
            return WireResponse(status=204)
        assert request.path == "/v1/statement"
        if request.body == probe:
            return WireResponse(
                coordinator.page(
                    "fixture-feature-probe",
                    stats={"state": "FAILED"},
                    error={
                        "errorName": "SYNTAX_ERROR",
                        "errorCode": 1,
                        "errorType": "USER_ERROR",
                        "message": "EXECUTE IMMEDIATE unavailable in this fixture",
                    },
                )
            )
        if prepared := re.fullmatch(
            rf"PREPARE (st_[0-9a-f]{{32}}) FROM {re.escape(bound_sql)}", request.body
        ):
            assert statement is None
            statement = prepared[1]
            return WireResponse(
                coordinator.page("fixture-prepare-helper", updateType="PREPARE"),
                headers={"X-Trino-Added-Prepare": f"{statement}={quote_plus(bound_sql)}"},
            )
        assert statement is not None
        assert (
            request.headers["x-trino-prepared-statement"] == f"{statement}={quote_plus(bound_sql)}"
        )
        if request.body == f"EXECUTE {statement} USING 7":
            return WireResponse(coordinator.page(_QUERY_ID, next_path=_PAGE))
        assert request.body == f"DEALLOCATE PREPARE {statement}"
        return WireResponse(
            coordinator.page(
                helper_id,
                stats={"state": "FAILED"},
                error={
                    "errorName": "GENERIC_INTERNAL_ERROR",
                    "errorCode": 65536,
                    "errorType": "INTERNAL_ERROR",
                    "message": _PRIVATE_BODY,
                },
            )
        )

    async def run() -> None:
        async with mcp_client(coordinator, environment=_FULL) as client:
            response = await client.call_tool("execute", {"sql": bound_sql, "parameters": [7]})
            _error(
                response,
                name="TRINO_PREPARED_CLEANUP_ERROR",
                query_id=_QUERY_ID,
                outcome=_UNKNOWN,
            )
            assert helper_id not in response.model_dump_json()

    with WireCoordinator(respond) as coordinator:
        asyncio.run(run())
    assert statement is not None
    assert _requests(coordinator) == [
        ("POST", "/v1/statement", probe),
        ("POST", "/v1/statement", f"PREPARE {statement} FROM {bound_sql}"),
        ("POST", "/v1/statement", f"EXECUTE {statement} USING 7"),
        ("GET", _PAGE, ""),
        ("POST", "/v1/statement", f"DEALLOCATE PREPARE {statement}"),
        ("DELETE", _PAGE, ""),
    ]

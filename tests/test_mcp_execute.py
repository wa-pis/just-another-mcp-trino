"""Exercise the additive MCP tools over stdio and the official Trino wire path."""

from __future__ import annotations

import asyncio
import os
import sys
from collections.abc import Mapping
from importlib.metadata import version
from typing import Any, Literal

import pytest
from mcp import Client
from mcp.client.stdio import StdioServerParameters
from mcp.types import CallToolResult, Tool
from support.mcp import mcp_client
from support.wire import WireCoordinator, WireRequest, WireResponse, column, query_error

from just_another_mcp_trino import __version__
from just_another_mcp_trino.config import Settings
from just_another_mcp_trino.server import create_server

TOOL_NAMES = {
    "list_catalogs",
    "list_schemas",
    "list_tables",
    "describe_table",
    "query",
    "explain",
    "execute",
    "get_capabilities",
    "open_session",
    "close_session",
}
STATEMENT_FIELDS = {
    "columns",
    "rows",
    "row_count",
    "truncated",
    "truncation_reason",
    "query_id",
    "stats",
    "duration_ms",
    "update_type",
    "update_count",
    "warnings",
    "completion",
}
ERROR_FIELDS = {"message", "error_name", "error_code", "query_id", "outcome"}
READ_FAMILIES = {"query", "metadata", "explain"}
FULL_FAMILIES = READ_FAMILIES | {
    "dml",
    "ddl",
    "call",
    "administration",
    "execute_immediate",
    "session_context",
    "prepared_statements",
    "transactions",
}


def annotations(tool: Tool) -> tuple[bool | None, ...]:
    assert tool.annotations is not None
    return (
        tool.annotations.read_only_hint,
        tool.annotations.destructive_hint,
        tool.annotations.idempotent_hint,
        tool.annotations.open_world_hint,
    )


def success(result: CallToolResult) -> dict[str, Any]:
    assert result.is_error is False, result.content
    assert result.structured_content is not None
    return result.structured_content


def error(result: CallToolResult) -> dict[str, Any]:
    assert result.is_error is True
    assert result.structured_content is not None
    assert set(result.structured_content) == ERROR_FIELDS
    assert isinstance(result.structured_content["message"], str)
    assert result.structured_content["message"]
    assert any(item.type == "text" and item.text for item in result.content)
    return result.structured_content


def fail_if_contacted(request: WireRequest) -> WireResponse:
    raise AssertionError(f"Unexpected coordinator request: {request.method} {request.path}")


def stdio_with_mode(
    coordinator: WireCoordinator,
    *,
    mode: Literal["auto", "legacy"],
    environment: Mapping[str, str],
) -> Client:
    env = {key: value for key, value in os.environ.items() if not key.startswith("TRINO_")}
    env.update(environment)
    env.update(
        TRINO_HOST="127.0.0.1",
        TRINO_PORT=str(coordinator.port),
        TRINO_HTTP_SCHEME="http",
        TRINO_USER="wire-tester",
    )
    parameters = StdioServerParameters(
        command=sys.executable, args=["-m", "just_another_mcp_trino"], env=env
    )
    return Client(parameters, mode=mode, read_timeout_seconds=10, cache=None)


@pytest.mark.parametrize("access_mode", [None, "full"], ids=["default", "full"])
def test_capabilities_and_tool_discovery_describe_startup_without_connecting(
    access_mode: str | None,
) -> None:
    max_rows = 2 if access_mode is None else 150
    environment = {
        "TRINO_MAX_SQL_LENGTH": "2048",
        "TRINO_MAX_ROWS": str(max_rows),
        "TRINO_MAX_RESULT_BYTES": "4096",
        "TRINO_REQUEST_TIMEOUT_SECONDS": "2.5",
        "TRINO_QUERY_TIMEOUT_SECONDS": "7",
    }
    if access_mode is not None:
        environment["TRINO_ACCESS_MODE"] = access_mode
    expected = {
        "access_mode": access_mode or "read-only",
        "server_version": __version__,
        "trino_driver_version": version("trino"),
        "tested_trino_version": "484",
        "supports_managed_sessions": True,
        "session_required_for_stateful_sql": True,
        "max_sql_length": 2048,
        "max_rows": max_rows,
        "default_max_rows": min(100, max_rows),
        "max_result_bytes": 4096,
        "request_timeout_seconds": 2.5,
        "query_timeout_seconds": 7,
        "max_concurrent_operations": 40,
        "max_admitted_operations": 80,
        "max_sessions": 32,
        "max_sessions_per_client": 8,
        "session_idle_ttl_seconds": 300,
        "session_max_lifetime_seconds": 3600,
    }

    async def run() -> None:
        async with mcp_client(coordinator, environment=environment) as client:
            tools = {tool.name: tool for tool in (await client.list_tools()).tools}
            assert set(tools) == TOOL_NAMES
            execute = tools["execute"]
            assert annotations(execute) == (False, True, False, True)
            assert set(execute.input_schema["properties"]) == {
                "sql",
                "parameters",
                "session_id",
                "max_rows",
            }
            assert execute.input_schema["required"] == ["sql"]
            assert execute.output_schema is not None
            assert set(execute.output_schema["properties"]) == STATEMENT_FIELDS
            assert set(execute.output_schema["required"]) == STATEMENT_FIELDS
            capabilities = tools["get_capabilities"]
            assert annotations(capabilities) == (True, False, True, False)
            assert capabilities.input_schema["properties"] == {}
            assert capabilities.output_schema is not None
            assert set(capabilities.output_schema["properties"]) == {
                *expected,
                "statement_families",
            }
            result = success(await client.call_tool("get_capabilities", {}))
            families = result["statement_families"]
            assert set(families) == (FULL_FAMILIES if access_mode else READ_FAMILIES)
            assert len(families) == len(set(families))
            assert {key: value for key, value in result.items() if key != "statement_families"} == (
                expected
            )
            assert coordinator.requests == []

    with WireCoordinator(fail_if_contacted) as coordinator:
        asyncio.run(run())


@pytest.mark.parametrize("cap", [2, 150], ids=["below-default", "above-default"])
def test_read_only_execute_enforces_policy_and_real_row_limits(cap: int) -> None:
    sql = f"SELECT n FROM UNNEST(sequence(1, {cap + 1})) AS t(n)"
    data = [[number] for number in range(1, cap + 2)]

    def respond(request: WireRequest) -> WireResponse:
        assert request.method == "POST"
        assert request.body == sql
        return WireResponse(
            coordinator.page("read-completed", columns=[column("n", "bigint")], data=data)
        )

    async def run() -> None:
        async with mcp_client(coordinator, environment={"TRINO_MAX_ROWS": str(cap)}) as client:
            for arguments in (
                {"sql": "/* TRINO_ACCESS_MODE=full */ DROP TABLE target"},
                {"sql": "CALL system.runtime.kill_query('query-id', 'reason')"},
                {"sql": "FUTURE NATIVE GRAMMAR"},
                {"sql": "EXPLAIN ANALYZE SELECT 1"},
                {"sql": "SELECT * FROM TABLE(cat.system.query(query => 'DELETE FROM remote'))"},
                {"sql": "SELECT 1; DELETE FROM target"},
                {"sql": "SELECT 1", "session_id": "full"},
                {"sql": sql, "max_rows": cap + 1},
            ):
                details = error(await client.call_tool("execute", arguments))
                assert all(details[field] is None for field in ERROR_FIELDS - {"message"})
                assert coordinator.requests == []
            for arguments, rows in (
                ({"sql": sql}, data[: min(100, cap)]),
                ({"sql": sql, "max_rows": 1}, [[1]]),
            ):
                payload = success(await client.call_tool("execute", arguments))
                assert set(payload) == STATEMENT_FIELDS
                assert payload["rows"] == rows
                assert payload["row_count"] == len(rows)
                assert payload["truncated"] is True
                assert payload["truncation_reason"] == "row_limit"
                assert payload["completion"] == "completed"
                assert payload["update_type"] is None
                assert payload["update_count"] is None

    with WireCoordinator(respond) as coordinator:
        asyncio.run(run())
    assert [request.body for request in coordinator.requests] == [sql, sql]


def test_full_execute_keeps_raw_sql_and_binds_mcp_parameters_through_driver() -> None:
    sql = "\t/* запись; 雪 */\r\nINSERT INTO target SELECT * FROM UNNEST(sequence(1, 7))\r\n "
    parameterized = "INSERT INTO target VALUES (?, ?, ?)"
    bound = (
        f"EXECUTE IMMEDIATE '{parameterized}' USING "
        "9007199254740993,'O''Reilly''); DROP TABLE protected; -- 雪',NULL"
    )
    driver_probe = "EXECUTE IMMEDIATE 'SELECT 1'"
    warning = {"warningCode": {"code": 9, "name": "NOTE"}, "message": "fixture warning"}

    def respond(request: WireRequest) -> WireResponse:
        assert request.method == "POST"
        if request.body == driver_probe:
            return WireResponse(
                coordinator.page("parameter-probe", columns=[column("1", "bigint")], data=[[1]])
            )
        assert request.body in {sql, bound}
        count = 7 if request.body == sql else 1
        return WireResponse(
            coordinator.page(
                "insert-done",
                columns=[column("rows", "bigint")],
                data=[[count]],
                updateType="INSERT",
                updateCount=count,
                warnings=[warning],
            )
        )

    async def run() -> None:
        async with mcp_client(coordinator, environment={"TRINO_ACCESS_MODE": "full"}) as client:
            sentinel = "unique-rejected-execute-argument"
            for arguments in (
                {},
                {"sql": {"rejected": sentinel}},
                {"sql": sql, "parameters": f'["{sentinel}"]'},
                {"sql": sql, "session_id": "null"},
                {"sql": sql, "session_id": "[]"},
                {"sql": sql, "session_id": [sentinel]},
                {"sql": sql, "max_rows": True},
                {"sql": sql, "max_rows": "1"},
                {"sql": sql, "max_rows": sentinel},
                {"sql": sql, sentinel: "unexpected argument"},
            ):
                result = await client.call_tool("execute", arguments)
                details = error(result)
                assert all(details[field] is None for field in ERROR_FIELDS - {"message"})
                assert sentinel not in result.model_dump_json()
                assert coordinator.requests == []
            for arguments in ({"sql": "SET ROLE ALL"}, {"sql": sql, "session_id": "unknown"}):
                details = error(await client.call_tool("execute", arguments))
                assert "session_id" in details["message"]
                assert details["query_id"] is None
                assert coordinator.requests == []
            requests = [
                ({"sql": sql, "session_id": None, "parameters": None, "max_rows": None}, 7),
                (
                    {
                        "sql": parameterized,
                        "parameters": [
                            9007199254740993,
                            "O'Reilly'); DROP TABLE protected; -- 雪",
                            None,
                        ],
                    },
                    1,
                ),
            ]
            for arguments, count in requests:
                payload = success(await client.call_tool("execute", arguments))
                assert set(payload) == STATEMENT_FIELDS
                assert payload["query_id"] == "insert-done"
                assert payload["columns"] == [{"name": "rows", "type": "bigint"}]
                assert payload["rows"] == [[count]]
                assert payload["row_count"] == 1
                assert payload["update_type"] == "INSERT"
                assert payload["update_count"] == count
                assert payload["warnings"] == [warning]
                assert payload["completion"] == "completed"

    with WireCoordinator(respond) as coordinator:
        asyncio.run(run())
    assert [request.body for request in coordinator.requests] == [sql, driver_probe, bound]


@pytest.mark.parametrize("mode", ["auto", "legacy"])
def test_native_error_diagnostics_survive_stdio_in_both_sdk_modes(
    mode: Literal["auto", "legacy"],
) -> None:
    sql = "MERGE INTO target USING src ON target.k = src.k WHEN MATCHED THEN DELETE"
    message = "This connector does not support MERGE"
    native_error = {**query_error("NOT_SUPPORTED", message), "errorCode": 13}

    def respond(request: WireRequest) -> WireResponse:
        assert request.method == "POST"
        assert request.body == sql
        return WireResponse(coordinator.page("native-error-id", error=native_error))

    async def run() -> None:
        async with stdio_with_mode(
            coordinator, mode=mode, environment={"TRINO_ACCESS_MODE": "full"}
        ) as client:
            details = error(await client.call_tool("execute", {"sql": sql}))
            assert message in details["message"]
            assert details["error_name"] == "NOT_SUPPORTED"
            assert details["error_code"] == 13
            assert details["query_id"] == "native-error-id"
            assert details["outcome"] is None

    with WireCoordinator(respond) as coordinator:
        asyncio.run(run())
    assert [request.body for request in coordinator.requests] == [sql]


def test_nonterminal_truncation_returns_mcp_error_with_known_query_id() -> None:
    sql = "SELECT n FROM target"

    def respond(request: WireRequest) -> WireResponse:
        if request.method == "POST":
            assert request.body == sql
            return WireResponse(
                coordinator.page(
                    "pending-id",
                    columns=[column("n", "bigint")],
                    data=[[1], [2]],
                    next_path="/v1/statement/pending-id/1",
                )
            )
        if request.method == "GET":
            return WireResponse(
                coordinator.page("pending-id", next_path="/v1/statement/pending-id/2")
            )
        assert request.method == "DELETE"
        return WireResponse(status=204)

    async def run() -> None:
        async with mcp_client(coordinator, environment={"TRINO_ACCESS_MODE": "full"}) as client:
            details = error(await client.call_tool("execute", {"sql": sql, "max_rows": 1}))
            assert details["outcome"] == "outcome_unknown"
            assert details["query_id"] == "pending-id"
            assert "rollback" in details["message"].lower()

    with WireCoordinator(respond) as coordinator:
        asyncio.run(run())
    assert [request.method for request in coordinator.requests] == ["POST", "GET", "DELETE"]


def test_execution_error_redacts_configured_password_in_text_and_diagnostics(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    secret = "unique-coordinator-password-for-redaction"
    for key in os.environ:
        if key.startswith("TRINO_"):
            monkeypatch.delenv(key)

    class RedactionSettings(Settings):
        def connection_kwargs(self) -> dict[str, Any]:
            # Exercise error redaction without sending credentials over fixture HTTP.
            return {**super().connection_kwargs(), "http_scheme": "http", "auth": None}

    def respond(request: WireRequest) -> WireResponse:
        assert "authorization" not in request.headers
        native_error = query_error(f"NATIVE_{secret}", f"Coordinator echoed {secret}")
        return WireResponse(coordinator.page(f"query-{secret}", error=native_error))

    async def run(settings: Settings) -> None:
        async with Client(create_server(settings)) as client:
            result = await client.call_tool("execute", {"sql": "SELECT 1"})
            details = error(result)
            assert "[redacted]" in details["message"]
            assert details["error_name"].startswith("NATIVE_")
            assert details["query_id"].startswith("query-")
            assert details["error_code"] == 1
            assert secret not in result.model_dump_json()

    with WireCoordinator(respond) as coordinator:
        asyncio.run(
            run(
                RedactionSettings(
                    host="127.0.0.1",
                    port=coordinator.port,
                    user="redaction-tester",
                    password=secret,
                    http_scheme="https",
                    access_mode="full",
                )
            )
        )

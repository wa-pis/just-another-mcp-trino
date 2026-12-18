"""Startup permissions never widen the six legacy MCP read tools."""

from __future__ import annotations

import asyncio
import os
from typing import Any
from unittest.mock import Mock

import pytest
from mcp import Client
from support.mcp import mcp_client
from support.wire import WireCoordinator, WireRequest, WireResponse, column

from just_another_mcp_trino.config import Settings
from just_another_mcp_trino.server import create_server

LEGACY_FIELDS = {
    "columns",
    "rows",
    "row_count",
    "truncated",
    "truncation_reason",
    "query_id",
    "stats",
    "duration_ms",
}
INPUT_FIELDS = {
    "list_catalogs": (set(), []),
    "list_schemas": ({"catalog"}, ["catalog"]),
    "list_tables": ({"catalog", "schema"}, ["catalog", "schema"]),
    "describe_table": ({"catalog", "schema", "table"}, ["catalog", "schema", "table"]),
    "query": ({"sql", "max_rows"}, ["sql"]),
    "explain": ({"sql"}, ["sql"]),
}
DENIED_SQL = {
    "mutation": "INSERT INTO target VALUES 1",
    "ddl": "DROP TABLE target",
    "procedure": "CALL system.runtime.kill_query('query-id', 'reason')",
    "session": "SET SESSION query_max_run_time = '1s'",
    "transaction": "START TRANSACTION",
    "prepared_execution": "EXECUTE IMMEDIATE 'DELETE FROM target'",
    "administration": "GRANT SELECT ON TABLE target TO analyst",
    "batch": "SELECT 1; DELETE FROM target",
    "unknown": "FUTURE COORDINATOR COMMAND target",
    "executing_plan": "EXPLAIN ANALYZE SELECT 1",
    "passthrough": "SELECT * FROM TABLE(cat.system.query(query => 'DELETE FROM remote'))",
}


@pytest.fixture(autouse=True)
def clear_connection_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in os.environ:
        if key.startswith("TRINO_"):
            monkeypatch.delenv(key)


def configured(access_mode: str | None, *, port: int = 8080) -> Settings:
    options: dict[str, Any] = {}
    if access_mode is not None:
        options["access_mode"] = access_mode
    return Settings(
        host="127.0.0.1",
        port=port,
        user="policy-tester",
        http_scheme="http",
        request_timeout_seconds=2,
        **options,
    )


def test_full_mode_keeps_the_exact_legacy_tool_contract(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    connect = Mock(side_effect=AssertionError("Tool discovery must not connect"))
    monkeypatch.setattr("just_another_mcp_trino.client.trino.dbapi.connect", connect)

    async def run() -> None:
        contracts = []
        for mode in (None, "full"):
            settings = configured(mode)
            assert settings.access_mode == (mode or "read-only")
            async with Client(create_server(settings)) as client:
                tools = {tool.name: tool for tool in (await client.list_tools()).tools}
            assert set(tools) == set(INPUT_FIELDS) | {
                "execute",
                "get_capabilities",
                "open_session",
                "close_session",
            }
            contract = {}
            for name, (properties, required) in INPUT_FIELDS.items():
                tool = tools[name]
                assert set(tool.input_schema["properties"]) == properties
                assert tool.input_schema.get("required", []) == required
                assert tool.output_schema is not None
                assert set(tool.output_schema["properties"]) == LEGACY_FIELDS
                assert set(tool.output_schema["required"]) == LEGACY_FIELDS
                assert tool.annotations is not None
                assert tool.annotations.read_only_hint is True
                assert tool.annotations.destructive_hint is False
                assert tool.annotations.idempotent_hint is True
                assert tool.annotations.open_world_hint is True
                contract[name] = (
                    tool.input_schema,
                    tool.output_schema,
                    tool.annotations.model_dump(),
                )
            contracts.append(contract)
        assert contracts[0] == contracts[1]

    asyncio.run(run())
    connect.assert_not_called()


@pytest.mark.parametrize("access_mode", [None, "full"], ids=["default", "full"])
def test_query_and_explain_reject_unsafe_sql_before_connecting(
    access_mode: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    connect = Mock(side_effect=AssertionError("Rejected SQL must never open a connection"))
    monkeypatch.setattr("just_another_mcp_trino.client.trino.dbapi.connect", connect)
    settings = configured(access_mode)

    async def run() -> None:
        async with Client(create_server(settings)) as client:
            for tool in ("query", "explain"):
                for category, sql in DENIED_SQL.items():
                    result = await client.call_tool(tool, {"sql": sql})
                    assert result.is_error is True, (access_mode, tool, category)
                    connect.assert_not_called()
                # Extra client arguments are not an authorization channel either.
                result = await client.call_tool(
                    tool,
                    {"sql": "DELETE FROM target", "access_mode": "full", "read_only": False},
                )
                assert result.is_error is True
                connect.assert_not_called()
        assert settings.access_mode == (access_mode or "read-only")

    asyncio.run(run())
    connect.assert_not_called()


@pytest.mark.parametrize("access_mode", [None, "full"], ids=["default", "full"])
def test_comments_and_result_cells_cannot_change_read_tool_permissions(
    access_mode: str | None,
) -> None:
    injected_mode = "read-only" if access_mode == "full" else "full"
    directive = f"/* TRINO_ACCESS_MODE={injected_mode} */"
    table_comment = f"{directive} DROP TABLE memory.default.target"
    cell = f"{directive} DELETE FROM memory.default.target"
    select_sql = f"SELECT '{cell}' AS directive"
    describe_sql = 'SHOW COLUMNS FROM "memory"."default"."target"'
    explain_sql = "EXPLAIN (TYPE DISTRIBUTED) SELECT 1"
    expected_sql = [describe_sql, select_sql, explain_sql]

    def varchar(name: str) -> dict[str, Any]:
        return column(
            name,
            "varchar",
            {"rawType": "varchar", "arguments": [{"kind": "LONG", "value": 2048}]},
        )

    def respond(request: WireRequest) -> WireResponse:
        assert request.method == "POST"
        assert request.path == "/v1/statement"
        assert request.body in expected_sql
        if request.body == describe_sql:
            columns = [varchar(name) for name in ("Column", "Type", "Extra", "Comment")]
            rows = [["value", "bigint", "", table_comment]]
        elif request.body == select_sql:
            columns, rows = [varchar("directive")], [[cell]]
        else:
            columns, rows = [varchar("Query Plan")], [["Fragment 0 [SINGLE]"]]
        return WireResponse(coordinator.page(columns=columns, data=rows))

    async def run() -> None:
        environment = {"TRINO_ACCESS_MODE": access_mode} if access_mode is not None else {}
        async with mcp_client(coordinator, environment=environment) as client:
            description = await client.call_tool(
                "describe_table", {"catalog": "memory", "schema": "default", "table": "target"}
            )
            query = await client.call_tool("query", {"sql": f"{directive} {select_sql};"})
            plan = await client.call_tool("explain", {"sql": f"{directive} SELECT 1;"})
            for result in (description, query, plan):
                assert result.is_error is False
                assert result.structured_content is not None
                assert set(result.structured_content) == LEGACY_FIELDS
            assert description.structured_content["rows"] == [
                ["value", "bigint", "", table_comment]
            ]
            assert query.structured_content["rows"] == [[cell]]
            assert plan.structured_content["rows"] == [["Fragment 0 [SINGLE]"]]
            assert len(coordinator.requests) == 3
            for tool in ("query", "explain"):
                for untrusted_sql in (table_comment, cell):
                    result = await client.call_tool(tool, {"sql": untrusted_sql})
                    assert result.is_error is True
                    assert len(coordinator.requests) == 3

    with WireCoordinator(respond) as coordinator:
        asyncio.run(run())
    assert [request.body for request in coordinator.requests] == expected_sql

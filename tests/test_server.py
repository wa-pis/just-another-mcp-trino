"""Exercise tool schemas, SQL boundaries, and structured results through MCP."""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import ANY, Mock

import pytest
from mcp import Client

from just_another_mcp_trino.client import Column, ExecutionError, QueryResult, TrinoClient
from just_another_mcp_trino.config import Settings
from just_another_mcp_trino.server import create_server


@pytest.fixture
def settings() -> Settings:
    return Settings(host="trino.example.com", user="analyst")


@pytest.fixture
def trino() -> Mock:
    client = Mock(spec=TrinoClient)
    client.execute.return_value = QueryResult(
        columns=[Column(name="value", type="bigint")],
        rows=[[1]],
        row_count=1,
        truncated=False,
        truncation_reason=None,
        query_id="test-query-id",
        stats={"state": "FINISHED"},
        duration_ms=1,
    )
    return client


def call_tool(settings: Settings, trino: Mock, name: str, arguments: dict[str, Any]) -> Any:
    async def run() -> Any:
        async with Client(create_server(settings, client=trino)) as client:
            return await client.call_tool(name, arguments)

    return asyncio.run(run())


def test_tool_discovery_exposes_schemas_and_read_only_annotations(settings: Settings) -> None:
    async def run() -> None:
        async with Client(create_server(settings)) as client:
            listing = await client.list_tools()

        tools = {tool.name: tool for tool in listing.tools}
        assert set(tools) == {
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
        for name in tools.keys() - {"execute", "get_capabilities", "open_session", "close_session"}:
            tool = tools[name]
            assert tool.annotations is not None
            assert tool.annotations.read_only_hint is True
            assert tool.annotations.destructive_hint is False
            assert tool.output_schema is not None
            assert "rows" in tool.output_schema["properties"]
        assert tools["query"].input_schema["required"] == ["sql"]
        assert tools["describe_table"].input_schema["required"] == ["catalog", "schema", "table"]

    asyncio.run(run())


def test_query_returns_structured_result_and_normalizes_statement(
    settings: Settings, trino: Mock
) -> None:
    result = call_tool(settings, trino, "query", {"sql": "SELECT 1; -- comment"})

    assert result.is_error is False
    assert result.structured_content == trino.execute.return_value.model_dump(mode="json")
    trino.execute.assert_called_once_with(
        "SELECT 1", max_rows=100, parameters=None, stop=ANY, deadline=ANY
    )


@pytest.mark.parametrize(
    ("name", "arguments", "sql", "parameters"),
    [
        ("list_catalogs", {}, "SHOW CATALOGS", None),
        ("list_schemas", {"catalog": 'ice"berg'}, 'SHOW SCHEMAS FROM "ice""berg"', None),
        (
            "list_tables",
            {"catalog": 'ice"berg', "schema": "analytics'; DROP TABLE orders; --"},
            'SELECT table_name, table_type FROM "ice""berg".information_schema.tables '
            "WHERE table_schema = ? ORDER BY table_name",
            ["analytics'; DROP TABLE orders; --"],
        ),
        (
            "describe_table",
            {"catalog": "my.catalog", "schema": 'a"b', "table": "orders; DROP TABLE x"},
            'SHOW COLUMNS FROM "my.catalog"."a""b"."orders; DROP TABLE x"',
            None,
        ),
    ],
)
def test_metadata_identifiers_are_quoted_and_schema_filter_is_parameterized(
    settings: Settings,
    trino: Mock,
    name: str,
    arguments: dict[str, Any],
    sql: str,
    parameters: list[Any] | None,
) -> None:
    result = call_tool(settings, trino, name, arguments)

    assert result.is_error is False
    trino.execute.assert_called_once_with(
        sql, max_rows=None, parameters=parameters, stop=ANY, deadline=ANY
    )


@pytest.mark.parametrize(
    ("tool", "sql"),
    [
        ("query", "DELETE FROM orders"),
        ("query", "SELECT 1; DROP TABLE orders"),
        ("explain", "EXPLAIN ANALYZE SELECT 1"),
        ("explain", "INSERT INTO orders SELECT 1"),
    ],
)
def test_disallowed_sql_is_a_tool_error_before_execution(
    settings: Settings, trino: Mock, tool: str, sql: str
) -> None:
    result = call_tool(settings, trino, tool, {"sql": sql})

    assert result.is_error is True
    trino.execute.assert_not_called()


@pytest.mark.parametrize(("configured", "requested", "expected"), [(25, None, 25), (1000, 7, 7)])
def test_query_respects_configured_lower_default_and_explicit_limit(
    trino: Mock, configured: int, requested: int | None, expected: int
) -> None:
    settings = Settings(host="trino.example.com", user="analyst", max_rows=configured)
    arguments: dict[str, Any] = {"sql": "SELECT 1"}
    if requested is not None:
        arguments["max_rows"] = requested

    result = call_tool(settings, trino, "query", arguments)

    assert result.is_error is False
    trino.execute.assert_called_once_with(
        "SELECT 1", max_rows=expected, parameters=None, stop=ANY, deadline=ANY
    )


@pytest.mark.parametrize("limit", [True, 0, 10001])
def test_invalid_row_limit_is_rejected_by_protocol_validation(
    settings: Settings, trino: Mock, limit: Any
) -> None:
    result = call_tool(settings, trino, "query", {"sql": "SELECT 1", "max_rows": limit})

    assert result.is_error is True
    trino.execute.assert_not_called()


@pytest.mark.parametrize(("tool", "field"), [("query", "sql"), ("list_schemas", "catalog")])
def test_legacy_argument_validation_does_not_echo_input(
    settings: Settings, trino: Mock, tool: str, field: str
) -> None:
    marker = "fixture-input-that-must-not-be-returned"
    result = call_tool(settings, trino, tool, {field: [marker]})

    assert result.is_error is True
    assert marker not in result.model_dump_json()
    assert "input schema" in result.model_dump_json()
    trino.execute.assert_not_called()


def test_explain_uses_normalized_read_query_without_analyze(
    settings: Settings, trino: Mock
) -> None:
    result = call_tool(settings, trino, "explain", {"sql": "SELECT 1; -- comment"})

    assert result.is_error is False
    trino.execute.assert_called_once_with(
        "EXPLAIN (TYPE DISTRIBUTED) SELECT 1",
        max_rows=None,
        parameters=None,
        stop=ANY,
        deadline=ANY,
    )


def test_execution_failure_is_returned_as_mcp_tool_error(settings: Settings, trino: Mock) -> None:
    trino.execute.side_effect = ExecutionError("Cannot connect to Trino.")
    result = call_tool(settings, trino, "query", {"sql": "SELECT 1"})

    assert result.is_error is True
    assert "Cannot connect to Trino." in result.content[0].text

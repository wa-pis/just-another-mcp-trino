"""Public managed-session ownership and context over MCP and the Trino wire."""

from __future__ import annotations

import asyncio
import os
import re
from typing import Any, Literal
from urllib.parse import quote

import pytest
from mcp import Client
from mcp.types import CallToolResult
from support.mcp import mcp_client
from support.wire import WireCoordinator, WireRequest, WireResponse, column

from just_another_mcp_trino.config import Settings
from just_another_mcp_trino.server import create_server

_TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")
_MISSING = "A" * 43
_ERROR_FIELDS = {"message", "error_name", "error_code", "query_id", "outcome"}


def _success(result: CallToolResult) -> dict[str, Any]:
    assert not result.is_error, result.content
    assert isinstance(result.structured_content, dict)
    return result.structured_content


def _error(result: CallToolResult) -> dict[str, Any]:
    assert result.is_error
    assert isinstance(result.structured_content, dict)
    assert set(result.structured_content) == _ERROR_FIELDS
    assert result.structured_content["query_id"] is None
    assert result.structured_content["outcome"] is None
    assert result.structured_content["message"]
    return result.structured_content


async def _open(client: Client, **context: Any) -> str:
    payload = _success(await client.call_tool("open_session", context))
    assert set(payload) == {"session_id"}
    handle = payload["session_id"]
    assert isinstance(handle, str) and _TOKEN.fullmatch(handle)
    assert handle != _MISSING
    return handle


def _properties(request: WireRequest) -> dict[str, str]:
    return dict(item.split("=", 1) for item in request.headers["x-trino-session"].split(","))


@pytest.mark.parametrize(("mode", "access"), [("auto", "read-only"), ("legacy", "full")])
def test_managed_handles_belong_to_mcp_peers_and_reuse_driver_state(
    mode: Literal["auto", "legacy"],
    access: Literal["read-only", "full"],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for key in os.environ:
        if key.startswith("TRINO_"):
            monkeypatch.delenv(key)
    expected = {
        "SELECT 101": ("alpha", "first", {}),
        "SELECT 102": ("alpha", "first", {"fixture_probe": "owned%20first"}),
        "SELECT 201": ("beta", "second", {}),
        "SELECT 202": ("beta", "second", {}),
    }

    def respond(request: WireRequest) -> WireResponse:
        assert request.method == "POST"
        assert request.path == "/v1/statement"
        catalog, schema, properties = expected[request.body]
        assert request.headers["x-trino-catalog"] == catalog
        assert request.headers["x-trino-schema"] == schema
        assert _properties(request) == {"query_max_run_time": "60s", **properties}
        number = int(request.body.removeprefix("SELECT "))
        # A coordinator response update proves the second call retains the first
        # driver's session, beyond replaying the explicit open_session options.
        headers = {"X-Trino-Set-Session": "fixture_probe=owned%20first"} if number == 101 else {}
        return WireResponse(
            coordinator.page(f"managed-{number}", columns=[column("n", "bigint")], data=[[number]]),
            headers=headers,
        )

    async def run() -> None:
        settings = Settings(
            host="127.0.0.1",
            port=coordinator.port,
            http_scheme="http",
            user="wire-tester",
            access_mode=access,
        )
        server = create_server(settings)
        async with (
            Client(server, mode=mode, cache=None, read_timeout_seconds=10) as first,
            Client(server, mode=mode, cache=None, read_timeout_seconds=10) as second,
        ):
            _error(await first.call_tool("open_session", {"schema": "without_catalog"}))
            first_handle = await _open(first, catalog="alpha", schema="first")
            second_handle = await _open(second, catalog="beta", schema="second")
            assert first_handle != second_handle
            gated = "SET ROLE ALL" if access == "read-only" else "PREPARE pending FROM COMMIT"
            _error(await first.call_tool("execute", {"sql": gated, "session_id": first_handle}))

            async def rejected(client: Client, handle: str) -> dict[str, Any]:
                return _error(
                    await client.call_tool("execute", {"sql": "SELECT 999", "session_id": handle})
                )

            unknown = await rejected(first, _MISSING)
            assert await rejected(first, second_handle) == unknown
            assert await rejected(second, first_handle) == unknown
            assert (
                _error(await second.call_tool("close_session", {"session_id": first_handle}))
                == unknown
            )
            assert coordinator.requests == []

            for client, handle, number in (
                (first, first_handle, 101),
                (second, second_handle, 201),
                (first, first_handle, 102),
            ):
                result = _success(
                    await client.call_tool(
                        "execute", {"sql": f"SELECT {number}", "session_id": handle}
                    )
                )
                assert result["rows"] == [[number]]
                assert result["completion"] == "completed"

            assert _success(
                await first.call_tool("close_session", {"session_id": first_handle})
            ) == {"closed": True}
            assert await rejected(first, first_handle) == unknown
            assert (
                _error(await first.call_tool("close_session", {"session_id": first_handle}))
                == unknown
            )
            assert [request.body for request in coordinator.requests] == [
                "SELECT 101",
                "SELECT 201",
                "SELECT 102",
            ]
            assert _success(
                await second.call_tool(
                    "execute", {"sql": "SELECT 202", "session_id": second_handle}
                )
            )["rows"] == [[202]]

    with WireCoordinator(respond) as coordinator:
        asyncio.run(run())
    assert [request.body for request in coordinator.requests] == [
        "SELECT 101",
        "SELECT 201",
        "SELECT 102",
        "SELECT 202",
    ]


def test_stdio_managed_context_headers_are_isolated_and_invalid_inputs_are_private(
    capfd: pytest.CaptureFixture[str],
) -> None:
    sentinel = "sensitive-rejected-session-context"
    property_value = "space,equals=plus+/雪"
    default = {"query_max_run_time": "9s"}
    configured = ("configured_catalog", "configured_schema", "UTC", default)
    managed = (
        "managed_catalog",
        "managed_schema",
        "Europe/Paris",
        {**default, "fixture.property": quote(property_value)},
    )
    expected = {
        "SELECT 1": managed,
        "SELECT 2": managed,
        "SELECT 3": configured,
        "SELECT 4": configured,
    }

    def respond(request: WireRequest) -> WireResponse:
        assert request.method == "POST"
        assert request.path == "/v1/statement"
        assert (
            request.headers["x-trino-catalog"],
            request.headers["x-trino-schema"],
            request.headers["x-trino-time-zone"],
            _properties(request),
        ) == expected[request.body]
        number = int(request.body.removeprefix("SELECT "))
        return WireResponse(
            coordinator.page(f"context-{number}", columns=[column("n", "bigint")], data=[[number]])
        )

    async def run() -> None:
        environment = {
            "TRINO_CATALOG": configured[0],
            "TRINO_SCHEMA": configured[1],
            "TRINO_QUERY_TIMEOUT_SECONDS": "9",
        }
        async with mcp_client(coordinator, environment=environment) as client:
            tools = {tool.name: tool for tool in (await client.list_tools()).tools}
            for name, inputs, output in (
                (
                    "open_session",
                    {"catalog", "schema", "timezone", "session_properties"},
                    "session_id",
                ),
                ("close_session", {"session_id"}, "closed"),
            ):
                tool = tools[name]
                assert set(tool.input_schema["properties"]) == inputs
                assert tool.output_schema is not None
                assert set(tool.output_schema["properties"]) == {output}
                assert tool.annotations is not None
                assert tool.annotations.read_only_hint is False
                assert tool.annotations.idempotent_hint is False
            assert tools["close_session"].input_schema["required"] == ["session_id"]
            capabilities = _success(await client.call_tool("get_capabilities", {}))
            assert capabilities["access_mode"] == "read-only"
            assert capabilities["supports_managed_sessions"] is True

            for name, arguments in (
                ("open_session", {"catalog": {"context": sentinel}}),
                ("open_session", {"schema": f"{sentinel}\r\ncontinued"}),
                ("open_session", {"timezone": sentinel}),
                ("open_session", {"session_properties": f'{{"fixture.property":"{sentinel}"}}'}),
                ("open_session", {"session_properties": {"invalid,key": sentinel}}),
                ("open_session", {"session_properties": {"query_max_run_time": "1d"}}),
                ("open_session", {"session_properties": {"fixture.property": [sentinel]}}),
                ("open_session", {sentinel: "unknown field"}),
                ("close_session", {"session_id": [sentinel]}),
                ("execute", {"sql": sentinel, "session_id": "null"}),
                ("execute", {"sql": sentinel, "session_id": "[]"}),
            ):
                result = await client.call_tool(name, arguments)
                _error(result)
                assert sentinel not in result.model_dump_json()

            handle = await _open(
                client,
                catalog=managed[0],
                schema=managed[1],
                timezone=managed[2],
                session_properties={"fixture.property": property_value},
            )
            for sql in ("CREATE TABLE denied (n bigint)", "USE other.schema"):
                _error(await client.call_tool("execute", {"sql": sql, "session_id": handle}))
            assert coordinator.requests == []

            for number in (1, 2):
                result = _success(
                    await client.call_tool(
                        "execute", {"sql": f"SELECT {number}", "session_id": handle}
                    )
                )
                assert result["rows"] == [[number]]
            assert _success(await client.call_tool("execute", {"sql": "SELECT 3"}))["rows"] == [[3]]

            default_handle = await _open(client)
            assert default_handle != handle
            assert _success(
                await client.call_tool("execute", {"sql": "SELECT 4", "session_id": default_handle})
            )["rows"] == [[4]]
            for session_id in (handle, default_handle):
                assert _success(
                    await client.call_tool("close_session", {"session_id": session_id})
                ) == {"closed": True}

    with WireCoordinator(respond) as coordinator:
        asyncio.run(run())
    assert [request.body for request in coordinator.requests] == [
        "SELECT 1",
        "SELECT 2",
        "SELECT 3",
        "SELECT 4",
    ]
    assert sentinel not in capfd.readouterr().err

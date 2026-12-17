"""Exercise managed Trino session SQL through real MCP stdio and DBAPI cursors."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import Any, Literal
from urllib.parse import quote

from mcp import Client
from mcp.types import CallToolResult
from support.mcp import mcp_client
from support.wire import WireCoordinator, WireRequest, WireResponse, column, query_error

_BASE_CAPABILITIES = {
    "NUMBER",
    "PARAMETRIC_DATETIME",
    "SESSION_AUTHORIZATION",
    "PARAMETRIC_INTERVAL",
    "VARIANT_BINARY",
}
_ERROR_FIELDS = {"message", "error_name", "error_code", "query_id", "outcome"}
_UNKNOWN = "A" * 43
_USE = " \t/* keep ; 雪 */\r\nUSE analytics.reporting  "
_SET_PROPERTY = "SET SESSION fixture_option = 'a b,+ = /雪'"
_SET_ZONE = "SET TIME ZONE 'Europe/Paris'"
_SET_PATH = 'SET PATH analytics.reporting, "Quoted"."Path"'
_SET_ROLE = "SET ROLE operator"
_SET_AUTH = "SET SESSION AUTHORIZATION 'delegate'"
_RESET_AUTH = "RESET SESSION AUTHORIZATION"
_RESET_PROPERTY = "RESET SESSION fixture_option"
_RESET_ZONE = "SET TIME ZONE LOCAL"
_DENIAL = "SET SESSION AUTHORIZATION 'denied'"


@dataclass(frozen=True)
class _HeaderState:
    catalog: str
    schema: str
    timezone: str = "UTC"
    properties: Mapping[str, str] = field(default_factory=dict)
    path: str | None = None
    role: str | None = None
    user: str = "wire-tester"
    original_user: str | None = None
    original_roles: str | None = None
    managed: bool = True

    def check(self, request: WireRequest) -> None:
        headers = request.headers
        assert headers["x-trino-catalog"] == self.catalog
        assert headers["x-trino-schema"] == self.schema
        assert headers["x-trino-time-zone"] == self.timezone
        properties = dict(item.split("=", 1) for item in headers["x-trino-session"].split(","))
        assert properties == {
            "query_max_run_time": "60s",
            **{key: quote(value) for key, value in self.properties.items()},
        }
        assert headers.get("x-trino-path") == self.path
        assert headers.get("x-trino-role") == self.role
        assert headers["x-trino-user"] == self.user
        assert headers.get("x-trino-original-user") == self.original_user
        assert headers.get("x-trino-original-roles") == self.original_roles
        capabilities = set(headers["x-trino-client-capabilities"].split(","))
        assert capabilities == _BASE_CAPABILITIES | ({"PATH"} if self.managed else set())


@dataclass(frozen=True)
class _Step:
    sql: str
    state: _HeaderState
    update_type: str | None = None
    response_headers: Mapping[str, str] = field(default_factory=dict)
    target: Literal["primary", "other", "stateless"] = "primary"


def _success(result: CallToolResult) -> dict[str, Any]:
    assert not result.is_error, result.content
    assert isinstance(result.structured_content, dict)
    return result.structured_content


def _error(result: CallToolResult) -> dict[str, Any]:
    assert result.is_error
    assert isinstance(result.structured_content, dict)
    assert set(result.structured_content) == _ERROR_FIELDS
    assert result.structured_content["message"]
    return result.structured_content


def _local_error(result: CallToolResult) -> None:
    data = _error(result)
    assert data["query_id"] is None
    assert data["error_code"] is None
    assert data["outcome"] is None


async def _open(client: Client, **context: Any) -> str:
    payload = _success(await client.call_tool("open_session", context))
    assert set(payload) == {"session_id"}
    handle = payload["session_id"]
    assert isinstance(handle, str) and len(handle) == 43 and handle != _UNKNOWN
    return handle


async def _execute(client: Client, sql: str, handle: str | None = None) -> CallToolResult:
    args = {"sql": sql} if handle is None else {"sql": sql, "session_id": handle}
    return await client.call_tool("execute", args)


def test_full_session_commands_keep_native_sql_and_scope_confirmed_headers() -> None:
    property_value = "a b,+ = /雪"
    path = 'analytics.reporting, "Quoted"."Path"'
    initial = _HeaderState("initial", "start")
    after_use = replace(initial, catalog="analytics", schema="reporting")
    with_property = replace(after_use, properties={"fixture_option": property_value})
    with_timezone = replace(
        with_property, properties={**with_property.properties, "time_zone_id": "Europe/Paris"}
    )
    with_path = replace(with_timezone, path=path)
    with_role = replace(with_path, role="system=ROLE%7Boperator%7D")
    delegated = replace(
        with_role,
        role=None,
        user="delegate",
        original_user="wire-tester",
        original_roles="ROLE{operator}",
    )
    delegated_role = replace(delegated, role="system=ROLE%7Bguest%7D")
    restored = replace(with_path, role=None)
    without_property = replace(restored, properties={"time_zone_id": "Europe/Paris"})
    without_timezone = replace(without_property, properties={})
    new_path = replace(without_timezone, path="analytics.reporting")
    other = _HeaderState("other", "secondary", "Asia/Tokyo", {"fixture_option": "other"})
    stateless = _HeaderState("configured", "base", managed=False)
    steps = [
        _Step(
            _USE,
            initial,
            "USE",
            {"X-Trino-Set-Catalog": "analytics", "X-Trino-Set-Schema": "reporting"},
        ),
        _Step(
            _SET_PROPERTY,
            after_use,
            "SET SESSION",
            {"X-Trino-Set-Session": "fixture_option=" + quote(property_value, safe="")},
        ),
        _Step(
            _SET_ZONE,
            with_property,
            "SET TIME ZONE",
            {"X-Trino-Set-Session": "time_zone_id=Europe%2FParis"},
        ),
        _Step(_SET_PATH, with_timezone, "SET PATH", {"X-Trino-Set-Path": path}),
        _Step(_SET_ROLE, with_path, "SET ROLE", {"X-Trino-Set-Role": "system=ROLE%7Boperator%7D"}),
        _Step(
            _SET_AUTH,
            with_role,
            "SET SESSION AUTHORIZATION",
            {
                "X-Trino-Set-Authorization-User": "delegate",
                "X-Trino-Set-Original-Roles": "ROLE{operator}",
            },
        ),
        _Step(
            "SET ROLE guest", delegated, "SET ROLE", {"X-Trino-Set-Role": "system=ROLE%7Bguest%7D"}
        ),
        _Step("SELECT 201", other, target="other"),
        _Step("SELECT 301", stateless, target="stateless"),
        _Step(_DENIAL, delegated_role),
        _Step("SELECT 101", delegated_role),
        _Step(
            _RESET_AUTH,
            delegated_role,
            "RESET SESSION AUTHORIZATION",
            {"X-Trino-Reset-Authorization-User": "true"},
        ),
        _Step(
            _RESET_PROPERTY, restored, "RESET SESSION", {"X-Trino-Clear-Session": "fixture_option"}
        ),
        _Step(
            _RESET_ZONE,
            without_property,
            "SET TIME ZONE",
            {"X-Trino-Clear-Session": "time_zone_id"},
        ),
        _Step(
            "SET PATH analytics.reporting",
            without_timezone,
            "SET PATH",
            {"X-Trino-Set-Path": "analytics.reporting"},
        ),
        _Step("SELECT 102", new_path),
        _Step("SELECT 202", other, target="other"),
    ]
    posts = {step.sql: (index, step) for index, step in enumerate(steps)}
    denial_path = "/v1/statement/session-denial/1"

    def respond(request: WireRequest) -> WireResponse:
        if request.method == "DELETE":
            # Driver 0.341 can cancel the last URI during cursor close after
            # a late QueryError. It must not issue another SQL submission.
            assert request.path == denial_path
            return WireResponse(status=204)
        if request.method == "GET":
            assert request.path == denial_path
            return WireResponse(
                coordinator.page(
                    "session-denial",
                    error={
                        **query_error("PERMISSION_DENIED", "Authorization denied"),
                        "errorCode": 4,
                    },
                ),
                # These unconfirmed headers must not overwrite previously
                # established driver or adapter state on a QueryError page.
                headers={
                    "X-Trino-Set-Catalog": "denied",
                    "X-Trino-Set-Schema": "denied",
                    "X-Trino-Clear-Session": "fixture_option,time_zone_id",
                    "X-Trino-Set-Role": "system=ALL",
                    "X-Trino-Set-Path": "denied.path",
                    "X-Trino-Set-Authorization-User": "denied",
                    "X-Trino-Set-Original-Roles": "ALL",
                },
            )
        assert request.method == "POST"
        assert request.path == "/v1/statement"
        index, step = posts[request.body]
        step.state.check(request)
        if step.sql == _DENIAL:
            return WireResponse(coordinator.page("session-denial", next_path=denial_path))
        if step.update_type is not None:
            return WireResponse(
                coordinator.page(f"session-{index}", updateType=step.update_type),
                headers=step.response_headers,
            )
        number = int(step.sql.removeprefix("SELECT "))
        return WireResponse(
            coordinator.page(f"session-{index}", columns=[column("n", "bigint")], data=[[number]])
        )

    async def run() -> None:
        environment = {
            "TRINO_ACCESS_MODE": "full",
            "TRINO_CATALOG": stateless.catalog,
            "TRINO_SCHEMA": stateless.schema,
        }
        async with mcp_client(coordinator, environment=environment) as client:
            first = await _open(client, catalog=initial.catalog, schema=initial.schema)
            second = await _open(
                client,
                catalog=other.catalog,
                schema=other.schema,
                timezone=other.timezone,
                session_properties=dict(other.properties),
            )
            assert first != second

            for sql in (
                _USE,
                _SET_PROPERTY,
                _SET_ZONE,
                _SET_PATH,
                _SET_ROLE,
                _SET_AUTH,
                _RESET_AUTH,
                _RESET_PROPERTY,
                _RESET_ZONE,
            ):
                _local_error(await _execute(client, sql))
            _local_error(await _execute(client, _USE, _UNKNOWN))
            for sql in (
                "PREPARE pending FROM START TRANSACTION",
                "PREPARE pending FROM RESET SESSION query_max_run_time",
                "START TRANSACTION",
                "COMMIT",
                "ROLLBACK",
                "SET SESSION query_max_run_time = '1d'",
                "RESET SESSION query_max_run_time",
            ):
                _local_error(await _execute(client, sql, first))
            legacy = await client.call_tool("query", {"sql": _SET_ROLE})
            assert legacy.is_error
            assert coordinator.requests == []

            handles = {"primary": first, "other": second, "stateless": None}
            for step in steps:
                result = await _execute(client, step.sql, handles[step.target])
                if step.sql == _DENIAL:
                    data = _error(result)
                    assert data["error_name"] == "PERMISSION_DENIED"
                    assert data["error_code"] == 4
                    assert data["query_id"] == "session-denial"
                    assert "Authorization denied" in data["message"]
                    continue
                data = _success(result)
                assert data["completion"] == "completed"
                assert data["update_type"] == step.update_type
                assert data["update_count"] is None
                if step.update_type is None:
                    assert data["rows"] == [[int(step.sql.removeprefix("SELECT "))]]
                else:
                    assert data["rows"] == data["columns"] == []
            for handle in (first, second):
                assert _success(
                    await client.call_tool("close_session", {"session_id": handle})
                ) == {"closed": True}

    with WireCoordinator(respond) as coordinator:
        asyncio.run(run())
    assert [request.body for request in coordinator.requests if request.method == "POST"] == [
        step.sql for step in steps
    ]
    assert [request.path for request in coordinator.requests if request.method == "GET"] == [
        denial_path
    ]
    assert [request.path for request in coordinator.requests if request.method == "DELETE"] in (
        [],
        [denial_path],
    )


def test_read_only_handle_cannot_enable_session_commands_or_writes() -> None:
    def respond(request: WireRequest) -> WireResponse:
        assert request.method == "POST"
        assert request.path == "/v1/statement"
        assert request.body == "SELECT 7"
        return WireResponse(
            coordinator.page("read-only-managed", columns=[column("n", "bigint")], data=[[7]])
        )

    async def run() -> None:
        async with mcp_client(coordinator) as client:
            handle = await _open(client)
            for sql in (
                _USE,
                _SET_PROPERTY,
                _SET_ZONE,
                _SET_PATH,
                _SET_ROLE,
                _SET_AUTH,
                _RESET_AUTH,
                _RESET_PROPERTY,
                _RESET_ZONE,
                "INSERT INTO target VALUES (1)",
                "EXECUTE IMMEDIATE 'SET ROLE NONE'",
            ):
                _local_error(await _execute(client, sql, handle))
            assert coordinator.requests == []
            assert _success(await _execute(client, "SELECT 7", handle))["rows"] == [[7]]

    with WireCoordinator(respond) as coordinator:
        asyncio.run(run())
    assert [request.body for request in coordinator.requests] == ["SELECT 7"]

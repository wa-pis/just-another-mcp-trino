"""Exercise named prepares and driver binding through public MCP stdio."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote_plus, unquote_plus

from mcp import Client
from mcp.types import CallToolResult
from support.mcp import mcp_client
from support.wire import WireCoordinator, WireRequest, WireResponse, column, query_error

_NAME = "same name+雪"
_IDENTIFIER = f'"{_NAME}"'
_UNKNOWN = "A" * 43
_ERROR_FIELDS = {"message", "error_name", "error_code", "query_id", "outcome"}
_PREPARED_COMMANDS = (
    f"PREPARE {_IDENTIFIER} FROM SELECT 1",
    f"EXECUTE {_IDENTIFIER} USING 2",
    f"DEALLOCATE PREPARE {_IDENTIFIER}",
    f"DESCRIBE INPUT {_IDENTIFIER}",
    f"DESCRIBE OUTPUT {_IDENTIFIER}",
)


def _added(name: str, statement: str) -> dict[str, str]:
    return {"X-Trino-Added-Prepare": f"{quote_plus(name)}={quote_plus(statement)}"}


def _removed(name: str) -> dict[str, str]:
    return {"X-Trino-Deallocated-Prepare": quote_plus(name)}


def _check_prepared(request: WireRequest, expected: Mapping[str, str]) -> None:
    encoded = request.headers.get("x-trino-prepared-statement")
    if not expected:
        # requests defaults must not keep the last cursor's stale header.
        assert encoded is None
        return
    assert encoded is not None
    pairs = [item.split("=", 1) for item in encoded.split(",")]
    actual = {unquote_plus(name): unquote_plus(sql) for name, sql in pairs}
    assert len(pairs) == len(actual)
    assert actual == expected


def _wire_column(name: str, type_name: str) -> dict[str, Any]:
    if type_name == "varchar":
        return column(
            name,
            type_name,
            {"rawType": "varchar", "arguments": [{"kind": "LONG", "value": 2147483647}]},
        )
    return column(name, type_name)


def _success(result: CallToolResult) -> dict[str, Any]:
    assert not result.is_error, result.content
    assert isinstance(result.structured_content, dict)
    return result.structured_content


def _error(result: CallToolResult) -> dict[str, Any]:
    assert result.is_error, result.structured_content
    assert isinstance(result.structured_content, dict)
    assert set(result.structured_content) == _ERROR_FIELDS
    assert result.structured_content["message"]
    return result.structured_content


def _local_error(result: CallToolResult) -> None:
    payload = _error(result)
    assert payload["query_id"] is None
    assert payload["error_code"] is None
    assert payload["outcome"] is None


async def _open(client: Client, catalog: str | None = None) -> str:
    fields = {} if catalog is None else {"catalog": catalog}
    data = _success(await client.call_tool("open_session", fields))
    assert set(data) == {"session_id"}
    handle = data["session_id"]
    assert isinstance(handle, str) and len(handle) == 43 and handle != _UNKNOWN
    return handle


async def _execute(
    client: Client,
    sql: str,
    handle: str | None = None,
    **kwargs: Any,
) -> CallToolResult:
    if handle is not None:
        kwargs["session_id"] = handle
    return await client.call_tool("execute", {"sql": sql, **kwargs})


@dataclass(frozen=True)
class _Step:
    sql: str
    catalog: str
    statements: Mapping[str, str] = field(default_factory=dict)
    headers: Mapping[str, str] = field(default_factory=dict)
    update_type: str | None = None
    columns: tuple[tuple[str, str], ...] = (("n", "bigint"),)
    row: list[Any] | None = None
    error: str | None = None
    next_page: bool = False


def test_named_prepares_are_reusable_isolated_and_only_change_on_confirmed_success() -> None:
    body_a = "SELECT CAST(? AS bigint) AS n"
    body_b = "SELECT CAST(? AS bigint) + 10 AS n"
    body_replacement = "SELECT CAST(? AS bigint) + 20 AS n"
    prepare_a = f" \t/* keep ; 雪 */\r\nPREPARE {_IDENTIFIER} FROM {body_a}  "
    run = f"EXECUTE {_IDENTIFIER} USING 7"
    late = "PREPARE failed FROM SELECT 999"
    rejected = f"Prepared statement not found: {_NAME}"
    established = {_NAME: body_a}
    other = {_NAME: body_b}
    replacement = {_NAME: body_replacement}
    description = (
        ("Column Name", "varchar"),
        ("Catalog", "varchar"),
        ("Schema", "varchar"),
        ("Table", "varchar"),
        ("Type", "varchar"),
        ("Type Size", "bigint"),
        ("Aliased", "boolean"),
    )
    described_row = ["n", "", "", "", "bigint", 8, True]
    steps = [
        _Step(prepare_a, "alpha", headers=_added(_NAME, body_a), update_type="PREPARE"),
        _Step(
            f"DESCRIBE INPUT {_IDENTIFIER}",
            "alpha",
            established,
            columns=(("Position", "bigint"), ("Type", "varchar")),
            row=[0, "bigint"],
        ),
        _Step(
            f"DESCRIBE OUTPUT {_IDENTIFIER}",
            "alpha",
            established,
            columns=description,
            row=described_row,
        ),
        _Step(run, "alpha", established, row=[7]),
        _Step(f"EXECUTE {_IDENTIFIER} USING 8", "alpha", established, row=[8]),
        _Step(run, "beta", error=rejected),
        _Step(
            f"PREPARE {_IDENTIFIER} FROM {body_b}",
            "beta",
            headers=_added(_NAME, body_b),
            update_type="PREPARE",
        ),
        _Step(run, "beta", other, row=[17]),
        _Step("DESCRIBE OUTPUT (SELECT 1 AS n)", "base", columns=description, row=described_row),
        _Step(late, "alpha", established, headers=_added("failed", "SELECT 999"), next_page=True),
        _Step("EXECUTE failed", "alpha", established, error="Prepared statement not found: failed"),
        _Step(
            f"PREPARE {_IDENTIFIER} FROM {body_replacement}",
            "alpha",
            established,
            headers=_added(_NAME, body_replacement),
            update_type="PREPARE",
        ),
        _Step(run, "alpha", replacement, row=[27]),
        _Step(
            f"DEALLOCATE PREPARE {_IDENTIFIER}",
            "alpha",
            replacement,
            headers=_removed(_NAME),
            update_type="DEALLOCATE PREPARE",
        ),
        _Step(run, "alpha", error=rejected),
        _Step(run, "beta", other, row=[17]),
    ]
    posts = iter(enumerate(steps))
    late_path = "/v1/statement/failed-prepare/1"

    def respond(request: WireRequest) -> WireResponse:
        if request.method == "DELETE":
            assert request.path == late_path
            return WireResponse(status=204)
        if request.method == "GET":
            assert request.path == late_path
            _check_prepared(request, established)
            return WireResponse(
                coordinator.page(
                    "failed-prepare",
                    error=query_error("SYNTAX_ERROR", "Late coordinator rejection"),
                ),
                headers=_removed(_NAME),
            )
        assert (request.method, request.path) == ("POST", "/v1/statement")
        index, step = next(posts)
        assert request.body == step.sql
        assert request.headers["x-trino-catalog"] == step.catalog
        _check_prepared(request, step.statements)
        query_id = f"prepared-{index}"
        if step.next_page:
            return WireResponse(
                coordinator.page("failed-prepare", next_path=late_path), headers=step.headers
            )
        if step.error:
            return WireResponse(
                coordinator.page(
                    query_id, error={**query_error("NOT_FOUND", step.error), "errorCode": 5}
                )
            )
        if step.update_type:
            return WireResponse(
                coordinator.page(query_id, updateType=step.update_type), headers=step.headers
            )
        assert step.row is not None
        return WireResponse(
            coordinator.page(
                query_id, columns=[_wire_column(*item) for item in step.columns], data=[step.row]
            )
        )

    async def run_client() -> None:
        async with mcp_client(
            coordinator, environment={"TRINO_ACCESS_MODE": "full", "TRINO_CATALOG": "base"}
        ) as client:
            caps = _success(await client.call_tool("get_capabilities", {}))
            assert "prepared_statements" in caps["statement_families"]
            alpha = await _open(client, "alpha")
            beta = await _open(client, "beta")
            assert alpha != beta
            for sql in _PREPARED_COMMANDS:
                _local_error(await _execute(client, sql))
                _local_error(await _execute(client, sql, _UNKNOWN))
            for sql in (
                "PREPARE blocked FROM SET SESSION query_max_run_time = '1d'",
                "PREPARE blocked FROM RESET SESSION query_max_run_time",
                "PREPARE blocked FROM START TRANSACTION",
                "PREPARE blocked FROM EXECUTE IMMEDIATE 'COMMIT'",
            ):
                _local_error(await _execute(client, sql, alpha))
            assert coordinator.requests == []

            contexts = {"alpha": alpha, "beta": beta}
            for index, step in enumerate(steps):
                result = await _execute(client, step.sql, contexts.get(step.catalog))
                assert not coordinator.errors, coordinator.errors
                if step.next_page:
                    payload = _error(result)
                    assert payload["error_name"] == "SYNTAX_ERROR"
                    assert payload["query_id"] == "failed-prepare"
                elif step.error:
                    payload = _error(result)
                    assert payload["error_name"] == "NOT_FOUND"
                    assert payload["error_code"] == 5
                    assert payload["query_id"] == f"prepared-{index}"
                    assert step.error in payload["message"]
                else:
                    assert not result.is_error, (index, step.sql, result.structured_content)
                    payload = _success(result)
                    assert payload["completion"] == "completed"
                    assert payload["query_id"] == f"prepared-{index}"
                    if step.update_type:
                        assert payload["update_type"] == step.update_type
                        assert payload["update_count"] is None
                    else:
                        assert payload["rows"] == [step.row]
                        assert [(c["name"], c["type"]) for c in payload["columns"]] == list(
                            step.columns
                        )
            for handle in (alpha, beta):
                result = await client.call_tool("close_session", {"session_id": handle})
                assert _success(result) == {"closed": True}
                _local_error(await _execute(client, _PREPARED_COMMANDS[1], handle))

    with WireCoordinator(respond) as coordinator:
        asyncio.run(run_client())
    assert [r.body for r in coordinator.requests if r.method == "POST"] == [s.sql for s in steps]
    assert [r.path for r in coordinator.requests if r.method == "GET"] == [late_path]


def test_driver_binding_fallback_removes_only_its_temporary_prepare() -> None:
    keeper_body = "SELECT 41 AS n"
    binding = "SELECT CAST(? AS varchar) AS label"
    keeper = {"keeper": keeper_body}
    temporary: str | None = None

    def respond(request: WireRequest) -> WireResponse:
        nonlocal temporary
        assert (request.method, request.path) == ("POST", "/v1/statement")
        if request.body == f"PREPARE keeper FROM {keeper_body}":
            _check_prepared(request, {})
            return WireResponse(
                coordinator.page("keeper", updateType="PREPARE"),
                headers=_added("keeper", keeper_body),
            )
        if request.body == "EXECUTE IMMEDIATE 'SELECT 1'":
            _check_prepared(request, keeper)
            return WireResponse(
                coordinator.page(
                    "binding-probe",
                    error={
                        **query_error("NOT_SUPPORTED", "EXECUTE IMMEDIATE not supported"),
                        "errorCode": 13,
                    },
                )
            )
        if match := re.fullmatch(
            rf"PREPARE (st_[0-9a-f]{{32}}) FROM {re.escape(binding)}", request.body
        ):
            assert temporary is None
            temporary = match[1]
            _check_prepared(request, keeper)
            return WireResponse(
                coordinator.page("binding-prepare", updateType="PREPARE"),
                headers=_added(temporary, binding),
            )
        assert temporary is not None
        if request.body == f"EXECUTE {temporary} USING 'O''Reilly 雪'":
            _check_prepared(request, {**keeper, temporary: binding})
            return WireResponse(
                coordinator.page(
                    "binding-execute",
                    columns=[_wire_column("label", "varchar")],
                    data=[["O'Reilly 雪"]],
                )
            )
        if request.body == f"DEALLOCATE PREPARE {temporary}":
            _check_prepared(request, {**keeper, temporary: binding})
            return WireResponse(
                coordinator.page("binding-deallocate", updateType="DEALLOCATE PREPARE"),
                headers=_removed(temporary),
            )
        assert request.body == "EXECUTE keeper"
        _check_prepared(request, keeper)
        return WireResponse(
            coordinator.page("keeper-execute", columns=[column("n", "bigint")], data=[[41]])
        )

    async def run_client() -> None:
        async with mcp_client(coordinator, environment={"TRINO_ACCESS_MODE": "full"}) as client:
            handle = await _open(client)
            result = _success(await _execute(client, f"PREPARE keeper FROM {keeper_body}", handle))
            assert result["update_type"] == "PREPARE"
            result = await _execute(client, binding, handle, parameters=["O'Reilly 雪"])
            assert not coordinator.errors, coordinator.errors
            assert not result.is_error, [r.body for r in coordinator.requests]
            bound = _success(result)
            assert bound["query_id"] == "binding-execute"
            assert bound["completion"] == "completed"
            assert bound["update_type"] is None
            assert bound["rows"] == [["O'Reilly 雪"]]
            assert _success(await _execute(client, "EXECUTE keeper", handle))["rows"] == [[41]]

    with WireCoordinator(respond) as coordinator:
        asyncio.run(run_client())
    assert temporary is not None
    assert [r.body for r in coordinator.requests] == [
        f"PREPARE keeper FROM {keeper_body}",
        "EXECUTE IMMEDIATE 'SELECT 1'",
        f"PREPARE {temporary} FROM {binding}",
        f"EXECUTE {temporary} USING 'O''Reilly 雪'",
        f"DEALLOCATE PREPARE {temporary}",
        "EXECUTE keeper",
    ]


def test_default_read_only_rejects_all_named_prepared_commands_before_trino() -> None:
    def respond(request: WireRequest) -> WireResponse:
        assert (request.method, request.path, request.body) == ("POST", "/v1/statement", "SELECT 1")
        _check_prepared(request, {})
        return WireResponse(coordinator.page("read", columns=[column("n", "bigint")], data=[[1]]))

    async def run_client() -> None:
        async with mcp_client(coordinator) as client:
            caps = _success(await client.call_tool("get_capabilities", {}))
            assert "prepared_statements" not in caps["statement_families"]
            handle = await _open(client)
            for sql in _PREPARED_COMMANDS:
                _local_error(await _execute(client, sql, handle))
            assert coordinator.requests == []
            assert _success(await _execute(client, "SELECT 1", handle))["rows"] == [[1]]

    with WireCoordinator(respond) as coordinator:
        asyncio.run(run_client())
    assert [r.body for r in coordinator.requests] == ["SELECT 1"]

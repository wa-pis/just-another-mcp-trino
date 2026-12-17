"""Verify native Trino transaction lifecycles through MCP stdio."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

import pytest
from mcp import Client
from mcp.types import CallToolResult
from support.mcp import mcp_client
from support.wire import WireCoordinator, WireRequest, WireResponse, column, query_error

_FULL = {"TRINO_ACCESS_MODE": "full", "TRINO_CATALOG": "configured"}
_UNKNOWN = "A" * 43
_TX_A = "61443197-605d-48e1-a6d2-a7f529321ccf"
_TX_B = "b89a367e-7611-4f4b-9d4c-40fae2dde66f"
_TX_C = "9c554ae6-e04c-4a05-aacb-dc56c3814bbe"
_TX_D = "5e04ef4a-91da-45d7-bb5f-ddb1d469c05d"
_NONE = "NONE"
_HEADER = "x-trino-transaction-id"
_STARTED = "X-Trino-Started-Transaction-Id"
_CLEAR = {"X-Trino-Clear-Transaction-Id": "true"}
_ERROR_FIELDS = {"message", "error_name", "error_code", "query_id", "outcome"}
_CONTROL = ("START TRANSACTION", "COMMIT WORK", "ROLLBACK WORK", "EXECUTE IMMEDIATE 'COMMIT'")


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


def _local_error(result: CallToolResult) -> None:
    data = _error(result)
    assert data["query_id"] is None
    assert data["error_code"] is None
    assert data["outcome"] is None


async def _open(client: Client, catalog: str = "primary") -> str:
    payload = _success(await client.call_tool("open_session", {"catalog": catalog}))
    handle = payload["session_id"]
    assert isinstance(handle, str) and len(handle) == 43 and handle != _UNKNOWN
    return handle


async def _execute(
    client: Client, sql: str, handle: str | None = None, parameters: list[Any] | None = None
) -> CallToolResult:
    args: dict[str, Any] = {"sql": sql}
    if handle is not None:
        args["session_id"] = handle
    if parameters is not None:
        args["parameters"] = parameters
    return await client.call_tool("execute", args)


def _check_context(request: WireRequest, catalog: str, tx: str) -> None:
    assert request.headers.get("x-trino-catalog") == catalog
    assert request.headers.get(_HEADER) == tx


@dataclass(frozen=True)
class _Step:
    sql: str
    catalog: str
    tx: str
    headers: Mapping[str, str] = field(default_factory=dict)
    value: int | None = None
    update: str | None = None
    error: tuple[str, int, str] | None = None
    paginate: bool = False
    bind: int | None = None

    @property
    def wire_sql(self) -> str:
        if self.bind is None:
            return self.sql
        return f"EXECUTE IMMEDIATE '{self.sql}' USING {self.bind}"


def test_native_transaction_ids_are_confirmed_and_isolated_between_mcp_sessions() -> None:
    steps = [
        _Step(
            " \t/* keep ; 雪 */\r\nSTART TRANSACTION ISOLATION LEVEL READ COMMITTED, READ ONLY  ",
            "primary",
            _NONE,
            headers={_STARTED: _TX_A},
            update="START TRANSACTION",
            paginate=True,
        ),
        _Step("SELECT 101", "primary", _TX_A, value=101, paginate=True),
        _Step(
            "SELECT )",
            "primary",
            _TX_A,
            error=("SYNTAX_ERROR", 1, "mismatched input ')'"),
        ),
        _Step("SELECT CAST(? AS bigint) AS n", "primary", _TX_A, value=102, bind=102),
        _Step(
            "START TRANSACTION",
            "other",
            _NONE,
            headers={_STARTED: _TX_B},
            update="START TRANSACTION",
        ),
        _Step("SELECT 201", "other", _TX_B, value=201),
        _Step("SELECT 301", "configured", _NONE, value=301),
        _Step("ROLLBACK WORK", "primary", _TX_A, headers=_CLEAR, update="ROLLBACK"),
        _Step("SELECT 103", "primary", _NONE, value=103),
        _Step(
            "INSERT INTO memory.default.sample VALUES 1",
            "other",
            _TX_B,
            error=("AUTOCOMMIT_WRITE_CONFLICT", 25, "Catalog only supports autocommit writes"),
        ),
        _Step("ROLLBACK", "other", _TX_B, headers=_CLEAR, update="ROLLBACK"),
        _Step(
            "START TRANSACTION READ WRITE",
            "other",
            _NONE,
            headers={_STARTED: _TX_C},
            update="START TRANSACTION",
        ),
        _Step(
            "COMMIT WORK",
            "other",
            _TX_C,
            headers=_CLEAR,
            error=("TRANSACTION_CONFLICT", 17, "Connector rejected commit"),
        ),
        _Step("SELECT 202", "other", _NONE, value=202),
        _Step(
            "START TRANSACTION READ WRITE",
            "primary",
            _NONE,
            headers={_STARTED: _TX_D},
            update="START TRANSACTION",
        ),
        _Step("COMMIT", "primary", _TX_D, headers=_CLEAR, update="COMMIT", paginate=True),
        _Step("SELECT 104", "primary", _NONE, value=104),
        _Step(
            "COMMIT",
            "primary",
            _NONE,
            error=("NOT_IN_TRANSACTION", 21, "No transaction in progress"),
        ),
    ]
    posts = iter(enumerate(steps))
    pages = {
        f"/v1/statement/transaction-{i}/1": (i, step)
        for i, step in enumerate(steps)
        if step.paginate
    }

    def terminal(index: int, step: _Step, *, headers: Mapping[str, str]) -> WireResponse:
        metadata: dict[str, Any] = {}
        if step.error:
            name, code, message = step.error
            metadata["error"] = {**query_error(name, message), "errorCode": code}
        if step.update:
            metadata["updateType"] = step.update
        if step.value is not None:
            metadata.update(columns=[column("n", "bigint")], data=[[step.value]])
        return WireResponse(coordinator.page(f"transaction-{index}", **metadata), headers=headers)

    def respond(request: WireRequest) -> WireResponse:
        if request.method == "GET":
            index, step = pages[request.path]
            # An early header only takes effect when the same query ends.
            _check_context(request, step.catalog, step.tx)
            return terminal(index, step, headers={})
        assert (request.method, request.path) == ("POST", "/v1/statement")
        if request.body == "EXECUTE IMMEDIATE 'SELECT 1'":
            _check_context(request, "primary", _TX_A)
            return WireResponse(
                coordinator.page("capability-probe", columns=[column("n", "bigint")], data=[[1]])
            )
        index, step = next(posts)
        assert request.body == step.wire_sql
        _check_context(request, step.catalog, step.tx)
        if step.paginate:
            page = f"/v1/statement/transaction-{index}/1"
            return WireResponse(
                coordinator.page(f"transaction-{index}", next_path=page), headers=step.headers
            )
        return terminal(index, step, headers=step.headers)

    async def run() -> None:
        async with mcp_client(coordinator, environment=_FULL) as client:
            caps = _success(await client.call_tool("get_capabilities", {}))
            assert "transactions" in caps["statement_families"]
            primary, other = await _open(client), await _open(client, "other")
            assert primary != other
            for sql in _CONTROL:
                _local_error(await _execute(client, sql))
                _local_error(await _execute(client, sql, _UNKNOWN))
            assert coordinator.requests == []

            contexts = {"primary": primary, "other": other}
            for index, step in enumerate(steps):
                parameters = None if step.bind is None else [step.bind]
                result = await _execute(client, step.sql, contexts.get(step.catalog), parameters)
                assert not coordinator.errors, coordinator.errors
                payload = _error(result) if step.error else _success(result)
                assert payload["query_id"] == f"transaction-{index}"
                if step.error:
                    name, code, message = step.error
                    assert (payload["error_name"], payload["error_code"]) == (name, code)
                    assert message in payload["message"]
                    assert payload["outcome"] is None
                else:
                    assert payload["completion"] == "completed"
                    assert payload["update_type"] == step.update
                    assert payload["rows"] == ([] if step.value is None else [[step.value]])
            for handle in (primary, other):
                assert _success(
                    await client.call_tool("close_session", {"session_id": handle})
                ) == {"closed": True}
                _local_error(await _execute(client, "START TRANSACTION", handle))

    with WireCoordinator(respond) as coordinator:
        asyncio.run(run())
    expected_posts = []
    for step in steps:
        if step.bind is not None:
            expected_posts.append("EXECUTE IMMEDIATE 'SELECT 1'")
        expected_posts.append(step.wire_sql)
    assert [r.body for r in coordinator.requests if r.method == "POST"] == expected_posts
    assert [r.path for r in coordinator.requests if r.method == "GET"] == list(pages)


@pytest.mark.parametrize("fault", ["post_disconnect", "get_disconnect", "clear_missing"])
def test_unconfirmed_commit_cannot_be_replayed_or_continue_as_autocommit(
    fault: Literal["post_disconnect", "get_disconnect", "clear_missing"],
) -> None:
    commit_id = "commit-outcome-unknown"
    commit_path = f"/v1/statement/{commit_id}/1"

    def respond(request: WireRequest) -> WireResponse:
        if request.method == "GET":
            assert fault == "get_disconnect" and request.path == commit_path
            _check_context(request, "primary", _TX_A)
            return WireResponse(disconnect=True)
        if request.method == "DELETE":
            assert fault == "get_disconnect" and request.path == commit_path
            return WireResponse(status=204)
        assert (request.method, request.path) == ("POST", "/v1/statement")
        if request.body == "START TRANSACTION":
            _check_context(request, "primary", _NONE)
            return WireResponse(
                coordinator.page("transaction-initiated", updateType="START TRANSACTION"),
                headers={_STARTED: _TX_A},
            )
        if request.body == "SELECT 9":
            _check_context(request, "other", _NONE)
            return WireResponse(
                coordinator.page("other-session", columns=[column("n", "bigint")], data=[[9]])
            )
        # Session cleanup in a later stage may try ROLLBACK. That must never
        # replace the uncertain COMMIT result or turn into another COMMIT.
        if request.body == "ROLLBACK":
            _check_context(request, "primary", _TX_A)
            return WireResponse(
                coordinator.page(
                    "cleanup-not-confirmed",
                    error={
                        **query_error("UNKNOWN_TRANSACTION", "Unknown transaction"),
                        "errorCode": 20,
                    },
                )
            )
        assert request.body == "COMMIT"
        _check_context(request, "primary", _TX_A)
        if fault == "get_disconnect":
            return WireResponse(coordinator.page(commit_id, next_path=commit_path), headers=_CLEAR)
        if fault == "clear_missing":
            return WireResponse(coordinator.page(commit_id, updateType="COMMIT"))
        return WireResponse(disconnect=True)

    async def run() -> None:
        async with mcp_client(coordinator, environment=_FULL) as client:
            handle, other = await _open(client), await _open(client, "other")
            started = _success(await _execute(client, "START TRANSACTION", handle))
            assert started["completion"] == "completed"
            details = _error(await _execute(client, "COMMIT", handle))
            assert not coordinator.errors, coordinator.errors
            assert details["outcome"] == "outcome_unknown"
            assert details["query_id"] == (None if fault == "post_disconnect" else commit_id)
            # Continuing without the real transaction would silently change
            # this handle's semantics. The independent handle stays usable.
            blocked = _error(await _execute(client, "SELECT 99", handle))
            assert blocked["error_code"] is None
            assert _success(await _execute(client, "SELECT 9", other))["rows"] == [[9]]

    with WireCoordinator(respond) as coordinator:
        asyncio.run(run())
    posts = [r.body for r in coordinator.requests if r.method == "POST"]
    assert [sql for sql in posts if sql != "ROLLBACK"] == [
        "START TRANSACTION",
        "COMMIT",
        "SELECT 9",
    ]
    assert posts.count("ROLLBACK") <= 1
    assert [r.path for r in coordinator.requests if r.method == "GET"] == (
        [commit_path] if fault == "get_disconnect" else []
    )


def test_unconfirmed_start_does_not_allow_following_sql_outside_a_transaction() -> None:
    def respond(request: WireRequest) -> WireResponse:
        assert (request.method, request.path, request.body) == (
            "POST",
            "/v1/statement",
            "START TRANSACTION",
        )
        _check_context(request, "primary", _NONE)
        return WireResponse(coordinator.page("start-without-id", updateType="START TRANSACTION"))

    async def run() -> None:
        async with mcp_client(coordinator, environment=_FULL) as client:
            handle = await _open(client)
            _local_error(await _execute(client, "START TRANSACTION", handle, [1]))
            assert coordinator.requests == []
            started = _error(await _execute(client, "START TRANSACTION", handle))
            assert started["outcome"] == "outcome_unknown"
            assert started["query_id"] == "start-without-id"
            later = _error(await _execute(client, "SELECT 1", handle))
            assert later["outcome"] == "outcome_unknown"

    with WireCoordinator(respond) as coordinator:
        asyncio.run(run())
    assert [r.body for r in coordinator.requests] == ["START TRANSACTION"]


def test_default_read_only_rejects_transaction_control_before_trino() -> None:
    def respond(request: WireRequest) -> WireResponse:
        assert (request.method, request.path, request.body) == ("POST", "/v1/statement", "SELECT 1")
        _check_context(request, "primary", _NONE)
        return WireResponse(coordinator.page("read", columns=[column("n", "bigint")], data=[[1]]))

    async def run() -> None:
        async with mcp_client(coordinator) as client:
            caps = _success(await client.call_tool("get_capabilities", {}))
            assert "transactions" not in caps["statement_families"]
            handle = await _open(client)
            for sql in _CONTROL:
                _local_error(await _execute(client, sql, handle))
            assert coordinator.requests == []
            assert _success(await _execute(client, "SELECT 1", handle))["rows"] == [[1]]

    with WireCoordinator(respond) as coordinator:
        asyncio.run(run())
    assert [r.body for r in coordinator.requests] == ["SELECT 1"]


def test_malformed_error_with_clear_does_not_detach_an_open_transaction() -> None:
    def respond(request: WireRequest) -> WireResponse:
        assert (request.method, request.path) == ("POST", "/v1/statement")
        if request.body == "START TRANSACTION":
            _check_context(request, "primary", _NONE)
            return WireResponse(
                coordinator.page("transaction-initiated", updateType="START TRANSACTION"),
                headers={_STARTED: _TX_A},
            )
        _check_context(request, "primary", _TX_A)
        if request.body == "SELECT 1":
            return WireResponse(coordinator.page("invalid-error", error={}), headers=_CLEAR)
        assert request.body == "ROLLBACK"
        return WireResponse(coordinator.page("rollback", updateType="ROLLBACK"), headers=_CLEAR)

    async def run() -> None:
        async with mcp_client(coordinator, environment=_FULL) as client:
            handle = await _open(client)
            _success(await _execute(client, "START TRANSACTION", handle))
            assert (
                _error(await _execute(client, "SELECT 1", handle))["outcome"] == "outcome_unknown"
            )
            assert _success(await _execute(client, "ROLLBACK", handle))["completion"] == "completed"

    with WireCoordinator(respond) as coordinator:
        asyncio.run(run())
    assert [r.body for r in coordinator.requests] == ["START TRANSACTION", "SELECT 1", "ROLLBACK"]

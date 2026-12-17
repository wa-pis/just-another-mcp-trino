"""Pinned driver protocol inventory and the isolated SQL PATH extension."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote_plus

import pytest
import trino.dbapi
from requests import Request, Response, Session
from support.mcp import mcp_client
from support.wire import WireCoordinator, WireRequest, WireResponse, column, query_error
from trino.exceptions import TrinoConnectionError, TrinoUserError

from just_another_mcp_trino.protocol import ResultSession, SqlPathSession


def connect(coordinator: WireCoordinator, **kwargs: Any) -> Any:
    return trino.dbapi.connect(
        host="127.0.0.1",
        port=coordinator.port,
        user="wire-tester",
        http_scheme="http",
        max_attempts=1,
        request_timeout=2,
        legacy_primitive_types=True,
        encoding=None,
        **kwargs,
    )


def test_reusable_mcp_client_preserves_values_and_reports_query_error() -> None:
    def respond(request: WireRequest) -> WireResponse:
        if request.body == "SELECT 42 AS answer":
            return WireResponse(coordinator.page(columns=[column("answer", "bigint")], data=[[42]]))
        return WireResponse(
            coordinator.page("bad-sql", error=query_error("INVALID_CAST_ARGUMENT", "Fixture cast"))
        )

    async def exercise() -> None:
        async with mcp_client(
            coordinator,
            environment={
                "TRINO_HOST": "never-connect.invalid",
                "TRINO_PORT": "1",
                "TRINO_HTTP_SCHEME": "https",
            },
        ) as client:
            success = await client.call_tool("query", {"sql": "SELECT 42 AS answer"})
            assert not success.is_error
            assert success.structured_content is not None
            assert success.structured_content["rows"] == [[42]]
            failure = await client.call_tool(
                "query", {"sql": "SELECT CAST('bad' AS BIGINT) AS value"}
            )
            assert failure.is_error
            assert "INVALID_CAST_ARGUMENT" in str(failure.content)

    with WireCoordinator(respond) as coordinator:
        asyncio.run(exercise())
    assert len(coordinator.requests) == 2


def test_driver_follows_pages_and_does_not_infer_completion_from_stats() -> None:
    def respond(request: WireRequest) -> WireResponse:
        if request.method == "POST":
            return WireResponse(
                coordinator.page(
                    columns=[column("n", "bigint")],
                    data=[[1]],
                    next_path="/v1/statement/fixture-query/1",
                    stats={"state": "FINISHED"},
                )
            )
        return WireResponse(coordinator.page(columns=[column("n", "bigint")], data=[[2]]))

    with WireCoordinator(respond) as coordinator:
        connection = connect(coordinator)
        try:
            cursor = connection.cursor()
            assert cursor.execute("SELECT n").fetchall() == [[1], [2]]
            cursor.close()
        finally:
            connection.close()
    assert [request.method for request in coordinator.requests] == ["POST", "GET"]


@pytest.mark.parametrize("count", [0, 3, None])
def test_driver_update_count_is_distinct_from_returned_rows(count: int | None) -> None:
    def respond(request: WireRequest) -> WireResponse:
        metadata = {"updateType": "INSERT"}
        if count is not None:
            metadata["updateCount"] = count
        return WireResponse(coordinator.page(**metadata))

    with WireCoordinator(respond) as coordinator:
        connection = connect(coordinator)
        try:
            cursor = connection.cursor().execute("INSERT INTO target VALUES 1")
            assert cursor.fetchall() == []
            assert cursor.update_type == "INSERT"
            assert cursor.rowcount == (count if count is not None else -1)
            cursor.close()
        finally:
            connection.close()


def test_driver_preserves_late_query_error_and_submits_once() -> None:
    def respond(request: WireRequest) -> WireResponse:
        if request.method == "POST":
            return WireResponse(
                coordinator.page(
                    "late-error",
                    columns=[column("n", "bigint")],
                    data=[[1]],
                    next_path="/v1/statement/late-error/1",
                )
            )
        return WireResponse(coordinator.page("late-error", error=query_error("ACCESS_DENIED")))

    with WireCoordinator(respond) as coordinator:
        connection = connect(coordinator)
        try:
            cursor = connection.cursor().execute("SELECT n")
            with pytest.raises(TrinoUserError) as caught:
                cursor.fetchall()
            assert caught.value.error_name == "ACCESS_DENIED"
            assert caught.value.query_id == "late-error"
        finally:
            connection.close()
    assert [request.method for request in coordinator.requests] == ["POST", "GET"]


def test_wire_fixture_can_lose_response_without_retrying_submission() -> None:
    with WireCoordinator(lambda request: WireResponse(disconnect=True)) as coordinator:
        connection = connect(coordinator)
        try:
            with pytest.raises(TrinoConnectionError):
                connection.cursor().execute("INSERT INTO target VALUES 1")
        finally:
            connection.close()
    assert len(coordinator.requests) == 1


def test_pinned_driver_capabilities_and_sql_path_gap() -> None:
    def respond(request: WireRequest) -> WireResponse:
        return WireResponse(coordinator.page(), headers={"X-Trino-Set-Path": "catalog.schema"})

    with WireCoordinator(respond) as coordinator:
        connection = connect(coordinator)
        try:
            connection.cursor().execute("SET PATH catalog.schema").fetchall()
            connection.cursor().execute("SELECT 1").fetchall()
        finally:
            connection.close()
    capabilities = set(coordinator.requests[0].headers["x-trino-client-capabilities"].split(","))
    assert capabilities == {"NUMBER", "PARAMETRIC_DATETIME", "SESSION_AUTHORIZATION"}
    assert capabilities.isdisjoint({"PATH", "PARAMETRIC_INTERVAL", "VARIANT", "VARIANT_BINARY"})
    assert "x-trino-path" not in coordinator.requests[1].headers


def test_official_driver_retains_supported_response_headers() -> None:
    def respond(request: WireRequest) -> WireResponse:
        headers = (
            {
                "X-Trino-Set-Catalog": "analytics",
                "X-Trino-Set-Schema": "reporting",
                "X-Trino-Set-Session": "example=" + quote("a b", safe=""),
                "X-Trino-Set-Role": "analytics=ROLE%7Breader%7D",
                "X-Trino-Added-Prepare": "named=" + quote("SELECT ?", safe=""),
                "X-Trino-Set-Authorization-User": "other-user",
                "X-Trino-Set-Original-Roles": "analytics=ROLE%7Boriginal%7D",
            }
            if len(coordinator.requests) == 1
            else {
                "X-Trino-Clear-Session": "example",
                "X-Trino-Deallocated-Prepare": "named",
                "X-Trino-Reset-Authorization-User": "true",
            }
        )
        return WireResponse(coordinator.page(), headers=headers)

    with WireCoordinator(respond) as coordinator:
        connection = connect(coordinator)
        try:
            cursor = connection.cursor()
            for _ in range(3):
                cursor.execute("SELECT 1").fetchall()
        finally:
            connection.close()
    second = coordinator.requests[1].headers
    assert second["x-trino-catalog"] == "analytics"
    assert second["x-trino-schema"] == "reporting"
    assert "example=a%20b" in second["x-trino-session"]
    assert second["x-trino-role"] == "analytics=ROLE%7Breader%7D"
    assert unquote_plus(second["x-trino-prepared-statement"]) == "named=SELECT ?"
    assert second["x-trino-user"] == "other-user"
    assert second["x-trino-original-user"] == "wire-tester"
    # This newer header is another documented gap, not silently handled by PATH.
    assert "x-trino-original-roles" not in second
    third = coordinator.requests[2].headers
    assert not third.get("x-trino-session")
    assert not third.get("x-trino-prepared-statement")
    assert third["x-trino-user"] == "wire-tester"
    assert "x-trino-original-user" not in third


def test_set_time_zone_round_trips_through_generic_session_property_headers() -> None:
    def respond(request: WireRequest) -> WireResponse:
        headers = (
            {"X-Trino-Set-Session": "time_zone_id=Europe%2FParis"}
            if len(coordinator.requests) == 1
            else {"X-Trino-Clear-Session": "time_zone_id"}
        )
        return WireResponse(coordinator.page(), headers=headers)

    with WireCoordinator(respond) as coordinator:
        connection = connect(coordinator, timezone="UTC")
        try:
            cursor = connection.cursor()
            cursor.execute("SET TIME ZONE 'Europe/Paris'").fetchall()
            cursor.execute("SET TIME ZONE LOCAL").fetchall()
            cursor.execute("SELECT current_timezone()").fetchall()
        finally:
            connection.close()
    second = coordinator.requests[1].headers
    assert second["x-trino-time-zone"] == "UTC"
    assert unquote_plus(second["x-trino-session"]) == "time_zone_id=Europe/Paris"
    third = coordinator.requests[2].headers
    assert third["x-trino-time-zone"] == "UTC"
    assert not third.get("x-trino-session")


def test_pinned_driver_new_cursor_retains_removed_header_in_http_defaults() -> None:
    def respond(request: WireRequest) -> WireResponse:
        headers = (
            {"X-Trino-Added-Prepare": "named=SELECT%201"}
            if len(coordinator.requests) == 1
            else {"X-Trino-Deallocated-Prepare": "named"}
        )
        return WireResponse(coordinator.page(), headers=headers)

    with WireCoordinator(respond) as coordinator:
        connection = connect(coordinator)
        try:
            for _ in range(3):
                connection.cursor().execute("SELECT 1").fetchall()
        finally:
            connection.close()
    # The driver's state is cleared, but a newly created cursor previously
    # copied the old header into requests.Session defaults. Inventory this gap
    # before the managed-session implementation chooses its cursor lifecycle.
    assert "named=" in coordinator.requests[2].headers["x-trino-prepared-statement"]


def test_raw_transaction_sql_does_not_update_driver_transaction_headers() -> None:
    def respond(request: WireRequest) -> WireResponse:
        return WireResponse(
            coordinator.page(),
            headers={"X-Trino-Started-Transaction-Id": "fixture-transaction"},
        )

    with WireCoordinator(respond) as coordinator:
        connection = connect(coordinator)
        try:
            connection.cursor().execute("START TRANSACTION").fetchall()
            connection.cursor().execute("SELECT 1").fetchall()
        finally:
            connection.close()
    assert coordinator.requests[1].headers["x-trino-transaction-id"] == "NONE"


def test_public_driver_transaction_api_tracks_and_clears_transaction() -> None:
    def respond(request: WireRequest) -> WireResponse:
        headers = (
            {"X-Trino-Started-Transaction-Id": "fixture-transaction"}
            if request.body == "START TRANSACTION"
            else {}
        )
        return WireResponse(coordinator.page(), headers=headers)

    with WireCoordinator(respond) as coordinator:
        connection = connect(coordinator)
        try:
            connection.start_transaction()
            connection.cursor().execute("SELECT 1").fetchall()
            connection.commit()
            connection.cursor().execute("SELECT 2").fetchall()
        finally:
            connection.close()
    assert coordinator.requests[1].headers["x-trino-transaction-id"] == "fixture-transaction"
    assert coordinator.requests[2].body == "COMMIT"
    assert coordinator.requests[2].headers["x-trino-transaction-id"] == "fixture-transaction"
    assert coordinator.requests[3].headers["x-trino-transaction-id"] == "NONE"


def test_sql_path_adapter_replays_opaque_updates_without_changing_driver_headers() -> None:
    paths = ['"catalog.with.dot"."schema,one", catalog.two', ""]

    def respond(request: WireRequest) -> WireResponse:
        index = len(coordinator.requests) - 1
        headers = {"X-Trino-Set-Path": paths[index]} if index < len(paths) else {}
        return WireResponse(coordinator.page(), headers=headers)

    with WireCoordinator(respond) as coordinator:
        session = SqlPathSession(coordinator.url, sql_path="initial.schema")
        connection = connect(coordinator, http_session=session)
        try:
            for _ in range(3):
                connection.cursor().execute("SELECT 1").fetchall()
            assert session.sql_path == ""
        finally:
            connection.close()
    assert [request.headers["x-trino-path"] for request in coordinator.requests] == [
        "initial.schema",
        paths[0],
        "",
    ]
    for request in coordinator.requests:
        assert set(request.headers["x-trino-client-capabilities"].split(",")) == {
            "NUMBER",
            "PARAMETRIC_DATETIME",
            "SESSION_AUTHORIZATION",
            "PATH",
        }
        assert request.headers["x-trino-user"] == "wire-tester"
    assert session.sql_path is None


@pytest.mark.parametrize(
    "response",
    [
        WireResponse({"error": query_error()}, headers={"X-Trino-Set-Path": "bad.schema"}),
        WireResponse({"error": {}}, headers={"X-Trino-Set-Path": "bad.schema"}),
        WireResponse(raw_body=b"invalid JSON", headers={"X-Trino-Set-Path": "bad.schema"}),
        WireResponse(status=503, headers={"X-Trino-Set-Path": "bad.schema"}),
    ],
)
def test_sql_path_adapter_ignores_failed_or_malformed_updates(response: WireResponse) -> None:
    with (
        WireCoordinator(lambda request: response) as coordinator,
        SqlPathSession(coordinator.url, sql_path="original.schema") as session,
    ):
        result = session.post(coordinator.url + "/v1/statement", data="SET PATH bad.schema")
        assert result is not None
        assert session.sql_path == "original.schema"


def test_sql_path_adapter_isolated_per_connection_and_external_request() -> None:
    def respond(request: WireRequest) -> WireResponse:
        return WireResponse(coordinator.page(), headers={"X-Trino-Set-Path": "updated.schema"})

    with (
        WireCoordinator(respond) as coordinator,
        SqlPathSession(coordinator.url, sql_path="first.schema") as first,
        SqlPathSession(coordinator.url, sql_path="second.schema") as second,
    ):
        first.post(coordinator.url + "/v1/statement", data="SET PATH updated.schema")
        assert first.sql_path == "updated.schema"
        assert second.sql_path == "second.schema"
        first.get(coordinator.url + "/external")
    assert "x-trino-path" not in coordinator.requests[1].headers
    assert "x-trino-client-capabilities" not in coordinator.requests[1].headers


def test_sql_path_adapter_strips_its_headers_when_redirected_to_other_origin() -> None:
    with WireCoordinator(lambda request: WireResponse()) as external:

        def respond(request: WireRequest) -> WireResponse:
            return WireResponse(status=307, headers={"Location": external.url + "/download"})

        with (
            WireCoordinator(respond) as coordinator,
            SqlPathSession(coordinator.url, sql_path="private.schema") as session,
        ):
            session.post(coordinator.url + "/v1/statement", data="SELECT 1")
    assert "x-trino-path" in coordinator.requests[0].headers
    assert "x-trino-path" not in external.requests[0].headers
    assert "PATH" not in external.requests[0].headers.get("x-trino-client-capabilities", "")


@pytest.mark.parametrize("path", ["bad\r\nInjected: true", "bad\x00path"])
def test_sql_path_adapter_rejects_control_characters_before_network(path: str) -> None:
    with pytest.raises(ValueError, match="control characters"):
        SqlPathSession("https://coordinator.example", sql_path=path)


def test_sql_path_adapter_does_not_mutate_nonstatement_prepared_requests() -> None:
    with SqlPathSession("https://coordinator.example", sql_path="private.schema") as session:
        prepared = session.prepare_request(
            Request("GET", "https://storage.example/segment", headers={"Opaque": "untouched"})
        )
        assert prepared.headers["Opaque"] == "untouched"
        assert "X-Trino-Path" not in prepared.headers


def test_trino_session_does_not_read_ambient_netrc_auth(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    netrc = tmp_path / "netrc"
    netrc.write_text("machine trino.example.test login ambient-account password ambient-secret\n")
    netrc.chmod(0o600)
    monkeypatch.setenv("NETRC", str(netrc))
    target = "https://trino.example.test/v1/statement"
    with Session() as default:
        assert "Authorization" in default.prepare_request(Request("POST", target)).headers
    with ResultSession("https://trino.example.test") as trino:
        initial = trino.prepare_request(Request("POST", target))
        assert "Authorization" not in initial.headers

        # A same-origin redirect cannot add .netrc auth or replace an explicit scheme.
        previous = Response()
        previous.request = initial
        redirect = trino.prepare_request(Request("GET", target + "/next"))
        trino.rebuild_auth(redirect, previous)
        assert "Authorization" not in redirect.headers
        redirect.headers["Authorization"] = "Bearer fixture.token"
        trino.rebuild_auth(redirect, previous)
        assert redirect.headers["Authorization"] == "Bearer fixture.token"

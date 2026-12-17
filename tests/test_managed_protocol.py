"""Managed session header behavior through the official DBAPI and HTTP wire."""

from __future__ import annotations

from contextlib import closing

import pytest
from support.wire import WireCoordinator, WireRequest, WireResponse
from trino.dbapi import Connection

from just_another_mcp_trino.protocol import ResultSession
from just_another_mcp_trino.result_protocol import ResultEncodingError


def _connect(coordinator: WireCoordinator) -> Connection:
    return Connection(
        host="127.0.0.1",
        port=coordinator.port,
        user="test-user",
        http_scheme="http",
        max_attempts=1,
        request_timeout=2,
        http_session=ResultSession(coordinator.url, managed_state=True),
        session_properties={"old": "yes"},
    )


def test_managed_updates_survive_pages_but_reach_dbapi_only_after_success() -> None:
    next_page = "/v1/statement/first/1"

    def respond(request: WireRequest) -> WireResponse:
        if request.body == "SET PATH reporting.public":
            return WireResponse(
                coordinator.page("first", next_path=next_page),
                headers={
                    "X-Trino-Set-Path": "reporting.public",
                    "X-Trino-Set-Session": "old=no,new=yes",
                    "X-Trino-Set-Authorization-User": "delegate",
                    "X-Trino-Set-Original-Roles": "ROLE{operator}",
                },
            )
        if request.path == next_page:
            assert request.headers["x-trino-user"] == "test-user"
            assert request.headers["x-trino-session"] == "old=yes"
            assert "x-trino-path" not in request.headers
            return WireResponse(
                coordinator.page("first"),
                headers={"X-Trino-Clear-Session": "old", "X-Trino-Set-Role": "system=ALL"},
            )
        assert request.body == "SELECT 1"
        assert request.headers["x-trino-path"] == "reporting.public"
        assert request.headers["x-trino-session"] == "new=yes"
        assert request.headers["x-trino-user"] == "delegate"
        assert request.headers["x-trino-original-user"] == "test-user"
        assert request.headers["x-trino-original-roles"] == "ROLE{operator}"
        assert request.headers["x-trino-role"] == "system=ALL"
        return WireResponse(coordinator.page("second"))

    with WireCoordinator(respond) as coordinator, closing(_connect(coordinator)) as connection:
        connection.cursor().execute("SET PATH reporting.public").fetchall()
        connection.cursor().execute("SELECT 1").fetchall()


@pytest.mark.parametrize("malformed", ["page", "role"])
def test_malformed_managed_update_discards_earlier_pages_and_native_headers(
    malformed: str,
) -> None:
    path = "/v1/statement/update/1"

    def respond(request: WireRequest) -> WireResponse:
        if request.method == "DELETE":
            assert request.path == path
            return WireResponse(status=204)
        if request.body == "SET PATH changed.public":
            return WireResponse(
                coordinator.page("update", next_path=path),
                headers={
                    "X-Trino-Set-Path": "changed.public",
                    "X-Trino-Set-Authorization-User": "delegate",
                    "X-Trino-Set-Session": "old=no",
                },
            )
        if request.path == path:
            if malformed == "page":
                return WireResponse(coordinator.page("update", stats=42))
            return WireResponse(
                coordinator.page("update"),
                headers={"X-Trino-Set-Original-Roles": "bad-role-value"},
            )
        assert request.body == "SELECT 1"
        assert request.headers["x-trino-user"] == "test-user"
        assert request.headers["x-trino-session"] == "old=yes"
        assert "x-trino-path" not in request.headers
        assert "x-trino-original-roles" not in request.headers
        return WireResponse(coordinator.page("after"))

    with WireCoordinator(respond) as coordinator, closing(_connect(coordinator)) as connection:
        with pytest.raises(ResultEncodingError, match="managed session") as caught:
            connection.cursor().execute("SET PATH changed.public").fetchall()
        assert "bad-role-value" not in str(caught.value)
        connection.cursor().execute("SELECT 1").fetchall()


def test_managed_redirect_does_not_send_or_accept_session_headers() -> None:
    def outside(_: WireRequest) -> WireResponse:
        return WireResponse(
            external.page("redirected"),
            headers={
                "X-Trino-Set-Path": "outside.public",
                "X-Trino-Set-Authorization-User": "outside",
                "X-Trino-Set-Original-Roles": "NONE",
                "X-Trino-Set-Session": "old=no",
            },
        )

    def respond(request: WireRequest) -> WireResponse:
        if request.body == "SET PATH kept.public":
            return WireResponse(
                coordinator.page("before"),
                headers={
                    "X-Trino-Set-Path": "kept.public",
                    "X-Trino-Set-Authorization-User": "delegate",
                    "X-Trino-Set-Original-Roles": "ROLE{operator}",
                },
            )
        assert request.headers["x-trino-path"] == "kept.public"
        assert request.headers["x-trino-session"] == "old=yes"
        assert request.headers["x-trino-user"] == "delegate"
        assert request.headers["x-trino-original-roles"] == "ROLE{operator}"
        if request.body == "SELECT 1":
            return WireResponse(status=307, headers={"Location": external.url + request.path})
        assert request.body == "SELECT 2"
        return WireResponse(coordinator.page("after"))

    with WireCoordinator(outside) as external, WireCoordinator(respond) as coordinator:
        with closing(_connect(coordinator)) as connection:
            connection.cursor().execute("SET PATH kept.public").fetchall()
            connection.cursor().execute("SELECT 1").fetchall()
            connection.cursor().execute("SELECT 2").fetchall()
        (redirected,) = external.requests
        assert not any(name.startswith("x-trino-") for name in redirected.headers)

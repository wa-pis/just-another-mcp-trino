"""Exercise the selected official driver auth modes over MCP stdio."""

from __future__ import annotations

import asyncio
import os
import ssl
import subprocess
import sys
from base64 import b64encode
from pathlib import Path
from typing import Any

import jwt
import pytest
from mcp import Client
from mcp.client.stdio import StdioServerParameters
from mcp.types import CallToolResult
from support.mcp import mcp_client
from support.wire import WireCoordinator, WireRequest, WireResponse, column, query_error
from test_mcp_connection_settings import _tls_paths, _TlsCoordinator

_USERNAME = "sql-user"
_BASIC_USERNAME = "gateway-user"
_PASSWORD = "fixture-basic-password"
_JWT_SIGNING_KEY = "local-test-signing-key-only-32-bytes"
_ERROR_FIELDS = {"message", "error_name", "error_code", "query_id", "outcome"}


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


def _parameters(coordinator: _TlsCoordinator, cert: Path, **settings: str) -> StdioServerParameters:
    return StdioServerParameters(
        command=sys.executable,
        args=["-m", "just_another_mcp_trino"],
        env={
            "TRINO_HOST": "127.0.0.1",
            "TRINO_PORT": str(coordinator.port),
            "TRINO_HTTP_SCHEME": "https",
            "TRINO_CA_BUNDLE": str(cert),
            "TRINO_USER": _USERNAME,
            **settings,
        },
    )


def _statement(request: WireRequest, sql: str) -> None:
    assert (request.method, request.path, request.body) == ("POST", "/v1/statement", sql)
    assert request.headers["x-trino-user"] == _USERNAME


def _value(coordinator: WireCoordinator, number: int) -> WireResponse:
    return WireResponse(
        coordinator.page(f"auth-{number}", columns=[column("n", "bigint")], data=[[number]])
    )


@pytest.mark.parametrize("explicit", [False, True])
def test_basic_auth_user_and_sql_user_are_distinct_and_401_is_not_replayed(
    explicit: bool, tmp_path: Path
) -> None:
    cert, key = _tls_paths(tmp_path)
    auth_user = _BASIC_USERNAME if explicit else _USERNAME
    encoded = b64encode(f"{auth_user}:{_PASSWORD}".encode("ascii")).decode("ascii")
    native_echo = f"Diagnostic echoed Basic {encoded} and {_PASSWORD}"

    def respond(request: WireRequest) -> WireResponse:
        assert request.body in {"SELECT 11", "SELECT 12", "SELECT 13"}
        _statement(request, request.body)
        assert request.headers["authorization"] == f"Basic {encoded}"
        if request.body == "SELECT 11":
            return _value(coordinator, 11)
        if request.body == "SELECT 13":
            return WireResponse(
                coordinator.page(
                    "basic-native-denial",
                    error={
                        **query_error("PERMISSION_DENIED", native_echo),
                        "errorCode": 4,
                    },
                )
            )
        # Rejection should not fall back to the SQL user or unauthenticated mode.
        return WireResponse(
            status=401,
            headers={"WWW-Authenticate": 'Basic realm="fixture"'},
            raw_body=b"Authentication failed",
        )

    async def run() -> None:
        settings = {"TRINO_PASSWORD": _PASSWORD}
        if explicit:
            settings.update(TRINO_AUTH_MODE="basic", TRINO_AUTH_USER=_BASIC_USERNAME)
        async with Client(_parameters(coordinator, cert, **settings), cache=None) as client:
            query = await client.call_tool("query", {"sql": "SELECT 11"})
            assert _success(query)["rows"] == [[11]]
            handle = _success(await client.call_tool("open_session", {}))["session_id"]
            native = await client.call_tool("execute", {"sql": "SELECT 13", "session_id": handle})
            native_error = _error(native)
            assert native_error["query_id"] == "basic-native-denial"
            assert "Basic [redacted] and [redacted]" in native_error["message"]
            assert _PASSWORD not in native.model_dump_json()
            assert encoded not in native.model_dump_json()
            denied = await client.call_tool("execute", {"sql": "SELECT 12", "session_id": handle})
            assert _error(denied)["query_id"] is None
            assert "Trino authentication failed" in _error(denied)["message"]
            assert _PASSWORD not in denied.model_dump_json()
            assert encoded not in denied.model_dump_json()

    with _TlsCoordinator(respond, cert, key) as coordinator:
        asyncio.run(run())
    assert [r.body for r in coordinator.requests] == ["SELECT 11", "SELECT 13", "SELECT 12"]


def test_jwt_bearer_auth_preserves_sql_identity_and_masks_native_diagnostics(
    tmp_path: Path,
) -> None:
    cert, key = _tls_paths(tmp_path)
    token = jwt.encode({"sub": "fixture-jwt-principal"}, _JWT_SIGNING_KEY, algorithm="HS256")
    echo = f"Coordinator diagnostic echoed Bearer {token}"

    def respond(request: WireRequest) -> WireResponse:
        assert request.body in {"SELECT 21", "SELECT 22", "SELECT 23"}
        _statement(request, request.body)
        scheme, presented = request.headers["authorization"].split(" ", 1)
        assert scheme == "Bearer" and presented == token
        assert jwt.decode(presented, _JWT_SIGNING_KEY, algorithms=["HS256"])["sub"] == (
            "fixture-jwt-principal"
        )
        if request.body == "SELECT 21":
            return _value(coordinator, 21)
        if request.body == "SELECT 22":
            return WireResponse(
                coordinator.page(
                    "jwt-warning",
                    columns=[column("n", "bigint")],
                    data=[[22]],
                    warnings=[
                        {"warningCode": {"code": 31, "name": "FIXTURE_WARNING"}, "message": echo}
                    ],
                )
            )
        return WireResponse(
            coordinator.page(
                "jwt-native-denial",
                error={**query_error("PERMISSION_DENIED", echo), "errorCode": 4},
            )
        )

    async def run() -> None:
        params = _parameters(coordinator, cert, TRINO_AUTH_MODE="jwt", TRINO_JWT_TOKEN=token)
        async with Client(params, cache=None) as client:
            query = await client.call_tool("query", {"sql": "SELECT 21"})
            assert _success(query)["rows"] == [[21]]
            handle = _success(await client.call_tool("open_session", {}))["session_id"]
            warned = await client.call_tool("execute", {"sql": "SELECT 22", "session_id": handle})
            warning = _success(warned)
            assert warning["rows"] == [[22]]
            assert warning["warnings"] == [
                {
                    "warningCode": {"code": 31, "name": "FIXTURE_WARNING"},
                    "message": "Coordinator diagnostic echoed Bearer [redacted]",
                }
            ]
            denied = await client.call_tool("execute", {"sql": "SELECT 23", "session_id": handle})
            error = _error(denied)
            assert error["query_id"] == "jwt-native-denial"
            assert (error["error_name"], error["error_code"]) == ("PERMISSION_DENIED", 4)
            assert "Bearer [redacted]" in error["message"]
            assert token not in denied.model_dump_json()
            assert token not in warned.model_dump_json()

    with _TlsCoordinator(respond, cert, key) as coordinator:
        asyncio.run(run())
    assert [r.body for r in coordinator.requests] == ["SELECT 21", "SELECT 22", "SELECT 23"]


def test_certificate_mode_presents_the_client_certificate_on_verified_tls(
    tmp_path: Path,
) -> None:
    cert, key = _tls_paths(tmp_path)
    client_path = tmp_path / "client"
    client_path.mkdir()
    client_cert, client_key = _tls_paths(client_path)

    def respond(request: WireRequest) -> WireResponse:
        assert request.body in {"SELECT 31", "SELECT 32"}
        _statement(request, request.body)
        assert "authorization" not in request.headers
        return _value(coordinator, int(request.body.removeprefix("SELECT ")))

    async def run() -> None:
        # Without a client certificate TLS fails; the coordinator never sees
        # a statement. No fallback to a different auth mode is possible.
        unauthenticated = _parameters(coordinator, cert, TRINO_AUTH_MODE="none")
        async with Client(unauthenticated, cache=None) as client:
            denied = await client.call_tool("execute", {"sql": "SELECT 30"})
            assert _error(denied)["query_id"] is None
        assert coordinator.requests == []

        params = _parameters(
            coordinator,
            cert,
            TRINO_AUTH_MODE="certificate",
            TRINO_CLIENT_CERT=str(client_cert),
            TRINO_CLIENT_KEY=str(client_key),
        )
        async with Client(params, cache=None) as client:
            query = await client.call_tool("query", {"sql": "SELECT 31"})
            assert _success(query)["rows"] == [[31]]
            handle = _success(await client.call_tool("open_session", {}))["session_id"]
            query = await client.call_tool("execute", {"sql": "SELECT 32", "session_id": handle})
            assert _success(query)["rows"] == [[32]]

    with _TlsCoordinator(respond, cert, key) as coordinator:
        listener = coordinator.server.socket
        assert isinstance(listener, ssl.SSLSocket)
        listener.context.load_verify_locations(cafile=str(client_cert))
        listener.context.verify_mode = ssl.CERT_REQUIRED
        asyncio.run(run())
    assert [r.body for r in coordinator.requests] == ["SELECT 31", "SELECT 32"]


def test_explicit_none_still_allows_plain_http_without_credentials() -> None:
    def respond(request: WireRequest) -> WireResponse:
        assert (request.method, request.path, request.body) == (
            "POST",
            "/v1/statement",
            "SELECT 41",
        )
        assert "authorization" not in request.headers
        assert "x-trino-extra-credential" not in request.headers
        return _value(coordinator, 41)

    async def run() -> None:
        async with mcp_client(coordinator, environment={"TRINO_AUTH_MODE": "none"}) as client:
            query = await client.call_tool("query", {"sql": "SELECT 41"})
            assert _success(query)["rows"] == [[41]]

    with WireCoordinator(respond) as coordinator:
        asyncio.run(run())
    assert [r.body for r in coordinator.requests] == ["SELECT 41"]


def test_conflicting_explicit_auth_fails_before_mcp_startup_without_leaking_values() -> None:
    first, second = "fixture-conflict-token", "fixture-conflict-password"
    env = {key: value for key, value in os.environ.items() if not key.startswith("TRINO_")}
    env.update(
        TRINO_HOST="127.0.0.1",
        TRINO_USER=_USERNAME,
        TRINO_AUTH_MODE="jwt",
        TRINO_JWT_TOKEN=first,
        TRINO_PASSWORD=second,
    )
    result = subprocess.run(
        [sys.executable, "-m", "just_another_mcp_trino"],
        env=env,
        input="",
        capture_output=True,
        text=True,
        timeout=8,
        check=False,
    )
    assert result.returncode == 2
    assert not result.stdout
    assert "error:" in result.stderr
    assert first not in result.stderr and second not in result.stderr


def test_client_certificate_is_not_presented_to_another_tls_origin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cert, key = _tls_paths(tmp_path)
    client_path = tmp_path / "client"
    client_path.mkdir()
    client_cert, client_key = _tls_paths(client_path)
    page = "/v1/statement/certificate-scope/1"
    peer_certificates: list[bytes | None] = []

    def outside(request: WireRequest) -> WireResponse:
        assert (request.method, request.path) == ("GET", page)
        return _value(other, 51)

    def inside(request: WireRequest) -> WireResponse:
        _statement(request, "SELECT 51")
        return WireResponse(coordinator.page("auth-51", nextUri=other.url + page))

    async def run() -> None:
        params = _parameters(
            coordinator,
            cert,
            TRINO_AUTH_MODE="certificate",
            TRINO_CLIENT_CERT=str(client_cert),
            TRINO_CLIENT_KEY=str(client_key),
        )
        async with Client(params, cache=None) as client:
            result = await client.call_tool("query", {"sql": "SELECT 51"})
            assert _success(result)["rows"] == [[51]]

    with (
        _TlsCoordinator(outside, cert, key) as other,
        _TlsCoordinator(inside, cert, key) as coordinator,
    ):
        for host, mode in ((other, ssl.CERT_OPTIONAL), (coordinator, ssl.CERT_REQUIRED)):
            listener = host.server.socket
            assert isinstance(listener, ssl.SSLSocket)
            listener.context.load_verify_locations(cafile=str(client_cert))
            listener.context.verify_mode = mode
        accept = other.server.get_request

        def observe_peer() -> tuple[ssl.SSLSocket, Any]:
            socket, address = accept()
            assert isinstance(socket, ssl.SSLSocket)
            peer_certificates.append(socket.getpeercert(binary_form=True))
            return socket, address

        monkeypatch.setattr(other.server, "get_request", observe_peer)
        asyncio.run(run())
    assert len(coordinator.requests) == len(other.requests) == 1
    assert peer_certificates == [None]

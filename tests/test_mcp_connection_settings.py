"""Verify startup connection context and credential privacy at the stdio boundary."""

from __future__ import annotations

import asyncio
import ipaddress
import json
import re
import ssl
import sys
from base64 import b64encode
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote, quote_plus, unquote_plus

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from mcp import Client
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.types import CallToolResult
from support.mcp import mcp_client
from support.wire import WireCoordinator, WireRequest, WireResponse, column, query_error

_SOURCE = "settings-fixture"
_ROLES = {"system": "analyst", "hive": "ALL", "tpch": "NONE"}
_TAGS = ["reporting", "mcp-fixture"]
_PROPERTY = "a b,+ = /雪"
_STARTUP = {
    "join_distribution_type": "BROADCAST",
    "hive.fixture_option": _PROPERTY,
}
_CONTEXT = {
    "TRINO_ACCESS_MODE": "full",
    "TRINO_SOURCE": _SOURCE,
    "TRINO_ROLES": json.dumps(_ROLES),
    "TRINO_CLIENT_TAGS": json.dumps(_TAGS),
    "TRINO_SESSION_PROPERTIES": json.dumps(_STARTUP),
    "TRINO_QUERY_TIMEOUT_SECONDS": "17",
    "TRINO_TIMEZONE": "Europe/Paris",
    "TRINO_CATALOG": "tpch",
    "TRINO_SCHEMA": "tiny",
}
_CREDENTIALS = {
    "connector_token": "fixture-local credential + 42, / 雪",
    "connector_secret": "fixture-local-secondary-value",
}
_PASSWORD = "fixture-local-https-password"


def _entries(value: str) -> dict[str, str]:
    pairs = [part.strip().split("=", 1) for part in value.split(",")]
    decoded = {key: unquote_plus(encoded) for key, encoded in pairs}
    assert len(decoded) == len(pairs)
    return decoded


def _success(result: CallToolResult) -> dict[str, Any]:
    assert not result.is_error, result.content
    assert isinstance(result.structured_content, dict)
    return result.structured_content


def test_startup_connection_headers_are_shared_with_managed_sessions() -> None:
    override = {"join_distribution_type": "PARTITIONED", "hive.other": "override + 1"}

    def respond(request: WireRequest) -> WireResponse:
        assert (request.method, request.path) == ("POST", "/v1/statement")
        assert request.body in {"SELECT 101", "SELECT 201", "SELECT 301", "SELECT 401"}
        headers = request.headers
        assert headers["x-trino-source"] == _SOURCE
        assert _entries(headers["x-trino-role"]) == {
            "system": "ROLE{analyst}",
            "hive": "ALL",
            "tpch": "NONE",
        }
        assert headers["x-trino-client-tags"].split(",") == _TAGS
        explicit = request.body == "SELECT 301"
        assert headers["x-trino-catalog"] == ("memory" if explicit else "tpch")
        assert headers["x-trino-schema"] == ("scratch" if explicit else "tiny")
        assert headers["x-trino-time-zone"] == ("Asia/Tokyo" if explicit else "Europe/Paris")
        assert _entries(headers["x-trino-session"]) == {
            **_STARTUP,
            **(override if explicit else {}),
            "query_max_run_time": "17s",
        }
        assert "x-trino-extra-credential" not in headers
        assert "authorization" not in headers
        number = int(request.body.removeprefix("SELECT "))
        return WireResponse(
            coordinator.page(f"context-{number}", columns=[column("n", "bigint")], data=[[number]])
        )

    async def run() -> None:
        async with mcp_client(coordinator, environment=_CONTEXT) as client:
            inherited = _success(await client.call_tool("open_session", {}))["session_id"]
            explicit = _success(
                await client.call_tool(
                    "open_session",
                    {
                        "catalog": "memory",
                        "schema": "scratch",
                        "timezone": "Asia/Tokyo",
                        "session_properties": override,
                    },
                )
            )["session_id"]
            assert inherited != explicit and coordinator.requests == []
            blocked = await client.call_tool(
                "open_session", {"session_properties": {"query_max_run_time": "1d"}}
            )
            assert blocked.is_error and coordinator.requests == []

            assert _success(await client.call_tool("query", {"sql": "SELECT 101"}))["rows"] == [
                [101]
            ]
            for number, handle in ((201, inherited), (301, explicit), (401, inherited)):
                result = await client.call_tool(
                    "execute", {"sql": f"SELECT {number}", "session_id": handle}
                )
                assert not coordinator.errors, coordinator.errors
                assert _success(result)["rows"] == [[number]]
            for handle in (inherited, explicit):
                assert _success(
                    await client.call_tool("close_session", {"session_id": handle})
                ) == {"closed": True}

    with WireCoordinator(respond) as coordinator:
        asyncio.run(run())
    assert [r.body for r in coordinator.requests] == [
        "SELECT 101",
        "SELECT 201",
        "SELECT 301",
        "SELECT 401",
    ]


def _tls_paths(tmp_path: Path) -> tuple[Path, Path]:
    """Generate a self-signed trust anchor for IP-verified loopback TLS."""
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "fixture-loopback")])
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(
            x509.SubjectAlternativeName([x509.IPAddress(ipaddress.IPv4Address("127.0.0.1"))]),
            critical=False,
        )
        .sign(key, hashes.SHA256())
    )
    cert_path, key_path = tmp_path / "coordinator.pem", tmp_path / "coordinator-key.pem"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return cert_path, key_path


class _TlsCoordinator(WireCoordinator):
    def __init__(
        self,
        respond: Callable[[WireRequest], WireResponse],
        cert_path: Path,
        key_path: Path,
    ) -> None:
        super().__init__(respond)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert_path, key_path)
        self.server.socket = context.wrap_socket(self.server.socket, server_side=True)

    @property
    def url(self) -> str:
        return f"https://127.0.0.1:{self.port}"


def _secure_parameters(coordinator: _TlsCoordinator, cert_path: Path) -> StdioServerParameters:
    return StdioServerParameters(
        command=sys.executable,
        args=["-m", "just_another_mcp_trino"],
        env={
            "TRINO_HOST": "127.0.0.1",
            "TRINO_PORT": str(coordinator.port),
            "TRINO_HTTP_SCHEME": "https",
            "TRINO_USER": "wire-tester",
            "TRINO_PASSWORD": _PASSWORD,
            "TRINO_CA_BUNDLE": str(cert_path),
            "TRINO_EXTRA_CREDENTIALS": json.dumps(_CREDENTIALS),
            "TRINO_ACCESS_MODE": "full",
        },
    )


def test_tls_rejects_mismatched_host_with_trusted_certificate(tmp_path: Path) -> None:
    cert_path, key_path = _tls_paths(tmp_path)

    def respond(request: WireRequest) -> WireResponse:
        assert (request.method, request.path, request.body) == (
            "POST",
            "/v1/statement",
            "SELECT 12",
        )
        return WireResponse(
            coordinator.page("verified-host", columns=[column("n", "bigint")], data=[[12]])
        )

    async def run() -> None:
        for host in ("127.0.0.1", "localhost"):
            params = _secure_parameters(coordinator, cert_path)
            assert params.env is not None
            params.env.update(TRINO_HOST=host, NO_PROXY="localhost,127.0.0.1")
            async with Client(params, read_timeout_seconds=8, cache=None) as client:
                result = await client.call_tool("execute", {"sql": "SELECT 12"})
                if host == "127.0.0.1":
                    assert _success(result)["rows"] == [[12]]
                else:
                    assert result.is_error
                    error = result.structured_content
                    assert isinstance(error, dict)
                    assert error["error_name"] == "TRINO_TLS_ERROR"
                    assert error["query_id"] is None
                    assert _PASSWORD not in result.model_dump_json()

    with _TlsCoordinator(respond, cert_path, key_path) as coordinator:
        asyncio.run(run())
    assert len(coordinator.requests) == 1


def _assert_credentials(request: WireRequest) -> None:
    basic = b64encode(f"wire-tester:{_PASSWORD}".encode("ascii")).decode("ascii")
    assert request.headers["authorization"] == f"Basic {basic}"
    assert _entries(request.headers["x-trino-extra-credential"]) == _CREDENTIALS


def test_tls_extra_credentials_are_present_on_wire_but_absent_from_diagnostics(
    tmp_path: Path,
) -> None:
    cert_path, key_path = _tls_paths(tmp_path)
    stderr_path = tmp_path / "coordinator-client.stderr"
    secrets = sorted(
        {
            variant
            for value in (*_CREDENTIALS.values(), _PASSWORD)
            for variant in (value, quote(value), quote_plus(value))
        }
    )
    echo = "fixture coordinator echoed " + " and ".join(secrets)
    binding = "SELECT CAST(? AS bigint) AS n"

    def respond(request: WireRequest) -> WireResponse:
        assert (request.method, request.path) == ("POST", "/v1/statement")
        _assert_credentials(request)
        if request.body == "SELECT 51":
            return WireResponse(
                coordinator.page(
                    "fixture-warning",
                    columns=[column("n", "bigint")],
                    data=[[51]],
                    warnings=[
                        {
                            "warningCode": {"code": 31, "name": _CREDENTIALS["connector_secret"]},
                            "message": echo,
                        }
                    ],
                )
            )
        if request.body == "SELECT 52":
            return WireResponse(
                coordinator.page("fixture-error", error=query_error("SYNTAX_ERROR", echo))
            )
        if request.body == "EXECUTE IMMEDIATE 'SELECT 1'":
            # Official DBAPI logs the failed capability probe while falling back.
            return WireResponse(
                coordinator.page(
                    "binding-probe", error={**query_error("NOT_SUPPORTED", echo), "errorCode": 13}
                )
            )
        assert re.fullmatch(rf"PREPARE st_[0-9a-f]{{32}} FROM {re.escape(binding)}", request.body)
        return WireResponse(
            coordinator.page(
                "fixture-prepare-error",
                error={**query_error("NOT_SUPPORTED", echo), "errorCode": 13},
            )
        )

    def assert_private(result: CallToolResult) -> None:
        rendered = result.model_dump_json()
        assert "[redacted]" in rendered
        assert all(secret not in rendered for secret in secrets)

    async def run() -> None:
        with stderr_path.open("w", encoding="utf-8") as stderr_file:
            transport = stdio_client(_secure_parameters(coordinator, cert_path), errlog=stderr_file)
            async with Client(
                transport, mode="legacy", read_timeout_seconds=10, cache=None
            ) as client:
                handle = _success(await client.call_tool("open_session", {}))["session_id"]
                warning = await client.call_tool(
                    "execute", {"sql": "SELECT 51", "session_id": handle}
                )
                info = _success(warning)
                assert info["query_id"] == "fixture-warning"
                assert info["rows"] == [[51]]
                assert info["warnings"][0]["warningCode"]["code"] == 31
                assert_private(warning)

                error = await client.call_tool("execute", {"sql": "SELECT 52"})
                assert error.is_error and error.structured_content is not None
                assert error.structured_content["query_id"] == "fixture-error"
                assert error.structured_content["error_name"] == "SYNTAX_ERROR"
                assert_private(error)

                fallback = await client.call_tool(
                    "execute", {"sql": binding, "session_id": handle, "parameters": [42]}
                )
                assert fallback.is_error and fallback.structured_content is not None
                assert fallback.structured_content["query_id"] == "fixture-prepare-error"
                assert fallback.structured_content["error_name"] == "NOT_SUPPORTED"
                assert_private(fallback)

    with _TlsCoordinator(respond, cert_path, key_path) as coordinator:
        asyncio.run(run())
    posts = [r.body for r in coordinator.requests]
    assert len(posts) == 4 and posts[:3] == [
        "SELECT 51",
        "SELECT 52",
        "EXECUTE IMMEDIATE 'SELECT 1'",
    ]
    stderr = stderr_path.read_text(encoding="utf-8")
    assert "defaulting to legacy prepared statements" in stderr
    assert "[redacted]" in stderr
    assert all(secret not in stderr for secret in secrets)


@pytest.mark.parametrize("route", ["next_uri", "redirect"])
def test_tls_credentials_stay_on_the_configured_origin(
    route: Literal["next_uri", "redirect"], tmp_path: Path
) -> None:
    cert_path, key_path = _tls_paths(tmp_path)
    outside_path = "/v1/statement/scope-proof/1"

    def outside(request: WireRequest) -> WireResponse:
        assert (request.method, request.path) == ("GET", outside_path)
        assert "authorization" not in request.headers
        assert "x-trino-extra-credential" not in request.headers
        return WireResponse(other.page("scope-proof", columns=[column("n", "bigint")], data=[[23]]))

    def inside(request: WireRequest) -> WireResponse:
        assert (request.method, request.path, request.body) == (
            "POST",
            "/v1/statement",
            "SELECT 23",
        )
        _assert_credentials(request)
        target = other.url + outside_path
        if route == "redirect":
            return WireResponse(status=303, headers={"Location": target})
        return WireResponse(coordinator.page("scope-proof", nextUri=target))

    async def run() -> None:
        parameters = _secure_parameters(coordinator, cert_path)
        async with Client(parameters, read_timeout_seconds=10, cache=None) as client:
            response = await client.call_tool("query", {"sql": "SELECT 23"})
            assert not other.errors, other.errors
            assert _success(response)["rows"] == [[23]]

    with (
        WireCoordinator(outside) as other,
        _TlsCoordinator(inside, cert_path, key_path) as coordinator,
    ):
        asyncio.run(run())
    assert len(coordinator.requests) == len(other.requests) == 1

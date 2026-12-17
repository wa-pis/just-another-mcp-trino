"""OAuth2 driver contract through MCP stdio and a loopback TLS coordinator."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from pathlib import Path
from time import monotonic, sleep
from typing import Any, Literal, TextIO

import pytest
from mcp import Client
from mcp.client.stdio import stdio_client
from mcp.types import CallToolResult
from support.wire import WireRequest, WireResponse, column, query_error
from test_mcp_authentication import _parameters
from test_mcp_connection_settings import _tls_paths, _TlsCoordinator

_TOKEN_A = "fixture-oauth2-first-token"
_TOKEN_B = "fixture-oauth2-refreshed-token"
_STATE = "fixture-oauth2-private-state"
_REDIRECT_PATH = f"/oauth2/token/initiate/{_STATE}"
_TOKEN_PATH = "/oauth2/token"
_ERROR_FIELDS = {"message", "error_name", "error_code", "query_id", "outcome"}


def _challenge(token_url: str, *, redirect: str | None = None, status: int = 401) -> WireResponse:
    header = f'Bearer realm="Trino", x_token_server="{token_url}"'
    if redirect is not None:
        header += f', x_redirect_server="{redirect}"'
    return WireResponse(status=status, headers={"WWW-Authenticate": header})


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


def _client(coordinator: _TlsCoordinator, cert: Path, stderr: TextIO, **settings: str) -> Client:
    parameters = _parameters(
        coordinator, cert, TRINO_AUTH_MODE="oauth2", TRINO_ACCESS_MODE="full", **settings
    )
    return Client(stdio_client(parameters, errlog=stderr), mode="legacy", cache=None)


async def _discover(client: Client, coordinator: _TlsCoordinator) -> str:
    tools = (await client.list_tools()).tools
    assert {"execute", "open_session", "close_session"} <= {tool.name for tool in tools}
    await client.call_tool("get_capabilities", {})
    data = _success(await client.call_tool("open_session", {}))
    handle = data["session_id"]
    assert isinstance(handle, str) and len(handle) == 43
    assert coordinator.requests == []
    return handle


async def _execute(client: Client, number: int, handle: str) -> CallToolResult:
    return await client.call_tool("execute", {"sql": f"SELECT {number}", "session_id": handle})


def _read(coordinator: _TlsCoordinator, number: int, **metadata: Any) -> WireResponse:
    return WireResponse(
        coordinator.page(
            f"oauth2-{number}", columns=[column("n", "bigint")], data=[[number]], **metadata
        )
    )


def test_driver_oauth2_managed_challenge_poll_cache_and_refresh(tmp_path: Path) -> None:
    cert, key = _tls_paths(tmp_path)
    log = tmp_path / "driver.stderr"
    initial = f"{_TOKEN_PATH}/first"
    poll = f"{_TOKEN_PATH}/ready"
    refresh = f"{_TOKEN_PATH}/refresh"
    posts = "/v1/statement"

    def expected() -> Iterator[tuple[str, str, str, str | None, str]]:
        yield ("POST", posts, "SELECT 11", None, "initial")
        yield ("GET", initial, "", None, "poll")
        yield ("GET", poll, "", None, "token-a")
        yield ("POST", posts, "SELECT 11", f"Bearer {_TOKEN_A}", "read")
        yield ("POST", posts, "SELECT 12", f"Bearer {_TOKEN_A}", "read")
        yield ("POST", posts, "SELECT 13", f"Bearer {_TOKEN_A}", "refresh")
        yield ("GET", refresh, "", None, "token-b")
        yield ("POST", posts, "SELECT 13", f"Bearer {_TOKEN_B}", "read")
        yield ("POST", posts, "SELECT 14", f"Bearer {_TOKEN_B}", "warning")
        yield ("POST", posts, "SELECT 15", f"Bearer {_TOKEN_B}", "error")

    wire_steps = expected()

    def respond(request: WireRequest) -> WireResponse:
        method, path, sql, auth, reply = next(wire_steps)
        assert (request.method, request.path, request.body) == (method, path, sql)
        assert request.headers.get("authorization") == auth
        if reply == "initial":
            return _challenge(coordinator.url + initial)
        if reply == "poll":
            return WireResponse({"nextUri": coordinator.url + poll})
        if reply == "token-a":
            return WireResponse({"token": _TOKEN_A})
        if reply == "refresh":
            return _challenge(coordinator.url + refresh)
        if reply == "token-b":
            return WireResponse({"token": _TOKEN_B})
        echo = f"Provider echoed {_TOKEN_A} and {_TOKEN_B}"
        if reply == "warning":
            return _read(
                coordinator,
                14,
                warnings=[{"warningCode": {"code": 31, "name": "TOKEN_WARNING"}, "message": echo}],
            )
        if reply == "error":
            return WireResponse(
                coordinator.page(
                    "oauth2-15",
                    error={**query_error("PERMISSION_DENIED", echo), "errorCode": 4},
                )
            )
        return _read(coordinator, int(request.body.removeprefix("SELECT ")))

    async def run() -> None:
        with log.open("w", encoding="utf-8") as stderr:
            async with _client(coordinator, cert, stderr) as client:
                handle = await _discover(client, coordinator)
                for number in (11, 12, 13, 14):
                    result = await _execute(client, number, handle)
                    assert not coordinator.errors, coordinator.errors
                    data = _success(result)
                    assert data["rows"] == [[number]]
                    if number == 14:
                        assert data["warnings"][0]["message"] == (
                            "Provider echoed [redacted] and [redacted]"
                        )
                denied = await _execute(client, 15, handle)
                assert not coordinator.errors, coordinator.errors
                error = _error(denied)
                assert error["query_id"] == "oauth2-15" and error["error_code"] == 4
                assert "Provider echoed [redacted] and [redacted]" in error["message"]
                assert _TOKEN_A not in denied.model_dump_json()
                assert _TOKEN_B not in denied.model_dump_json()
                assert _success(
                    await client.call_tool("close_session", {"session_id": handle})
                ) == {"closed": True}

    with _TlsCoordinator(respond, cert, key) as coordinator:
        asyncio.run(run())
    assert list(wire_steps) == []
    contents = log.read_text(encoding="utf-8")
    assert _TOKEN_A not in contents and _TOKEN_B not in contents


def _browser_stub(directory: Path) -> tuple[Path, Path, dict[str, str]]:
    """Stub only the spawned process browser, without choosing any desktop browser."""
    loaded = directory / "browser-stub-loaded"
    invoked = directory / "browser-stub-invoked"
    (directory / "sitecustomize.py").write_text(
        """import os
import sys
from pathlib import Path
import webbrowser

Path(os.environ["TEST_OAUTH_BROWSER_LOADED"]).touch()

def _record_open(url, *args, **kwargs):
    if url != os.environ["TEST_OAUTH_BROWSER_EXPECTED"]:
        raise RuntimeError("Unexpected URL sent to browser stub")
    with open(os.environ["TEST_OAUTH_BROWSER_INVOKED"], "a", encoding="utf-8") as log:
        log.write("opened\\n")
    print(f"Browser helper stdout: {url}")
    print(f"Browser helper stderr: {url}", file=sys.stderr)
    return True

webbrowser.open = _record_open
webbrowser.open_new = _record_open
webbrowser.open_new_tab = _record_open
""",
        encoding="utf-8",
    )
    return (
        loaded,
        invoked,
        {
            "PYTHONPATH": str(directory),
            "TEST_OAUTH_BROWSER_LOADED": str(loaded),
            "TEST_OAUTH_BROWSER_INVOKED": str(invoked),
        },
    )


@pytest.mark.parametrize("open_browser", [False, True])
def test_oauth2_browser_is_opt_in_and_lazy_until_query_challenge(
    tmp_path: Path, open_browser: bool
) -> None:
    cert, key = _tls_paths(tmp_path)
    log = tmp_path / "driver.stderr"
    loaded, invoked, child_env = _browser_stub(tmp_path)
    if open_browser:
        child_env["TRINO_OAUTH2_OPEN_BROWSER"] = "true"
    token_path = f"{_TOKEN_PATH}/interactive"

    def respond(request: WireRequest) -> WireResponse:
        if request.method == "GET":
            assert open_browser and request.path == token_path
            # The browser helper is a subprocess. Simulate waiting for
            # consent before the coordinator issues an access token.
            deadline = monotonic() + 5
            while not (invoked.exists() and invoked.read_text(encoding="utf-8")):
                assert monotonic() < deadline, "Browser helper did not call the test stub"
                sleep(0.02)
            assert invoked.read_text(encoding="utf-8") == "opened\n"
            assert "authorization" not in request.headers
            return WireResponse({"token": _TOKEN_A})
        assert (request.method, request.path, request.body) == (
            "POST",
            "/v1/statement",
            "SELECT 21",
        )
        if request.headers.get("authorization") == f"Bearer {_TOKEN_A}":
            assert open_browser
            return _read(coordinator, 21)
        assert "authorization" not in request.headers
        assert not invoked.exists()
        return _challenge(coordinator.url + token_path, redirect=coordinator.url + _REDIRECT_PATH)

    async def run() -> None:
        redirect = coordinator.url + _REDIRECT_PATH
        child_env["TEST_OAUTH_BROWSER_EXPECTED"] = redirect
        with log.open("w", encoding="utf-8") as stderr:
            async with _client(coordinator, cert, stderr, **child_env) as client:
                handle = await _discover(client, coordinator)
                # Refuse to test with an actual installed browser if the stub
                # was not loaded before MCP discovery.
                assert loaded.exists() and not invoked.exists()
                result = await _execute(client, 21, handle)
                assert not coordinator.errors, coordinator.errors
                if open_browser:
                    assert _success(result)["rows"] == [[21]]
                    assert invoked.read_text(encoding="utf-8") == "opened\n"
                else:
                    details = _error(result)
                    assert details["error_name"] == "TRINO_OAUTH2_LOGIN_REQUIRED"
                    assert "TRINO_OAUTH2_OPEN_BROWSER" in details["message"]
                    assert not invoked.exists()
                assert _STATE not in result.model_dump_json()
                assert redirect not in result.model_dump_json()

    with _TlsCoordinator(respond, cert, key) as coordinator:
        asyncio.run(run())
    assert [r.method for r in coordinator.requests] == (
        ["POST", "GET", "POST"] if open_browser else ["POST"]
    )
    stderr = log.read_text(encoding="utf-8")
    assert _STATE not in stderr and _TOKEN_A not in stderr


@pytest.mark.parametrize(
    "failure",
    [
        "no_provider",
        "provider_error",
        "forbidden",
        "foreign_origin",
        "foreign_poll",
        "token_as_browser",
        "browser_as_token",
        "rejected_retry",
        "retry_redirect",
    ],
)
def test_failed_oauth2_challenge_never_replays_sql_or_leaks_provider_diagnostics(
    tmp_path: Path,
    failure: Literal[
        "no_provider",
        "provider_error",
        "forbidden",
        "foreign_origin",
        "foreign_poll",
        "token_as_browser",
        "browser_as_token",
        "rejected_retry",
        "retry_redirect",
    ],
) -> None:
    cert, key = _tls_paths(tmp_path)
    log = tmp_path / "driver.stderr"
    token_path = f"{_TOKEN_PATH}/{_STATE}"

    def outside(request: WireRequest) -> WireResponse:
        raise AssertionError(f"Outside the coordinator origin: {request.method}")

    def respond(request: WireRequest) -> WireResponse:
        auth = request.headers.get("authorization")
        if request.method == "GET":
            assert auth is None and request.path == token_path
            if failure == "foreign_poll":
                return WireResponse({"nextUri": other.url + token_path})
            if failure in {"rejected_retry", "retry_redirect"}:
                return WireResponse({"token": _TOKEN_A})
            assert failure == "provider_error"
            return WireResponse({"error": f"provider diagnostic {_STATE}"})
        assert (request.method, request.path, request.body) == (
            "POST",
            "/v1/statement",
            "SELECT 31",
        )
        if auth is not None:
            assert auth == f"Bearer {_TOKEN_A}"
            if failure == "retry_redirect":
                return WireResponse(status=303, headers={"Location": other.url + token_path})
            assert failure == "rejected_retry"
            return _challenge(coordinator.url + token_path)
        if failure == "no_provider":
            return WireResponse(status=401)
        if failure == "forbidden":
            return _challenge(coordinator.url + token_path, status=403)
        if failure == "foreign_origin":
            return _challenge(other.url + token_path)
        if failure == "token_as_browser":
            return _challenge(coordinator.url + token_path, redirect=coordinator.url + token_path)
        if failure == "browser_as_token":
            return _challenge(coordinator.url + _REDIRECT_PATH)
        return _challenge(coordinator.url + token_path)

    async def run() -> None:
        with log.open("w", encoding="utf-8") as stderr:
            async with _client(coordinator, cert, stderr) as client:
                handle = await _discover(client, coordinator)
                denied = await _execute(client, 31, handle)
                assert not coordinator.errors, coordinator.errors
                error = _error(denied)
                assert error["query_id"] is None
                if failure != "forbidden":
                    assert error["error_name"] == "TRINO_AUTHENTICATION_ERROR"
                assert _STATE not in denied.model_dump_json()
                assert _TOKEN_A not in denied.model_dump_json()

    with (
        _TlsCoordinator(outside, cert, key) as other,
        _TlsCoordinator(respond, cert, key) as coordinator,
    ):
        asyncio.run(run())
    expected = ["POST"]
    if failure in {"provider_error", "foreign_poll", "rejected_retry", "retry_redirect"}:
        expected.append("GET")
    if failure in {"rejected_retry", "retry_redirect"}:
        expected.append("POST")
    assert [r.method for r in coordinator.requests] == expected
    assert other.requests == []
    assert _STATE not in log.read_text(encoding="utf-8")

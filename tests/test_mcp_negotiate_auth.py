"""Kerberos/GSSAPI prerequisite failures through a real MCP stdio process."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Any, Literal

import pytest
from mcp import Client
from mcp.client.stdio import stdio_client
from mcp.types import CallToolResult
from support.wire import WireRequest, WireResponse, column
from test_mcp_authentication import _parameters
from test_mcp_connection_settings import _tls_paths, _TlsCoordinator

_PRIVATE = "fixture-native-auth-private-diagnostic"
_NEGOTIATE = "Negotiate Zml4dHVyZS10ZXN0LXRva2Vu"
_ERROR_FIELDS = {"message", "error_name", "error_code", "query_id", "outcome"}
_Failure = Literal[
    "missing_module",
    "missing_native_library",
    "missing_ticket",
    "expired_ticket",
    "invalid_krb5_config",
    "runtime_exchange",
    "challenge",
]


def _diagnostic(result: CallToolResult, category: str | None) -> dict[str, Any]:
    assert result.is_error, result.structured_content
    assert isinstance(result.structured_content, dict)
    details = result.structured_content
    assert set(details) == _ERROR_FIELDS
    assert details["error_name"] == category
    assert details["query_id"] is None
    assert details["error_code"] is None
    assert details["outcome"] is None
    assert details["message"]
    assert _PRIVATE not in result.model_dump_json()
    return details


def _inject_auth_failure(tmp_path: Path, failure: _Failure) -> tuple[Path, Path, dict[str, str]]:
    """Make the child independent of optional extras installed on the test host."""
    loaded, imports = tmp_path / "import-shim-loaded", tmp_path / "imports-observed"
    (tmp_path / "sitecustomize.py").write_text(
        """import importlib.abc
import importlib.util
import os
import sys
from pathlib import Path
from types import SimpleNamespace

Path(os.environ["TEST_NEGOTIATE_SHIM_LOADED"]).touch()

def _record(event):
    with open(os.environ["TEST_NEGOTIATE_IMPORTS"], "a", encoding="utf-8") as log:
        log.write(event + "\\n")

def _credentials(*, usage, name=None):
    assert usage == "initiate" and name == "fixture-sql-principal@TEST.INVALID"
    _record("credentials")
    if os.environ["TEST_NEGOTIATE_FAILURE"] == "missing_ticket":
        raise RuntimeError(os.environ["TEST_NEGOTIATE_PRIVATE"])
    lifetime = 0 if os.environ["TEST_NEGOTIATE_FAILURE"] == "expired_ticket" else 600
    return SimpleNamespace(lifetime=lifetime)

class _ExchangeError(Exception):
    pass

class _FailOptionalAuth(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split(".", 1)[0] not in {
            "requests_kerberos", "requests_gssapi", "gssapi", "spnego", "krb5", "kerberos",
        }:
            return None
        _record(fullname)
        private_message = os.environ["TEST_NEGOTIATE_PRIVATE"]
        failure = os.environ["TEST_NEGOTIATE_FAILURE"]
        if failure == "missing_module":
            raise ModuleNotFoundError(private_message, name=fullname)
        if failure == "missing_native_library":
            raise OSError(private_message)
        return importlib.util.spec_from_loader(
            fullname, self, is_package=fullname in {"requests_kerberos", "requests_gssapi"}
        )

    def exec_module(self, module):
        if module.__name__.endswith(".exceptions"):
            module.KerberosExchangeError = _ExchangeError
            module.SPNEGOExchangeError = _ExchangeError
        elif module.__name__ in {"requests_kerberos", "requests_gssapi"}:
            from requests.auth import AuthBase

            class _FailAuth(AuthBase):
                def __init__(self, **kwargs):
                    pass

                def __call__(self, request):
                    _record("auth-request")
                    if os.environ["TEST_NEGOTIATE_FAILURE"] == "challenge":
                        request.register_hook("response", self._handle)
                        return request
                    raise _ExchangeError(os.environ["TEST_NEGOTIATE_PRIVATE"])

                def _handle(self, response, **kwargs):
                    _record("auth-hook")
                    if not 400 <= response.status_code < 500:
                        return response
                    request = response.request.copy()
                    request.headers["Authorization"] = os.environ["TEST_NEGOTIATE_HEADER"]
                    response.close()
                    return response.connection.send(request, **kwargs)

            module.HTTPKerberosAuth = _FailAuth
            module.HTTPSPNEGOAuth = _FailAuth
        elif module.__name__ == "gssapi":
            module.NameType = SimpleNamespace(user="user", hostbased_service="hostbased_service")
            module.Name = lambda principal, name_type: principal
            module.Credentials = _credentials
        elif module.__name__ == "spnego":
            module.client = lambda **kwargs: SimpleNamespace()

sys.meta_path.insert(0, _FailOptionalAuth())
""",
        encoding="utf-8",
    )
    return (
        loaded,
        imports,
        {
            "PYTHONPATH": str(tmp_path),
            "KRB5_CONFIG": "",
            "TEST_NEGOTIATE_FAILURE": failure,
            "TEST_NEGOTIATE_PRIVATE": _PRIVATE,
            "TEST_NEGOTIATE_SHIM_LOADED": str(loaded),
            "TEST_NEGOTIATE_IMPORTS": str(imports),
            "TEST_NEGOTIATE_HEADER": _NEGOTIATE,
        },
    )


@pytest.mark.parametrize("mode", ["kerberos", "gssapi"])
@pytest.mark.parametrize(
    "failure",
    [
        "missing_module",
        "missing_native_library",
        "missing_ticket",
        "expired_ticket",
        "invalid_krb5_config",
    ],
)
def test_negotiate_prerequisites_are_lazy_and_fail_before_sending_sql(
    tmp_path: Path,
    mode: Literal["kerberos", "gssapi"],
    failure: _Failure,
) -> None:
    native_ticket = failure in {"missing_ticket", "expired_ticket"}
    if native_ticket and os.name != "posix":
        pytest.skip("Explicit ticket preflight is POSIX-specific")
    invalid_config = failure == "invalid_krb5_config"
    category = (
        "TRINO_AUTHENTICATION_ERROR"
        if native_ticket or invalid_config
        else "TRINO_AUTH_DEPENDENCY_ERROR"
    )
    cert, key = _tls_paths(tmp_path)
    loaded, imports, child = _inject_auth_failure(tmp_path, failure)
    # Keep the child independent of the test host's runtime and ticket configuration.
    child["KRB5_CONFIG"] = str(tmp_path / _PRIVATE) if invalid_config else ""
    log = tmp_path / "mcp.stderr"

    def respond(request: WireRequest) -> WireResponse:
        raise AssertionError(f"Missing prerequisites must not send {request.method} SQL")

    async def run() -> None:
        params = _parameters(
            coordinator,
            cert,
            TRINO_AUTH_MODE=mode,
            TRINO_KERBEROS_PRINCIPAL="fixture-sql-principal@TEST.INVALID",
            **child,
        )
        with log.open("w", encoding="utf-8") as stderr:
            transport = stdio_client(params, errlog=stderr)
            async with Client(transport, mode="legacy", cache=None) as client:
                tools = (await client.list_tools()).tools
                assert {"open_session", "execute"} <= {tool.name for tool in tools}
                capabilities = await client.call_tool("get_capabilities", {})
                assert not capabilities.is_error
                assert loaded.exists() and not imports.exists()
                assert coordinator.requests == []

                opened = await client.call_tool("open_session", {})
                details = _diagnostic(opened, category)
                assert mode in details["message"].casefold()
                if invalid_config:
                    assert "KRB5_CONFIG" in details["message"]
                assert imports.read_text(encoding="utf-8")
                assert coordinator.requests == []

                statement = await client.call_tool("execute", {"sql": "SELECT 1"})
                details = _diagnostic(statement, category)
                assert mode in details["message"].casefold()
                assert coordinator.requests == []

    with _TlsCoordinator(respond, cert, key) as coordinator:
        asyncio.run(run())
    assert coordinator.requests == []
    events = imports.read_text(encoding="utf-8").splitlines()
    adapter = "requests_kerberos" if mode == "kerberos" else "requests_gssapi"
    assert adapter in events
    assert events.count("credentials") == (2 if native_ticket else 0)
    assert _PRIVATE not in log.read_text(encoding="utf-8")


@pytest.mark.parametrize("mode", ["kerberos", "gssapi"])
def test_negotiate_runtime_exchange_error_is_redacted_and_does_not_send_sql(
    tmp_path: Path, mode: Literal["kerberos", "gssapi"]
) -> None:
    cert, key = _tls_paths(tmp_path)
    _, imports, child = _inject_auth_failure(tmp_path, "runtime_exchange")
    log = tmp_path / "mcp.stderr"

    def respond(request: WireRequest) -> WireResponse:
        raise AssertionError(f"Failed negotiate authentication must not send {request.method} SQL")

    async def run() -> None:
        params = _parameters(
            coordinator,
            cert,
            TRINO_AUTH_MODE=mode,
            TRINO_KERBEROS_PRINCIPAL="fixture-sql-principal@TEST.INVALID",
            **child,
        )
        with log.open("w", encoding="utf-8") as stderr:
            transport = stdio_client(params, errlog=stderr)
            async with Client(transport, mode="legacy", cache=None) as client:
                opened = await client.call_tool("open_session", {})
                assert not opened.is_error, opened.structured_content
                assert isinstance(opened.structured_content, dict)
                handle = opened.structured_content["session_id"]
                assert "auth-request" not in imports.read_text(encoding="utf-8")
                assert coordinator.requests == []

                query = await client.call_tool("execute", {"sql": "SELECT 2", "session_id": handle})
                details = _diagnostic(query, "TRINO_AUTHENTICATION_ERROR")
                assert mode in details["message"].casefold()
                assert coordinator.requests == []

    with _TlsCoordinator(respond, cert, key) as coordinator:
        asyncio.run(run())
    assert imports.read_text(encoding="utf-8").splitlines().count("auth-request") == 1
    assert coordinator.requests == []
    assert _PRIVATE not in log.read_text(encoding="utf-8")


@pytest.mark.parametrize("mode", ["kerberos", "gssapi"])
@pytest.mark.parametrize("scenario", ["challenge", "forbidden", "redirect", "disconnect"])
def test_negotiate_transport_only_replays_a_challenged_request(
    tmp_path: Path, mode: Literal["kerberos", "gssapi"], scenario: str
) -> None:
    cert, key = _tls_paths(tmp_path)
    _, imports, child = _inject_auth_failure(tmp_path, "challenge")
    log = tmp_path / "mcp.stderr"
    challenge = scenario in {"challenge", "disconnect"}

    def respond(request: WireRequest) -> WireResponse:
        assert (request.method, request.path, request.body) == ("POST", "/v1/statement", "SELECT 3")
        credential = request.headers.get("authorization")
        if credential is None:
            if scenario == "redirect":
                return WireResponse(status=307, headers={"Location": "/unexpected"})
            return WireResponse(
                status=401 if challenge else 403, headers={"WWW-Authenticate": "Negotiate"}
            )
        assert challenge and credential == _NEGOTIATE
        if scenario == "disconnect":
            return WireResponse(disconnect=True)
        return WireResponse(
            coordinator.page("fake-challenge", columns=[column("n", "bigint")], data=[[3]])
        )

    async def run() -> None:
        params = _parameters(
            coordinator,
            cert,
            TRINO_AUTH_MODE=mode,
            TRINO_KERBEROS_PRINCIPAL="fixture-sql-principal@TEST.INVALID",
            **child,
        )
        with log.open("w", encoding="utf-8") as stderr:
            async with Client(stdio_client(params, errlog=stderr), cache=None) as client:
                result = await client.call_tool("execute", {"sql": "SELECT 3"})
                assert not coordinator.errors, coordinator.errors
                if scenario == "challenge":
                    assert not result.is_error, result.structured_content
                    assert isinstance(result.structured_content, dict)
                    assert result.structured_content["rows"] == [[3]]
                elif scenario == "redirect":
                    _diagnostic(result, "TRINO_AUTHENTICATION_ERROR")
                elif scenario == "disconnect":
                    details = _diagnostic(result, "TRINO_RESPONSE_LOST")
                    assert "coordinator response was lost" in details["message"]
                else:
                    assert result.is_error
                assert _NEGOTIATE not in result.model_dump_json()

    with _TlsCoordinator(respond, cert, key) as coordinator:
        asyncio.run(run())
    assert len(coordinator.requests) == (2 if challenge else 1)
    events = imports.read_text(encoding="utf-8").splitlines()
    assert events.count("auth-hook") == (1 if challenge else 0)
    assert _NEGOTIATE not in log.read_text(encoding="utf-8")

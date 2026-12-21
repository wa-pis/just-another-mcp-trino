"""Smoke an isolated wheel or sdist install through its actual MCP console entry point."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import subprocess
import sys
import tempfile
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from itertools import count
from pathlib import Path
from typing import Any

_ROOT = Path(__file__).resolve().parents[1]
_TIMEOUT = 10
_PROTOCOL = "2025-11-25"
_SQL_SENTINEL = "fixture-secret-installed-sql"
_BODY_SENTINEL = "fixture-secret-installed-coordinator-body"
_RAW_TIMESTAMP = "9999-12-31 23:59:59.999999999999"
_TIMESTAMP_SQL = f"SELECT TIMESTAMP '{_RAW_TIMESTAMP}' AS exact_timestamp"
_DDL = f"CREATE TABLE memory.default.install_smoke (n bigint) /* {_SQL_SENTINEL} */"
_INSERT = "INSERT INTO memory.default.install_smoke VALUES (1), (2)"
_HTTP_DENIED = "SELECT 29 AS rejected"
_PROBE = """
import importlib.metadata
import importlib.util
import json
import pathlib
import sys
import sysconfig

import just_another_mcp_trino

dist = importlib.metadata.distribution("just-another-mcp-trino")
module = pathlib.Path(just_another_mcp_trino.__file__).resolve()
prefix = pathlib.Path(sys.prefix).resolve()
sites = [pathlib.Path(sysconfig.get_path(kind)).resolve() for kind in ("purelib", "platlib")]
direct_url = json.loads(dist.read_text("direct_url.json") or "{}")
console = [e.value for e in dist.entry_points if e.group == "console_scripts"
           and e.name == "just-another-mcp-trino"]
print(json.dumps({
    "distribution_version": dist.version,
    "module_version": just_another_mcp_trino.__version__,
    "owned_module": (
        sys.prefix != sys.base_prefix
        and any(site.is_relative_to(prefix) and module.is_relative_to(site) for site in sites)
        and module == pathlib.Path(dist.locate_file("just_another_mcp_trino/__init__.py")).resolve()
    ),
    "editable": direct_url.get("dir_info", {}).get("editable", False),
    "optional_auth_present": any(importlib.util.find_spec(name) is not None for name in (
        "requests_kerberos", "requests_gssapi", "gssapi", "kerberos", "krb5",
    )),
    "console": console,
    "scripts": sysconfig.get_path("scripts"),
}))
"""


class CheckFailed(RuntimeError):
    """Report only a fixed check name, never a raw coordinator/child message."""


def require(condition: bool, label: str) -> None:
    if not condition:
        raise CheckFailed(label)


def verify_install(
    python: Path, entrypoint: Path, expected: str, cwd: Path, env: dict[str, str]
) -> None:
    info = subprocess.run(
        [str(python), "-I", "-c", _PROBE],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        timeout=_TIMEOUT,
        check=False,
    )
    require(info.returncode == 0 and not info.stderr, "installed_import")
    result = json.loads(info.stdout)
    require(result["owned_module"] and result["editable"] is False, "noneditable_install")
    require(result["optional_auth_present"] is False, "base_install_without_auth_extras")
    require(result["distribution_version"] == result["module_version"] == expected, "version")
    require(
        result["console"] == ["just_another_mcp_trino.cli:main"]
        and entrypoint.parent.resolve() == Path(result["scripts"]).resolve(),
        "installed_entry_point",
    )
    cli = subprocess.run(
        [str(entrypoint), "--version"],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        timeout=_TIMEOUT,
        check=False,
    )
    require(
        cli.returncode == 0 and not cli.stderr and cli.stdout.strip().endswith(" " + expected),
        "console_version",
    )
    docs = subprocess.run(
        [str(entrypoint), "--docs"],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        timeout=_TIMEOUT,
        check=False,
    )
    guide = Path(__file__).resolve().parents[1] / "docs" / "getting-started.md"
    require(
        docs.returncode == 0
        and not docs.stderr
        and docs.stdout == guide.read_text(encoding="utf-8"),
        "console_offline_guide",
    )


class Peer:
    def __init__(self, process: asyncio.subprocess.Process) -> None:
        assert process.stdin is not None and process.stdout is not None
        self.stdin = process.stdin
        self.stdout = process.stdout
        self.ids = count(1)
        self.lines: list[bytes] = []

    async def send(
        self, method: str, params: dict[str, Any], request_id: int | None = None
    ) -> None:
        frame = {"jsonrpc": "2.0", "method": method, "params": params}
        if request_id is not None:
            frame["id"] = request_id
        self.stdin.write((json.dumps(frame) + "\n").encode())
        await self.stdin.drain()

    async def call(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        request_id = next(self.ids)
        await self.send(method, params, request_id)
        async with asyncio.timeout(_TIMEOUT):
            while line := await self.stdout.readline():
                self.lines.append(line)
                frame = json.loads(line)
                require(frame.get("jsonrpc") == "2.0", "stdout_jsonrpc")
                if "id" not in frame:
                    continue
                require(frame["id"] == request_id, "response_id")
                payload = frame.get("result")
                require(isinstance(payload, dict), "mcp_result")
                return payload
        raise CheckFailed("unexpected_stdio_eof")

    async def tool(self, name: str, **arguments: Any) -> dict[str, Any]:
        return await self.call("tools/call", {"name": name, "arguments": arguments})


@asynccontextmanager
async def console_peer(
    entrypoint: Path, cwd: Path, env: dict[str, str], expected: str
) -> AsyncIterator[Peer]:
    process = await asyncio.create_subprocess_exec(
        str(entrypoint),
        cwd=cwd,
        env=env,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        peer = Peer(process)
        initialized = await peer.call(
            "initialize",
            {
                "protocolVersion": _PROTOCOL,
                "capabilities": {},
                "clientInfo": {"name": "installed-package-smoke", "version": "1"},
            },
        )
        require(initialized.get("protocolVersion") == _PROTOCOL, "protocol_version")
        require(initialized.get("serverInfo", {}).get("version") == expected, "server_version")
        await peer.send("notifications/initialized", {})
        yield peer
        peer.stdin.close()
        await peer.stdin.wait_closed()
        out, stderr = await asyncio.wait_for(process.communicate(), _TIMEOUT)
        require(process.returncode == 0, "graceful_stdio_exit")
        require(
            all(json.loads(line).get("jsonrpc") == "2.0" for line in out.splitlines()),
            "stdout_after_shutdown",
        )
        output = b"".join(peer.lines) + out + stderr
        require(
            all(value.encode() not in output for value in (_SQL_SENTINEL, _BODY_SENTINEL)),
            "no_raw_sql_or_coordinator_error_body",
        )
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()


def structured(result: dict[str, Any], label: str, *, error: bool = False) -> dict[str, Any]:
    payload = result.get("structuredContent")
    require(bool(result.get("isError")) is error and isinstance(payload, dict), label)
    return payload


async def run(entrypoint: Path, cwd: Path, env: dict[str, str], expected: str) -> None:
    # The driver script runs outside the install and imports no application code.
    sys.path.insert(0, str(_ROOT / "tests"))
    try:
        from support.wire import WireCoordinator, WireRequest, WireResponse, column
    finally:
        sys.path.pop(0)

    def respond(request: WireRequest) -> WireResponse:
        require((request.method, request.path) == ("POST", "/v1/statement"), "wire_statement")
        require("authorization" not in request.headers, "no_auth_on_wire")
        if request.body == _TIMESTAMP_SQL:
            signature = {"rawType": "timestamp", "arguments": [{"kind": "LONG", "value": 12}]}
            return WireResponse(
                coordinator.page(
                    "package-read",
                    columns=[column("exact_timestamp", "timestamp(12)", signature)],
                    data=[[_RAW_TIMESTAMP]],
                )
            )
        if request.body == _DDL:
            return WireResponse(coordinator.page("package-ddl", updateType="CREATE TABLE"))
        if request.body == _INSERT:
            return WireResponse(
                coordinator.page(
                    "package-insert",
                    columns=[column("rows", "bigint")],
                    data=[[2]],
                    updateType="INSERT",
                    updateCount=2,
                )
            )
        if request.body == _HTTP_DENIED:
            return WireResponse(status=403, raw_body=_BODY_SENTINEL.encode())
        raise CheckFailed("unexpected_wire_statement")

    with WireCoordinator(respond) as coordinator:
        common = {
            **env,
            "TRINO_HOST": "127.0.0.1",
            "TRINO_PORT": str(coordinator.port),
            "TRINO_HTTP_SCHEME": "http",
            "TRINO_USER": "package-smoke",
            "TRINO_REQUEST_TIMEOUT_SECONDS": "3",
            "TRINO_QUERY_TIMEOUT_SECONDS": "8",
        }
        async with console_peer(entrypoint, cwd, common, expected) as read:
            catalog = await read.call("tools/list", {})
            require(
                {"query", "execute", "open_session", "close_session", "get_capabilities"}
                <= {tool["name"] for tool in catalog["tools"]},
                "tool_discovery",
            )
            capabilities = structured(await read.tool("get_capabilities"), "read_capabilities")
            require(capabilities["access_mode"] == "read-only", "default_read_only")
            require(not coordinator.requests, "lazy_startup")
            result = structured(await read.tool("query", sql=_TIMESTAMP_SQL), "legacy_read")
            require(
                result["columns"] == [{"name": "exact_timestamp", "type": "timestamp(12)"}]
                and result["rows"] == [[_RAW_TIMESTAMP.replace(" ", "T")]]
                and result["row_count"] == 1
                and result["truncated"] is False
                and "completion" not in result,
                "precise_legacy_result",
            )
            denied = structured(
                await read.tool("execute", sql=_DDL), "default_write_denial", error=True
            )
            require(
                denied["query_id"] is None
                and denied["outcome"] is None
                and [r.body for r in coordinator.requests] == [_TIMESTAMP_SQL],
                "default_write_denied_before_wire",
            )

        full_env = {**common, "TRINO_ACCESS_MODE": "full"}
        async with console_peer(entrypoint, cwd, full_env, expected) as full:
            capabilities = structured(await full.tool("get_capabilities"), "full_capabilities")
            require(capabilities["access_mode"] == "full", "explicit_full_mode")
            ddl = structured(await full.tool("execute", sql=_DDL), "native_ddl")
            require(
                ddl["query_id"] == "package-ddl"
                and ddl["completion"] == "completed"
                and ddl["update_type"] == "CREATE TABLE"
                and ddl["update_count"] is None
                and ddl["rows"] == [],
                "terminal_ddl_metadata",
            )
            insert = structured(await full.tool("execute", sql=_INSERT), "native_insert")
            require(
                insert["query_id"] == "package-insert"
                and insert["completion"] == "completed"
                and insert["update_type"] == "INSERT"
                and insert["update_count"] == 2
                and insert["row_count"] == 1
                and insert["warnings"] == [],
                "terminal_insert_metadata",
            )
            denied = structured(
                await full.tool("execute", sql=_HTTP_DENIED), "http_denial", error=True
            )
            require(
                denied["error_name"] == "TRINO_HTTP_ERROR"
                and denied["query_id"] is None
                and denied["outcome"] is None,
                "safe_http_error",
            )
        require(
            [request.body for request in coordinator.requests]
            == [_TIMESTAMP_SQL, _DDL, _INSERT, _HTTP_DENIED],
            "wire_sql_exact_once",
        )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--python", type=Path, required=True, help="Python in the fresh install")
    parser.add_argument("--entrypoint", type=Path, required=True, help="Installed console command")
    parser.add_argument("--expected-version", required=True)
    args = parser.parse_args()
    python, entrypoint = args.python.absolute(), args.entrypoint.absolute()
    try:
        with tempfile.TemporaryDirectory(prefix="trino-package-smoke-") as directory:
            cwd = Path(directory).resolve()
            require(not cwd.is_relative_to(_ROOT), "run_outside_checkout")
            env = {
                "PATH": os.defpath,
                "HOME": str(cwd),
                "TMPDIR": str(cwd),
                "NO_PROXY": "127.0.0.1,localhost",
                "no_proxy": "127.0.0.1,localhost",
                "TZ": "UTC",
            }
            verify_install(python, entrypoint, args.expected_version, cwd, env)
            asyncio.run(run(entrypoint, cwd, env, args.expected_version))
    except Exception as error:
        label = str(error) if isinstance(error, CheckFailed) else type(error).__name__
        print(f"Installed MCP smoke failed: {label}", file=sys.stderr)
        return 1
    print("Installed MCP smoke: noneditable base install, read-only and full stdio checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Verify live none and Basic MCP auth on sequential disposable Trino 484 profiles."""

from __future__ import annotations

import argparse
import asyncio
import json
import platform
import secrets
import shutil
import sys
import time
import uuid
from collections.abc import Iterator
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path
from typing import Any

import certifi
import requests
from local_trino import (
    IMAGE,
    LABEL,
    choose_port,
    connection,
    docker,
    down,
    read_state,
    up,
    validate_docker_host,
)
from mcp import Client
from mcp.client.stdio import StdioServerParameters
from mcp.types import CallToolResult
from trino_mcp_session_state_smoke import CheckFailed, failure_label

_ROOT = Path(__file__).resolve().parents[1]
_OUTPUT = _ROOT / "docs/evidence/authentication-profiles-trino-484.json"
_RUNTIME = _ROOT / ".local/authentication-52-probe"
_VERSION_USER = "SELECT version(), current_user"


@contextmanager
def basic_fixture(
    runtime: Path, docker_host: str
) -> Iterator[tuple[dict[str, Any], dict[str, Any]]]:
    try:
        ready = up(runtime, docker_host, 0, 120)
        yield read_state(runtime), ready
    finally:
        if (runtime / "state.json").is_file():
            down(runtime)
        elif runtime.exists():
            runtime.rmdir()


def inspect_none_fixture(state: dict[str, Any]) -> None:
    info = json.loads(docker(state, "inspect", state["container"]))[0]
    ports = info.get("HostConfig", {}).get("PortBindings", {})
    if info["Config"].get("Labels", {}).get(LABEL) != state["identity"] or ports.get(
        "8080/tcp"
    ) != [{"HostIp": "127.0.0.1", "HostPort": str(state["port"])}]:
        raise CheckFailed("none_fixture_ownership_or_loopback_binding")


def await_none_ready(state: dict[str, Any]) -> None:
    with requests.Session() as session:
        session.trust_env = False
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            try:
                response = session.get(
                    f"http://127.0.0.1:{state['port']}/v1/info", timeout=3, allow_redirects=False
                )
                if response.status_code == 200 and not response.json().get("starting", True):
                    if response.json().get("nodeVersion", {}).get("version") != "484":
                        raise CheckFailed("none_fixture_version_is_trino_484")
                    return
            except (requests.RequestException, ValueError):
                pass
            time.sleep(0.5)
    raise CheckFailed("none_fixture_startup_timeout")


@contextmanager
def none_fixture(runtime: Path, docker_host: str) -> Iterator[dict[str, Any]]:
    identity = secrets.token_hex(8)
    state = {
        "runtime": str(runtime),
        "docker_host": docker_host,
        "identity": identity,
        "container": f"mcp-trino-compat-none-{identity}",
        "port": choose_port(0),
        "user": "mcp_no_auth_fixture",
    }
    runtime.mkdir(mode=0o700)
    etc = runtime / "etc"
    attempted = False
    try:
        (etc / "catalog").mkdir(mode=0o755, parents=True)
        (runtime / "docker-client").mkdir(mode=0o700)
        files = {
            "docker-client/config.json": "{}\n",
            "etc/config.properties": (
                "coordinator=true\nnode-scheduler.include-coordinator=true\n"
                "http-server.http.port=8080\ndiscovery.uri=http://localhost:8080\n"
                "query.max-memory=256MB\nquery.max-memory-per-node=256MB\n"
                "memory.heap-headroom-per-node=192MB\n"
            ),
            "etc/jvm.config": "-server\n-Xmx768M\n-XX:+ExitOnOutOfMemoryError\n",
            "etc/node.properties": (
                f"node.environment=mcp_compat\nnode.id={identity}\nnode.data-dir=/data/trino\n"
            ),
            "etc/access-control.properties": "access-control.name=read-only\n",
            "etc/catalog/tpch.properties": "connector.name=tpch\n",
        }
        for path, value in files.items():
            (runtime / path).write_text(value)
        for path in (etc, *etc.rglob("*")):
            path.chmod(0o755 if path.is_dir() else 0o644)
        attempted = True
        docker(
            state,
            "run",
            "--detach",
            "--pull=never",
            "--name",
            state["container"],
            "--label",
            f"{LABEL}={identity}",
            "--publish",
            f"127.0.0.1:{state['port']}:8080",
            "--mount",
            f"type=bind,src={etc},dst=/etc/trino,readonly",
            "--memory",
            "1536m",
            "--cpus",
            "2",
            IMAGE,
        )
        inspect_none_fixture(state)
        await_none_ready(state)
        yield state
    finally:
        if attempted and docker(
            state,
            "container",
            "ls",
            "--all",
            "--quiet",
            "--filter",
            f"name=^/{state['container']}$",
        ):
            inspect_none_fixture(state)
            docker(state, "rm", "--force", "--volumes", state["container"])
        shutil.rmtree(runtime)


class Probe:
    def __init__(self) -> None:
        self.checks: dict[str, bool] = {}
        self.rejections: dict[str, str] = {}
        marker = uuid.uuid4().hex
        self.positive_sql = f"SELECT 11 AS auth_positive_{marker}"
        self.denied_sql = {
            name: f"SELECT 12 AS auth_{name}_{marker}"
            for name in ("wrong_password", "wrong_auth_user", "untrusted_ca", "none_to_basic")
        }

    def require(self, label: str, ok: bool) -> None:
        if not ok:
            raise CheckFailed(label)
        self.checks[label] = True

    @staticmethod
    def stdio(state: dict[str, Any], *, tls: bool, **overrides: str) -> Client:
        env = {
            "TRINO_HOST": "127.0.0.1",
            "TRINO_PORT": str(state["port"]),
            "TRINO_USER": state["user"],
            "TRINO_HTTP_SCHEME": "https" if tls else "http",
            "TRINO_REQUEST_TIMEOUT_SECONDS": "5",
            "TRINO_QUERY_TIMEOUT_SECONDS": "20",
            "TRINO_MAX_ROWS": "10",
            "TRINO_MAX_RESULT_BYTES": "8192",
            "NO_PROXY": "127.0.0.1,localhost",
        }
        if tls:
            env["TRINO_CA_BUNDLE"] = state["ca_bundle"]
        env.update(overrides)
        parameters = StdioServerParameters(
            command=sys.executable, args=["-m", "just_another_mcp_trino"], cwd=str(_ROOT), env=env
        )
        return Client(parameters, read_timeout_seconds=25, cache=None)

    def success(self, label: str, result: CallToolResult) -> dict[str, Any]:
        payload = result.structured_content
        if result.is_error or not isinstance(payload, dict):
            raise CheckFailed(label)
        self.checks[label] = True
        return payload

    async def verify_profile(
        self, client: Client, label: str, user: str, *, tool: str = "execute"
    ) -> None:
        caps = self.success(label + "_capabilities", await client.call_tool("get_capabilities", {}))
        self.require(label + "_read_only_default", caps.get("access_mode") == "read-only")
        result = self.success(
            label + "_query_completed", await client.call_tool(tool, {"sql": _VERSION_USER})
        )
        self.require(
            label + "_version_and_identity",
            result.get("rows") == [["484", user]] and bool(result.get("query_id")),
        )

    async def verify_managed(self, client: Client, label: str, user: str) -> None:
        session = self.success(label + "_open", await client.call_tool("open_session", {}))
        handle = session.get("session_id")
        self.require(
            label + "_handle",
            set(session) == {"session_id"} and isinstance(handle, str) and bool(handle),
        )
        try:
            result = self.success(
                label + "_managed_read",
                await client.call_tool(
                    "execute",
                    {
                        "sql": _VERSION_USER,
                        "session_id": handle,
                    },
                ),
            )
            self.require(
                label + "_managed_identity",
                result.get("rows") == [["484", user]]
                and result.get("completion") == "completed"
                and bool(result.get("query_id")),
            )
        finally:
            closed = self.success(
                label + "_close", await client.call_tool("close_session", {"session_id": handle})
            )
            self.require(label + "_close_acknowledged", closed == {"closed": True})

    async def require_rejection(self, state: dict[str, Any], name: str, **auth: str) -> None:
        async with self.stdio(state, tls=True, **auth) as client:
            result = await client.call_tool("execute", {"sql": self.denied_sql[name]})
            payload = result.structured_content or {}
            expected = (
                "TLS connection failed" if name == "untrusted_ca" else "Trino authentication failed"
            )
            message = payload.get("message")
            self.require(
                name + "_mcp_error",
                result.is_error
                and isinstance(message, str)
                and message.startswith(expected)
                and payload.get("query_id") is None,
            )
            self.rejections[name] = expected
            encoded = result.model_dump_json()
            self.require(
                name + "_password_not_echoed",
                state["password"] not in encoded
                and (not auth.get("TRINO_PASSWORD") or auth["TRINO_PASSWORD"] not in encoded),
            )

    async def basic(self, state: dict[str, Any], ready: dict[str, Any]) -> None:
        self.require(
            "basic_coordinator_requires_credentials",
            ready.get("no_auth_sql_status") == ready.get("wrong_password_sql_status") == 401,
        )
        auth = {
            "TRINO_AUTH_MODE": "basic",
            "TRINO_AUTH_USER": state["user"],
            "TRINO_PASSWORD": state["password"],
        }
        async with self.stdio(state, tls=True, **auth) as client:
            await self.verify_profile(client, "explicit_basic", state["user"])
            await self.verify_managed(client, "explicit_basic", state["user"])
            positive = self.success(
                "positive_audit_control_completed",
                await client.call_tool(
                    "execute",
                    {"sql": self.positive_sql},
                ),
            )
            self.require("positive_audit_control_value", positive.get("rows") == [[11]])
        async with self.stdio(state, tls=True, TRINO_PASSWORD=state["password"]) as client:
            await self.verify_profile(client, "inferred_basic", state["user"], tool="query")

        await self.require_rejection(
            state, "wrong_password", **(auth | {"TRINO_PASSWORD": "invalid-fixture-password"})
        )
        await self.require_rejection(
            state, "wrong_auth_user", **(auth | {"TRINO_AUTH_USER": "invalid_fixture_login"})
        )
        await self.require_rejection(state, "none_to_basic", TRINO_AUTH_MODE="none")
        with requests.Session() as session:
            session.trust_env = False
            try:
                session.get(
                    f"https://127.0.0.1:{state['port']}/v1/info",
                    timeout=5,
                    verify=certifi.where(),
                    allow_redirects=False,
                )
            except requests.exceptions.SSLError:
                self.checks["untrusted_ca_direct_tls_control"] = True
            else:
                raise CheckFailed("untrusted_ca_direct_tls_control")
        await self.require_rejection(
            state, "untrusted_ca", **(auth | {"TRINO_CA_BUNDLE": certifi.where()})
        )

        watched = [self.positive_sql, *self.denied_sql.values()]
        placeholders = ", ".join("?" for _ in watched)
        with closing(connection(state)) as conn, closing(conn.cursor()) as cursor:
            cursor.execute(
                f"SELECT query FROM system.runtime.queries WHERE query IN ({placeholders})", watched
            )
            self.require(
                "only_authenticated_control_reached_coordinator",
                cursor.fetchall() == [[self.positive_sql]],
            )

    async def none(self, state: dict[str, Any]) -> None:
        async with self.stdio(state, tls=False, TRINO_AUTH_MODE="none") as client:
            await self.verify_profile(client, "explicit_none", state["user"])
            await self.verify_managed(client, "explicit_none", state["user"])


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime-dir", type=Path, default=_RUNTIME)
    parser.add_argument("--docker-host", required=True, help="Local unix:// Docker socket")
    parser.add_argument("--output", type=Path, default=_OUTPUT)
    args = parser.parse_args()
    runtime = args.runtime_dir.resolve()
    try:
        validate_docker_host(args.docker_host)
        if runtime.exists():
            raise CheckFailed("refusing_existing_auth_fixture_runtime")
        runtime.mkdir(mode=0o700, parents=True)
        probe = Probe()
        try:
            with basic_fixture(runtime / "basic", args.docker_host) as (state, ready):
                asyncio.run(probe.basic(state, ready))
                basic_private = (
                    state["password"],
                    state["container"],
                    state["namespace"],
                    state["ca_bundle"],
                    state["user"],
                    ready["endpoint"],
                )
            probe.require("basic_fixture_removed", not (runtime / "basic").exists())
            with none_fixture(runtime / "none", args.docker_host) as state:
                asyncio.run(probe.none(state))
                none_private = (
                    state["container"],
                    state["user"],
                    f"http://127.0.0.1:{state['port']}",
                )
            probe.require("none_fixture_removed", not (runtime / "none").exists())
        finally:
            if not any(runtime.iterdir()):
                runtime.rmdir()
        report = {
            "tasks": ["5.2"],
            "checked_at_utc": datetime.now(UTC).isoformat(),
            "trino_version": "484",
            "driver_version": version("trino"),
            "mcp_version": version("mcp"),
            "python_version": platform.python_version(),
            "execution_boundary": "public MCP stdio default read-only, owned disposable fixtures",
            "profiles": {
                "none": "HTTP loopback, explicit none, no credentials",
                "basic": "HTTPS verified by fixture CA, explicit and legacy-inferred Basic",
            },
            "status": "verified-live",
            "checks": probe.checks,
            "rejection_categories": probe.rejections,
            "coordinator_audit": {"accepted_control_submissions": 1, "denied_query_submissions": 0},
            "not_claimed": ["live JWT", "live client certificate", "hostname-mismatch TLS probe"],
            "database_mutations": 0,
        }
        encoded = json.dumps(report, indent=2) + "\n"
        probe.require(
            "report_has_no_runtime_secrets",
            all(
                value not in encoded
                for value in (
                    *basic_private,
                    *none_private,
                )
            ),
        )
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, indent=2) + "\n")
        print(f"Authentication profiles: {len(probe.checks)}/{len(probe.checks)} checks passed")
        return 0
    except Exception as error:
        print(f"Authentication profiles failed: {failure_label(error)}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

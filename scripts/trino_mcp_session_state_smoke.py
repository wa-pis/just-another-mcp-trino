"""Live Trino 484 managed state checks over stdio on an owned disposable fixture."""

from __future__ import annotations

import argparse
import asyncio
import json
import platform
import re
import sys
import uuid
from contextlib import closing
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path
from typing import Any

from local_trino import DEFAULT_RUNTIME, check, connection, read_state
from mcp import Client
from mcp.client.stdio import StdioServerParameters
from mcp.types import CallToolResult

_ROOT = Path(__file__).resolve().parents[1]
_OUTPUT = _ROOT / "docs/evidence/managed-session-state-trino-484.json"
_CONTEXT = "SELECT current_catalog, current_schema, current_timezone(), current_path, current_user"
_PROPERTY = "query_max_execution_time"
_TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")


class CheckFailed(Exception):
    """The label is selected by the script; no server payload is printed."""


class Probe:
    def __init__(self, state: dict[str, Any]) -> None:
        self.state = state
        self.checks: dict[str, bool] = {}
        self.observed: dict[str, Any] = {}
        marker = uuid.uuid4().hex
        self.use = f"USE tpch.tiny /* mcp_session_state_{marker} */"
        self.no_handle_use = f"USE tpch.sf10 /* mcp_session_state_{marker} */"
        self.no_handle_set = f"SET SESSION {_PROPERTY} = '9s' /* mcp_session_state_{marker} */"

    def require(self, label: str, ok: bool) -> None:
        if not ok:
            raise CheckFailed(label)
        self.checks[label] = True

    def success(self, label: str, result: CallToolResult) -> dict[str, Any]:
        payload = result.structured_content
        if result.is_error or not isinstance(payload, dict):
            raise CheckFailed(label)
        self.checks[label] = True
        return payload

    async def open(self, client: Client, label: str, **context: str) -> str:
        payload = self.success(label, await client.call_tool("open_session", context))
        handle = payload.get("session_id")
        if (
            set(payload) != {"session_id"}
            or not isinstance(handle, str)
            or not _TOKEN.fullmatch(handle)
        ):
            raise CheckFailed(label + "_returned_handle")
        return handle

    @staticmethod
    async def execute(client: Client, sql: str, handle: str | None = None) -> CallToolResult:
        arguments = {"sql": sql}
        if handle is not None:
            arguments["session_id"] = handle
        return await client.call_tool("execute", arguments)

    async def completed(
        self, client: Client, label: str, sql: str, handle: str | None = None
    ) -> dict[str, Any]:
        payload = self.success(label + "_success", await self.execute(client, sql, handle))
        self.require(
            label + "_completed",
            payload.get("completion") == "completed" and bool(payload.get("query_id")),
        )
        return payload

    async def command(self, client: Client, label: str, sql: str, kind: str, handle: str) -> None:
        payload = await self.completed(client, label, sql, handle)
        self.require(
            label + "_metadata",
            payload.get("rows") == []
            and payload.get("update_type") == kind
            and payload.get("update_count") is None,
        )

    async def context(
        self,
        client: Client,
        label: str,
        expected: tuple[str, str, str, str],
        handle: str | None = None,
    ) -> None:
        payload = await self.completed(client, label, _CONTEXT, handle)
        self.require(label + "_context", payload.get("rows") == [[*expected, self.state["user"]]])

    async def session_property(self, client: Client, label: str, handle: str | None = None) -> str:
        payload = await self.completed(client, label, f"SHOW SESSION LIKE '{_PROPERTY}'", handle)
        rows = payload.get("rows", [])
        if len(rows) != 1 or len(rows[0]) < 3 or rows[0][0] != _PROPERTY:
            raise CheckFailed(label + "_property_row")
        return rows[0][1]

    def native_rejection(
        self, label: str, result: CallToolResult, error_name: str, error_code: int
    ) -> dict[str, Any]:
        payload = result.structured_content
        self.require(
            label,
            bool(
                result.is_error
                and isinstance(payload, dict)
                and payload.get("error_name") == error_name
                and payload.get("error_code") == error_code
                and payload.get("query_id")
            ),
        )
        return {"error_name": error_name, "error_code": error_code, "query_id_available": True}

    def prewire_rejection(self, label: str, result: CallToolResult) -> None:
        payload = result.structured_content
        self.require(
            label,
            bool(
                result.is_error
                and isinstance(payload, dict)
                and "session_id" in (payload.get("message") or "")
                and payload.get("query_id") is None
            ),
        )

    async def run(self) -> None:
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "just_another_mcp_trino"],
            cwd=str(_ROOT),
            env={
                "TRINO_HOST": "127.0.0.1",
                "TRINO_PORT": str(self.state["port"]),
                "TRINO_USER": self.state["user"],
                "TRINO_PASSWORD": self.state["password"],
                "TRINO_HTTP_SCHEME": "https",
                "TRINO_CA_BUNDLE": self.state["ca_bundle"],
                "TRINO_ACCESS_MODE": "full",
                "TRINO_CATALOG": "tpch",
                "TRINO_SCHEMA": "sf1",
                "TRINO_REQUEST_TIMEOUT_SECONDS": "5",
                "TRINO_QUERY_TIMEOUT_SECONDS": "20",
                "TRINO_MAX_ROWS": "10",
                "TRINO_MAX_RESULT_BYTES": "8192",
                "NO_PROXY": "127.0.0.1,localhost",
            },
        )
        memory = ("memory", "default", "UTC", "")
        configured = ("tpch", "sf1", "UTC", "")
        selected = ("tpch", "tiny", "UTC", "")
        async with Client(params, read_timeout_seconds=25, cache=None) as client:
            first = await self.open(client, "first_open", catalog="memory", schema="default")
            second = await self.open(client, "second_open", catalog="memory", schema="default")
            self.require("distinct_handles", first != second)
            await self.context(client, "before_use", memory, first)
            await self.command(client, "use", self.use, "USE", first)
            await self.context(client, "after_use", selected, first)
            await self.context(client, "use_other_handle_unchanged", memory, second)
            await self.context(client, "use_stateless_unchanged", configured)
            self.observed["use"] = {
                "before": memory[:2],
                "selected": selected[:2],
                "other_handle": memory[:2],
                "stateless": configured[:2],
            }
            self.prewire_rejection(
                "stateless_use_rejected", await self.execute(client, self.no_handle_use)
            )
            self.prewire_rejection(
                "stateless_set_rejected", await self.execute(client, self.no_handle_set)
            )

            default_property = await self.session_property(client, "property_before", first)
            await self.command(
                client, "set_session", f"SET SESSION {_PROPERTY} = '7s'", "SET SESSION", first
            )
            changed = await self.session_property(client, "property_set", first)
            self.require("property_set_retained", changed == "7s")
            self.require(
                "property_other_handle_unchanged",
                await self.session_property(client, "property_other_handle", second)
                == default_property
                != changed,
            )
            self.require(
                "property_stateless_unchanged",
                await self.session_property(client, "property_stateless") == default_property,
            )
            await self.command(
                client, "reset_session", f"RESET SESSION {_PROPERTY}", "RESET SESSION", first
            )
            reset = await self.session_property(client, "property_reset", first)
            self.require("property_reset_restored_default", reset == default_property)
            self.observed["property"] = {
                "name": _PROPERTY,
                "before": default_property,
                "set": changed,
                "reset": reset,
            }

            await self.command(
                client, "set_timezone", "SET TIME ZONE 'Europe/Paris'", "SET TIME ZONE", first
            )
            await self.context(client, "timezone_set", ("tpch", "tiny", "Europe/Paris", ""), first)
            await self.context(client, "timezone_other_handle_unchanged", memory, second)
            await self.context(client, "timezone_stateless_unchanged", configured)
            await self.command(
                client, "reset_timezone", "SET TIME ZONE LOCAL", "SET TIME ZONE", first
            )
            await self.context(client, "timezone_local_reset", selected, first)
            self.observed["timezone"] = {"set": "Europe/Paris", "reset_local": "UTC"}

            await self.command(
                client, "set_path", "SET PATH tpch.tiny, memory.default", "SET PATH", first
            )
            await self.context(
                client, "path_set", ("tpch", "tiny", "UTC", "tpch.tiny, memory.default"), first
            )
            await self.context(client, "path_other_handle_unchanged", memory, second)
            await self.context(client, "path_stateless_unchanged", configured)
            await self.command(client, "replace_path", "SET PATH memory.default", "SET PATH", first)
            current = ("tpch", "tiny", "UTC", "memory.default")
            await self.context(client, "path_replaced", current, first)
            functions = await self.completed(
                client,
                "path_schema_function_inventory",
                "SHOW FUNCTIONS FROM memory.default",
                first,
            )
            self.require("fixture_schema_has_no_udfs", functions.get("rows") == [])
            self.observed["path"] = {
                "initial": "",
                "set": "tpch.tiny, memory.default",
                "replaced": "memory.default",
                "fixture_path_schema_functions": 0,
            }

            await self.command(client, "set_role_none", "SET ROLE NONE", "SET ROLE", first)
            await self.command(client, "set_role_all", "SET ROLE ALL", "SET ROLE", first)
            roles = await self.completed(client, "current_roles", "SHOW CURRENT ROLES", first)
            self.require("fixture_no_system_role_grants", roles.get("rows") == [])
            catalog_role = self.native_rejection(
                "catalog_role_native_limitation",
                await self.execute(client, "SET ROLE ALL IN memory", first),
                "NOT_SUPPORTED",
                13,
            )
            await self.context(client, "context_after_catalog_role_limitation", current, first)
            self.observed["roles"] = {
                "system_commands_completed": ["NONE", "ALL"],
                "available_system_roles": 0,
                "catalog_role": catalog_role,
            }

            authorization = self.native_rejection(
                "authorization_native_acl_limitation",
                await self.execute(client, "SET SESSION AUTHORIZATION 'mcp_compat_actor'", first),
                "PERMISSION_DENIED",
                4,
            )
            await self.context(client, "identity_unchanged_after_denial", current, first)
            await self.context(client, "identity_other_handle_unchanged", memory, second)
            await self.context(client, "identity_stateless_unchanged", configured)
            await self.command(
                client,
                "reset_authorization",
                "RESET SESSION AUTHORIZATION",
                "RESET SESSION AUTHORIZATION",
                first,
            )
            await self.context(client, "identity_original_after_reset", current, first)
            self.observed["authorization"] = {
                "set": authorization,
                "reset_completed": True,
                "original_user_unchanged": True,
            }
            for label, handle in (("first_close", first), ("second_close", second)):
                closed = self.success(
                    label, await client.call_tool("close_session", {"session_id": handle})
                )
                self.require(label + "_confirmed", closed == {"closed": True})

    def audit(self) -> dict[str, int]:
        with closing(connection(self.state)) as conn, closing(conn.cursor()) as cursor:
            cursor.execute(
                "SELECT query FROM system.runtime.queries WHERE query IN (?, ?, ?)",
                [self.use, self.no_handle_use, self.no_handle_set],
            )
            rows = cursor.fetchall()
        self.require(
            "only_owned_managed_positive_control_reached_coordinator", rows == [[self.use]]
        )
        return {"managed_positive_controls": 1, "stateless_rejected_submissions": 0}


def failure_label(error: Exception) -> str:
    if isinstance(error, CheckFailed):
        return str(error)
    if isinstance(error, ExceptionGroup):
        return ", ".join(failure_label(child) for child in error.exceptions)
    return type(error).__name__


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime-dir", type=Path, default=DEFAULT_RUNTIME)
    parser.add_argument("--output", type=Path, default=_OUTPUT)
    args = parser.parse_args()
    try:
        state = read_state(args.runtime_dir.resolve())
        fixture = check(state)
        probe = Probe(state)
        asyncio.run(probe.run())
        audit = probe.audit()
        report = {
            "tasks": ["4.3"],
            "checked_at_utc": datetime.now(UTC).isoformat(),
            "trino_version": fixture["server_version"],
            "driver_version": version("trino"),
            "mcp_version": version("mcp"),
            "python_version": platform.python_version(),
            "environment": "disposable loopback Trino; verified HTTPS and Basic authentication",
            "execution_boundary": "public MCP stdio tools, explicit full opt-in",
            "database_mutations": 0,
            "status": "verified-live",
            "checks": probe.checks,
            "observed": probe.observed,
            "coordinator_audit": audit,
            "not_claimed": [
                "granted role changes",
                "successful impersonation",
                "persistent UDF resolution",
            ],
        }
        encoded = json.dumps(report, indent=2) + "\n"
        probe.require(
            "report_has_no_runtime_secrets",
            all(
                value not in encoded
                for value in (
                    state["password"],
                    state["namespace"],
                    state["ca_bundle"],
                    state["container"],
                    fixture["endpoint"],
                    state["user"],
                )
            ),
        )
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, indent=2) + "\n")
        print(f"Managed session state: {len(probe.checks)}/{len(probe.checks)} checks passed")
        return 0
    except Exception as error:
        print(f"Managed session state failed: {failure_label(error)}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

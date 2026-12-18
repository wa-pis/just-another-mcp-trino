"""Verify configured Trino session headers over MCP stdio on an owned Trino 484 fixture."""

from __future__ import annotations

import argparse
import asyncio
import json
import platform
import re
import sys
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path
from typing import Any

import requests
from local_trino import DEFAULT_RUNTIME, check, read_state
from mcp import Client
from mcp.client.stdio import StdioServerParameters
from mcp.types import CallToolResult
from trino_mcp_session_state_smoke import CheckFailed, failure_label

_ROOT = Path(__file__).resolve().parents[1]
_OUTPUT = _ROOT / "docs/evidence/connection-configuration-trino-484.json"
_QUERY_ID = re.compile(r"\d{8}_\d{6}_\d{5}_[a-z0-9]{5}")
_SOURCE = "mcp-config-live-probe"
_TAGS = ["fixture-config", "read-only"]
_ROLES = {"memory": "NONE"}
_TIMEOUT_PROPERTY = "query_max_execution_time"
_PROPERTIES = {_TIMEOUT_PROPERTY: "7s", "join_distribution_type": "BROADCAST"}
_SQL = "SELECT current_catalog, current_schema, current_timezone()"
_DEFAULT_CONTEXT = ["tpch", "tiny", "Asia/Tokyo"]
_OVERRIDDEN_CONTEXT = ["memory", "default", "Europe/Paris"]


class Probe:
    def __init__(self, state: dict[str, Any]) -> None:
        self.state = state
        self.checks: dict[str, bool] = {}
        self.audited_queries: dict[str, dict[str, Any]] = {}

    def require(self, label: str, ok: bool) -> None:
        if not ok:
            raise CheckFailed(label)
        self.checks[label] = True

    def stdio(self) -> Client:
        env = {
            "TRINO_HOST": "127.0.0.1",
            "TRINO_PORT": str(self.state["port"]),
            "TRINO_USER": self.state["user"],
            "TRINO_PASSWORD": self.state["password"],
            "TRINO_HTTP_SCHEME": "https",
            "TRINO_CA_BUNDLE": self.state["ca_bundle"],
            "TRINO_SOURCE": _SOURCE,
            "TRINO_CLIENT_TAGS": json.dumps(_TAGS),
            "TRINO_ROLES": json.dumps(_ROLES),
            "TRINO_SESSION_PROPERTIES": json.dumps(_PROPERTIES),
            "TRINO_CATALOG": _DEFAULT_CONTEXT[0],
            "TRINO_SCHEMA": _DEFAULT_CONTEXT[1],
            "TRINO_TIMEZONE": _DEFAULT_CONTEXT[2],
            "TRINO_REQUEST_TIMEOUT_SECONDS": "5",
            "TRINO_QUERY_TIMEOUT_SECONDS": "20",
            "TRINO_MAX_ROWS": "10",
            "TRINO_MAX_RESULT_BYTES": "8192",
            "NO_PROXY": "127.0.0.1,localhost",
        }
        params = StdioServerParameters(
            command=sys.executable, args=["-m", "just_another_mcp_trino"], cwd=str(_ROOT), env=env
        )
        return Client(params, read_timeout_seconds=25, cache=None)

    def success(self, label: str, result: CallToolResult) -> dict[str, Any]:
        if result.is_error or not isinstance(result.structured_content, dict):
            raise CheckFailed(label)
        self.checks[label] = True
        return result.structured_content

    def audit(
        self, label: str, payload: dict[str, Any], *, catalog: str, schema: str, timeout: str
    ) -> None:
        query_id = payload.get("query_id")
        if not isinstance(query_id, str) or not _QUERY_ID.fullmatch(query_id):
            raise CheckFailed(label + "_own_query_id")
        # Audit only this tool call's own query. Do not retain the QueryInfo payload or its IDs.
        with requests.Session() as client:
            client.trust_env = False
            response = client.get(
                f"https://127.0.0.1:{self.state['port']}/v1/query/{query_id}",
                auth=(self.state["user"], self.state["password"]),
                headers={"X-Trino-User": self.state["user"]},
                verify=self.state["ca_bundle"],
                timeout=5,
                allow_redirects=False,
            )
        self.require(label + "_query_details_available", response.status_code == 200)
        payload_json = response.json()
        session = payload_json.get("session", {})
        self.require(
            label + "_own_finished_query",
            payload_json.get("queryId") == query_id
            and payload_json.get("state") == "FINISHED"
            and session.get("user") == self.state["user"],
        )
        self.require(label + "_source", session.get("source") == _SOURCE)
        self.require(label + "_tags", sorted(session.get("clientTags", [])) == sorted(_TAGS))
        self.require(
            label + "_catalog_role",
            session.get("catalogRoles", {}).get("memory", {}).get("type") == "NONE",
        )
        self.require(
            label + "_details_context",
            [session.get("catalog"), session.get("schema")] == [catalog, schema],
        )
        properties = session.get("systemProperties", {})
        self.require(
            label + "_properties",
            properties.get(_TIMEOUT_PROPERTY) == timeout
            and properties.get("join_distribution_type") == "BROADCAST"
            and properties.get("query_max_run_time") == "20s",
        )
        self.audited_queries[label] = {
            "catalog": catalog,
            "schema": schema,
            "query_max_execution_time": timeout,
        }

    async def open(self, client: Client, label: str, **context: Any) -> str:
        opened = self.success(label, await client.call_tool("open_session", context))
        handle = opened.get("session_id")
        if set(opened) != {"session_id"} or not isinstance(handle, str) or not handle:
            raise CheckFailed(label + "_handle")
        return handle

    async def execute(
        self,
        client: Client,
        label: str,
        sql: str,
        handle: str | None = None,
        *,
        tool: str = "execute",
    ) -> dict[str, Any]:
        arguments = {"sql": sql}
        if handle is not None:
            arguments["session_id"] = handle
        payload = self.success(label + "_success", await client.call_tool(tool, arguments))
        self.require(
            label + "_complete",
            not payload.get("truncated")
            and (tool == "query" or payload.get("completion") == "completed"),
        )
        return payload

    async def context(
        self,
        client: Client,
        label: str,
        expected: list[str],
        handle: str | None = None,
        *,
        tool: str = "execute",
        timeout: str = "7s",
    ) -> None:
        result = await self.execute(client, label, _SQL, handle, tool=tool)
        self.require(label + "_sql_context", result.get("rows") == [expected])
        self.audit(label, result, catalog=expected[0], schema=expected[1], timeout=timeout)

    async def show_property(
        self, client: Client, label: str, expected: str, handle: str | None = None
    ) -> None:
        payload = await self.execute(
            client, label, f"SHOW SESSION LIKE '{_TIMEOUT_PROPERTY}'", handle
        )
        rows = payload.get("rows", [])
        self.require(
            label + "_sql_property", len(rows) == 1 and rows[0][:2] == [_TIMEOUT_PROPERTY, expected]
        )

    async def run(self) -> None:
        async with self.stdio() as client:
            caps = self.success("capabilities", await client.call_tool("get_capabilities", {}))
            self.require("read_only_default_preserved", caps.get("access_mode") == "read-only")
            await self.context(client, "legacy_query", _DEFAULT_CONTEXT, tool="query")
            await self.context(client, "stateless", _DEFAULT_CONTEXT)
            await self.show_property(client, "stateless_show", "7s")
            inherited = await self.open(client, "inherited_open")
            overridden = await self.open(
                client,
                "overridden_open",
                catalog=_OVERRIDDEN_CONTEXT[0],
                schema=_OVERRIDDEN_CONTEXT[1],
                timezone=_OVERRIDDEN_CONTEXT[2],
                session_properties={_TIMEOUT_PROPERTY: "11s"},
            )
            self.require("handles_are_distinct", inherited != overridden)
            await self.context(
                client, "managed_override", _OVERRIDDEN_CONTEXT, overridden, timeout="11s"
            )
            await self.show_property(client, "managed_override_show", "11s", overridden)
            tables = await self.execute(client, "managed_memory_tables", "SHOW TABLES", overridden)
            self.require("memory_role_config_accepted_on_catalog_access", tables.get("rows") == [])
            await self.context(client, "managed_inherited", _DEFAULT_CONTEXT, inherited)
            await self.show_property(client, "managed_inherited_show", "7s", inherited)
            await self.context(client, "stateless_after_override", _DEFAULT_CONTEXT)
            for label, handle in (
                ("inherited_closed", inherited),
                ("overridden_closed", overridden),
            ):
                closed = self.success(
                    label + "_success",
                    await client.call_tool("close_session", {"session_id": handle}),
                )
                self.require(label, closed == {"closed": True})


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
        report = {
            "tasks": ["5.1"],
            "checked_at_utc": datetime.now(UTC).isoformat(),
            "trino_version": fixture["server_version"],
            "driver_version": version("trino"),
            "mcp_version": version("mcp"),
            "python_version": platform.python_version(),
            "environment": "disposable loopback Trino; verified HTTPS and Basic authentication",
            "execution_boundary": "public MCP stdio default read-only; own query details audit",
            "status": "verified-live",
            "checks": probe.checks,
            "expected_and_observed_in_own_query_details": {
                "source": _SOURCE,
                "client_tags": _TAGS,
                "catalog_role": _ROLES,
                "inherited_join_distribution_type": "BROADCAST",
                "server_query_max_run_time": "20s",
                "queries": probe.audited_queries,
            },
            "default_context": _DEFAULT_CONTEXT,
            "managed_override_context": _OVERRIDDEN_CONTEXT,
            "database_mutations": 0,
            "not_claimed": [
                "role grants or elevated permissions",
                "extra credentials",
                "external auth providers",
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
        print(f"Connection configuration: {len(probe.checks)}/{len(probe.checks)} checks passed")
        return 0
    except Exception as error:
        print(f"Connection configuration failed: {failure_label(error)}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

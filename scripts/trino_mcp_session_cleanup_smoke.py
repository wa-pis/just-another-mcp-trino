"""Probe managed session rollback and cleanup on an owned Trino 484 fixture."""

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
from trino_mcp_session_state_smoke import CheckFailed, failure_label

_ROOT = Path(__file__).resolve().parents[1]
_OUTPUT = _ROOT / "docs/evidence/managed-session-cleanup-trino-484.json"
_TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")
_IDLE_TTL = 3
_WAIT_SECONDS = 12


class Probe:
    def __init__(self, state: dict[str, Any]) -> None:
        self.state = state
        self.checks: dict[str, bool] = {}
        self.observed: dict[str, Any] = {}
        self.stale_sql: list[str] = []
        self.source = f"mcp-cleanup-{uuid.uuid4().hex}"
        self.positive_sql = (
            f"SELECT count(*) AS live_cleanup_{uuid.uuid4().hex} FROM tpch.tiny.nation"
        )

    def stdio(self, *, idle_ttl: int = 120) -> Client:
        env = {
            "TRINO_HOST": "127.0.0.1",
            "TRINO_PORT": str(self.state["port"]),
            "TRINO_USER": self.state["user"],
            "TRINO_PASSWORD": self.state["password"],
            "TRINO_HTTP_SCHEME": "https",
            "TRINO_CA_BUNDLE": self.state["ca_bundle"],
            "TRINO_ACCESS_MODE": "full",
            "TRINO_SOURCE": self.source,
            "TRINO_SESSION_IDLE_TTL_SECONDS": str(idle_ttl),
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

    def require(self, label: str, ok: bool) -> None:
        if not ok:
            raise CheckFailed(label)
        self.checks[label] = True

    def direct(self, sql: str, parameters: list[Any] | None = None) -> list[list[Any]]:
        with closing(connection(self.state)) as conn, closing(conn.cursor()) as cursor:
            cursor.execute(sql, parameters)
            return cursor.fetchall()

    def transactions(self) -> set[str]:
        return {
            row[0]
            for row in self.direct(
                "SELECT transaction_id FROM system.runtime.transactions "
                "WHERE NOT auto_commit_context"
            )
        }

    def terminal_commands(self) -> list[list[Any]]:
        return self.direct(
            "SELECT upper(trim(query)), state FROM system.runtime.queries "
            "WHERE source = ? AND upper(trim(query)) IN ('COMMIT', 'ROLLBACK')",
            [self.source],
        )

    async def open(self, client: Client, label: str) -> str:
        result = await client.call_tool("open_session", {})
        payload = result.structured_content or {}
        handle = payload.get("session_id")
        if (
            result.is_error
            or set(payload) != {"session_id"}
            or not isinstance(handle, str)
            or not _TOKEN.fullmatch(handle)
        ):
            raise CheckFailed(label)
        self.checks[label] = True
        return handle

    async def close(self, client: Client, label: str, handle: str) -> None:
        result = await client.call_tool("close_session", {"session_id": handle})
        self.require(label, not result.is_error and result.structured_content == {"closed": True})

    @staticmethod
    async def execute(client: Client, handle: str, sql: str) -> CallToolResult:
        return await client.call_tool("execute", {"sql": sql, "session_id": handle})

    async def start(self, client: Client, label: str, handle: str, prior: set[str]) -> str:
        result = await self.execute(client, handle, "START TRANSACTION READ ONLY")
        payload = result.structured_content or {}
        self.require(
            label,
            bool(
                not result.is_error
                and payload.get("completion") == "completed"
                and payload.get("update_type") == "START TRANSACTION"
                and payload.get("query_id")
                and payload.get("rows") == []
                and payload.get("columns") == []
            ),
        )
        active = self.transactions()
        created = active - prior
        self.require(label + "_coordinator_added_one_id", prior <= active and len(created) == 1)
        return next(iter(created))

    async def read(
        self,
        client: Client,
        label: str,
        handle: str,
        *,
        sql: str = "SELECT count(*) FROM tpch.tiny.nation",
    ) -> None:
        result = await self.execute(client, handle, sql)
        payload = result.structured_content or {}
        self.require(
            label,
            bool(
                not result.is_error
                and payload.get("completion") == "completed"
                and payload.get("rows") == [[25]]
            ),
        )

    async def stale(self, client: Client, label: str, handle: str) -> None:
        sql = f"SELECT 1 AS stale_cleanup_{uuid.uuid4().hex}"
        self.stale_sql.append(sql)
        result = await self.execute(client, handle, sql)
        payload = result.structured_content or {}
        self.require(
            label,
            bool(
                result.is_error
                and payload.get("message")
                and payload.get("query_id") is None
                and payload.get("error_code") is None
            ),
        )

    async def observe_cleanup(self, label: str, remaining: set[str], rollback_count: int) -> None:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + _WAIT_SECONDS
        active: set[str] = set()
        commands: list[list[Any]] = []
        while loop.time() < deadline:
            active = await asyncio.to_thread(self.transactions)
            commands = await asyncio.to_thread(self.terminal_commands)
            if active == remaining and commands == [["ROLLBACK", "FINISHED"]] * rollback_count:
                break
            await asyncio.sleep(0.2)
        self.require(label + "_exact_remaining_transactions", active == remaining)
        self.require(
            label + "_rollback_finished_and_no_commit",
            commands == [["ROLLBACK", "FINISHED"]] * rollback_count,
        )
        self.observed[label] = {
            "active_transactions": len(active),
            "rollbacks_finished": rollback_count,
            "commits_submitted": 0,
        }

    async def explicit_close(self) -> None:
        async with self.stdio() as client:
            sibling = await self.open(client, "explicit_sibling_opened")
            sibling_id = await self.start(client, "explicit_sibling_started", sibling, set())
            target = await self.open(client, "explicit_target_opened")
            target_id = await self.start(client, "explicit_target_started", target, {sibling_id})
            self.require("explicit_two_ids_distinct", target_id != sibling_id)
            await self.read(client, "explicit_target_read_succeeds", target)
            await self.close(client, "explicit_close_confirmed", target)
            await self.observe_cleanup("explicit_close", {sibling_id}, 1)
            await self.stale(client, "explicit_closed_handle_rejected", target)
            await self.read(client, "explicit_sibling_unaffected", sibling, sql=self.positive_sql)
            await self.close(client, "explicit_sibling_closed", sibling)
            await self.observe_cleanup("explicit_sibling_cleanup", set(), 2)

    async def idle_expiry(self) -> None:
        async with self.stdio(idle_ttl=_IDLE_TTL) as client:
            caps = await client.call_tool("get_capabilities", {})
            self.require(
                "idle_ttl_configured",
                not caps.is_error
                and (caps.structured_content or {}).get("session_idle_ttl_seconds") == _IDLE_TTL,
            )
            target = await self.open(client, "idle_target_opened")
            await self.start(client, "idle_target_started", target, set())
            # No MCP requests to this subprocess until its reaper rolls back.
            await self.observe_cleanup("idle_expiry_without_next_mcp_call", set(), 3)
            await self.stale(client, "idle_expired_handle_rejected", target)
            result = await client.call_tool("close_session", {"session_id": target})
            self.require(
                "already_expired_close_rejected",
                result.is_error and (result.structured_content or {}).get("query_id") is None,
            )
            replacement = await self.open(client, "idle_other_handle_opened")
            self.require("expired_id_not_reused", replacement != target)
            await self.read(client, "idle_other_handle_reads", replacement)
            await self.close(client, "idle_other_handle_closed", replacement)
            await self.observe_cleanup("no_transaction_close_no_rollback", set(), 3)

    async def disconnect(self) -> None:
        async with self.stdio() as other:
            sibling = await self.open(other, "disconnect_sibling_opened")
            sibling_id = await self.start(other, "disconnect_sibling_started", sibling, set())
            async with self.stdio() as client:
                target = await self.open(client, "disconnect_target_opened")
                await self.start(client, "disconnect_target_started", target, {sibling_id})
                await self.read(client, "disconnect_target_read_succeeds", target)
                # Leaving actual stdio with a live handle. No close_session or SQL ROLLBACK.
            await self.observe_cleanup("stdio_eof", {sibling_id}, 4)
            await self.read(other, "disconnect_sibling_unaffected", sibling)
            await self.close(other, "disconnect_sibling_closed", sibling)
            await self.observe_cleanup("disconnect_sibling_cleanup", set(), 5)

    async def run(self) -> None:
        self.require(
            "clean_fixture_before_probe", not self.transactions() and not self.terminal_commands()
        )
        await self.explicit_close()
        await self.idle_expiry()
        await self.disconnect()
        watched = [self.positive_sql, *self.stale_sql]
        placeholders = ", ".join("?" for _ in watched)
        rows = self.direct(
            f"SELECT query FROM system.runtime.queries WHERE query IN ({placeholders})", watched
        )
        self.require("only_live_handle_control_reached_coordinator", rows == [[self.positive_sql]])
        self.observed["stale_handle_sql_audit"] = {
            "valid_handle_submissions": 1,
            "stale_handle_submissions": 0,
        }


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
            "tasks": ["4.6"],
            "checked_at_utc": datetime.now(UTC).isoformat(),
            "trino_version": fixture["server_version"],
            "driver_version": version("trino"),
            "mcp_version": version("mcp"),
            "python_version": platform.python_version(),
            "environment": "disposable loopback Trino; verified HTTPS and Basic authentication",
            "execution_boundary": "public MCP stdio, explicit full opt-in",
            "status": "verified-live",
            "checks": probe.checks,
            "coordinator_audit_by_stage": probe.observed,
            "idle_ttl_seconds": _IDLE_TTL,
            "database_mutations": 0,
            "not_claimed": ["rollback of stored data", "network failure during cleanup"],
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
        print(f"Managed session cleanup: {len(probe.checks)}/{len(probe.checks)} checks passed")
        return 0
    except Exception as error:
        print(f"Managed session cleanup failed: {failure_label(error)}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

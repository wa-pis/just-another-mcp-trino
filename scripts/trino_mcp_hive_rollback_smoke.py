"""Verify Hive write rollback through MCP on an owned disposable Trino 484 fixture."""

from __future__ import annotations

import argparse
import asyncio
import json
import platform
import secrets
import sys
from contextlib import closing
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path
from typing import Any

from local_trino import check, connection
from mcp import Client
from mcp.client.stdio import StdioServerParameters
from mcp.types import CallToolResult
from trino_mcp_ambiguous_write_smoke import own_state
from trino_mcp_session_state_smoke import CheckFailed, failure_label


class Probe:
    def __init__(self, state: dict[str, Any]) -> None:
        self.state = state
        tag = secrets.token_hex(8)
        self.schema = f"{state['namespace']}_{tag}"
        self.table = f"hive.{self.schema}.events"
        self.source = f"mcp-hive-rollback-{tag}"
        self.checks: dict[str, bool] = {}

    def require(self, label: str, ok: bool) -> None:
        if not ok:
            raise CheckFailed(label)
        self.checks[label] = True

    def direct(self, sql: str, parameters: list[Any] | None = None) -> list[list[Any]]:
        with closing(connection(self.state)) as conn, closing(conn.cursor()) as cursor:
            cursor.execute(sql, parameters)
            return cursor.fetchall()

    def rows(self) -> list[list[Any]]:
        return self.direct(f"SELECT id FROM {self.table} ORDER BY id")

    def txn_count(self) -> int:
        return self.direct(
            "SELECT count(*) FROM system.runtime.transactions WHERE NOT auto_commit_context"
        )[0][0]

    def schema_absent(self) -> bool:
        return not self.direct(
            "SELECT schema_name FROM hive.information_schema.schemata WHERE schema_name = ?",
            [self.schema],
        )

    def stdio(self) -> Client:
        state = self.state
        return Client(
            StdioServerParameters(
                command=sys.executable,
                args=["-m", "just_another_mcp_trino"],
                cwd=state["runtime"],
                env={
                    "TRINO_HOST": "127.0.0.1",
                    "TRINO_PORT": str(state["port"]),
                    "TRINO_USER": state["user"],
                    "TRINO_PASSWORD": state["password"],
                    "TRINO_HTTP_SCHEME": "https",
                    "TRINO_CA_BUNDLE": state["ca_bundle"],
                    "TRINO_ACCESS_MODE": "full",
                    "TRINO_SOURCE": self.source,
                    "TRINO_REQUEST_TIMEOUT_SECONDS": "5",
                    "TRINO_QUERY_TIMEOUT_SECONDS": "20",
                    "NO_PROXY": "127.0.0.1,localhost",
                },
            ),
            read_timeout_seconds=25,
            cache=None,
        )

    @staticmethod
    async def execute(client: Client, handle: str, sql: str) -> CallToolResult:
        return await client.call_tool("execute", {"sql": sql, "session_id": handle})

    async def complete(
        self, client: Client, handle: str, label: str, sql: str, update: str, count: int | None
    ) -> None:
        response = await self.execute(client, handle, sql)
        data = response.structured_content or {}
        self.require(
            label,
            not response.is_error
            and data.get("completion") == "completed"
            and bool(data.get("query_id"))
            and data.get("update_type") == update
            and data.get("update_count") == count,
        )

    async def scenario(
        self, client: Client, action: str, value: int, expected_before: list[list[int]]
    ) -> None:
        opened = await client.call_tool("open_session", {})
        handle = (opened.structured_content or {}).get("session_id")
        if opened.is_error or not isinstance(handle, str):
            raise CheckFailed(f"{action}_managed_handle")
        await self.complete(
            client, handle, f"{action}_start", "START TRANSACTION", "START TRANSACTION", None
        )
        self.require(f"{action}_one_explicit_transaction", self.txn_count() == 1)
        await self.complete(
            client,
            handle,
            f"{action}_insert_affected_one_row",
            f"INSERT INTO {self.table} VALUES ({value})",
            "INSERT",
            1,
        )
        self.require(f"{action}_row_invisible_before", self.rows() == expected_before)
        if action != "close_session":
            sql = action.upper()
            await self.complete(client, handle, f"{action}_terminal_confirmed", sql, sql, None)
            with_handle = await self.execute(client, handle, "SELECT 1")
            self.require(f"{action}_handle_remains_usable", not with_handle.is_error)
        closed = await client.call_tool("close_session", {"session_id": handle})
        self.require(
            f"{action}_closed",
            not closed.is_error and closed.structured_content == {"closed": True},
        )
        stale = await self.execute(client, handle, "SELECT 99")
        self.require(
            f"{action}_stale_handle_rejected",
            stale.is_error and (stale.structured_content or {}).get("query_id") is None,
        )
        expected_after = [[value]] if action == "commit" else expected_before
        self.require(f"{action}_independent_rows_after", self.rows() == expected_after)
        self.require(f"{action}_transaction_cleared", self.txn_count() == 0)

    async def run(self) -> None:
        async with self.stdio() as client:
            await self.scenario(client, "commit", 1, [])
            await self.scenario(client, "rollback", 2, [[1]])
            await self.scenario(client, "close_session", 3, [[1]])
        self.require(
            "only_owned_terminal_submissions",
            self.direct(
                "SELECT query, state FROM system.runtime.queries WHERE source = ? "
                "AND query IN ('COMMIT', 'ROLLBACK') ORDER BY query",
                [self.source],
            )
            == [["COMMIT", "FINISHED"], ["ROLLBACK", "FINISHED"], ["ROLLBACK", "FINISHED"]],
        )

    def verify(self) -> None:
        self.require("clean_start", self.schema_absent() and self.txn_count() == 0)
        self.direct(f"CREATE SCHEMA hive.{self.schema}")
        try:
            self.direct(f"CREATE TABLE {self.table} (id bigint)")
            self.require("empty_owned_table", not self.rows())
            asyncio.run(self.run())
        finally:
            self.direct(f"DROP TABLE IF EXISTS {self.table}")
            self.direct(f"DROP SCHEMA hive.{self.schema}")
            self.require("owned_schema_removed", self.schema_absent())


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime-dir", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    arguments = parser.parse_args()
    try:
        state = own_state(arguments.runtime_dir.resolve())
        fixture = check(state)
        probe = Probe(state)
        probe.require("owned_hive_available", "hive" in fixture["catalogs"])
        probe.verify()
        report = {
            "task": "7.1",
            "checked_at_utc": datetime.now(UTC).isoformat(),
            "status": "verified-live",
            "trino_version": fixture["server_version"],
            "driver_version": version("trino"),
            "mcp_version": version("mcp"),
            "python_version": platform.python_version(),
            "fixture": "disposable Hive file metastore on tmpfs, loopback HTTPS Basic",
            "execution_boundary": "public MCP stdio with a separate direct driver observer",
            "checks": probe.checks,
            "commits_finished": 1,
            "rollbacks_finished": 2,
            "independent_visible_row_counts": {
                "after_commit": 1,
                "after_rollback": 1,
                "after_close_session": 1,
            },
        }
        arguments.output.parent.mkdir(parents=True, exist_ok=True)
        arguments.output.write_text(json.dumps(report, indent=2) + "\n")
        print(f"Hive rollback: {len(probe.checks)}/{len(probe.checks)} checks passed")
        return 0
    except Exception as error:
        print(f"Hive rollback failed: {failure_label(error)}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

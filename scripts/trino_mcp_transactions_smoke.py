"""Probe managed transactions over MCP stdio on an owned Trino 484 fixture."""

from __future__ import annotations

import argparse
import asyncio
import json
import platform
import re
import sys
import uuid
from contextlib import closing, suppress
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
_OUTPUT = _ROOT / "docs/evidence/managed-transactions-trino-484.json"
_TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")


class Probe:
    def __init__(self, state: dict[str, Any]) -> None:
        self.state = state
        marker = uuid.uuid4().hex
        self.schema = f"mcp_txn_{marker}"
        self.table = f"memory.{self.schema}.seed"
        self.owns_schema = False
        self.checks: dict[str, bool] = {}
        self.native_errors: dict[str, dict[str, Any]] = {}
        self.live_transactions: dict[str, int] = {}
        self.handles: set[str] = set()
        self.active: set[str] = set()
        self.rollback_attempted: set[str] = set()
        self.first_start = f"START TRANSACTION READ ONLY /* managed_{marker} */"
        self.memory_insert = f"INSERT INTO {self.table} VALUES (2)"
        self.controls = {
            key: {
                sql: f"{sql} /* {key}_{marker} */"
                for sql in ("START TRANSACTION", "COMMIT", "ROLLBACK")
            }
            for key in ("stateless", "read_only")
        }

    def stdio(self, *, full: bool) -> Client:
        env = {
            "TRINO_HOST": "127.0.0.1",
            "TRINO_PORT": str(self.state["port"]),
            "TRINO_USER": self.state["user"],
            "TRINO_PASSWORD": self.state["password"],
            "TRINO_HTTP_SCHEME": "https",
            "TRINO_CA_BUNDLE": self.state["ca_bundle"],
            "TRINO_REQUEST_TIMEOUT_SECONDS": "5",
            "TRINO_QUERY_TIMEOUT_SECONDS": "20",
            "TRINO_MAX_ROWS": "10",
            "TRINO_MAX_RESULT_BYTES": "8192",
            "NO_PROXY": "127.0.0.1,localhost",
        }
        if full:
            env["TRINO_ACCESS_MODE"] = "full"
        parameters = StdioServerParameters(
            command=sys.executable, args=["-m", "just_another_mcp_trino"], cwd=str(_ROOT), env=env
        )
        return Client(parameters, read_timeout_seconds=25, cache=None)

    def require(self, label: str, ok: bool) -> None:
        if not ok:
            raise CheckFailed(label)
        self.checks[label] = True

    def direct(self, sql: str, parameters: list[Any] | None = None) -> list[list[Any]]:
        with closing(connection(self.state)) as conn, closing(conn.cursor()) as cursor:
            cursor.execute(sql, parameters)
            return cursor.fetchall()

    def schema_absent(self) -> bool:
        return not self.direct(
            "SELECT schema_name FROM memory.information_schema.schemata WHERE schema_name = ?",
            [self.schema],
        )

    def seed_memory(self) -> None:
        self.require("fresh_memory_schema", self.schema_absent())
        # Ownership is established before submission so an unconfirmed CREATE can be cleaned.
        self.owns_schema = True
        self.direct(f"CREATE SCHEMA memory.{self.schema}")
        self.direct(f"CREATE TABLE {self.table} (id bigint)")
        self.direct(f"INSERT INTO {self.table} VALUES (1)")
        self.require("memory_seed_inserted", self.seed_rows() == [[1]])

    def seed_rows(self) -> list[list[Any]]:
        return self.direct(f"SELECT id FROM {self.table} ORDER BY id")

    def drop_schema(self) -> None:
        if not self.owns_schema:
            return
        self.direct(f"DROP TABLE IF EXISTS {self.table}")
        self.direct(f"DROP SCHEMA IF EXISTS memory.{self.schema}")
        self.require("owned_schema_absence_verified", self.schema_absent())

    def transaction_snapshot(self, label: str, size: int) -> dict[str, tuple[bool, set[str]]]:
        rows = self.direct(
            "SELECT transaction_id, read_only, catalogs FROM system.runtime.transactions "
            "WHERE NOT auto_commit_context"
        )
        self.require(label, len(rows) == size and len({row[0] for row in rows}) == size)
        self.live_transactions[label] = len(rows)
        return {
            transaction_id: (read_only, set(catalogs))
            for transaction_id, read_only, catalogs in rows
        }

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
        self.handles.add(handle)
        self.checks[label] = True
        return handle

    async def close(self, client: Client, label: str, handle: str) -> None:
        result = await client.call_tool("close_session", {"session_id": handle})
        self.require(label, not result.is_error and result.structured_content == {"closed": True})
        self.handles.remove(handle)

    @staticmethod
    async def execute(client: Client, sql: str, handle: str | None = None) -> CallToolResult:
        arguments = {"sql": sql}
        if handle is not None:
            arguments["session_id"] = handle
        return await client.call_tool("execute", arguments)

    async def completed(
        self,
        client: Client,
        label: str,
        sql: str,
        rows: list[list[Any]],
        handle: str | None = None,
        *,
        update: str | None = None,
    ) -> None:
        result = await self.execute(client, sql, handle)
        payload = result.structured_content or {}
        self.require(
            label,
            bool(
                not result.is_error
                and payload.get("rows") == rows
                and payload.get("row_count") == len(rows)
                and payload.get("completion") == "completed"
                and payload.get("query_id")
                and payload.get("update_type") == update
                and payload.get("update_count") is None
                and not payload.get("truncated")
                and (update is None or payload.get("columns") == [])
            ),
        )

    def native_error(self, label: str, result: CallToolResult, name: str, code: int) -> None:
        payload = result.structured_content or {}
        self.require(
            label,
            bool(
                result.is_error
                and payload.get("error_name") == name
                and payload.get("error_code") == code
                and payload.get("query_id")
            ),
        )
        self.native_errors[label] = {
            "error_name": name,
            "error_code": code,
            "query_id_available": True,
        }

    def local_error(self, label: str, result: CallToolResult) -> None:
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

    async def begin(self, client: Client, label: str, sql: str, handle: str) -> None:
        # A submitted START with an unconfirmed answer still warrants cleanup.
        self.active.add(handle)
        self.rollback_attempted.discard(handle)
        await self.completed(client, label, sql, [], handle, update="START TRANSACTION")

    async def finish(self, client: Client, label: str, sql: str, handle: str) -> None:
        if sql == "ROLLBACK":
            self.rollback_attempted.add(handle)
        await self.completed(client, label, sql, [], handle, update=sql)
        self.active.remove(handle)

    async def cleanup_failed_run(self, client: Client) -> None:
        # These are best-effort requests. A lost response is not a confirmed rollback.
        for handle in self.active - self.rollback_attempted:
            with suppress(Exception):
                await self.execute(client, "ROLLBACK", handle)
        for handle in self.handles:
            with suppress(Exception):
                await client.call_tool("close_session", {"session_id": handle})

    async def read_only_cycles(self, client: Client, first: str, second: str) -> None:
        self.transaction_snapshot("initial_no_explicit_transaction", 0)
        await self.begin(client, "first_start_read_only", self.first_start, first)
        await self.completed(
            client, "first_reads_tpch", "SELECT count(*) FROM tpch.tiny.nation", [[25]], first
        )
        one = self.transaction_snapshot("first_transaction_live", 1)
        first_id, (read_only, catalogs) = next(iter(one.items()))
        self.require(
            "first_transaction_read_only_and_touched_tpch", read_only and "tpch" in catalogs
        )
        self.native_error(
            "other_handle_has_no_transaction",
            await self.execute(client, "ROLLBACK", second),
            "NOT_IN_TRANSACTION",
            21,
        )
        await self.completed(client, "stateless_while_first_transaction_open", "SELECT 7", [[7]])
        await self.begin(client, "second_start_read_only", "START TRANSACTION READ ONLY", second)
        await self.completed(
            client, "second_reads_memory", f"SELECT id FROM {self.table}", [[1]], second
        )
        both = self.transaction_snapshot("both_transactions_live", 2)
        self.require("first_id_unchanged", first_id in both)
        second_id = next(transaction_id for transaction_id in both if transaction_id != first_id)
        self.require(
            "independent_transactions_read_different_catalogs",
            all(
                (
                    both[first_id][0],
                    "tpch" in both[first_id][1],
                    "memory" not in both[first_id][1],
                    both[second_id][0],
                    "memory" in both[second_id][1],
                    "tpch" not in both[second_id][1],
                )
            ),
        )
        await self.finish(client, "first_commit", "COMMIT", first)
        one = self.transaction_snapshot("only_second_transaction_remains", 1)
        self.require("commit_removed_first_id_only", set(one) == {second_id})
        self.native_error(
            "first_commit_cleared_handle",
            await self.execute(client, "COMMIT", first),
            "NOT_IN_TRANSACTION",
            21,
        )
        await self.completed(
            client,
            "second_still_reads_after_first_commit",
            f"SELECT id FROM {self.table}",
            [[1]],
            second,
        )
        await self.finish(client, "second_rollback", "ROLLBACK", second)
        self.transaction_snapshot("rollback_removed_final_id", 0)
        self.native_error(
            "second_rollback_cleared_handle",
            await self.execute(client, "ROLLBACK", second),
            "NOT_IN_TRANSACTION",
            21,
        )

    async def aborted_cycle(self, client: Client, first: str, second: str) -> None:
        await self.begin(client, "start_for_aborted_query", "START TRANSACTION READ ONLY", first)
        self.native_error(
            "coordinator_query_failure",
            await self.execute(client, "SELECT 1 / 0", first),
            "DIVISION_BY_ZERO",
            8,
        )
        self.native_error(
            "same_transaction_retained_as_aborted",
            await self.execute(client, "SELECT 55", first),
            "TRANSACTION_ALREADY_ABORTED",
            22,
        )
        await self.completed(
            client, "other_handle_unaffected_by_aborted_txn", "SELECT 56", [[56]], second
        )
        await self.completed(client, "stateless_unaffected_by_aborted_txn", "SELECT 57", [[57]])
        await self.finish(client, "rollback_aborted_transaction", "ROLLBACK", first)
        await self.completed(
            client, "same_handle_recovered_after_rollback", "SELECT 55", [[55]], first
        )
        self.transaction_snapshot("aborted_transaction_removed", 0)

    async def memory_write_cycle(self, client: Client, first: str) -> None:
        await self.begin(client, "start_read_write_for_memory", "START TRANSACTION", first)
        explicit = self.transaction_snapshot("memory_read_write_transaction_live", 1)
        self.require("memory_transaction_not_read_only", not next(iter(explicit.values()))[0])
        self.native_error(
            "memory_connector_rejected_transactional_insert",
            await self.execute(client, self.memory_insert, first),
            "AUTOCOMMIT_WRITE_CONFLICT",
            25,
        )
        await self.finish(client, "rollback_after_memory_write_refusal", "ROLLBACK", first)
        self.transaction_snapshot("memory_transaction_removed", 0)
        self.require("seed_rows_unchanged_after_rejected_write", self.seed_rows() == [[1]])

    async def run(self) -> None:
        async with self.stdio(full=True) as client:
            try:
                first = await self.open(client, "first_handle_opened")
                second = await self.open(client, "second_handle_opened")
                self.require("handles_are_distinct", first != second)
                for sql, control in self.controls["stateless"].items():
                    self.local_error(
                        f"stateless_{sql.lower().replace(' ', '_')}_blocked",
                        await self.execute(client, control),
                    )
                await self.read_only_cycles(client, first, second)
                await self.aborted_cycle(client, first, second)
                await self.memory_write_cycle(client, first)
                await self.close(client, "first_handle_closed", first)
                await self.close(client, "second_handle_closed", second)
            except BaseException:
                await self.cleanup_failed_run(client)
                raise
        async with self.stdio(full=False) as client:
            try:
                handle = await self.open(client, "read_only_handle_opened")
                for sql, control in self.controls["read_only"].items():
                    self.local_error(
                        f"read_only_{sql.lower().replace(' ', '_')}_blocked",
                        await self.execute(client, control, handle),
                    )
                await self.completed(
                    client, "read_only_managed_select_works", "SELECT 8", [[8]], handle
                )
                await self.close(client, "read_only_handle_closed", handle)
            except BaseException:
                await self.cleanup_failed_run(client)
                raise
        self.transaction_snapshot("all_handles_closed_no_explicit_transactions", 0)

    def audit(self) -> dict[str, int]:
        watched = [self.first_start, self.memory_insert]
        watched.extend(sql for controls in self.controls.values() for sql in controls.values())
        placeholders = ", ".join("?" for _ in watched)
        rows = self.direct(
            f"SELECT query FROM system.runtime.queries WHERE query IN ({placeholders})", watched
        )
        self.require(
            "only_two_positive_control_submissions",
            sorted(rows) == sorted([[self.first_start], [self.memory_insert]]),
        )
        return {
            "managed_start_submissions": 1,
            "rejected_memory_insert_submissions": 1,
            "denied_stateless_or_read_only_control_submissions": 0,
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
        try:
            probe.seed_memory()
            asyncio.run(probe.run())
            audit = probe.audit()
        finally:
            probe.drop_schema()
        report = {
            "tasks": ["4.5"],
            "checked_at_utc": datetime.now(UTC).isoformat(),
            "trino_version": fixture["server_version"],
            "driver_version": version("trino"),
            "mcp_version": version("mcp"),
            "python_version": platform.python_version(),
            "environment": "disposable loopback Trino; verified HTTPS and Basic authentication",
            "execution_boundary": "public MCP stdio, explicit full opt-in and default read-only",
            "status": "verified-live",
            "checks": probe.checks,
            "open_explicit_transactions_by_stage": probe.live_transactions,
            "native_errors": probe.native_errors,
            "coordinator_audit": audit,
            "memory_write": {
                "seed_rows": 1,
                "rows_after_rejected_insert_and_rollback": 1,
                "successful_transactional_mutation_verified": False,
                "owned_schema_removed": True,
            },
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
                    probe.schema,
                )
            ),
        )
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, indent=2) + "\n")
        print(f"Managed transactions: {len(probe.checks)}/{len(probe.checks)} checks passed")
        return 0
    except Exception as error:
        print(f"Managed transactions failed: {failure_label(error)}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

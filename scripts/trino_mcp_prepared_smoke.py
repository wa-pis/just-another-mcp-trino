"""Prove managed prepared statements over MCP stdio on an owned Trino 484 fixture."""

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
_OUTPUT = _ROOT / "docs/evidence/managed-prepared-trino-484.json"
_NAME = '"mcp prep +雪=,#"'
_SELECT_A = "SELECT CAST(? AS BIGINT) AS fixture_id, CAST(? AS VARCHAR) AS fixture_text"
_SELECT_B = "SELECT upper(CAST(? AS VARCHAR)) AS other_text"
_ALT = "still_prepared"
_TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")


class Probe:
    def __init__(self, state: dict[str, Any]) -> None:
        self.state = state
        self.checks: dict[str, bool] = {}
        self.native_errors: dict[str, dict[str, Any]] = {}
        marker = uuid.uuid4().hex
        self.prepare_a = f"PREPARE {_NAME} FROM {_SELECT_A} /* mcp_prepare_{marker} */"
        self.stateless_controls = self._commands(f"stateless_{marker}")
        self.read_only_controls = self._commands(f"readonly_{marker}")

    @staticmethod
    def _commands(name: str) -> dict[str, str]:
        return {
            "prepare": f"PREPARE {name} FROM SELECT 1",
            "execute": f"EXECUTE {name}",
            "describe_input": f"DESCRIBE INPUT {name}",
            "describe_output": f"DESCRIBE OUTPUT {name}",
            "deallocate": f"DEALLOCATE PREPARE {name}",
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
        params = StdioServerParameters(
            command=sys.executable, args=["-m", "just_another_mcp_trino"], cwd=str(_ROOT), env=env
        )
        return Client(params, read_timeout_seconds=25, cache=None)

    def require(self, label: str, ok: bool) -> None:
        if not ok:
            raise CheckFailed(label)
        self.checks[label] = True

    async def open(self, client: Client, label: str) -> str:
        result = await client.call_tool("open_session", {})
        payload = result.structured_content or {}
        handle = payload.get("session_id")
        self.require(
            label,
            bool(
                not result.is_error
                and set(payload) == {"session_id"}
                and isinstance(handle, str)
                and _TOKEN.fullmatch(handle)
            ),
        )
        return handle

    async def close(self, client: Client, label: str, handle: str) -> None:
        result = await client.call_tool("close_session", {"session_id": handle})
        self.require(label, not result.is_error and result.structured_content == {"closed": True})

    @staticmethod
    async def execute(
        client: Client, sql: str, handle: str | None = None, parameters: list[Any] | None = None
    ) -> CallToolResult:
        arguments: dict[str, Any] = {"sql": sql}
        if handle is not None:
            arguments["session_id"] = handle
        if parameters is not None:
            arguments["parameters"] = parameters
        return await client.call_tool("execute", arguments)

    async def completed(
        self,
        client: Client,
        label: str,
        sql: str,
        expected_rows: list[list[Any]],
        handle: str | None = None,
        *,
        parameters: list[Any] | None = None,
        update: str | None = None,
        columns: list[dict[str, str]] | None = None,
    ) -> None:
        result = await self.execute(client, sql, handle, parameters)
        payload = result.structured_content or {}
        self.require(
            label,
            bool(
                not result.is_error
                and payload.get("rows") == expected_rows
                and payload.get("row_count") == len(expected_rows)
                and payload.get("completion") == "completed"
                and payload.get("query_id")
                and payload.get("update_type") == update
                and payload.get("update_count") is None
                and not payload.get("truncated")
                and (columns is None or columns == payload.get("columns"))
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

    async def full(self) -> None:
        names_a = [
            {"name": "fixture_id", "type": "bigint"},
            {"name": "fixture_text", "type": "varchar"},
        ]
        names_b = [{"name": "other_text", "type": "varchar"}]
        metadata_a = [
            ["fixture_id", "", "", "", "bigint", 8, True],
            ["fixture_text", "", "", "", "varchar", 0, True],
        ]
        metadata_b = [["other_text", "", "", "", "varchar", 0, True]]
        async with self.stdio(full=True) as client:
            first = await self.open(client, "first_opened")
            second = await self.open(client, "second_opened")
            self.require("handles_are_distinct", first != second)
            for label, sql in self.stateless_controls.items():
                self.local_error(f"stateless_{label}_blocked", await self.execute(client, sql))
            await self.completed(
                client,
                "stateless_execute_immediate_works",
                "EXECUTE IMMEDIATE 'SELECT 9 AS immediate_result'",
                [[9]],
            )

            await self.completed(
                client, "prepare_quoted_unicode_name", self.prepare_a, [], first, update="PREPARE"
            )
            self.native_error(
                "name_absent_from_other_handle",
                await self.execute(client, f"EXECUTE {_NAME} USING 41, NULL", second),
                "NOT_FOUND",
                5,
            )
            await self.completed(
                client,
                "same_name_other_handle_prepared",
                f"PREPARE {_NAME} FROM {_SELECT_B}",
                [],
                second,
                update="PREPARE",
            )
            await self.completed(
                client,
                "second_name_on_first_handle_prepared",
                f"PREPARE {_ALT} FROM SELECT 99 AS second_statement",
                [],
                first,
                update="PREPARE",
            )
            await self.completed(
                client,
                "describe_input_first",
                f"DESCRIBE INPUT {_NAME}",
                [[0, "unknown"], [1, "unknown"]],
                first,
            )
            await self.completed(
                client, "describe_output_first", f"DESCRIBE OUTPUT {_NAME}", metadata_a, first
            )
            await self.completed(
                client, "describe_input_other", f"DESCRIBE INPUT {_NAME}", [[0, "unknown"]], second
            )
            await self.completed(
                client, "describe_output_other", f"DESCRIBE OUTPUT {_NAME}", metadata_b, second
            )
            await self.completed(
                client,
                "native_using_preserves_quotes",
                f"EXECUTE {_NAME} USING 41, 'O''Reilly'",
                [[41, "O'Reilly"]],
                first,
                columns=names_a,
            )
            await self.completed(
                client,
                "execute_same_name_uses_other_sql",
                f"EXECUTE {_NAME} USING 'été'",
                [["ÉTÉ"]],
                second,
                columns=names_b,
            )
            text = "O'Reilly + 雪; DEALLOCATE PREPARE sample --"
            await self.completed(
                client,
                "ordinary_driver_binding_preserves_data",
                "SELECT CAST(? AS VARCHAR) AS payload",
                [[text]],
                first,
                parameters=[text],
            )
            nested = await self.execute(
                client, f"EXECUTE {_NAME} USING ?, ?", first, [51, "nested"]
            )
            self.native_error(
                "nested_driver_binding_native_limitation", nested, "INVALID_PARAMETER_USAGE", 80
            )
            await self.completed(
                client,
                "repeat_native_using_after_binding_preserves_null",
                f"EXECUTE {_NAME} USING 42, NULL",
                [[42, None]],
                first,
                columns=names_a,
            )

            await self.completed(
                client,
                "deallocate_first",
                f"DEALLOCATE PREPARE {_NAME}",
                [],
                first,
                update="DEALLOCATE",
            )
            for label, sql in self._commands(_NAME).items():
                if label != "prepare":
                    if label == "execute":
                        sql += " USING 41, NULL"
                    self.native_error(
                        f"after_deallocate_{label}",
                        await self.execute(client, sql, first),
                        "NOT_FOUND",
                        5,
                    )
            await self.completed(
                client, "other_name_on_first_handle_retained", f"EXECUTE {_ALT}", [[99]], first
            )
            await self.completed(
                client,
                "same_name_on_second_handle_retained",
                f"EXECUTE {_NAME} USING 'déjà vu'",
                [["DÉJÀ VU"]],
                second,
                columns=names_b,
            )
            await self.completed(
                client,
                "deallocated_name_can_be_prepared_again",
                f"PREPARE {_NAME} FROM SELECT 5 AS replacement",
                [],
                first,
                update="PREPARE",
            )
            await self.completed(
                client, "replacement_uses_new_sql", f"EXECUTE {_NAME}", [[5]], first
            )

            long_value = "a" * 4096
            await self.completed(
                client,
                "long_prepared_sql_accepted",
                f"PREPARE long_probe FROM SELECT length('{long_value}') AS length",
                [],
                first,
                update="PREPARE",
            )
            await self.completed(
                client, "long_prepared_sql_executes", "EXECUTE long_probe", [[4096]], first
            )
            await self.close(client, "first_closed", first)
            await self.close(client, "second_closed", second)

    async def read_only(self) -> None:
        async with self.stdio(full=False) as client:
            handle = await self.open(client, "read_only_handle_opened")
            for label, sql in self.read_only_controls.items():
                self.local_error(
                    f"read_only_{label}_blocked", await self.execute(client, sql, handle)
                )
            await self.completed(
                client, "read_only_managed_select_works", "SELECT 7", [[7]], handle
            )
            await self.close(client, "read_only_handle_closed", handle)

    def audit(self) -> dict[str, int]:
        statements = [
            self.prepare_a,
            *self.stateless_controls.values(),
            *self.read_only_controls.values(),
        ]
        positions = ", ".join("?" for _ in statements)
        with closing(connection(self.state)) as conn, closing(conn.cursor()) as cursor:
            cursor.execute(
                f"SELECT query FROM system.runtime.queries WHERE query IN ({positions})", statements
            )
            rows = cursor.fetchall()
        self.require(
            "only_managed_positive_control_reached_coordinator", rows == [[self.prepare_a]]
        )
        return {"positive_control_submissions": 1, "denied_stateless_or_read_only_submissions": 0}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime-dir", type=Path, default=DEFAULT_RUNTIME)
    parser.add_argument("--output", type=Path, default=_OUTPUT)
    args = parser.parse_args()
    try:
        state = read_state(args.runtime_dir.resolve())
        fixture = check(state)
        probe = Probe(state)
        asyncio.run(probe.full())
        asyncio.run(probe.read_only())
        report = {
            "tasks": ["4.4"],
            "checked_at_utc": datetime.now(UTC).isoformat(),
            "trino_version": fixture["server_version"],
            "driver_version": version("trino"),
            "mcp_version": version("mcp"),
            "python_version": platform.python_version(),
            "environment": "disposable loopback Trino; verified HTTPS and Basic authentication",
            "execution_boundary": "public MCP stdio, explicit full opt-in and default read-only",
            "database_mutations": 0,
            "status": "verified-live",
            "checks": probe.checks,
            "native_errors": probe.native_errors,
            "coordinator_audit": probe.audit(),
            "scope": {
                "prepared_name_features": ["quoted", "whitespace", "punctuation", "Unicode"],
                "long_prepared_value_chars": 4096,
                "wire_compression_evidence": "not measured",
                "nested_parameter_binding": "coordinator rejected nested EXECUTE USING ?, ?",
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
                )
            ),
        )
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, indent=2) + "\n")
        print(f"Managed prepared statements: {len(probe.checks)}/{len(probe.checks)} checks passed")
        return 0
    except Exception as error:
        print(f"Managed prepared statements failed: {failure_label(error)}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

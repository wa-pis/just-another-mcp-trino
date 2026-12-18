"""Live internal statement-result checks on the owned disposable Trino 484 fixture.

This deliberately calls TrinoClient.execute_statement, not a public MCP tool.
Only generated local fixture settings are accepted; .env is never loaded.
"""

from __future__ import annotations

import argparse
import json
import platform
import re
import sys
import uuid
from contextlib import suppress
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path
from typing import Any

from local_trino import DEFAULT_RUNTIME, FixtureError, check, connection, read_state

from just_another_mcp_trino.client import ExecutionError, StatementResult, TrinoClient
from just_another_mcp_trino.config import Settings

_PRECISE = "2024-01-02T03:04:05.123456789012"
_TABLE = "statement_rows"


class _ChecksFailed(Exception):
    """Stop dependent mutations after recording a failed assertion."""


def _error(error: Exception) -> dict[str, Any]:
    # Server messages, SQL, query identifiers and connection settings stay local.
    details: dict[str, Any] = {"class": type(error).__name__}
    if isinstance(error, ExecutionError):
        details.update(error_name=error.error_name, outcome=error.outcome)
    return details


def _native_warnings(warnings: list[dict[str, Any]]) -> bool:
    return all(
        set(item) == {"warningCode", "message"}
        and isinstance(item["message"], str)
        and isinstance(item["warningCode"], dict)
        and set(item["warningCode"]) == {"code", "name"}
        and type(item["warningCode"]["code"]) is int
        and isinstance(item["warningCode"]["name"], str)
        for item in warnings
    )


class _Probe:
    def __init__(self, state: dict[str, Any]) -> None:
        self.state = state
        self.schema = "mcp_stmt_" + uuid.uuid4().hex
        self.table = f"memory.{self.schema}.{_TABLE}"
        # Every setting is explicit: inherited TRINO_* values cannot select a
        # different coordinator, credentials, schema or result limit.
        self.client = TrinoClient(
            Settings(
                _env_file=None,
                host="127.0.0.1",
                port=state["port"],
                user=state["user"],
                password=state["password"],
                http_scheme="https",
                ca_bundle=state["ca_bundle"],
                catalog="memory",
                schema=None,
                request_timeout_seconds=5,
                query_timeout_seconds=20,
                max_rows=10,
                max_result_bytes=8192,
            )
        )
        self.cases: list[dict[str, Any]] = []
        self.cleanup: list[dict[str, Any]] = []
        self.owns_schema = False

    def raw(self, sql: str, parameters: list[Any] | None = None) -> list[list[Any]]:
        conn = connection(self.state)
        cursor = conn.cursor()
        try:
            cursor.execute(sql, parameters)
            return cursor.fetchall()
        finally:
            cursor.close()
            conn.close()

    def absent(self) -> bool:
        return not self.raw(
            "SELECT schema_name FROM memory.information_schema.schemata WHERE schema_name = ?",
            [self.schema],
        )

    def statement(
        self,
        name: str,
        sql: str,
        sql_template: str,
        *,
        update_type: str | None,
        update_count: int | None,
        rows: list[list[Any]],
        columns: list[dict[str, str]],
        parameters: list[Any] | None = None,
    ) -> StatementResult:
        record: dict[str, Any] = {"name": name, "sql_template": sql_template}
        try:
            result = self.client.execute_statement(sql, parameters=parameters)
            actual = result.model_dump(mode="json")
            checks = {
                "completed": result.completion == "completed",
                "query_id_available": bool(result.query_id),
                "not_truncated": result.truncated is False,
                "no_truncation_reason": result.truncation_reason is None,
                "native_update_type": result.update_type == update_type,
                "native_update_count": result.update_count == update_count,
                "exact_rows": result.rows == rows,
                "returned_row_count": result.row_count == len(rows),
                "exact_columns": actual["columns"] == columns,
                "native_warning_shape": _native_warnings(actual["warnings"]),
                "no_fixture_warnings": actual["warnings"] == [],
            }
            record.update(
                status="verified-live" if all(checks.values()) else "failed",
                checks=checks,
                result={
                    key: actual[key]
                    for key in (
                        "columns",
                        "rows",
                        "row_count",
                        "truncated",
                        "truncation_reason",
                        "update_type",
                        "update_count",
                        "warnings",
                        "completion",
                    )
                },
            )
            # Query IDs are useful internally but unnecessary in tracked evidence.
            record["result"]["query_id_available"] = bool(result.query_id)
            self.cases.append(record)
            if not all(checks.values()):
                raise _ChecksFailed
            return result
        except _ChecksFailed:
            raise
        except Exception as error:
            record.update(status="failed", error=_error(error))
            self.cases.append(record)
            raise _ChecksFailed from None

    def expect_effect(self, expected: list[list[Any]], label: str) -> None:
        actual = self.raw(f"SELECT id, value FROM {self.table} ORDER BY id")
        record = self.cases[-1]
        record["checks"][label] = actual == expected
        record["verified_table_rows"] = actual
        if actual != expected:
            record["status"] = "failed"
            raise _ChecksFailed

    def call_own_query(self) -> None:
        target_connection = connection(self.state)
        target = target_connection.cursor()
        try:
            # Not consuming batches blocks this generated scan on its output
            # buffer. A finite server deadline also bounds failed cleanup.
            target.execute("SELECT orderkey FROM tpch.sf1000.lineitem")
            query_id = target.query_id
            before = self.raw(
                "SELECT state FROM system.runtime.queries WHERE query_id = ?", [query_id]
            )
            if not query_id or before != [["RUNNING"]]:
                self.cases.append(
                    {
                        "name": "call_kill_owned_query",
                        "status": "failed",
                        "checks": {"own_target_is_running": False},
                    }
                )
                raise _ChecksFailed
            self.statement(
                "call_kill_owned_query",
                "CALL system.runtime.kill_query(query_id => ?, message => ?)",
                "CALL system.runtime.kill_query(query_id => <own_query_id>, "
                "message => 'disposable statement acceptance')",
                update_type="CALL",
                update_count=None,
                rows=[],
                columns=[
                    {"name": "metric_name", "type": "varchar"},
                    {"name": "metric_value", "type": "bigint"},
                ],
                parameters=[query_id, "disposable statement acceptance"],
            )
            after = self.raw(
                "SELECT state FROM system.runtime.queries WHERE query_id = ?", [query_id]
            )
            record = self.cases[-1]
            record["checks"].update(
                own_target_was_running=True, own_target_was_killed=after == [["FAILED"]]
            )
            record["target_states"] = {"before": "RUNNING", "after": after[0][0] if after else None}
            if after != [["FAILED"]]:
                record["status"] = "failed"
                raise _ChecksFailed
        finally:
            try:
                target.close()
                target_connection.close()
                self.cleanup.append({"resource": "own_call_target", "status": "closed"})
            except Exception as error:
                self.cleanup.append(
                    {"resource": "own_call_target", "status": "failed", "error": _error(error)}
                )

    def clean(self) -> None:
        if self.owns_schema:
            for label, sql in (
                ("owned_table", f"DROP TABLE IF EXISTS {self.table}"),
                ("owned_schema", f"DROP SCHEMA IF EXISTS memory.{self.schema}"),
            ):
                try:
                    self.raw(sql)
                    self.cleanup.append({"resource": label, "status": "removed"})
                except Exception as error:
                    self.cleanup.append(
                        {"resource": label, "status": "failed", "error": _error(error)}
                    )
        try:
            self.cleanup.append(
                {
                    "resource": "owned_namespace_absence",
                    "status": "verified" if self.absent() else "failed",
                }
            )
        except Exception as error:
            self.cleanup.append(
                {"resource": "owned_namespace_absence", "status": "failed", "error": _error(error)}
            )


def run(state: dict[str, Any]) -> dict[str, Any]:
    check(state)  # Verify local container ownership, TLS, Basic auth and Trino 484.
    probe = _Probe(state)
    try:
        if not probe.absent():
            raise FixtureError("Generated statement namespace already exists.")
        probe.statement(
            "select_exact_temporal_and_binary",
            "SELECT TIMESTAMP '2024-01-02 03:04:05.123456789012' AS precise, X'00FF' AS payload",
            "SELECT TIMESTAMP '2024-01-02 03:04:05.123456789012' AS precise, X'00FF' AS payload",
            update_type=None,
            update_count=None,
            rows=[[_PRECISE, {"base64": "AP8="}]],
            columns=[
                {"name": "precise", "type": "timestamp(12)"},
                {"name": "payload", "type": "varbinary"},
            ],
        )
        # Mark ownership before submitting CREATE so a lost response still gets
        # cleanup. The preceding absence check forbids adopting an existing schema.
        probe.owns_schema = True
        probe.statement(
            "create_schema",
            f"CREATE SCHEMA memory.{probe.schema}",
            "CREATE SCHEMA memory.<owned_schema>",
            update_type="CREATE SCHEMA",
            update_count=None,
            rows=[],
            columns=[],
        )
        probe.statement(
            "create_table",
            f"CREATE TABLE {probe.table} (id bigint, value varchar)",
            "CREATE TABLE memory.<owned_schema>.statement_rows (id bigint, value varchar)",
            update_type="CREATE TABLE",
            update_count=None,
            rows=[],
            columns=[],
        )
        for name, suffix, count, expected in (
            (
                "insert_zero",
                "SELECT CAST(0 AS bigint), CAST('zero' AS varchar) WHERE false",
                0,
                [],
            ),
            ("insert_two", "VALUES (1, 'one'), (2, 'two')", 2, [[1, "one"], [2, "two"]]),
        ):
            result = probe.statement(
                name,
                f"INSERT INTO {probe.table} {suffix}",
                f"INSERT INTO memory.<owned_schema>.statement_rows {suffix}",
                update_type="INSERT",
                update_count=count,
                rows=[[count]],
                columns=[{"name": "rows", "type": "bigint"}],
            )
            probe.cases[-1]["checks"]["affected_count_is_not_returned_row_count"] = (
                result.update_count != result.row_count
            )
            probe.expect_effect(expected, "independent_table_effect_matches_count")
        probe.call_own_query()
        probe.statement(
            "drop_table",
            f"DROP TABLE {probe.table}",
            "DROP TABLE memory.<owned_schema>.statement_rows",
            update_type="DROP TABLE",
            update_count=None,
            rows=[],
            columns=[],
        )
        probe.statement(
            "drop_schema",
            f"DROP SCHEMA memory.{probe.schema}",
            "DROP SCHEMA memory.<owned_schema>",
            update_type="DROP SCHEMA",
            update_count=None,
            rows=[],
            columns=[],
        )
        probe.owns_schema = False
    except _ChecksFailed:
        pass
    except Exception as error:
        probe.cases.append(
            {"name": "fixture_or_effect", "status": "failed", "error": _error(error)}
        )
    finally:
        probe.clean()
    passed = sum(sum(case.get("checks", {}).values()) for case in probe.cases)
    checks = sum(len(case.get("checks", {})) for case in probe.cases)
    return {
        "task": "2.5",
        "checked_at_utc": datetime.now(UTC).isoformat(),
        "execution_boundary": "internal TrinoClient.execute_statement; no public MCP write tool",
        "environment": "owned disposable Trino fixture; verified HTTPS and Basic authentication",
        "trino_version": "484",
        "driver_version": version("trino"),
        "package_version": version("just-another-mcp-trino"),
        "python_version": platform.python_version(),
        "limits": {"max_rows": 10, "max_result_bytes": 8192, "query_timeout_seconds": 20},
        "sql_templates": "Generated schema and target query identifiers replaced by placeholders.",
        "cases": probe.cases,
        "cleanup": probe.cleanup,
        "checks": {"passed": passed, "total": checks},
        "success": bool(probe.cases)
        and all(
            case["status"] == "verified-live" and all(case.get("checks", {}).values())
            for case in probe.cases
        )
        and all(item["status"] in {"removed", "closed", "verified"} for item in probe.cleanup),
        "not_claimed": [
            "Public MCP write or CALL authorization",
            "All connectors or procedures",
            "Live warning generation; warning accumulation is verified with wire fixtures",
            "Network-failure retry, transaction, cancellation or load semantics",
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime-dir", type=Path, default=DEFAULT_RUNTIME)
    parser.add_argument(
        "--output", type=Path, default=Path("docs/evidence/statement-trino-484.json")
    )
    args = parser.parse_args()
    try:
        state = read_state(args.runtime_dir.resolve())
        report = run(state)
        encoded = json.dumps(report, indent=2, ensure_ascii=False) + "\n"
        # This is a second boundary beyond the report's allowlisted fields.
        # Avoid writing secrets or generated fixture identifiers even on failure.
        sensitive = [
            state["password"],
            state["user"],
            state["namespace"],
            state["container"],
            str(args.runtime_dir.resolve()),
            state["ca_bundle"],
        ]
        if any(value and value in encoded for value in sensitive) or re.search(
            r"mcp_stmt_[0-9a-f]{32}", encoded
        ):
            raise FixtureError("Report contains generated fixture identity or credentials.")
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(encoded)
    except Exception as error:
        print(f"Statement acceptance stopped: {type(error).__name__}", file=sys.stderr)
        return 1
    print(
        f"Statement acceptance: {report['checks']['passed']}/{report['checks']['total']} checks; "
        f"{len(report['cases'])} cases; success={report['success']}"
    )
    return 0 if report["success"] else 1


if __name__ == "__main__":
    with suppress(BrokenPipeError):
        raise SystemExit(main())

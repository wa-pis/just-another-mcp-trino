"""SELECT-only recursive result checks on the owned disposable Trino 484 fixture.

Uses generated fixture state exclusively, never .env or external Trino settings.
The report contains only constant SQL, result values and version/check metadata.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import os
import platform
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path
from typing import Any

from local_trino import DEFAULT_RUNTIME, FixtureError, check, connection, read_state
from mcp import Client
from mcp.client.stdio import StdioServerParameters
from trino.exceptions import TrinoQueryError

_PRECISE = "2024-01-02T03:04:05.123456789012"
_UPPER = "9999-12-31T23:59:59.999999999999"
_ROW_TYPE = 'ROW("dup" TIMESTAMP(12), "dup" VARBINARY, "a,b()""q" DATE, "text" VARCHAR)'
_QUOTED_TYPE = 'row(dup timestamp(12), dup varbinary, "a,b()""q" date, text varchar)'


@dataclass(frozen=True)
class Case:
    name: str
    sql: str
    type_name: str
    expected: Any
    opaque: bool = False


def cases() -> list[Case]:
    quoted_row = (
        "CAST(ROW(TIMESTAMP '9999-12-31 23:59:59.999999999999', X'00FF', "
        "DATE '-2001-08-22', '2024-01-02 03:04:05.123456789012') AS " + _ROW_TYPE + ")"
    )
    return [
        Case(
            "quoted_duplicate_row_fields",
            "SELECT " + quoted_row + " AS value",
            _QUOTED_TYPE,
            [_UPPER, {"base64": "AP8="}, "-2001-08-22", "2024-01-02 03:04:05.123456789012"],
        ),
        Case(
            "nullable_array_of_quoted_rows",
            "SELECT ARRAY[" + quoted_row + ", CAST(NULL AS " + _ROW_TYPE + ")] AS value",
            "array(" + _QUOTED_TYPE + ")",
            [
                [_UPPER, {"base64": "AP8="}, "-2001-08-22", "2024-01-02 03:04:05.123456789012"],
                None,
            ],
        ),
        Case(
            "anonymous_row_nested_arrays_order_empty_null",
            "SELECT ROW(TIMESTAMP '2024-01-02 03:04:05.123456789012', "
            "ARRAY[ARRAY[X'00ff', X''], CAST(NULL AS ARRAY(VARBINARY)), "
            "CAST(ARRAY[] AS ARRAY(VARBINARY))], ARRAY[ROW(2, 'two'), "
            "CAST(NULL AS ROW(INTEGER, VARCHAR)), ROW(1, CAST(NULL AS VARCHAR))]) AS value",
            "row(timestamp(12), array(array(varbinary)), array(row(integer, varchar)))",
            [
                _PRECISE,
                [[{"base64": "AP8="}, {"base64": ""}], None, []],
                [[2, "two"], None, [1, None]],
            ],
        ),
        Case(
            "empty_array_and_null_row",
            "SELECT ROW(CAST(ARRAY[] AS ARRAY(VARBINARY)), "
            "CAST(NULL AS ROW(TIMESTAMP(12), VARBINARY))) AS value",
            "row(array(varbinary), row(timestamp(12), varbinary))",
            [[], None],
        ),
        Case(
            "opaque_qdigest_siblings_inside_array_row",
            "SELECT ARRAY[ROW(qdigest_agg(x), X'00FF', "
            "TIMESTAMP '9999-12-31 23:59:59.999999999999')] AS value "
            "FROM (VALUES DOUBLE '1.0', DOUBLE '2.0') AS t(x)",
            "array(row(qdigest(double), varbinary, timestamp(12)))",
            None,
            opaque=True,
        ),
    ]


def environment(state: dict[str, Any]) -> dict[str, str]:
    env = {key: value for key, value in os.environ.items() if not key.startswith("TRINO_")}
    env.update(
        {
            "TRINO_HOST": "127.0.0.1",
            "TRINO_PORT": str(state["port"]),
            "TRINO_USER": state["user"],
            "TRINO_PASSWORD": state["password"],
            "TRINO_HTTP_SCHEME": "https",
            "TRINO_CA_BUNDLE": state["ca_bundle"],
            "TRINO_CATALOG": "memory",
            "TRINO_SCHEMA": state["namespace"],
            "TRINO_REQUEST_TIMEOUT_SECONDS": "5",
            "TRINO_QUERY_TIMEOUT_SECONDS": "20",
            "TRINO_MAX_ROWS": "10",
            "TRINO_MAX_RESULT_BYTES": "8192",
        }
    )
    return env


def direct(state: dict[str, Any], case: Case) -> dict[str, Any]:
    conn = connection(state)
    cursor = conn.cursor()
    try:
        cursor.execute(case.sql)
        rows = cursor.fetchall()
        return {
            "columns": [{"name": item[0], "type": item[1]} for item in cursor.description],
            "rows": rows,
        }
    finally:
        cursor.close()
        conn.close()


async def run(state: dict[str, Any]) -> dict[str, Any]:
    records: list[dict[str, Any]] = []
    server = StdioServerParameters(
        command=sys.executable,
        args=["-m", "just_another_mcp_trino"],
        env=environment(state),
    )
    async with Client(server, read_timeout_seconds=30, cache=None) as client:
        for case in cases():
            record: dict[str, Any] = {"name": case.name, "sql": case.sql}
            try:
                raw = direct(state, case)
                result = await client.call_tool("query", {"sql": case.sql, "max_rows": 10})
                content = result.structured_content or {}
                expected = case.expected
                opaque_valid = True
                if case.opaque:
                    opaque = raw["rows"][0][0][0][0]
                    opaque_valid = isinstance(opaque, str) and bool(
                        base64.b64decode(opaque, validate=True)
                    )
                    expected = [[opaque, {"base64": "AP8="}, _UPPER]]
                    record["opaque_representation"] = {
                        "type": "qdigest(double)",
                        "encoding": "raw coordinator base64 text",
                        "semantic_decoding": "not claimed",
                    }
                expected_columns = [{"name": "value", "type": case.type_name}]
                checks = {
                    "direct_declared_type": raw["columns"] == expected_columns,
                    "mcp_success": not result.is_error,
                    "mcp_declared_type": content.get("columns") == expected_columns,
                    "exact_recursive_value": content.get("rows") == [[expected]],
                    "one_row": content.get("row_count") == 1,
                    "not_truncated": content.get("truncated") is False,
                }
                if case.opaque:
                    checks["opaque_raw_is_nonempty_base64"] = opaque_valid
                record.update(
                    status="verified-live" if all(checks.values()) else "failed",
                    checks=checks,
                    columns=content.get("columns"),
                    rows=content.get("rows"),
                )
            except Exception as error:
                diagnostics: dict[str, Any] = {"class": type(error).__name__}
                if isinstance(error, TrinoQueryError):
                    diagnostics["error_name"] = error.error_name
                record.update(status="failed", error=diagnostics)
            records.append(record)
    return {
        "task": "2.2",
        "checked_at_utc": datetime.now(UTC).isoformat(),
        "environment": (
            "owned disposable loopback-only Trino fixture; HTTPS with verified CA and Basic"
        ),
        "trino_version": "484",
        "driver_version": version("trino"),
        "package_version": version("just-another-mcp-trino"),
        "python_version": platform.python_version(),
        "transport": "actual MCP stdio, official driver, sequential direct and MCP SELECTs",
        "limits": {"max_rows": 10, "max_result_bytes": 8192, "query_timeout_seconds": 20},
        "scope": "ARRAY/ROW recursion; opaque value preservation, not semantic sketch decoding",
        "reproduce": ".venv/bin/python scripts/trino_recursive_smoke.py",
        "cases": records,
        "success": all(record["status"] == "verified-live" for record in records),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime-dir", type=Path, default=DEFAULT_RUNTIME)
    parser.add_argument(
        "--output", type=Path, default=Path("docs/evidence/recursive-trino-484.json")
    )
    args = parser.parse_args()
    try:
        state = read_state(args.runtime_dir.resolve())
        check(state)  # Verify fixture ownership, loopback binding, TLS, Basic and Trino 484.
        report = asyncio.run(run(state))
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
        print(json.dumps({"success": report["success"], "cases": len(report["cases"])}))
        return 0 if report["success"] else 1
    except Exception as error:
        detail = str(error) if isinstance(error, FixtureError) else type(error).__name__
        print("Recursive fixture probe failed: " + detail, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

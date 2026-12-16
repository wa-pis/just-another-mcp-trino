"""Reproducible opaque/NUMBER/VARIANT checks on the owned Trino 484 fixture.

Only one generated Memory seed table is written via the fixture driver, so MCP
can SELECT P4HyperLogLog/KdbTree columns without unsupported CAST grammar.
All MCP calls are reads; the exact table is dropped in finally.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import os
import platform
import sys
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path
from typing import Any

import trino.dbapi
from local_trino import DEFAULT_RUNTIME, FixtureError, check, connection, read_state
from mcp import Client
from mcp.client.stdio import StdioServerParameters
from trino.auth import BasicAuthentication
from trino.exceptions import TrinoQueryError

from just_another_mcp_trino.protocol import ResultSession
from just_another_mcp_trino.sql import quote_identifier

_KDB = (
    '{"root":{"extent":{"xmin":0.0,"ymin":0.0,"xmax":1.0,"ymax":1'
    '.0},"leafId":0,"left":null,"right":null}}'
)
_UPPER = "9999-12-31T23:59:59.999999999999"
_VARIANT_NULL = {"metadata": "AQAA", "value": "AA=="}


@dataclass(frozen=True)
class Case:
    name: str
    sql: str
    kind: str
    type_name: str | None = None
    encoding: str | None = None
    expected: Any = None
    expected_error: str | None = None
    seeded: bool = False


def cases(table: str) -> list[Case]:
    aggregate = " FROM (VALUES BIGINT '1', BIGINT '2') t(x)"
    opaque: list[tuple[str, str, str, str, str]] = [
        ("hyperloglog", "approx_set(x)", "HyperLogLog", "base64", aggregate),
        ("p4hyperloglog", "p4_value", "P4HyperLogLog", "base64", " FROM " + table),
        ("qdigest_bigint", "qdigest_agg(x)", "qdigest(bigint)", "base64", aggregate),
        ("qdigest_real", "qdigest_agg(CAST(x AS REAL))", "qdigest(real)", "base64", aggregate),
        (
            "qdigest_double",
            "qdigest_agg(CAST(x AS DOUBLE))",
            "qdigest(double)",
            "base64",
            aggregate,
        ),
        ("tdigest", "tdigest_agg(CAST(x AS DOUBLE))", "tdigest", "base64", aggregate),
        ("setdigest", "make_set_digest(x)", "SetDigest", "base64", aggregate),
        ("geometry", "ST_Point(1,2)", "Geometry", "wkt", ""),
        (
            "sphericalgeography",
            "to_spherical_geography(ST_Point(1,2))",
            "SphericalGeography",
            "wkt",
            "",
        ),
        ("bingtile", "bing_tile(1,2,3)", "BingTile", "trino-json", ""),
        ("kdbtree", "kdb_value", "KdbTree", "trino-json", " FROM " + table),
        ("color", "rgb(255,0,127)", "color", "trino-color", ""),
    ]
    result = []
    for name, expression, type_name, encoding, suffix in opaque:
        reference = (
            "CAST(" + expression + " AS HyperLogLog)" if name == "p4hyperloglog" else expression
        )
        extra = (
            ", CAST(" + reference + " AS VARBINARY) AS binary_reference"
            if encoding == "base64"
            else ""
        )
        result.append(
            Case(
                name,
                "SELECT "
                + expression
                + " AS value, IF(false,"
                + expression
                + ",NULL) AS null_value"
                + extra
                + suffix,
                "opaque",
                type_name,
                encoding,
                seeded=name in {"p4hyperloglog", "kdbtree"},
            )
        )
    digits50 = "12345678901234567890123456789012345678901234567890"
    number_values = [
        (
            "finite50",
            "NUMBER '" + digits50 + "'",
            "1.234567890123456789012345678901234567890123456789E+49",
        ),
        (
            "negative50",
            "NUMBER '-" + digits50 + "'",
            "-1.234567890123456789012345678901234567890123456789E+49",
        ),
        ("precision200", "NUMBER '1." + "1" * 199 + "'", "1." + "1" * 199),
        ("rounded201", "NUMBER '1." + "1" * 199 + "5'", "1." + "1" * 198 + "2"),
        ("max_unit_exponent", "NUMBER '1e16384'", "1E+16384"),
        ("min_unit_exponent", "NUMBER '1e-16383'", "1E-16383"),
        ("trailing_scale", "NUMBER '1.2300'", "1.23"),
        ("zero", "NUMBER '0'", "0"),
        ("positive_infinity", "NUMBER 'Infinity'", "+Infinity"),
        ("negative_infinity", "NUMBER '-Infinity'", "-Infinity"),
        ("nan", "NUMBER 'NaN'", "NaN"),
        ("sql_null", "CAST(NULL AS NUMBER)", None),
    ]
    result.append(
        Case(
            "number_precision_scale_nonfinite",
            "SELECT "
            + ", ".join(expression + " AS " + name for name, expression, _ in number_values),
            "number",
            expected=[[value for _, _, value in number_values]],
        )
    )
    result += [
        Case(
            "number_scale_above",
            "SELECT NUMBER '1e16385' AS value",
            "error",
            expected_error="INVALID_LITERAL",
        ),
        Case(
            "number_scale_below",
            "SELECT NUMBER '1e-16384' AS value",
            "error",
            expected_error="INVALID_LITERAL",
        ),
        Case(
            "p4_native_map_key_rejection",
            "SELECT MAP(ARRAY[p4_value],ARRAY[1]) AS value FROM " + table,
            "error",
            expected_error="FUNCTION_NOT_FOUND",
            seeded=True,
        ),
        Case(
            "variant_object_nulls",
            (
                'SELECT CAST(JSON \'{"a":1,"b":[true,null]}\' AS VARIANT) AS ob'
                "ject_value, CAST(JSON 'null' AS VARIANT) AS variant_null, CA"
                "ST(NULL AS VARIANT) AS sql_null"
            ),
            "variant",
        ),
        Case(
            "variant_binary_vs_string",
            (
                "SELECT CAST(X'00FF' AS VARIANT) AS binary_value, CAST('AP8='"
                " AS VARIANT) AS string_value"
            ),
            "variant",
        ),
        Case(
            "variant_typed_scalars",
            (
                "SELECT CAST(DATE '2024-01-02' AS VARIANT) AS date_value, CAS"
                "T(TIMESTAMP '2024-01-02 03:04:05.123456789012' AS VARIANT) A"
                "S timestamp_value, CAST(BIGINT '9007199254740993' AS VARIANT"
                ") AS bigint_value, CAST(DECIMAL '123456789012345678901234567"
                "890.12345678' AS VARIANT) AS decimal_value"
            ),
            "variant",
        ),
        Case(
            "variant_nested_known_siblings",
            (
                "SELECT ARRAY[ROW(CAST(JSON '{\"a\":[1,null]}' AS VARIANT),CAST"
                "(JSON 'null' AS VARIANT),CAST(NULL AS VARIANT),X'00FF',TIMES"
                "TAMP '9999-12-31 23:59:59.999999999999')] AS value"
            ),
            "nested",
            "array(row(variant, variant, variant, varbinary, timestamp(12)))",
        ),
    ]
    return result


def raw_connection(state: dict[str, Any]) -> Any:
    session = ResultSession(f"https://127.0.0.1:{state['port']}", variant_binary=True)
    session.verify = state["ca_bundle"]
    return trino.dbapi.connect(
        host="127.0.0.1",
        port=state["port"],
        user=state["user"],
        auth=BasicAuthentication(state["user"], state["password"]),
        http_scheme="https",
        http_session=session,
        catalog="memory",
        schema=state["namespace"],
        timezone="UTC",
        session_properties={"query_max_run_time": "20s"},
        request_timeout=5,
        max_attempts=1,
        legacy_primitive_types=True,
        encoding=None,
    )


def direct(state: dict[str, Any], sql: str, *, binary: bool = True) -> dict[str, Any]:
    conn = raw_connection(state) if binary else connection(state)
    cursor = conn.cursor()
    try:
        cursor.execute(sql)
        rows = cursor.fetchall()
        return {
            "columns": [{"name": item[0], "type": item[1]} for item in cursor.description],
            "rows": rows,
        }
    finally:
        cursor.close()
        conn.close()


def variant_wrapper(value: Any) -> Any:
    return (
        None
        if value is None
        else {"trino_type": "variant", "encoding": "parquet-variant", "value": value}
    )


def valid_variant(value: Any) -> bool:
    if value is None:
        return True
    if not isinstance(value, dict) or set(value) != {"metadata", "value"}:
        return False
    try:
        return all(
            isinstance(item, str) and bool(base64.b64decode(item, validate=True))
            for item in value.values()
        )
    except (ValueError, TypeError):
        return False


def expected_rows(case: Case, raw: dict[str, Any]) -> Any:
    values = raw["rows"][0]
    if case.kind == "number":
        return case.expected
    if case.kind == "variant":
        return [[variant_wrapper(value) for value in values]]
    if case.kind == "nested":
        row = values[0][0]
        return [
            [[[variant_wrapper(row[0]), variant_wrapper(row[1]), None, {"base64": "AP8="}, _UPPER]]]
        ]
    if case.encoding == "base64":
        return [[values[0], None, {"base64": values[2]}]]
    return raw["rows"]


def environment(state: dict[str, Any]) -> dict[str, str]:
    result = {key: value for key, value in os.environ.items() if not key.startswith("TRINO_")}
    result.update(
        {
            "TRINO_HOST": "127.0.0.1",
            "TRINO_PORT": str(state["port"]),
            "TRINO_USER": state["user"],
            "TRINO_PASSWORD": state["password"],
            "TRINO_HTTP_SCHEME": "https",
            "TRINO_CA_BUNDLE": state["ca_bundle"],
            "TRINO_CATALOG": "memory",
            "TRINO_SCHEMA": state["namespace"],
            "TRINO_MAX_ROWS": "10",
            "TRINO_MAX_RESULT_BYTES": "8192",
            "TRINO_QUERY_TIMEOUT_SECONDS": "20",
            "TRINO_REQUEST_TIMEOUT_SECONDS": "5",
        }
    )
    return result


async def run(state: dict[str, Any], table: str) -> list[dict[str, Any]]:
    records = []
    server = StdioServerParameters(
        command=sys.executable, args=["-m", "just_another_mcp_trino"], env=environment(state)
    )
    async with Client(server, read_timeout_seconds=45, cache=None) as client:
        for case in cases(table):
            record: dict[str, Any] = {
                "id": case.name,
                "sql": case.sql.replace(table, "<owned_fixture_seed_table>"),
                "kind": case.kind,
            }
            if case.encoding:
                record["representation"] = {
                    "trino_type": case.type_name,
                    "encoding": case.encoding,
                    "semantic_decoder": False,
                }
            try:
                if case.expected_error:
                    try:
                        direct(state, case.sql)
                    except TrinoQueryError as error:
                        record["native_error"] = {
                            "name": error.error_name,
                            "code": error.error_code,
                        }
                    result = await client.call_tool("query", {"sql": case.sql, "max_rows": 10})
                    checks = {
                        "native_error": record.get("native_error", {}).get("name")
                        == case.expected_error,
                        "mcp_error": result.is_error,
                        "mcp_error_identity": case.expected_error in str(result.content),
                    }
                else:
                    raw = direct(state, case.sql)
                    result = await client.call_tool("query", {"sql": case.sql, "max_rows": 10})
                    content = result.structured_content or {}
                    checks = {
                        "direct_one_row": len(raw["rows"]) == 1,
                        "mcp_success": not result.is_error,
                        "declared_types": content.get("columns") == raw["columns"],
                        "exact_values": content.get("rows") == expected_rows(case, raw),
                        "one_row": content.get("row_count") == 1,
                        "not_truncated": content.get("truncated") is False,
                    }
                    if case.kind == "opaque":
                        value = raw["rows"][0][0]
                        checks["expected_type"] = raw["columns"][0]["type"] == case.type_name
                        checks["typed_null"] = raw["rows"][0][1] is None
                        if case.encoding == "base64":
                            checks["exact_binary_reference"] = value == raw["rows"][0][2] and bool(
                                base64.b64decode(value, validate=True)
                            )
                        elif case.encoding == "wkt":
                            checks["wkt_sample"] = value == "POINT (1 2)"
                        elif case.name == "bingtile":
                            checks["object_sample"] = value == {"x": 1, "y": 2, "zoom": 3}
                        elif case.name == "kdbtree":
                            checks["object_sample"] = value == {
                                "root": {
                                    "extent": {"xmin": 0.0, "ymin": 0.0, "xmax": 1.0, "ymax": 1.0},
                                    "leafId": 0,
                                }
                            }
                        elif case.name == "color":
                            checks["text_sample"] = value == "#ff007f"
                    elif case.kind == "variant":
                        checks["binary_shape"] = all(
                            valid_variant(value) for value in raw["rows"][0]
                        )
                        checks["variant_metadata"] = all(
                            item["type"] == "variant" for item in raw["columns"]
                        )
                        if case.name == "variant_object_nulls":
                            checks["variant_null_vs_sql_null"] = (
                                raw["rows"][0][1] == _VARIANT_NULL and raw["rows"][0][2] is None
                            )
                        if case.name == "variant_binary_vs_string":
                            checks["binary_distinct_from_string"] = (
                                raw["rows"][0][0] != raw["rows"][0][1]
                            )
                    elif case.kind == "nested":
                        checks["expected_type"] = raw["columns"][0]["type"] == case.type_name
                    record.update(
                        direct=raw, mcp_columns=content.get("columns"), mcp_rows=content.get("rows")
                    )
                record.update(
                    checks=checks, status="verified-live" if all(checks.values()) else "failed"
                )
            except Exception as error:
                detail: dict[str, Any] = {"class": type(error).__name__}
                if isinstance(error, TrinoQueryError):
                    detail.update(name=error.error_name, code=error.error_code)
                record.update(status="failed", error=detail)
            records.append(record)
    return records


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime-dir", type=Path, default=DEFAULT_RUNTIME)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    table = None
    schema = None
    state = None
    cleanup = {
        "seed_schemas_created": 0,
        "seed_schemas_dropped": 0,
        "seed_tables_created": 0,
        "seed_tables_dropped": 0,
    }
    report: dict[str, Any] = {}
    try:
        runtime = args.runtime_dir.resolve()
        state = read_state(runtime)
        check(state)
        schema = quote_identifier(state["namespace"] + "_opaque_" + uuid.uuid4().hex[:12])
        table = "memory." + schema + ".seed"
        seed = connection(state)
        cursor = seed.cursor()
        try:
            cursor.execute("CREATE SCHEMA memory." + schema).fetchall()
            cleanup["seed_schemas_created"] = 1
            cursor.execute(
                "CREATE TABLE "
                + table
                + " AS SELECT CAST(approx_set(x) AS P4HyperLogLog) AS p4_value, CAST('"
                + _KDB
                + "' AS KdbTree) AS kdb_value FROM (VALUES BIGINT '1', BIGINT '2') t(x)"
            ).fetchall()
            cleanup["seed_tables_created"] = 1
        finally:
            cursor.close()
            seed.close()
        legacy_sql = (
            "SELECT CAST(X'00FF' AS VARIANT) AS binary_value, CAST('AP8='"
            " AS VARIANT) AS string_value"
        )
        legacy = direct(state, legacy_sql, binary=False)
        report = {
            "task": "2.4",
            "checked_at_utc": datetime.now(UTC).isoformat(),
            "environment": "owned disposable loopback-only Trino fixture; verified TLS and Basic",
            "trino_version": "484",
            "driver_version": version("trino"),
            "python_version": platform.python_version(),
            "package_version": version("just-another-mcp-trino"),
            "transport": "actual MCP stdio and official raw driver; sequential direct JSON",
            "limits": {
                "max_rows": 10,
                "max_result_bytes": 8192,
                "query_timeout_seconds": 20,
                "request_timeout_seconds": 5,
            },
            "legacy_variant_reference": {
                "sql": legacy_sql,
                **legacy,
                "binary_and_string_collide": legacy["rows"][0][0] == legacy["rows"][0][1],
            },
            "cases": asyncio.run(run(state, table)),
            "limitations": [
                "Raw sketch/spatial/Variant representations, no semantic decoders",
                (
                    "P4HyperLogLog and KdbTree constructor CAST syntax remains a "
                    "read-only parser gap; MCP reads directly seeded owned column"
                    "s"
                ),
                (
                    "NUMBER 200-digit HALF_UP and normalized scale bounds are coo"
                    "rdinator behavior of pinned484, not arbitrary precision"
                ),
                (
                    "SQL CAST to VARIANT may narrow temporal precision before wir"
                    "e; preserved bytes do not reverse that conversion"
                ),
                (
                    "No spooled equivalence, external modules/auth or other Trino"
                    "/Python versions certified"
                ),
            ],
        }
    except Exception as error:
        report = {
            "success": False,
            "error": {
                "class": type(error).__name__,
                "message": str(error)
                if isinstance(error, FixtureError)
                else "Opaque fixture probe failed",
            },
        }
    finally:
        if table is not None and state is not None:
            conn = connection(state)
            cursor = conn.cursor()
            try:
                cursor.execute("DROP TABLE IF EXISTS " + table).fetchall()
                cleanup["seed_tables_dropped"] = cleanup["seed_tables_created"]
                if cleanup["seed_schemas_created"]:
                    cursor.execute("DROP SCHEMA memory." + schema).fetchall()
                    cleanup["seed_schemas_dropped"] = 1
            except Exception:
                cleanup["cleanup_failed"] = 1
            finally:
                cursor.close()
                conn.close()
    report["fixture_cleanup"] = cleanup
    records = report.get("cases", [])
    report["success"] = (
        bool(records)
        and all(record["status"] == "verified-live" for record in records)
        and cleanup
        == {
            "seed_schemas_created": 1,
            "seed_schemas_dropped": 1,
            "seed_tables_created": 1,
            "seed_tables_dropped": 1,
        }
    )
    output = (
        args.output.resolve()
        if args.output
        else args.runtime_dir.resolve() / f"opaque-{time.time_ns()}.json"
    )
    if output.exists():
        print("Refusing to overwrite an existing report", file=sys.stderr)
        return 2
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print(
        json.dumps(
            {
                "success": report["success"],
                "cases": len(records),
                "passed": sum(record["status"] == "verified-live" for record in records),
                "cleanup": cleanup,
            }
        )
    )
    return 0 if report["success"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""Verify scalar JSON contracts through MCP against our disposable local Trino.

Run with the repository .venv interpreter after scripts/local_trino.py up.
Only SELECT expressions are submitted. Never reads .env or external credentials.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import importlib.metadata
import json
import os
import platform
import sys
import tempfile
import time
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any

from local_trino import DEFAULT_RUNTIME, FixtureError, check, connection, read_state, write_private
from mcp import Client
from mcp.client.stdio import StdioServerParameters, stdio_client

ROOT = Path(__file__).resolve().parents[1]


@dataclass(frozen=True)
class Scalar:
    name: str
    expression: str
    type_name: str
    value: Any


def precision_groups() -> dict[str, list[Scalar]]:
    groups: dict[str, list[Scalar]] = {}
    for kind in ("time", "timestamp"):
        for zoned in (False, True):
            name = kind + ("_zone" if zoned else "") + "_precision"
            cases = groups[name] = []
            for precision in range(13):
                # This is the independent expected SQL CAST rounding rule, not
                # a call to production result conversion or a driver mapper.
                rounded = Decimal("0.123456789012").quantize(
                    Decimal(1).scaleb(-precision), rounding=ROUND_HALF_UP
                )
                fraction = format(rounded, f".{precision}f")[1:] if precision else ""
                prefix = "2024-01-02 " if kind == "timestamp" else ""
                zone = (" UTC" if kind == "timestamp" else "+05:30") if zoned else ""
                type_name = f"{kind}({precision})" + (" with time zone" if zoned else "")
                literal = f"{prefix}03:04:05.123456789012{zone}"
                expected_prefix = "2024-01-02T" if kind == "timestamp" else ""
                cases.append(
                    Scalar(
                        f"p{precision}",
                        f"CAST({kind.upper()} '{literal}' AS {type_name})",
                        type_name,
                        f"{expected_prefix}03:04:05{fraction}{zone}",
                    )
                )
    return groups


def scalar_groups() -> dict[str, list[Scalar]]:
    """Independent literal expectations; never calculated with production codecs."""
    return {
        "integer_boolean": [
            Scalar("true_value", "true", "boolean", True),
            Scalar("false_value", "false", "boolean", False),
            Scalar("tiny_min", "TINYINT '-128'", "tinyint", -128),
            Scalar("tiny_max", "TINYINT '127'", "tinyint", 127),
            Scalar("small_min", "SMALLINT '-32768'", "smallint", -32768),
            Scalar("small_max", "SMALLINT '32767'", "smallint", 32767),
            Scalar("int_min", "INTEGER '-2147483648'", "integer", -2147483648),
            Scalar("int_max", "INTEGER '2147483647'", "integer", 2147483647),
            Scalar("big_min", "BIGINT '-9223372036854775808'", "bigint", -9223372036854775808),
            Scalar("big_max", "BIGINT '9223372036854775807'", "bigint", 9223372036854775807),
            Scalar("beyond_js", "BIGINT '9007199254740993'", "bigint", 9007199254740993),
        ],
        "floating_point": [
            Scalar("real_exact", "REAL '1.5'", "real", 1.5),
            Scalar("double_exact", "DOUBLE '-1.5'", "double", -1.5),
            Scalar("real_pos_zero", "REAL '0.0'", "real", 0.0),
            Scalar("real_neg_zero", "REAL '-0.0'", "real", -0.0),
            Scalar("double_pos_zero", "DOUBLE '0.0'", "double", 0.0),
            Scalar("double_neg_zero", "DOUBLE '-0.0'", "double", -0.0),
            Scalar("real_nan", "CAST(nan() AS REAL)", "real", "NaN"),
            Scalar("real_pos_inf", "CAST(infinity() AS REAL)", "real", "Infinity"),
            Scalar("real_neg_inf", "CAST(-infinity() AS REAL)", "real", "-Infinity"),
            Scalar("double_nan", "nan()", "double", "NaN"),
            Scalar("double_pos_inf", "infinity()", "double", "Infinity"),
            Scalar("double_neg_inf", "-infinity()", "double", "-Infinity"),
        ],
        "decimal": [
            Scalar("decimal_p1", "DECIMAL '9'", "decimal(1, 0)", "9"),
            Scalar(
                "decimal_p18",
                "DECIMAL '999999999999999999'",
                "decimal(18, 0)",
                "999999999999999999",
            ),
            Scalar(
                "decimal_p19",
                "DECIMAL '-9999999999999999999'",
                "decimal(19, 0)",
                "-9999999999999999999",
            ),
            Scalar(
                "decimal_p38",
                "DECIMAL '99999999999999999999999999999999999999'",
                "decimal(38, 0)",
                "99999999999999999999999999999999999999",
            ),
            Scalar(
                "decimal_scale38",
                "CAST('0.12345678901234567890123456789012345678' AS DECIMAL(38,38))",
                "decimal(38, 38)",
                "0.12345678901234567890123456789012345678",
            ),
            Scalar(
                "decimal_max",
                "DECIMAL '999999999999999999999999999999.99999999'",
                "decimal(38, 8)",
                "999999999999999999999999999999.99999999",
            ),
            Scalar(
                "decimal_min",
                "DECIMAL '-999999999999999999999999999999.99999999'",
                "decimal(38, 8)",
                "-999999999999999999999999999999.99999999",
            ),
            Scalar("decimal_scale", "CAST(1 AS DECIMAL(10,4))", "decimal(10, 4)", "1.0000"),
            Scalar("decimal_zero", "CAST(0 AS DECIMAL(38,8))", "decimal(38, 8)", "0.00000000"),
        ],
        "text_binary": [
            Scalar("unicode_text", "CAST('Привет 😀 雪' AS VARCHAR)", "varchar", "Привет 😀 雪"),
            Scalar("empty_text", "CAST('' AS VARCHAR)", "varchar", ""),
            Scalar("padded_char", "CAST('a' AS CHAR(4))", "char(4)", "a   "),
            Scalar("unicode_char", "CAST('Я' AS CHAR(2))", "char(2)", "Я "),
            Scalar("date_like", "CAST('-2001-08-22' AS VARCHAR)", "varchar", "-2001-08-22"),
            Scalar(
                "timestamp_like",
                "CAST('2024-01-02 03:04:05.123456789012' AS VARCHAR)",
                "varchar",
                "2024-01-02 03:04:05.123456789012",
            ),
            Scalar("binary_like", "CAST('AP8=' AS VARCHAR)", "varchar", "AP8="),
            Scalar("empty_binary", "X''", "varbinary", {"base64": ""}),
            Scalar("bytes_binary", "X'00017F80FF'", "varbinary", {"base64": "AAF/gP8="}),
        ],
        "json_identifiers": [
            Scalar(
                "json_object",
                'JSON \'{"s":"-2001-08-22","n":9007199254740993}\'',
                "json",
                '{"s":"-2001-08-22","n":9007199254740993}',
            ),
            Scalar("json_string", "JSON '\"AP8=\"'", "json", '"AP8="'),
            Scalar("json_null", "JSON 'null'", "json", "null"),
            Scalar(
                "uuid_value",
                "UUID '123e4567-e89b-12d3-a456-426614174000'",
                "uuid",
                "123e4567-e89b-12d3-a456-426614174000",
            ),
            Scalar("ipv4", "IPADDRESS '192.0.2.1'", "ipaddress", "192.0.2.1"),
            Scalar("ipv6", "IPADDRESS '2001:db8::1'", "ipaddress", "2001:db8::1"),
        ],
        "date": [
            Scalar("negative_date", "DATE '-2001-08-22'", "date", "-2001-08-22"),
            Scalar("positive_date", "DATE '2024-02-29'", "date", "2024-02-29"),
            Scalar("year_zero", "DATE '0000-01-02'", "date", "0000-01-02"),
            Scalar("above_python", "DATE '10000-01-02'", "date", "+10000-01-02"),
        ],
        "time": [
            Scalar("time_zero", "TIME '00:00:00'", "time(0)", "00:00:00"),
            Scalar(
                "time_precise", "TIME '23:59:59.999999999999'", "time(12)", "23:59:59.999999999999"
            ),
            Scalar(
                "time_utc",
                "TIME '03:04:05.123456789012+00:00'",
                "time(12) with time zone",
                "03:04:05.123456789012+00:00",
            ),
            Scalar(
                "time_offset",
                "TIME '03:04:05.123456789012+05:30'",
                "time(12) with time zone",
                "03:04:05.123456789012+05:30",
            ),
        ],
        "timestamp": [
            Scalar(
                "timestamp_precise",
                "TIMESTAMP '2024-01-02 03:04:05.123456789012'",
                "timestamp(12)",
                "2024-01-02T03:04:05.123456789012",
            ),
            Scalar(
                "timestamp_upper",
                "TIMESTAMP '9999-12-31 23:59:59.999999999999'",
                "timestamp(12)",
                "9999-12-31T23:59:59.999999999999",
            ),
            Scalar(
                "timestamp_negative",
                "TIMESTAMP '-2001-08-22 03:04:05.123456789012'",
                "timestamp(12)",
                "-2001-08-22T03:04:05.123456789012",
            ),
            Scalar(
                "timestamp_above",
                "TIMESTAMP '10000-01-02 03:04:05.123456789012'",
                "timestamp(12)",
                "+10000-01-02T03:04:05.123456789012",
            ),
            Scalar(
                "timestamp_zero",
                "TIMESTAMP '0000-01-02 00:00:00'",
                "timestamp(0)",
                "0000-01-02T00:00:00",
            ),
        ],
        "timestamp_zones": [
            Scalar(
                "timestamp_utc",
                "TIMESTAMP '2024-01-02 03:04:05.123456789012 UTC'",
                "timestamp(12) with time zone",
                "2024-01-02T03:04:05.123456789012 UTC",
            ),
            Scalar(
                "timestamp_offset",
                "TIMESTAMP '2024-01-02 03:04:05.123456789012 +05:30'",
                "timestamp(12) with time zone",
                "2024-01-02T03:04:05.123456789012 +05:30",
            ),
            Scalar(
                "timestamp_region",
                "TIMESTAMP '2024-01-02 03:04:05.123456789012 Europe/Paris'",
                "timestamp(12) with time zone",
                "2024-01-02T03:04:05.123456789012 Europe/Paris",
            ),
        ],
        "interval": [
            Scalar("year", "INTERVAL '12' YEAR", "INTERVAL YEAR(2)", "12-0"),
            Scalar("month", "INTERVAL '15' MONTH", "INTERVAL MONTH(2)", "1-3"),
            Scalar(
                "year_month",
                "INTERVAL '-123-4' YEAR TO MONTH",
                "INTERVAL YEAR(3) TO MONTH",
                "-123-4",
            ),
            Scalar("day", "INTERVAL '12345' DAY", "INTERVAL DAY(5)", "12345 00:00:00"),
            Scalar("hour", "INTERVAL '123' HOUR", "INTERVAL HOUR(3)", "5 03:00:00"),
            Scalar("minute", "INTERVAL '7' MINUTE", "INTERVAL MINUTE(1)", "0 00:07:00"),
            Scalar(
                "second",
                "INTERVAL '1.123456789012' SECOND",
                "INTERVAL SECOND(1, 12)",
                "0 00:00:01.123456789012",
            ),
            Scalar(
                "day_hour", "INTERVAL '12 03' DAY TO HOUR", "INTERVAL DAY(2) TO HOUR", "12 03:00:00"
            ),
            Scalar(
                "day_minute",
                "INTERVAL '12 03:04' DAY TO MINUTE",
                "INTERVAL DAY(2) TO MINUTE",
                "12 03:04:00",
            ),
            Scalar(
                "day_second",
                "INTERVAL '-12 03:04:05.123456789012' DAY(2) TO SECOND(12)",
                "INTERVAL DAY(2) TO SECOND(12)",
                "-12 03:04:05.123456789012",
            ),
            Scalar(
                "hour_minute",
                "INTERVAL '37:42' HOUR TO MINUTE",
                "INTERVAL HOUR(2) TO MINUTE",
                "1 13:42:00",
            ),
            Scalar(
                "hour_second",
                "INTERVAL '37:42:05.123456789012' HOUR(2) TO SECOND(12)",
                "INTERVAL HOUR(2) TO SECOND(12)",
                "1 13:42:05.123456789012",
            ),
            Scalar(
                "minute_second",
                "INTERVAL '123:45.123456789012' MINUTE(3) TO SECOND(12)",
                "INTERVAL MINUTE(3) TO SECOND(12)",
                "0 02:03:45.123456789012",
            ),
            Scalar(
                "negative_pico",
                "INTERVAL '-0.000000000001' SECOND",
                "INTERVAL SECOND(1, 12)",
                "-0 00:00:00.000000000001",
            ),
        ],
        "typed_null": [
            Scalar(f"null_{name}", f"CAST(NULL AS {type_})", type_, None)
            for name, type_ in [
                ("boolean", "boolean"),
                ("tiny", "tinyint"),
                ("small", "smallint"),
                ("integer", "integer"),
                ("bigint", "bigint"),
                ("real", "real"),
                ("double", "double"),
                ("decimal", "decimal(38, 8)"),
                ("text", "varchar"),
                ("char", "char(4)"),
                ("binary", "varbinary"),
                ("json", "json"),
                ("uuid", "uuid"),
                ("ip", "ipaddress"),
                ("date", "date"),
                ("time", "time(12)"),
                ("time_zone", "time(12) with time zone"),
                ("timestamp", "timestamp(12)"),
                ("timestamp_zone", "timestamp(12) with time zone"),
            ]
        ]
        + [
            Scalar(
                "null_interval_year",
                "IF(false, INTERVAL '-123-4' YEAR TO MONTH, NULL)",
                "INTERVAL YEAR(3) TO MONTH",
                None,
            ),
            Scalar(
                "null_interval_day",
                "IF(false, INTERVAL '-12 03:04:05.123456789012' DAY(2) TO SECOND(12), NULL)",
                "INTERVAL DAY(2) TO SECOND(12)",
                None,
            ),
        ],
        **precision_groups(),
    }


def sql_for(cases: list[Scalar]) -> str:
    return "SELECT " + ", ".join(f'{case.expression} AS "{case.name}"' for case in cases)


def assert_payload(payload: dict[str, Any], cases: list[Scalar]) -> list[str]:
    """Check both JSON value and JSON kind, so true cannot satisfy integer 1."""
    failures: list[str] = []
    expected_columns = [{"name": case.name, "type": case.type_name} for case in cases]
    if payload.get("columns") != expected_columns:
        failures.append("column_metadata")
    expected_rows = [[case.value for case in cases]]
    # Canonical JSON comparison preserves int/bool/string distinctions, exact
    # integers, padding and code points. NaN JSON tokens are rejected as well.
    try:
        actual = json.dumps(payload.get("rows"), ensure_ascii=False, allow_nan=False)
        expected = json.dumps(expected_rows, ensure_ascii=False, allow_nan=False)
        if actual != expected:
            failures.append("exact_rows")
        json.dumps(payload, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError):
        failures.append("strict_json")
    if payload.get("row_count") != 1:
        failures.append("row_count")
    if payload.get("truncated") is not False:
        failures.append("unexpected_truncation")
    return failures


def safe_error(error: Any, state: dict[str, Any]) -> str:
    text = str(error)
    for key in ("password", "user", "runtime", "ca_bundle"):
        text = text.replace(str(state[key]), f"<{key}>")
    text = text.replace(f"127.0.0.1:{state['port']}", "<local-fixture>")
    return text[:2000]


def child_environment(state: dict[str, Any], profile: dict[str, str]) -> dict[str, str]:
    env = {
        key: value for key, value in os.environ.items() if not key.startswith(("TRINO_", "MCP_"))
    }
    env.update(
        {
            "TRINO_HOST": "127.0.0.1",
            "TRINO_PORT": str(state["port"]),
            "TRINO_HTTP_SCHEME": "https",
            "TRINO_USER": state["user"],
            "TRINO_PASSWORD": state["password"],
            "TRINO_CA_BUNDLE": state["ca_bundle"],
            "TRINO_CATALOG": "memory",
            "TRINO_SCHEMA": state["namespace"],
        }
    )
    env.update(profile)
    return env


async def run_mcp(state: dict[str, Any]) -> list[dict[str, Any]]:
    reports = []
    profiles = {
        "standard": {
            "TRINO_MAX_ROWS": "100",
            "TRINO_MAX_RESULT_BYTES": "100000",
            "TRINO_QUERY_TIMEOUT_SECONDS": "30",
            "TRINO_REQUEST_TIMEOUT_SECONDS": "10",
        },
        "bounded": {
            "TRINO_MAX_ROWS": "1",
            "TRINO_MAX_RESULT_BYTES": "8192",
            "TRINO_QUERY_TIMEOUT_SECONDS": "20",
            "TRINO_REQUEST_TIMEOUT_SECONDS": "5",
        },
    }
    for name, settings in profiles.items():
        profile: dict[str, Any] = {"profile": name, "settings": settings, "cases": []}
        with tempfile.TemporaryFile(mode="w+") as stderr:
            parameters = StdioServerParameters(
                command=sys.executable,
                args=["-m", "just_another_mcp_trino"],
                env=child_environment(state, settings),
                cwd=str(ROOT),
            )
            try:
                async with Client(
                    stdio_client(parameters, errlog=stderr), read_timeout_seconds=45, cache=None
                ) as client:
                    for group, cases in scalar_groups().items():
                        item: dict[str, Any] = {
                            "id": group,
                            "sql": sql_for(cases),
                            "expected_columns": [
                                {"name": c.name, "type": c.type_name} for c in cases
                            ],
                            "expected_rows": [[c.value for c in cases]],
                        }
                        start = time.monotonic()
                        try:
                            result = await client.call_tool("query", {"sql": item["sql"]})
                            item["seconds"] = round(time.monotonic() - start, 6)
                            item["mcp_is_error"] = result.is_error
                            if result.is_error:
                                item.update(
                                    status="failed",
                                    failures=["mcp_error"],
                                    error=safe_error(result.content, state),
                                )
                            elif result.structured_content is None:
                                item.update(
                                    status="failed", failures=["missing_structured_content"]
                                )
                            else:
                                item["actual"] = result.structured_content
                                item["failures"] = assert_payload(item["actual"], cases)
                                item["status"] = "failed" if item["failures"] else "verified-live"
                        except Exception as error:
                            item.update(
                                status="failed",
                                failures=["client_exception"],
                                error=safe_error(error, state),
                            )
                        profile["cases"].append(item)
            except Exception as error:
                profile["startup_error"] = safe_error(error, state)
        reports.append(profile)
    return reports


def raw_interval_reference(state: dict[str, Any]) -> dict[str, Any]:
    """Inventory stock-driver loss separately from the package's negotiated path."""
    cases = [
        Scalar(
            "second", "INTERVAL '1.123456789012' SECOND", "interval day to second", "0 00:00:01.123"
        ),
        Scalar(
            "day_second",
            "INTERVAL '-12 03:04:05.123456789012' DAY(2) TO SECOND(12)",
            "interval day to second",
            "-12 03:04:05.123",
        ),
        Scalar(
            "hour_minute",
            "INTERVAL '37:42' HOUR TO MINUTE",
            "interval day to second",
            "1 13:42:00.000",
        ),
    ]
    report: dict[str, Any] = {
        "scope": "stock official driver; raw mode; no PARAMETRIC_INTERVAL extension",
        "sql": sql_for(cases),
        "expected_rows": [[case.value for case in cases]],
        "expected_columns": [{"name": case.name, "type": case.type_name} for case in cases],
    }
    try:
        with (
            contextlib.closing(connection(state)) as conn,
            contextlib.closing(conn.cursor()) as cur,
        ):
            cur.execute(report["sql"])
            rows = cur.fetchall()
            columns = [{"name": col[0], "type": col[1]} for col in cur.description]
            report.update(actual_rows=rows, actual_columns=columns)
            report["status"] = (
                "verified-live"
                if rows == report["expected_rows"] and columns == report["expected_columns"]
                else "failed"
            )
    except Exception as error:
        report.update(status="failed", error=safe_error(error, state))
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime-dir", type=Path, default=DEFAULT_RUNTIME)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    try:
        if args.output is not None and args.output.exists():
            raise FixtureError("Output already exists; choose a new report filename")
        runtime = args.runtime_dir.resolve()
        state = read_state(runtime)
        fixture = check(state)
        report = {
            "scope": "MCP stdio -> official driver -> disposable localhost HTTPS Basic",
            "server_version": fixture["server_version"],
            "image": fixture["image"],
            "image_id": fixture["image_id"],
            "tls_verification": fixture["tls_verification"],
            "python": platform.python_version(),
            "trino_driver": importlib.metadata.version("trino"),
            "mcp_sdk": importlib.metadata.version("mcp"),
            "package": importlib.metadata.version("just-another-mcp-trino"),
            "stock_driver_reference": raw_interval_reference(state),
            "mcp_profiles": asyncio.run(run_mcp(state)),
            "limitations": [
                "SELECT-only scalar corpus; not write/session/auth-provider coverage",
                "Does not establish spooled-storage equivalence or nested type coverage",
                "No performance comparison is inferred from per-call timings",
            ],
        }
        cases = [case for profile in report["mcp_profiles"] for case in profile["cases"]]
        report["success"] = (
            len(cases) == 2 * len(scalar_groups())
            and all(c["status"] == "verified-live" for c in cases)
            and not any("startup_error" in p for p in report["mcp_profiles"])
            and report["stock_driver_reference"]["status"] == "verified-live"
        )
        output = args.output.resolve() if args.output else runtime / f"scalar-{time.time_ns()}.json"
        write_private(
            output, json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2) + "\n"
        )
        passed = sum(c["status"] == "verified-live" for c in cases)
        print(
            f"Scalar MCP corpus: {passed}/{len(cases)} groups passed; "
            f"stock reference {report['stock_driver_reference']['status']}"
        )
        for profile in report["mcp_profiles"]:
            if "startup_error" in profile:
                print(f"  {profile['profile']}: startup failed (see private report)")
            for case in profile["cases"]:
                if case["status"] != "verified-live":
                    print(f"  {profile['profile']}/{case['id']}: {', '.join(case['failures'])}")
        return 0 if report["success"] else 1
    except (FixtureError, OSError) as error:
        # FixtureError strings are intentionally safe; OS errors may expose paths.
        detail = str(error) if isinstance(error, FixtureError) else type(error).__name__
        print(f"Scalar fixture failed: {detail}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

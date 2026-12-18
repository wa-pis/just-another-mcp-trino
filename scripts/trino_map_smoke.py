#!/usr/bin/env python3
"""Проверить MAP через MCP и сохранить реальные JSON object pairs локального Trino.

Только SELECT в disposable fixture scripts/local_trino.py. Не читает .env.
Raw HTTP probes сохраняют пары до json.loads; это диагностика wire format,
а не альтернативный production driver. Параметры подключения берутся из state.
"""

from __future__ import annotations

import argparse
import asyncio
import importlib.metadata
import json
import platform
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import requests
from local_trino import DEFAULT_RUNTIME, FixtureError, check, read_state, write_private
from mcp import Client
from mcp.client.stdio import StdioServerParameters, stdio_client
from trino_scalar_smoke import ROOT, Scalar, assert_payload, child_environment, safe_error

ENCODING = "trino-object-value-to-string"
FIRST = "2024-01-02 03:04:05.123456789011"
SECOND = "2024-01-02 03:04:05.123456789012"


@dataclass(frozen=True)
class MapCase:
    id: str
    expression: str
    type_name: str | None = None
    value: Any = None
    error: str | None = None

    @property
    def sql(self) -> str:
        return f"SELECT {self.expression} AS value"


def tagged(type_name: str, raw: str) -> dict[str, str]:
    return {"trino_type": type_name, "encoding": ENCODING, "value": raw}


def entries(*pairs: list[Any]) -> dict[str, Any]:
    return {"entries": list(pairs)}


def map_cases() -> list[MapCase]:
    result = [
        MapCase(
            "varchar",
            "MAP(ARRAY[CAST('' AS VARCHAR),CAST('Привет 😀' AS VARCHAR)],ARRAY[X'',X'00FF'])",
            "map(varchar, varbinary)",
            {"": {"base64": ""}, "Привет 😀": {"base64": "AP8="}},
        ),
        MapCase(
            "char",
            "MAP(ARRAY[CAST('a' AS CHAR(3)),CAST('b' AS CHAR(3))],ARRAY[1,2])",
            "map(char(3), integer)",
            {"a  ": 1, "b  ": 2},
        ),
        MapCase(
            "boolean",
            "MAP(ARRAY[false,true],ARRAY[1,2])",
            "map(boolean, integer)",
            entries([False, 1], [True, 2]),
        ),
        MapCase(
            "decimal",
            "MAP(ARRAY[DECIMAL '123456789012345678901234567890.12345678',"
            "DECIMAL '-123456789012345678901234567890.12345678'],ARRAY[1,2])",
            "map(decimal(38, 8), integer)",
            entries(
                ["123456789012345678901234567890.12345678", 1],
                ["-123456789012345678901234567890.12345678", 2],
            ),
        ),
        MapCase(
            "binary",
            "MAP(ARRAY[X'',X'00FF',X'00017F80FF'],ARRAY[1,2,3])",
            "map(varbinary, integer)",
            entries([{"base64": ""}, 1], [{"base64": "AP8="}, 2], [{"base64": "AAF/gP8="}, 3]),
        ),
        MapCase(
            "json",
            "MAP(ARRAY[JSON '1',JSON '\"AP8=\"'],ARRAY[1,2])",
            "map(json, integer)",
            entries(["1", 1], ['"AP8="', 2]),
        ),
        MapCase(
            "number",
            "MAP(ARRAY[NUMBER '1.234567890123456789012345678901234567890123456789'],ARRAY[1])",
            "map(number, integer)",
            entries(["1.234567890123456789012345678901234567890123456789", 1]),
        ),
        MapCase(
            "uuid",
            "MAP(ARRAY[UUID '123e4567-e89b-12d3-a456-426614174000'],ARRAY[1])",
            "map(uuid, integer)",
            entries(["123e4567-e89b-12d3-a456-426614174000", 1]),
        ),
        MapCase(
            "ip",
            "MAP(ARRAY[IPADDRESS '192.0.2.1',IPADDRESS '2001:db8::1'],ARRAY[1,2])",
            "map(ipaddress, integer)",
            entries(["192.0.2.1", 1], ["2001:db8::1", 2]),
        ),
        MapCase(
            "date",
            "MAP(ARRAY[DATE '-2001-08-22',DATE '10000-01-02'],ARRAY[1,2])",
            "map(date, integer)",
            entries(["-2001-08-22", 1], ["+10000-01-02", 2]),
        ),
        MapCase(
            "time",
            "MAP(ARRAY[TIME '03:04:05.123456789011',TIME '03:04:05.123456789012'],ARRAY[1,2])",
            "map(time(12), integer)",
            entries(["03:04:05.123456789011", 1], ["03:04:05.123456789012", 2]),
        ),
        MapCase(
            "time_zone",
            "MAP(ARRAY[TIME '03:04:05.123456789011+05:30',"
            "TIME '03:04:05.123456789012+05:30'],ARRAY[1,2])",
            "map(time(12) with time zone, integer)",
            entries(["03:04:05.123456789011+05:30", 1], ["03:04:05.123456789012+05:30", 2]),
        ),
        MapCase(
            "timestamp",
            f"MAP(ARRAY[TIMESTAMP '{FIRST}',TIMESTAMP '{SECOND}'],ARRAY[1,2])",
            "map(timestamp(12), integer)",
            entries([FIRST.replace(" ", "T", 1), 1], [SECOND.replace(" ", "T", 1), 2]),
        ),
        MapCase(
            "timestamp_zone",
            f"MAP(ARRAY[TIMESTAMP '{FIRST} Europe/Paris',"
            f"TIMESTAMP '{SECOND} Europe/Paris'],ARRAY[1,2])",
            "map(timestamp(12) with time zone, integer)",
            entries(
                [FIRST.replace(" ", "T", 1) + " Europe/Paris", 1],
                [SECOND.replace(" ", "T", 1) + " Europe/Paris", 2],
            ),
        ),
        MapCase(
            "interval_year",
            "MAP(ARRAY[INTERVAL '-123-4' YEAR TO MONTH,INTERVAL '123-4' YEAR TO MONTH],ARRAY[1,2])",
            "map(INTERVAL YEAR(3) TO MONTH, integer)",
            entries(["-123-4", 1], ["123-4", 2]),
        ),
        MapCase(
            "interval_day",
            "MAP(ARRAY[INTERVAL '1.123456789011' SECOND,"
            "INTERVAL '1.123456789012' SECOND],ARRAY[1,2])",
            "map(INTERVAL SECOND(1, 12), integer)",
            entries(["0 00:00:01.123456789011", 1], ["0 00:00:01.123456789012", 2]),
        ),
        MapCase("null_map", "CAST(NULL AS MAP(integer,VARCHAR))", "map(integer, varchar)", None),
        MapCase(
            "empty_numeric_map",
            "CAST(map() AS MAP(integer,VARCHAR))",
            "map(integer, varchar)",
            entries(),
        ),
        MapCase(
            "empty_string_map",
            "CAST(map() AS MAP(VARCHAR,VARBINARY))",
            "map(varchar, varbinary)",
            {},
        ),
        MapCase(
            "null_empty_values",
            "MAP(ARRAY[1,2],ARRAY[CAST(NULL AS VARCHAR),CAST('' AS VARCHAR)])",
            "map(integer, varchar)",
            entries([1, None], [2, ""]),
        ),
        MapCase(
            "nested_maps",
            "MAP(ARRAY[1],ARRAY[MAP(ARRAY[false,true],ARRAY["
            f"ROW(X'00FF',TIMESTAMP '{SECOND}'),"
            "ROW(X'',TIMESTAMP '9999-12-31 23:59:59.999999999999')])])",
            "map(integer, map(boolean, row(varbinary, timestamp(12))))",
            entries(
                [
                    1,
                    entries(
                        [False, [{"base64": "AP8="}, SECOND.replace(" ", "T", 1)]],
                        [True, [{"base64": ""}, "9999-12-31T23:59:59.999999999999"]],
                    ),
                ]
            ),
        ),
        MapCase(
            "array_key",
            "MAP(ARRAY[ARRAY[1,2],ARRAY[3]],ARRAY[1,2])",
            "map(array(integer), integer)",
            entries([tagged("array(integer)", "[1, 2]"), 1], [tagged("array(integer)", "[3]"), 2]),
        ),
        MapCase(
            "row_key",
            "MAP(ARRAY[ROW(1,DATE '-2001-08-22')],ARRAY[1])",
            "map(row(integer, date), integer)",
            entries([tagged("row(integer, date)", "[1, -2001-08-22]"), 1]),
        ),
        MapCase(
            "map_key",
            "MAP(ARRAY[MAP(ARRAY[CAST('a' AS VARCHAR)],ARRAY[CAST('b' AS VARCHAR)])],ARRAY[1])",
            "map(map(varchar, varchar), integer)",
            entries([tagged("map(varchar, varchar)", "{a=b}"), 1]),
        ),
        MapCase(
            "array_collision",
            "MAP(ARRAY[ARRAY[CAST('a, b' AS VARCHAR)],"
            "ARRAY[CAST('a' AS VARCHAR),CAST('b' AS VARCHAR)]],ARRAY[1,2])",
            error="duplicate",
        ),
        MapCase(
            "row_collision",
            "MAP(ARRAY[ROW(CAST('a, b' AS VARCHAR),CAST('c' AS VARCHAR)),"
            "ROW(CAST('a' AS VARCHAR),CAST('b, c' AS VARCHAR))],ARRAY[1,2])",
            error="duplicate",
        ),
        MapCase(
            "map_collision",
            "MAP(ARRAY[MAP(ARRAY[CAST('a=b' AS VARCHAR)],"
            "ARRAY[CAST('c' AS VARCHAR)]),MAP(ARRAY[CAST('a' AS VARCHAR)],"
            "ARRAY[CAST('b=c' AS VARCHAR)])],ARRAY[1,2])",
            error="duplicate",
        ),
        MapCase(
            "null_key",
            "MAP(ARRAY[CAST(NULL AS VARCHAR)],ARRAY[1])",
            error="INVALID_FUNCTION_ARGUMENT",
        ),
        MapCase(
            "indeterminate_key",
            "MAP(ARRAY[ARRAY[CAST(NULL AS VARCHAR)]],ARRAY[1])",
            error="INVALID_FUNCTION_ARGUMENT",
        ),
        MapCase(
            "sql_duplicate_key", "MAP(ARRAY[1,1],ARRAY[1,2])", error="INVALID_FUNCTION_ARGUMENT"
        ),
        MapCase(
            "variant_key",
            "MAP(ARRAY[CAST(JSON '1' AS VARIANT)],ARRAY[1])",
            "map(variant, integer)",
            entries([tagged("variant", "Variant[basicType=PRIMITIVE, primitiveType=INT32]"), 1]),
        ),
        MapCase(
            "variant_collision",
            "MAP(ARRAY[CAST(JSON '1' AS VARIANT),CAST(JSON '2' AS VARIANT)],ARRAY[1,2])",
            error="duplicate",
        ),
    ]
    for kind, low, high in [
        ("tinyint", -128, 127),
        ("smallint", -32768, 32767),
        ("integer", -2147483648, 2147483647),
        ("bigint", -9223372036854775808, 9007199254740993),
    ]:
        result.append(
            MapCase(
                kind,
                f"MAP(ARRAY[{kind} '{low}',{kind} '{high}'],ARRAY[1,2])",
                f"map({kind}, integer)",
                entries([low, 1], [high, 2]),
            )
        )
    for kind in ("real", "double"):
        result.append(
            MapCase(
                kind,
                f"MAP(ARRAY[{kind} '-0.0',{kind} '1.5',"
                f"CAST(infinity() AS {kind}),CAST(-infinity() AS {kind}),"
                f"CAST(nan() AS {kind})],ARRAY[1,2,3,4,5])",
                f"map({kind}, integer)",
                entries([-0.0, 1], [1.5, 2], ["Infinity", 3], ["-Infinity", 4], ["NaN", 5]),
            )
        )
    for name, expression, type_name, raw in [
        ("geometry", "ST_Point(1,2)", "Geometry", "POINT (1 2)"),
        ("spherical", "to_spherical_geography(ST_Point(1,2))", "SphericalGeography", "POINT (1 2)"),
        ("color", "rgb(255,0,0)", "color", "#ff0000"),
        ("bing_tile", "bing_tile(1,2,3)", "BingTile", "BingTile{x=1, y=2, zoom_level=3}"),
    ]:
        result.append(
            MapCase(
                name,
                f"MAP(ARRAY[{expression}],ARRAY[1])",
                f"map({type_name}, integer)",
                entries([tagged(type_name, raw), 1]),
            )
        )
    for name, expression in [
        ("hll_unavailable", "approx_set(1)"),
        ("qdigest_unavailable", "qdigest_agg(CAST(1 AS BIGINT))"),
        ("tdigest_unavailable", "tdigest_agg(CAST(1 AS DOUBLE))"),
        ("setdigest_unavailable", "make_set_digest(1)"),
    ]:
        result.append(
            MapCase(name, f"MAP(ARRAY[{expression}],ARRAY[1])", error="FUNCTION_NOT_FOUND")
        )
    return result


class ObjectPairs(list[tuple[str, Any]]):
    """Retain repeated JSON object names for raw wire diagnostics."""


def pairs_value(value: Any) -> Any:
    if isinstance(value, ObjectPairs):
        return {"object_pairs": [[key, pairs_value(item)] for key, item in value]}
    if isinstance(value, list):
        return [pairs_value(item) for item in value]
    return value


def field(pairs: ObjectPairs, name: str) -> Any:
    return next((value for key, value in pairs if key == name), None)


def raw_wire_probes(state: dict[str, Any]) -> list[dict[str, Any]]:
    names = {
        "array_key",
        "row_key",
        "map_key",
        "array_collision",
        "row_collision",
        "map_collision",
        "variant_key",
        "variant_collision",
        "timestamp",
        "interval_day",
        "binary",
        "char",
        "indeterminate_key",
        "p4hll_unavailable",
    }
    origin = f"https://127.0.0.1:{state['port']}"
    reports = []
    with requests.Session() as session:
        session.trust_env = False
        session.verify = state["ca_bundle"]
        session.auth = (state["user"], state["password"])
        session.headers.update(
            {
                "X-Trino-User": state["user"],
                "X-Trino-Time-Zone": "UTC",
                "X-Trino-Client-Capabilities": (
                    "NUMBER,PARAMETRIC_DATETIME,SESSION_AUTHORIZATION,"
                    "PARAMETRIC_INTERVAL,VARIANT,VARIANT_BINARY"
                ),
            }
        )
        probe_cases = map_cases() + [
            MapCase(
                "p4hll_unavailable",
                "MAP(ARRAY[CAST(approx_set(1) AS P4HyperLogLog)],ARRAY[1])",
                error="FUNCTION_NOT_FOUND",
            )
        ]
        for case in probe_cases:
            if case.id not in names:
                continue
            sql = (
                f"SELECT {case.expression} AS value, cardinality({case.expression}) AS source_keys"
            )
            report: dict[str, Any] = {"id": case.id, "sql": sql, "pages": []}
            try:
                response = session.post(origin + "/v1/statement", data=sql.encode(), timeout=10)
                for _ in range(100):
                    response.raise_for_status()
                    payload = json.loads(response.text, object_pairs_hook=ObjectPairs)
                    if (columns := field(payload, "columns")) is not None:
                        report["columns"] = [
                            {"name": field(c, "name"), "type": field(c, "type")} for c in columns
                        ]
                    if (data := field(payload, "data")) is not None:
                        report["pages"].append(pairs_value(data))
                        # The default JSON reader is recorded separately to
                        # demonstrate its information loss for duplicate names.
                        report.setdefault("default_decoded_pages", []).append(
                            response.json()["data"]
                        )
                    if (error := field(payload, "error")) is not None:
                        report["native_error"] = {
                            "name": field(error, "errorName"),
                            "message": field(error, "message"),
                        }
                    next_uri = field(payload, "nextUri")
                    if next_uri is None:
                        break
                    parsed = urlsplit(next_uri)
                    if (
                        parsed.scheme != "https"
                        or parsed.netloc != urlsplit(origin).netloc
                        or not parsed.path.startswith("/v1/statement/")
                    ):
                        raise FixtureError("Raw probe refused a nextUri outside the local fixture")
                    response = session.get(next_uri, timeout=10)
                else:
                    raise FixtureError("Raw probe exceeded page bound")
                if case.id in {"indeterminate_key", "p4hll_unavailable"}:
                    expected_error = (
                        "FUNCTION_NOT_FOUND"
                        if case.id == "p4hll_unavailable"
                        else "INVALID_FUNCTION_ARGUMENT"
                    )
                    report["status"] = (
                        "not-available"
                        if report.get("native_error", {}).get("name") == expected_error
                        else "failed"
                    )
                    if case.id == "p4hll_unavailable":
                        report["mcp_read_policy_boundary"] = {
                            "status": "known-gap",
                            "observed_in_prior_mcp_run": "SQL is not a supported Trino read query.",
                            "reason": "P4HyperLogLog CAST is outside the SQLGlot read grammar",
                            "pending_task": "3.2 native full-mode forwarding",
                        }
                elif case.id.endswith("collision"):
                    rows = [row for page in report["pages"] for row in page]
                    pairs = rows[0][0]["object_pairs"] if rows else []
                    expected = {
                        "array_collision": "[a, b]",
                        "row_collision": "[a, b, c]",
                        "map_collision": "{a=b=c}",
                        "variant_collision": "Variant[basicType=PRIMITIVE, primitiveType=INT32]",
                    }[case.id]
                    report["status"] = (
                        "protocol-limited"
                        if rows and rows[0][1] == 2 and pairs == [[expected, 1], [expected, 2]]
                        else "failed"
                    )
                else:
                    report["status"] = (
                        "verified-live"
                        if report["pages"] and "native_error" not in report
                        else "failed"
                    )
            except Exception as error:
                report.update(status="failed", error=safe_error(error, state))
            reports.append(report)
    return reports


async def run_mcp(state: dict[str, Any]) -> list[dict[str, Any]]:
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
    reports = []
    for name, settings in profiles.items():
        profile: dict[str, Any] = {"profile": name, "settings": settings, "cases": []}
        with tempfile.TemporaryFile(mode="w+") as stderr:
            server = StdioServerParameters(
                command=sys.executable,
                args=["-m", "just_another_mcp_trino"],
                cwd=str(ROOT),
                env=child_environment(state, settings),
            )
            try:
                async with Client(
                    stdio_client(server, errlog=stderr), read_timeout_seconds=45, cache=None
                ) as client:
                    for case in map_cases():
                        report: dict[str, Any] = {
                            "id": case.id,
                            "sql": case.sql,
                            "expected_type": case.type_name,
                            "expected_value": case.value,
                            "expected_error": case.error,
                        }
                        try:
                            result = await client.call_tool("query", {"sql": case.sql})
                            report["mcp_is_error"] = result.is_error
                            if result.is_error:
                                report["error"] = safe_error(result.content, state)
                            if case.error:
                                correct = (
                                    result.is_error
                                    and case.error.lower() in report["error"].lower()
                                )
                                report["status"] = "verified-live" if correct else "failed"
                                if correct and case.error == "FUNCTION_NOT_FOUND":
                                    report["capability"] = (
                                        "not-available: key type is not comparable"
                                    )
                            elif result.is_error or result.structured_content is None:
                                report["status"] = "failed"
                            else:
                                report["actual"] = result.structured_content
                                report["failures"] = assert_payload(
                                    report["actual"],
                                    [Scalar("value", case.expression, case.type_name, case.value)],
                                )
                                report["status"] = (
                                    "failed" if report["failures"] else "verified-live"
                                )
                        except Exception as error:
                            report.update(status="failed", error=safe_error(error, state))
                        profile["cases"].append(report)
            except Exception as error:
                profile["startup_error"] = safe_error(error, state)
        reports.append(profile)
    return reports


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime-dir", type=Path, default=DEFAULT_RUNTIME)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--probe-only", action="store_true", help="Только raw HTTP диагностика")
    args = parser.parse_args()
    try:
        if args.output is not None and args.output.exists():
            raise FixtureError("Output already exists; choose a new report filename")
        runtime = args.runtime_dir.resolve()
        state = read_state(runtime)
        fixture = check(state)
        report: dict[str, Any] = {
            "scope": "MCP stdio -> official driver -> localhost HTTPS Basic; raw probes separate",
            "server_version": fixture["server_version"],
            "image": fixture["image"],
            "image_id": fixture["image_id"],
            "tls_verification": fixture["tls_verification"],
            "python": platform.python_version(),
            "trino_driver": importlib.metadata.version("trino"),
            "mcp_sdk": importlib.metadata.version("mcp"),
            "package": importlib.metadata.version("just-another-mcp-trino"),
            "composite_key_encoding": ENCODING,
            "official_source": "https://github.com/trinodb/trino/blob/484/core/trino-main/"
            "src/main/java/io/trino/server/protocol/JsonEncodingUtils.java",
            "raw_wire_probes": raw_wire_probes(state),
            "mcp_profiles": [] if args.probe_only else asyncio.run(run_mcp(state)),
            "limitations": [
                "Composite key raw tags preserve wire text, not semantic structure",
                "Duplicate wire names are explicit errors, not recoverable key decoding",
                "Direct JSON only; spooled storage and other versions are not certified",
            ],
        }
        cases = [case for profile in report["mcp_profiles"] for case in profile["cases"]]
        report["success"] = all(p["status"] != "failed" for p in report["raw_wire_probes"]) and (
            args.probe_only
            or (
                len(cases) == 2 * len(map_cases())
                and all(c["status"] == "verified-live" for c in cases)
                and all("startup_error" not in p for p in report["mcp_profiles"])
            )
        )
        output = args.output.resolve() if args.output else runtime / f"map-{time.time_ns()}.json"
        write_private(
            output, json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2) + "\n"
        )
        print(
            f"MAP MCP corpus: {sum(c['status'] == 'verified-live' for c in cases)}/"
            f"{len(cases)} passed; "
            f"raw probes {sum(p['status'] != 'failed' for p in report['raw_wire_probes'])}/"
            f"{len(report['raw_wire_probes'])} matched"
        )
        for profile in report["mcp_profiles"]:
            if "startup_error" in profile:
                print(f"  {profile['profile']}: startup failed (see private report)")
            for case in profile["cases"]:
                if case["status"] != "verified-live":
                    print(f"  {profile['profile']}/{case['id']}: failed (see private report)")
        return 0 if report["success"] else 1
    except (FixtureError, OSError) as error:
        detail = str(error) if isinstance(error, FixtureError) else type(error).__name__
        print(f"MAP fixture failed: {detail}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

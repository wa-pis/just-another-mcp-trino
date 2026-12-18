"""Verify native opaque constructors through MCP on an owned Trino 484 fixture."""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import sys
import uuid
from collections import Counter
from contextlib import closing
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path
from typing import Any

from local_trino import DEFAULT_RUNTIME, check, connection, read_state, write_private
from mcp import Client
from mcp.client.stdio import StdioServerParameters
from mcp.types import CallToolResult
from trino.exceptions import TrinoQueryError
from trino_mcp_session_state_smoke import CheckFailed, failure_label

_KDB = (
    '{"root":{"extent":{"xmin":0.0,"ymin":0.0,"xmax":1.0,"ymax":1.0},'
    '"leafId":0,"left":null,"right":null}}'
)
_KDB_RAW = {"root": {"extent": {"xmin": 0.0, "ymin": 0.0, "xmax": 1.0, "ymax": 1.0}, "leafId": 0}}
_VALUES = {
    "p4hyperloglog": (
        "P4HyperLogLog",
        "SELECT CAST(approx_set(x) AS P4HyperLogLog) AS value, "
        "CAST(NULL AS P4HyperLogLog) AS null_value FROM (VALUES BIGINT '1', BIGINT '2') t(x)",
    ),
    "kdbtree": (
        "KdbTree",
        f"SELECT CAST('{_KDB}' AS KdbTree) AS value, CAST(NULL AS KdbTree) AS null_value",
    ),
}
_P4_MAP = "SELECT MAP(ARRAY[CAST(approx_set(1) AS P4HyperLogLog)],ARRAY[1]) AS value"
_CONTROL = "SELECT 29 AS audit_control"
_POLICY_DENIAL = "SQL is not a supported Trino read query."


def mcp(state: dict[str, Any], source: str, *, full: bool = False) -> Client:
    env = {
        "TRINO_HOST": "127.0.0.1",
        "TRINO_PORT": str(state["port"]),
        "TRINO_USER": state["user"],
        "TRINO_PASSWORD": state["password"],
        "TRINO_HTTP_SCHEME": "https",
        "TRINO_CA_BUNDLE": state["ca_bundle"],
        "TRINO_SOURCE": source,
        "TRINO_TIMEZONE": "UTC",
        "TRINO_REQUEST_TIMEOUT_SECONDS": "5",
        "TRINO_QUERY_TIMEOUT_SECONDS": "20",
        "TRINO_RESULT_ENCODING": "direct",
        "NO_PROXY": "127.0.0.1,localhost",
        "no_proxy": "127.0.0.1,localhost",
    }
    if full:
        env["TRINO_ACCESS_MODE"] = "full"
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "just_another_mcp_trino"],
        cwd=str(Path(__file__).resolve().parents[1]),
        env=env,
    )
    return Client(params, read_timeout_seconds=25, cache=None)


def policy_denial(result: CallToolResult) -> bool:
    return result.is_error is True and any(
        item.type == "text" and _POLICY_DENIAL in item.text for item in result.content
    )


def native_values(state: dict[str, Any], sql: str) -> tuple[list[dict[str, str]], list[Any]]:
    with closing(connection(state)) as conn, closing(conn.cursor()) as cursor:
        cursor.execute(sql)
        rows = cursor.fetchall()
        return [{"name": col[0], "type": col[1]} for col in cursor.description], rows


async def run(state: dict[str, Any]) -> dict[str, bool]:
    checks: dict[str, bool] = {}

    def require(label: str, passed: bool) -> None:
        if not passed:
            raise CheckFailed(label)
        checks[label] = True

    source = "mcp-opaque-native-smoke-" + uuid.uuid4().hex
    full_source, default_source = source + "-full", source + "-default"
    async with mcp(state, full_source, full=True) as full, mcp(state, default_source) as default:
        for label, client, mode in (("full", full, "full"), ("default", default, "read-only")):
            caps = await client.call_tool("get_capabilities")
            require(
                label + "_mode",
                not caps.is_error and (caps.structured_content or {}).get("access_mode") == mode,
            )

        control = await default.call_tool("execute", {"sql": _CONTROL})
        require(
            "default_read_available",
            not control.is_error and (control.structured_content or {}).get("rows") == [[29]],
        )

        for label, (typename, sql) in _VALUES.items():
            raw_columns, raw_rows = native_values(state, sql)
            expected_columns = [
                {"name": name, "type": typename} for name in ("value", "null_value")
            ]
            require(label + "_native_type", raw_columns == expected_columns)
            raw = raw_rows[0][0]
            require(label + "_native_typed_null", raw_rows == [[raw, None]])
            require(
                label + "_raw_encoding",
                (
                    isinstance(raw, str) and bool(base64.b64decode(raw, validate=True))
                    if label == "p4hyperloglog"
                    else raw == _KDB_RAW
                ),
            )
            result = await full.call_tool("execute", {"sql": sql})
            payload = result.structured_content or {}
            require(
                label + "_full_exact",
                not result.is_error
                and payload.get("columns") == expected_columns
                and payload.get("rows") == raw_rows
                and payload.get("completion") == "completed"
                and payload.get("truncated") is False,
            )
            require(
                label + "_default_rejects",
                policy_denial(await default.call_tool("execute", {"sql": sql})),
            )
            require(
                label + "_legacy_rejects",
                policy_denial(await full.call_tool("query", {"sql": sql})),
            )

        try:
            native_values(state, _P4_MAP)
        except TrinoQueryError as error:
            require("p4_map_native_noncomparable", error.error_name == "FUNCTION_NOT_FOUND")
            error_code = error.error_code
        else:
            raise CheckFailed("p4_map_native_noncomparable")
        failure = await full.call_tool("execute", {"sql": _P4_MAP})
        error_result = failure.structured_content or {}
        require(
            "p4_map_full_native_error",
            failure.is_error is True
            and error_result.get("error_name") == "FUNCTION_NOT_FOUND"
            and error_result.get("error_code") == error_code
            and error_result.get("outcome") is None
            and bool(error_result.get("query_id")),
        )
        require(
            "p4_map_default_rejects",
            policy_denial(await default.call_tool("execute", {"sql": _P4_MAP})),
        )
        require(
            "p4_map_legacy_rejects", policy_denial(await full.call_tool("query", {"sql": _P4_MAP}))
        )

    with closing(connection(state)) as conn, closing(conn.cursor()) as cursor:
        cursor.execute(
            "SELECT source, query FROM system.runtime.queries WHERE source IN (?, ?)",
            [full_source, default_source],
        )
        observed = Counter((source, query) for source, query in cursor.fetchall())
    require(
        "coordinator_sql_matches_exact_submissions",
        observed
        == {
            (default_source, _CONTROL): 1,
            **{(full_source, sql): 1 for _, sql in _VALUES.values()},
            (full_source, _P4_MAP): 1,
        },
    )
    return checks


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime-dir", type=Path, default=DEFAULT_RUNTIME)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.output.exists():
            raise CheckFailed("output_must_be_new")
        state = read_state(args.runtime_dir.resolve())
        fixture = check(state)
        checks = asyncio.run(run(state))
        report = {
            "checked_at_utc": datetime.now(UTC).isoformat(),
            "trino_version": fixture["server_version"],
            "trino_driver": version("trino"),
            "mcp_sdk": version("mcp"),
            "transport": "real MCP stdio; owned loopback HTTPS Basic; direct JSON",
            "checks": checks,
            "full_native_queries": len(_VALUES) + 1,
            "expected_legacy_and_default_rejections": 2 * (len(_VALUES) + 1),
            "database_mutations": 0,
            "limitations": [
                "Native grammar is available via execute in full mode; the read-only parser "
                "intentionally rejects unsupported grammar before contacting Trino.",
                "P4HyperLogLog is not a comparable MAP key on Trino 484.",
                "Raw sketch bytes and KdbTree JSON are preserved; semantic decoding is untested.",
            ],
            "success": True,
        }
        args.output.parent.mkdir(exist_ok=True, parents=True)
        write_private(args.output, json.dumps(report, indent=2) + "\n")
        print(f"Native opaque MCP: {len(checks)}/{len(checks)} checks passed")
    except Exception as error:
        print(f"Native opaque MCP failed: {failure_label(error)}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

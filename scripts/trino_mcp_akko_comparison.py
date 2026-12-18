"""Compare the common read tools over MCP stdio against an owned Trino fixture."""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

from local_trino import check, read_state  # type: ignore[import-not-found]
from mcp import Client
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.types import CallToolResult

PROJECT = Path(__file__).resolve().parents[1]
AKKO_VERSION = "0.10.2"
CATALOG = "tpch"
SCHEMA = "tiny"
TABLE = {"catalog": CATALOG, "schema": SCHEMA, "table": "nation"}
MAX_BYTES = 8192
MAX_ROWS = 10
QUERY_TIMEOUT = 15
HTTP_TIMEOUT = 10
PRECISE = "2024-01-02T03:04:05.123456789012"
UPPER = "9999-12-31T23:59:59.999999999999"
DATE = "-2001-08-22"
SQL_CORPUS = {
    "select": "SELECT 1 AS value",
    "cte": "WITH sample(value) AS (VALUES 2, 3) SELECT sum(value) AS total FROM sample",
    "context": "SELECT current_catalog AS catalog, current_schema AS schema_name, "
    "current_timezone() AS zone",
    "numeric": "SELECT BIGINT '9007199254740993' AS large, DECIMAL '1234567890.0100' AS exact",
    "unicode_duplicate_names": "SELECT 'Привет 🌍' AS value, NULL AS value",
    "table_sample": "SELECT nationkey, name FROM tpch.tiny.nation ORDER BY nationkey LIMIT 5",
    "temporal": "SELECT DATE '-2001-08-22' AS day, "
    "TIMESTAMP '2024-01-02 03:04:05.123456789012' AS precise, "
    "TIMESTAMP '9999-12-31 23:59:59.999999999999' AS upper_value, "
    "TIMESTAMP '2024-01-02 03:04:05.123' AS short_value",
    "temporal_text": "SELECT CAST(DATE '-2001-08-22' AS VARCHAR) AS day, "
    "CAST(TIMESTAMP '9999-12-31 23:59:59.999999999999' AS VARCHAR) AS upper_value",
    "nested_temporal": "SELECT ARRAY[TIMESTAMP '2024-01-02 03:04:05.123456789012', NULL] AS a, "
    "CAST(ROW(DATE '-2001-08-22', TIMESTAMP '9999-12-31 23:59:59.999999999999') "
    "AS ROW(day DATE, moment TIMESTAMP(12))) AS r, "
    "MAP(ARRAY[DATE '-2001-08-22'], ARRAY[TIMESTAMP '2024-01-02 03:04:05.123456789012']) AS m, "
    "TIME '03:04:05.123456789012' AS t, "
    "TIMESTAMP '2024-01-02 03:04:05.123456789012 Europe/Paris' AS z",
    "binary_integer_map": "SELECT X'00FF' AS payload, MAP(ARRAY[1,2], ARRAY['one','two']) AS m",
    "row_limit": "SELECT n FROM UNNEST(sequence(1,100)) AS t(n) ORDER BY n",
    "byte_limit": "SELECT repeat('x',10000) AS oversized",
    "missing_table": "SELECT * FROM tpch.tiny.nonexistent_mcp_comparison_table",
    "multiple_statements": "SELECT 1; SELECT 2",
}
VERSIONS = {
    "ours": ("just_another_mcp_trino", "just-another-mcp-trino"),
    "akko": ("akko_mcp_trino", "akko-mcp-trino"),
}


class ComparisonError(RuntimeError):
    """The message contains only a case label and fixed diagnostic text."""


@dataclass
class Trial:
    server: str
    checks: list[str] = field(default_factory=list)
    calls: list[dict[str, str]] = field(default_factory=list)

    @property
    def ours(self) -> bool:
        return self.server == "ours"

    def require(self, label: str, condition: bool) -> None:
        if not condition:
            raise ComparisonError(f"{self.server}: {label}")
        self.checks.append(label)

    async def call(
        self, client: Client, case: str, tool: str, arguments: dict[str, Any]
    ) -> CallToolResult:
        self.calls.append({"case": case, "tool": tool})
        try:
            return await client.call_tool(tool, arguments)
        except Exception as error:
            raise ComparisonError(
                f"{self.server}: {case}.transport ({type(error).__name__})"
            ) from None

    def payload(self, result: CallToolResult) -> dict[str, Any]:
        if self.ours:
            return result.structured_content or {}
        if result.structured_content is not None:
            return {}
        for item in result.content:
            if item.type == "text":
                try:
                    value = json.loads(item.text, parse_float=Decimal)
                except ValueError:
                    continue
                if isinstance(value, dict):
                    return value
        return {}

    def success(self, case: str, result: CallToolResult) -> dict[str, Any]:
        payload = self.payload(result)
        self.require(
            f"{case}.success", not result.is_error and bool(payload) and "error" not in payload
        )
        return payload


def parameters(state: dict[str, Any], server: str, python: str) -> StdioServerParameters:
    env = {
        "TRINO_HOST": state["host"],
        "TRINO_PORT": str(state["port"]),
        "TRINO_USER": state["user"],
        "TRINO_PASSWORD": state["password"],
        "TRINO_HTTP_SCHEME": "https",
        "TRINO_CATALOG": CATALOG,
        "TRINO_MAX_ROWS": str(MAX_ROWS),
        "TRINO_QUERY_TIMEOUT_SECONDS": str(QUERY_TIMEOUT),
        "TRINO_REQUEST_TIMEOUT_SECONDS": str(HTTP_TIMEOUT),
        "NO_PROXY": "127.0.0.1,localhost",
        "no_proxy": "127.0.0.1,localhost",
        "TZ": "UTC",
    }
    if server == "ours":
        env.update(
            PYTHONPATH=str(PROJECT / "src"),
            TRINO_CA_BUNDLE=state["ca_bundle"],
            TRINO_MAX_RESULT_BYTES=str(MAX_BYTES),
            TRINO_TIMEZONE="UTC",
        )
    else:
        env.update(
            TRINO_VERIFY=state["ca_bundle"],
            TRINO_READ_ONLY="true",
            TRINO_IDENTITY_MODE="service",
            MCP_TRANSPORT="stdio",
            MCP_AUTH_ENABLED="false",
            MCP_AUTH_REQUIRED="false",
            MCP_EXTRA_READ_COMMANDS="EXPLAIN",
            MCP_MAX_RESULT_BYTES=str(MAX_BYTES),
            MCP_MAX_CELL_CHARS="1000000",
            MCP_CALL_TIMEOUT_SECONDS="30",
            MCP_LOG_LEVEL="WARNING",
            MCP_SDK_LOG_LEVEL="WARNING",
            MCP_OTEL="off",
        )
    return StdioServerParameters(
        command=python, args=["-m", VERSIONS[server][0]], cwd=state["runtime"], env=env
    )


def check_query(trial: Trial, case: str, payload: dict[str, Any]) -> None:
    rows = payload.get("rows")
    columns = payload.get("columns")
    trial.require(f"{case}.shape", isinstance(rows, list) and isinstance(columns, list))
    trial.require(f"{case}.row_count", payload.get("row_count") == len(rows))
    trial.require(
        f"{case}.column_metadata",
        all(
            isinstance(col.get("type"), str) and isinstance(col.get("name"), str)
            if isinstance(col, dict) and trial.ours
            else isinstance(col, str) and not trial.ours
            for col in columns
        ),
    )
    reason = (
        {"row_limit": "row_limit", "byte_limit": "byte_limit"}
        if trial.ours
        else {
            "row_limit": "rows",
            "byte_limit": "bytes",
        }
    )
    trial.require(f"{case}.truncated", payload.get("truncated") is (case in reason))
    reason_key = "truncation_reason" if trial.ours else "truncated_reason"
    trial.require(f"{case}.truncation_reason", payload.get(reason_key) == reason.get(case))
    if case == "numeric":
        trial.require(f"{case}.large_integer", len(rows) == 1 and rows[0][0] == 9007199254740993)
        trial.require(
            f"{case}.decimal_scale_and_value",
            str(rows[0][1]) == "1234567890.0100",
        )
        return
    if case == "unicode_duplicate_names":
        names = [col["name"] for col in columns] if trial.ours else columns
        trial.require(f"{case}.column_positions", names == ["value", "value"])

    expected = {
        "select": [[1]],
        "cte": [[5]],
        "context": [[CATALOG, None, "UTC"]],
        "unicode_duplicate_names": [["Привет 🌍", None]],
        "table_sample": [
            [0, "ALGERIA"],
            [1, "ARGENTINA"],
            [2, "BRAZIL"],
            [3, "CANADA"],
            [4, "EGYPT"],
        ],
        "temporal": [
            [
                DATE,
                PRECISE,
                UPPER,
                "2024-01-02T03:04:05.123" + ("" if trial.ours else "000"),
            ]
        ],
        "temporal_text": [[DATE, UPPER.replace("T", " ")]],
        "nested_temporal": [
            [
                [PRECISE, None],
                [DATE, UPPER],
                {"entries": [[DATE, PRECISE]]} if trial.ours else {DATE: PRECISE},
                "03:04:05.123456789012",
                PRECISE + (" Europe/Paris" if trial.ours else "+01:00"),
            ]
        ],
        "binary_integer_map": [
            [
                {"base64": "AP8="} if trial.ours else "00ff",
                {"entries": [[1, "one"], [2, "two"]]} if trial.ours else {"1": "one", "2": "two"},
            ]
        ],
        "row_limit": [[i] for i in range(1, MAX_ROWS + 1)],
        "byte_limit": [],
    }
    trial.require(f"{case}.values", rows == expected[case])


def check_error(trial: Trial, case: str, result: CallToolResult) -> None:
    if trial.ours:
        fragments = {
            "missing_table": "TABLE_NOT_FOUND",
            "multiple_statements": "one read query",
        }
        trial.require(f"{case}.mcp_error", result.is_error is True)
        trial.require(
            f"{case}.classification",
            any(
                item.type == "text" and fragments[case].lower() in item.text.lower()
                for item in result.content
            ),
        )
    else:
        payload = trial.payload(result)
        trial.require(f"{case}.mcp_error_flag_unset", result.is_error is False)
        trial.require(
            f"{case}.classification",
            isinstance(payload.get("error"), str)
            and payload.get("kind")
            == {"missing_table": "table", "multiple_statements": "read_only"}[case],
        )


async def exercise(state: dict[str, Any], server: str, python: str) -> dict[str, Any]:
    trial = Trial(server)
    # A child error may contain a DSN or query ID. Do not copy stderr or results into evidence.
    with tempfile.TemporaryFile(mode="w", encoding="utf-8") as errlog:
        transport = stdio_client(parameters(state, server, python), errlog=errlog)
        async with Client(transport, read_timeout_seconds=45, cache=None) as client:
            tools = {tool.name: tool for tool in (await client.list_tools()).tools}
            query_tool = "query" if trial.ours else "execute_query"
            explain_tool = "explain" if trial.ours else "explain_query"
            trial.require("query_tool.discovered", query_tool in tools)
            trial.require(
                "query_tool.output_schema", bool(tools[query_tool].output_schema) is trial.ours
            )
            tool_annotations = tools[query_tool].annotations
            trial.require(
                "query_tool.read_only", bool(tool_annotations and tool_annotations.read_only_hint)
            )

            for case, sql in SQL_CORPUS.items():
                result = await trial.call(client, case, query_tool, {"sql": sql})
                if case in {"missing_table", "multiple_statements"}:
                    check_error(trial, case, result)
                else:
                    check_query(trial, case, trial.success(case, result))

            for key, args, expected in (
                ("catalogs", {}, CATALOG),
                ("schemas", {"catalog": CATALOG}, SCHEMA),
                ("tables", {"catalog": CATALOG, "schema": SCHEMA}, TABLE["table"]),
            ):
                tool = f"list_{key}"
                result = await trial.call(client, tool, tool, args)
                payload = trial.success(tool, result)
                rows = payload["rows"] if trial.ours else payload[key]
                values = [row[0] for row in rows] if trial.ours else rows
                trial.require(f"{tool}.includes_fixture_value", expected in values)
                if key == "catalogs":
                    trial.require(f"{tool}.system_visibility", ("system" in values) is trial.ours)
                if key == "tables":
                    if trial.ours:
                        trial.require(
                            f"{tool}.table_types",
                            all(len(row) == 2 and isinstance(row[1], str) for row in rows),
                        )
                    else:
                        trial.require(
                            f"{tool}.names_only", all(isinstance(row, str) for row in rows)
                        )
                        trial.require(f"{tool}.pagination_field", "next_offset" in payload)

            result = await trial.call(client, "describe_table", "describe_table", TABLE)
            payload = trial.success("describe_table", result)
            trial.require(
                "describe_table.typed_columns",
                [row[:2] for row in payload["rows"]]
                == [
                    ["nationkey", "bigint"],
                    ["name", "varchar(25)"],
                    ["regionkey", "bigint"],
                    ["comment", "varchar(152)"],
                ],
            )

            result = await trial.call(
                client, "explain", explain_tool, {"sql": SQL_CORPUS["select"]}
            )
            payload = trial.success("explain", result)
            plan = payload["rows"][0][0] if trial.ours else payload.get("plan")
            trial.require("explain.plan", isinstance(plan, str) and "Output" in plan)

    return {
        "tools_list_calls": 1,
        "discovered_tools": sorted(tools),
        "mcp_tool_calls": len(trial.calls),
        "sql_tool_calls": len(SQL_CORPUS) + 1,
        "calls": trial.calls,
        "checks_passed": len(trial.checks),
        "passed_checks": trial.checks,
    }


def package_versions(python: str, server: str) -> dict[str, str]:
    script = (
        "import json, platform, sys; from importlib.metadata import version; "
        "print(json.dumps({'python': platform.python_version(), "
        "**{name: version(name) for name in sys.argv[1:]}}))"
    )
    command = [
        python,
        "-I",
        "-c",
        script,
        VERSIONS[server][1],
        "trino",
        "sqlglot",
        "mcp",
    ]
    result = subprocess.run(
        command, env={}, capture_output=True, text=True, timeout=15, check=False
    )
    if result.returncode:
        raise ComparisonError(f"{server}: required package version unavailable")
    return json.loads(result.stdout)


def verify_redaction(report: str, state: dict[str, Any]) -> None:
    user_pass = f"{state['user']}:{state['password']}".encode()
    forbidden = (
        state["user"],
        state["password"],
        base64.b64encode(user_pass).decode(),
        state["runtime"],
        state["ca_bundle"],
        state["container"],
        state["namespace"],
        state["host"],
        state["identity"],
    )
    if any(value in report for value in forbidden) or re.search(
        r"\b\d{8}_\d{6}_\d{5}_\w{5}\b", report
    ):
        raise ComparisonError("Fixture secret or identifier would enter evidence")


async def compare(args: argparse.Namespace) -> dict[str, Any]:
    state = read_state(args.runtime_dir.resolve())
    fixture = check(state)
    ours_python = str(Path(sys.executable).absolute())
    akko_python = str(args.akko_python.absolute())
    versions = {
        "ours": package_versions(ours_python, "ours"),
        "akko": package_versions(akko_python, "akko"),
    }
    if versions["akko"]["akko-mcp-trino"] != AKKO_VERSION:
        raise ComparisonError(f"Akko environment must be pinned to {AKKO_VERSION}")
    git = subprocess.run(
        ["git", "-C", str(PROJECT), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        timeout=10,
        check=True,
    )
    evidence = {
        "server_version": fixture["server_version"],
        "test_image": fixture["image"],
        "test_image_id": fixture["image_id"],
        "source_commit": git.stdout.strip(),
        "versions": versions,
        "context": {"catalog": CATALOG, "schema": None, "timezone": "UTC"},
        "connection": {
            "transport": "stdio",
            "trino_http": "https",
            "trino_auth": "basic",
            "same_credentials": True,
            "tls_verification": True,
        },
        "limits": {
            "rows": MAX_ROWS,
            "nominal_bytes": MAX_BYTES,
            "query_timeout_s": QUERY_TIMEOUT,
            "http_timeout_s": HTTP_TIMEOUT,
        },
        "timing_measurements": 0,
        "coordinator_sql_submissions_measured": False,
        "trials": {
            "ours": await exercise(state, "ours", ours_python),
            "akko": await exercise(state, "akko", akko_python),
        },
    }
    report = json.dumps(evidence, ensure_ascii=False, indent=2) + "\n"
    verify_redaction(report, state)
    args.output.write_text(report, encoding="utf-8")
    return evidence


def failure_label(error: Exception) -> str:
    if isinstance(error, ComparisonError):
        return str(error)
    if isinstance(error, ExceptionGroup):
        labels = (failure_label(cause) for cause in error.exceptions)
        return "; ".join(dict.fromkeys(labels))
    return type(error).__name__


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime-dir", required=True, type=Path)
    parser.add_argument("--akko-python", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    try:
        evidence = asyncio.run(compare(parser.parse_args()))
    except Exception as error:
        print(f"Comparison failed: {failure_label(error)}", file=sys.stderr)
        return 1
    for name, trial in evidence["trials"].items():
        print(f"{name}: {trial['checks_passed']} checks, {trial['mcp_tool_calls']} MCP calls")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

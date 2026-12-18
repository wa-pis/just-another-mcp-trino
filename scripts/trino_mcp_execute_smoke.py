"""Живые проверки публичного MCP execute на принадлежащем сценарию Trino 484."""

from __future__ import annotations

import argparse
import asyncio
import json
import platform
import re
import sys
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path
from typing import Any

from local_trino import DEFAULT_RUNTIME, FixtureError, check, connection, read_state
from mcp import Client
from mcp.client.stdio import StdioServerParameters
from mcp.types import CallToolResult

_ROOT = Path(__file__).resolve().parents[1]
_QUERY_ID = re.compile(r"\b\d{8}_\d{6}_\d{5}_[a-z0-9]{5}\b")
_LEGACY_INPUTS = {
    "list_catalogs": set(),
    "list_schemas": {"catalog"},
    "list_tables": {"catalog", "schema"},
    "describe_table": {"catalog", "schema", "table"},
    "query": {"sql", "max_rows"},
    "explain": {"sql"},
}
_LEGACY_OUTPUT = {
    "columns",
    "rows",
    "row_count",
    "truncated",
    "truncation_reason",
    "query_id",
    "stats",
    "duration_ms",
}
_EXECUTE_OUTPUT = _LEGACY_OUTPUT | {"update_type", "update_count", "warnings", "completion"}
_ERROR_FIELDS = {"message", "error_name", "error_code", "query_id", "outcome"}
_CAPABILITY_FIELDS = {
    "access_mode",
    "server_version",
    "trino_driver_version",
    "tested_trino_version",
    "statement_families",
    "supports_managed_sessions",
    "session_required_for_stateful_sql",
    "max_sql_length",
    "max_rows",
    "default_max_rows",
    "max_result_bytes",
    "request_timeout_seconds",
    "query_timeout_seconds",
    "max_concurrent_operations",
    "max_admitted_operations",
    "max_sessions",
    "max_sessions_per_client",
    "session_idle_ttl_seconds",
    "session_max_lifetime_seconds",
}
_READ_HINTS = {
    "readOnlyHint": True,
    "destructiveHint": False,
    "idempotentHint": True,
    "openWorldHint": True,
}
_EXECUTE_HINTS = {
    "readOnlyHint": False,
    "destructiveHint": True,
    "idempotentHint": False,
    "openWorldHint": True,
}
_CAPABILITY_HINTS = _READ_HINTS | {"openWorldHint": False}
_ROWS = [[1, "one"], [2, "O'Reilly"]]


class _ChecksFailed(Exception):
    """Зависимый сценарий остановлен после зафиксированного отказа."""


@asynccontextmanager
async def _stdio(state: dict[str, Any], *, full: bool) -> AsyncIterator[Client]:
    # Передаются только настройки стенда. Для проверки default переменная режима
    # намеренно отсутствует во втором subprocess, .env не читается.
    env = {
        "TRINO_HOST": "127.0.0.1",
        "TRINO_PORT": str(state["port"]),
        "TRINO_USER": state["user"],
        "TRINO_PASSWORD": state["password"],
        "TRINO_HTTP_SCHEME": "https",
        "TRINO_CA_BUNDLE": state["ca_bundle"],
        "TRINO_CATALOG": "memory",
        "TRINO_REQUEST_TIMEOUT_SECONDS": "5",
        "TRINO_QUERY_TIMEOUT_SECONDS": "20",
        "TRINO_MAX_ROWS": "10",
        "TRINO_MAX_RESULT_BYTES": "8192",
        "TRINO_MAX_SQL_LENGTH": "100000",
        "NO_PROXY": "127.0.0.1,localhost",
    }
    if full:
        env["TRINO_ACCESS_MODE"] = "full"
    params = StdioServerParameters(
        command=sys.executable, args=["-m", "just_another_mcp_trino"], cwd=str(_ROOT), env=env
    )
    async with Client(params, read_timeout_seconds=30, cache=None) as client:
        yield client


def _columns(content: dict[str, Any]) -> list[dict[str, Any]]:
    columns = content.get("columns")
    return columns if isinstance(columns, list) else []


def _safe_error(result: CallToolResult, content: dict[str, Any]) -> dict[str, Any]:
    return {
        "is_error": result.is_error,
        "structured_fields": sorted(content),
        "message_available": isinstance(content.get("message"), str) and bool(content["message"]),
        "error_name": content.get("error_name"),
        "error_code": content.get("error_code"),
        "query_id_available": bool(content.get("query_id")),
        "outcome": content.get("outcome"),
    }


class _Probe:
    def __init__(self, state: dict[str, Any]) -> None:
        self.state = state
        self.schema = "mcp_stdio_" + uuid.uuid4().hex
        self.table = f"memory.{self.schema}.events"
        self.ctas = f"memory.{self.schema}.ctas_rows"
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

    def schema_absent(self) -> bool:
        return not self.raw(
            "SELECT schema_name FROM memory.information_schema.schemata WHERE schema_name = ?",
            [self.schema],
        )

    def table_absent(self, table_name: str) -> bool:
        return not self.raw(
            "SELECT table_name FROM memory.information_schema.tables "
            "WHERE table_schema = ? AND table_name = ?",
            [self.schema, table_name],
        )

    def table_rows(self) -> list[list[Any]]:
        return self.raw(f"SELECT id, value FROM {self.table} ORDER BY id")

    def redact(self, value: Any) -> Any:
        if isinstance(value, str):
            return _QUERY_ID.sub("<query_id>", value.replace(self.schema, "<owned_schema>"))
        if isinstance(value, list):
            return [self.redact(item) for item in value]
        if isinstance(value, dict):
            return {key: self.redact(item) for key, item in value.items()}
        return value

    def finish(self, name: str, checks: dict[str, bool], **record: Any) -> None:
        passed = all(checks.values())
        self.cases.append(
            {
                "name": name,
                "status": "verified-live" if passed else "failed",
                "checks": checks,
                **self.redact(record),
            }
        )
        if not passed:
            raise _ChecksFailed

    def effect(self, label: str, passed: bool) -> None:
        record = self.cases[-1]
        record["checks"][label] = passed
        if not passed:
            record["status"] = "failed"
            raise _ChecksFailed

    async def surface(self, client: Client, mode: str) -> None:
        listed = await client.list_tools()
        tools = {tool.name: tool for tool in listed.tools}

        def hints(name: str) -> dict[str, Any]:
            annotations = tools[name].annotations
            return annotations.model_dump(by_alias=True, exclude_none=True) if annotations else {}

        def properties(name: str, *, output: bool) -> set[str]:
            schema = tools[name].output_schema if output else tools[name].input_schema
            return set((schema or {}).get("properties", {}))

        self.finish(
            f"tools_list_{mode}",
            {
                "expected_tools": set(tools)
                == set(_LEGACY_INPUTS)
                | {"execute", "get_capabilities", "open_session", "close_session"},
                "legacy_input_fields": all(
                    name in tools and properties(name, output=False) == fields
                    for name, fields in _LEGACY_INPUTS.items()
                ),
                "legacy_output_fields": all(
                    name in tools and properties(name, output=True) == _LEGACY_OUTPUT
                    for name in _LEGACY_INPUTS
                ),
                "legacy_read_annotations": all(
                    name in tools
                    and all(hints(name).get(key) is value for key, value in _READ_HINTS.items())
                    for name in _LEGACY_INPUTS
                ),
                "execute_input_fields": "execute" in tools
                and properties("execute", output=False)
                == {"sql", "parameters", "session_id", "max_rows"},
                "execute_output_fields": "execute" in tools
                and properties("execute", output=True) == _EXECUTE_OUTPUT,
                "execute_truthful_annotations": "execute" in tools
                and all(
                    hints("execute").get(key) is value for key, value in _EXECUTE_HINTS.items()
                ),
                "capabilities_output_fields": "get_capabilities" in tools
                and properties("get_capabilities", output=True) == _CAPABILITY_FIELDS,
                "local_readonly_capabilities_annotations": "get_capabilities" in tools
                and all(
                    hints("get_capabilities").get(key) is value
                    for key, value in _CAPABILITY_HINTS.items()
                ),
            },
            tools=sorted(tools),
            execute_annotations=hints("execute") if "execute" in tools else None,
            capabilities_annotations=hints("get_capabilities")
            if "get_capabilities" in tools
            else None,
        )
        result = await client.call_tool("get_capabilities", {})
        content = result.structured_content or {}
        serialized = json.dumps(content, ensure_ascii=False)
        sensitive = [self.state[key] for key in ("password", "user", "ca_bundle", "namespace")]
        no_secrets = not any(value and value in serialized for value in sensitive)
        self.finish(
            f"capabilities_{mode}",
            {
                "structured_success": bool(content) and not result.is_error,
                "capability_fields": set(content) == _CAPABILITY_FIELDS,
                "access_mode": content.get("access_mode") == mode,
                "configuration_limits": (
                    content.get("max_rows") == content.get("default_max_rows") == 10
                    and content.get("max_result_bytes") == 8192
                    and content.get("max_sql_length") == 100000
                    and content.get("request_timeout_seconds") == 5
                    and content.get("query_timeout_seconds") == 20
                    and content.get("max_concurrent_operations") == 40
                    and content.get("max_admitted_operations") == 80
                    and content.get("max_sessions") == 32
                    and content.get("max_sessions_per_client") == 8
                    and content.get("session_idle_ttl_seconds") == 300
                    and content.get("session_max_lifetime_seconds") == 3600
                ),
                "tested_trino_version": content.get("tested_trino_version") == "484",
                "supports_managed_sessions": content.get("supports_managed_sessions") is True,
                "stateful_sql_requires_session": (
                    content.get("session_required_for_stateful_sql") is True
                ),
                "fixture_secrets_absent": no_secrets,
            },
            capabilities=content if no_secrets else None,
        )

    async def sql(
        self,
        client: Client,
        name: str,
        sql: str,
        *,
        rows: list[list[Any]] | None = None,
        parameters: list[Any] | None = None,
        update_type: str | None = None,
        update_count: int | None = None,
        keep_rows: bool = True,
    ) -> dict[str, Any]:
        arguments: dict[str, Any] = {"sql": sql}
        if parameters is not None:
            arguments["parameters"] = parameters
        result = await client.call_tool("execute", arguments)
        content = result.structured_content or {}
        actual_rows = content.get("rows")
        self.finish(
            name,
            {
                "structured_success": bool(content) and not result.is_error,
                "statement_fields": set(content) == _EXECUTE_OUTPUT,
                "query_id_available": bool(content.get("query_id")),
                "completed": content.get("completion") == "completed",
                "not_truncated": content.get("truncated") is False,
                "no_truncation_reason": content.get("truncation_reason") is None,
                "update_type": content.get("update_type") == update_type,
                "update_count": content.get("update_count") == update_count,
                "no_fixture_warnings": content.get("warnings") == [],
                "exact_rows": isinstance(actual_rows, list)
                and (rows is None or actual_rows == rows),
                "returned_row_count": isinstance(actual_rows, list)
                and (content.get("row_count") == len(actual_rows)),
            },
            sql_template=sql,
            result={
                key: content.get(key)
                for key in (
                    "columns",
                    "row_count",
                    "update_type",
                    "update_count",
                    "warnings",
                    "completion",
                    "truncated",
                )
            }
            | ({"rows": actual_rows} if keep_rows else {"rows_omitted": True}),
            error=_safe_error(result, content) if result.is_error else None,
        )
        return content

    async def rejected(
        self,
        client: Client,
        name: str,
        sql: str,
        *,
        tool: str = "execute",
        error_name: str | None = None,
        error_code: int | None = None,
        has_query_id: bool = False,
    ) -> None:
        result = await client.call_tool(tool, {"sql": sql})
        content = result.structured_content or {}
        checks = {"mcp_is_error": result.is_error is True}
        if tool == "execute":
            checks.update(
                structured_error_fields=set(content) == _ERROR_FIELDS,
                nonempty_message=isinstance(content.get("message"), str)
                and bool(content["message"]),
                native_error_name=error_name is None or content.get("error_name") == error_name,
                native_error_code=content.get("error_code") == error_code,
                query_id_presence=bool(content.get("query_id")) is has_query_id,
            )
        self.finish(name, checks, sql_template=sql, error=_safe_error(result, content))

    async def kill_own_target(self, client: Client) -> None:
        target_conn = connection(self.state)
        target = target_conn.cursor()
        try:
            # Не читаем строки собственного TPCH query: его ограниченный
            # выходной буфер удерживает запрос активным, серверный срок — 20 с.
            target.execute("SELECT orderkey FROM tpch.sf1000.lineitem")
            query_id = target.query_id
            before = self.raw(
                "SELECT state FROM system.runtime.queries WHERE query_id = ?", [query_id]
            )
            if not query_id or before != [["RUNNING"]]:
                self.finish("owned_call_target_not_running", {"own_target_running": False})
            returned = await self.sql(
                client,
                "call_kill_own_query",
                "CALL system.runtime.kill_query(query_id => ?, message => ?)",
                parameters=[query_id, "disposable MCP acceptance"],
                rows=[],
                update_type="CALL",
            )
            self.effect(
                "native_call_metric_columns",
                _columns(returned)
                == [
                    {"name": "metric_name", "type": "varchar"},
                    {"name": "metric_value", "type": "bigint"},
                ],
            )
            after = self.raw(
                "SELECT state FROM system.runtime.queries WHERE query_id = ?", [query_id]
            )
            self.cases[-1]["target_states"] = {
                "before": "RUNNING",
                "after": after[0][0] if after else None,
            }
            self.effect("only_own_target_failed_after_call", after == [["FAILED"]])
        finally:
            try:
                target.close()
                target_conn.close()
                self.cleanup.append({"resource": "own_call_target", "status": "closed"})
            except Exception as error:
                self.cleanup.append(
                    {
                        "resource": "own_call_target",
                        "status": "failed",
                        "error": type(error).__name__,
                    }
                )

    def clean(self) -> None:
        if self.owns_schema:
            for name, sql in (
                ("owned_ctas", f"DROP TABLE IF EXISTS {self.ctas}"),
                ("owned_table", f"DROP TABLE IF EXISTS {self.table}"),
                ("owned_blocked_table", f"DROP TABLE IF EXISTS memory.{self.schema}.blocked_write"),
                ("owned_schema", f"DROP SCHEMA IF EXISTS memory.{self.schema}"),
            ):
                try:
                    self.raw(sql)
                    self.cleanup.append({"resource": name, "status": "removed"})
                except Exception as error:
                    self.cleanup.append(
                        {"resource": name, "status": "failed", "error": type(error).__name__}
                    )
        try:
            self.cleanup.append(
                {
                    "resource": "owned_namespace_absence",
                    "status": "verified" if self.schema_absent() else "failed",
                }
            )
        except Exception as error:
            self.cleanup.append(
                {
                    "resource": "owned_namespace_absence",
                    "status": "failed",
                    "error": type(error).__name__,
                }
            )


async def _corpus(probe: _Probe, full: Client, readonly: Client) -> None:
    await probe.surface(full, "full")
    await probe.surface(readonly, "read-only")
    legacy = await readonly.call_tool("query", {"sql": "SELECT 42 AS answer"})
    legacy_content = legacy.structured_content or {}
    probe.finish(
        "default_legacy_query",
        {
            "structured_success": bool(legacy_content) and not legacy.is_error,
            "legacy_result_fields": set(legacy_content) == _LEGACY_OUTPUT,
            "exact_rows": legacy_content.get("rows") == [[42]],
            "one_row": legacy_content.get("row_count") == 1,
        },
        rows=legacy_content.get("rows"),
        columns=legacy_content.get("columns"),
    )
    await probe.sql(readonly, "default_execute_select", "SELECT 42 AS answer", rows=[[42]])

    temporal = await probe.sql(
        full,
        "execute_exact_temporal_date_binary",
        "SELECT TIMESTAMP '2024-01-02 03:04:05.123456789012' AS precise, "
        "DATE '-2001-08-22' AS signed_date, X'00FF' AS payload",
        rows=[["2024-01-02T03:04:05.123456789012", "-2001-08-22", {"base64": "AP8="}]],
    )
    probe.effect(
        "exact_declared_types",
        _columns(temporal)
        == [
            {"name": "precise", "type": "timestamp(12)"},
            {"name": "signed_date", "type": "date"},
            {"name": "payload", "type": "varbinary"},
        ],
    )
    scopes = await probe.sql(full, "execute_show_catalogs", "SHOW CATALOGS")
    probe.effect(
        "expected_fixture_catalogs",
        {"memory", "system", "tpch"} <= {row[0] for row in scopes.get("rows", []) if row},
    )
    probe.owns_schema = True
    await probe.sql(
        full,
        "execute_create_schema",
        f"CREATE SCHEMA memory.{probe.schema}",
        rows=[],
        update_type="CREATE SCHEMA",
    )
    await probe.sql(
        full,
        "execute_create_table",
        f"CREATE TABLE {probe.table} (id bigint, value varchar)",
        rows=[],
        update_type="CREATE TABLE",
    )
    await probe.sql(
        full,
        "execute_show_tables",
        f"SHOW TABLES FROM memory.{probe.schema}",
        rows=[["events"]],
    )
    described = await probe.sql(full, "execute_describe", f"DESCRIBE {probe.table}")
    probe.effect(
        "described_names_and_types",
        [row[:2] for row in described.get("rows", [])] == [["id", "bigint"], ["value", "varchar"]],
    )
    plan = await probe.sql(
        full,
        "execute_explain",
        f"EXPLAIN (TYPE DISTRIBUTED) SELECT id FROM {probe.table}",
        keep_rows=False,
    )
    plan_rows = plan.get("rows", [])
    probe.effect(
        "nonempty_plan",
        len(plan_rows) == 1
        and bool(plan_rows[0])
        and isinstance(plan_rows[0][0], str)
        and bool(plan_rows[0][0].strip()),
    )
    await probe.sql(
        full,
        "execute_insert_zero",
        f"INSERT INTO {probe.table} SELECT CAST(0 AS bigint), CAST('zero' AS varchar) WHERE false",
        rows=[[0]],
        update_type="INSERT",
        update_count=0,
    )
    probe.effect("zero_affected_rows_verified_independently", probe.table_rows() == [])
    await probe.sql(
        full,
        "execute_insert_two_bound",
        f"INSERT INTO {probe.table} VALUES (?, ?), (?, ?)",
        parameters=[1, "one", 2, "O'Reilly"],
        rows=[[2]],
        update_type="INSERT",
        update_count=2,
    )
    probe.effect("two_affected_rows_verified_independently", probe.table_rows() == _ROWS)

    for name, sql in (
        ("update", f"UPDATE {probe.table} SET value = 'changed' WHERE id = 1"),
        ("delete", f"DELETE FROM {probe.table} WHERE id = 1"),
        (
            "merge",
            f"MERGE INTO {probe.table} AS t "
            "USING (VALUES (BIGINT '1', 'changed')) AS s(id, value) ON t.id = s.id "
            "WHEN MATCHED THEN UPDATE SET value = s.value",
        ),
    ):
        await probe.rejected(
            full,
            f"memory_{name}_not_supported",
            sql,
            error_name="NOT_SUPPORTED",
            error_code=13,
            has_query_id=True,
        )
        probe.effect("original_table_unchanged", probe.table_rows() == _ROWS)

    await probe.sql(
        full,
        "execute_ctas",
        f"CREATE TABLE {probe.ctas} AS SELECT id FROM {probe.table}",
        rows=[[2]],
        update_type="CREATE TABLE",
        update_count=2,
    )
    probe.effect(
        "ctas_data_verified_independently",
        probe.raw(f"SELECT id FROM {probe.ctas} ORDER BY id") == [[1], [2]],
    )
    await probe.sql(
        full,
        "execute_alter_add_column",
        f"ALTER TABLE {probe.ctas} ADD COLUMN note varchar",
        rows=[],
        update_type="ADD COLUMN",
    )
    probe.effect(
        "alter_column_verified_independently",
        probe.raw(f"SELECT id, note FROM {probe.ctas} ORDER BY id") == [[1, None], [2, None]],
    )
    await probe.sql(
        full,
        "execute_truncate",
        f"TRUNCATE TABLE {probe.ctas}",
        rows=[],
        update_type="TRUNCATE TABLE",
    )
    probe.effect(
        "truncate_effect_verified_independently",
        probe.raw(f"SELECT count(*) FROM {probe.ctas}") == [[0]],
    )
    await probe.kill_own_target(full)
    await probe.rejected(
        full,
        "execute_native_syntax_error",
        "SELEC 1",
        error_name="SYNTAX_ERROR",
        error_code=1,
        has_query_id=True,
    )
    blocked = f"CREATE TABLE memory.{probe.schema}.blocked_write (id bigint)"
    await probe.rejected(readonly, "default_execute_write_rejected", blocked)
    probe.effect("default_read_only_did_not_create_table", probe.table_absent("blocked_write"))
    await probe.rejected(full, "legacy_query_write_rejected_in_full", blocked, tool="query")
    probe.effect("legacy_query_did_not_create_table", probe.table_absent("blocked_write"))
    await probe.rejected(full, "full_stateful_sql_requires_session", f"USE memory.{probe.schema}")

    await probe.sql(
        full,
        "execute_drop_ctas",
        f"DROP TABLE {probe.ctas}",
        rows=[],
        update_type="DROP TABLE",
    )
    await probe.sql(
        full,
        "execute_drop_table",
        f"DROP TABLE {probe.table}",
        rows=[],
        update_type="DROP TABLE",
    )
    await probe.sql(
        full,
        "execute_drop_schema",
        f"DROP SCHEMA memory.{probe.schema}",
        rows=[],
        update_type="DROP SCHEMA",
    )
    probe.owns_schema = False


async def run(state: dict[str, Any]) -> dict[str, Any]:
    check(state)
    probe = _Probe(state)
    try:
        if not probe.schema_absent():
            raise FixtureError("Generated MCP namespace already exists.")
        async with _stdio(state, full=True) as full, _stdio(state, full=False) as readonly:
            await _corpus(probe, full, readonly)
    except _ChecksFailed:
        pass
    except Exception as error:
        probe.cases.append(
            {"name": "fixture_or_stdio", "status": "failed", "error": type(error).__name__}
        )
    finally:
        probe.clean()
    return {
        "tasks": ["3.4", "3.5"],
        "checked_at_utc": datetime.now(UTC).isoformat(),
        "execution_boundary": "public MCP tools over two real stdio subprocesses",
        "trino_version": "484",
        "driver_version": version("trino"),
        "package_version": version("just-another-mcp-trino"),
        "mcp_version": version("mcp"),
        "python_version": platform.python_version(),
        "environment": "owned disposable loopback Trino; verified HTTPS and Basic authentication",
        "modes": {"full": "explicit TRINO_ACCESS_MODE=full", "read-only": "startup default"},
        "limits": {"max_rows": 10, "max_result_bytes": 8192, "query_timeout_seconds": 20},
        "cases": probe.cases,
        "cleanup": probe.cleanup,
        "checks": {
            "passed": sum(sum(case.get("checks", {}).values()) for case in probe.cases),
            "total": sum(len(case.get("checks", {})) for case in probe.cases),
        },
        "success": bool(probe.cases)
        and all(case["status"] == "verified-live" for case in probe.cases)
        and all(item["status"] in {"removed", "closed", "verified"} for item in probe.cleanup),
        "not_claimed": [
            "Управляемые сессии, prepared state и транзакции через MCP",
            "Поддержка UPDATE/DELETE/MERGE коннектором Memory",
            "Все коннекторы, процедуры, версии или режимы авторизации",
            "Нагрузочная производительность, отмена MCP или безопасность повторов после сети",
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime-dir", type=Path, default=DEFAULT_RUNTIME)
    parser.add_argument(
        "--output", type=Path, default=Path("docs/evidence/mcp-execute-trino-484.json")
    )
    args = parser.parse_args()
    try:
        state = read_state(args.runtime_dir.resolve())
        report = asyncio.run(run(state))
        encoded = json.dumps(report, indent=2, ensure_ascii=False) + "\n"
        sensitive = [
            state[key] for key in ("password", "user", "namespace", "container", "ca_bundle")
        ] + [str(args.runtime_dir.resolve()), f"127.0.0.1:{state['port']}"]
        if (
            any(value and value in encoded for value in sensitive)
            or re.search(r"mcp_stdio_[0-9a-f]{32}", encoded)
            or _QUERY_ID.search(encoded)
        ):
            raise FixtureError("Report contains generated fixture identity or credentials.")
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(encoded)
    except Exception as error:
        print(f"MCP-проверка остановлена: {type(error).__name__}", file=sys.stderr)
        return 1
    print(
        f"MCP-проверка: {report['checks']['passed']}/{report['checks']['total']}; "
        f"случаев {len(report['cases'])}; success={report['success']}"
    )
    return 0 if report["success"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

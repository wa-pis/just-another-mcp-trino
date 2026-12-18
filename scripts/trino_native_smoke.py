"""Проверки внутреннего native execution на собственном одноразовом Trino 484.

Не вызывает публичные MCP-инструменты и не читает настройки внешней БД.
"""

from __future__ import annotations

import argparse
import json
import platform
import re
import sys
import uuid
from contextlib import AbstractContextManager
from datetime import UTC, date, datetime
from decimal import Decimal
from importlib.metadata import version
from pathlib import Path
from typing import Any
from unittest.mock import patch
from urllib.parse import urlsplit

from local_trino import DEFAULT_RUNTIME, FixtureError, check, connection, read_state
from requests.adapters import HTTPAdapter

from just_another_mcp_trino.client import ExecutionError, StatementResult
from just_another_mcp_trino.config import Settings
from just_another_mcp_trino.execution import StatementExecutor

_PRECISE = "2024-01-02T03:04:05.123456789012"
_DECIMAL = "12345678901234567890.123456789012345678"
_NATIVE = (
    "  -- Байты SQL, CRLF и внутренние ; сохраняются\r\n"
    "WITH FUNCTION answer()\n"
    "RETURNS BIGINT\n"
    "BEGIN\n"
    "  DECLARE result BIGINT DEFAULT 40;\n"
    "  SET result = result + 2;\n"
    "  RETURN result;\n"
    "END\n"
    "SELECT answer() AS answer,\n"
    "  TIMESTAMP '2024-01-02 03:04:05.123456789012' AS precise,\n"
    f"  DECIMAL '{_DECIMAL}' AS exact_decimal\n"
)


class _ChecksFailed(Exception):
    """Останавливает зависимые проверки после зафиксированного отказа."""


def _safe_error(error: Exception) -> dict[str, Any]:
    result: dict[str, Any] = {"class": type(error).__name__}
    if isinstance(error, ExecutionError):
        result.update(
            error_name=error.error_name,
            error_code=error.error_code,
            outcome=error.outcome,
            query_id_available=bool(error.query_id),
        )
    return result


class _Capture(AbstractContextManager["_Capture"]):
    """Прозрачно наблюдает публичный HTTPAdapter.send без записи headers/URL."""

    def __init__(self, port: int) -> None:
        self.port = port
        self.bodies: list[bytes] = []
        self._patch: Any = None

    def __enter__(self) -> _Capture:
        original = HTTPAdapter.send
        owner = self

        def send(adapter: HTTPAdapter, request: Any, **kwargs: Any) -> Any:
            target = urlsplit(request.url)
            if (
                request.method == "POST"
                and target.scheme == "https"
                and target.hostname == "127.0.0.1"
                and target.port == owner.port
                and target.path == "/v1/statement"
            ):
                body = request.body
                if isinstance(body, str):
                    owner.bodies.append(body.encode("utf-8"))
                elif isinstance(body, bytes):
                    owner.bodies.append(body)
                else:
                    raise TypeError("Unexpected statement request body")
            return original(adapter, request, **kwargs)

        self._patch = patch.object(HTTPAdapter, "send", send)
        self._patch.start()
        return self

    def __exit__(self, *args: Any) -> None:
        self._patch.stop()

    def observation(self, sql: str, *, bound: bool = False) -> dict[str, Any]:
        if not bound:
            checks = {
                "one_statement_post": len(self.bodies) == 1,
                "original_sql_exact_utf8": self.bodies == [sql.encode("utf-8")],
            }
            return {"statement_posts": len(self.bodies), "checks": checks}
        # Сравнение наблюдаемого wire wrapper — только проверка, не выполнение
        # SQL-интерполяции. Само связывание выполняет официальный драйвер.
        prefix = ("EXECUTE IMMEDIATE '" + sql.replace("'", "''") + "' USING ").encode()
        application = [body for body in self.bodies if body.startswith(prefix)]
        probes = [body for body in self.bodies if body == b"EXECUTE IMMEDIATE 'SELECT 1'"]
        return {
            "statement_posts": len(self.bodies),
            "driver_capability_probes": len(probes),
            "application_submissions": len(application),
            "checks": {
                "one_application_submission": len(application) == 1,
                "driver_execute_immediate_wrapper": bool(application),
                "only_application_and_driver_probe": (
                    len(application) + len(probes) == len(self.bodies)
                ),
                "at_most_one_capability_probe": len(probes) <= 1,
            },
        }


class _Probe:
    def __init__(self, state: dict[str, Any]) -> None:
        self.state = state
        self.schema = "mcp_native_" + uuid.uuid4().hex
        self.table = f"memory.{self.schema}.bound_rows"
        self.cases: list[dict[str, Any]] = []
        self.cleanup: list[dict[str, Any]] = []
        self.owns_schema = False
        self.full = StatementExecutor(self.settings("full"))
        self.read_only = StatementExecutor(self.settings("read-only"))

    def settings(self, mode: str) -> Settings:
        # Все поля заданы явно: .env и внешние TRINO_* не выбирают соединение.
        return Settings(
            _env_file=None,
            host="127.0.0.1",
            port=self.state["port"],
            user=self.state["user"],
            password=self.state["password"],
            http_scheme="https",
            ca_bundle=self.state["ca_bundle"],
            catalog="memory",
            schema=None,
            access_mode=mode,
            request_timeout_seconds=5,
            query_timeout_seconds=20,
            max_rows=10,
            max_result_bytes=8192,
            max_sql_length=100000,
        )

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

    def table_absent(self, name: str) -> bool:
        return not self.raw(
            "SELECT table_name FROM memory.information_schema.tables "
            "WHERE table_schema = ? AND table_name = ?",
            [self.schema, name],
        )

    def redact(self, value: Any) -> Any:
        if isinstance(value, str):
            return value.replace(self.schema, "<owned_schema>")
        if isinstance(value, list):
            return [self.redact(item) for item in value]
        if isinstance(value, dict):
            return {key: self.redact(item) for key, item in value.items()}
        return value

    def effect(self, label: str, passed: bool) -> None:
        record = self.cases[-1]
        record["checks"][label] = passed
        if not passed:
            record["status"] = "failed"
            raise _ChecksFailed

    def execute(
        self,
        name: str,
        sql: str,
        rows: list[list[Any]],
        names: list[str],
        *,
        parameters: list[Any] | None = None,
        update_type: str | None = None,
        update_count: int | None = None,
    ) -> StatementResult:
        record: dict[str, Any] = {"name": name, "sql_template": self.redact(sql)}
        capture = _Capture(self.state["port"])
        try:
            with capture:
                result = self.full.execute(sql, parameters=parameters, max_rows=10)
            observation = capture.observation(sql, bound=bool(parameters))
            actual = result.model_dump(mode="json")
            checks = {
                "completed": result.completion == "completed",
                "query_id_available": bool(result.query_id),
                "not_truncated": result.truncated is False,
                "exact_rows": result.rows == rows,
                "returned_row_count": result.row_count == len(rows),
                "column_names": [column.name for column in result.columns] == names,
                "native_update_type": result.update_type == update_type,
                "native_update_count": result.update_count == update_count,
                "no_fixture_warnings": result.warnings == [],
                **observation.pop("checks"),
            }
            record.update(
                status="verified-live" if all(checks.values()) else "failed",
                checks=checks,
                transport=observation,
                result=self.redact(
                    {
                        key: actual[key]
                        for key in (
                            "columns",
                            "rows",
                            "row_count",
                            "update_type",
                            "update_count",
                            "warnings",
                            "completion",
                            "truncated",
                        )
                    }
                ),
            )
            self.cases.append(record)
            if not all(checks.values()):
                raise _ChecksFailed
            return result
        except _ChecksFailed:
            raise
        except Exception as error:
            record.update(status="failed", error=_safe_error(error))
            self.cases.append(record)
            raise _ChecksFailed from None

    def reject(
        self,
        name: str,
        sql: str,
        *,
        policy: bool,
        executor: StatementExecutor | None = None,
    ) -> None:
        capture = _Capture(self.state["port"])
        caught: Exception | None = None
        try:
            with capture:
                (executor or self.full).execute(sql, max_rows=10)
        except Exception as error:
            caught = error
        checks = (
            {
                "policy_value_error": isinstance(caught, ValueError),
                "rejected_before_statement_post": capture.bodies == [],
            }
            if policy
            else {
                "coordinator_execution_error": isinstance(caught, ExecutionError),
                "native_syntax_error": (
                    isinstance(caught, ExecutionError) and caught.error_name == "SYNTAX_ERROR"
                ),
                "query_id_available": (
                    isinstance(caught, ExecutionError) and bool(caught.query_id)
                ),
                **capture.observation(sql).pop("checks"),
            }
        )
        self.cases.append(
            {
                "name": name,
                "sql_template": self.redact(sql),
                "status": "verified-live" if all(checks.values()) else "failed",
                "checks": checks,
                "statement_posts": len(capture.bodies),
                "error": _safe_error(caught) if caught is not None else None,
            }
        )
        if not all(checks.values()):
            raise _ChecksFailed

    def clean(self) -> None:
        if self.owns_schema:
            for label, sql in (
                ("owned_bound_table", f"DROP TABLE IF EXISTS {self.table}"),
                ("owned_batch_table", f"DROP TABLE IF EXISTS memory.{self.schema}.batch_forbidden"),
                (
                    "owned_readonly_table",
                    f"DROP TABLE IF EXISTS memory.{self.schema}.readonly_blocked",
                ),
                ("owned_schema", f"DROP SCHEMA IF EXISTS memory.{self.schema}"),
            ):
                try:
                    self.raw(sql)
                    self.cleanup.append({"resource": label, "status": "removed"})
                except Exception as error:
                    self.cleanup.append(
                        {"resource": label, "status": "failed", "error": _safe_error(error)}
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
                    "error": _safe_error(error),
                }
            )


def run(state: dict[str, Any]) -> dict[str, Any]:
    check(state)
    probe = _Probe(state)
    try:
        if not probe.schema_absent():
            raise FixtureError("Generated native namespace already exists.")
        probe.execute(
            "native_udf_exact_utf8_temporal_decimal",
            _NATIVE,
            [[42, _PRECISE, _DECIMAL]],
            ["answer", "precise", "exact_decimal"],
        )
        probe.owns_schema = True
        probe.execute(
            "native_create_schema",
            f"CREATE SCHEMA memory.{probe.schema}",
            [],
            [],
            update_type="CREATE SCHEMA",
        )
        probe.execute(
            "native_create_bound_table",
            f"CREATE TABLE {probe.table} (id bigint, value varchar)",
            [],
            [],
            update_type="CREATE TABLE",
        )
        quoted = f"O'Reilly'); DROP TABLE {probe.table}; --"
        parameters = [
            9007199254740993,
            1.25,
            Decimal(_DECIMAL),
            "-2001-08-22",
            "9999-12-31",
            date(2024, 2, 29),
            quoted,
            None,
        ]
        probe.execute(
            "driver_bound_scalar_values",
            "SELECT ? AS wide_integer, ? AS finite_double, ? AS exact_decimal, "
            "CAST(? AS DATE) AS negative_date, CAST(? AS DATE) AS upper_date, "
            "? AS python_date, ? AS quoted_text, CAST(? AS VARCHAR) AS null_value",
            [
                [
                    9007199254740993,
                    1.25,
                    _DECIMAL,
                    "-2001-08-22",
                    "9999-12-31",
                    "2024-02-29",
                    quoted,
                    None,
                ]
            ],
            [
                "wide_integer",
                "finite_double",
                "exact_decimal",
                "negative_date",
                "upper_date",
                "python_date",
                "quoted_text",
                "null_value",
            ],
            parameters=parameters,
        )
        probe.execute(
            "driver_bound_insert_injection_text",
            f"INSERT INTO {probe.table} VALUES (?, ?)",
            [[1]],
            ["rows"],
            parameters=[7, quoted],
            update_type="INSERT",
            update_count=1,
        )
        probe.effect(
            "independent_table_contains_only_bound_data",
            probe.raw(f"SELECT id, value FROM {probe.table}") == [[7, quoted]],
        )
        probe.execute(
            "native_stateless_execute_immediate",
            "EXECUTE IMMEDIATE 'SELECT ? AS answer' USING 42",
            [[42]],
            ["answer"],
        )
        probe.reject(
            "batch_rejected_without_first_statement_effect",
            f"CREATE TABLE memory.{probe.schema}.batch_forbidden (id bigint); "
            f"DROP TABLE memory.{probe.schema}.batch_forbidden",
            policy=False,
        )
        probe.effect("first_statement_table_absent", probe.table_absent("batch_forbidden"))
        blocked = f"CREATE TABLE memory.{probe.schema}.readonly_blocked (id bigint)"
        probe.reject(
            "readonly_create_rejected_prewire",
            blocked,
            policy=True,
            executor=probe.read_only,
        )
        probe.effect("readonly_table_absent", probe.table_absent("readonly_blocked"))
        probe.reject(
            "readonly_immediate_rejected_prewire",
            "EXECUTE IMMEDIATE '" + blocked.replace("'", "''") + "'",
            policy=True,
            executor=probe.read_only,
        )
        probe.effect("readonly_immediate_table_absent", probe.table_absent("readonly_blocked"))
        probe.reject(
            "full_stateless_use_rejected_prewire",
            f"USE memory.{probe.schema}",
            policy=True,
        )
        probe.execute(
            "native_drop_table",
            f"DROP TABLE {probe.table}",
            [],
            [],
            update_type="DROP TABLE",
        )
        probe.execute(
            "native_drop_schema",
            f"DROP SCHEMA memory.{probe.schema}",
            [],
            [],
            update_type="DROP SCHEMA",
        )
        probe.owns_schema = False
    except _ChecksFailed:
        pass
    except Exception as error:
        probe.cases.append(
            {"name": "fixture_or_effect", "status": "failed", "error": _safe_error(error)}
        )
    finally:
        probe.clean()
    passed = sum(sum(case.get("checks", {}).values()) for case in probe.cases)
    checks = sum(len(case.get("checks", {})) for case in probe.cases)
    return {
        "tasks": ["3.2", "3.3"],
        "checked_at_utc": datetime.now(UTC).isoformat(),
        "execution_boundary": "internal StatementExecutor.execute; no public MCP execute tool",
        "environment": "owned disposable Trino fixture; verified HTTPS and Basic authentication",
        "trino_version": "484",
        "driver_version": version("trino"),
        "package_version": version("just-another-mcp-trino"),
        "python_version": platform.python_version(),
        "access_mode": "full",
        "negative_control_mode": "read-only",
        "limits": {"max_rows": 10, "max_result_bytes": 8192, "query_timeout_seconds": 20},
        "transport_observation": (
            "Transparent public HTTPAdapter.send wrapper; only statement body equality/counts "
            "retained, no headers, URLs or generated identifiers."
        ),
        "cases": probe.cases,
        "cleanup": probe.cleanup,
        "checks": {"passed": passed, "total": checks},
        "success": bool(probe.cases)
        and all(
            case["status"] == "verified-live" and all(case.get("checks", {}).values())
            for case in probe.cases
        )
        and all(item["status"] in {"removed", "verified"} for item in probe.cleanup),
        "not_claimed": [
            "Публичный MCP execute и доступ к записи через него",
            "Сессии, транзакции и вложенный EXECUTE IMMEDIATE через внешний parameters",
            "Все типы параметров официального драйвера или все коннекторы",
            "Производительность, повторы после сетевых ошибок или новые режимы авторизации",
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime-dir", type=Path, default=DEFAULT_RUNTIME)
    parser.add_argument("--output", type=Path, default=Path("docs/evidence/native-trino-484.json"))
    args = parser.parse_args()
    try:
        state = read_state(args.runtime_dir.resolve())
        report = run(state)
        encoded = json.dumps(report, indent=2, ensure_ascii=False) + "\n"
        sensitive = [
            state[key] for key in ("password", "user", "namespace", "container", "ca_bundle")
        ] + [str(args.runtime_dir.resolve())]
        if any(value and value in encoded for value in sensitive) or re.search(
            r"mcp_native_[0-9a-f]{32}|\b\d{8}_\d{6}_\d{5}_[a-z0-9]{5}\b", encoded
        ):
            raise FixtureError("Report contains generated fixture identity or credentials.")
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(encoded)
    except Exception as error:
        print(f"Native-проверка остановлена: {type(error).__name__}", file=sys.stderr)
        return 1
    print(
        f"Native-проверка: {report['checks']['passed']}/{report['checks']['total']}; "
        f"случаев {len(report['cases'])}; success={report['success']}"
    )
    return 0 if report["success"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

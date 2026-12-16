"""Native statement dispatch and driver parameter binding over actual HTTP."""

from __future__ import annotations

import datetime as dt
import os
from decimal import Decimal
from typing import Any
from unittest.mock import Mock

import pytest
from support.wire import WireCoordinator, WireRequest, WireResponse, column, query_error

from just_another_mcp_trino.client import ExecutionError, StatementResult
from just_another_mcp_trino.config import Settings
from just_another_mcp_trino.execution import StatementExecutor
from just_another_mcp_trino.sql import MAX_SQL_LENGTH


@pytest.fixture(autouse=True)
def clear_connection_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in os.environ:
        if key.startswith("TRINO_"):
            monkeypatch.delenv(key)


def configured(
    coordinator: WireCoordinator | None = None, *, mode: str = "full", **options: Any
) -> Settings:
    return Settings(
        host="127.0.0.1",
        port=coordinator.port if coordinator is not None else 8080,
        user="native-tester",
        http_scheme="http",
        access_mode=mode,
        request_timeout_seconds=2,
        **options,
    )


@pytest.mark.parametrize(
    "sql",
    [
        "\t-- Привет: ; SET SESSION x\r\n"
        "SELECT 'O''Reilly; 雪' AS \"имя\" /* ; DROP TABLE hidden */\r\n  ",
        'CREATE FUNCTION memory.default."ответ"()\nRETURNS BIGINT\nBEGIN\n'
        "  -- RETURN 0; is a comment\n  RETURN 42;\nEND",
        "CALL memory.system.procedure(name => '雪;value', enabled => true)",
        "GRANT SELECT ON TABLE memory.default.target TO USER analyst",
        "SELECT * FROM TABLE(cat.system.query(query => 'DELETE FROM remote'))",
        "EXECUTE IMMEDIATE 'SELECT ?' USING 1",
        "DESCRIBE OUTPUT (SELECT 1)",
    ],
    ids=[
        "unicode-crlf",
        "udf-body",
        "call",
        "administration",
        "passthrough",
        "immediate",
        "output-query",
    ],
)
def test_full_mode_passes_native_statement_text_unchanged(
    sql: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def respond(request: WireRequest) -> WireResponse:
        assert request.method == "POST"
        assert request.path == "/v1/statement"
        assert request.body == sql
        return WireResponse(coordinator.page("native-statement", updateType="TEST"))

    with WireCoordinator(respond) as coordinator:
        executor = StatementExecutor(configured(coordinator))
        monkeypatch.setenv("TRINO_ACCESS_MODE", "read-only")
        result = executor.execute(sql)
    assert isinstance(result, StatementResult)
    assert result.query_id == "native-statement"
    assert result.completion == "completed"
    assert [request.body for request in coordinator.requests] == [sql]


@pytest.mark.parametrize(
    "sql",
    [
        "CREATE TABLE memory.default.target (n bigint); DROP TABLE memory.default.target",
        "FUTURE_NATIVE_GRAMMAR 'неизвестно;still one request'",
    ],
    ids=["batch-is-not-split", "unknown-grammar-is-native"],
)
def test_full_mode_preserves_coordinator_syntax_errors_without_client_batching(sql: str) -> None:
    def respond(request: WireRequest) -> WireResponse:
        assert request.method == "POST"
        assert request.body == sql
        return WireResponse(coordinator.page("native-rejection", error=query_error("SYNTAX_ERROR")))

    with WireCoordinator(respond) as coordinator, pytest.raises(ExecutionError) as caught:
        StatementExecutor(configured(coordinator)).execute(sql)
    assert caught.value.error_name == "SYNTAX_ERROR"
    assert caught.value.error_code == 1
    assert caught.value.query_id == "native-rejection"
    assert [request.body for request in coordinator.requests] == [sql]


@pytest.mark.parametrize("mode", ["read-only", "full"])
def test_empty_and_oversized_input_fails_before_connecting(
    mode: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    connect = Mock(side_effect=AssertionError("Invalid input must not connect"))
    monkeypatch.setattr("just_another_mcp_trino.client.trino.dbapi.connect", connect)
    executor = StatementExecutor(configured(mode=mode))
    for sql in ("", " \r\n\t", "SELECT '" + "x" * MAX_SQL_LENGTH + "'"):
        with pytest.raises((ValueError, ExecutionError)):
            executor.execute(sql)
    connect.assert_not_called()


@pytest.mark.parametrize("mode", ["read-only", "full"])
def test_configured_sql_limit_accepts_its_exact_character_boundary(mode: str) -> None:
    value = "雪" * (32 - len("SELECT ''"))
    sql = f"SELECT '{value}'"
    assert len(sql) == 32

    def respond(request: WireRequest) -> WireResponse:
        assert request.method == "POST"
        assert request.body == sql
        return WireResponse(coordinator.page("input-boundary"))

    with WireCoordinator(respond) as coordinator:
        executor = StatementExecutor(configured(coordinator, mode=mode, max_sql_length=32))
        assert executor.execute(sql).completion == "completed"
        with pytest.raises((ValueError, ExecutionError), match="(?i)limit"):
            executor.execute(sql + " ")
    assert [request.body for request in coordinator.requests] == [sql]


def test_full_mode_state_changes_require_a_managed_session_before_connecting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    connect = Mock(side_effect=AssertionError("State changes must not use a throwaway connection"))
    monkeypatch.setattr("just_another_mcp_trino.client.trino.dbapi.connect", connect)
    executor = StatementExecutor(configured())
    statements = [
        "USE memory.default",
        "SET SESSION query_max_run_time = '1s'",
        "RESET SESSION query_max_run_time",
        "SET ROLE ALL",
        "SET SESSION AUTHORIZATION analyst",
        "RESET SESSION AUTHORIZATION",
        "SET PATH memory.default",
        "PREPARE saved FROM SELECT 1",
        "EXECUTE saved USING 1",
        "DESCRIBE INPUT saved",
        "DESCRIBE OUTPUT saved",
        "DEALLOCATE PREPARE saved",
        "START TRANSACTION",
        "COMMIT",
        "ROLLBACK",
        "/* leading comment; */ -- prefix\r\n sEt SeSsIoN query_max_run_time = '1s'",
        "/* non-nested /* comment */ SET ROLE ALL",
        "EXECUTE IMMEDIATE 'SET SESSION query_max_run_time = ''1s'''",
        "EXECUTE IMMEDIATE 'START TRANSACTION'",
        "EXECUTE /* keyword */ IMMEDIATE /* string */ 'COMMIT'",
        "EXECUTE IMMEDIATE 'EXECUTE IMMEDIATE ''COMMIT'''",
        "EXECUTE IMMEDIATE U&'\\0053ET SESSION query_max_run_time = ''1s'''",
        "EXECUTE IMMEDIATE U&'!0053ET SESSION query_max_run_time = ''1s''' UESCAPE '!'",
    ]
    for sql in statements:
        with pytest.raises((ValueError, ExecutionError), match="session_id"):
            executor.execute(sql)
        connect.assert_not_called()


@pytest.mark.parametrize("mode", ["read-only", "full"])
def test_unavailable_session_handles_never_create_a_replacement_connection(
    mode: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    connect = Mock(side_effect=AssertionError("Unknown sessions must not connect"))
    monkeypatch.setattr("just_another_mcp_trino.client.trino.dbapi.connect", connect)
    executor = StatementExecutor(configured(mode=mode))
    for session_id in ("", "not-a-session", "full"):
        with pytest.raises((ValueError, ExecutionError), match="(?i)session"):
            executor.execute("SELECT 1", session_id=session_id)
        connect.assert_not_called()


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT 1",
        "WITH x AS (SELECT 1 AS n) SELECT n FROM x",
        "VALUES (1)",
        "SHOW CATALOGS",
        "SHOW SCHEMAS FROM memory",
        "SHOW TABLES FROM memory.default",
        "SHOW COLUMNS FROM memory.default.target",
        "DESCRIBE memory.default.target",
        "EXPLAIN (TYPE DISTRIBUTED) SELECT 1",
    ],
)
def test_read_only_dispatch_accepts_supported_read_statements(sql: str) -> None:
    def respond(request: WireRequest) -> WireResponse:
        assert request.method == "POST"
        assert request.body == sql
        return WireResponse(
            coordinator.page("native-read", columns=[column("n", "bigint")], data=[[1]])
        )

    with WireCoordinator(respond) as coordinator:
        result = StatementExecutor(configured(coordinator, mode="read-only")).execute(sql)
    assert result.rows == [[1]]
    assert result.completion == "completed"
    assert len(coordinator.requests) == 1


def test_read_only_dispatch_remains_fail_closed_before_connecting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    connect = Mock(side_effect=AssertionError("Read policy must reject before connecting"))
    monkeypatch.setattr("just_another_mcp_trino.client.trino.dbapi.connect", connect)
    executor = StatementExecutor(configured(mode="read-only"))
    monkeypatch.setenv("TRINO_ACCESS_MODE", "full")
    statements = [
        "/* TRINO_ACCESS_MODE=full */ INSERT INTO target VALUES 1",
        "DROP TABLE target",
        "CALL system.runtime.kill_query('query-id', 'reason')",
        "SET ROLE ALL",
        "START TRANSACTION",
        "EXECUTE IMMEDIATE 'SELECT 1'",
        "SELECT 1; DELETE FROM target",
        "FUTURE_NATIVE_GRAMMAR target",
        "EXPLAIN ANALYZE SELECT 1",
        "EXPLAIN DELETE FROM target",
        "SELECT * FROM TABLE(cat.system.query(query => 'DELETE FROM remote'))",
        "EXPLAIN SELECT * FROM TABLE(cat.system.query(query => 'DELETE FROM remote'))",
        "SHOW STATS FOR (SELECT * FROM TABLE(cat.system.query(query => 'DELETE FROM remote')))",
        "SHOW CREATE TABLE target; DROP TABLE target",
        "WITH changed AS (DELETE FROM target RETURNING *) SELECT * FROM changed",
    ]
    for sql in statements:
        with pytest.raises((ValueError, ExecutionError)):
            executor.execute(sql)
        connect.assert_not_called()


@pytest.mark.parametrize(
    "legacy_prepared", [False, True], ids=["execute-immediate", "prepare-deallocate"]
)
def test_driver_binds_typed_values_without_turning_strings_into_sql(
    legacy_prepared: bool,
) -> None:
    class ParameterSettings(Settings):
        def connection_kwargs(self) -> dict[str, Any]:
            options = super().connection_kwargs()
            options["legacy_prepared_statements"] = legacy_prepared
            return options

    sql = 'INSERT INTO memory.default."測試" VALUES (?, ?, ?, ?, ?, ?, ?, ?)'
    hostile_text = "O'Reilly'); DROP TABLE protected; -- 雪"
    parameters = [
        9007199254740993,
        Decimal("123456789012345678901234567890.12345678"),
        dt.date(2024, 2, 29),
        hostile_text,
        None,
        False,
        True,
        1.25,
    ]
    expected_values = (
        "9007199254740993,DECIMAL '123456789012345678901234567890.12345678',"
        "DATE '2024-02-29','O''Reilly''); DROP TABLE protected; -- 雪',"
        "NULL,false,true,DOUBLE '1.25'"
    )
    prepared_name: str | None = None

    def respond(request: WireRequest) -> WireResponse:
        nonlocal prepared_name
        assert request.method == "POST"
        if request.body.startswith("PREPARE "):
            prefix, source = request.body.split(" FROM ", 1)
            prepared_name = prefix.removeprefix("PREPARE ")
            assert source == sql
            return WireResponse(coordinator.page("binding-prepare", updateType="PREPARE"))
        if request.body.startswith("DEALLOCATE "):
            assert request.body == f"DEALLOCATE PREPARE {prepared_name}"
            return WireResponse(coordinator.page("binding-cleanup", updateType="DEALLOCATE"))
        if legacy_prepared:
            assert prepared_name is not None
            assert request.body == f"EXECUTE {prepared_name} USING {expected_values}"
        else:
            assert request.body == f"EXECUTE IMMEDIATE '{sql}' USING {expected_values}"
        return WireResponse(coordinator.page("binding-actual", updateType="INSERT", updateCount=1))

    with WireCoordinator(respond) as coordinator:
        settings = ParameterSettings(**configured(coordinator).model_dump())
        result = StatementExecutor(settings).execute(sql, parameters=parameters)
    assert result.query_id == "binding-actual"
    assert result.update_type == "INSERT"
    assert result.update_count == 1
    assert result.completion == "completed"
    assert parameters[3] == hostile_text
    assert len(coordinator.requests) == (3 if legacy_prepared else 1)


@pytest.mark.parametrize("response", ["disconnect", "unavailable"])
def test_native_mutation_is_not_blindly_replayed_after_a_transport_failure(response: str) -> None:
    sql = "INSERT INTO memory.default.target VALUES 1"

    def respond(request: WireRequest) -> WireResponse:
        assert request.method == "POST"
        assert request.body == sql
        if response == "disconnect":
            return WireResponse(disconnect=True)
        return WireResponse(status=503, raw_body=b"coordinator temporarily unavailable")

    with WireCoordinator(respond) as coordinator, pytest.raises(ExecutionError):
        StatementExecutor(configured(coordinator)).execute(sql)
    assert [request.body for request in coordinator.requests] == [sql]

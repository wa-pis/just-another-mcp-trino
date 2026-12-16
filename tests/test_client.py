"""Bounded fetching, JSON conversion, resource cleanup, and public errors."""

import json
import os
from datetime import UTC, date, datetime, time
from decimal import Decimal
from typing import Any
from unittest.mock import Mock
from uuid import UUID

import pytest
from requests import exceptions as request_errors
from trino.exceptions import TrinoAuthError, TrinoConnectionError, TrinoUserError

from just_another_mcp_trino.client import ExecutionError, TrinoClient
from just_another_mcp_trino.config import Settings


@pytest.fixture(autouse=True)
def clear_environment_and_freeze_time(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in os.environ:
        if key.startswith("TRINO_"):
            monkeypatch.delenv(key)
    monkeypatch.setattr("just_another_mcp_trino.client.time.monotonic", lambda: 10.0)


def settings(**overrides: Any) -> Settings:
    return Settings(host="trino.example.com", user="analyst", **overrides)


def mock_database(
    monkeypatch: pytest.MonkeyPatch,
    rows: list[list[Any]],
    columns: list[tuple[str, str]] | None = None,
) -> tuple[Mock, Mock, Mock]:
    cursor = Mock()
    cursor.description = [
        (name, type_, None, None, None, None, None)
        for name, type_ in (columns or [("value", "bigint")])
    ]
    cursor.query_id = "20261216_123456_00001_test"
    # Match the official driver's close(), which delegates to cancel().
    cursor.close.side_effect = cursor.cancel
    cursor.stats = {
        "state": "FINISHED",
        "processedRows": len(rows),
        "processedBytes": 256,
        "rootStage": {"subStages": []},
        "unknownMetric": "ignored",
    }
    cursor.fetchone.side_effect = [*rows, None]
    connection = Mock()
    connection.cursor.return_value = cursor
    factory = Mock(return_value=connection)
    monkeypatch.setattr("just_another_mcp_trino.client.trino.dbapi.connect", factory)
    return factory, connection, cursor


def test_complete_results_preserve_duplicate_column_names_and_use_own_connections(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    factory, connection, cursor = mock_database(
        monkeypatch, [[1, 2]], [("same", "bigint"), ("same", "bigint")]
    )
    client = TrinoClient(settings())
    first = client.execute("SELECT 1, 2")
    cursor.fetchone.side_effect = [[3, 4], None]
    second = client.execute("SELECT 3, 4")

    assert [column.name for column in first.columns] == ["same", "same"]
    assert [column.type for column in first.columns] == ["bigint", "bigint"]
    assert first.rows == [[1, 2]]
    assert second.rows == [[3, 4]]
    assert first.row_count == 1
    assert not first.truncated
    assert first.truncation_reason is None
    assert first.query_id == cursor.query_id
    assert first.stats == {"state": "FINISHED", "processedRows": 1, "processedBytes": 256}
    assert first.duration_ms == 0
    assert factory.call_count == connection.cursor.call_count == connection.close.call_count == 2
    assert cursor.close.call_count == 2
    assert cursor.cancel.call_count == 2
    assert factory.call_args.kwargs["max_attempts"] == 1
    cursor.fetchall.assert_not_called()


def test_row_limit_fetches_one_extra_and_cancels(monkeypatch: pytest.MonkeyPatch) -> None:
    _, connection, cursor = mock_database(monkeypatch, [[1], [2], [3], [4]])
    result = TrinoClient(settings()).execute("SELECT value", max_rows=2)

    assert result.rows == [[1], [2]]
    assert result.row_count == 2
    assert result.truncated
    assert result.truncation_reason == "row_limit"
    assert cursor.fetchone.call_count == 3
    cursor.cancel.assert_called_once()
    cursor.close.assert_called_once()
    connection.close.assert_called_once()


def test_exact_row_limit_is_not_marked_truncated(monkeypatch: pytest.MonkeyPatch) -> None:
    _, _, cursor = mock_database(monkeypatch, [[1], [2]])
    result = TrinoClient(settings(max_rows=2)).execute("SELECT value")
    assert not result.truncated
    assert result.row_count == 2
    assert cursor.fetchone.call_count == 3
    cursor.cancel.assert_called_once()


@pytest.mark.parametrize("limit", [True, False, 0, -1, 1001, 1.5, "2"])
def test_invalid_row_limit_is_rejected_before_connection(
    monkeypatch: pytest.MonkeyPatch, limit: Any
) -> None:
    factory, _, _ = mock_database(monkeypatch, [])
    with pytest.raises(ExecutionError, match="max_rows must be an integer"):
        TrinoClient(settings()).execute("SELECT 1", max_rows=limit)
    factory.assert_not_called()


def test_parameters_are_passed_to_dbapi(monkeypatch: pytest.MonkeyPatch) -> None:
    _, _, cursor = mock_database(monkeypatch, [["test"]])
    TrinoClient(settings()).execute("SELECT ?", parameters=["test"])
    cursor.execute.assert_called_once_with("SELECT ?", ["test"])


def test_json_conversion_preserves_precision_nested_values_and_nonstring_map_keys(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    precise = Decimal("123456789012345678901234567890.12345678")
    identifier = UUID("12345678-1234-5678-1234-567812345678")
    value = {
        "decimal": precise,
        "timestamp": datetime(2026, 12, 16, 11, 12, 13, tzinfo=UTC),
        "date": date(2026, 12, 16),
        "time": time(11, 12, 13),
        "binary": b"\x00\xff",
        "uuid": identifier,
        "nested": [(Decimal("0.000000000000000001"), None, True)],
        "map": {1: "integer", "1": "string", (2, 3): {False: "boolean"}},
        "special": [float("nan"), float("inf"), -float("inf")],
    }
    mock_database(monkeypatch, [[value]], [("value", "json")])
    result = TrinoClient(settings()).execute("SELECT value")

    assert result.rows == [
        [
            {
                "decimal": str(precise),
                "timestamp": "2026-12-16T11:12:13+00:00",
                "date": "2026-12-16",
                "time": "11:12:13",
                "binary": {"base64": "AP8="},
                "uuid": str(identifier),
                "nested": [["1E-18", None, True]],
                "map": {
                    "entries": [
                        [1, "integer"],
                        ["1", "string"],
                        [[2, 3], {"entries": [[False, "boolean"]]}],
                    ]
                },
                "special": ["NaN", "Infinity", "-Infinity"],
            }
        ]
    ]
    assert json.loads(result.model_dump_json())["rows"] == result.rows


@pytest.mark.parametrize("column_type", ["varchar", "varchar(100)", "char(100)", "json"])
def test_non_temporal_text_is_not_interpreted_as_dates_numbers_or_binary(
    monkeypatch: pytest.MonkeyPatch, column_type: str
) -> None:
    values = [
        "-2001-08-22",
        "2024-01-02 03:04:05.123456789012 UTC",
        "23:59:59.999999999999+05:30",
        "123456789012345678901234567890.12345678",
        "AP8=",
    ]
    mock_database(
        monkeypatch, [values], [(f"value_{index}", column_type) for index in range(len(values))]
    )

    result = TrinoClient(settings()).execute("SELECT text_values")

    assert result.rows == [values]
    assert json.loads(result.model_dump_json())["rows"] == [values]


def test_utf8_byte_limit_includes_metadata_and_cancels(monkeypatch: pytest.MonkeyPatch) -> None:
    _, _, cursor = mock_database(monkeypatch, [["я" * 180] for _ in range(10)])
    result = TrinoClient(settings(max_result_bytes=1024)).execute("SELECT value")

    assert result.truncated
    assert result.truncation_reason == "byte_limit"
    assert 0 < result.row_count < 10
    assert len(result.model_dump_json().encode("utf-8")) <= 1024
    assert cursor.fetchone.call_count == result.row_count + 1
    cursor.cancel.assert_called_once()


def test_result_exactly_at_byte_limit_is_complete(monkeypatch: pytest.MonkeyPatch) -> None:
    rows = [["value" * 40] for _ in range(8)]
    mock_database(monkeypatch, rows)
    full_result = TrinoClient(settings()).execute("SELECT value")
    exact_limit = len(full_result.model_dump_json().encode("utf-8"))
    assert exact_limit >= 1024
    mock_database(monkeypatch, rows)
    exact_result = TrinoClient(settings(max_result_bytes=exact_limit)).execute("SELECT value")
    assert exact_result == full_result


def test_large_metadata_returns_safe_error_and_closes_resources(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, connection, cursor = mock_database(monkeypatch, [], [("x" * 2000, "varchar")])
    with pytest.raises(ExecutionError, match="metadata exceeds TRINO_MAX_RESULT_BYTES"):
        TrinoClient(settings(max_result_bytes=1024)).execute("SELECT value")
    cursor.fetchone.assert_not_called()
    cursor.cancel.assert_called_once()
    cursor.close.assert_called_once()
    connection.close.assert_called_once()


def test_single_oversized_row_is_not_returned(monkeypatch: pytest.MonkeyPatch) -> None:
    _, _, cursor = mock_database(monkeypatch, [["x" * 10000]])
    result = TrinoClient(settings(max_result_bytes=1024)).execute("SELECT value")
    assert result.rows == []
    assert result.row_count == 0
    assert result.truncation_reason == "byte_limit"
    assert len(result.model_dump_json().encode("utf-8")) <= 1024
    cursor.cancel.assert_called_once()


def test_final_metadata_growth_is_included_in_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    _, _, cursor = mock_database(monkeypatch, [["x" * 180] for _ in range(10)])
    cursor.stats = {"state": "RUNNING"}

    def finish_with_larger_stats() -> None:
        cursor.stats = {"state": "FINISHED", "processedBytes": 10**200}

    remaining = iter([["x" * 180] for _ in range(4)])

    def fetchone() -> list[Any] | None:
        row = next(remaining, None)
        if row is None:
            finish_with_larger_stats()
        return row

    cursor.fetchone.side_effect = fetchone
    result = TrinoClient(settings(max_result_bytes=1024)).execute("SELECT value")
    assert len(result.model_dump_json().encode("utf-8")) <= 1024
    assert result.stats["processedBytes"] == 10**200
    assert result.row_count < 4
    assert result.truncated
    assert result.truncation_reason == "byte_limit"
    cursor.cancel.assert_called_once()


def test_query_error_keeps_diagnostics_but_redacts_password_and_bounds_length(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    secret = "unique-test-password"
    _, connection, cursor = mock_database(monkeypatch, [])
    cursor.execute.side_effect = TrinoUserError(
        {"errorName": "SYNTAX_ERROR", "message": f"bad token {secret} " + "x" * 3000},
        query_id="query-123",
    )
    with pytest.raises(ExecutionError) as caught:
        TrinoClient(settings(password=secret)).execute("bad sql")

    message = str(caught.value)
    assert "SYNTAX_ERROR" in message
    assert "query-123" in message
    assert "[redacted]" in message
    assert secret not in message
    assert len(message) <= 2000
    assert caught.value.__suppress_context__
    cursor.cancel.assert_called_once()
    cursor.close.assert_called_once()
    connection.close.assert_called_once()


@pytest.mark.parametrize(
    ("error", "public_message"),
    [
        (TrinoAuthError("secret-password"), "authentication failed"),
        (TrinoConnectionError("secret-password"), "Cannot connect"),
        (request_errors.SSLError("secret-password"), "TLS connection failed"),
        (request_errors.Timeout("secret-password"), "request timed out"),
        (request_errors.ConnectionError("secret-password"), "Cannot connect"),
        (request_errors.HTTPError("secret-password"), "HTTP request failed"),
        (RuntimeError("secret-password"), "execution failed"),
    ],
)
def test_connection_errors_are_safe(
    monkeypatch: pytest.MonkeyPatch, error: Exception, public_message: str
) -> None:
    factory, _, _ = mock_database(monkeypatch, [])
    factory.side_effect = error
    with pytest.raises(ExecutionError, match=public_message) as caught:
        TrinoClient(settings(password="secret-password")).execute("SELECT 1")
    assert "secret-password" not in str(caught.value)


def test_fetch_failure_cancels_and_cleanup_failures_do_not_mask_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, connection, cursor = mock_database(monkeypatch, [[1]])
    cursor.fetchone.side_effect = [[1], RuntimeError("sensitive internals")]
    cursor.cancel.side_effect = RuntimeError("cancel failed")
    connection.close.side_effect = RuntimeError("connection close failed")
    with pytest.raises(ExecutionError, match="execution failed") as caught:
        TrinoClient(settings()).execute("SELECT value")
    assert "sensitive internals" not in str(caught.value)
    cursor.cancel.assert_called_once()
    cursor.close.assert_called_once()
    connection.close.assert_called_once()


def test_cursor_creation_failure_closes_connection(monkeypatch: pytest.MonkeyPatch) -> None:
    _, connection, _ = mock_database(monkeypatch, [])
    connection.cursor.side_effect = RuntimeError("internal connection details")
    with pytest.raises(ExecutionError, match="execution failed"):
        TrinoClient(settings()).execute("SELECT 1")
    connection.close.assert_called_once()


def test_cleanup_failure_does_not_mask_success(monkeypatch: pytest.MonkeyPatch) -> None:
    _, connection, cursor = mock_database(monkeypatch, [[1]])
    cursor.close.side_effect = RuntimeError("cursor close failed")
    connection.close.side_effect = RuntimeError("connection close failed")
    assert TrinoClient(settings()).execute("SELECT 1").rows == [[1]]

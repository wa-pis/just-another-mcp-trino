"""Exact result budget boundaries over the official driver and local wire."""

from __future__ import annotations

import json
import os
from types import SimpleNamespace
from typing import Any

import pytest
from support.wire import WireCoordinator, WireRequest, WireResponse, column

from just_another_mcp_trino import client as client_module
from just_another_mcp_trino.client import ExecutionError, QueryResult, StatementResult, TrinoClient
from just_another_mcp_trino.config import Settings

_SELECT = "SELECT value FROM fixture"
_QUERY_ID = "budget-boundary"
_NEXT = f"/v1/statement/{_QUERY_ID}/1"
_LEGACY_FIELDS = {
    "columns",
    "rows",
    "row_count",
    "truncated",
    "truncation_reason",
    "query_id",
    "stats",
    "duration_ms",
}
_COLUMNS = [
    column(
        "雪",
        "varchar",
        {"rawType": "varchar", "arguments": [{"kind": "LONG", "value": 2_147_483_647}]},
    )
]
_ROW_VALUE = 'é雪🐈"\\\n' * 8


@pytest.fixture(autouse=True)
def deterministic_serialization(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in os.environ:
        if key.startswith("TRINO_"):
            monkeypatch.delenv(key)
    monkeypatch.setattr(client_module, "time", SimpleNamespace(monotonic=lambda: 10.0))


def configured(coordinator: WireCoordinator, budget: int = 65_536) -> TrinoClient:
    return TrinoClient(
        Settings(
            host="127.0.0.1",
            port=coordinator.port,
            user="budget-tester",
            http_scheme="http",
            request_timeout_seconds=2,
            max_result_bytes=budget,
        )
    )


def measure(result: QueryResult) -> int:
    compact = json.dumps(result.model_dump(mode="json"), ensure_ascii=False, separators=(",", ":"))
    serialized = compact.encode("utf-8")
    assert result.model_dump_json().encode("utf-8") == serialized
    assert len(serialized) > len(compact)
    return len(serialized)


def assert_limited(result: QueryResult, rows: list[list[Any]], budget: int) -> None:
    assert result.rows == rows
    assert result.row_count == len(rows)
    assert result.truncated is True
    assert result.truncation_reason == "byte_limit"
    assert measure(result) <= budget


@pytest.mark.parametrize("row_limit", [10, 100])
@pytest.mark.parametrize("detailed", [False, True], ids=["legacy", "execute"])
def test_utf8_exact_fit_and_one_byte_under_at_row_count_width_change(
    row_limit: int, detailed: bool
) -> None:
    # One extra row means row_limit itself adds metadata to the final payload.
    # The byte immediately below this final size must remove the entire last row.
    rows = [[f"{_ROW_VALUE}{i}"] for i in range(row_limit + 1)]
    native_warning = {"warningCode": {"code": 1, "name": "BUDGET"}, "message": "完了"}
    expected_rows = rows[:row_limit]

    def respond(request: WireRequest) -> WireResponse:
        assert (request.method, request.body) == ("POST", _SELECT)
        return WireResponse(
            coordinator.page(_QUERY_ID, columns=_COLUMNS, data=rows, warnings=[native_warning])
        )

    def run(budget: int = 65_536) -> QueryResult:
        client = configured(coordinator, budget)
        tool = client.execute_statement if detailed else client.execute
        return tool(_SELECT, max_rows=row_limit)

    with WireCoordinator(respond) as coordinator:
        baseline = run()
        assert baseline.rows == expected_rows
        assert baseline.row_count == row_limit
        assert baseline.truncated is True
        assert baseline.truncation_reason == "row_limit"
        if detailed:
            assert isinstance(baseline, StatementResult)
            assert baseline.completion == "completed"
            assert baseline.model_dump(mode="json")["warnings"] == [native_warning]
        else:
            assert set(baseline.model_dump()) == _LEGACY_FIELDS

        boundary = measure(baseline)
        assert run(boundary) == baseline
        assert_limited(run(boundary - 1), expected_rows[:-1], boundary - 1)
    assert [r.method for r in coordinator.requests] == ["POST"] * 3


@pytest.mark.parametrize("detailed", [False, True], ids=["legacy", "execute"])
def test_rechecks_exact_fit_after_reading_smaller_terminal_metadata(detailed: bool) -> None:
    rows = [[_ROW_VALUE * 8]]

    def respond(request: WireRequest) -> WireResponse:
        if request.method == "POST":
            assert request.body == _SELECT
            return WireResponse(
                coordinator.page(
                    _QUERY_ID,
                    columns=_COLUMNS,
                    data=rows,
                    next_path=_NEXT,
                    stats={"state": "WAITING_FOR_RESOURCES"},
                )
            )
        assert (request.method, request.path) == ("GET", _NEXT)
        return WireResponse(coordinator.page(_QUERY_ID))

    def run(budget: int = 65_536) -> QueryResult:
        client = configured(coordinator, budget)
        tool = client.execute_statement if detailed else client.execute
        return tool(_SELECT)

    with WireCoordinator(respond) as coordinator:
        baseline = run()
        assert baseline.rows == rows
        assert baseline.stats["state"] == "FINISHED"
        assert not baseline.truncated
        boundary = measure(baseline)
        assert run(boundary) == baseline
        less = run(boundary - 1)
        assert_limited(less, [], boundary - 1)
        if detailed:
            assert isinstance(less, StatementResult)
            assert less.completion == "completed"
    assert [r.method for r in coordinator.requests] == ["POST", "GET"] * 3


def test_late_unicode_warning_growth_at_exact_bytes_preserves_metadata() -> None:
    rows = [[f"{_ROW_VALUE * 2}{i}"] for i in range(8)]
    native_warning = {"warningCode": {"code": 12, "name": "LATE"}, "message": "雪🐈" * 100}

    def respond(request: WireRequest) -> WireResponse:
        if request.method == "POST":
            assert request.body == _SELECT
            return WireResponse(
                coordinator.page(_QUERY_ID, columns=_COLUMNS, data=rows, next_path=_NEXT)
            )
        assert (request.method, request.path) == ("GET", _NEXT)
        return WireResponse(coordinator.page(_QUERY_ID, warnings=[native_warning]))

    with WireCoordinator(respond) as coordinator:
        baseline = configured(coordinator).execute_statement(_SELECT)
        assert baseline.rows == rows
        assert baseline.completion == "completed"
        assert baseline.model_dump(mode="json")["warnings"] == [native_warning]
        boundary = measure(baseline)
        assert configured(coordinator, boundary).execute_statement(_SELECT) == baseline
        less = configured(coordinator, boundary - 1).execute_statement(_SELECT)
        assert_limited(less, rows[:-1], boundary - 1)
        assert less.model_dump(mode="json")["warnings"] == [native_warning]
        assert less.completion == "completed"
    assert [r.method for r in coordinator.requests] == ["POST", "GET"] * 3


def test_metadata_only_update_cannot_drop_warning_or_report_partial_success() -> None:
    sql = "INSERT INTO fixture SELECT 1 WHERE false"
    native_warning = {"warningCode": {"code": 15, "name": "LARGE"}, "message": "雪🐈" * 150}

    def respond(request: WireRequest) -> WireResponse:
        if request.method == "POST":
            assert request.body == sql
            return WireResponse(
                coordinator.page(_QUERY_ID, updateType="INSERT", updateCount=0, next_path=_NEXT)
            )
        assert (request.method, request.path) == ("GET", _NEXT)
        return WireResponse(coordinator.page(_QUERY_ID, warnings=[native_warning]))

    with WireCoordinator(respond) as coordinator:
        baseline = configured(coordinator).execute_statement(sql)
        assert baseline.rows == []
        assert baseline.row_count == 0
        assert (baseline.update_type, baseline.update_count) == ("INSERT", 0)
        assert baseline.model_dump(mode="json")["warnings"] == [native_warning]
        assert baseline.completion == "completed"
        assert not baseline.truncated
        boundary = measure(baseline)
        assert configured(coordinator, boundary).execute_statement(sql) == baseline
        with pytest.raises(
            ExecutionError, match="metadata exceeds TRINO_MAX_RESULT_BYTES"
        ) as error:
            configured(coordinator, boundary - 1).execute_statement(sql)
        assert error.value.error_name == "TRINO_RESULT_LIMIT"
        assert error.value.query_id == _QUERY_ID
        assert error.value.outcome is None
    assert [r.method for r in coordinator.requests] == ["POST", "GET"] * 3

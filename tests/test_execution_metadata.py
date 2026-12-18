"""Coordinator execution facts stay typed, isolated and terminal-proof based."""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import FrozenInstanceError
from typing import Any

import pytest
from pydantic import ValidationError

from just_another_mcp_trino.execution_metadata import (
    ExecutionMetadata,
    ExecutionMetadataTracker,
    QueryWarning,
    WarningCode,
)
from just_another_mcp_trino.result_protocol import ResultEncodingError


def warning(
    code: int = 1, name: str = "TEST_WARNING", message: str = "test warning"
) -> dict[str, Any]:
    return {"warningCode": {"code": code, "name": name}, "message": message}


def test_unknown_query_snapshots_are_detached_unconfirmed_defaults() -> None:
    tracker = ExecutionMetadataTracker()
    assert tracker.snapshot(None) == ExecutionMetadata()
    assert tracker.snapshot("missing") == ExecutionMetadata(query_id="missing")
    assert tracker.snapshot("missing") is not tracker.snapshot("missing")
    with pytest.raises(FrozenInstanceError):
        tracker.snapshot("missing").completion = "completed"  # type: ignore[misc]


def test_native_warning_models_are_immutable_and_serialize_native_field_names() -> None:
    model = QueryWarning(
        warningCode=WarningCode(code=1, name="TEST_WARNING"), message="test warning"
    )
    assert json.loads(model.model_dump_json()) == warning()
    with pytest.raises(ValidationError):
        model.message = "changed"
    with pytest.raises(ValidationError):
        model.warningCode.name = "changed"


@pytest.mark.parametrize("count", [0, 3, None])
def test_update_count_is_nullable_and_never_derived_from_rows(count: int | None) -> None:
    tracker = ExecutionMetadataTracker()
    tracker.observe({"id": "query", "updateType": "INSERT", "updateCount": count, "data": [[99]]})
    assert tracker.snapshot("query") == ExecutionMetadata(
        query_id="query", update_type="INSERT", update_count=count, completion="completed"
    )


def test_absent_update_fields_retain_values_but_explicit_nulls_clear_them() -> None:
    tracker = ExecutionMetadataTracker()
    tracker.observe({"id": "query", "updateType": "INSERT", "updateCount": 0, "nextUri": "next"})
    tracker.observe({"id": "query", "nextUri": "last"})
    assert tracker.snapshot("query").update_type == "INSERT"
    assert tracker.snapshot("query").update_count == 0
    tracker.observe({"id": "query", "updateType": None, "updateCount": None})
    assert tracker.snapshot("query").update_type is None
    assert tracker.snapshot("query").update_count is None
    assert tracker.snapshot("query").completion == "completed"


def test_last_present_update_count_is_authoritative() -> None:
    tracker = ExecutionMetadataTracker()
    tracker.observe({"id": "query", "updateCount": 0, "nextUri": "next"})
    tracker.observe({"id": "query", "updateCount": 7})
    assert tracker.snapshot("query").update_count == 7


def test_warnings_merge_cumulative_snapshots_and_deltas_without_duplicate_facts() -> None:
    tracker = ExecutionMetadataTracker()
    first = warning()
    late = warning(2, "LATE", "late warning")
    same_code_different_message = warning(message="another warning")
    same_code_different_name = warning(name="OTHER")
    tracker.observe({"id": "query", "warnings": [first], "nextUri": "next"})
    tracker.observe({"id": "query", "warnings": [first, late, first], "nextUri": "next"})
    tracker.observe(
        {
            "id": "query",
            "warnings": [same_code_different_message, same_code_different_name],
            "nextUri": "next",
        }
    )
    tracker.observe({"id": "query", "warnings": []})
    assert [item.model_dump() for item in tracker.snapshot("query").warnings] == [
        first,
        late,
        same_code_different_message,
        same_code_different_name,
    ]


def test_mutating_original_payload_or_snapshot_dump_cannot_change_retained_facts() -> None:
    tracker = ExecutionMetadataTracker()
    payload = {"id": "query", "warnings": [warning()]}
    tracker.observe(payload)
    payload["warnings"][0]["warningCode"]["name"] = "mutated"
    snapshot = tracker.snapshot("query")
    snapshot.warnings[0].model_dump()["warningCode"]["name"] = "also mutated"
    assert tracker.snapshot("query").warnings[0].warningCode.name == "TEST_WARNING"
    assert snapshot.warnings[0] is not tracker.snapshot("query").warnings[0]


def test_auxiliary_query_ids_never_replace_main_statement_facts() -> None:
    tracker = ExecutionMetadataTracker()
    tracker.observe({"id": "probe", "updateType": "EXECUTE IMMEDIATE", "warnings": [warning(9)]})
    tracker.observe({"id": "main", "updateType": "INSERT", "updateCount": 3, "nextUri": "last"})
    tracker.observe({"id": "deallocate", "updateType": "DEALLOCATE PREPARE"})
    assert tracker.snapshot("main") == ExecutionMetadata(
        query_id="main", update_type="INSERT", update_count=3
    )
    tracker.observe({"id": "main"})
    assert tracker.snapshot("main").completion == "completed"
    assert tracker.snapshot("probe").warnings[0].warningCode.code == 9
    assert tracker.snapshot("deallocate").update_type == "DEALLOCATE PREPARE"


@pytest.mark.parametrize("terminal", [{}, {"nextUri": None}])
def test_only_successful_terminal_response_confirms_completion(terminal: dict[str, Any]) -> None:
    tracker = ExecutionMetadataTracker()
    tracker.observe(
        {"id": "query", "stats": {"state": "FINISHED"}, "updateCount": 3, "nextUri": "last"}
    )
    assert tracker.snapshot("query").completion == "not_confirmed"
    tracker.observe({"id": "query", **terminal})
    assert tracker.snapshot("query").completion == "completed"


@pytest.mark.parametrize("error", [{"message": "failed"}, {}])
def test_query_error_can_never_be_replaced_by_success_or_optional_metadata_error(
    error: dict[str, Any],
) -> None:
    tracker = ExecutionMetadataTracker()
    tracker.observe({"id": "query", "updateType": "INSERT", "updateCount": 3, "nextUri": "last"})
    tracker.observe({"id": "query", "error": error, "warnings": "malformed"})
    assert tracker.snapshot("query").completion == "not_confirmed"
    assert tracker.snapshot("query").update_count == 3
    tracker.observe({"id": "query"})
    assert tracker.snapshot("query").completion == "not_confirmed"


@pytest.mark.parametrize(
    "metadata",
    [
        {"id": None},
        {"id": ""},
        {"id": 7},
        {"updateType": 7},
        {"updateCount": True},
        {"updateCount": "7"},
        {"updateCount": 1.5},
        {"warnings": None},
        {"warnings": {}},
        {"warnings": [None]},
        {"warnings": [{"message": "secret-sentinel"}]},
        {
            "warnings": [
                {"warningCode": {"code": True, "name": "WARN"}, "message": "secret-sentinel"}
            ]
        },
        {
            "warnings": [
                {"warningCode": {"code": "7", "name": "WARN"}, "message": "secret-sentinel"}
            ]
        },
        {"warnings": [{"warningCode": {"code": 7}, "message": "secret-sentinel"}]},
        {"warnings": [{"warningCode": {"code": 7, "name": "WARN"}, "message": None}]},
        {
            "warnings": [
                {
                    "warningCode": {"code": 7, "name": "WARN"},
                    "message": "secret-sentinel",
                    "extra": 1,
                }
            ]
        },
        {"nextUri": 7},
        {"nextUri": ""},
    ],
)
def test_malformed_metadata_fails_atomically_without_exposing_values(
    metadata: dict[str, Any],
) -> None:
    tracker = ExecutionMetadataTracker()
    tracker.observe({"id": "query", "updateCount": 0, "warnings": [warning()], "nextUri": "last"})
    before = tracker.snapshot("query")
    with pytest.raises(ResultEncodingError, match="metadata") as caught:
        tracker.observe({"id": "query", "columns": [{"type": "bigint"}], **metadata})
    assert "secret-sentinel" not in str(caught.value)
    assert tracker.snapshot("query") == before
    if metadata.get("id", "query") == "query":
        assert caught.value.query_id == "query"
        assert caught.value.trino_type == "bigint"


@pytest.mark.parametrize("capacity", [0, -1, True])
def test_invalid_tracker_capacity_is_rejected(capacity: int) -> None:
    with pytest.raises(ValueError, match="positive integer"):
        ExecutionMetadataTracker(max_queries=capacity)


def test_bounded_query_history_never_returns_stale_completion() -> None:
    tracker = ExecutionMetadataTracker(max_queries=2)
    tracker.observe({"id": "old", "updateCount": 5})
    tracker.observe({"id": "current", "warnings": [warning()], "nextUri": "next"})
    tracker.observe({"id": "current", "warnings": [warning(2)], "nextUri": "next"})
    tracker.observe({"id": "auxiliary"})
    assert tracker.snapshot("old") == ExecutionMetadata(query_id="old")
    assert tracker.snapshot("current").completion == "not_confirmed"
    assert len(tracker.snapshot("current").warnings) == 2


def test_retained_query_warnings_are_never_silently_truncated() -> None:
    tracker = ExecutionMetadataTracker(max_queries=1)
    tracker.observe({"id": "query", "warnings": [warning(code) for code in range(200)]})
    assert len(tracker.snapshot("query").warnings) == 200


def test_independent_observers_cannot_mix_query_metadata() -> None:
    tracker = ExecutionMetadataTracker(max_queries=16)
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(
            pool.map(
                lambda number: tracker.observe({"id": str(number), "updateCount": number}),
                range(16),
            )
        )
    assert [tracker.snapshot(str(number)).update_count for number in range(16)] == list(range(16))

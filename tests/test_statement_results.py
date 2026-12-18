"""Detailed statement results against HTTP fixtures and the official driver.

No execute MCP route is introduced here. Existing read tools retain their JSON.
"""

from __future__ import annotations

import asyncio
import os
from typing import Any

import pytest
from support.mcp import mcp_client
from support.wire import WireCoordinator, WireRequest, WireResponse, column, query_error

from just_another_mcp_trino.client import ExecutionError, StatementResult, TrinoClient
from just_another_mcp_trino.config import Settings

LEGACY_FIELDS = {
    "columns",
    "rows",
    "row_count",
    "truncated",
    "truncation_reason",
    "query_id",
    "stats",
    "duration_ms",
}


@pytest.fixture(autouse=True)
def clear_connection_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in os.environ:
        if key.startswith("TRINO_"):
            monkeypatch.delenv(key)


def configured(coordinator: WireCoordinator, **kwargs: Any) -> Settings:
    return Settings(
        host="127.0.0.1",
        port=coordinator.port,
        user="statement-tester",
        http_scheme="http",
        request_timeout_seconds=2,
        **kwargs,
    )


def warning(code: int, name: str, message: str) -> dict[str, Any]:
    return {"warningCode": {"code": code, "name": name}, "message": message}


@pytest.mark.parametrize("count", [0, 7, None])
def test_affected_count_is_not_the_number_of_returned_rows(count: int | None) -> None:
    def respond(request: WireRequest) -> WireResponse:
        assert request.method == "POST"
        return WireResponse(
            coordinator.page(
                "count-query",
                columns=[column("rows", "bigint")],
                data=[[7 if count is None else count]],
                updateType="INSERT",
                updateCount=count,
            )
        )

    with WireCoordinator(respond) as coordinator:
        result = TrinoClient(configured(coordinator)).execute_statement(
            "INSERT INTO target VALUES 7"
        )
    assert isinstance(result, StatementResult)
    assert result.row_count == 1
    assert result.update_type == "INSERT"
    assert result.update_count == count
    assert result.completion == "completed"
    assert [r.method for r in coordinator.requests] == ["POST"]


@pytest.mark.parametrize("operation", ["CREATE TABLE", "CALL"])
def test_completed_commands_need_no_columns_or_data(operation: str) -> None:
    def respond(request: WireRequest) -> WireResponse:
        return WireResponse(coordinator.page("empty-command", updateType=operation))

    with WireCoordinator(respond) as coordinator:
        result = TrinoClient(configured(coordinator)).execute_statement(operation + " target")
    assert result.columns == []
    assert result.rows == []
    assert result.row_count == 0
    assert result.update_type == operation
    assert result.update_count is None
    assert result.completion == "completed"
    assert result.warnings == []


@pytest.mark.parametrize(
    "terminal",
    [{}, {"updateType": None, "updateCount": None}, {"updateType": "INSERT", "updateCount": 0}],
    ids=["omitted", "explicit-null", "known-zero"],
)
def test_update_metadata_is_last_present_and_terminal_page_is_consumed(
    terminal: dict[str, Any],
) -> None:
    def respond(request: WireRequest) -> WireResponse:
        if request.method == "POST":
            return WireResponse(
                coordinator.page(
                    "paged-update",
                    columns=[column("rows", "bigint")],
                    data=[[3]],
                    updateType="INSERT",
                    updateCount=3,
                    stats={"state": "FINISHED"},
                    next_path="/v1/statement/paged-update/1",
                )
            )
        assert request.method == "GET"
        return WireResponse(coordinator.page("paged-update", **terminal))

    with WireCoordinator(respond) as coordinator:
        result = TrinoClient(configured(coordinator)).execute_statement(
            "INSERT INTO target VALUES 3"
        )
    assert result.rows == [[3]]
    assert result.row_count == 1
    assert result.update_type == terminal.get("updateType", "INSERT")
    assert result.update_count == terminal.get("updateCount", 3)
    assert result.completion == "completed"
    assert [r.method for r in coordinator.requests] == ["POST", "GET"]


def test_late_error_overrides_intermediate_count_and_finished_stats() -> None:
    def respond(request: WireRequest) -> WireResponse:
        if request.method == "POST":
            return WireResponse(
                coordinator.page(
                    "late-update-error",
                    columns=[column("rows", "bigint")],
                    data=[[42]],
                    updateType="INSERT",
                    updateCount=42,
                    stats={"state": "FINISHED"},
                    next_path="/v1/statement/late-update-error/1",
                )
            )
        error = query_error("ACCESS_DENIED", "Fixture late failure")
        error["errorCode"] = 4
        return WireResponse(coordinator.page("late-update-error", error=error))

    with WireCoordinator(respond) as coordinator, pytest.raises(ExecutionError) as caught:
        TrinoClient(configured(coordinator)).execute_statement("INSERT INTO target VALUES 42")
    assert "ACCESS_DENIED" in str(caught.value)
    assert caught.value.query_id == "late-update-error"
    assert caught.value.error_name == "ACCESS_DENIED"
    assert caught.value.error_code == 4
    assert [r.method for r in coordinator.requests].count("POST") == 1


def test_empty_intermediate_page_with_finished_stats_is_not_terminal() -> None:
    def respond(request: WireRequest) -> WireResponse:
        if request.method == "POST":
            return WireResponse(
                coordinator.page(
                    "empty-intermediate",
                    stats={"state": "FINISHED"},
                    next_path="/v1/statement/empty-intermediate/1",
                )
            )
        return WireResponse(coordinator.page("empty-intermediate", updateType="CREATE TABLE"))

    with WireCoordinator(respond) as coordinator:
        result = TrinoClient(configured(coordinator)).execute_statement(
            "CREATE TABLE target (n bigint)"
        )
    assert result.rows == []
    assert result.completion == "completed"
    assert result.update_type == "CREATE TABLE"
    assert [r.method for r in coordinator.requests] == ["POST", "GET"]


def test_warnings_from_later_pages_are_deduplicated_in_encounter_order() -> None:
    first = warning(1, "FIRST", "first")
    second = warning(2, "SECOND", "Позднее предупреждение 😀")
    same_code_new_message = warning(2, "SECOND", "another message")

    def respond(request: WireRequest) -> WireResponse:
        if request.method == "POST":
            return WireResponse(
                coordinator.page(
                    "warnings-query",
                    columns=[column("n", "bigint")],
                    data=[[1]],
                    warnings=[first],
                    next_path="/v1/statement/warnings-query/1",
                )
            )
        if request.path.endswith("/1"):
            return WireResponse(
                coordinator.page(
                    "warnings-query",
                    data=[[2]],
                    warnings=[first, second],
                    next_path="/v1/statement/warnings-query/2",
                )
            )
        return WireResponse(
            coordinator.page("warnings-query", warnings=[second, same_code_new_message])
        )

    with WireCoordinator(respond) as coordinator:
        result = TrinoClient(configured(coordinator)).execute_statement("SELECT n FROM target")
    assert result.rows == [[1], [2]]
    assert result.model_dump(mode="json")["warnings"] == [first, second, same_code_new_message]
    assert result.completion == "completed"
    assert [r.method for r in coordinator.requests] == ["POST", "GET", "GET"]


def test_warning_messages_redact_configured_secrets() -> None:
    secret = "unique-warning-secret-87654"

    class RedactionSettings(Settings):
        def connection_kwargs(self) -> dict[str, Any]:
            # Auth is not under test: keep configured secret for redaction,
            # while the public connection factory targets our HTTP fixture.
            kwargs = super().connection_kwargs()
            kwargs.update(http_scheme="http", auth=None)
            return kwargs

    def respond(request: WireRequest) -> WireResponse:
        assert "authorization" not in request.headers
        return WireResponse(
            coordinator.page(
                "redacted-warning", warnings=[warning(1, "SECRET", "coordinator echoed " + secret)]
            )
        )

    with WireCoordinator(respond) as coordinator:
        settings = RedactionSettings(
            host="127.0.0.1",
            port=coordinator.port,
            user="tester",
            password=secret,
            http_scheme="https",
        )
        result = TrinoClient(settings).execute_statement("SELECT 1")
    assert secret not in result.model_dump_json()
    assert (
        result.model_dump(mode="json")["warnings"][0]["message"] != "coordinator echoed " + secret
    )


@pytest.mark.parametrize("byte_limit", [False, True], ids=["row-limit", "byte-limit"])
def test_truncation_before_terminal_is_unknown_outcome_and_attempts_cancel(
    byte_limit: bool,
) -> None:
    def respond(request: WireRequest) -> WireResponse:
        if request.method == "DELETE":
            return WireResponse(status=204)
        if request.method == "GET":
            return WireResponse(
                coordinator.page(
                    "unconfirmed-limit", data=[], next_path="/v1/statement/unconfirmed-limit/2"
                )
            )
        assert request.method == "POST"
        return WireResponse(
            coordinator.page(
                "unconfirmed-limit",
                columns=[
                    column(
                        "v",
                        "varchar",
                        {
                            "rawType": "varchar",
                            "arguments": [{"kind": "LONG", "value": 2147483647}],
                        },
                    )
                ],
                data=[["x" * 5000]] if byte_limit else [["one"], ["two"]],
                stats={"state": "FINISHED"},
                next_path="/v1/statement/unconfirmed-limit/1",
            )
        )

    with WireCoordinator(respond) as coordinator:
        settings = configured(coordinator, max_result_bytes=1024)
        with pytest.raises(ExecutionError, match="outcome_unknown") as caught:
            TrinoClient(settings).execute_statement("SELECT v FROM target", max_rows=1)
    assert caught.value.query_id == "unconfirmed-limit"
    assert caught.value.outcome == "outcome_unknown"
    assert [r.method for r in coordinator.requests] == ["POST", "GET", "DELETE"]


@pytest.mark.parametrize("byte_limit", [False, True], ids=["row-limit", "byte-limit"])
def test_terminal_buffered_truncation_is_completed(byte_limit: bool) -> None:
    def respond(request: WireRequest) -> WireResponse:
        assert request.method == "POST"
        return WireResponse(
            coordinator.page(
                "completed-limit",
                columns=[
                    column(
                        "v",
                        "varchar",
                        {
                            "rawType": "varchar",
                            "arguments": [{"kind": "LONG", "value": 2147483647}],
                        },
                    )
                ],
                data=[["x" * 5000]] if byte_limit else [["one"], ["two"]],
                stats={"state": "RUNNING"},
            )
        )

    with WireCoordinator(respond) as coordinator:
        result = TrinoClient(configured(coordinator, max_result_bytes=1024)).execute_statement(
            "SELECT v FROM target", max_rows=1
        )
    assert result.rows == ([] if byte_limit else [["one"]])
    assert result.truncated is True
    assert result.truncation_reason == ("byte_limit" if byte_limit else "row_limit")
    assert result.completion == "completed"
    assert result.update_count is None
    assert [r.method for r in coordinator.requests] == ["POST"]


def test_late_warning_growth_trims_whole_rows_within_utf8_budget() -> None:
    late_warning = warning(10, "LATE", "雪" * 300)

    def respond(request: WireRequest) -> WireResponse:
        if request.method == "POST":
            return WireResponse(
                coordinator.page(
                    "metadata-growth",
                    columns=[
                        column(
                            "v",
                            "varchar",
                            {
                                "rawType": "varchar",
                                "arguments": [{"kind": "LONG", "value": 2147483647}],
                            },
                        )
                    ],
                    data=[["x" * 700], ["y" * 700]],
                    next_path="/v1/statement/metadata-growth/1",
                )
            )
        return WireResponse(coordinator.page("metadata-growth", warnings=[late_warning]))

    with WireCoordinator(respond) as coordinator:
        result = TrinoClient(configured(coordinator, max_result_bytes=2200)).execute_statement(
            "SELECT v FROM target"
        )
    assert result.rows == [["x" * 700]]
    assert result.model_dump(mode="json")["warnings"] == [late_warning]
    assert len(result.model_dump_json().encode("utf-8")) <= 2200
    assert result.truncation_reason == "byte_limit"
    assert result.completion == "completed"


def test_warnings_exceeding_metadata_budget_fail_without_replaying_statement() -> None:
    def respond(request: WireRequest) -> WireResponse:
        return WireResponse(
            coordinator.page(
                "huge-warning",
                updateType="CREATE TABLE",
                warnings=[warning(1, "HUGE", "雪" * 1000)],
            )
        )

    with (
        WireCoordinator(respond) as coordinator,
        pytest.raises(ExecutionError, match="(?i)metadata"),
    ):
        TrinoClient(configured(coordinator, max_result_bytes=1024)).execute_statement(
            "CREATE TABLE target (n bigint)"
        )
    assert [r.method for r in coordinator.requests] == ["POST"]


@pytest.mark.parametrize(
    "legacy_prepared", [False, True], ids=["execute-immediate", "prepare-deallocate"]
)
def test_parameter_internal_query_ids_do_not_pollute_statement_metadata(
    legacy_prepared: bool,
) -> None:
    actual_warning = warning(2, "ACTUAL", "actual statement")

    class ParameterSettings(Settings):
        def connection_kwargs(self) -> dict[str, Any]:
            kwargs = super().connection_kwargs()
            # Use the public mode option so a process-wide driver cache from
            # another test cannot change the expected request sequence.
            kwargs["legacy_prepared_statements"] = legacy_prepared
            return kwargs

    def respond(request: WireRequest) -> WireResponse:
        assert request.method == "POST"
        if request.body.startswith("PREPARE "):
            return WireResponse(
                coordinator.page(
                    "prepare-query",
                    updateType="PREPARE",
                    updateCount=998,
                    warnings=[warning(3, "PREPARE", "prepare")],
                )
            )
        if request.body.startswith("DEALLOCATE "):
            return WireResponse(
                coordinator.page(
                    "deallocate-query",
                    updateType="DEALLOCATE",
                    updateCount=997,
                    warnings=[warning(4, "DEALLOCATE", "deallocate")],
                )
            )
        assert request.body.startswith("EXECUTE ")
        return WireResponse(
            coordinator.page(
                "actual-statement",
                updateType="INSERT",
                updateCount=7,
                columns=[column("rows", "bigint")],
                data=[[7]],
                warnings=[actual_warning],
            )
        )

    with WireCoordinator(respond) as coordinator:
        settings = ParameterSettings(
            host="127.0.0.1", port=coordinator.port, user="tester", http_scheme="http"
        )
        result = TrinoClient(settings).execute_statement(
            "INSERT INTO target VALUES (?)", parameters=[7]
        )
    assert result.query_id == "actual-statement"
    assert result.update_type == "INSERT"
    assert result.update_count == 7
    assert result.model_dump(mode="json")["warnings"] == [actual_warning]
    assert result.completion == "completed"
    assert len(coordinator.requests) == (3 if legacy_prepared else 1)


def test_legacy_read_mcp_schema_and_payload_remain_exact() -> None:
    def respond(request: WireRequest) -> WireResponse:
        return WireResponse(
            coordinator.page(
                "legacy-read",
                columns=[column("n", "bigint")],
                data=[[1]],
                warnings=[warning(1, "EXTRA", "not part of legacy output")],
            )
        )

    async def exercise() -> None:
        async with mcp_client(coordinator) as client:
            listing = await client.list_tools()
            assert {tool.name for tool in listing.tools} == {
                "list_catalogs",
                "list_schemas",
                "list_tables",
                "describe_table",
                "query",
                "explain",
                "execute",
                "get_capabilities",
                "open_session",
                "close_session",
            }
            for tool in listing.tools:
                if tool.name in {"execute", "get_capabilities", "open_session", "close_session"}:
                    continue
                assert tool.output_schema is not None
                assert set(tool.output_schema["properties"]) == LEGACY_FIELDS
            result = await client.call_tool("query", {"sql": "SELECT 1 AS n"})
            assert not result.is_error
            assert result.structured_content is not None
            assert set(result.structured_content) == LEGACY_FIELDS
            assert result.structured_content["rows"] == [[1]]
            assert result.structured_content["columns"] == [{"name": "n", "type": "bigint"}]

    with WireCoordinator(respond) as coordinator:
        asyncio.run(exercise())


def test_legacy_execute_keeps_truncated_result_before_terminal() -> None:
    def respond(request: WireRequest) -> WireResponse:
        if request.method == "DELETE":
            return WireResponse(status=204)
        if request.method == "GET":
            return WireResponse(
                coordinator.page(
                    "legacy-truncated", data=[], next_path="/v1/statement/legacy-truncated/2"
                )
            )
        return WireResponse(
            coordinator.page(
                "legacy-truncated",
                columns=[column("n", "bigint")],
                data=[[1], [2]],
                next_path="/v1/statement/legacy-truncated/1",
            )
        )

    with WireCoordinator(respond) as coordinator:
        result = TrinoClient(configured(coordinator)).execute("SELECT n FROM target", max_rows=1)
    assert set(result.model_dump()) == LEGACY_FIELDS
    assert result.rows == [[1]]
    assert result.truncated is True
    assert result.truncation_reason == "row_limit"
    assert [r.method for r in coordinator.requests] == ["POST", "GET", "DELETE"]

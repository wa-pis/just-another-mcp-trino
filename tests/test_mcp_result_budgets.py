"""Verify bounded, whole-valued structured results through genuine MCP stdio."""

from __future__ import annotations

import asyncio
import json
from base64 import b64encode
from typing import Any

import pytest
from mcp.types import CallToolResult
from support.mcp import mcp_client
from support.wire import WireCoordinator, WireRequest, WireResponse, column

_SELECT = "SELECT payload, binary_keys, composite_keys FROM fixture"
_INSERT = "INSERT INTO memory.default.fixture VALUES (1), (2), (3)"
_COUNT_ID = "fixture-late-insert-metadata"
_SELECT_ID = "fixture-budget-composite"
_COUNT_PAGE = f"/v1/statement/executing/{_COUNT_ID}/1"
_SELECT_PAGE = f"/v1/statement/executing/{_SELECT_ID}/1"
_ROW_KEY_TYPE = "row(varchar, integer)"


def _type(raw_type: str, *arguments: dict[str, Any]) -> dict[str, Any]:
    return {"rawType": raw_type, "arguments": list(arguments)}


def _map(key: dict[str, Any], value: str) -> dict[str, Any]:
    return _type(
        "map",
        {"kind": "TYPE", "value": key},
        {"kind": "TYPE", "value": _type(value)},
    )


def _columns() -> list[dict[str, Any]]:
    def member(signature: dict[str, Any]) -> dict[str, Any]:
        return {
            "kind": "NAMED_TYPE",
            "value": {"fieldName": None, "typeSignature": signature},
        }

    varchar = _type("varchar", {"kind": "LONG", "value": 2147483647})
    key_row = _type("row", member(varchar), member(_type("integer")))
    return [
        column("payload", "varbinary"),
        column("binary_keys", "map(varbinary, bigint)", _map(_type("varbinary"), "bigint")),
        column(
            "composite_keys",
            f"map({_ROW_KEY_TYPE}, varbinary)",
            _map(key_row, "varbinary"),
        ),
    ]


def _compound(seed: int, *, repetitions: int = 120) -> tuple[list[Any], list[Any]]:
    payload = b64encode(bytes((seed, 255)) * repetitions).decode("ascii")
    binary_key = b64encode(bytes((0, seed, 255)) * 46).decode("ascii")
    composite_key = f"[雪, key {seed}, {seed}]"
    raw = [payload, {binary_key: seed}, {composite_key: "AP8="}]
    expected = [
        {"base64": payload},
        {"entries": [[{"base64": binary_key}, seed]]},
        {
            "entries": [
                [
                    {
                        "trino_type": _ROW_KEY_TYPE,
                        "encoding": "trino-object-value-to-string",
                        "value": composite_key,
                    },
                    {"base64": "AP8="},
                ]
            ]
        },
    ]
    return raw, expected


def _public_columns(wire_columns: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{"name": source["name"], "type": source["type"]} for source in wire_columns]


def _size(payload: dict[str, Any]) -> int:
    return len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def _success(result: CallToolResult) -> dict[str, Any]:
    assert not result.is_error, result.structured_content
    assert isinstance(result.structured_content, dict)
    return result.structured_content


def _warning(message: str) -> dict[str, Any]:
    return {
        "warningCode": {"code": 73, "name": "FIXTURE_LATE_WARNING"},
        "message": message,
    }


@pytest.mark.parametrize("with_warning", [False, True], ids=["baseline", "late-utf8"])
def test_late_utf8_warning_keeps_only_whole_rows_with_exact_binary_and_map_keys(
    with_warning: bool,
) -> None:
    cap = 2200
    columns = _columns()
    first, first_expected = _compound(3)
    second, second_expected = _compound(4)
    warnings = [_warning("雪" * 300)] if with_warning else []

    def respond(request: WireRequest) -> WireResponse:
        if request.method == "POST":
            assert (request.path, request.body) == ("/v1/statement", _SELECT)
            return WireResponse(
                coordinator.page(
                    _SELECT_ID, columns=columns, data=[first, second], next_path=_SELECT_PAGE
                )
            )
        assert (request.method, request.path, request.body) == ("GET", _SELECT_PAGE, "")
        return WireResponse(coordinator.page(_SELECT_ID, warnings=warnings))

    async def run() -> None:
        async with mcp_client(
            coordinator, environment={"TRINO_MAX_RESULT_BYTES": str(cap)}
        ) as client:
            response = await client.call_tool("execute", {"sql": _SELECT})
            result = _success(response)
            expected = [first_expected] if with_warning else [first_expected, second_expected]
            assert result["rows"] == expected
            assert result["row_count"] == len(expected)
            assert result["columns"] == _public_columns(columns)
            assert result["truncated"] is with_warning
            assert result["truncation_reason"] == ("byte_limit" if with_warning else None)
            assert result["warnings"] == warnings
            assert result["query_id"] == _SELECT_ID
            assert result["completion"] == "completed"
            assert result["update_count"] is None and result["update_type"] is None
            assert _size(result) <= cap
            if with_warning:
                # This same two-row document would fit if the limit were
                # mistakenly measured in characters rather than UTF-8 bytes.
                two_rows = {**result, "rows": [first_expected, second_expected], "row_count": 2}
                encoded = json.dumps(two_rows, ensure_ascii=False, separators=(",", ":"))
                assert len(encoded) <= cap < len(encoded.encode("utf-8"))

    with WireCoordinator(respond) as coordinator:
        asyncio.run(run())
    assert [(request.method, request.path) for request in coordinator.requests] == [
        ("POST", "/v1/statement"),
        ("GET", _SELECT_PAGE),
    ]


def test_oversized_first_row_is_not_cut_or_skipped_to_fit_a_later_small_row() -> None:
    cap = 1024
    columns = _columns()
    oversized, oversized_expected = _compound(3, repetitions=1200)
    small, small_expected = _compound(4, repetitions=4)

    def respond(request: WireRequest) -> WireResponse:
        assert (request.method, request.path, request.body) == ("POST", "/v1/statement", _SELECT)
        return WireResponse(coordinator.page(_SELECT_ID, columns=columns, data=[oversized, small]))

    async def run() -> None:
        async with mcp_client(
            coordinator, environment={"TRINO_MAX_RESULT_BYTES": str(cap)}
        ) as client:
            response = await client.call_tool("execute", {"sql": _SELECT})
            result = _success(response)
            assert result["rows"] == [] and result["row_count"] == 0
            assert result["columns"] == _public_columns(columns)
            assert result["truncated"] and result["truncation_reason"] == "byte_limit"
            assert result["completion"] == "completed" and result["query_id"] == _SELECT_ID
            assert _size(result) <= cap
            assert _size({**result, "rows": [oversized_expected], "row_count": 1}) > cap
            assert _size({**result, "rows": [small_expected], "row_count": 1}) <= cap

    with WireCoordinator(respond) as coordinator:
        asyncio.run(run())
    assert [request.method for request in coordinator.requests] == ["POST"]


@pytest.mark.parametrize("overflow", [False, True], ids=["metadata-fits", "metadata-only-overflow"])
def test_terminal_update_count_and_warning_are_included_in_the_result_budget(
    overflow: bool,
) -> None:
    cap = 1024
    marker = "fixture-oversized-warning"
    late_warning = _warning(marker + "雪" * (400 if overflow else 120))
    columns = [column("rows", "bigint")]

    def respond(request: WireRequest) -> WireResponse:
        if request.method == "POST":
            assert (request.path, request.body) == ("/v1/statement", _INSERT)
            # Buffer the count row before the official driver decodes the final
            # updateType, updateCount, warnings and completion metadata.
            return WireResponse(
                coordinator.page(_COUNT_ID, columns=columns, data=[[3]], next_path=_COUNT_PAGE)
            )
        assert (request.method, request.path, request.body) == ("GET", _COUNT_PAGE, "")
        return WireResponse(
            coordinator.page(_COUNT_ID, updateType="INSERT", updateCount=3, warnings=[late_warning])
        )

    async def run() -> None:
        async with mcp_client(
            coordinator,
            environment={"TRINO_ACCESS_MODE": "full", "TRINO_MAX_RESULT_BYTES": str(cap)},
        ) as client:
            response = await client.call_tool("execute", {"sql": _INSERT})
            if overflow:
                assert response.is_error
                error = response.structured_content
                assert isinstance(error, dict)
                assert set(error) == {"message", "error_name", "error_code", "query_id", "outcome"}
                assert error["error_name"] == "TRINO_RESULT_LIMIT"
                assert error["error_code"] is None and error["query_id"] == _COUNT_ID
                assert error["outcome"] is None
                assert "TRINO_MAX_RESULT_BYTES" in error["message"]
                assert "completed" in error["message"].casefold()
                assert marker not in response.model_dump_json()
                assert _size(error) <= cap
            else:
                result = _success(response)
                assert result["rows"] == [[3]] and result["row_count"] == 1
                assert result["columns"] == _public_columns(columns)
                assert result["update_count"] == 3 and result["update_type"] == "INSERT"
                assert result["warnings"] == [late_warning]
                assert result["completion"] == "completed" and result["query_id"] == _COUNT_ID
                assert not result["truncated"] and result["truncation_reason"] is None
                assert _size(result) <= cap

    with WireCoordinator(respond) as coordinator:
        asyncio.run(run())
    assert [(request.method, request.path, request.body) for request in coordinator.requests] == [
        ("POST", "/v1/statement", _INSERT),
        ("GET", _COUNT_PAGE, ""),
    ]

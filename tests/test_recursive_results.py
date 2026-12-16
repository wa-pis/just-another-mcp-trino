"""Preserve recursive Trino values through the real driver and MCP stdio."""

from __future__ import annotations

import asyncio
import os
from typing import Any

import pytest
from support.mcp import mcp_client
from support.wire import WireCoordinator, WireRequest, WireResponse, column

from just_another_mcp_trino.client import TrinoClient
from just_another_mcp_trino.config import Settings

_PRECISE = "2024-01-02 03:04:05.123456789012"
_UPPER = "9999-12-31 23:59:59.999999999999"
_PRECISE_JSON = "2024-01-02T03:04:05.123456789012"
_UPPER_JSON = "9999-12-31T23:59:59.999999999999"


@pytest.fixture(autouse=True)
def clear_trino_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in tuple(os.environ):
        if key.startswith("TRINO_"):
            monkeypatch.delenv(key)


def _scalar(raw_type: str, *parameters: int) -> dict[str, Any]:
    return {
        "rawType": raw_type,
        "arguments": [{"kind": "LONG", "value": value} for value in parameters],
    }


def _container(raw_type: str, *children: dict[str, Any]) -> dict[str, Any]:
    return {
        "rawType": raw_type,
        "arguments": [{"kind": "TYPE", "value": child} for child in children],
    }


def _row(*fields: tuple[str | None, dict[str, Any]]) -> dict[str, Any]:
    return {
        "rawType": "row",
        "arguments": [
            {
                "kind": "NAMED_TYPE",
                "value": {
                    "fieldName": None if name is None else {"name": name, "delimited": True},
                    "typeSignature": type_,
                },
            }
            for name, type_ in fields
        ],
    }


def _fixture() -> tuple[list[dict[str, Any]], list[list[Any]], list[list[Any]]]:
    binary = _scalar("varbinary")
    timestamp = _scalar("timestamp", 12)
    opaque = _container("qdigest", _scalar("double"))
    opaque_row = _row((None, opaque), (None, binary), (None, timestamp))
    quoted_row = _row(
        ("dup", timestamp),
        ("dup", binary),
        ('a,b()"q', _scalar("date")),
        ("nested", _container("array", opaque_row)),
        ("text", _scalar("varchar", 2147483647)),
    )
    anonymous_row = _row(
        (None, timestamp),
        (None, _container("array", _container("array", binary))),
        (
            None,
            _container("array", _row((None, _scalar("integer")), (None, _scalar("varchar", 5)))),
        ),
    )
    unknown_row = _row(
        ("o,()", {"rawType": "connector_opaque", "arguments": []}),
        ("payload", binary),
        ("moment", timestamp),
    )
    columns = [
        column(
            "value",
            'array(row("dup" timestamp(12), "dup" varbinary, "a,b()""q" date, '
            '"nested" array(row(qdigest(double), varbinary, timestamp(12))), "text" varchar))',
            _container("array", quoted_row),
        ),
        # Duplicate column names also remain positional; neither level uses a dict.
        column(
            "value",
            "row(timestamp(12), array(array(varbinary)), array(row(integer, varchar(5))))",
            anonymous_row,
        ),
        column(
            "unknown_leaf",
            'row("o,()" connector_opaque, "payload" varbinary, "moment" timestamp(12))',
            unknown_row,
        ),
    ]
    opaque_json = {"timestamp_looking_text": _PRECISE, "base64_looking_text": "AP8="}
    data = [
        [
            [
                [_PRECISE, "AP8=", "-2001-08-22", [["AQIDBA==", "", _UPPER], None], _PRECISE],
                [None, None, None, [], "AP8="],
                None,
            ],
            [_UPPER, [[], None, ["", "AP8=", None]], [[2, "two"], None, [1, None]]],
            [opaque_json, "AP8=", _PRECISE],
        ],
        [[], None, [None, "", None]],
        [None, [None, [], []], None],
    ]
    expected = [
        [
            [
                [
                    _PRECISE_JSON,
                    {"base64": "AP8="},
                    "-2001-08-22",
                    [["AQIDBA==", {"base64": ""}, _UPPER_JSON], None],
                    _PRECISE,
                ],
                [None, None, None, [], "AP8="],
                None,
            ],
            [
                _UPPER_JSON,
                [[], None, [{"base64": ""}, {"base64": "AP8="}, None]],
                [[2, "two"], None, [1, None]],
            ],
            [opaque_json, {"base64": "AP8="}, _PRECISE_JSON],
        ],
        [[], None, [None, {"base64": ""}, None]],
        [None, [None, [], []], None],
    ]
    return columns, data, expected


def _coordinator() -> tuple[WireCoordinator, list[dict[str, Any]], list[list[Any]]]:
    columns, data, expected = _fixture()

    def respond(request: WireRequest) -> WireResponse:
        assert request.method == "POST"
        assert request.body == "SELECT * FROM recursive_fixture"
        return WireResponse(coordinator.page(columns=columns, data=data))

    coordinator = WireCoordinator(respond)
    return coordinator, columns, expected


def test_real_driver_preserves_recursive_array_row_values_and_declared_types() -> None:
    coordinator, columns, expected = _coordinator()
    with coordinator:
        settings = Settings(
            _env_file=None,
            host="127.0.0.1",
            port=coordinator.port,
            user="wire-tester",
            http_scheme="http",
        )
        result = TrinoClient(settings).execute("SELECT * FROM recursive_fixture")
    assert result.rows == expected
    assert [item.model_dump() for item in result.columns] == [
        {"name": item["name"], "type": item["type"]} for item in columns
    ]
    assert result.row_count == 3
    assert not result.truncated
    assert len(coordinator.requests) == 1


def test_stdio_preserves_quoted_duplicate_unnamed_fields_nulls_and_opaque_siblings() -> None:
    coordinator, columns, expected = _coordinator()

    async def exercise() -> None:
        async with mcp_client(coordinator) as client:
            result = await client.call_tool("query", {"sql": "SELECT * FROM recursive_fixture"})
            assert not result.is_error
            assert result.structured_content is not None
            assert result.structured_content["rows"] == expected
            assert result.structured_content["columns"] == [
                {"name": item["name"], "type": item["type"]} for item in columns
            ]
            assert result.structured_content["row_count"] == 3
            assert result.structured_content["truncated"] is False

    with coordinator:
        asyncio.run(exercise())
    assert len(coordinator.requests) == 1

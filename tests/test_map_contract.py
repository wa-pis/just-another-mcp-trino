"""MAP values and lossy JSON object names through the real driver and MCP."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from support.mcp import mcp_client
from support.wire import WireCoordinator, WireRequest, WireResponse, column


def signature(raw_type: str, *parameters: int) -> dict[str, Any]:
    return {
        "rawType": raw_type,
        "arguments": [{"kind": "LONG", "value": value} for value in parameters],
    }


def container(raw_type: str, *types: dict[str, Any]) -> dict[str, Any]:
    return {"rawType": raw_type, "arguments": [{"kind": "TYPE", "value": type_} for type_ in types]}


def tagged(type_name: str, raw: str) -> dict[str, str]:
    return {"trino_type": type_name, "encoding": "trino-object-value-to-string", "value": raw}


@pytest.mark.parametrize("null_values", [False, True], ids=["values", "null-maps"])
def test_map_key_types_and_nested_values_cross_wire(null_values: bool) -> None:
    integer = signature("integer")
    varchar = signature("varchar", 2147483647)
    timestamp = signature("timestamp", 12)
    vectors = [
        (
            "string",
            "map(varchar, varchar)",
            container("map", varchar, varchar),
            {"null": None, "": ""},
            {"null": None, "": ""},
        ),
        (
            "boolean",
            "map(boolean, integer)",
            container("map", signature("boolean"), integer),
            {"false": 1, "true": 2},
            {"entries": [[False, 1], [True, 2]]},
        ),
        (
            "bigint",
            "map(bigint, integer)",
            container("map", signature("bigint"), integer),
            {"-9223372036854775808": 1, "9007199254740993": 2},
            {"entries": [[-9223372036854775808, 1], [9007199254740993, 2]]},
        ),
        (
            "double",
            "map(double, integer)",
            container("map", signature("double"), integer),
            {"-0.0": 1, "NaN": 2, "Infinity": 3, "-Infinity": 4},
            {"entries": [[-0.0, 1], ["NaN", 2], ["Infinity", 3], ["-Infinity", 4]]},
        ),
        (
            "decimal",
            "map(decimal(38, 8), integer)",
            container("map", signature("decimal", 38, 8), integer),
            {"123456789012345678901234567890.12345678": 1},
            {"entries": [["123456789012345678901234567890.12345678", 1]]},
        ),
        (
            "timestamp",
            "map(timestamp(12), integer)",
            container("map", timestamp, integer),
            {"2024-01-02 03:04:05.123456789011": 1, "2024-01-02 03:04:05.123456789012": 2},
            {
                "entries": [
                    ["2024-01-02T03:04:05.123456789011", 1],
                    ["2024-01-02T03:04:05.123456789012", 2],
                ]
            },
        ),
        (
            "binary",
            "map(varbinary, integer)",
            container("map", signature("varbinary"), integer),
            {"": 1, "AP8=": 2},
            {"entries": [[{"base64": ""}, 1], [{"base64": "AP8="}, 2]]},
        ),
        (
            "array",
            "map(array(varchar), integer)",
            container("map", container("array", varchar), integer),
            {"[a, b]": 1},
            {"entries": [[tagged("array(varchar)", "[a, b]"), 1]]},
        ),
        (
            "map",
            "map(map(varchar, varchar), integer)",
            container("map", container("map", varchar, varchar), integer),
            {"{a=b}": 1},
            {"entries": [[tagged("map(varchar, varchar)", "{a=b}"), 1]]},
        ),
        (
            "row",
            "map(row(varchar, integer), integer)",
            container(
                "map",
                {
                    "rawType": "row",
                    "arguments": [
                        {
                            "kind": "NAMED_TYPE",
                            "value": {"fieldName": None, "typeSignature": varchar},
                        },
                        {
                            "kind": "NAMED_TYPE",
                            "value": {"fieldName": None, "typeSignature": integer},
                        },
                    ],
                },
                integer,
            ),
            {"[a, b, 1]": 1},
            {"entries": [[tagged("row(varchar, integer)", "[a, b, 1]"), 1]]},
        ),
        (
            "opaque",
            "map(BingTile, integer)",
            container("map", signature("BingTile"), integer),
            {"BingTile{x=1, y=2, zoom_level=3}": 1},
            {"entries": [[tagged("BingTile", "BingTile{x=1, y=2, zoom_level=3}"), 1]]},
        ),
        (
            "nested",
            "map(integer, map(boolean, varbinary))",
            container(
                "map", integer, container("map", signature("boolean"), signature("varbinary"))
            ),
            {"1": {"false": "AP8=", "true": None}},
            {"entries": [[1, {"entries": [[False, {"base64": "AP8="}], [True, None]]}]]},
        ),
        (
            "empty_integer",
            "map(integer, varchar)",
            container("map", integer, varchar),
            {},
            {"entries": []},
        ),
        ("empty_string", "map(varchar, integer)", container("map", varchar, integer), {}, {}),
    ]
    columns = [column(name, type_, sig) for name, type_, sig, _, _ in vectors]
    raw = [None if null_values else value for _, _, _, value, _ in vectors]
    expected = [None if null_values else value for _, _, _, _, value in vectors]

    def respond(request: WireRequest) -> WireResponse:
        assert request.body == "SELECT * FROM map_wire_fixture"
        return WireResponse(coordinator.page("map-values", columns=columns, data=[raw]))

    async def exercise() -> None:
        async with mcp_client(coordinator) as client:
            result = await client.call_tool("query", {"sql": "SELECT * FROM map_wire_fixture"})
            assert not result.is_error
            assert result.structured_content is not None
            payload = result.structured_content
            assert payload["columns"] == [
                {"name": name, "type": type_} for name, type_, _, _, _ in vectors
            ]
            assert json.dumps(payload["rows"], allow_nan=False) == json.dumps(
                [expected], allow_nan=False
            )
            assert payload["row_count"] == 1
            assert payload["truncated"] is False

    with WireCoordinator(respond) as coordinator:
        asyncio.run(exercise())
    assert len(coordinator.requests) == 1


@pytest.mark.parametrize("late", [False, True], ids=["first-page", "late-page"])
@pytest.mark.parametrize("nested", [False, True], ids=["map", "nested-map"])
def test_duplicate_wire_object_names_fail_without_overwrite(late: bool, nested: bool) -> None:
    duplicate_map = '{"[a, b]":1,"[a, b]":2}'
    raw_data = f'[[{{"outer":[{duplicate_map}]}}]]' if nested else f"[[{duplicate_map}]]"
    type_name = (
        "map(varchar, array(map(array(varchar), integer)))"
        if nested
        else "map(array(varchar), integer)"
    )
    query_id = "map-late-collision" if late else "map-first-collision"

    def respond(request: WireRequest) -> WireResponse:
        if late and request.method == "POST":
            return WireResponse(
                coordinator.page(
                    query_id,
                    columns=[column("value", type_name)],
                    next_path="/v1/statement/map-late-collision/1",
                )
            )
        metadata = coordinator.page(query_id, columns=[column("value", type_name)])
        raw_body = (json.dumps(metadata)[:-1] + ',"data":' + raw_data + "}").encode()
        return WireResponse(raw_body=raw_body)

    async def exercise() -> None:
        async with mcp_client(coordinator) as client:
            result = await client.call_tool("query", {"sql": "SELECT * FROM map_collision_fixture"})
            assert result.is_error
            assert result.structured_content is None
            message = " ".join(block.text for block in result.content if block.type == "text")
            assert "duplicate" in message.lower()
            assert query_id in message

    with WireCoordinator(respond) as coordinator:
        asyncio.run(exercise())
    assert [r.method for r in coordinator.requests].count("POST") == 1

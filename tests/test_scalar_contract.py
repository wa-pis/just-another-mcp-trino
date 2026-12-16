"""Scalar values cross the actual stdio MCP/official-driver HTTP boundary."""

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


@pytest.mark.parametrize("null_values", [False, True], ids=["values", "typed-nulls"])
def test_scalar_wire_values_and_metadata_survive_mcp(null_values: bool) -> None:
    # These are coordinator JSON values, not Python datetime/Decimal objects.
    # The interval examples use the actual full-family wire representation;
    # CAST(interval AS VARCHAR) has different, qualifier-specific formatting.
    vectors: list[tuple[str, str, dict[str, Any], Any, Any]] = [
        ("yes", "boolean", signature("boolean"), True, True),
        ("no", "boolean", signature("boolean"), False, False),
        ("tiny_min", "tinyint", signature("tinyint"), -128, -128),
        ("small_max", "smallint", signature("smallint"), 32767, 32767),
        ("int_min", "integer", signature("integer"), -2147483648, -2147483648),
        ("big_min", "bigint", signature("bigint"), -9223372036854775808, -9223372036854775808),
        ("big_max", "bigint", signature("bigint"), 9223372036854775807, 9223372036854775807),
        ("beyond_js", "bigint", signature("bigint"), 9007199254740993, 9007199254740993),
        ("real", "real", signature("real"), 1.5, 1.5),
        ("double", "double", signature("double"), -1.5, -1.5),
        ("negative_zero", "double", signature("double"), -0.0, -0.0),
        ("nan", "double", signature("double"), "NaN", "NaN"),
        ("positive_inf", "real", signature("real"), "Infinity", "Infinity"),
        ("negative_inf", "double", signature("double"), "-Infinity", "-Infinity"),
        ("decimal_p1", "decimal(1, 0)", signature("decimal", 1, 0), "9", "9"),
        (
            "decimal_p18",
            "decimal(18, 0)",
            signature("decimal", 18, 0),
            "999999999999999999",
            "999999999999999999",
        ),
        (
            "decimal_p19",
            "decimal(19, 0)",
            signature("decimal", 19, 0),
            "-9999999999999999999",
            "-9999999999999999999",
        ),
        (
            "decimal_p38",
            "decimal(38, 8)",
            signature("decimal", 38, 8),
            "999999999999999999999999999999.99999999",
            "999999999999999999999999999999.99999999",
        ),
        (
            "decimal_scale38",
            "decimal(38, 38)",
            signature("decimal", 38, 38),
            "0.12345678901234567890123456789012345678",
            "0.12345678901234567890123456789012345678",
        ),
        ("padded_char", "char(4)", signature("char", 4), "a   ", "a   "),
        ("unicode", "varchar", signature("varchar", 2147483647), "Я 😀 雪", "Я 😀 雪"),
        ("empty_text", "varchar", signature("varchar", 2147483647), "", ""),
        (
            "text_control",
            "varchar",
            signature("varchar", 2147483647),
            "2024-01-02 03:04:05.123456789012",
            "2024-01-02 03:04:05.123456789012",
        ),
        (
            "json",
            "json",
            signature("json"),
            '{"s":"AP8=","n":9007199254740993}',
            '{"s":"AP8=","n":9007199254740993}',
        ),
        (
            "uuid",
            "uuid",
            signature("uuid"),
            "123e4567-e89b-12d3-a456-426614174000",
            "123e4567-e89b-12d3-a456-426614174000",
        ),
        ("ipv6", "ipaddress", signature("ipaddress"), "2001:db8::1", "2001:db8::1"),
        ("binary", "varbinary", signature("varbinary"), "AAF/gP8=", {"base64": "AAF/gP8="}),
        ("empty_binary", "varbinary", signature("varbinary"), "", {"base64": ""}),
        ("negative_date", "date", signature("date"), "-2001-08-22", "-2001-08-22"),
        ("date_above_python", "date", signature("date"), "+10000-01-02", "+10000-01-02"),
        (
            "precise_time",
            "time(12)",
            signature("time", 12),
            "23:59:59.999999999999",
            "23:59:59.999999999999",
        ),
        (
            "zoned_time",
            "time(12) with time zone",
            signature("time with time zone", 12),
            "03:04:05.123456789012+05:30",
            "03:04:05.123456789012+05:30",
        ),
        (
            "upper_timestamp",
            "timestamp(12)",
            signature("timestamp", 12),
            "9999-12-31 23:59:59.999999999999",
            "9999-12-31T23:59:59.999999999999",
        ),
        (
            "timestamp_above_python",
            "timestamp(12)",
            signature("timestamp", 12),
            "+10000-01-02 03:04:05.123456789012",
            "+10000-01-02T03:04:05.123456789012",
        ),
        (
            "timestamp_region",
            "timestamp(12) with time zone",
            signature("timestamp with time zone", 12),
            "2024-01-02 03:04:05.123456789012 Europe/Paris",
            "2024-01-02T03:04:05.123456789012 Europe/Paris",
        ),
        (
            "year_interval",
            "INTERVAL YEAR(3) TO MONTH",
            signature("interval year to month", 3),
            "-123-4",
            "-123-4",
        ),
        (
            "day_interval",
            "INTERVAL DAY(2) TO SECOND(12)",
            signature("interval day to second", 2, 12),
            "-12 03:04:05.123456789012",
            "-12 03:04:05.123456789012",
        ),
        (
            "negative_pico",
            "INTERVAL SECOND(1, 12)",
            signature("interval day to second", 1, 12),
            "-0 00:00:00.000000000001",
            "-0 00:00:00.000000000001",
        ),
    ]
    columns = [column(name, type_, sig) for name, type_, sig, _, _ in vectors]
    wire_row = [None if null_values else raw for _, _, _, raw, _ in vectors]
    expected_row = [None if null_values else expected for _, _, _, _, expected in vectors]

    def respond(request: WireRequest) -> WireResponse:
        if request.method == "POST":
            assert request.body == "SELECT * FROM scalar_wire_fixture"
            return WireResponse(
                coordinator.page(
                    columns=columns,
                    data=[wire_row],
                    next_path="/v1/statement/fixture-query/1",
                    stats={"state": "FINISHED"},
                )
            )
        assert request.method == "GET"
        return WireResponse(coordinator.page())

    async def exercise() -> None:
        async with mcp_client(coordinator) as client:
            result = await client.call_tool("query", {"sql": "SELECT * FROM scalar_wire_fixture"})
            assert not result.is_error
            assert result.structured_content is not None
            payload = result.structured_content
            assert payload["columns"] == [
                {"name": name, "type": type_} for name, type_, _, _, _ in vectors
            ]
            # JSON comparison protects bool/int, string/number and signed zero.
            assert json.dumps(payload["rows"], ensure_ascii=False, allow_nan=False) == json.dumps(
                [expected_row], ensure_ascii=False, allow_nan=False
            )
            assert payload["row_count"] == 1
            assert payload["truncated"] is False
            json.dumps(payload, allow_nan=False)

    with WireCoordinator(respond) as coordinator:
        asyncio.run(exercise())
    assert [request.method for request in coordinator.requests] == ["POST", "GET"]
    capabilities = set(coordinator.requests[0].headers["x-trino-client-capabilities"].split(","))
    assert {"PARAMETRIC_DATETIME", "PARAMETRIC_INTERVAL"} <= capabilities

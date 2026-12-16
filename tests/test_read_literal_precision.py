"""Read validation must not change Trino's inferred literal type or value."""

import asyncio

import pytest
from support.mcp import mcp_client
from support.wire import WireCoordinator, WireRequest, WireResponse, column

from just_another_mcp_trino.sql import validate_read_query


@pytest.mark.parametrize(
    "sql",
    [
        "select DECIMAL '0.1' AS value",
        "SELECT DECIMAL '1234567890123456789'",
        "SELECT DECIMAL '999999999999999999999999999999.99999999'",
        "SELECT DECIMAL '-0.00000000000000000000000000000000000001'",
        "SELECT 'кириллица; DROP TABLE x' AS text, /* keep quoted; text */ DECIMAL '1.23'",
        "WITH x AS (VALUES DECIMAL '1.23') SELECT * FROM x",
    ],
)
def test_read_validation_retains_original_literal_semantics(sql: str) -> None:
    assert validate_read_query(f"/* surrounding */ {sql}; -- surrounding") == sql


def test_original_decimal_literal_reaches_driver_and_mcp_retains_full_scale() -> None:
    exact = "999999999999999999999999999999.99999999"
    sql = f"SELECT DECIMAL '{exact}' AS amount"

    def respond(request: WireRequest) -> WireResponse:
        assert request.body == sql
        return WireResponse(
            coordinator.page(
                columns=[
                    column(
                        "amount",
                        "decimal(38,8)",
                        {
                            "rawType": "decimal",
                            "arguments": [
                                {"kind": "LONG", "value": 38},
                                {"kind": "LONG", "value": 8},
                            ],
                        },
                    )
                ],
                data=[[exact]],
            )
        )

    async def exercise() -> None:
        async with mcp_client(coordinator) as client:
            result = await client.call_tool("query", {"sql": sql + "; -- ignored suffix"})
            assert not result.is_error
            assert result.structured_content is not None
            assert result.structured_content["rows"] == [[exact]]
            assert result.structured_content["columns"] == [
                {"name": "amount", "type": "decimal(38,8)"}
            ]

    with WireCoordinator(respond) as coordinator:
        asyncio.run(exercise())
    assert [request.body for request in coordinator.requests] == [sql]

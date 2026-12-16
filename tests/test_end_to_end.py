"""Exercise the MCP subprocess and real Trino driver against a fake coordinator."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest
from mcp import Client
from mcp.client.stdio import StdioServerParameters


def test_stdio_to_trino_http_and_truncation_cancellation(caplog: pytest.LogCaptureFixture) -> None:
    requests: list[tuple[str, str, str, dict[str, str]]] = []

    class Coordinator(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            pass

        def record(self, body: str = "") -> None:
            requests.append(
                (self.command, self.path, body, {k.lower(): v for k, v in self.headers.items()})
            )

        def send_json(self, payload: dict[str, Any]) -> None:
            content = json.dumps(payload).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)

        def page(
            self,
            query_id: str,
            column_name: str,
            column_type: str,
            rows: list[list[Any]],
            next_path: str | None = None,
        ) -> dict[str, Any]:
            response: dict[str, Any] = {
                "id": query_id,
                "infoUri": f"{base_url}/ui/query.html?{query_id}",
                "columns": [
                    {
                        "name": column_name,
                        "type": column_type,
                        "typeSignature": {
                            "rawType": column_type,
                            "arguments": (
                                [{"kind": "LONG", "value": 2147483647}]
                                if column_type == "varchar"
                                else []
                            ),
                        },
                    }
                ],
                "stats": {"state": "RUNNING" if next_path else "FINISHED"},
                "data": rows,
            }
            if next_path:
                response["nextUri"] = base_url + next_path
            return response

        def do_POST(self) -> None:
            sql = self.rfile.read(int(self.headers["Content-Length"])).decode()
            self.record(sql)
            if self.path != "/v1/statement":
                self.send_error(404)
            elif sql == "SHOW CATALOGS":
                self.send_json(self.page("catalogs", "Catalog", "varchar", [["tpch"]]))
            elif sql == "SELECT 42 AS answer":
                self.send_json(self.page("answer", "answer", "bigint", [[42]]))
            elif sql == "SELECT orderkey FROM tpch.tiny.orders":
                self.send_json(
                    self.page(
                        "limited", "orderkey", "bigint", [[1], [2]], "/v1/statement/limited/1"
                    )
                )
            else:
                self.send_error(400, "Unexpected SQL in integration test")

        def do_GET(self) -> None:
            self.record()
            if self.path == "/v1/statement/limited/1":
                self.send_json(
                    self.page(
                        "limited", "orderkey", "bigint", [[3], [4]], "/v1/statement/limited/2"
                    )
                )
            else:
                self.send_error(404)

        def do_DELETE(self) -> None:
            self.record()
            self.send_response(204)
            self.send_header("Content-Length", "0")
            self.end_headers()

    coordinator = ThreadingHTTPServer(("127.0.0.1", 0), Coordinator)
    base_url = f"http://127.0.0.1:{coordinator.server_port}"
    coordinator_thread = threading.Thread(target=coordinator.serve_forever, daemon=True)
    coordinator_thread.start()
    environment = {key: value for key, value in os.environ.items() if not key.startswith("TRINO_")}
    environment.update(
        {
            "TRINO_HOST": "127.0.0.1",
            "TRINO_PORT": str(coordinator.server_port),
            "TRINO_HTTP_SCHEME": "http",
            "TRINO_USER": "tester",
        }
    )

    async def exercise() -> None:
        server = StdioServerParameters(
            command=sys.executable,
            args=["-m", "just_another_mcp_trino"],
            env=environment,
        )
        async with Client(server, read_timeout_seconds=10) as client:
            catalogs = await client.call_tool("list_catalogs")
            assert not catalogs.is_error
            assert catalogs.structured_content is not None
            assert catalogs.structured_content["rows"] == [["tpch"]]
            assert catalogs.structured_content["columns"] == [
                {"name": "Catalog", "type": "varchar"}
            ]

            answer = await client.call_tool("query", {"sql": "SELECT 42 AS answer"})
            assert not answer.is_error
            assert answer.structured_content is not None
            assert answer.structured_content["rows"] == [[42]]
            assert answer.structured_content["query_id"] == "answer"
            assert answer.structured_content["truncated"] is False

            limited = await client.call_tool(
                "query", {"sql": "SELECT orderkey FROM tpch.tiny.orders", "max_rows": 1}
            )
            assert not limited.is_error
            assert limited.structured_content is not None
            assert limited.structured_content["rows"] == [[1]]
            assert limited.structured_content["row_count"] == 1
            assert limited.structured_content["truncated"] is True
            assert limited.structured_content["truncation_reason"] == "row_limit"

    try:
        with caplog.at_level(logging.ERROR):
            asyncio.run(exercise())
    finally:
        coordinator.shutdown()
        coordinator.server_close()
        coordinator_thread.join(timeout=5)

    assert not [record for record in caplog.records if "JSONRPC" in record.message]
    posts = [request for request in requests if request[0] == "POST"]
    assert len(posts) == 3
    assert all(request[3]["x-trino-source"] == "just-another-mcp-trino" for request in posts)
    assert all("query_max_run_time=60s" in request[3]["x-trino-session"] for request in posts)
    assert all(request[3]["x-trino-user"] == "tester" for request in posts)
    assert [(method, path) for method, path, _, _ in requests if method != "POST"] == [
        ("GET", "/v1/statement/limited/1"),
        ("DELETE", "/v1/statement/limited/2"),
    ]


def test_stdio_preserves_temporal_wire_values_and_existing_json_contracts() -> None:
    negative_date = "-2001-08-22"
    precise_timestamp = "2024-01-02 03:04:05.123456789012"
    upper_timestamp = "9999-12-31 23:59:59.999999999999"
    precise_time = "23:59:59.999999999999"
    precise_decimal = "123456789012345678901234567890.12345678"

    def primitive(raw_type: str, *parameters: int) -> dict[str, Any]:
        return {
            "rawType": raw_type,
            "arguments": [{"kind": "LONG", "value": value} for value in parameters],
        }

    def nested(raw_type: str, *types: dict[str, Any]) -> dict[str, Any]:
        return {
            "rawType": raw_type,
            "arguments": [{"kind": "TYPE", "value": type_} for type_ in types],
        }

    date_type = primitive("date")
    timestamp_type = primitive("timestamp", 12)
    decimal_type = primitive("decimal", 38, 8)
    binary_type = primitive("varbinary")
    timestamp_array_type = nested("array", timestamp_type)
    row_fields = [
        ("day", date_type),
        ("moment", timestamp_type),
        ("amount", decimal_type),
        ("binary_value", binary_type),
    ]
    row_type = {
        "rawType": "row",
        "arguments": [
            {
                "kind": "NAMED_TYPE",
                "value": {
                    "fieldName": {"name": name, "delimited": False},
                    "typeSignature": type_,
                },
            }
            for name, type_ in row_fields
        ],
    }
    # Each tuple is a real Trino column signature, its JSON wire value, and the
    # expected public MCP value. Decimal, binary and map controls protect their
    # existing contracts when temporal values bypass Python datetime conversion.
    cases: list[tuple[str, str, dict[str, Any], Any, Any]] = [
        ("negative_date", "date", date_type, negative_date, negative_date),
        ("null_date", "date", date_type, None, None),
        (
            "precise_timestamp",
            "timestamp(12)",
            timestamp_type,
            precise_timestamp,
            "2024-01-02T03:04:05.123456789012",
        ),
        (
            "upper_timestamp",
            "timestamp(12)",
            timestamp_type,
            upper_timestamp,
            "9999-12-31T23:59:59.999999999999",
        ),
        ("precise_time", "time(12)", primitive("time", 12), precise_time, precise_time),
        (
            "zoned_time",
            "time(12) with time zone",
            primitive("time with time zone", 12),
            "03:04:05.123456789012+05:30",
            "03:04:05.123456789012+05:30",
        ),
        (
            "utc_timestamp",
            "timestamp(12) with time zone",
            primitive("timestamp with time zone", 12),
            precise_timestamp + " UTC",
            "2024-01-02T03:04:05.123456789012 UTC",
        ),
        (
            "region_timestamp",
            "timestamp(12) with time zone",
            primitive("timestamp with time zone", 12),
            precise_timestamp + " Europe/Paris",
            "2024-01-02T03:04:05.123456789012 Europe/Paris",
        ),
        (
            "offset_timestamp",
            "timestamp(12) with time zone",
            primitive("timestamp with time zone", 12),
            precise_timestamp + " +01:00",
            "2024-01-02T03:04:05.123456789012 +01:00",
        ),
        (
            "timestamp_array",
            "array(timestamp(12))",
            timestamp_array_type,
            [precise_timestamp, None, upper_timestamp],
            ["2024-01-02T03:04:05.123456789012", None, "9999-12-31T23:59:59.999999999999"],
        ),
        (
            "temporal_row",
            "row(day date, moment timestamp(12), amount decimal(38, 8), binary_value varbinary)",
            row_type,
            [negative_date, upper_timestamp, precise_decimal, "AP8="],
            [
                negative_date,
                "9999-12-31T23:59:59.999999999999",
                precise_decimal,
                {"base64": "AP8="},
            ],
        ),
        (
            "temporal_map",
            "map(date, array(timestamp(12)))",
            nested("map", date_type, timestamp_array_type),
            {negative_date: [upper_timestamp, None]},
            {"entries": [[negative_date, ["9999-12-31T23:59:59.999999999999", None]]]},
        ),
        (
            "numeric_map",
            "map(integer, varchar(3))",
            nested("map", primitive("integer"), primitive("varchar", 3)),
            {"1": "one", "2": "two"},
            {"entries": [[1, "one"], [2, "two"]]},
        ),
        ("amount", "decimal(38, 8)", decimal_type, precise_decimal, precise_decimal),
        ("binary_value", "varbinary", binary_type, "AP8=", {"base64": "AP8="}),
        (
            "text_values",
            "array(varchar)",
            nested("array", primitive("varchar", 2147483647)),
            [negative_date, precise_timestamp, precise_decimal, "AP8="],
            [negative_date, precise_timestamp, precise_decimal, "AP8="],
        ),
        ("exact_integer", "bigint", primitive("bigint"), 9007199254740993, 9007199254740993),
    ]
    columns = [
        {"name": name, "type": type_, "typeSignature": signature}
        for name, type_, signature, _, _ in cases
    ]
    query = "SELECT * FROM temporal_wire_fixture"

    class Coordinator(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            pass

        def do_POST(self) -> None:
            sql = self.rfile.read(int(self.headers["Content-Length"])).decode()
            if self.path != "/v1/statement" or sql != query:
                self.send_error(400, "Unexpected SQL in temporal integration test")
                return
            content = json.dumps(
                {
                    "id": "temporal-values",
                    "infoUri": f"{base_url}/ui/query.html?temporal-values",
                    "columns": columns,
                    "stats": {"state": "FINISHED"},
                    "data": [[wire_value for _, _, _, wire_value, _ in cases]],
                }
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)

    coordinator = ThreadingHTTPServer(("127.0.0.1", 0), Coordinator)
    base_url = f"http://127.0.0.1:{coordinator.server_port}"
    coordinator_thread = threading.Thread(target=coordinator.serve_forever, daemon=True)
    coordinator_thread.start()
    environment = {key: value for key, value in os.environ.items() if not key.startswith("TRINO_")}
    environment.update(
        {
            "TRINO_HOST": "127.0.0.1",
            "TRINO_PORT": str(coordinator.server_port),
            "TRINO_HTTP_SCHEME": "http",
            "TRINO_USER": "tester",
        }
    )

    async def exercise() -> None:
        server = StdioServerParameters(
            command=sys.executable,
            args=["-m", "just_another_mcp_trino"],
            env=environment,
        )
        async with Client(server, read_timeout_seconds=10) as client:
            result = await client.call_tool("query", {"sql": query})
            assert not result.is_error
            assert result.structured_content is not None
            assert result.structured_content["rows"] == [
                [expected_value for _, _, _, _, expected_value in cases]
            ]
            assert result.structured_content["columns"] == [
                {"name": name, "type": type_} for name, type_, _, _, _ in cases
            ]
            assert result.structured_content["row_count"] == 1
            assert result.structured_content["truncated"] is False

    try:
        asyncio.run(exercise())
    finally:
        coordinator.shutdown()
        coordinator.server_close()
        coordinator_thread.join(timeout=5)

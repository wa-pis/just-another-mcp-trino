"""Verify direct and negotiated Trino result pages through MCP stdio."""

from __future__ import annotations

import asyncio
import json
from base64 import b64encode
from pathlib import Path
from typing import Any

import pytest
import zstandard
from mcp import Client
from support.wire import WireRequest, WireResponse, column
from test_mcp_authentication import _error, _parameters, _success
from test_mcp_connection_settings import _tls_paths, _TlsCoordinator
from test_recursive_results import _container, _row, _scalar

_ENCODINGS = ("json", "json+lz4", "json+zstd")
_NEGOTIATION = "X-Trino-Query-Data-Encoding"
_SQL = "SELECT precise_values FROM fixture"
_SET = "SET SESSION join_distribution_type = 'BROADCAST'"
_NEXT = "/v1/statement/executing/precise/1"
_ACK = "/v1/spooled/ack/fixture-segment"
_STORAGE = "/bucket/result?signature=fixture-signed-url"
_PASSWORD = "fixture-spooling-password"
_EXTRA = "fixture-private-extra-credential"
_WARNING = {
    "warningCode": {"code": 123, "name": "FIXTURE_WARNING"},
    "message": "A warning from the last coordinator page",
}
_PRECISION = "2024-01-02 03:04:05.123456789012"
_DECIMAL = "12345678901234567890123456.123456789012"
_DECLARED = (
    "array(row(moment timestamp(12), mappings map(integer, decimal(38, 12)), payload varbinary))"
)
_ROWS = [
    [[[_PRECISION, {"7": _DECIMAL}, "AP8="], [None, {}, ""]]],
    [[None, ["9999-12-31 23:59:59.999999999999", {"-1": None}, None]]],
    [None],
]
_EXPECTED = [
    [
        [
            [
                _PRECISION.replace(" ", "T"),
                {"entries": [[7, _DECIMAL]]},
                {"base64": "AP8="},
            ],
            [None, {"entries": []}, {"base64": ""}],
        ]
    ],
    [[None, ["9999-12-31T23:59:59.999999999999", {"entries": [[-1, None]]}, None]]],
    [None],
]


def _column() -> dict[str, Any]:
    return column(
        "precise_values",
        _DECLARED,
        _container(
            "array",
            _row(
                ("moment", _scalar("timestamp", 12)),
                ("mappings", _container("map", _scalar("integer"), _scalar("decimal", 38, 12))),
                ("payload", _scalar("varbinary")),
            ),
        ),
    )


def _json(rows: list[list[Any]]) -> bytes:
    return json.dumps(rows, separators=(",", ":"), ensure_ascii=False).encode()


def _body(encoding: str, raw: bytes) -> tuple[bytes, dict[str, int]]:
    if encoding == "json+lz4":
        lz4 = pytest.importorskip("lz4.block")
        encoded = lz4.compress(raw, store_size=False)
    elif encoding == "json+zstd":
        encoded = zstandard.ZstdCompressor().compress(raw)
    else:
        return raw, {"segmentSize": len(raw)}

    return encoded, {"segmentSize": len(encoded), "uncompressedSize": len(raw)}


def _inline(raw: bytes, encoding: str) -> dict[str, Any]:
    encoded, metadata = _body(encoding, raw)
    return {"type": "inline", "data": b64encode(encoded).decode("ascii"), "metadata": metadata}


def _data(encoding: str, *segments: dict[str, Any]) -> dict[str, Any]:
    return {"encoding": encoding, "metadata": {}, "segments": list(segments)}


def _remote(uri: str, metadata: dict[str, int], *, ack_uri: str | None = None) -> dict[str, Any]:
    segment = {
        "type": "spooled",
        "uri": uri,
        "headers": {"X-Fixture-Storage": ["segment-only"]},
        "metadata": metadata,
    }
    return {**segment, "ackUri": ack_uri} if ack_uri is not None else segment


def _storage_request(request: WireRequest, path: str) -> None:
    assert (request.method, request.path, request.body) == ("GET", path, "")
    assert not any(key.startswith("x-trino-") for key in request.headers)
    assert not ({"authorization", "proxy-authorization", "cookie"} & request.headers.keys())


@pytest.mark.parametrize(
    ("encoding", "spooled"),
    [
        ("direct", False),
        *((value, True) for value in _ENCODINGS),
        pytest.param("json+zstd", False, id="direct-fallback"),
    ],
)
def test_direct_and_spooled_codecs_preserve_exact_values_and_statement_state(
    encoding: str, spooled: bool, tmp_path: Path
) -> None:
    cert, key = _tls_paths(tmp_path)
    requested = None if encoding == "direct" else encoding
    remote_bytes, remote_metadata = _body(encoding, _json(_ROWS[1:2]))
    encoding_header = {_NEGOTIATION: encoding} if spooled else {}
    basic = b64encode(f"sql-user:{_PASSWORD}".encode("ascii")).decode("ascii")

    def storage_respond(request: WireRequest) -> WireResponse:
        _storage_request(request, _STORAGE)
        assert request.headers["x-fixture-storage"] == "segment-only"
        return WireResponse(raw_body=remote_bytes)

    def coordinator_respond(request: WireRequest) -> WireResponse:
        if request.path == _ACK:
            _storage_request(request, _ACK)
            assert request.headers["x-fixture-storage"] == "segment-only"
            return WireResponse(status=204)
        assert request.headers["authorization"] == f"Basic {basic}"
        assert request.headers["x-trino-extra-credential"] == f"fixture={_EXTRA}"
        assert request.headers["x-trino-source"] == "mcp-fixture"
        if request.method == "POST":
            assert request.path == "/v1/statement"
            assert request.headers.get(_NEGOTIATION.lower()) == requested
            if request.body == _SET:
                assert "join_distribution_type=" not in request.headers["x-trino-session"]
                return WireResponse(
                    coordinator.page("set-property", updateType="SET SESSION"),
                    headers={"X-Trino-Set-Session": "join_distribution_type=BROADCAST"},
                )
            assert request.body == _SQL
            assert "join_distribution_type=BROADCAST" in request.headers["x-trino-session"]
            page: list[list[Any]] | dict[str, Any] = _ROWS[:2]
            if spooled:
                page = _data(
                    encoding,
                    _inline(_json(_ROWS[:1]), encoding),
                    _remote(
                        storage.url + _STORAGE,
                        remote_metadata,
                        ack_uri=coordinator.url + _ACK,
                    ),
                )
            return WireResponse(
                coordinator.page("precise", columns=[_column()], data=page, next_path=_NEXT),
                headers=encoding_header,
            )

        assert (request.method, request.path) == ("GET", _NEXT)
        # Trino can send an uncompressed inline segment below its compression threshold.
        tail = _ROWS[2:] if not spooled else _data(encoding, _inline(_json(_ROWS[2:]), "json"))
        return WireResponse(
            coordinator.page("precise", data=tail, warnings=[_WARNING]),
            headers=encoding_header,
        )

    storage = _TlsCoordinator(storage_respond, cert, key)
    coordinator = _TlsCoordinator(coordinator_respond, cert, key)

    async def run() -> None:
        params = _parameters(
            coordinator,
            cert,
            TRINO_ACCESS_MODE="full",
            TRINO_PASSWORD=_PASSWORD,
            TRINO_EXTRA_CREDENTIALS=json.dumps({"fixture": _EXTRA}),
            TRINO_SOURCE="mcp-fixture",
            TRINO_RESULT_ENCODING=encoding,
            TRINO_SPOOLING_ALLOWED_ORIGINS=json.dumps([storage.url]),
        )
        async with Client(params, cache=None) as client:
            session_id = _success(await client.call_tool("open_session", {}))["session_id"]
            setup = _success(
                await client.call_tool("execute", {"sql": _SET, "session_id": session_id})
            )
            assert setup["completion"] == "completed"
            assert setup["update_type"] == "SET SESSION"
            result = _success(
                await client.call_tool("execute", {"sql": _SQL, "session_id": session_id})
            )
            assert result["rows"] == _EXPECTED
            assert result["columns"] == [{"name": "precise_values", "type": _DECLARED}]
            assert result["row_count"] == 3
            assert not result["truncated"]
            assert result["truncation_reason"] is None
            assert result["query_id"] == "precise"
            assert result["completion"] == "completed"
            assert result["warnings"] == [_WARNING]
            assert result["update_type"] is None
            assert result["update_count"] is None

    with coordinator, storage:
        asyncio.run(run())

    assert [request.body for request in coordinator.requests if request.method == "POST"] == [
        _SET,
        _SQL,
    ]
    assert [request.path for request in coordinator.requests if request.method == "GET"].count(
        _NEXT
    ) == 1
    assert [request.path for request in storage.requests] == ([_STORAGE] if spooled else [])
    assert [request.path for request in coordinator.requests].count(_ACK) == int(spooled)


@pytest.mark.parametrize("encoding", ["direct", "json+zstd"])
def test_query_keeps_legacy_output_and_row_limit_for_both_protocols(
    encoding: str, tmp_path: Path
) -> None:
    cert, key = _tls_paths(tmp_path)
    requested = None if encoding == "direct" else encoding

    def respond(request: WireRequest) -> WireResponse:
        assert (request.method, request.path, request.body) == ("POST", "/v1/statement", _SQL)
        assert request.headers.get(_NEGOTIATION.lower()) == requested
        data = _ROWS if requested is None else _data(encoding, _inline(_json(_ROWS), encoding))
        headers = {} if requested is None else {_NEGOTIATION: encoding}
        return WireResponse(
            coordinator.page("limited", columns=[_column()], data=data), headers=headers
        )

    coordinator = _TlsCoordinator(respond, cert, key)

    async def run() -> None:
        async with Client(
            _parameters(coordinator, cert, TRINO_RESULT_ENCODING=encoding), cache=None
        ) as client:
            result = _success(await client.call_tool("query", {"sql": _SQL, "max_rows": 1}))
            assert set(result) == {
                "columns",
                "rows",
                "row_count",
                "truncated",
                "truncation_reason",
                "query_id",
                "stats",
                "duration_ms",
            }
            assert result["rows"] == _EXPECTED[:1]
            assert result["columns"] == [{"name": "precise_values", "type": _DECLARED}]
            assert result["row_count"] == 1
            assert result["truncated"]
            assert result["truncation_reason"] == "row_limit"
            assert result["query_id"] == "limited"

    with coordinator:
        asyncio.run(run())
    assert len(coordinator.requests) == 1


@pytest.mark.parametrize(
    ("encoding", "location"), [("json+lz4", "inline"), ("json+zstd", "remote")]
)
def test_duplicate_nested_map_keys_in_segments_fail_before_driver_parse(
    encoding: str, location: str, tmp_path: Path
) -> None:
    cert, key = _tls_paths(tmp_path)
    marker = "DUPLICATE-MAP-PAIR-MUST-NOT-BE-LOGGED"
    raw = _json(_ROWS[:1]).replace(
        f'"7":"{_DECIMAL}"'.encode(),
        f'"7":"{_DECIMAL}","7":"{marker}"'.encode(),
    )
    assert raw.count(b'"7":') == 2
    remote_bytes, metadata = _body(encoding, raw)

    def storage_respond(request: WireRequest) -> WireResponse:
        _storage_request(request, _STORAGE)
        return WireResponse(raw_body=remote_bytes)

    def coordinator_respond(request: WireRequest) -> WireResponse:
        assert (request.method, request.path, request.body) == ("POST", "/v1/statement", _SQL)
        assert request.headers.get(_NEGOTIATION.lower()) == encoding
        segment = (
            _inline(raw, encoding)
            if location == "inline"
            else _remote(
                storage.url + _STORAGE,
                metadata,
                ack_uri=coordinator.url + _ACK,
            )
        )
        return WireResponse(
            coordinator.page("invalid-segment", columns=[_column()], data=_data(encoding, segment)),
            headers={_NEGOTIATION: encoding},
        )

    storage = _TlsCoordinator(storage_respond, cert, key)
    coordinator = _TlsCoordinator(coordinator_respond, cert, key)

    async def run() -> None:
        async with Client(
            _parameters(
                coordinator,
                cert,
                TRINO_RESULT_ENCODING=encoding,
                TRINO_SPOOLING_ALLOWED_ORIGINS=json.dumps([storage.url]),
            ),
            cache=None,
        ) as client:
            result = await client.call_tool("execute", {"sql": _SQL})
            error = _error(result)
            assert error["error_name"] == "RESULT_ENCODING_ERROR"
            assert error["query_id"] == "invalid-segment"
            assert marker not in str(result)

    with coordinator, storage:
        asyncio.run(run())
    assert [(request.method, request.path) for request in coordinator.requests] == [
        ("POST", "/v1/statement"),
    ]
    assert [request.path for request in storage.requests] == (
        [_STORAGE] if location == "remote" else []
    )


@pytest.mark.parametrize("failure", ["response-header", "envelope", "origin", "redirect"])
def test_failed_spooling_negotiation_or_storage_scope_does_not_replay_sql(
    failure: str, tmp_path: Path
) -> None:
    cert, key = _tls_paths(tmp_path)
    requested = "json"
    sql = "CREATE TABLE memory.disposable_spooling_wire.t (n bigint)"
    _, metadata = _body(requested, _json(_ROWS[:1]))

    def denied_respond(request: WireRequest) -> WireResponse:
        raise AssertionError(f"Untrusted storage received {request.method}")

    def storage_respond(request: WireRequest) -> WireResponse:
        _storage_request(request, _STORAGE)
        return WireResponse(status=302, headers={"Location": denied.url + _STORAGE})

    def coordinator_respond(request: WireRequest) -> WireResponse:
        assert (request.method, request.path, request.body) == ("POST", "/v1/statement", sql)
        assert request.headers.get(_NEGOTIATION.lower()) == requested
        if failure == "response-header":
            # A direct fallback is legal only without conflicting negotiation.
            return WireResponse(
                coordinator.page("spooling-failure", columns=[_column()], data=_ROWS[:1]),
                headers={_NEGOTIATION: "json+zstd"},
            )
        encoding = "json+lz4" if failure == "envelope" else requested
        uri = storage.url if failure in {"redirect", "envelope"} else denied.url
        segment = _remote(uri + _STORAGE, metadata)
        return WireResponse(
            coordinator.page(
                "spooling-failure", columns=[_column()], data=_data(encoding, segment)
            ),
            headers={_NEGOTIATION: requested},
        )

    denied = _TlsCoordinator(denied_respond, cert, key)
    storage = _TlsCoordinator(storage_respond, cert, key)
    coordinator = _TlsCoordinator(coordinator_respond, cert, key)

    async def run() -> None:
        async with Client(
            _parameters(
                coordinator,
                cert,
                TRINO_ACCESS_MODE="full",
                TRINO_RESULT_ENCODING=requested,
                TRINO_SPOOLING_ALLOWED_ORIGINS=json.dumps([storage.url]),
            ),
            cache=None,
        ) as client:
            result = await client.call_tool("execute", {"sql": sql})
            error = _error(result)
            assert error["error_name"] == "RESULT_ENCODING_ERROR"
            assert error["query_id"] == "spooling-failure"
            assert "fixture-signed-url" not in str(result)

    with coordinator, storage, denied:
        asyncio.run(run())
    assert [(request.method, request.path) for request in coordinator.requests] == [
        ("POST", "/v1/statement"),
    ]
    assert [request.path for request in storage.requests] == (
        [_STORAGE] if failure == "redirect" else []
    )
    assert denied.requests == []

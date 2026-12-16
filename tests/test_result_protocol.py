"""Reject lossy direct JSON pages without exposing cells or changing valid bytes."""

from __future__ import annotations

import asyncio
import base64
from unittest.mock import Mock

import pytest
from requests import Response
from support.mcp import mcp_client
from support.wire import WireCoordinator, WireRequest, WireResponse, column

from just_another_mcp_trino.client import ExecutionError, TrinoClient
from just_another_mcp_trino.config import Settings
from just_another_mcp_trino.protocol import ResultSession
from just_another_mcp_trino.result_protocol import ResultEncodingError, validate_result_response
from just_another_mcp_trino.values import result_converter


def response(body: bytes, *, status: int = 200, url: str | None = None) -> Response:
    result = Response()
    result.status_code = status
    result.url = url or "https://coordinator.test:8443/v1/statement/query/1"
    result.encoding = "utf-8"
    result._content = body
    return result


@pytest.mark.parametrize(
    "body",
    [
        b'{"id":"q", "data":[[{"same":1}],[{"same":2}]]}',
        b'{"id":"q", "data":[["{\\"same\\":1,\\"same\\":2}"]]}',
        b'{"id":"q", "data":[[{"":null,"null":""}]]}',
        b"",
        b"not a JSON response",
        b'{"unfinished":',
    ],
    ids=[
        "separate-objects",
        "json-column-text",
        "distinct-null-empty",
        "empty",
        "invalid",
        "partial",
    ],
)
def test_non_duplicate_and_invalid_pages_keep_original_response(body: bytes) -> None:
    original = response(body)
    assert validate_result_response(original) is original
    assert original.content == body


@pytest.mark.parametrize("escaped", [False, True])
def test_duplicate_detector_reports_type_query_but_never_raw_key_or_value(escaped: bool) -> None:
    second_key = b"\\u0073ecret-key" if escaped else b"secret-key"
    body = (
        b'{"id":"owned-query", "columns":[{"type":"map(array(varchar), bigint)"}],'
        b'"data":[[{"secret-key":"private-first","' + second_key + b'":"private-last"}]]}'
    )
    original = response(body)
    with pytest.raises(ResultEncodingError) as caught:
        validate_result_response(original)
    error = caught.value
    assert error.query_id == "owned-query"
    assert error.trino_type == "map(array(varchar), bigint)"
    assert "owned-query" in str(error)
    assert "map(array(varchar), bigint)" in str(error)
    assert "secret-key" not in str(error)
    assert "private" not in str(error)
    assert original.content == body


@pytest.mark.parametrize(
    ("status", "url"),
    [
        (401, "https://coordinator.test:8443/v1/statement"),
        (500, "https://coordinator.test:8443/v1/statement/q/1"),
        (200, "https://different.test:8443/v1/statement"),
        (200, "https://coordinator.test:8443/v1/info"),
        (200, "https://coordinator.test:8443/v1/statement-unrelated"),
    ],
)
def test_guard_ignores_non_result_responses(status: int, url: str) -> None:
    # Invoke the registered public response hook, not a private driver method.
    page = response(b'{"key":1,"key":2}', status=status, url=url)
    with ResultSession("https://coordinator.test:8443") as session:
        assert len(session.hooks["response"]) == 1
        assert session.hooks["response"][0](page) is page


def test_conversion_failure_adds_available_query_id_and_closes_resources(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cursor = Mock(
        description=[("value", "variant")], stats={}, query_id="known-query", update_count=None
    )
    # JSON would be an irreversible downgrade for a declared VARIANT result.
    cursor.fetchone.return_value = ['{"private": "cell-value"}']
    connection = Mock()
    connection.cursor.return_value = cursor
    monkeypatch.setattr(
        "just_another_mcp_trino.client.trino.dbapi.connect", Mock(return_value=connection)
    )
    client = TrinoClient(Settings(host="localhost", user="tester", password=None))
    with pytest.raises(ExecutionError) as caught:
        client.execute("SELECT CAST(NULL AS VARIANT)")
    message = str(caught.value)
    assert "representation error" in message
    assert "variant" in message
    assert "known-query" in message
    assert "private" not in message
    assert "cell-value" not in message
    cursor.execute.assert_called_once()
    cursor.close.assert_called_once()
    connection.close.assert_called_once()


@pytest.mark.parametrize("name", ["time", "timestamp", "interval", '"quoted, field"'])
def test_temporal_field_names_do_not_hide_known_nested_types(name: str) -> None:
    convert = result_converter(f"row({name} varbinary, moment timestamp(12))")
    assert convert(["AP8=", "2024-01-02 03:04:05.123456789012"]) == [
        {"base64": "AP8="},
        "2024-01-02T03:04:05.123456789012",
    ]


def test_raw_composite_key_preserves_declared_nested_type_spelling() -> None:
    key_type = 'ROW("field, name" ARRAY(INTEGER), INTERVAL DAY TO SECOND(12))'
    convert = result_converter(f"array(map({key_type}, varbinary))")
    assert convert([{"[[1, 2], 0 00:00:00.123456789012]": "AP8="}]) == [
        {
            "entries": [
                [
                    {
                        "trino_type": key_type,
                        "encoding": "trino-object-value-to-string",
                        "value": "[[1, 2], 0 00:00:00.123456789012]",
                    },
                    {"base64": "AP8="},
                ]
            ]
        }
    ]


@pytest.mark.parametrize("encoding", ["json", "json+lz4", "json+zstd"])
@pytest.mark.parametrize("segment_type", ["inline", "spooled"])
def test_unnegotiated_segments_cannot_bypass_duplicate_guard(
    encoding: str, segment_type: str
) -> None:
    def respond(request: WireRequest) -> WireResponse:
        # The production factory opts out even if the driver has every codec.
        assert "X-Trino-Query-Data-Encoding" not in request.headers
        if request.method == "POST":
            return WireResponse(
                coordinator.page(
                    "segmented-query",
                    columns=[column("value", "map(array(varchar), bigint)")],
                    next_path="/v1/statement/segmented-query/1",
                )
            )
        assert request.path == "/v1/statement/segmented-query/1"
        segment = (
            {
                "type": "inline",
                "data": base64.b64encode(b'[[{"[a, b]":1,"[a, b]":2}]]').decode(),
                "metadata": {},
            }
            if segment_type == "inline"
            else {
                "type": "spooled",
                "uri": coordinator.url + "/storage/private-segment",
                "ackUri": coordinator.url + "/storage/private-ack",
                "headers": {},
                "metadata": {},
            }
        )
        return WireResponse(
            coordinator.page(
                "segmented-query",
                columns=[column("value", "map(array(varchar), bigint)")],
                data={"encoding": encoding, "segments": [segment]},
            )
        )

    async def exercise() -> None:
        async with mcp_client(coordinator) as client:
            result = await client.call_tool("query", {"sql": "SELECT * FROM segmented_fixture"})
            assert result.is_error
            assert result.structured_content is None
            message = " ".join(block.text for block in result.content if block.type == "text")
            assert "segmented" in message
            assert "segmented-query" in message
            assert "map(array(varchar), bigint)" in message
            assert "losslessly" in message
            assert "private-segment" not in message
            assert "[a, b]" not in message

    with WireCoordinator(respond) as coordinator:
        asyncio.run(exercise())
    assert [r.method for r in coordinator.requests].count("POST") == 1
    assert all(not r.path.startswith("/storage/") for r in coordinator.requests)


def test_owned_statement_removes_driver_codec_advertisement() -> None:
    def respond(request: WireRequest) -> WireResponse:
        assert "X-Trino-Query-Data-Encoding" not in request.headers
        return WireResponse({"id": "direct-query", "data": []})

    with WireCoordinator(respond) as coordinator, ResultSession(coordinator.url) as session:
        session.headers["X-Trino-Query-Data-Encoding"] = "json+zstd,json+lz4,json"
        session.post(
            coordinator.url + "/v1/statement", data="SELECT 1", timeout=2
        ).raise_for_status()

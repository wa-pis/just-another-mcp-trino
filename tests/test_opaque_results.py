"""Exact opaque/Variant raw representations and bounded capability negotiation."""

from __future__ import annotations

import asyncio
import json
from typing import Any
from unittest.mock import Mock

import pytest
import trino.dbapi
from support.mcp import mcp_client
from support.wire import WireCoordinator, WireRequest, WireResponse, column

from just_another_mcp_trino.opaque import opaque_converter, opaque_encoding
from just_another_mcp_trino.protocol import ResultSession
from just_another_mcp_trino.result_protocol import ResultEncodingError

_VARIANT = {"metadata": "EQIAAQJhYg==", "value": "AgIAAQAFDBQBAAAAAwIAAQIEAA=="}
_VARIANT_NULL = {"metadata": "AQAA", "value": "AA=="}
_CAPABILITIES = "x-trino-client-capabilities"
_STOCK = {"NUMBER", "PARAMETRIC_DATETIME", "SESSION_AUTHORIZATION"}


def wrapped(value: Any) -> Any:
    return {"trino_type": "variant", "encoding": "parquet-variant", "value": value}


@pytest.mark.parametrize(
    ("type_name", "encoding"),
    [
        ("HyperLogLog", "base64"),
        ("P4HyperLogLog", "base64"),
        ("qdigest(bigint)", "base64"),
        ("qdigest(double)", "base64"),
        ("qdigest(real)", "base64"),
        ("tdigest", "base64"),
        ("SetDigest", "base64"),
        ("Geometry", "wkt"),
        ("SphericalGeography", "wkt"),
        ("BingTile", "trino-json"),
        ("KdbTree", "trino-json"),
        ("color", "trino-color"),
    ],
)
def test_legacy_opaque_encodings_are_documented_without_changing_values(
    type_name: str, encoding: str
) -> None:
    assert opaque_encoding(type_name) == encoding
    assert opaque_converter(type_name) is None


@pytest.mark.parametrize(
    "type_name",
    [
        "varchar",
        "number",
        "varbinary",
        "interval day to second",
        "INTERVAL SECOND(1, 12)",
        "custom",
    ],
)
def test_registry_does_not_guess_ordinary_or_unknown_encodings(type_name: str) -> None:
    assert opaque_encoding(type_name) is None
    assert opaque_converter(type_name) is None


@pytest.mark.parametrize("value", [_VARIANT, _VARIANT_NULL, None])
def test_binary_variant_wrapper_preserves_exact_bytes_and_distinguishes_sql_null(
    value: Any,
) -> None:
    convert = opaque_converter("variant")
    assert convert is not None
    assert convert(value) == (None if value is None else wrapped(value))
    assert json.loads(json.dumps(convert(value))) == convert(value)


@pytest.mark.parametrize(
    "value",
    [
        '{"a":1}',
        {"a": 1},
        {"metadata": "AQAA"},
        {"metadata": "AQAA", "value": "AA==", "unexpected": "secret-sentinel"},
        {"metadata": "not base64 secret-sentinel", "value": "AA=="},
        {"metadata": "AQAA", "value": "Я"},
        {"metadata": "AQAA", "value": 1},
    ],
)
def test_invalid_variant_representation_fails_without_exposing_raw_value(value: Any) -> None:
    convert = opaque_converter("variant")
    assert convert is not None
    with pytest.raises(ResultEncodingError, match="variant.*parquet-variant") as caught:
        convert(value)
    assert "secret-sentinel" not in str(caught.value)


@pytest.mark.parametrize("enabled", [False, True])
def test_official_raw_driver_negotiates_variant_binary_without_json_coercion(enabled: bool) -> None:
    def respond(request: WireRequest) -> WireResponse:
        capabilities = set(request.headers[_CAPABILITIES].split(","))
        assert capabilities == _STOCK | {"PARAMETRIC_INTERVAL"} | (
            {"VARIANT_BINARY"} if enabled else set()
        )
        binary = "VARIANT_BINARY" in capabilities
        return WireResponse(
            coordinator.page(
                columns=[column("value", "variant" if binary else "json")],
                data=[[_VARIANT if binary else '{"a":1,"b":[true,null]}']],
            )
        )

    with WireCoordinator(respond) as coordinator:
        session = ResultSession(coordinator.url, variant_binary=enabled)
        connection = trino.dbapi.connect(
            host="127.0.0.1",
            port=coordinator.port,
            user="wire-tester",
            http_scheme="http",
            max_attempts=1,
            request_timeout=2,
            legacy_primitive_types=True,
            encoding=None,
            http_session=session,
        )
        try:
            cursor = connection.cursor().execute("SELECT variant_fixture")
            assert cursor.description[0].type_code == ("variant" if enabled else "json")
            assert cursor.fetchall() == [[_VARIANT if enabled else '{"a":1,"b":[true,null]}']]
            cursor.close()
        finally:
            connection.close()
            session.close()
    assert len(coordinator.requests) == 1


def test_mcp_keeps_variant_binary_nested_nulls_and_known_siblings() -> None:
    def respond(request: WireRequest) -> WireResponse:
        assert "VARIANT_BINARY" in request.headers[_CAPABILITIES].split(",")
        assert "VARIANT" not in request.headers[_CAPABILITIES].split(",")
        return WireResponse(
            coordinator.page(
                columns=[column("value", "array(row(variant, variant, varbinary, timestamp(12)))")],
                data=[
                    [
                        [
                            [_VARIANT, None, "AP8=", "2024-01-02 03:04:05.123456789012"],
                            [_VARIANT_NULL, None, "", None],
                        ]
                    ]
                ],
            )
        )

    async def run() -> None:
        async with mcp_client(coordinator) as client:
            result = await client.call_tool("query", {"sql": "SELECT variant_fixture"})
            assert not result.is_error
            assert result.structured_content is not None
            assert result.structured_content["rows"] == [
                [
                    [
                        [
                            wrapped(_VARIANT),
                            None,
                            {"base64": "AP8="},
                            "2024-01-02T03:04:05.123456789012",
                        ],
                        [wrapped(_VARIANT_NULL), None, {"base64": ""}, None],
                    ]
                ]
            ]

    with WireCoordinator(respond) as coordinator:
        asyncio.run(run())
    assert len(coordinator.requests) == 1


def test_variant_capability_is_removed_on_cross_origin_redirect() -> None:
    with WireCoordinator(lambda request: WireResponse({})) as external:

        def respond(request: WireRequest) -> WireResponse:
            return WireResponse(status=307, headers={"Location": external.url + "/segment"})

        with (
            WireCoordinator(respond) as coordinator,
            ResultSession(coordinator.url, variant_binary=True) as session,
        ):
            session.headers["X-Trino-Client-Capabilities"] = "NUMBER"
            session.get(coordinator.url + "/v1/statement/query/1", timeout=2).raise_for_status()
    assert (
        coordinator.requests[0].headers[_CAPABILITIES]
        == "NUMBER,PARAMETRIC_INTERVAL,VARIANT_BINARY"
    )
    assert external.requests[0].headers[_CAPABILITIES] == "NUMBER"


def test_response_validation_only_runs_for_successful_owned_statement_responses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    validate = Mock(return_value=None)
    monkeypatch.setattr("just_another_mcp_trino.protocol.checked_result_payload", validate)

    def respond(request: WireRequest) -> WireResponse:
        return WireResponse({}, status=503 if request.path.endswith("/error") else 200)

    with (
        WireCoordinator(respond) as coordinator,
        WireCoordinator(respond) as external,
        ResultSession(coordinator.url, variant_binary=True) as session,
    ):
        session.get(coordinator.url + "/v1/statement/query/1", timeout=2)
        session.get(coordinator.url + "/v1/statement/query/error", timeout=2)
        session.get(coordinator.url + "/v1/info", timeout=2)
        session.get(external.url + "/v1/statement/query/1", timeout=2)
    validate.assert_called_once()

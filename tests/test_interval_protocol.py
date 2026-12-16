"""Trino 484 interval negotiation through the public HTTP-session extension.

The precise/legacy fixture follows the pinned coordinator protocol tests:
https://github.com/trinodb/trino/blob/484/core/trino-main/src/test/java/io/trino/server/protocol/TestJsonEncodingUtils.java
https://github.com/trinodb/trino/blob/484/core/trino-main/src/test/java/io/trino/server/protocol/TestProtocolUtil.java
"""

from __future__ import annotations

from typing import Any

import pytest
import trino.dbapi
from requests import Request, Response, Session
from support.wire import WireCoordinator, WireRequest, WireResponse, column, query_error
from trino.exceptions import TrinoConnectionError, TrinoUserError

from just_another_mcp_trino.protocol import ResultSession

_CAPABILITIES = "x-trino-client-capabilities"
_DRIVER_CAPABILITIES = {"NUMBER", "PARAMETRIC_DATETIME", "SESSION_AUTHORIZATION"}
_EXACT = "0 00:00:01.234567890123"
_LEGACY = "0 00:00:01.235"


def connect(coordinator: WireCoordinator, *, exact: bool = True) -> Any:
    return trino.dbapi.connect(
        host="127.0.0.1",
        port=coordinator.port,
        user="wire-tester",
        http_scheme="http",
        max_attempts=1,
        request_timeout=2,
        legacy_primitive_types=True,
        encoding=None,
        **({"http_session": ResultSession(coordinator.url)} if exact else {}),
    )


def signature(raw_type: str, *parameters: int) -> dict[str, Any]:
    return {
        "rawType": raw_type,
        "arguments": [{"kind": "LONG", "value": value} for value in parameters],
    }


def nested_signature(raw_type: str, *children: dict[str, Any]) -> dict[str, Any]:
    return {
        "rawType": raw_type,
        "arguments": [{"kind": "TYPE", "value": value} for value in children],
    }


def interval_columns(exact: bool) -> list[dict[str, Any]]:
    interval_type = "interval day(9) to second(12)" if exact else "interval day to second"
    interval_signature = signature("interval day to second", *(2, 5, 9, 12) if exact else ())
    row_signature = {
        "rawType": "row",
        "arguments": [
            {
                "kind": "NAMED_TYPE",
                "value": {
                    "fieldName": {"name": "value", "delimited": False},
                    "typeSignature": interval_signature,
                },
            }
        ],
    }
    return [
        column("positive", interval_type, interval_signature),
        column("negative", interval_type, interval_signature),
        column("nullable", interval_type, interval_signature),
        column(
            "array_value", f"array({interval_type})", nested_signature("array", interval_signature)
        ),
        column("row_value", f"row(value {interval_type})", row_signature),
        column(
            "map_value",
            f"map(varchar, {interval_type})",
            nested_signature("map", signature("varchar", 10), interval_signature),
        ),
        column(
            "map_key",
            f"map({interval_type}, varchar)",
            nested_signature("map", interval_signature, signature("varchar", 10)),
        ),
    ]


@pytest.mark.parametrize("exact", [False, True])
def test_negotiation_preserves_interval12_metadata_and_recursive_raw_values(exact: bool) -> None:
    def respond(request: WireRequest) -> WireResponse:
        negotiated = "PARAMETRIC_INTERVAL" in request.headers[_CAPABILITIES].split(",")
        value = _EXACT if negotiated else _LEGACY
        return WireResponse(
            coordinator.page(
                columns=interval_columns(negotiated),
                data=[
                    [
                        value,
                        "-" + value,
                        None,
                        [value, None],
                        [value],
                        {"value": value},
                        {value: "value"},
                    ]
                ],
            )
        )

    with WireCoordinator(respond) as coordinator:
        connection = connect(coordinator, exact=exact)
        try:
            cursor = connection.cursor().execute("SELECT interval_fixture")
            value = _EXACT if exact else _LEGACY
            assert cursor.fetchall() == [
                [
                    value,
                    "-" + value,
                    None,
                    [value, None],
                    [value],
                    {"value": value},
                    {value: "value"},
                ]
            ]
            assert cursor.description[0].type_code == (
                "interval day(9) to second(12)" if exact else "interval day to second"
            )
            cursor.close()
        finally:
            connection.close()
    capabilities = set(coordinator.requests[0].headers[_CAPABILITIES].split(","))
    assert capabilities == _DRIVER_CAPABILITIES | ({"PARAMETRIC_INTERVAL"} if exact else set())
    assert len(coordinator.requests) == 1


def test_interval_capability_is_retained_on_result_pages_and_driver_headers_are_unchanged() -> None:
    def respond(request: WireRequest) -> WireResponse:
        assert set(request.headers[_CAPABILITIES].split(",")) == _DRIVER_CAPABILITIES | {
            "PARAMETRIC_INTERVAL"
        }
        assert "x-trino-path" not in request.headers
        if request.method == "POST":
            return WireResponse(
                coordinator.page(
                    columns=[interval_columns(True)[0]],
                    data=[[_EXACT]],
                    next_path="/v1/statement/interval-query/1",
                ),
                headers={"X-Trino-Set-Catalog": "next_catalog", "X-Trino-Set-Path": "ignored.path"},
            )
        assert request.headers["x-trino-catalog"] == "next_catalog"
        return WireResponse(coordinator.page(data=[["-" + _EXACT]]))

    with WireCoordinator(respond) as coordinator:
        connection = connect(coordinator)
        try:
            cursor = connection.cursor().execute("SELECT interval_fixture")
            assert cursor.fetchall() == [[_EXACT], ["-" + _EXACT]]
            cursor.close()
        finally:
            connection.close()
    assert [request.method for request in coordinator.requests] == ["POST", "GET"]


@pytest.mark.parametrize("late_error", [False, True])
def test_query_error_keeps_identity_and_does_not_resubmit_sql(late_error: bool) -> None:
    def respond(request: WireRequest) -> WireResponse:
        if late_error and request.method == "POST":
            return WireResponse(
                coordinator.page("interval-error", next_path="/v1/statement/interval-error/1")
            )
        return WireResponse(
            coordinator.page(
                "interval-error",
                error=query_error("INVALID_FUNCTION_ARGUMENT", "Fixture interval error"),
            )
        )

    with WireCoordinator(respond) as coordinator:
        connection = connect(coordinator)
        try:
            with pytest.raises(TrinoUserError) as caught:
                connection.cursor().execute("SELECT invalid_interval").fetchall()
            assert caught.value.error_name == "INVALID_FUNCTION_ARGUMENT"
            assert caught.value.query_id == "interval-error"
        finally:
            connection.close()
    assert [request.method for request in coordinator.requests] == (
        ["POST", "GET"] if late_error else ["POST"]
    )


def test_lost_response_does_not_add_automatic_retries() -> None:
    with WireCoordinator(lambda request: WireResponse(disconnect=True)) as coordinator:
        connection = connect(coordinator)
        try:
            with pytest.raises(TrinoConnectionError):
                connection.cursor().execute("SELECT interval_fixture")
        finally:
            connection.close()
    assert len(coordinator.requests) == 1


@pytest.mark.parametrize("path", ["/", "/v1/info", "/v1/statement-extra", "/objects/result"])
def test_only_statement_endpoints_advertise_interval_capability(path: str) -> None:
    with (
        WireCoordinator(lambda request: WireResponse({})) as coordinator,
        ResultSession(coordinator.url) as session,
    ):
        session.get(coordinator.url + path, timeout=2).raise_for_status()
    assert _CAPABILITIES not in coordinator.requests[0].headers


def test_other_origin_does_not_receive_automatically_added_capability() -> None:
    with (
        WireCoordinator(lambda request: WireResponse({})) as coordinator,
        WireCoordinator(lambda request: WireResponse({})) as external,
        ResultSession(coordinator.url) as session,
    ):
        session.get(external.url + "/v1/statement/external/1", timeout=2).raise_for_status()
    assert coordinator.requests == []
    assert _CAPABILITIES not in external.requests[0].headers


@pytest.mark.parametrize("external_origin", [False, True])
def test_redirect_outside_owned_statement_endpoint_strips_only_its_capability(
    external_origin: bool,
) -> None:
    with WireCoordinator(lambda request: WireResponse({})) as external:

        def respond(request: WireRequest) -> WireResponse:
            if request.path == "/v1/statement/redirect/1":
                destination = external.url if external_origin else coordinator.url
                return WireResponse(
                    status=307, headers={"Location": destination + "/objects/result"}
                )
            return WireResponse({})

        with WireCoordinator(respond) as coordinator, ResultSession(coordinator.url) as session:
            session.headers["X-Trino-Client-Capabilities"] = "NUMBER,PARAMETRIC_DATETIME"
            session.get(coordinator.url + "/v1/statement/redirect/1", timeout=2).raise_for_status()
    initial = coordinator.requests[0].headers[_CAPABILITIES].split(",")
    redirected = (external.requests if external_origin else coordinator.requests[1:])[0]
    assert initial == ["NUMBER", "PARAMETRIC_DATETIME", "PARAMETRIC_INTERVAL"]
    assert redirected.headers[_CAPABILITIES] == "NUMBER,PARAMETRIC_DATETIME"


def test_existing_capabilities_are_preserved_and_interval_flag_is_not_duplicated() -> None:
    with (
        WireCoordinator(lambda request: WireResponse({})) as coordinator,
        ResultSession(coordinator.url) as session,
    ):
        session.headers["X-Trino-Client-Capabilities"] = "NUMBER, PARAMETRIC_INTERVAL"
        session.get(coordinator.url + "/v1/statement", timeout=2).raise_for_status()
    assert coordinator.requests[0].headers[_CAPABILITIES] == "NUMBER,PARAMETRIC_INTERVAL"


@pytest.mark.parametrize(
    "url",
    [
        "relative",
        "ftp://example.invalid",
        "https://example.invalid/v1/statement",
        "https://example.invalid?x=1",
    ],
)
def test_invalid_coordinator_origin_is_rejected_without_network(url: str) -> None:
    with pytest.raises(ValueError, match="absolute HTTP or HTTPS origin"):
        ResultSession(url)


@pytest.mark.parametrize("configured_zone", ["en0", "25en0"])
def test_scoped_ipv6_zone_matches_the_requests_encoded_origin(
    monkeypatch: pytest.MonkeyPatch, configured_zone: str
) -> None:
    def sent(request: Any, **kwargs: Any) -> Response:
        response = Response()
        response.status_code = 200
        response.request = request
        return response

    monkeypatch.setattr(Session, "send", lambda self, request, **kwargs: sent(request, **kwargs))
    with ResultSession(f"https://[fe80::1%{configured_zone}]:443") as session:
        own = Request("GET", "https://[fe80::1%en0]:443/v1/statement/query/1").prepare()
        other = Request("GET", "https://[fe80::1%en1]:443/v1/statement/query/1").prepare()
        assert own.url == "https://[fe80::1%25en0]:443/v1/statement/query/1"
        session.send(own)
        session.send(other)
        assert own.headers["X-Trino-Client-Capabilities"] == "PARAMETRIC_INTERVAL"
        assert "X-Trino-Client-Capabilities" not in other.headers

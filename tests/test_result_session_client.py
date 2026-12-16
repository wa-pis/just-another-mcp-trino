"""Production connection setup retains TLS and releases the public HTTP resource."""

from pathlib import Path
from unittest.mock import Mock

import pytest
from requests.exceptions import ConnectionError

from just_another_mcp_trino.client import ExecutionError, TrinoClient
from just_another_mcp_trino.config import Settings
from just_another_mcp_trino.protocol import ResultSession


def client_settings(ca_bundle: Path | None = None) -> Settings:
    return Settings(host="localhost", user="tester", password=None, ca_bundle=ca_bundle)


def empty_connection() -> Mock:
    cursor = Mock(description=[], stats={}, query_id="fixture-query")
    cursor.fetchone.return_value = None
    connection = Mock()
    connection.cursor.return_value = cursor
    return connection


@pytest.mark.parametrize("private_ca", [False, True])
def test_each_connection_has_its_own_result_session_with_verified_tls(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, private_ca: bool
) -> None:
    ca_bundle = tmp_path / "ca.pem" if private_ca else None
    if ca_bundle is not None:
        ca_bundle.write_text("synthetic CA file used only by the mocked connection")
    factory = Mock(return_value=empty_connection())
    monkeypatch.setattr("just_another_mcp_trino.client.trino.dbapi.connect", factory)
    client = TrinoClient(client_settings(ca_bundle))
    client.execute("SELECT 1")
    client.execute("SELECT 2")
    first, second = [call.kwargs["http_session"] for call in factory.call_args_list]
    assert isinstance(first, ResultSession)
    assert first is not second
    assert first.verify == second.verify == (str(ca_bundle) if private_ca else True)
    assert factory.call_args.kwargs["legacy_primitive_types"] is True
    assert factory.call_args.kwargs["encoding"] is None
    assert factory.call_args.kwargs["max_attempts"] == 1


@pytest.mark.parametrize("connection_created", [False, True])
def test_http_session_is_released_when_connection_creation_or_close_fails(
    monkeypatch: pytest.MonkeyPatch, connection_created: bool
) -> None:
    http_session = ResultSession("https://localhost:443")
    close = Mock(wraps=http_session.close)
    monkeypatch.setattr(http_session, "close", close)
    monkeypatch.setattr(
        "just_another_mcp_trino.client.ResultSession", Mock(return_value=http_session)
    )
    connection = empty_connection()
    connection.close.side_effect = RuntimeError("synthetic driver close failure")
    factory = Mock(return_value=connection)
    if not connection_created:
        factory.side_effect = ConnectionError("synthetic connection failure")
    monkeypatch.setattr("just_another_mcp_trino.client.trino.dbapi.connect", factory)
    client = TrinoClient(client_settings())
    if connection_created:
        assert client.execute("SELECT 1").rows == []
    else:
        with pytest.raises(ExecutionError, match="Cannot connect"):
            client.execute("SELECT 1")
    close.assert_called_once()
    assert factory.call_count == 1

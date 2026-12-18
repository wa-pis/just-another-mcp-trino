"""Fixture safety boundaries must hold before invoking Docker or any SQL."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from scripts import local_trino


def state_for(runtime: Path) -> dict[str, Any]:
    identity = "0123456789abcdef"
    return {
        "version": 1,
        "runtime": str(runtime),
        "identity": identity,
        "container": f"mcp-trino-compat-{identity}",
        "namespace": f"mcp_compat_{identity}",
        "host": "127.0.0.1",
        "port": 18444,
        "docker_host": "unix:///var/run/docker.sock",
        "ca_bundle": str(runtime / "etc" / "tls" / "ca.pem"),
        "image": local_trino.IMAGE,
        "user": "mcp_fixture",
        "password": "synthetic-test-secret",
    }


@pytest.mark.parametrize(
    "host", ["tcp://127.0.0.1:2375", "ssh://production", "unix://remote/socket", "/socket"]
)
def test_remote_docker_hosts_rejected_before_launch(tmp_path: Path, host: str) -> None:
    runtime = tmp_path / "fixture"
    with pytest.raises(local_trino.FixtureError, match="local unix"):
        local_trino.up(runtime, host, 0, 1)
    assert not runtime.exists()


@pytest.mark.parametrize(
    ("key", "value"),
    [("host", "external.example"), ("namespace", "user_schema"), ("container", "unrelated")],
)
def test_edited_state_cannot_redirect_fixture(tmp_path: Path, key: str, value: str) -> None:
    state = state_for(tmp_path)
    state[key] = value
    with pytest.raises(local_trino.FixtureError, match="Invalid fixture state"):
        local_trino.validate_state(state, tmp_path)


def test_down_refuses_unrelated_container(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    state = state_for(tmp_path)
    (tmp_path / "state.json").write_text(json.dumps(state))
    calls: list[tuple[str, ...]] = []

    def fake_docker(_state: dict[str, Any], *arguments: str) -> str:
        calls.append(arguments)
        if arguments[0] == "container":
            return "container-id"
        return json.dumps([{"Config": {"Labels": {local_trino.LABEL: "someone-else"}}}])

    monkeypatch.setattr(local_trino, "docker", fake_docker)
    with pytest.raises(local_trino.FixtureError, match="label does not match"):
        local_trino.down(tmp_path)
    assert (tmp_path / "state.json").exists()
    assert not any(arguments[0] == "rm" for arguments in calls)


def test_nonloopback_publication_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    state = state_for(tmp_path)
    details = {
        "Config": {"Labels": {local_trino.LABEL: state["identity"]}},
        "HostConfig": {"PortBindings": {"8443/tcp": [{"HostIp": "0.0.0.0", "HostPort": "18444"}]}},
    }
    monkeypatch.setattr(local_trino, "docker", lambda *_: json.dumps([details]))
    with pytest.raises(local_trino.FixtureError, match="loopback port only"):
        local_trino.inspect_owned(state)

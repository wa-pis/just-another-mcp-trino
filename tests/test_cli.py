"""CLI errors never pollute stdio; verify real subprocess MCP negotiation."""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest
from mcp import Client, StdioServerParameters

from just_another_mcp_trino import __version__
from just_another_mcp_trino.cli import main


@pytest.fixture(autouse=True)
def clear_trino_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in os.environ:
        if key.startswith("TRINO_"):
            monkeypatch.delenv(key)


@pytest.mark.parametrize("argument", ["--help", "--version"])
def test_help_and_version_work_without_connection_settings(
    argument: str, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as exit_info:
        main([argument])

    assert exit_info.value.code == 0
    output = capsys.readouterr()
    assert output.err == ""
    assert "--env-file" in output.out if argument == "--help" else __version__ in output.out


def test_missing_explicit_env_file_is_a_clear_stderr_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as exit_info:
        main(["--env-file", str(tmp_path / "missing.env")])

    assert exit_info.value.code == 2
    output = capsys.readouterr()
    assert output.out == ""
    assert "--env-file must point to an existing file" in output.err


def test_invalid_config_does_not_expose_secrets_or_write_stdout(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    secret = "unique-cli-test-password"
    monkeypatch.setenv("TRINO_HOST", f"https://alice:{secret}@trino.example.com")
    monkeypatch.setenv("TRINO_USER", "alice")
    monkeypatch.setenv("TRINO_PASSWORD", secret)

    with pytest.raises(SystemExit) as exit_info:
        main([])

    assert exit_info.value.code == 2
    output = capsys.readouterr()
    assert output.out == ""
    assert "host" in output.err
    assert secret not in output.err


def test_explicit_dotenv_file_is_loaded_before_starting_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_file = tmp_path / "trino.env"
    env_file.write_text("TRINO_HOST=trino.internal\nTRINO_USER=analyst\n", encoding="utf-8")
    server = Mock()
    create = Mock(return_value=server)
    monkeypatch.setattr("just_another_mcp_trino.cli.create_server", create)

    assert main(["--env-file", str(env_file)]) == 0
    settings = create.call_args.args[0]
    assert settings.host == "trino.internal"
    assert settings.user == "analyst"
    server.run.assert_called_once_with(transport="stdio")


@pytest.mark.parametrize("mode", ["auto", "legacy"])
def test_subprocess_stdio_negotiation_and_tool_discovery(mode: str) -> None:
    async def run() -> None:
        parameters = StdioServerParameters(
            command=sys.executable,
            args=["-m", "just_another_mcp_trino"],
            env={**os.environ, "TRINO_HOST": "unused.example.com", "TRINO_USER": "analyst"},
        )
        async with Client(parameters, mode=mode, read_timeout_seconds=10) as client:
            listing = await client.list_tools()
            assert {tool.name for tool in listing.tools} == {
                "list_catalogs",
                "list_schemas",
                "list_tables",
                "describe_table",
                "query",
                "explain",
                "execute",
                "get_capabilities",
                "open_session",
                "close_session",
            }

    asyncio.run(run())


@pytest.mark.parametrize("mode", ["read-only", "full"])
def test_validated_access_mode_reaches_server_startup(
    mode: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TRINO_HOST", "unused.example.com")
    monkeypatch.setenv("TRINO_USER", "analyst")
    monkeypatch.setenv("TRINO_ACCESS_MODE", mode)
    server = Mock()
    create = Mock(return_value=server)
    monkeypatch.setattr("just_another_mcp_trino.cli.create_server", create)
    assert main([]) == 0
    assert create.call_args.args[0].access_mode == mode
    server.run.assert_called_once_with(transport="stdio")


def test_invalid_access_mode_fails_startup_without_connection_or_secret_leak(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    secret = "unique-invalid-mode-secret"
    monkeypatch.setenv("TRINO_HOST", "unused.example.com")
    monkeypatch.setenv("TRINO_USER", "analyst")
    monkeypatch.setenv("TRINO_PASSWORD", secret)
    monkeypatch.setenv("TRINO_ACCESS_MODE", secret)
    create = Mock()
    connect = Mock()
    monkeypatch.setattr("just_another_mcp_trino.cli.create_server", create)
    monkeypatch.setattr("just_another_mcp_trino.client.trino.dbapi.connect", connect)
    with pytest.raises(SystemExit) as exit_info:
        main([])
    assert exit_info.value.code == 2
    create.assert_not_called()
    connect.assert_not_called()
    output = capsys.readouterr()
    assert output.out == ""
    assert "access_mode" in output.err
    assert "read-only" in output.err and "full" in output.err
    assert secret not in output.err

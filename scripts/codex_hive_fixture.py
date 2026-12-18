"""Configure Codex and deliver controlled stdio EOF on the disposable Hive fixture."""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import selectors
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from local_trino import FixtureError, inspect_owned, write_private
from trino_mcp_ambiguous_write_smoke import own_state
from trino_mcp_session_state_smoke import CheckFailed

_READY = "codex-eof.ready"
_TRIGGER = "codex-eof.trigger"
_RECEIPT = "codex-eof.json"
_IDLE_TTL = 300
_EXIT_TIMEOUT = 15


def fixture_env(state: dict[str, Any]) -> dict[str, str]:
    return {
        "TRINO_HOST": state["host"],
        "TRINO_PORT": str(state["port"]),
        "TRINO_USER": state["user"],
        "TRINO_PASSWORD": state["password"],
        "TRINO_HTTP_SCHEME": "https",
        "TRINO_AUTH_MODE": "basic",
        "TRINO_CA_BUNDLE": state["ca_bundle"],
        "TRINO_ACCESS_MODE": "full",
    }


def create_env(runtime: Path, state: dict[str, Any]) -> None:
    if not inspect_owned(state)["State"]["Running"]:
        raise FixtureError("Start the Hive fixture before creating trino-full.env")
    values = fixture_env(state)
    if any("${" in value for value in values.values()):
        raise FixtureError("Fixture settings cannot contain dotenv variable substitutions")
    path = runtime / "trino-full.env"
    contents = "".join(
        f"{key}={json.dumps(value, ensure_ascii=False)}\n" for key, value in values.items()
    )
    try:
        write_private(path, contents)
    except FileExistsError as error:
        raise FixtureError("trino-full.env already exists; it was not overwritten") from error
    print(path)


def stop_child(child: subprocess.Popen[bytes]) -> None:
    if child.poll() is not None:
        return
    child.terminate()
    try:
        child.wait(timeout=3)
    except subprocess.TimeoutExpired:
        child.kill()
        child.wait()


def forward_input(child: subprocess.Popen[bytes], trigger: Path) -> tuple[bool, int]:
    """Close the child pipe on the marker or upstream EOF. Only the marker is a probe."""
    assert child.stdin is not None
    pending = b""
    close_calls = 0
    with selectors.DefaultSelector() as selector:
        selector.register(sys.stdin.fileno(), selectors.EVENT_READ)
        while child.poll() is None:
            if trigger.is_file():
                child.stdin.close()
                return True, close_calls
            if not selector.select(0.05):
                continue
            chunk = os.read(sys.stdin.fileno(), 65536)
            if not chunk:
                break
            pending += chunk
            while b"\n" in pending:
                line, pending = pending.split(b"\n", 1)
                with contextlib.suppress(ValueError):
                    message = json.loads(line)
                    if isinstance(message, dict) and message.get("method") == "tools/call":
                        params = message.get("params")
                        if isinstance(params, dict) and params.get("name") == "close_session":
                            close_calls += 1
            child.stdin.write(chunk)
            child.stdin.flush()
    child.stdin.close()
    return False, close_calls


def run_relay(runtime: Path, state: dict[str, Any], server: Path) -> None:
    if not server.is_absolute() or not server.is_file() or not os.access(server, os.X_OK):
        raise FixtureError("--server must be the absolute path to the MCP executable")
    trigger, receipt = runtime / _TRIGGER, runtime / _RECEIPT
    if trigger.exists() or receipt.exists():
        raise FixtureError("EOF probe already requested; use a fresh Hive fixture to repeat it")
    ready = runtime / _READY
    write_private(ready, "")
    try:
        source = f"codex-hive-eof-{state['identity']}"
        env = {
            key: value
            for key, value in os.environ.items()
            if not key.upper().startswith("TRINO_")
            and key not in {"PYTHONPATH", "PYTHONHOME"}
            and not key.lower().endswith("_proxy")
        }
        env.update(fixture_env(state))
        env.update(
            TRINO_SOURCE=source,
            TRINO_SESSION_IDLE_TTL_SECONDS=str(_IDLE_TTL),
            NO_PROXY="127.0.0.1,localhost",
        )
        # The child writes MCP stdout directly to Codex. The relay never logs messages.
        child = subprocess.Popen([str(server)], cwd=runtime, env=env, stdin=subprocess.PIPE)
        try:
            controlled, close_calls = forward_input(child, trigger)
            code = child.wait(timeout=_EXIT_TIMEOUT)
            if controlled:
                result = {
                    "stdin_eof": True,
                    "mcp_exit_code": code,
                    "close_session_calls": close_calls,
                    "trino_source": source,
                }
                temporary = receipt.with_suffix(".tmp")
                write_private(temporary, json.dumps(result) + "\n")
                temporary.replace(receipt)
            if code != 0:
                raise FixtureError(f"MCP process exited with status {code}")
        finally:
            if child.stdin is not None and not child.stdin.closed:
                with contextlib.suppress(BrokenPipeError):
                    child.stdin.close()
            stop_child(child)
    finally:
        ready.unlink()


def request_eof(runtime: Path) -> None:
    ready, receipt = runtime / _READY, runtime / _RECEIPT
    if not ready.is_file():
        raise FixtureError("The dedicated EOF server is not running")
    write_private(runtime / _TRIGGER, "")
    deadline = time.monotonic() + _EXIT_TIMEOUT + 2
    while time.monotonic() < deadline:
        if receipt.is_file():
            result = json.loads(receipt.read_text())
            print(json.dumps(result))
            if result["mcp_exit_code"] != 0 or result["close_session_calls"] != 0:
                raise FixtureError("MCP exit was not a clean EOF probe")
            return
        time.sleep(0.05)
    raise FixtureError("No controlled EOF receipt; no rollback conclusion can be drawn")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime-dir", required=True, type=Path)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("env", help="Write trino-full.env to the owned fixture runtime")
    relay = commands.add_parser("relay", help="Run the fixture's dedicated MCP stdio relay")
    relay.add_argument("--server", required=True, type=Path)
    commands.add_parser("eof", help="Close the relayed MCP process's stdin and show its receipt")
    args = parser.parse_args()
    runtime = args.runtime_dir.resolve()
    try:
        state = own_state(runtime)
        if args.command == "env":
            create_env(runtime, state)
        elif args.command == "relay":
            run_relay(runtime, state, args.server)
        else:
            request_eof(runtime)
    except FixtureError as error:
        print(f"Codex Hive fixture: {error}", file=sys.stderr)
        return 1
    except (CheckFailed, OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"Codex Hive fixture: {type(error).__name__}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

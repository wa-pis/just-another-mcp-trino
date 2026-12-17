"""Verify wire cancellation and stdin EOF against an owned local Trino 484.

Use `up --docker-host unix:///path/to/local.sock`, `verify`, then `down`.
The pinned Trino image must already exist in that local Docker engine.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import secrets
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, closing
from importlib.metadata import version
from pathlib import Path
from time import monotonic
from typing import Any

from local_trino import check, connection, down, read_state, up, write_private
from trino_mcp_session_state_smoke import CheckFailed, failure_label

_ROOT = Path(__file__).resolve().parents[1]
_RUNTIME = _ROOT / ".local/statement-cancellation-62-probe"
_OUTPUT = _ROOT / "docs/evidence/statement-cancellation-trino-484.json"
_OWNER = "cancellation-fixture.owner"
_SOURCE = "mcp-live-cancellation"
_QUERY_TIMEOUT = 12
_REQUEST_TIMEOUT = 8
_WAIT_ACTIVE = 4.0
_WAIT_TERMINAL = 4.0
_WAIT_EXIT = 4.0


def require(label: str, ok: bool) -> None:
    if not ok:
        raise CheckFailed(label)


def own_state(runtime: Path) -> dict[str, Any]:
    state = read_state(runtime)
    marker = runtime / _OWNER
    require("cancellation_fixture_ownership", marker.is_file() and not marker.is_symlink())
    require("cancellation_fixture_identity", marker.read_text() == state["identity"] + "\n")
    return state


def audit(state: dict[str, Any], sql: str) -> list[list[Any]]:
    # Match only this exact owned test submission. The observer has a different
    # source and does not issue cancel or execute the target SQL itself.
    with closing(connection(state)) as conn, closing(conn.cursor()) as cursor:
        cursor.execute(
            "SELECT query_id, state, error_code FROM system.runtime.queries "
            "WHERE source = ? AND query = ?",
            [_SOURCE, sql],
        )
        return cursor.fetchall()


class WirePeer:
    """Minimal stdio JSON-RPC driver with known IDs and no implicit cancellation."""

    def __init__(self, process: asyncio.subprocess.Process) -> None:
        self.process = process
        self.next_id = 1
        self.responses: dict[int, dict[str, Any]] = {}

    async def send(self, message: dict[str, Any]) -> None:
        stream = self.process.stdin
        if stream is None or stream.is_closing():
            raise CheckFailed("stdio_input_unavailable")
        stream.write(json.dumps({"jsonrpc": "2.0", **message}).encode() + b"\n")
        await asyncio.wait_for(stream.drain(), 2)

    async def submit(self, method: str, params: dict[str, Any]) -> int:
        request_id = self.next_id
        self.next_id += 1
        await self.send({"id": request_id, "method": method, "params": params})
        return request_id

    async def notify(self, method: str, params: dict[str, Any]) -> None:
        await self.send({"method": method, "params": params})

    async def wait_response(self, request_id: int) -> dict[str, Any]:
        stream = self.process.stdout
        if stream is None:
            raise CheckFailed("stdio_output_unavailable")
        deadline = monotonic() + 4
        while request_id not in self.responses:
            line = await asyncio.wait_for(stream.readline(), max(0, deadline - monotonic()))
            require("stdio_response_before_eof", bool(line))
            response = json.loads(line)
            if isinstance(response.get("id"), int):
                self.responses[response["id"]] = response
        return self.responses.pop(request_id)

    async def request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        return await self.wait_response(await self.submit(method, params))

    async def tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        response = await self.request("tools/call", {"name": name, "arguments": arguments})
        result = response.get("result") or {}
        require(f"tool_{name}_success", "error" not in response and not result.get("isError"))
        value = result.get("structuredContent")
        if not isinstance(value, dict):
            raise CheckFailed(f"tool_{name}_structured_content")
        return value

    def close_input(self) -> None:
        stream = self.process.stdin
        if stream is None or stream.is_closing():
            raise CheckFailed("stdio_input_already_closed")
        stream.close()  # Signal EOF without calling a cancellation helper or killing the process.

    async def wait_exit(self) -> int:
        return await asyncio.wait_for(self.process.wait(), _WAIT_EXIT)


@asynccontextmanager
async def peer(state: dict[str, Any]) -> AsyncIterator[WirePeer]:
    environment = {
        "TRINO_HOST": "127.0.0.1",
        "TRINO_PORT": str(state["port"]),
        "TRINO_USER": state["user"],
        "TRINO_PASSWORD": state["password"],
        "TRINO_HTTP_SCHEME": "https",
        "TRINO_CA_BUNDLE": state["ca_bundle"],
        "TRINO_ACCESS_MODE": "full",
        "TRINO_SOURCE": _SOURCE,
        "TRINO_REQUEST_TIMEOUT_SECONDS": str(_REQUEST_TIMEOUT),
        "TRINO_QUERY_TIMEOUT_SECONDS": str(_QUERY_TIMEOUT),
        "TRINO_SESSION_PROPERTIES": json.dumps({"task_concurrency": "1"}),
        "TRINO_MAX_ROWS": "5",
        "NO_PROXY": "127.0.0.1,localhost",
    }
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "just_another_mcp_trino",
        cwd=state["runtime"],
        env=environment,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    client = WirePeer(process)
    try:
        init = await client.request(
            "initialize",
            {
                "protocolVersion": "2025-11-25",
                "capabilities": {},
                "clientInfo": {"name": "cancellation-smoke", "version": "1"},
            },
        )
        require("stdio_initialized", "protocolVersion" in (init.get("result") or {}))
        await client.notify("notifications/initialized", {})
        yield client
    finally:
        if process.stdin is not None and not process.stdin.is_closing():
            process.stdin.close()
        try:
            await client.wait_exit()
        except TimeoutError:
            # A failed run cleans up its own child, but force-kill never counts
            # as an observed EOF exit or a passing query cancellation.
            if process.returncode is None:
                process.kill()
            await process.wait()


async def open_session(client: WirePeer) -> str:
    handle = (await client.tool("open_session", {})).get("session_id")
    if not isinstance(handle, str) or not handle:
        raise CheckFailed("open_session_handle")
    return handle


async def positive(client: WirePeer, handle: str, value: int) -> None:
    result = await client.tool("execute", {"sql": f"SELECT {value}", "session_id": handle})
    require("independent_managed_control", result.get("rows") == [[value]])


async def wait_running(state: dict[str, Any], sql: str) -> str:
    deadline = monotonic() + _WAIT_ACTIVE
    while monotonic() < deadline:
        rows = await asyncio.to_thread(audit, state, sql)
        require("single_initial_submission", len(rows) <= 1)
        if rows and rows[0][1] == "RUNNING":
            return rows[0][0]
        if rows and rows[0][1] in {"FINISHED", "FAILED"}:
            raise CheckFailed("target_terminated_before_cancellation")
        await asyncio.sleep(0.06)
    raise CheckFailed("target_did_not_reach_running")


async def wait_canceled(state: dict[str, Any], sql: str, query_id: str) -> float:
    start = monotonic()
    while monotonic() - start < _WAIT_TERMINAL:
        rows = await asyncio.to_thread(audit, state, sql)
        require("single_same_query_submission", len(rows) == 1 and rows[0][0] == query_id)
        if rows[0][1] in {"FINISHED", "FAILED"}:
            require("coordinator_confirmed_user_cancel", rows[0][1:] == ["FAILED", "USER_CANCELED"])
            return monotonic() - start
        await asyncio.sleep(0.06)
    raise CheckFailed("target_not_canceled_within_guard")


async def run_case(
    state: dict[str, Any], observer: WirePeer, *, mode: str, signal: str
) -> dict[str, Any]:
    marker = secrets.token_hex(12)
    # The generated TPCH scan does not touch external data and returns one
    # aggregate row. Trino is constrained to 2 CPU / 1536 MB by local_trino.up;
    # the submitted query timeout is 12 s even if the cancellation path fails.
    sql = f"SELECT checksum(orderkey) AS mcp_cancellation_{marker} FROM tpch.sf1000.lineitem"
    async with peer(state) as target:
        sibling = target if signal == "notification" else observer
        sibling_id = await open_session(sibling)
        arguments = {"sql": sql}
        if mode == "managed_execute":
            arguments["session_id"] = await open_session(target)
        started = monotonic()
        request_id = await target.submit(
            "tools/call",
            {"name": "query" if mode == "readonly_query" else "execute", "arguments": arguments},
        )
        query_id = await wait_running(state, sql)
        await positive(sibling, sibling_id, 41)
        require(
            "target_still_running_after_sibling_control",
            await asyncio.to_thread(audit, state, sql) == [[query_id, "RUNNING", None]],
        )
        sent = monotonic()
        exit_time: float | None = None
        if signal == "notification":
            await target.notify("notifications/cancelled", {"requestId": request_id})
            observed = await wait_canceled(state, sql, query_id)
        else:
            require("child_still_running_before_eof", target.process.returncode is None)
            target.close_input()
            cancelled, code = await asyncio.gather(
                wait_canceled(state, sql, query_id), target.wait_exit()
            )
            require("clean_child_exit_after_eof", code == 0)
            exit_time = monotonic() - sent
            observed = cancelled
        require(
            "confirmed_cancellation_preceded_timeout",
            monotonic() - started < min(_QUERY_TIMEOUT, _REQUEST_TIMEOUT),
        )
        await positive(sibling, sibling_id, 42)
        late = target.responses.get(request_id)
        require(
            "cancelled_request_did_not_return_success",
            late is None or "error" in late or (late.get("result") or {}).get("isError"),
        )
        close = await sibling.tool("close_session", {"session_id": sibling_id})
        require("independent_session_closed", close == {"closed": True})
        require(
            "single_final_submission",
            await asyncio.to_thread(audit, state, sql) == [[query_id, "FAILED", "USER_CANCELED"]],
        )
    return {
        "mode": mode,
        "client_signal": "notifications/cancelled" if signal == "notification" else "stdin EOF",
        "coordinator_before_signal": "RUNNING",
        "coordinator_final_state": "FAILED",
        "coordinator_error": "USER_CANCELED",
        "submitted": 1,
        "sibling_session": "same peer" if signal == "notification" else "independent peer",
        "sibling_control_before_and_after": "passed",
        "seconds_until_signal": round(sent - started, 3),
        "seconds_until_cancel_observed": round(observed, 3),
        "confirmed_before_earliest_timeout": True,
        "seconds_until_eof_cancel_and_clean_exit": round(exit_time, 3)
        if exit_time is not None
        else None,
    }


async def verify(state: dict[str, Any]) -> list[dict[str, Any]]:
    async with peer(state) as observer:
        return [
            await run_case(state, observer, mode=mode, signal=signal)
            for mode, signal in (
                ("managed_execute", "notification"),
                ("stateless_execute", "notification"),
                ("readonly_query", "notification"),
                ("managed_execute", "eof"),
                ("stateless_execute", "eof"),
            )
        ]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("up", "verify", "down"))
    parser.add_argument("--runtime-dir", type=Path, default=_RUNTIME)
    parser.add_argument("--docker-host", default="unix:///var/run/docker.sock")
    parser.add_argument("--output", type=Path, default=_OUTPUT)
    args = parser.parse_args()
    runtime = args.runtime_dir.resolve()
    try:
        if args.action == "up":
            up(runtime, args.docker_host, 0, 120)
            state = read_state(runtime)
            write_private(runtime / _OWNER, state["identity"] + "\n")
            print("Trino 484 cancellation fixture ready")
        elif args.action == "down":
            own_state(runtime)
            down(runtime)
            print("Owned cancellation fixture removed")
        else:
            state = own_state(runtime)
            proof = check(state)
            report = {
                "trino_version": proof["server_version"],
                "trino_driver": version("trino"),
                "transport": "JSON-RPC MCP stdio; Trino verified HTTPS Basic",
                "query_timeout_seconds": _QUERY_TIMEOUT,
                "request_timeout_seconds": _REQUEST_TIMEOUT,
                "sql_writes": 0,
                "cases": asyncio.run(verify(state)),
            }
            args.output.write_text(json.dumps(report, indent=2) + "\n")
            print(json.dumps(report, indent=2))
    except Exception as error:
        print(f"Cancellation probe failed: {failure_label(error)}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

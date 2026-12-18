"""Exercise a saturated real MCP stdio peer and its Trino shutdown cleanup."""

from __future__ import annotations

import asyncio
import json
import os
import sys
from base64 import b64encode
from collections import Counter
from itertools import count
from pathlib import Path
from threading import Event
from typing import Any

from support.wire import WireRequest, WireResponse, query_error
from test_mcp_connection_settings import _tls_paths, _TlsCoordinator

_WAIT = 8
_USER = "shutdown-fixture-user"
_PASSWORD = "fixture-secret-shutdown-password"
_BASIC = b64encode(f"{_USER}:{_PASSWORD}".encode()).decode()
_SQL_SECRET = "fixture-secret-shutdown-sql"
_URI_SECRET = "fixture-secret-shutdown-continuation"
_BODY_SECRET = "fixture-secret-shutdown-delete-body"
_TX = {
    "active_a": "daae2464-224f-46a1-bdf6-14ef3edf2b6f",
    "active_b": "d04cbd66-7988-49a7-b8a4-e56c3ae4620e",
    "idle": "11018a33-dc77-4841-9498-2eb8b3876259",
}
_RUNNING = {
    "active_a": f"SELECT '{_SQL_SECRET}'",
    "active_b": "SELECT 12",
    "stateless": "SELECT 13",
}
_ENDPOINTS = {
    catalog: f"/v1/statement/executing/shutdown-{catalog}/1?token={_URI_SECRET}"
    for catalog in _RUNNING
}
_QUEUED = ("INSERT INTO memory.default.fixture VALUES (21)", "SELECT 22", "SELECT 23")

# Shrink the SQL pool at CLI startup, then observe its public statistics.
# Keep the real stdio dispatcher, worker pool, and HTTP/cleanup paths.
_BOOTSTRAP = """
import sys
from pathlib import Path

import anyio
from just_another_mcp_trino import cli, server

marker = Path(sys.argv.pop(1))
run = anyio.run
run_worker = server._run_worker
sql_pool = None
server._SQL_WORKER_LIMIT = 3

async def capture(*args, **kwargs):
    global sql_pool
    limiter = kwargs.get("limiter")
    if limiter is not None and limiter.total_tokens == 3:
        sql_pool = limiter
    return await run_worker(*args, **kwargs)

def with_queue_watch(func, *args, **kwargs):
    async def entry():
        async def watch():
            while True:
                if sql_pool is not None:
                    stats = sql_pool.statistics()
                    if stats.borrowed_tokens == 3 and stats.tasks_waiting == 3:
                        marker.touch()
                        return
                await anyio.sleep(0.01)

        async with anyio.create_task_group() as group:
            group.start_soon(watch)
            try:
                return await func(*args)
            finally:
                group.cancel_scope.cancel()

    return run(entry, **kwargs)

server._run_worker = capture
anyio.run = with_queue_watch
raise SystemExit(cli.main())
"""


def _success(result: dict[str, Any]) -> dict[str, Any]:
    assert not result.get("isError"), result
    assert isinstance(result["structuredContent"], dict)
    return result["structuredContent"]


def test_stdio_eof_drains_a_saturated_worker_pool_and_all_owned_transactions(
    tmp_path: Path,
) -> None:
    cert, key = _tls_paths(tmp_path)
    marker = tmp_path / "pool-saturated"
    release = Event()
    gets = {catalog: Event() for catalog in _RUNNING}
    deletes = {catalog: Event() for catalog in _RUNNING}

    def respond(request: WireRequest) -> WireResponse:
        assert request.headers.get("authorization") == f"Basic {_BASIC}"
        if request.method == "POST":
            assert request.path == "/v1/statement"
            catalog = request.headers["x-trino-catalog"]
            transaction = request.headers.get("x-trino-transaction-id")
            if request.body == "START TRANSACTION":
                assert transaction == "NONE"
                return WireResponse(
                    coordinator.page(f"start-{catalog}", updateType="START TRANSACTION"),
                    headers={"X-Trino-Started-Transaction-Id": _TX[catalog]},
                )
            assert transaction == _TX.get(catalog, "NONE")
            if request.body == "ROLLBACK":
                assert catalog in _TX
                if catalog in _RUNNING:
                    assert deletes[catalog].is_set(), "ROLLBACK raced ahead of cursor cancellation"
                return WireResponse(
                    coordinator.page(f"rollback-{catalog}", updateType="ROLLBACK"),
                    headers={"X-Trino-Clear-Transaction-Id": "true"},
                )
            if request.body == "SELECT 14":
                assert catalog == "idle"
                message = f"Native error mentions {_PASSWORD} and Basic {_BASIC}"
                return WireResponse(
                    coordinator.page(
                        "shutdown-native-error",
                        error=query_error("PERMISSION_DENIED", message),
                    )
                )
            assert request.body == _RUNNING[catalog], "Unexpected queued SQL or retry"
            return WireResponse(
                coordinator.page(f"shutdown-{catalog}", next_path=_ENDPOINTS[catalog])
            )

        catalog = next(name for name, path in _ENDPOINTS.items() if request.path == path)
        assert not request.body
        if request.method == "GET":
            assert request.headers.get("x-trino-transaction-id") == _TX.get(catalog, "NONE")
            assert request.headers.get("x-trino-catalog") == catalog
            gets[catalog].set()
            assert release.wait(2 * _WAIT), "The test did not release its gated GETs"
            # Deliver another continuation. Shutdown must neither follow it nor lose
            # track of the already attempted cancellation.
            return WireResponse(
                coordinator.page(f"shutdown-{catalog}", next_path=_ENDPOINTS[catalog] + "&new=1")
            )
        assert request.method == "DELETE"
        assert not release.is_set(), "The DELETE waited for a saturated SQL worker"
        deletes[catalog].set()
        if catalog == "active_b":
            return WireResponse(status=500, raw_body=f"{_PASSWORD} {_BODY_SECRET}".encode())
        return WireResponse(status=204)

    async def run() -> None:
        env = {name: value for name, value in os.environ.items() if not name.startswith("TRINO_")}
        env.update(
            TRINO_HOST="127.0.0.1",
            TRINO_PORT=str(coordinator.port),
            TRINO_HTTP_SCHEME="https",
            TRINO_AUTH_MODE="basic",
            TRINO_USER=_USER,
            TRINO_PASSWORD=_PASSWORD,
            TRINO_CA_BUNDLE=str(cert),
            TRINO_CATALOG="stateless",
            TRINO_ACCESS_MODE="full",
            TRINO_MAX_SESSIONS="3",
            TRINO_MAX_SESSIONS_PER_CLIENT="3",
            TRINO_REQUEST_TIMEOUT_SECONDS="20",
            TRINO_QUERY_TIMEOUT_SECONDS="30",
        )
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-c",
            _BOOTSTRAP,
            str(marker),
            env=env,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdin, stdout = process.stdin, process.stdout
        assert stdin is not None and stdout is not None
        ids = count(1)
        lines: list[bytes] = []

        async def send(method: str, params: dict[str, Any], request_id: int | None = None) -> None:
            frame = {"jsonrpc": "2.0", "method": method, "params": params}
            if request_id is not None:
                frame["id"] = request_id
            stdin.write((json.dumps(frame) + "\n").encode())
            await stdin.drain()

        async def request(method: str, params: dict[str, Any], *, wait: bool = True) -> Any:
            request_id = next(ids)
            await send(method, params, request_id)
            if not wait:
                return request_id
            line = await asyncio.wait_for(stdout.readline(), _WAIT)
            lines.append(line)
            frame = json.loads(line)
            assert frame["id"] == request_id, frame
            return frame["result"]

        async def tool(name: str, *, wait: bool = True, **arguments: Any) -> Any:
            return await request("tools/call", {"name": name, "arguments": arguments}, wait=wait)

        try:
            initialized = await request(
                "initialize",
                {
                    "protocolVersion": "2025-11-25",
                    "capabilities": {},
                    "clientInfo": {"name": "shutdown-fixture", "version": "1"},
                },
            )
            assert initialized["protocolVersion"] == "2025-11-25"
            await send("notifications/initialized", {})

            handles = {}
            for catalog in _TX:
                handle = _success(await tool("open_session", catalog=catalog))["session_id"]
                handles[catalog] = handle
                started = _success(
                    await tool("execute", sql="START TRANSACTION", session_id=handle)
                )
                assert started["completion"] == "completed"
            assert len(set(handles.values())) == 3

            over_limit = await tool("open_session")
            assert over_limit["isError"]
            assert "limit" in over_limit["structuredContent"]["message"].casefold()
            native = await tool("execute", sql="SELECT 14", session_id=handles["idle"])
            assert native["isError"]
            details = native["structuredContent"]
            assert details["query_id"] == "shutdown-native-error"
            assert details["error_name"] == "PERMISSION_DENIED"
            assert details["message"].count("[redacted]") == 2

            pending = [
                await tool("execute", wait=False, sql=sql, session_id=handles[catalog])
                if catalog in handles
                else await tool("query", wait=False, sql=sql)
                for catalog, sql in _RUNNING.items()
            ]
            assert all(
                await asyncio.gather(*(asyncio.to_thread(e.wait, _WAIT) for e in gets.values()))
            )
            pending.extend(
                [
                    await tool("execute", wait=False, sql=_QUEUED[0], session_id=handles["idle"]),
                    await tool("execute", wait=False, sql=_QUEUED[1]),
                    await tool("query", wait=False, sql=_QUEUED[2]),
                ]
            )
            async with asyncio.timeout(_WAIT):
                while not marker.exists():
                    await asyncio.sleep(0.01)
            assert await request("ping", {}) == {}

            stdin.close()
            await stdin.wait_closed()
            assert all(
                await asyncio.gather(*(asyncio.to_thread(e.wait, _WAIT) for e in deletes.values()))
            )
            release.set()
            out, stderr = await asyncio.wait_for(process.communicate(), _WAIT)
            assert process.returncode == 0, stderr
            output = b"".join(lines) + out
            # The SDK may return a cancellation error while stdout is still open.
            # No pending tool may claim that it completed.
            for line in output.splitlines():
                frame = json.loads(line)
                if frame.get("id") in pending:
                    assert "error" in frame or frame["result"].get("isError"), frame.get("id")
            assert b"did not confirm statement cancellation (HTTP 500)" in stderr
            for private in (
                _PASSWORD,
                _BASIC,
                _SQL_SECRET,
                _URI_SECRET,
                _BODY_SECRET,
                *_TX.values(),
            ):
                assert private.encode() not in output + stderr
        finally:
            release.set()
            if process.returncode is None:
                process.kill()
                await process.wait()

    with _TlsCoordinator(respond, cert, key) as coordinator:
        asyncio.run(run())

    assert Counter((r.method, r.path) for r in coordinator.requests if r.method != "POST") == {
        (method, endpoint): 1 for method in ("GET", "DELETE") for endpoint in _ENDPOINTS.values()
    }
    assert Counter(
        (r.headers["x-trino-catalog"], r.body) for r in coordinator.requests if r.method == "POST"
    ) == {
        **{(catalog, "START TRANSACTION"): 1 for catalog in _TX},
        **{(catalog, "ROLLBACK"): 1 for catalog in _TX},
        **{(catalog, sql): 1 for catalog, sql in _RUNNING.items()},
        ("idle", "SELECT 14"): 1,
    }

"""Small bounded bursts over real MCP stdio and an official-driver wire fixture."""

from __future__ import annotations

import asyncio
import os
import sys
from collections import Counter
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from threading import Event, Lock
from typing import Any

from mcp import Client
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.types import CallToolResult
from support.wire import WireCoordinator, WireRequest, WireResponse, column

_CHILD = """
import sys
from just_another_mcp_trino import server
from just_another_mcp_trino.cli import main
server._SQL_WORKER_LIMIT = int(sys.argv[1])
server._OPERATION_LIMIT = int(sys.argv[2])
raise SystemExit(main([]))
"""
_PRIVATE = "private-fixture-concurrency-marker"
_DEFAULT = ("default_catalog", "default_schema")
_FIRST = ("first_catalog", "first_schema")
_SECOND = ("second_catalog", "second_schema")
_CONTINUATION = "/v1/statement/queue-deadline/1"


@asynccontextmanager
async def _peer(
    coordinator: WireCoordinator,
    tmp_path: Path,
    *,
    workers: int = 2,
    operations: int = 5,
    request_timeout: str = "10",
) -> AsyncIterator[Client]:
    # Only shrink the production server's capacities; leave the real stdio
    # transport and its independent AnyIO thread pool unmodified.
    err_path = tmp_path / "mcp.stderr"
    env = {key: value for key, value in os.environ.items() if not key.startswith("TRINO_")}
    env.update(
        TRINO_HOST="127.0.0.1",
        TRINO_PORT=str(coordinator.port),
        TRINO_USER="wire-concurrency",
        TRINO_HTTP_SCHEME="http",
        TRINO_ACCESS_MODE="full",
        TRINO_CATALOG=_DEFAULT[0],
        TRINO_SCHEMA=_DEFAULT[1],
        TRINO_REQUEST_TIMEOUT_SECONDS=request_timeout,
        TRINO_QUERY_TIMEOUT_SECONDS="15",
        TRINO_MAX_SESSIONS="3",
        TRINO_MAX_SESSIONS_PER_CLIENT="2",
    )
    params = StdioServerParameters(
        command=sys.executable,
        args=["-c", _CHILD, str(workers), str(operations)],
        cwd=str(tmp_path),
        env=env,
    )
    with err_path.open("w+", encoding="utf-8") as errlog:
        async with Client(
            stdio_client(params, errlog=errlog), cache=None, read_timeout_seconds=8
        ) as client:
            yield client
        errlog.seek(0)
        assert _PRIVATE not in errlog.read()


def _success(result: CallToolResult) -> dict[str, Any]:
    assert not result.is_error, result.content
    assert isinstance(result.structured_content, dict)
    return result.structured_content


def _local_error(result: CallToolResult, *hidden: str) -> dict[str, Any]:
    assert result.is_error
    data = result.structured_content
    assert isinstance(data, dict)
    assert data["query_id"] is None and data["outcome"] is None
    wire = result.model_dump_json()
    assert all(value not in wire for value in (_PRIVATE, *hidden))
    return data


async def _open(client: Client, context: tuple[str, str] = _DEFAULT) -> str:
    result = _success(
        await client.call_tool("open_session", {"catalog": context[0], "schema": context[1]})
    )
    handle = result["session_id"]
    assert isinstance(handle, str) and len(handle) == 43
    return handle


async def _close(client: Client, handle: str) -> None:
    result = await client.call_tool("close_session", {"session_id": handle})
    assert _success(result) == {"closed": True}


async def _call(
    client: Client, number: int, handle: str | None = None, *, tool: str = "execute"
) -> CallToolResult:
    args = {"sql": f"SELECT {number}"}
    if handle is not None:
        args["session_id"] = handle
    return await client.call_tool(tool, args)


def _assert_headers(request: WireRequest, context: tuple[str, str]) -> None:
    assert (
        request.headers.get("x-trino-catalog"),
        request.headers.get("x-trino-schema"),
    ) == context


def test_stdio_burst_bounds_work_and_recovers_capacity(tmp_path: Path) -> None:
    first_release = Event()
    next_release = Event()
    first_running = Event()
    both_running = Event()
    next_wave_running = Event()
    lock = Lock()
    active = peak = 0
    received: Counter[int] = Counter()
    burst = {
        301: _SECOND,
        302: _DEFAULT,
        303: _DEFAULT,
        304: _DEFAULT,
        305: _DEFAULT,
        306: _DEFAULT,
    }
    contexts = {101: _FIRST, 201: _DEFAULT, 401: _FIRST, 402: _SECOND, 403: _DEFAULT, **burst}

    def respond(request: WireRequest) -> WireResponse:
        nonlocal active, peak
        assert request.method == "POST"
        number = int(request.body.removeprefix("SELECT "))
        _assert_headers(request, contexts[number])
        with lock:
            active += 1
            peak = max(peak, active)
            received[number] += 1
            if number == 101:
                first_running.set()
            if received[101] and received[201]:
                both_running.set()
            if sum(received[item] for item in burst) >= 2:
                next_wave_running.set()
        try:
            if number in {101, 201}:
                assert first_release.wait(10)
            elif number in burst:
                assert next_release.wait(10)
            return WireResponse(
                coordinator.page(
                    f"concurrency-{number}", columns=[column("n", "bigint")], data=[[number]]
                )
            )
        finally:
            with lock:
                active -= 1

    async def run() -> None:
        async with _peer(coordinator, tmp_path) as client:
            first = await _open(client, _FIRST)
            second = await _open(client, _SECOND)
            assert first != second
            excess = await client.call_tool("open_session", {"catalog": _PRIVATE})
            assert "client's managed session limit" in _local_error(excess)["message"]
            work: dict[asyncio.Task[CallToolResult], int] = {}
            admitted: set[int] = set()

            def dispatch(number: int, handle: str | None = None, *, tool: str = "execute") -> None:
                work[asyncio.create_task(_call(client, number, handle, tool=tool))] = number

            try:
                dispatch(101, first)
                assert await asyncio.to_thread(first_running.wait, 4)

                for tool, args in (
                    ("execute", {"sql": f"SELECT 999 /* {_PRIVATE} */", "session_id": first}),
                    ("close_session", {"session_id": first}),
                ):
                    failure = _local_error(await client.call_tool(tool, args), first)
                    assert "busy" in failure["message"].casefold()
                dispatch(201, tool="query")
                assert await asyncio.to_thread(both_running.wait, 4)
                for number in burst:
                    dispatch(number, second if number == 301 else None)
                pending = {task for task, number in work.items() if number in burst}
                rejected: set[int] = set()

                # Two active + three queued fill admission. At least three
                # requests must be refused without releasing the SQL gates.
                async with asyncio.timeout(4):
                    while len(rejected) < 3:
                        done, pending = await asyncio.wait(
                            pending, return_when=asyncio.FIRST_COMPLETED
                        )
                        for task in done:
                            failure = _local_error(task.result())
                            assert failure["error_name"] == "TRINO_SERVER_BUSY"
                            rejected.add(work[task])
                    admitted = set(burst) - rejected
                    assert len(admitted) == 3
                    capabilities = _success(await client.call_tool("get_capabilities", {}))
                    assert capabilities["max_concurrent_operations"] == 2
                    assert capabilities["max_admitted_operations"] == 5
                    assert all(not task.done() for task in pending)
                    with lock:
                        assert (active, peak, dict(received)) == (2, 2, {101: 1, 201: 1})
                    first_release.set()
                    assert await asyncio.to_thread(next_wave_running.wait, 4)
                    with lock:
                        assert active == peak == 2
                        assert set(received) - {101, 201} <= admitted
            finally:
                first_release.set()
                next_release.set()
                results = await asyncio.gather(*work, return_exceptions=True)

            for number, result in zip(work.values(), results, strict=True):
                if number in {101, 201} | admitted:
                    assert isinstance(result, CallToolResult)
                    data = _success(result)
                    assert data["rows"] == [[number]]
                    if number != 201:
                        assert data["completion"] == "completed"

            for number, handle in ((401, first), (402, second), (403, None)):
                assert _success(await _call(client, number, handle))["rows"] == [[number]]
            await _close(client, first)
            await _close(client, second)
            replacement = await _open(client)
            assert replacement not in {first, second}
            await _close(client, replacement)
            assert received == Counter(
                {number: 1 for number in {101, 201, 401, 402, 403} | admitted}
            )

    with WireCoordinator(respond) as coordinator:
        asyncio.run(run())
    assert active == 0 and peak == 2


def test_stdio_worker_wait_times_out_without_consuming_session_slot(tmp_path: Path) -> None:
    polling = Event()
    release = Event()

    def respond(request: WireRequest) -> WireResponse:
        _assert_headers(request, _DEFAULT)
        if request.method == "POST":
            assert request.body in {"SELECT 501", "SELECT 502"}
            if request.body == "SELECT 502":
                return WireResponse(
                    coordinator.page(
                        "after-queued-timeout", columns=[column("n", "bigint")], data=[[502]]
                    )
                )
        else:
            assert (request.method, request.path) == ("GET", _CONTINUATION)
            polling.set()
        # Short HTTP polls keep the single SQL worker busy for longer than the
        # open_session worker-wait budget, without any individual HTTP timeout.
        if release.wait(0.035):
            return WireResponse(
                coordinator.page("queue-deadline", columns=[column("n", "bigint")], data=[[501]])
            )
        return WireResponse(coordinator.page("queue-deadline", next_path=_CONTINUATION))

    async def run() -> None:
        async with _peer(coordinator, tmp_path, workers=1, request_timeout="1") as client:
            occupied = asyncio.create_task(_call(client, 501))
            try:
                assert await asyncio.to_thread(polling.wait, 4)
                async with asyncio.timeout(4):
                    waiting = await client.call_tool("open_session", {"catalog": _PRIVATE})
                    failure = _local_error(waiting)
                    assert failure["error_name"] == "TRINO_REQUEST_TIMEOUT"
                    assert "waiting for a worker" in failure["message"]
                    assert not occupied.done()
                    assert _success(await client.call_tool("get_capabilities", {}))[
                        "supports_managed_sessions"
                    ]
            finally:
                release.set()
                result = await occupied
            assert _success(result)["rows"] == [[501]]
            # The queued open did not reserve either of the two session slots.
            first = await _open(client)
            second = await _open(client)
            assert _success(await _call(client, 502, first))["rows"] == [[502]]
            await _close(client, first)
            await _close(client, second)

    with WireCoordinator(respond) as coordinator:
        asyncio.run(run())
    assert [r.body for r in coordinator.requests if r.method == "POST"] == [
        "SELECT 501",
        "SELECT 502",
    ]

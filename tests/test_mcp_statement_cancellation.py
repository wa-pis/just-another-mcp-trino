"""Cancel real stdio MCP requests while the Trino HTTP worker remains blocked."""

from __future__ import annotations

import asyncio
import json
import os
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from itertools import count
from threading import Event
from typing import Any

import pytest
from support.wire import WireCoordinator, WireRequest, WireResponse, column

_PROTOCOL = "2025-11-25"
_WAIT = 6
_PRIVATE_SQL = "fixture-private-canceled-sql"
_PRIVATE_TOKEN = "fixture-private-cancellation-uri"
_PRIVATE_REASON = "fixture-private-cancellation-reason"
_PRIVATE_BODY = "fixture-private-unconfirmed-delete"
_SLOW = f"SELECT '{_PRIVATE_SQL}'"
_QUICK = "SELECT 72"
_QUERY_ID = "fixture-cancel-in-flight"
_PAGE = f"/v1/statement/executing/{_QUERY_ID}/1?token={_PRIVATE_TOKEN}"
_UNUSED_PAGE = f"/v1/statement/executing/{_QUERY_ID}/2"
_UNKNOWN = "A" * 43


class _Peer:
    """Send literal MCP frames without letting a client library synthesize cancellation."""

    def __init__(self, process: asyncio.subprocess.Process) -> None:
        assert process.stdin is not None
        assert process.stdout is not None
        self.process = process
        self.input = process.stdin
        self.output = process.stdout
        self.ids = count(1)

    async def send(
        self, method: str, params: dict[str, Any], request_id: int | None = None
    ) -> None:
        frame = {"jsonrpc": "2.0", "method": method, "params": params}
        if request_id is not None:
            frame["id"] = request_id
        self.input.write((json.dumps(frame) + "\n").encode())
        await self.input.drain()

    async def request(self, method: str, params: dict[str, Any]) -> int:
        request_id = next(self.ids)
        await self.send(method, params, request_id)
        return request_id

    async def reply(self, request_id: int) -> dict[str, Any]:
        async with asyncio.timeout(_WAIT):
            while line := await self.output.readline():
                frame = json.loads(line)
                if "id" not in frame:
                    continue
                assert frame["id"] == request_id, frame
                assert isinstance(frame["result"], dict)
                return frame["result"]
        raise AssertionError(f"No MCP result for request {request_id}")

    async def call(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        return await self.reply(await self.request(method, params))

    async def start_tool(self, name: str, **arguments: Any) -> int:
        return await self.request("tools/call", {"name": name, "arguments": arguments})

    async def tool(self, name: str, **arguments: Any) -> dict[str, Any]:
        return await self.reply(await self.start_tool(name, **arguments))

    async def cancel(self, request_id: int) -> None:
        await self.send(
            "notifications/cancelled", {"requestId": request_id, "reason": _PRIVATE_REASON}
        )

    async def close_input(self) -> None:
        if not self.input.is_closing():
            self.input.close()
            await self.input.wait_closed()

    async def finish(self) -> tuple[list[dict[str, Any]], str]:
        await self.close_input()
        remaining, stderr = await asyncio.wait_for(self.process.communicate(), _WAIT)
        assert self.process.returncode == 0
        return [json.loads(line) for line in remaining.splitlines()], stderr.decode()


@asynccontextmanager
async def _peer(coordinator: WireCoordinator) -> AsyncIterator[_Peer]:
    env = {key: value for key, value in os.environ.items() if not key.startswith("TRINO_")}
    env.update(
        TRINO_HOST="127.0.0.1",
        TRINO_PORT=str(coordinator.port),
        TRINO_HTTP_SCHEME="http",
        TRINO_USER="wire-tester",
        TRINO_AUTH_MODE="none",
        TRINO_REQUEST_TIMEOUT_SECONDS="20",
        TRINO_QUERY_TIMEOUT_SECONDS="30",
        TRINO_MAX_SESSIONS="2",
        TRINO_MAX_SESSIONS_PER_CLIENT="2",
    )
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "just_another_mcp_trino",
        env=env,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        peer = _Peer(process)
        status = await peer.call(
            "initialize",
            {
                "protocolVersion": _PROTOCOL,
                "capabilities": {},
                "clientInfo": {"name": "cancellation-fixture", "version": "1"},
            },
        )
        assert status["protocolVersion"] == _PROTOCOL
        await peer.send("notifications/initialized", {})
        yield peer
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()


def _result(frame: dict[str, Any], *, is_error: bool = False) -> dict[str, Any]:
    assert bool(frame.get("isError")) is is_error, frame
    result = frame["structuredContent"]
    assert isinstance(result, dict)
    return result


async def _open(peer: _Peer, *, wait_for_cleanup: bool = False) -> str:
    async with asyncio.timeout(_WAIT):
        while True:
            frame = await peer.tool("open_session")
            if not wait_for_cleanup or not frame.get("isError"):
                handle = _result(frame)["session_id"]
                assert isinstance(handle, str) and len(handle) == 43 and handle != _UNKNOWN
                return handle
            assert "limit" in _result(frame, is_error=True)["message"].casefold()
            await asyncio.sleep(0.02)


async def _stale(peer: _Peer, handle: str) -> None:
    unknown = _result(await peer.tool("execute", sql=_QUICK, session_id=_UNKNOWN), is_error=True)
    async with asyncio.timeout(_WAIT):
        while True:
            result = _result(
                await peer.tool("execute", sql=_QUICK, session_id=handle), is_error=True
            )
            if result == unknown:
                return
            assert "busy" in result["message"].casefold()
            await asyncio.sleep(0.02)


def _assert_safe(frames: list[dict[str, Any]], stderr: str) -> None:
    shown = json.dumps(frames) + stderr
    for private in (_PRIVATE_SQL, _PRIVATE_TOKEN, _PRIVATE_REASON, _PRIVATE_BODY):
        assert private not in shown


@pytest.mark.parametrize(
    ("trigger", "managed", "cancel_status", "tool_name"),
    [
        pytest.param("notification", True, 204, "execute", id="managed-notification"),
        pytest.param("notification", False, 204, "execute", id="stateless-notification"),
        pytest.param("eof", False, 204, "execute", id="stateless-eof"),
        pytest.param("notification", False, 204, "query", id="legacy-query"),
        pytest.param("notification", True, 500, "execute", id="managed-unconfirmed-delete"),
        pytest.param("notification", True, 307, "execute", id="managed-delete-redirect"),
    ],
)
def test_stdio_cancels_known_query_before_the_blocked_get_returns(
    trigger: str, managed: bool, cancel_status: int, tool_name: str
) -> None:
    get_entered = Event()
    delete_seen = Event()
    release_get = Event()
    redirected = WireCoordinator(lambda _: WireResponse(status=204))

    def respond(request: WireRequest) -> WireResponse:
        if request.method == "POST":
            assert request.path == "/v1/statement"
            if request.body == _SLOW:
                return WireResponse(coordinator.page(_QUERY_ID, next_path=_PAGE))
            assert request.body == _QUICK
            return WireResponse(
                coordinator.page("independent", columns=[column("n", "bigint")], data=[[72]])
            )
        assert request.path == _PAGE
        if request.method == "GET":
            get_entered.set()
            assert release_get.wait(2 * _WAIT), "The test did not release its gated GET"
            # Cancellation must not fetch this additional page or issue a second DELETE.
            return WireResponse(coordinator.page(_QUERY_ID, next_path=_UNUSED_PAGE))
        assert request.method == "DELETE"
        assert not release_get.is_set(), "DELETE waited until the original GET finished"
        delete_seen.set()
        headers = {"Location": redirected.url + _PAGE} if cancel_status == 307 else {}
        return WireResponse(
            status=cancel_status,
            headers=headers,
            raw_body=_PRIVATE_BODY.encode() if cancel_status != 204 else None,
        )

    async def run() -> None:
        async with _peer(coordinator) as peer:
            handle = await _open(peer) if managed else None
            other = await _open(peer) if trigger == "notification" else None
            arguments = {"sql": _SLOW}
            if handle is not None:
                arguments["session_id"] = handle
            pending = await peer.start_tool(tool_name, **arguments)
            try:
                assert await asyncio.to_thread(get_entered.wait, _WAIT)
                if trigger == "eof":
                    await peer.close_input()
                else:
                    await peer.cancel(pending + 1000)
                    assert await peer.call("ping", {}) == {}
                    assert not delete_seen.is_set()
                    # A second notification for the same in-flight request is harmless.
                    await peer.cancel(pending)
                    await peer.cancel(pending)
                assert await asyncio.to_thread(delete_seen.wait, _WAIT)
                if other is not None:
                    result = _result(await peer.tool("execute", sql=_QUICK, session_id=other))
                    assert result["rows"] == [[72]]
                    assert result["completion"] == "completed"
            finally:
                release_get.set()

            if handle is not None:
                await _stale(peer, handle)
                replacement = await _open(peer, wait_for_cleanup=True)
                assert replacement not in {handle, other}
            remaining, stderr = await peer.finish()
            _assert_safe(remaining, stderr)
            if trigger == "notification":
                assert all(frame.get("id") != pending for frame in remaining)
            if cancel_status != 204:
                assert "did not confirm statement cancellation" in stderr.casefold()
                assert f"http {cancel_status}" in stderr.casefold()

    with WireCoordinator(respond) as coordinator, redirected:
        asyncio.run(run())
    assert redirected.requests == []

    operations = [(request.method, request.path, request.body) for request in coordinator.requests]
    expected = [("POST", "/v1/statement", _SLOW), ("GET", _PAGE, ""), ("DELETE", _PAGE, "")]
    if trigger == "notification":
        expected.append(("POST", "/v1/statement", _QUICK))
    assert operations == expected


@pytest.mark.parametrize("foreign", [False, True], ids=["no-continuation", "foreign-uri"])
def test_stdio_cancel_does_not_send_delete_without_a_coordinator_continuation(
    foreign: bool,
) -> None:
    entered = Event()
    release = Event()

    def foreign_respond(request: WireRequest) -> WireResponse:
        assert (request.method, request.path, request.body) == ("GET", _PAGE, "")
        entered.set()
        assert release.wait(2 * _WAIT), "The test did not release its foreign GET"
        # Failure leaves the cursor with the last foreign nextUri, so this
        # also tests that cursor.close() cannot send a foreign DELETE.
        return WireResponse(status=410)

    remote = WireCoordinator(foreign_respond)

    def respond(request: WireRequest) -> WireResponse:
        assert (request.method, request.path) == ("POST", "/v1/statement")
        if request.body == _SLOW:
            if foreign:
                return WireResponse(coordinator.page(_QUERY_ID, nextUri=remote.url + _PAGE))
            entered.set()
            assert release.wait(2 * _WAIT), "The test did not release its gated POST"
            # No nextUri was available before cancellation and none arrives later.
            return WireResponse(coordinator.page(_QUERY_ID))
        assert request.body == _QUICK
        return WireResponse(
            coordinator.page("independent", columns=[column("n", "bigint")], data=[[72]])
        )

    async def run() -> None:
        async with _peer(coordinator) as peer:
            pending = await peer.start_tool("execute", sql=_SLOW)
            try:
                assert await asyncio.to_thread(entered.wait, _WAIT)
                await peer.cancel(pending)
                other = await _open(peer)
                result = _result(await peer.tool("execute", sql=_QUICK, session_id=other))
                assert result["rows"] == [[72]]
                assert [request.method for request in coordinator.requests] == ["POST", "POST"]
            finally:
                release.set()
            remaining, stderr = await peer.finish()
            _assert_safe(remaining, stderr)
            assert all(frame.get("id") != pending for frame in remaining)

    with WireCoordinator(respond) as coordinator, remote:
        asyncio.run(run())
    assert [(request.method, request.path) for request in remote.requests] == (
        [("GET", _PAGE)] if foreign else []
    )
    assert [(request.method, request.path, request.body) for request in coordinator.requests] == [
        ("POST", "/v1/statement", _SLOW),
        ("POST", "/v1/statement", _QUICK),
    ]


def test_stdio_malformed_terminal_page_still_cancels_the_previous_continuation() -> None:
    entered = Event()
    release = Event()

    def respond(request: WireRequest) -> WireResponse:
        if request.method == "POST":
            assert (request.path, request.body) == ("/v1/statement", _SLOW)
            return WireResponse(coordinator.page(_QUERY_ID, next_path=_PAGE))
        assert (request.path, request.body) == (_PAGE, "")
        if request.method == "GET":
            entered.set()
            assert release.wait(2 * _WAIT), "The test did not release its malformed page"
            # Without mandatory fields, this apparent terminal page cannot retire
            # the previous cancellation target.
            return WireResponse({"id": _QUERY_ID})
        assert request.method == "DELETE"
        assert release.is_set()
        return WireResponse(status=204)

    async def run() -> None:
        async with _peer(coordinator) as peer:
            pending = await peer.start_tool("execute", sql=_SLOW)
            try:
                assert await asyncio.to_thread(entered.wait, _WAIT)
                assert [request.method for request in coordinator.requests] == ["POST", "GET"]
            finally:
                release.set()
            result = _result(await peer.reply(pending), is_error=True)
            assert result["message"]
            await peer.finish()

    with WireCoordinator(respond) as coordinator:
        asyncio.run(run())
    assert [(request.method, request.path, request.body) for request in coordinator.requests] == [
        ("POST", "/v1/statement", _SLOW),
        ("GET", _PAGE, ""),
        ("DELETE", _PAGE, ""),
    ]

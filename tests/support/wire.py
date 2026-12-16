"""Scriptable coordinator that exercises the official driver over real HTTP."""

from __future__ import annotations

import json
import socket
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Self


@dataclass(frozen=True)
class WireRequest:
    method: str
    path: str
    body: str
    headers: dict[str, str]


@dataclass(frozen=True)
class WireResponse:
    payload: dict[str, Any] | None = None
    status: int = 200
    headers: Mapping[str, str] = field(default_factory=dict)
    raw_body: bytes | None = None
    disconnect: bool = False


def column(name: str, type_name: str, signature: dict[str, Any] | None = None) -> dict[str, Any]:
    """Build protocol metadata; provide parameterized/nested signatures explicitly."""
    return {
        "name": name,
        "type": type_name,
        "typeSignature": signature or {"rawType": type_name, "arguments": []},
    }


def query_error(name: str = "SYNTAX_ERROR", message: str = "Fixture SQL error") -> dict[str, Any]:
    return {
        "errorCode": 1,
        "errorName": name,
        "errorType": "USER_ERROR",
        "message": message,
    }


class WireCoordinator:
    """Context-managed HTTP fixture with recorded requests and scripted responses."""

    def __init__(self, respond: Callable[[WireRequest], WireResponse]) -> None:
        self.respond = respond
        self.requests: list[WireRequest] = []
        self.errors: list[Exception] = []
        self._lock = threading.Lock()
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                pass

            def _handle(self) -> None:
                request = WireRequest(
                    self.command,
                    self.path,
                    self.rfile.read(int(self.headers.get("Content-Length", "0"))).decode(),
                    {key.lower(): value for key, value in self.headers.items()},
                )
                with owner._lock:
                    owner.requests.append(request)
                try:
                    response = owner.respond(request)
                except Exception as error:
                    with owner._lock:
                        owner.errors.append(error)
                    self.send_error(500, "Unexpected fixture request")
                    return
                if response.disconnect:
                    self.close_connection = True
                    self.connection.shutdown(socket.SHUT_RDWR)
                    self.connection.close()
                    return
                body = response.raw_body
                if body is None:
                    body = (
                        json.dumps(response.payload, ensure_ascii=False).encode()
                        if response.payload is not None
                        else b""
                    )
                self.send_response(response.status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                for key, value in response.headers.items():
                    self.send_header(key, value)
                self.end_headers()
                self.wfile.write(body)

            do_POST = _handle
            do_GET = _handle
            do_DELETE = _handle

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(
            target=lambda: self.server.serve_forever(poll_interval=0.01), daemon=True
        )

    @property
    def port(self) -> int:
        return self.server.server_port

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def page(
        self,
        query_id: str = "fixture-query",
        *,
        columns: list[dict[str, Any]] | None = None,
        data: list[list[Any]] | dict[str, Any] | None = None,
        next_path: str | None = None,
        **metadata: Any,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "id": query_id,
            "infoUri": f"{self.url}/ui/query.html?{query_id}",
            "stats": {"state": "RUNNING" if next_path else "FINISHED"},
        }
        if columns is not None:
            payload["columns"] = columns
        if data is not None:
            payload["data"] = data
        if next_path is not None:
            payload["nextUri"] = self.url + next_path
        payload.update(metadata)
        return payload

    def __enter__(self) -> Self:
        self.thread.start()
        return self

    def __exit__(self, *exc: Any) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        if exc[0] is None and self.errors:
            raise AssertionError("Unexpected requests in wire coordinator") from self.errors[0]

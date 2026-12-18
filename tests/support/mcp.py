"""MCP stdio client configured exclusively for a local wire coordinator."""

from __future__ import annotations

import os
import sys
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from typing import TextIO

from mcp import Client
from mcp.client.stdio import StdioServerParameters, stdio_client

from support.wire import WireCoordinator


@asynccontextmanager
async def mcp_client(
    coordinator: WireCoordinator,
    *,
    environment: Mapping[str, str] | None = None,
    timeout_seconds: float = 10,
    errlog: TextIO | None = None,
) -> AsyncIterator[Client]:
    env = {key: value for key, value in os.environ.items() if not key.startswith("TRINO_")}
    env.update(environment or {})
    env.update(
        {
            "TRINO_HOST": "127.0.0.1",
            "TRINO_PORT": str(coordinator.port),
            "TRINO_HTTP_SCHEME": "http",
            "TRINO_USER": "wire-tester",
        }
    )
    server = StdioServerParameters(
        command=sys.executable, args=["-m", "just_another_mcp_trino"], env=env
    )
    transport = server if errlog is None else stdio_client(server, errlog=errlog)
    async with Client(transport, read_timeout_seconds=timeout_seconds, cache=None) as client:
        yield client

"""Verify deadline handling on an owned Trino 484 queue with no worker load.

Run `up --docker-host unix:///path/to/local.sock`, `verify`, and `down` with
one runtime directory. The pinned Trino image must already be in that engine.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import secrets
import sys
from contextlib import closing
from importlib.metadata import version
from pathlib import Path
from time import monotonic
from typing import Any

from local_trino import (
    IMAGE,
    LABEL,
    STATE_VERSION,
    await_ready,
    check,
    choose_port,
    connection,
    docker,
    down,
    generate_config,
    read_state,
    validate_docker_host,
    write_private,
)
from mcp import Client
from mcp.client.stdio import StdioServerParameters
from mcp.types import CallToolResult
from trino_mcp_session_state_smoke import CheckFailed, failure_label

_ROOT = Path(__file__).resolve().parents[1]
_RUNTIME = _ROOT / ".local/statement-deadlines-61-probe"
_OUTPUT = _ROOT / "docs/evidence/statement-deadlines-trino-484.json"
_SOURCE = "mcp-deadline-probe"
_GROUP = "deadline_queue"
_STALE = "Unknown or unavailable session_id."


def require(label: str, ok: bool) -> None:
    if not ok:
        raise CheckFailed(label)


def own_state(runtime: Path) -> dict[str, Any]:
    state = read_state(runtime)
    require("deadline_fixture_profile", state.get("profile") == "statement-deadlines")
    return state


def up(runtime: Path, docker_host: str) -> None:
    validate_docker_host(docker_host)
    identity = secrets.token_hex(8)
    state = {
        "version": STATE_VERSION,
        "profile": "statement-deadlines",
        "runtime": str(runtime),
        "identity": identity,
        "container": f"mcp-trino-compat-{identity}",
        "namespace": f"mcp_compat_{identity}",
        "host": "127.0.0.1",
        "port": choose_port(0),
        "docker_host": docker_host,
        "ca_bundle": str(runtime / "etc/tls/ca.pem"),
        "image": IMAGE,
        "user": "mcp_fixture",
        "password": secrets.token_urlsafe(24),
    }
    runtime.mkdir(mode=0o700, parents=True)
    write_private(runtime / "state.json", json.dumps(state) + "\n")
    generate_config(runtime, state)
    (runtime / "etc/resource-groups.properties").write_text(
        "resource-groups.configuration-manager=file\n"
        "resource-groups.config-file=/etc/trino/resource-groups.json\n"
    )
    (runtime / "etc/resource-groups.json").write_text(
        json.dumps(
            {
                "rootGroups": [
                    {"name": _GROUP, "hardConcurrencyLimit": 0, "maxQueued": 3},
                    {"name": "deadline_control", "hardConcurrencyLimit": 2, "maxQueued": 5},
                ],
                "selectors": [
                    {
                        "source": f"^{_SOURCE}$",
                        "queryText": r"(?i)^SELECT 123 AS mcp_deadline_[0-9a-f]{24}$",
                        "queryType": "SELECT",
                        "group": _GROUP,
                    },
                    {"group": "deadline_control"},
                ],
            }
        )
        + "\n"
    )
    docker(
        state,
        "run",
        "--detach",
        "--pull=never",
        "--name",
        state["container"],
        "--label",
        f"{LABEL}={identity}",
        "--publish",
        f"127.0.0.1:{state['port']}:8443",
        "--mount",
        f"type=bind,src={runtime / 'etc'},dst=/etc/trino,readonly",
        "--memory",
        "1536m",
        "--cpus",
        "2",
        IMAGE,
    )
    await_ready(state, 120)
    check(state)


def audit(state: dict[str, Any], sql: str) -> list[list[Any]]:
    # The auditor uses the fixture's control source. The target SQL contains
    # only a fixture-generated identifier; DBAPI parameters keep it data.
    with closing(connection(state)) as conn, closing(conn.cursor()) as cursor:
        cursor.execute(
            'SELECT query_id, state, resource_group_id, started = "end", planning_time_ms, '
            "queued_time_ms, error_code FROM system.runtime.queries WHERE source = ? AND query = ?",
            [_SOURCE, sql],
        )
        return cursor.fetchall()


def stdio(state: dict[str, Any], *, statement: int, request: float) -> Client:
    env = {
        "TRINO_HOST": "127.0.0.1",
        "TRINO_PORT": str(state["port"]),
        "TRINO_USER": state["user"],
        "TRINO_PASSWORD": state["password"],
        "TRINO_HTTP_SCHEME": "https",
        "TRINO_CA_BUNDLE": state["ca_bundle"],
        "TRINO_ACCESS_MODE": "full",
        "TRINO_SOURCE": _SOURCE,
        "TRINO_REQUEST_TIMEOUT_SECONDS": str(request),
        "TRINO_QUERY_TIMEOUT_SECONDS": str(statement),
        "NO_PROXY": "127.0.0.1,localhost",
    }
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "just_another_mcp_trino"],
        cwd=state["runtime"],
        env=env,
    )
    return Client(params, read_timeout_seconds=12, cache=None)


def payload(answer: CallToolResult) -> dict[str, Any]:
    return answer.structured_content or {}


async def open_session(client: Client) -> str:
    answer = await client.call_tool("open_session", {})
    handle = payload(answer).get("session_id")
    require(
        "open_managed_session", not answer.is_error and isinstance(handle, str) and bool(handle)
    )
    return handle


async def close_session(client: Client, handle: str) -> None:
    answer = await client.call_tool("close_session", {"session_id": handle})
    require("close_managed_session", not answer.is_error and payload(answer) == {"closed": True})


async def execute(client: Client, sql: str, handle: str) -> CallToolResult:
    return await client.call_tool("execute", {"sql": sql, "session_id": handle})


async def case(
    state: dict[str, Any], *, statement: int, request: float, expected: set[str]
) -> dict[str, Any]:
    sql = f"SELECT 123 AS mcp_deadline_{secrets.token_hex(12)}"
    async with stdio(state, statement=statement, request=request) as client:
        handle = await open_session(client)
        control = await execute(client, "SELECT 99", handle)
        require(
            "control_before_deadline",
            not control.is_error and payload(control).get("rows") == [[99]],
        )

        async def timed() -> tuple[CallToolResult, float]:
            start = monotonic()
            result = await execute(client, sql, handle)
            return result, monotonic() - start

        work = asyncio.create_task(timed())
        observed_queued = False
        while not work.done():
            rows = await asyncio.to_thread(audit, state, sql)
            observed_queued |= any(row[1] == "QUEUED" for row in rows)
            if observed_queued:
                break
            await asyncio.sleep(0.03)
        answer, elapsed = await work
        result = payload(answer)
        name = result.get("error_name")
        require("deadline_has_expected_category", answer.is_error and name in expected)
        window = min(request, statement)
        # Allow one bounded cleanup request and normal scheduling jitter.
        require("deadline_is_bounded", 0.6 * window <= elapsed <= window + 2.5)

        # A local timeout retires the lease following submission; a native
        # terminal query error may leave it usable. Neither can leave it busy.
        control = await execute(client, "SELECT 99", handle)
        if name == "EXCEEDED_TIME_LIMIT":
            require(
                "native_terminal_lease_reusable",
                not control.is_error and payload(control).get("rows") == [[99]],
            )
            await close_session(client, handle)
            lease = "reused"
        else:
            require(
                "local_timeout_lease_retired",
                control.is_error and payload(control).get("message") == _STALE,
            )
            lease = "retired"
        independent = await open_session(client)
        control = await execute(client, "SELECT 100", independent)
        require(
            "independent_managed_control",
            not control.is_error and payload(control).get("rows") == [[100]],
        )
        await close_session(client, independent)

    deadline = monotonic() + statement + 2
    while True:
        rows = await asyncio.to_thread(audit, state, sql)
        require("query_submitted_exactly_once", len(rows) == 1)
        query_id, final_state, group, terminal_backfill, planning_ms, queued_ms, code = rows[0]
        if final_state == "FAILED" or monotonic() >= deadline:
            break
        await asyncio.sleep(0.08)
    require("deadline_query_left_queue", final_state == "FAILED" and group == [_GROUP])
    # Trino's QueryStateTimer.endQuery backfills the start timestamp even
    # for a failure in queue. It equals end for a query never dispatched.
    require(
        "deadline_query_never_executed",
        terminal_backfill is True and planning_ms == 0 and queued_ms > 0,
    )
    require("coordinator_failure_known", code in {"EXCEEDED_TIME_LIMIT", "USER_CANCELED"})
    returned_id = result.get("query_id")
    require("returned_query_id_matches_audit", returned_id is None or returned_id == query_id)
    # Polling can miss the shorter request case; elapsed coordinator queue time
    # and zero planning independently show it did not leave the paused group.
    if request >= statement:
        require("overall_timeout_observed_queued", observed_queued)
    return {
        "request_timeout_seconds": request,
        "query_timeout_seconds": statement,
        "mcp_wall_seconds": round(elapsed, 3),
        "mcp_error_name": name,
        "mcp_query_id_matches": returned_id == query_id,
        "coordinator_observed_queued": observed_queued,
        "coordinator_queue_ms": queued_ms,
        "coordinator_final_state": final_state,
        "coordinator_error": code,
        "coordinator_planning_ms": planning_ms,
        "terminal_backfilled_start_equals_end": terminal_backfill,
        "submitted": 1,
        "managed_lease": lease,
        "independent_control": "passed",
    }


async def verify(state: dict[str, Any]) -> dict[str, Any]:
    overall = await case(
        state, statement=2, request=5, expected={"TRINO_QUERY_TIMEOUT", "EXCEEDED_TIME_LIMIT"}
    )
    per_request = await case(state, statement=6, request=0.45, expected={"TRINO_REQUEST_TIMEOUT"})
    return {"overall_query_budget": overall, "per_http_request_budget": per_request}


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
            up(runtime, args.docker_host)
            print("Trino 484 deadline fixture ready")
        elif args.action == "down":
            own_state(runtime)
            down(runtime)
            print("Owned deadline fixture removed")
        else:
            state = own_state(runtime)
            proof = check(state)
            report = {
                "trino_version": proof["server_version"],
                "trino_driver": version("trino"),
                "transport": "MCP stdio, verified HTTPS Basic",
                "queue_hard_concurrency_limit": 0,
                "sql_writes": 0,
                "cases": asyncio.run(verify(state)),
            }
            args.output.write_text(json.dumps(report, indent=2) + "\n")
            print(json.dumps(report, indent=2))
    except Exception as error:
        print(f"Deadline probe failed: {failure_label(error)}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

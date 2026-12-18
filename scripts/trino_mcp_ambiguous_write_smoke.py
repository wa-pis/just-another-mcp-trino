"""Verify lost client responses after real writes on an owned Trino 484.

Run up --docker-host unix:///path/to/local.sock, verify, then down with one
runtime directory. The pinned Trino image must already exist in that engine.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import secrets
import sys
from contextlib import closing
from datetime import UTC, datetime
from hashlib import blake2s
from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from typing import Any
from unittest.mock import patch

import trino.client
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
from requests import PreparedRequest, Response
from requests.adapters import HTTPAdapter
from requests.exceptions import ConnectionError
from trino_mcp_session_state_smoke import CheckFailed, failure_label

_ROOT = Path(__file__).resolve().parents[1]
_RUNTIME = _ROOT / ".local/ambiguous-write-64-probe"
_OUTPUT = _ROOT / "docs/evidence/ambiguous-write-trino-484.json"
_PROFILE = "ambiguous-write"
_SOURCE = "mcp-ambiguous-write-probe"
_FIELDS = {"message", "error_name", "error_code", "query_id", "outcome"}
_TERMINAL_RECEIPTS = ("autocommit_insert", "transaction_commit")


def require(label: str, ok: bool) -> None:
    if not ok:
        raise CheckFailed(label)


def own_state(runtime: Path) -> dict[str, Any]:
    state = read_state(runtime)
    require("ambiguous_write_fixture_profile", state.get("profile") == _PROFILE)
    return state


def up(runtime: Path, docker_host: str) -> None:
    validate_docker_host(docker_host)
    identity = secrets.token_hex(8)
    state = {
        "version": STATE_VERSION,
        "profile": _PROFILE,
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
    (runtime / "etc/catalog/hive.properties").write_text(
        "connector.name=hive\n"
        "hive.metastore=file\n"
        "hive.metastore.catalog.dir=local:///warehouse\n"
        "hive.single-statement-writes=false\n"
        "fs.local.enabled=true\n"
        "local.location=/hive-fixture\n"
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
        "--tmpfs",
        "/hive-fixture:rw,size=64m,mode=1777",
        "--memory",
        "1536m",
        "--cpus",
        "2",
        IMAGE,
    )
    await_ready(state, 90)
    require("hive_catalog_loaded", "hive" in check(state)["catalogs"])


def probe_schema(state: dict[str, Any], receipts: Path) -> str:
    # Each invocation uses different SQL, even when reusing one healthy fixture.
    suffix = blake2s(os.fsencode(receipts.name), digest_size=8).hexdigest()
    return f"{state['namespace']}_{suffix}"


def watched_statements(schema: str) -> dict[str, str]:
    return {
        f"INSERT INTO hive.{schema}.events VALUES (1)": "autocommit_insert",
        f"COMMIT /* {schema} */": "transaction_commit",
    }


def run_fault_child() -> int:
    """Discard a real successful response before the MCP server observes it."""
    from just_another_mcp_trino.cli import main as mcp_main

    runtime = Path.cwd().resolve()
    state = own_state(runtime)
    require(
        "fault_child_configuration",
        os.environ.get("TRINO_HOST") == "127.0.0.1"
        and os.environ.get("TRINO_PORT") == str(state["port"])
        and os.environ.get("TRINO_HTTP_SCHEME") == "https"
        and os.environ.get("TRINO_CA_BUNDLE") == state["ca_bundle"],
    )
    receipts = Path(os.environ["MCP_PROBE_RECEIPT_DIR"]).resolve()
    require("fault_receipts_inside_owned_runtime", receipts.parent == runtime)
    origin = f"https://127.0.0.1:{state['port']}"
    targets = watched_statements(probe_schema(state, receipts))
    paths: dict[str, str] = {}
    original_send = HTTPAdapter.send

    def send(adapter: HTTPAdapter, request: PreparedRequest, *args: Any, **kwargs: Any) -> Response:
        url = request.url or ""
        label = None
        if (
            request.method == "POST"
            and url == f"{origin}/v1/statement"
            and request.headers.get("X-Trino-Source") == _SOURCE
        ):
            body = request.body
            if isinstance(body, bytes):
                body = body.decode("utf-8")
            if isinstance(body, str):
                label = targets.get(body)
                if label is not None:
                    write_private(receipts / f"{label}-{secrets.token_hex(8)}.post", "")
        elif request.method == "GET" and url.startswith(f"{origin}/v1/statement/"):
            label = paths.pop(url, None)

        # The response, bytes, TLS and authentication are all native Trino.
        response = original_send(adapter, request, *args, **kwargs)
        if label not in _TERMINAL_RECEIPTS or response.status_code != 200:
            return response
        payload = response.json()
        next_uri = payload.get("nextUri")
        if isinstance(next_uri, str):
            paths[next_uri] = label
        elif payload.get("stats", {}).get("state") == "FINISHED" and not payload.get("error"):
            write_private(
                receipts / f"{label}.json",
                json.dumps(
                    {
                        "query_id": payload["id"],
                        "method": request.method,
                        "state": "FINISHED",
                        "cleared_transaction": bool(
                            response.headers.get("X-Trino-Clear-Transaction-Id")
                        ),
                    }
                ),
            )
            response.close()
            raise ConnectionError("Test adapter withheld the terminal response.")
        return response

    with patch.object(HTTPAdapter, "send", send):
        return mcp_main([])


class Probe:
    def __init__(self, state: dict[str, Any], receipts: Path) -> None:
        self.state = state
        self.receipts = receipts
        self.schema = probe_schema(state, receipts)
        self.table = f"hive.{self.schema}.events"
        self.autocommit_insert, self.commit = watched_statements(self.schema)
        self.transaction_insert = f"INSERT INTO {self.table} VALUES (2)"
        self.checked: list[str] = []
        self.evidence: dict[str, dict[str, Any]] = {}

    def record(self, label: str, ok: bool) -> None:
        require(label, ok)
        self.checked.append(label)

    def direct(self, sql: str, parameters: list[Any] | None = None) -> list[list[Any]]:
        with closing(connection(self.state)) as conn, closing(conn.cursor()) as cursor:
            cursor.execute(sql, parameters)
            return cursor.fetchall()

    def schema_absent(self) -> bool:
        return not self.direct(
            "SELECT schema_name FROM hive.information_schema.schemata WHERE schema_name = ?",
            [self.schema],
        )

    def rows(self) -> list[list[Any]]:
        return self.direct(f"SELECT id FROM {self.table} ORDER BY id")

    def explicit_transactions(self) -> list[list[Any]]:
        return self.direct(
            "SELECT transaction_id FROM system.runtime.transactions WHERE NOT auto_commit_context"
        )

    def stdio(self) -> Client:
        state = self.state
        env = {
            "TRINO_HOST": "127.0.0.1",
            "TRINO_PORT": str(state["port"]),
            "TRINO_USER": state["user"],
            "TRINO_PASSWORD": state["password"],
            "TRINO_HTTP_SCHEME": "https",
            "TRINO_CA_BUNDLE": state["ca_bundle"],
            "TRINO_REQUEST_TIMEOUT_SECONDS": "8",
            "TRINO_QUERY_TIMEOUT_SECONDS": "20",
            "TRINO_ACCESS_MODE": "full",
            "TRINO_SOURCE": _SOURCE,
            "NO_PROXY": "127.0.0.1,localhost",
            "MCP_PROBE_RECEIPT_DIR": str(self.receipts),
        }
        parameters = StdioServerParameters(
            command=sys.executable,
            args=[str(Path(__file__).resolve()), "fault-child"],
            cwd=state["runtime"],
            env=env,
        )
        return Client(parameters, read_timeout_seconds=25, cache=None)

    @staticmethod
    async def execute(client: Client, sql: str, session_id: str | None = None) -> CallToolResult:
        arguments = {"sql": sql}
        if session_id is not None:
            arguments["session_id"] = session_id
        return await client.call_tool("execute", arguments)

    def finished(
        self, label: str, result: CallToolResult, rows: list[list[Any]] | None = None
    ) -> dict[str, Any]:
        data = result.structured_content or {}
        self.record(label, not result.is_error and data.get("completion") == "completed")
        if rows is not None:
            self.record(f"{label}_rows", data.get("rows") == rows)
        return data

    def lost(self, label: str, sql: str, result: CallToolResult) -> None:
        details = result.structured_content or {}
        self.record(f"{label}_structured_error", result.is_error and set(details) == _FIELDS)
        self.record(
            f"{label}_outcome_unknown",
            details.get("error_name") == "TRINO_RESPONSE_LOST"
            and details.get("error_code") is None
            and details.get("outcome") == "outcome_unknown",
        )
        message = details.get("message", "").casefold()
        self.record(
            f"{label}_no_false_rollback_claim",
            "outcome was not confirmed" in message
            and "automatic retry is unsafe" in message
            and "rolled back" not in message
            and "no changes" not in message,
        )
        receipt_path = self.receipts / f"{label}.json"
        self.record(f"{label}_fault_injected", receipt_path.is_file())
        receipt = json.loads(receipt_path.read_text())
        self.record(
            f"{label}_real_terminal_get_hidden",
            receipt["method"] == "GET" and receipt["state"] == "FINISHED",
        )
        query_id = receipt["query_id"]
        self.record(
            f"{label}_mcp_has_known_query_id", bool(query_id) and details["query_id"] == query_id
        )
        upstream = self.direct(
            "SELECT query_id, state, error_code FROM system.runtime.queries "
            "WHERE source = ? AND query = ?",
            [_SOURCE, sql],
        )
        self.record(
            f"{label}_single_finished_submission", upstream == [[query_id, "FINISHED", None]]
        )
        if label == "transaction_commit":
            self.record(f"{label}_real_clear_header_hidden", receipt["cleared_transaction"] is True)
        self.evidence[label] = {
            "coordinator_submissions": len(upstream),
            "coordinator_state": "FINISHED",
            "terminal_response_hidden_after_method": receipt["method"],
            "real_clear_transaction_header_hidden": receipt["cleared_transaction"],
            "is_error": result.is_error,
            "error_name": details["error_name"],
            "outcome": details["outcome"],
            "query_id_matches_coordinator": True,
        }

    async def run(self) -> None:
        async with self.stdio() as client:
            self.lost(
                "autocommit_insert",
                self.autocommit_insert,
                await self.execute(client, self.autocommit_insert),
            )
            self.record("autocommit_row_read_independently", self.rows() == [[1]])
            self.evidence["autocommit_insert"]["independent_visible_row_count"] = 1

            opened = await client.call_tool("open_session", {})
            session_id = (opened.structured_content or {}).get("session_id")
            self.record("managed_handle_open", not opened.is_error and isinstance(session_id, str))
            assert isinstance(session_id, str)
            started = await self.execute(client, "START TRANSACTION", session_id)
            self.finished("managed_transaction_started", started)
            self.record("one_explicit_transaction_seen", len(self.explicit_transactions()) == 1)
            staged = await self.execute(client, self.transaction_insert, session_id)
            insert_data = self.finished("managed_insert_staged", staged)
            self.record("managed_insert_affected_one_row", insert_data.get("update_count") == 1)
            self.record("staged_row_not_visible_to_auditor", self.rows() == [[1]])

            result = await self.execute(client, self.commit, session_id)
            self.lost("transaction_commit", self.commit, result)
            self.record("committed_row_read_independently", self.rows() == [[1], [2]])
            self.record("no_explicit_transaction_after_commit", not self.explicit_transactions())
            self.evidence["transaction_commit"]["independent_visible_row_count_before"] = 1
            self.evidence["transaction_commit"]["independent_visible_row_count_after"] = 2
            stale = await self.execute(client, "SELECT 99", session_id)
            self.record(
                "uncertain_handle_retired",
                stale.is_error
                and "unavailable session_id" in (stale.structured_content or {}).get("message", ""),
            )
            control = await self.execute(client, f"SELECT id FROM {self.table} ORDER BY id")
            self.finished("unaffected_stateless_control", control, [[1], [2]])
        for label in _TERMINAL_RECEIPTS:
            posts = len(list(self.receipts.glob(f"{label}-*.post")))
            self.record(f"{label}_exactly_one_http_post", posts == 1)
            self.evidence[label]["http_post_count"] = posts

    def verify(self) -> None:
        self.record("fresh_owned_schema", self.schema_absent())
        try:
            self.direct(f"CREATE SCHEMA hive.{self.schema}")
            self.direct(f"CREATE TABLE {self.table} (id bigint)")
            self.record("fresh_owned_table_empty", not self.rows())
            asyncio.run(self.run())
        finally:
            self.direct(f"DROP TABLE IF EXISTS {self.table}")
            self.direct(f"DROP SCHEMA IF EXISTS hive.{self.schema}")
            self.record("owned_schema_removed", self.schema_absent())

    def report(self, fixture: dict[str, Any], output: Path) -> None:
        result = {
            "task": "6.4",
            "checked_at_utc": datetime.now(UTC).isoformat(),
            "status": "verified-live",
            "trino_version": fixture["server_version"],
            "driver_version": version("trino"),
            "mcp_version": version("mcp"),
            "environment": "disposable Trino; loopback HTTPS Basic; Hive file metastore on tmpfs",
            "execution_boundary": "public MCP stdio; fault at child requests adapter",
            "cases": self.evidence,
            "checks": self.checked,
        }
        encoded = json.dumps(result, indent=2) + "\n"
        self.record(
            "report_contains_no_runtime_secrets",
            all(
                value not in encoded
                for value in (
                    self.state["password"],
                    self.state["user"],
                    self.state["namespace"],
                    self.state["ca_bundle"],
                    self.state["container"],
                    fixture["endpoint"],
                    *(
                        json.loads(path.read_text())["query_id"]
                        for path in self.receipts.glob("*.json")
                    ),
                )
            ),
        )
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(result, indent=2) + "\n")


def main() -> int:
    # Both processes address only the owned loopback fixture. Requests can
    # inherit system proxy settings and Trino caches SOCKS_PROXY at import.
    for name in tuple(os.environ):
        if name.lower().endswith("_proxy"):
            del os.environ[name]
    os.environ["NO_PROXY"] = "*"
    trino.client.PROXIES.clear()

    if sys.argv[1:] == ["fault-child"]:
        return run_fault_child()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime-dir", type=Path, default=_RUNTIME)
    parser.add_argument("--docker-host", default="unix:///var/run/docker.sock")
    parser.add_argument("--output", type=Path, default=_OUTPUT)
    parser.add_argument("command", choices=["up", "verify", "down"])
    args = parser.parse_args()
    runtime = args.runtime_dir.resolve()
    try:
        if args.command == "up":
            up(runtime, args.docker_host)
        elif args.command == "verify":
            state = own_state(runtime)
            fixture = check(state)
            require("hive_catalog_loaded", "hive" in fixture["catalogs"])
            started = monotonic()
            with TemporaryDirectory(dir=runtime) as receipt_dir:
                probe = Probe(state, Path(receipt_dir))
                probe.verify()
                probe.report(fixture, args.output)
            print(
                f"Ambiguous write: {len(probe.checked)}/{len(probe.checked)} "
                f"live checks passed in {monotonic() - started:.2f} s"
            )
        else:
            own_state(runtime)
            down(runtime)
    except Exception as error:
        print(f"Ambiguous write fixture failed: {failure_label(error)}")
        return 1
    print(f"Ambiguous write fixture {args.command}: OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

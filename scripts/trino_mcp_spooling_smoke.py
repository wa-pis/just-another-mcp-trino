"""Probe real Trino 484 direct and spooled results using private local S3 storage.

Preload trinodb/trino:484 and chrislusf/seaweedfs:4.58 (digest below) into the same local Docker
engine. Pass its explicit unix socket to `up`, then use `verify` and `down` with
the same --runtime-dir. `wire` runs coordinator-only checks while developing.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import re
import secrets
import shutil
import sys
from collections import Counter
from contextlib import closing
from importlib.metadata import version
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import requests
from local_trino import (
    IMAGE,
    LABEL,
    STATE_VERSION,
    await_ready,
    check,
    choose_port,
    connection,
    docker,
    generate_config,
    inspect_owned,
    read_state,
    validate_docker_host,
    write_private,
)
from mcp import Client
from mcp.client.stdio import StdioServerParameters
from mcp.types import CallToolResult
from trino_mcp_session_state_smoke import CheckFailed, failure_label

_ROOT = Path(__file__).resolve().parents[1]
_RUNTIME = _ROOT / ".local/spooling-55-probe"
_OUTPUT = _ROOT / "docs/evidence/spooling-trino-484.json"
_STORAGE_IMAGE = (
    "chrislusf/seaweedfs:4.58@"
    "sha256:f26673b1a6c7545d8b68f70513ebe07b71d2c5d1173357039e5b679bcb5ea168"
)
_QUERY_ID = re.compile(r"[0-9]{8}_[0-9]{6}_[0-9]{5}_[a-z0-9]{5}")
_ENCODINGS = ("direct", "json", "json+lz4", "json+zstd")
_ERROR_FIELDS = {"message", "error_name", "error_code", "query_id", "outcome"}
_SQL = """
SELECT orderkey, DATE '2024-02-29' AS leap_date,
       TIMESTAMP '2024-02-29 12:34:56.123456789012 UTC' AS picoseconds,
       DECIMAL '1234567890.123456789' AS precise,
       MAP(ARRAY[DATE '2024-02-29'], ARRAY[ARRAY[1, 2]]) AS nested,
       repeat('trino spool data ', 24) AS padding,
       current_timezone() AS zone
FROM tpch.tiny.orders ORDER BY orderkey LIMIT 72
""".strip()


def require(label: str, ok: bool) -> None:
    if not ok:
        raise CheckFailed(label)


def storage(state: dict[str, Any]) -> str:
    return f"mcp-spool-s3-{state['identity']}"


def network(state: dict[str, Any]) -> str:
    return f"mcp-spool-net-{state['identity']}"


def check_owned_storage(state: dict[str, Any]) -> None:
    details = json.loads(docker(state, "inspect", storage(state)))[0]
    require(
        "storage_ownership", details["Config"].get("Labels", {}).get(LABEL) == state["identity"]
    )
    require("storage_has_no_published_ports", not details["HostConfig"].get("PortBindings"))
    require(
        "storage_has_no_host_mounts", all(mount["Type"] != "bind" for mount in details["Mounts"])
    )
    require(
        "storage_in_private_network",
        set(details["NetworkSettings"]["Networks"]) == {network(state)},
    )


def spooling_state(runtime: Path) -> dict[str, Any]:
    state = read_state(runtime)
    require("spooling_fixture_profile", state.get("profile") == "spooling-smoke")
    return state


def down(runtime: Path) -> None:
    state = spooling_state(runtime)
    for name in (state["container"], storage(state)):
        if not docker(state, "ps", "-aq", "--filter", f"name=^/{name}$"):
            continue
        if name == state["container"]:
            inspect_owned(state)
        else:
            check_owned_storage(state)
        docker(state, "rm", "--force", "--volumes", name)
    net = network(state)
    if docker(state, "network", "ls", "-q", "--filter", f"name=^{net}$"):
        detail = json.loads(docker(state, "network", "inspect", net))[0]
        require("network_ownership", (detail.get("Labels") or {}).get(LABEL) == state["identity"])
        docker(state, "network", "rm", net)
    shutil.rmtree(runtime)


def up(runtime: Path, docker_host: str) -> None:
    validate_docker_host(docker_host)
    identity = secrets.token_hex(8)
    state = {
        "version": STATE_VERSION,
        "profile": "spooling-smoke",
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
    key = secrets.token_hex(12)
    secret = secrets.token_urlsafe(36)
    bucket = f"mcp-spool-{identity}"
    with (runtime / "etc/config.properties").open("a") as config:
        spool_secret = base64.b64encode(secrets.token_bytes(32)).decode("ascii")
        config.write(
            "protocol.spooling.enabled=true\n"
            f"protocol.spooling.shared-secret-key={spool_secret}\n"
            "protocol.spooling.retrieval-mode=COORDINATOR_PROXY\n"
            "protocol.spooling.initial-segment-size=1kB\n"
            "protocol.spooling.max-segment-size=8kB\n"
            "protocol.spooling.encoding.compression.threshold=1kB\n"
        )
    (runtime / "etc/spooling-manager.properties").write_text(
        "spooling-manager.name=filesystem\n"
        "fs.s3.enabled=true\n"
        f"fs.location=s3://{bucket}/\n"
        "fs.segment.encryption=false\n"  # Local Docker bridge, no TLS to object storage.
        f"s3.endpoint=http://{storage(state)}:8333/\n"
        "s3.region=us-east-1\ns3.path-style-access=true\n"
        f"s3.aws-access-key={key}\ns3.aws-secret-key={secret}\n"
    )
    storage_env = runtime / "storage.env"
    write_private(
        storage_env,
        f"AWS_ACCESS_KEY_ID={key}\nAWS_SECRET_ACCESS_KEY={secret}\nS3_BUCKET={bucket}\n",
    )
    label = f"{LABEL}={identity}"
    docker(state, "network", "create", "--label", label, network(state))
    docker(
        state,
        "run",
        "--detach",
        "--pull=never",
        "--name",
        storage(state),
        "--label",
        label,
        "--network",
        network(state),
        "--env-file",
        str(storage_env),
        "--mount",
        "type=volume,dst=/data",
        "--memory",
        "512m",
        "--cpus",
        "1",
        _STORAGE_IMAGE,
        "mini",
        "-dir=/data",
        "-ip.bind=0.0.0.0",
        "-webdav=false",
        "-admin.ui=false",
    )
    check_owned_storage(state)
    docker(
        state,
        "run",
        "--detach",
        "--pull=never",
        "--name",
        state["container"],
        "--label",
        label,
        "--network",
        network(state),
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


def is_local_https(uri: str, state: dict[str, Any]) -> bool:
    parts = urlsplit(uri)
    return (
        parts.scheme == "https"
        and parts.netloc == f"127.0.0.1:{state['port']}"
        and not parts.fragment
    )


def wire(state: dict[str, Any], encoding: str, *, term: str = "spooled") -> dict[str, Any]:
    sql = _SQL if term != "inline" else _SQL.replace("LIMIT 72", "LIMIT 2")
    counts = dict.fromkeys(("direct_pages", "inline_segments", "remote_segments", "compressed"), 0)
    url = f"https://127.0.0.1:{state['port']}/v1/statement"
    headers = {
        "X-Trino-User": state["user"],
        "X-Trino-Time-Zone": "UTC",
        "X-Trino-Session": f"spooling_inlining_enabled={'true' if term == 'inline' else 'false'}",
    }
    if encoding != "direct":
        headers["X-Trino-Query-Data-Encoding"] = encoding
    with requests.Session() as session, requests.Session() as segments:
        for client in (session, segments):
            client.trust_env = False
            client.verify = state["ca_bundle"]
        session.headers.update(headers)
        session.auth = (state["user"], state["password"])
        with session.post(url, data=sql, timeout=8, allow_redirects=False) as response:
            require("wire_statement_status", response.status_code == 200)
            payload = response.json()
        for _ in range(50):
            require("wire_query_completed_without_error", "error" not in payload)
            data = payload.get("data")
            if isinstance(data, list):
                counts["direct_pages"] += 1
            elif isinstance(data, dict):
                require("wire_negotiated_encoding", data.get("encoding") == encoding)
                for segment in data["segments"]:
                    metadata = segment["metadata"]
                    compressed = metadata.get("uncompressedSize", 0) > metadata.get(
                        "segmentSize", 0
                    )
                    counts["compressed"] += int(compressed)
                    if segment["type"] == "inline":
                        counts["inline_segments"] += 1
                        continue
                    require("wire_spooled_segment", segment["type"] == "spooled")
                    uri = segment["uri"]
                    ack = segment["ackUri"]
                    require(
                        "wire_proxy_uri",
                        is_local_https(uri, state)
                        and urlsplit(uri).path.startswith("/v1/spooled/download/"),
                    )
                    require(
                        "wire_ack_uri",
                        is_local_https(ack, state)
                        and urlsplit(ack).path.startswith("/v1/spooled/ack/"),
                    )
                    segment_headers = {
                        name: ",".join(values)
                        for name, values in segment.get("headers", {}).items()
                    }
                    with segments.get(
                        uri, headers=segment_headers, timeout=8, allow_redirects=False
                    ) as response:
                        require("wire_proxy_download_without_basic", response.status_code == 200)
                        require(
                            "wire_segment_matches_byte_count",
                            len(response.content) == metadata["segmentSize"],
                        )
                    with segments.get(
                        ack, headers=segment_headers, timeout=8, allow_redirects=False
                    ) as response:
                        require(
                            "wire_acknowledgement_without_basic", response.status_code in {200, 204}
                        )
                    counts["remote_segments"] += 1
            url = payload.get("nextUri")
            if url is None:
                break
            require(
                "wire_next_uri",
                is_local_https(url, state) and urlsplit(url).path.startswith("/v1/statement/"),
            )
            with session.get(url, timeout=8, allow_redirects=False) as response:
                require("wire_poll_status", response.status_code == 200)
                payload = response.json()
        else:
            raise CheckFailed("wire_page_limit")
    if encoding == "direct":
        require(
            "wire_direct_only",
            counts["direct_pages"] > 0
            and not counts["inline_segments"]
            and not counts["remote_segments"],
        )
    elif term == "inline":
        require("wire_inline_only", counts["inline_segments"] > 0 and not counts["remote_segments"])
    else:
        require(
            "wire_remote_only",
            counts["remote_segments"] > 0
            and not counts["inline_segments"]
            and not counts["direct_pages"],
        )
        require("wire_compression", bool(counts["compressed"]) == (encoding != "json"))
    return counts


def source(encoding: str) -> str:
    return f"mcp-spooling-smoke-{encoding}"


def stdio(state: dict[str, Any], encoding: str, *, inline: bool = False) -> Client:
    env = {
        "TRINO_HOST": "127.0.0.1",
        "TRINO_PORT": str(state["port"]),
        "TRINO_USER": state["user"],
        "TRINO_PASSWORD": state["password"],
        "TRINO_HTTP_SCHEME": "https",
        "TRINO_CA_BUNDLE": state["ca_bundle"],
        "TRINO_ACCESS_MODE": "full",
        "TRINO_RESULT_ENCODING": encoding,
        "TRINO_SOURCE": source(encoding),
        "TRINO_TIMEZONE": "UTC",
        "TRINO_SESSION_PROPERTIES": json.dumps({"spooling_inlining_enabled": str(inline).lower()}),
        "TRINO_REQUEST_TIMEOUT_SECONDS": "8",
        "TRINO_QUERY_TIMEOUT_SECONDS": "20",
        "TRINO_MAX_ROWS": "100",
        "TRINO_MAX_RESULT_BYTES": "131072",
        "NO_PROXY": "127.0.0.1,localhost",
    }
    params = StdioServerParameters(
        command=sys.executable, args=["-m", "just_another_mcp_trino"], cwd=state["runtime"], env=env
    )
    return Client(params, read_timeout_seconds=30, cache=None)


class McpCalls:
    def __init__(self) -> None:
        self.counts: Counter[str] = Counter()

    async def call(self, client: Client, tool: str, arguments: dict[str, Any]) -> CallToolResult:
        result = await client.call_tool(tool, arguments)
        self.counts[tool] += 1
        return result


async def execute(
    calls: McpCalls, client: Client, label: str, sql: str, **extra: Any
) -> dict[str, Any]:
    answer = await calls.call(client, "execute", {"sql": sql, **extra})
    if answer.is_error or not isinstance(answer.structured_content, dict):
        raise CheckFailed(label)
    result = answer.structured_content
    if result.get("status") == "error" or result.get("error"):
        category = (result.get("error") or {}).get("error_name")
        known = {"RESULT_ENCODING_ERROR", "PERMISSION_DENIED", "SYNTAX_ERROR", "NOT_SUPPORTED"}
        raise CheckFailed(f"{label}_{category}" if category in known else label)
    return result


def signature(result: dict[str, Any]) -> tuple[Any, Any]:
    return result["columns"], result["rows"]


def audit_encoding(state: dict[str, Any], result: dict[str, Any], encoding: str) -> str:
    query_id = result.get("query_id")
    require("mcp_own_query_id", isinstance(query_id, str) and _QUERY_ID.fullmatch(query_id))
    with requests.Session() as session:
        session.trust_env = False
        session.verify = state["ca_bundle"]
        session.auth = (state["user"], state["password"])
        session.headers["X-Trino-User"] = state["user"]
        with session.get(
            f"https://127.0.0.1:{state['port']}/v1/query/{query_id}",
            timeout=5,
            allow_redirects=False,
        ) as response:
            require("mcp_query_audit_status", response.status_code == 200)
            query = response.json()
    require("mcp_query_audit_identity", query.get("queryId") == query_id)
    observed = query["session"].get("queryDataEncoding")
    require(
        f"mcp_{encoding}_coordinator_negotiation",
        observed == (None if encoding == "direct" else encoding),
    )
    return observed or "direct"


def audit_submission(
    state: dict[str, Any], sql: str, encoding: str, result: dict[str, Any]
) -> tuple[str, str | None]:
    query_id = result.get("query_id")
    require(
        "mcp_own_submission_id",
        isinstance(query_id, str) and _QUERY_ID.fullmatch(query_id) is not None,
    )
    with closing(connection(state)) as conn, closing(conn.cursor()) as cursor:
        cursor.execute(
            "SELECT query_id, state, error_code FROM system.runtime.queries "
            "WHERE source = ? AND query = ?",
            [source(encoding), sql],
        )
        records = cursor.fetchall()
    require("mcp_single_coordinator_submission", len(records) == 1 and records[0][0] == query_id)
    return records[0][1], records[0][2]


async def limited_cases(
    calls: McpCalls,
    client: Client,
    state: dict[str, Any],
    encoding: str,
    detailed_sql: str,
    expected: tuple[Any, Any],
) -> dict[str, Any]:
    legacy = await calls.call(client, "query", {"sql": _SQL, "max_rows": 5})
    limited = legacy.structured_content or {}
    require(
        f"{encoding}_legacy_row_limit",
        not legacy.is_error
        and signature(limited) == expected
        and limited.get("row_count") == 5
        and limited.get("truncated") is True
        and limited.get("truncation_reason") == "row_limit"
        and "completion" not in limited,
    )
    await asyncio.to_thread(audit_encoding, state, limited, encoding)

    detailed = await calls.call(client, "execute", {"sql": detailed_sql, "max_rows": 5})
    details = detailed.structured_content or {}
    if detailed.is_error:
        require(
            f"{encoding}_detailed_unconfirmed_row_limit",
            set(details) == _ERROR_FIELDS
            and details.get("error_name") == "TRINO_RESULT_INCOMPLETE"
            and details.get("error_code") is None
            and details.get("outcome") == "outcome_unknown",
        )
        branch = "TRINO_RESULT_INCOMPLETE"
    else:
        require(
            f"{encoding}_detailed_completed_row_limit",
            signature(details) == expected
            and details.get("row_count") == 5
            and details.get("truncated") is True
            and details.get("truncation_reason") == "row_limit"
            and details.get("completion") == "completed",
        )
        branch = "completed_truncated"
    await asyncio.to_thread(audit_encoding, state, details, encoding)
    await asyncio.to_thread(audit_submission, state, detailed_sql, encoding, details)
    return {
        "legacy_prefix_rows": 5,
        "detailed": branch,
        "detailed_query_id_matches": True,
        "detailed_coordinator_submissions": 1,
    }


async def native_error(
    calls: McpCalls, client: Client, state: dict[str, Any], encoding: str, sql: str
) -> dict[str, Any]:
    answer = await calls.call(client, "execute", {"sql": sql})
    details = answer.structured_content or {}
    require(
        f"{encoding}_native_error",
        answer.is_error
        and set(details) == _ERROR_FIELDS
        and details.get("error_name") == "TABLE_NOT_FOUND"
        and type(details.get("error_code")) is int
        and details.get("outcome") is None,
    )
    upstream = await asyncio.to_thread(audit_submission, state, sql, encoding, details)
    require(f"{encoding}_native_error_coordinator", upstream == ("FAILED", "TABLE_NOT_FOUND"))
    return {
        "error_name": details["error_name"],
        "error_code": details["error_code"],
        "outcome": details["outcome"],
        "query_id_matches_coordinator": True,
        "coordinator_submissions": 1,
    }


async def mcp_cases(state: dict[str, Any], calls: McpCalls) -> dict[str, Any]:
    evidence: dict[str, Any] = {}
    baseline = None
    baseline_error = None
    marker = secrets.token_hex(8)
    missing_sql = f"SELECT * FROM tpch.tiny.mcp_spool_missing_{marker}"
    detailed_limit_sql = f"{_SQL} /* mcp_spool_limit_{marker} */"
    for encoding in _ENCODINGS:
        async with stdio(state, encoding) as client:
            result = await execute(calls, client, f"{encoding}_execute", _SQL)
            negotiated = await asyncio.to_thread(audit_encoding, state, result, encoding)
            columns, rows = signature(result)
            require(f"{encoding}_complete", len(rows) == 72 and result.get("truncated") is False)
            require(f"{encoding}_picosecond_value", "123456789012" in rows[0][2])
            require(
                f"{encoding}_typed_values",
                rows[0][1] == "2024-02-29" and rows[0][3] == "1234567890.123456789",
            )
            require(f"{encoding}_initial_timezone", rows[0][-1] == "UTC")
            if baseline is None:
                baseline = columns, rows
            require(f"{encoding}_equivalence", baseline == (columns, rows))
            limits = await limited_cases(
                calls, client, state, encoding, detailed_limit_sql, (columns, rows[:5])
            )
            missing = await native_error(calls, client, state, encoding, missing_sql)
            if baseline_error is None:
                baseline_error = missing
            require(f"{encoding}_native_error_parity", missing == baseline_error)
            opened = await calls.call(client, "open_session", {})
            handle = (opened.structured_content or {}).get("session_id")
            require(f"{encoding}_managed_session", not opened.is_error and isinstance(handle, str))
            await execute(
                calls,
                client,
                f"{encoding}_set_timezone",
                "SET TIME ZONE 'Asia/Tokyo'",
                session_id=handle,
            )
            managed = await execute(
                calls, client, f"{encoding}_managed_execute", _SQL, session_id=handle
            )
            await asyncio.to_thread(audit_encoding, state, managed, encoding)
            require(
                f"{encoding}_managed_state",
                signature(managed) == (columns, [row[:-1] + ["Asia/Tokyo"] for row in rows]),
            )
            closed = await calls.call(client, "close_session", {"session_id": handle})
            require(
                f"{encoding}_session_closed",
                not closed.is_error and closed.structured_content == {"closed": True},
            )
        evidence[encoding] = {
            "rows": 72,
            "columns": len(columns),
            "identical_to_direct": True,
            "coordinator_audited_encoding": negotiated,
            "row_limits": limits,
            "native_missing_table_error": missing,
            "managed_timezone_retained": True,
        }
        if encoding != "direct":
            async with stdio(state, encoding, inline=True) as client:
                result = await execute(
                    calls, client, f"{encoding}_inline", _SQL.replace("LIMIT 72", "LIMIT 2")
                )
                await asyncio.to_thread(audit_encoding, state, result, encoding)
                require(
                    f"{encoding}_inline_equivalence",
                    signature(result) == (columns, rows[:2]) and result.get("truncated") is False,
                )
            evidence[encoding]["inline_rows"] = 2
    return evidence


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("up", "wire", "verify", "down"))
    parser.add_argument("--runtime-dir", type=Path, default=_RUNTIME)
    parser.add_argument("--docker-host", default="unix:///var/run/docker.sock")
    parser.add_argument("--output", type=Path, default=_OUTPUT)
    args = parser.parse_args()
    runtime = args.runtime_dir.resolve()
    try:
        if args.action == "up":
            up(runtime, args.docker_host)
            print("Spooling Trino 484 fixture ready")
        elif args.action == "down":
            down(runtime)
            print("Owned spooling fixture removed")
        else:
            state = spooling_state(runtime)
            proof = check(state)
            check_owned_storage(state)
            report = {
                "trino_version": proof["server_version"],
                "trino_image": proof["image"],
                "trino_driver": version("trino"),
                "storage_image": _STORAGE_IMAGE,
                "retrieval_mode": "COORDINATOR_PROXY",
                "coordinator_tls_verified": True,
                "coordinator_sql_auth": "Basic",
                "local_storage_segment_encryption": False,
                "wire": {encoding: wire(state, encoding) for encoding in _ENCODINGS},
                "inline_wire": {
                    encoding: wire(state, encoding, term="inline") for encoding in _ENCODINGS[1:]
                },
            }
            if args.action == "verify":
                calls = McpCalls()
                report["mcp_stdio"] = asyncio.run(mcp_cases(state, calls))
                report["mcp_stdio_calls"] = {"total": calls.counts.total(), "by_tool": calls.counts}
                args.output.write_text(json.dumps(report, indent=2) + "\n")
            print(json.dumps(report, indent=2))
    except Exception as error:
        # Never print an upstream exception, URL, response body or fixture state.
        label = failure_label(error)
        print(f"Spooling probe failed: {label}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

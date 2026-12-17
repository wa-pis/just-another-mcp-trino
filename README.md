# just-another-mcp-trino

A small Python MCP server for exploring Trino and running queries with bounded,
structured results. Connect it to Codex, Claude Desktop, or another MCP client
over stdio. SQL access is read-only by default.

## Run locally

Requires Python 3.11+, [uv](https://docs.astral.sh/uv/), and access to a Trino
coordinator.

```sh
uv sync
cp .env.example .env
```

Edit `.env` with your coordinator hostname and username, then run:

```sh
uv run just-another-mcp-trino --env-file .env
```

This command starts an MCP stdio process; it waits for an MCP client rather than
opening an interactive SQL prompt. Configuration is validated at startup and
the connection is opened when a tool runs. Dotenv files are loaded only when
passed explicitly; environment variables take precedence.

The server supports Basic authentication, JWT, client certificates, OAuth2,
Kerberos, GSSAPI, and connections without authentication. Authenticated
connections require HTTPS. Use `TRINO_CA_BUNDLE` to trust a private certificate
authority.

## Connect an MCP client

Replace the example paths with absolute paths on your machine.

Codex (`~/.codex/config.toml`):

```toml
[mcp_servers.trino]
command = "uv"
args = ["--directory", "/absolute/path/just-another-mcp-trino", "run", "just-another-mcp-trino", "--env-file", "/absolute/path/just-another-mcp-trino/.env"]
```

Clients using `mcpServers`, including Claude Desktop:

```json
{
  "mcpServers": {
    "trino": {
      "command": "uv",
      "args": [
        "--directory",
        "/absolute/path/just-another-mcp-trino",
        "run",
        "just-another-mcp-trino",
        "--env-file",
        "/absolute/path/just-another-mcp-trino/.env"
      ]
    }
  }
}
```

The client must be able to find `uv`; use its absolute executable path if needed.
Only stdio is supported in this version.

## Tools

| Tool | Purpose |
| --- | --- |
| `list_catalogs()` | List available catalogs. |
| `list_schemas(catalog)` | List schemas in a catalog. |
| `list_tables(catalog, schema)` | List tables and views in a schema. |
| `describe_table(catalog, schema, table)` | Inspect column names, types, and comments. |
| `query(sql, max_rows=100)` | Run one supported query and return at most the requested number of rows. |
| `explain(sql)` | Get a query plan without executing the query. |
| `execute(sql, parameters?, session_id?, max_rows?)` | Run one statement under the startup policy, optionally reusing a managed session. |
| `open_session(catalog?, schema?, timezone?, session_properties?)` | Set an initial context for later `execute` calls and return a `session_id`. |
| `close_session(session_id)` | Invalidate a managed session and roll back a known open transaction. |
| `get_capabilities()` | Inspect access mode, limits and tested versions without contacting Trino. |

Results contain column definitions and row arrays, alongside `truncated`,
`query_id`, and query statistics. Separate columns and rows preserve duplicate
column names. Check `truncated` before treating a result as complete. Discovery
and explain results have the same limits as query results.

Decimals use strings to preserve precision. Dates, times, timestamps, and
intervals keep Trino's textual values without converting through Python
`date` or `datetime`. This preserves dates outside Python's range and all 12
fractional digits of `TIME(12)` and `TIMESTAMP(12)`, including nested values.
Timestamps use `T` between the date and time; zoned timestamps retain Trino's
zone suffix, such as ` UTC`, ` Europe/Paris`, or ` +01:00`.

For example, `TIMESTAMP '2024-01-02 03:04:05.123456789012'` becomes
`"2024-01-02T03:04:05.123456789012"`. Fractions retain the declared precision:
`TIMESTAMP(3)` uses `.123`, not Python's padded `.123000`.

Binary values use `{"base64": "..."}`. Maps with non-character SQL keys use
`{"entries": [[key, value], ...]}`, including date and decimal keys whose JSON
values are strings. Arrays and row fields retain their order and null values,
including duplicate or quoted field names. On Trino 484, interval precision and
qualifiers are negotiated with `PARAMETRIC_INTERVAL` before raw conversion.
See the [result codecs and precision contract](docs/result-codecs.md) for details.

Read tools and `execute` without a session use a fresh connection per call.
`execute` with a `session_id` reuses that session's connection and opens a new
cursor for each statement. An overlapping `execute` or `close_session` for a
busy session fails immediately. Sessions expire after an idle timeout or a
maximum lifetime; expiry lets an active statement finish. Fetching stops at
the row or response-size limit and unfinished queries are cancelled. Requests
use no automatic retry after a transport failure. In OAuth2 mode, the driver
can resend a request once after the coordinator rejects it with a supported
HTTP 401 login challenge, for example when a cached token expires.

## Configuration

| Environment variable | Default | Description |
| --- | --- | --- |
| `TRINO_HOST` | Required | Bare hostname or IP address, without scheme, port, or path. |
| `TRINO_USER` | Required | Trino session username, even when authentication is disabled. |
| `TRINO_AUTH_MODE` | Inferred | `none`, `basic`, `jwt`, `certificate`, `oauth2`, `kerberos`, or `gssapi`. With no explicit mode, the server selects Basic when `TRINO_PASSWORD` is set and `none` otherwise. |
| `TRINO_AUTH_USER` | `TRINO_USER` | Optional login for Basic authentication when it differs from the Trino session username. |
| `TRINO_PASSWORD` | Unset | Required for Basic authentication. |
| `TRINO_JWT_TOKEN` | Unset | Required for `jwt`; the token to send as a bearer credential. |
| `TRINO_CLIENT_CERT` | Unset | Path to the client certificate in PEM format; required for `certificate`. |
| `TRINO_CLIENT_KEY` | Unset | Path to the unencrypted client private key in PEM format; required for `certificate`. |
| `TRINO_OAUTH2_OPEN_BROWSER` | `false` | Allow the local browser to open when a query receives an OAuth2 login challenge. Applies only to `oauth2`. |
| `TRINO_KERBEROS_PRINCIPAL` | Unset | Optional client principal in the native ticket cache. |
| `TRINO_KERBEROS_SERVICE_NAME` | `HTTP` | Service name from the coordinator's Kerberos principal. |
| `TRINO_KERBEROS_HOSTNAME_OVERRIDE` | Unset | Host component of the service principal when it differs from `TRINO_HOST`. GSSAPI uses this value or `TRINO_HOST`. |
| `TRINO_KERBEROS_MUTUAL_AUTHENTICATION` | `optional` | `required`, `optional`, or `disabled`. TLS verification stays enabled in all three modes. |
| `TRINO_KERBEROS_FORCE_PREEMPTIVE` | `false` | Send a Negotiate token on the initial request without waiting for a challenge. |
| `TRINO_KERBEROS_DELEGATE` | `false` | Allow the coordinator to receive delegated Kerberos credentials. |
| `TRINO_HTTP_SCHEME` | `https` | `https` or `http`; authentication and extra credentials require HTTPS. |
| `TRINO_PORT` | `443` | Coordinator port. Set explicitly when using HTTP. |
| `TRINO_CATALOG` | Unset | Default catalog for unqualified SQL names. |
| `TRINO_SCHEMA` | Unset | Default schema for unqualified SQL names. Requires a configured catalog or a `catalog` argument to `open_session`. |
| `TRINO_CA_BUNDLE` | Unset | Path to an existing CA bundle; requires HTTPS. |
| `TRINO_RESULT_ENCODING` | `direct` | `direct`, `json`, `json+lz4`, or `json+zstd`. Set a spooled encoding only when the coordinator supports it. |
| `TRINO_SPOOLING_ALLOWED_ORIGINS` | `[]` | JSON array of trusted HTTPS origins for segments served outside the coordinator; include a port if it differs from 443. |
| `TRINO_SOURCE` | `just-another-mcp-trino` | Source label for queries sent to Trino. |
| `TRINO_ROLES` | `{}` | JSON object mapping `system` or a catalog to a bare role name or the uppercase selectors `ALL` and `NONE`. |
| `TRINO_CLIENT_TAGS` | `[]` | JSON array of client tags. Trino can use these for resource group selection. |
| `TRINO_SESSION_PROPERTIES` | `{}` | JSON object with string property names and values. |
| `TRINO_TIMEZONE` | `UTC` | IANA time zone name available to Python. |
| `TRINO_EXTRA_CREDENTIALS` | `{}` | JSON object of connector credential names and secret string values; transmitted over HTTPS. |
| `TRINO_ACCESS_MODE` | `read-only` | Set `full` explicitly to allow native SQL writes, DDL and procedures through `execute`. |
| `TRINO_MAX_SQL_LENGTH` | `100000` | Character limit for `execute` input, from 1 to 100000. |
| `TRINO_REQUEST_TIMEOUT_SECONDS` | `30` | Budget for each HTTP request and its response. For `execute`, the remaining query budget can shorten it. |
| `TRINO_QUERY_TIMEOUT_SECONDS` | `60` | Overall `execute` budget, including local worker wait and result retrieval. Also sets Trino `query_max_run_time`, which includes coordinator queueing and planning. |
| `TRINO_MAX_ROWS` | `1000` | Maximum rows per tool result; `query` and `execute` default to the smaller of 100 and this limit. |
| `TRINO_MAX_RESULT_BYTES` | `100000` | UTF-8 byte budget for the structured result JSON. |
| `TRINO_MAX_SESSIONS` | `32` | Managed sessions per MCP server, from 1 to 1024. |
| `TRINO_MAX_SESSIONS_PER_CLIENT` | `8` | Managed sessions per MCP connection, from 1 to 1024. |
| `TRINO_SESSION_IDLE_TTL_SECONDS` | `300` | Idle timeout for a managed session, from 1 to 86400 seconds. |
| `TRINO_SESSION_MAX_LIFETIME_SECONDS` | `3600` | Maximum managed session age, from 1 to 604800 seconds. |

Set only the credentials for the selected mode. Startup validates the selected
mode and certificate files. Kerberos and GSSAPI check their dependencies and
ticket on the first Trino connection, so tool discovery still works without them.
An existing `.env` with just `TRINO_USER` and `TRINO_PASSWORD` for authentication
still selects Basic. TLS always verifies the coordinator certificate;
`TRINO_CA_BUNDLE` configures which CA to trust, separately from the client
certificate and key. The connection uses the selected mode even if a local
`.netrc` contains credentials. See [.env.example](.env.example) for mode examples.

For OAuth2, set `TRINO_AUTH_MODE=oauth2` and use a coordinator configured for
[interactive OAuth2 login](https://trino.io/docs/current/security/oauth2.html#authorization-code-flow).
If the MCP process runs on a desktop and you want to allow login in its browser,
set `TRINO_OAUTH2_OPEN_BROWSER=true`. A challenged query can open the browser;
server startup and tool discovery do not prompt for login. With the default
setting, a challenge that needs user interaction returns an error with
guidance. The OAuth2 mode has no client ID or secret settings for the client
credentials flow.

For Kerberos or GSSAPI, set `TRINO_AUTH_MODE=kerberos` or `gssapi` and use the
matching optional dependency. For example, from the checkout:

```sh
uv run --extra kerberos just-another-mcp-trino --env-file .env
```

Use `--extra gssapi` for GSSAPI. Add the same `--extra` option after `run` in
your MCP client's `uv` arguments. These modes need the native Kerberos/GSSAPI
libraries and a valid ticket in the cache visible to the MCP process. Use
[`kinit`](https://web.mit.edu/kerberos/krb5-latest/doc/user/user_commands/kinit.html)
to obtain a ticket and `klist` to inspect it. If you use custom `KRB5_CONFIG`
or `KRB5CCNAME` settings, pass them in the MCP process environment. The
`TRINO_KERBEROS_*` settings above apply to both modes. Keep mutual
authentication at `optional` when connecting directly to Trino 484: its
coordinator doesn't return a final Negotiate token. The client verifies
a mutual token if present and always verifies the TLS certificate.

For a coordinator with [Trino spooling](https://trino.io/docs/current/client/client-protocol.html#spooling-protocol)
enabled, choose a single encoding. The default `direct` does not advertise
spooling. If the coordinator responds with direct JSON, that response is
accepted without sending the SQL again. Inline and downloaded segments use
the same exact values, result limits and session state as direct JSON. The
current coordinator page is validated in full; the MCP row cap limits output
and stops fetching additional coordinator pages.
Native coordinator download and acknowledgement routes work without an
additional origin. For a separate storage host, list only its HTTPS origin,
for example `TRINO_SPOOLING_ALLOWED_ORIGINS='["https://storage.example.com"]'`.
Segment requests verify TLS with the same trust store and send only
per-segment headers, without coordinator credentials. The server rejects
segments above 32 MiB on the wire or after decoding, or a page above 64 MiB
decoded. An invalid segment returns an error; SQL is never resubmitted to
switch formats.

`execute` returns `TRINO_REQUEST_TIMEOUT` when an HTTP step times out and
`TRINO_QUERY_TIMEOUT` when the whole call exhausts its budget. If Trino
returns a terminal error first, the server preserves its native code and
query ID. A local timeout after possible submission can retire the managed
session and trigger a bounded cancellation attempt; it never resubmits SQL
or claims the statement was rolled back. In full mode the result can carry
`outcome_unknown` if execution wasn't confirmed.

Optional `.env` settings, with a placeholder for a connector secret:

```dotenv
TRINO_SOURCE=trino-analytics
TRINO_ROLES='{"system":"NONE"}'
TRINO_CLIENT_TAGS='["analytics","mcp"]'
TRINO_SESSION_PROPERTIES='{"join_distribution_type":"AUTOMATIC"}'
TRINO_TIMEZONE=Europe/Paris
# TRINO_EXTRA_CREDENTIALS='{"connector-token":"replace_me"}'
```

Each JSON map or array accepts up to 32 entries and 4096 bytes in its encoded
Trino header. The server adds its query timeout separately. `TRINO_SOURCE`,
role values and each tag accept up to 256 characters; property and credential
values accept up to 1024 characters each. Use `TRINO_QUERY_TIMEOUT_SECONDS`
and `TRINO_TIMEZONE` for `query_max_run_time` and `time_zone_id` respectively.
`open_session` overlays its explicit properties on the startup map, subject to
the same combined limit. The supported settings map to fixed Trino headers;
arbitrary HTTP headers cannot be configured.

The byte budget includes result metadata. MCP framing and a client's text
representation of the result are outside that budget. A result whose metadata
alone exceeds the budget returns an error.

For a local Trino installation without authentication, set `TRINO_AUTH_MODE=none`,
`TRINO_HTTP_SCHEME=http`, and `TRINO_PORT=8080`. Leave authentication credentials,
`TRINO_EXTRA_CREDENTIALS`, and `TRINO_CA_BUNDLE` unset.

## Query scope

The SQL guard parses the Trino dialect and permits a single `SELECT`, CTE,
set operation, or `VALUES` query. Validated SQL retains its original literal
spelling and precision; surrounding comments and trailing delimiters are removed.
The existing `query` and `explain` tools always enforce their read policy.
In the default mode, `execute` also permits recognized metadata and read plans.
In `full`, `execute` sends the original statement through the Trino driver;
the coordinator checks its grammar and permissions. Use separate calls for
separate statements. Use `open_session` to share an initial catalog, schema,
time zone or properties across `execute` calls from the same MCP connection.
With an owned `session_id` in `full`, you can run `USE`, `SET` and `RESET`
to change the session context. Trino determines which roles and identities
the connection can use. You can also use `PREPARE`, `DESCRIBE INPUT` and
`DESCRIBE OUTPUT`, `EXECUTE name USING ...` and `DEALLOCATE PREPARE` with
the same `session_id`. Use `START TRANSACTION`, `COMMIT` or `ROLLBACK` on
that session to manage a Trino transaction. An idle close, session expiry,
MCP client disconnect, or broken connection triggers one rollback attempt
for a known open transaction. If cleanup during `close_session` cannot be
confirmed, the tool returns `outcome_unknown`; the ID is still invalid.
Cleanup never commits a transaction. Do not retry a statement on another
session if `execute` reports `outcome_unknown`. See the
[MCP session contract](docs/mcp-sessions.md) for examples and limits, and the
[MCP execution contract](docs/mcp-execution.md) for parameters and errors.

Give the Trino identity only the permissions and catalogs it needs. SQL
validation cannot sandbox connector behavior or side effects from custom
functions; Trino access control determines what the identity can do.

## Development and packaging

```sh
uv run pytest
uv run ruff check .
uv run ruff format --check .
uv run mypy src
uv build
```

The project is packaged now so local installs and MCP startup are reproducible.
From the checkout, an isolated local run is also possible:

```sh
uvx --from . just-another-mcp-trino --env-file /absolute/path/to/.env
```

PyPI publication is pending. The server has been tested against a local Trino 484
with TLS, password authentication, and TPCH data. See the
[comparison with Akko](docs/comparison.md) for results and test scope.

This branch implements native SQL including DML, DDL and CALL, plus managed
sessions with context commands, named prepared statements, explicit
transactions, transaction cleanup, quotas and expiry. OpenSpec tracks the
remaining protocol work:
[proposal](openspec/changes/enable-full-trino-compatibility/proposal.md),
[design](openspec/changes/enable-full-trino-compatibility/design.md), and
[implementation tasks](openspec/changes/enable-full-trino-compatibility/tasks.md).
The 0.1.1 release predates `execute`, `get_capabilities`, `open_session` and
`close_session`.

Compatibility work is tracked in the [capability matrix](docs/compatibility-matrix.md).
The [disposable local Trino fixture](docs/local-trino.md) supports reproducible
driver probes without using a user database. See the [protocol inventory](docs/protocol-compatibility.md)
for verified driver header behavior and remaining gaps.

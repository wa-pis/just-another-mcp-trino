# Connect to Trino

To connect with a username and password, set `TRINO_HOST`, `TRINO_USER`,
and `TRINO_PASSWORD`. Enter the host without a scheme, port, or path.
The default is HTTPS on port 443, with SQL restricted to reads.

## Get started with Basic authentication

If you haven't installed the server, start with the
[step-by-step guide](getting-started.md). The commands below assume a
checkout containing the project and `uv.lock`.

For a new setup, copy the [template](../.env.example). If `.env` already
exists, open it and fill in the relevant fields.

```sh
test -e .env || (umask 077; cp .env.example .env)
uv sync --locked
```

Replace the example host and username, uncomment `TRINO_PASSWORD`, and
enter your password. A minimal file looks like this:

```dotenv
TRINO_HOST=trino.example.com
TRINO_USER=your_username
TRINO_PASSWORD=replace_with_password
```

Use this command in your MCP client:

```sh
uv run --locked just-another-mcp-trino --env-file .env
```

If the client starts in a different directory, use an absolute path to
`.env` and run the command from the project directory, or use the absolute
path to the installed `just-another-mcp-trino` executable. The server
reads `.env` only if you pass `--env-file`. You can also set `TRINO_*` variables
in the MCP process environment. If both sources set a variable, the environment
wins. Restart the server process after changing these settings. Keep secrets
outside Git.

`tools/list` and `get_capabilities` don't connect to Trino. To test the
connection, call `query` with
`{"sql":"SELECT current_user, current_catalog, current_schema"}`.
A successful response confirms login and connectivity. Trino checks access
to individual tables separately.

<a name="способ-входа-и-доверие-tls"></a>

## Authentication and TLS trust

Set only the options for the authentication method you select. If you omit
`TRINO_AUTH_MODE`, a nonempty `TRINO_PASSWORD` selects `basic`. Without a
password, the server selects `none`. Existing username-and-password files
therefore still work without an explicit mode. When switching methods, remove
the old settings from both the file and the environment.

| `TRINO_AUTH_MODE` | What to set besides `TRINO_HOST` and `TRINO_USER` |
| --- | --- |
| `none` | Nothing. For a local Trino without authentication, you can set `TRINO_HTTP_SCHEME=http` and the port, for example `8080`. |
| `basic` | `TRINO_PASSWORD`. If the Basic login differs from the Trino query user, set `TRINO_AUTH_USER`. Otherwise, the server uses `TRINO_USER`. |
| `jwt` | `TRINO_JWT_TOKEN`, without the `Bearer ` prefix or any whitespace. |
| `certificate` | `TRINO_CLIENT_CERT` and `TRINO_CLIENT_KEY`, as paths to PEM files. The key must be unencrypted. The server checks the pair at startup. |
| `oauth2` | A coordinator configured for OAuth2. `TRINO_OAUTH2_OPEN_BROWSER=true` lets the server open a local browser when a SQL request triggers a login challenge. It is off by default. |
| `kerberos` or `gssapi` | The corresponding extra, system dependencies, and a valid ticket. See the example below. |

The server verifies TLS on every HTTPS connection. If your coordinator uses
a certificate issued by a private CA, set
`TRINO_CA_BUNDLE=/absolute/path/to/ca-bundle.pem`. This bundle verifies the
coordinator's certificate. Client certificates and keys are configured
separately. Authentication modes other than `none`, extra connector credentials,
and CA bundles require `https`. You cannot turn off TLS verification.
The server uses the configured authentication method and ignores `.netrc`.

OAuth2 doesn't open a browser during tool discovery or when opening a session.
If login requires a browser and browser launches are disabled, the query
returns an error explaining why. The server doesn't accept an OAuth2 client
ID or secret for the client credentials flow.

For Kerberos, get a ticket with `kinit`, set `TRINO_AUTH_MODE=kerberos`,
and run:

```sh
uv run --locked --extra kerberos just-another-mcp-trino --env-file .env
```

For GSSAPI, replace `kerberos` with `gssapi` in the mode and the `--extra`
argument. Set `KRB5_CONFIG` and `KRB5CCNAME` in the process environment
if needed to select the system configuration and ticket cache. The default
service name is `HTTP`; override it with `TRINO_KERBEROS_SERVICE_NAME`. You can
also specify the client principal and service host separately. Mutual
authentication defaults to `optional`. The client waits for a challenge
before sending a token, and delegation is disabled. See the
[template](../.env.example) for the other settings.

Live checks on Trino 484 covered `none`, Basic with a trusted CA, RS256 JWT,
mTLS, OAuth2 with a local Keycloak, and Kerberos/GSSAPI with a local MIT KDC.
See [Codex profiles](codex.md#connect-with-jwt-or-mtls) and the
[scope of the checks](compatibility-matrix.md#5-trino-connections).

## SQL mode, context, and sessions

Example startup context for an available catalog and schema:

```dotenv
TRINO_CATALOG=tpch
TRINO_SCHEMA=tiny
TRINO_TIMEZONE=UTC
TRINO_SOURCE=trino-analytics
TRINO_CLIENT_TAGS='["analytics","mcp"]'
TRINO_SESSION_PROPERTIES='{"join_distribution_type":"AUTOMATIC"}'
```

`TRINO_ROLES` is a JSON object keyed by `system` or a catalog name.
Values are role names, uppercase `ALL`, or uppercase `NONE`.
`TRINO_EXTRA_CREDENTIALS` is a JSON object with string-valued connector
secrets. `TRINO_CLIENT_TAGS` is a JSON array of strings. Each map of
properties, roles, or credentials and the list of tags are limited to
32 entries and 4096 bytes after encoding. Trino decides which property
values, catalogs, and roles are valid and available.

`open_session` accepts `catalog`, `schema`, `timezone`, and
`session_properties`. These settings extend the startup context, replacing
properties with the same name. When setting a schema, make sure the final
context includes a catalog. Set it in `.env` or pass it when opening the
session. `query_max_run_time` and `time_zone_id` are reserved. Use
`TRINO_QUERY_TIMEOUT_SECONDS` and `TRINO_TIMEZONE`, or the session's
`timezone` field. `open_session` cannot override the address, authentication
method, credentials, access mode, roles, tags, or source.

For example, call `open_session` with
`{"catalog":"tpch","schema":"tiny","timezone":"Europe/Paris"}`, then pass the
returned `session_id` to `execute`.

To enable writes, set `TRINO_ACCESS_MODE=full` before starting the process.
With this mode, `execute` sends native SQL under your Trino user's permissions.
The separate `query` and `explain` tools remain read-only. Statements that keep
state (`USE`, `SET SESSION`, `PREPARE`, and transaction control) require a
`session_id` in `full` mode. See the [session guide](mcp-sessions.md) for
details and SQL examples.

| Variable | Default | Range |
| --- | ---: | --- |
| `TRINO_MAX_SESSIONS` | 32 | 1–1024 per server |
| `TRINO_MAX_SESSIONS_PER_CLIENT` | 8 | 1–1024 per MCP connection |
| `TRINO_SESSION_IDLE_TTL_SECONDS` | 300 | 1–86400 seconds of inactivity |
| `TRINO_SESSION_MAX_LIFETIME_SECONDS` | 3600 | 1–604800 seconds from when the session is ready |

The server reports operation and queue limits in `get_capabilities`.
See the [execution guide](mcp-execution.md#concurrency-cancellation-and-client-disconnects)
for how these limits work.

## Timeouts, result size, and delivery

| Variable | Default | Effect |
| --- | ---: | --- |
| `TRINO_REQUEST_TIMEOUT_SECONDS` | 30 | Timeout per HTTP request. Greater than 0 and at most 300 seconds; fractions are allowed. |
| `TRINO_QUERY_TIMEOUT_SECONDS` | 60 | 1–3600 seconds per SQL request, including the wait for a worker slot and time spent reading the response. Also sets Trino's `query_max_run_time`. |
| `TRINO_MAX_SQL_LENGTH` | 100000 | 1–100000 SQL characters for `execute`. |
| `TRINO_MAX_ROWS` | 1000 | 1–10000 rows. Without `max_rows`, `query` and `execute` use `min(100, TRINO_MAX_ROWS)`. |
| `TRINO_MAX_RESULT_BYTES` | 100000 | 1024–1000000 bytes of compact UTF-8 result JSON, including metadata. |

The default is `TRINO_RESULT_ENCODING=direct`. If the coordinator supports
spooling, you can choose `json`, `json+lz4`, or `json+zstd`. If the coordinator
returns a direct result, the server reads the rows normally. To retrieve
segments outside the coordinator's origin, list trusted HTTPS origins without
paths or credentials. Include the port if it differs from 443. For example:

```dotenv
TRINO_RESULT_ENCODING=json+zstd
TRINO_SPOOLING_ALLOWED_ORIGINS='["https://storage.example.com"]'
```

The server doesn't forward the Trino password, token, or client certificate
when fetching segments outside the coordinator. Earlier local checks on Trino
484 covered direct results, inline segments, and coordinator-proxied segments
(`COORDINATOR_PROXY`) for all three spooled encodings. In a separate
[Codex and MinIO run](evidence/codex-pypi-020-spooling-minio-trino-484.json),
all three encodings matched the direct result of 72 rows and seven columns.
The coordinator fetched the segments from MinIO; live tests did not cover
client access to external storage, worker redirects, or SSE-C. See the
[protocol notes](protocol-compatibility.md) and
[Codex profile examples](codex.md#compare-direct-and-spooled-results).

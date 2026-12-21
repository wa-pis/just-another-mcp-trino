# Connect to Trino

For a first connection, follow the [quickstart](getting-started.md).
Use [`.env.example`](../.env.example) to look up other settings.

## Command line and configuration precedence

Pass `--env-file PATH` to load a settings file. The server reads no `.env`
file by default. Environment variables override the file. Keep credentials
out of Git and restart the MCP server to apply changes.

Run `just-another-mcp-trino --help` for available options. The MCP client
starts the server over stdio; the host and port below are for Trino.

### Use Claude Desktop or another stdio client

Give the client the absolute path to the executable and pass the dotenv
file as a separate argument. In Claude Desktop, add the `trino` entry under
`mcpServers` in `claude_desktop_config.json` and restart the client:

```json
{
  "mcpServers": {
    "trino": {
      "command": "/absolute/path/to/just-another-mcp-trino",
      "args": ["--env-file", "/absolute/path/to/trino.env"]
    }
  }
}
```

## Coordinator settings

| Variable | Default | Effect |
| --- | --- | --- |
| `TRINO_HOST` | Required | Coordinator hostname or IP address, without a scheme, embedded port, path, or credentials. |
| `TRINO_USER` | Required | Trino query user. Set a different Basic login with `TRINO_AUTH_USER`. |
| `TRINO_HTTP_SCHEME` | `https` | Use `http` only with no authentication, connector secrets, or custom CA. |
| `TRINO_PORT` | `443` | Port from 1 to 65535. Set the port explicitly for HTTP, for example `8080`. |
| `TRINO_CA_BUNDLE` | Default HTTPS trust bundle | Path to an existing CA bundle for verifying the HTTPS coordinator. |

`tools/list` and `get_capabilities` don't connect to Trino. To test the
connection, call `query` with
`{"sql":"SELECT current_user, current_catalog, current_schema"}`.
A successful response confirms login and connectivity. Trino checks access
to individual tables separately.

<a name="способ-входа-и-доверие-tls"></a>

## Authentication and TLS trust

If you omit `TRINO_AUTH_MODE`, a password selects `basic`; otherwise the
server uses `none`. When switching methods, remove the old settings from
both the file and the environment.

| `TRINO_AUTH_MODE` | What to set besides `TRINO_HOST` and `TRINO_USER` |
| --- | --- |
| `none` | Nothing. For a local Trino without authentication, `TRINO_HTTP_SCHEME=http` is allowed. |
| `basic` | A nonempty `TRINO_PASSWORD` that Basic auth can encode as Latin-1. Set `TRINO_AUTH_USER` if the Basic login differs from `TRINO_USER`. The Basic login cannot contain a colon. |
| `jwt` | `TRINO_JWT_TOKEN`, without the `Bearer ` prefix or any whitespace. |
| `certificate` | `TRINO_CLIENT_CERT` and `TRINO_CLIENT_KEY`, as paths to PEM files. The key must be unencrypted. The server checks the pair at startup. |
| `oauth2` | A coordinator configured for OAuth2. `TRINO_OAUTH2_OPEN_BROWSER=true` lets the server open a local browser when a SQL request triggers a login challenge. It is off by default. |
| `kerberos` or `gssapi` | The matching extra, system library, and a valid ticket. See [Kerberos and GSSAPI](#kerberos-and-gssapi). |

The server verifies TLS on every HTTPS connection. If your coordinator uses
a certificate issued by a private CA, set
`TRINO_CA_BUNDLE=/absolute/path/to/ca-bundle.pem`. This bundle verifies the
coordinator's certificate. Client certificates and keys are configured
separately. Authentication modes other than `none`, extra connector credentials,
and CA bundles require `https`. You cannot turn off TLS verification.
The server uses the configured authentication method and ignores `.netrc`.

OAuth2 doesn't open a browser during tool discovery or when opening a session.
A successful login can serve multiple `execute` calls that reuse the same
managed session. If login requires a browser and browser launches are disabled,
the query returns an error explaining why. The server doesn't accept an OAuth2
client ID or secret for the client credentials flow. See the [interactive
sign-in example](codex.md#run-two-queries-with-one-login).

### Kerberos and GSSAPI

Install the native Kerberos/GSSAPI library on the machine that runs the
server. Use the Python from the server's environment to install the extra.
For example, with the quickstart environment:

```sh
~/.trino-mcp/venv/bin/python -m pip install 'just-another-mcp-trino[kerberos]'
```

Set `TRINO_AUTH_MODE=kerberos` and get a ticket with `kinit`. For GSSAPI,
use `gssapi` in both the package extra and the mode. If you set
`KRB5_CONFIG` or `KRB5CCNAME`, use the same values for `kinit` and the
MCP server. The server checks for the extra and a valid ticket before
sending SQL.

| Variable | Default | Effect in `kerberos` or `gssapi` mode |
| --- | --- | --- |
| `TRINO_KERBEROS_PRINCIPAL` | Native credential selection | Select a client principal, for example `analyst@EXAMPLE.COM`. The Trino query user still comes from `TRINO_USER`. |
| `TRINO_KERBEROS_SERVICE_NAME` | `HTTP` | Service part of the coordinator's principal, without a hostname or realm. |
| `TRINO_KERBEROS_HOSTNAME_OVERRIDE` | Coordinator host | Override the host used for the Kerberos service principal. This does not change the HTTPS address. |
| `TRINO_KERBEROS_MUTUAL_AUTHENTICATION` | `optional` | `required`, `optional`, or `disabled`. The default checks the server token if present. Trino 484 does not return a final Negotiate token. |
| `TRINO_KERBEROS_FORCE_PREEMPTIVE` | `false` | Send a token before the first challenge when enabled. |
| `TRINO_KERBEROS_DELEGATE` | `false` | Allow the backend to delegate Kerberos credentials when enabled. |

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

| Variable | Default | Effect |
| --- | --- | --- |
| `TRINO_CATALOG` | Unset | Initial catalog. |
| `TRINO_SCHEMA` | Unset | Initial schema. The final connection context must include a catalog when a schema is set. |
| `TRINO_TIMEZONE` | `UTC` | An available IANA timezone, for example `Europe/Paris`. |
| `TRINO_SOURCE` | `just-another-mcp-trino` | Source label reported to the coordinator. |
| `TRINO_ROLES` | `{}` | JSON object keyed by `system` or a catalog name. Values are plain role names, uppercase `ALL`, or uppercase `NONE`. |
| `TRINO_CLIENT_TAGS` | `[]` | JSON array of strings, without commas or surrounding whitespace in individual tags. |
| `TRINO_SESSION_PROPERTIES` | `{}` | JSON object of property names and string values. |
| `TRINO_EXTRA_CREDENTIALS` | `{}` | JSON object of nonempty string-valued connector secrets. Requires HTTPS. |

Each map and the list of tags are limited to 32 entries and 4096 bytes after
encoding. Trino decides which property values, catalogs, and roles are
valid and available.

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

`TRINO_ACCESS_MODE` defaults to `read-only`. To enable writes, set it to
`full` before starting the process. In that mode, `execute` sends native SQL
under your Trino user's permissions.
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
segments outside the coordinator's origin, set `TRINO_SPOOLING_ALLOWED_ORIGINS`
to a JSON array of up to 16 distinct trusted HTTPS origins. The default is
`[]`. Omit paths and credentials; include the port if it differs from 443.
For example:

```dotenv
TRINO_RESULT_ENCODING=json+zstd
TRINO_SPOOLING_ALLOWED_ORIGINS='["https://storage.example.com"]'
```

The server doesn't forward the Trino password, token, or client certificate
when fetching segments outside the coordinator. See the
[protocol notes](protocol-compatibility.md),
[compatibility matrix](compatibility-matrix.md#5-trino-connections), and
[Codex profile examples](codex.md#compare-direct-and-spooled-results).

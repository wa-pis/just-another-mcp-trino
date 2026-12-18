# Trino 484 protocol contract

The test baseline uses the official trino-python-client 0.341.0 and
Python 3.13, with the actual driver against a local HTTP fixture. Live checks
use Trino 484, verified TLS, Basic authentication, and actual MCP stdio.
Contract checks do not replace live verification of a specific connector.

## Extensions through the public HTTP session

Driver 0.341.0 does not advertise PARAMETRIC_INTERVAL, VARIANT_BINARY, or PATH.
It does not retain SQL path state or handle X-Trino-Set-Path. The isolated
extensions in [protocol.py](../src/just_another_mcp_trino/protocol.py) use the
public `connect(http_session=...)` argument and `requests.Session` methods.
They do not change global driver classes or private APIs. Authentication, TLS,
polling, supported headers, and result pagination remain the responsibility
of the official driver.

**The main connection factory uses ResultSession.** It adds PARAMETRIC_INTERVAL
and VARIANT_BINARY to statement requests for its coordinator. This preserves
interval qualifier and precision metadata, as well as the full fractional
value, before raw encoding. Without negotiation, the coordinator rounds
day-time intervals to milliseconds even inside ARRAY, ROW, and MAP values.
Converting the resulting Python value cannot recover the lost digits.
VARIANT_BINARY preserves the declared variant type and exact base64 metadata
and value bytes for the raw wrapper. The VARIANT capability with JSON fallback
is not used. SQL state support is enabled separately for managed sessions in
`full` mode.

The public response hook checks successful statement pages for duplicate JSON
field names before the driver calls `json.loads`. Composite or opaque MAP
keys can have the same Java object-to-string representation. The hook rejects
these pages with a representation error rather than merging their entries.
The error includes the query ID and type when available. It leaves ordinary
response bytes unchanged; the driver handles invalid or empty responses and
HTTP errors. By default, the factory selects direct JSON. ResultSession removes
`X-Trino-Query-Data-Encoding`, which driver 0.341.0 may otherwise advertise
even with `encoding=None`. It rejects unsolicited segments before decoding
or fetching them. Task 5.5 added `TRINO_RESULT_ENCODING`, which accepts
`direct`, `json`, `json+lz4`, or `json+zstd`.

With spooling selected, the response can still contain direct rows if the
coordinator does not spool the result. Any explicit encoding in the response
header or envelope must match the request. The decoder validates advertised
sizes, any supplied row count, JSON, and duplicate keys, including within MAP
values in both inline and downloaded segments. It passes valid segment values
to the driver as raw JSON rows in the same query page. Session update headers,
IDs, warnings, coordinator errors, and column types follow the normal path.
Negotiation or segment access failures do not retry SQL.

The server downloads segments through a separate HTTP session without SQL
credentials, cookies, `.netrc`, or the client certificate. It automatically
allows the coordinator's standard download and acknowledgment routes.
External storage and redirects to approved external storage require an exact
HTTPS origin from `TRINO_SPOOLING_ALLOWED_ORIGINS`. Downloads use the same CA
verification and send only allowed segment headers. Limits are 32 MiB for
each segment before and after decompression, 64 MiB total per page, and 64
segments per page. The server sends a GET acknowledgment after validating the
page. If that request fails at the network layer, the coordinator removes the
segment after its TTL. An unread segment never counts as a delivered result.

The [MCP stdio contract tests](../tests/test_mcp_spooled_results.py) compare
direct and all three spooling encodings, managed headers, negotiation errors,
and network boundaries. The [Trino 484 live report](evidence/spooling-trino-484.json)
separately verifies inline results and `COORDINATOR_PROXY` on local
S3-compatible storage. The
[Codex MinIO run](evidence/codex-pypi-020-spooling-minio-trino-484.json) used
the PyPI 0.2.0 package against local Trino 484. Results for all three spooling
encodings matched direct results; MinIO counters confirmed real segment
writes and reads through `COORDINATOR_PROXY`. These live checks did not cover
direct client access to object storage, worker redirects, external cloud
storage, or SSE-C.

Each connection has its own ResultSession. The factory explicitly sets TLS
verification on `session.verify`: the official driver does not apply
`connect(verify=...)` to a supplied `http_session`. Tests cover
`verify=true`, a private CA path, and cleanup when opening or closing a
connection fails. A `finally` block releases the session. With
`max_attempts=1`, the driver does not automatically resubmit failed requests.

The session adds capabilities only to `/v1/statement` and its child endpoints
on the same origin. Redirects outside that boundary remove the added
capabilities. Managed `full` mode also removes all X-Trino-* headers.
The original scoped IPv6 form `%en0` and the URL form `%25en0` match by a
single RFC 6874 delimiter. The session does not unquote arbitrary URLs, and
an address on another interface remains a different origin. These checks do
not require external addresses.

**In managed `full` mode, ResultSession retains context state.** It advertises
PATH with the other capabilities, stores SQL path as opaque text, and sends
X-Trino-Path with subsequent requests in the same session. It first collects
catalog, schema, session property, role, and authorization updates by query
ID. After a successful final page, the adapter passes supported headers to
the driver and stores PATH and Original-Roles. An error, invalid response, or
cancellation before confirmation does not apply pending state. If the same
property is both set and cleared, CLEAR wins. Changing or resetting the
authorization user clears previous roles, and resetting removes Original-User
and Original-Roles. Original-Roles is sent only while the user override is
active. These headers stay within same-origin statement endpoints. Read-only,
stateless, and legacy read tools retain their existing contract. The original
wire tests still exercise the separate SqlPathSession.

## Authentication and TLS

The server selects one authentication mode at startup. For Basic, JWT, and
certificate authentication it passes the corresponding object from the
[official driver 0.341.0](https://github.com/trinodb/trino-python-client/blob/0.341.0/trino/auth.py)
to `connect`: `BasicAuthentication`, `JWTAuthentication`, or
`CertificateAuthentication`. OAuth2 uses a wrapper that creates
`OAuth2Authentication` on the first actual request of each connection.
`TRINO_AUTH_USER` supplies the Basic login, while `TRINO_USER` supplies the
Trino query user. `none` creates no authentication adapter. If no mode is
specified, setting `TRINO_PASSWORD` selects `basic`; otherwise the server
selects `none`.

Authentication and extra credentials require HTTPS. The server verifies the
coordinator certificate against the default trusted CA bundle or
`TRINO_CA_BUNDLE`. In `certificate` mode, `TRINO_CLIENT_CERT` and
`TRINO_CLIENT_KEY` identify a separate PEM client certificate and unencrypted
private key. The server validates the pair at startup. It rejects missing
settings or mixed authentication methods before contacting Trino. `.netrc`
does not override the selected mode. Authorization and client certificates
are not forwarded to a different origin through redirects or nextUri.
An HTTP 401 without a supported authentication path produces a sanitized
authentication error. See the [configuration guide](configuration.md#authentication-and-tls-trust)
for settings.

Enable OAuth2 explicitly with `TRINO_AUTH_MODE=oauth2`. The server uses
[Trino's interactive flow](https://trino.io/docs/current/security/oauth2.html#authorization-code-flow)
through the official driver. Startup and `tools/list` do not require login.
Both the browser launch URL and the token acquisition URL must belong to the
coordinator's HTTPS origin. When login is allowed, the coordinator redirects
the browser to the provider. The browser opens only in response to a
coordinator login challenge and with `TRINO_OAUTH2_OPEN_BROWSER=true`. If
login is needed but not allowed, the server returns instructions without the
URL or token.

On a supported HTTP 401 challenge, the driver can repeat the same request
once with a new token. An HTTP 403, network failure, or other OAuth2 error
does not retry the SQL. Token acquisition and polling are limited by the
request timeout and the coordinator's HTTPS origin; those HTTP requests
reject redirects. A standard installation caches tokens in the connection's
adapter memory by host and user. If a separate system keyring is available,
the driver may persist tokens across runs. This mode does not accept a client
ID or secret for the client credentials flow. An external OAuth2 provider
has not been verified live.

`kerberos` and `gssapi` use the official driver's
`KerberosAuthentication` and `GSSAPIAuthentication` adapters and the matching
package extras. They require HTTPS and a coordinator with
[Kerberos configured](https://trino.io/docs/current/security/kerberos.html).
The server checks the optional dependencies and a valid ticket on the first
Trino connection, before SQL submission. `tools/list` works independently
of those checks.

Obtain a ticket in advance with `kinit`. The native library reads its
`KRB5_CONFIG` configuration and `KRB5CCNAME` cache from the process
environment. When needed, `TRINO_KERBEROS_PRINCIPAL` selects the client
principal. The service name and host identify the coordinator principal.
The default service is `HTTP`; GSSAPI takes the host from
`TRINO_KERBEROS_HOSTNAME_OVERRIDE` or `TRINO_HOST`. By default, mutual
authentication checks the token if present. The
[Trino 484 coordinator](https://github.com/trinodb/trino/blob/484/core/trino-main/src/main/java/io/trino/server/security/KerberosAuthenticator.java#L152-L165)
does not return a final Negotiate token, so TLS verification remains required.
Sending a token before a challenge and delegation are disabled. The settings
do not accept keytab contents. If dependencies or a ticket are missing, the
server explains the cause without trying another authentication method.
[Both adapters were verified](evidence/codex-pypi-020-auth-trino-484.json) on
Trino 484 with a local MIT KDC. That run did not use an external realm.

## Headers and capabilities

Startup settings are passed to the official driver. It sends `TRINO_SOURCE`
as `X-Trino-Source`, `TRINO_CLIENT_TAGS` as `X-Trino-Client-Tags`,
`TRINO_ROLES` as `X-Trino-Role`, `TRINO_SESSION_PROPERTIES` as
`X-Trino-Session`, `TRINO_TIMEZONE` as `X-Trino-Time-Zone`, and
`TRINO_EXTRA_CREDENTIALS` as `X-Trino-Extra-Credential`. Properties and
extra credentials are sent as name-value pairs, with the driver escaping
the values. Specify a named role without the `ROLE{…}` wrapper. The
[Trino protocol](https://trino.io/docs/current/develop/client-protocol.html#client-request-headers)
defines the header semantics.

`X-Trino-Extra-Credential` contains connector secrets and requires HTTPS.
Configuration does not accept arbitrary HTTP headers. Managed and stateless
calls get the same startup configuration. `open_session` can override the
initial catalog, schema, time zone, or individual session properties. See
[initial context](mcp-sessions.md#initial-context).

| Trino 484 contract | Driver 0.341.0 | Evidence / next task |
| --- | --- | --- |
| Catalog/schema set headers | Applies updates | Managed `full`: wire and Trino 484 checks confirm updates after the successful final page |
| Set/Clear-Session | Applies updates | Wire: URL encoding, CLEAR precedence, and no update after failure; SET/RESET verified on Trino 484 |
| SET TIME ZONE / LOCAL | Uses Set/Clear-Session time_zone_id | Wire checks cover update and reset; there is no separate Set-Time-Zone header |
| Set-Role | Applies updates | Wire: forwarding and clearing on a user change. Trino 484: NONE/ALL without grants; catalog-specific Memory roles are unsupported |
| Added/Deallocated-Prepare | Applies updates and retains encoded names | Managed `full`: updates after the successful final page and removal of the stale HTTP header after deallocation |
| Set/Reset-Authorization-User, Original-User | Applies updates to the current request | Managed `full`: wire checks verify switching and resetting across new cursors. Trino 484 rejects impersonation without changing the user |
| Set-Original-Roles / Original-Roles | Does not handle | Managed `full` adapter forwards the SelectedRole string and clears it on RESET. Wire-verified; successful live impersonation was not tested |
| Path / Set-Path and PATH capability | Does not handle | Managed `full` adapter enables PATH and forwards the update; wire and Trino 484 checks verify path isolation and replacement |
| Started/Clear-Transaction for manual SQL | Does not update state automatically | Managed `full`: ResultSession retains the ID and honors CLEAR even on a native completion error |
| NUMBER, PARAMETRIC_DATETIME, SESSION_AUTHORIZATION | Advertises | The actual request header was verified; this does not establish support for all NUMBER values |
| PARAMETRIC_INTERVAL | Does not advertise itself | Production ResultSession adds the capability; wire checks cover negotiation off/on and exact raw interval(12) |
| VARIANT / VARIANT_BINARY | Does not advertise itself | Production ResultSession enables only VARIANT_BINARY. Task 2.4 verified the exact parquet-variant raw wrapper, nested values, nulls, and scoped redirects |

The driver stores its prepared statement map in the DBAPI connection. Trino
484 encodes names and values in `X-Trino-Added-Prepare` and names in
`X-Trino-Deallocated-Prepare`; a value may contain a compressed `$zstd:…`
representation. In managed `full` mode, ResultSession collects additions
and removals by query ID and passes the headers to the driver after the
successful final page. Names stay encoded, values pass to the driver
without decompressing, and removals are applied after additions. An error
or lost response leaves pending changes unapplied. The driver retains the map.

When opening a cursor, the driver copies `X-Trino-Prepared-Statement` into
the default headers on `requests.Session`. After the last name is removed,
the driver's next request does not set that header and could inherit an old
value. ResultSession removes just the default header value after a confirmed
removal; the driver sends any remaining names itself. The same handling
applies to the driver's internal PREPARE/EXECUTE/DEALLOCATE parameter binding
path in managed `full` mode.

SET TIME ZONE uses the ordinary time_zone_id property. The coordinator sends
Set-Session or Clear-Session; Session.getTimeZoneKey gives the property
precedence over the initial X-Trino-Time-Zone. An unchanged initial UTC
header does not indicate that the new time zone was lost. This path does not
need another adapter.

In 0.341.0, the public `connection.start_transaction()` and manual
`cursor.execute("START TRANSACTION ...")` have different contracts. The
driver does not update the ID for manual SQL. Managed `full` mode uses the
public HTTP hook and preserves the native SQL, including isolation and access
options. It does not use driver internals or the DBAPI context manager.

For statement endpoints on its own origin, ResultSession sends
`X-Trino-Transaction-Id` with `NONE` before a transaction starts or after
the ID is cleared. The header tells
[Trino 484](https://github.com/trinodb/trino/blob/484/core/trino-main/src/main/java/io/trino/server/HttpRequestSessionContextFactory.java)
the client supports transactions. The session collects values from
`X-Trino-Started-Transaction-Id` and `X-Trino-Clear-Transaction-Id` by query
ID. A new ID takes effect only after a successful final page. The coordinator
sets `CLEAR` before
[COMMIT](https://github.com/trinodb/trino/blob/484/core/trino-main/src/main/java/io/trino/execution/CommitTask.java)
or [ROLLBACK](https://github.com/trinodb/trino/blob/484/core/trino-main/src/main/java/io/trino/execution/RollbackTask.java)
finishes. Therefore, a confirmed error response with `CLEAR` clears the ID
and preserves the native error. An error without `CLEAR` leaves the previous
ID in place.

If confirmation is lost, MCP returns `outcome_unknown` and stops sending SQL
under that session ID. The driver uses `max_attempts=1`, without automatically
retrying SQL or COMMIT. If a handler closes a session with a known active
transaction ID, it issues a single native `ROLLBACK` using a cursor on the
same connection. Confirmation requires a successful final page with
`X-Trino-Clear-Transaction-Id`. If the response is lost, the server still
releases local resources and does not restore the session on a new connection.

If the MCP input stream closes during a query, a pending HTTP request can
return a response or an error. The server stops polling further. On the
execution thread, `cursor.close()` cancels the query using the last known
`nextUri`. The connection lease is then released, allowing rollback.
Cursor cancellation and rollback are separate HTTP operations; a cancellation
response does not confirm rollback. At expiry, an active operation keeps
its lease until it finishes. See the
[cleanup contract](mcp-sessions.md#closing-and-cleanup).

## Verification and reproduction

    .venv/bin/python -m pytest -q tests/test_protocol_contract.py tests/test_interval_protocol.py tests/test_result_session_client.py
    .venv/bin/python -m pytest -q tests/test_read_literal_precision.py tests/test_sql.py
    .venv/bin/python scripts/trino_scalar_smoke.py
    .venv/bin/python scripts/trino_recursive_smoke.py

The first command produced **47 passing tests**: 23 original protocol cases,
20 interval cases including two scoped IPv6 cases, and 4 production session,
TLS, and cleanup checks. Interval fixtures cover negotiation off and on,
metadata, 12 fractional digits in scalar, ARRAY, ROW, and MAP values, negative
scalars and NULL, pagination, errors without SQL resubmission, and redirects.
These are exact wire contracts. They do not establish support for every MAP
key type.

The read-only policy still checks the AST against an allowlist and then sends
the validated span of original tokens without surrounding comments or
trailing `;`. This preserves DECIMAL literals and their scale. SQLGlot
generation with `.sql()` could replace `DECIMAL '1.23'` with a CAST that
defaults to scale 0. Seven regression cases and the overall policy corpus
cover literal text and rejection of unsafe SQL. Unrecognized interval CAST
grammar remains rejected before the network call. Native SQL in `full` mode
was addressed in 3.2 and did not expand read-only permissions.

The [scalar live report](evidence/scalar-trino-484.json) shows **30/30 MCP calls**:
15 groups across 2 profiles, with 150 scalar columns per profile and 300
values overall. It covers the four temporal families at every P=0..12, exact
DECIMAL scale, scalar boundaries and NULL, and all 13 interval qualifiers.
A separate stock-driver query confirms legacy unqualified interval metadata
and rounding to milliseconds. The production MCP path preserves the qualifier
and all 12 fractional digits. All results fit both the 100-row/100000-byte
limit and the 1-row/8192-byte limit. This was not a benchmark or a spooling
equivalence check; separate MAP and opaque probes appear below. Two
[scalar wire tests](../tests/test_scalar_contract.py) cover 38 columns with
values and typed NULL over two pages and an actual MCP subprocess.

The [recursive live report](evidence/recursive-trino-484.json) records 5
SELECT cases and 31/31 checks through the direct driver and MCP. ARRAY and
ROW preserve ordering, duplicate fields, quoted and unnamed fields, NULL,
empty arrays, and timestamp(12). A real qdigest stays raw base64 alongside
correctly converted VARBINARY and timestamp values. This does not claim
semantic sketch decoding.

[Managed `full` wire tests](../tests/test_mcp_session_state.py) check SQL and
subsequent HTTP headers using an MCP subprocess and the official driver. Four
[HTTP/DBAPI cases](../tests/test_managed_protocol.py) verify deferred header
updates, CLEAR precedence, protocol errors, and redirects. A
[live report](evidence/managed-session-state-trino-484.json) confirms 114
checks on Trino 484, including USE, SET/RESET, TIME ZONE LOCAL, replacing SQL
path, isolation, and native impersonation rejection. Successful authorization
user changes and Original-Roles forwarding were verified only on a wire fixture.

The [MCP prepared statement wire cases](../tests/test_mcp_prepared.py) and the
[Trino 484 test](../scripts/trino_mcp_prepared_smoke.py) belong to 4.4. The
[session contract](mcp-sessions.md) describes the scope and reproduction steps.

The [MCP transaction wire cases](../tests/test_mcp_transactions.py) verify
exact SQL, IDs before and after confirmation, a native error with CLEAR,
and no resubmission. The separate
[Trino 484 test](../scripts/trino_mcp_transactions_smoke.py) is described in the
[transaction contract](mcp-sessions.md#transactions).

The [MCP cleanup wire cases](../tests/test_mcp_session_cleanup.py) and the
[Trino 484 test](../scripts/trino_mcp_session_cleanup_smoke.py) belong to 4.6:
releasing connections, native `ROLLBACK`, and rejection when cleanup has
an unknown outcome.

The fixtures in `tests/support/wire.py` build pages, headers, QueryError
objects, raw responses, and disconnects while recording requests.
`tests/support/mcp.py` starts an actual MCP client and removes external
TRINO_* settings before connecting locally. The existing end-to-end tests
were not rewritten.

## Sources

- [ProtocolHeaders in Trino 484](https://github.com/trinodb/trino/blob/484/client/trino-client/src/main/java/io/trino/client/ProtocolHeaders.java)
- [StatementClientV1 in Trino 484](https://github.com/trinodb/trino/blob/484/client/trino-client/src/main/java/io/trino/client/StatementClientV1.java)
- [Applying updates in JDBC 484](https://github.com/trinodb/trino/blob/484/client/trino-jdbc/src/main/java/io/trino/jdbc/TrinoConnection.java)
- [SET SESSION AUTHORIZATION task in 484](https://github.com/trinodb/trino/blob/484/core/trino-main/src/main/java/io/trino/execution/SetSessionAuthorizationTask.java)
- [Prepared statement headers in Trino 484](https://github.com/trinodb/trino/blob/484/core/trino-main/src/main/java/io/trino/server/protocol/ExecutingStatementResource.java)
- [PreparedStatementEncoder in Trino 484](https://github.com/trinodb/trino/blob/484/core/trino-main/src/main/java/io/trino/server/protocol/PreparedStatementEncoder.java)
- [Client protocol in Trino 484](https://github.com/trinodb/trino/blob/484/docs/src/main/sphinx/develop/client-protocol.md)
- [Interval metadata negotiation in 484](https://github.com/trinodb/trino/blob/484/core/trino-main/src/test/java/io/trino/server/protocol/TestProtocolUtil.java)
- [Interval serialization in 484](https://github.com/trinodb/trino/blob/484/core/trino-main/src/test/java/io/trino/server/protocol/TestJsonEncodingUtils.java)
- [Python driver constants in 0.341.0](https://github.com/trinodb/trino-python-client/blob/0.341.0/trino/constants.py)
- [Python driver processing in 0.341.0](https://github.com/trinodb/trino-python-client/blob/0.341.0/trino/client.py)
- [Public requests.Session hook](https://github.com/trinodb/trino-python-client/blob/0.341.0/README.md#custom-requests-session)
- [SET TIME ZONE task in 484](https://github.com/trinodb/trino/blob/484/core/trino-main/src/main/java/io/trino/execution/SetTimeZoneTask.java)
- [Session time zone precedence in 484](https://github.com/trinodb/trino/blob/484/core/trino-main/src/main/java/io/trino/Session.java)

## MAP and VARIANT negotiation, checkpoint 2.3–2.4

The [MAP report](evidence/map-trino-484.json) contains 92/92 MCP calls across
two profiles and 14 raw probes, including four demonstrated ARRAY, ROW, MAP,
and VARIANT wire collisions. The [MAP wire tests](../tests/test_map_contract.py)
cover 14 column types and NULL, as well as duplicate-name errors on the first
and later pages, including nested MAP. The
[response guard tests](../tests/test_result_protocol.py) cover escaped
duplicate keys, unchanged valid bytes, JSON text, scope and status, privacy,
and query context.

The [opaque report and VARIANT protocol](opaque-compatibility.md) describe
base64, WKT, and JSON encodings; NUMBER; and exact raw Parquet Variant.
[Contract checks](../tests/test_opaque_results.py) verify VARIANT_BINARY
negotiation without VARIANT, scoped origins and redirects, nested SQL NULL
and variant null, and explicit rejection of invalid formats for declared
VARIANT. This checkpoint does not establish semantic decoding or full
spooled/compressed equivalence.

## Metadata and completion proof, checkpoint 2.5

The internal `TrinoClient.execute_statement` attaches a separate optional
collector to the same public ResultSession response hook. The lossless
guard runs first, then the collector retains only metadata by query ID.
It does not keep SQL, headers, or nextUri. The legacy read path does not use
this collector and retains the original QueryResult and output schema. See
the [statement results contract](statement-results.md) for the new StatementResult.

Driver 0.341.0 exposes cursor.update_type, rowcount, warnings, and query_id,
but _update_state replaces update metadata with None when a page omits it,
and warnings are populated only from the initial POST. There is no public
cursor.finished. The collector retains the last present update_type and
count, including null and 0, merges warningCode/code/name/message in order
of first appearance, and records completion only on a successful page
without nextUri. It does not access cursor._query. With parameters, PREPARE,
EXECUTE, and DEALLOCATE have different IDs. The collector selects the result
by the public cursor.query_id without mixing helper metadata into the user
response. It retains up to 32 IDs. Unknown or evicted IDs are always not_confirmed.

[38 metadata cases](../tests/test_execution_metadata.py) and
[22 driver/wire cases](../tests/test_statement_results.py) cover nullable
counts, GET warnings, late QueryError, an empty final page, helper ID
isolation, redaction, and the byte budget. The driver can prefetch the final
page before it emits the first row; row truncation and completion are
therefore separate facts. With completion proof, a bounded statement
returns completed. Before proof, the internal raw path returns
outcome_unknown and cleanup attempts cancellation without guaranteeing rollback.

The [live report](evidence/statement-trino-484.json) records 8 internal cases
and 94 checks: Memory CREATE/INSERT0/INSERT2/DROP, exact temporal and binary
SELECT results, and a controlled CALL against the run's own query. CALL metric
columns do not become an affected row count. The public execute tool did not
exist at this checkpoint, and the live responses had no warnings. Broader
network error classification, cancellation lifecycle, and spooling equivalence
were tracked separately in tasks 6.x and 5.5.

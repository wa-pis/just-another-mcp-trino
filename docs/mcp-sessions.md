# Managed Trino sessions over MCP

A session lets several `execute` calls share one initial Trino context.
It belongs to the MCP connection that opened it and is available in both
execution modes. `TRINO_ACCESS_MODE` still controls which reads and writes
the server allows.

1. Call `open_session` with an empty object or pass the fields you need.
   For example, for the local TPCH catalog:

   ```json
   {"catalog": "tpch", "schema": "tiny", "timezone": "Europe/Paris"}
   ```

2. Pass the `session_id` from the structured response in every relevant
   `execute` call. In this session, `SELECT count(*) FROM nation` needs only
   the table name. Calls without `session_id` use a one-off connection
   with the server's settings.
3. When you no longer need the session, call `close_session` with its
   `session_id`. To persist changes, explicitly call `COMMIT` first. On close,
   the server attempts to roll back any known open transaction and invalidates
   the ID.

`open_session` returns only `{"session_id": "…"}`. The ID is opaque and
belongs to the current MCP connection. For an unknown, foreign, closed, or
expired ID, the server returns the same error without opening a new
connection or sending SQL. Each `execute` creates a new cursor on the same
DBAPI connection.

<a name="начальный-контекст"></a>

## Initial context

| `open_session` field | Meaning |
| --- | --- |
| `catalog` | Inherits `TRINO_CATALOG` if omitted or set to `null`. |
| `schema` | Inherits `TRINO_SCHEMA`. When you set a schema, the final context must include a catalog from `catalog` or `TRINO_CATALOG`. |
| `timezone` | An IANA time zone name available to Python. Inherits `TRINO_TIMEZONE` (`UTC` by default) if omitted or set to `null`. |
| `session_properties` | An object with string keys and values. The specified properties override matching values from `TRINO_SESSION_PROPERTIES` and inherit the rest. |

An empty `session_properties` object inherits all configured properties.
After merging, there may be at most 32 properties and 4096 bytes of encoded
headers. The server sets `query_max_run_time` from `TRINO_QUERY_TIMEOUT_SECONDS`
and uses the `timezone` argument or `TRINO_TIMEZONE` to set the time zone.
`query_max_run_time` and `time_zone_id` are reserved in both property maps.

The address, credentials, access mode, `TRINO_SOURCE`, `TRINO_ROLES`,
`TRINO_CLIENT_TAGS`, and `TRINO_EXTRA_CREDENTIALS` come from server settings.
You can't change them through `open_session`. If you set `TRINO_SCHEMA` without
`TRINO_CATALOG`, the server rejects calls without a session before sending
SQL. You can explicitly pass `catalog` to `open_session` in this case.
The server checks the shape and size of the arguments when opening the
session. The driver sends the context in
[Trino request headers](https://trino.io/docs/current/develop/client-protocol.html#client-request-headers).
The coordinator checks the catalog, properties, and role permissions on the
first SQL request sent through `execute`.

## Quotas, concurrency, and lifetime

The server reads these settings at startup. `get_capabilities` reports the
effective values. MCP calls can't change them.

| Variable | `get_capabilities` field | Default | Range |
| --- | --- | --- | --- |
| `TRINO_MAX_SESSIONS` | `max_sessions` | 32 | 1–1024 per MCP server instance |
| `TRINO_MAX_SESSIONS_PER_CLIENT` | `max_sessions_per_client` | 8 | 1–1024 per MCP connection |
| `TRINO_SESSION_IDLE_TTL_SECONDS` | `session_idle_ttl_seconds` | 300 | 1–86400 seconds |
| `TRINO_SESSION_MAX_LIFETIME_SECONDS` | `session_max_lifetime_seconds` | 3600 | 1–604800 seconds |

When the server or current client reaches its quota, `open_session`
returns an error without waiting for space. Sessions that are still opening
or closing also count. Only one operation can run per ID at a time. If the
session is busy, a concurrent `execute` or `close_session` returns an error
once it gets a worker slot. Calls on another session or calls without an ID
don't wait for this session and follow the
[general concurrency limits](mcp-execution.md#concurrency-cancellation-and-client-disconnects).

The maximum lifetime begins when the session is ready. The idle clock pauses
during `execute` and resets after it finishes. The server uses a monotonic
clock, checks expiry when a call accesses the session, and cleans up expired
sessions in the background about once a second. Expiry doesn't interrupt a
running query. Once the maximum lifetime elapses, the server rejects new calls
and closes the connection after any running operation finishes. Open a new
session explicitly to continue after expiry.

## Change session context

`get_capabilities` reports `supports_managed_sessions: true`. In `full` mode,
it also lists the `session_context` statement family. Pass the same
`session_id` to context-changing statements and the queries that use the
new context:

| SQL | Effect on subsequent queries in the same session |
| --- | --- |
| `USE tpch.tiny` | Changes the current catalog and schema. |
| `SET SESSION query_max_execution_time = '7s'` / `RESET SESSION query_max_execution_time` | Sets a session property or restores the coordinator's default. |
| `SET TIME ZONE 'Europe/Paris'` / `SET TIME ZONE LOCAL` | Sets the time zone or restores the initial zone. |
| `SET PATH tpch.tiny, memory.default` | Replaces the SQL path. Read it with `SELECT current_path`. |
| `SET ROLE NONE`, `SET ROLE ALL`, or a role name | Changes the selected role within the connector's capabilities and the user's permissions. |
| `SET SESSION AUTHORIZATION username` / `RESET SESSION AUTHORIZATION` | Changes the current user within the coordinator's permissions or restores the original user. |

The server applies new values only after the statement succeeds. Other
sessions and queries without an ID keep their own context. The MCP server
doesn't change the connection credentials to bypass a coordinator denial.
SET or RESET of `query_max_run_time` cannot override the server's
`TRINO_QUERY_TIMEOUT_SECONDS`. Read-only mode rejects context-changing
statements even with a valid ID; set the context in `open_session`.

Calls without an ID don't accept context-changing statements. A standalone
`EXECUTE IMMEDIATE` remains available in `full` mode if its SQL doesn't need
to retain state.

<a name="именованные-подготовленные-запросы"></a>

## Named prepared statements

In `full` mode, `get_capabilities` includes `prepared_statements` in
`statement_families`. Each line below is a separate `execute` call with
the same `session_id` from `open_session`:

```sql
PREPARE add_total FROM SELECT CAST(? AS bigint) + CAST(? AS bigint) AS total
DESCRIBE INPUT add_total
DESCRIBE OUTPUT add_total
EXECUTE add_total USING 40, 2
EXECUTE add_total USING 5, 6
DEALLOCATE PREPARE add_total
```

`DESCRIBE INPUT` and `DESCRIBE OUTPUT` show parameters and result columns.
Each `EXECUTE` passes values through native `USING`. Omit the MCP
`parameters` field in these calls; use it for ordinary
[driver parameter binding](mcp-execution.md), for example with
`SELECT CAST(? AS DATE)`.

A prepared name belongs only to the session that created it. Another session
can use the same name for its own statement, and another `PREPARE` replaces
the name within the current session. After a successful `DEALLOCATE PREPARE`,
the coordinator returns `NOT_FOUND` if you reference the removed name. A
failed command doesn't apply changes. The server rejects named prepared
statement operations in read-only mode or without an ID before it sends SQL.
Trino determines permissions for running prepared statements.

<a name="транзакции"></a>

## Transactions

For step-by-step examples of writes and rollbacks on Hive, see the
[Codex guide](codex.md#write-in-a-transaction-through-codex).

In `full` mode, `get_capabilities` includes `transactions` in
`statement_families`. Pass the same `session_id` to every statement.
For example, make three separate `execute` calls:

```sql
START TRANSACTION ISOLATION LEVEL READ COMMITTED, READ ONLY
SELECT 1
COMMIT
```

To roll back, call `ROLLBACK` instead of `COMMIT`. Trino checks access mode,
isolation level, and the operations supported by the connector. You can run
transaction control statements directly or within `EXECUTE IMMEDIATE`
with a string literal. Pass options in the SQL itself, without a separate
`parameters` array. Storing these statements with `PREPARE ... FROM` is
not allowed.

Once `START TRANSACTION` is confirmed, subsequent queries with the same ID
use that transaction. Other sessions and calls without an ID don't use it.
After a confirmed `COMMIT` or `ROLLBACK`, subsequent queries no longer use
the transaction. An ordinary error preserves its ID so you can call `ROLLBACK`.
If the coordinator explicitly clears the ID, even in an error response,
the MCP server preserves that error and stops using the old transaction.

If the command response is lost or the coordinator didn't confirm the
transition, the server returns `outcome_unknown` with a query ID if known.
It no longer accepts SQL using that `session_id`. The server doesn't retry
the command or automatically commit. If the session is still registered,
call `close_session`. Opening a new session doesn't determine the previous
operation's outcome.

<a name="закрытие-и-очистка"></a>

## Closing and cleanup

Explicitly closing an idle session, session expiry, MCP client disconnect,
and loss of the Trino connection all invalidate the ID. The server releases
the local connection without replacing it. For a known open transaction, the
server sends `ROLLBACK` once and considers it confirmed only after a successful
final page clears the transaction ID.

A successful close returns `{"closed": true}`. If rollback isn't confirmed or
the outcome of a previous transaction control command is already unknown,
`close_session` returns an error with `outcome: "outcome_unknown"`. In either
case, the ID is no longer available. If a `COMMIT` response was lost,
closing the session doesn't tell you whether the changes persisted.
Background cleanup writes redacted diagnostics to stderr.

If the MCP client disconnects during a query, the server stops polling when
the current HTTP request returns and closes the cursor. If the driver already
knows the URI for the next page, closing the cursor sends a cancellation
request. The server attempts rollback after releasing the cursor. An explicit
close of a busy session still returns a busy error. Maximum lifetime expiry
lets the current operation finish before cleanup.

On a normal stdin disconnect, a separate bounded pool cleans up idle sessions.
Waiting calls don't get a session after disconnect. See
[MCP cancellation and disconnect](mcp-execution.md#concurrency-cancellation-and-client-disconnects)
for details.

## Verification and implementation limits

Task 4.1 was verified with
[session manager tests](../tests/test_managed_sessions.py) and
[MCP contract tests](../tests/test_mcp_sessions.py): two clients on the
same server in SDK `auto` and `legacy` modes, plus a real stdio subprocess
using the official driver and a test coordinator. These checks cover isolation,
initial context headers, state reuse, and safe errors.

For 4.2, [manager tests](../tests/test_session_limits.py) with a controlled
clock check lifetime boundaries and quota release.
[MCP contract tests](../tests/test_mcp_session_limits.py) check both limits,
independent queries while another ID is busy, and cleanup of an expired
connection without a follow-up MCP call. These tests use a test coordinator.

The live 4.1 run on disposable local Trino 484 passed **41 of 41 checks** in
`read-only` mode over MCP stdio with HTTPS and Basic Auth. Two sessions used
different contexts (`tpch.tiny` / `Europe/Paris` and `memory.default` / `UTC`).
A repeat call kept the first session's context, and calls without an ID
kept the server settings (`tpch.sf1` / `UTC`). The coordinator applied the
initial property. The query audit found the control request and no request
for a rejected ID. The run did not change data or cover quotas, concurrent
operations, or expiry. See the
[redacted report](evidence/managed-sessions-trino-484.json) and
[compatibility matrix](compatibility-matrix.md).

For 4.3, the [MCP wire tests](../tests/test_mcp_session_state.py) check
the exact SQL, preservation and reset of headers, a successful authorization
change on the test coordinator, isolation, and rejection after an intermediate
response. A separate [live run](../scripts/trino_mcp_session_state_smoke.py)
on disposable Trino 484 passed **114 of 114 checks** over stdio in `full`
mode. Catalog and schema, session property, time zone, and PATH changed
only for the chosen ID. System `SET ROLE NONE` and `ALL` completed with
no granted roles. Memory rejected a catalog role with `NOT_SUPPORTED`,
and the fixture ACL rejected a user change with `PERMISSION_DENIED`;
the original user stayed in effect. `RESET SESSION AUTHORIZATION`
completed. This run did not establish the behavior of authorized user
changes, granted roles, or UDF lookup by PATH in a live deployment.

To repeat the run, start the [disposable fixture](local-trino.md), then run:

```sh
.venv/bin/python scripts/trino_mcp_session_state_smoke.py
```

The [redacted report](evidence/managed-session-state-trino-484.json) lists
the checks and error codes without SQL markers, IDs, or fixture settings.

For 4.4, the [MCP wire tests](../tests/test_mcp_prepared.py) exercise named
prepared statements through the official driver over stdio.
Disposable Trino 484 with HTTPS and Basic Auth passed **45 of 45 live checks**.
The checks confirmed `DESCRIBE INPUT` and `DESCRIBE OUTPUT`, repeat calls
with `USING`, identical names across sessions, replacement of a prepared
statement, and `NOT_FOUND` after deallocation. The coordinator audit found
the control query and no disallowed calls without a session or in
read-only mode. These checks did not change data. A query with a
4096-character string succeeded; the run did not measure header compression.

To repeat the run, start the [disposable fixture](local-trino.md), then run:

```sh
.venv/bin/python scripts/trino_mcp_prepared_smoke.py
```

Redacted report: [managed-prepared-trino-484.json](evidence/managed-prepared-trino-484.json).

For 4.5, the [MCP wire tests](../tests/test_mcp_transactions.py) check native SQL,
transaction ID propagation and clearing, isolation, and rejection after a
lost confirmation. Disposable Trino 484 with HTTPS and Basic Auth passed
**55 of 55 checks**. The coordinator confirmed two separate transactions:
COMMIT ended the first and ROLLBACK ended the second. An explicit ROLLBACK
restored reads after an error. Memory rejected INSERT with
`AUTOCOMMIT_WRITE_CONFLICT` (25), leaving the data unchanged. This fixture
did not prove rollback of data already written in a transaction.
To test [disposable Trino 484](local-trino.md), run:

```sh
.venv/bin/python scripts/trino_mcp_transactions_smoke.py
```

Redacted report: [managed-transactions-trino-484.json](evidence/managed-transactions-trino-484.json).

For 4.6, the [MCP wire tests](../tests/test_mcp_session_cleanup.py) check
explicit close, idle expiry, loss of a connection, closure of an active
MCP connection, and the order of cursor cancellation and rollback.
[Disposable Trino 484](local-trino.md) passed **46 of 46 checks**
over MCP stdio with HTTPS and Basic Auth. The coordinator confirmed ROLLBACK
after explicit close, TTL expiry without new MCP calls, and client disconnect
without an active cursor. Other transactions continued working. There was no
COMMIT, SQL with retired IDs, or data change. To reproduce the run:

```sh
.venv/bin/python scripts/trino_mcp_session_cleanup_smoke.py
```

Redacted report: [managed-session-cleanup-trino-484.json](evidence/managed-session-cleanup-trino-484.json).

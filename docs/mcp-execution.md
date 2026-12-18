# SQL execution over MCP

`execute(sql, parameters?, session_id?, max_rows?)` and `get_capabilities`
are available over stdio. The six existing read tools keep their input and
output fields, annotations, and limits. With `TRINO_ACCESS_MODE=full`,
`execute` accepts native SQL allowed by server policy and the coordinator's
access controls. When the setting is absent, the server uses `read-only`:
SELECT works and SQL that changes data is rejected.

`execute` declares `readOnlyHint: false`, `destructiveHint: true`,
`idempotentHint: false`, and `openWorldHint: true` in both modes. The
policy applies even if the client ignores the annotations. The existing
`query` tool remains read-only in full mode. `get_capabilities` reports
the active mode, versions, statement families, and limits.

`supports_managed_sessions: true` means that `execute` can reuse the
connection and initial context from `open_session`. In full mode,
`session_context` covers `USE` and `SET`/`RESET`, while
`prepared_statements` covers `PREPARE`, named `EXECUTE`,
`DESCRIBE INPUT`, `DESCRIBE OUTPUT`, and `DEALLOCATE PREPARE`.
The `transactions` family includes `START TRANSACTION`, `COMMIT`, and
`ROLLBACK`. These families require a valid `session_id` in full mode.
Without an ID, or in read-only mode, the server rejects these commands
before sending SQL.

The default `max_rows` is `min(100, TRINO_MAX_ROWS)`. A value above the
server limit is rejected before connecting. `get_capabilities` reports
`tested_trino_version` without identifying the remote coordinator version.
Omitting `session_id` or passing `null` uses a fresh connection for the
statement. A supplied session ID must belong to this MCP connection.
Unknown, closed, expired, or foreign IDs are rejected before SQL submission.
If the session is already busy when the call gets an execution slot, it
returns a busy error. See the [managed session contract](mcp-sessions.md).

`parameters` is passed to the driver as a separate JSON array. For example,
you can cast a date string to Trino DATE in the query:

```json
{"sql": "SELECT CAST(? AS DATE) AS event_date", "parameters": ["-2001-08-22"]}
```

Named prepared statements use SQL `EXECUTE name USING ...`. For example,
after `PREPARE by_date FROM SELECT CAST(? AS DATE)`, send this in the same
session:

```json
{"session_id": "…", "sql": "EXECUTE by_date USING DATE '2024-02-29'"}
```

The values are already in `USING`, so omit `parameters`. Trino 484 with
driver 0.341.0 does not support a separate `parameters` array for
`EXECUTE name USING ?`: the coordinator returned
`INVALID_PARAMETER_USAGE` (code 80) in the live test. Ordinary driver
parameter binding works. See the
[prepared statement lifecycle](mcp-sessions.md#named-prepared-statements).

A successful MCP response includes a structured `StatementResult` with
`update_type`, `update_count`, `warnings`, and `completion`. `row_count`
counts returned rows; `update_count` counts affected rows when Trino
provides it.

`TRINO_MAX_RESULT_BYTES` limits the compact UTF-8 JSON of the structured
result. It includes columns, statistics, warnings, and completion metadata.
The MCP envelope is outside the limit. To fit the limit, the server keeps
only complete rows in their original order and sets `truncated` and
`truncation_reason`. If the first row is too large, `rows` may be empty.
Metadata is preserved in full or the call returns a size error.

Pass `START TRANSACTION` options in the SQL itself, and omit the separate
`parameters` array for transaction commands. If a transaction state
change cannot be confirmed, the response contains
`outcome: "outcome_unknown"` and the query ID if known. A later `execute`
with that session ID will not send SQL. When you close an idle session,
`close_session` attempts to roll back any known open transaction. If the
rollback outcome is unknown, the tool returns a structured error with
`outcome: "outcome_unknown"` and still invalidates the session ID. To keep
changes, call `COMMIT` first. See
[closing and cleaning up sessions](mcp-sessions.md#closing-and-cleanup).

<a name="ошибки-выполнения"></a>

## Execution errors

An `execute` error sets `isError: true` and returns five fields:
`message`, `error_name`, `error_code`, `query_id`, and `outcome`.
If the coordinator returns a native SQL error, the response preserves its
name, numeric code, and query ID if known. For local errors, `error_code`
is `null`. HTTP errors include the HTTP status in a sanitized `message`
without the response body. `query_id` is `null` when unknown.

| Situation | `error_name` | `outcome` |
| --- | --- | --- |
| The coordinator reports a native SQL error | Trino's error name, such as `SYNTAX_ERROR` | `null` |
| The initial HTTP request is explicitly rejected, for example HTTP 403 | `TRINO_HTTP_ERROR` (`TRINO_AUTHENTICATION_ERROR` for 401) | `null` |
| A gateway fails during SQL submission, for example HTTP 502, or an HTTP error occurs while reading a page for an accepted query | `TRINO_HTTP_ERROR` (`TRINO_AUTHENTICATION_ERROR` for 401) | `"outcome_unknown"` if the statement may write, change state, or be part of an open transaction; otherwise `null` |
| The connection was not established and SQL was not sent | `TRINO_CONNECTION_ERROR` | `null` |
| The connection is lost after SQL may have been sent | `TRINO_RESPONSE_LOST` | `"outcome_unknown"` if the statement may write, change state, or be part of an open transaction; `null` for a known read outside a transaction |
| The row, byte, or metadata limit is reached before SQL completion can be confirmed | `TRINO_RESULT_INCOMPLETE` | `"outcome_unknown"`, including for SELECT through `execute` |
| SQL completed but response metadata alone exceeds the limit | `TRINO_RESULT_LIMIT` | `null`; the result is unavailable and repeating the SQL could apply the change again |

`TRINO_REQUEST_TIMEOUT` identifies an HTTP timeout and
`TRINO_QUERY_TIMEOUT` identifies the overall execution deadline.
TLS errors use `TRINO_TLS_ERROR`. If the result cannot be represented
without loss or a page belongs to a different query ID, the server returns
`RESULT_ENCODING_ERROR`. A native failure during cleanup of an internal
prepared statement produces `TRINO_PREPARED_CLEANUP_ERROR`, preserving
the query ID and the original statement's outcome uncertainty.

With `"outcome_unknown"`, the server cannot confirm what happened. It
does not retry the SQL automatically. A `null` outcome or a cancellation
attempt alone does not establish that the operation was rolled back or made
no changes. Before retrying an operation that may have changed data, verify
its actual effect.

The [disposable Trino 484 test](evidence/ambiguous-write-trino-484.json)
reproduces loss of successful `INSERT` and `COMMIT` responses. The
coordinator ran each operation once. An independent connection verified
the write and observed the second row only after `COMMIT`. MCP received
a disconnect instead of the terminal page and returned
`TRINO_RESPONSE_LOST` with `outcome_unknown` and the known query ID both
times. This result is for Hive with a local file metastore. Reproduce the
test with the `up`, `verify`, and `down` subcommands of
[trino_mcp_ambiguous_write_smoke.py](../scripts/trino_mcp_ambiguous_write_smoke.py).

<a name="параллельные-операции-отмена-и-отключение-клиента"></a>

## Concurrency, cancellation, and client disconnects

One server runs up to 40 Trino operations concurrently, including legacy
read tools, `execute`, and opening or closing sessions. Up to 80 operations
can be running or queued in total. Check `max_concurrent_operations` and
`max_admitted_operations` in `get_capabilities`. If capacity is exhausted,
the server rejects the call immediately; `execute`, `open_session`, and
`close_session` return `TRINO_SERVER_BUSY`. Time spent in the queue
counts toward the deadline. Discovery and MCP cancellation still work
when the SQL pool is full.

An MCP [`notifications/cancelled`](https://modelcontextprotocol.io/specification/2025-11-25/basic/utilities/cancellation)
message with the running request ID, or EOF on stdin, stops further polling
and sends [`DELETE` to `nextUri`](https://trino.io/docs/current/develop/client-protocol.html#http-methods)
on the coordinator if the URI is known. This applies to `execute` with or
without a session and to the legacy read tools. With Basic authentication,
the server can send cancellation while the worker is waiting for a page.
Kerberos and GSSAPI cancel through the cursor using native authentication
after the current HTTP exchange finishes.

The server releases the cursor and invalidates the interrupted managed
session. Other sessions continue. No separate reply is sent for a canceled
MCP call. If DELETE is rejected or its response is lost, the server logs a
sanitized warning on stderr, including during timeout cleanup. If a result
limit is reached before a query in an open transaction completes, the server
closes its managed session and rejects COMMIT with the old `session_id`.
A cancellation acknowledgment does not establish whether SQL changes were
committed, so retrying automatically is unsafe.

On stdin EOF, queued calls stop without sending SQL, and the server waits
for active cursors to be cleaned up. It attempts to `ROLLBACK` known open
transactions, including those in idle sessions. Background cleanup handles
up to four connections at once, with a separate timeout per connection.
For a graceful shutdown, close stdin and wait for exit while continuing to
read stdout. Forcibly terminating the process does not guarantee delivery
of cancellation or rollback.

The [live cancellation report](evidence/statement-cancellation-trino-484.json)
covers five running read-only queries canceled over HTTPS Basic on a
disposable Trino 484 instance. The coordinator confirmed `USER_CANCELED`
before the timeout in each case, and an independent session answered
before and after cancellation. To reproduce it, run
`up --docker-host unix:///path/to/local.sock`, `verify`, and `down` with
[trino_mcp_cancellation_smoke.py](../scripts/trino_mcp_cancellation_smoke.py).

## Live stateless execute test at checkpoint `73e8d3e`

The [live smoke test](../scripts/trino_mcp_execute_smoke.py) exercised
stateless execute with two real MCP subprocesses: explicit `full` and the
default mode. Both used the settings of a verified disposable Trino 484
instance with HTTPS, a trusted CA, and Basic authentication. The test
created a fresh Memory schema and removed only the data it owned. A
separate driver connection verified the resulting changes and confirmed
that the schema was gone.

On Trino 484 with driver 0.341.0, MCP SDK 2.3.0, and Python 3.13.14,
**278 of 278 checks passed across 29 cases**. Both processes exposed
exactly eight tools. At this checkpoint, `get_capabilities` returned the
respective mode, a limit of 10 rows and 8192 bytes, and
`supports_managed_sessions: false`. The test confirmed the temporary
schema was removed and closed its own query after CALL.

| Area | Coverage |
| --- | --- |
| Protocol | `tools/list`, existing schemas and annotations, structured content, capabilities, and limits. |
| Reads | Legacy `query`, SELECT through `execute` in read-only mode, exact timestamp(12), DATE, and VARBINARY, plus SHOW, DESCRIBE, and EXPLAIN. |
| DDL and DML | CREATE SCHEMA/TABLE, INSERT of zero and two rows, CTAS, ADD COLUMN, TRUNCATE, and DROP. |
| Procedure | `CALL system.runtime.kill_query` with named parameters, targeting only the test's own query. An independent connection verifies its state. |
| Restrictions | Native Memory errors for UPDATE/DELETE/MERGE with unchanged rows, syntax errors, and rejection of writes in read-only mode and stateful SQL without a session. |

INSERT returned `update_count: 0` and `update_count: 2` with
`row_count: 1` in both cases. CTAS reported two affected rows. ADD COLUMN
preserved the rows and added a nullable column, and TRUNCATE emptied the
table. CALL returned no metric rows and exposed the `metric_name varchar`
and `metric_value bigint` columns. The test query moved from `RUNNING`
to `FAILED`.

Memory rejected UPDATE, DELETE, and MERGE with `NOT_SUPPORTED` (code 13)
and left the original rows unchanged. Invalid SQL returned
`SYNTAX_ERROR` (code 1). Those errors included a query ID and
`isError: true`. A write in read-only mode and a `USE` without a session
also returned errors, without query IDs.

The report records whether a query ID was available, error codes, and
check results. It omits actual query IDs, error messages, addresses,
credentials, and generated names. It does not record EXPLAIN plan text.

To reproduce the test at checkout `73e8d3e`, start a
[local Trino fixture](local-trino.md), then run:

```sh
.venv/bin/python scripts/trino_mcp_execute_smoke.py
```

See the [sanitized report](evidence/mcp-execute-trino-484.json).
This evidence covers the tested statements and fixture connectors on
Trino 484. It does not establish behavior for managed sessions, transactions,
all procedures, other connectors, MCP cancellation, or performance under load.

After managed sessions were added in task 4.1, the updated test again
passed 278 of 278 checks across 29 cases, with the new tool list and
`supports_managed_sessions: true`. The [4.1 report](evidence/managed-sessions-trino-484.json)
records that rerun. The earlier report retains the `73e8d3e` results.

In task 4.2, the same test passed **278 of 278 checks across 29 cases**
again on a disposable Trino 484 instance. Both startup modes exposed the
four quota and lifetime fields in `get_capabilities`. This was a
stateless API and discovery regression test. Concurrent quotas, expiry,
and connection cleanup are covered separately by
[session contract tests](mcp-sessions.md).

# MCP tool reference

The server exposes the same ten tools over stdio in both access modes. Use
`get_capabilities` to check the running server's mode before choosing a tool.
This reference describes version 0.2.1. For setup, see
[Install and connect your client](getting-started.md).

## Read tools

These six tools always use the read policy, including when you enable full
mode. Arguments are JSON objects. Pass catalog, schema, and table names as
separate strings, without adding SQL quotes.

| Tool | Arguments | What it returns |
| --- | --- | --- |
| `list_catalogs` | None (`{}`) | Catalogs visible to the configured Trino user. |
| `list_schemas` | `catalog` | Schemas in the selected catalog. |
| `list_tables` | `catalog`, `schema` | Table and view names and types. |
| `describe_table` | `catalog`, `schema`, `table` | Column names, Trino types, extra attributes, and comments. |
| `query` | `sql`; optional `max_rows` | Rows from one supported read query. |
| `explain` | `sql` | A distributed plan without running the underlying query. Pass the query itself, without an `EXPLAIN` prefix. |

For example, after finding a table with `list_tables`, call `describe_table`:

```json
{"catalog":"tpch","schema":"tiny","table":"nation"}
```

Then call `query` with a fully qualified name. This example requires Trino's
TPCH connector:

```json
{"sql":"SELECT count(*) AS nations FROM tpch.tiny.nation","max_rows":1}
```

`query` and `explain` accept recognized `SELECT` queries, including CTEs and
set operations, and `VALUES`. They reject batches, mutations, `EXPLAIN ANALYZE`,
and known connector passthrough functions before sending SQL. They do not
take parameters or managed session IDs. Use restricted Trino credentials:
the [MCP policy](execution-policy.md) is not a replacement for Trino access
control, and custom functions can have side effects.

## Execute SQL

`execute` takes required `sql` and optional `parameters`, `session_id`, and
`max_rows`. Use it for driver-bound parameters, statement completion, or
session state. Omit `session_id` for one statement on a fresh connection.

| Mode | What `execute` accepts |
| --- | --- |
| `read-only` (default) | Supported reads, recognized `SHOW` and table `DESCRIBE` forms, and non-executing `EXPLAIN` of supported reads. |
| `full` | Native SQL, including reads, DML, DDL, `CALL`, administrative SQL, and stateless `EXECUTE IMMEDIATE`. Session context changes, named prepared statements, and transaction control additionally require a valid `session_id`. |

A call runs one application statement. Trino validates native SQL and
enforces permissions and connector limits. Set `TRINO_ACCESS_MODE=full` on
a separate profile and restart it before testing writes. See the [local
Codex write example](codex.md#make-your-first-write-on-local-trino).

For ordinary parameters, use `?` in SQL and pass values in order:

```json
{"sql":"SELECT CAST(? AS DATE) AS event_date","parameters":["-2001-08-22"]}
```

For a named prepared statement, pass values in the SQL `USING` clause
instead. See [execution and errors](mcp-execution.md) for binding, statement
limits, and native diagnostics.

## Manage a session

| Tool | Arguments | What it returns |
| --- | --- | --- |
| `open_session` | Optional `catalog`, `schema`, `timezone`, and `session_properties` (a string-to-string object). | An opaque `session_id`. Initial context inherits the startup settings unless overridden. |
| `close_session` | `session_id` from `open_session`. | `{"closed":true}` on success. Invalidates the handle and attempts to roll back any known open transaction. |

For example, call `open_session` on a coordinator with the TPCH connector:

```json
{"catalog":"tpch","schema":"tiny","timezone":"UTC"}
```

With the returned ID, call `execute`. The table name resolves in the
session's catalog and schema:

```json
{"session_id":"REPLACE_WITH_SESSION_ID","sql":"SELECT count(*) FROM nation"}
```

Pass the same ID to each related `execute` call and to `close_session` when
you're done. Only one operation may use an ID at a time, and IDs are
scoped to the current MCP connection. A session
can supply the initial catalog and schema in read-only mode. SQL such as
`USE`, `SET SESSION`, `PREPARE`, `START TRANSACTION`, `COMMIT`, and
`ROLLBACK` requires full mode. Closing a session does not commit it. See
[managed sessions](mcp-sessions.md) for context, transactions, expiry, and
cleanup after disconnect.

## Check the active profile

Call `get_capabilities` with `{}`. It reports `server_version`,
`trino_driver_version`, `tested_trino_version`, `access_mode`, supported
`statement_families`, whether managed sessions are supported or required
for stateful SQL, and the active SQL, result, timeout, concurrency, and
session limits.

This call and tool discovery don't contact Trino. `tested_trino_version`
identifies the version used for verification, rather than the version of
the configured coordinator. Run `SELECT version()` through `query` to
check the live coordinator.

## Read results and errors

Read tools and `execute` return JSON in MCP `structuredContent`. Match
`rows` to `columns` by position: duplicate column names are allowed. The
result also includes `row_count`, `truncated`, `truncation_reason`, `query_id`,
`stats`, and `duration_ms`. `row_count` counts the returned rows. The
default for `query` and `execute` is the lower of 100 or `TRINO_MAX_ROWS`.
`max_rows` must be a positive integer no greater than the configured cap.
The byte cap applies separately; check `truncated` even for small row
counts. See [Trino types in JSON](result-codecs.md).

`execute` also returns `update_type`, `update_count`, `warnings`, and
`completion` on success. `update_count` is Trino's count of affected rows;
`null` means it was not reported. A confirmed statement may return neither
rows nor an affected-row count.

Check the MCP `isError` flag before interpreting a result. The read tools
can return an error as text; `execute`, `open_session`, and `close_session`
provide `message`, `error_name`, `error_code`, `query_id`, and `outcome`
when reporting an execution error. An `outcome_unknown` after a write or
commit means the server could not confirm what happened. Check Trino or
read back the affected data before deciding whether to retry.

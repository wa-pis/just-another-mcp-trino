# Migrate to the new MCP interface

If you only read from Trino, you can upgrade without changing your tool calls.
`list_catalogs`, `list_schemas`, `list_tables`, `describe_table`, `query`, and
`explain` keep their arguments and result fields. `query` and `explain` still
apply the read-only policy when `TRINO_ACCESS_MODE=full`. Use `tools/list` to
discover additional tools, and call `get_capabilities` to check the current
mode and limits.

Connection settings still work as before. If you omit `TRINO_AUTH_MODE`,
`TRINO_PASSWORD` selects Basic when set and no authentication when absent.
Basic requires HTTPS; set `TRINO_CA_BUNDLE` for a private CA.
`TRINO_ACCESS_MODE` defaults to `read-only` and result encoding to `direct`.
See [connection and setup instructions](getting-started.md).

## When to switch from query to execute

Use `execute(sql, parameters?, session_id?, max_rows?)` when you need
parameters, confirmation that execution completed, warnings, the number
of affected rows, or a managed session. The server passes parameters
to the driver as a separate JSON array:

```json
{"sql":"SELECT CAST(? AS DATE) AS event_date","parameters":["-2001-08-22"]}
```

This call also works in `read-only` mode. For native DML, DDL, CALL, or
session control, set `TRINO_ACCESS_MODE=full` at process startup. For example,
from a checkout with the environment set up:

```sh
TRINO_ACCESS_MODE=full uv run --locked just-another-mcp-trino --env-file .env
```

The mode remains fixed for the life of the process. You can't switch it
through MCP arguments. The coordinator and connector still check permissions
and statement support. In `full` mode, `execute` sends the original SQL to the
coordinator as a single statement. It doesn't split batches into individual
queries. The tool annotation allows side effects in both modes, so call
`get_capabilities` to see which mode applies.

<a name="когда-нужен-session_id"></a>

## When to use session_id

An ordinary call without an ID uses a one-off connection. To carry state
between queries, call `open_session` and pass the returned `session_id`
to each `execute` call that belongs to the session. For example, open a
session for TPCH with these arguments:

```json
{"catalog":"tpch","schema":"tiny","timezone":"UTC"}
```

Initial context is available in `read-only` mode too. In `full` mode, `USE`,
changes to session settings, named prepared statements, and transactions
require a valid ID. For example, send the following statements in separate
`execute` calls with the same ID:

```sql
START TRANSACTION READ ONLY
SELECT count(*) FROM nation
COMMIT
```

Call `close_session` with that ID when you finish. Closing, expiry, and a
normal client disconnect trigger a `ROLLBACK` attempt for a known open
transaction. These events don't commit changes or establish the outcome
of a lost `COMMIT` response. An ID belongs to the current MCP connection.
A concurrent call with a busy ID can return a busy error. The server doesn't
automatically replace a closed, invalid, or expired ID with a new connection.
See the [session contract](mcp-sessions.md).

## What to check in your result handler

- On success, read `structuredContent` (`structured_content` in the Python
  SDK). Match cells to `columns` by position.
- `row_count` counts returned rows. For DML, check `update_count`: zero is
  a known count of zero; `null` means the coordinator didn't report a count.
  DDL or CALL can complete without returning rows.
- `truncated: true` means the client received only the beginning of the
  result. A successful `execute` with `completion: "completed"` confirms
  that the statement completed, even when the row list is incomplete.
  If completion isn't confirmed, `execute` returns an error instead of
  a successful partial result.
- For errors, check MCP `isError` first. The legacy `query` tool reports an
  error as text; `execute` returns structured `message`, `error_name`,
  `error_code`, `query_id`, and `outcome`. Native errors preserve the Trino
  error code if received. A local error may lack both a code and an ID.
- Decode values using the [result contract](result-codecs.md). Preserve
  DECIMAL, NUMBER, and exact temporal values without rounding. A MAP with
  non-string SQL keys uses `entries`; a key tagged
  `trino-object-value-to-string` contains opaque text rather than a parsed
  structure. VARBINARY and VARIANT use different wrappers.

If `outcome: "outcome_unknown"`, verify the result before retrying a write,
CALL, or `COMMIT`. The server doesn't automatically resubmit potentially
executed SQL after a network error. Check the actual effect with a separate
read, a known `query_id`, or your operation log. The absence of an ID doesn't
prove the request never reached Trino. Even `TRINO_RESULT_LIMIT` without an
unknown outcome can mean the statement completed and the response exceeded
the limit. See the [execution contract](mcp-execution.md#execution-errors)
for error categories and examples.

## If you are switching from Akko

For reads, replace `execute_query` with `query` and `explain_query` with
`explain`. If you use a custom CA, copy the path from Akko's `TRINO_VERIFY`
to `TRINO_CA_BUNDLE`. Change your handler to read `structuredContent`
instead of extracting JSON from a text block on success, and check MCP
`isError`. Compare metadata pagination, binary and MAP encoding, and
truncation fields, as they differ. See [comparable scenarios on Trino
484](comparison.md).

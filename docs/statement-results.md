# SQL statement results

`TrinoClient.execute_statement` is the internal execution layer. The report
on this page tests it directly. The public [MCP execute](mcp-execution.md)
tool returns a `StatementResult` after a separate access check. The six
existing read tools still return `QueryResult`.

The internal result extends the existing columns, rows, and size limits:

| Field | Meaning |
| --- | --- |
| `row_count` | Number of rows retained in the response. |
| `update_type` | Statement classification reported by the coordinator, or `null`. |
| `update_count` | Number of affected rows reported by the coordinator, including zero, or `null`. |
| `warnings` | Original warning structure: `warningCode: {code, name}` and `message`. |
| `completion` | `completed` only after a successful terminal response from the coordinator. |

An INSERT that returns `[[2]]` has `row_count: 1` and `update_count: 2`.
An INSERT that adds no rows returns `[[0]]` and `update_count: 0`. Zero
differs from a missing count. DDL can complete without columns, rows, or an
update count. In Trino 484, CALL returns the `metric_name` and
`metric_value` columns even when the procedure produces no metric rows.

An update count or `FINISHED` in the statistics does not by itself confirm
completion. The executor reads pages until it receives a response without
`nextUri`. A late error supersedes an earlier update count. If a result
limit prevents the executor from confirming completion, the internal API
raises `ExecutionError(outcome="outcome_unknown")`. Canceling a query does
not confirm a rollback or make it safe to retry.

The byte limit covers the compact UTF-8 structured JSON, including final
metadata. When enforcing the limit, the server includes metadata updates
it has already received. A late warning can cause it to remove only whole
rows from the end. If the metadata alone exceeds the limit after confirmed
completion, `TRINO_RESULT_LIMIT` preserves the query ID and reports that
the result is unavailable. If completion is unknown, the server reports
`TRINO_RESULT_INCOMPLETE` and `outcome_unknown`. If an open managed
transaction has unread result pages, its session ID stops accepting commands
even when cancellation is unconfirmed.

The coordinator sends cumulative warning snapshots. The collector preserves
order, includes new warnings from later pages, and deduplicates whole warning
objects. [Metadata tests](../tests/test_execution_metadata.py) and
[statement result tests](../tests/test_statement_results.py) cover late errors,
early update counts, empty terminal pages, duplicate warnings, and malformed
metadata. All live cases returned an empty warning list, so this run did not
verify generation of a real warning.

The [live smoke test](../scripts/trino_statement_smoke.py) passed **94 of 94
checks across eight cases** on Trino 484 with driver 0.341.0 and Python
3.13.14. It used a disposable instance with verified HTTPS, a trusted CA,
and Basic authentication. Application statements ran through
`TrinoClient.execute_statement`. Separate official-driver queries verified
the Memory data and the state of the target query.

| Case | Observed result |
| --- | --- |
| SELECT timestamp(12) and VARBINARY | `2024-01-02T03:04:05.123456789012` and `{"base64":"AP8="}`; no update metadata. |
| CREATE SCHEMA and CREATE TABLE | Empty columns and rows, the corresponding `update_type`, and no update count. |
| INSERT of zero and two rows | `update_count` was 0 and 2, respectively. Both responses had `row_count: 1`. The table contents were checked separately. |
| CALL kill_query | Only the test's own query moved from `RUNNING` to `FAILED`. The procedure returned no metric rows or update count. |
| DROP TABLE and DROP SCHEMA | Empty result and the corresponding `update_type`. The test confirmed the owned schema was gone. |

All eight responses had `completion: "completed"` and `truncated: false`.
CALL returned `metric_name varchar` and `metric_value bigint`. The target
query was closed and the test schema was removed.

The test generates a random schema name, refuses to use an existing schema,
and removes only the objects it owns. The CALL targets a TPCH query started
by the test itself, with unread output and a bounded runtime. The report
replaces random SQL identifiers with placeholders and omits credentials,
addresses, local paths, and query IDs.

To reproduce the run, start a [local fixture](local-trino.md), then run:

```sh
.venv/bin/python scripts/trino_statement_smoke.py
```

The sanitized result is saved in
[`evidence/statement-trino-484.json`](evidence/statement-trino-484.json).
This evidence covers internal execution, Memory, and the selected Trino
484 system procedure. It does not establish public MCP write access,
behavior across all connectors and procedures, safe retries, transaction
behavior, or performance.

### Query timeouts (6.1)

`TRINO_QUERY_TIMEOUT_SECONDS` covers the time from queuing an `execute`
worker through reading the result. It also sets Trino's
[`query_max_run_time`](https://trino.io/docs/current/admin/properties-query-management.html#query-max-run-time),
which includes coordinator queuing and planning.
`TRINO_REQUEST_TIMEOUT_SECONDS` caps each HTTP exchange, subject to the
remaining query time. A busy managed session returns a busy error without
waiting, and another session can proceed independently. Waiting for an
execution worker counts toward the overall deadline.

Local `TRINO_QUERY_TIMEOUT` and `TRINO_REQUEST_TIMEOUT` errors include the
query ID when available. A terminal error from Trino keeps its original
code. An incomplete operation after possible full-mode SQL submission
reports `outcome_unknown`; a local timeout does not guarantee rollback.
The server does not resubmit SQL. If the driver has the next page URI,
closing the cursor attempts cancellation. Cleanup has its own short time
budget, so a response can arrive after the execution deadline. An affected
session is invalidated when completion cannot be confirmed after submission.

# Forwarding native SQL and parameters

`StatementExecutor(settings).execute(sql, parameters=None, session_id=None,
max_rows=None)` is the internal service verified in tasks 3.2–3.3. The public
MCP [execute tool](mcp-execution.md) uses it. Existing read tools retain their
contract.

Forwarding arbitrary native SQL requires explicitly setting
`TRINO_ACCESS_MODE=full`. The service passes the original SQL to the official
driver without a SQLGlot round trip, splitting on semicolons, or binding
parameters itself. Trino validates grammar and permissions. One call does not
become a sequence of SQL statements.

The [live test](../scripts/trino_native_smoke.py) uses only settings from its
local fixture, after verifying ownership, HTTPS, the CA, Basic authentication,
and Trino 484. It creates a new Memory schema, refuses to use an existing one,
and removes its own objects after the run.

On Trino 484, driver 0.341.0, and Python 3.13.14, **107 checks passed across
12 cases**. Eight successful responses contained `completion: "completed"`,
`truncated: false`, and an empty warning list. Three policy checks sent no
SQL POST. The invalid batch was forwarded unchanged in a single POST and
the coordinator rejected it with `SYNTAX_ERROR`, code 1, and an available
query ID; the first table did not appear. After DROP, the test verified that
the schema it owned no longer existed.

| Check | Observed behavior |
| --- | --- |
| Native SQL UDF | The `BEGIN ...; ...; END` body, a Cyrillic comment, and CRLF reach Trino unchanged; the function returns 42. |
| Exact literals | `timestamp(12)` preserves 12 fractional digits; `DECIMAL(38,18)` preserves the original value. |
| Multiple top-level statements | The coordinator returns `SYNTAX_ERROR`; the first CREATE does not create a table. |
| Driver parameters | BIGINT above JavaScript's exact integer range, DOUBLE, DECIMAL, a negative and an upper-bound date via CAST, a Python date, quotes, and NULL are returned exactly. |
| Mutation with parameters | INSERT stores SQL-like text as data. The target table exists and contains exactly the inserted row. |
| Stateless EXECUTE IMMEDIATE | Direct `EXECUTE IMMEDIATE 'SELECT ? AS answer' USING 42` works without a session. |
| Read-only | CREATE and a mutating EXECUTE IMMEDIATE are rejected before SQL is sent, and the table is absent. |
| Stateful SQL without a session | `USE` is rejected before SQL is sent. |

A transparent wrapper around the public `requests.adapters.HTTPAdapter.send`
observes forwarding without parameters. The wrapper compares the POST body
against the original `sql.encode("utf-8")` and counts submissions. The request
passes to the original adapter unchanged. The report retains only comparison
results and counters; it does not save headers, addresses, or bodies with
generated identifiers.

The exact observed values were `2024-01-02T03:04:05.123456789012` and
`12345678901234567890.123456789012345678`. Bound parameters preserved
`9007199254740993`, `1.25`, the dates `-2001-08-22`, `9999-12-31`, and
`2024-02-29`, a string containing a quote and SQL-like text, and `NULL`.

When given a separate `parameters` argument, the official driver builds
`EXECUTE IMMEDIATE ... USING ...`. The test checks for one application
statement submission and allows a separate driver probe,
`EXECUTE IMMEDIATE 'SELECT 1'`. An independent Memory read also verifies
INSERT. Both bound calls produced exactly one application submission. No
additional probes occurred because earlier fixture queries had populated the
driver's capability cache. The test does not replace driver methods or
interpolate values into executable SQL.

Direct EXECUTE IMMEDIATE and ordinary SELECT with a separate parameter array
are independent paths. This test makes no claim about layering an EXECUTE
IMMEDIATE wrapper by also supplying `parameters` to an EXECUTE IMMEDIATE
statement. Context-changing statements require a
[managed session](mcp-sessions.md); this test covered only the rejection of a
one-off call.

To reproduce the test, start the [local fixture](local-trino.md), then run:

```sh
.venv/bin/python scripts/trino_native_smoke.py
```

The sanitized result is in
[`evidence/native-trino-484.json`](evidence/native-trino-484.json).
It covers the internal service, the tested parameter types, Memory, and Trino
484. The test does not establish public MCP write support or cover every
connector, network retries, transactions, or performance.

## Input policy and sessions

`TRINO_MAX_SQL_LENGTH` limits the original SQL to 100000 characters by
default, with a permitted range of 1–100000. Empty text and text made only of
whitespace or complete comments are rejected before connecting. In `full`
mode, whitespace around the SQL, comments, and a trailing semicolon are all
preserved. Trino's
[`singleStatement: statement EOF`](https://github.com/trinodb/trino/blob/484/core/trino-grammar/src/main/antlr4/io/trino/grammar/sql/SqlBase.g4#L30-L32)
rule validates the whole input, and semicolons inside a SQL UDF are preserved.

In `read-only`, the service allows existing SELECT, CTE, VALUES, and set
operations; a restricted set of SHOW CATALOGS/SCHEMAS/TABLES/COLUMNS/FUNCTIONS/SESSION
and DESCRIBE/DESC statements; and non-executing EXPLAIN with known TYPE and
FORMAT options over allowed reads. It rejects unrecognized metadata forms and
passthrough queries. Existing MCP `query` and `explain` use their original
guards and retain the same API.

USE, SET/RESET, roles and authorization, prepared statements, and
START/COMMIT/ROLLBACK require a managed session. In `full` mode, a valid ID
permits USE and SET/RESET for time zone, PATH, roles, and authorization, as
well as named prepared statements and native transaction commands. The server
forwards `START TRANSACTION` and its options unchanged. The server still owns
`query_max_run_time`. Before storing a `PREPARE ... FROM` body, it checks the
statement prefix: transaction commands and changes to `query_max_run_time`
cannot be stored under a name. Unknown, foreign, closed, and expired IDs are
rejected before SQL submission. See the [session contract](mcp-sessions.md).

`DESCRIBE OUTPUT (query)` is a standalone native form, whereas
`DESCRIBE INPUT/OUTPUT prepared_name` requires a session.
`EXECUTE IMMEDIATE` with a SQL string literal is classified by its contents.
Trino's [QueryPreparer](https://github.com/trinodb/trino/blob/484/core/trino-main/src/main/java/io/trino/execution/QueryPreparer.java#L61-L89)
parses and executes the inner statement, so wrapping SET, USE, or COMMIT does
not make it stateless. IMMEDIATE without a string literal can refer to a
prepared statement name and also requires a session. A transaction command
inside an `EXECUTE IMMEDIATE` literal is tracked like a direct command.

This is a prefix check, with no full SQL parser. It recognizes ASCII keywords
and whitespace, CR/LF boundaries, non-nested block comments, and the exact
decoding of regular and U& literals with UESCAPE from the
[Trino 484 grammar](https://github.com/trinodb/trino/blob/484/core/trino-grammar/src/main/antlr4/io/trino/grammar/sql/SqlBase.g4)
and [AstBuilder](https://github.com/trinodb/trino/blob/484/core/trino-parser/src/main/java/io/trino/sql/parser/AstBuilder.java#L4554-L4632).
The coordinator validates unrecognized `full` mode syntax. The server does
not rewrite BOM or Unicode whitespace into different SQL. Trino 484 does not
support nested dynamic wrappers, and the local scanner also enforces a
16-level limit.

For ordinary SQL, the service passes the `parameters` array to the public
`cursor.execute(sql, parameters)` API. The driver can issue its own internal
PREPARE, EXECUTE, and DEALLOCATE statements under a driver-generated name.
For a named user `EXECUTE`, pass values in the native `USING` clause.
MCP does not substitute values for `?` or rewrite prepared statements.
Transaction commands reject a nonempty `parameters` array so the driver does
not wrap them automatically. Local validation errors omit raw SQL and values.

[Wire tests](../tests/test_native_execution.py) exercise the service with the
actual driver: exact forwarding, native errors, stateful statements rejected
before submission, both driver binding paths, and a single mutation submission
after a disconnect or HTTP 503. [Boundary tests](../tests/test_statement_policy.py)
cover the lexer, Unicode literals, read-only wrappers, and the absence of
SQLGlot calls in `full` mode. Losing confirmation of a transaction command
blocks further SQL for that session ID and returns `outcome_unknown`. Broader
network error classification was tracked in task 6.3. The absence of a retry
does not establish that a write had no effect.

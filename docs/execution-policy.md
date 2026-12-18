# Access mode

The server validates `TRINO_ACCESS_MODE` at startup. The only valid values
are `read-only` and `full`; the default is `read-only`. An unknown value
stops startup before the MCP server is created or a connection to Trino is
opened. Set the mode in the process environment or in a file passed with
`--env-file`. Environment variables take precedence, and the server does
not load `.env` automatically.

```dotenv
TRINO_ACCESS_MODE=read-only
```

The mode is fixed after validation. It is an MCP policy and is not passed
to the driver as a Trino connection setting or session property. SQL,
comments, cell values, and tool arguments cannot change the execution mode.

## Execution behavior

Both modes expose `execute` and `get_capabilities` over MCP. With
`TRINO_ACCESS_MODE=full`, `execute` accepts native SQL for reads, DML, DDL,
CALL, and administrative statements, subject to Trino permissions.
`get_capabilities` reports the active mode and limits without connecting.
An `execute` call without a session ID uses a fresh connection for that
statement. A [managed session](mcp-sessions.md) lets you set the initial
context without changing the configured access mode.

In full mode with a valid session ID, `execute` accepts USE, SET/RESET
SESSION, TIME ZONE, PATH, ROLE, SESSION AUTHORIZATION, named prepared
statements, and `START TRANSACTION`, `COMMIT`, and `ROLLBACK`. These commands
are rejected before SQL submission in read-only mode or without a session
ID. The server checks the body of `PREPARE ... FROM`: commands that modify
`query_max_run_time` and transaction commands cannot be stored under a name.
For transaction control, pass the SQL without a separate `parameters`
array. See the [public MCP contract](mcp-execution.md).

`query` and `explain` apply the same policy in either mode. Recognized
SELECT, CTE, set-operation, and VALUES queries pass the read check. The
server rejects mutations, DDL, CALL, stateful statements, batches, unknown
syntax, EXPLAIN ANALYZE, and known connector passthrough functions before
connecting. Discovery builds SQL from quoted identifiers and bound
parameters so that names and comments cannot become instructions. Result
schemas, limits, and read-only annotations stay the same. Trino permissions
and connector limits are enforced separately.

The internal `TrinoClient` methods adapt the official driver. User SQL is
checked at the existing MCP tool handlers and by the mode-aware
[StatementExecutor](native-execution.md) for `execute`. That layer checks
the mode on every `execute` call.

## Verification

[Configuration tests](../tests/test_config.py) cover the default, both modes,
strict validation, immutability, separation from driver kwargs, explicit
dotenv loading, and environment precedence. [CLI tests](../tests/test_cli.py)
check that the mode reaches startup and invalid values stop startup before
the server or a connection is created, without exposing the invalid secret
value or writing to stdout. [Policy tests](../tests/test_access_policy.py)
confirm that prohibited SQL is rejected before transmission in both modes.
They also verify reads through real MCP and the official driver with a
test coordinator.

[N-contract and N-live](native-execution.md) check the internal executor's
preservation of full SQL, the coordinator's single-statement parser, binding,
and stateful prefixes. The public path is tested separately on
[Trino 484](mcp-execution.md) and in
[MCP stdio protocol tests](../tests/test_mcp_execute.py).

See the [execution policy specification](../openspec/changes/enable-full-trino-compatibility/specs/execution-policy/spec.md)
and the [compatibility matrix](compatibility-matrix.md) for coverage status.

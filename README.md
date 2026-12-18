# just-another-mcp-trino

Python MCP server for using Trino from Codex, Claude Desktop, and other stdio
clients. The default `read-only` mode lets you browse schemas and read tables.
Writes, DDL, procedures, and transactions require `full` mode and the
corresponding Trino permissions.

Results are returned as structured JSON with size limits, preserving the
precision of `timestamp(12)` and `DECIMAL`. If the outcome of a write or
`COMMIT` is unknown, the server reports `outcome_unknown` and does not
automatically retry the SQL.

## Quick start

Install [version 0.2.0 from PyPI](https://pypi.org/project/just-another-mcp-trino/0.2.0/):

```sh
uv tool install --python 3.13 'just-another-mcp-trino==0.2.0'
```

[Connect Codex or Claude Desktop and run your first query](https://github.com/wa-pis/just-another-mcp-trino/blob/main/docs/getting-started.md).
The wheel and source distribution are also available in the
[GitHub release](https://github.com/wa-pis/just-another-mcp-trino/releases/tag/v0.2.0).

## Documentation

- [Configuration and authentication](https://github.com/wa-pis/just-another-mcp-trino/blob/main/docs/configuration.md): Trino settings, TLS, and authentication methods.
- [Codex guide](https://github.com/wa-pis/just-another-mcp-trino/blob/main/docs/codex.md): authentication profiles, spooling, and transactions in `full` mode.
- [SQL results](https://github.com/wa-pis/just-another-mcp-trino/blob/main/docs/result-codecs.md) and [MCP execution and errors](https://github.com/wa-pis/just-another-mcp-trino/blob/main/docs/mcp-execution.md).
- [Compatibility matrix](https://github.com/wa-pis/just-another-mcp-trino/blob/main/docs/compatibility-matrix.md): tested versions, connectors, and known limits.
- [Upgrading from 0.1.1](https://github.com/wa-pis/just-another-mcp-trino/blob/main/docs/migration.md) and [contributing](https://github.com/wa-pis/just-another-mcp-trino/blob/main/CONTRIBUTING.md).

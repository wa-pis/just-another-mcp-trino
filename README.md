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

Install the [package from PyPI](https://pypi.org/project/just-another-mcp-trino/)
in a Python virtual environment:

```sh
python -m pip install just-another-mcp-trino
```

Run `just-another-mcp-trino --docs` to open the quickstart offline, or follow
[Connect Codex and run your first query](https://github.com/wa-pis/just-another-mcp-trino/blob/main/docs/getting-started.md).
The wheel and source distribution are also available in the
[GitHub release](https://github.com/wa-pis/just-another-mcp-trino/releases/latest).

## Documentation

- [Documentation index](https://github.com/wa-pis/just-another-mcp-trino/blob/main/docs/README.md): setup, authentication, SQL, sessions, results, and troubleshooting.
- [MCP tool reference](https://github.com/wa-pis/just-another-mcp-trino/blob/main/docs/mcp-tools.md): all ten tools, with examples and access requirements.
- [Compatibility matrix](https://github.com/wa-pis/just-another-mcp-trino/blob/main/docs/compatibility-matrix.md): tested versions, connectors, and known limits.

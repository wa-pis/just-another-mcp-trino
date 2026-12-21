# just-another-mcp-trino

Query Trino from Codex, Claude Desktop, or another stdio MCP client. The
server defaults to read-only and preserves timestamp and decimal precision.
Enable `full` mode for writes, DDL, procedures, and transactions.

## Quickstart

Install from [PyPI](https://pypi.org/project/just-another-mcp-trino/) in a
Python 3.11+ virtual environment:

```sh
python -m pip install just-another-mcp-trino
```

[Connect Codex and run your first query](https://github.com/wa-pis/just-another-mcp-trino/blob/main/docs/getting-started.md).
For the offline guide, run `just-another-mcp-trino --docs` (added after the
0.2.1 release).

[All documentation](https://github.com/wa-pis/just-another-mcp-trino/blob/main/docs/README.md)

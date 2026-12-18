# just-another-mcp-trino documentation

Use this Python MCP server to query Trino from Codex, Claude Desktop, or
another stdio MCP client. Start in `read-only` mode to explore and query
data. Use a separate `full` profile when you need writes or stateful SQL.
These guides describe 0.2.1; the compatibility matrix identifies the version
used for each test.

## Install and connect

- [Quickstart](getting-started.md): install from PyPI, a GitHub release, or
  source; connect a client over stdio and run a first query.
- [Configuration and authentication](configuration.md): set connection
  details, TLS trust, access modes, resource limits, and result delivery.
  Authentication options include none, Basic, JWT, mTLS, OAuth2, Kerberos,
  and GSSAPI.
- [Codex guide](codex.md): configure authentication profiles, compare direct
  and spooled results, and run writes and transactions on a disposable Trino.
- [Migration guide](migration.md): upgrade from 0.1.1 or switch from Akko.

## Discover data and run SQL

- [MCP tool reference](mcp-tools.md): browse catalogs, schemas, tables and
  columns; run a query or get its plan; execute SQL; manage a session; and
  check the active capabilities.
- [Access policy](execution-policy.md): compare read-only with full mode and
  see which statements require a session.
- [SQL execution and errors](mcp-execution.md): bind parameters, interpret
  update counts and errors, and handle timeouts, cancellation, and
  `outcome_unknown`.
- [Managed sessions](mcp-sessions.md): set initial catalog, schema, time zone
  and properties; change session state; use prepared statements; commit or
  roll back; and understand cleanup on close or disconnect.
- [Native SQL forwarding](native-execution.md): see how full mode preserves
  SQL and when the driver or coordinator handles syntax and bindings.

## Interpret results

- [Result encoding](result-codecs.md): read typed columns and positional
  rows, exact timestamps and decimals, arrays, maps, rows, binary values,
  and VARIANT payloads.
- [Statement results](statement-results.md): interpret warnings, statistics,
  completion, and row and byte limits.
- [Opaque and connector-specific types](opaque-compatibility.md) and
  [scalar result checks](scalar-compatibility.md): see which values pass
  through and which representations have been verified.
- [Trino protocol and spooling](protocol-compatibility.md): see supported
  headers, direct and spooled delivery, storage restrictions, and how to
  reproduce protocol checks.

## Check compatibility and test locally

- [Compatibility matrix](compatibility-matrix.md): see tested components,
  connector limits, and the difference between live and contract evidence.
- [Disposable Trino](local-trino.md) and [live corpus](live-corpus.md): start
  a local fixture or reproduce the compatibility checks.
- [Akko comparison](comparison.md): compare MCP interfaces and performance
  on the tested workloads.
- [Contributing](../CONTRIBUTING.md): set up the development environment
  and run the project's checks.

# Trino 484 compatibility matrix

The main compatibility corpus is the 2026-12-18 snapshot for **0.2.0**,
prepared under the OpenSpec change `enable-full-trino-compatibility`
(`b760250`). It retains the 0.1.1 baseline (`dace483`) for comparison.
Separate Codex smoke tests cover [read-only mode](evidence/codex-pypi-021-readonly-trino-484.json)
with PyPI **0.2.1**. On PyPI **0.2.2**, they cover
[stateless full mode](evidence/codex-pypi-022-full-trino-484.json),
[explicit Hive transactions](evidence/codex-pypi-022-hive-trino-484.json),
rollback on [session close](evidence/codex-pypi-022-hive-close-trino-484.json)
or [MCP stdin EOF](evidence/codex-pypi-022-hive-eof-trino-484.json),
[local OAuth2 and Kerberos/GSSAPI](evidence/codex-pypi-022-auth-trino-484.json),
[local JWT and mTLS](evidence/codex-pypi-022-jwt-mtls-trino-484.json),
and [spooling with MinIO](evidence/codex-pypi-022-spooling-minio-trino-484.json).
The rest of the matrix keeps the versions actually tested.

The matrix covers scalar, recursive, MAP, and opaque results (2.1–2.4);
metadata and completion (2.5); stateless MCP execution (3.1–3.5); and managed
sessions, from initial context through quotas, lifetime, context changes,
prepared statements, transactions, and cleanup (4.1–4.6). Tasks 5.1–5.5 cover
connection settings, secret handling, authentication, OAuth2, Kerberos/GSSAPI,
and spooling. Tasks 6.1–6.6 cover deadlines, cancellation, error classification,
ambiguous writes and COMMIT, result budgets, concurrency, and shutdown. See
the [corpus report](evidence/live-corpus-trino-484.json) and
[reproduction commands](live-corpus.md) for task 7.1, and the separate
[Akko rerun](comparison.md#current-checkout-comparison) for task 7.2.

Foundation write cases use the driver directly; value probes use read-only
MCP. E-live and N-live exercise internal TrinoClient and StatementExecutor
methods. X-live exercises public stateless `execute` over stdio on `73e8d3e`.
SES-contract and SES-live cover initial context and session ownership (4.1);
SES-limits-contract covers limits (4.2). The SES-state, SES-prepared, SES-tx,
and SES-cleanup evidence pairs cover context changes, prepared statements,
transactions, and session cleanup (4.3–4.6). The CON-config and CON-auth
evidence pairs cover initial connection settings and credential isolation
(5.1) and authentication (5.2). CON-oauth-contract, CON-negotiate-contract,
and CON-spool-contract/live cover 5.3–5.5. DEADLINE-, CANCEL-, ERROR-,
WRITE-FAULT-, LIMIT-, and LOAD- evidence covers 6.1–6.6 respectively.
CORPUS-live, AKKO-live, PY-contract, DOC-live, and PKG-contract/live cover
7.1–7.5. A matrix row does not replace the task's acceptance check.

## Versions and evidence scope

| Component | Tested baseline or target | Scope |
| --- | --- | --- |
| Server | Package 0.2.0 (`10a6c54`); historical baseline 0.1.1 (`dace483`) | The six existing read tools plus `execute`, `get_capabilities`, `open_session`, and `close_session`. Direct JSON by default, with a connection per call unless a `session_id` is reused. Live tests cover stateless full mode, initial read-only context, context updates, prepared statements, explicit transactions, and ROLLBACK when a managed full session is released. Contract tests cover quotas and concurrency separately. The main live corpus used the checkout; PKG-live tests installed 0.2.0 separately. |
| Trino | 484 | B-live uses local TPCH `tiny` with HTTPS Basic over MCP. F-live uses a separate disposable Memory/TPCH/system fixture through the driver. This does not certify other versions, connectors, or production loads. |
| Official Python driver | `trino==0.341.0`; project range `>=0.341,<0.342` | [Release 0.341.0](https://pypi.org/project/trino/0.341.0/) requires Python >=3.11. Driver support does not by itself mean the MCP server exposes a feature. |
| MCP | SDK 2.3.0, stdio | MCP over hosted HTTP is outside this change. The Trino HTTP protocol is covered separately. |
| Python | CPython 3.11.15, 3.12.13, 3.13.14, 3.14.6 | PY-contract covers pytest, static checks, and stdio wire tests from the checkout. See [Python and packaging](#python-and-packaging). PKG-contract uses separate clean wheel and sdist installs on the same versions. |

The official `/current/` pages linked here were labeled **Trino 484** on
2026-12-16. For stable references, use the tagged [type documentation](https://github.com/trinodb/trino/blob/484/docs/src/main/sphinx/language/types.md)
and [REST protocol](https://github.com/trinodb/trino/blob/484/docs/src/main/sphinx/develop/client-protocol.md).
Rerun the probes before carrying these statuses forward to another version.

## Status definitions

| Status | Required evidence |
| --- | --- |
| `verified-live` | Observed on a real Trino instance, with versions, connector, and scenario recorded. |
| `verified-contract` | A unit, fake-coordinator, or real MCP/driver contract test with an explicit scope. |
| `available-unverified` | The feature is documented or implemented, but the relevant scenario has not been tested. |
| `known-gap` | The API, behavior, codec, or required proof is missing; a next acceptance check is identified. |
| `not-available` | The tested configuration, version, or connector does not provide the feature; the reason is known. |
| `protocol-limited` | The wire representation imposes a confirmed limit. Tagged raw output does not count as structured decoding. |
| `failed` | The acceptance check returned an unexpected result; include the command, environment, and safe diagnostics. |

An untested composite key is not enough to claim `protocol-limited`, and a
missing module is not enough to claim `not-available`. Mixed rows distinguish
verified behavior from remaining gaps.

## Existing evidence

- **PKG-contract** — [Artifact checks](../scripts/check_package_artifacts.sh)
  and [MCP stdio smoke test](../scripts/trino_installed_package_smoke.py) for
  0.2.0. Wheel and sdist are installed in separate clean environments outside
  the checkout. Checks cover version, entry point, dependencies without
  optional auth extras, exact `timestamp(12)`, read-only rejection before
  SQL reaches the wire, and native CREATE/INSERT in `full` on a local HTTP
  wire fixture.
- **PKG-live** — Each installed artifact passed 32 assertions, 11 tool calls,
  and one `tools/list` on CPython 3.13.14 (macOS arm64) and disposable Trino
  484 with HTTPS Basic. The run covered exact `timestamp(12)`, rejection of
  writes in read-only mode and through legacy `query` even in full mode, and
  native CREATE/INSERT/SELECT/DROP in a separate Memory namespace. INSERT
  reported `update_count=1`; SELECT returned 42. This does not replace the
  live corpus.
- **CODEX-PYPI-021-READONLY-live** — [Run report](evidence/codex-pypi-021-readonly-trino-484.json):
  A fresh Codex App Server session loaded PyPI 0.2.1 through `trino-local`.
  `get_capabilities` reported `read-only`. On local Trino 484 with HTTPS
  Basic, `query` counted 25 TPCH nations and `execute` accepted a SELECT.
  An `INSERT` targeting a nonexistent TPCH table was rejected by the MCP
  policy before reaching Trino. This run covers the read-only profile.
- **CODEX-PYPI-live** — [Run report](evidence/codex-pypi-020-trino-484.json):
  Codex App Server 0.179.0-alpha.5.1 launched PyPI 0.2.0 over stdio. On local
  Trino 484 with HTTPS Basic and `full`, CREATE SCHEMA, CREATE TABLE, ALTER
  TABLE, and DROP succeeded in Memory. INSERT reported `update_count=2`
  and a separate connection verified both rows. `CALL system.runtime.kill_query`
  changed its own test query from `RUNNING` to `FAILED` with
  `ADMINISTRATIVELY_KILLED`. The test schema and fixture were removed.
- **CODEX-PYPI-022-FULL-live** — [Run report](evidence/codex-pypi-022-full-trino-484.json):
  Codex App Server 0.179.0 ran the PyPI 0.2.2 wheel in `full` mode on a
  separate local Trino 484 with HTTPS Basic. In its own Memory schema, it
  created a table, inserted two rows (`update_count=2`), and added a column.
  Both Codex and an independent Trino connection read back the rows.
  `CALL system.runtime.kill_query` completed and moved its own test query
  from `RUNNING` to `FAILED`. The table, schema, and fixture were removed;
  `trino-local` stayed in `read-only`, with no change to the Codex config.
- **CODEX-PYPI-022-HIVE-live** — [Run report](evidence/codex-pypi-022-hive-trino-484.json):
  Codex App Server 0.179.0 ran the PyPI 0.2.2 wheel in `full` mode on a
  separate local Trino 484 with Hive and multi-statement writes enabled.
  Two managed sessions each reported `update_count=1` for their INSERT.
  Stateless Codex queries and an independent Trino connection both read
  `[]` before COMMIT and `[[1]]` after it, and `[[1]]` both before and
  after ROLLBACK of row 2. Trino reported both terminal statements as
  `FINISHED`, with no open transactions after either. The test schema and
  fixture were removed; `trino-local` stayed in `read-only`.
- **CODEX-PYPI-HIVE-live** — [Run report](evidence/codex-pypi-020-hive-trino-484.json):
  PyPI 0.2.0 via Codex App Server 0.179.0-alpha.5.1, Trino 484 with a Hive
  file metastore and HTTPS Basic. In two managed sessions, each INSERT
  reported one updated row. A separate connection read `[]` before COMMIT
  and `[[1]]` after it, and `[[1]]` both before and after ROLLBACK. Trino
  reported one COMMIT and one ROLLBACK as `FINISHED`. The sessions closed
  with no remaining transactions; the test schema and fixture were removed.
- **CODEX-PYPI-HIVE-CLOSE-live** — [Run report](evidence/codex-pypi-020-hive-close-trino-484.json):
  the same Codex and package versions, separate Trino 484, Hive file
  metastore, and HTTPS Basic. After INSERT in an open transaction,
  `close_session` returned `{"closed": true}`. Trino recorded exactly one
  `FINISHED` ROLLBACK and no remaining transaction. An independent SELECT
  found only the original row. Reusing the session ID failed before any SQL
  was sent to Trino.
- **CODEX-PYPI-HIVE-EOF-live** — [Run report](evidence/codex-pypi-020-hive-eof-trino-484.json):
  the same Codex and package versions, separate Trino 484, Hive file
  metastore, and HTTPS Basic. After INSERT in a managed session, controlled
  stdin EOF caused the MCP process to exit with code 0 without
  `close_session`. Trino recorded one `FINISHED` ROLLBACK, no COMMIT, and no
  remaining transaction. An independent SELECT returned `[[1]]` both before
  and after EOF: the uncommitted row did not persist.
- **CODEX-PYPI-022-HIVE-CLOSE-live** — [Run report](evidence/codex-pypi-022-hive-close-trino-484.json):
  Codex App Server 0.179.0 ran the PyPI 0.2.2 wheel in `full` mode on a
  separate local Trino 484 with Hive. INSERT of row 2 reported
  `update_count=1` inside a managed transaction. Without sending COMMIT
  or ROLLBACK, the client called `close_session` and got `{"closed": true}`.
  Stateless Codex queries and an independent Trino connection both read
  `[[1]]` before and after the close. Trino recorded one `FINISHED` ROLLBACK,
  no COMMIT, and no open transactions afterward. The closed handle and a
  repeated close were rejected before any new SQL reached Trino. The test
  schema and fixture were removed; `trino-local` stayed in `read-only`.
- **CODEX-PYPI-022-HIVE-EOF-live** — [Run report](evidence/codex-pypi-022-hive-eof-trino-484.json):
  Codex App Server 0.179.0 ran the PyPI 0.2.2 wheel in `full` mode on a
  separate local Trino 484 with Hive. After an INSERT reported
  `update_count=1` inside a managed transaction, a relay closed the MCP
  process's stdin. The process exited with code 0 without a `close_session`
  call, and Codex kept responding through a separate profile. Both a
  stateless Codex query and an independent Trino connection read `[[1]]`
  before and after EOF. Trino recorded one `FINISHED` ROLLBACK, no COMMIT,
  and no open transactions afterward. The test schema and fixture were
  removed; `trino-local` stayed in `read-only`.
- **CODEX-PYPI-AUTH-live** — [Run report](evidence/codex-pypi-020-auth-trino-484.json):
  Codex App Server 0.179.0-alpha.5.1 launched PyPI 0.2.0 over stdio in
  read-only mode against two local Trino 484 fixtures using HTTPS with a
  trusted CA. On the first, OAuth2 authorization code flow worked with
  Keycloak 26.4.7: two `query` calls needed two sign-ins, but two `execute`
  calls in one managed session needed one sign-in and the session closed
  successfully. A test browser helper reached the sign-in form and received
  HTTP 200 from the Trino callback. With the browser disabled, Codex received
  an MCP error advising how to enable sign-in; the helper did not start. On
  the second fixture, `kerberos` and `gssapi` each ran two queries with a
  ticket from a local MIT KDC and refused an empty ticket cache. Successful
  queries verified `current_user` and the Trino version. The fixtures were
  removed; `trino-local` stayed read-only.
- **CODEX-PYPI-022-AUTH-live** — [Run report](evidence/codex-pypi-022-auth-trino-484.json):
  Codex App Server 0.179.0 ran the PyPI 0.2.2 wheel in `read-only`
  against two separate local Trino 484 coordinators with verified HTTPS.
  With Keycloak 26.4.7, a test browser helper signed in once for two reads
  in one managed session, and twice for two stateless reads. The helper
  submitted the real Keycloak form and received HTTP 200 on each Trino
  callback. Disabling browser launch blocked the read without starting the
  helper. On the separate MIT KDC fixture, Kerberos and GSSAPI each ran two
  reads with a ticket and both rejected an empty ticket cache. In both
  fixtures, the successful queries verified the mapped user and Trino
  version. The fixtures were removed; `trino-local` stayed in `read-only`.
- **CODEX-PYPI-JWT-MTLS-live** — [Run report](evidence/codex-pypi-020-jwt-mtls-trino-484.json):
  Codex App Server 0.179.0-alpha.5.1 launched the PyPI 0.2.0 wheel over stdio
  in read-only mode against two independent local HTTPS Trino 484 fixtures.
  On both, `query` and managed `execute` verified `current_user` and the
  Trino version; sessions closed. The JWT fixture accepted a valid RS256
  token and returned HTTP 401 for a missing token, wrong issuer or audience,
  and expiry. The mTLS fixture accepted a trusted client certificate,
  returned HTTP 401 without a certificate, and rejected the same subject
  from an untrusted CA during the TLS handshake. Codex `execute` returned
  `TRINO_AUTHENTICATION_ERROR` for HTTP 401 and `TRINO_TLS_ERROR` for
  the TLS rejection. None returned a query ID. The fixtures were removed;
  `trino-local` stayed read-only.
- **CODEX-PYPI-022-JWT-MTLS-live** — [Run report](evidence/codex-pypi-022-jwt-mtls-trino-484.json):
  Codex App Server 0.179.0 ran the PyPI 0.2.2 wheel in `read-only`
  against separate local JWT-only and certificate-only Trino 484
  coordinators with verified HTTPS. Both profiles verified the mapped user
  and Trino version in stateless and managed reads, then closed their
  managed sessions. The JWT fixture accepted a valid RS256 token and
  returned HTTP 401 when the token was missing, had expired, or had the
  wrong issuer, audience, or signature. The mTLS fixture accepted a trusted client
  certificate, returned HTTP 401 without a certificate, and rejected a
  certificate with the same subject from an untrusted CA during TLS.
  Codex returned `TRINO_AUTHENTICATION_ERROR` for HTTP 401 and
  `TRINO_TLS_ERROR` for the TLS rejection. No rejected call returned a
  query ID. The fixtures were removed; `trino-local` stayed in `read-only`.
- **CODEX-PYPI-SPOOL-MINIO-live** — [Run report](evidence/codex-pypi-020-spooling-minio-trino-484.json):
  Codex App Server 0.179.0-alpha.5.1 used the PyPI 0.2.0 wheel against a
  separate Trino 484 with MinIO and `COORDINATOR_PROXY`. The direct baseline
  and the `json`, `json+lz4`, and `json+zstd` spool modes returned the same
  72 rows, seven typed columns, and result digest, including exact
  `TIMESTAMP(12)` and no truncation. Trino confirmed each encoding and
  disabled inline segments. MinIO recorded no object operations for direct
  and six puts, gets, and deletes per spool mode, with no errors. This
  confirms actual object retrieval through the coordinator; it does not
  cover direct client access to object storage, worker redirects, SSE-C,
  or performance.
- **CODEX-PYPI-022-SPOOL-MINIO-live** — [Run report](evidence/codex-pypi-022-spooling-minio-trino-484.json):
  Codex App Server 0.179.0 ran the PyPI 0.2.2 wheel in `read-only` on a
  separate local Trino 484 with MinIO and `COORDINATOR_PROXY`. The
  `direct`, `json`, `json+lz4`, and `json+zstd` profiles returned identical
  structured results: 72 rows, seven typed columns, exact `TIMESTAMP(12)`,
  and no truncation. Trino confirmed each negotiated encoding and that
  inlining was disabled. MinIO recorded no object operations for direct
  and six puts, gets, and deletes per spooled encoding, with no errors.
  The fixture was removed; `trino-local` stayed in `read-only`.
- **DOC-live** — [README](../README.md), [configuration](configuration.md),
  [migration](migration.md), and [JSON codecs](result-codecs.md). In task
  7.4, commands from the Codex and Claude Desktop configurations ran over
  MCP stdio with `uv run --locked` on one disposable Trino 484 with HTTPS
  Basic. 59 assertions, 25 tool calls, and one `tools/list` covered the
  read-only default, explicit full opt-in, exact timestamp(12) and negative
  date binding, CREATE/INSERT/SELECT/DROP in an isolated Memory schema,
  a TPCH read transaction and session close, explicit dotenv loading, and
  environment precedence. This run checked the configuration commands.
- **B-live** — [Recorded 0.1.1 comparison with Akko](comparison.md): 22 MCP
  calls per server, 96/96 assertions total after the temporal fix, with
  typed and VARCHAR temporal probes and nested SELECT. Assertion counts
  are not SQL counts and do not imply exhaustive coverage.
- **AKKO-live** — [Rerun](comparison.md#current-checkout-comparison),
  [report](evidence/akko-comparison-trino-484.json), and
  [runner](../scripts/trino_mcp_akko_comparison.py). Commit `408fac7` and
  Akko 0.10.2 shared Trino 484, TPCH `tiny`, HTTPS Basic, catalog `tpch`,
  UTC, and no default schema. One `tools/list` and 19 tool calls per server
  (15 accept SQL, four return metadata). This server passed 105 assertions,
  Akko 106; these are neither timings nor rankings. Both preserved the
  tested values and enforced limits. Formats, metadata, and error signals
  differ. Wire SQL submission counts and timings were not measured.
- **CORPUS-live** — [Current implementation rerun](evidence/live-corpus-trino-484.json)
  on owned Trino 484 containers. The report and [reproduction guide](live-corpus.md)
  separate MCP stdio, DBAPI/HTTP, and local TLS contracts. Coverage includes
  both modes, types, SQL, session isolation, Hive commit/rollback, four result
  delivery modes, Basic/none, deadlines, cancellation, and a lost response
  after a write. The report lists untested external integrations and
  connector and protocol limits.
- **B-contract** — Existing [client](../tests/test_client.py),
  [SQL policy](../tests/test_sql.py), [server](../tests/test_server.py),
  [configuration](../tests/test_config.py), [CLI](../tests/test_cli.py),
  [value conversion](../tests/test_values.py), and
  [driver/MCP integration with a fake coordinator](../tests/test_end_to_end.py)
  tests. These 152 baseline tests reran in 3.28 s on CPython 3.13.14. The
  count and timing do not describe the expanded suite.
- **F-live** — [Foundation evidence](evidence/foundation-trino-484.json) and
  [commands](local-trino.md): local Trino 484, CPython 3.13.14, driver 0.341.0.
  Calls went directly through the official driver without the MCP session or
  `execute` API. Image `trinodb/trino:484`, image ID
  `sha256:0d22d9d4333a49dbb3194118d9a14e6726ed90f7eb76afdfe883df90a8b6ece1`.
  SQL passed with TLS verification and Basic auth; absent credentials and a
  wrong password received 401. This does not verify a healthy no-auth profile.
- **F-contract** — Nine fixture [safety unit tests](../tests/test_local_fixture.py)
  passed. The full foundation suite had **184 passes in 3.25 s** (152
  baseline, 23 protocol, and nine fixture). See the [progress log](../openspec/changes/enable-full-trino-compatibility/progress.md).
- **P-contract** — [Protocol inventory](protocol-compatibility.md): 23
  [wire/MCP cases](../tests/test_protocol_contract.py), 20
  [interval cases](../tests/test_interval_protocol.py) including two scoped
  IPv6 cases, and four [TLS and cleanup checks](../tests/test_result_session_client.py).
  All 47 passed. The connection factory uses ResultSession with
  PARAMETRIC_INTERVAL. The historical SqlPathSession was tested separately;
  production PATH uses ResultSession from task 4.3 onward (SES-state-contract).
  Driver headers, pages, errors, and its public transaction lifecycle were
  tested separately from managed MCP sessions.
- **S-live** — [Scalar report](evidence/scalar-trino-484.json) and
  [reproduction guide](scalar-compatibility.md): 30/30 MCP calls, 15 groups
  across two profiles, and 150 scalar columns per profile (300 values).
  Standard: 100 rows/100000 bytes, query/request 30/10 s. Bounded: one
  row/8192 bytes, 20/5 s. Neither truncated. All four temporal families passed
  every precision P=0..12 with independent rounding checks. The unmodified
  driver reference confirmed legacy interval metadata and loss of fractional
  precision without the capability.
- **S-contract** — Two [scalar wire/MCP tests](../tests/test_scalar_contract.py):
  38 columns with actual wire JSON values and the same set of typed NULLs.
  Checked declared types, two pages, and the PARAMETRIC_INTERVAL request header.
- **R-live** — [Recursive report](evidence/recursive-trino-484.json);
  `.venv/bin/python scripts/trino_recursive_smoke.py`. Five SELECT cases,
  31/31 assertions. Trino 484, driver 0.341.0, Python 3.13.14, TLS Basic,
  real MCP stdio and a direct-driver reference; cap 10 rows/8192 bytes.
  ARRAY/ROW covered duplicate, quoted, and unnamed fields, NULL and empty
  values, and timestamp(12). qdigest was only verified as raw base64 alongside
  typed sibling values.
- **R-contract** — Two [recursive driver/MCP tests](../tests/test_recursive_results.py)
  and existing codec tests verify exact nested conversion.
- **M-live** — [MAP report](evidence/map-trino-484.json); rerun with
  `.venv/bin/python scripts/trino_map_smoke.py`. **92/92 MCP calls**: 46 cases
  across standard (100 rows/100000 bytes) and bounded (one row/8192 bytes)
  profiles, with 70 successful results and 22 expected errors. **14 raw
  probes** covered eight exact representations, four actual ARRAY/ROW/MAP/VARIANT
  collisions with cardinality 2 and duplicate object field names, and two
  native limitations. Reran after the direct-only negotiation fix. A seeded
  O-live column and a full `execute` in CORPUS-live also verified the native
  P4 key error.
- **M-contract** — Six [wire/MCP MAP cases](../tests/test_map_contract.py)
  cover 14 MAP columns, SQL NULL, and four first/late nested/top-level
  collision cases. Checked query ID, MCP `isError`, and single submission.
  Another **26 guard and codec cases** in
  [test_result_protocol.py](../tests/test_result_protocol.py) cover privacy,
  escaped duplicates, exact raw type spelling, named ROW fields, unchanged
  bytes, and the uses of direct-only negotiation across inline/spooled
  `json`, `json+lz4`, and `json+zstd`.
- **O-live** — [Opaque report](evidence/opaque-trino-484.json) and
  [representation limits](opaque-compatibility.md): **20/20 MCP SELECT
  cases**, 17 successful values, three native errors, and **156 assertions**
  with separate official-driver references. Covered all 12 listed sketch,
  spatial, and plugin variants; NUMBER with 50 and 200 digits, coordinator
  rounding at digit 201, normalized scale bounds, special values, and NULL;
  and typed, binary, nested, and SQL NULL VARIANT. Cap 10 rows/8192 bytes,
  query/request 20/5 s. One generated Memory table and schema were seeded
  through the direct driver for P4/Kdb constructor grammar and then removed.
- **O-contract** — 33 [opaque and VARIANT cases](../tests/test_opaque_results.py):
  documented encodings preserve 0.1.1 opaque values; strict raw VARIANT wrapper,
  negotiation and redirect scope, and nested nulls.
- **E-live** — [Statement report](evidence/statement-trino-484.json) and
  [reproduction guide](statement-results.md): **8/8 internal execution cases,
  94/94 assertions**. Trino 484, driver 0.341.0, CPython 3.13.14, HTTPS with
  CA verification and Basic auth; cap 10 rows/8192 bytes, query/request 20/5 s.
  Covered SELECT with timestamp(12) and binary, CREATE/DROP, INSERT 0/2,
  and CALL against an owned running query. Memory data independently confirmed
  affected counts; both INSERT responses had `row_count=1`. CALL returned
  metric columns, empty rows, and a null count. The target closed and the
  table/schema were removed. The test used internal
  `TrinoClient.execute_statement`, not public MCP `execute`. No live query
  produced warnings.
- **E-contract** — 38 [metadata unit cases](../tests/test_execution_metadata.py)
  and 22 [real driver/wire cases](../tests/test_statement_results.py) cover
  nullable and zero counts, last-present semantics, late warnings, native
  QueryError code and ID, terminal proof independent of stats, UTF-8 metadata
  growth, and whole-row truncation. Parameter helper/PREPARE/DEALLOCATE query
  IDs are isolated. A capped raw statement without terminal evidence reports
  `outcome_unknown`; legacy `query` retains its contract. Actual MCP
  `tools/list` and `query` verified the six original schemas and field sets.
- **LIMIT-contract** — Eight [byte-budget boundary checks](../tests/test_result_budget_boundaries.py)
  with the official driver, five [MCP stdio calls](../tests/test_mcp_result_budgets.py),
  and two additional [open transaction cases](../tests/test_mcp_session_cleanup.py).
  Verified exact budget and one byte short in legacy and execute, including
  10/100 row transitions. Late metadata can grow or shrink; the retained
  prefix keeps whole VARBINARY values and composite MAP keys. Oversized
  metadata yields `TRINO_RESULT_LIMIT` with a query ID for a confirmed statement,
  or `TRINO_RESULT_INCOMPLETE` and `outcome_unknown` for one without terminal
  proof. If DELETE and ROLLBACK fail, the incomplete query makes the managed
  ID unusable. These tests use loopback.
- **LOAD-contract** — [Stdio stress test](../tests/test_mcp_concurrency_stress.py):
  two SQL slots, five admitted calls, and three queue overflow rejections
  before POST. Discovery stayed responsive, contexts stayed isolated, and a
  slot became available after the deadline. [EOF under load](../tests/test_mcp_shutdown_stress.py)
  recorded three active and three waiting calls, three DELETE requests over
  loopback HTTPS Basic, and three separate ROLLBACKs (two active sessions
  and one idle), with no replay, COMMIT, or queued work started. Errors and
  logs did not contain injected markers. Two independent idle ROLLBACKs
  [can start concurrently](../tests/test_mcp_session_cleanup.py). This uses
  the official driver against a controlled fixture and does not cover live
  Trino under production load or forced process termination.
- **A-contract** — Startup mode and [policy boundary](execution-policy.md):
  13 [configuration cases](../tests/test_config.py), three
  [CLI cases](../tests/test_cli.py), and five [policy cases](../tests/test_access_policy.py).
  Verified the default, read-only and full modes, invalid values, frozen
  settings, and no driver kwargs. 44 unsafe `query`/`explain` calls and four
  attempts to set mode through tool arguments were rejected before connect.
  Two actual default/full MCP stdio subprocesses produced six expected read
  statements through the official driver and a fake coordinator. Eight
  repeated calls using SQL from untrusted comments/cells sent no new requests.
  In-process `tools/list` confirmed the six unchanged legacy schemas and
  annotations. This is not a live check of native execute/capabilities.
- **N-live** — [Native report](evidence/native-trino-484.json) and
  [reproduction guide](native-execution.md): **12 cases, 107 assertions**.
  Trino 484, driver 0.341.0, Python 3.13.14, HTTPS with CA verification and
  Basic auth; cap 10 rows/8192 bytes, query/request 20/5 s. Internal
  StatementExecutor in full mode ran a native SQL UDF with internal semicolons,
  CRLF, and Unicode, returning 42. Timestamp(12) and DECIMAL stayed exact;
  binding preserved numbers, dates, quotes, SQL-like text, and NULL. Memory
  data independently verified INSERT binding. A whole batch sent once received
  SYNTAX_ERROR (1), with the first table absent. Stateless EXECUTE IMMEDIATE
  worked; three policy controls sent no SQL. The owned schema and fixture
  were removed. The run did not use the new MCP tool.
- **N-contract** — 30 [native driver/wire cases](../tests/test_native_execution.py),
  24 [policy cases](../tests/test_statement_policy.py), and two configuration
  bounds. Covered unchanged full-mode SQL and unknown grammar, pre-connect
  limits and stateful policy, normal and U&/UESCAPE dynamic SQL, prepared-name
  IMMEDIATE and DESCRIBE OUTPUT(query), conservative read wrappers, and two
  official binding paths with typed dates and Decimal. Disconnect/503 after
  a mutation yielded exactly one POST at this checkpoint. ERROR-contract
  covers classification separately. In 3.2 SQLGlot does not participate in
  full SQL submission; in 6.3 the read check only classifies errors.
- **X-live** — [Public MCP report](evidence/mcp-execute-trino-484.json) and
  [reproduction guide](mcp-execution.md): **29 cases, 278 assertions**, with
  two actual stdio subprocesses for explicit full and default read-only.
  Trino 484, driver 0.341.0, MCP SDK 2.3.0, CPython 3.13.14, HTTPS with CA
  verification and Basic auth; cap 10 rows/8192 bytes, query/request 20/5 s.
  On `73e8d3e`, exactly eight tools and mode-aware capabilities, with no
  managed sessions. Verified SELECT/SHOW/DESCRIBE/EXPLAIN and
  CREATE/INSERT(0,2)/CTAS/ADD COLUMN/TRUNCATE/DROP independently for types and
  effects. CALL with named binding ended only its own query (RUNNING to FAILED).
  Memory rejected UPDATE/DELETE/MERGE with NOT_SUPPORTED (13) and left rows
  unchanged; invalid SQL returned SYNTAX_ERROR (1). All three local policy
  rejections passed: default write, legacy query write in full, and stateful
  SQL without a session. The owned query closed and schema was removed.
- **X-contract** — Nine [MCP execute tests](../tests/test_mcp_execute.py)
  with real stdio, a fake coordinator, and scoped in-process redaction.
  Covered exact tools, schemas, annotations, lazy capabilities, strict raw
  arguments, default row caps below and above 100, legacy read guards,
  raw forwarding, and driver binding. SDK auto and legacy transports retain
  structured diagnostics, including query ID and error code. Truncation of an
  unfinished result sends DELETE and returns `isError`/`outcome_unknown`.
  This does not cover client cancellation.
- **SES-contract** — [Session contract](mcp-sessions.md),
  [manager tests](../tests/test_managed_sessions.py), and three
  [MCP/wire cases](../tests/test_mcp_sessions.py): two parallel MCP connections
  for each SDK mode (`auto` and `legacy`), plus an actual stdio subprocess.
  The official driver sends initial catalog/schema/timezone and properties
  in headers. The same ID sees only its own prior property update. Foreign,
  closed, and unknown IDs are rejected identically and before SQL. Checked
  public schemas, `supports_managed_sessions: true`, inherited settings,
  no Trino request at `open_session`, and no rejected input in errors.
  This fake-coordinator contract does not cover context-changing SQL or
  transactions.
- **SES-live** — [Task 4.1 report](evidence/managed-sessions-trino-484.json):
  **41/41 assertions** over real stdio, Trino 484, driver 0.341.0, MCP SDK 2.3.0,
  CPython 3.13.14, HTTPS with CA verification and Basic auth, default read-only.
  Two sessions used different catalog/schema/timezone values. A later call
  retained the first session's context while stateless calls used server
  defaults. The initial property applied. Coordinator audit found control SQL
  but no submission for closed or unknown IDs. No data changed. The new
  tool set also passed **278/278 assertions in 29 stateless cases** on the
  same fixture, which was then removed.
- **X-replay-4.2** — [Stateless smoke rerun](mcp-execution.md) after limits:
  **278/278 assertions in 29 cases**, Trino 484 with HTTPS Basic, two stdio
  subprocesses. Both modes reported `max_sessions`,
  `max_sessions_per_client`, `session_idle_ttl_seconds`, and
  `session_max_lifetime_seconds`. This does not prove live contention or
  expired sessions.
- **SES-limits-contract** — 12 [manager tests](../tests/test_session_limits.py)
  with controlled clocks and blocked resources: opening/closing connections
  count toward limits, idle and lifetime boundaries are exact, execute
  refreshes idle time, and owner cleanup and lifetime expiry stop active
  operations. 11 [configuration checks](../tests/test_config.py) cover
  defaults, startup constraints, and no leakage of these settings into driver
  arguments. Four [MCP/wire cases](../tests/test_mcp_session_limits.py) cover
  both quotas, fast rejection of a second execute/close on a busy session,
  independent operations, capabilities, capacity recovery after idle TTL,
  and background DBAPI close without a following MCP call. These use the
  official driver and a test coordinator; live task 4.1 does not prove them.
- **SES-state-contract** — Two [MCP/wire cases](../tests/test_mcp_session_state.py)
  using real stdio and driver 0.341.0 with a test coordinator. Checked original
  SQL, isolation of managed full headers from other IDs and stateless calls,
  PATH in managed full only, catalog/schema, property set/clear, timezone,
  and roles. Successful authorization-user change sets
  `X-Trino-Original-User` and `X-Trino-Original-Roles` on that session.
  RESET restores the original user and clears Original-* and roles active for
  the former identity. Late PERMISSION_DENIED with misleading update headers
  preserves prior state and native code/query ID and does not retry SQL.
  Context commands without an ID or in read-only mode fail before network
  access. Task 4.3 did not expose prepared SQL or transaction commands. Four
  [HTTP/DBAPI cases](../tests/test_managed_protocol.py) cover changes applied
  only after a successful final page, CLEAR precedence, rejection of invalid
  replies, and redirect header scope.
- **SES-state-live** — [Task 4.3 report](evidence/managed-session-state-trino-484.json)
  and [runner](../scripts/trino_mcp_session_state_smoke.py), **114/114
  assertions**. Real MCP stdio with explicit `TRINO_ACCESS_MODE=full`,
  disposable Trino 484, verified HTTPS Basic, driver 0.341.0, MCP SDK 2.3.0,
  CPython 3.13.14. USE changes `memory.default` to `tpch.tiny`; the property
  goes `100.00d → 7s → 100.00d`; the timezone goes
  `UTC → Europe/Paris → UTC` through LOCAL. `current_path` exposes the
  replaceable SQL path. Other IDs and stateless calls retain their own values.
  Coordinator audit found one managed control and no rejected stateless USE/SET.
  System SET ROLE NONE/ALL worked with no grants; SET ROLE ALL IN memory gave
  NOT_SUPPORTED (13). The fixture disallows impersonation: SET SESSION
  AUTHORIZATION returned native PERMISSION_DENIED (4) with a query ID; RESET
  completed as the original user. Successful identity changes and
  Original-Roles are only confirmed on the wire. Absence of a UDF in the path
  schema does not prove UDF resolution. No tables or data changed; both
  sessions and the fixture were removed.
- **SES-prepared-contract** — Three [MCP/wire cases](../tests/test_mcp_prepared.py)
  with the official driver. Original PREPARE/EXECUTE/DESCRIBE/DEALLOCATE,
  isolated prepared headers, and no obsolete name on a new cursor. A late
  error leaves intermediate page headers unapplied; the temporary name for
  legacy DBAPI binding is removed while the named statement remains.
  Read-only, stateless, and invalid IDs fail before SQL.
- **SES-prepared-live** — [Task 4.4 report](evidence/managed-prepared-trino-484.json)
  and [runner](../scripts/trino_mcp_prepared_smoke.py), **45/45 assertions**
  over MCP stdio on disposable Trino 484, driver 0.341.0, MCP 2.3.0, CPython
  3.13.14, HTTPS Basic. Repeated EXECUTE … USING, DESCRIBE INPUT/OUTPUT,
  replacement, and same-named statements on different IDs worked. Four
  calls after DEALLOCATE returned NOT_FOUND (5) with a query ID; other
  statements remained. Ordinary MCP `parameters` worked, but nested
  `EXECUTE name USING ?, ?` with that array gave INVALID_PARAMETER_USAGE (80).
  A 4096-character string worked; wire compression was not measured.
  The audit saw one control query and no submissions for ten rejected
  stateless/read-only calls. No data changed; the fixture was removed.
- **SES-tx-contract** — Seven [MCP/wire cases](../tests/test_mcp_transactions.py).
  START, own-ID coordinator requests including parameterized SELECT,
  confirmed COMMIT/ROLLBACK, and isolation. A native error without CLEAR
  preserves the ID; a valid terminal error with CLEAR removes it without
  replacing the error. A malformed error with CLEAR leaves the session
  attached. A lost POST, lost GET after early CLEAR, or successful page
  without CLEAR produces `outcome_unknown`; COMMIT is sent once and further
  queries on the session are blocked. START without a confirmed ID cannot
  lead to out-of-transaction execution.
- **SES-tx-live** — [Task 4.5 report](evidence/managed-transactions-trino-484.json)
  and [runner](../scripts/trino_mcp_transactions_smoke.py), **55/55 assertions**
  over MCP stdio on disposable Trino 484, driver 0.341.0, MCP 2.3.0, CPython
  3.13.14, HTTPS Basic. The coordinator observed separate READ ONLY TPCH
  and Memory transactions. COMMIT removed only the first; ROLLBACK removed
  the second. Without a started transaction, Trino gave NOT_IN_TRANSACTION
  (21). DIVISION_BY_ZERO (8) left TRANSACTION_ALREADY_ABORTED (22) until
  ROLLBACK. Memory rejected one INSERT with AUTOCOMMIT_WRITE_CONFLICT (25);
  the original row remained after ROLLBACK and the schema was removed.
  This does not show rollback of a successful Memory write. Audit found one
  control START and no submissions for six forbidden calls.
- **SES-cleanup-contract** — Nine [MCP/wire cases](../tests/test_mcp_session_cleanup.py):
  close, idle expiry, busy handle, RPC disconnect while reading a page, and
  stdio shutdown while running. Active disconnect sends cursor DELETE and
  then one ROLLBACK attempt with the confirmed ID. Stale handles do not open
  a replacement connection. A lost response, missing CLEAR, or native error
  with CLEAR yields `outcome_unknown`; no COMMIT is sent.
- **SES-cleanup-live** — [Task 4.6 report](evidence/managed-session-cleanup-trino-484.json)
  and [runner](../scripts/trino_mcp_session_cleanup_smoke.py), **46/46 assertions**
  over MCP stdio on disposable Trino 484, driver 0.341.0, MCP 2.3.0, CPython
  3.13.14, HTTPS Basic; the rerun reproduced the result. The coordinator
  confirmed READ ONLY transaction release after explicit close, idle expiry
  without MCP activity, and stdio shutdown with an inactive cursor. Other
  transactions were unaffected. Five ROLLBACKs finished, including cleanup
  of two adjacent sessions. No COMMIT and no submissions with stale IDs
  were found, with one control query. No data changed. Network failures were
  tested only on a wire fixture.
- **CON-config-contract** — [Configuration tests](../tests/test_config.py)
  and four [MCP/wire cases](../tests/test_mcp_connection_settings.py). Initial
  legacy query and managed execute settings, property overrides that retain
  server limits, HTTPS for extra credentials, and incompatible options
  rejected before SQL. Wire cases check separation of Basic and extra
  credentials, redaction of raw/URL-encoded values in MCP warnings and errors
  and driver diagnostics on stderr. No Authorization or extra credentials
  reached a second loopback origin through redirect or nextUri.
- **CON-config-live** — [Task 5.1 report](evidence/connection-configuration-trino-484.json)
  and [runner](../scripts/trino_mcp_configuration_smoke.py), **72/72
  assertions** over MCP stdio on disposable Trino 484, driver 0.341.0, MCP
  2.3.0, CPython 3.13.14, HTTPS Basic. The coordinator confirmed source, two
  client tags, Memory catalog role NONE, catalog/schema/timezone, properties,
  and retained query_max_run_time. Managed overrides did not affect the next
  stateless call. No data changed. External login and a connector using
  extra credentials were not tested.
- **CON-auth-contract** — [Configuration](../tests/test_config.py),
  [stdio/TLS](../tests/test_mcp_authentication.py), and
  [netrc checks](../tests/test_protocol_contract.py). A local test server
  verified a signed JWT and required a client PEM for certificate mode.
  A foreign nextUri did not receive the client certificate. Basic login and
  Trino user are separate, and 401 does not switch users. Conflicts,
  missing token/key/certificate, and mismatched pairs fail before network
  access. Raw JWT and raw/Base64 Basic values are redacted.
- **CON-auth-live** — [Task 5.2 report](evidence/authentication-profiles-trino-484.json)
  and [runner](../scripts/trino_mcp_auth_profiles_smoke.py), **40/40 assertions**
  over MCP stdio on two disposable Trino 484 fixtures, driver 0.341.0, MCP
  2.3.0, CPython 3.13.14. Explicit none over HTTP and explicit Basic with
  verified HTTPS worked in stateless and managed queries; legacy query
  verified implicit Basic. Wrong password, wrong Basic login, no credentials
  on protected Trino, and untrusted CA produced safe errors. Audit found one
  successful control and no SQL for rejected calls. No data changed.
  This covers none/Basic only; the Codex JWT/mTLS runs cover live JWT and mTLS.
  No live Trino hostname mismatch was tested. The
  [hostname control](../tests/test_mcp_connection_settings.py) uses local
  TLS and MCP: the trusted certificate worked by IP and failed for localhost
  before HTTP.
- **CON-oauth-contract** — [Configuration tests](../tests/test_config.py)
  and 12 [MCP/stdio TLS cases](../tests/test_mcp_oauth2.py). The official
  driver obtains a token after 401, polls nextUri, reuses the cache, and
  replaces an expired token in a managed session. Checked browser launch only
  after explicit opt-in and a call, safe provider-less and 403 errors, no
  second retry after rejection, and refusal of a foreign token origin,
  polling nextUri, altered sign-in/polling paths, or post-auth redirect.
  Stdio excludes callback URLs, tokens, and provider error text. This
  local wire coordinator stubs the browser and does not test OAuth2 on
  real Trino or external OAuth2 sign-in.
- **CON-negotiate-contract** — [Configuration tests](../tests/test_config.py)
  and [MCP/stdio TLS cases](../tests/test_mcp_negotiate_auth.py) for both
  modes. Separate official adapters, parameters and SQL user, lazy discovery,
  missing Python/native dependencies, wrong KRB5_CONFIG, absent and expired
  tickets, no fallback, and safe diagnostics. Local TLS with a stubbed native
  exchange tests same-query retry after 401 Negotiate, no repeat for 403,
  redirect refusal, and network error after the token is sent. Clean CPython
  3.13 arm64 macOS installs verify the base has no optional backends, and
  each `kerberos` / `gssapi` extra imports its own stack. This does not use a
  real KDC; the Codex auth runs cover a local MIT KDC.
- **CON-spool-contract** — 13 [MCP/stdio TLS cases](../tests/test_mcp_spooled_results.py).
  Direct and server-side fallback; all three encodings with inline and
  downloaded segments; an uncompressed tail under codec negotiation;
  timestamp(12), DECIMAL/VARBINARY and nested MAP; row caps, warnings, and
  session updates. Duplicate keys fail on read. Unsupported encoding, foreign
  origin, or redirect yields only one full-mode DDL POST. Storage and ACK
  receive allowed segment headers without Basic or Trino extra credentials.
- **CON-spool-live** — [Report](evidence/spooling-trino-484.json) and
  [runner](../scripts/trino_mcp_spooling_smoke.py): Trino 484 with disposable
  SeaweedFS, `COORDINATOR_PROXY`, TLS, and Basic auth. All four modes matched
  72 rows and seven typed columns, a five-row cap, and managed timezone;
  two inline rows matched for each encoding. The coordinator confirmed
  the chosen encoding for owned queries. CORPUS-live repeated 35 MCP calls
  and acknowledged 18 remote segments, 12 compressed. Legacy query returned
  exactly the first five rows for every mode. Under the same cap, direct
  execute did not see terminal proof and returned
  `TRINO_RESULT_INCOMPLETE/outcome_unknown`; the three spooled forms
  confirmed completion with truncation. One coordinator TABLE_NOT_FOUND (46)
  in each mode retained its code and ID and no successful result. External
  storage, worker redirects, and SSE-C remain `available-unverified`.
- **DEADLINE-contract** — Nine [MCP/stdio HTTP cases](../tests/test_mcp_statement_deadlines.py)
  and two [worker queue checks](../tests/test_worker_deadline.py). Separate
  timeouts for initial response, partial body, and later pages. The overall
  deadline does not reset per page. A busy ID returns busy; a control session
  responds; a known result URI receives one DELETE and the error retains
  the query ID. A driver-version helper timeout prevents user SQL submission.
  A terminal native EXCEEDED_TIME_LIMIT retains its Trino code.
- **DEADLINE-live** — [Report](evidence/statement-deadlines-trino-484.json)
  and [runner](../scripts/trino_mcp_deadline_smoke.py): disposable Trino 484,
  HTTPS Basic, official driver, public MCP stdio. Two read-only SELECTs were
  each sent once to a dedicated queue with concurrency 0. A 2 s query budget
  returned TRINO_QUERY_TIMEOUT after 2.020 s; a 0.45 s HTTP budget returned
  TRINO_REQUEST_TIMEOUT after 0.479 s. IDs matched the audit and both ended
  FAILED/USER_CANCELED before planning. Their sessions were invalidated and
  a new handle completed a control SELECT. MCP disconnect is tested separately.
- **CANCEL-contract** — Nine [MCP stdio cases](../tests/test_mcp_statement_cancellation.py).
  Actual `notifications/cancelled` or EOF triggers one DELETE before a blocked
  GET is released. Covered independent sessions and worker slot recovery,
  unknown IDs and repeated notifications, HTTP 500/307 without body/URL
  leakage, no DELETE to another origin or without a known URI, and preservation
  of the last valid page after an incomplete HTTP 200.
- **CANCEL-live** — [Report](evidence/statement-cancellation-trino-484.json)
  and [runner](../scripts/trino_mcp_cancellation_smoke.py): disposable Trino
  484 with HTTPS Basic. Three notification cancellations (managed/stateless
  execute and legacy query) and two EOFs (managed/stateless execute). Each
  bounded SELECT was submitted once and moved from RUNNING to
  FAILED/USER_CANCELED before its timeout; another managed session responded
  before and after. Live cancellation with an external OAuth2, Kerberos,
  or GSSAPI provider remains untested.
- **ERROR-contract** — [MCP stdio cases](../tests/test_mcp_execution_errors.py)
  with the official driver and fake coordinator. Checks legacy error shape
  and `isError`, native name/code/ID, safe HTTP status, failure before SQL,
  lost replies after possible submission, and incomplete results. A lost
  reply where data or state may have changed, or in an open transaction, gives
  `outcome_unknown` without replay. An error on a page with another query
  ID or on a helper DEALLOCATE does not prove the original outcome.
- **WRITE-FAULT-contract** — [MCP stdio](../tests/test_mcp_write_ambiguity.py)
  and [cancellation failure at deadline](../tests/test_mcp_statement_deadlines.py).
  The stateful fixture covers observed changes after a lost response,
  rejected DELETE, and a late native error after an intermediate update
  count. No second POST and no promise of rollback. Failed DELETE after a
  timeout adds a safe warning and retains the original timeout and query ID.
  The [session case](../tests/test_mcp_session_cleanup.py) verifies that an
  incomplete statement hitting the result cap in a transaction closes
  the handle.
- **WRITE-FAULT-live** — [Report](evidence/ambiguous-write-trino-484.json)
  and [runner](../scripts/trino_mcp_ambiguous_write_smoke.py): disposable
  Trino 484 with HTTPS Basic and a Hive file metastore. A test HTTP adapter
  hid the real terminal responses of two successful operations from MCP.
  A separate connection observed one autocommit INSERT; a second row appeared
  only after COMMIT. Each operation had one submission, a known ID,
  `isError`, and `outcome_unknown`. DELETE rejection and the late error
  above are contract results. The Hive test does not certify other connectors.
- **L-contract** — Seven [literal regression cases](../tests/test_read_literal_precision.py)
  plus the policy corpus. The AST allowlist remains, the coordinator receives
  the original validated token span, and DECIMAL literals retain their
  scale rather than being rewritten by SQLGlot.
- **Inspection** — Application source and installed driver 0.341.0 inspection
  identifies existing or absent code paths, not successful execution.
- **Plan** — A proposed acceptance case. Future evidence should reference its
  ID; planned coverage does not count as a test artifact.

## Fixture and protocol constraints

The [Memory connector](https://trino.io/docs/current/connector/memory.html)
stores data in RAM and loses it after restart. The docs describe CREATE,
INSERT, SELECT, DROP, and supported DDL. A writable catalog does not establish
UPDATE, DELETE, MERGE, or transaction support. The Memory fixture returned
NOT_SUPPORTED (13) for UPDATE/DELETE/MERGE and preserved the seed rows.
A write in a multi-statement transaction returned AUTOCOMMIT_WRITE_CONFLICT
(25). These are limits of that connector configuration.

### Foundation fixture results through the direct driver

| F-live check | Observed result | Evidence boundary |
| --- | --- | --- |
| Version and catalog inventory | 484; memory, tpch, system; TLS verification enabled | Does not exercise MCP capabilities. |
| CREATE SCHEMA/TABLE and DROP TABLE | Success, empty rows and columns, update_type and nullable count; dropped table independently absent | Confirms the coordinator/driver response shape. |
| INSERT/SELECT | INSERT update_count=2; SELECT returned `[1,"one"]`, `[2,"two"]`, bigint/varchar | Two affected rows differ from the one update-result row. |
| UPDATE/DELETE/MERGE | NOT_SUPPORTED (13) for each; seed rows unchanged | `not-available` on this fixture. |
| CALL with bound parameters | kill_query on an owned active query, target RUNNING → FAILED; CALL update_type, null count | Controlled native procedure and driver binding. MCP CALL and MCP cancellation have separate checks. |
| Read transaction COMMIT/ROLLBACK | Driver start_transaction, Memory read, confirmed end, and cleared transaction ID in both cases | Does not exercise transaction SQL over managed MCP. |
| Memory transactional write | AUTOCOMMIT_WRITE_CONFLICT (25); confirmed ROLLBACK; seed rows unchanged | Does not prove rollback of a previously successful transactional write. |
| Cleanup | Five tables and the test schema dropped; absence of schema confirmed | SQL namespace cleanup. The lifecycle and container safety are checked separately. |

In the [Trino 484 REST protocol](https://trino.io/docs/current/develop/client-protocol.html),
`PARAMETRIC_INTERVAL` exposes qualifiers, precision, and full fractional
intervals. Without it, Trino rounds day-time intervals to milliseconds even
inside nested values. Installed driver 0.341.0 advertises only `NUMBER`,
`PARAMETRIC_DATETIME`, and `SESSION_AUTHORIZATION` from `trino/constants.py`,
omitting `PATH`, `PARAMETRIC_INTERVAL`, `VARIANT`, and `VARIANT_BINARY`.
Production ResultSession adds PARAMETRIC_INTERVAL and VARIANT_BINARY.
P/O-contract verifies negotiation, exact raw values, and origin or redirect
scope. The stock driver does not preserve SQL path or Original-Roles.
ResultSession fills these in only for managed full connections. PATH has both
live and wire evidence; Original-Roles propagation and clearing during a
SQL user change has only wire evidence. After confirmed DEALLOCATE the adapter
removes the stale prepared header from HTTP defaults (4.4). It carries a
confirmed transaction ID across cursors on the same connection (4.5), enabling
one ROLLBACK attempt before closing (4.6). An error or missing terminal CLEAR
does not confirm rollback. Raw mode preserves the received value but cannot
recover digits already rounded by Trino. A capability requires proven format
support before it is advertised.

[Driver 0.341.0](https://pypi.org/project/trino/0.341.0/) documents
JWT/OAuth2/certificate, the Kerberos/GSSAPI extras, and spooled encodings
`json`, `json+lz4`, `json+zstd`. The 0.1.1 baseline supported only none/Basic,
verified TLS, and a CA bundle. Version 0.2.0 expands authentication (5.2),
adds interactive OAuth2 through the coordinator (5.3), optional
Kerberos/GSSAPI (5.4), and explicit spooled encoding selection (5.5).
Contract tests do not need an external OAuth provider or realm. External
login requires live evidence.

## 1. SQL execution

Contract: [sql-execution](../openspec/changes/enable-full-trino-compatibility/specs/sql-execution/spec.md).
Statement families follow [Trino 484 SQL](https://trino.io/docs/current/sql.html).
Live mutation cases use only disposable local fixture objects.

| ID / requirement | Status and evidence | Acceptance check and expected result | Tasks |
| --- | --- | --- | --- |
| SQL-01 Forward original SQL | `verified-contract` L/N/X-contract: original read literals, exact full SQL, and driver binding through public execute. `verified-live` N-live: UDF/CRLF/semicolons through the internal API; X-live: native SQL and bound CALL over stdio. | Full `execute` hands the original SQL to the driver. Compare the POST text without parameters for a SQL UDF with internal semicolons and comments, and a CALL with named arguments. Parameters go separately to the driver, which may use its own binding SQL. | 3.2–3.3 |
| SQL-02 Coordinator enforces one statement | `verified-contract` N/X-contract and `verified-live` N-live: whole batch rejected before the first effect, UDF semicolons preserved, empty and oversized input rejected before network access. MCP execute uses the same layer. | Send the whole `CREATE ...; DROP ...` batch and expect SYNTAX_ERROR without creating the first object. Do not split semicolons within strings/functions. Reject empty and oversized input before the network. | 3.2 |
| SQL-03 SQL families and connector limits | `verified-live` X-live: public SELECT/SHOW/DESCRIBE/EXPLAIN, Memory CREATE/INSERT/CTAS/ADD COLUMN/TRUNCATE/DROP, and CALL on an owned query. Memory UPDATE/DELETE/MERGE are `not-available`: NOT_SUPPORTED (13) with no data change. Other connectors and ACLs are separate. | Test Memory CREATE/INSERT/SELECT/DROP through direct driver then MCP. Probe supported ALTER/TRUNCATE/views/UDF. Preserve actual outcomes or native errors for UPDATE/DELETE/MERGE. Use a fixture procedure or `system.runtime.kill_query` on an owned query. | 1.4, 3.4 |
| SQL-04 Write results and commands without rows | `verified-live` X/E-live: INSERT count=0/2 with row_count=1, CTAS count=2, DDL empty rows/columns/count=null, CALL metric columns/rows=[]/count=null. `verified-contract` E/X-contract: null/zero, schema, and completion. | Check SELECT, INSERT0/N, DDL without columns/data, and CALL with metric columns and no rows on the wire and live. Keep affected count separate: unknown is null; known zero is 0. | 2.5, 3.4 |
| SQL-05 Completion and errors | `verified-contract` E/X-contract: terminal proof, late errors, and unfinished truncation as outcome_unknown with ID and DELETE. ERROR-contract classifies native/HTTP errors, lost responses, and unconfirmed results. `verified-live` X-live: completion, native code/ID; DEADLINE/CANCEL cover timeouts and cancellation. WRITE-FAULT-contract/live cover late errors and lost replies after real INSERT/COMMIT; LIMIT-contract distinguishes metadata overflow with confirmed or unknown outcomes and retains query ID. | Fake coordinator returns an intermediate update count and nextUri followed by an empty terminal page or an error. Success requires terminal proof; an error keeps query ID and native code. | 2.5, 6.1–6.5 |

The [System connector](https://trino.io/docs/current/connector/system.html#runtime-kill-query)
documents `system.runtime.kill_query`. Check the test user's actual permissions
and MCP CALL behavior using only a query owned by the fixture.

## 2. Execution policy

Contract: [execution-policy](../openspec/changes/enable-full-trino-compatibility/specs/execution-policy/spec.md).

| ID / requirement | Status and evidence | Acceptance check and expected result | Tasks |
| --- | --- | --- | --- |
| POL-01 Explicit mode | `verified-contract` A/N/X-contract: default/invalid/frozen startup mode, strict arguments, and lazy mode-aware capabilities. `verified-live` X-live: explicit full and default read-only in two stdio subprocesses. | With no setting, stay read-only. Invalid mode prevents startup. Only valid TRINO_ACCESS_MODE=full enables the full path; SQL or tool arguments cannot change mode. | 3.1 |
| POL-02 Conservative read checks | `verified-contract` B/A/N/X-contract: fail-closed read guards in both modes and pre-wire execute policy. `verified-live` X-live: default execute and legacy query in full enforce policy. | Reject unknown SQL, DML, CALL, passthrough, and EXPLAIN ANALYZE before network access. Keep supported reads and EXPLAIN working. | 3.1, 3.5 |
| POL-03 Context and session state commands | `verified-contract` N/X/SES-state/SES-prepared/SES-tx-contract and `verified-live` SES-state/SES-prepared/SES-tx-live: context commands, named preparation, and explicit transactions need a managed full ID. PREPARE FROM cannot circumvent query_max_run_time or direct transaction rules. | Reject user state commands in read-only. In full, USE/SET/PREPARE/COMMIT without session_id fail before network access. Do not reject standalone EXECUTE IMMEDIATE or internal binding for allowed queries. | 3.3, 4.1, 4.3–4.5 |
| POL-04 Annotations and permissions | `verified-contract` X/SES-contract and `verified-live` X-live: unchanged read hints, execute potentially destructive and non-idempotent, separate runtime check. Session open/close are not marked read-only/idempotent. SES-state-live preserves native PERMISSION_DENIED (4) and query ID without changing identity. | Ensure execute and session mutation tools are not marked read-only or idempotent. Runtime enforces policy; native Trino denial preserves user and role. | 3.5, 4.1, 4.3 |
| POL-05 No replay on unknown outcome | `verified-contract` baseline max_attempts=1, N-contract single mutation POST on disconnect/503, and ERROR-contract for a lost reply after possible submission. WRITE-FAULT-live: one FINISHED INSERT and COMMIT each in Hive, independently visible. WRITE-FAULT-contract: failed cancellation and late errors do not imply rollback. | Drop an accepted INSERT/COMMIT reply and expect one submission, outcome_unknown, and query_id when known. A lost cancellation reply is not proof of rollback. | 6.3–6.4 |

## 3. Trino sessions

Contract: [trino-sessions](../openspec/changes/enable-full-trino-compatibility/specs/trino-sessions/spec.md).
A call without `session_id` opens a new connection. Since 4.1, a session
can reuse a DBAPI connection across `execute` calls. Transactions in the
[driver](https://pypi.org/project/trino/0.341.0/) alone do not prove MCP
transaction support.

| ID / requirement | Status and evidence | Acceptance check and expected result | Tasks |
| --- | --- | --- | --- |
| SES-01 Managed session ownership | `verified-contract` SES-contract: opaque ID belongs to one MCP connection; reuse preserves DBAPI state. Unknown, foreign, or closed IDs cause no SQL or replacement connection; SES-limits-contract treats expired IDs as unknown. `verified-live` SES-live verifies reuse and no SQL for closed/unknown IDs. | open_session returns an opaque owner-scoped ID; repeated execute reuses the connection. Reject any unknown, foreign, closed, or expired ID before SQL without replacing it. | 4.1–4.2 |
| SES-02 Context and headers | `verified-contract` SES-contract initial context; SES-state-contract confirmed catalog/schema/timezone/path/properties/role/authorization headers and reset of Original-*; a late denial keeps prior state. `verified-live` USE, SET/RESET, TIME ZONE LOCAL, PATH replacement, and isolation. System ROLE NONE/ALL works without grants; Memory roles return NOT_SUPPORTED (13), impersonation PERMISSION_DENIED (4). Successful identity change is wire-only. | Next query uses confirmed state for its own ID; reset clears it. PATH adapter runs only in managed full. A coordinator denial does not change the current user. | 1.2, 4.1, 4.3 |
| SES-03 Prepared statements | `verified-contract` SES-prepared-contract and `verified-live` SES-prepared-live: statements are stored and removed per ID; deallocated name yields NOT_FOUND (5). Use SQL USING for named statement parameters. The current driver's nested binding yields Trino error 80. | PREPARE → EXECUTE/USING → DESCRIBE INPUT/OUTPUT → DEALLOCATE in one session; same names in two IDs do not share prepared SQL. | 4.4 |
| SES-04 Real transaction | `verified-contract` SES-tx-contract and `verified-live` SES-tx-live: two active IDs, native COMMIT/ROLLBACK, aborted state, and cleanup. Memory INSERT returns AUTOCOMMIT_WRITE_CONFLICT (25); original data survives ROLLBACK. CORPUS-live shows Hive changes visible after COMMIT and absent after SQL ROLLBACK and close_session. [CODEX-PYPI-HIVE-live](evidence/codex-pypi-020-hive-trino-484.json) and [CODEX-PYPI-022-HIVE-live](evidence/codex-pypi-022-hive-trino-484.json) verify explicit Hive COMMIT/ROLLBACK via Codex on PyPI 0.2.0 and 0.2.2. | On the wire observe START → started ID → statement → COMMIT/ROLLBACK → clear ID. Connector rejection remains an error. Claim a live write rollback only when a supporting connector confirms it. | 4.5, 7.1 |
| SES-05 Concurrency and lifetime | `verified-contract` SES-limits-contract: server/client quotas, fast busy rejection, independent calls, and expiry. DEADLINE-contract bounds queue wait and network activity; a busy handle does not stop another. LOAD-contract checks independent parallel work; queue overload and deadlines do not create sessions. | At most one operation per ID. After a worker slot is obtained, a busy ID rejects new calls; other IDs are independent within shared quotas. Absolute lifetime and idle TTL are bounded; expiry does not interrupt active SQL. | 4.2, 6.1, 6.6 |
| SES-06 Release without implicit COMMIT | `verified-contract` SES-cleanup-contract: close, expiry, EOF, and broken connection retire the handle. Active cursor DELETE precedes attempted ROLLBACK; uncertainty cannot be reported as success. `verified-live` SES-cleanup-live: coordinator-confirmed close, idle expiry, and idle stdio EOF with no COMMIT. CORPUS-live observed one ROLLBACK on Hive close_session and no new row. [CODEX-PYPI-HIVE-CLOSE-live](evidence/codex-pypi-020-hive-close-trino-484.json) and [CODEX-PYPI-022-HIVE-CLOSE-live](evidence/codex-pypi-022-hive-close-trino-484.json) verify Hive rollback via Codex with `close_session` on PyPI 0.2.0 and 0.2.2. [CODEX-PYPI-HIVE-EOF-live](evidence/codex-pypi-020-hive-eof-trino-484.json) and [CODEX-PYPI-022-HIVE-EOF-live](evidence/codex-pypi-022-hive-eof-trino-484.json) verify Hive rollback via Codex on MCP stdin EOF without `close_session` on PyPI 0.2.0 and 0.2.2. LOAD-contract checks multiple active and idle transactions on one EOF. | On close/expiry/disconnect/broken connection, cancel, attempt ROLLBACK of an open known transaction, and invalidate the handle. A lost reply does not confirm rollback. | 4.1–4.2, 4.6, 6.4, 6.6, 7.1 |

## 4. Result encoding

Contract: [result-encoding](../openspec/changes/enable-full-trino-compatibility/specs/result-encoding/spec.md).
Families and parameters follow the [Trino 484 type catalog](https://trino.io/docs/current/language/types.html).
Probe actual plugin availability, connector behavior, and wire representations.

| ID / requirement | Status and evidence | Acceptance check and expected result | Tasks |
| --- | --- | --- | --- |
| ENC-01 Representation catalog | `verified-live` S/R/M/O-live covers 15 listed families on 484; codec/raw/limit boundaries are separate. M/O-contract verify negotiation and representation errors. This corpus does not cover semantic opaque decoding, all type combinations, or external modules. | For each type case below record declared type, wire value, final JSON, version/capabilities, and decoder/raw/limit status. Explain demonstrated absence. | 1.1, 2.1–2.4 |
| ENC-02 Exact numeric values | `verified-live` S-live: integer min/max, BIGINT >2^53, REAL/DOUBLE finite/±0/NaN/±Infinity, DECIMAL p=1/18/19/38 and s=0/4/8/38 with both signs and NULL. L-contract preserves DECIMAL literal text. | Verify numeric boundaries, special values, and DECIMAL scale. DECIMAL is a string; BIGINT is exact in JSON text. A JavaScript consumer must preserve its own numeric precision. | 2.1 |
| ENC-03 Temporal range and precision | `verified-live` S-live: TIME and TIMESTAMP with and without timezone at every P=0..12, negative/year 0/+10000 DATE and TIMESTAMP, upper timestamp(12), and UTC/offset/region examples. R-live/R-contract verify nested typed conversion. | Probe each precision, dates outside Python's 1..9999 range, year signs, UTC/offset/region, and nested NULL. Retain digits and zone; use T only for a typed timestamp, not a matching VARCHAR. | 2.1–2.2 |
| ENC-04 Exact intervals | `verified-live` S-live: 13 qualifiers, leading precision, negatives/NULL and 12 fractional digits including -1 ps; legacy driver shows rounding. `verified-contract` P-contract: negotiation on/off and nested interval(12). Production ResultSession is in use; unsupported interval CAST syntax still fails closed in read-only. | Compare negotiated and legacy wire/live negative YEAR TO MONTH and DAY TO SECOND(12), qualifiers, and nested results. Check metadata and all 12 delivered digits, not just Python conversion. | 1.2, 2.1, 5.5 |
| ENC-05 Text, binary, UUID/IPADDRESS | `verified-live` S-live: Unicode/empty/padded CHAR, JSON object/string/null as text, UUID, IPv4/IPv6, empty/nonempty VARBINARY, and SQL NULL. Timestamp/base64-like VARCHAR stays text. | Verify empty, NULL, Unicode, CHAR spaces, JSON text, bytes 00ff→{base64:AP8=}, UUID, IPv4/IPv6. AP8= text does not become binary. | 2.1 |
| ENC-06 ARRAY and ROW | `verified-live` R-live: five cases and 31 assertions cover recursive ARRAY/ROW, duplicate/quoted/unnamed fields, NULL/empty/order, and exact typed children. `verified-contract` R-contract supports this corpus, not all combinations. | Check nesting, empty and NULL, duplicate names, quoting, and typed children. Preserve positions and values. | 2.2 |
| ENC-07 MAP keys | `verified-live` M-live: 35 value cases across two profiles, scalar/opaque/composite/nested/NULL coverage. `protocol-limited`: ARRAY/ROW/MAP/VARIANT Java string conversions can collide; raw keys are tagged by type/encoding and duplicate JSON names fail before parse. M-contract covers 14 columns and first/late nested collisions. CORPUS-live verified native full P4 CAST; P4 MAP key gets FUNCTION_NOT_FOUND. Read-only guard fails closed. | Verify declared key type, entries, false, and precision collisions. Probe composite keys on the wire. Reversible keys retain structure; irreversible keys get explicit raw/type/encoding tags. | 2.3 |
| ENC-08 Opaque values and unknown children | `verified-live` O-live: 12 sketch/spatial/plugin variants, base64/WKT/JSON/color and typed NULL; exact raw value next to column.type. R/O and contract checks preserve typed siblings. CORPUS-live verified native P4/KdbTree constructors through full execute. No semantic decoders; unknown connector leaves tested synthetically, external modules `available-unverified`. | Read available opaque values and preserve documented raw data. An unknown child does not disable sibling VARBINARY/timestamp conversion. If exact representation is unavailable, return an explicit error. | 2.2, 2.4 |
| ENC-09 NUMBER and VARIANT | `verified-live` O-live: NUMBER50/200 digits, 201st digit rounded HALF_UP by Trino, unit exponents 1e16384/1e-16383, native bounds errors, ±Infinity/NaN/NULL. VARIANT_BINARY preserves exact parquet-variant bytes and binary/string/typed/nested/null distinctions. `protocol-limited`: temporal CAST can lose precision before wire. No JSON fallback or semantic decoder. | Check NUMBER at 50 digits and engine precision limits, exponents, and nonfinite values, plus typed nested/null/binary VARIANT cases. Compare actual raw to coordinator or VARCHAR reference. | 1.2, 2.4, 5.5 |
| ENC-10 Integrity within result budgets | `verified-live` baseline row10/oversized ARRAY and `verified-contract` E-contract: total StatementResult byte budget, update/warnings/completion, late UTF-8 warning growth, whole rows or metadata error. LIMIT-contract checks exact UTF-8 limits, late metadata, whole VARBINARY and composite MAP keys, and an empty prefix when the first row is oversized. | Exercise budgets with new metadata, VARBINARY, and composite keys. Require whole rows and values, exact UTF-8 sizes, and explicit errors for oversized metadata. | 6.5 |

### Type cases

These IDs refine ENC-01. Each requires its own evidence rather than inheriting
results from another type. Probe actual wire codecs and optional type
availability. See also [geospatial](https://trino.io/docs/current/functions/geospatial.html),
[color](https://trino.io/docs/current/functions/color.html),
[QDigest](https://trino.io/docs/current/functions/qdigest.html), and
[SetDigest](https://trino.io/docs/current/functions/setdigest.html).

| Case | Types | Minimum test values | Evidence |
| --- | --- | --- | --- |
| T-01 | BOOLEAN; TINYINT/SMALLINT/INTEGER/BIGINT | true/false/NULL, min/max at each width, 9007199254740993 | S-live verified all four integer boundaries, BIGINT 2^53+1, booleans, and typed NULL; S-contract preserves wire numbers. |
| T-02 | REAL/DOUBLE | finite, ±0, NaN, ±Infinity, NULL, MAP keys | S-live verified these scalar values and typed NULL. M-live separately checks REAL/DOUBLE keys and special values. |
| T-03 | DECIMAL | p=1/18/19/38, zero and high scale, both signs, NULL | S-live: p=1/18/19/38, s=0/4/8/38, both signs, zero/NULL, exact scale. L-contract guards original literals against SQLGlot rounding. |
| T-04 | NUMBER | 50 digits, engine precision limit, exponent, special values, NULL | O-live: exact coordinator strings for 50/200 digits; 201st digit rounded HALF_UP to 200; normalized scale [-16384,16383], unit-coefficient boundaries/errors, ±Infinity/NaN/NULL, and trailing-zero normalization. Engine precision is bounded. |
| T-05 | VARCHAR/CHAR/JSON | Unicode, spaces, empty, NULL, date-like text, escaped/large/nested JSON | S-live: Unicode/empty/padded CHAR, date/base64-like VARCHAR, JSON object/string/null as text, SQL NULL. A separate large/escaped JSON corpus is not verified. |
| T-06 | VARBINARY/UUID/IPADDRESS | empty, 00ff, NULL; UUID; IPv4/IPv6 | S-live: empty/nonempty binary, UUID, IPv4/IPv6, and typed NULL; binary JSON wrapper differs from text control. |
| T-07 | DATE | negative year, year 0, >9999, NULL | S-live: -2001, year 0, leap date, +10000, and typed NULL; examples outside Python's date range. |
| T-08 | TIME(P), TIME(P) WITH TIME ZONE | P=0..12, midnight/boundary, offset, NULL | S-live: both families at all precisions with independent CAST rounding reference; midnight/upper, UTC/+05:30 and typed NULL examples. |
| T-09 | TIMESTAMP(P), WITH TIME ZONE | P=0..12, upper/negative year, UTC/offset/IANA, NULL | S-live: both families at all precisions; P12 negative/upper/+10000, year 0, UTC/+05:30/Europe/Paris, typed NULL. |
| T-10 | INTERVAL YEAR TO MONTH / DAY TO SECOND | both signs, qualifiers/leading precision, 12 fractional digits, nested/NULL | S-live: all 13 qualifiers, leading precision, 12 digits, negative year-month/-1 ps, typed NULL. P-contract: nested interval(12), negotiation on/off; unknown read-only syntax rejected by guard, full forwards original SQL. |
| T-11 | ARRAY/ROW | empty/NULL, unnamed/named/duplicate/quoted fields, nesting | R-live: five cases and 31 assertions verify exact recursive values. R-contract: two driver/MCP tests. No claim for every type combination. |
| T-12 | MAP | scalar and supported composite keys, nested MAP, NULL values, non-colliding exact keys | M-live: 92 MCP calls and 14 raw probes, exact scalar/typed keys and nested MAP, raw tags for composite/opaque keys. Four actual collisions fail before json.loads. Irreversible key text is not structurally decoded. |
| T-13 | HyperLogLog/P4HyperLogLog, QDigest/TDigest, SetDigest | real sketches and NULL; typed siblings | O-live: all seven listed variants and NULL as exact base64 against native binary reference (P4 through HyperLogLog). R/O-live preserve typed siblings. No semantic decoder. |
| T-14 | Geometry/SphericalGeography, BingTile/KdbTree/Color and available plugin types | safe constants/aggregates, declared type, wire bytes/text/JSON, NULL | O-live: WKT POINT, BingTile/KdbTree JSON, color text and NULL kept raw. KdbTree constructor confirmed in full execute separately from the read-only seed. Other plugin modules are not verified. |
| T-15 | VARIANT | scalars, arrays/objects, typed numbers/temporal values, NULL, negotiated binary | O-live/O-contract: production VARIANT_BINARY and exact parquet-variant wrapper, typed/binary/nested/null distinctions. Temporal CAST precision loss before wire is protocol-limited. No semantic decoder. |

The [484 release notes](https://trino.io/docs/current/release/release-484.html)
describe interval precision and JSON changes. Old fixtures do not establish
new wire behavior. Run ARRAY/MAP/ROW and new scalar cases through the real
driver and an available live coordinator.

## 5. Trino connections

Contract: [trino-connections](../openspec/changes/enable-full-trino-compatibility/specs/trino-connections/spec.md).

| ID / requirement | Status and evidence | Acceptance check and expected result | Tasks |
| --- | --- | --- | --- |
| CON-01 Explicit configuration | `verified-contract` host/port/user/catalog/schema/CA/timeouts and SQL input cap; SES-contract tests initial overrides/inheritance; SES-limits-contract keeps process quotas/deadlines out of Trino properties. `verified-live` tiny/UTC; CON-config-contract/live set source, roles, tags, and properties for stateless and managed requests; SQL confirms catalog/schema/timezone. | Check current context and recorded headers, and reject invalid or incompatible settings before SQL. | 4.1–4.2, 5.1 |
| CON-02 None and Basic | `verified-live` CON-auth-live: explicit none over loopback HTTP; explicit and legacy Basic over verified HTTPS; bad password/login and missing credentials rejected. `verified-contract` auth selection is strict and ignores .netrc. | Local no-auth and trusted-CA Basic, valid and invalid credentials. Do not inherit credentials from another mode. | 1.3, 5.2 |
| CON-03 JWT/OAuth2/certificate | `verified-contract` CON-auth-contract and CON-oauth-contract validate settings, browser permission, and OAuth2 token refresh. `verified-live` [CODEX-PYPI-AUTH-live](evidence/codex-pypi-020-auth-trino-484.json) and [CODEX-PYPI-022-AUTH-live](evidence/codex-pypi-022-auth-trino-484.json) confirm local Keycloak, one sign-in for two calls in a session, and refusal without a browser on PyPI 0.2.0 and 0.2.2. [CODEX-PYPI-JWT-MTLS-live](evidence/codex-pypi-020-jwt-mtls-trino-484.json) and [CODEX-PYPI-022-JWT-MTLS-live](evidence/codex-pypi-022-jwt-mtls-trino-484.json) confirm local RS256 and mTLS with successful and rejected reads on PyPI 0.2.0 and 0.2.2. `available-unverified`: external OAuth2 provider, JWT issuer/JWKS, and external PKI. | JWT valid, absent, bad issuer/audience, expiry. mTLS trusted, missing, untrusted certificate. OAuth2 sign-in, session reuse, and browser-disabled refusal. | 5.2–5.3 |
| CON-04 Kerberos/GSSAPI extras | `verified-contract` CON-negotiate-contract: separate extras, native dependencies, adapter parameters, TLS challenge, and no fallback. `verified-live` [CODEX-PYPI-AUTH-live](evidence/codex-pypi-020-auth-trino-484.json) and [CODEX-PYPI-022-AUTH-live](evidence/codex-pypi-022-auth-trino-484.json) confirm both adapters with a local MIT KDC and rejection of an empty cache on PyPI 0.2.0 and 0.2.2. External realm `available-unverified`. | Test both adapters over HTTPS, with a ticket and an empty cache. Base install does not require either extra. | 5.4 |
| CON-05 TLS and insecure opt-in | `verified-live` CON-auth-live: private CA accepted, untrusted CA rejected. `verified-contract` CA path, HTTPS whenever secrets are used, valid client pair, and no credentials on a foreign origin. Local TLS/MCP verifies trusted CA with a matching name and rejects mismatch before HTTP. No option to disable TLS verification or send secrets over HTTP. | Bad hostname/CA, missing cert/key, no silent verify=false, and HTTP with secrets rejected. | 5.1–5.2 |
| CON-06 Identity and headers | `verified-contract` SES-contract: session arguments do not change destination, auth, or mode. SES-state-contract applies/resets SQL user, roles, and Original-* within one ID. `verified-live` SES-state-live preserves Basic impersonation denial. CON-config-contract supplies separate Basic and extra credentials without foreign-origin authorization; CON-config-live confirms catalog role NONE. CON-auth-contract/live separate TRINO_AUTH_USER and TRINO_USER with no identity change after denial. CON-negotiate-contract separates principal from SQL user. External provider sign-in and connector extra credentials not yet verified. | Verify principal vs user, roles/extra credentials, protected headers, ACCESS_DENIED, and no sharing of credentials/context between connections. | 4.1, 4.3, 5.1–5.4 |
| CON-07 Response state updates | SES-state/SES-prepared/SES-tx-contract and live: terminal context/prepare updates, PATH, and STARTED/CLEAR for manual SQL. Successful identity change and valid terminal error with CLEAR are wire-only. SES-cleanup-contract/live: terminal CLEAR and ROLLBACK affect session closure; broken active connection tested on wire. CON-spool-contract/live preserve SET SESSION headers and timezone in negotiated spooling. | Audit set/clear catalog/schema/session/role/auth/prepared/transaction/path headers and the following request through the scoped HTTP adapter. | 1.2, 4.1, 4.3–4.6, 5.5 |
| CON-08 Direct and spooled encodings | `verified-contract` CON-spool-contract: direct/fallback, inline and scoped TLS retrieval for all three encodings, exact MAP/temporal/binary, session updates, and invalid negotiation without DDL replay. `verified-live` CON-spool-live: four modes, inline and actual COORDINATOR_PROXY segments. CORPUS-live: equal values and native TABLE_NOT_FOUND (46), one POST per format. [CODEX-PYPI-SPOOL-MINIO-live](evidence/codex-pypi-020-spooling-minio-trino-484.json) and [CODEX-PYPI-022-SPOOL-MINIO-live](evidence/codex-pypi-022-spooling-minio-trino-484.json) confirm exact direct/spooled parity and real puts, gets, and deletes in MinIO through Codex on PyPI 0.2.0 and 0.2.2. Direct client access to object storage, worker redirects, and SSE-C are `available-unverified` live. | Compare values, types, limits, and headers. Reject wrong encoding, segment, or redirect without SQL replay. Audit object-store counters to distinguish spooling from a direct response. | 5.5, 7.1 |
| CON-09 Timeouts and unknown outcomes | `verified-contract` DEADLINE-contract covers HTTP/SQL budgets and bounded cleanup; CANCEL-contract checks safe cancellation failures. ERROR-contract distinguishes failure to connect, lost response, and HTTP page error after possible write. `verified-live` DEADLINE-live cancels queued reads on Trino 484 with both budgets; WRITE-FAULT-contract/live cover rejected DELETE, late error after update count, and actual INSERT/COMMIT hidden by lost reply. | Verify request/page timeouts, queue, failed network cleanup, correct outcome, and a single SQL submission. | 6.1–6.4 |
| CON-10 Redaction and reproducibility | `verified-contract` baseline CLI and X-contract: passwords absent from text/structured errors; raw input not echoed. CON-config-contract redacts URL-encoded and raw extra credentials in errors, warnings, and stderr. CON-auth-contract redacts JWT and raw/Base64 Basic and omits PEM paths from startup errors. Reports are sanitized. CON-oauth-contract conceals token, callback URL, and provider error; CON-negotiate-contract conceals native errors, principal, and test tokens. TLS header tests do not establish connector auth. | Look for password/JWT/OAuth/private key/extra headers in nested exceptions, stdout/stderr/JSON/report. Keep category and query ID without exposing secrets. | 5.1–5.4, 6.3, 7.4 |

## 6. MCP interface

Contract: [mcp-interface](../openspec/changes/enable-full-trino-compatibility/specs/mcp-interface/spec.md).

| ID / requirement | Status and evidence | Acceptance check and expected result | Tasks |
| --- | --- | --- | --- |
| MCP-01 Tools and capabilities | `verified-contract` X-contract and `verified-live` X-live: eight tools on `73e8d3e`, six compatible read contracts, execute, and lazy get_capabilities. SES-contract: open/close in tools/list and callable, ownership and supports_managed_sessions: true. SES-limits-contract verifies reported limits/lifetimes. SES-prepared/SES-tx-live: prepared_statements and transactions advertised in full. LOAD-contract: shared limits are reported and discovery responds under pool saturation. | Actual stdio tools/list and calls retain old argument and output schemas. Capabilities report the active mode without secrets. | 3.5, 4.1–4.5, 6.6 |
| MCP-02 Truthful annotations | `verified-contract` X/SES-contract and `verified-live` X-live: read/execute/capabilities annotations and independent runtime policy. State-changing session tools are neither read-only nor idempotent. | Verify read-only/idempotent/destructive hints for each tool and independent runtime denials. | 3.5, 4.1 |
| MCP-03 Structured results and errors | `verified-live` X-live confirms statement schema, native code and ID, and isError. `verified-contract` E/X-contract cover late errors, nullable counts, and unknown outcome after unfinished truncation. ERROR-contract retains the five legacy fields, native name/code/ID, safe local HTTP status, and outcome consistent with proof. | Check success schema, native errors and IDs, nullable counts, and outcome_unknown with isError=true if a mutation is unconfirmed. | 2.5, 3.5, 6.3 |
| MCP-04 Limits and completion | `verified-live` baseline truncation and X-live reported cap 10. `verified-contract` X-contract lower of 100 or configured cap, pre-wire rejection over cap, and no success on unfinished truncation; E/LIMIT-contract covers UTF-8 budgeting including metadata, exact boundary, and safe metadata overflow. | Reject explicit max_rows above cap. Omitted limit uses min(100,cap), including cap10. Include all metadata in the byte budget; truncation does not establish terminal success. | 3.5, 6.5 |
| MCP-05 Cancellation and independence | `verified-contract` and `verified-live` CANCEL: notification/EOF on Trino 484, DELETE for active query, and unrelated session stays responsive. DEADLINE separates SQL and HTTP budgets with cleanup. SES-cleanup closes the worker's own cursor. LOAD-contract verifies available stdio under saturated slots and EOF cleanup of queued work and client-owned sessions. | Cancel/deadline/disconnect reaches the worker/cursor; a reachable coordinator receives DELETE, failures are reported, and unrelated sessions remain usable within quotas. | 4.2, 4.6, 6.1–6.2, 6.6 |
| MCP-06 Stdout, privacy, and lazy connect | `verified-contract` X-contract: lazy discovery, strict raw validation without input echo, password redaction, actual stdio auto/legacy. SES-contract: first SQL starts network use; errors do not echo rejected context. CON-oauth-contract: discovery and open without login, explicit browser opt-in, no callback URL or token in MCP/stdout/stderr. CON-negotiate-contract: no runtime/ticket check before session open or SQL, no native diagnostics in stdout/stderr. LOAD-contract: EOF, structured refusal, and validation do not echo arguments or secrets. | tools/list without Trino traffic/login, stdout carries MCP only, selected auth starts as needed, and failures do not expose tokens, SQL, or arguments. | 3.5, 4.1, 5.3–5.4, 6.6 |

## 7. Compatibility verification

Contract: [compatibility-verification](../openspec/changes/enable-full-trino-compatibility/specs/compatibility-verification/spec.md).

| ID / requirement | Status and evidence | Acceptance check and expected result | Tasks |
| --- | --- | --- | --- |
| VER-01 Versioned matrix | `verified-live` CORPUS-live for the executable Trino 484 corpus; other boundaries have their own classifications. | Each of the 52 requirement rows has an ID, status and scope, test plan, and task. Add observed commands, version, and evidence after implementation without inheriting statuses automatically. | 1.1, 7.1 |
| VER-02 Local fixtures | F-live startup/stop and F-contract safety; N/X-live and SES-state/prepared/tx-live use disposable Memory/TPCH/TLS/Basic fixtures. Verified selective removal of resources and runtime without changing Docker context. CORPUS-live verified separate owned fixtures and their removal. | Clean TPCH/Memory/TLS Basic startup and stop, unique namespace, selective cleanup and leftovers report. No external database, global context switch, or secrets in Git. | 1.3–1.4 |
| VER-03 SQL corpus | `verified-live` B/S/R/M/O read corpus, N UDF/batch/binding, X-live SELECT/metadata/DML/DDL/CALL and failures (29 cases, 278 assertions); SES-state 114/114, prepared 45/45, tx 55/55 over stdio. CORPUS-live repeated these and added Hive rollback of written data. | SQL-01..05 and native connector errors; count/no-row cases, UDF/batch, and controlled CALL. | 3.2–3.4, 4.3–4.5, 7.1 |
| VER-04 Type catalog | `verified-live` S/R/M/O-live: 30 scalar MCP calls/300 values, five recursive cases/31 assertions, 92 MAP calls/14 raw probes, 20 opaque/NUMBER/VARIANT cases/156 assertions. All 15 families have scoped evidence. Irreversible MAP keys and coordinator CAST limits are explicit. CON-spool-contract/live covers representative typed cases, not every type and format combination. | ENC-01..10 and T-01..15 with actual values and negotiation metadata. Give a reason when a type is unavailable. | 2.1–2.4 |
| VER-05 Stateful and transaction proof | SES-state/prepared/tx contract/live: context, prepared statements, transactions, isolation, local/native refusal. User change is wire-only. F/SES-tx-live: read COMMIT/ROLLBACK and Memory write conflict without data changes. SES-cleanup contract/live: ROLLBACK when releasing sessions. CANCEL-live confirms DELETE on active EOF; transport failure in cleanup is wire-only. CORPUS-live verifies independent observation of Hive COMMIT, explicit ROLLBACK, and close_session ROLLBACK. | SES-01..06 through real-driver wire fixtures and live cases where available. Mock ROLLBACK is not proof of a live data change. | 4.1–4.6, 7.1 |
| VER-06 Connections and protocol proof | CON-auth-live 40/40 for none and Basic, including legacy behavior and errors. Contract auth covers the wire. `verified-live` CODEX-PYPI-AUTH-live and [CODEX-PYPI-022-AUTH-live](evidence/codex-pypi-022-auth-trino-484.json) verify local OAuth2 and Kerberos/GSSAPI with Codex on PyPI 0.2.0 and 0.2.2. CODEX-PYPI-JWT-MTLS-live and [CODEX-PYPI-022-JWT-MTLS-live](evidence/codex-pypi-022-jwt-mtls-trino-484.json) verify local JWT and mTLS on PyPI 0.2.0 and 0.2.2. CON-config-contract/live verifies initial settings and scoped extra credentials, with 72/72 on Trino 484 for non-secret properties. CON-spool-live, CODEX-PYPI-SPOOL-MINIO-live, and [CODEX-PYPI-022-SPOOL-MINIO-live](evidence/codex-pypi-022-spooling-minio-trino-484.json) compare direct with all three encodings using COORDINATOR_PROXY. | Local auth/error cases, optional adapter tests, direct/spooled equivalence and object-store audit. External providers and client-side storage access have separate scope. | 5.1–5.5 |
| VER-07 Timeout, cancellation, and ambiguous writes | `verified-contract` and `verified-live` DEADLINE/CANCEL: both budgets, single submission, waiting/active cancellation by deadline, MCP notice, or EOF. ERROR-contract covers categories before and after possible submission. WRITE-FAULT-contract covers rejected DELETE and late native error. WRITE-FAULT-live shows one finished INSERT and one finished COMMIT without MCP claiming an unobserved outcome. LOAD-contract verifies EOF cancellation of each active operation and transaction cleanup. | Controlled coordinator failures, accepted write with lost reply, lost rollback/cancel. Require bounded cleanup, one submission, and honest outcome_unknown. | 6.1–6.4, 6.6 |
| VER-08 Limits and concurrency | LIMIT-contract: exact row and byte caps and result integrity. SES-contract: isolation across two MCP connections. SES-limits-contract: quotas, expiry, independent concurrent operations on different Trino connections. `verified-contract` LOAD-contract: active/queued limits, overload, queue deadline, managed/stateless/legacy isolation, and normal EOF. | Check byte/metadata/row boundaries with bounded parallel workload, quotas, same-ID serialization, and shutdown. No state leakage. | 4.2, 6.5–6.6 |
| VER-09 MCP, Python, and packaging | `verified-contract` X-contract and `verified-live` X-live: compatible read tools and execute via stdio. PY-contract tests checkout on Python 3.11–3.14; PKG-contract clean wheel and sdist installs on all four versions without auth extras. `verified-live` PKG-live checks both on CPython 3.13.14 and Trino 484 HTTPS Basic. [CODEX-PYPI-live](evidence/codex-pypi-020-trino-484.json) and [CODEX-PYPI-022-FULL-live](evidence/codex-pypi-022-full-trino-484.json) verify INSERT, DDL, and CALL via Codex using PyPI 0.2.0 and 0.2.2 respectively. | Existing read tools and new execute over MCP. Use the Python matrix and separate clean wheel/sdist installs for representative read and full calls. | 7.3, 7.5 |
| VER-10 Comparison and completion | `verified-live` B-live historical baseline; AKKO-live rerun on `408fac7` with Akko 0.10.2: 19 shared read calls per server, 105 and 106 assertions. The [comparison](comparison.md#current-checkout-comparison) explains equal values, format differences, and error signaling. | Use the same data, privileges, and queries. Distinguish MCP calls from assertions, document result and error formats separately, and do not infer relative performance. See [task 7.6 log](../openspec/changes/enable-full-trino-compatibility/progress.md#2026-12-18--76-итоговая-сверка) for final evidence review. | 7.1–7.2, 7.6 |

<a name="python-и-поставка"></a>

## Python and packaging

| CPython | Checkout: macOS arm64 and Ubuntu 24.04 x86_64 | Clean 0.2.0 wheel and sdist installs |
| --- | --- | --- |
| 3.11.15 | `verified-contract`: 727 tests on each OS, Ruff and mypy passed. | `verified-contract`: both artifacts on both OSes, MCP stdio read/full. |
| 3.12.13 | `verified-contract`: 727 tests on each OS, Ruff and mypy passed. | `verified-contract`: both artifacts on both OSes, MCP stdio read/full. |
| 3.13.14 | `verified-contract`: 727 tests on each OS, Ruff and mypy passed. | `verified-contract`: both artifacts on both OSes; `verified-live`: both on macOS, Trino 484 HTTPS Basic. |
| 3.14.6 | `verified-contract`: 727 tests on each OS, Ruff and mypy passed. | `verified-contract`: both artifacts on both OSes, MCP stdio read/full. |

The [CI workflow](../.github/workflows/ci.yml) reruns checkout and package smoke
tests on Ubuntu 24.04 x86_64; see the [0.2.0 run](https://github.com/wa-pis/just-another-mcp-trino/actions/runs/50247853805).
Clean artifact installs use `uv 0.11.23` and hashed base dependencies from
`uv.lock`, without auth extras or development dependencies. MCP stdio runs
in a subprocess with a temporary home and a local fixture. See the [task 7.3 log](../openspec/changes/enable-full-trino-compatibility/progress.md#2026-12-18--73-матрица-python-311314)
for checkout checks and the [task 7.5 log](../openspec/changes/enable-full-trino-compatibility/progress.md#2026-12-18--75-дистрибутивы-020)
for artifact checks. Free-threaded Python, Windows, and external authentication
are outside this matrix.

The base install does not need native Kerberos/GSSAPI prerequisites. Test
optional auth extras separately. A missing external realm or provider does not
block contract tests or count as a live pass. Publishing the package and
hosting MCP over HTTP were not acceptance criteria for this change.

<a name="границы-итогового-прогона"></a>

## Limits of this verification

Results apply to Trino 484 and the listed catalogs. Memory rejects
UPDATE/DELETE/MERGE and does not demonstrate write rollback. Hive separately
demonstrates visible COMMIT and ROLLBACK effects. Composite MAP keys can use a
tagged raw form with limited reversibility. Raw results cannot recover VARIANT
or other values already rounded by the coordinator.

Live authentication checks cover none, HTTPS Basic, JWT RS256, mTLS, OAuth2
with local Keycloak, and Kerberos/GSSAPI with a local MIT KDC. External
OAuth2 providers, JWT issuer/JWKS, external PKI, external KDC/AD, delegation,
required Kerberos mutual authentication, and external connector authorization
remain `available-unverified`. Both OAuth2 runs used a browser helper. Neither tested
an ordinary browser or live token refresh.

Live spooling checks cover `COORDINATOR_PROXY` through local SeaweedFS and,
separately, MinIO with Codex and PyPI 0.2.0 and 0.2.2. Direct client access to object
storage, worker redirects, and SSE-C remain `available-unverified`. Shutdown
checks cover orderly MCP EOF and handled transport errors.
Both Codex EOF runs delivered EOF to the running MCP process's stdin.
Neither run tested closing the Codex app or terminating the MCP process
with a signal.

## Updating evidence

For every new result, record the case ID, package commit, Python/driver/Trino
versions, connector/profile, safe command, expected and actual results,
status, and a link to a sanitized report. Keep credentials, `.env`, private
certificates, and runtime payload dumps out of Git. Mark a failed check
`failed`. Missing verification does not count as a pass. Tagged raw output
requires an exact type/encoding description and a proven reversibility boundary.

Review tasks 1.2–1.4 first, then ENC/SQL/SES/CON/MCP, followed by VER and the
Python/package matrix. This matrix does not automatically check boxes or change
OpenSpec task status.

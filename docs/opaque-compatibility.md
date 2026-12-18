# Opaque types, NUMBER, and VARIANT in Trino 484

The task 2.4 check uses actual MCP stdio, the official driver 0.341.0,
CPython 3.13.14, and a disposable Trino 484 instance with verified TLS and Basic
authentication. The [recorded report](evidence/opaque-trino-484.json) shows
**20/20 MCP calls** and 156/156 checks, including 17 value results and 3
expected errors. A direct raw-driver call verifies each case independently,
with an additional stock-driver reference for legacy VARIANT. The run covers
this configuration and version, and does not establish support for all
plugins or future versions of Trino.

## Reproduce the checks

After starting the [local fixture](local-trino.md):

```console
.venv/bin/python scripts/trino_opaque_smoke.py
.venv/bin/python -m pytest -q tests/test_opaque_results.py
```

The script reads only state created by the fixture, without reading the user's
`.env`. By default, it creates a new private JSON report in the runtime
directory. Use `--output PATH` to select a different path that does not
already exist. For P4HyperLogLog and KdbTree, the direct fixture driver creates
one unique Memory schema and one seed table. MCP runs only SELECT; a
`finally` block removes exactly those objects. The final run confirmed that
both objects were created and removed. The limits were 10 rows and 8192 bytes
with 20 s query and 5 s request timeouts. Every value case returned one row
without truncation. Call durations are not used as benchmarks.

## Verified raw representations

Ordinary opaque values retain the 0.1.1 contract: the exact raw JSON value
passes through, and the declared type stays in the column metadata and the
parent type structure. See the table below and
[`opaque_encoding`](../src/just_another_mcp_trino/opaque.py). The server does
not infer encoding from what a string looks like or add a wrapper to existing
sketch and spatial values. These types do not have a promised semantic decoder.

| Trino type | Raw JSON value / encoding | Live verification |
| --- | --- | --- |
| HyperLogLog, P4HyperLogLog | Base64 of serialized sketch bytes | Nonempty raw value matches the VARBINARY reference; typed NULL is preserved |
| qdigest(bigint), qdigest(real), qdigest(double) | Base64 of serialized digest bytes | All three subtypes, binary reference, and typed NULL |
| tdigest, SetDigest | Base64 of serialized digest bytes | Binary reference and typed NULL |
| Geometry, SphericalGeography | WKT string supplied by the coordinator | POINT (1 2), typed NULL |
| BingTile | JSON object with x/y/zoom | Exact coordinates and zoom, typed NULL |
| KdbTree | JSON object with root/extents/leaf fields | Exact single-leaf object, typed NULL |
| color | Color name or #rrggbb string | #ff007f and typed NULL; named colors were not tested separately |

This configuration has no direct P4HyperLogLog-to-VARBINARY CAST. The
reference uses the supported P4HyperLogLog → HyperLogLog → VARBINARY
conversion. A native MAP with a P4 key separately produces FUNCTION_NOT_FOUND,
code 6, and MCP preserves that error. This is a key comparability limit;
P4 values are available.

Constructor casts for P4HyperLogLog and KdbTree are intentionally outside the
conservative read-only guard. MCP column reads were verified after setup with
the direct fixture driver. On the same Trino 484 instance,
[`execute` in `full` mode](../scripts/trino_mcp_opaque_native_smoke.py)
forwarded both expressions as native SQL; the values and typed NULL matched
the direct driver. Both read-only paths and legacy `query` in `full` mode
rejected the constructor SQL before submission. The read policy does not imply
that a type is unavailable in Trino.

Geometry WKT does not promise to recover the original internal geometry bytes,
SRID, or additional dimensions. BingTile is not emitted as its backing long
integer, and KdbTree is not narrowed to an inferred field schema. Additional
modules outside this fixture were not tested; all families listed here were
available in the fixture.

## NUMBER

NUMBER is returned as an exact string without conversion to floating point.
The NUMBER capability preserves the declared type. In Trino 484, the value
remains a string with or without the capability. The live corpus covered
50 significant digits, a negative value, 200 digits, coordinator rounding
at the 201st digit, trailing-zero normalization, zero, +Infinity, -Infinity,
NaN, and SQL NULL.

In **484**, maximum precision is **200**, with excess digits rounded by the
coordinator using HALF_UP. For example, `1.` followed by 199 ones is
preserved. Appending a 5 as the 201st digit rounds the last retained 1 to 2.
This is verified engine behavior rather than a loss of precision in MCP.

Normalized scale ranges from -16384 through 16383. With a coefficient of 1,
the check covered `1e16384` and `1e-16383`; the adjacent values `1e16385`
and `1e-16384` return INVALID_LITERAL, code 59, through both the direct driver
and MCP. The scale limits do not define a universal exponent range for every
coefficient. These implementation limits belong to this version of Trino and
should be checked after upgrades.

## VARIANT: exact bytes rather than JSON conversion

The production ResultSession explicitly enables VARIANT_BINARY alongside
PARAMETRIC_INTERVAL and the stock driver's capabilities. VARIANT is not
required. Without either variant capability, the coordinator degrades the
metadata to json and returns JSON text: `CAST(X'00FF' AS VARIANT)` and
`CAST('AP8=' AS VARIANT)` produce identical text, losing the distinction
between binary and string values.

VARIANT_BINARY preserves both Parquet Variant byte sequences: metadata and
value, each in base64. A new VARIANT value uses an explicit wrapper:

```json
{"trino_type":"variant","encoding":"parquet-variant","value":{"metadata":"AQAA","value":"PAIAAAAA/w=="}}
```

The server validates the object shape and base64 without decoding the binary
format's semantics. Invalid representations raise ResultEncodingError with
the type and query_id when available, omitting raw cell content from the
message. SQL NULL stays null. Variant null retains a separate wrapper with
metadata AQAA and value AA==.

The live checks cover objects and arrays with nested JSON null, binary and
strings, DATE/TIMESTAMP/BIGINT/DECIMAL, SQL NULL, and ARRAY/ROW alongside
VARBINARY and a separate timestamp(12). These bytes preserve the result
Trino sends. A SQL CAST to VARIANT can reduce temporal precision before
the coordinator returns the value; the wrapper cannot recover discarded picoseconds.

MAP keys have a different wire contract: the capability does not change
Java toString() for keys. A VARIANT key can carry only the primitive type
name without its value. This wrapper does not decode that text. See the
[result contract](result-codecs.md) for raw keys and duplicate JSON field
rejection. This checkpoint predates spooling support; it did not establish
preservation through segment decoding.

## Contract tests and sources

The 33 tests in [test_opaque_results.py](../tests/test_opaque_results.py)
cover the registry, legacy leaf codecs, exact Variant bytes and NULL, rejection
of invalid formats, actual driver and MCP pages, and origin and redirect
boundaries. Together with 20 interval cases, 53 tests passed. This wire
evidence is separate from the live run.

- [Trino 484 JSON and VARIANT encoder](https://github.com/trinodb/trino/blob/484/core/trino-main/src/main/java/io/trino/server/protocol/JsonEncodingUtils.java)
- [VARIANT binary and null coordinator tests](https://github.com/trinodb/trino/blob/484/core/trino-main/src/test/java/io/trino/server/protocol/TestJsonEncodingUtils.java)
- [NUMBER metadata negotiation](https://github.com/trinodb/trino/blob/484/core/trino-main/src/main/java/io/trino/server/protocol/ProtocolUtil.java)
- [NUMBER precision](https://github.com/trinodb/trino/blob/484/core/trino-spi/src/main/java/io/trino/spi/type/NumberType.java)
- [NUMBER normalization and scale](https://github.com/trinodb/trino/blob/484/core/trino-spi/src/main/java/io/trino/spi/type/TrinoNumber.java)
- [Geometry WKT](https://github.com/trinodb/trino/blob/484/plugin/trino-geospatial/src/main/java/io/trino/plugin/geospatial/AbstractGeometryType.java)
- [BingTile object](https://github.com/trinodb/trino/blob/484/plugin/trino-geospatial/src/main/java/io/trino/plugin/geospatial/BingTile.java)
- [KdbTree object](https://github.com/trinodb/trino/blob/484/lib/trino-geospatial-toolkit/src/main/java/io/trino/geospatial/KdbTree.java)
- [VARIANT temporal CAST](https://github.com/trinodb/trino/blob/484/core/trino-main/src/main/java/io/trino/util/variant/PrimitiveVariantEncoder.java)

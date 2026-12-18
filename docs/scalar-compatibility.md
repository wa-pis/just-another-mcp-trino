# Reproducible checks for scalar results

The task 2.1 check uses the package's actual MCP stdio subprocess, the official
`trino==0.341.0` driver, and a disposable Trino 484 instance with HTTPS, a
verified local CA, and Basic authentication. The runner reads only the state
created by the [local fixture](local-trino.md), without reading the user's
`.env`. All SQL consists of SELECT expressions, with no table changes or
external credentials.

## Reproduce the checks

After running `scripts/local_trino.py up` from the checkout root:

```console
.venv/bin/python scripts/trino_scalar_smoke.py --runtime-dir .local/compatibility-trino
.venv/bin/pytest -q tests/test_scalar_contract.py
```

Use the optional `--output PATH` to name the private JSON report. The runner
does not overwrite existing files; by default it creates a new file in the
runtime directory. The report contains SQL, independently specified expected
values, actual columns and rows, check results, and versions. It does not
publish credentials, the endpoint, or fixture state. The runner exits nonzero
on any unexpected error, precision loss, type mismatch, or truncation. It does
not skip checks based on capabilities.

## Recorded evidence

[scalar-trino-484.json](evidence/scalar-trino-484.json) records CPython 3.13.14,
driver 0.341.0, MCP SDK 2.3.0, and source package 0.1.1 during task 2.1.
This run tested the working source checkout. It makes no claim about a
released wheel. The image ID is in the JSON report. The
[compatibility matrix](compatibility-matrix.md) distinguishes this evidence
from later implementation stages.

**30/30 MCP calls passed:** 15 groups with 150 scalar columns in total, each
repeated under two profiles, for 300 values. Each group returns one row.
Column metadata is compared exactly. Values are compared as strict JSON,
distinguishing booleans, integers, and strings, and preserving signed zero,
CHAR padding, and the exact BIGINT text.

| Profile | Row cap | Byte cap | Query / request timeout |
| --- | --- | --- | --- |
| standard | 100 | 100000 | 30 s / 10 s |
| bounded | 1 | 8192 | 20 s / 5 s |

| Group | Verified values |
| --- | --- |
| Numbers | BOOLEAN true/false; min/max TINYINT/SMALLINT/INTEGER/BIGINT; BIGINT 2^53+1; finite REAL/DOUBLE, +0/-0, NaN, and ±Infinity. |
| DECIMAL | Precision 1/18/19/38; scale 0/4/8/38; negative values, zero, and 38 significant digits. |
| Text and binary | VARCHAR/CHAR, Unicode and emoji, empty strings and binary values, the base64 wrapper, padded CHAR, and text that resembles a date or base64. |
| JSON and identifiers | JSON object/string/null as text; UUID; IPv4/IPv6. SQL NULL was tested separately. |
| Temporal | Negative date, years 0 and 10000, a timestamp at Python's upper boundary, and TIME/TIMESTAMP with 12 fractional digits and UTC, offset, or region. |
| Precision sweep | TIME, TIME WITH TIME ZONE, TIMESTAMP, TIMESTAMP WITH TIME ZONE: every P=0..12, including CAST rounding against an independent Decimal reference. |
| Intervals | All 13 year-month and day-time qualifiers; leading precision; signs and 12 fractional digits, including -1 ps. |
| Typed NULL | 21 columns across scalar families, including temporal, interval, binary, and JSON. |

A separate unmodified raw-driver reference confirms legacy interval rounding
to milliseconds and unqualified metadata without `PARAMETRIC_INTERVAL`.
The MCP path preserves the full fraction and qualifier metadata. The typed
interval wire format includes the fields for the entire family: SECOND is
`0 00:00:01.123456789012`, and MONTH is `1-3`.
`CAST(interval AS VARCHAR)` uses a different representation.
See the [Trino 484 REST documentation](https://github.com/trinodb/trino/blob/484/docs/src/main/sphinx/develop/client-protocol.md)
for negotiation and the [Trino 484 type documentation](https://github.com/trinodb/trino/blob/484/docs/src/main/sphinx/language/types.md)
for precision.

The wire contract passed **2/2 tests**, covering 38 columns with realistic JSON
wire values and the same typed NULL cases. A test coordinator sends two pages.
The actual driver and MCP subprocess preserve public types and values, follow
nextUri to the end of the result, and advertise `PARAMETRIC_INTERVAL`. This
contract evidence is separate from the live run.

See [result encoding](result-codecs.md) for the representation contract.
This corpus did not cover ARRAY/MAP/ROW, opaque or plugin types, NUMBER/VARIANT,
spooled storage, data changes, managed sessions, external auth providers, or
other Python and Trino versions. Individual call durations are not used to
make comparative performance claims.

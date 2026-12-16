# Runtime comparison with Akko

Tested on 2026-12-16: `just-another-mcp-trino` 0.1.0 and 0.1.1 against
[`akko-mcp-trino` 0.10.2](https://github.com/AKKO-p/akko-mcp-trino).
This summary contains no connection credentials or private endpoint details.

## Setup

- One real Trino 484 coordinator, HTTPS with a trusted test CA and Basic Auth.
- The same credentials and endpoint for both servers; read-only access.
- TPCH `tiny` data, with a five-row sample from `nation`.
- Real MCP clients launched each server over stdio and made calls sequentially.
- Both configured for 10 rows, an 8192-byte result budget, a 15-second query
  timeout and a 10-second HTTP request timeout.
- Akko used service identity mode, its EXPLAIN opt-in, and a high cell character
  limit so the byte-budget case would exercise result truncation.

## Results and temporal fix

Each main run made 22 calls per server. The baseline passed 94/94 checks;
the repeat passed 96/96, including a new exact `timestamp(12)` assertion for
each server. The extra assertions make these different check sets.

Both passed basic SELECT, CTE, decimal and large integer values, duplicate
column names, Unicode, metadata, table sampling, EXPLAIN, expected SQL errors,
and the row and byte truncation cases.

| Temporal case | Ours 0.1.0 | Ours 0.1.1 | Akko 0.10.2 |
| --- | --- | --- | --- |
| `timestamp(12)` fraction `.123456789012` | Rounded to `.123457` | All 12 digits preserved | All 12 digits preserved |
| `DATE '-2001-08-22'` | Result conversion error | Exact value | Exact value |
| `9999-12-31 23:59:59.999999999999` | Result conversion error | Exact value | Exact value |

The separate temporal follow-up made four calls per server: the negative date
and upper timestamp, each as a typed value and as a VARCHAR reference. After
the fix, all eight returned the exact expected values. Typed timestamps use
`T` between date and time; VARCHAR references retain Trino's space separator.
Expected values account for that distinction without discarding any digits.

A further constant SELECT per server verified ARRAY values with NULL, named
ROW values containing the negative date and upper timestamp, MAP with date
keys, TIME(12), and TIMESTAMP(12) with a named zone: 8/8 checks per server.
Ours retained `Europe/Paris`; Akko returned the equivalent `+01:00` offset for
the tested winter date. Both retained all fractional digits.

For `timestamp(3)`, ours now returns `.123`, while Akko returns `.123000`.
That is a formatting difference with no precision loss. It explains the raw
row inequality in the combined decimal/date/timestamp case after the fix.

## Practical interface differences

| Area | Ours 0.1.1 | Akko 0.10.2 |
| --- | --- | --- |
| Discovered tools | 6 | 9 |
| Successful results | MCP structured content with output schemas | JSON in text content, without output schemas |
| Column metadata | Names and Trino types | Names |
| Query diagnostics | Query ID, selected statistics and duration | Smaller query-result payload |
| Tested errors | MCP error flag set | `{error, kind}` payload with MCP error flag unset |
| Session context observed | Catalog `tpch`, schema `tiny`, timezone `UTC` | Catalog `tpch`, no default schema, timezone `Europe/Samara` |

Akko also advertised column search, schema description and table profiling;
those extra tools were discovered but not executed. Its metadata tools expose
pagination. Ours also returned the `system` catalog and table types, while
Akko's catalog list omitted `system` and its table list contained names only.
Fully qualified table names avoided the default-schema difference in queries.

Binary and map encodings intentionally differ. For bytes `00ff`, ours returns
`{"base64":"AP8="}` and Akko returns `"00ff"`. For integer map keys, ours
uses `{"entries":[[1,"one"],[2,"two"]]}`; Akko uses JSON object keys
`{"1":"one","2":"two"}`. These differences require consumers to follow
each server's contract; a raw row inequality alone is not a query failure.

## Limits and interpretation

Both returned 10 of 100 generated rows with a truncation marker. Both omitted
an oversized single row and reported byte truncation. That row contained
`repeat('x', 10000)`, a Trino array of 10,000 elements, rather than one long
string. The byte budgets are not identical measures: ours counts compact
structured JSON, while Akko budgets its returned text.

The repeat's three warm `SELECT 1` calls had medians of 25.644 ms for ours
and 27.260 ms for Akko. Three sequential calls in a fixed server order do not
establish a performance advantage or a meaningful before/after speedup.

No mutations, deliberate delays, large scans or load tests were sent. This
run does not establish write-policy completeness, deadline enforcement,
long-query cancellation or production behavior under concurrency.

Both servers satisfy the basic workflow tested here. Akko offers more tools
and compact responses; ours offers a typed, structured MCP contract and
query diagnostics. The temporal defects found in ours 0.1.0 are fixed in
0.1.1 and covered by the repeat's exact-value checks and regression tests.

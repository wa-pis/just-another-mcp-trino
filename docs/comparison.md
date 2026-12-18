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

## Current checkout comparison

The repeat compares this project's checkout at `408fac7` with
`akko-mcp-trino` 0.10.2. The package still reports version 0.1.1 at that
checkout; the commit distinguishes this run from the historical 0.1.1
baseline above. The [runner](../scripts/trino_mcp_akko_comparison.py) writes a
[separate anonymized report](evidence/akko-comparison-trino-484.json).

Both servers use the same disposable Trino 484 coordinator over verified
HTTPS, with the same Basic credentials and TPCH `tiny` data. They run over
MCP stdio in read-only mode. The comparison checks the same effective context:
catalog `tpch`, no default schema, and timezone `UTC`. Queries use fully qualified
table names. Both have a 10-row limit, a nominal 8192-byte result budget, a
15-second query timeout, and a 10-second HTTP request timeout. Akko uses service
identity mode, enables EXPLAIN, and sets a 30-second ceiling per MCP call and
a cell limit of 1,000,000 characters, so the byte limit applies before the
cell cap in the tested case. The 8192-byte settings count different payloads: our
compact structured JSON and Akko's returned text.

### Results

Our server passed 105 checks and Akko passed 106. Each received one `tools/list`
request and 19 tool calls: 15 calls that take SQL (including one EXPLAIN and two
expected errors) and four metadata calls. Those counts describe MCP calls; the
runner did not count SQL submissions to Trino. Some checks are specific to one
server's response format, so the assertion counts are not a score.

Both returned the expected values for SELECT, CTE, TPCH table sampling, exact
DECIMAL scale, a BIGINT above 2^53, Unicode, duplicate column names, and the
nested and boundary temporal cases. Both returned TPCH metadata and an EXPLAIN
plan. Each returned 10 of 100 rows in the row limit case and omitted the first
oversized array in the byte limit case, with a truncation marker both times.

| Observed interface | This checkout | Akko 0.10.2 |
| --- | --- | --- |
| Tools discovered | 10 | 9 |
| Query output | Structured content with column names and Trino types | JSON text with column names |
| Table listing | Names and table types | Names and a `next_offset` pagination field |
| Missing TPCH table | `isError: true`, with `TABLE_NOT_FOUND` | `isError: false`, with `kind: table` in the error body |
| Multiple statements | `isError: true`, with a policy error | `isError: false`, with `kind: read_only` in the error body |

Both preserved the tested 12-digit fractions. The `timestamp(3)` values `.123`
and `.123000` were equivalent. For the tested winter date, our `Europe/Paris`
and Akko's `+01:00` identified the same instant; Akko's result did not retain
the region name. Base64 `{"base64":"AP8="}` and hex `"00ff"` represented the
same bytes. Our integer MAP kept numeric keys in entry pairs. Akko used string
keys in a JSON object; the original key type comes from the SQL, not from
that JSON object. These results cover the shared read cases. Writes, managed sessions,
cancellation, and load are outside the comparison. The runner took no timing
measurements.

### Reproduce the comparison

Use the prerequisites and pinned Docker image from the
[disposable Trino instructions](local-trino.md). From the repository checkout,
create a separate Akko environment and a fresh fixture. For Colima, set
`docker_socket` to the local Unix socket of the intended Docker profile.

```sh
report_dir=$(mktemp -d)
mkdir -p .local
fixture_dir=$(mktemp -d "$PWD/.local/akko-comparison.XXXXXX")
runtime="$fixture_dir/trino"
akko_python="$report_dir/akko/bin/python"
docker_socket=${docker_socket:-unix:///var/run/docker.sock}

uv sync --locked --python 3.13.14
uv venv --python 3.13.14 "$report_dir/akko"
uv pip install --python "$akko_python" 'akko-mcp-trino==0.10.2' \
  'trino==0.341.0' 'sqlglot==30.40.0' 'mcp==2.3.0'
uv run --locked python scripts/local_trino.py \
  --docker-host "$docker_socket" --runtime-dir "$runtime" up
uv run --locked python scripts/trino_mcp_akko_comparison.py \
  --runtime-dir "$runtime" --akko-python "$akko_python" \
  --output "$report_dir/akko-comparison-trino-484.json"
uv run --locked python scripts/local_trino.py --runtime-dir "$runtime" down
rmdir "$fixture_dir"
```

The fixture lives under the checkout so its bind mounts work with Colima.
Run `down` even if the comparison fails. The output path keeps the new report
separate from the committed evidence. The runner records the checkout it
actually runs and rejects fixture secrets or identifiers in the JSON report.

# Trino result encoding

The contract was verified on Trino 484 with driver 0.341.0. Successful read tools
and `execute` return structured MCP results. Each object in `columns` contains a
`name` and the declared Trino `type`. Each row in `rows` is a positional array:
match values to columns by index so duplicate column names remain distinct.
The declared type determines the conversion, even if an ordinary string looks
like a date, number, or base64. See the [compatibility matrix](compatibility-matrix.md)
for verification status and scope.

| Family | JSON representation |
| --- | --- |
| BOOLEAN | `true` / `false` |
| TINYINT, SMALLINT, INTEGER, BIGINT | Exact JSON integer, including `9007199254740993` |
| REAL, DOUBLE | Finite JSON number; special values are the strings `NaN`, `Infinity`, and `-Infinity` |
| DECIMAL, NUMBER | Exact string supplied by the coordinator, without conversion to floating point; Trino sets the precision and scale limits for NUMBER |
| VARCHAR, CHAR | Text supplied by the coordinator, including empty strings, Unicode, and CHAR padding |
| JSON | JSON text from the coordinator, retained as a string |
| UUID, IPADDRESS | Text supplied by the coordinator, including any address normalization performed by Trino |
| VARBINARY | Object `{"base64":"..."}`; an empty byte sequence is `{"base64":""}` |
| DATE, TIME(P), TIME(P) WITH TIME ZONE | Exact protocol string, without conversion to Python dates or times |
| TIMESTAMP(P), TIMESTAMP(P) WITH TIME ZONE | Protocol string with `T` replacing the first separator between date and time |
| INTERVAL | Exact protocol string, including the sign and supplied fractional digits; the column type retains the qualifier |
| NULL of any type | JSON `null`, distinct from an empty string, the JSON text `null`, and empty VARBINARY |
| ARRAY, ROW | Positional arrays with recursive conversion; field names are not merged |
| MAP(CHAR/VARCHAR, T) | JSON object with string keys and converted values |
| MAP with other key types | `{"entries":[[key,value],...]}`; scalar keys are typed, while composite and opaque keys carry a tag for the original representation |
| Sketches, geometry, opaque plugin types | Original JSON value, text, or base64. The type stays in `columns[].type` |
| VARIANT | `{"trino_type":"variant","encoding":"parquet-variant","value":{"metadata":"...","value":"..."}}` with two base64 sequences |

The JSON text preserves BIGINT precision. A consumer that reads it as a
JavaScript `Number` may lose digits beyond 2^53. Use a JSON parser that supports
large integers for these values.

Temporal values bypass Python `datetime` and `timedelta`. This preserves dates
before year 1 and after 9999, the leading `+` on an extended positive year,
and all 12 fractional digits in `TIME(12)` and `TIMESTAMP(12)`. For example,
`9999-12-31 23:59:59.999999999999` becomes
`9999-12-31T23:59:59.999999999999`. When Trino returns `.123` for
`TIMESTAMP(3)`, it stays `.123`. The suffixes ` UTC`, ` Europe/Paris`, and
` +01:00` retain Trino's format. Clients that need strict ISO 8601 or RFC 3339
must convert these values separately. VARCHAR text with the same contents
remains unchanged.

Trino 484 requires clients to advertise `PARAMETRIC_INTERVAL` before receiving
interval results. Without it, the coordinator can round the fraction to
milliseconds and omit the qualifier from the type. The server preserves the
coordinator's interval string and declared type. See the
[protocol documentation](protocol-compatibility.md).

The read-only policy accepts recognized read syntax and preserves literals in
the original SQL. For example, `DECIMAL '1.23'` reaches the coordinator with the
same scale. The legacy parser rejects some explicit casts to parametric
intervals. A verified typed NULL expression is
`IF(false, INTERVAL '1.123456789012' SECOND, NULL)`. In `full` mode, `execute`
forwards native SQL to the coordinator for syntax checking. This affects which
SQL the tool accepts; the result encoding is the same once it receives a value.

For MAP, integer, floating-point, and boolean keys become the corresponding
JSON values. DECIMAL, NUMBER, and temporal keys remain strings; VARBINARY keys
become objects with a `base64` field. Two `TIMESTAMP(12)` keys that differ by
one picosecond remain distinct. The server recursively converts nested MAP
values and preserves the order of the pairs it receives.

In direct JSON, Trino 484 serializes composite keys with Java `Object.toString()`.
For example, an ARRAY containing the single string `a, b` and an ARRAY with
two strings `a` and `b` both produce the field name `[a, b]`. The text cannot
unambiguously reconstruct an ARRAY, ROW, or MAP. Composite and opaque keys
carry a tag identifying this original representation:

```json
{"entries":[[{"trino_type":"array(varchar)","encoding":"trino-object-value-to-string","value":"[a, b]"},1]]}
```

If two keys already have the same field name in the coordinator's JSON, the
server rejects the result before the driver parses it. A tagged opaque key
preserves the available Trino text; reconstructing the original ARRAY, ROW,
or MAP from that text is ambiguous. In `execute`, the error name is
`RESULT_ENCODING_ERROR`. Diagnostics include the type and query ID when
available. Legacy `query` sets the MCP error flag and returns text.
The [MAP corpus](evidence/map-trino-484.json) shows protocol-level collisions.

The default is `TRINO_RESULT_ENCODING=direct`. When the coordinator supports
spooling, you can explicitly select `json`, `json+lz4`, or `json+zstd`.
The server validates JSON and checks for duplicate names in each segment before
converting values. See the [protocol documentation](protocol-compatibility.md)
for permitted storage addresses and the scope of live verification.

Sketches, geometry, and some plugin types retain the 0.1.1 contract: base64,
WKT, or JSON passes through with the declared column type. The
[format registry and verification examples](opaque-compatibility.md) describe
these representations. Values of unknown connector types retain their original
JSON. Adjacent fields of known types, such as TIMESTAMP or VARBINARY, still use
their normal conversion rules.

For VARIANT, the server advertises `VARIANT_BINARY`. The wrapper preserves
Parquet Variant metadata and value bytes, including VARIANT values inside ARRAY
and ROW. SQL NULL stays `null`; an internal Variant null has a nonempty wrapper.
Ordinary JSON can lose distinctions, for example between binary and string
values. An unexpected representation for a declared VARIANT causes an encoding
error. The server does not decode the semantic value or recover precision the
coordinator already discarded when casting a temporal value to VARIANT.

## Limits and completion

`TRINO_MAX_RESULT_BYTES` caps the compact UTF-8 JSON result, including metadata.
The outer MCP envelope does not count toward the limit. The server retains a
prefix of whole rows and never cuts base64, Unicode, or nested values. If the
first row is too large, `rows` can be empty. On truncation, `truncated` is
`true` and `truncation_reason` is `row_limit` or `byte_limit`.

Legacy read tools do not return a `completion` field. A successful `execute`
returns `completion: "completed"` even with truncation, provided the
coordinator confirmed the query ended. `row_count` counts returned rows.
`update_count` is a separate, optional Trino value, where `0` and `null`
are distinct. The response also includes `update_type` and `warnings`.

If a limit is reached before the coordinator confirms completion, `execute`
returns `TRINO_RESULT_INCOMPLETE` with `outcome: "outcome_unknown"`, including
for SELECT. If Trino confirms completion but metadata alone exceeds the limit,
the server returns `TRINO_RESULT_LIMIT` and includes `query_id` when known.
An operation may have changed data successfully without returning a result.
Neither cancellation nor result truncation confirms rollback. See
[execution errors](mcp-execution.md#execution-errors) and the
[migration guide](migration.md).

Sources: [Trino 484 types](https://github.com/trinodb/trino/blob/484/docs/src/main/sphinx/language/types.md),
[protocol and capabilities](https://github.com/trinodb/trino/blob/484/docs/src/main/sphinx/develop/client-protocol.md),
and [coordinator interval serialization](https://github.com/trinodb/trino/blob/484/core/trino-main/src/test/java/io/trino/server/protocol/TestJsonEncodingUtils.java).

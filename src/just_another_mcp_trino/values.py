"""Convert raw Trino values to JSON without narrowing temporal precision or range."""

from __future__ import annotations

import base64
import math
import re
from collections.abc import Callable, Mapping
from datetime import date, datetime, timedelta
from datetime import time as datetime_time
from decimal import Decimal
from typing import Any
from uuid import UUID

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError

from just_another_mcp_trino.opaque import opaque_converter

Converter = Callable[[Any], Any]
_TIMESTAMP_SEPARATOR = re.compile(r"^([+-]?\d+-\d{2}-\d{2}) ")
_TYPE_CONTAINER = re.compile(r"^(array|map|row)\s*\((.*)\)$", re.IGNORECASE | re.DOTALL)
_ROW_FIELD = re.compile(r'^(?:"(?:[^"]|"")*"|[^\W\d]\w*|_\w*)\s+(.+)$', re.DOTALL)
_STRING_TYPES = {exp.DType.CHAR, exp.DType.VARCHAR, exp.DType.TEXT}
_INTEGER_TYPES = {exp.DType.TINYINT, exp.DType.SMALLINT, exp.DType.INT, exp.DType.BIGINT}
# Other MAP key types use Java object-to-string output, which is not the
# corresponding value encoding (and need not be reversible).
_SCALAR_KEY_TYPES = {
    "boolean",
    "tinyint",
    "smallint",
    "integer",
    "int",
    "bigint",
    "real",
    "double",
    "decimal",
    "number",
    "char",
    "varchar",
    "varbinary",
    "date",
    "time",
    "timestamp",
    "interval",
    "uuid",
    "ipaddress",
    "json",
}


def json_value(value: Any) -> Any:
    """Normalize JSON primitives and already converted Python values."""
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        if math.isfinite(value):
            return value
        return "NaN" if math.isnan(value) else "Infinity" if value > 0 else "-Infinity"
    if isinstance(value, (Decimal, UUID, timedelta)):
        return str(value)
    if isinstance(value, (datetime, date, datetime_time)):
        return value.isoformat()
    if isinstance(value, (bytes, bytearray, memoryview)):
        return {"base64": base64.b64encode(value).decode("ascii")}
    if isinstance(value, Mapping):
        if all(isinstance(key, str) for key in value):
            return {key: json_value(item) for key, item in value.items()}
        return {"entries": [[json_value(key), json_value(item)] for key, item in value.items()]}
    if isinstance(value, (list, tuple)):
        return [json_value(item) for item in value]
    raise TypeError("Unsupported Trino result value")


def result_converter(type_name: str) -> Converter:
    """Compile a converter from the public DBAPI column type, once per query.

    Raw mode avoids the driver's eager Python datetime conversion. SQLGlot
    supplies the nested type tree without relying on private driver metadata.
    Unknown types keep their raw JSON representation without disabling known
    siblings inside a container.
    """
    return _converter(_result_type(type_name))


def _result_type(type_name: str, *, row_field: bool = False) -> exp.DataType:
    type_name = type_name.strip()
    # Decompose containers before parsing their leaves so every nested type
    # retains its exact public spelling for an explicitly tagged raw MAP key.
    container = _TYPE_CONTAINER.fullmatch(type_name)
    if container and (arguments := _type_arguments(container[2])) is not None:
        kind = container[1].lower()
        if kind == "row" or len(arguments) == (1 if kind == "array" else 2):
            result = exp.DataType(
                this={"array": exp.DType.ARRAY, "map": exp.DType.MAP, "row": exp.DType.STRUCT}[
                    kind
                ],
                expressions=[_result_type(arg, row_field=kind == "row") for arg in arguments],
            )
            result.meta["trino_type"] = type_name
            return result
    try:
        result = sqlglot.parse_one(type_name, read="trino", into=exp.DataType)
    except ParseError:
        # Multiword temporal types are unnamed ROW fields too. In particular,
        # SQLGlot currently cannot parse INTERVAL DAY TO SECOND(p).
        unnamed_temporal = re.match(r"^interval\s+(?:year|day)\b", type_name, re.IGNORECASE)
        if row_field and not unnamed_temporal and (field := _ROW_FIELD.fullmatch(type_name)):
            return _result_type(field[1])
        result = exp.DataType(this=exp.DType.USERDEFINED, kind=type_name)
    result.meta["trino_type"] = type_name
    return result


def _type_arguments(text: str) -> list[str] | None:
    """Split container arguments without splitting quoted names or inner types."""
    if not text.strip():
        return []
    arguments: list[str] = []
    start = depth = index = 0
    quote: str | None = None
    while index < len(text):
        char = text[index]
        if quote is not None:
            if char == quote:
                if index + 1 < len(text) and text[index + 1] == quote:
                    index += 1
                else:
                    quote = None
        elif char in {'"', "'"}:
            quote = char
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth < 0:
                return None
        elif char == "," and depth == 0:
            arguments.append(text[start:index].strip())
            start = index + 1
        index += 1
    arguments.append(text[start:].strip())
    return None if quote or depth or not all(arguments) else arguments


def _converter(data_type: exp.DataType, *, map_key: bool = False) -> Converter:
    kind = data_type.this
    type_name = data_type.meta["trino_type"]
    if map_key and re.split(r"[\s(]", type_name.casefold(), maxsplit=1)[0] not in _SCALAR_KEY_TYPES:

        def raw_key(value: Any) -> Any:
            return (
                None
                if value is None
                else {
                    "trino_type": type_name,
                    "encoding": "trino-object-value-to-string",
                    "value": value,
                }
            )

        return raw_key
    if kind == exp.DType.ARRAY:
        item = _converter(data_type.expressions[0])

        def array(value: Any) -> Any:
            return None if value is None else [item(element) for element in value]

        return array
    if kind == exp.DType.STRUCT:
        fields = [
            _converter(field.args["kind"] if isinstance(field, exp.ColumnDef) else field)
            for field in data_type.expressions
        ]

        def row(value: Any) -> Any:
            if value is None:
                return None
            return [convert(element) for convert, element in zip(fields, value, strict=True)]

        return row
    if kind == exp.DType.MAP:
        key_type, value_type = data_type.expressions
        key_converter = _converter(key_type, map_key=True)
        value_converter = _converter(value_type)
        string_keys = key_type.this in _STRING_TYPES

        def mapping(value: Any) -> Any:
            if value is None:
                return None
            if string_keys:
                return {key: value_converter(item) for key, item in value.items()}
            return {
                "entries": [
                    [key_converter(key), value_converter(item)] for key, item in value.items()
                ]
            }

        return mapping
    if not map_key and (opaque := opaque_converter(type_name)) is not None:
        return opaque
    if kind in {exp.DType.TIMESTAMP, exp.DType.TIMESTAMPTZ}:

        def timestamp(value: Any) -> Any:
            if isinstance(value, str):
                return _TIMESTAMP_SEPARATOR.sub(r"\1T", value, count=1)
            return json_value(value)

        return timestamp
    if kind in {exp.DType.BINARY, exp.DType.VARBINARY}:

        def binary(value: Any) -> Any:
            # The raw Trino protocol already encodes VARBINARY as base64.
            return {"base64": value} if isinstance(value, str) else json_value(value)

        return binary
    if map_key:
        # JSON object keys arrive as strings regardless of the declared SQL type.
        if kind in _INTEGER_TYPES:
            return lambda value: None if value is None else int(value)
        if kind in {exp.DType.FLOAT, exp.DType.DOUBLE}:
            return lambda value: None if value is None else json_value(float(value))
        if kind == exp.DType.BOOLEAN:

            def boolean_key(value: Any) -> Any:
                if value is None:
                    return None
                text = str(value).lower()
                if text not in {"true", "false"}:
                    raise ValueError("Invalid Trino boolean map key")
                return text == "true"

            return boolean_key
    # DATE, TIME, DECIMAL and intervals are exact protocol strings. Keeping them
    # textual also works outside Python's date range and at picosecond precision.
    return json_value

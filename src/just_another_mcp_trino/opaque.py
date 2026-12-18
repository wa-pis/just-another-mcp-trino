"""Document opaque wire encodings and preserve newly negotiated Variant bytes.

Established opaque values keep their existing raw JSON contract. The registry
names their coordinator representation; it does not provide semantic decoders.
"""

from __future__ import annotations

import base64
import binascii
import re
from collections.abc import Callable
from typing import Any

from just_another_mcp_trino.result_protocol import ResultEncodingError

_BASE64_TYPES = {"hyperloglog", "p4hyperloglog", "tdigest", "setdigest"}
_QDIGEST = re.compile(r"qdigest\s*\(\s*(bigint|double|real)\s*\)", re.IGNORECASE)
_WKT_TYPES = {"geometry", "sphericalgeography"}
_JSON_TYPES = {"bingtile", "kdbtree"}


def opaque_encoding(type_name: str) -> str | None:
    """Describe a proven raw encoding without altering legacy opaque values."""
    normalized = type_name.strip().casefold()
    if normalized in _BASE64_TYPES or _QDIGEST.fullmatch(normalized):
        return "base64"
    if normalized in _WKT_TYPES:
        return "wkt"
    if normalized in _JSON_TYPES:
        return "trino-json"
    if normalized == "color":
        return "trino-color"
    if normalized == "variant":
        return "parquet-variant"
    return None


def _base64_text(value: Any) -> None:
    if not isinstance(value, str):
        raise ValueError("Expected base64 text")
    base64.b64decode(value, validate=True)


def opaque_converter(type_name: str) -> Callable[[Any], Any] | None:
    """Wrap only newly negotiated VARIANT_BINARY values; preserve SQL NULL.

    This is exact raw preservation of the two Parquet Variant byte sequences,
    not a semantic decoder. Legacy JSON text and decoded JSON objects cannot
    preserve its complete type system. MAP keys have a different wire contract.
    """
    if type_name.strip().casefold() != "variant":
        return None

    def convert(value: Any) -> Any:
        if value is None:
            return None
        try:
            if not isinstance(value, dict) or set(value) != {"metadata", "value"}:
                raise ValueError("Expected binary Variant metadata and value")
            _base64_text(value["metadata"])
            _base64_text(value["value"])
        except (ValueError, TypeError, binascii.Error):
            raise ResultEncodingError(
                "Cannot preserve the declared parquet-variant representation.",
                trino_type=type_name,
            ) from None
        return {"trino_type": type_name, "encoding": "parquet-variant", "value": value}

    return convert

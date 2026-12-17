"""Validate Trino segment payloads before converting them to direct JSON rows."""

from __future__ import annotations

import base64
import json
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from importlib import import_module
from typing import Any, cast

from just_another_mcp_trino.result_protocol import ResultEncodingError

SUPPORTED_ENCODINGS = ("json", "json+lz4", "json+zstd")
# The stock coordinator targets at most 16 MiB per segment by default. Allow
# headroom for the last page in a segment while bounding both representations.
MAX_SEGMENT_BYTES = 32 * 1024 * 1024
MAX_DECODED_SEGMENT_BYTES = 32 * 1024 * 1024

_Error = Callable[[str], ResultEncodingError]


@dataclass(frozen=True, slots=True)
class _Metadata:
    wire: int | None
    uncompressed: int | None
    rows_count: int | None

    @property
    def decoded(self) -> int | None:
        return self.uncompressed if self.uncompressed is not None else self.wire


def _validate_metadata(metadata: object, encoding: str, error: _Error) -> _Metadata:
    if encoding not in SUPPORTED_ENCODINGS:
        raise error("Unsupported result segment encoding.")
    if not isinstance(metadata, dict):
        raise error("Invalid result segment metadata.")

    def integer(key: str, *, minimum: int, maximum: int | None = None) -> int | None:
        if key not in metadata:
            return None
        value = metadata[key]
        if not isinstance(value, int) or isinstance(value, bool) or value < minimum:
            raise error("Invalid result segment size or row count.")
        if maximum is not None and value > maximum:
            raise error("A result segment exceeds its byte limit.")
        return value

    wire = integer("segmentSize", minimum=1, maximum=MAX_SEGMENT_BYTES)
    uncompressed = integer("uncompressedSize", minimum=1, maximum=MAX_DECODED_SEGMENT_BYTES)
    if uncompressed is not None and (encoding == "json" or wire is None):
        raise error("Invalid compressed result segment metadata.")
    return _Metadata(wire, uncompressed, integer("rowsCount", minimum=0))


def segment_size(
    metadata: object,
    encoding: str,
    *,
    query_id: str | None = None,
    trino_type: str | None = None,
) -> int | None:
    """Return the validated declared wire size, before fetching a remote body."""
    error = partial(ResultEncodingError, query_id=query_id, trino_type=trino_type)
    return _validate_metadata(metadata, encoding, error).wire


def decoded_segment_size(
    metadata: object,
    encoding: str,
    *,
    query_id: str | None = None,
    trino_type: str | None = None,
) -> int | None:
    """Return the validated declared decoded size, if the coordinator supplied it."""
    error = partial(ResultEncodingError, query_id=query_id, trino_type=trino_type)
    return _validate_metadata(metadata, encoding, error).decoded


def _decompress(data: bytes, encoding: str, expected: int, error: _Error) -> bytes:
    if encoding == "json+lz4":
        try:
            lz4 = import_module("lz4.block")
        except (ImportError, OSError):
            raise error("The LZ4 codec for Trino result segments is unavailable.") from None
        try:
            return cast(bytes, lz4.decompress(data, uncompressed_size=expected))
        except (lz4.LZ4BlockError, ValueError, OverflowError):
            raise error("Invalid LZ4 result segment.") from None

    try:
        zstd = import_module("zstandard")
    except (ImportError, OSError):
        raise error("The Zstandard codec for Trino result segments is unavailable.") from None
    try:
        frame = zstd.get_frame_parameters(data)
        # zstd ignores max_output_size when the frame already declares its
        # output size. Check that declaration before allowing its allocation.
        if frame.content_size not in (expected, zstd.CONTENTSIZE_UNKNOWN):
            raise error("Zstandard frame and result segment sizes do not match.")
        if frame.window_size > MAX_DECODED_SEGMENT_BYTES:
            raise error("A Zstandard result segment exceeds the frame window limit.")
        return cast(
            bytes,
            zstd.ZstdDecompressor().decompress(
                data, max_output_size=expected, allow_extra_data=False
            ),
        )
    except ResultEncodingError:
        raise
    except (zstd.ZstdError, ValueError, OverflowError):
        raise error("Invalid Zstandard result segment.") from None


def _decode_rows(
    data: bytes, encoding: str, sizes: _Metadata, maximum: int, error: _Error
) -> list[list[Any]]:
    if len(data) > MAX_SEGMENT_BYTES:
        raise error("A result segment exceeds its wire byte limit.")
    if sizes.wire is not None and len(data) != sizes.wire:
        raise error("A result segment does not match its declared wire size.")
    if sizes.uncompressed is not None:
        if sizes.uncompressed > maximum:
            raise error("A result segment exceeds its decoded byte limit.")
        data = _decompress(data, encoding, sizes.uncompressed, error)
        if len(data) != sizes.uncompressed:
            raise error("A result segment does not match its declared decoded size.")
    if len(data) > maximum:
        raise error("A result segment exceeds its decoded byte limit.")

    def pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in items:
            if key in result:
                raise error("Duplicate JSON map/object keys would lose distinct entries.")
            result[key] = value
        return result

    try:
        rows = json.loads(data.decode("utf-8"), object_pairs_hook=pairs)
    except ResultEncodingError:
        raise
    except (ValueError, RecursionError):
        raise error("Invalid UTF-8 JSON result segment.") from None
    if not isinstance(rows, list) or not all(isinstance(row, list) for row in rows):
        raise error("A result segment must contain an array of rows.")
    if sizes.rows_count is not None and len(rows) != sizes.rows_count:
        raise error("A result segment does not match its declared row count.")
    return cast(list[list[Any]], rows)


def decode_segment(
    data: bytes,
    encoding: str,
    metadata: object,
    *,
    query_id: str | None = None,
    trino_type: str | None = None,
    max_decoded_bytes: int = MAX_DECODED_SEGMENT_BYTES,
) -> list[list[Any]]:
    """Decode one downloaded payload using the same raw JSON values as the driver."""
    error = partial(ResultEncodingError, query_id=query_id, trino_type=trino_type)
    sizes = _validate_metadata(metadata, encoding, error)
    maximum = min(max_decoded_bytes, MAX_DECODED_SEGMENT_BYTES)
    return _decode_rows(data, encoding, sizes, maximum, error)


def decode_inline_segment(
    data: object,
    encoding: str,
    metadata: object,
    *,
    query_id: str | None = None,
    trino_type: str | None = None,
    max_decoded_bytes: int = MAX_DECODED_SEGMENT_BYTES,
) -> list[list[Any]]:
    """Decode an inline segment with a length check before base64 allocation."""
    error = partial(ResultEncodingError, query_id=query_id, trino_type=trino_type)
    sizes = _validate_metadata(metadata, encoding, error)
    maximum = min(max_decoded_bytes, MAX_DECODED_SEGMENT_BYTES)
    if sizes.decoded is not None and sizes.decoded > maximum:
        raise error("A result segment exceeds its decoded byte limit.")
    wire_limit = (
        MAX_SEGMENT_BYTES if sizes.uncompressed is not None else min(MAX_SEGMENT_BYTES, maximum)
    )
    if not isinstance(data, str):
        raise error("Invalid base64 result segment.")
    if len(data) > ((wire_limit + 2) // 3) * 4:
        raise error("A result segment exceeds its inline byte limit.")
    if sizes.wire is not None and len(data) != ((sizes.wire + 2) // 3) * 4:
        raise error("A result segment does not match its declared wire size.")
    try:
        decoded = base64.b64decode(data, validate=True)
    except ValueError:
        raise error("Invalid base64 result segment.") from None
    return _decode_rows(decoded, encoding, sizes, maximum, error)

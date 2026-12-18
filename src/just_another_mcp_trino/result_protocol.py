"""Reject lossy direct JSON results before the driver collapses object keys."""

from __future__ import annotations

import json
from typing import Any

from requests import Response


class ResultEncodingError(ValueError):
    """A result cannot be represented faithfully; never include a raw cell value."""

    def __init__(
        self, message: str, *, trino_type: str | None = None, query_id: str | None = None
    ) -> None:
        self.detail = message
        self.trino_type = trino_type
        self.query_id = query_id
        context = f" for {trino_type[:512]}" if trino_type else ""
        if query_id:
            context += f" (query {query_id[:128]})"
        super().__init__(f"Trino result representation error{context}: {message}")


def checked_result_payload(response: Response, *, allow_segments: bool = False) -> object:
    """Detect duplicate JSON object keys through a public response hook.

    Trino map keys use Java object-to-string field names. Distinct ARRAY, ROW,
    MAP or opaque keys can therefore collide before the application sees them.
    Returning an ordinary dict would silently lose entries. Leave response bytes
    untouched and reject that result instead; the official driver still parses
    and handles every valid response itself.
    """
    duplicate = False

    def pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
        nonlocal duplicate
        result: dict[str, Any] = {}
        for key, value in items:
            if key in result:
                duplicate = True
            result[key] = value
        return result

    try:
        payload = json.loads(response.text, object_pairs_hook=pairs)
    except (ValueError, RecursionError):
        # Preserve the driver's existing invalid/empty-response handling.
        return None
    segmented = (
        not allow_segments and isinstance(payload, dict) and isinstance(payload.get("data"), dict)
    )
    if not duplicate and not segmented:
        return payload
    query_id, trino_type = result_context(payload)
    message = (
        "Encoded/segmented result data cannot be validated losslessly; direct JSON was requested."
        if segmented
        else "Duplicate JSON map/object keys would lose distinct entries; "
        "the coordinator's key text is not reversible."
    )
    raise ResultEncodingError(message, trino_type=trino_type, query_id=query_id)


def result_context(payload: object) -> tuple[str | None, str | None]:
    query_id = None
    trino_type = None
    if isinstance(payload, dict):
        if isinstance(payload.get("id"), str):
            query_id = payload["id"]
        columns = payload.get("columns")
        if isinstance(columns, list):
            types = [
                column["type"]
                for column in columns
                if isinstance(column, dict) and isinstance(column.get("type"), str)
            ]
            trino_type = ", ".join(dict.fromkeys(types)) or None
    return query_id, trino_type


def validate_result_response(response: Response) -> Response:
    """Reject lossy direct JSON while leaving valid response bytes untouched."""
    checked_result_payload(response)
    return response

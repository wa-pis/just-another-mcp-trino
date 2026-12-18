"""Per-query execution facts captured through a public HTTP response hook.

This module does not retain SQL, request headers, or result-page URIs. It tracks
only explicit coordinator metadata, independently of DBAPI private query state.
"""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass, replace
from threading import RLock
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, ValidationError

from just_another_mcp_trino.result_protocol import ResultEncodingError

Completion = Literal["completed", "not_confirmed"]


class WarningCode(BaseModel):
    """The native Trino warning identity, without coercing JSON values."""

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    code: int
    name: str


class QueryWarning(BaseModel):
    """The native warning shape, kept compatible with coordinator JSON."""

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    warningCode: WarningCode
    message: str


@dataclass(frozen=True, slots=True)
class ExecutionMetadata:
    """An immutable snapshot; completed means a successful terminal page was seen."""

    query_id: str | None = None
    update_type: str | None = None
    update_count: int | None = None
    warnings: tuple[QueryWarning, ...] = ()
    completion: Completion = "not_confirmed"


@dataclass(slots=True)
class _TrackedQuery:
    metadata: ExecutionMetadata
    failed: bool = False


def _invalid(payload: Mapping[str, Any], query_id: str | None, field: str) -> ResultEncodingError:
    columns = payload.get("columns")
    types = []
    if isinstance(columns, list):
        types = [
            column["type"]
            for column in columns
            if isinstance(column, Mapping) and isinstance(column.get("type"), str)
        ]
    return ResultEncodingError(
        f"Invalid query result {field} metadata.",
        trino_type=", ".join(dict.fromkeys(types)) or None,
        query_id=query_id,
    )


class ExecutionMetadataTracker:
    """Track separate query IDs, including driver probe/prepared-statement queries.

    A missing field retains its previous value; an explicit null clears update
    metadata. Warnings are immutable query facts: repeated cumulative snapshots
    or deltas form a stable first-seen union. Old query IDs are evicted at the
    configured capacity, and an evicted ID can never report stale completion.
    No warning is silently dropped from a retained query.
    """

    def __init__(self, *, max_queries: int = 32) -> None:
        if isinstance(max_queries, bool) or not isinstance(max_queries, int) or max_queries < 1:
            raise ValueError("max_queries must be a positive integer.")
        self._max_queries = max_queries
        self._queries: OrderedDict[str, _TrackedQuery] = OrderedDict()
        self._lock = RLock()

    def observe(self, payload: Mapping[str, Any]) -> None:
        """Record one already-validated successful-HTTP JSON query response.

        The caller must run lossless-result guards first. Native QueryError pages
        remain unconfirmed without interpreting other fields, so a malformed
        optional field cannot replace the coordinator's actual execution error.
        """
        query_id = payload.get("id")
        if not isinstance(query_id, str) or not query_id:
            raise _invalid(payload, None, "id")

        with self._lock:
            tracked = self._queries.get(query_id)
            if tracked is None:
                tracked = _TrackedQuery(ExecutionMetadata(query_id=query_id))
            current = tracked.metadata
            if payload.get("error") is not None:
                metadata = replace(current, completion="not_confirmed")
                failed = True
            else:
                update_type = current.update_type
                if "updateType" in payload:
                    update_type = payload["updateType"]
                    if update_type is not None and not isinstance(update_type, str):
                        raise _invalid(payload, query_id, "updateType")
                update_count = current.update_count
                if "updateCount" in payload:
                    update_count = payload["updateCount"]
                    if update_count is not None and (
                        isinstance(update_count, bool) or not isinstance(update_count, int)
                    ):
                        raise _invalid(payload, query_id, "updateCount")

                warnings = list(current.warnings)
                if "warnings" in payload:
                    items = payload["warnings"]
                    if not isinstance(items, list):
                        raise _invalid(payload, query_id, "warnings")
                    try:
                        additions = [QueryWarning.model_validate(item) for item in items]
                    except ValidationError:
                        raise _invalid(payload, query_id, "warnings") from None
                    seen = {
                        (item.warningCode.code, item.warningCode.name, item.message)
                        for item in warnings
                    }
                    for item in additions:
                        identity = (item.warningCode.code, item.warningCode.name, item.message)
                        if identity not in seen:
                            warnings.append(item)
                            seen.add(identity)

                next_uri = payload.get("nextUri")
                if next_uri is not None and (not isinstance(next_uri, str) or not next_uri.strip()):
                    raise _invalid(payload, query_id, "nextUri")
                failed = tracked.failed
                completion: Completion = (
                    "completed" if next_uri is None and not failed else "not_confirmed"
                )
                metadata = ExecutionMetadata(
                    query_id=query_id,
                    update_type=update_type,
                    update_count=update_count,
                    warnings=tuple(warnings),
                    completion=completion,
                )

            self._queries[query_id] = _TrackedQuery(metadata, failed)
            self._queries.move_to_end(query_id)
            while len(self._queries) > self._max_queries:
                self._queries.popitem(last=False)

    def snapshot(self, query_id: str | None) -> ExecutionMetadata:
        """Return detached immutable facts or a fresh unconfirmed default."""
        with self._lock:
            tracked = self._queries.get(query_id) if query_id is not None else None
            return (
                deepcopy(tracked.metadata)
                if tracked is not None
                else ExecutionMetadata(query_id=query_id)
            )

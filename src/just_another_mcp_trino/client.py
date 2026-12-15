"""Trino execution with bounded JSON results and isolated connections."""

from __future__ import annotations

import base64
import math
import time
from collections.abc import Mapping
from contextlib import suppress
from datetime import date, datetime, timedelta
from datetime import time as datetime_time
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

import trino.dbapi
from pydantic import BaseModel, TypeAdapter
from requests import exceptions as request_errors
from trino.exceptions import HttpError, TrinoAuthError, TrinoConnectionError, TrinoQueryError

from just_another_mcp_trino.config import Settings

_STAT_KEYS = frozenset(
    {
        "state",
        "queued",
        "scheduled",
        "nodes",
        "totalSplits",
        "queuedSplits",
        "runningSplits",
        "completedSplits",
        "cpuTimeMillis",
        "wallTimeMillis",
        "queuedTimeMillis",
        "elapsedTimeMillis",
        "processedRows",
        "processedBytes",
        "physicalInputBytes",
        "physicalInputPositions",
        "peakMemoryBytes",
        "spilledBytes",
    }
)
_ROW_ADAPTER = TypeAdapter(list[Any])


class ExecutionError(Exception):
    """An execution error whose message is safe to show to an MCP client."""


class Column(BaseModel):
    """Column metadata kept separate from row values to preserve duplicate names."""

    name: str
    type: str


class QueryResult(BaseModel):
    """The complete structured tool result, including truncation and query metadata."""

    columns: list[Column]
    rows: list[list[Any]]
    row_count: int
    truncated: bool
    truncation_reason: Literal["row_limit", "byte_limit"] | None
    query_id: str | None
    stats: dict[str, Any]
    duration_ms: float


def _json_value(value: Any) -> Any:
    """Represent Trino values as JSON without losing decimal or map-key precision."""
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
            return {key: _json_value(item) for key, item in value.items()}
        return {"entries": [[_json_value(key), _json_value(item)] for key, item in value.items()]}
    if isinstance(value, (list, tuple)):
        return [_json_value(item) for item in value]
    raise TypeError("Unsupported Trino result value")


def _result_size(result: QueryResult) -> int:
    """Count the actual compact UTF-8 structured result, excluding MCP framing."""
    return len(result.model_dump_json().encode("utf-8"))


class TrinoClient:
    """Open a fresh DBAPI connection for each query; SQL policy lives in the server."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def execute(
        self,
        sql: str,
        max_rows: int | None = None,
        parameters: list[Any] | None = None,
    ) -> QueryResult:
        """Fetch only as much as fits, then cancel and release all DBAPI resources."""
        limit = self.settings.max_rows if max_rows is None else max_rows
        if (
            isinstance(limit, bool)
            or not isinstance(limit, int)
            or not (1 <= limit <= self.settings.max_rows)
        ):
            raise ExecutionError(f"max_rows must be an integer from 1 to {self.settings.max_rows}.")

        connection: Any = None
        cursor: Any = None
        started = time.monotonic()
        try:
            connection = trino.dbapi.connect(  # type: ignore[no-untyped-call]
                **self.settings.connection_kwargs()
            )
            cursor = connection.cursor()
            if parameters is None:
                cursor.execute(sql)
            else:
                cursor.execute(sql, parameters)

            columns = [
                Column(name=str(description[0]), type=str(description[1]))
                for description in (cursor.description or [])
            ]
            rows: list[list[Any]] = []
            row_sizes: list[int] = []
            rows_size = 0
            reason: Literal["row_limit", "byte_limit"] | None = None

            # Validate column and query metadata before fetching potentially large data.
            empty_result = self._result(cursor, columns, rows, reason, started)
            self._require_metadata_fits(empty_result)
            initial_metadata_size = _result_size(empty_result)

            while True:
                raw_row = cursor.fetchone()
                if raw_row is None:
                    break
                if len(rows) == limit:
                    reason = "row_limit"
                    break
                row = [_json_value(value) for value in raw_row]
                row_size = len(_ROW_ADAPTER.dump_json(row))
                candidate_size = (
                    initial_metadata_size
                    + rows_size
                    + row_size
                    + len(rows)
                    + len(str(len(rows) + 1))
                    - 1
                )
                if candidate_size > self.settings.max_result_bytes:
                    reason = "byte_limit"
                    break
                rows.append(row)
                row_sizes.append(row_size)
                rows_size += row_size

            result = self._result(cursor, columns, rows, reason, started)
            # Stats and duration can grow while fetching. Recheck the entire final object.
            while (
                _result_size(result.model_copy(update={"rows": []}))
                + rows_size
                + max(0, len(rows) - 1)
                > self.settings.max_result_bytes
                and rows
            ):
                rows.pop()
                rows_size -= row_sizes.pop()
                result.rows = rows
                result.row_count = len(rows)
                result.truncated = True
                result.truncation_reason = "byte_limit"
            self._require_metadata_fits(result)
            return result
        except ExecutionError:
            raise
        except TrinoQueryError as error:
            message = (
                f"Trino {error.error_name or 'QUERY_ERROR'}"
                f" (query {error.query_id or 'unknown'}): {error.message}"
            )
            raise ExecutionError(self._safe_message(message)) from None
        except TrinoAuthError:
            raise ExecutionError(
                "Trino authentication failed. Check your username and password."
            ) from None
        except request_errors.SSLError:
            raise ExecutionError(
                "TLS connection failed. Check the coordinator certificate and TRINO_CA_BUNDLE."
            ) from None
        except request_errors.Timeout:
            raise ExecutionError(
                "Trino HTTP request timed out. Check connectivity or the request timeout setting."
            ) from None
        except (TrinoConnectionError, request_errors.ConnectionError):
            raise ExecutionError(
                "Cannot connect to Trino. Check the coordinator host, port, and network access."
            ) from None
        except (HttpError, request_errors.RequestException):
            raise ExecutionError(
                "Trino HTTP request failed. Check the coordinator address and authentication."
            ) from None
        except Exception:
            raise ExecutionError(
                "Trino execution failed while processing the query result."
            ) from None
        finally:
            if cursor is not None:
                # The official DBAPI cursor's close() already cancels its query.
                with suppress(Exception):
                    cursor.close()
            if connection is not None:
                with suppress(Exception):
                    connection.close()

    def _result(
        self,
        cursor: Any,
        columns: list[Column],
        rows: list[list[Any]],
        reason: Literal["row_limit", "byte_limit"] | None,
        started: float,
    ) -> QueryResult:
        stats = {
            key: _json_value(value)
            for key, value in (cursor.stats or {}).items()
            if key in _STAT_KEYS and isinstance(value, (str, bool, int, float))
        }
        return QueryResult(
            columns=columns,
            rows=rows,
            row_count=len(rows),
            truncated=reason is not None,
            truncation_reason=reason,
            query_id=cursor.query_id,
            stats=stats,
            duration_ms=round((time.monotonic() - started) * 1000, 3),
        )

    def _require_metadata_fits(self, result: QueryResult) -> None:
        if _result_size(result) > self.settings.max_result_bytes:
            raise ExecutionError(
                "Query metadata exceeds TRINO_MAX_RESULT_BYTES. "
                "Select fewer columns or increase the result limit."
            )

    def _safe_message(self, message: str) -> str:
        if self.settings.password is not None:
            message = message.replace(self.settings.password.get_secret_value(), "[redacted]")
        return message[:2000]

"""Trino execution with bounded JSON results and isolated connections."""

from __future__ import annotations

import time
from contextlib import suppress
from dataclasses import dataclass
from threading import Event
from typing import Any, Literal, cast

import trino.dbapi
from pydantic import BaseModel, TypeAdapter
from requests import exceptions as request_errors
from trino.exceptions import (
    HttpError,
    OperationalError,
    TrinoAuthError,
    TrinoConnectionError,
    TrinoQueryError,
)

from just_another_mcp_trino.cancellation import StatementCancellation
from just_another_mcp_trino.config import Settings
from just_another_mcp_trino.deadline import (
    QueryDeadlineExceeded,
    RequestDeadline,
    RequestDeadlineExceeded,
    StatementDeadline,
)
from just_another_mcp_trino.execution_metadata import (
    ExecutionMetadata,
    ExecutionMetadataTracker,
    QueryWarning,
)
from just_another_mcp_trino.negotiate import (
    NegotiateAuth,
    NegotiateCredentialsError,
    NegotiateDependencyError,
)
from just_another_mcp_trino.oauth2 import OAuth2Flow, OAuthInteractionRequired
from just_another_mcp_trino.policy import transaction_command
from just_another_mcp_trino.protocol import ResultSession, StatementStopped
from just_another_mcp_trino.result_protocol import ResultEncodingError
from just_another_mcp_trino.values import json_value, result_converter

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

    def __init__(
        self,
        message: str,
        *,
        query_id: str | None = None,
        error_name: str | None = None,
        error_code: int | None = None,
        outcome: str | None = None,
    ) -> None:
        super().__init__(message)
        self.query_id = query_id
        self.error_name = error_name
        self.error_code = error_code
        self.outcome = outcome


class SessionConnectionError(ExecutionError):
    """The managed lease must be retired on return to its owner."""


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


class StatementResult(QueryResult):
    """Add statement metadata without changing the existing read-tool schema."""

    update_type: str | None
    update_count: int | None
    warnings: list[QueryWarning]
    completion: Literal["completed", "not_confirmed"]


def _result_size(result: QueryResult) -> int:
    """Count the actual compact UTF-8 structured result, excluding MCP framing."""
    return len(result.model_dump_json().encode("utf-8"))


@dataclass(frozen=True, slots=True, repr=False)
class ConnectedTrino:
    """An official DBAPI connection and its scoped HTTP observation hook."""

    connection: Any
    http_session: ResultSession
    token_auth: OAuth2Flow | NegotiateAuth | None = None

    def redact_auth(self, value: str | None) -> str | None:
        return self.token_auth.redact(value) if value is not None and self.token_auth else value

    def close(self, *, deadline: RequestDeadline | None = None) -> None:
        # A manual SQL transaction is managed by ResultSession, not the
        # driver's Connection.transaction. Never use DBAPI's committing context manager.
        cleanup_error = self._rollback(deadline=deadline)
        try:
            self.connection.close()
        except Exception:
            # Release the public HTTP resource even when DBAPI close fails.
            with suppress(Exception):
                self.http_session.close()
            if cleanup_error is not None:
                raise cleanup_error from None
            raise
        finally:
            if self.token_auth is not None:
                self.token_auth.close()
        if cleanup_error is not None:
            raise cleanup_error

    def _rollback(self, *, deadline: RequestDeadline | None) -> ExecutionError | None:
        http = self.http_session
        prior_uncertain = http.transaction_uncertain
        query_id = None
        native_error: TrinoQueryError | None = None
        if http.transaction_id is not None:
            cursor = None
            with http.cleanup_budget(expires_at=deadline.expires_at if deadline else None):
                try:
                    cursor = self.connection.cursor()
                    cursor.execute("ROLLBACK")
                    while cursor.fetchone() is not None:
                        pass
                    if http.transaction_id is None and not prior_uncertain:
                        return None
                    query_id = cursor.query_id
                except Exception as error:
                    query_id = getattr(error, "query_id", None) or getattr(cursor, "query_id", None)
                    if isinstance(error, TrinoQueryError):
                        native_error = error
                finally:
                    if cursor is not None:
                        with suppress(Exception):
                            cursor.close()
        elif not prior_uncertain:
            return None
        return ExecutionError(
            "The session was invalidated, but transaction cleanup could not confirm the "
            "outcome. Automatic retry is unsafe.",
            query_id=self.redact_auth(query_id) if isinstance(query_id, str) else None,
            error_name=self.redact_auth(native_error.error_name) if native_error else None,
            error_code=native_error.error_code if native_error is not None else None,
            outcome="outcome_unknown",
        )


class TrinoClient:
    """Use official DBAPI connections; callers apply MCP or StatementExecutor policy."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def connect(
        self,
        *,
        catalog: str | None = None,
        schema: str | None = None,
        timezone: str | None = None,
        session_properties: dict[str, str] | None = None,
    ) -> ConnectedTrino:
        """Create a managed connection with validated per-session overrides."""
        try:
            kwargs = self.settings.connection_kwargs(session_properties=session_properties)
        except ValueError as error:
            raise ExecutionError(str(error)) from None
        for key, value in (("catalog", catalog), ("schema", schema), ("timezone", timezone)):
            if value is not None:
                kwargs[key] = value
        try:
            return self._connect(
                kwargs, detailed=True, managed_state=self.settings.access_mode == "full"
            )
        except ExecutionError:
            raise
        except Exception:
            raise ExecutionError(
                "Cannot open a Trino session. Check the connection settings."
            ) from None

    def _connect(
        self, kwargs: dict[str, Any], *, detailed: bool, managed_state: bool = False
    ) -> ConnectedTrino:
        if kwargs["schema"] is not None and kwargs["catalog"] is None:
            raise ExecutionError("An initial schema requires a catalog argument or TRINO_CATALOG.")
        auth = kwargs["auth"]
        if isinstance(auth, NegotiateAuth):
            try:
                auth.preflight()
            except NegotiateDependencyError as error:
                raise ExecutionError(str(error), error_name="TRINO_AUTH_DEPENDENCY_ERROR") from None
            except NegotiateCredentialsError as error:
                raise ExecutionError(str(error), error_name="TRINO_AUTHENTICATION_ERROR") from None
        http_session = ResultSession(
            f"{kwargs['http_scheme']}://{kwargs['host']}:{kwargs['port']}",
            variant_binary=True,
            capture_metadata=detailed,
            managed_state=managed_state,
            encoding=kwargs.get("encoding"),
            storage_origins=self.settings.spooling_allowed_origins
            if kwargs.get("encoding")
            else None,
        )
        # The driver does not apply connect(verify=...) to a supplied Session.
        http_session.verify = kwargs["verify"]
        try:
            connection = trino.dbapi.connect(  # type: ignore[no-untyped-call]
                **kwargs, http_session=http_session
            )
        except BaseException:
            with suppress(Exception):
                http_session.close()
            raise
        token_auth = auth if isinstance(auth, (OAuth2Flow, NegotiateAuth)) else None
        return ConnectedTrino(connection, http_session, token_auth)

    def execute(
        self,
        sql: str,
        max_rows: int | None = None,
        parameters: list[Any] | None = None,
        *,
        stop: StatementCancellation | None = None,
        deadline: StatementDeadline | None = None,
    ) -> QueryResult:
        """Fetch the legacy read-tool result with its established JSON contract."""
        return self._execute(
            sql, max_rows, parameters, detailed=False, stop=stop, deadline=deadline
        )

    def execute_statement(
        self,
        sql: str,
        max_rows: int | None = None,
        parameters: list[Any] | None = None,
        *,
        connection: ConnectedTrino | None = None,
        stop: Event | StatementCancellation | None = None,
        deadline: StatementDeadline | None = None,
    ) -> StatementResult:
        """Return native statement metadata after a proven terminal response.

        This is a raw internal adapter. User SQL must pass StatementExecutor
        policy or the existing MCP read guard before reaching this method.
        A bounded result without terminal proof raises outcome_unknown rather
        than reporting potential effects as successful.
        """
        limit = min(100, self.settings.max_rows) if max_rows is None else max_rows
        return cast(
            StatementResult,
            self._execute(
                sql,
                limit,
                parameters,
                detailed=True,
                connection=connection,
                stop=stop,
                deadline=deadline or StatementDeadline.after(self.settings.query_timeout_seconds),
            ),
        )

    def _execute(
        self,
        sql: str,
        max_rows: int | None,
        parameters: list[Any] | None,
        *,
        detailed: bool,
        connection: ConnectedTrino | None = None,
        stop: Event | StatementCancellation | None = None,
        deadline: StatementDeadline | None = None,
    ) -> QueryResult:
        """Fetch only as much as fits and release this call's DBAPI resources."""
        limit = self.settings.max_rows if max_rows is None else max_rows
        if (
            isinstance(limit, bool)
            or not isinstance(limit, int)
            or not (1 <= limit <= self.settings.max_rows)
        ):
            raise ExecutionError(f"max_rows must be an integer from 1 to {self.settings.max_rows}.")

        temporary: ConnectedTrino | None = None
        cursor: Any = None
        managed_http = (
            connection.http_session
            if connection is not None and detailed and self.settings.access_mode == "full"
            else None
        )
        control = transaction_command(sql) if managed_http is not None else None
        if control is not None and parameters:
            raise ExecutionError("Transaction control SQL does not accept separate parameters.")
        if managed_http is not None and managed_http.transaction_uncertain:
            raise ExecutionError(
                "The transaction outcome is unknown. Close this session before opening another.",
                outcome="outcome_unknown",
            )
        previous_transaction = managed_http.transaction_id if managed_http is not None else None
        transaction_involved = control is not None or previous_transaction is not None

        def safe_id(value: str | None) -> str | None:
            return connection.redact_auth(value) if connection is not None else value

        def unknown_transaction(query_id: str | None = None) -> ExecutionError:
            assert managed_http is not None
            managed_http.mark_transaction_uncertain()
            return SessionConnectionError(
                "Trino transaction outcome_unknown: the coordinator did not confirm the "
                "transaction state. Automatic retry is unsafe.",
                query_id=safe_id(query_id or getattr(cursor, "query_id", None)),
                outcome="outcome_unknown",
            )

        def transport_failure(message: str, *, error_name: str | None = None) -> ExecutionError:
            if transaction_involved:
                return unknown_transaction()
            if temporary is None and connection is not None:
                return SessionConnectionError(
                    message,
                    error_name=error_name,
                    query_id=safe_id(getattr(cursor, "query_id", None)),
                )
            return ExecutionError(message, error_name=error_name)

        def tls_failure() -> ExecutionError:
            message = (
                "TLS connection failed. Check the coordinator certificate and TRINO_CA_BUNDLE."
            )
            if self.settings.effective_auth_mode == "certificate":
                message += " Check the configured client certificate and key."
            return transport_failure(message, error_name="TRINO_TLS_ERROR")

        active_http = connection.http_session if connection is not None else None
        if active_http is not None:
            active_http.statement_request_sent = False
            active_http.statement_query_id = None
            active_http.statement_timeout = None

        def check_deadline() -> None:
            if active_http is not None and active_http.statement_timeout is not None:
                raise active_http.statement_timeout("A request for this statement timed out.")
            if deadline is not None:
                deadline.check()

        def timeout_failure(*, query: bool) -> ExecutionError:
            raw_id = getattr(cursor, "query_id", None)
            metadata = None
            pending = False
            if active_http is not None:
                raw_id = raw_id or active_http.statement_query_id
                metadata = active_http.execution_metadata
                pending = active_http.statement_request_sent and (
                    metadata is None or metadata.snapshot(raw_id).completion != "completed"
                )
            query_id = safe_id(raw_id)
            ambiguous = pending and detailed and self.settings.access_mode == "full"
            message = "Trino query deadline exceeded." if query else "Trino HTTP request timed out."
            if ambiguous:
                message += " The statement may have run; its outcome was not confirmed."
            if pending and transaction_involved and managed_http is not None:
                managed_http.mark_transaction_uncertain()
            error_class = (
                SessionConnectionError if pending and temporary is None else ExecutionError
            )
            return error_class(
                message,
                query_id=query_id,
                error_name="TRINO_QUERY_TIMEOUT" if query else "TRINO_REQUEST_TIMEOUT",
                outcome="outcome_unknown" if ambiguous else None,
            )

        started = time.monotonic()
        try:
            check_deadline()
            if stop is not None and stop.is_set():
                raise StatementStopped()
            if connection is None:
                connection = temporary = self._connect(
                    self.settings.connection_kwargs(), detailed=detailed
                )
            elif detailed:
                # The manager exclusively leases this connection for the call.
                # Keep protocol metadata for this statement and its internal driver probes.
                connection.http_session.execution_metadata = ExecutionMetadataTracker()
            active_http = connection.http_session
            active_http.statement_stop = stop
            active_http.statement_deadline = deadline
            check_deadline()
            cursor = connection.connection.cursor()
            if parameters is None:
                cursor.execute(sql)
            else:
                cursor.execute(sql, parameters)

            check_deadline()
            columns = [
                Column(name=str(description[0]), type=str(description[1]))
                for description in (cursor.description or [])
            ]
            converters = [result_converter(column.type) for column in columns]
            rows: list[list[Any]] = []
            row_sizes: list[int] = []
            rows_size = 0
            reason: Literal["row_limit", "byte_limit"] | None = None

            # Validate column and query metadata before fetching potentially large data.
            empty_result = self._result(
                cursor, columns, rows, reason, started, connection, detailed
            )
            self._require_metadata_fits(empty_result)
            initial_metadata_size = _result_size(empty_result)

            while True:
                check_deadline()
                if stop is not None and stop.is_set():
                    raise StatementStopped()
                raw_row = cursor.fetchone()
                if raw_row is None:
                    break
                if len(rows) == limit:
                    reason = "row_limit"
                    break
                row = [convert(value) for convert, value in zip(converters, raw_row, strict=True)]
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

            result = self._result(cursor, columns, rows, reason, started, connection, detailed)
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
            check_deadline()
            if isinstance(result, StatementResult) and result.completion != "completed":
                if control is not None:
                    raise unknown_transaction(result.query_id)
                raise ExecutionError(
                    self._safe_message(
                        f"Trino outcome_unknown (query {result.query_id or 'unknown'}): "
                        "a terminal response was not received. Cancellation or result limits "
                        "do not confirm rollback; automatic retry is unsafe."
                    ),
                    query_id=result.query_id,
                    outcome="outcome_unknown",
                )
            if managed_http is not None and control is not None:
                active = managed_http.transaction_id
                confirmed = (
                    active is not None and active != previous_transaction
                    if control == "transaction_start"
                    else previous_transaction is not None and active is None
                )
                if not confirmed:
                    raise unknown_transaction(result.query_id)
            return result
        except ExecutionError:
            raise
        except (QueryDeadlineExceeded, RequestDeadlineExceeded) as error:
            raise timeout_failure(query=isinstance(error, QueryDeadlineExceeded)) from None
        except ResultEncodingError as error:
            if control is not None:
                raise unknown_transaction(error.query_id) from None
            query_id = getattr(cursor, "query_id", None)
            if not error.query_id and isinstance(query_id, str):
                error = ResultEncodingError(
                    error.detail, trino_type=error.trino_type, query_id=query_id
                )
            raise ExecutionError(
                self._safe_message(str(error), connection),
                query_id=safe_id(error.query_id),
                error_name="RESULT_ENCODING_ERROR",
            ) from None
        except TrinoQueryError as error:
            message = (
                f"Trino {error.error_name or 'QUERY_ERROR'}"
                f" (query {error.query_id or 'unknown'}): {error.message}"
            )
            if previous_transaction is not None:
                message = message.replace(previous_transaction, "<transaction>")
            raise ExecutionError(
                self._safe_message(message, connection),
                query_id=safe_id(error.query_id),
                error_name=safe_id(error.error_name),
                error_code=error.error_code,
            ) from None
        except OAuthInteractionRequired as error:
            raise transport_failure(str(error), error_name="TRINO_OAUTH2_LOGIN_REQUIRED") from None
        except NegotiateCredentialsError as error:
            raise transport_failure(str(error), error_name="TRINO_AUTHENTICATION_ERROR") from None
        except TrinoAuthError:
            raise transport_failure(
                f"Trino authentication failed using {self.settings.effective_auth_mode}. "
                "Check the selected authentication settings.",
                error_name="TRINO_AUTHENTICATION_ERROR",
            ) from None
        except StatementStopped:
            if transaction_involved:
                raise unknown_transaction() from None
            if connection is not None and temporary is None:
                raise SessionConnectionError(
                    "The managed statement stopped with its session."
                ) from None
            raise ExecutionError("The Trino statement was interrupted.") from None
        except request_errors.SSLError:
            raise tls_failure() from None
        except request_errors.Timeout:
            raise transport_failure(
                "Trino HTTP request timed out. Check connectivity or the request timeout setting."
            ) from None
        except (TrinoConnectionError, request_errors.ConnectionError) as error:
            # Trino's DBAPI wraps requests errors after statement POST and GET.
            if isinstance(error.__cause__ or error.__context__, request_errors.SSLError):
                raise tls_failure() from None
            raise transport_failure(
                "Cannot connect to Trino. Check the coordinator host, port, and network access."
            ) from None
        except (HttpError, request_errors.RequestException):
            raise transport_failure(
                "Trino HTTP request failed. Check the coordinator address and authentication."
            ) from None
        except OperationalError:
            # DBAPI converts a later HTTP error in fetchone into OperationalError.
            raise transport_failure(
                "Trino execution failed while processing the query result."
            ) from None
        except Exception as error:
            if control is not None and isinstance(error, (ValueError, KeyError, TypeError)):
                raise unknown_transaction() from None
            raise ExecutionError(
                "Trino execution failed while processing the query result."
            ) from None
        finally:
            if cursor is not None:
                # The official DBAPI cursor's close() already cancels its query.
                with suppress(Exception):
                    if active_http is not None:
                        with active_http.cleanup_budget():
                            cursor.close()
                    else:
                        cursor.close()
            if active_http is not None:
                if managed_http is not None and managed_http.transaction_id is not None:
                    active_http.await_independent_cancellation()
                active_http.statement_stop = None
                active_http.statement_deadline = None
                active_http.statement_query_id = None
                active_http.statement_timeout = None
            if temporary is not None:
                with suppress(Exception):
                    temporary.close()

    def _result(
        self,
        cursor: Any,
        columns: list[Column],
        rows: list[list[Any]],
        reason: Literal["row_limit", "byte_limit"] | None,
        started: float,
        connection: ConnectedTrino,
        detailed: bool,
    ) -> QueryResult:
        def redact(value: str) -> str:
            return self._redact_diagnostic(value, connection)

        stats = {
            key: json_value(connection.redact_auth(value) if isinstance(value, str) else value)
            for key, value in (cursor.stats or {}).items()
            if key in _STAT_KEYS and isinstance(value, (str, bool, int, float))
        }
        result = QueryResult(
            columns=columns,
            rows=rows,
            row_count=len(rows),
            truncated=reason is not None,
            truncation_reason=reason,
            query_id=connection.redact_auth(cursor.query_id),
            stats=stats,
            duration_ms=round((time.monotonic() - started) * 1000, 3),
        )
        if not detailed:
            return result
        tracker = connection.http_session.execution_metadata
        metadata = (
            tracker.snapshot(cursor.query_id)
            if tracker is not None
            else ExecutionMetadata(query_id=cursor.query_id)
        )
        warnings = []
        for warning in metadata.warnings:
            value = warning.model_dump()
            value["message"] = redact(value["message"])
            value["warningCode"]["name"] = redact(value["warningCode"]["name"])
            warnings.append(QueryWarning.model_validate(value))
        return StatementResult(
            **result.model_dump(),
            update_type=(
                redact(metadata.update_type) if metadata.update_type is not None else None
            ),
            update_count=metadata.update_count,
            warnings=warnings,
            completion=metadata.completion,
        )

    def _require_metadata_fits(self, result: QueryResult) -> None:
        if _result_size(result) > self.settings.max_result_bytes:
            raise ExecutionError(
                "Query metadata exceeds TRINO_MAX_RESULT_BYTES. "
                "Select fewer columns or increase the result limit."
            )

    def _redact_diagnostic(self, message: str, connection: ConnectedTrino | None) -> str:
        if connection is not None and connection.token_auth is not None:
            message = connection.token_auth.redact(message)
        return self.settings.redact(message)

    def _safe_message(self, message: str, connection: ConnectedTrino | None = None) -> str:
        return self._redact_diagnostic(message, connection)[:2000]

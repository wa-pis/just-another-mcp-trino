"""Mode-aware statement execution for the additive native SQL API."""

from __future__ import annotations

from threading import Event
from typing import Any

from just_another_mcp_trino.cancellation import StatementCancellation
from just_another_mcp_trino.client import StatementResult, TrinoClient
from just_another_mcp_trino.config import Settings
from just_another_mcp_trino.deadline import StatementDeadline
from just_another_mcp_trino.policy import validate_statement_sql
from just_another_mcp_trino.sessions import SessionError, SessionManager


class StatementExecutor:
    """Apply startup policy before the driver sees user SQL or parameters.

    Calls may lease a connection from their MCP peer's managed sessions.
    Legacy read tools keep their existing guard and QueryResult schema.
    """

    def __init__(
        self,
        settings: Settings,
        client: TrinoClient | None = None,
        sessions: SessionManager | None = None,
    ) -> None:
        self._settings = settings
        self._access_mode = settings.access_mode
        self._client = client if client is not None else TrinoClient(settings)
        self._sessions = sessions

    def execute(
        self,
        sql: str,
        parameters: list[Any] | None = None,
        session_id: str | None = None,
        max_rows: int | None = None,
        *,
        owner: object | None = None,
        stop: Event | StatementCancellation | None = None,
        deadline: StatementDeadline | None = None,
    ) -> StatementResult:
        if not isinstance(sql, str) or not sql:
            raise ValueError("SQL must contain one statement.")
        if len(sql) > self._settings.max_sql_length:
            raise ValueError(f"SQL exceeds the {self._settings.max_sql_length:,}-character limit.")
        if parameters is not None and not isinstance(parameters, list):
            raise ValueError("parameters must be a list of driver-bound values or null.")
        if deadline is not None:
            deadline.check()
        if session_id is None:
            validated = validate_statement_sql(sql, self._access_mode)
            return self._client.execute_statement(
                validated, max_rows=max_rows, parameters=parameters, stop=stop, deadline=deadline
            )
        if self._sessions is None or owner is None:
            raise SessionError("Unknown or unavailable session_id.")
        with self._sessions.connection(owner, session_id, stop=stop) as connection:
            validated = validate_statement_sql(sql, self._access_mode, managed=True)
            return self._client.execute_statement(
                validated,
                max_rows=max_rows,
                parameters=parameters,
                connection=connection,
                stop=stop,
                deadline=deadline,
            )

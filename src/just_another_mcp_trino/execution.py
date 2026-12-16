"""Mode-aware statement execution for the additive native SQL API."""

from __future__ import annotations

from typing import Any

from just_another_mcp_trino.client import StatementResult, TrinoClient
from just_another_mcp_trino.config import Settings
from just_another_mcp_trino.policy import validate_statement_sql


class StatementExecutor:
    """Apply startup policy before the driver sees user SQL or parameters.

    Each call is stateless. Managed session handles are deliberately rejected
    until the session manager is available, rather than silently losing state.
    Legacy read tools keep their existing guard and QueryResult schema.
    """

    def __init__(self, settings: Settings, client: TrinoClient | None = None) -> None:
        self._settings = settings
        self._access_mode = settings.access_mode
        self._client = client if client is not None else TrinoClient(settings)

    def execute(
        self,
        sql: str,
        parameters: list[Any] | None = None,
        session_id: str | None = None,
        max_rows: int | None = None,
    ) -> StatementResult:
        if not isinstance(sql, str) or not sql:
            raise ValueError("SQL must contain one statement.")
        if len(sql) > self._settings.max_sql_length:
            raise ValueError(f"SQL exceeds the {self._settings.max_sql_length:,}-character limit.")
        if session_id is not None:
            raise ValueError(
                "Unknown or unavailable session_id; managed sessions are not available yet."
            )
        if parameters is not None and not isinstance(parameters, list):
            raise ValueError("parameters must be a list of driver-bound values or null.")
        validated = validate_statement_sql(sql, self._access_mode)
        return self._client.execute_statement(validated, max_rows=max_rows, parameters=parameters)

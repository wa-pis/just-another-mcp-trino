"""Conservative SQL guardrails for an MCP server with read-only tools.

This is deliberately not a substitute for Trino access control. A SELECT can
invoke a custom function with side effects; use credentials restricted by Trino.
"""

from __future__ import annotations

import unicodedata

import sqlglot
from sqlglot import TokenType, exp
from sqlglot.errors import SqlglotError

MAX_SQL_LENGTH = 100_000

_READ_ROOTS = (exp.Select, exp.Union, exp.Intersect, exp.Except, exp.Values)
_FORBIDDEN_NODES = (
    exp.DML,
    exp.DDL,
    exp.Into,
    exp.Lock,
    exp.Command,
    exp.Execute,
    exp.Set,
    exp.Use,
    exp.Transaction,
    exp.Commit,
    exp.Rollback,
    exp.Grant,
    exp.Revoke,
    exp.Analyze,
    exp.LoadData,
    exp.Attach,
    exp.Detach,
    exp.Drop,
    exp.Alter,
    exp.TruncateTable,
    exp.FunctionSpecification,
)
_PASSTHROUGH_FUNCTIONS = frozenset({"query", "raw_query", "execute", "execute_query"})


def _is_read_root(expression: exp.Expr) -> bool:
    while isinstance(expression, (exp.Subquery, exp.Paren)):
        expression = expression.this
    return isinstance(expression, _READ_ROOTS)


def validate_read_query(sql: str) -> str:
    """Validate one Trino read query while retaining literal precision and spelling.

    SELECT (including CTEs and set operations) and VALUES are supported. Other
    statements, row locks, SELECT INTO, and known connector passthrough functions
    are rejected before a connection is opened. Only surrounding comments and
    trailing delimiters are removed; the validated query itself is not regenerated.
    """
    if not isinstance(sql, str) or not sql.strip():
        raise ValueError("SQL must contain one read query.")
    if len(sql) > MAX_SQL_LENGTH:
        raise ValueError(f"SQL exceeds the {MAX_SQL_LENGTH:,}-character limit.")

    try:
        # SQLGlot can log unsupported syntax before returning a Command node.
        # Zero context prevents that warning from exposing SQL or literal values.
        statements = [
            statement
            for statement in sqlglot.parse(
                sql,
                read="trino",
                error_level=sqlglot.ErrorLevel.RAISE,
                error_message_context=0,
            )
            if statement is not None and not isinstance(statement, exp.Semicolon)
        ]
        if len(statements) != 1:
            raise ValueError("SQL must contain exactly one read query.")
        statement = statements[0]
        if not _is_read_root(statement):
            raise ValueError("Only SELECT, WITH SELECT, and VALUES queries are allowed.")

        for node in statement.walk():
            if isinstance(node, _FORBIDDEN_NODES):
                raise ValueError("SQL contains an operation that is not read-only.")
            if isinstance(node, exp.CTE) and not _is_read_root(node.this):
                raise ValueError("Every CTE must contain a read query.")
            if isinstance(node, exp.Anonymous) and node.name.casefold() in _PASSTHROUGH_FUNCTIONS:
                raise ValueError("Connector query/execute passthrough functions are not allowed.")

        # SQLGlot's generator can change Trino literal semantics: DECIMAL '1.23'
        # becomes CAST('1.23' AS DECIMAL), whose default scale is zero. Retain the
        # original validated text. Token offsets safely exclude delimiters and
        # surrounding comments without interpreting quotes or semicolons ourselves.
        tokens = sqlglot.Dialect.get_or_raise("trino").tokenize(sql)
        while tokens and tokens[-1].token_type == TokenType.SEMICOLON:
            tokens.pop()
        return sql[tokens[0].start : tokens[-1].end + 1]
    except (SqlglotError, RecursionError):
        raise ValueError("SQL is not a supported Trino read query.") from None


def quote_identifier(name: str) -> str:
    """Quote one identifier, including embedded quotes and literal dots."""
    if not isinstance(name, str) or not name:
        raise ValueError("SQL identifiers must be nonempty strings.")
    if any(unicodedata.category(character) == "Cc" for character in name):
        raise ValueError("SQL identifiers must not contain control characters.")
    return '"' + name.replace('"', '""') + '"'

"""Direct-driver probes for an owned, loopback-only Trino 484 fixture.

This is fixture tooling, not the MCP implementation. ``connection_factory`` must
configure finite request and query deadlines. No connection context manager is
used: the driver's context manager commits automatically on normal exit.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from trino.dbapi import Connection
from trino.exceptions import TrinoQueryError

_LOOPBACK = {"localhost", "127.0.0.1", "::1"}
_NAMESPACE = re.compile(r"mcp_compat_[0-9a-f]{12,32}\Z")
_LIMITATIONS = {"NOT_SUPPORTED", "AUTOCOMMIT_WRITE_CONFLICT"}
_BASE_ROWS = [[1, "one"], [2, "two"]]


class _CheckFailed(Exception):
    """An assertion label selected by the probe, never server error text."""


def _check(condition: bool, label: str) -> None:
    if not condition:
        raise _CheckFailed(label)


def _error(error: Exception) -> dict[str, Any]:
    result: dict[str, Any] = {"class": type(error).__name__}
    if isinstance(error, TrinoQueryError):
        result.update(
            error_name=error.error_name,
            error_code=error.error_code,
            error_type=error.error_type,
            query_id=error.query_id,
        )
    elif isinstance(error, _CheckFailed):
        result["assertion"] = error.args[0]
    return result


class _Probe:
    def __init__(self, factory: Callable[[], Connection], namespace: str) -> None:
        self.factory = factory
        self.namespace = namespace
        self.connections: list[Connection] = []
        self.rollback_attempted: set[int] = set()
        self.cases: list[dict[str, Any]] = []
        self.cleanup: list[dict[str, Any]] = []
        self.tables: set[str] = set()
        self.owns_namespace = False

    def connect(self) -> Connection:
        connection = self.factory()
        self.connections.append(connection)
        _check(connection.host in _LOOPBACK, "connection_must_use_literal_loopback")
        _check(connection.http_scheme == "https", "fixture_must_use_https")
        return connection

    def close_cursor(self, cursor: Any, resource: str) -> None:
        try:
            cursor.close()
        except Exception as error:
            self.cleanup.append({"resource": resource, "status": "failed", "error": _error(error)})

    def execute(
        self, connection: Connection, sql: str, parameters: list[Any] | None = None
    ) -> dict[str, Any]:
        cursor = connection.cursor()
        try:
            cursor.execute(sql, parameters)
            rows = cursor.fetchall()  # All ordinary probes have a tiny, finite result.
            return {
                "query_id": cursor.query_id,
                "rows": rows,
                "row_count": len(rows),
                "columns": [
                    {"name": column[0], "type": column[1]} for column in (cursor.description or [])
                ],
                "update_type": cursor.update_type,
                "update_count": cursor.rowcount if cursor.rowcount >= 0 else None,
            }
        finally:
            self.close_cursor(cursor, "statement_cursor")

    def case(self, name: str, action: Callable[[], dict[str, Any]]) -> bool:
        try:
            outcome = action()
            record = {"name": name, "status": "verified-live", **outcome}
        except Exception as error:
            record = {"name": name, "status": "failed", "error": _error(error)}
        self.cases.append(record)
        return record["status"] == "verified-live"

    def seed(self, connection: Connection, name: str) -> str:
        table = f"memory.{self.namespace}.{name}"
        self.tables.add(table)
        self.execute(connection, f"CREATE TABLE {table} (id bigint, value varchar)")
        inserted = self.execute(connection, f"INSERT INTO {table} VALUES (1, 'one'), (2, 'two')")
        _check(inserted["update_count"] == 2, "seed_insert_count_is_two")
        return table

    def rollback(self, connection: Connection) -> None:
        self.rollback_attempted.add(id(connection))
        connection.rollback()

    def release_transactions(self) -> None:
        # End transactions before dropping their objects to avoid retained locks.
        for connection in self.connections:
            if connection.transaction is not None and id(connection) not in self.rollback_attempted:
                try:
                    self.rollback(connection)
                    self.cleanup.append({"resource": "transaction", "status": "rolled-back"})
                except Exception as error:
                    self.cleanup.append(
                        {"resource": "transaction", "status": "unknown", "error": _error(error)}
                    )

    def release_connections(self) -> None:
        # Never use the driver's __exit__: it would implicitly commit.
        for connection in self.connections:
            try:
                connection.close()
            except Exception as error:
                self.cleanup.append(
                    {"resource": "connection", "status": "failed", "error": _error(error)}
                )

    def drop_owned_objects(self) -> None:
        if not self.owns_namespace:
            return
        try:
            connection = self.connect()
            for table in sorted(self.tables):
                try:
                    self.execute(connection, f"DROP TABLE IF EXISTS {table}")
                    self.cleanup.append({"resource": table, "status": "removed"})
                except Exception as error:
                    self.cleanup.append(
                        {"resource": table, "status": "failed", "error": _error(error)}
                    )
            self.execute(connection, f"DROP SCHEMA memory.{self.namespace}")
            schemas = self.execute(
                connection,
                "SELECT schema_name FROM memory.information_schema.schemata WHERE schema_name = ?",
                [self.namespace],
            )
            _check(schemas["rows"] == [], "owned_schema_removed")
            self.cleanup.append(
                {"resource": f"memory.{self.namespace}", "status": "removed-and-verified"}
            )
        except Exception as error:
            self.cleanup.append(
                {
                    "resource": f"memory.{self.namespace}",
                    "status": "failed",
                    "error": _error(error),
                }
            )


def _basic(probe: _Probe, connection: Connection) -> bool:
    def create_schema() -> dict[str, Any]:
        existing = probe.execute(
            connection,
            "SELECT schema_name FROM memory.information_schema.schemata WHERE schema_name = ?",
            [probe.namespace],
        )
        _check(existing["rows"] == [], "namespace_must_be_fresh")
        # Fresh random namespace belongs to this run even if a response is lost.
        probe.owns_namespace = True
        return probe.execute(connection, f"CREATE SCHEMA memory.{probe.namespace}")

    if not probe.case("create_schema", create_schema):
        return False
    table = f"memory.{probe.namespace}.basic"
    probe.tables.add(table)
    if not probe.case(
        "create_table",
        lambda: probe.execute(connection, f"CREATE TABLE {table} (id bigint, value varchar)"),
    ):
        return False

    def insert() -> dict[str, Any]:
        result = probe.execute(connection, f"INSERT INTO {table} VALUES (1, 'one'), (2, 'two')")
        _check(result["update_count"] == 2, "insert_count_is_two")
        return result

    def select() -> dict[str, Any]:
        result = probe.execute(connection, f"SELECT id, value FROM {table} ORDER BY id")
        _check(result["rows"] == _BASE_ROWS, "inserted_values_match")
        _check(
            [column["type"] for column in result["columns"]] == ["bigint", "varchar"],
            "selected_column_types_match",
        )
        return result

    def drop() -> dict[str, Any]:
        result = probe.execute(connection, f"DROP TABLE {table}")
        tables = probe.execute(
            connection,
            "SELECT table_name FROM memory.information_schema.tables "
            "WHERE table_schema = ? AND table_name = 'basic'",
            [probe.namespace],
        )
        _check(tables["rows"] == [], "dropped_table_absent")
        result["absence_confirmed"] = True
        return result

    inserted = probe.case("insert", insert)
    selected = probe.case("select", select)
    dropped = probe.case("drop_table", drop)
    return inserted and selected and dropped


def _dml(probe: _Probe, connection: Connection, operation: str) -> dict[str, Any]:
    table = probe.seed(connection, f"dml_{operation.lower()}")
    statements = {
        "UPDATE": (
            f"UPDATE {table} SET value = 'changed' WHERE id = 1",
            [[1, "changed"], [2, "two"]],
            1,
        ),
        "DELETE": (f"DELETE FROM {table} WHERE id = 2", [[1, "one"]], 1),
        "MERGE": (
            f"MERGE INTO {table} t USING (VALUES (1, 'changed'), (3, 'three')) s(id, value) "
            "ON t.id = s.id WHEN MATCHED THEN UPDATE SET value = s.value "
            "WHEN NOT MATCHED THEN INSERT (id, value) VALUES (s.id, s.value)",
            [[1, "changed"], [2, "two"], [3, "three"]],
            2,
        ),
    }
    statement, expected, count = statements[operation]
    try:
        result = probe.execute(connection, statement)
    except TrinoQueryError as error:
        if error.error_name not in _LIMITATIONS:
            raise
        unchanged = probe.execute(connection, f"SELECT id, value FROM {table} ORDER BY id")
        _check(unchanged["rows"] == _BASE_ROWS, "unsupported_dml_left_seed_unchanged")
        return {"status": "not-available", "error": _error(error), "unchanged": True}
    actual = probe.execute(connection, f"SELECT id, value FROM {table} ORDER BY id")
    _check(actual["rows"] == expected, "dml_effect_matches")
    _check(result["update_count"] == count, "dml_update_count_matches")
    return {**result, "effect": actual["rows"]}


def _call(probe: _Probe) -> dict[str, Any]:
    target_connection = probe.connect()
    target = target_connection.cursor()
    try:
        # Consume no batches: the very large generated scan blocks on its output
        # buffer, and the fixture's query deadline bounds even a failed cleanup.
        target.execute("SELECT orderkey FROM tpch.sf1000.lineitem")
        query_id = target.query_id
        _check(bool(query_id), "target_query_id_available")
        killer = probe.connect()
        before = probe.execute(
            killer, "SELECT state FROM system.runtime.queries WHERE query_id = ?", [query_id]
        )
        _check(before["rows"] == [["RUNNING"]], "own_target_is_running")
        result = probe.execute(
            killer,
            "CALL system.runtime.kill_query(query_id => ?, message => ?)",
            [query_id, "disposable compatibility fixture"],
        )
        after = probe.execute(
            killer, "SELECT state FROM system.runtime.queries WHERE query_id = ?", [query_id]
        )
        _check(after["rows"] == [["FAILED"]], "own_target_was_killed")
        return {**result, "target_query_id": query_id, "before": "RUNNING", "after": "FAILED"}
    finally:
        probe.close_cursor(target, "owned_call_target")


def _transaction_read(probe: _Probe, table: str, finish: str) -> dict[str, Any]:
    connection = probe.connect()
    transaction = connection.start_transaction()
    transaction_id = transaction.id
    _check(transaction_id not in {None, "NONE"}, "transaction_id_received")
    result = probe.execute(connection, f"SELECT id, value FROM {table} ORDER BY id")
    _check(result["rows"] == _BASE_ROWS, "transaction_reads_memory_values")
    if finish == "commit":
        connection.commit()
    else:
        probe.rollback(connection)
    _check(connection.transaction is None and transaction.id == "NONE", "transaction_cleared")
    result.update(transaction_id=transaction_id, completion=finish, transaction_cleared=True)
    return result


def _transaction_write(probe: _Probe, base: Connection, table: str) -> dict[str, Any]:
    connection = probe.connect()
    transaction = connection.start_transaction()
    transaction_id = transaction.id
    _check(transaction_id not in {None, "NONE"}, "transaction_id_received")
    write_error = None
    write_result: dict[str, Any] = {}
    try:
        write_result = probe.execute(connection, f"INSERT INTO {table} VALUES (3, 'three')")
    except TrinoQueryError as error:
        write_error = error
    finally:
        if connection.transaction is not None:
            probe.rollback(connection)
    actual = probe.execute(base, f"SELECT id, value FROM {table} ORDER BY id")
    unchanged = actual["rows"] == _BASE_ROWS
    if write_error is not None:
        if write_error.error_name not in _LIMITATIONS:
            raise write_error
        _check(unchanged, "unsupported_transaction_write_left_seed_unchanged")
        return {
            "status": "not-available",
            "error": _error(write_error),
            "transaction_id": transaction_id,
            "rollback_confirmed": True,
            "unchanged": True,
        }
    return {
        "status": "verified-live" if unchanged else "protocol-limited",
        "transaction_id": transaction_id,
        "write": write_result,
        "rollback_confirmed": True,
        "data_rollback_confirmed": unchanged,
        "rows_after_rollback": actual["rows"],
    }


def run_smoke(connection_factory: Callable[[], Connection], namespace: str) -> dict[str, Any]:
    """Probe only an owned local fixture and return credential-free evidence.

    Each run requires a fresh schema name. Reusing an existing schema is rejected
    before mutations, and cleanup cannot remove a schema that failed this check.
    The caller must additionally verify its Docker fixture ownership label.
    """
    if not _NAMESPACE.fullmatch(namespace):
        raise ValueError("namespace must be mcp_compat_ followed by 12–32 lowercase hex digits")
    probe = _Probe(connection_factory, namespace)
    try:
        connection = probe.connect()

        def version() -> dict[str, Any]:
            result = probe.execute(connection, "SELECT version()")
            _check(result["rows"] == [["484"]], "fixture_version_is_trino_484")
            return result

        ready = probe.case("version", version)
        if ready and _basic(probe, connection):
            for operation in ("UPDATE", "DELETE", "MERGE"):
                probe.case(operation.lower(), lambda op=operation: _dml(probe, connection, op))
            probe.case("call_kill_owned_query", lambda: _call(probe))
            transaction_table = probe.seed(connection, "transactions")
            probe.case(
                "transaction_read_commit",
                lambda: _transaction_read(probe, transaction_table, "commit"),
            )
            probe.case(
                "transaction_read_rollback",
                lambda: _transaction_read(probe, transaction_table, "rollback"),
            )
            probe.case(
                "transaction_memory_write_rollback",
                lambda: _transaction_write(probe, connection, transaction_table),
            )
    except Exception as error:
        probe.cases.append({"name": "fixture_setup", "status": "failed", "error": _error(error)})
    finally:
        probe.release_transactions()
        probe.drop_owned_objects()
        probe.release_connections()
    return {
        "namespace": namespace,
        "connection_scope": "literal-loopback-only",
        "cases": probe.cases,
        "cleanup": probe.cleanup,
        "success": bool(probe.cases)
        and all(case["status"] in {"verified-live", "not-available"} for case in probe.cases)
        and all(
            item["status"] in {"removed", "removed-and-verified", "rolled-back"}
            for item in probe.cleanup
        ),
    }

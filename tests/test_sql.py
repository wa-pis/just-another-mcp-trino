from __future__ import annotations

import pytest
import sqlglot
from sqlglot import exp

from just_another_mcp_trino.sql import MAX_SQL_LENGTH, quote_identifier, validate_read_query


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT orderkey, count(*) OVER () FROM tpch.tiny.orders LIMIT 5",
        "WITH x AS (SELECT 1 AS n) SELECT n FROM x UNION ALL SELECT 2",
        "SELECT 1 INTERSECT SELECT 1 EXCEPT SELECT 2",
        "VALUES (1, 'a'), (2, 'b')",
        "(SELECT 1)",
        "SELECT * FROM UNNEST(ARRAY[1, 2]) AS t(n)",
        "SELECT transform(ARRAY[1, 2], x -> x + 1)",
        "SELECT '; DELETE FROM t' AS text /* ; DROP TABLE t */; -- trailing comment",
    ],
)
def test_normalized_query_remains_one_read_statement(sql: str) -> None:
    normalized = validate_read_query(sql)
    statements = sqlglot.parse(normalized, read="trino")
    assert len(statements) == 1
    assert isinstance(statements[0], (exp.Query, exp.Values))
    assert not normalized.endswith(";")
    assert "trailing comment" not in normalized


@pytest.mark.parametrize(
    "sql",
    [
        "",
        "-- comment only",
        "SELECT 1; DELETE FROM t",
        "SELECT 1; -- hidden next statement\nDROP TABLE t",
        "INSERT INTO t SELECT 1",
        "DELETE FROM t",
        "CREATE TABLE t AS SELECT 1",
        "CALL system.flush_metadata_cache()",
        "SHOW TABLES",
        "EXPLAIN ANALYZE DELETE FROM t",
        "SELECT * INTO backup FROM t",
        "SELECT * FROM t FOR UPDATE",
        "WITH changed AS (DELETE FROM t RETURNING *) SELECT * FROM changed",
        "WITH FUNCTION foo() RETURNS BIGINT RETURN 1 SELECT foo()",
        "SELECT FROM",
        "SELECT * FROM TABLE(cat.system.query(query => 'DELETE FROM remote_table'))",
        "SELECT * FROM TABLE(cat.system.\"query\"(query => 'DELETE FROM remote_table'))",
        "SELECT * FROM cat.system.QUERY('DELETE FROM remote_table')",
        "SELECT * FROM TABLE(cat.system.raw_query(query => '{}'))",
        "SELECT * FROM TABLE(cat.system.execute(query => 'DELETE FROM remote_table'))",
    ],
)
def test_rejects_non_read_and_unparseable_statements(sql: str) -> None:
    with pytest.raises(ValueError):
        validate_read_query(sql)


def test_limits_sql_before_parsing() -> None:
    with pytest.raises(ValueError, match="character limit"):
        validate_read_query("SELECT '" + "x" * MAX_SQL_LENGTH + "'")


def test_parse_errors_do_not_expose_sql() -> None:
    secret = "private_literal_314159"
    with pytest.raises(ValueError) as error:
        validate_read_query(f"SELECT '{secret}' FROM (")
    assert secret not in str(error.value)


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("orders", '"orders"'),
        ("my.catalog", '"my.catalog"'),
        ('a"; DROP TABLE x; --', '"a""; DROP TABLE x; --"'),
        ("данные", '"данные"'),
    ],
)
def test_quotes_an_entire_identifier(name: str, expected: str) -> None:
    assert quote_identifier(name) == expected


@pytest.mark.parametrize("name", ["", "a\x00b", "a\nb", "a\x7fb", "a\x85b"])
def test_rejects_empty_or_control_characters_in_identifier(name: str) -> None:
    with pytest.raises(ValueError):
        quote_identifier(name)

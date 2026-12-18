"""Trino grammar boundaries used by the local statement policy."""

from __future__ import annotations

import pytest

from just_another_mcp_trino.policy import requires_session, validate_statement_sql


def test_session_prefixes_follow_trino_comment_quote_and_keyword_boundaries() -> None:
    stateful = [
        "/* outer /* nested */ SET SESSION x = 'y'",
        "-- x\rSET ROLE ALL",
        "-- x\nUSE memory.default",
        "SET/* not a token */SESSION x = 'y'",
        "EXECUTE IMMEDIATE",
        "EXECUTE IMMEDIATE USING 1",
        'EXECUTE "IMMEDIATE"',
        'DESCRIBE INPUT "saved"',
        "DESCRIBE OUTPUT saved",
        "EXECUTE IMMEDIATE '/* comment */ USE memory.default'",
        "EXECUTE IMMEDIATE 'EXECUTE IMMEDIATE ''SET ROLE ALL'''",
        r"EXECUTE IMMEDIATE U&'\0053\0045\0054 ROLE ALL'",
        r"EXECUTE IMMEDIATE U&'\+000053ET ROLE ALL'",
        "EXECUTE IMMEDIATE U&'!0053ET ROLE ALL' UESCAPE '!'",
    ]
    stateless = [
        "-- x\u2028SET ROLE ALL",
        "-- x\u2029SET ROLE ALL",
        "\ufeffSET ROLE ALL",
        "\u00a0SET ROLE ALL",
        "\fSET ROLE ALL",
        "ſET ROLE ALL",
        "SET_extra ROLE ALL",
        "S/* separate tokens */ET ROLE ALL",
        '"SET" ROLE ALL',
        "SELECT 'SET ROLE ALL'",
        "EXECUTE IMMEDIATE 'SELECT ''COMMIT;'' AS value'",
        r"EXECUTE IMMEDIATE '\0053ET ROLE ALL'",
        "EXECUTE IMMEDIATE U&'SELECT ''!!'' AS value' UESCAPE '!'",
        "DESCRIBE OUTPUT (SELECT 1)",
        "DESCRIBE OUTPUT",
        "DESCRIBE OUTPUT.target",
        'DESCRIBE "OUTPUT"',
    ]
    for sql in stateful:
        assert requires_session(sql), sql
    for sql in stateless:
        # Some vectors are natively invalid; the lexer must not silently change
        # them into a keyword or strip a comment character Trino would retain.
        assert not requires_session(sql), sql


@pytest.mark.parametrize(
    "sql",
    [
        r"EXECUTE IMMEDIATE U&'\005'",
        r"EXECUTE IMMEDIATE U&'\00ZZ'",
        r"EXECUTE IMMEDIATE U&'\+110000'",
        r"EXECUTE IMMEDIATE U&'\D800'",
        "EXECUTE IMMEDIATE U&'SET ROLE ALL' UESCAPE '0'",
        "EXECUTE IMMEDIATE U&'SET ROLE ALL' UESCAPE '+'",
        "EXECUTE IMMEDIATE U&'SET ROLE ALL' UESCAPE ''",
        "EXECUTE IMMEDIATE U&'SET ROLE ALL' UESCAPE '!!'",
        "EXECUTE IMMEDIATE U&'SET ROLE ALL' UESCAPE '雪'",
        "EXECUTE IMMEDIATE U&'SET ROLE ALL' UESCAPE missing",
    ],
)
def test_invalid_dynamic_unicode_literals_fail_with_safe_diagnostics(sql: str) -> None:
    with pytest.raises(ValueError) as caught:
        validate_statement_sql(sql, "full")
    assert sql not in str(caught.value)
    assert "SET ROLE ALL" not in str(caught.value)


def test_deep_dynamic_wrappers_are_bounded_without_recursion() -> None:
    sql = "SELECT 1"
    for _ in range(17):
        sql = "EXECUTE IMMEDIATE '" + sql.replace("'", "''") + "'"
    # This unit tests the independent prefix limit. The service input cap also
    # bounds expansion; these nested statements are not native batch execution.
    with pytest.raises(ValueError, match="nesting"):
        requires_session(sql)


@pytest.mark.parametrize(
    ("sql", "expected"),
    [
        (" -- comment\n SHOW CATALOGS; -- end", "SHOW CATALOGS"),
        (
            "SHOW SCHEMAS IN memory LIKE 'm_%' ESCAPE '_'",
            "SHOW SCHEMAS IN memory LIKE 'm_%' ESCAPE '_'",
        ),
        ('SHOW TABLES FROM "my.catalog"."my.schema"', 'SHOW TABLES FROM "my.catalog"."my.schema"'),
        (
            'SHOW COLUMNS IN memory.default."a;DROP TABLE x"',
            'SHOW COLUMNS IN memory.default."a;DROP TABLE x"',
        ),
        ("SHOW SESSION LIKE 'query_%'", "SHOW SESSION LIKE 'query_%'"),
        ("SHOW FUNCTIONS FROM memory.default", "SHOW FUNCTIONS FROM memory.default"),
        ("DESC memory.default.target", "DESC memory.default.target"),
        ("EXPLAIN (SELECT 1)", "EXPLAIN (SELECT 1)"),
        (
            "EXPLAIN (TYPE DISTRIBUTED, FORMAT JSON) SELECT DECIMAL '1.23';",
            "EXPLAIN (TYPE DISTRIBUTED, FORMAT JSON) SELECT DECIMAL '1.23'",
        ),
        (
            "EXPLAIN /* x */ (FORMAT TEXT, TYPE IO) VALUES 1",
            "EXPLAIN /* x */ (FORMAT TEXT, TYPE IO) VALUES 1",
        ),
    ],
)
def test_safe_read_metadata_and_plans_keep_validated_original_spelling(
    sql: str, expected: str
) -> None:
    assert validate_statement_sql(sql, "read-only") == expected


def test_read_metadata_options_are_complete_not_an_executable_escape_hatch() -> None:
    sqls = [
        "SHOW CATALOGS; SET ROLE ALL",
        "SHOW COLUMNS FROM target LIKE 'x' DELETE FROM target",
        'SHOW COLUMNS FROM target "." other',
        "SHOW COLUMNS FROM target LIKE 'unterminated",
        "SHOW SCHEMAS FROM catalog.schema",
        "SHOW STATS FOR (SELECT * FROM TABLE(cat.system.query(query => 'DELETE FROM remote')))",
        "DESCRIBE OUTPUT saved",
        "EXPLAIN ANALYZE SELECT 1",
        "EXPLAIN (TYPE DISTRIBUTED) DROP TABLE target",
        "EXPLAIN (TYPE DISTRIBUTED, TYPE LOGICAL) SELECT 1",
        "EXPLAIN (TYPE 'DISTRIBUTED') SELECT 1",
        'EXPLAIN "(" TYPE DISTRIBUTED ")" SELECT 1',
        "EXPLAIN (TYPE UNKNOWN) SELECT 1",
        "EXPLAIN (TYPE DISTRIBUTED, ) SELECT 1",
        "EXPLAIN (TYPE DISTRIBUTED)",
        "EXPLAIN SELECT * FROM TABLE(cat.system.query(query => 'DELETE FROM remote'))",
    ]
    for sql in sqls:
        with pytest.raises(ValueError):
            validate_statement_sql(sql, "read-only")


def test_full_mode_avoids_sqlglot_even_for_unknown_grammar(monkeypatch: pytest.MonkeyPatch) -> None:
    def unexpected(*args: object, **kwargs: object) -> None:
        raise AssertionError("Full mode must not parse, tokenize or regenerate with SQLGlot")

    monkeypatch.setattr("sqlglot.parse", unexpected)
    monkeypatch.setattr("sqlglot.Dialect.tokenize", unexpected)
    for sql in (
        "\r\n/* SET ROLE ALL */ SELECT '雪;☃'  ",
        "CREATE FUNCTION memory.default.f() RETURNS BIGINT BEGIN RETURN 42; END",
        "FUTURE_SQL_GRAMMAR 'x;y'",
        "EXECUTE IMMEDIATE U&'SELECT 1'",
    ):
        assert validate_statement_sql(sql, "full") is sql


@pytest.mark.parametrize(
    "sql",
    [
        "\t/* контекст; 雪 */\r\n uSE tpch.tiny  ",
        "SET SESSION optimize_metadata_queries = true",
        "RESET SESSION optimize_metadata_queries",
        "SET TIME ZONE LOCAL",
        "SET PATH tpch.tiny, memory.default",
        "SET ROLE ALL IN memory",
        "SET SESSION AUTHORIZATION 'alternate_user'",
        "RESET SESSION AUTHORIZATION",
        "EXECUTE IMMEDIATE 'USE tpch.tiny'",
        r"EXECUTE IMMEDIATE U&'\0053ET ROLE NONE'",
        'SET SESSION "query_max_run_time".connector_property = 1',
    ],
)
def test_context_commands_keep_original_sql_only_in_full_managed_mode(sql: str) -> None:
    assert validate_statement_sql(sql, "full", managed=True) is sql
    with pytest.raises(ValueError, match="managed session_id"):
        validate_statement_sql(sql, "full")
    with pytest.raises(ValueError, match="read-only"):
        validate_statement_sql(sql, "read-only", managed=True)


@pytest.mark.parametrize(
    "sql",
    [
        '/* session SQL */ PREPARE "雪,=+" FROM SELECT CAST(? AS VARCHAR)',
        "PREPARE saved FROM INSERT INTO memory.default.entries VALUES (?)",
        "EXECUTE saved USING 1",
        'DEALLOCATE PREPARE "雪,=+"',
        "DESCRIBE INPUT saved",
        "DESCRIBE OUTPUT saved",
        "EXECUTE IMMEDIATE USING 1",
        "EXECUTE IMMEDIATE 'PREPARE saved FROM SELECT 1'",
    ],
)
def test_prepared_commands_keep_original_sql_only_in_full_managed_mode(sql: str) -> None:
    assert validate_statement_sql(sql, "full", managed=True) is sql
    with pytest.raises(ValueError, match="managed session_id"):
        validate_statement_sql(sql, "full")
    with pytest.raises(ValueError, match="read-only"):
        validate_statement_sql(sql, "read-only", managed=True)


@pytest.mark.parametrize(
    "sql",
    [
        "  /* full session */ START TRANSACTION ISOLATION LEVEL READ COMMITTED, READ ONLY",
        "COMMIT WORK",
        "ROLLBACK WORK",
        "EXECUTE IMMEDIATE 'COMMIT'",
        r"EXECUTE IMMEDIATE U&'!0052OLLBACK' UESCAPE '!'",
    ],
)
def test_transaction_commands_keep_original_sql_only_in_full_managed_mode(sql: str) -> None:
    assert validate_statement_sql(sql, "full", managed=True) is sql
    with pytest.raises(ValueError, match="managed session_id"):
        validate_statement_sql(sql, "full")
    with pytest.raises(ValueError, match="read-only"):
        validate_statement_sql(sql, "read-only", managed=True)


@pytest.mark.parametrize(
    ("sql", "reason"),
    [
        ('PREPARE "hidden, name" /* trivia */ FROM START TRANSACTION', "direct transaction SQL"),
        ("PREPARE hidden FROM EXECUTE IMMEDIATE 'ROLLBACK'", "direct transaction SQL"),
        ("EXECUTE IMMEDIATE 'PREPARE hidden FROM COMMIT'", "direct transaction SQL"),
        ("RESET SESSION QUERY_MAX_RUN_TIME", "TRINO_QUERY_TIMEOUT_SECONDS"),
        ("SET/*split*/ SESSION \"query_max_run_time\" = '100d'", "TRINO_QUERY_TIMEOUT_SECONDS"),
        (
            'PREPARE hidden FROM RESET /* trivia */ SESSION "query_max_run_time"',
            "TRINO_QUERY_TIMEOUT_SECONDS",
        ),
        (
            "PREPARE hidden FROM SET SESSION query_max_run_time = '100d'",
            "TRINO_QUERY_TIMEOUT_SECONDS",
        ),
        (
            r"EXECUTE IMMEDIATE U&'!0053ET SESSION query_max_run_time = ''100d''' UESCAPE '!'",
            "TRINO_QUERY_TIMEOUT_SECONDS",
        ),
    ],
)
def test_transactions_and_server_budget_keep_their_full_mode_boundaries(
    sql: str, reason: str
) -> None:
    with pytest.raises(ValueError, match=reason):
        validate_statement_sql(sql, "full", managed=True)

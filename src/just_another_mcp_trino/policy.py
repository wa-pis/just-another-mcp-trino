"""Local statement policy without parsing or rewriting full-mode Trino SQL.

The small lexer only recognizes session-command prefixes and safe read metadata
forms. Trino remains the single-statement parser and SQL execution authority.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Literal

from just_another_mcp_trino.sql import validate_read_query


@dataclass(frozen=True, slots=True)
class _Token:
    kind: str
    value: str
    start: int
    end: int

    def word(self, value: str) -> bool:
        return self.kind == "word" and self.value.upper() == value

    def symbol(self, value: str) -> bool:
        return self.kind == "symbol" and self.value == value


def _tokens(sql: str) -> Iterator[_Token]:
    """Follow Trino 484 trivia/quote boundaries; never concatenate comments.

    Keywords and identifier characters are ASCII. In particular, Python Unicode
    whitespace/case folding and nested block comments differ from Trino's lexer.
    Invalid tokens are retained so full mode can obtain the native parser error.
    """
    index = 0
    while index < len(sql):
        start = index
        char = sql[index]
        if char in " \t\r\n":
            index += 1
            continue
        if sql.startswith("--", index):
            index += 2
            while index < len(sql) and sql[index] not in "\r\n":
                index += 1
            continue
        if sql.startswith("/*", index):
            end = sql.find("*/", index + 2)
            if end == -1:
                yield _Token("invalid", sql[index:], index, len(sql))
                return
            index = end + 2
            continue
        unicode_string = sql[index : index + 3].upper() == "U&'"
        if unicode_string or char in "'\"":
            quote = "'" if unicode_string else char
            index += 3 if unicode_string else 1
            parts: list[str] = []
            while index < len(sql):
                if sql[index] != quote:
                    parts.append(sql[index])
                    index += 1
                elif index + 1 < len(sql) and sql[index + 1] == quote:
                    parts.append(quote)
                    index += 2
                else:
                    index += 1
                    kind = (
                        "unicode-string"
                        if unicode_string
                        else ("string" if quote == "'" else "identifier")
                    )
                    yield _Token(kind, "".join(parts), start, index)
                    break
            else:
                yield _Token("invalid", "", start, index)
            continue
        if char.isascii() and (char.isalpha() or char == "_"):
            index += 1
            while index < len(sql):
                char = sql[index]
                if not char.isascii() or not (char.isalnum() or char == "_"):
                    break
                index += 1
            yield _Token("word", sql[start:index], start, index)
            continue
        index += 1
        yield _Token("symbol", char, start, index)


def _decode_unicode(value: str, escape: str) -> str:
    """Decode only Trino's U& SQL literal escapes, never Python escapes."""
    hex_digits = "0123456789abcdefABCDEF"
    if len(escape) != 1 or not 0x21 <= ord(escape) <= 0x7E or escape in hex_digits + "\"+'":
        raise ValueError("Invalid UESCAPE in EXECUTE IMMEDIATE.")
    result: list[str] = []
    index = 0
    while index < len(value):
        if value[index] != escape:
            result.append(value[index])
            index += 1
            continue
        index += 1
        if index < len(value) and value[index] == escape:
            result.append(escape)
            index += 1
            continue
        size = 4
        if index < len(value) and value[index] == "+":
            index += 1
            size = 6
        digits = value[index : index + size]
        if len(digits) != size or any(char not in hex_digits for char in digits):
            raise ValueError("Invalid Unicode SQL literal in EXECUTE IMMEDIATE.")
        codepoint = int(digits, 16)
        if codepoint > 0x10FFFF or 0xD800 <= codepoint <= 0xDFFF:
            raise ValueError("Invalid Unicode SQL literal in EXECUTE IMMEDIATE.")
        result.append(chr(codepoint))
        index += size
    return "".join(result)


_TransactionCommand = Literal["transaction_start", "transaction_end"]
_SessionCommand = Literal[
    "context",
    "prepared",
    "prepared_transaction",
    "transaction_start",
    "transaction_end",
    "server_limit",
]


def _session_command(sql: str) -> _SessionCommand | None:
    """Classify stateful prefixes, including PREPARE and EXECUTE IMMEDIATE bodies.

    Classify protected prepared bodies before Trino saves them: a later named
    EXECUTE has no visible body. Keep the scan bounded and the native SQL intact.
    """
    prepared = False
    for _ in range(16):
        tokens = iter(_tokens(sql))
        first = next(tokens, None)
        if first is None or first.kind != "word":
            return "prepared" if prepared else None
        word = first.value.upper()
        if word in {"START", "COMMIT", "ROLLBACK"}:
            if prepared:
                return "prepared_transaction"
            return "transaction_start" if word == "START" else "transaction_end"
        if word == "PREPARE":
            name, clause = next(tokens, None), next(tokens, None)
            if name is None or name.kind not in {"word", "identifier"}:
                return "prepared"
            if clause is None or not clause.word("FROM"):
                return "prepared"
            prepared = True
            sql = sql[clause.end :]
            continue
        if word == "DEALLOCATE":
            return "prepared"
        if word == "USE":
            return "prepared" if prepared else "context"
        if word in {"SET", "RESET"}:
            second = next(tokens, None)
            property_name = next(tokens, None) if second and second.word("SESSION") else None
            if (
                property_name is not None
                and property_name.kind in {"word", "identifier"}
                and property_name.value.lower() == "query_max_run_time"
            ):
                following = next(tokens, None)
                if following is None or not following.symbol("."):
                    # This system property carries the configured query budget.
                    # A catalog-qualified connector property is a different name.
                    return "server_limit"
            return "prepared" if prepared else "context"
        if word == "DESCRIBE":
            second = next(tokens, None)
            third = next(tokens, None)
            if (
                second is not None
                and (second.word("INPUT") or second.word("OUTPUT"))
                and third is not None
                and third.kind in {"word", "identifier"}
            ):
                return "prepared"
            return "prepared" if prepared else None
        if word != "EXECUTE":
            return "prepared" if prepared else None
        second = next(tokens, None)
        literal = next(tokens, None)
        if (
            second is None
            or not second.word("IMMEDIATE")
            or literal is None
            or literal.kind not in {"string", "unicode-string"}
        ):
            # IMMEDIATE itself can be a non-reserved prepared-statement name.
            return "prepared"
        sql = literal.value
        if literal.kind == "unicode-string":
            escape = "\\"
            clause = next(tokens, None)
            if clause is not None and clause.word("UESCAPE"):
                escape_literal = next(tokens, None)
                if escape_literal is None or escape_literal.kind != "string":
                    raise ValueError("Invalid UESCAPE in EXECUTE IMMEDIATE.")
                escape = escape_literal.value
            sql = _decode_unicode(sql, escape)
    raise ValueError("EXECUTE IMMEDIATE nesting exceeds the policy limit.")


def requires_session(sql: str) -> bool:
    """Identify commands that cannot execute on a stateless connection."""
    return _session_command(sql) is not None


def transaction_command(sql: str) -> _TransactionCommand | None:
    """Return control SQL whose terminal response must confirm a transaction update."""
    command = _session_command(sql)
    if command == "transaction_start" or command == "transaction_end":
        return command
    return None


def _metadata_read(tokens: list[_Token]) -> bool:
    """Accept only complete, explicit metadata forms, with no executable body."""
    index = 1

    def take(value: str) -> bool:
        nonlocal index
        if index < len(tokens) and tokens[index].word(value):
            index += 1
            return True
        return False

    def name(max_parts: int) -> bool:
        nonlocal index
        for part in range(max_parts):
            if index >= len(tokens) or tokens[index].kind not in {"word", "identifier"}:
                return False
            index += 1
            if index >= len(tokens) or not tokens[index].symbol("."):
                return True
            if part == max_parts - 1:
                return False
            index += 1
        return False

    def from_name(max_parts: int, *, required: bool = False) -> bool:
        if take("FROM") or take("IN"):
            return name(max_parts)
        return not required

    if tokens[0].word("SHOW"):
        if take("CATALOGS") or take("SESSION"):
            valid = True
        elif take("SCHEMAS"):
            valid = from_name(1)
        elif take("FUNCTIONS") or take("TABLES"):
            valid = from_name(2)
        elif take("COLUMNS"):
            valid = from_name(3, required=True)
        else:
            return False
        if not valid:
            return False
        if take("LIKE"):
            if index >= len(tokens) or tokens[index].kind != "string":
                return False
            index += 1
            if take("ESCAPE"):
                if index >= len(tokens) or tokens[index].kind != "string":
                    return False
                index += 1
        return index == len(tokens)
    if tokens[0].word("DESCRIBE") or tokens[0].word("DESC"):
        return name(3) and index == len(tokens)
    return False


def validate_statement_sql(
    sql: str, access_mode: Literal["read-only", "full"], *, managed: bool = False
) -> str:
    """Validate the access boundary; keep every full-mode character unchanged."""
    first = next(_tokens(sql), None)
    if first is None:
        raise ValueError("SQL must contain one statement.")
    if access_mode == "full":
        command = _session_command(sql)
        if command is not None and not managed:
            raise ValueError("This statement requires a managed session_id.")
        if command == "server_limit":
            raise ValueError("query_max_run_time is controlled by TRINO_QUERY_TIMEOUT_SECONDS.")
        if command == "prepared_transaction":
            raise ValueError("Use direct transaction SQL instead of saving it with PREPARE.")
        return sql
    if access_mode != "read-only":
        raise ValueError("Invalid execution access mode.")
    if requires_session(sql):
        raise ValueError("Session commands are not allowed in read-only mode.")
    if not (
        first.word("SHOW") or first.word("DESCRIBE") or first.word("DESC") or first.word("EXPLAIN")
    ):
        return validate_read_query(sql)
    tokens = list(_tokens(sql))
    while tokens and tokens[-1].symbol(";"):
        tokens.pop()
    if first.word("EXPLAIN"):
        index = 1
        if (
            index + 1 < len(tokens)
            and tokens[index].symbol("(")
            and (tokens[index + 1].word("TYPE") or tokens[index + 1].word("FORMAT"))
        ):
            index += 1
            seen: set[str] = set()
            while True:
                if index + 1 >= len(tokens):
                    raise ValueError("Unsupported read-only EXPLAIN options.")
                option, value = tokens[index : index + 2]
                allowed = {
                    "TYPE": {"LOGICAL", "DISTRIBUTED", "VALIDATE", "IO"},
                    "FORMAT": {"TEXT", "GRAPHVIZ", "JSON"},
                }
                key = option.value.upper() if option.kind == "word" else ""
                if (
                    key in seen
                    or value.kind != "word"
                    or value.value.upper() not in allowed.get(key, set())
                ):
                    raise ValueError("Unsupported read-only EXPLAIN options.")
                seen.add(key)
                index += 2
                if index < len(tokens) and tokens[index].symbol(","):
                    index += 1
                    continue
                if index >= len(tokens) or not tokens[index].symbol(")"):
                    raise ValueError("Unsupported read-only EXPLAIN options.")
                index += 1
                break
        if index >= len(tokens):
            raise ValueError("EXPLAIN requires a supported read query.")
        validate_read_query(sql[tokens[index].start : tokens[-1].end])
    elif not _metadata_read(tokens):
        raise ValueError("Unsupported read-only metadata statement.")
    return sql[first.start : tokens[-1].end]

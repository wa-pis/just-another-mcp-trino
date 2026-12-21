"""Command-line entry point. stdout is reserved for MCP protocol messages."""

from __future__ import annotations

import argparse
import logging
from importlib.metadata import distribution
from pathlib import Path
from typing import Any

from pydantic import ValidationError
from pydantic_settings import SettingsError

from just_another_mcp_trino import __version__
from just_another_mcp_trino.config import Settings
from just_another_mcp_trino.server import create_server


class _RedactingFormatter(logging.Formatter):
    def __init__(self, settings: Settings) -> None:
        super().__init__("%(levelname)s %(message)s")
        self._settings = settings

    def format(self, record: logging.LogRecord) -> str:
        library = record.name.split(".", 1)[0]
        if self._settings.effective_auth_mode in {"kerberos", "gssapi"} and library in {
            "requests_kerberos",
            "requests_gssapi",
            "gssapi",
            "spnego",
        }:
            return f"{record.levelname} Kerberos/GSSAPI backend reported a diagnostic."
        # The driver may include coordinator errors as arguments to a warning.
        return self._settings.redact(super().format(record))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Trino MCP server over stdio (read-only by default). Configure with TRINO_* variables."
        )
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--docs", action="store_true", help="Print the offline quickstart.")
    parser.add_argument(
        "--env-file", type=Path, help="Explicit dotenv file; process environment takes precedence."
    )
    args = parser.parse_args(argv)
    if args.docs:
        package = distribution("just-another-mcp-trino")
        guide = Path(str(package.locate_file("just_another_mcp_trino/getting-started.md")))
        print(guide.read_text(encoding="utf-8"), end="")
        return 0
    if args.env_file is not None and not args.env_file.is_file():
        parser.error("--env-file must point to an existing file")
    settings_options: dict[str, Any] = {}
    if args.env_file is not None:
        settings_options["_env_file"] = args.env_file
    try:
        settings = Settings(**settings_options)
    except ValidationError as error:
        # Nested field locations may contain input keys from JSON objects.
        problems = "; ".join(
            f"{str(item['loc'][0]) if item['loc'] else 'configuration'}: {item['msg']}"
            for item in error.errors(include_input=False, include_context=False)
        )
        parser.error(problems)
    except SettingsError:
        parser.error("Could not load configuration; check TRINO_* variables and the dotenv file")
    handler = logging.StreamHandler()
    handler.setFormatter(_RedactingFormatter(settings))
    logging.basicConfig(level=logging.WARNING, handlers=[handler])
    try:
        create_server(settings).run(transport="stdio")
    except KeyboardInterrupt:
        return 0
    return 0

"""Command-line entry point. stdout is reserved for MCP protocol messages."""

from __future__ import annotations

import argparse
import logging
from pathlib import Path
from typing import Any

from pydantic import ValidationError
from pydantic_settings import SettingsError

from just_another_mcp_trino import __version__
from just_another_mcp_trino.config import Settings
from just_another_mcp_trino.server import create_server


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Trino MCP server over stdio (read-only by default). Configure with TRINO_* variables."
        )
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument(
        "--env-file", type=Path, help="Explicit dotenv file; process environment takes precedence."
    )
    args = parser.parse_args(argv)
    if args.env_file is not None and not args.env_file.is_file():
        parser.error("--env-file must point to an existing file")
    settings_options: dict[str, Any] = {}
    if args.env_file is not None:
        settings_options["_env_file"] = args.env_file
    try:
        settings = Settings(**settings_options)
    except ValidationError as error:
        # Do not render input values: a malformed config could contain credentials.
        problems = "; ".join(
            f"{'.'.join(str(part) for part in item['loc']) or 'configuration'}: {item['msg']}"
            for item in error.errors(include_input=False, include_context=False)
        )
        parser.error(problems)
    except SettingsError:
        parser.error("Could not load configuration; check TRINO_* variables and the dotenv file")
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s")
    try:
        create_server(settings).run(transport="stdio")
    except KeyboardInterrupt:
        return 0
    return 0

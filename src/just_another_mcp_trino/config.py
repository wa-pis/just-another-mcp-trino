"""Validated connection settings loaded from ``TRINO_*`` environment variables."""

from __future__ import annotations

import ipaddress
import re
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import (
    AliasChoices,
    Field,
    SecretStr,
    StringConstraints,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, SettingsConfigDict
from trino.auth import BasicAuthentication

NonEmptyString = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class Settings(BaseSettings):
    """Connection and result limits; dotenv files are loaded only when requested.

    Pass ``_env_file=path`` to explicitly read a dotenv file. Environment variables
    take precedence over values in that file. Passwords never appear in the model
    representation or formatted validation errors.
    """

    model_config = SettingsConfigDict(
        env_prefix="TRINO_",
        extra="ignore",
        populate_by_name=True,
        hide_input_in_errors=True,
    )

    host: NonEmptyString
    user: NonEmptyString
    password: SecretStr | None = Field(default=None, min_length=1, repr=False)
    port: int = Field(default=443, ge=1, le=65535)
    http_scheme: Literal["https", "http"] = "https"
    catalog: NonEmptyString | None = None
    schema_: NonEmptyString | None = Field(
        default=None,
        validation_alias=AliasChoices("schema", "TRINO_SCHEMA"),
        serialization_alias="schema",
    )
    ca_bundle: Path | None = None
    # Access is selected at startup; tool input must never change this policy.
    access_mode: Literal["read-only", "full"] = Field(default="read-only", frozen=True)
    request_timeout_seconds: float = Field(default=30, gt=0, le=300, allow_inf_nan=False)
    query_timeout_seconds: int = Field(default=60, ge=1, le=3600)
    max_sql_length: int = Field(default=100_000, ge=1, le=100_000)
    max_rows: int = Field(default=1000, ge=1, le=10000)
    max_result_bytes: int = Field(default=100000, ge=1024, le=1000000)

    @field_validator("host")
    @classmethod
    def validate_host(cls, value: str) -> str:
        """Accept a hostname or IP address, never a URL or embedded credentials."""
        try:
            ipaddress.ip_address(value)
        except ValueError:
            if not re.fullmatch(r"[A-Za-z0-9._-]+", value):
                raise ValueError(
                    "host must be a hostname or IP address without scheme, "
                    "credentials, port, or path"
                ) from None
        return value

    @field_validator("user", "catalog", "schema_")
    @classmethod
    def reject_control_characters(cls, value: str | None) -> str | None:
        if value is not None and any(ord(character) < 32 for character in value):
            raise ValueError("control characters are not allowed")
        return value

    @field_validator("ca_bundle")
    @classmethod
    def validate_ca_bundle(cls, value: Path | None) -> Path | None:
        if value is not None:
            value = value.expanduser()
            if not value.is_file():
                raise ValueError("ca_bundle must point to an existing CA bundle file")
        return value

    @model_validator(mode="after")
    def require_https_for_password(self) -> Settings:
        if self.password is not None and self.http_scheme != "https":
            raise ValueError("password authentication requires HTTPS")
        return self

    def connection_kwargs(self) -> dict[str, Any]:
        """Build arguments for an isolated ``trino.dbapi.connect`` call."""
        auth = (
            BasicAuthentication(self.user, self.password.get_secret_value())
            if self.password is not None
            else None
        )
        return {
            "host": f"[{self.host}]" if ":" in self.host else self.host,
            "port": self.port,
            "user": self.user,
            "catalog": self.catalog,
            "schema": self.schema_,
            "http_scheme": self.http_scheme,
            "auth": auth,
            "verify": str(self.ca_bundle) if self.ca_bundle is not None else True,
            "request_timeout": self.request_timeout_seconds,
            "session_properties": {"query_max_run_time": f"{self.query_timeout_seconds}s"},
            "source": "just-another-mcp-trino",
            "max_attempts": 1,
            "timezone": "UTC",
            # Keep protocol values until our type-aware JSON conversion; Python
            # date/datetime cannot represent Trino's full range or precision.
            "legacy_primitive_types": True,
            # Segment decoders must get the same lossless MAP checks before
            # spooled/compressed encodings can be enabled (OpenSpec task 5.5).
            "encoding": None,
        }

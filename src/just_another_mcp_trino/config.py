"""Validated connection settings loaded from ``TRINO_*`` environment variables."""

from __future__ import annotations

import ipaddress
import re
import ssl
from base64 import b64encode
from contextlib import suppress
from dataclasses import dataclass
from importlib import import_module
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import quote, quote_plus
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import (
    AliasChoices,
    Field,
    SecretStr,
    StringConstraints,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, SettingsConfigDict
from trino.auth import (
    Authentication,
    BasicAuthentication,
    CertificateAuthentication,
    GSSAPIAuthentication,
    JWTAuthentication,
    KerberosAuthentication,
)

from just_another_mcp_trino.negotiate import NegotiateAuth
from just_another_mcp_trino.oauth2 import OAuth2Flow
from just_another_mcp_trino.spool_transport import storage_origin

NonEmptyString = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
AuthMode = Literal["none", "basic", "jwt", "certificate", "oauth2", "kerberos", "gssapi"]
_HEADER_BUDGET = 4096
_MAX_HEADER_ITEMS = 32
_PROPERTY_NAME = re.compile(r"[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)*")
_RESERVED_PROPERTIES = frozenset({"query_max_run_time", "time_zone_id"})


def _has_controls(value: str) -> bool:
    return any(ord(char) < 32 or 127 <= ord(char) <= 159 for char in value)


def valid_header_text(value: str) -> bool:
    return (
        value.strip() == value
        and not _has_controls(value)
        and all(ord(char) <= 255 for char in value)
    )


def _valid_pair_key(value: str) -> bool:
    return 0 < len(value) <= 256 and all("!" <= char <= "~" and char not in ",=" for char in value)


def validate_timezone(value: str) -> str:
    try:
        ZoneInfo(value)
    except (ZoneInfoNotFoundError, ValueError, UnicodeError):
        raise ValueError("Timezone must be an available IANA zone.") from None
    return value


def validate_session_properties(value: dict[str, str]) -> dict[str, str]:
    if len(value) > _MAX_HEADER_ITEMS:
        raise ValueError("Use at most 32 session properties.")
    encoded_length = max(len(value) - 1, 0)
    for key, item in value.items():
        if len(key) > 256 or _PROPERTY_NAME.fullmatch(key) is None:
            raise ValueError("Invalid session property name.")
        if key.lower() in _RESERVED_PROPERTIES:
            raise ValueError("Use the configured query timeout and the timezone setting.")
        if len(item) > 1024 or _has_controls(item):
            raise ValueError("Invalid session property value.")
        try:
            encoded_length += len(key) + len(quote(item)) + 1
        except UnicodeError:
            raise ValueError("Invalid session property value.") from None
    if encoded_length > _HEADER_BUDGET:
        raise ValueError("Encoded session properties exceed the 4096-byte budget.")
    return value


@dataclass(frozen=True, slots=True)
class SessionLimits:
    """The managed session limits captured at MCP startup."""

    max_sessions: int = 32
    max_sessions_per_client: int = 8
    idle_ttl_seconds: int = 300
    max_lifetime_seconds: int = 3600


_DEFAULT_SESSION_LIMITS = SessionLimits()


class Settings(BaseSettings):
    """Connection and result limits; dotenv files are loaded only when requested.

    Pass ``_env_file=path`` to explicitly read a dotenv file. Environment variables
    take precedence over values in that file. Secrets never appear in the model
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
    auth_mode: AuthMode | None = None
    oauth2_open_browser: bool = False
    kerberos_principal: NonEmptyString | None = Field(default=None, repr=False)
    kerberos_service_name: NonEmptyString | None = None
    kerberos_hostname_override: NonEmptyString | None = None
    kerberos_mutual_authentication: Literal["required", "optional", "disabled"] | None = None
    kerberos_force_preemptive: bool = False
    kerberos_delegate: bool = False
    auth_user: NonEmptyString | None = None
    password: SecretStr | None = Field(default=None, min_length=1, repr=False)
    jwt_token: SecretStr | None = Field(default=None, min_length=1, repr=False)
    client_cert: Path | None = Field(default=None, repr=False)
    client_key: Path | None = Field(default=None, repr=False)
    port: int = Field(default=443, ge=1, le=65535)
    http_scheme: Literal["https", "http"] = "https"
    catalog: NonEmptyString | None = None
    schema_: NonEmptyString | None = Field(
        default=None,
        validation_alias=AliasChoices("schema", "TRINO_SCHEMA"),
        serialization_alias="schema",
    )
    ca_bundle: Path | None = None
    result_encoding: Literal["direct", "json", "json+lz4", "json+zstd"] = "direct"
    spooling_allowed_origins: list[str] = Field(default_factory=list, repr=False)
    source: Annotated[str, StringConstraints(min_length=1, max_length=256)] = (
        "just-another-mcp-trino"
    )
    timezone: Annotated[str, StringConstraints(min_length=1, max_length=128)] = "UTC"
    roles: dict[str, str] = Field(default_factory=dict)
    client_tags: list[str] = Field(default_factory=list)
    session_properties: dict[str, str] = Field(default_factory=dict, repr=False)
    extra_credentials: dict[str, SecretStr] = Field(default_factory=dict, repr=False)
    # Access is selected at startup; tool input must never change this policy.
    access_mode: Literal["read-only", "full"] = Field(default="read-only", frozen=True)
    request_timeout_seconds: float = Field(default=30, gt=0, le=300, allow_inf_nan=False)
    query_timeout_seconds: int = Field(default=60, ge=1, le=3600)
    max_sql_length: int = Field(default=100_000, ge=1, le=100_000)
    max_rows: int = Field(default=1000, ge=1, le=10000)
    max_result_bytes: int = Field(default=100000, ge=1024, le=1000000)
    max_sessions: int = Field(default=_DEFAULT_SESSION_LIMITS.max_sessions, ge=1, le=1024)
    max_sessions_per_client: int = Field(
        default=_DEFAULT_SESSION_LIMITS.max_sessions_per_client, ge=1, le=1024
    )
    session_idle_ttl_seconds: int = Field(
        default=_DEFAULT_SESSION_LIMITS.idle_ttl_seconds, ge=1, le=86400
    )
    session_max_lifetime_seconds: int = Field(
        default=_DEFAULT_SESSION_LIMITS.max_lifetime_seconds, ge=1, le=604800
    )

    @field_validator(
        "port",
        "request_timeout_seconds",
        "query_timeout_seconds",
        "max_sql_length",
        "max_rows",
        "max_result_bytes",
        "max_sessions",
        "max_sessions_per_client",
        "session_idle_ttl_seconds",
        "session_max_lifetime_seconds",
        mode="before",
    )
    @classmethod
    def reject_boolean_limits(cls, value: object) -> object:
        if isinstance(value, bool):
            raise ValueError("A port or limit must be numeric, not a boolean.")
        return value

    def session_limits(self) -> SessionLimits:
        """Snapshot server-owned limits separately from driver settings."""
        return SessionLimits(
            max_sessions=self.max_sessions,
            max_sessions_per_client=self.max_sessions_per_client,
            idle_ttl_seconds=self.session_idle_ttl_seconds,
            max_lifetime_seconds=self.session_max_lifetime_seconds,
        )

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

    @field_validator("result_encoding")
    @classmethod
    def validate_result_encoding(cls, value: str) -> str:
        codec = {"json+lz4": "lz4.block", "json+zstd": "zstandard"}.get(value)
        if codec is not None:
            try:
                import_module(codec)
            except (ImportError, OSError):
                raise ValueError(
                    f"The codec for {value} is unavailable in this environment."
                ) from None
        return value

    @field_validator("spooling_allowed_origins")
    @classmethod
    def validate_spooling_origins(cls, value: list[str]) -> list[str]:
        origins = [storage_origin(url) for url in value]
        if len(value) > 16 or None in origins or len(set(origins)) != len(value):
            raise ValueError("Use up to 16 distinct HTTPS origins without paths or credentials.")
        return value

    @field_validator("kerberos_principal")
    @classmethod
    def validate_kerberos_principal(cls, value: str | None) -> str | None:
        if value is not None and (len(value) > 1024 or _has_controls(value)):
            raise ValueError("Invalid Kerberos principal.")
        return value

    @field_validator("kerberos_service_name")
    @classmethod
    def validate_service_name(cls, value: str | None) -> str | None:
        if value is not None and not re.fullmatch(r"[A-Za-z0-9._-]{1,256}", value):
            raise ValueError("Use a Kerberos service name without a hostname or realm.")
        return value

    @field_validator("kerberos_hostname_override")
    @classmethod
    def validate_hostname_override(cls, value: str | None) -> str | None:
        return cls.validate_host(value) if value is not None else None

    @field_validator("user", "auth_user", "catalog", "schema_", "source")
    @classmethod
    def validate_header(cls, value: str | None) -> str | None:
        if value is not None and not valid_header_text(value):
            raise ValueError("Use valid HTTP header text without control characters.")
        return value

    @field_validator("timezone")
    @classmethod
    def validate_zone(cls, value: str) -> str:
        return validate_timezone(value)

    @field_validator("session_properties")
    @classmethod
    def validate_properties(cls, value: dict[str, str]) -> dict[str, str]:
        return validate_session_properties(value)

    @field_validator("client_tags")
    @classmethod
    def validate_tags(cls, value: list[str]) -> list[str]:
        if len(value) > _MAX_HEADER_ITEMS:
            raise ValueError("Use at most 32 client tags.")
        if any(
            not tag or len(tag) > 256 or "," in tag or not valid_header_text(tag) for tag in value
        ):
            raise ValueError("Use valid client tags without commas or surrounding whitespace.")
        if len(",".join(value)) > _HEADER_BUDGET:
            raise ValueError("Client tags exceed the 4096-byte header budget.")
        return value

    @field_validator("roles")
    @classmethod
    def validate_roles(cls, value: dict[str, str]) -> dict[str, str]:
        if len(value) > _MAX_HEADER_ITEMS:
            raise ValueError("Use at most 32 role assignments.")
        encoded_length = max(len(value) - 1, 0)
        for catalog, role in value.items():
            if not _valid_pair_key(catalog):
                raise ValueError("Invalid role catalog name.")
            if (
                not role
                or len(role) > 256
                or role.strip() != role
                or _has_controls(role)
                or role.startswith("ROLE{")
            ):
                raise ValueError("Use a plain role name, ALL, or NONE.")
            try:
                selected = role if role in {"ALL", "NONE"} else f"ROLE{{{role}}}"
                encoded_length += len(catalog) + len(quote(selected)) + 1
            except UnicodeError:
                raise ValueError("Invalid role name.") from None
        if encoded_length > _HEADER_BUDGET:
            raise ValueError("Encoded role assignments exceed the 4096-byte header budget.")
        return value

    @field_validator("extra_credentials", mode="before")
    @classmethod
    def validate_extra_credentials(cls, value: object) -> dict[str, SecretStr]:
        # Validate before Pydantic builds error locations containing dynamic
        # input keys; even malformed credentials receive only fixed messages.
        if not isinstance(value, dict) or len(value) > _MAX_HEADER_ITEMS:
            raise ValueError("Use an object with at most 32 extra credentials.")
        result: dict[str, SecretStr] = {}
        encoded_length = 2 * max(len(value) - 1, 0)
        for key, item in value.items():
            if not isinstance(key, str) or not _valid_pair_key(key):
                raise ValueError("Invalid extra credential name.")
            secret = item.get_secret_value() if isinstance(item, SecretStr) else item
            if (
                not isinstance(secret, str)
                or not secret
                or len(secret) > 1024
                or _has_controls(secret)
            ):
                raise ValueError("Extra credential values must be nonempty strings.")
            try:
                encoded_length += len(key) + len(quote_plus(secret)) + 1
            except UnicodeError:
                raise ValueError("Invalid extra credential value.") from None
            result[key] = SecretStr(secret)
        if encoded_length > _HEADER_BUDGET:
            raise ValueError("Encoded extra credentials exceed the 4096-byte header budget.")
        return result

    @field_validator("ca_bundle")
    @classmethod
    def validate_ca_bundle(cls, value: Path | None) -> Path | None:
        if value is not None:
            value = value.expanduser()
            if not value.is_file():
                raise ValueError("ca_bundle must point to an existing CA bundle file")
        return value

    @field_validator("jwt_token")
    @classmethod
    def validate_token(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None and not re.fullmatch(
            r"[A-Za-z0-9._~+/-]+=*", value.get_secret_value()
        ):
            raise ValueError("TRINO_JWT_TOKEN must be a nonempty bearer token without whitespace.")
        return value

    @property
    def effective_auth_mode(self) -> AuthMode:
        if self.auth_mode is not None:
            return self.auth_mode
        return "basic" if self.password is not None else "none"

    @property
    def basic_username(self) -> str:
        return self.auth_user or self.user

    @model_validator(mode="after")
    def validate_authentication(self) -> Settings:
        mode = self.effective_auth_mode
        if mode != "oauth2" and self.oauth2_open_browser:
            raise ValueError("TRINO_OAUTH2_OPEN_BROWSER requires TRINO_AUTH_MODE=oauth2.")
        if mode not in {"kerberos", "gssapi"} and (
            self.kerberos_principal is not None
            or self.kerberos_service_name is not None
            or self.kerberos_hostname_override is not None
            or self.kerberos_mutual_authentication is not None
            or self.kerberos_force_preemptive
            or self.kerberos_delegate
        ):
            raise ValueError(
                "TRINO_KERBEROS_* settings require TRINO_AUTH_MODE=kerberos or gssapi."
            )
        if mode != "basic" and (self.auth_user is not None or self.password is not None):
            raise ValueError(
                "TRINO_AUTH_USER and TRINO_PASSWORD are only valid for Basic authentication."
            )
        if mode != "jwt" and self.jwt_token is not None:
            raise ValueError("TRINO_JWT_TOKEN requires TRINO_AUTH_MODE=jwt.")
        if mode != "certificate" and (self.client_cert is not None or self.client_key is not None):
            raise ValueError(
                "TRINO_CLIENT_CERT and TRINO_CLIENT_KEY require TRINO_AUTH_MODE=certificate."
            )
        if self.http_scheme != "https":
            if mode != "none":
                label = "password" if mode == "basic" else mode
                raise ValueError(f"{label} authentication requires HTTPS")
            if self.extra_credentials:
                raise ValueError("extra credentials require HTTPS")
            if self.ca_bundle is not None:
                raise ValueError("a CA bundle requires HTTPS")
        if mode == "basic":
            if self.password is None:
                raise ValueError("Basic authentication requires TRINO_PASSWORD.")
            if ":" in self.basic_username:
                raise ValueError("The Basic username must not contain a colon.")
            try:
                self.password.get_secret_value().encode("latin-1")
            except UnicodeError:
                raise ValueError(
                    "TRINO_PASSWORD must be encodable by Basic authentication."
                ) from None
        elif mode == "jwt" and self.jwt_token is None:
            raise ValueError("JWT authentication requires TRINO_JWT_TOKEN.")
        elif mode == "certificate":
            if self.client_cert is None or self.client_key is None:
                raise ValueError(
                    "Certificate authentication requires TRINO_CLIENT_CERT and TRINO_CLIENT_KEY."
                )
            try:
                ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT).load_cert_chain(
                    self.client_cert.expanduser(), self.client_key.expanduser(), password=""
                )
            except (OSError, ValueError, RuntimeError):
                raise ValueError(
                    "TRINO_CLIENT_CERT and TRINO_CLIENT_KEY must be accessible PEM files "
                    "with a matching, unencrypted private key."
                ) from None
        return self

    def _authentication(self, host: str) -> Authentication | None:
        """Create a fresh adapter from the selected, validated settings."""
        mode = self.effective_auth_mode
        match mode:
            case "basic":
                assert self.password is not None
                return BasicAuthentication(self.basic_username, self.password.get_secret_value())
            case "jwt":
                assert self.jwt_token is not None
                return JWTAuthentication(self.jwt_token.get_secret_value())
            case "certificate":
                assert self.client_cert is not None and self.client_key is not None
                return CertificateAuthentication(
                    str(self.client_cert.expanduser()), str(self.client_key.expanduser())
                )
            case "oauth2":
                return OAuth2Flow(
                    f"{self.http_scheme}://{host}:{self.port}",
                    open_browser=self.oauth2_open_browser,
                    timeout=self.request_timeout_seconds,
                )
            case "kerberos" | "gssapi":
                driver = KerberosAuthentication if mode == "kerberos" else GSSAPIAuthentication
                # Trino 484 authenticates the ticket but does not emit a final Negotiate token.
                mutual = {
                    "required": driver.MUTUAL_REQUIRED,
                    "optional": driver.MUTUAL_OPTIONAL,
                    "disabled": driver.MUTUAL_DISABLED,
                }[self.kerberos_mutual_authentication or "optional"]
                service = self.kerberos_service_name or "HTTP"
                hostname = self.kerberos_hostname_override or self.host
                return NegotiateAuth(
                    mode,
                    driver(
                        service_name=service,
                        mutual_authentication=mutual,
                        force_preemptive=self.kerberos_force_preemptive,
                        hostname_override=(
                            hostname if mode == "gssapi" else self.kerberos_hostname_override
                        ),
                        principal=self.kerberos_principal,
                        delegate=self.kerberos_delegate,
                        ca_bundle=str(self.ca_bundle) if self.ca_bundle is not None else None,
                    ),
                    f"{self.http_scheme}://{host}:{self.port}",
                    principal=self.kerberos_principal,
                    service=service,
                    hostname=hostname,
                )
            case "none":
                return None

    def redact(self, text: str) -> str:
        """Mask configured secrets, including the driver's URL-encoded header values."""
        secrets = list(self.extra_credentials.values())
        variants: set[str] = set()
        if self.jwt_token is not None:
            secrets.append(self.jwt_token)
        if self.password is not None:
            secrets.append(self.password)
            with suppress(UnicodeError):
                pair = f"{self.basic_username}:{self.password.get_secret_value()}"
                variants.add(b64encode(pair.encode("latin-1")).decode("ascii"))
        if self.kerberos_principal is not None:
            secrets.append(SecretStr(self.kerberos_principal))
        for path in (self.client_cert, self.client_key):
            if path is not None:
                with suppress(RuntimeError):
                    variants.add(str(path.expanduser()))
        for value in secrets:
            raw = value.get_secret_value()
            if raw:
                variants.add(raw)
                with suppress(UnicodeError):
                    variants.update((quote(raw), quote_plus(raw)))
        if not variants:
            return text
        pattern = "|".join(re.escape(value) for value in sorted(variants, key=len, reverse=True))
        return re.sub(pattern, "[redacted]", text)

    def connection_kwargs(
        self, *, session_properties: dict[str, str] | None = None
    ) -> dict[str, Any]:
        """Build arguments for an isolated ``trino.dbapi.connect`` call."""
        properties = validate_session_properties(
            {**self.session_properties, **(session_properties or {})}
        )
        host = f"[{self.host}]" if ":" in self.host else self.host
        kwargs = {
            "host": host,
            "port": self.port,
            "user": self.user,
            "catalog": self.catalog,
            "schema": self.schema_,
            "http_scheme": self.http_scheme,
            "auth": self._authentication(host),
            "verify": str(self.ca_bundle) if self.ca_bundle is not None else True,
            "request_timeout": self.request_timeout_seconds,
            "session_properties": {
                **properties,
                "query_max_run_time": f"{self.query_timeout_seconds}s",
            },
            "source": self.source,
            "roles": dict(self.roles),
            "client_tags": list(self.client_tags),
            "extra_credential": [
                (key, value.get_secret_value()) for key, value in self.extra_credentials.items()
            ],
            "max_attempts": 1,
            "timezone": self.timezone,
            # Keep protocol values until our type-aware JSON conversion; Python
            # date/datetime cannot represent Trino's full range or precision.
            "legacy_primitive_types": True,
            "encoding": None if self.result_encoding == "direct" else self.result_encoding,
        }

        if self.effective_auth_mode in {"oauth2", "kerberos", "gssapi"}:
            # 484 supports EXECUTE IMMEDIATE; avoid the driver's legacy probe,
            # whose fallback warning could contain authentication diagnostics.
            kwargs["legacy_prepared_statements"] = False
        return kwargs

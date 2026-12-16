"""Owner-scoped Trino connections and validated initial session context."""

from __future__ import annotations

import re
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from secrets import token_urlsafe
from threading import Lock
from typing import Annotated, TypedDict
from urllib.parse import quote
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, field_validator

from just_another_mcp_trino.client import ConnectedTrino, ExecutionError, TrinoClient

SessionId = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{43}$", min_length=43, max_length=43)]
_PROPERTY_NAME = re.compile(r"[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)*")
_RESERVED_PROPERTIES = frozenset({"query_max_run_time", "time_zone_id"})
_UNKNOWN = "Unknown or unavailable session_id."


class _ConnectionOptions(TypedDict, total=False):
    catalog: str
    schema: str
    timezone: str
    session_properties: dict[str, str]


class SessionContext(BaseModel):
    """Initial client-side context; Trino validates semantic values on the first query."""

    model_config = ConfigDict(strict=True, extra="forbid", frozen=True, hide_input_in_errors=True)

    catalog: Annotated[str, Field(min_length=1, max_length=256)] | None = None
    schema_: Annotated[str, Field(min_length=1, max_length=256)] | None = Field(
        default=None, alias="schema"
    )
    timezone: Annotated[str, Field(min_length=1, max_length=128)] | None = None
    session_properties: Annotated[dict[str, str], Field(max_length=32)] | None = Field(
        default=None, repr=False
    )

    @field_validator("catalog", "schema_")
    @classmethod
    def validate_header_name(cls, value: str | None) -> str | None:
        if value is not None and (
            value.strip() != value
            or any(not (32 <= ord(char) <= 255) or 127 <= ord(char) <= 159 for char in value)
        ):
            raise ValueError("Catalog and schema must be valid HTTP header text.")
        return value

    @field_validator("timezone")
    @classmethod
    def validate_timezone(cls, value: str | None) -> str | None:
        if value is not None:
            try:
                ZoneInfo(value)
            except (ZoneInfoNotFoundError, ValueError, UnicodeError):
                raise ValueError("Timezone must be an available IANA zone.") from None
        return value

    @field_validator("session_properties")
    @classmethod
    def validate_properties(cls, value: dict[str, str] | None) -> dict[str, str] | None:
        if value is None:
            return None
        encoded_length = 0
        for key, item in value.items():
            if len(key) > 256 or _PROPERTY_NAME.fullmatch(key) is None:
                raise ValueError("Invalid session property name.")
            if key.lower() in _RESERVED_PROPERTIES:
                raise ValueError("Use the configured query timeout and the timezone argument.")
            if len(item) > 1024 or any(ord(char) < 32 or 127 <= ord(char) <= 159 for char in item):
                raise ValueError("Invalid session property value.")
            try:
                encoded_length += len(key) + len(quote(item)) + 2
            except UnicodeError:
                raise ValueError("Invalid session property value.") from None
        if encoded_length > 4096:
            raise ValueError("Encoded session properties exceed the 4096-byte budget.")
        return value

    def connection_options(self) -> _ConnectionOptions:
        # A frozen model's dict remains mutable. Validate and copy before the
        # options leave this boundary, independently of the caller's dict.
        context = SessionContext.model_validate(self.model_dump(by_alias=True))
        options: _ConnectionOptions = {}
        if context.catalog is not None:
            options["catalog"] = context.catalog
        if context.schema_ is not None:
            options["schema"] = context.schema_
        if context.timezone is not None:
            options["timezone"] = context.timezone
        if context.session_properties is not None:
            options["session_properties"] = context.session_properties
        return options


class SessionError(ExecutionError):
    """A safe, local diagnostic for an unavailable session."""


@dataclass(eq=False, slots=True, repr=False)
class _Session:
    owner: object
    connection: ConnectedTrino
    lock: Lock = field(default_factory=Lock)


class SessionManager:
    """Keep authorizations and DBAPI state bound to the peer that opened them."""

    def __init__(self, client: TrinoClient) -> None:
        self._client = client
        self._sessions: dict[str, _Session] = {}
        self._lock = Lock()

    def open(self, owner: object, context: SessionContext | None = None) -> str:
        if owner is None:
            raise SessionError("An active MCP client is required for managed sessions.")
        options = context.connection_options() if context is not None else {}
        entry = _Session(owner, self._client.connect(**options))
        with self._lock:
            session_id = token_urlsafe(32)
            while session_id in self._sessions:
                session_id = token_urlsafe(32)
            self._sessions[session_id] = entry
        return session_id

    def _lookup(self, owner: object, session_id: str) -> _Session:
        with self._lock:
            entry = self._sessions.get(session_id)
            if entry is None or entry.owner is not owner:
                raise SessionError(_UNKNOWN)
            return entry

    @contextmanager
    def connection(self, owner: object, session_id: str) -> Iterator[ConnectedTrino]:
        entry = self._lookup(owner, session_id)
        with entry.lock:
            if self._lookup(owner, session_id) is not entry:
                raise SessionError(_UNKNOWN)
            yield entry.connection

    def close(self, owner: object, session_id: str) -> None:
        entry = self._lookup(owner, session_id)
        with entry.lock:
            with self._lock:
                if self._sessions.get(session_id) is not entry:
                    raise SessionError(_UNKNOWN)
                del self._sessions[session_id]
            try:
                entry.connection.close()
            except Exception:
                raise SessionError(
                    "The session was invalidated, but connection cleanup failed."
                ) from None

    def close_owner(self, owner: object) -> None:
        """Invalidate the peer's handles and close its idle driver resources on EOF."""
        with self._lock:
            owned = [key for key, entry in self._sessions.items() if entry.owner is owner]
            entries = [self._sessions.pop(key) for key in owned]
        for entry in entries:
            with entry.lock, suppress(Exception):
                entry.connection.close()

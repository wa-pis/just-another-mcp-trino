"""Owner-scoped Trino connections and validated initial session context."""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from functools import partial
from secrets import token_urlsafe
from threading import Event, Lock
from time import monotonic
from typing import Annotated, TypedDict

from pydantic import BaseModel, ConfigDict, Field, field_validator

from just_another_mcp_trino.cancellation import StatementCancellation
from just_another_mcp_trino.client import (
    ConnectedTrino,
    ExecutionError,
    SessionConnectionError,
    TrinoClient,
)
from just_another_mcp_trino.config import (
    SessionLimits,
    valid_header_text,
    validate_session_properties,
    validate_timezone,
)
from just_another_mcp_trino.deadline import (
    QueryDeadlineExceeded,
    RequestDeadline,
    RequestDeadlineExceeded,
)

SessionId = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{43}$", min_length=43, max_length=43)]
_UNKNOWN = "Unknown or unavailable session_id."
_BUSY = "This Trino session is busy; wait for its current operation to finish."
_CLEANUP_FAILED = "The session was invalidated, but connection cleanup failed."
_LOG = logging.getLogger(__name__)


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
        if value is not None and not valid_header_text(value):
            raise ValueError("Catalog and schema must be valid HTTP header text.")
        return value

    @field_validator("timezone")
    @classmethod
    def validate_zone(cls, value: str | None) -> str | None:
        return validate_timezone(value) if value is not None else None

    @field_validator("session_properties")
    @classmethod
    def validate_properties(cls, value: dict[str, str] | None) -> dict[str, str] | None:
        return validate_session_properties(value) if value is not None else None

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
    connection: ConnectedTrino | None = None
    opened_at: float = 0.0
    idle_since: float = 0.0
    busy: bool = False
    retired: bool = False
    stop: Event | StatementCancellation | None = None


class SessionManager:
    """One active lease per handle, with bounded local reservations and expiry."""

    def __init__(
        self,
        client: TrinoClient,
        *,
        limits: SessionLimits | None = None,
        clock: Callable[[], float] = monotonic,
    ) -> None:
        self._client = client
        self._limits = limits if limits is not None else SessionLimits()
        self._clock = clock
        self._sessions: dict[str, _Session] = {}
        # Protect registry transitions only. Connect, SQL and close run outside
        # this lock, and no caller waits on a busy lease.
        self._lock = Lock()

    def open(
        self,
        owner: object,
        context: SessionContext | None = None,
        *,
        deadline: RequestDeadline | None = None,
    ) -> str:
        if owner is None:
            raise SessionError("An active MCP client is required for managed sessions.")
        options = context.connection_options() if context is not None else {}
        self.expire_idle(owner, deadline=deadline)
        if deadline is not None:
            deadline.check()
        with self._lock:
            if len(self._sessions) >= self._limits.max_sessions:
                raise SessionError("The server's managed session limit is reached.")
            owned = sum(entry.owner is owner for entry in self._sessions.values())
            if owned >= self._limits.max_sessions_per_client:
                raise SessionError("This MCP client's managed session limit is reached.")
            session_id = token_urlsafe(32)
            while session_id in self._sessions:
                session_id = token_urlsafe(32)
            # Opening and closing resources occupy a slot until they are released.
            entry = self._sessions[session_id] = _Session(owner)

        try:
            resource = self._client.connect(**options)
        except BaseException:
            with self._lock:
                del self._sessions[session_id]
            raise

        if deadline is not None:
            try:
                deadline.check()
            except (QueryDeadlineExceeded, RequestDeadlineExceeded):
                with self._lock:
                    entry.retired = True
                self._dispose_background(session_id, resource, deadline=deadline)
                raise

        with self._lock:
            entry.connection = resource
            if not entry.retired:
                entry.opened_at = entry.idle_since = self._clock()
                return session_id
            # The MCP owner left while the resource was opening.
            self._retire(entry)
        self._dispose_background(session_id, resource)
        raise SessionError("The MCP client disconnected while opening its Trino session.")

    def _expired(self, entry: _Session, now: float) -> bool:
        return now - entry.opened_at >= self._limits.max_lifetime_seconds or (
            not entry.busy and now - entry.idle_since >= self._limits.idle_ttl_seconds
        )

    @staticmethod
    def _retire(entry: _Session) -> ConnectedTrino | None:
        """Invalidate the handle and claim cleanup once no lease is using it."""
        entry.retired = True
        if entry.busy:
            return None
        connection, entry.connection = entry.connection, None
        return connection

    def _dispose(
        self,
        session_id: str,
        resource: ConnectedTrino,
        *,
        deadline: RequestDeadline | None = None,
    ) -> None:
        try:
            if deadline is None:
                resource.close()
            else:
                resource.close(deadline=deadline)
        except ExecutionError as error:
            raise SessionError(
                str(error),
                query_id=error.query_id,
                error_name=error.error_name,
                error_code=error.error_code,
                outcome=error.outcome,
            ) from None
        except Exception:
            raise SessionError(_CLEANUP_FAILED) from None
        finally:
            with self._lock:
                del self._sessions[session_id]

    def _dispose_background(
        self,
        session_id: str,
        resource: ConnectedTrino,
        *,
        deadline: RequestDeadline | None = None,
    ) -> None:
        try:
            self._dispose(session_id, resource, deadline=deadline)
        except SessionError as error:
            if error.outcome == "outcome_unknown":
                _LOG.warning("Closed a Trino session without confirming the transaction outcome.")
            else:
                _LOG.warning("Failed to clean up an invalidated Trino session.")

    def _claim(
        self,
        owner: object,
        session_id: str,
        *,
        closing: bool = False,
        stop: Event | StatementCancellation | None = None,
    ) -> tuple[_Session, ConnectedTrino]:
        with self._lock:
            entry = self._sessions.get(session_id)
            if (
                entry is None
                or entry.owner is not owner
                or entry.connection is None
                or entry.retired
            ):
                raise SessionError(_UNKNOWN)
            connection = entry.connection
            if self._expired(entry, self._clock()):
                expired = self._retire(entry)
            else:
                if entry.busy:
                    raise SessionError(_BUSY)
                if closing:
                    self._retire(entry)
                else:
                    entry.busy = True
                    entry.stop = stop
                return entry, connection
        if expired is not None:
            self._dispose_background(session_id, expired)
        raise SessionError(_UNKNOWN)

    @contextmanager
    def connection(
        self, owner: object, session_id: str, *, stop: Event | StatementCancellation | None = None
    ) -> Iterator[ConnectedTrino]:
        entry, connection = self._claim(owner, session_id, stop=stop)
        try:
            yield connection
        except SessionConnectionError:
            with self._lock:
                entry.retired = True
            raise
        finally:
            with self._lock:
                entry.busy = False
                entry.stop = None
                entry.idle_since = self._clock()
                retired = (
                    self._retire(entry)
                    if (
                        entry.retired
                        or (stop is not None and stop.is_set())
                        or self._expired(entry, entry.idle_since)
                    )
                    else None
                )
            if retired is not None:
                self._dispose_background(session_id, retired)

    def close(
        self, owner: object, session_id: str, *, deadline: RequestDeadline | None = None
    ) -> None:
        if deadline is not None:
            deadline.check()
        _, connection = self._claim(owner, session_id, closing=True)
        self._dispose(session_id, connection, deadline=deadline)

    def retire_owned(
        self, owner: object, *, expired_only: bool, deadline: RequestDeadline | None = None
    ) -> list[Callable[[], None]]:
        """Retire matching handles and return one cleanup call per released connection."""
        with self._lock:
            now = self._clock()
            closing = []
            for key, entry in self._sessions.items():
                if entry.owner is not owner or entry.retired:
                    continue
                if expired_only and (entry.connection is None or not self._expired(entry, now)):
                    continue
                if not expired_only and entry.stop is not None:
                    entry.stop.set()
                if (resource := self._retire(entry)) is not None:
                    closing.append((key, resource))
        return [
            partial(self._dispose_background, key, resource, deadline=deadline)
            for key, resource in closing
        ]

    def expire_idle(self, owner: object, *, deadline: RequestDeadline | None = None) -> None:
        """Release idle expired sessions and retire overdue leases on completion."""
        for dispose in self.retire_owned(owner, expired_only=True, deadline=deadline):
            dispose()

    def close_owner(self, owner: object) -> None:
        """Close idle resources, or ask the worker to stop and release its lease."""
        for dispose in self.retire_owned(owner, expired_only=False):
            dispose()

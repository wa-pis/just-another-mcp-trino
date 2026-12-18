"""Monotonic deadlines shared by statement execution and its HTTP steps."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from math import isfinite
from time import monotonic

_Clock = Callable[[], float]


class QueryDeadlineExceeded(RuntimeError):
    """The statement exhausted its total time budget."""


class RequestDeadlineExceeded(RuntimeError):
    """The current HTTP operation exhausted its time budget."""


def _expires_after(seconds: float, clock: _Clock) -> float:
    if not isfinite(seconds) or seconds < 0:
        raise ValueError("A deadline duration must be finite and non-negative.")
    expires_at = clock() + seconds
    if not isfinite(expires_at):
        raise ValueError("A deadline must expire at a finite clock value.")
    return expires_at


@dataclass(frozen=True, slots=True)
class StatementDeadline:
    """One absolute budget spanning the execution and consumption of a SQL result."""

    expires_at: float
    _clock: _Clock = field(default=monotonic, repr=False, compare=False)

    @classmethod
    def after(cls, seconds: float, *, clock: _Clock = monotonic) -> StatementDeadline:
        return cls(_expires_after(seconds, clock), clock)

    def remaining(self) -> float:
        seconds = self.expires_at - self._clock()
        if not seconds > 0:
            raise QueryDeadlineExceeded("Trino query deadline exceeded.")
        return seconds

    def check(self) -> None:
        self.remaining()


@dataclass(frozen=True, slots=True)
class RequestDeadline:
    """A budget for a request, including redirects and authentication exchanges."""

    expires_at: float
    _clock: _Clock = field(default=monotonic, repr=False, compare=False)
    _query_limited: bool = field(default=False, repr=False)

    @classmethod
    def after(
        cls,
        seconds: float,
        *,
        statement: StatementDeadline | None = None,
        clock: _Clock | None = None,
    ) -> RequestDeadline:
        if clock is None:
            clock = statement._clock if statement is not None else monotonic
        expires_at = _expires_after(seconds, clock)
        if statement is not None and statement.expires_at <= expires_at:
            return cls(statement.expires_at, clock, _query_limited=True)
        return cls(expires_at, clock)

    def remaining(self) -> float:
        seconds = self.expires_at - self._clock()
        if not seconds > 0:
            raise self.timeout_error()
        return seconds

    def check(self) -> None:
        self.remaining()

    def timeout_error(self) -> QueryDeadlineExceeded | RequestDeadlineExceeded:
        """Classify a socket timeout capped by this effective budget."""
        if self._query_limited:
            return QueryDeadlineExceeded("Trino query deadline exceeded.")
        return RequestDeadlineExceeded("Trino HTTP request deadline exceeded.")

"""Small public HTTP-session extensions for missing Trino 484 capabilities.

Use one instance per connection. The official driver remains responsible for
authentication, TLS, requests, result pages, and its supported session headers.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from re import fullmatch
from threading import Event, RLock
from time import monotonic
from typing import Any
from urllib.parse import unquote, unquote_plus, urlsplit

from requests import PreparedRequest, Request, Response, Session
from requests.auth import AuthBase
from trino.exceptions import TrinoAuthError

from just_another_mcp_trino.cancellation import CancellationTarget, StatementCancellation
from just_another_mcp_trino.deadline import (
    QueryDeadlineExceeded,
    RequestDeadline,
    RequestDeadlineExceeded,
    StatementDeadline,
)
from just_another_mcp_trino.deadline_http import DeadlineHTTPAdapter
from just_another_mcp_trino.execution_metadata import ExecutionMetadataTracker
from just_another_mcp_trino.http_origin import HttpOrigin
from just_another_mcp_trino.http_origin import http_origin as _origin
from just_another_mcp_trino.result_protocol import (
    ResultEncodingError,
    checked_result_payload,
    result_context,
)
from just_another_mcp_trino.spool_transport import ENCODING_HEADER, SpooledResults

_PATH = "X-Trino-Path"
_SET_PATH = "X-Trino-Set-Path"
_CAPABILITIES = "X-Trino-Client-Capabilities"
_EXTRA_CREDENTIAL = "X-Trino-Extra-Credential"
_ROLE = "X-Trino-Role"
_SET_ROLE = "X-Trino-Set-Role"
_ORIGINAL_USER = "X-Trino-Original-User"
_ORIGINAL_ROLES = "X-Trino-Original-Roles"
_SET_ORIGINAL_ROLES = "X-Trino-Set-Original-Roles"
_SET_AUTHORIZATION_USER = "X-Trino-Set-Authorization-User"
_RESET_AUTHORIZATION_USER = "X-Trino-Reset-Authorization-User"
_SET_SESSION = "X-Trino-Set-Session"
_CLEAR_SESSION = "X-Trino-Clear-Session"
_PREPARED = "X-Trino-Prepared-Statement"
_ADDED_PREPARE = "X-Trino-Added-Prepare"
_DEALLOCATED_PREPARE = "X-Trino-Deallocated-Prepare"
_TRANSACTION = "X-Trino-Transaction-Id"
_STARTED_TRANSACTION = "X-Trino-Started-Transaction-Id"
_CLEAR_TRANSACTION = "X-Trino-Clear-Transaction-Id"
_CLEANUP_BUDGET_SECONDS = 5.0
_LOG = logging.getLogger(__name__)
_CANCEL_HEADERS = ("Authorization", "X-Trino-User", _ORIGINAL_USER)
_SESSION_UPDATES = (
    _SET_PATH,
    _SET_ROLE,
    _SET_ORIGINAL_ROLES,
    _SET_AUTHORIZATION_USER,
    _RESET_AUTHORIZATION_USER,
    _SET_SESSION,
    _CLEAR_SESSION,
    _ADDED_PREPARE,
    _DEALLOCATED_PREPARE,
    _STARTED_TRANSACTION,
    _CLEAR_TRANSACTION,
    "X-Trino-Set-Catalog",
    "X-Trino-Set-Schema",
)


def _validate_path(value: str | None) -> None:
    if value is not None and (
        not isinstance(value, str) or any(ord(char) < 32 or ord(char) == 127 for char in value)
    ):
        raise ValueError("SQL path must be header text without control characters.")


def _capabilities(value: str | bytes) -> list[str]:
    text = value.decode("ascii") if isinstance(value, bytes) else value
    return [item.strip() for item in text.split(",") if item.strip()]


def _set_path_header(request: PreparedRequest, path: str | None) -> None:
    if path is None:
        request.headers.pop(_PATH, None)
    else:
        request.headers[_PATH] = path


class _CoordinatorSession(Session):
    def __init__(self, coordinator_url: str) -> None:
        super().__init__()
        origin = _origin(coordinator_url)
        parts = urlsplit(coordinator_url)
        if origin is None or parts.path not in {"", "/"} or parts.query or parts.fragment:
            raise ValueError("coordinator_url must be an absolute HTTP or HTTPS origin.")
        self._coordinator_origin = origin

    def _is_statement(self, url: str | None) -> bool:
        if _origin(url) != self._coordinator_origin:
            return False
        path = urlsplit(url or "").path
        return path == "/v1/statement" or path.startswith("/v1/statement/")


class SqlPathSession(_CoordinatorSession):
    """Preserve SQL path through the driver's public http_session extension.

    PATH is announced only on statement requests to the configured coordinator.
    Path text remains opaque, including quoted names, commas and empty updates.
    Callers still serialize operations on a connection and configure this
    session's verify/auth settings through the supported requests interface.
    """

    def __init__(self, coordinator_url: str, *, sql_path: str | None = None) -> None:
        super().__init__(coordinator_url)
        _validate_path(sql_path)
        self._sql_path = sql_path
        self._path_lock = RLock()
        self.hooks["response"].append(self._capture_sql_path)

    @property
    def sql_path(self) -> str | None:
        """Return the last confirmed SQL path, not another connection's state."""
        with self._path_lock:
            return self._sql_path

    def send(self, request: PreparedRequest, **kwargs: Any) -> Response:
        if self._is_statement(request.url):
            _set_path_header(request, self.sql_path)
            capabilities = _capabilities(request.headers.get(_CAPABILITIES, ""))
            if "PATH" not in capabilities:
                capabilities.append("PATH")
            request.headers[_CAPABILITIES] = ",".join(capabilities)
        return super().send(request, **kwargs)

    def rebuild_auth(self, prepared_request: PreparedRequest, response: Response) -> None:
        super().rebuild_auth(prepared_request, response)
        if not self._is_statement(prepared_request.url):
            prepared_request.headers.pop(_EXTRA_CREDENTIAL, None)
        if self._is_statement(response.request.url) and not self._is_statement(
            prepared_request.url
        ):
            # requests copies custom headers when following redirects. Do not
            # leak adapter state to an OAuth or spooled-storage destination.
            prepared_request.headers.pop(_PATH, None)
            capabilities = [
                value
                for value in _capabilities(prepared_request.headers.get(_CAPABILITIES, ""))
                if value != "PATH"
            ]
            if capabilities:
                prepared_request.headers[_CAPABILITIES] = ",".join(capabilities)
            else:
                prepared_request.headers.pop(_CAPABILITIES, None)

    def _capture_sql_path(self, response: Response, **kwargs: Any) -> Response:
        if (
            response.status_code != 200
            or not self._is_statement(response.url)
            or _SET_PATH not in response.headers
        ):
            return response
        # The driver applies session updates only after successful JSON parsing
        # and QueryError handling. Match that ordering for this missing header.
        try:
            payload = response.json()
        except ValueError:
            return response
        if not isinstance(payload, dict) or payload.get("error") is not None:
            return response
        path = response.headers[_SET_PATH]
        _validate_path(path)
        with self._path_lock:
            self._sql_path = path
        return response

    def close(self) -> None:
        with self._path_lock:
            self._sql_path = None
        super().close()


def _header_text(value: str, *, allow_empty: bool = False) -> str:
    if (
        (not value and not allow_empty)
        or value != value.lstrip()
        or any(ord(char) < 32 or ord(char) == 127 or ord(char) > 255 for char in value)
    ):
        raise ResultEncodingError("Invalid managed session response header.")
    return value


def _selected_role(value: str) -> str:
    # Trino 484 emits a SelectedRole object directly. The Java client also
    # accepts URL-encoded response values, but sends Original-Roles as raw text.
    for role in (value, unquote_plus(value)):
        if role in {"ALL", "NONE"} or (
            role.startswith("ROLE{") and role.endswith("}") and len(role) > 6
        ):
            return _header_text(role)
    raise ResultEncodingError("Invalid managed session role response header.")


@dataclass(slots=True)
class _SessionUpdate:
    query_id: str
    headers: dict[str, str] = field(default_factory=dict)
    assignments: dict[str, dict[str, str]] = field(default_factory=dict)
    cleared: dict[str, None] = field(default_factory=dict)
    deallocated: dict[str, None] = field(default_factory=dict)

    def add(self, headers: dict[str, str]) -> None:
        for name, value in headers.items():
            _header_text(value, allow_empty=name == _SET_PATH)
            if name in {_SET_SESSION, _SET_ROLE, _ADDED_PREPARE}:
                assignments = self.assignments.setdefault(name, {})
                for item in value.split(","):
                    key, separator, encoded = item.strip().partition("=")
                    if not separator or not key or key.strip() != key:
                        raise ResultEncodingError("Invalid managed session response header.")
                    if name == _SET_ROLE:
                        _selected_role(encoded)
                    if name == _ADDED_PREPARE:
                        # The coordinator encodes both parts. Keep the opaque
                        # encoded name and payload (possibly compressed) for
                        # the driver and the corresponding removal header.
                        _header_text(encoded)
                    assignments[key] = encoded
            elif name == _CLEAR_SESSION:
                for item in value.split(","):
                    self.cleared[_header_text(item.strip())] = None
            elif name == _DEALLOCATED_PREPARE:
                for item in value.split(","):
                    self.deallocated[_header_text(item.strip())] = None
            elif name == _SET_ORIGINAL_ROLES:
                # Trino 484 collapses the original system roles to one
                # selected role (NONE, an explicit role, or ALL).
                self.headers[name] = _selected_role(value)
            elif name == _RESET_AUTHORIZATION_USER:
                # The Python driver resets on mere presence; Java checks true.
                if value.lower() == "true":
                    self.headers[name] = "true"
            elif name == _STARTED_TRANSACTION:
                if (
                    not fullmatch(r"[A-Za-z0-9-]{1,128}", value)
                    or value.lower() == "none"
                    or self.headers.get(name, value) != value
                ):
                    raise ResultEncodingError("Invalid managed transaction response.")
                self.headers[name] = value
            elif name == _CLEAR_TRANSACTION:
                if value.lower() == "true":
                    self.headers[name] = "true"
            else:
                self.headers[name] = value
        if _STARTED_TRANSACTION in self.headers and _CLEAR_TRANSACTION in self.headers:
            raise ResultEncodingError("Conflicting managed transaction response headers.")

    def for_driver(self) -> dict[str, str]:
        headers = {
            name: value
            for name, value in self.headers.items()
            if name
            not in {_SET_PATH, _SET_ORIGINAL_ROLES, _STARTED_TRANSACTION, _CLEAR_TRANSACTION}
        }
        for name, values in self.assignments.items():
            # JDBC applies removals after additions. Skip a cleared property
            # here because the Python driver processes the two headers in the
            # opposite order.
            assignments = ",".join(
                f"{key}={value}"
                for key, value in values.items()
                if name != _SET_SESSION or key not in self.cleared
            )
            if assignments:
                headers[name] = assignments
        if self.cleared:
            headers[_CLEAR_SESSION] = ",".join(self.cleared)
        if self.deallocated:
            headers[_DEALLOCATED_PREPARE] = ",".join(self.deallocated)
        return headers


class _ManagedState:
    # The managed session lease serializes statement requests and connection
    # cleanup. No state is shared by requests belonging to other connections.
    def __init__(self) -> None:
        self.path: str | None = None
        self.original_role: str | None = None
        self.rebound: bool = False
        self.roles: dict[str, str] | None = None
        self.pending: _SessionUpdate | None = None
        self.transaction_id: str | None = None
        self.transaction_uncertain = False

    def apply_to_request(self, request: PreparedRequest) -> None:
        _set_path_header(request, self.path)
        # Header presence tells Trino that this client supports explicit
        # transactions. NONE advertises support without attaching an ID.
        request.headers[_TRANSACTION] = self.transaction_id or "NONE"
        if self.rebound and _ORIGINAL_USER in request.headers and self.original_role is not None:
            request.headers[_ORIGINAL_ROLES] = self.original_role
        else:
            request.headers.pop(_ORIGINAL_ROLES, None)
        if not self.rebound:
            request.headers.pop(_ORIGINAL_USER, None)
        if self.roles is not None:
            # JDBC clears old active roles on SET/RESET AUTHORIZATION; the
            # Python driver's role map can only accumulate SET ROLE entries.
            if self.roles:
                request.headers[_ROLE] = ",".join(f"{k}={v}" for k, v in self.roles.items())
            else:
                request.headers.pop(_ROLE, None)

    def confirm(self, update: _SessionUpdate) -> None:
        headers = update.headers
        if _CLEAR_TRANSACTION in headers:
            self.transaction_id = None
        elif _STARTED_TRANSACTION in headers:
            self.transaction_id = headers[_STARTED_TRANSACTION]
        if _SET_PATH in headers:
            self.path = headers[_SET_PATH]
        if _SET_AUTHORIZATION_USER in headers:
            self.rebound = True
            self.original_role = headers.get(_SET_ORIGINAL_ROLES, self.original_role)
            self.roles = {}
        if _RESET_AUTHORIZATION_USER in headers:
            self.rebound = False
            self.original_role = None
            self.roles = {}
        if self.roles is not None:
            self.roles.update(update.assignments.get(_SET_ROLE, {}))


class _NoImplicitAuth(AuthBase):
    def __call__(self, request: PreparedRequest) -> PreparedRequest:
        # Keep proxy configuration, but do not consult .netrc for initial requests.
        return request


class ResultSession(_CoordinatorSession):
    """Validate direct and negotiated results through the public http_session hook.

    PARAMETRIC_INTERVAL preserves interval qualifiers and fractional precision
    before the driver's raw values reach application codecs. VARIANT_BINARY is
    opt-in with its exact raw wrapper. Direct JSON pages are checked before
    parsing; segmented pages are expanded only after the same lossless
    validation. A managed connection also preserves
    SQL path, original roles and manual transaction SQL state.
    Configure verify/auth through requests and use one instance per connection.
    """

    def __init__(
        self,
        coordinator_url: str,
        *,
        variant_binary: bool = False,
        capture_metadata: bool = False,
        managed_state: bool = False,
        encoding: str | None = None,
        storage_origins: list[str] | None = None,
    ) -> None:
        super().__init__(coordinator_url)
        self._spooled = (
            SpooledResults(encoding, self._coordinator_origin, storage_origins or [])
            if encoding is not None
            else None
        )
        # Basic/JWT replace this via their public driver adapters. None and
        # certificate mode must not acquire a second authentication method.
        self.auth = _NoImplicitAuth()
        self._variant_binary = variant_binary
        self._managed = _ManagedState() if managed_state else None
        self.statement_stop: Event | StatementCancellation | None = None
        self.statement_deadline: StatementDeadline | None = None
        self.statement_request_sent = False
        self.statement_query_id: str | None = None
        self.statement_terminal_id: str | None = None
        self.statement_has_continuation = False
        self.statement_method: str | None = None
        self.statement_http_status: int | None = None
        self.statement_bound_parameters = False
        self.statement_driver_cleanup = False
        self._driver_cleanup_next_uri: str | None = None
        self.statement_timeout: type[QueryDeadlineExceeded | RequestDeadlineExceeded] | None = None
        self._request_deadline: RequestDeadline | None = None
        self._cleanup_deadline: float | None = None
        for scheme in ("http://", "https://"):
            self.mount(scheme, DeadlineHTTPAdapter(lambda: self._request_deadline))
        self.execution_metadata = ExecutionMetadataTracker() if capture_metadata else None
        self.hooks["response"].append(self._validate_response)

    @property
    def request_deadline(self) -> RequestDeadline | None:
        return self._request_deadline

    @property
    def transaction_id(self) -> str | None:
        return self._managed.transaction_id if self._managed is not None else None

    @property
    def transaction_uncertain(self) -> bool:
        return self._managed is not None and self._managed.transaction_uncertain

    def mark_transaction_uncertain(self) -> None:
        if self._managed is not None:
            self._managed.transaction_uncertain = True

    @contextmanager
    def cleanup_budget(self, *, expires_at: float | None = None) -> Iterator[None]:
        """Give cancellation and rollback a separate, bounded opportunity to finish."""
        previous = self._cleanup_deadline
        budget = monotonic() + _CLEANUP_BUDGET_SECONDS
        if expires_at is not None:
            budget = min(budget, expires_at)
        self._cleanup_deadline = min(previous, budget) if previous is not None else budget
        try:
            yield
        finally:
            self._cleanup_deadline = previous

    def reset_statement_progress(self) -> None:
        self.statement_request_sent = False
        self.statement_query_id = None
        self.statement_terminal_id = None
        self.statement_has_continuation = False
        self.statement_method = None
        self.statement_http_status = None
        self.statement_bound_parameters = False
        self.statement_driver_cleanup = False
        self._driver_cleanup_next_uri = None
        self.statement_timeout = None

    def await_independent_cancellation(self) -> None:
        stop = self.statement_stop
        if isinstance(stop, StatementCancellation) and stop.is_set():
            stop.wait_for_delivery(_CLEANUP_BUDGET_SECONDS)

    def send(self, request: PreparedRequest, **kwargs: Any) -> Response:
        previous = self._request_deadline
        if previous is None and (
            self.statement_deadline is not None or self._cleanup_deadline is not None
        ):
            timeout = kwargs.get("timeout")
            seconds = float(timeout) if isinstance(timeout, int | float) else 30.0
            if self._cleanup_deadline is not None:
                seconds = min(seconds, max(0.0, self._cleanup_deadline - monotonic()))
                self._request_deadline = RequestDeadline.after(seconds)
            else:
                self._request_deadline = RequestDeadline.after(
                    seconds, statement=self.statement_deadline
                )
        try:
            if self._cleanup_deadline is None and self.statement_timeout is not None:
                raise self.statement_timeout("A request for this statement timed out.")
            return self._send_scoped(request, **kwargs)
        except (QueryDeadlineExceeded, RequestDeadlineExceeded) as error:
            if self._cleanup_deadline is None and self.statement_deadline is not None:
                # The driver may catch failures from its prepared-statement
                # feature probe. A timed-out execution must not submit more SQL.
                self.statement_timeout = type(error)
            raise
        finally:
            self._request_deadline = previous

    def _send_scoped(self, request: PreparedRequest, **kwargs: Any) -> Response:
        managed = self._managed
        stop = self.statement_stop
        cursor_delete = request.method == "DELETE" and isinstance(stop, StatementCancellation)
        if cursor_delete:
            assert isinstance(stop, StatementCancellation)
            if not stop.claim_cursor_delete(request.url or ""):
                # A stale/untrusted continuation or an independent DELETE owns
                # cancellation. Do not send a duplicate or synthesize success.
                raise StatementStopped()
            kwargs["allow_redirects"] = False
        if self._request_deadline is not None:
            self._request_deadline.check()
        if request.method in {"POST", "GET"}:
            self.check_stopped()
        coordinator_request = _origin(request.url) == self._coordinator_origin
        if not coordinator_request:
            # Fresh nextUri requests and redirects both inherit Session auth
            # and client cert settings unless deliberately scoped here.
            request.headers.pop("Authorization", None)
            kwargs["cert"] = None
        elif isinstance(self.verify, str):
            # An explicit CA bundle takes precedence over ambient CA overrides.
            kwargs["verify"] = self.verify
        if self._is_statement(request.url):
            if self._spooled is None:
                # The driver may advertise codecs even with encoding=None.
                request.headers.pop(ENCODING_HEADER, None)
            else:
                request.headers[ENCODING_HEADER] = self._spooled.encoding
            capabilities = _capabilities(request.headers.get(_CAPABILITIES, ""))
            additions = ["PARAMETRIC_INTERVAL"]
            if self._variant_binary:
                additions.append("VARIANT_BINARY")
            if managed is not None:
                additions.append("PATH")
                managed.apply_to_request(request)
                if request.method in {"POST", "DELETE"}:
                    managed.pending = None
            for capability in additions:
                if capability not in capabilities:
                    capabilities.append(capability)
            request.headers[_CAPABILITIES] = ",".join(capabilities)
        else:
            # Extra credentials are coordinator-only even on stateless connections.
            request.headers.pop(_EXTRA_CREDENTIAL, None)
            if managed is not None:
                self._strip_trino_headers(request)
        if self._cleanup_deadline is None and request.method in {"POST", "GET"}:
            self.statement_driver_cleanup = self._is_driver_cleanup(request)
            if not self.statement_driver_cleanup:
                self.statement_method = request.method
                self.statement_http_status = None
                if request.method == "POST" and self._is_statement(request.url):
                    self.statement_request_sent = True
                    self.statement_query_id = None
                    self.statement_terminal_id = None
                    self.statement_has_continuation = False
        try:
            response = super().send(request, **kwargs)
        except Exception:
            if cursor_delete:
                _log_unconfirmed_cancellation()
            raise
        if cursor_delete and response.status_code != 204:
            _log_unconfirmed_cancellation(response.status_code)
        if self._request_deadline is not None:
            try:
                self._request_deadline.check()
            except (QueryDeadlineExceeded, RequestDeadlineExceeded):
                response.close()
                raise
        # Inspect the final response after requests and authentication hooks
        # have run. The driver's generic HttpError otherwise loses the status.
        if response.status_code == 401 and self._is_statement(response.url):
            response.close()
            raise TrinoAuthError("The Trino coordinator rejected authentication.")
        return response

    def _is_driver_cleanup(self, request: PreparedRequest) -> bool:
        # Legacy DBAPI binding always runs DEALLOCATE in finally, even if the
        # primary EXECUTE lost its response. Track the generated statement's
        # lifetime separately, so its status/ID cannot replace the original.
        if not self.statement_bound_parameters or not self._is_statement(request.url):
            return False
        if request.method == "GET":
            return request.url == self._driver_cleanup_next_uri
        return (
            request.method == "POST"
            and isinstance(request.body, bytes)
            and fullmatch(rb"DEALLOCATE PREPARE st_[0-9a-f]{32}", request.body) is not None
        )

    @staticmethod
    def _strip_trino_headers(request: PreparedRequest) -> None:
        # requests copies custom headers when following redirects. Managed
        # identities and state belong to the configured statement endpoint.
        for name in list(request.headers):
            if name.lower().startswith("x-trino-"):
                del request.headers[name]

    def rebuild_auth(self, prepared_request: PreparedRequest, response: Response) -> None:
        # requests' default rebuild can replace explicitly selected auth from
        # .netrc, even on a same-origin redirect. Use the fixed coordinator.
        if _origin(prepared_request.url) != self._coordinator_origin:
            prepared_request.headers.pop("Authorization", None)
        if not self._is_statement(prepared_request.url):
            prepared_request.headers.pop(_EXTRA_CREDENTIAL, None)
        if self._is_statement(response.request.url) and not self._is_statement(
            prepared_request.url
        ):
            if self._managed is not None:
                self._strip_trino_headers(prepared_request)
                return
            additions = {"PARAMETRIC_INTERVAL"}
            if self._variant_binary:
                additions.add("VARIANT_BINARY")
            capabilities = [
                value
                for value in _capabilities(prepared_request.headers.get(_CAPABILITIES, ""))
                if value not in additions
            ]
            if capabilities:
                prepared_request.headers[_CAPABILITIES] = ",".join(capabilities)
            else:
                prepared_request.headers.pop(_CAPABILITIES, None)

    def _validate_response(self, response: Response, **kwargs: Any) -> Response:
        managed = self._managed
        changes: dict[str, str] = {}
        if managed is not None:
            changes = {
                name: response.headers.pop(name)
                for name in _SESSION_UPDATES
                if name in response.headers
            }
        if not self._is_statement(response.url):
            return response
        response_request = response.request
        tracking = (
            self._cleanup_deadline is None
            and not self.statement_driver_cleanup
            and response_request is not None
            and response_request.method in {"POST", "GET"}
        )
        if tracking:
            # Response hooks run before requests consumes a non-200 body.
            # Store only the status, even if the body is later lost.
            self.statement_http_status = response.status_code
        if response.status_code != 200:
            return response

        payload = checked_result_payload(response, allow_segments=self._spooled is not None)
        if isinstance(payload, dict) and self.statement_driver_cleanup:
            next_uri = payload.get("nextUri")
            self._driver_cleanup_next_uri = next_uri if isinstance(next_uri, str) else None
        if isinstance(payload, dict) and tracking:
            query_id = payload.get("id")
            if isinstance(query_id, str) and query_id:
                if self.statement_method == "GET" and self.statement_query_id not in {
                    None,
                    query_id,
                }:
                    raise ResultEncodingError(
                        "The coordinator returned a different query ID on a result page.",
                        query_id=self.statement_query_id,
                    )
                self.statement_query_id = query_id
                if payload.get("error") and payload.get("nextUri") is not None:
                    raise ResultEncodingError(
                        "A coordinator error was not on a terminal page.", query_id=query_id
                    )
                if _terminal_query_page(payload):
                    self.statement_terminal_id = query_id
                    self.statement_has_continuation = False
                elif isinstance(payload.get("nextUri"), str):
                    self.statement_has_continuation = True
                self._observe_cancellation_target(response, payload, query_id, **kwargs)
        if isinstance(payload, dict) and not payload.get("error"):
            if self._spooled is not None:
                timeout = kwargs.get("timeout")
                response = self._spooled.expand(
                    response,
                    payload,
                    verify=self.verify,
                    timeout=timeout if isinstance(timeout, int | float) else 30.0,
                    request_deadline=self._request_deadline,
                    check_stopped=self._check_spooling_stopped,
                )
            elif ENCODING_HEADER in response.headers:
                query_id, trino_type = result_context(payload)
                raise ResultEncodingError(
                    "Coordinator negotiated a result encoding when direct JSON was requested.",
                    query_id=query_id,
                    trino_type=trino_type,
                )
        if isinstance(payload, dict) and self.execution_metadata is not None:
            self.execution_metadata.observe(payload)
        if managed is not None:
            self._record_managed_response(response, payload, changes, managed)
        return response

    def _observe_cancellation_target(
        self, response: Response, payload: dict[str, Any], query_id: str, **kwargs: Any
    ) -> None:
        stop = self.statement_stop
        request = response.request
        if (
            not isinstance(stop, StatementCancellation)
            or not query_id
            or request is None
            or request.method not in {"POST", "GET"}
        ):
            return
        if request.method == "GET" and stop.query_id not in {None, query_id}:
            return
        uri = payload.get("nextUri")
        if uri is None:
            if _terminal_query_page(payload):
                stop.mark_terminal(query_id)
            return
        if not isinstance(uri, str) or not _safe_cancel_uri(uri, self._coordinator_origin):
            if stop.is_set():
                _log_unconfirmed_cancellation()
            return
        stop.publish(
            CancellationTarget(uri, query_id, self._independent_delete(uri, request, kwargs))
        )

    @staticmethod
    def _independent_delete(
        uri: str, request: PreparedRequest, options: dict[str, Any]
    ) -> Callable[[], None] | None:
        auth = request.headers.get("Authorization", "")
        if auth and (
            not isinstance(auth, str) or auth.partition(" ")[0].lower() not in {"basic", "bearer"}
        ):
            # Never replay a Kerberos/GSSAPI token on a different HTTP
            # request. The cursor's native auth handles its bounded cleanup.
            return None
        headers = {
            name: request.headers[name] for name in _CANCEL_HEADERS if name in request.headers
        }
        verify = options.get("verify", True)
        cert = options.get("cert")
        proxies = dict(options.get("proxies") or {})
        timeout = options.get("timeout")
        seconds = _CLEANUP_BUDGET_SECONDS
        if isinstance(timeout, int | float):
            seconds = min(seconds, timeout)

        def delete() -> None:
            try:
                cancellation = Request("DELETE", uri, headers=headers).prepare()
                deadline = RequestDeadline.after(seconds)
                adapter = DeadlineHTTPAdapter(lambda: deadline)
                try:
                    # An isolated adapter never follows redirects, runs
                    # statement hooks or consumes an untrusted response body.
                    with adapter.send(
                        cancellation, verify=verify, cert=cert, proxies=proxies, stream=True
                    ) as response:
                        if response.status_code != 204:
                            _log_unconfirmed_cancellation(response.status_code)
                finally:
                    adapter.close()
            except Exception:
                # A capability URL, auth value or body can appear in the raw
                # exception. Log only the safe outcome of the attempt.
                _log_unconfirmed_cancellation()

        return delete

    def check_stopped(self) -> None:
        if (
            self._cleanup_deadline is None
            and self.statement_stop is not None
            and self.statement_stop.is_set()
        ):
            raise StatementStopped()

    def _check_spooling_stopped(self) -> None:
        self.check_stopped()

    def _record_managed_response(
        self,
        response: Response,
        payload: Any,
        changes: dict[str, str],
        managed: _ManagedState,
    ) -> None:
        if response.request is None or response.request.method not in {"POST", "GET"}:
            return
        pending = managed.pending
        managed.pending = None
        if not isinstance(payload, dict):
            return
        error = payload.get("error")
        failed = error is not None
        query_id = payload.get("id")
        next_uri = payload.get("nextUri")
        if (
            not isinstance(query_id, str)
            or not query_id
            or not isinstance(payload.get("stats"), dict)
            or not isinstance(payload.get("infoUri"), str)
            or (next_uri is not None and (not isinstance(next_uri, str) or not next_uri.strip()))
            or (pending is not None and pending.query_id != query_id)
        ):
            if not failed and (changes or pending is not None):
                raise ResultEncodingError("Invalid query page for a managed session update.")
            return
        if failed:
            # COMMIT and ROLLBACK request CLEAR before their asynchronous
            # coordinator operation finishes. A failed operation can still
            # dispose its transaction. Respect CLEAR without hiding QueryError
            # or applying other headers from the failed statement.
            native_error = (
                isinstance(error, dict)
                and type(error.get("errorCode")) is int
                and all(
                    isinstance(error.get(key), str) for key in ("errorType", "errorName", "message")
                )
            )
            if (
                native_error
                and next_uri is None
                and (
                    changes.get(_CLEAR_TRANSACTION, "").lower() == "true"
                    or (pending is not None and _CLEAR_TRANSACTION in pending.headers)
                )
            ):
                managed.transaction_id = None
            return
        update = pending or _SessionUpdate(query_id)
        update.add(changes)
        if next_uri is not None:
            managed.pending = update
            return
        # Only pass confirmed native updates to the driver. This keeps its
        # catalog/properties/identity authoritative, without applying changes
        # on a page whose query later fails or is abandoned.
        managed.confirm(update)
        if _RESET_AUTHORIZATION_USER in update.headers:
            self.headers.pop(_ORIGINAL_USER, None)
        if update.deallocated:
            # A fresh DBAPI cursor copies the prior prepared header into
            # requests defaults. If the driver then drops the last name, its
            # next request omits the header and would inherit that stale copy.
            # Driver-owned state still supplies any names that remain.
            self.headers.pop(_PREPARED, None)
        response.headers.update(update.for_driver())

    def close(self) -> None:
        self.statement_stop = None
        self.statement_deadline = None
        if self._spooled is not None:
            self._spooled.close()
        if self._managed is not None:
            self._managed = _ManagedState()
            self.headers.pop(_ORIGINAL_USER, None)
            self.headers.pop(_PREPARED, None)
        super().close()


def _terminal_query_page(payload: dict[str, Any]) -> bool:
    # Result status/counters by themselves do not establish terminal proof.
    if payload.get("nextUri") is not None:
        return False
    error = payload.get("error")
    if error is not None:
        return (
            isinstance(error, dict)
            and type(error.get("errorCode")) is int
            and all(
                isinstance(error.get(key), str) for key in ("errorType", "errorName", "message")
            )
        )
    return isinstance(payload.get("infoUri"), str) and isinstance(payload.get("stats"), dict)


def _safe_cancel_uri(uri: str, coordinator_origin: HttpOrigin) -> bool:
    if _origin(uri) != coordinator_origin or any(char.isspace() or ord(char) < 32 for char in uri):
        return False
    parts = urlsplit(uri)
    path = unquote(parts.path)
    return (
        not parts.fragment
        and not any(char in path for char in ("\\", "\x00"))
        and parts.path.startswith("/v1/statement/")
        and bool(parts.path.removeprefix("/v1/statement/"))
        and not {".", ".."}.intersection(path.split("/"))
    )


def _log_unconfirmed_cancellation(status: int | None = None) -> None:
    if status is None:
        _LOG.warning("Trino did not confirm statement cancellation.")
    else:
        _LOG.warning("Trino did not confirm statement cancellation (HTTP %d).", status)


class StatementStopped(RuntimeError):
    """Stop using a cursor after its owner canceled or its continuation became unusable."""

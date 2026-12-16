"""Small public HTTP-session extensions for missing Trino 484 capabilities.

Use one instance per connection. The official driver remains responsible for
authentication, TLS, requests, result pages, and its supported session headers.
"""

from __future__ import annotations

from threading import RLock
from typing import Any
from urllib.parse import urlsplit

from requests import PreparedRequest, Response, Session

from just_another_mcp_trino.execution_metadata import ExecutionMetadataTracker
from just_another_mcp_trino.result_protocol import validate_result_response

_PATH = "X-Trino-Path"
_SET_PATH = "X-Trino-Set-Path"
_CAPABILITIES = "X-Trino-Client-Capabilities"


def _origin(url: str | None) -> tuple[str, str, int] | None:
    try:
        parts = urlsplit(url or "")
        if (
            parts.scheme not in {"http", "https"}
            or parts.hostname is None
            or parts.username is not None
            or parts.password is not None
        ):
            return None
        hostname = parts.hostname.lower()
        if ":" in hostname:
            address, delimiter, zone = hostname.partition("%")
            if delimiter and zone.startswith("25"):
                # RFC 6874 encodes only the IPv6 zone delimiter as %25.
                # requests performs this encoding on prepared URLs, while the
                # configured origin may contain the raw % interface delimiter.
                hostname = f"{address}%{zone[2:]}"
        return (
            parts.scheme,
            hostname,
            parts.port or (443 if parts.scheme == "https" else 80),
        )
    except ValueError:
        return None


def _validate_path(value: str | None) -> None:
    if value is not None and (
        not isinstance(value, str) or any(ord(char) < 32 or ord(char) == 127 for char in value)
    ):
        raise ValueError("SQL path must be header text without control characters.")


def _capabilities(value: str | bytes) -> list[str]:
    text = value.decode("ascii") if isinstance(value, bytes) else value
    return [item.strip() for item in text.split(",") if item.strip()]


class SqlPathSession(Session):
    """Preserve SQL path through the driver's public http_session extension.

    PATH is announced only on statement requests to the configured coordinator.
    Path text remains opaque, including quoted names, commas and empty updates.
    Callers still serialize operations on a connection and configure this
    session's verify/auth settings through the supported requests interface.
    """

    def __init__(self, coordinator_url: str, *, sql_path: str | None = None) -> None:
        super().__init__()
        origin = _origin(coordinator_url)
        parts = urlsplit(coordinator_url)
        if origin is None or parts.path not in {"", "/"} or parts.query or parts.fragment:
            raise ValueError("coordinator_url must be an absolute HTTP or HTTPS origin.")
        _validate_path(sql_path)
        self._coordinator_origin = origin
        self._sql_path = sql_path
        self._path_lock = RLock()
        self.hooks["response"].append(self._capture_sql_path)

    @property
    def sql_path(self) -> str | None:
        """Return the last confirmed SQL path, not another connection's state."""
        with self._path_lock:
            return self._sql_path

    def _is_statement(self, url: str | None) -> bool:
        if _origin(url) != self._coordinator_origin:
            return False
        path = urlsplit(url or "").path
        return path == "/v1/statement" or path.startswith("/v1/statement/")

    def send(self, request: PreparedRequest, **kwargs: Any) -> Response:
        if self._is_statement(request.url):
            with self._path_lock:
                path = self._sql_path
            if path is None:
                request.headers.pop(_PATH, None)
            else:
                request.headers[_PATH] = path
            capabilities = _capabilities(request.headers.get(_CAPABILITIES, ""))
            if "PATH" not in capabilities:
                capabilities.append("PATH")
            request.headers[_CAPABILITIES] = ",".join(capabilities)
        return super().send(request, **kwargs)

    def rebuild_auth(self, prepared_request: PreparedRequest, response: Response) -> None:
        super().rebuild_auth(prepared_request, response)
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


class ResultSession(Session):
    """Request exact direct results through the public http_session hook.

    PARAMETRIC_INTERVAL preserves interval qualifiers and fractional precision
    before the driver's raw values reach application codecs. This session does
    not advertise PATH or VARIANT, decode opaque values, retry SQL, or retain
    SQL state. VARIANT_BINARY is opt-in with its exact raw wrapper. Direct JSON
    pages are checked before parsing; segmented encodings remain disabled until
    their payloads can receive the same lossless validation.
    Configure verify/auth through requests and use one instance per connection.
    """

    def __init__(
        self, coordinator_url: str, *, variant_binary: bool = False, capture_metadata: bool = False
    ) -> None:
        super().__init__()
        origin = _origin(coordinator_url)
        parts = urlsplit(coordinator_url)
        if origin is None or parts.path not in {"", "/"} or parts.query or parts.fragment:
            raise ValueError("coordinator_url must be an absolute HTTP or HTTPS origin.")
        self._coordinator_origin = origin
        self._variant_binary = variant_binary
        self.execution_metadata = ExecutionMetadataTracker() if capture_metadata else None
        self.hooks["response"].append(self._validate_response)

    def _is_statement(self, url: str | None) -> bool:
        if _origin(url) != self._coordinator_origin:
            return False
        path = urlsplit(url or "").path
        return path == "/v1/statement" or path.startswith("/v1/statement/")

    def send(self, request: PreparedRequest, **kwargs: Any) -> Response:
        if self._is_statement(request.url):
            # Driver 0.341.0 may advertise codecs even with encoding=None when
            # optional codecs are absent. Request direct JSON consistently until
            # segment payloads receive the same pre-parse validation (task 5.5).
            request.headers.pop("X-Trino-Query-Data-Encoding", None)
            capabilities = _capabilities(request.headers.get(_CAPABILITIES, ""))
            additions = ["PARAMETRIC_INTERVAL"]
            if self._variant_binary:
                additions.append("VARIANT_BINARY")
            for capability in additions:
                if capability not in capabilities:
                    capabilities.append(capability)
            request.headers[_CAPABILITIES] = ",".join(capabilities)
        return super().send(request, **kwargs)

    def rebuild_auth(self, prepared_request: PreparedRequest, response: Response) -> None:
        super().rebuild_auth(prepared_request, response)
        if self._is_statement(response.request.url) and not self._is_statement(
            prepared_request.url
        ):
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
        if response.status_code == 200 and self._is_statement(response.url):
            validate_result_response(response)
            if self.execution_metadata is not None:
                try:
                    payload = response.json()
                except ValueError:
                    return response
                if isinstance(payload, dict):
                    self.execution_metadata.observe(payload)
        return response

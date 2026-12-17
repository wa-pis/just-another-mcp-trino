"""Load only the selected optional Trino Negotiate backend and constrain its exchange."""

from __future__ import annotations

import os
import re
import sys
from collections import deque
from collections.abc import Callable
from importlib import import_module
from pathlib import Path
from typing import Any, Literal, cast
from urllib.parse import quote, urlsplit

from requests import PreparedRequest, Response, Session
from requests.adapters import HTTPAdapter
from requests.auth import AuthBase
from requests.exceptions import RequestException
from trino.auth import Authentication
from trino.exceptions import TrinoAuthError

from just_another_mcp_trino.deadline import QueryDeadlineExceeded, RequestDeadlineExceeded
from just_another_mcp_trino.http_origin import http_origin as _origin
from just_another_mcp_trino.protocol import StatementStopped

NegotiateMode = Literal["kerberos", "gssapi"]
_CHALLENGE = re.compile(r"(?:^|,)\s*Negotiate(?:\s|,|$)", re.IGNORECASE)
_TOKEN = re.compile(r"Negotiate ([A-Za-z0-9+/]+={0,2})", re.IGNORECASE)


class NegotiateDependencyError(TrinoAuthError):
    """The selected Python extra or its native runtime could not load."""


class NegotiateCredentialsError(TrinoAuthError):
    """The selected backend could not use the requested Kerberos credentials."""


class _NegotiateTransport:
    """The native hook retries on the response adapter, bypassing Session.send."""

    def __init__(
        self,
        owner: NegotiateAuth,
        adapter: HTTPAdapter,
        request: PreparedRequest,
        allow_retry: bool,
    ) -> None:
        self.owner = owner
        self.adapter = adapter
        self.request = request
        self.allow_retry = allow_retry
        self.attempts = 0

    def send(self, request: PreparedRequest, **kwargs: Any) -> Response:
        self.owner.check_stopped()
        if (
            not self.allow_retry
            or self.attempts >= 2
            or request.url != self.request.url
            or request.method != self.request.method
            or request.body != self.request.body
            or not self.owner.remember_token(request)
            or "Proxy-Authorization" in request.headers
        ):
            raise self.owner.credentials_error()
        self.attempts += 1
        response = self.adapter.send(request, **kwargs)
        if response.is_redirect:
            response.close()
            raise self.owner.credentials_error()
        self.allow_retry = self.owner.is_challenge(response)
        response.connection = cast(HTTPAdapter, self)
        return response


class _ScopedNegotiate(AuthBase):
    def __init__(self, owner: NegotiateAuth, delegate: AuthBase) -> None:
        self.owner = owner
        self.delegate = delegate

    def __call__(self, request: PreparedRequest) -> PreparedRequest:
        if not self.owner.is_statement(request.url):
            return request
        hooks = request.hooks["response"]
        before = len(hooks)
        try:
            request = self.delegate(request)
        except Exception:
            raise self.owner.credentials_error() from None
        self.owner.remember_token(request)
        for index in range(before, len(hooks)):
            hooks[index] = self.owner.guard(hooks[index])
        return request


class NegotiateAuth(Authentication):
    """Use the selected official driver auth, with local-only prerequisites."""

    def __init__(
        self,
        mode: NegotiateMode,
        delegate: Authentication,
        coordinator: str,
        *,
        principal: str | None,
        service: str,
        hostname: str,
    ) -> None:
        self.mode = mode
        self.delegate = delegate
        self._origin = _origin(coordinator)
        self._principal = principal
        self._service = service
        self._hostname = hostname
        self._session: Session | None = None
        self._tokens: deque[str] = deque(maxlen=8)

    def preflight(self) -> None:
        module = "requests_kerberos" if self.mode == "kerberos" else "requests_gssapi"
        use_sspi = sys.platform == "win32" and self.mode == "kerberos"
        try:
            import_module(module)
            native = import_module("spnego" if use_sspi else "gssapi")
        except (ImportError, OSError, RuntimeError):
            raise NegotiateDependencyError(
                f"Trino {self.mode} requires just-another-mcp-trino[{self.mode}] "
                "and a working native Kerberos/GSSAPI runtime."
            ) from None
        config = os.environ.get("KRB5_CONFIG")
        if config:
            try:
                valid_config = any(
                    Path(part).is_file() or Path(part).is_dir()
                    for part in config.split(os.pathsep)
                    if part
                )
            except (OSError, ValueError):
                valid_config = False
            if not valid_config:
                raise NegotiateCredentialsError(
                    f"Trino {self.mode} cannot find a Kerberos configuration in KRB5_CONFIG."
                )
        try:
            if use_sspi:
                # The native credential handle is acquired without a network
                # exchange. Do not call step(), which requests a service ticket.
                native.client(
                    username=self._principal,
                    hostname=self._hostname,
                    service=self._service,
                    protocol="kerberos",
                )
            else:
                options: dict[str, Any] = {"usage": "initiate"}
                if self._principal is not None:
                    options["name"] = native.Name(self._principal, native.NameType.user)
                if native.Credentials(**options).lifetime <= 0:
                    raise self.credentials_error()
        except Exception:
            raise self.credentials_error() from None

    def set_http_session(self, http_session: Session) -> Session:
        try:
            session = self.delegate.set_http_session(http_session)
            delegate = session.auth
            if not isinstance(delegate, AuthBase):
                raise self.credentials_error()
            session.auth = _ScopedNegotiate(self, delegate)
        except Exception:
            raise self.credentials_error() from None
        self._session = session
        return session

    def credentials_error(self) -> NegotiateCredentialsError:
        return NegotiateCredentialsError(
            f"Trino {self.mode} authentication failed. "
            "Check the Kerberos ticket (kinit), principal, service name and realm settings."
        )

    def is_statement(self, url: str | None) -> bool:
        origin = _origin(url)
        if origin is None or origin[0] != "https" or origin != self._origin:
            return False
        path = urlsplit(url or "").path
        return path == "/v1/statement" or path.startswith("/v1/statement/")

    def check_stopped(self) -> None:
        stop = getattr(self._session, "statement_stop", None)
        if stop is not None and stop.is_set():
            raise StatementStopped()

    @staticmethod
    def is_challenge(response: Response) -> bool:
        return response.status_code == 401 and bool(
            _CHALLENGE.search(response.headers.get("WWW-Authenticate", ""))
        )

    def guard(self, hook: Callable[..., Response | None]) -> Callable[..., Response | None]:
        def authenticate(response: Response, **kwargs: Any) -> Response | None:
            if not self.is_statement(response.url):
                return response
            if response.is_redirect:
                response.close()
                raise self.credentials_error()
            challenge = self.is_challenge(response)
            if not challenge and not 200 <= response.status_code < 300:
                return response
            adapter = response.connection
            transport = _NegotiateTransport(self, adapter, response.request, challenge)
            response.connection = cast(HTTPAdapter, transport)
            try:
                # Successful responses still need the native mutual-auth check.
                result = hook(response, **kwargs)
                if result is not None:
                    result.connection = adapter
                return result
            except (
                RequestException,
                StatementStopped,
                QueryDeadlineExceeded,
                RequestDeadlineExceeded,
            ):
                response.close()
                raise
            except Exception:
                response.close()
                raise self.credentials_error() from None
            finally:
                response.connection = adapter

        return authenticate

    def remember_token(self, request: PreparedRequest) -> bool:
        header = request.headers.get("Authorization", "")
        match = _TOKEN.fullmatch(header) if isinstance(header, str) else None
        if match is None:
            return False
        token = match.group(1)
        if token not in self._tokens:
            self._tokens.append(token)
        return True

    def redact(self, text: str) -> str:
        for token in sorted(self._tokens, key=len, reverse=True):
            for variant in {token, quote(token, safe="")}:
                text = text.replace(variant, "[redacted]")
        return text

    def close(self) -> None:
        self._tokens.clear()
        self._session = None

"""Constrain the official driver's OAuth2 exchange to this Trino connection."""

from __future__ import annotations

import re
import subprocess
import sys
from collections import deque
from collections.abc import Callable
from time import monotonic
from typing import Any, cast
from urllib.parse import quote, quote_plus, urlsplit

from requests import PreparedRequest, Response, Session
from requests.adapters import HTTPAdapter
from requests.auth import AuthBase
from trino.auth import Authentication, CompositeRedirectHandler, OAuth2Authentication
from trino.exceptions import TrinoAuthError

from just_another_mcp_trino.deadline import QueryDeadlineExceeded, RequestDeadlineExceeded
from just_another_mcp_trino.http_origin import http_origin as _origin
from just_another_mcp_trino.protocol import ResultSession, StatementStopped

_BEARER = re.compile(r"(?:^|,)\s*Bearer\s", re.IGNORECASE)
_TOKEN_SERVER = re.compile(
    r'(?:^|,|\bBearer\s)\s*x_token_server\s*=\s*(?:"([^"]+)"|([^,\s]+))',
    re.IGNORECASE,
)
_TOKEN_PATH = re.compile(r"/oauth2/token/[A-Za-z0-9_-]+")
_BROWSER_PATH = re.compile(r"/oauth2/token/initiate/[A-Za-z0-9_-]+")
_BEARER_TOKEN = re.compile(r"Bearer ([A-Za-z0-9._~+/-]+=*)", re.IGNORECASE)
_BROWSER = (
    "import sys, webbrowser; "
    "raise SystemExit(0 if webbrowser.open_new_tab(sys.stdin.read()) else 1)"
)


class OAuthInteractionRequired(TrinoAuthError):
    """The driver needs the user to finish a browser sign-in."""


class _ExchangeTransport:
    """The driver's token poll and authenticated retry bypass Session.send."""

    def __init__(
        self, flow: OAuth2Flow, adapter: Any, original: PreparedRequest, deadline: float
    ) -> None:
        self.flow = flow
        self.adapter = adapter
        self.original = original
        self.deadline = deadline
        self.retried = False

    def send(self, request: PreparedRequest, **kwargs: Any) -> Response:
        kwargs["timeout"] = self.flow.remaining(self.deadline)
        kwargs["cert"] = None
        statement_retry = (
            request.url == self.original.url
            and request.method == self.original.method
            and request.body == self.original.body
        )
        if statement_retry:
            if self.retried or not self.flow.remember_bearer(request):
                raise TrinoAuthError("OAuth2 did not authorize the statement retry.")
            self.retried = True
        elif request.method != "GET" or not self.flow.is_token_url(request.url):
            raise TrinoAuthError("The OAuth2 token endpoint is outside the configured coordinator.")
        else:
            # Polling has no SQL identity, transaction context, or bearer credential.
            request.headers.pop("Authorization", None)
            for name in list(request.headers):
                if name.lower().startswith("x-trino-"):
                    del request.headers[name]
        response: Response = self.adapter.send(request, **kwargs)
        if response.is_redirect:
            response.close()
            raise TrinoAuthError("Redirects cannot continue the Trino OAuth2 exchange.")
        if not statement_retry:
            # The driver follows nextUri through the adapter on the last poll
            # response. Keep this same guard and deadline on subsequent polls.
            response.connection = cast(HTTPAdapter, self)
        return response


class _ScopedBearer(AuthBase):
    def __init__(self, flow: OAuth2Flow, delegate: AuthBase) -> None:
        self.flow = flow
        self.delegate = delegate

    def __call__(self, request: PreparedRequest) -> PreparedRequest:
        if not self.flow.is_statement(request.url):
            return request
        hooks = request.hooks["response"]
        before = len(hooks)
        request = self.delegate(request)
        self.flow.remember_bearer(request)
        # Keep the driver's auth hook ahead of the session's result hook.
        # Requests will run the latter on the driver's returned response.
        for index in range(before, len(hooks)):
            hooks[index] = self.flow.guard(hooks[index])
        return request


class OAuth2Flow(Authentication):
    """Build the driver's OAuth adapter lazily and scope each exchange."""

    def __init__(self, coordinator: str, *, open_browser: bool, timeout: float) -> None:
        self._origin = _origin(coordinator)
        self._open_browser = open_browser
        self._timeout = timeout
        self._driver: OAuth2Authentication | None = None
        self._session: Session | None = None
        self._deadline: float | None = None
        self._recent_tokens: deque[str] = deque(maxlen=8)

    def set_http_session(self, http_session: Session) -> Session:
        if self._driver is None:
            self._driver = OAuth2Authentication(
                redirect_auth_url_handler=CompositeRedirectHandler([self._browser])
            )
        self._session = self._driver.set_http_session(http_session)
        delegate = self._session.auth
        if not isinstance(delegate, AuthBase):
            raise TrinoAuthError("The official Trino OAuth2 adapter is unavailable.")
        self._session.auth = _ScopedBearer(self, delegate)
        return self._session

    def get_exceptions(self) -> tuple[()]:
        return ()

    def close(self) -> None:
        self._recent_tokens.clear()
        self._driver = None
        self._session = None

    def _https_path(self, url: str | None) -> str:
        origin = _origin(url)
        if origin is None or origin[0] != "https" or origin != self._origin:
            return ""
        parts = urlsplit(url or "")
        return parts.path if not parts.fragment else ""

    def is_token_url(self, url: str | None) -> bool:
        return _TOKEN_PATH.fullmatch(self._https_path(url)) is not None

    def is_statement(self, url: str | None) -> bool:
        path = self._https_path(url)
        return path == "/v1/statement" or path.startswith("/v1/statement/")

    def remaining(self, deadline: float) -> float:
        stop = getattr(self._session, "statement_stop", None)
        if stop is not None and stop.is_set():
            raise StatementStopped()
        remaining = deadline - monotonic()
        if isinstance(self._session, ResultSession) and self._session.request_deadline is not None:
            remaining = min(remaining, self._session.request_deadline.remaining())
        if remaining <= 0:
            raise TrinoAuthError("The Trino OAuth2 exchange timed out.")
        return remaining

    def guard(self, hook: Callable[..., Response | None]) -> Callable[..., Response | None]:
        def authenticate(response: Response, **kwargs: Any) -> Response | None:
            if response.status_code != 401 or not self.is_statement(response.url):
                return response
            try:
                challenge = response.headers.get("WWW-Authenticate", "")
                token_server = _TOKEN_SERVER.search(challenge)
                if (
                    not _BEARER.search(challenge)
                    or token_server is None
                    or not self.is_token_url(token_server.group(1) or token_server.group(2))
                ):
                    raise TrinoAuthError(
                        "The Trino coordinator supplied no usable OAuth2 challenge."
                    )
                budget = kwargs.get("timeout")
                if not isinstance(budget, (int, float)):
                    budget = self._timeout
                self._deadline = deadline = monotonic() + min(self._timeout, budget)
                adapter = response.connection
                # This scoped proxy supplies only send(), the adapter method
                # called by the pinned driver's auth hook.
                response.connection = cast(
                    HTTPAdapter, _ExchangeTransport(self, adapter, response.request, deadline)
                )
                try:
                    return hook(response, **kwargs)
                finally:
                    response.connection = adapter
            except (
                OAuthInteractionRequired,
                StatementStopped,
                QueryDeadlineExceeded,
                RequestDeadlineExceeded,
            ):
                response.close()
                raise
            except Exception:
                response.close()
                if (
                    isinstance(self._session, ResultSession)
                    and self._session.request_deadline is not None
                ):
                    self._session.request_deadline.check()
                raise TrinoAuthError("The Trino OAuth2 exchange failed.") from None
            finally:
                self._deadline = None

        return authenticate

    def _browser(self, url: str) -> None:
        if not _BROWSER_PATH.fullmatch(self._https_path(url)):
            raise TrinoAuthError("The Trino coordinator supplied an invalid OAuth2 sign-in URL.")
        if not self._open_browser:
            raise OAuthInteractionRequired(
                "Trino OAuth2 requires browser sign-in. "
                "Set TRINO_OAUTH2_OPEN_BROWSER=true to allow opening a local browser."
            )
        assert self._deadline is not None
        # A browser launcher can write to inherited descriptors. A helper
        # keeps MCP stdout clean and never places the URL on its command line.
        result = subprocess.run(
            [sys.executable, "-c", _BROWSER],
            input=url,
            text=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=self.remaining(self._deadline),
            check=False,
        )
        if result.returncode:
            raise OAuthInteractionRequired(
                "Trino OAuth2 requires browser sign-in, but the local browser could not be opened."
            )

    def remember_bearer(self, request: PreparedRequest) -> bool:
        value = request.headers.get("Authorization", "")
        match = _BEARER_TOKEN.fullmatch(value) if isinstance(value, str) else None
        if match is None:
            return False
        token = match.group(1)
        if token not in self._recent_tokens:
            self._recent_tokens.append(token)
        return True

    def redact(self, text: str) -> str:
        variants = {
            variant
            for token in self._recent_tokens
            for variant in (token, quote(token), quote_plus(token))
        }
        if not variants:
            return text
        pattern = "|".join(re.escape(token) for token in sorted(variants, key=len, reverse=True))
        return re.sub(pattern, "[redacted]", text)

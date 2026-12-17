"""Validate Trino result pages and isolate segment retrieval from SQL credentials."""

from __future__ import annotations

import json
from collections.abc import Callable
from functools import partial
from re import fullmatch
from time import monotonic
from typing import Any
from urllib.parse import urljoin, urlsplit

from requests import Request, Response, Session
from requests.exceptions import RequestException, Timeout
from urllib3.exceptions import HTTPError
from urllib3.exceptions import TimeoutError as Urllib3TimeoutError

from just_another_mcp_trino.deadline import RequestDeadline
from just_another_mcp_trino.http_origin import HttpOrigin, http_origin
from just_another_mcp_trino.result_protocol import ResultEncodingError, result_context
from just_another_mcp_trino.spooled import (
    MAX_SEGMENT_BYTES,
    decode_inline_segment,
    decode_segment,
    decoded_segment_size,
    segment_size,
)

ENCODING_HEADER = "X-Trino-Query-Data-Encoding"
_MAX_PAGE_BYTES = 64 * 1024 * 1024
_MAX_SEGMENTS = 64
_MAX_REDIRECTS = 2
_FORBIDDEN_HEADERS = {
    "accept-encoding",
    "authorization",
    "connection",
    "content-encoding",
    "content-length",
    "cookie",
    "expect",
    "host",
    "keep-alive",
    "proxy-authorization",
    "proxy-connection",
    "range",
    "te",
    "trailer",
    "transfer-encoding",
    "upgrade",
}


def _safe_parts(url: str) -> bool:
    # Parse the same syntax requests will send. Never normalize control bytes or user info.
    return (
        0 < len(url) <= 8192
        and not any(ord(char) < 33 or ord(char) > 126 or char in "\\#" for char in url)
        and http_origin(url) is not None
        and urlsplit(url).port != 0
    )


def storage_origin(value: str) -> HttpOrigin | None:
    if not _safe_parts(value):
        return None
    origin = http_origin(value)
    parts = urlsplit(value)
    if origin is None or origin[0] != "https" or parts.path not in {"", "/"} or "?" in value:
        return None
    return origin


class _ExpandedResult(Response):
    """Expose the same coordinator reply with validated rows in the driver JSON form."""

    def __init__(self, response: Response, payload: dict[str, Any]) -> None:
        super().__init__()
        self.__dict__.update(response.__dict__)
        self.encoding = "utf-8"
        self._expanded_text = json.dumps(payload, ensure_ascii=True, separators=(",", ":"))

    @property
    def text(self) -> str:
        # Trino 0.341 reads Response.text (not Response.json) to parse QueryResults.
        return self._expanded_text

    @property
    def content(self) -> bytes:
        return self._expanded_text.encode("utf-8")


class SpooledResults:
    def __init__(self, encoding: str, coordinator: HttpOrigin, allowed_origins: list[str]) -> None:
        self.encoding = encoding
        self._coordinator = coordinator
        self._allowed = frozenset(filter(None, map(storage_origin, allowed_origins)))
        self._transport = Session()
        # Segment URLs and headers provide their own access. Do not copy .netrc,
        # proxy credentials, client certificates, cookies, or any SQL session headers.
        self._transport.trust_env = False

    def close(self) -> None:
        self._transport.close()

    def expand(
        self,
        response: Response,
        payload: dict[str, Any],
        *,
        verify: str | bool,
        timeout: float,
        request_deadline: RequestDeadline | None,
        check_stopped: Callable[[], None],
    ) -> Response:
        data = payload.get("data")
        if payload.get("error"):
            # Preserve the coordinator's native query ID/code, even if it cannot
            # produce the requested format. An error result never fetches segments.
            return response
        query_id, trino_type = result_context(payload)
        error = partial(ResultEncodingError, query_id=query_id, trino_type=trino_type)
        advertised = response.headers.get(ENCODING_HEADER)
        if advertised is not None and advertised != self.encoding:
            raise error("Coordinator returned a different result encoding than requested.")
        if not isinstance(data, dict):
            return response  # Normal server-side fallback to direct JSON.
        if data.get("encoding") != self.encoding:
            raise error("Segmented results do not match the negotiated encoding.")
        segments = data.get("segments")
        if not isinstance(segments, list) or len(segments) > _MAX_SEGMENTS:
            raise error("Invalid segment list or too many segments in one result page.")

        rows: list[list[Any]] = []
        acknowledgements: list[tuple[str, dict[str, str]]] = []
        remaining_bytes = _MAX_PAGE_BYTES
        deadline = (
            request_deadline.expires_at if request_deadline is not None else monotonic() + timeout
        )
        for segment in segments:
            check_stopped()
            if request_deadline is not None:
                request_deadline.check()
            if not isinstance(segment, dict):
                raise error("Invalid result segment.")
            metadata = segment.get("metadata")
            decoded_size = decoded_segment_size(
                metadata, self.encoding, query_id=query_id, trino_type=trino_type
            )
            if decoded_size is None or decoded_size > remaining_bytes:
                raise error("Missing segment size or result page exceeds its decoded byte limit.")
            remaining_bytes -= decoded_size
            kind = segment.get("type")
            if kind == "inline":
                rows.extend(
                    decode_inline_segment(
                        segment.get("data"),
                        self.encoding,
                        metadata,
                        query_id=query_id,
                        trino_type=trino_type,
                    )
                )
            elif kind == "spooled":
                url = self._check_url(segment.get("uri"), "download", error)
                headers = self._headers(segment.get("headers", {}), error)
                ack = segment.get("ackUri")
                if ack is not None:
                    acknowledgements.append((self._check_url(ack, "ack", error), headers))
                wire_size = segment_size(
                    metadata, self.encoding, query_id=query_id, trino_type=trino_type
                )
                if wire_size is None:
                    raise error("Missing downloaded segment size.")
                content = self._download(
                    url,
                    headers,
                    wire_size,
                    verify,
                    deadline,
                    check_stopped,
                    error,
                    request_deadline=request_deadline,
                )
                rows.extend(
                    decode_segment(
                        content, self.encoding, metadata, query_id=query_id, trino_type=trino_type
                    )
                )
            else:
                raise error("Unsupported result segment type.")

        # Acknowledge only after all segment bytes for this page were decoded.
        # Missing acknowledgements are reclaimed by coordinator storage TTL.
        ack_deadline = min(deadline, monotonic() + 2.0)
        for url, headers in acknowledgements:
            if monotonic() >= ack_deadline:
                break
            check_stopped()
            try:
                self._get(url, "ack", headers, verify, ack_deadline, check_stopped, error).close()
            except ResultEncodingError:
                continue
        return _ExpandedResult(response, {**payload, "data": rows})

    def _check_url(
        self, value: object, action: str, error: Callable[[str], ResultEncodingError]
    ) -> str:
        if isinstance(value, str) and _safe_parts(value):
            parts = urlsplit(value)
            origin = http_origin(value)
            if origin == self._coordinator:
                path = f"/v1/spooled/{action}/"
                if fullmatch(path + r"[A-Za-z0-9_-]+(?:=|%3[dD]){0,2}", parts.path):
                    return value
            elif origin in self._allowed:
                return value
        raise error("Result segment endpoint is outside the configured spooling origins.")

    @staticmethod
    def _headers(value: object, error: Callable[[str], ResultEncodingError]) -> dict[str, str]:
        result: dict[str, str] = {}
        selected: set[str] = set()
        if not isinstance(value, dict) or len(value) > 32:
            raise error("Invalid result segment headers.")
        for name, items in value.items():
            if not isinstance(name, str) or not fullmatch(
                r"[A-Za-z0-9!#$%&'*+.^_`|~-]{1,128}", name
            ):
                raise error("Invalid result segment headers.")
            lower = name.lower()
            if lower in _FORBIDDEN_HEADERS or lower in selected or lower.startswith("x-trino-"):
                raise error("Invalid result segment headers.")
            if not isinstance(items, list) or len(items) != 1 or not isinstance(items[0], str):
                raise error("Invalid result segment headers.")
            item = items[0]
            if (
                len(item) > 4096
                or item != item.strip()
                or any(ord(char) < 32 or ord(char) == 127 or ord(char) > 255 for char in item)
            ):
                raise error("Invalid result segment headers.")
            selected.add(lower)
            result[name] = item
        return result

    def _get(
        self,
        url: str,
        action: str,
        headers: dict[str, str],
        verify: str | bool,
        deadline: float,
        check_stopped: Callable[[], None],
        error: Callable[[str], ResultEncodingError],
        *,
        request_deadline: RequestDeadline | None = None,
    ) -> Response:
        for attempt in range(_MAX_REDIRECTS + 1):
            check_stopped()
            remaining = deadline - monotonic()
            if remaining <= 0:
                if request_deadline is not None:
                    raise request_deadline.timeout_error()
                raise error("Result segment request timed out.")
            self._transport.cookies.clear()
            try:
                # The driver also retrieves segments using an unauthenticated transport.
                # Session.send(allow_redirects=False) still prepares the next request;
                # use the adapter directly so no redirect body is drained implicitly.
                request = self._transport.prepare_request(
                    Request("GET", url, headers={**headers, "Accept-Encoding": "identity"})
                )
                response = self._transport.get_adapter(url).send(
                    request, stream=True, verify=verify, cert=None, timeout=remaining, proxies={}
                )
            except (Timeout, Urllib3TimeoutError):
                if request_deadline is not None:
                    raise request_deadline.timeout_error() from None
                raise error("Result segment request timed out.") from None
            except (RequestException, OSError, ValueError):
                raise error(
                    "Result segment request failed; check connectivity and TLS trust."
                ) from None
            if response.status_code in {301, 302, 303, 307, 308}:
                with response:
                    target = response.headers.get("Location")
                    if not target or attempt >= _MAX_REDIRECTS:
                        raise error("Invalid result segment redirect.")
                    redirected = self._check_url(urljoin(url, target), action, error)
                    if http_origin(url) != self._coordinator and http_origin(
                        redirected
                    ) != http_origin(url):
                        raise error(
                            "A storage redirect cannot transfer segment headers to another origin."
                        )
                    url = redirected
                continue
            if response.status_code == 200 or action == "ack" and 200 <= response.status_code < 300:
                return response
            response.close()
            raise error("Result segment endpoint rejected the request.")
        raise error("Invalid result segment redirect.")

    def _download(
        self,
        url: str,
        headers: dict[str, str],
        expected_size: int,
        verify: str | bool,
        deadline: float,
        check_stopped: Callable[[], None],
        error: Callable[[str], ResultEncodingError],
        *,
        request_deadline: RequestDeadline | None = None,
    ) -> bytes:
        with self._get(
            url,
            "download",
            headers,
            verify,
            deadline,
            check_stopped,
            error,
            request_deadline=request_deadline,
        ) as response:
            if response.headers.get("Content-Encoding", "identity").lower() != "identity":
                raise error("Unexpected HTTP compression for a result segment.")
            limit = min(MAX_SEGMENT_BYTES, expected_size)
            data = bytearray()
            try:
                while True:
                    check_stopped()
                    if monotonic() >= deadline:
                        if request_deadline is not None:
                            raise request_deadline.timeout_error()
                        raise error("Result segment download timed out.")
                    # Unlike read(size), read1 returns after up to one buffered read.
                    chunk = response.raw.read1(65536, decode_content=False)
                    if not chunk:
                        break
                    if len(chunk) > limit - len(data):
                        raise error("Downloaded result segment exceeds its declared size.")
                    data += chunk
            except (Timeout, Urllib3TimeoutError):
                if request_deadline is not None:
                    raise request_deadline.timeout_error() from None
                raise error("Result segment download timed out.") from None
            except (HTTPError, RequestException, OSError):
                raise error("Result segment download failed.") from None
            return bytes(data)

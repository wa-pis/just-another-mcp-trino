"""Apply a shared request deadline through the public Requests adapter API."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import suppress
from typing import Any, Literal, overload

from requests import PreparedRequest, Response
from requests.adapters import HTTPAdapter
from requests.exceptions import ChunkedEncodingError, ContentDecodingError
from requests.exceptions import SSLError as RequestsSSLError
from requests.exceptions import Timeout as RequestsTimeout
from requests.utils import stream_decode_response_unicode
from urllib3.exceptions import DecodeError, ProtocolError, ReadTimeoutError, SSLError
from urllib3.util import Timeout

from just_another_mcp_trino.deadline import (
    QueryDeadlineExceeded,
    RequestDeadline,
    RequestDeadlineExceeded,
)

_READ_CHUNK_BYTES = 64 * 1024


class _BudgetedResponse(Response):
    """Keep the normal response API while checking the budget between reads."""

    def __init__(self, response: Response, budget: RequestDeadline) -> None:
        super().__init__()
        self.__dict__.update(response.__dict__)
        self._budget = budget

    def _read_chunks(self, size: int) -> Iterator[bytes]:
        try:
            while True:
                self._budget.check()
                chunk = self.raw.read1(size, decode_content=True)
                self._budget.check()
                if not chunk:
                    self._content_consumed = True
                    return
                yield chunk
        except ReadTimeoutError:
            self._close_after_timeout()
            raise self._budget.timeout_error() from None
        except (RequestDeadlineExceeded, QueryDeadlineExceeded):
            self._close_after_timeout()
            raise
        except ProtocolError as error:
            raise ChunkedEncodingError(error) from error
        except DecodeError as error:
            raise ContentDecodingError(error) from error
        except SSLError as error:
            raise RequestsSSLError(error) from error

    def _close_after_timeout(self) -> None:
        with suppress(Exception):
            self.close()

    @overload
    def iter_content(
        self, chunk_size: int | None = 1, decode_unicode: Literal[False] = False
    ) -> Iterator[bytes]: ...

    @overload
    def iter_content(
        self, chunk_size: int | None = 1, *, decode_unicode: Literal[True]
    ) -> Iterator[bytes | str]: ...

    def iter_content(
        self, chunk_size: int | None = 1, decode_unicode: bool = False
    ) -> Iterator[bytes | str]:
        if self._content_consumed or (chunk_size is not None and not isinstance(chunk_size, int)):
            if decode_unicode:
                return super().iter_content(chunk_size, decode_unicode=True)
            return super().iter_content(chunk_size)
        size = _READ_CHUNK_BYTES
        if chunk_size is not None and chunk_size > 0:
            size = min(chunk_size, size)
        chunks = self._read_chunks(size)
        return stream_decode_response_unicode(chunks, self) if decode_unicode else chunks


class DeadlineHTTPAdapter(HTTPAdapter):
    """Clip each wire send to the active HTTP budget, including auth resends."""

    def __init__(self, current_budget: Callable[[], RequestDeadline | None], **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._current_budget = current_budget

    def send(
        self,
        request: PreparedRequest,
        stream: bool = False,
        timeout: float | tuple[float | None, float | None] | Timeout | None = None,
        verify: bool | str = True,
        cert: str | tuple[str, str] | None = None,
        proxies: dict[str, str] | None = None,
    ) -> Response:
        budget = self._current_budget()
        # Requests accepts urllib3 Timeout directly, although its stubs omit it.
        effective_timeout: Any = timeout
        if budget is not None:
            effective_timeout = Timeout(total=budget.remaining())
        try:
            response = super().send(
                request,
                stream=stream,
                timeout=effective_timeout,
                verify=verify,
                cert=cert,
                proxies=proxies,
            )
        except (RequestsTimeout, ReadTimeoutError):
            if budget is None:
                raise
            raise budget.timeout_error() from None
        if budget is None:
            return response
        try:
            budget.check()
        except (RequestDeadlineExceeded, QueryDeadlineExceeded):
            with suppress(Exception):
                response.close()
            raise
        # Copying the Response preserves its original raw stream and socket for
        # native auth hooks. Do not consume any challenge or redirect body here.
        return _BudgetedResponse(response, budget)

"""The same tool deadline includes waiting for an AnyIO worker slot."""

import asyncio
from collections.abc import Callable
from threading import Event

import anyio
import pytest

from just_another_mcp_trino.deadline import (
    QueryDeadlineExceeded,
    RequestDeadline,
    RequestDeadlineExceeded,
    StatementDeadline,
)
from just_another_mcp_trino.server import _run_worker


@pytest.mark.parametrize(
    ("make_deadline", "expected_error"),
    [
        (StatementDeadline.after, QueryDeadlineExceeded),
        (RequestDeadline.after, RequestDeadlineExceeded),
    ],
)
def test_expired_worker_wait_does_not_dispatch_work(
    make_deadline: Callable[[float], StatementDeadline | RequestDeadline],
    expected_error: type[Exception],
) -> None:
    ran = Event()

    async def run() -> None:
        limiter = anyio.to_thread.current_default_thread_limiter()
        original_tokens = limiter.total_tokens
        occupied = object()
        limiter.total_tokens = 1
        await limiter.acquire_on_behalf_of(occupied)
        try:
            with anyio.fail_after(2):
                with pytest.raises(expected_error, match="waiting for a worker"):
                    await _run_worker(make_deadline(0.06), ran.set)
            assert not ran.is_set()
            assert limiter.statistics().tasks_waiting == 0
        finally:
            limiter.release_on_behalf_of(occupied)
            limiter.total_tokens = original_tokens
        with anyio.fail_after(2):
            assert await _run_worker(make_deadline(1), lambda: "available") == "available"
        assert not ran.is_set()

    asyncio.run(run())

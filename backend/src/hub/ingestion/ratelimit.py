"""Rate limiters: at most one request at a time, and a minimum gap between requests.

arXiv's terms allow one request every 3 seconds over a single connection. A request holds
a "slot" for its whole duration (including streaming a PDF), and the next slot opens only
`interval` seconds after the previous request finished.

- PostgresRateLimiter: shared by every process using the database (API, worker, CLI). Use
  this for real traffic.
- LocalRateLimiter: one process only. For tests and one-off scripts.
"""

import asyncio
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import Protocol

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

Sleep = Callable[[float], Awaitable[None]]


class RateLimiter(Protocol):
    def slot(self) -> AbstractAsyncContextManager[None]:
        """Wait for a turn; the request runs inside the `async with` block."""
        ...


class LocalRateLimiter:
    def __init__(
        self,
        interval: float,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Sleep = asyncio.sleep,
    ):
        self._interval = interval
        self._clock = clock
        self._sleep = sleep
        self._lock = asyncio.Lock()
        self._last_finished: float | None = None

    @asynccontextmanager
    async def slot(self) -> AsyncIterator[None]:
        async with self._lock:
            if self._last_finished is not None:
                wait = self._last_finished + self._interval - self._clock()
                if wait > 0:
                    await self._sleep(wait)
            try:
                yield
            finally:
                self._last_finished = self._clock()


class PostgresRateLimiter:
    """Serialises requests with a row lock on rate_limits; uses the database's clock, so
    processes on different machines agree on timing."""

    def __init__(
        self, engine: AsyncEngine, name: str, interval: float, *, sleep: Sleep = asyncio.sleep
    ):
        self._engine = engine
        self._name = name
        self._interval = interval
        self._sleep = sleep

    @asynccontextmanager
    async def slot(self) -> AsyncIterator[None]:
        async with self._engine.connect() as conn, conn.begin():
            await conn.execute(
                text("INSERT INTO rate_limits (name) VALUES (:name) ON CONFLICT DO NOTHING"),
                {"name": self._name},
            )
            # FOR UPDATE: other processes block here until this transaction ends, which is
            # after our request finishes. That is what makes it one request at a time.
            # Seconds left to wait; 0 if the gap has passed or there was no previous request.
            wait = await conn.scalar(
                text(
                    "SELECT GREATEST(0, COALESCE(EXTRACT(EPOCH FROM"
                    " last_request_at + make_interval(secs => :interval) - clock_timestamp()),"
                    " 0)) FROM rate_limits WHERE name = :name FOR UPDATE"
                ),
                {"name": self._name, "interval": self._interval},
            )
            if wait > 0:
                await self._sleep(float(wait))
            try:
                yield
            finally:
                await conn.execute(
                    text(
                        "UPDATE rate_limits SET last_request_at = clock_timestamp()"
                        " WHERE name = :name"
                    ),
                    {"name": self._name},
                )

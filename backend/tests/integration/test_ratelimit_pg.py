"""PostgresRateLimiter with real concurrency: separate engines stand in for separate
processes (API, worker, CLI) sharing one database."""

import asyncio
import os
import time

import pytest
from sqlalchemy.ext.asyncio import create_async_engine

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not os.getenv("HUB_TEST_DATABASE_URL"), reason="HUB_TEST_DATABASE_URL not set"
    ),
]


@pytest.fixture(scope="module", autouse=True)
def migrated():
    from alembic import command

    from hub.cli import _alembic_config

    command.upgrade(_alembic_config(), "head")


async def test_requests_from_two_processes_are_serialised_and_spaced():
    from hub.core.settings import get_settings
    from hub.ingestion.ratelimit import PostgresRateLimiter

    url = get_settings().sqlalchemy_async_url
    engines = [create_async_engine(url) for _ in range(2)]
    name = f"test-{time.time_ns()}"  # fresh row, no previous request
    interval = 0.3
    limiters = [PostgresRateLimiter(e, name, interval) for e in engines]
    spans: list[tuple[float, float]] = []

    async def request(limiter):
        async with limiter.slot():
            start = time.monotonic()
            await asyncio.sleep(0.05)
            spans.append((start, time.monotonic()))

    try:
        await asyncio.gather(*(request(limiters[i % 2]) for i in range(4)))
    finally:
        for e in engines:
            await e.dispose()

    spans.sort()
    for (_, prev_end), (next_start, _) in zip(spans, spans[1:], strict=False):
        assert next_start >= prev_end, "two requests overlapped"
        # Small tolerance: Python's monotonic clock vs the database clock.
        assert next_start - prev_end >= interval - 0.05, "requests were not spaced out"

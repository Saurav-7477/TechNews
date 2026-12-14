import asyncio

from hub.ingestion.ratelimit import LocalRateLimiter


class FakeClock:
    def __init__(self):
        self.now = 100.0
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


async def test_first_request_does_not_wait():
    clock = FakeClock()
    limiter = LocalRateLimiter(3.0, clock=clock, sleep=clock.sleep)
    async with limiter.slot():
        pass
    assert clock.sleeps == []


async def test_waits_interval_after_previous_request_finished():
    clock = FakeClock()
    limiter = LocalRateLimiter(3.0, clock=clock, sleep=clock.sleep)
    async with limiter.slot():
        clock.now += 1.0  # the request itself takes 1s
    clock.now += 0.5  # caller does other work for 0.5s
    async with limiter.slot():
        pass
    assert clock.sleeps == [2.5]


async def test_no_wait_when_gap_already_passed():
    clock = FakeClock()
    limiter = LocalRateLimiter(3.0, clock=clock, sleep=clock.sleep)
    async with limiter.slot():
        pass
    clock.now += 10
    async with limiter.slot():
        pass
    assert clock.sleeps == []


async def test_one_request_at_a_time():
    limiter = LocalRateLimiter(0)
    active = 0
    peak = 0

    async def request():
        nonlocal active, peak
        async with limiter.slot():
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(0.01)
            active -= 1

    await asyncio.gather(*(request() for _ in range(5)))
    assert peak == 1


async def test_failed_request_still_counts():
    clock = FakeClock()
    limiter = LocalRateLimiter(3.0, clock=clock, sleep=clock.sleep)
    try:
        async with limiter.slot():
            raise RuntimeError("boom")
    except RuntimeError:
        pass
    async with limiter.slot():
        pass
    assert clock.sleeps == [3.0]

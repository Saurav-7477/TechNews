"""ArxivClient against a fake arXiv (httpx.MockTransport). Nothing here touches the network,
and sleeps are recorded instead of waited."""

from datetime import UTC, datetime

import httpx
import pytest

from hub.core.errors import ConfigurationError
from hub.ingestion.http import (
    ArxivClient,
    ArxivError,
    ArxivHTTPError,
    ArxivNotFoundError,
    backoff_delay,
    retry_after_seconds,
)
from hub.ingestion.ratelimit import LocalRateLimiter

URL = "https://export.arxiv.org/api/query"


class FakeArxiv:
    """Replies with the given responses in order and records each request."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


@pytest.fixture
def sleeps():
    return []


def make_client(fake: FakeArxiv, sleeps: list[float], **kwargs) -> ArxivClient:
    async def record(seconds: float) -> None:
        sleeps.append(seconds)

    return ArxivClient(
        LocalRateLimiter(0),
        "me@example.com",
        transport=httpx.MockTransport(fake),
        sleep=record,
        **kwargs,
    )


async def test_sends_user_agent_with_contact(sleeps):
    fake = FakeArxiv(httpx.Response(200, text="ok"))
    async with make_client(fake, sleeps) as client:
        r = await client.get(URL, params={"id_list": "2412.01234"})
    assert r.text == "ok"
    ua = fake.requests[0].headers["User-Agent"]
    assert ua.startswith("ArxivIntelligenceHub/")
    assert "mailto:me@example.com" in ua
    assert fake.requests[0].url.params["id_list"] == "2412.01234"


async def test_retries_503_then_succeeds(sleeps):
    fake = FakeArxiv(httpx.Response(503), httpx.Response(503), httpx.Response(200, text="ok"))
    async with make_client(fake, sleeps) as client:
        r = await client.get(URL)
    assert r.status_code == 200
    assert len(fake.requests) == 3
    assert len(sleeps) == 2
    assert sleeps[1] > sleeps[0]  # backoff grows


async def test_honours_retry_after(sleeps):
    fake = FakeArxiv(
        httpx.Response(429, headers={"Retry-After": "17"}), httpx.Response(200, text="ok")
    )
    async with make_client(fake, sleeps) as client:
        await client.get(URL)
    assert sleeps == [17.0]


async def test_gives_up_after_max_attempts(sleeps):
    fake = FakeArxiv(*[httpx.Response(503)] * 3)
    async with make_client(fake, sleeps, max_attempts=3) as client:
        with pytest.raises(ArxivHTTPError) as exc:
            await client.get(URL)
    assert exc.value.status == 503
    assert len(fake.requests) == 3
    assert len(sleeps) == 2  # no sleep after the final attempt


async def test_retries_timeouts(sleeps):
    fake = FakeArxiv(httpx.ReadTimeout("slow"), httpx.Response(200, text="ok"))
    async with make_client(fake, sleeps) as client:
        r = await client.get(URL)
    assert r.text == "ok"
    assert len(sleeps) == 1


async def test_network_failure_after_max_attempts(sleeps):
    fake = FakeArxiv(*[httpx.ConnectError("down")] * 2)
    async with make_client(fake, sleeps, max_attempts=2) as client:
        with pytest.raises(ArxivError, match="unreachable after 2 attempts"):
            await client.get(URL)


async def test_404_is_not_retried(sleeps):
    fake = FakeArxiv(httpx.Response(404))
    async with make_client(fake, sleeps) as client:
        with pytest.raises(ArxivNotFoundError):
            await client.get(URL)
    assert len(fake.requests) == 1
    assert sleeps == []


async def test_other_4xx_is_not_retried(sleeps):
    fake = FakeArxiv(httpx.Response(400))
    async with make_client(fake, sleeps) as client:
        with pytest.raises(ArxivHTTPError) as exc:
            await client.get(URL)
    assert exc.value.status == 400
    assert len(fake.requests) == 1


async def test_304_is_returned_for_conditional_requests(sleeps):
    fake = FakeArxiv(httpx.Response(304))
    async with make_client(fake, sleeps) as client:
        r = await client.get(URL, headers={"If-None-Match": '"abc"'})
    assert r.status_code == 304
    assert fake.requests[0].headers["If-None-Match"] == '"abc"'


async def test_stream_yields_body_in_chunks(sleeps):
    body = b"%PDF-1.7 " + b"x" * 10_000
    fake = FakeArxiv(httpx.Response(200, content=body))
    async with make_client(fake, sleeps) as client, client.stream(URL) as r:
        received = b"".join([chunk async for chunk in r.aiter_bytes()])
    assert received == body


@pytest.mark.parametrize("email", [None, "", "not-an-email"])
def test_contact_email_required(email):
    with pytest.raises(ConfigurationError, match="ARXIV_CONTACT_EMAIL"):
        ArxivClient(LocalRateLimiter(0), email)


def test_backoff_grows_by_three_with_jitter():
    assert backoff_delay(1, 3.0, rand=lambda: 0.5) == 3.0
    assert backoff_delay(2, 3.0, rand=lambda: 0.5) == 9.0
    assert backoff_delay(3, 3.0, rand=lambda: 0.5) == 27.0
    assert backoff_delay(1, 3.0, rand=lambda: 0.0) == 2.25  # -25%
    assert backoff_delay(1, 3.0, rand=lambda: 1.0) == 3.75  # +25%


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        ("12", 12.0),
        ("100000", 300.0),  # capped
        ("Mon, 14 Dec 2026 10:00:30 GMT", 30.0),
        ("Mon, 14 Dec 2026 09:00:00 GMT", 0.0),  # in the past
        ("soon", None),
    ],
)
def test_retry_after_parsing(header, expected):
    now = datetime(2026, 12, 14, 10, 0, 0, tzinfo=UTC)
    r = httpx.Response(503, headers={"Retry-After": header})
    assert retry_after_seconds(r, now) == expected


def test_retry_after_missing():
    assert retry_after_seconds(httpx.Response(503)) is None

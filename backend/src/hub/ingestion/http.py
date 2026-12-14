"""The one way hub talks to arXiv.

Every request (RSS, API, OAI-PMH, PDFs) goes through ArxivClient, which:
- waits for a rate-limiter slot (one request at a time, 3 seconds apart; see ratelimit.py),
- identifies itself with a User-Agent that includes a contact address,
- retries 429/5xx responses and network errors with exponential backoff and jitter,
  honouring Retry-After,
- raises ArxivNotFoundError for 404 (e.g. withdrawn papers) without retrying.

Terms: https://info.arxiv.org/help/api/tou.html
"""

import asyncio
import logging
import random
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime

import httpx

from hub import __version__
from hub.core.errors import ConfigurationError, HubError
from hub.ingestion.ratelimit import RateLimiter

log = logging.getLogger(__name__)

API_URL = "https://export.arxiv.org/api/query"
RSS_URL = "https://rss.arxiv.org/rss/"
PDF_URL = "https://export.arxiv.org/pdf/"

RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
MAX_RETRY_AFTER = 300.0  # never wait longer than this for one Retry-After


class ArxivError(HubError):
    """arXiv could not be reached, or kept failing after all retries."""


class ArxivHTTPError(ArxivError):
    def __init__(self, status: int, url: str):
        super().__init__(f"arXiv returned HTTP {status} for {url}")
        self.status = status
        self.url = url


class ArxivNotFoundError(ArxivHTTPError):
    """404: the paper, version or PDF does not exist (or was withdrawn)."""


def user_agent(contact_email: str) -> str:
    return f"ArxivIntelligenceHub/{__version__} (personal research tool; mailto:{contact_email})"


def backoff_delay(attempt: int, base: float, rand: Callable[[], float] = random.random) -> float:
    """Attempt 1 -> ~base, 2 -> ~3*base, 3 -> ~9*base ... with +/-25% jitter so that
    several clients don't retry at the same instant."""
    return base * 3 ** (attempt - 1) * (0.75 + 0.5 * rand())


def retry_after_seconds(response: httpx.Response, now: datetime | None = None) -> float | None:
    """Parse Retry-After as seconds or an HTTP date. None if missing or unreadable."""
    value = response.headers.get("Retry-After")
    if not value:
        return None
    value = value.strip()
    if value.isdigit():
        return min(float(value), MAX_RETRY_AFTER)
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    seconds = (when - (now or datetime.now(UTC))).total_seconds()
    return min(max(seconds, 0.0), MAX_RETRY_AFTER)


class ArxivClient:
    def __init__(
        self,
        limiter: RateLimiter,
        contact_email: str | None,
        *,
        max_attempts: int = 5,
        backoff_base: float = 3.0,
        timeout: float = 60.0,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ):
        if not contact_email or "@" not in contact_email:
            raise ConfigurationError(
                "Set ARXIV_CONTACT_EMAIL in .env: arXiv asks automated clients for a contact."
            )
        self._limiter = limiter
        self._max_attempts = max_attempts
        self._backoff_base = backoff_base
        self._sleep = sleep
        self._http = httpx.AsyncClient(
            headers={"User-Agent": user_agent(contact_email)},
            timeout=httpx.Timeout(timeout, connect=30.0),
            limits=httpx.Limits(max_connections=1, max_keepalive_connections=1),
            follow_redirects=True,
            transport=transport,
        )

    async def __aenter__(self) -> "ArxivClient":
        return self

    async def __aexit__(self, *exc) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._http.aclose()

    async def get(
        self,
        url: str,
        *,
        params: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> httpx.Response:
        """GET and read the whole body. A 304 Not Modified is returned, not raised, so
        callers using If-None-Match / If-Modified-Since can handle it."""
        async with self.stream(url, params=params, headers=headers) as response:
            await response.aread()
            return response

    @asynccontextmanager
    async def stream(
        self,
        url: str,
        *,
        params: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> AsyncIterator[httpx.Response]:
        """GET with a streamed body (for PDFs). The rate-limiter slot is held until the
        block exits, so no other arXiv request runs while the body downloads."""
        attempt = 0
        while True:
            attempt += 1
            retry_in: float | None = None
            async with self._limiter.slot():
                try:
                    request = self._http.build_request("GET", url, params=params, headers=headers)
                    response = await self._http.send(request, stream=True)
                except httpx.TransportError as e:  # timeouts, connection errors
                    if attempt >= self._max_attempts:
                        raise ArxivError(f"arXiv unreachable after {attempt} attempts: {e}") from e
                    retry_in = backoff_delay(attempt, self._backoff_base)
                    log.warning("arXiv %s: %s; retry %d in %.0fs", url, e, attempt, retry_in)
                else:
                    try:
                        if response.status_code in RETRY_STATUSES:
                            if attempt >= self._max_attempts:
                                raise ArxivHTTPError(response.status_code, str(response.url))
                            retry_in = retry_after_seconds(response) or backoff_delay(
                                attempt, self._backoff_base
                            )
                            log.warning(
                                "arXiv %s: HTTP %d; retry %d in %.0fs",
                                url,
                                response.status_code,
                                attempt,
                                retry_in,
                            )
                        elif response.status_code == 404:
                            raise ArxivNotFoundError(404, str(response.url))
                        elif response.status_code >= 400:
                            raise ArxivHTTPError(response.status_code, str(response.url))
                        else:
                            yield response
                            return
                    finally:
                        await response.aclose()
            # Back off outside the slot, so the wait doesn't count as a request.
            await self._sleep(retry_in)


def create_arxiv_client() -> ArxivClient:
    """The production client: limited across all processes via Postgres, using settings."""
    from hub.core.db import get_engine
    from hub.core.settings import get_settings
    from hub.ingestion.ratelimit import PostgresRateLimiter

    s = get_settings()
    limiter = PostgresRateLimiter(get_engine(), "arxiv", s.arxiv_min_interval_seconds)
    return ArxivClient(
        limiter,
        s.arxiv_contact_email,
        max_attempts=s.arxiv_max_attempts,
        timeout=s.arxiv_timeout_seconds,
    )

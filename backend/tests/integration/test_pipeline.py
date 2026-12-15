"""Whole ingestion runs against a fake arXiv and a real Postgres: run records, idempotency,
conditional requests, failures and backfill. Catalogue and runs are emptied around each test."""

import os
from datetime import date
from pathlib import Path
from urllib.parse import parse_qs

import httpx
import pytest
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import create_async_engine
from support.atom import atom_entry, atom_page

from hub.ingestion.http import ArxivClient, ArxivError
from hub.ingestion.pipeline import backfill, download_pending, ingest_today
from hub.ingestion.ratelimit import LocalRateLimiter
from hub.models import Announcement, IngestionRun, Paper

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not os.getenv("HUB_TEST_DATABASE_URL"), reason="HUB_TEST_DATABASE_URL not set"
    ),
]

FIXTURES = Path(__file__).parent.parent / "fixtures" / "arxiv"
API = (FIXTURES / "api_id_list.xml").read_bytes()
EMPTY_RSS = (FIXTURES / "rss_empty.xml").read_bytes()
PDF = b"%PDF-1.4\n" + b"z" * 3000 + b"\n%%EOF\n"
FOLLOWED = ("cs.LG", "cs.CL")

# Announces the two papers in the recorded API response.
RSS = b"""<?xml version='1.0' encoding='UTF-8'?>
<rss xmlns:arxiv="http://arxiv.org/schemas/atom" xmlns:dc="http://purl.org/dc/elements/1.1/"
     version="2.0"><channel>
  <pubDate>Mon, 14 Dec 2026 00:00:00 -0500</pubDate>
  <item><guid>oai:arXiv.org:1706.03762v7</guid><category>cs.CL</category>
    <category>cs.LG</category><arxiv:announce_type>replace</arxiv:announce_type>
    <dc:rights>http://creativecommons.org/licenses/by/4.0/</dc:rights></item>
  <item><guid>oai:arXiv.org:hep-th/9711200v3</guid><category>hep-th</category>
    <category>cs.LG</category><arxiv:announce_type>replace-cross</arxiv:announce_type></item>
</channel></rss>"""


@pytest.fixture(scope="module", autouse=True)
def migrated():
    from alembic import command

    from hub.cli import _alembic_config

    command.upgrade(_alembic_config(), "head")


@pytest.fixture
async def engine():
    from hub.core.settings import get_settings

    eng = create_async_engine(get_settings().sqlalchemy_async_url)

    async def empty():
        async with eng.begin() as conn:
            await conn.execute(
                text("TRUNCATE papers, authors, ingestion_runs RESTART IDENTITY CASCADE")
            )

    await empty()
    yield eng
    await empty()
    await eng.dispose()


async def no_sleep(_seconds: float) -> None:
    return None


class FakeArxiv:
    """Routes by URL. `rss` is a list of responses, used in order."""

    def __init__(self, rss=(), api=API, search=None, pdf=PDF, api_status=200):
        self.rss = list(rss)
        self.api = api
        self.api_status = api_status
        self.search = search or {}
        self.pdf = pdf
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        url = request.url
        if url.host == "rss.arxiv.org":
            return self.rss.pop(0)
        if url.path.startswith("/pdf/"):
            return httpx.Response(200, content=self.pdf)
        query = parse_qs(url.query.decode())
        if "search_query" in query:
            day = query["search_query"][0].split("submittedDate:[")[1][:8]
            return httpx.Response(200, content=self.search[day])
        return httpx.Response(self.api_status, content=self.api)

    def client(self) -> ArxivClient:
        return ArxivClient(
            LocalRateLimiter(0.0, sleep=no_sleep),
            "tests@example.org",
            transport=httpx.MockTransport(self),
            sleep=no_sleep,
            max_attempts=1,
        )


async def runs(engine):
    async with engine.connect() as conn:
        return (await conn.execute(select(IngestionRun).order_by(IngestionRun.id))).all()


async def count(engine, model):
    async with engine.connect() as conn:
        return (await conn.execute(select(func.count()).select_from(model))).scalar_one()


async def test_daily_run_is_recorded_and_not_repeated(engine):
    fake = FakeArxiv(
        rss=[
            httpx.Response(200, content=RSS, headers={"ETag": '"day-1"'}),
            httpx.Response(304),
            httpx.Response(200, content=RSS, headers={"ETag": '"day-1b"'}),
        ]
    )
    async with fake.client() as client:
        first = await ingest_today(client, engine, FOLLOWED)
        second = await ingest_today(client, engine, FOLLOWED)  # feed unchanged: 304
        third = await ingest_today(client, engine, FOLLOWED)  # new ETag, same day

    assert (first.status, first.target_date) == ("succeeded", date(2026, 12, 14))
    assert first.stats["items"] == 2 and first.stats["papers_new"] == 2
    assert first.stats["announcements_new"] == 3  # 1706.03762 in cs.CL + cs.LG, hep-th in cs.LG
    assert second.stats == {"not_modified": True}
    assert third.stats == {"already_ingested": True}

    rss_requests = [r for r in fake.requests if r.url.host == "rss.arxiv.org"]
    assert "If-None-Match" not in rss_requests[0].headers
    assert rss_requests[1].headers["If-None-Match"] == '"day-1"'

    recorded = await runs(engine)
    assert [(r.status, r.cursor) for r in recorded] == [
        ("succeeded", '"day-1"'),
        ("succeeded", None),
        ("succeeded", '"day-1b"'),
    ]
    assert all(r.finished_at is not None for r in recorded)
    assert recorded[0].stats["new_versions"] == 2
    assert await count(engine, Paper) == 2
    assert await count(engine, Announcement) == 3
    assert len([r for r in fake.requests if "/api/" in r.url.path]) == 1  # enriched once


async def test_force_reingests_the_same_day_without_duplicates(engine):
    fake = FakeArxiv(rss=[httpx.Response(200, content=RSS)] * 2)
    async with fake.client() as client:
        await ingest_today(client, engine, FOLLOWED)
        again = await ingest_today(client, engine, FOLLOWED, force=True)
    assert again.stats["papers_unchanged"] == 2 and again.stats["announcements_new"] == 0
    assert await count(engine, Paper) == 2


async def test_missing_papers_make_a_partial_run(engine):
    rss = RSS.replace(
        b"</channel>",
        b"<item><guid>oai:arXiv.org:1706.99999v1</guid>"
        b"<category>cs.LG</category><arxiv:announce_type>new</arxiv:announce_type>"
        b"</item></channel>",
    )
    fake = FakeArxiv(rss=[httpx.Response(200, content=rss)])
    async with fake.client() as client:
        outcome = await ingest_today(client, engine, FOLLOWED)
    assert outcome.status == "partial"
    assert outcome.stats["api_missing"] == ["1706.99999"]


async def test_empty_feed_is_a_successful_quiet_day(engine):
    fake = FakeArxiv(rss=[httpx.Response(200, content=EMPTY_RSS)])
    async with fake.client() as client:
        outcome = await ingest_today(client, engine, FOLLOWED)
    assert (outcome.status, outcome.target_date) == ("succeeded", date(2026, 12, 15))
    assert outcome.stats["items"] == 0
    assert not [r for r in fake.requests if "/api/" in r.url.path]


async def test_errors_fail_the_run_and_are_recorded(engine):
    fake = FakeArxiv(rss=[httpx.Response(200, content=RSS)], api_status=503)
    async with fake.client() as client:
        with pytest.raises(ArxivError):
            await ingest_today(client, engine, FOLLOWED)
    (run,) = await runs(engine)
    assert run.status == "failed" and "503" in run.error and run.finished_at is not None
    assert run.cursor is None  # a failed run's ETag must not suppress the retry


async def test_backfill_one_run_per_day_and_skips_done_days(engine):
    search = {
        "20261102": atom_page([atom_entry("2611.00010"), atom_entry("2611.00011", 2)], 2),
        "20261103": atom_page([], 0),
        "20261104": atom_page([atom_entry("2611.00030")], 2),  # one page went missing
    }
    fake = FakeArxiv(search=search)
    async with fake.client() as client:
        outcomes = await backfill(client, engine, FOLLOWED, date(2026, 11, 2), date(2026, 11, 4))
        again = await backfill(client, engine, FOLLOWED, date(2026, 11, 2), date(2026, 11, 4))

    assert [(o.target_date.day, o.status) for o in outcomes] == [
        (2, "succeeded"),
        (3, "succeeded"),
        (4, "partial"),  # arXiv said 2 matched, we got 1
    ]
    assert outcomes[2].stats["expected"] == 2
    assert outcomes[0].stats["papers_new"] == 2 and outcomes[0].stats["new_versions"] == 2
    assert again == []  # every day already done: no requests, no new runs
    assert len(fake.requests) == 4  # day 4 asked for a second page, as it should
    assert len(await runs(engine)) == 3
    assert await count(engine, Announcement) == 0  # submission days are not announcements


async def test_download_pending_after_a_run(engine, tmp_path):
    fake = FakeArxiv(rss=[httpx.Response(200, content=RSS)])
    async with fake.client() as client:
        await ingest_today(client, engine, FOLLOWED)
        first = await download_pending(client, engine, tmp_path, limit=1)
        rest = await download_pending(client, engine, tmp_path)
        none_left = await download_pending(client, engine, tmp_path)
    assert first == {"downloaded": 1}
    assert rest == {"downloaded": 1}
    assert not none_left
    assert sorted(p.name for p in tmp_path.rglob("*.pdf")) == [
        "1706.03762v7.pdf",
        "hep-th_9711200v3.pdf",
    ]

"""Storing arXiv metadata in a real Postgres: idempotency, version tracking, authors,
announcements. The catalogue tables are emptied before and after each test."""

import os
from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path

import httpx
import pytest
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import create_async_engine

from hub.ingestion.api import parse_api_feed
from hub.ingestion.enrich import enrich_feed
from hub.ingestion.http import ArxivClient
from hub.ingestion.ratelimit import LocalRateLimiter
from hub.ingestion.rss import RssFeed, RssItem
from hub.ingestion.store import AnnouncementRow, store_batch
from hub.models import Announcement, Author, Document, Paper, PaperAuthor, PaperVersion

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not os.getenv("HUB_TEST_DATABASE_URL"), reason="HUB_TEST_DATABASE_URL not set"
    ),
]

FIXTURE = (Path(__file__).parent.parent / "fixtures" / "arxiv" / "api_id_list.xml").read_bytes()
DAY = date(2026, 12, 14)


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
            await conn.execute(text("TRUNCATE papers, authors RESTART IDENTITY CASCADE"))

    await empty()
    yield eng
    await empty()
    await eng.dispose()


def entries():
    parsed, _ = parse_api_feed(FIXTURE)
    return {e.arxiv_id: e for e in parsed}


async def store(engine, items, announcements=()):
    async with engine.begin() as conn:
        return await store_batch(conn, items, announcements)


async def scalar(engine, query):
    async with engine.connect() as conn:
        return (await conn.execute(query)).scalar_one()


async def test_new_papers_versions_and_authors(engine):
    e = entries()
    stats = await store(engine, list(e.values()))
    assert (stats.papers_new, stats.papers_updated, stats.papers_unchanged) == (2, 0, 0)
    assert stats.versions_new == 4  # v1 + latest, for each
    assert sorted((v.arxiv_id, v.version) for v in stats.new_versions) == [
        ("1706.03762", 7),
        ("hep-th/9711200", 3),
    ]
    assert stats.authors_linked == 9

    async with engine.connect() as conn:
        paper = (await conn.execute(select(Paper).where(Paper.arxiv_id == "1706.03762"))).one()
        assert paper.latest_version == 7
        assert paper.categories == ["cs.CL", "cs.LG"]
        versions = (
            await conn.execute(
                select(PaperVersion.version, PaperVersion.submitted_at)
                .where(PaperVersion.paper_id == paper.id)
                .order_by(PaperVersion.version)
            )
        ).all()
        assert versions == [
            (1, datetime(2017, 6, 12, 17, 57, 34, tzinfo=UTC)),
            (7, datetime(2023, 8, 2, 0, 41, 18, tzinfo=UTC)),
        ]
        names = (
            (
                await conn.execute(
                    select(Author.name)
                    .join(PaperAuthor, PaperAuthor.author_id == Author.id)
                    .where(PaperAuthor.paper_id == paper.id)
                    .order_by(PaperAuthor.position)
                )
            )
            .scalars()
            .all()
        )
        assert names[:2] == ["Ashish Vaswani", "Noam Shazeer"] and len(names) == 8


async def test_storing_twice_changes_nothing(engine):
    e = list(entries().values())
    await store(engine, e)
    again = await store(engine, e)
    assert (again.papers_new, again.papers_unchanged, again.versions_new) == (0, 2, 0)
    assert again.new_versions == []
    assert await scalar(engine, select(func.count()).select_from(Paper)) == 2
    assert await scalar(engine, select(func.count()).select_from(PaperVersion)) == 4
    assert await scalar(engine, select(func.count()).select_from(PaperAuthor)) == 9
    assert await scalar(engine, select(func.count()).select_from(Author)) == 9
    assert await scalar(engine, select(func.count()).select_from(Document)) == 2  # PDFs queued


async def test_newer_version_updates_and_keeps_license(engine):
    v7 = replace(
        entries()["1706.03762"], license="http://arxiv.org/licenses/nonexclusive-distrib/1.0/"
    )
    await store(engine, [v7])
    v8 = replace(v7, version=8, title="Attention Is Still All You Need", license=None)
    stats = await store(engine, [v8])
    assert stats.papers_updated == 1
    assert [(v.version, v.pdf_url) for v in stats.new_versions] == [
        (8, "https://arxiv.org/pdf/1706.03762v8")
    ]
    async with engine.connect() as conn:
        paper = (await conn.execute(select(Paper))).one()
    assert (paper.latest_version, paper.title) == (8, "Attention Is Still All You Need")
    assert paper.license == "http://arxiv.org/licenses/nonexclusive-distrib/1.0/"


async def test_older_metadata_never_overwrites_newer(engine):
    v7 = entries()["1706.03762"]
    await store(engine, [v7])
    stats = await store(engine, [replace(v7, version=6, title="Old title")])
    assert stats.papers_stale == 1 and stats.new_versions == []
    assert await scalar(engine, select(Paper.title)) == "Attention Is All You Need"
    assert await scalar(engine, select(Paper.latest_version)) == 7


async def test_authors_shared_across_papers_and_same_name_coauthors(engine):
    base = entries()["1706.03762"]
    first = replace(base, authors=("Wei Zhang", "Wei Zhang", "Noam Shazeer"))
    second = replace(base, arxiv_id="2612.00001", authors=("Noam  Shazeer", "Ashish Vaswani"))
    stats = await store(engine, [first, second])
    assert stats.authors_linked == 5
    # Wei Zhang, Noam Shazeer, Ashish Vaswani: one row each, shared between papers
    assert await scalar(engine, select(func.count()).select_from(Author)) == 3
    assert await scalar(engine, select(func.count()).select_from(PaperAuthor)) == 5


async def test_announcements_are_recorded_once_and_orphans_counted(engine):
    e = entries()
    rows = [
        AnnouncementRow("1706.03762", DAY, "cs.LG", "cross", 7),
        AnnouncementRow("1706.03762", DAY, "cs.CL", "new", 7),
        AnnouncementRow("1706.99999", DAY, "cs.LG", "new", 1),  # not in the catalogue
    ]
    first = await store(engine, [e["1706.03762"]], rows)
    assert (first.announcements_new, first.announcements_orphaned) == (2, 1)
    again = await store(engine, [e["1706.03762"]], rows)
    assert again.announcements_new == 0
    assert await scalar(engine, select(func.count()).select_from(Announcement)) == 2


async def no_sleep(_seconds: float) -> None:
    return None


async def test_enrich_feed_end_to_end(engine):
    def rss_item(arxiv_id, version, categories, license=None):
        return RssItem(arxiv_id, version, "new", "T", "A", (), tuple(categories), license=license)

    feed = RssFeed(
        announce_date=DAY,
        items=(
            rss_item(
                "1706.03762", 7, ["cs.CL", "cs.LG"], "http://creativecommons.org/licenses/by/4.0/"
            ),
            rss_item("hep-th/9711200", 3, ["hep-th"]),
            rss_item("1706.99999", 1, ["cs.LG"]),
        ),
    )
    requests: list[httpx.Request] = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, content=FIXTURE)

    client = ArxivClient(
        LocalRateLimiter(0.0, sleep=no_sleep),
        "tests@example.org",
        transport=httpx.MockTransport(handler),
        sleep=no_sleep,
    )
    async with client:
        stats = await enrich_feed(client, engine, feed, ["cs.LG", "cs.AI"], batch_size=2)

    assert len(requests) == 2  # batches of 2 and 1
    assert stats.papers_new == 2
    assert stats.api_missing == ["1706.99999"]
    assert stats.announcements_new == 2  # 1706.03762 in cs.LG, hep-th/9711200 under hep-th
    assert stats.announcements_orphaned == 1
    assert len(stats.new_versions) == 2
    license = await scalar(engine, select(Paper.license).where(Paper.arxiv_id == "1706.03762"))
    assert license == "http://creativecommons.org/licenses/by/4.0/"

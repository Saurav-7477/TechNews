"""The documents lifecycle in a real Postgres: queued by store_batch, then downloaded,
unavailable or failed by fetch_document. The catalogue is emptied around each test."""

import hashlib
import os
from pathlib import Path

import httpx
import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import create_async_engine

from hub.ingestion.api import parse_api_feed
from hub.ingestion.http import ArxivClient
from hub.ingestion.pdf import MAX_ATTEMPTS, fetch_document, pending_downloads
from hub.ingestion.ratelimit import LocalRateLimiter
from hub.ingestion.store import store_batch
from hub.models import Document

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not os.getenv("HUB_TEST_DATABASE_URL"), reason="HUB_TEST_DATABASE_URL not set"
    ),
]

FIXTURE = (Path(__file__).parent.parent / "fixtures" / "arxiv" / "api_id_list.xml").read_bytes()
PDF = b"%PDF-1.5\n" + b"y" * 5000 + b"\n%%EOF\n"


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


async def no_sleep(_seconds: float) -> None:
    return None


class FakeArxiv:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.urls: list[str] = []

    def __call__(self, request):
        self.urls.append(str(request.url))
        return self.responses.pop(0)

    def client(self) -> ArxivClient:
        return ArxivClient(
            LocalRateLimiter(0.0, sleep=no_sleep),
            "tests@example.org",
            transport=httpx.MockTransport(self),
            sleep=no_sleep,
            max_attempts=1,
        )


async def queued(engine) -> dict[str, int]:
    """Store the recorded API entries; return arxiv_id -> queued document id."""
    entries, _ = parse_api_feed(FIXTURE)
    async with engine.begin() as conn:
        await store_batch(conn, entries)
    ids = await pending_downloads(engine)
    async with engine.connect() as conn:
        rows = await conn.execute(
            text(
                "SELECT p.arxiv_id, d.id FROM documents d JOIN papers p ON p.id = d.paper_id"
                " WHERE d.id = ANY(:ids)"
            ),
            {"ids": ids},
        )
        return dict(rows.all())


async def document(engine, document_id):
    async with engine.connect() as conn:
        return (await conn.execute(select(Document).where(Document.id == document_id))).one()


async def test_new_versions_are_queued_once(engine):
    docs = await queued(engine)
    assert set(docs) == {"1706.03762", "hep-th/9711200"}
    entries, _ = parse_api_feed(FIXTURE)
    async with engine.begin() as conn:
        await store_batch(conn, entries)  # same versions again: nothing new queued
    assert len(await pending_downloads(engine)) == 2
    d = await document(engine, docs["1706.03762"])
    assert (d.source, d.version, d.status, d.attempts) == ("arxiv", 7, "pending", 0)


async def test_successful_download(engine, tmp_path):
    doc_id = (await queued(engine))["hep-th/9711200"]
    fake = FakeArxiv(httpx.Response(200, content=PDF))
    async with fake.client() as client:
        assert await fetch_document(client, engine, doc_id, tmp_path) == "downloaded"
    assert fake.urls == ["https://export.arxiv.org/pdf/hep-th/9711200v3"]

    d = await document(engine, doc_id)
    assert (d.status, d.attempts, d.error) == ("downloaded", 1, None)
    assert d.storage_path == "pdfs/9711/hep-th_9711200v3.pdf"
    assert d.sha256 == hashlib.sha256(PDF).hexdigest() and d.bytes == len(PDF)
    assert (tmp_path / d.storage_path).read_bytes() == PDF

    # Done means done: no second request, even if asked again.
    async with FakeArxiv().client() as client:
        assert await fetch_document(client, engine, doc_id, tmp_path) is None
    assert doc_id not in await pending_downloads(engine)


async def test_404_marks_unavailable_without_retrying(engine, tmp_path):
    doc_id = (await queued(engine))["1706.03762"]
    async with FakeArxiv(httpx.Response(404)).client() as client:
        assert await fetch_document(client, engine, doc_id, tmp_path) == "unavailable"
    d = await document(engine, doc_id)
    assert d.status == "unavailable" and "404" in d.error and d.storage_path is None
    assert doc_id not in await pending_downloads(engine)


async def test_failures_are_retried_then_given_up(engine, tmp_path):
    doc_id = (await queued(engine))["1706.03762"]
    fake = FakeArxiv(*[httpx.Response(200, html="<html>busy</html>")] * MAX_ATTEMPTS)
    async with fake.client() as client:
        for attempt in range(1, MAX_ATTEMPTS + 1):
            assert doc_id in await pending_downloads(engine)
            assert await fetch_document(client, engine, doc_id, tmp_path) == "failed"
            assert (await document(engine, doc_id)).attempts == attempt
        assert await fetch_document(client, engine, doc_id, tmp_path) is None  # gave up
    d = await document(engine, doc_id)
    assert d.status == "failed" and "did not return a PDF" in d.error
    assert doc_id not in await pending_downloads(engine)
    assert len(fake.urls) == MAX_ATTEMPTS
    assert list(tmp_path.rglob("*")) == [] or all(p.is_dir() for p in tmp_path.rglob("*"))


async def test_a_failed_download_can_succeed_later(engine, tmp_path):
    doc_id = (await queued(engine))["1706.03762"]
    fake = FakeArxiv(httpx.Response(503), httpx.Response(200, content=PDF))
    async with fake.client() as client:
        assert await fetch_document(client, engine, doc_id, tmp_path) == "failed"
        assert await fetch_document(client, engine, doc_id, tmp_path) == "downloaded"
    d = await document(engine, doc_id)
    assert (d.status, d.attempts, d.error) == ("downloaded", 2, None)

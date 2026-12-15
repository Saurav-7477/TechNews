"""Ingestion runs: the steps of rss.py, enrich.py, store.py and pdf.py, recorded in
ingestion_runs so every run can be checked afterwards (`hub ingest runs`).

    ingest_today      RSS feed -> API metadata -> catalogue          one run, source 'rss'
    backfill          API search by submission date -> catalogue     one run per day, 'backfill'
    download_pending  queued PDFs -> data/pdfs                       counted, not a run

Run status:
    succeeded  everything announced was stored
    partial    stored, but something was missing or unreadable (see stats)
    failed     stopped by an error (see error); safe to run again, every step is idempotent

A day is ingested once: a later run for a date that already has a succeeded run stops early,
unless forced. The RSS ETag is kept in ingestion_runs.cursor, so an unchanged feed costs a
single 304 response.
"""

import logging
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import func, insert, select, update
from sqlalchemy.ext.asyncio import AsyncEngine

from hub.ingestion.api import BATCH_SIZE, search_submitted
from hub.ingestion.enrich import enrich_feed
from hub.ingestion.http import ArxivClient
from hub.ingestion.pdf import DEFAULT_MAX_BYTES, fetch_document, pending_downloads
from hub.ingestion.rss import fetch_feed
from hub.ingestion.store import IngestStats, store_batch
from hub.models import IngestionRun

log = logging.getLogger(__name__)


@dataclass
class RunOutcome:
    run_id: int
    source: str
    status: str
    target_date: date | None = None
    stats: dict[str, Any] = field(default_factory=dict)


async def _open_run(engine: AsyncEngine, source: str, target_date: date | None = None) -> int:
    async with engine.begin() as conn:
        return (
            await conn.execute(
                insert(IngestionRun)
                .values(source=source, target_date=target_date, status="running")
                .returning(IngestionRun.id)
            )
        ).scalar_one()


async def _close_run(engine: AsyncEngine, outcome: RunOutcome, **extra: Any) -> RunOutcome:
    async with engine.begin() as conn:
        await conn.execute(
            update(IngestionRun)
            .where(IngestionRun.id == outcome.run_id)
            .values(
                status=outcome.status,
                target_date=outcome.target_date,
                stats=outcome.stats,
                finished_at=func.now(),
                **extra,
            )
        )
    log.info(
        "Ingestion run %d (%s, %s): %s",
        outcome.run_id,
        outcome.source,
        outcome.target_date,
        outcome.status,
        extra={"run_id": outcome.run_id, "status": outcome.status, "stats": outcome.stats},
    )
    return outcome


async def _fail_run(engine: AsyncEngine, outcome: RunOutcome, error: BaseException) -> None:
    outcome.status = "failed"
    await _close_run(engine, outcome, error=f"{type(error).__name__}: {error}"[:2000])


async def _already_succeeded(
    engine: AsyncEngine, source: str, day: date, exclude_run: int | None = None
) -> bool:
    query = select(IngestionRun.id).where(
        IngestionRun.source == source,
        IngestionRun.target_date == day,
        IngestionRun.status.in_(("succeeded", "partial")),
    )
    if exclude_run is not None:
        query = query.where(IngestionRun.id != exclude_run)
    async with engine.connect() as conn:
        found = await conn.execute(query.limit(1))
        return found.first() is not None


async def _last_etag(engine: AsyncEngine) -> str | None:
    async with engine.connect() as conn:
        return (
            await conn.execute(
                select(IngestionRun.cursor)
                .where(
                    IngestionRun.source == "rss",
                    IngestionRun.status.in_(("succeeded", "partial")),
                    IngestionRun.cursor.is_not(None),
                )
                .order_by(IngestionRun.id.desc())
                .limit(1)
            )
        ).scalar_one_or_none()


def _status_for(stats: IngestStats, *, unreadable: int = 0, short: int = 0) -> str:
    problems = (
        len(stats.api_missing)
        + stats.api_skipped
        + stats.announcements_orphaned
        + unreadable
        + short
    )
    return "partial" if problems else "succeeded"


async def ingest_today(
    client: ArxivClient,
    engine: AsyncEngine,
    categories: Iterable[str],
    *,
    force: bool = False,
) -> RunOutcome:
    """Ingest the current RSS feed. force=True ignores the stored ETag and earlier runs."""
    categories = tuple(categories)
    outcome = RunOutcome(await _open_run(engine, "rss"), "rss", "running")
    try:
        etag = None if force else await _last_etag(engine)
        feed = await fetch_feed(client, categories, etag=etag)
        if feed is None:
            outcome.status, outcome.stats = "succeeded", {"not_modified": True}
            return await _close_run(engine, outcome)

        outcome.target_date = feed.announce_date
        if (
            not force
            and feed.announce_date
            and await _already_succeeded(engine, "rss", feed.announce_date, outcome.run_id)
        ):
            outcome.status, outcome.stats = "succeeded", {"already_ingested": True}
            return await _close_run(engine, outcome, cursor=feed.etag)

        stats = await enrich_feed(client, engine, feed, categories)
        outcome.stats = {"items": len(feed.items), "rss_skipped": feed.skipped, **stats.summary()}
        outcome.status = _status_for(stats, unreadable=feed.skipped)
        return await _close_run(engine, outcome, cursor=feed.etag)
    except BaseException as e:
        await _fail_run(engine, outcome, e)
        raise


def days_between(start: date, end: date) -> list[date]:
    if end < start:
        raise ValueError(f"--to ({end}) is before --from ({start})")
    return [start + timedelta(days=n) for n in range((end - start).days + 1)]


async def backfill_day(
    client: ArxivClient,
    engine: AsyncEngine,
    categories: Iterable[str],
    day: date,
    *,
    force: bool = False,
) -> RunOutcome | None:
    """Store every paper first submitted on `day`. None if the day was already done.
    No announcements are recorded: the API knows submission dates, not announcement days."""
    if not force and await _already_succeeded(engine, "backfill", day):
        return None
    outcome = RunOutcome(await _open_run(engine, "backfill", day), "backfill", "running", day)
    try:
        result = await search_submitted(client, categories, day)
        stats = IngestStats(api_skipped=result.skipped)
        entries = list(result.entries)
        for start in range(0, len(entries), BATCH_SIZE):
            async with engine.begin() as conn:
                stats.merge(await store_batch(conn, entries[start : start + BATCH_SIZE]))
        short = max(result.total - len(entries) - result.skipped, 0)
        outcome.stats = {"found": len(entries), "expected": result.total, **stats.summary()}
        outcome.status = _status_for(stats, short=short)
        return await _close_run(engine, outcome)
    except BaseException as e:
        await _fail_run(engine, outcome, e)
        raise


async def backfill(
    client: ArxivClient,
    engine: AsyncEngine,
    categories: Iterable[str],
    start: date,
    end: date,
    *,
    force: bool = False,
) -> list[RunOutcome]:
    categories = tuple(categories)
    outcomes = []
    for day in days_between(start, end):
        outcome = await backfill_day(client, engine, categories, day, force=force)
        if outcome is None:
            log.info("Backfill %s: already done, skipped", day)
        else:
            outcomes.append(outcome)
    return outcomes


async def download_pending(
    client: ArxivClient,
    engine: AsyncEngine,
    data_dir: Path,
    *,
    limit: int | None = None,
    max_bytes: int = DEFAULT_MAX_BYTES,
) -> Counter[str]:
    """Download queued PDFs one by one (the rate limiter paces them). Counts by status."""
    counts: Counter[str] = Counter()
    for document_id in await pending_downloads(engine, limit):
        status = await fetch_document(client, engine, document_id, data_dir, max_bytes=max_bytes)
        counts[status or "skipped"] += 1
    return counts

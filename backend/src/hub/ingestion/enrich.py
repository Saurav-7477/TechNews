"""From a day's RSS feed to stored papers: look each announced paper up in the API and
store it, one transaction per batch of 100, so a failure loses at most one batch."""

import logging
from collections.abc import Iterable
from dataclasses import replace

from sqlalchemy.ext.asyncio import AsyncEngine

from hub.ingestion.api import BATCH_SIZE, batched, fetch_metadata
from hub.ingestion.http import ArxivClient
from hub.ingestion.rss import RssFeed
from hub.ingestion.store import AnnouncementRow, IngestStats, store_batch

log = logging.getLogger(__name__)


def announcements_from_feed(feed: RssFeed, followed: Iterable[str]) -> list[AnnouncementRow]:
    """One row per item and followed category, e.g. a paper in cs.LG and cs.AI gives two."""
    if feed.is_empty:
        return []
    if feed.announce_date is None:
        raise ValueError("The feed has items but no date; cannot record announcements")
    followed = tuple(followed)
    rows: list[AnnouncementRow] = []
    for item in feed.items:
        categories = item.followed_categories(followed)
        if not categories:
            log.warning(
                "%s is in none of %s; recorded under its first category", item.arxiv_id, followed
            )
            categories = item.categories[:1]
        rows.extend(
            AnnouncementRow(
                item.arxiv_id, feed.announce_date, category, item.announce_type, item.version
            )
            for category in categories
        )
    return rows


async def enrich_feed(
    client: ArxivClient,
    engine: AsyncEngine,
    feed: RssFeed,
    followed: Iterable[str],
    *,
    batch_size: int = BATCH_SIZE,
) -> IngestStats:
    stats = IngestStats()
    rows = announcements_from_feed(feed, followed)
    licenses = {item.arxiv_id: item.license for item in feed.items if item.license}
    ids = list(dict.fromkeys(item.arxiv_id for item in feed.items))

    for batch in batched(ids, batch_size):
        lookup = await fetch_metadata(client, batch, batch_size=batch_size)
        entries = [replace(e, license=licenses.get(e.arxiv_id)) for e in lookup.entries]
        wanted = set(batch)
        async with engine.begin() as conn:
            batch_stats = await store_batch(
                conn, entries, [r for r in rows if r.arxiv_id in wanted]
            )
        batch_stats.api_missing = list(lookup.missing)
        batch_stats.api_skipped = lookup.skipped
        stats.merge(batch_stats)
        log.info("Stored batch of %d: %s", len(batch), batch_stats.summary())
    return stats

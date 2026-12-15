"""Discovery: what did arXiv announce today?

arXiv's RSS feed (https://info.arxiv.org/help/rss_specifications.html) lists one day's
announcements for the requested categories, refreshed at midnight US Eastern. Each item says
which paper and version was announced and why:

    new            first appearance, primary category is one we follow
    cross          first appearance, cross-listed into one of our categories
    replace        a new version of a paper whose primary category we follow
    replace-cross  a new version of a paper cross-listed into one of our categories

The feed is empty (a channel with no items) on weekends and arXiv holidays.

The feed only names papers; full metadata (all versions, dates, authors) comes from the API
in the next step, so this module only extracts what discovery needs and what is cheap to keep.

Parsing uses the standard library. Python 3.12 bundles expat >= 2.4, which refuses the
entity-expansion ("billion laughs") attacks that defusedxml exists to stop, and ElementTree
never fetches external entities.
"""

import logging
import re
import xml.etree.ElementTree as ET
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from datetime import date
from email.utils import parsedate_to_datetime

from hub.ingestion.http import RSS_URL, ArxivClient, ArxivError

log = logging.getLogger(__name__)

ANNOUNCE_TYPES = frozenset({"new", "cross", "replace", "replace-cross"})

_NS = {
    "arxiv": "http://arxiv.org/schemas/atom",
    "dc": "http://purl.org/dc/elements/1.1/",
}

# 2412.01234v2 (since 2007) or cs/0112017v1 (older, archive/number).
_VERSIONED_ID = re.compile(
    r"(?P<id>\d{4}\.\d{4,5}|[a-z][a-z\-]*(?:\.[A-Z]{2})?/\d{7})v(?P<version>\d+)"
)
_DESCRIPTION = re.compile(
    r"^\s*arXiv:(?P<versioned>\S+)\s+Announce Type:\s*(?P<type>\S+)\s*(?:Abstract:\s*)?",
)
_SPACES = re.compile(r"\s+")


class RssParseError(ArxivError):
    """The response was not a readable arXiv RSS feed."""


@dataclass(frozen=True)
class RssItem:
    arxiv_id: str  # without version, e.g. "2412.01234"
    version: int
    announce_type: str  # one of ANNOUNCE_TYPES
    title: str
    abstract: str
    authors: tuple[str, ...]  # best effort; the API gives the authoritative list
    categories: tuple[str, ...]
    license: str | None = None
    doi: str | None = None
    journal_ref: str | None = None

    def followed_categories(self, followed: Iterable[str]) -> tuple[str, ...]:
        """The item's categories that we subscribe to: one announcement row each."""
        wanted = {c.lower() for c in followed}
        return tuple(c for c in self.categories if c.lower() in wanted)


@dataclass(frozen=True)
class RssFeed:
    announce_date: date | None  # None only if the feed carries no date at all
    items: tuple[RssItem, ...]
    skipped: int = 0  # items we could not read; logged, counted in run stats
    etag: str | None = field(default=None, compare=False)
    last_modified: str | None = field(default=None, compare=False)

    @property
    def is_empty(self) -> bool:
        """True on weekends and holidays: nothing was announced."""
        return not self.items


def feed_url(categories: Iterable[str]) -> str:
    joined = "+".join(c.strip() for c in categories if c.strip())
    if not joined:
        raise ValueError("At least one arXiv category is needed")
    return RSS_URL + joined


def split_versioned_id(value: str) -> tuple[str, int] | None:
    """'oai:arXiv.org:2412.01234v2' or '2412.01234v2' -> ('2412.01234', 2)."""
    match = _VERSIONED_ID.search(value)
    if not match:
        return None
    return match["id"], int(match["version"])


def _text(element: ET.Element, path: str) -> str | None:
    found = element.find(path, _NS)
    if found is None or found.text is None:
        return None
    value = found.text.strip()
    return value or None


def _rfc822_date(value: str | None) -> date | None:
    if not value:
        return None
    try:
        # The date as arXiv states it (US Eastern), not converted to UTC.
        return parsedate_to_datetime(value).date()
    except (TypeError, ValueError):
        return None


def _parse_item(item: ET.Element) -> RssItem:
    description = _text(item, "description") or ""
    described = _DESCRIPTION.match(description)

    ids = split_versioned_id(_text(item, "guid") or "")
    if ids is None and described:
        ids = split_versioned_id(described["versioned"])
    if ids is None:
        raise ValueError(f"no versioned arXiv id in guid or description: {description[:80]!r}")

    announce_type = _text(item, "arxiv:announce_type") or (described and described["type"])
    if announce_type not in ANNOUNCE_TYPES:
        raise ValueError(f"{ids[0]}: unknown announce type {announce_type!r}")

    abstract = description[described.end() :] if described else description
    creators = _text(item, "dc:creator") or ""
    return RssItem(
        arxiv_id=ids[0],
        version=ids[1],
        announce_type=announce_type,
        title=_SPACES.sub(" ", _text(item, "title") or ""),
        abstract=abstract.strip(),
        authors=tuple(a.strip() for a in creators.split(",") if a.strip()),
        categories=tuple(c.text.strip() for c in item.findall("category") if c.text),
        license=_text(item, "dc:rights"),
        doi=_text(item, "arxiv:DOI"),
        journal_ref=_text(item, "arxiv:journal_reference"),
    )


def parse_rss(content: bytes | str) -> RssFeed:
    """Parse one feed. Unreadable items are skipped and counted, not fatal; an unreadable
    document raises RssParseError."""
    try:
        root = ET.fromstring(content)
    except ET.ParseError as e:
        raise RssParseError(f"arXiv RSS is not valid XML: {e}") from e
    channel = root.find("channel")
    if root.tag != "rss" or channel is None:
        raise RssParseError(f"Not an RSS document (root element <{root.tag}>)")

    items: list[RssItem] = []
    seen: set[tuple[str, int]] = set()
    skipped = 0
    for element in channel.iterfind("item"):
        try:
            item = _parse_item(element)
        except ValueError as e:
            skipped += 1
            log.warning("Skipping RSS item: %s", e)
            continue
        key = (item.arxiv_id, item.version)
        if key not in seen:  # a paper can appear once per feed; guard against repeats
            seen.add(key)
            items.append(item)

    announce_date = _rfc822_date(_text(channel, "pubDate"))
    if announce_date is None:
        first = channel.find("item")
        announce_date = _rfc822_date(_text(first, "pubDate")) if first is not None else None
    return RssFeed(announce_date=announce_date, items=tuple(items), skipped=skipped)


async def fetch_feed(
    client: ArxivClient,
    categories: Iterable[str],
    *,
    etag: str | None = None,
    last_modified: str | None = None,
) -> RssFeed | None:
    """Fetch and parse today's feed. Pass the etag / last_modified of the last feed seen to
    make a conditional request: None means arXiv says nothing changed since then (HTTP 304)."""
    headers: dict[str, str] = {}
    if etag:
        headers["If-None-Match"] = etag
    if last_modified:
        headers["If-Modified-Since"] = last_modified
    response = await client.get(feed_url(categories), headers=headers)
    if response.status_code == 304:
        log.info("arXiv RSS not modified since last fetch")
        return None
    feed = parse_rss(response.content)
    log.info(
        "arXiv RSS for %s: %d items (%d skipped)",
        feed.announce_date,
        len(feed.items),
        feed.skipped,
        extra={"announce_date": str(feed.announce_date), "items": len(feed.items)},
    )
    return replace(
        feed,
        etag=response.headers.get("ETag"),
        last_modified=response.headers.get("Last-Modified"),
    )

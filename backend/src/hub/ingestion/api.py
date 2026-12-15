"""Enrichment: full metadata for known arXiv IDs from the arXiv API (Atom).

    GET https://export.arxiv.org/api/query?id_list=2412.01234,hep-th/9711200&max_results=2

Behaviour worth knowing (seen in recorded responses, tests/fixtures/arxiv/api_id_list.xml):
- With unversioned IDs, each entry describes the *latest* version.
- Entries do not come back in the order requested.
- IDs that do not exist are simply absent: no error, no entry.
- <published> is when v1 was submitted, <updated> when the latest version was. Dates of the
  versions in between are not in the API; OAI-PMH (Phase 6) can fill them in.
- There is no license field; the RSS feed has it.

Spec: https://info.arxiv.org/help/api/user-manual.html
"""

import logging
import re
import xml.etree.ElementTree as ET
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from datetime import date, datetime

from hub.ingestion.http import API_URL, ArxivClient, ArxivError
from hub.ingestion.rss import split_versioned_id

log = logging.getLogger(__name__)

BATCH_SIZE = 100  # arXiv's recommended maximum for one id_list query

_NS = {
    "atom": "http://www.w3.org/2005/Atom",
    "arxiv": "http://arxiv.org/schemas/atom",
    "opensearch": "http://a9.com/-/spec/opensearch/1.1/",
}
_SPACES = re.compile(r"\s+")


class ApiParseError(ArxivError):
    """The response was not a readable arXiv API (Atom) feed."""


@dataclass(frozen=True)
class ArxivEntry:
    arxiv_id: str  # without version
    version: int  # the latest version
    title: str
    abstract: str
    authors: tuple[str, ...]  # in paper order
    primary_category: str
    categories: tuple[str, ...]  # primary first, then cross-lists
    published_at: datetime  # v1 submitted
    updated_at: datetime  # latest version submitted
    comments: str | None = None
    journal_ref: str | None = None
    doi: str | None = None
    license: str | None = None  # not in the API; filled in from RSS when known

    @property
    def abs_url(self) -> str:
        return f"https://arxiv.org/abs/{self.arxiv_id}"

    def pdf_url(self, version: int | None = None) -> str:
        return f"https://arxiv.org/pdf/{self.arxiv_id}v{version or self.version}"


@dataclass(frozen=True)
class Lookup:
    entries: tuple[ArxivEntry, ...]
    missing: tuple[str, ...]  # requested IDs arXiv returned nothing for
    skipped: int = 0  # entries we could not read


def _clean(text: str | None) -> str | None:
    if text is None:
        return None
    value = _SPACES.sub(" ", text).strip()
    return value or None


def _timestamp(value: str | None) -> datetime:
    if not value:
        raise ValueError("missing date")
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _parse_entry(entry: ET.Element) -> ArxivEntry:
    raw_id = entry.findtext("atom:id", "", _NS)
    ids = split_versioned_id(raw_id)
    if ids is None:
        # arXiv reports some errors as an entry, e.g. <id>http://arxiv.org/api/errors#...</id>
        title = _clean(entry.findtext("atom:title", "", _NS))
        raise ValueError(f"not a paper entry: {raw_id!r} ({title})")

    primary = entry.find("arxiv:primary_category", _NS)
    categories = [c.get("term", "") for c in entry.findall("atom:category", _NS)]
    categories = [c for c in categories if c]
    primary_category = primary.get("term") if primary is not None else None
    primary_category = primary_category or (categories[0] if categories else None)
    if not primary_category:
        raise ValueError(f"{ids[0]}: no category")
    ordered = [primary_category, *(c for c in categories if c != primary_category)]

    title = _clean(entry.findtext("atom:title", None, _NS))
    abstract = _clean(entry.findtext("atom:summary", None, _NS))
    if not title or not abstract:
        raise ValueError(f"{ids[0]}: missing title or abstract")

    authors = [
        _clean(a.findtext("atom:name", None, _NS)) for a in entry.findall("atom:author", _NS)
    ]
    return ArxivEntry(
        arxiv_id=ids[0],
        version=ids[1],
        title=title,
        abstract=abstract,
        authors=tuple(a for a in authors if a),
        primary_category=primary_category,
        categories=tuple(dict.fromkeys(ordered)),
        published_at=_timestamp(entry.findtext("atom:published", None, _NS)),
        updated_at=_timestamp(entry.findtext("atom:updated", None, _NS)),
        comments=_clean(entry.findtext("arxiv:comment", None, _NS)),
        journal_ref=_clean(entry.findtext("arxiv:journal_ref", None, _NS)),
        doi=_clean(entry.findtext("arxiv:doi", None, _NS)),
    )


@dataclass(frozen=True)
class ApiPage:
    entries: list[ArxivEntry]
    skipped: int  # unreadable entries
    total: int | None  # opensearch:totalResults: matches for the whole query


def parse_api_page(content: bytes | str) -> ApiPage:
    try:
        root = ET.fromstring(content)
    except ET.ParseError as e:
        raise ApiParseError(f"arXiv API response is not valid XML: {e}") from e
    if root.tag != f"{{{_NS['atom']}}}feed":
        raise ApiParseError(f"Not an Atom feed (root element <{root.tag}>)")

    entries: list[ArxivEntry] = []
    skipped = 0
    for element in root.iterfind("atom:entry", _NS):
        try:
            entries.append(_parse_entry(element))
        except ValueError as e:
            skipped += 1
            log.warning("Skipping API entry: %s", e)
    total = root.findtext("opensearch:totalResults", None, _NS)
    return ApiPage(entries, skipped, int(total) if total and total.isdigit() else None)


def parse_api_feed(content: bytes | str) -> tuple[list[ArxivEntry], int]:
    """Entries in the response and the number of unreadable ones skipped."""
    page = parse_api_page(content)
    return page.entries, page.skipped


def batched(items: Sequence[str], size: int) -> Iterator[Sequence[str]]:
    for start in range(0, len(items), size):
        yield items[start : start + size]


async def fetch_metadata(
    client: ArxivClient, arxiv_ids: Iterable[str], *, batch_size: int = BATCH_SIZE
) -> Lookup:
    """Latest metadata for each ID (base IDs, no version), batch_size IDs per request."""
    wanted = list(dict.fromkeys(arxiv_ids))  # unique, order kept
    found: dict[str, ArxivEntry] = {}
    skipped = 0
    for batch in batched(wanted, batch_size):
        response = await client.get(
            API_URL, params={"id_list": ",".join(batch), "max_results": str(len(batch))}
        )
        entries, bad = parse_api_feed(response.content)
        skipped += bad
        for entry in entries:
            found[entry.arxiv_id] = entry
    missing = tuple(i for i in wanted if i not in found)
    if missing:
        log.warning("arXiv API returned nothing for %d IDs: %s", len(missing), missing[:10])
    return Lookup(
        entries=tuple(found[i] for i in wanted if i in found),
        missing=missing,
        skipped=skipped,
    )


# --- backfill: search by submission date ------------------------------------------------

SEARCH_PAGE_SIZE = 200


@dataclass(frozen=True)
class SearchResult:
    entries: tuple[ArxivEntry, ...]
    skipped: int
    total: int  # what arXiv said matched; more than len(entries) + skipped means pages failed


def submitted_query(categories: Iterable[str], day: date) -> str:
    """Papers first submitted on `day` (00:00-23:59 GMT) in any of the categories."""
    cats = " OR ".join(f"cat:{c}" for c in categories)
    stamp = day.strftime("%Y%m%d")
    return f"({cats}) AND submittedDate:[{stamp}0000 TO {stamp}2359]"


async def search_submitted(
    client: ArxivClient,
    categories: Iterable[str],
    day: date,
    *,
    page_size: int = SEARCH_PAGE_SIZE,
) -> SearchResult:
    """All papers submitted on `day`, page by page (each page is one rate-limited request)."""
    query = submitted_query(categories, day)
    found: dict[str, ArxivEntry] = {}
    skipped = 0
    total = 0
    start = 0
    while True:
        response = await client.get(
            API_URL,
            params={
                "search_query": query,
                "start": str(start),
                "max_results": str(page_size),
                "sortBy": "submittedDate",
                "sortOrder": "ascending",
            },
        )
        page = parse_api_page(response.content)
        total = page.total if page.total is not None else total
        skipped += page.skipped
        for entry in page.entries:
            found.setdefault(entry.arxiv_id, entry)
        start += len(page.entries) + page.skipped
        if not page.entries and not page.skipped:
            if start < total:  # arXiv occasionally returns an empty page mid-way
                log.warning("arXiv search for %s stopped at %d of %d", day, start, total)
            break
        if start >= total:
            break
    return SearchResult(tuple(found.values()), skipped, total)

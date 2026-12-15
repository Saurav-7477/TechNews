"""Write arXiv metadata to the catalogue, idempotently.

Running the same day twice changes nothing: every write is an upsert keyed on what arXiv
considers identity.

    papers          arxiv_id                        newer version -> metadata replaced
    paper_versions  (paper, version)                known version -> nothing happens
    authors         normalised name                 shared across papers
    paper_authors   (paper, position)               rewritten from the latest metadata
    announcements   (paper, date, category)         one row per followed category per day

A version we have not seen before is reported in IngestStats.new_versions and gets a
'pending' documents row: the queue of PDFs to download (pdf.py). Nothing is downloaded
twice, because a known version is never "new". Only the latest version's PDF is queued.

The caller owns the transaction: pass a connection inside `engine.begin()`, one per batch.
"""

import logging
import re
import unicodedata
from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass, field
from datetime import date

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncConnection

from hub.ingestion.api import ArxivEntry
from hub.models import Announcement, Author, Document, Paper, PaperAuthor, PaperVersion

log = logging.getLogger(__name__)

_SPACES = re.compile(r"\s+")


@dataclass(frozen=True)
class AnnouncementRow:
    arxiv_id: str
    announce_date: date
    category: str
    announce_type: str
    version: int


@dataclass(frozen=True)
class NewVersion:
    """A paper version stored for the first time: its PDF should be downloaded."""

    paper_id: int
    arxiv_id: str
    version: int
    pdf_url: str


@dataclass
class IngestStats:
    papers_new: int = 0
    papers_updated: int = 0  # a newer version than the one we had
    papers_unchanged: int = 0  # same version seen again
    papers_stale: int = 0  # we already had a newer version, so this metadata was ignored
    versions_new: int = 0
    authors_linked: int = 0
    announcements_new: int = 0
    announcements_orphaned: int = 0  # announced, but the paper is not in the catalogue
    api_missing: list[str] = field(default_factory=list)  # IDs the API returned nothing for
    api_skipped: int = 0  # unreadable API entries
    new_versions: list[NewVersion] = field(default_factory=list)

    def merge(self, other: "IngestStats") -> None:
        for name, value in vars(other).items():
            setattr(self, name, getattr(self, name) + value)

    def summary(self) -> dict:
        """JSON-friendly counts, for ingestion_runs.stats."""
        data = asdict(self)
        data["new_versions"] = len(self.new_versions)
        return data


def normalize_name(name: str) -> str:
    """'Aidan N. Gomez' and 'Aidan N Gomez' and 'aidan  n. gómez' are the same key."""
    decomposed = unicodedata.normalize("NFKD", name)
    plain = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return _SPACES.sub(" ", plain.replace(".", " ")).strip().casefold()


async def _upsert_paper(conn: AsyncConnection, entry: ArxivEntry) -> int | None:
    values = dict(
        arxiv_id=entry.arxiv_id,
        latest_version=entry.version,
        title=entry.title,
        abstract=entry.abstract,
        primary_category=entry.primary_category,
        categories=list(entry.categories),
        published_at=entry.published_at,
        updated_at=entry.updated_at,
        comments=entry.comments,
        journal_ref=entry.journal_ref,
        doi=entry.doi,
        license=entry.license,
        abs_url=entry.abs_url,
    )
    stmt = insert(Paper).values(**values)
    replaced = {k: stmt.excluded[k] for k in values if k not in ("arxiv_id", "license")}
    # The API has no license; keep the one we have unless RSS gave a new one.
    replaced["license"] = func.coalesce(stmt.excluded.license, Paper.license)
    stmt = stmt.on_conflict_do_update(
        index_elements=[Paper.arxiv_id],
        set_=replaced,
        # Never let older metadata overwrite newer (e.g. two runs racing).
        where=Paper.latest_version <= stmt.excluded.latest_version,
    ).returning(Paper.id)
    return (await conn.execute(stmt)).scalar_one_or_none()


async def _insert_versions(conn: AsyncConnection, paper_id: int, entry: ArxivEntry) -> set[int]:
    """Record v1 and the latest version (the API only dates those two). Returns the ones new."""
    rows = {
        entry.version: dict(
            paper_id=paper_id,
            version=entry.version,
            submitted_at=entry.updated_at if entry.version > 1 else entry.published_at,
            pdf_url=entry.pdf_url(),
        )
    }
    if entry.version > 1:
        rows[1] = dict(
            paper_id=paper_id, version=1, submitted_at=entry.published_at, pdf_url=entry.pdf_url(1)
        )
    stmt = (
        insert(PaperVersion)
        .values(list(rows.values()))
        .on_conflict_do_nothing()
        .returning(PaperVersion.version)
    )
    return set((await conn.execute(stmt)).scalars())


async def _link_authors(conn: AsyncConnection, paper_id: int, names: Sequence[str]) -> int:
    keyed = [(normalize_name(n), n) for n in names]
    keyed = [(key, name) for key, name in keyed if key]
    await conn.execute(delete(PaperAuthor).where(PaperAuthor.paper_id == paper_id))
    if not keyed:
        return 0
    # First spelling wins as the display name; later papers don't rename an author.
    unique: dict[str, str] = {}
    for key, name in keyed:
        unique.setdefault(key, name)
    await conn.execute(
        insert(Author)
        .values([{"name": name, "name_normalized": key} for key, name in unique.items()])
        .on_conflict_do_nothing(index_elements=[Author.name_normalized])
    )
    rows = await conn.execute(
        select(Author.name_normalized, Author.id).where(Author.name_normalized.in_(list(unique)))
    )
    ids = {key: author_id for key, author_id in rows}
    await conn.execute(
        insert(PaperAuthor).values(
            [
                {"paper_id": paper_id, "position": position, "author_id": ids[key]}
                for position, (key, _) in enumerate(keyed, start=1)
            ]
        )
    )
    return len(keyed)


async def _paper_ids(conn: AsyncConnection, arxiv_ids: Iterable[str]) -> dict[str, tuple[int, int]]:
    """arxiv_id -> (id, latest_version) for the papers we already have."""
    wanted = list(set(arxiv_ids))
    if not wanted:
        return {}
    rows = await conn.execute(
        select(Paper.arxiv_id, Paper.id, Paper.latest_version).where(Paper.arxiv_id.in_(wanted))
    )
    return {arxiv_id: (pid, version) for arxiv_id, pid, version in rows}


async def store_batch(
    conn: AsyncConnection,
    entries: Sequence[ArxivEntry],
    announcements: Sequence[AnnouncementRow] = (),
) -> IngestStats:
    stats = IngestStats()
    known = await _paper_ids(conn, (e.arxiv_id for e in entries))

    for entry in entries:
        previous = known.get(entry.arxiv_id)
        if previous is not None and previous[1] > entry.version:
            stats.papers_stale += 1
            continue
        paper_id = await _upsert_paper(conn, entry)
        if paper_id is None:  # a newer version was written concurrently
            stats.papers_stale += 1
            continue

        if previous is None:
            stats.papers_new += 1
        elif previous[1] < entry.version:
            stats.papers_updated += 1
        else:
            stats.papers_unchanged += 1

        added = await _insert_versions(conn, paper_id, entry)
        stats.versions_new += len(added)
        if entry.version in added:
            stats.new_versions.append(
                NewVersion(paper_id, entry.arxiv_id, entry.version, entry.pdf_url())
            )
            # Queue the PDF in the same transaction, so a stored version is never forgotten.
            await conn.execute(
                insert(Document)
                .values(source="arxiv", paper_id=paper_id, version=entry.version)
                .on_conflict_do_nothing(index_elements=[Document.paper_id, Document.version])
            )
        stats.authors_linked += await _link_authors(conn, paper_id, entry.authors)

    if announcements:
        ids = await _paper_ids(conn, (a.arxiv_id for a in announcements))
        rows = []
        for a in announcements:
            if a.arxiv_id not in ids:
                stats.announcements_orphaned += 1
                continue
            rows.append(
                dict(
                    paper_id=ids[a.arxiv_id][0],
                    announce_date=a.announce_date,
                    category=a.category,
                    announce_type=a.announce_type,
                    version=a.version,
                )
            )
        if rows:
            result = await conn.execute(
                insert(Announcement)
                .values(rows)
                .on_conflict_do_nothing()
                .returning(Announcement.paper_id)
            )
            stats.announcements_new += len(result.all())
    return stats

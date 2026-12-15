"""PDF download: one arXiv paper version -> one verified file on disk + a documents row.

Lifecycle of a documents row (source = 'arxiv'):

    pending      queued when store.py first sees a version (same transaction)
    downloaded   file stored at data/pdfs/<yymm>/<id>v<n>.pdf, sha256 + size recorded
    unavailable  arXiv answered 404 (withdrawn, or no PDF): recorded, never retried
    failed       anything else (network, not a PDF, too big); retried until MAX_ATTEMPTS

Files are streamed to a temporary file next to the destination and moved into place only
after the bytes are checked, so a crash never leaves a half-written PDF under its real name.
"""

import asyncio
import hashlib
import logging
import os
import uuid
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncEngine

from hub.ingestion.http import PDF_URL, ArxivClient, ArxivError, ArxivNotFoundError
from hub.models import Document, Paper

log = logging.getLogger(__name__)

MAX_ATTEMPTS = 3
DEFAULT_MAX_BYTES = 100 * 1024 * 1024  # larger "PDFs" are almost certainly not papers
PDF_MAGIC = b"%PDF-"


class PdfError(ArxivError):
    """The response was not an acceptable PDF."""


@dataclass(frozen=True)
class StoredPdf:
    path: Path
    sha256: str
    bytes: int


def relative_pdf_path(arxiv_id: str, version: int) -> PurePosixPath:
    """'2412.01234', 2 -> pdfs/2412/2412.01234v2.pdf
    'hep-th/9711200', 3 -> pdfs/9711/hep-th_9711200v3.pdf"""
    archive, _, number = arxiv_id.rpartition("/")
    yymm = number[:4]
    name = f"{archive}_{number}" if archive else number
    return PurePosixPath("pdfs", yymm, f"{name}v{version}.pdf")


def pdf_download_url(arxiv_id: str, version: int) -> str:
    return f"{PDF_URL}{arxiv_id}v{version}"


async def download_pdf(
    client: ArxivClient, url: str, dest: Path, *, max_bytes: int = DEFAULT_MAX_BYTES
) -> StoredPdf:
    """Stream url to dest, checking it starts like a PDF and stays under max_bytes.
    Raises PdfError, ArxivNotFoundError or ArxivError; dest is untouched on failure."""
    await asyncio.to_thread(dest.parent.mkdir, parents=True, exist_ok=True)
    tmp = dest.parent / f".{dest.name}.{uuid.uuid4().hex}.part"
    digest = hashlib.sha256()
    size = 0
    head = b""  # the first bytes, to check the PDF signature
    handle = await asyncio.to_thread(open, tmp, "wb")
    try:
        try:
            async with client.stream(url) as response:
                async for chunk in response.aiter_bytes(64 * 1024):
                    if len(head) < len(PDF_MAGIC):
                        head += chunk[: len(PDF_MAGIC) - len(head)]
                        if not PDF_MAGIC.startswith(head):
                            kind = response.headers.get("Content-Type", "unknown type")
                            raise PdfError(f"{url} did not return a PDF ({kind})")
                    size += len(chunk)
                    if size > max_bytes:
                        raise PdfError(f"{url} is larger than {max_bytes} bytes")
                    digest.update(chunk)
                    await asyncio.to_thread(handle.write, chunk)
        finally:
            await asyncio.to_thread(handle.close)
        if head != PDF_MAGIC:
            raise PdfError(f"{url} returned {size} bytes, too short for a PDF")
        await asyncio.to_thread(os.replace, tmp, dest)
    except BaseException:
        await asyncio.to_thread(tmp.unlink, missing_ok=True)
        raise
    return StoredPdf(dest, digest.hexdigest(), size)


async def pending_downloads(engine: AsyncEngine, limit: int | None = None) -> list[int]:
    """IDs of arXiv documents that still need a download attempt, oldest first."""
    query = (
        select(Document.id)
        .where(
            Document.source == "arxiv",
            Document.status.in_(("pending", "failed")),
            Document.attempts < MAX_ATTEMPTS,
        )
        .order_by(Document.id)
        .limit(limit)
    )
    async with engine.connect() as conn:
        return list((await conn.execute(query)).scalars())


async def fetch_document(
    client: ArxivClient,
    engine: AsyncEngine,
    document_id: int,
    data_dir: Path,
    *,
    max_bytes: int = DEFAULT_MAX_BYTES,
) -> str | None:
    """Download one document's PDF and record the outcome. Returns the new status, or None
    if there was nothing to do (already downloaded, unavailable, or out of attempts)."""
    # Claim: count the attempt first, so a crash mid-download still uses one up.
    async with engine.begin() as conn:
        claimed = (
            await conn.execute(
                update(Document)
                .where(
                    Document.id == document_id,
                    Document.source == "arxiv",
                    Document.status.in_(("pending", "failed")),
                    Document.attempts < MAX_ATTEMPTS,
                )
                .values(attempts=Document.attempts + 1)
                .returning(Document.version, Document.attempts, Paper.arxiv_id)
                .where(Paper.id == Document.paper_id)
            )
        ).one_or_none()
    if claimed is None:
        return None
    version, attempt, arxiv_id = claimed

    relative = relative_pdf_path(arxiv_id, version)
    values: dict
    try:
        stored = await download_pdf(
            client,
            pdf_download_url(arxiv_id, version),
            data_dir / relative,
            max_bytes=max_bytes,
        )
    except ArxivNotFoundError as e:
        values = dict(status="unavailable", error=str(e))
    except ArxivError as e:  # includes PdfError; network failures after all retries
        values = dict(status="failed", error=str(e))
    else:
        values = dict(
            status="downloaded",
            storage_path=relative.as_posix(),
            sha256=stored.sha256,
            bytes=stored.bytes,
            error=None,
        )

    async with engine.begin() as conn:
        await conn.execute(update(Document).where(Document.id == document_id).values(**values))
    log.log(
        logging.INFO if values["status"] == "downloaded" else logging.WARNING,
        "PDF %sv%d attempt %d: %s",
        arxiv_id,
        version,
        attempt,
        values["status"],
        extra={"arxiv_id": arxiv_id, "version": version, "status": values["status"]},
    )
    return values["status"]

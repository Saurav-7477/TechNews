"""Worker tasks.

    hub.ping          smoke test (`hub worker ping`)
    hub.ingest_daily  every night at 01:30 US Eastern, after arXiv's feeds refresh at
                      midnight: ingest today's feed, then queue one hub.download_pdf per
                      pending PDF
    hub.download_pdf  one PDF; all arXiv traffic still shares the Postgres rate limiter

A running worker (`hub worker run`) defers the periodic job itself; nothing else to set up.
"""

import logging

from procrastinate.exceptions import AlreadyEnqueued

from hub.worker.app import app

log = logging.getLogger(__name__)

DAILY_CRON = "30 1 * * *"
DAILY_TIMEZONE = "America/New_York"  # follows daylight saving, like arXiv's schedule


@app.task(name="hub.ping", queue="default")
async def ping(message: str = "pong") -> str:
    """Smoke test for the queue: `hub worker ping` defers it, a running worker logs it."""
    log.info("ping: %s", message)
    return message


@app.periodic(cron=DAILY_CRON, tzinfo=DAILY_TIMEZONE, periodic_id="nightly")
@app.task(name="hub.ingest_daily", queue="ingest", queueing_lock="ingest_daily", lock="ingest")
async def ingest_daily(timestamp: int) -> dict:
    from hub.core.db import get_engine
    from hub.core.settings import get_settings
    from hub.ingestion.http import create_arxiv_client
    from hub.ingestion.pdf import pending_downloads
    from hub.ingestion.pipeline import ingest_today

    s = get_settings()
    engine = get_engine()
    async with create_arxiv_client() as client:
        outcome = await ingest_today(client, engine, s.arxiv_category_list)

    queued = 0
    if s.ingest_pdfs:
        for document_id in await pending_downloads(engine, s.pdf_download_limit):
            queued += await queue_pdf(document_id)
    log.info("Nightly ingest: run %d %s, %d PDFs queued", outcome.run_id, outcome.status, queued)
    return {"run_id": outcome.run_id, "status": outcome.status, "pdfs_queued": queued}


@app.task(name="hub.download_pdf", queue="pdfs")
async def download_pdf(document_id: int) -> str | None:
    from hub.core.db import get_engine
    from hub.core.settings import get_settings
    from hub.ingestion.http import create_arxiv_client
    from hub.ingestion.pdf import fetch_document

    s = get_settings()
    async with create_arxiv_client() as client:
        return await fetch_document(
            client, get_engine(), document_id, s.data_dir, max_bytes=s.pdf_max_bytes
        )


async def queue_pdf(document_id: int) -> int:
    """Defer one download unless the same document is already waiting. Returns 1 if queued."""
    try:
        await download_pdf.configure(queueing_lock=f"pdf-{document_id}").defer_async(
            document_id=document_id
        )
    except AlreadyEnqueued:
        return 0
    return 1

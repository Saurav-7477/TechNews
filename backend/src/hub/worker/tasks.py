"""Worker tasks. Ingestion and processing tasks are added from Phase 1."""

import logging

from hub.worker.app import app

log = logging.getLogger(__name__)


@app.task(name="hub.ping", queue="default")
async def ping(message: str = "pong") -> str:
    """Smoke test for the queue: `hub worker ping` defers it, a running worker logs it."""
    log.info("ping: %s", message)
    return message

import logging

from fastapi import APIRouter, Response, status
from pydantic import BaseModel

from hub import __version__
from hub.core import db

router = APIRouter(tags=["health"])
log = logging.getLogger(__name__)


class Health(BaseModel):
    status: str  # ok | degraded | down
    version: str
    database: bool
    postgres_version: str | None = None
    pgvector_version: str | None = None
    queue_ready: bool = False
    migration: str | None = None


@router.get("/health")
async def health(response: Response) -> Health:
    """ok: database, pgvector and the job queue are ready. degraded: database is up but
    migrations have not been applied. down: database unreachable (HTTP 503)."""
    try:
        s = await db.check_database()
    except Exception:
        log.exception("health check: database unreachable")
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return Health(status="down", version=__version__, database=False)

    ready = s.pgvector_version is not None and s.queue_ready
    return Health(
        status="ok" if ready else "degraded",
        version=__version__,
        database=True,
        postgres_version=s.server_version,
        pgvector_version=s.pgvector_version,
        queue_ready=s.queue_ready,
        migration=s.migration,
    )

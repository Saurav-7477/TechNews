"""`hub` command line: database, API server and worker.

uv run hub db upgrade      apply migrations
uv run hub db check        connectivity, pgvector, queue, current migration
uv run hub api             run the API with auto-reload
uv run hub worker run      run the job worker
uv run hub worker ping     queue a test job
uv run hub ingest today    ingest today's arXiv announcements (and their PDFs)
uv run hub ingest backfill --from 2026-11-01 [--to 2026-11-30]
uv run hub ingest pdfs     download queued PDFs
uv run hub ingest runs     recent ingestion runs
"""

import asyncio
import sys
from datetime import date
from pathlib import Path

import typer

from hub.core.logging import configure_logging
from hub.core.settings import get_settings

app = typer.Typer(no_args_is_help=True, help="ArXiv Intelligence Hub")
db_app = typer.Typer(no_args_is_help=True, help="Database commands")
worker_app = typer.Typer(no_args_is_help=True, help="Job worker commands")
app.add_typer(db_app, name="db")
app.add_typer(worker_app, name="worker")
ingest_app = typer.Typer(no_args_is_help=True, help="arXiv ingestion (runs here, no worker needed)")
app.add_typer(ingest_app, name="ingest")

BACKEND_DIR = Path(__file__).resolve().parents[2]


def _run(coro):
    """asyncio.run, on a selector loop on Windows: psycopg's async mode (used by
    procrastinate) does not support the default Proactor loop."""
    if sys.platform == "win32":
        return asyncio.run(coro, loop_factory=asyncio.SelectorEventLoop)
    return asyncio.run(coro)


@app.callback()
def _setup() -> None:
    s = get_settings()
    configure_logging(s.log_level, s.log_json)


def _alembic_config():
    from alembic.config import Config

    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.attributes["configure_logger"] = False  # keep hub's logging setup
    return cfg


@db_app.command("upgrade")
def db_upgrade(revision: str = "head") -> None:
    """Apply migrations up to REVISION (default: head)."""
    from alembic import command

    command.upgrade(_alembic_config(), revision)
    typer.echo(f"Database upgraded to {revision}.")


@db_app.command("check")
def db_check() -> None:
    """Show server version, pgvector, job queue and migration state."""
    from hub.core.db import check_database, get_engine

    async def run():
        try:
            return await check_database()
        finally:
            await get_engine().dispose()

    try:
        s = _run(run())
    except Exception as e:  # noqa: BLE001 - report any connection failure plainly
        typer.secho(f"Database unreachable: {type(e).__name__}: {e}", fg="red", err=True)
        raise typer.Exit(1) from None

    typer.echo(f"postgres:  {s.server_version}")
    typer.echo(f"pgvector:  {s.pgvector_version or 'NOT INSTALLED'}")
    typer.echo(f"queue:     {'ready' if s.queue_ready else 'NOT CREATED'}")
    typer.echo(f"migration: {s.migration or 'none applied'}")
    if not (s.pgvector_version and s.queue_ready):
        typer.secho("Run `hub db upgrade`.", fg="yellow")
        raise typer.Exit(1)


@app.command("api")
def api(host: str = "127.0.0.1", port: int = 8000, reload: bool = True) -> None:
    """Run the API server."""
    import uvicorn

    uvicorn.run("hub.api.main:app", host=host, port=port, reload=reload)


@worker_app.command("run")
def worker_run(concurrency: int = 1) -> None:
    """Run the job worker until stopped."""
    from hub.worker.app import app as jobs

    async def run():
        async with jobs.open_async():
            await jobs.run_worker_async(concurrency=concurrency)

    _run(run())


@worker_app.command("ping")
def worker_ping(message: str = "pong") -> None:
    """Queue a test job; a running worker logs it."""
    from hub.worker.app import app as jobs
    from hub.worker.tasks import ping

    async def run():
        async with jobs.open_async():
            return await ping.defer_async(message=message)

    typer.echo(f"Queued job {_run(run())}.")


# --- ingestion ---------------------------------------------------------------------------


def _parse_date(value: str, option: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise typer.BadParameter(f"expected YYYY-MM-DD, got {value!r}", param_hint=option) from None


async def _with_ingestion(work):
    """Run work(client, engine, settings) with the production client, then clean up."""
    from hub.core.db import get_engine
    from hub.ingestion.http import create_arxiv_client

    engine = get_engine()
    try:
        async with create_arxiv_client() as client:
            return await work(client, engine, get_settings())
    finally:
        await engine.dispose()


async def _download(client, engine, s, enabled: bool, limit: int | None):
    from hub.ingestion.pipeline import download_pending

    if not enabled:
        return None
    return await download_pending(
        client, engine, s.data_dir, limit=limit, max_bytes=s.pdf_max_bytes
    )


def _echo_outcome(outcome) -> None:
    colour = {"succeeded": "green", "partial": "yellow"}.get(outcome.status, "red")
    when = outcome.target_date or "-"
    typer.secho(f"run {outcome.run_id} [{outcome.source} {when}] {outcome.status}", fg=colour)
    for key, value in outcome.stats.items():
        if value not in (0, [], None):
            typer.echo(f"  {key}: {value}")


def _echo_pdfs(counts) -> None:
    if counts is None:
        typer.echo("PDFs: skipped (--no-pdfs or INGEST_PDFS=false)")
    else:
        typer.echo("PDFs: " + (", ".join(f"{k} {v}" for k, v in sorted(counts.items())) or "none"))


PDFS = typer.Option(None, "--pdfs/--no-pdfs", help="Download PDFs [default: INGEST_PDFS]")
PDF_LIMIT = typer.Option(None, help="At most this many PDFs [default: PDF_DOWNLOAD_LIMIT]")


@ingest_app.command("today")
def ingest_today_cmd(
    force: bool = typer.Option(False, help="Ignore the stored ETag and earlier runs"),
    pdfs: bool | None = PDFS,
    pdf_limit: int | None = PDF_LIMIT,
) -> None:
    """Ingest the current arXiv RSS feed for ARXIV_CATEGORIES."""
    from hub.ingestion.pipeline import ingest_today

    async def work(client, engine, s):
        outcome = await ingest_today(client, engine, s.arxiv_category_list, force=force)
        enabled = s.ingest_pdfs if pdfs is None else pdfs
        limit = pdf_limit if pdf_limit is not None else s.pdf_download_limit
        return outcome, await _download(client, engine, s, enabled, limit)

    outcome, counts = _run(_with_ingestion(work))
    _echo_outcome(outcome)
    _echo_pdfs(counts)


@ingest_app.command("backfill")
def ingest_backfill_cmd(
    start: str = typer.Option(..., "--from", help="First submission day, YYYY-MM-DD"),
    end: str | None = typer.Option(None, "--to", help="Last day [default: --from]"),
    force: bool = typer.Option(False, help="Redo days that already have a run"),
    pdfs: bool | None = PDFS,
    pdf_limit: int | None = PDF_LIMIT,
) -> None:
    """Store papers submitted on past days (one API search per day, one run per day)."""
    from hub.ingestion.pipeline import backfill

    first = _parse_date(start, "--from")
    last = _parse_date(end, "--to") if end else first
    if last < first:
        raise typer.BadParameter("must not be before --from", param_hint="--to")

    async def work(client, engine, s):
        outcomes = await backfill(client, engine, s.arxiv_category_list, first, last, force=force)
        enabled = s.ingest_pdfs if pdfs is None else pdfs
        limit = pdf_limit if pdf_limit is not None else s.pdf_download_limit
        return outcomes, await _download(client, engine, s, enabled, limit)

    outcomes, counts = _run(_with_ingestion(work))
    skipped = (last - first).days + 1 - len(outcomes)
    for outcome in outcomes:
        _echo_outcome(outcome)
    if skipped:
        typer.echo(f"{skipped} day(s) already ingested, skipped (use --force to redo)")
    _echo_pdfs(counts)


@ingest_app.command("pdfs")
def ingest_pdfs_cmd(limit: int | None = PDF_LIMIT) -> None:
    """Download queued PDFs (pending, or failed with attempts left)."""

    async def work(client, engine, s):
        chosen = limit if limit is not None else s.pdf_download_limit
        return await _download(client, engine, s, True, chosen)

    _echo_pdfs(_run(_with_ingestion(work)))


@ingest_app.command("runs")
def ingest_runs_cmd(limit: int = 10) -> None:
    """Show the most recent ingestion runs."""
    from sqlalchemy import select

    from hub.core.db import get_engine
    from hub.models import IngestionRun

    async def run():
        engine = get_engine()
        try:
            async with engine.connect() as conn:
                query = select(IngestionRun).order_by(IngestionRun.id.desc()).limit(limit)
                return (await conn.execute(query)).all()
        finally:
            await engine.dispose()

    rows = _run(run())
    if not rows:
        typer.echo("No ingestion runs yet. Try `hub ingest today`.")
    for r in rows:
        started = r.started_at.astimezone().strftime("%Y-%m-%d %H:%M")
        counts = r.stats or {}
        summary = ", ".join(
            f"{k} {counts[k]}"
            for k in ("items", "found", "papers_new", "papers_updated", "new_versions")
            if counts.get(k)
        )
        flags = ", ".join(k for k in ("not_modified", "already_ingested") if counts.get(k))
        typer.echo(
            f"{r.id:>5}  {started}  {r.source:<8} {str(r.target_date or '-'):<10}  "
            f"{r.status:<9}  {summary or flags}" + (f"  error: {r.error[:80]}" if r.error else "")
        )

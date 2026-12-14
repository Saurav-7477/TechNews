"""`hub` command line: database, API server and worker.

uv run hub db upgrade      apply migrations
uv run hub db check        connectivity, pgvector, queue, current migration
uv run hub api             run the API with auto-reload
uv run hub worker run      run the job worker
uv run hub worker ping     queue a test job
"""

import asyncio
import sys
from pathlib import Path

import typer

from hub.core.logging import configure_logging
from hub.core.settings import get_settings

app = typer.Typer(no_args_is_help=True, help="ArXiv Intelligence Hub")
db_app = typer.Typer(no_args_is_help=True, help="Database commands")
worker_app = typer.Typer(no_args_is_help=True, help="Job worker commands")
app.add_typer(db_app, name="db")
app.add_typer(worker_app, name="worker")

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

# ArXiv Intelligence Hub

Collects new arXiv papers in cs.LG, cs.AI, cs.CV and cs.MA every day, and lets you browse,
search, explain and chat with them. The design is in
[architecture_docs/ArXiv Intelligence Hub MVP Design.md](architecture_docs/ArXiv%20Intelligence%20Hub%20MVP%20Design.md);
decisions made since then are in [architecture_docs/adr/](architecture_docs/adr/).

**Status:** Phase 0 (foundations). The stack starts, migrations run, the job queue works,
and the web page shows a health check. Ingestion is Phase 1.

## Layout

```
backend/          Python 3.12 (uv): FastAPI API, procrastinate worker, `hub` CLI
  src/hub/core/     settings, logging, database, errors
  src/hub/models/   SQLAlchemy models (tables arrive from Phase 1)
  src/hub/api/      FastAPI app and routers
  src/hub/worker/   job queue app and tasks
  alembic/          migrations (baseline: pgvector + job queue schema)
  tests/            unit/ (no database) and integration/ (real Postgres)
frontend/         React + TypeScript (Vite); a status page for now
docker-compose.yml  postgres (pgvector), migrate, api, worker, web
```

## Configuration

Copy `.env.example` to `.env` at the repo root and fill it in. The backend reads it from
either the repo root or `backend/`. The database is given as `DATABASE_URL` or as the
`POSTGRES_*` parts.

## Local development (Windows, no Docker)

Needs [uv](https://docs.astral.sh/uv/) and a PostgreSQL with pgvector (see
[ADR 0002](architecture_docs/adr/0002-postgres-19-and-pgvector-0.8.7.md)).

```powershell
cd backend
uv sync
uv run hub db upgrade      # apply migrations
uv run hub db check        # postgres, pgvector, queue, migration
uv run hub api             # http://127.0.0.1:8000/api/health  (docs at /docs)
uv run hub worker run      # in a second terminal
uv run hub worker ping     # queue a test job; the worker logs "ping: pong"
```

Frontend (needs Node 24): `cd frontend; npm install; npm run dev`, then open
http://localhost:5173. Vite proxies `/api` to the local API.

## Docker

```bash
docker compose up -d --build     # or: make up
```

Open http://localhost:8088. Compose runs its own Postgres, published on host port 5434 so it
does not clash with local servers. Data lives in the `pgdata` volume and `./data`.

## Tests and linting

```powershell
cd backend
uv run pytest                  # unit tests; integration tests are skipped
uv run ruff check . ; uv run ruff format --check .
```

Integration tests run when `HUB_TEST_DATABASE_URL` points at a **disposable** database with
pgvector. They migrate it and run a job through the queue. Never point it at your real
database. CI runs everything on each push.

## Notes

- **OneDrive:** this folder is synced by OneDrive, which sometimes locks files in
  `backend/.venv` and makes `uv sync` fail with "Access is denied". Re-run it, or use
  `uv run --no-sync ...` when dependencies haven't changed.
- arXiv content: PDFs are stored for personal use only and are never re-served publicly
  ([arXiv API terms](https://info.arxiv.org/help/api/tou.html)).

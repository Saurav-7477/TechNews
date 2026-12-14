# ArXiv Intelligence Hub: MVP Design

Dec 8, 2026 · @Saurav Sarode

## Summary

The MVP is one Python monorepo around a single PostgreSQL database: a scheduled worker ingests cs.LG, cs.AI, cs.CV and cs.MA daily from arXiv's official feeds, a FastAPI service serves a React dashboard, and Claude powers explanations and chat. Postgres holds metadata, full-text search, vectors (pgvector) and the job queue, so the first version runs as four containers with no Redis, no separate vector DB and no orchestration framework.

Key decisions for approval:

1. **Ingestion via RSS + arXiv API, OAI-PMH later.** The daily RSS feed tells us what was announced (new, cross-list, replaced). The API fills in full metadata in batches. Every call goes through one rate limiter: one request per 3 seconds, one connection, as arXiv's terms require.
2. **One database for everything.** PostgreSQL with pgvector 0.8.2 and built-in full-text search. A dedicated vector store is not needed below tens of millions of chunks.
3. **Two chat modes, not just RAG.** Chat with one paper puts the whole paper in Claude's context with prompt caching and native page citations. Chat across several papers, or the library, uses hybrid RAG (vector + keyword) over chunks. This gives better answers for the common case and keeps RAG for where it is actually needed.
4. **Explanations on demand, plus a nightly batch for papers that match your interests.** Explaining every paper costs roughly $90 a day at the expected volume (estimate below), so precomputing is limited to a shortlist.
5. **No LangChain in the MVP.** Plain SDK calls and small modules are easier to debug. LangGraph comes in at Phase 6 for the multi-step research agent (weekly trend reports), where checkpointed graphs pay off.
6. **Personal-use storage of PDFs.** arXiv's terms allow storing e-prints for personal or research use, but not re-serving them publicly. The design keeps PDFs local and links to arXiv for anything shared.

## Requirements analysis

The five features split cleanly into an MVP core (collect, browse, explain, chat) and an intelligence layer that depends on a few weeks of accumulated data. Trends need history, so Feature 5 ships last regardless of effort.

| Feature | MVP scope | Deferred | Hard part |
| --- | --- | --- | --- |
| 1. Paper collection | Daily ingest of 4 categories, metadata, PDF download, dedup by arXiv ID + version, backfill command | OAI-PMH reconciliation, other categories via config | arXiv's 3-second rate limit and 503s; replaced versions |
| 2. Dashboard | Daily feed by category, keyword + semantic search, filters (category, date, author), sort, bookmarks with tags | Saved searches, email digest | Fast search over a growing corpus |
| 3. Explainer | Structured explanation per paper at two levels (beginner, technical), cached and versioned | Figure and table explanation | Cost control; faithfulness to the paper |
| 4. Chat with papers | One paper (full context + page citations), several papers or library (RAG), PDF upload, follow-ups | Cross-paper comparison tables | Grounding and page-accurate references |
| 5. Intelligence | Related papers (embedding kNN), trending keywords week over week, recommendations from bookmarks | Topic clusters (BERTopic), citation graph, LLM weekly report | Needs history; noisy keyword signals |

Non-functional requirements for the MVP:

- **Reliability:** an ingestion run is idempotent and resumable. Re-running a day never duplicates rows or downloads.
- **Compliance:** at most one arXiv request every 3 seconds across all processes, one connection, a descriptive User-Agent, and no public redistribution of PDFs ([Terms of Use for arXiv APIs](https://info.arxiv.org/help/api/tou.html)).
- **Modularity:** ingestion, processing, storage, AI and frontend are separate packages with one-way dependencies. AI providers sit behind small interfaces so models can be swapped.
- **Observability:** every ingestion run and LLM call is logged with counts, tokens and cost.
- **Scale target:** one user, single machine, about 1 year of papers (on the order of 300k papers) without redesign. Multi-user is a later step, but the schema already has a users table.

Volume assumption, to verify in Phase 1: the four categories together announce several hundred to over a thousand papers per weekday including cross-lists. At an average of about 1.5 MB per PDF, downloading everything is roughly 1 to 2 GB a day. These are estimates, not measured figures.

## System architecture

The system is two Python processes (API and worker) sharing one PostgreSQL database, plus a React frontend. Only the worker calls arXiv, so the rate limit is enforced in one place; both processes call Claude.

&#91;embedded content: system architecture · 4 containers, 2 external services\]

Read it top to bottom: the dashboard calls FastAPI over REST, with Server-Sent Events for streamed explanations and chat. The worker runs ingestion, processing and scheduled AI jobs as queued tasks; each stage writes to Postgres and queues the next. Uploads go through FastAPI to the same file store and are processed by the same worker tasks.

Layer boundaries:

- **Ingestion** knows arXiv formats and nothing about AI. It produces papers, versions and PDFs.
- **Processing** turns a stored PDF into pages, chunks and embeddings. It knows nothing about arXiv.
- **Storage** is the only code that writes SQL or touches files (repositories plus a `FileStore` interface).
- **AI services** (explainer, retrieval, chat, intelligence) read from storage and call the `LLMClient` and `Embedder` interfaces.
- **API and frontend** expose and render; no business logic in routers.

## Technology stack

Every choice below favours fewer moving parts: one language for backend and AI, one database, one job system that lives inside that database. Versions are the latest checked on 8 Dec 2026 and get pinned in Phase 0.

| Layer | Choice | Why | Rejected for the MVP |
| --- | --- | --- | --- |
| Language and tooling | Python 3.12, uv, ruff, pytest | Your strongest language; uv gives fast, locked installs | Poetry (slower, no gain here) |
| API | FastAPI + Pydantic v2 | Async I/O for LLM streaming, typed schemas, OpenAPI for the frontend client | Django (admin is nice, but heavier and sync-first) |
| ORM and migrations | SQLAlchemy 2.0 + Alembic | Mature, async support, pgvector type available | SQLModel (thin layer, less control) |
| Database | PostgreSQL 17 + [pgvector 0.8.2](https://www.postgresql.org/about/news/pgvector-082-released-3245) | Metadata, full-text search (tsvector), vectors (HNSW) and jobs in one place; transactional consistency between a paper and its chunks | Qdrant, Weaviate, Chroma (a second datastore to sync and back up) |
| Background jobs and scheduling | [procrastinate 3.12](https://pypi.org/pypi/procrastinate) | Postgres-backed queue with periodic (cron) tasks, retries and locks; no Redis | Celery + Redis (more infra), Airflow or Prefect (overkill for \~5 jobs) |
| arXiv access | httpx + feedparser + a shared rate limiter | Full control over the 3-second rule, retries and conditional requests | `arxiv` PyPI wrapper (hides rate limiting we need to own) |
| PDF parsing | PyMuPDF (MVP), [docling 2.157](https://simple-repository.app.cern.ch/project/docling) (Phase 6) | PyMuPDF is fast and gives exact page numbers for citations; docling adds layout-aware sections and tables when quality matters | GROBID (Java service), cloud parsers (cost) |
| Embeddings | Local open model via sentence-transformers, behind an interface (default bge-m3, 1024 dims) | No per-token cost for re-embedding the whole corpus; swappable for an API model | Hard-wiring one vendor |
| LLM | Claude Opus 5.5 (`claude-opus-5-5`) via the official `anthropic` SDK | Long context (1M) fits whole papers; native PDF input with page-level citations; prompt caching for multi-turn chat; Message Batches at 50% cost for nightly explainers | LangChain wrappers (extra abstraction over the same call) |
| Orchestration | None in MVP; LangGraph 1.2 in Phase 6 | The MVP flows are linear (parse, chunk, embed, call). LangGraph earns its place for the stateful, multi-step research agent | LangChain chains everywhere |
| Frontend | React + TypeScript (Vite), TanStack Query, Tailwind + shadcn/ui | A real dashboard with chat streaming, filters and bookmarks; a static SPA talking to FastAPI, no SSR needed | Streamlit (fast to start, hits limits on chat UX and state), Next.js (SSR not needed) |
| File storage | Local disk behind a storage interface | Simple and private; the interface allows S3 or MinIO later | Object storage on day one |
| Packaging and runtime | Docker Compose: postgres, api, worker, web | One command to run on your machine or a small VM | Kubernetes |

The LLM layer is a thin `LLMClient` interface, so a different provider or a cheaper Claude model for bulk work can be set per task in config.

## Database schema

A paper is identified by its base arXiv ID (for example `2412.01234`); each version is a separate row, so updated papers are tracked rather than overwritten. Uploaded PDFs and arXiv PDFs share one `documents` table, so parsing, chunking and chat work the same for both.

```sql
-- Core catalogue
CREATE TABLE papers (
  id               BIGSERIAL PRIMARY KEY,
  arxiv_id         TEXT UNIQUE NOT NULL,          -- base id, no version suffix
  latest_version   INT NOT NULL,
  title            TEXT NOT NULL,
  abstract         TEXT NOT NULL,
  primary_category TEXT NOT NULL,                 -- e.g. cs.LG
  categories       TEXT[] NOT NULL,               -- all, incl. cross-lists
  published_at     TIMESTAMPTZ NOT NULL,          -- v1 submission
  updated_at       TIMESTAMPTZ NOT NULL,          -- latest version
  comments         TEXT,
  journal_ref      TEXT,
  doi              TEXT,
  license          TEXT,
  abs_url          TEXT NOT NULL,
  search_tsv       TSVECTOR GENERATED ALWAYS AS (
                     setweight(to_tsvector('english', title), 'A') ||
                     setweight(to_tsvector('english', abstract), 'B')) STORED,
  abstract_embedding VECTOR(1024),
  created_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE paper_versions (
  paper_id     BIGINT REFERENCES papers(id) ON DELETE CASCADE,
  version      INT NOT NULL,
  submitted_at TIMESTAMPTZ NOT NULL,
  pdf_url      TEXT NOT NULL,
  PRIMARY KEY (paper_id, version)
);

CREATE TABLE authors (
  id   BIGSERIAL PRIMARY KEY,
  name TEXT NOT NULL,
  name_normalized TEXT UNIQUE NOT NULL
);
CREATE TABLE paper_authors (
  paper_id  BIGINT REFERENCES papers(id) ON DELETE CASCADE,
  author_id BIGINT REFERENCES authors(id),
  position  INT NOT NULL,
  PRIMARY KEY (paper_id, author_id)
);

-- What arXiv announced on which day (drives the daily dashboard)
CREATE TABLE announcements (
  paper_id      BIGINT REFERENCES papers(id) ON DELETE CASCADE,
  announce_date DATE NOT NULL,
  category      TEXT NOT NULL,
  announce_type TEXT NOT NULL,   -- new | cross | replace | replace-cross
  PRIMARY KEY (paper_id, announce_date, category)
);

-- Files: arXiv PDFs and user uploads
CREATE TABLE documents (
  id            BIGSERIAL PRIMARY KEY,
  source        TEXT NOT NULL,                 -- arxiv | upload
  paper_id      BIGINT REFERENCES papers(id),
  version       INT,
  owner_user_id BIGINT REFERENCES users(id),   -- uploads only
  storage_path  TEXT NOT NULL,
  sha256        TEXT UNIQUE NOT NULL,          -- dedup across sources
  bytes         BIGINT,
  page_count    INT,
  status        TEXT NOT NULL,                 -- pending | downloaded | parsed | embedded | failed
  parser        TEXT,
  error         TEXT,
  created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (paper_id, version)
);

CREATE TABLE chunks (
  id            BIGSERIAL PRIMARY KEY,
  document_id   BIGINT REFERENCES documents(id) ON DELETE CASCADE,
  ordinal       INT NOT NULL,
  section_title TEXT,
  page_start    INT NOT NULL,
  page_end      INT NOT NULL,
  text          TEXT NOT NULL,
  token_count   INT NOT NULL,
  embedding     VECTOR(1024),
  tsv           TSVECTOR GENERATED ALWAYS AS (to_tsvector('english', text)) STORED
);

-- AI outputs
CREATE TABLE explanations (
  id             BIGSERIAL PRIMARY KEY,
  paper_id       BIGINT REFERENCES papers(id) ON DELETE CASCADE,
  version        INT NOT NULL,
  level          TEXT NOT NULL,     -- beginner | technical
  prompt_version TEXT NOT NULL,
  model          TEXT NOT NULL,
  content        JSONB NOT NULL,    -- objective, method, architecture, experiments,
                                    -- results, contributions, limitations, applications
  input_tokens   INT, output_tokens INT, cost_usd NUMERIC(10,4),
  created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (paper_id, version, level, prompt_version)
);

CREATE TABLE paper_keywords (
  paper_id BIGINT REFERENCES papers(id) ON DELETE CASCADE,
  keyword  TEXT NOT NULL,           -- normalized keyphrase
  score    REAL NOT NULL,
  PRIMARY KEY (paper_id, keyword)
);

CREATE TABLE trend_snapshots (
  week_start DATE NOT NULL,
  category   TEXT NOT NULL,
  keyword    TEXT NOT NULL,
  paper_count INT NOT NULL,
  growth     REAL,                  -- vs trailing 4-week mean
  PRIMARY KEY (week_start, category, keyword)
);

-- Users and personalisation
CREATE TABLE users (id BIGSERIAL PRIMARY KEY, email TEXT UNIQUE, created_at TIMESTAMPTZ DEFAULT now());
CREATE TABLE bookmarks (
  user_id BIGINT REFERENCES users(id), paper_id BIGINT REFERENCES papers(id),
  tags TEXT[] DEFAULT '{}', note TEXT, created_at TIMESTAMPTZ DEFAULT now(),
  PRIMARY KEY (user_id, paper_id)
);
CREATE TABLE interests (
  id BIGSERIAL PRIMARY KEY, user_id BIGINT REFERENCES users(id),
  query TEXT NOT NULL, embedding VECTOR(1024)
);

-- Chat
CREATE TABLE chat_sessions (
  id BIGSERIAL PRIMARY KEY, user_id BIGINT REFERENCES users(id),
  mode TEXT NOT NULL,               -- single | multi | library
  document_ids BIGINT[] NOT NULL DEFAULT '{}',
  title TEXT, created_at TIMESTAMPTZ DEFAULT now()
);
CREATE TABLE chat_messages (
  id BIGSERIAL PRIMARY KEY,
  session_id BIGINT REFERENCES chat_sessions(id) ON DELETE CASCADE,
  role TEXT NOT NULL, content TEXT NOT NULL,
  citations JSONB,                  -- [{document_id, page, quote, chunk_id}]
  model TEXT, input_tokens INT, output_tokens INT,
  created_at TIMESTAMPTZ DEFAULT now()
);

-- Operations
CREATE TABLE ingestion_runs (
  id BIGSERIAL PRIMARY KEY,
  source TEXT NOT NULL,             -- rss | api | oai | backfill
  target_date DATE,
  started_at TIMESTAMPTZ DEFAULT now(), finished_at TIMESTAMPTZ,
  status TEXT NOT NULL,             -- running | succeeded | partial | failed
  cursor TEXT,                      -- resumption token / last id
  stats JSONB,                      -- fetched, new, updated, pdfs, errors
  error TEXT
);
```

Indexes: HNSW (`vector_cosine_ops`) on `papers.abstract_embedding` and `chunks.embedding`; GIN on `search_tsv`, `chunks.tsv` and `papers.categories`; B-tree on `announcements(announce_date, category)` and `papers.updated_at`. procrastinate creates its own job tables in the same database.

## Ingestion pipeline

A nightly job at 01:30 US Eastern, after arXiv's feeds refresh at midnight, turns the day's announcements into stored papers and PDFs. Each step is a separate, idempotent procrastinate task, so a failure retries that step alone.

Sources, and what each is used for:

| Source | Endpoint | Role |
| --- | --- | --- |
| [RSS feed](https://info.arxiv.org/help/rss.html) | `rss.arxiv.org/rss/cs.LG+cs.AI+cs.CV+cs.MA` | One request lists the day's announcements with their type (new, cross, replace) |
| arXiv API | `export.arxiv.org/api/query?id_list=...` | Full metadata in batches of up to 100 IDs: versions, dates, DOI, comments, all authors |
| [OAI-PMH](https://info.arxiv.org/help/oa/index.html) | `oaipmh.arxiv.org/oai`, `metadataPrefix=arXivRaw`, sets `cs:cs:LG` etc. | Phase 6: backfill and a weekly reconciliation to catch anything RSS missed; incremental with `from=<last harvest>` |
| PDFs | `export.arxiv.org/pdf/<id>v<n>` | Download of each new version |

Steps per run:

1. **Open a run.** Insert an `ingestion_runs` row for the target date. If a succeeded run already exists for that date, exit.
2. **Discover.** Fetch the RSS feed with `If-Modified-Since`/ETag. Parse IDs, versions and announce types. Skip weekends and holidays when the feed is empty.
3. **Enrich.** Group IDs into batches of 100 and query the API by `id_list`. Upsert `papers`, `paper_versions`, `authors`, `paper_authors` and `announcements` in one transaction per batch.
4. **Dedup.** The key is `(arxiv_id, version)`. A known version only adds an announcement row; a new version updates `latest_version` and queues a PDF download. Nothing is downloaded twice.
5. **Download PDFs.** One task per version. Stream to a temp file, check it is a PDF, compute SHA-256, move to `data/pdfs/<yymm>/<arxiv_id>v<n>.pdf`, insert `documents`. Withdrawn papers or missing PDFs are recorded, not retried forever.
6. **Hand off.** Each stored PDF queues the processing pipeline. Abstract embeddings are computed for every paper, PDF or not.
7. **Close the run** with stats (fetched, new, updated, PDFs, errors) and status `succeeded` or `partial`.

Rate limiting, retries and caching:

- **One limiter for all arXiv traffic.** A Postgres advisory lock plus a `last_request_at` timestamp enforces one request every 3 seconds across the API, RSS, OAI-PMH and PDF downloads, even if several workers run. Only one connection is open at a time, per the [terms of use](https://info.arxiv.org/help/api/tou.html). At that pace, 1,000 PDFs take about 50 minutes, which fits a nightly window.
- **Retries** with exponential backoff and jitter (3s, 9s, 27s, up to 5 tries) on 429, 503 and timeouts, honouring `Retry-After`. arXiv reported high load and frequent 503s in May 2026 and has said API keys are coming ([arXiv API group](https://groups.google.com/a/arxiv.org/g/api/c/5psYl1JgZjg)); the client keeps the key as an optional setting.
- **Caching:** conditional requests on feeds, a stored cursor for OAI-PMH, and the database itself as the cache for metadata and PDFs.
- **Identity:** a User-Agent naming the tool and a contact address you choose.
- **Backfill:** `hub ingest backfill --from 2026-11-01` walks past dates through the API (and later OAI-PMH) under the same limiter.

## AI processing pipelines

Four pipelines run on top of stored documents: processing (parse, chunk, embed), the explainer, chat, and intelligence. Only processing runs for every PDF; the LLM pipelines run on demand or for a shortlist, which keeps cost proportional to what you actually read.

### Processing: parse, chunk, embed

1. **Parse** with PyMuPDF page by page, keeping page numbers. Strip running headers and footers, detect section headings from font size and numbering ("3 Method", "4.2 Results"), and cut the reference list into its own section.
2. **Chunk** by section, about 500 to 800 tokens with 80 tokens of overlap, never across a section boundary. Each chunk keeps `section_title`, `page_start` and `page_end`, which is what makes page-level citations possible in RAG answers.
3. **Embed** chunks and the title + abstract with the local embedding model, in batches on the worker. Store in pgvector; set `documents.status = embedded`.

Uploads take the same path, with a size cap (50 MB) and a check that the file is a real PDF.

### Explainer

- **Input:** the full paper text (or the PDF itself as a document block) plus the abstract and metadata. Whole papers fit in Claude's 1M context, so there is no lossy map-reduce over chunks.
- **Output:** structured JSON via structured outputs, validated by a Pydantic model: objective, methodology, architecture, experiments, results, contributions, limitations, applications, plus a glossary for the beginner level. Each field must name the section it comes from, as a faithfulness check.
- **Two levels:** beginner and technical are separate prompts. The second call reuses the cached paper prefix (prompt caching), so it costs much less than the first.
- **When it runs:** on demand when you open a paper (streamed, then saved), and nightly through the Message Batches API (50% off) for a shortlist: bookmarked papers, papers matching your interests, and the top N by relevance per category.
- **Caching and versioning:** keyed by paper version, level and prompt version, so editing a prompt regenerates only what you ask for.

Cost estimate with Claude Opus 5.5 ($4 input, $20 output per million tokens; half that in batches): a 25k-token paper with a 3k-token explanation costs about $0.13 on demand or $0.08 in a batch per level. Explaining all \~1,000 daily papers would be roughly $80 to $90 a day, which is why the nightly batch is limited to a shortlist (for example 30 papers, about $2.50 a day). These are estimates from list prices, not measured.

### Chat with papers

| Mode | When | How it answers | Citations |
| --- | --- | --- | --- |
| Single paper | One paper or one upload selected | The whole PDF goes in as a document block with citations on, cached across turns | Native page numbers and quoted text from the API |
| Multi-paper | 2 to \~10 papers selected | Hybrid retrieval restricted to those documents, then answer from retrieved chunks | Chunk IDs mapped to paper and page range |
| Library | No selection; "what do recent papers say about X" | Hybrid retrieval over all chunks, rerank, answer | Same as multi-paper, grouped by paper |

Retrieval for multi-paper and library modes: query rewrite using the chat history (so follow-ups like "how does that compare to LoRA?" become standalone), then vector top 40 + keyword top 40 merged with reciprocal rank fusion, deduplicated to the best 8 to 12 chunks. The model must cite a chunk tag for every claim; uncited claims are flagged in the UI. Conversation history is stored in `chat_messages`; long sessions are trimmed to the last turns plus a running summary.

### Research intelligence

- **Related papers:** kNN on abstract embeddings, filtered to the last 12 months, shown on every paper page. No LLM cost.
- **Keywords:** 5 to 10 keyphrases per paper. MVP uses KeyBERT-style extraction on the existing embeddings (free); an LLM pass can replace it later if quality is poor.
- **Trends:** a weekly job counts keyphrases per category and compares each week with the trailing 4-week mean. The dashboard shows the fastest-growing keyphrases with their papers. It needs about 4 weeks of data before it is meaningful.
- **Recommendations:** score new papers by cosine similarity to an interest profile (centroid of bookmarked papers plus your stated interests), blended with recency. This also selects the nightly explainer shortlist.
- **Later:** topic clusters with BERTopic, a citation graph from Semantic Scholar, and a LangGraph agent that writes a weekly "what changed" report across the four domains.

## Project folder structure

One repository, with the backend split into packages that mirror the architecture layers. Dependencies point one way: `api` and `worker` call `ingestion`, `processing` and `ai`, which use `storage` and `core`; nothing imports upward.

```
arxiv-hub/
├── docker-compose.yml          # postgres(+pgvector), api, worker, web
├── .env.example                # DB URL, ANTHROPIC_API_KEY, arXiv contact, paths
├── Makefile                    # make up, migrate, test, ingest-today
├── docs/
│   └── adr/                    # short architecture decision records
├── backend/
│   ├── pyproject.toml          # uv-managed
│   ├── alembic/                # migrations
│   ├── src/hub/
│   │   ├── core/               # settings, logging, db session, errors
│   │   ├── models/             # SQLAlchemy models (tables above)
│   │   ├── schemas/            # Pydantic request/response models
│   │   ├── storage/
│   │   │   ├── files.py        # FileStore interface + local disk impl
│   │   │   └── repositories/   # papers, documents, chunks, chat queries
│   │   ├── ingestion/
│   │   │   ├── http.py         # shared arXiv client: rate limiter, retries
│   │   │   ├── rss.py          # daily announcements
│   │   │   ├── api.py          # id_list metadata batches
│   │   │   ├── oai.py          # OAI-PMH harvest (Phase 6)
│   │   │   ├── pdfs.py         # download, verify, store
│   │   │   └── pipeline.py     # run orchestration, dedup, upserts
│   │   ├── processing/
│   │   │   ├── parse.py        # PyMuPDF -> pages, sections
│   │   │   ├── chunk.py
│   │   │   └── embed.py        # Embedder interface + local model
│   │   ├── ai/
│   │   │   ├── llm.py          # LLMClient interface + Claude impl
│   │   │   ├── prompts/        # versioned prompt files
│   │   │   ├── explainer.py
│   │   │   ├── retrieval.py    # hybrid search, RRF, query rewrite
│   │   │   ├── chat.py         # single / multi / library modes
│   │   │   └── intelligence/   # keywords, trends, related, recommend
│   │   ├── api/
│   │   │   ├── main.py
│   │   │   └── routers/        # papers, search, bookmarks, explain,
│   │   │                       # chat, uploads, trends, admin
│   │   ├── worker/
│   │   │   ├── app.py          # procrastinate app
│   │   │   ├── tasks.py
│   │   │   └── schedules.py    # cron definitions
│   │   └── cli.py              # hub ingest / backfill / reprocess
│   └── tests/
│       ├── fixtures/           # recorded RSS/API responses, sample PDFs
│       ├── unit/
│       └── integration/        # against a test Postgres
├── frontend/
│   ├── package.json
│   └── src/
│       ├── api/                # client generated from OpenAPI
│       ├── pages/              # Today, Search, Paper, Chat, Trends, Library
│       ├── components/
│       └── hooks/
└── data/                       # gitignored: pdfs/, uploads/, model cache
```

## Implementation phases

Seven phases, each ending in something you can run and check. Phases 0 to 4 are the MVP; 5 and 6 add intelligence and hardening once data has accumulated. I'll pause for your review at the end of each phase.

0. **Foundations.** Repository, Docker Compose, Postgres with pgvector, settings, logging, Alembic baseline, CI (ruff, pytest). *Done when* `make up` starts an empty stack and `make test` passes.
1. **Ingestion.** Shared arXiv HTTP client with the rate limiter and retries; RSS discovery; API enrichment; dedup; PDF download; `ingestion_runs`; nightly schedule; `hub ingest backfill`. Tests run against recorded feed fixtures, never live arXiv. *Done when* 7 consecutive days ingest with no duplicates and the run log matches the RSS counts.
2. **Dashboard v1.** API for the daily feed, filters, sort, keyword search (tsvector) and bookmarks; React pages Today, Search, Paper and Library. *Done when* you can browse today's papers by category, search, and bookmark.
3. **Processing and explainer.** Parse, chunk and embed; semantic and hybrid search in the UI; on-demand explanations (beginner and technical) streamed and cached; cost logging. *Done when* any ingested paper can be explained in under a minute and the explanation is saved.
4. **Chat.** Single-paper chat with native page citations; multi-paper and library RAG; PDF upload; chat history. *Done when* answers cite pages you can click through to, and follow-up questions work.
5. **Intelligence.** Related papers, keyphrases, weekly trends, interest profile, recommendations, nightly batch explanations for the shortlist. *Done when* the Trends page shows 4+ weeks of data and the For-you feed ranks bookmarked topics first.
6. **Hardening and extensions.** OAI-PMH backfill and reconciliation, docling for better section and table parsing, topic clusters, LangGraph weekly report agent, optional auth and S3 storage. Scope picked from what Phases 1 to 5 show is needed.

Phases 2 and 3 can overlap once Phase 1's schema is stable.

## Open questions

The design proceeds with the default shown in each line unless you choose otherwise.

- [ ] **Where the code lives:** a new private GitHub repository, or a folder on your computer? (Default: new private repo.)
- [ ] **PDF scope:** download every PDF in the four categories (about 1 to 2 GB a day, estimated), only primary-category papers, or only papers you open or bookmark? (Default: all, with a retention setting.)
- [ ] **Where it runs:** your own machine only, or a small cloud VM so the nightly job runs while your laptop is off? (Default: your machine via Docker Compose.)
- [ ] **GPU for embeddings:** is there a GPU available? Without one, bge-m3 on CPU still handles a day's chunks overnight, but backfills are slower. (Default: CPU.)
- [ ] **LLM budget:** is about $2 to $5 a day for nightly shortlist explanations fine, with on-demand calls on top? Any preference for a cheaper Claude model for bulk work? (Default: Claude Opus 5.5 everywhere, shortlist of 30.)
- [ ] **Your research interests:** a few topics to seed recommendations and the shortlist (for example time-series forecasting, LLM agents, multi-agent RL).
- [ ] **Cross-lists:** include papers whose primary category is elsewhere but are cross-listed into these four? (Default: yes, marked as cross-list.)

## Sources

- [Terms of Use for arXiv APIs](https://info.arxiv.org/help/api/tou.html)
- [arXiv OAI-PMH](https://info.arxiv.org/help/oa/index.html)
- [arXiv RSS feeds](https://info.arxiv.org/help/rss.html)
- [arXiv API group: usage and rate limits update, May 2026](https://groups.google.com/a/arxiv.org/g/api/c/5psYl1JgZjg)
- [pgvector 0.8.2 release](https://www.postgresql.org/about/news/pgvector-082-released-3245)
- [procrastinate on PyPI](https://pypi.org/pypi/procrastinate)
- [docling releases](https://simple-repository.app.cern.ch/project/docling)
- [langgraph releases](https://simple-repository.app.cern.ch/project/langgraph)

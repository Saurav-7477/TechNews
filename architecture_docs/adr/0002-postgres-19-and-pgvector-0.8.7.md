# 0002: PostgreSQL 19 and pgvector 0.8.7 instead of 17 and 0.8.2

Date: 2026-12-14 · Status: accepted

## Context

The MVP design names PostgreSQL 17 and pgvector 0.8.2. While setting up Phase 0:

- The development machine already runs PostgreSQL 19 (port 5432) with the `TechNews` database.
- pgvector 0.8.2 does not compile against PostgreSQL 19. The current release, 0.8.7, does
  (built on Windows with MSVC and `/std:c17`).
- An official `pgvector/pgvector:0.8.7-pg19` image exists.

## Decision

Use PostgreSQL 19 with pgvector 0.8.7 everywhere: the local Windows server, Docker Compose
and CI. Nothing in the design depends on features specific to 17.

## Consequences

- Local, Docker and CI run the same major versions, so behaviour matches.
- Rebuilding pgvector on Windows after a PostgreSQL upgrade needs the Visual Studio C++ Build
  Tools: `nmake /F Makefile.win OPTFLAGS="/std:c17"` with `PGROOT` set, then
  `nmake /F Makefile.win install` from an administrator prompt.

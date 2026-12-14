# 0001: The job queue schema is created by Alembic

Date: 2026-12-14 · Status: accepted

## Context

procrastinate keeps its job tables in our Postgres. It can create them itself
(`procrastinate schema --apply`), but that command is not idempotent and runs outside our
migration history, so a fresh database would need two separate setup steps in the right order.

## Decision

The Alembic baseline (`0001`) creates the `vector` extension and applies the procrastinate
schema shipped with the installed version (3.12.0). Alembic autogenerate ignores
`procrastinate_*` tables. `hub db upgrade` is the only setup command.

## Consequences

- One command sets up any database: local, Docker, CI.
- Upgrading procrastinate is a deliberate step: bump the version, then add an Alembic
  migration that runs the new files from `procrastinate/sql/migrations/` in order.
  Check procrastinate's release notes before bumping.
- The baseline cannot be downgraded; recreate the database instead.

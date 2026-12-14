"""Baseline: pgvector extension and procrastinate job queue schema

Revision ID: 0001
Revises:
Create Date: 2026-12-14

The procrastinate schema is the one shipped with the installed procrastinate version
(3.12.0 when this was written). Upgrading procrastinate later means adding a migration that
runs its new files from procrastinate/sql/migrations; see architecture_docs/adr/0001.
"""

from collections.abc import Sequence

from alembic import op
from procrastinate.schema import SchemaManager

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")

    bind = op.get_bind()
    if bind.exec_driver_sql("SELECT to_regclass('procrastinate_jobs')").scalar() is None:
        # The schema contains '%' and '::' that SQLAlchemy (or psycopg, once given any params)
        # would read as placeholders. Run it on the raw psycopg connection with no parameters,
        # inside the same transaction as the rest of the migration.
        bind.connection.driver_connection.execute(SchemaManager.get_schema())


def downgrade() -> None:
    raise NotImplementedError(
        "The baseline cannot be downgraded. Recreate the database and run `hub db upgrade`."
    )

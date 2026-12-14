"""Operational records: ingestion runs, and the shared clock behind rate limits."""

from datetime import date, datetime
from typing import Any

from sqlalchemy import BigInteger, CheckConstraint, Date, DateTime, Index, Text, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from hub.models import Base


class IngestionRun(Base):
    __tablename__ = "ingestion_runs"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    source: Mapped[str] = mapped_column(Text)  # rss | api | oai | backfill
    target_date: Mapped[date | None] = mapped_column(Date)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(Text, server_default="running")
    cursor: Mapped[str | None] = mapped_column(Text)  # resumption token / last id
    stats: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default="{}")
    error: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (
        CheckConstraint("source IN ('rss', 'api', 'oai', 'backfill')", name="source_valid"),
        CheckConstraint(
            "status IN ('running', 'succeeded', 'partial', 'failed')", name="status_valid"
        ),
        Index("ix_ingestion_runs_source_target_date", "source", "target_date"),
    )


class RateLimit(Base):
    """One row per external service. Locking the row serialises requests across every
    process and machine using this database; last_request_at spaces them out."""

    __tablename__ = "rate_limits"

    name: Mapped[str] = mapped_column(Text, primary_key=True)  # e.g. "arxiv"
    last_request_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

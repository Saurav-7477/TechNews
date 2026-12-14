"""Files: arXiv PDFs and (from Phase 4) user uploads. Parsing, chunking and chat treat both
the same way, which is why they share one table."""

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from hub.models import Base

DOCUMENT_STATUSES = ("pending", "downloaded", "parsed", "embedded", "failed", "unavailable")


class Document(Base):
    __tablename__ = "documents"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    source: Mapped[str] = mapped_column(Text)  # arxiv | upload
    paper_id: Mapped[int | None] = mapped_column(ForeignKey("papers.id", ondelete="CASCADE"))
    version: Mapped[int | None] = mapped_column(Integer)
    owner_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))  # uploads only
    # Null until the file is stored: a row exists from the moment a download is queued,
    # so failures and withdrawn papers are recorded too.
    storage_path: Mapped[str | None] = mapped_column(Text)
    sha256: Mapped[str | None] = mapped_column(Text)
    bytes: Mapped[int | None] = mapped_column(BigInteger)
    page_count: Mapped[int | None] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(Text, server_default="pending")
    attempts: Mapped[int] = mapped_column(Integer, server_default="0")
    parser: Mapped[str | None] = mapped_column(Text)
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        UniqueConstraint("paper_id", "version"),
        CheckConstraint(
            "status IN ('pending', 'downloaded', 'parsed', 'embedded', 'failed', 'unavailable')",
            name="status_valid",
        ),
        # Also limits source to 'arxiv' or 'upload'.
        CheckConstraint(
            "(source = 'arxiv' AND paper_id IS NOT NULL AND version IS NOT NULL) "
            "OR (source = 'upload' AND owner_user_id IS NOT NULL)",
            name="source_fields",
        ),
        # Not unique: two versions can have byte-identical PDFs. Used to find duplicates.
        Index("ix_documents_sha256", "sha256"),
        Index("ix_documents_status", "status"),
    )

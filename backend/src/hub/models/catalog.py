"""The paper catalogue: papers, their versions and authors, and what arXiv announced when.

A paper is identified by its base arXiv ID (e.g. "2412.01234", no version suffix). Each
version is its own row in paper_versions, so replaced papers are tracked, not overwritten.
"""

from datetime import date, datetime

from sqlalchemy import (
    ARRAY,
    BigInteger,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Text,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from hub.models import Base

ANNOUNCE_TYPES = ("new", "cross", "replace", "replace-cross")


class Paper(Base):
    __tablename__ = "papers"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    arxiv_id: Mapped[str] = mapped_column(Text, unique=True)  # base id, no "v2" suffix
    latest_version: Mapped[int] = mapped_column(Integer)
    title: Mapped[str] = mapped_column(Text)
    abstract: Mapped[str] = mapped_column(Text)
    primary_category: Mapped[str] = mapped_column(Text)  # e.g. cs.LG
    categories: Mapped[list[str]] = mapped_column(ARRAY(Text))  # all, incl. cross-lists
    published_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))  # v1 submitted
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))  # latest version
    comments: Mapped[str | None] = mapped_column(Text)
    journal_ref: Mapped[str | None] = mapped_column(Text)
    doi: Mapped[str | None] = mapped_column(Text)
    license: Mapped[str | None] = mapped_column(Text)
    abs_url: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    versions: Mapped[list["PaperVersion"]] = relationship(
        back_populates="paper", order_by="PaperVersion.version"
    )
    authors: Mapped[list["PaperAuthor"]] = relationship(
        back_populates="paper", order_by="PaperAuthor.position"
    )

    __table_args__ = (
        CheckConstraint("latest_version >= 1", name="latest_version_positive"),
        Index("ix_papers_updated_at", "updated_at"),
    )


class PaperVersion(Base):
    __tablename__ = "paper_versions"

    paper_id: Mapped[int] = mapped_column(
        ForeignKey("papers.id", ondelete="CASCADE"), primary_key=True
    )
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    submitted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    pdf_url: Mapped[str] = mapped_column(Text)

    paper: Mapped[Paper] = relationship(back_populates="versions")


class Author(Base):
    """One row per distinct normalised name. Different people who share a name share a row:
    arXiv metadata has no author identifiers, so the MVP does not try to tell them apart."""

    __tablename__ = "authors"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    name: Mapped[str] = mapped_column(Text)
    name_normalized: Mapped[str] = mapped_column(Text, unique=True)


class PaperAuthor(Base):
    __tablename__ = "paper_authors"

    # Keyed by position, not author: two co-authors can share a name (e.g. two "Wei Zhang"s).
    paper_id: Mapped[int] = mapped_column(
        ForeignKey("papers.id", ondelete="CASCADE"), primary_key=True
    )
    position: Mapped[int] = mapped_column(Integer, primary_key=True)
    author_id: Mapped[int] = mapped_column(ForeignKey("authors.id"), index=True)

    paper: Mapped[Paper] = relationship(back_populates="authors")
    author: Mapped[Author] = relationship()


class Announcement(Base):
    """What arXiv announced on which day, per category. Drives the daily dashboard."""

    __tablename__ = "announcements"

    paper_id: Mapped[int] = mapped_column(
        ForeignKey("papers.id", ondelete="CASCADE"), primary_key=True
    )
    announce_date: Mapped[date] = mapped_column(Date, primary_key=True)
    category: Mapped[str] = mapped_column(Text, primary_key=True)
    announce_type: Mapped[str] = mapped_column(Text)
    version: Mapped[int] = mapped_column(Integer)  # the version this announcement was for

    __table_args__ = (
        CheckConstraint(
            "announce_type IN ('new', 'cross', 'replace', 'replace-cross')",
            name="announce_type_valid",
        ),
        Index("ix_announcements_date_category", "announce_date", "category"),
    )

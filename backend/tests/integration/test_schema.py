"""The catalogue schema: migrations match the models, and the database enforces its rules.

Each test runs in a transaction that is rolled back, so the test database stays empty.
"""

import os
from datetime import UTC, date, datetime

import pytest
from sqlalchemy import create_engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not os.getenv("HUB_TEST_DATABASE_URL"), reason="HUB_TEST_DATABASE_URL not set"
    ),
]

NOW = datetime(2026, 12, 14, tzinfo=UTC)


@pytest.fixture(scope="module")
def engine():
    from alembic import command

    from hub.cli import _alembic_config
    from hub.core.settings import get_settings

    command.upgrade(_alembic_config(), "head")
    eng = create_engine(get_settings().sqlalchemy_sync_url)
    yield eng
    eng.dispose()


@pytest.fixture
def session(engine):
    with engine.connect() as conn:
        tx = conn.begin()
        with Session(conn, join_transaction_mode="create_savepoint") as s:
            yield s
        tx.rollback()


def make_paper(arxiv_id: str = "2412.01234", **overrides):
    from hub.models import Paper

    values = dict(
        arxiv_id=arxiv_id,
        latest_version=1,
        title="A paper",
        abstract="An abstract.",
        primary_category="cs.LG",
        categories=["cs.LG", "cs.AI"],
        published_at=NOW,
        updated_at=NOW,
        abs_url=f"https://arxiv.org/abs/{arxiv_id}",
    )
    values.update(overrides)
    return Paper(**values)


def test_models_match_migrations():
    """Fails if someone changes a model without adding a migration (alembic check)."""
    from alembic import command

    from hub.cli import _alembic_config

    command.check(_alembic_config())


def test_downgrade_and_upgrade_0002():
    from alembic import command

    from hub.cli import _alembic_config

    cfg = _alembic_config()
    command.downgrade(cfg, "0001")
    command.upgrade(cfg, "head")


def test_paper_with_versions_authors_and_announcement(session):
    from hub.models import Announcement, Author, PaperAuthor, PaperVersion

    paper = make_paper(latest_version=2)
    session.add(paper)
    session.flush()
    session.add_all(
        [
            PaperVersion(paper_id=paper.id, version=1, submitted_at=NOW, pdf_url="u1"),
            PaperVersion(paper_id=paper.id, version=2, submitted_at=NOW, pdf_url="u2"),
            Announcement(
                paper_id=paper.id,
                announce_date=date(2026, 12, 14),
                category="cs.LG",
                announce_type="replace",
                version=2,
            ),
        ]
    )
    # Two different co-authors with the same name: allowed, keyed by position.
    wei = Author(name="Wei Zhang", name_normalized="wei zhang")
    session.add(wei)
    session.flush()
    session.add_all(
        [
            PaperAuthor(paper_id=paper.id, position=0, author_id=wei.id),
            PaperAuthor(paper_id=paper.id, position=1, author_id=wei.id),
        ]
    )
    session.flush()
    session.refresh(paper)
    assert [v.version for v in paper.versions] == [1, 2]
    assert [a.position for a in paper.authors] == [0, 1]


def test_duplicate_arxiv_id_rejected(session):
    session.add(make_paper("2412.00001"))
    session.flush()
    session.add(make_paper("2412.00001"))
    with pytest.raises(IntegrityError, match="uq_papers_arxiv_id"):
        session.flush()


@pytest.mark.parametrize(
    ("field", "value", "constraint"),
    [
        ("status", "done", "ck_documents_status_valid"),
        ("source", "web", "ck_documents_source_fields"),
    ],
)
def test_document_rejects_invalid_values(session, field, value, constraint):
    from hub.models import Document

    paper = make_paper("2412.00002")
    session.add(paper)
    session.flush()
    values = dict(source="arxiv", paper_id=paper.id, version=1)
    values[field] = value
    session.add(Document(**values))
    with pytest.raises(IntegrityError, match=constraint):
        session.flush()


def test_arxiv_document_needs_paper_and_version(session):
    from hub.models import Document

    session.add(Document(source="arxiv"))
    with pytest.raises(IntegrityError, match="ck_documents_source_fields"):
        session.flush()


def test_one_document_per_paper_version(session):
    from hub.models import Document

    paper = make_paper("2412.00003")
    session.add(paper)
    session.flush()
    session.add(Document(source="arxiv", paper_id=paper.id, version=1))
    session.flush()
    session.add(Document(source="arxiv", paper_id=paper.id, version=1))
    with pytest.raises(IntegrityError, match="uq_documents_paper_id"):
        session.flush()


def test_invalid_announce_type_rejected(session):
    from hub.models import Announcement

    paper = make_paper("2412.00004")
    session.add(paper)
    session.flush()
    session.add(
        Announcement(
            paper_id=paper.id,
            announce_date=date(2026, 12, 14),
            category="cs.LG",
            announce_type="updated",
            version=1,
        )
    )
    with pytest.raises(IntegrityError, match="ck_announcements_announce_type_valid"):
        session.flush()

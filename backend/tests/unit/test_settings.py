import pytest
from pydantic import ValidationError

from hub.core.settings import Settings


def make(**kwargs) -> Settings:
    kwargs.setdefault("database_url", None)
    return Settings(_env_file=None, **kwargs)


def test_url_driver_suffix_is_normalised():
    s = make(database_url="postgresql+asyncpg://u:p@db:5432/hub")
    assert s.libpq_url == "postgresql://u:p@db:5432/hub"
    assert s.sqlalchemy_async_url == "postgresql+asyncpg://u:p@db:5432/hub"
    assert s.sqlalchemy_sync_url == "postgresql+psycopg://u:p@db:5432/hub"


def test_postgres_scheme_alias():
    assert make(database_url="postgres://u@db/hub").libpq_url == "postgresql://u@db/hub"


def test_parts_are_url_quoted():
    s = make(
        postgres_user="hub",
        postgres_password="p@ss:w/rd",
        postgres_host="postgres",
        postgres_port=5432,
        postgres_db="hub",
    )
    assert s.libpq_url == "postgresql://hub:p%40ss%3Aw%2Frd@postgres:5432/hub"


def test_empty_database_url_falls_back_to_parts():
    s = make(database_url="", postgres_user="hub", postgres_db="hub", postgres_host="pg")
    assert s.libpq_url == "postgresql://hub@pg:5432/hub"


def test_url_wins_over_parts():
    s = make(database_url="postgresql://a@x/one", postgres_user="b", postgres_db="two")
    assert s.libpq_url == "postgresql://a@x/one"


def test_missing_database_config_is_an_error():
    with pytest.raises(ValidationError, match="DATABASE_URL"):
        make()


def test_url_is_not_leaked_in_repr():
    s = make(database_url="postgresql://u:secret@db/hub")
    assert "secret" not in repr(s)


def test_arxiv_category_list():
    assert make(database_url="postgresql://u@db/hub").arxiv_category_list == (
        "cs.LG",
        "cs.AI",
        "cs.CV",
        "cs.MA",
    )
    s = make(database_url="postgresql://u@db/hub", arxiv_categories=" cs.CL, ,stat.ML ")
    assert s.arxiv_category_list == ("cs.CL", "stat.ML")


def test_relative_data_dir_is_anchored_at_the_repo_root(tmp_path):
    from pathlib import Path

    repo_root = Path(__file__).resolve().parents[3]
    assert make(database_url="postgresql://u@db/hub").data_dir == repo_root / "data"
    assert make(database_url="postgresql://u@db/hub", data_dir=tmp_path).data_dir == tmp_path

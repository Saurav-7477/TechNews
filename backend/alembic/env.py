from logging.config import fileConfig

from alembic import context
from sqlalchemy import create_engine, pool

from hub.core.settings import get_settings
from hub.models import Base

config = context.config
# The CLI configures logging itself; only use alembic.ini's logging when run as `alembic ...`.
if config.config_file_name is not None and config.attributes.get("configure_logger", True):
    fileConfig(config.config_file_name, disable_existing_loggers=False)

target_metadata = Base.metadata

# procrastinate's tables are created by the baseline migration, not modelled in SQLAlchemy.
EXCLUDED_PREFIXES = ("procrastinate_",)


def include_object(obj, name, type_, reflected, compare_to):
    return not (type_ == "table" and name and name.startswith(EXCLUDED_PREFIXES))


def url() -> str:
    return config.attributes.get("url") or get_settings().sqlalchemy_sync_url


def run_migrations_offline() -> None:
    context.configure(
        url=url(),
        target_metadata=target_metadata,
        include_object=include_object,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    engine = create_engine(url(), poolclass=pool.NullPool)
    with engine.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            include_object=include_object,
            compare_type=True,
        )
        with context.begin_transaction():
            context.run_migrations()
    engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()

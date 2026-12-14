"""Runs only with HUB_TEST_DATABASE_URL set to a disposable Postgres that has pgvector."""

import os

import pytest

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not os.getenv("HUB_TEST_DATABASE_URL"), reason="HUB_TEST_DATABASE_URL not set"
    ),
]


def head_revision() -> str:
    from alembic.script import ScriptDirectory

    from hub.cli import _alembic_config

    return ScriptDirectory.from_config(_alembic_config()).get_current_head()


@pytest.fixture(scope="module", autouse=True)
def migrated():
    from alembic import command

    from hub.cli import _alembic_config

    command.upgrade(_alembic_config(), "head")


async def test_baseline_creates_pgvector_and_queue():
    from hub.core.db import check_database, get_engine

    try:
        s = await check_database()
    finally:
        await get_engine().dispose()
    assert s.pgvector_version is not None
    assert s.queue_ready
    assert s.migration == head_revision()


async def test_upgrade_is_idempotent():
    from alembic import command

    from hub.cli import _alembic_config

    command.upgrade(_alembic_config(), "head")  # second run is a no-op, must not fail


async def test_queue_round_trip():
    from hub.worker.app import app as jobs
    from hub.worker.tasks import ping

    async with jobs.open_async():
        job_id = await ping.defer_async(message="integration")
        await jobs.run_worker_async(wait=False, install_signal_handlers=False)
        status = await jobs.job_manager.get_job_status_async(job_id)
    assert status.value == "succeeded"

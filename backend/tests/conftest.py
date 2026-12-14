"""Test configuration.

Tests never use the database from .env. Unit tests get an unreachable dummy URL; integration
tests run only when HUB_TEST_DATABASE_URL points at a disposable Postgres with pgvector.
"""

import asyncio
import os
import sys

TEST_DATABASE_URL = os.getenv("HUB_TEST_DATABASE_URL")
# Set before any hub module reads settings (hub.api.main and hub.worker.app do so on import).
os.environ["DATABASE_URL"] = TEST_DATABASE_URL or "postgresql://hub:hub@127.0.0.1:1/hub_unit"
os.environ["ENVIRONMENT"] = "test"


if sys.platform == "win32":
    # psycopg's async mode (procrastinate) does not work on Windows' default Proactor loop.
    # Defined only on Windows: pytest-asyncio rejects a hook that returns None.
    def pytest_asyncio_loop_factories(config, item):
        return {"selector": asyncio.SelectorEventLoop}

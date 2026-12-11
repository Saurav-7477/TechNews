"""Check the PostgreSQL connection using the credentials in .env.

    uv run python test/database_check.py

Tests both ways .env describes the database:
  1. POSTGRES_USER / POSTGRES_PASSWORD / POSTGRES_HOST / POSTGRES_PORT / POSTGRES_DB
  2. DATABASE_URL (a SQLAlchemy-style "postgresql+asyncpg://" prefix is accepted)
Passwords are never printed. Exits with code 1 if any check fails.
"""

import asyncio
import os
import re
import sys
import time
from pathlib import Path

import asyncpg
from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parents[1] / ".env")

TIMEOUT = 30  # seconds; the first TLS handshake on this network can be slow


def mask(dsn: str) -> str:
    """Hide the password in a connection URL."""
    return re.sub(r"(://[^:/@]+:)[^@]*@", r"\1****@", dsn)


def from_parts() -> dict | None:
    keys = ["POSTGRES_USER", "POSTGRES_PASSWORD", "POSTGRES_HOST", "POSTGRES_PORT", "POSTGRES_DB"]
    missing = [k for k in keys if not os.getenv(k)]
    if missing:
        print(f"[parts] skipped, missing: {', '.join(missing)}")
        return None
    return {
        "user": os.environ["POSTGRES_USER"],
        "password": os.environ["POSTGRES_PASSWORD"],
        "host": os.environ["POSTGRES_HOST"],
        "port": int(os.environ["POSTGRES_PORT"]),
        "database": os.environ["POSTGRES_DB"],
    }


def from_url() -> str | None:
    url = os.getenv("DATABASE_URL")
    if not url:
        print("[url] skipped, DATABASE_URL is not set")
        return None
    # asyncpg only understands postgresql:// or postgres://, not SQLAlchemy's +driver suffix.
    return re.sub(r"^postgres(ql)?\+\w+://", "postgresql://", url)


async def check(label: str, **connect_args) -> bool:
    where = mask(connect_args["dsn"]) if "dsn" in connect_args else (
        f"{connect_args['user']}@{connect_args['host']}:{connect_args['port']}/{connect_args['database']}"
    )
    print(f"\n[{label}] connecting to {where}")
    start = time.perf_counter()
    try:
        conn = await asyncpg.connect(timeout=TIMEOUT, **connect_args)
    except Exception as e:
        print(f"[{label}] FAILED after {time.perf_counter() - start:.1f}s: {type(e).__name__}: {e}")
        return False

    try:
        print(f"[{label}] connected in {time.perf_counter() - start:.2f}s")
        row = await conn.fetchrow(
            "SELECT version() AS version, current_database() AS db, current_user AS usr, "
            "inet_server_addr()::text AS server_ip, "
            "(SELECT ssl FROM pg_stat_ssl WHERE pid = pg_backend_pid()) AS ssl"
        )
        print(f"[{label}] server:   {row['version'].split(',')[0]}")
        print(f"[{label}] database: {row['db']}  user: {row['usr']}  ssl: {row['ssl']}")

        t = time.perf_counter()
        await conn.fetchval("SELECT 1")
        print(f"[{label}] round trip: {(time.perf_counter() - t) * 1000:.1f} ms")

        tables = await conn.fetchval(
            "SELECT count(*) FROM information_schema.tables "
            "WHERE table_schema NOT IN ('pg_catalog', 'information_schema')"
        )
        print(f"[{label}] user tables: {tables}")

        # pgvector matters if you want to store the 1024-dim embeddings here.
        vector = await conn.fetchrow(
            "SELECT installed_version FROM pg_available_extensions WHERE name = 'vector'"
        )
        if vector is None:
            print(f"[{label}] pgvector: not available on this server")
        else:
            print(f"[{label}] pgvector: {'installed ' + vector['installed_version'] if vector['installed_version'] else 'available, not installed (CREATE EXTENSION vector;)'}")
        return True
    except Exception as e:
        print(f"[{label}] connected, but a query failed: {type(e).__name__}: {e}")
        return False
    finally:
        await conn.close()


async def main() -> int:
    results = []
    if (parts := from_parts()) is not None:
        results.append(await check("parts", **parts))
    if (url := from_url()) is not None:
        results.append(await check("url", dsn=url))

    if not results:
        print("\nNo PostgreSQL credentials found in .env.")
        return 1
    ok = all(results)
    print(f"\n{'OK' if ok else 'FAILED'}: {sum(results)}/{len(results)} connection checks passed")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))

import pytest
from fastapi.testclient import TestClient

from hub.api.main import create_app
from hub.core import db


@pytest.fixture
def client():
    return TestClient(create_app())


def fake_status(**overrides):
    values = dict(
        server_version="17.6", pgvector_version="0.8.2", queue_ready=True, migration="0001"
    )
    values.update(overrides)

    async def check():
        return db.DatabaseStatus(**values)

    return check


def test_ok_when_database_ready(client, monkeypatch):
    monkeypatch.setattr(db, "check_database", fake_status())
    r = client.get("/api/health")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"
    assert body["pgvector_version"] == "0.8.2"
    assert body["migration"] == "0001"


@pytest.mark.parametrize("overrides", [{"pgvector_version": None}, {"queue_ready": False}])
def test_degraded_before_migrations(client, monkeypatch, overrides):
    monkeypatch.setattr(db, "check_database", fake_status(**overrides))
    r = client.get("/api/health")
    assert r.status_code == 200
    assert r.json()["status"] == "degraded"


def test_down_when_database_unreachable(client, monkeypatch):
    async def boom():
        raise ConnectionRefusedError("no database")

    monkeypatch.setattr(db, "check_database", boom)
    r = client.get("/api/health")
    assert r.status_code == 503
    assert r.json() == {
        "status": "down",
        "version": r.json()["version"],
        "database": False,
        "postgres_version": None,
        "pgvector_version": None,
        "queue_ready": False,
        "migration": None,
    }

import importlib
from unittest.mock import MagicMock, patch

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from signalzero.services.database import get_db
from signalzero.utils.config import settings

PROTECTED = [
    ("GET", "/api/signals"),
    ("GET", "/api/signals/1"),
    ("GET", "/api/graph/1706.03762"),
    ("GET", "/api/stats"),
    ("POST", "/api/detect"),
    ("POST", "/api/ingest"),
    ("POST", "/api/digest"),
]


@pytest.fixture(name="client")
def fixture_client(monkeypatch):
    # The module connects to the database on import
    with patch("signalzero.services.database.init_postgres"), patch("sqlalchemy.MetaData.create_all"):
        api = importlib.import_module("signalzero.services.api.main")
    monkeypatch.setitem(api.app.dependency_overrides, get_db, lambda: MagicMock())
    monkeypatch.setattr(settings, "SIGNALZERO_API_KEY", "right")
    return TestClient(api.app)


@pytest.mark.parametrize("method,path", PROTECTED)
@pytest.mark.parametrize("headers", [{}, {"X-API-Key": ""}, {"X-API-Key": "wrong"}])
def test_endpoints_need_the_key(client, method, path, headers):
    assert client.request(method, path, headers=headers).status_code == 401


@pytest.mark.parametrize("method,path", PROTECTED)
def test_api_is_locked_without_a_configured_key(client, monkeypatch, method, path):
    monkeypatch.setattr(settings, "SIGNALZERO_API_KEY", "")
    assert client.request(method, path, headers={"X-API-Key": ""}).status_code == 503


def test_right_key_is_accepted(client):
    assert client.get("/api/signals", headers={"X-API-Key": "right"}).status_code == 200


def test_health_stays_open(client):
    assert client.get("/api/health").status_code == 200


def test_only_health_is_registered_outside_the_protected_router(client):
    open_paths = {r.path for r in client.app.routes if isinstance(r, APIRoute) and not r.dependencies}
    assert open_paths == {"/api/health"}

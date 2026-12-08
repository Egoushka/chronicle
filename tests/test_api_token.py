import pytest

pytest.importorskip("fastapi")
pytest.importorskip("psycopg_pool")
from fastapi.testclient import TestClient  # noqa: E402

from chronicle import api  # noqa: E402


def client():
    return TestClient(api.app)       # no lifespan: no DB needed for a 401


def test_token_gates_everything_but_health(monkeypatch):
    monkeypatch.setenv("CHRONICLE_API_TOKEN", "s3cret")
    c = client()
    assert c.get("/signals").status_code == 401
    assert c.get("/signals", headers={"Authorization": "Bearer nope"}).status_code == 401
    assert c.get("/freshness").status_code == 401

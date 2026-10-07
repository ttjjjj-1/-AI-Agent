from fastapi.testclient import TestClient

from app.main import create_app

client = TestClient(create_app())


def test_health_returns_200() -> None:
    resp = client.get("/health")
    assert resp.status_code == 200


def test_health_response_body() -> None:
    data = client.get("/health").json()
    assert data["status"] == "ok"
    assert data["app_name"] == "SmartOps-Agent"
    assert data["version"] == "0.1.0"


def test_health_response_schema() -> None:
    data = client.get("/health").json()
    assert set(data.keys()) == {"status", "app_name", "version"}


def test_unknown_route_returns_404() -> None:
    resp = client.get("/not-exist")
    assert resp.status_code == 404

import sys
from pathlib import Path

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.main import app


def test_create_redirect_and_report_clicks(tmp_path, monkeypatch):
    monkeypatch.setenv("LINKPULSE_DATABASE_PATH", str(tmp_path / "test.sqlite3"))
    monkeypatch.setenv("LINKPULSE_ADMIN_KEY", "test-secret-key-that-is-long-enough")
    with TestClient(app) as client:
        created = client.post(
            "/api/v1/links",
            headers={"X-API-Key": "test-secret-key-that-is-long-enough"},
            json={"target_url": "https://example.com/campaign", "slug": "summer-2026"},
        )
        assert created.status_code == 201
        assert created.json()["short_path"] == "/summer-2026"

        redirected = client.get(
            "/summer-2026",
            headers={"user-agent": "Mozilla/5.0 (iPhone; Mobile)", "referer": "https://newsletter.example/"},
            follow_redirects=False,
        )
        assert redirected.status_code == 307
        assert redirected.headers["location"] == "https://example.com/campaign"

        stats = client.get(
            "/api/v1/links/summer-2026/stats",
            headers={"X-API-Key": "test-secret-key-that-is-long-enough"},
        )
        assert stats.status_code == 200
        assert stats.json()["clicks"] == 1
        assert stats.json()["device_breakdown"] == {"mobile": 1}
        assert stats.json()["attribution_status"] == "clicks_only_no_conversion_events"


def test_link_creation_requires_api_key(tmp_path, monkeypatch):
    monkeypatch.setenv("LINKPULSE_DATABASE_PATH", str(tmp_path / "test.sqlite3"))
    monkeypatch.setenv("LINKPULSE_ADMIN_KEY", "test-secret-key-that-is-long-enough")
    with TestClient(app) as client:
        response = client.post("/api/v1/links", json={"target_url": "https://example.com"})
        assert response.status_code == 401


def test_rejects_non_http_target(tmp_path, monkeypatch):
    monkeypatch.setenv("LINKPULSE_DATABASE_PATH", str(tmp_path / "test.sqlite3"))
    monkeypatch.setenv("LINKPULSE_ADMIN_KEY", "test-secret-key-that-is-long-enough")
    with TestClient(app) as client:
        response = client.post(
            "/api/v1/links",
            headers={"X-API-Key": "test-secret-key-that-is-long-enough"},
            json={"target_url": "javascript:alert(1)"},
        )
        assert response.status_code == 422


def test_duplicate_slug_returns_conflict(tmp_path, monkeypatch):
    monkeypatch.setenv("LINKPULSE_DATABASE_PATH", str(tmp_path / "test.sqlite3"))
    monkeypatch.setenv("LINKPULSE_ADMIN_KEY", "test-secret-key-that-is-long-enough")
    with TestClient(app) as client:
        headers = {"X-API-Key": "test-secret-key-that-is-long-enough"}
        payload = {"target_url": "https://example.com/a", "slug": "same-code"}
        assert client.post("/api/v1/links", headers=headers, json=payload).status_code == 201
        duplicate = client.post("/api/v1/links", headers=headers, json=payload)
        assert duplicate.status_code == 409

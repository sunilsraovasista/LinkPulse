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


def test_link_lifecycle_updates_redirects_and_audits(tmp_path, monkeypatch):
    monkeypatch.setenv("LINKPULSE_DATABASE_PATH", str(tmp_path / "lifecycle.sqlite3"))
    monkeypatch.setenv("LINKPULSE_ADMIN_KEY", "test-secret-key-that-is-long-enough")
    headers = {"X-API-Key": "test-secret-key-that-is-long-enough"}

    with TestClient(app) as client:
        created = client.post(
            "/api/v1/links",
            headers=headers,
            json={"target_url": "https://example.com/first", "slug": "lifecycle"},
        )
        assert created.status_code == 201

        changed = client.patch(
            "/api/v1/links/lifecycle",
            headers=headers,
            json={"target_url": "https://example.org/second"},
        )
        assert changed.status_code == 200
        assert changed.json()["target_url"] == "https://example.org/second"
        assert changed.json()["is_active"] is True

        redirected = client.get("/lifecycle", follow_redirects=False)
        assert redirected.status_code == 307
        assert redirected.headers["location"] == "https://example.org/second"

        disabled = client.patch(
            "/api/v1/links/lifecycle",
            headers=headers,
            json={"is_active": False},
        )
        assert disabled.status_code == 200
        assert disabled.json()["is_active"] is False
        assert client.get("/lifecycle", follow_redirects=False).status_code == 404

        reenabled = client.patch(
            "/api/v1/links/lifecycle",
            headers=headers,
            json={"is_active": True},
        )
        assert reenabled.status_code == 200
        assert client.get("/lifecycle", follow_redirects=False).status_code == 307

        events = client.get("/api/v1/links/lifecycle/events", headers=headers)
        assert events.status_code == 200
        event_types = [event["event_type"] for event in events.json()["events"]]
        assert event_types == ["created", "destination_changed", "disabled", "reactivated"]


def test_link_update_requires_change_and_valid_destination(tmp_path, monkeypatch):
    monkeypatch.setenv("LINKPULSE_DATABASE_PATH", str(tmp_path / "update-validation.sqlite3"))
    monkeypatch.setenv("LINKPULSE_ADMIN_KEY", "test-secret-key-that-is-long-enough")
    headers = {"X-API-Key": "test-secret-key-that-is-long-enough"}

    with TestClient(app) as client:
        client.post(
            "/api/v1/links",
            headers=headers,
            json={"target_url": "https://example.com/first", "slug": "update-check"},
        )
        empty = client.patch("/api/v1/links/update-check", headers=headers, json={})
        assert empty.status_code == 422
        invalid = client.patch(
            "/api/v1/links/update-check",
            headers=headers,
            json={"target_url": "javascript:alert(1)"},
        )
        assert invalid.status_code == 422
        credentials = client.patch(
            "/api/v1/links/update-check",
            headers=headers,
            json={"target_url": "https://user:pass@example.com"},
        )
        assert credentials.status_code == 422


def test_link_events_endpoint_requires_admin_key(tmp_path, monkeypatch):
    monkeypatch.setenv("LINKPULSE_DATABASE_PATH", str(tmp_path / "events-auth.sqlite3"))
    monkeypatch.setenv("LINKPULSE_ADMIN_KEY", "test-secret-key-that-is-long-enough")
    with TestClient(app) as client:
        client.post(
            "/api/v1/links",
            headers={"X-API-Key": "test-secret-key-that-is-long-enough"},
            json={"target_url": "https://example.com", "slug": "audit-key"},
        )
        response = client.get("/api/v1/links/audit-key/events")
        assert response.status_code == 401


def test_dashboard_serves_html(tmp_path, monkeypatch):
    monkeypatch.setenv("LINKPULSE_DATABASE_PATH", str(tmp_path / "dashboard.sqlite3"))
    with TestClient(app) as client:
        response = client.get("/dashboard")
        assert response.status_code == 200
        assert "LinkPulse" in response.text
        assert "Connect your workspace" in response.text
        assert "Download QR SVG" in response.text
        assert "/qr.svg" in response.text


def test_link_list_requires_admin_key_and_returns_click_counts(tmp_path, monkeypatch):
    monkeypatch.setenv("LINKPULSE_DATABASE_PATH", str(tmp_path / "list.sqlite3"))
    monkeypatch.setenv("LINKPULSE_ADMIN_KEY", "test-secret-key-that-is-long-enough")
    headers = {"X-API-Key": "test-secret-key-that-is-long-enough"}

    with TestClient(app) as client:
        assert client.get("/api/v1/links").status_code == 401
        created = client.post(
            "/api/v1/links",
            headers=headers,
            json={"target_url": "https://example.com/listed", "slug": "listed-link"},
        )
        assert created.status_code == 201
        client.get("/listed-link", follow_redirects=False)
        second = client.post(
            "/api/v1/links",
            headers=headers,
            json={"target_url": "https://example.com/second", "slug": "second-link"},
        )
        assert second.status_code == 201
        listed = client.get("/api/v1/links?limit=1&offset=0", headers=headers)
        assert listed.status_code == 200
        body = listed.json()
        assert body["total"] == 2
        assert body["items"][0]["slug"] == "second-link"
        assert body["summary"] == {"total_links": 2, "active_links": 2, "total_clicks": 1}
        next_page = client.get("/api/v1/links?limit=1&offset=1", headers=headers)
        assert next_page.json()["items"][0]["slug"] == "listed-link"
        assert next_page.json()["items"][0]["clicks"] == 1


def test_stats_include_daily_clicks_and_referrers(tmp_path, monkeypatch):
    monkeypatch.setenv("LINKPULSE_DATABASE_PATH", str(tmp_path / "daily-stats.sqlite3"))
    monkeypatch.setenv("LINKPULSE_ADMIN_KEY", "test-secret-key-that-is-long-enough")
    headers = {"X-API-Key": "test-secret-key-that-is-long-enough"}

    with TestClient(app) as client:
        client.post(
            "/api/v1/links",
            headers=headers,
            json={"target_url": "https://example.com/stats", "slug": "daily-stats"},
        )
        client.get(
            "/daily-stats",
            headers={"referer": "https://campaign.example/page", "user-agent": "Mozilla/5.0"},
            follow_redirects=False,
        )
        response = client.get("/api/v1/links/daily-stats/stats", headers=headers)
        assert response.status_code == 200
        body = response.json()
        assert body["clicks"] == 1
        assert body["clicks_by_day"][-1]["clicks"] == 1
        assert body["referrer_breakdown"][0]["referrer"] == "campaign.example"

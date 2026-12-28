import sqlite3

import pytest
from fastapi.testclient import TestClient

from app import db
from app.main import app


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("LINKPULSE_DB", str(tmp_path / "test.db"))
    db.init_db()
    with TestClient(app) as test_client:
        yield test_client


def test_health(client):
    assert client.get("/health").json() == {"status": "ok"}


def test_shorten_redirect_and_stats(client):
    created = client.post("/shorten", json={"url": "https://example.com/page"})
    assert created.status_code == 201
    code = created.json()["code"]

    redirect = client.get(f"/{code}", follow_redirects=False)
    assert redirect.status_code == 302
    assert redirect.headers["location"] == "https://example.com/page"

    stats = client.get(f"/api/links/{code}/stats").json()
    assert stats["total_clicks"] == 1
    assert len(stats["recent_clicks"]) == 1


def test_custom_alias_and_duplicate(client):
    first = client.post(
        "/shorten", json={"url": "https://example.com/a", "custom_alias": "my-link"}
    )
    assert first.status_code == 201
    assert first.json()["code"] == "my-link"

    duplicate = client.post(
        "/shorten", json={"url": "https://example.com/b", "custom_alias": "my-link"}
    )
    assert duplicate.status_code == 409


def test_invalid_url_and_unknown_code(client):
    assert client.post("/shorten", json={"url": "not-a-url"}).status_code == 422
    assert client.get("/nope99", follow_redirects=False).status_code == 404
    assert client.get("/api/links/nope99/stats").status_code == 404


def test_expired_link_returns_410(client, tmp_path):
    created = client.post(
        "/shorten",
        json={"url": "https://example.com/old", "custom_alias": "old-link", "expires_in_days": 1},
    )
    assert created.status_code == 201
    # Move the expiry into the past, as if a day had passed.
    with sqlite3.connect(tmp_path / "test.db") as conn:
        conn.execute(
            "UPDATE links SET expires_at = '2000-01-01T00:00:00+00:00' WHERE code = 'old-link'"
        )
    assert client.get("/old-link", follow_redirects=False).status_code == 410


def test_recent_links_dashboard_and_qr(client):
    client.post("/shorten", json={"url": "https://example.com/a", "custom_alias": "first-link"})
    client.get("/first-link", follow_redirects=False)
    recent = client.get("/api/links").json()["links"]
    assert recent[0]["code"] == "first-link"
    assert recent[0]["total_clicks"] == 1
    dash = client.get("/api/dashboard").json()
    assert dash["total_links"] == 1 and dash["total_clicks"] == 1
    assert len(dash["last_7_days"]) == 7
    qr = client.get("/api/links/first-link/qr")
    assert qr.status_code == 200
    assert "image/svg+xml" in qr.headers["content-type"]
    assert client.get("/api/links/nope/qr").status_code == 404


def test_banned_alias_rejected(client):
    res = client.post("/shorten", json={"url": "https://example.com", "custom_alias": "paypal"})
    assert res.status_code == 422


def test_rate_limit_blocks_after_limit():
    from app.main import _hits, _rate_limited

    _hits.pop("test-ip", None)
    assert [_rate_limited("test-ip", limit=3) for _ in range(3)] == [False, False, False]
    assert _rate_limited("test-ip", limit=3) is True
    _hits.pop("test-ip", None)

import sqlite3

import pytest
from fastapi.testclient import TestClient

from app import db
from app.main import app


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("ZYNLOLINK_DB", str(tmp_path / "test.db"))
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

def test_register_login_and_my_links(client):
    r = client.post("/api/auth/register", json={"email": "a@example.com", "password": "password123"})
    assert r.status_code == 201
    token = r.json()["token"]
    assert client.post("/api/auth/register", json={"email": "a@example.com", "password": "password123"}).status_code == 409
    assert client.post("/api/auth/login", json={"email": "a@example.com", "password": "wrongpass"}).status_code == 401
    h = {"Authorization": f"Bearer {token}"}
    assert client.get("/api/me", headers=h).json()["user"]["email"] == "a@example.com"
    client.post("/shorten", json={"url": "https://example.com/mine", "custom_alias": "my-link"}, headers=h)
    mine = client.get("/api/my-links", headers=h).json()["links"]
    assert [l["code"] for l in mine] == ["my-link"]
    assert client.get("/api/my-links").status_code == 401

def test_password_link_and_max_clicks(client):
    client.post("/shorten", json={"url": "https://example.com/secret", "custom_alias": "secret1",
                                  "password": "open123", "max_clicks": 1})
    page = client.get("/secret1")
    assert page.status_code == 200 and "Password required" in page.text
    assert client.post("/secret1/unlock", data={"password": "bad"}, follow_redirects=False).status_code == 401
    ok = client.post("/secret1/unlock", data={"password": "open123"}, follow_redirects=False)
    assert ok.status_code == 302
    assert client.get("/secret1").status_code == 410  # click limit reached
    info = client.get("/api/links/secret1").json()
    assert info["has_password"] is True and "password_hash" not in info

def test_full_product_features(client):
    r = client.post("/api/auth/register", json={"email": "b@example.com", "password": "password123"})
    h = {"Authorization": f"Bearer {r.json()['token']}"}
    uid = r.json()["user"]["id"]
    client.post("/shorten", json={"url": "https://example.com/desktop", "custom_alias": "smart1",
        "android_url": "https://example.com/android", "ios_url": "https://example.com/ios",
        "in_bio": True, "title": "My Video"}, headers=h)
    ua_a = {"user-agent": "Mozilla/5.0 (Linux; Android 14) Chrome/120 Safari/537"}
    assert client.get("/smart1", headers=ua_a, follow_redirects=False).headers["location"] == "https://example.com/android"
    an = client.get("/api/links/smart1/analytics").json()
    assert an["by_device"]["Android"] == 1 and an["human_clicks"] == 1
    assert "My Video" in client.get(f"/bio/{uid}").text
    assert "og:title" in client.get("/preview/smart1").text
    utm = client.post("/api/utm", json={"url": "https://example.com/x", "source": "telegram",
                                        "medium": "social", "campaign": "launch"}).json()["url"]
    assert "utm_source=telegram" in utm
    assert "smart1" in client.get("/api/my-links.csv", headers=h).text
    key = client.post("/api/api-keys", headers=h).json()["api_key"]
    bulk = client.post("/api/bulk", json={"urls": ["https://example.com/1", "https://example.com/2"]},
                       headers={"X-API-Key": key}).json()["links"]
    assert len(bulk) == 2
    assert client.get("/api/live").json()["clicks"][0]["code"] == "smart1"


def test_unknown_link_stats_returns_404(client):
    assert client.get("/api/links/no-such-code/stats").status_code == 404


def test_homepage_escapes_user_supplied_values(client):
    """Stored URLs/aliases/referrers must render as text, not markup (XSS)."""
    html = client.get("/").text
    assert "const escapeHtml=" in html
    assert "escapeHtml(l.long_url.slice(0,52))" in html
    assert "escapeHtml(c.referrer_domain" in html
    # The raw, unescaped interpolations must be gone.
    assert "${l.long_url.slice(0,52)}" not in html


def test_homepage_shows_brand(client):
    response = client.get("/")
    assert response.status_code == 200
    assert "ZynloLink" in response.text

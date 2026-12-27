"""SQLite storage for LinkPulse links and clicks.

SQLite keeps the MVP zero-setup. The schema is deliberately small so it can
move to PostgreSQL later without changing the API.
"""

import os
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path


def db_path() -> str:
    return os.environ.get("LINKPULSE_DB", "linkpulse.db")


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(db_path())
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db() -> None:
    path = db_path()
    if path != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    with connect() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS links (
                code       TEXT PRIMARY KEY,
                long_url   TEXT NOT NULL,
                created_at TEXT NOT NULL,
                expires_at TEXT
            );
            CREATE TABLE IF NOT EXISTS clicks (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                code       TEXT NOT NULL REFERENCES links(code),
                clicked_at TEXT NOT NULL,
                referrer   TEXT,
                user_agent TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_clicks_code ON clicks(code);
            """
        )


def _now() -> datetime:
    return datetime.now(timezone.utc)


def create_link(code: str, long_url: str, expires_in_days: int | None) -> dict:
    created = _now()
    expires = created + timedelta(days=expires_in_days) if expires_in_days else None
    with connect() as conn:
        conn.execute(
            "INSERT INTO links (code, long_url, created_at, expires_at) VALUES (?, ?, ?, ?)",
            (code, long_url, created.isoformat(), expires.isoformat() if expires else None),
        )
    return get_link(code)


def get_link(code: str) -> dict | None:
    with connect() as conn:
        row = conn.execute("SELECT * FROM links WHERE code = ?", (code,)).fetchone()
    return dict(row) if row else None


def is_expired(link: dict) -> bool:
    if not link["expires_at"]:
        return False
    return datetime.fromisoformat(link["expires_at"]) <= _now()


def record_click(code: str, referrer: str | None, user_agent: str | None) -> None:
    # Privacy: no raw IP address is stored, and headers are truncated.
    with connect() as conn:
        conn.execute(
            "INSERT INTO clicks (code, clicked_at, referrer, user_agent) VALUES (?, ?, ?, ?)",
            (code, _now().isoformat(), (referrer or "")[:300] or None, (user_agent or "")[:300] or None),
        )


def click_stats(code: str, recent_limit: int = 10) -> dict:
    with connect() as conn:
        total = conn.execute(
            "SELECT COUNT(*) AS n FROM clicks WHERE code = ?", (code,)
        ).fetchone()["n"]
        recent = conn.execute(
            "SELECT clicked_at, referrer, user_agent FROM clicks "
            "WHERE code = ? ORDER BY id DESC LIMIT ?",
            (code, recent_limit),
        ).fetchall()
    return {"total_clicks": total, "recent_clicks": [dict(r) for r in recent]}


def list_links(limit: int = 20) -> list[dict]:
    """Recent links with click counts, newest first."""
    with connect() as conn:
        rows = conn.execute(
            """
            SELECT l.code, l.long_url, l.created_at, l.expires_at,
                   COUNT(c.id) AS total_clicks
            FROM links l LEFT JOIN clicks c ON c.code = l.code
            GROUP BY l.code ORDER BY l.created_at DESC LIMIT ?
            """,
            (limit,),
        ).fetchall()
    return [dict(r) for r in rows]


def dashboard_stats() -> dict:
    """Totals plus clicks per day for the last 7 days (UTC)."""
    with connect() as conn:
        total_links = conn.execute("SELECT COUNT(*) AS n FROM links").fetchone()["n"]
        total_clicks = conn.execute("SELECT COUNT(*) AS n FROM clicks").fetchone()["n"]
        rows = conn.execute(
            """
            SELECT substr(clicked_at, 1, 10) AS day, COUNT(*) AS n
            FROM clicks WHERE clicked_at >= date('now', '-6 days')
            GROUP BY day ORDER BY day
            """
        ).fetchall()
    by_day = {r["day"]: r["n"] for r in rows}
    today = _now().date()
    last_7 = [
        {"day": (today - timedelta(days=i)).isoformat(),
         "clicks": by_day.get((today - timedelta(days=i)).isoformat(), 0)}
        for i in range(6, -1, -1)
    ]
    return {"total_links": total_links, "total_clicks": total_clicks, "last_7_days": last_7}

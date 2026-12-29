"""Storage for ZynloLink links and clicks.

Local/dev/tests: SQLite file (zero setup).
Production: set TURSO_DATABASE_URL + TURSO_AUTH_TOKEN and every operation
goes to Turso (libSQL, SQLite-compatible) over its HTTP pipeline API using
only the standard library, so links/accounts survive serverless restarts.
"""

import base64
import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path


def db_path() -> str:
    return os.environ.get("ZYNLOLINK_DB", "zynlolink.db")


def _turso_config() -> tuple[str, str] | None:
    url = os.environ.get("TURSO_DATABASE_URL", "").strip()
    token = os.environ.get("TURSO_AUTH_TOKEN", "").strip()
    if not url or not token:
        return None
    if url.startswith("libsql://"):
        url = "https://" + url[len("libsql://"):]
    return url.rstrip("/"), token


def _encode_value(v):
    if v is None:
        return {"type": "null"}
    if isinstance(v, bool):
        return {"type": "integer", "value": str(int(v))}
    if isinstance(v, int):
        return {"type": "integer", "value": str(v)}
    if isinstance(v, float):
        return {"type": "float", "value": v}
    if isinstance(v, (bytes, bytearray)):
        return {"type": "blob", "base64": base64.b64encode(bytes(v)).decode()}
    return {"type": "text", "value": str(v)}


def _decode_value(v):
    t = v.get("type")
    if t == "null":
        return None
    if t == "integer":
        return int(v["value"])
    if t == "float":
        return float(v["value"])
    if t == "blob":
        return base64.b64decode(v["base64"])
    return v.get("value")


class _Row(dict):
    """Dict row that also supports index access, like sqlite3.Row."""
    def __init__(self, cols, values):
        super().__init__(zip(cols, values))
        self._values = list(values)
    def __getitem__(self, key):
        if isinstance(key, int):
            return self._values[key]
        return super().__getitem__(key)


class _Cursor:
    def __init__(self, rows, lastrowid=None):
        self._rows = rows
        self.lastrowid = lastrowid
    def fetchone(self):
        return self._rows[0] if self._rows else None
    def fetchall(self):
        return list(self._rows)
    def __iter__(self):
        return iter(self._rows)


class TursoConnection:
    """Minimal sqlite3.Connection-shaped client for Turso's HTTP API."""
    def __init__(self, url, token):
        self._url, self._token = url, token

    def _pipeline(self, statements):
        reqs = [{"type": "execute",
                 "stmt": {"sql": sql, "args": [_encode_value(a) for a in args]}}
                for sql, args in statements]
        reqs.append({"type": "close"})
        req = urllib.request.Request(
            self._url + "/v2/pipeline",
            data=json.dumps({"requests": reqs}).encode(),
            headers={"Authorization": f"Bearer {self._token}",
                     "Content-Type": "application/json"},
            method="POST")
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                data = json.loads(resp.read())
        except urllib.error.HTTPError as e:
            raise sqlite3.OperationalError(f"Turso HTTP {e.code}") from e
        results = []
        for item in data.get("results", []):
            if item.get("type") == "error":
                msg = (item.get("error") or {}).get("message", "Turso error")
                if "UNIQUE constraint" in msg or "constraint failed" in msg.lower():
                    raise sqlite3.IntegrityError(msg)
                raise sqlite3.OperationalError(msg)
            if item.get("type") == "ok" and item.get("response", {}).get("type") == "execute":
                results.append(item["response"]["result"])
        return results

    def execute(self, sql, params=()):
        result = self._pipeline([(sql, tuple(params))])[0]
        cols = [c["name"] for c in result.get("cols", [])]
        rows = [_Row(cols, [_decode_value(v) for v in row])
                for row in result.get("rows", [])]
        last = result.get("last_insert_rowid")
        return _Cursor(rows, int(last) if last is not None else None)

    def executescript(self, script):
        statements = [(s.strip(), ()) for s in script.split(";") if s.strip()]
        if statements:
            self._pipeline(statements)
        return _Cursor([])

    def __enter__(self):
        return self
    def __exit__(self, *exc):
        return False
    def close(self):
        pass


def connect():
    cfg = _turso_config()
    if cfg:
        return TursoConnection(*cfg)
    conn = sqlite3.connect(db_path())
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db() -> None:
    if not _turso_config():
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
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                email TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS sessions (
                token_hash TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL REFERENCES users(id),
                created_at TEXT NOT NULL
            );
            """
        )
        cols = {r[1] for r in conn.execute("PRAGMA table_info(links)")}
        for col, ddl in [("owner_id", "INTEGER"), ("password_hash", "TEXT"), ("max_clicks", "INTEGER")]:
            if col not in cols:
                conn.execute(f"ALTER TABLE links ADD COLUMN {col} {ddl}")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def create_link(code: str, long_url: str, expires_in_days: int | None, owner_id: int | None = None, password: str | None = None, max_clicks: int | None = None) -> dict:
    created = _now()
    expires = created + timedelta(days=expires_in_days) if expires_in_days else None
    with connect() as conn:
        conn.execute(
            "INSERT INTO links (code, long_url, created_at, expires_at, owner_id, password_hash, max_clicks) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (code, long_url, created.isoformat(), expires.isoformat() if expires else None,
             owner_id, hash_password(password) if password else None, max_clicks),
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
            SELECT l.code, l.long_url, l.created_at, l.expires_at, l.max_clicks, (l.password_hash IS NOT NULL) AS has_password,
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


# --- Auth: PBKDF2 password hashing + hashed session tokens (never store raw) ---
def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 200_000)
    return f"pbkdf2${salt.hex()}${dk.hex()}"

def verify_password(password: str, stored: str | None) -> bool:
    if not stored:
        return False
    try:
        _, salt_hex, dk_hex = stored.split("$")
    except ValueError:
        return False
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt_hex), 200_000)
    return hmac.compare_digest(dk.hex(), dk_hex)

def create_user(email: str, password: str) -> dict:
    with connect() as conn:
        cur = conn.execute(
            "INSERT INTO users (email, password_hash, created_at) VALUES (?, ?, ?)",
            (email.lower(), hash_password(password), _now().isoformat()))
        uid = cur.lastrowid
    return {"id": uid, "email": email.lower()}

def get_user_by_email(email: str) -> dict | None:
    with connect() as conn:
        row = conn.execute("SELECT * FROM users WHERE email = ?", (email.lower(),)).fetchone()
    return dict(row) if row else None

def create_session(user_id: int) -> str:
    token = secrets.token_urlsafe(32)
    with connect() as conn:
        conn.execute("INSERT INTO sessions (token_hash, user_id, created_at) VALUES (?, ?, ?)",
                     (hashlib.sha256(token.encode()).hexdigest(), user_id, _now().isoformat()))
    return token

def user_for_token(token: str | None) -> dict | None:
    if not token:
        return None
    with connect() as conn:
        row = conn.execute(
            "SELECT u.id, u.email FROM sessions s JOIN users u ON u.id = s.user_id WHERE s.token_hash = ?",
            (hashlib.sha256(token.encode()).hexdigest(),)).fetchone()
    return dict(row) if row else None

def list_user_links(user_id: int, limit: int = 100) -> list[dict]:
    with connect() as conn:
        rows = conn.execute(
            """SELECT l.code, l.long_url, l.created_at, l.expires_at, l.max_clicks, (l.password_hash IS NOT NULL) AS has_password, l.max_clicks,
                      (l.password_hash IS NOT NULL) AS has_password, COUNT(c.id) AS total_clicks
               FROM links l LEFT JOIN clicks c ON c.code = l.code
               WHERE l.owner_id = ? GROUP BY l.code ORDER BY l.created_at DESC LIMIT ?""",
            (user_id, limit)).fetchall()
    return [dict(r) for r in rows]

def click_count(code: str) -> int:
    with connect() as conn:
        return conn.execute("SELECT COUNT(*) AS n FROM clicks WHERE code = ?", (code,)).fetchone()["n"]

# --- Full-product additions: analytics, bio, API keys, routing ---
def init_extra() -> None:
    init_db()
    with connect() as conn:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(links)")}
        for col, ddl in [("android_url","TEXT"),("ios_url","TEXT"),("ab_url","TEXT"),
                         ("ab_weight","INTEGER"),("in_bio","INTEGER DEFAULT 0"),("title","TEXT")]:
            if col not in cols:
                conn.execute(f"ALTER TABLE links ADD COLUMN {col} {ddl}")
        ccols = {r[1] for r in conn.execute("PRAGMA table_info(clicks)")}
        for col in ("device","browser","referrer_domain","is_bot"):
            if col not in ccols:
                conn.execute(f"ALTER TABLE clicks ADD COLUMN {col} {'INTEGER DEFAULT 0' if col=='is_bot' else 'TEXT'}")
        conn.execute("""CREATE TABLE IF NOT EXISTS api_keys (
            id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL REFERENCES users(id),
            key_hash TEXT UNIQUE NOT NULL, label TEXT, created_at TEXT NOT NULL)""")

def parse_agent(ua: str | None) -> tuple[str, str, bool]:
    u = (ua or "").lower()
    bot = any(x in u for x in ("bot", "crawler", "spider", "curl", "python-requests", "headless"))
    device = "Android" if "android" in u else "iOS" if ("iphone" in u or "ipad" in u) else "Desktop"
    browser = ("Edge" if "edg/" in u else "Chrome" if "chrome" in u else
               "Safari" if "safari" in u else "Firefox" if "firefox" in u else "Other")
    return device, browser, bot

def record_click2(code, referrer, user_agent):
    from urllib.parse import urlparse
    device, browser, bot = parse_agent(user_agent)
    domain = urlparse(referrer).netloc if referrer else "direct"
    with connect() as conn:
        conn.execute("INSERT INTO clicks (code, clicked_at, referrer, user_agent, device, browser, referrer_domain, is_bot) VALUES (?,?,?,?,?,?,?,?)",
                     (code, _now().isoformat(), (referrer or "")[:300] or None, (user_agent or "")[:300] or None,
                      device, browser, domain or "direct", int(bot)))

def analytics(code: str) -> dict:
    with connect() as conn:
        def agg(col):
            rows = conn.execute(f"SELECT COALESCE({col},'unknown') k, COUNT(*) n FROM clicks WHERE code=? GROUP BY k ORDER BY n DESC", (code,)).fetchall()
            return {r["k"]: r["n"] for r in rows}
        total = conn.execute("SELECT COUNT(*) n FROM clicks WHERE code=?", (code,)).fetchone()["n"]
        bots = conn.execute("SELECT COUNT(*) n FROM clicks WHERE code=? AND COALESCE(is_bot,0)=1", (code,)).fetchone()["n"]
    return {"total_clicks": total, "human_clicks": total-bots, "bot_clicks": bots,
            "by_device": agg("device"), "by_browser": agg("browser"), "by_referrer": agg("referrer_domain")}

def set_link_extras(code, android_url=None, ios_url=None, ab_url=None, ab_weight=None, in_bio=False, title=None):
    with connect() as conn:
        conn.execute("UPDATE links SET android_url=?, ios_url=?, ab_url=?, ab_weight=?, in_bio=?, title=? WHERE code=?",
                     (android_url, ios_url, ab_url, ab_weight, int(in_bio), title, code))

def bio_links(user_id: int) -> list[dict]:
    with connect() as conn:
        rows = conn.execute("""SELECT l.code, l.long_url, l.title, COUNT(c.id) total_clicks
            FROM links l LEFT JOIN clicks c ON c.code=l.code
            WHERE l.owner_id=? AND COALESCE(l.in_bio,0)=1 GROUP BY l.code ORDER BY l.created_at DESC""", (user_id,)).fetchall()
    return [dict(r) for r in rows]

def create_api_key(user_id: int, label: str = "default") -> str:
    key = "lp_" + secrets.token_urlsafe(24)
    with connect() as conn:
        conn.execute("INSERT INTO api_keys (user_id, key_hash, label, created_at) VALUES (?,?,?,?)",
                     (user_id, hashlib.sha256(key.encode()).hexdigest(), label, _now().isoformat()))
    return key

def user_for_api_key(key: str | None) -> dict | None:
    if not key:
        return None
    with connect() as conn:
        row = conn.execute("""SELECT u.id, u.email FROM api_keys k JOIN users u ON u.id=k.user_id
                              WHERE k.key_hash=?""", (hashlib.sha256(key.encode()).hexdigest(),)).fetchone()
    return dict(row) if row else None

def live_clicks(limit: int = 20) -> list[dict]:
    with connect() as conn:
        rows = conn.execute("""SELECT code, clicked_at, device, browser, referrer_domain
            FROM clicks ORDER BY id DESC LIMIT ?""", (limit,)).fetchall()
    return [dict(r) for r in rows]

import json
import sqlite3

import pytest

from app import db


def _fake_response(payload):
    class Resp:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self):
            return json.dumps(payload).encode()

    return Resp()


def test_turso_encode_decode_roundtrip():
    for value in [None, 0, 42, True, 1.5, "hello", b"\x00\x01"]:
        encoded = db._encode_value(value)
        expected = int(value) if isinstance(value, bool) else value
        assert db._decode_value(encoded) == expected


def test_turso_execute_builds_pipeline_request(monkeypatch):
    captured = {}

    def fake_urlopen(req, timeout=None):
        captured["url"] = req.full_url
        captured["auth"] = req.headers.get("Authorization")
        captured["body"] = json.loads(req.data)
        return _fake_response({"results": [
            {"type": "ok", "response": {"type": "execute", "result": {
                "cols": [{"name": "n"}, {"name": "label"}],
                "rows": [[{"type": "integer", "value": "7"},
                          {"type": "text", "value": "x"}]],
                "affected_row_count": 0, "last_insert_rowid": "9"}}},
            {"type": "ok", "response": {"type": "close"}},
        ]})

    monkeypatch.setattr(db.urllib.request, "urlopen", fake_urlopen)
    conn = db.TursoConnection("https://example.turso.io", "secret-token")
    cur = conn.execute("SELECT ? AS n", (7,))
    row = cur.fetchone()
    assert row["n"] == 7 and row[1] == "x" and dict(row)["label"] == "x"
    assert cur.lastrowid == 9
    assert captured["url"] == "https://example.turso.io/v2/pipeline"
    assert captured["auth"] == "Bearer secret-token"
    stmt = captured["body"]["requests"][0]["stmt"]
    assert stmt["args"] == [{"type": "integer", "value": "7"}]


def test_turso_unique_error_becomes_integrity_error(monkeypatch):
    def fake_urlopen(req, timeout=None):
        return _fake_response({"results": [
            {"type": "error",
             "error": {"message": "UNIQUE constraint failed: links.code"}},
        ]})

    monkeypatch.setattr(db.urllib.request, "urlopen", fake_urlopen)
    conn = db.TursoConnection("https://example.turso.io", "t")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO links (code) VALUES (?)", ("dup",))


def test_connect_uses_turso_only_when_env_set(monkeypatch):
    monkeypatch.delenv("TURSO_DATABASE_URL", raising=False)
    monkeypatch.delenv("TURSO_AUTH_TOKEN", raising=False)
    assert isinstance(db.connect(), sqlite3.Connection)
    monkeypatch.setenv("TURSO_DATABASE_URL", "libsql://example.turso.io")
    monkeypatch.setenv("TURSO_AUTH_TOKEN", "t")
    conn = db.connect()
    assert isinstance(conn, db.TursoConnection)
    assert conn._url == "https://example.turso.io"

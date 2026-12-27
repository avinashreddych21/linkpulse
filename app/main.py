"""LinkPulse API: shorten URLs, redirect, and track clicks."""

import io
import sqlite3
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse, Response
import segno
from pydantic import BaseModel, Field, HttpUrl

from app import db
from app.codes import generate_code, is_valid_code

STATIC_DIR = Path(__file__).parent / "static"


@asynccontextmanager
async def lifespan(_app: FastAPI):
    db.init_db()
    yield


app = FastAPI(title="LinkPulse", version="2.0.0", lifespan=lifespan)

# Simple per-IP rate limit for link creation (30/minute).
_hits: dict[str, deque] = defaultdict(deque)


def _rate_limited(ip: str, limit: int = 30, window: int = 60) -> bool:
    now = time.monotonic()
    q = _hits[ip]
    while q and q[0] <= now - window:
        q.popleft()
    if len(q) >= limit:
        return True
    q.append(now)
    return False


class ShortenRequest(BaseModel):
    url: HttpUrl
    custom_alias: str | None = Field(default=None, min_length=4, max_length=32)
    expires_in_days: int | None = Field(default=None, ge=1, le=3650)


@app.get("/", include_in_schema=False)
def home() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


@app.post("/shorten", status_code=201)
def shorten(payload: ShortenRequest, request: Request) -> dict:
    if _rate_limited(request.client.host if request.client else "unknown"):
        raise HTTPException(429, "Too many links created. Wait a minute and try again.")
    db.init_db()
    long_url = str(payload.url)

    if payload.custom_alias:
        code = payload.custom_alias
        if not is_valid_code(code):
            raise HTTPException(422, "Alias must be 4-32 letters, digits, '-' or '_' and not a reserved word.")
        try:
            link = db.create_link(code, long_url, payload.expires_in_days)
        except sqlite3.IntegrityError:
            raise HTTPException(409, f"Alias '{code}' is already taken.")
    else:
        link = None
        for _ in range(5):  # retry on the rare random-code collision
            try:
                link = db.create_link(generate_code(), long_url, payload.expires_in_days)
                break
            except sqlite3.IntegrityError:
                continue
        if link is None:
            raise HTTPException(500, "Could not generate a unique code. Try again.")

    return {
        "code": link["code"],
        "short_url": str(request.base_url) + link["code"],
        "long_url": link["long_url"],
        "created_at": link["created_at"],
        "expires_at": link["expires_at"],
    }


@app.get("/api/links/{code}")
def link_info(code: str) -> dict:
    db.init_db()
    link = db.get_link(code)
    if link is None:
        raise HTTPException(404, "Short link not found.")
    return {**link, "expired": db.is_expired(link)}


@app.get("/api/links/{code}/stats")
def link_stats(code: str) -> dict:
    db.init_db()
    link = db.get_link(code)
    if link is None:
        raise HTTPException(404, "Short link not found.")
    return {"code": code, "long_url": link["long_url"], **db.click_stats(code)}


@app.get("/api/links")
def recent_links(limit: int = 20) -> dict:
    db.init_db()
    return {"links": db.list_links(max(1, min(limit, 100)))}


@app.get("/api/dashboard")
def dashboard() -> dict:
    db.init_db()
    return db.dashboard_stats()


@app.get("/api/links/{code}/qr")
def link_qr(code: str, request: Request) -> Response:
    db.init_db()
    if db.get_link(code) is None:
        raise HTTPException(404, "Short link not found.")
    short_url = str(request.base_url) + code
    buf = io.BytesIO()
    segno.make(short_url, error="m").save(buf, kind="svg", scale=8, border=2, dark="#050505", light="#ffffff")
    return Response(buf.getvalue(), media_type="image/svg+xml",
                    headers={"Content-Disposition": f'inline; filename="linkpulse-{code}.svg"'})


@app.get("/{code}", include_in_schema=False)
def redirect(code: str, request: Request) -> RedirectResponse:
    db.init_db()
    link = db.get_link(code)
    if link is None:
        raise HTTPException(404, "Short link not found.")
    if db.is_expired(link):
        raise HTTPException(410, "This short link has expired.")
    db.record_click(
        code,
        referrer=request.headers.get("referer"),
        user_agent=request.headers.get("user-agent"),
    )
    return RedirectResponse(link["long_url"], status_code=302)

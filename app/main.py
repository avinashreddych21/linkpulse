"""ZynloLink API: shorten URLs, redirect, and track clicks."""

import csv
import hashlib
import io
import sqlite3
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Form, Header, HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
import segno
from pydantic import BaseModel, Field, HttpUrl

from app import db
from app.codes import generate_code, is_valid_code

STATIC_DIR = Path(__file__).parent / "static"


@asynccontextmanager
async def lifespan(_app: FastAPI):
    db.init_extra()
    yield


app = FastAPI(title="ZynloLink", version="3.0.0", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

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
    password: str | None = Field(default=None, min_length=4, max_length=128)
    max_clicks: int | None = Field(default=None, ge=1, le=1_000_000)
    android_url: HttpUrl | None = None
    ios_url: HttpUrl | None = None
    ab_url: HttpUrl | None = None
    ab_weight: int | None = Field(default=None, ge=1, le=99)
    in_bio: bool = False
    title: str | None = Field(default=None, max_length=120)

class AuthRequest(BaseModel):
    email: str = Field(min_length=5, max_length=254, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    password: str = Field(min_length=8, max_length=128)

_link_cache: dict[str, tuple[float, dict]] = {}
def _cached_link(code: str) -> dict | None:
    hit = _link_cache.get(code)
    if hit and time.monotonic() - hit[0] < 60:
        return hit[1]
    link = db.get_link(code)
    if link:
        _link_cache[code] = (time.monotonic(), link)
    return link

def _current_user(authorization: str | None, x_api_key: str | None = None) -> dict | None:
    if x_api_key:
        return db.user_for_api_key(x_api_key)
    if authorization and authorization.lower().startswith("bearer "):
        return db.user_for_token(authorization[7:].strip())
    return None

def _public_link(link: dict) -> dict:
    return {k: v for k, v in link.items() if k not in ("password_hash", "owner_id")} | {
        "has_password": bool(link.get("password_hash"))}


@app.get("/", include_in_schema=False)
def home() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


@app.post("/shorten", status_code=201)
def shorten(payload: ShortenRequest, request: Request, authorization: str | None = Header(default=None), x_api_key: str | None = Header(default=None)) -> dict:
    if _rate_limited(request.client.host if request.client else "unknown"):
        raise HTTPException(429, "Too many links created. Wait a minute and try again.")
    db.init_extra()
    user = _current_user(authorization, x_api_key)
    owner_id = user["id"] if user else None
    long_url = str(payload.url)

    if payload.custom_alias:
        code = payload.custom_alias
        if not is_valid_code(code):
            raise HTTPException(422, "Alias must be 4-32 letters, digits, '-' or '_' and not a reserved word.")
        try:
            link = db.create_link(code, long_url, payload.expires_in_days, owner_id, payload.password, payload.max_clicks)
        except sqlite3.IntegrityError:
            raise HTTPException(409, f"Alias '{code}' is already taken.")
    else:
        link = None
        for _ in range(5):  # retry on the rare random-code collision
            try:
                link = db.create_link(generate_code(), long_url, payload.expires_in_days, owner_id, payload.password, payload.max_clicks)
                break
            except sqlite3.IntegrityError:
                continue
        if link is None:
            raise HTTPException(500, "Could not generate a unique code. Try again.")

    db.set_link_extras(link["code"], str(payload.android_url) if payload.android_url else None,
                       str(payload.ios_url) if payload.ios_url else None,
                       str(payload.ab_url) if payload.ab_url else None, payload.ab_weight,
                       payload.in_bio, payload.title)
    _link_cache.pop(link["code"], None)
    return {
        "code": link["code"],
        "short_url": str(request.base_url) + link["code"],
        "long_url": link["long_url"],
        "created_at": link["created_at"],
        "expires_at": link["expires_at"],
    }


@app.get("/api/links/{code}")
def link_info(code: str) -> dict:
    db.init_extra()
    link = db.get_link(code)
    if link is None:
        raise HTTPException(404, "Short link not found.")
    return {**_public_link(link), "expired": db.is_expired(link)}


@app.get("/api/links/{code}/stats")
def link_stats(code: str) -> dict:
    db.init_extra()
    link = db.get_link(code)
    if link is None:
        raise HTTPException(404, "Short link not found.")
    return {"code": code, "long_url": link["long_url"], **db.click_stats(code)}


@app.post("/api/auth/register", status_code=201)
def register(payload: AuthRequest) -> dict:
    db.init_extra()
    try:
        user = db.create_user(payload.email, payload.password)
    except sqlite3.IntegrityError:
        raise HTTPException(409, "An account with this email already exists.")
    return {"token": db.create_session(user["id"]), "user": user}

@app.post("/api/auth/login")
def login(payload: AuthRequest) -> dict:
    db.init_extra()
    user = db.get_user_by_email(payload.email)
    if user is None or not db.verify_password(payload.password, user["password_hash"]):
        raise HTTPException(401, "Invalid email or password.")
    return {"token": db.create_session(user["id"]), "user": {"id": user["id"], "email": user["email"]}}

@app.get("/api/me")
def me(authorization: str | None = Header(default=None)) -> dict:
    db.init_extra()
    user = _current_user(authorization)
    if user is None:
        raise HTTPException(401, "Login required.")
    return {"user": user}

@app.get("/api/my-links")
def my_links(authorization: str | None = Header(default=None), x_api_key: str | None = Header(default=None)) -> dict:
    db.init_extra()
    user = _current_user(authorization, x_api_key)
    if user is None:
        raise HTTPException(401, "Login required.")
    return {"links": db.list_user_links(user["id"])}

@app.get("/api/links")
def recent_links(limit: int = 20) -> dict:
    db.init_extra()
    return {"links": db.list_links(max(1, min(limit, 100)))}


@app.get("/api/dashboard")
def dashboard() -> dict:
    db.init_extra()
    return db.dashboard_stats()


@app.get("/api/links/{code}/qr")
def link_qr(code: str, request: Request) -> Response:
    db.init_extra()
    if db.get_link(code) is None:
        raise HTTPException(404, "Short link not found.")
    short_url = str(request.base_url) + code
    buf = io.BytesIO()
    segno.make(short_url, error="m").save(buf, kind="svg", scale=8, border=2, dark="#050505", light="#ffffff")
    return Response(buf.getvalue(), media_type="image/svg+xml",
                    headers={"Content-Disposition": f'inline; filename="zynlolink-{code}.svg"'})



class UtmRequest(BaseModel):
    url: HttpUrl
    source: str = Field(min_length=1, max_length=80)
    medium: str = Field(min_length=1, max_length=80)
    campaign: str = Field(min_length=1, max_length=120)

class BulkRequest(BaseModel):
    urls: list[HttpUrl] = Field(min_length=1, max_length=50)

@app.get("/api/links/{code}/analytics")
def link_analytics(code: str) -> dict:
    db.init_extra()
    if db.get_link(code) is None:
        raise HTTPException(404, "Short link not found.")
    return {"code": code, **db.analytics(code)}

@app.post("/api/utm")
def utm_builder(payload: UtmRequest) -> dict:
    from urllib.parse import urlencode, urlparse, parse_qsl, urlunparse
    parts = urlparse(str(payload.url))
    q = dict(parse_qsl(parts.query))
    q.update({"utm_source": payload.source, "utm_medium": payload.medium, "utm_campaign": payload.campaign})
    return {"url": urlunparse(parts._replace(query=urlencode(q)))}

@app.get("/api/my-links.csv")
def my_links_csv(authorization: str | None = Header(default=None), x_api_key: str | None = Header(default=None)) -> Response:
    db.init_extra()
    user = _current_user(authorization, x_api_key)
    if user is None:
        raise HTTPException(401, "Login required.")
    buf = io.StringIO(); w = csv.writer(buf)
    w.writerow(["code", "long_url", "total_clicks", "created_at", "expires_at", "max_clicks", "has_password"])
    for l in db.list_user_links(user["id"]):
        w.writerow([l["code"], l["long_url"], l["total_clicks"], l["created_at"], l["expires_at"], l["max_clicks"], bool(l["has_password"])])
    return Response(buf.getvalue(), media_type="text/csv",
                    headers={"Content-Disposition": 'attachment; filename="zynlolink-my-links.csv"'})

@app.post("/api/bulk", status_code=201)
def bulk_shorten(payload: BulkRequest, request: Request, authorization: str | None = Header(default=None), x_api_key: str | None = Header(default=None)) -> dict:
    db.init_extra()
    user = _current_user(authorization, x_api_key)
    out = []
    for url in payload.urls:
        for _ in range(5):
            try:
                link = db.create_link(generate_code(), str(url), None, user["id"] if user else None)
                break
            except sqlite3.IntegrityError:
                continue
        out.append({"code": link["code"], "short_url": str(request.base_url) + link["code"], "long_url": str(url)})
    return {"links": out}

@app.post("/api/api-keys", status_code=201)
def create_key(authorization: str | None = Header(default=None)) -> dict:
    db.init_extra()
    user = _current_user(authorization)
    if user is None:
        raise HTTPException(401, "Login required.")
    return {"api_key": db.create_api_key(user["id"]), "note": "Save it now - only its hash is stored."}

@app.get("/api/live")
def live_feed() -> dict:
    db.init_extra()
    return {"clicks": db.live_clicks(20)}

@app.get("/bio/{user_id}", include_in_schema=False)
def bio_page(user_id: int) -> Response:
    db.init_extra()
    links = db.bio_links(user_id)
    items = "".join(
        f'<a href="/{l["code"]}" style="display:block;margin:12px 0;padding:16px;border-radius:14px;background:rgba(255,255,255,.07);color:#fff;text-decoration:none;font-weight:600">{l["title"] or l["code"]}</a>'
        for l in links) or "<p>No links yet.</p>"
    html = f"""<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>ZynloLink Bio</title><meta property="og:title" content="ZynloLink Bio">
<meta property="og:description" content="All my links in one place."></head>
<body style="margin:0;min-height:100vh;background:#050505;color:#f8fafc;font-family:Inter,sans-serif">
<div style="max-width:480px;margin:0 auto;padding:48px 20px"><h1 style="text-align:center">My Links</h1>{items}
<p style="text-align:center;color:#94a3b8">Powered by ZynloLink</p></div></body></html>"""
    return Response(html, media_type="text/html")

@app.get("/preview/{code}", include_in_schema=False)
def social_preview(code: str, request: Request) -> Response:
    db.init_extra()
    link = db.get_link(code)
    if link is None:
        raise HTTPException(404, "Short link not found.")
    title = link.get("title") or "ZynloLink short link"
    html = f"""<!doctype html><html><head><meta charset="utf-8"><title>{title}</title>
<meta property="og:title" content="{title}"><meta property="og:description" content="Short links. Powerful insights.">
<meta property="og:url" content="{request.base_url}{code}"><meta name="twitter:card" content="summary"></head>
<body style="font-family:sans-serif;background:#050505;color:#fff;text-align:center;padding:60px">
<h1>{title}</h1><p><a style="color:#a3e635" href="/{code}">Open link</a></p></body></html>"""
    return Response(html, media_type="text/html")

def _destination(link: dict, user_agent: str | None) -> str:
    device, _, _ = db.parse_agent(user_agent)
    if device == "Android" and link.get("android_url"):
        return link["android_url"]
    if device == "iOS" and link.get("ios_url"):
        return link["ios_url"]
    if link.get("ab_url") and link.get("ab_weight"):
        bucket = int(hashlib.sha256((link["code"] + (user_agent or "")).encode()).hexdigest(), 16) % 100
        if bucket < link["ab_weight"]:
            return link["ab_url"]
    return link["long_url"]

@app.get("/{code}", include_in_schema=False)
def redirect(code: str, request: Request):
    db.init_extra()
    link = _cached_link(code)
    if link is None:
        raise HTTPException(404, "Short link not found.")
    if db.is_expired(link):
        raise HTTPException(410, "This short link has expired.")
    if link.get("max_clicks") and db.click_count(code) >= link["max_clicks"]:
        raise HTTPException(410, "This short link has reached its click limit.")
    if link.get("password_hash"):
        html = f"""<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>ZynloLink — Password required</title>
<link href="https://fonts.googleapis.com/css2?family=Sora:wght@700;800&family=Inter:wght@400;600&display=swap" rel="stylesheet"></head>
<body style="margin:0;min-height:100vh;display:grid;place-items:center;background:#050505;color:#f8fafc;font-family:Inter,sans-serif">
<form method="post" action="/{code}/unlock" style="width:min(92vw,380px);background:rgba(255,255,255,.06);border:1px solid rgba(255,255,255,.14);border-radius:18px;padding:28px">
<h1 style="font-family:Sora,sans-serif;margin:0 0 8px">Password required</h1>
<p style="color:#94a3b8">This ZynloLink link is protected.</p>
<input type="password" name="password" required autofocus placeholder="Enter password"
 style="width:100%;box-sizing:border-box;padding:14px;border-radius:12px;border:1px solid rgba(255,255,255,.18);background:#020617;color:#fff">
<button style="width:100%;margin-top:14px;padding:15px;border:0;border-radius:12px;font-family:Sora,sans-serif;font-weight:700;background:linear-gradient(90deg,#a3e635,#facc15,#38bdf8);cursor:pointer">Unlock link</button>
</form></body></html>"""
        return Response(html, media_type="text/html")
    db.record_click2(code, request.headers.get("referer"), request.headers.get("user-agent"))
    return RedirectResponse(_destination(link, request.headers.get("user-agent")), status_code=302)


@app.post("/{code}/unlock", include_in_schema=False)
def unlock(code: str, request: Request, password: str = Form(...)) -> RedirectResponse:
    db.init_extra()
    link = db.get_link(code)
    if link is None:
        raise HTTPException(404, "Short link not found.")
    if db.is_expired(link):
        raise HTTPException(410, "This short link has expired.")
    if link.get("max_clicks") and db.click_count(code) >= link["max_clicks"]:
        raise HTTPException(410, "This short link has reached its click limit.")
    if not db.verify_password(password, link.get("password_hash")):
        raise HTTPException(401, "Incorrect password.")
    db.record_click2(code, request.headers.get("referer"), request.headers.get("user-agent"))
    return RedirectResponse(_destination(link, request.headers.get("user-agent")), status_code=302)

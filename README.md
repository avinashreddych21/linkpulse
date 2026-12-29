# ZynloLink — Short links. Powerful insights.

![CI](https://github.com/avinashreddych21/zynlolink/actions/workflows/ci.yml/badge.svg)

**Live demo:** https://zynlo-link.vercel.app/

A real-world URL shortener with click analytics, built with **Python + FastAPI + SQLite/Turso**.
Create short links with custom aliases, QR codes, password protection, smart device
routing and live click tracking — in one neat product.

## Features

- **Short links** — custom alias, expiry, banned-alias protection, rate limiting
- **QR codes** — instant SVG QR for every link, downloadable
- **Accounts** — register/login (PBKDF2-hashed passwords), My Links dashboard
- **Password links** — unlock page per link, plus a max-clicks limit
- **Analytics** — clicks by device, browser and referrer, with bot filtering
- **Smart routing** — different destinations for Android, iOS and desktop
- **A/B links** — split traffic between two destinations by weight
- **Bulk shorten** — up to 50 URLs in one request
- **Developer API** — API keys (shown once, stored hashed) for programmatic use
- **Live click feed**, **link-in-bio page**, **social preview pages**, UTM builder, CSV export
- **Redirect cache** — 60-second in-memory cache for fast redirects

## Tech stack

| Layer | Choice |
|---|---|
| Backend | Python, FastAPI, Pydantic |
| Database | SQLite locally; Turso (libSQL) in production via env vars |
| Frontend | HTML/CSS/JS, Sora + Instrument Serif + Inter |
| Tests | pytest (18 tests) |
| CI/CD | GitHub Actions, Vercel |
| Container | Docker |

## Architecture

```
User -> FastAPI app -> SQLite (links, clicks, users, sessions, api_keys)
             |
             +-> QR generation (segno)
             +-> Analytics (device / browser / referrer parsing)
             +-> Smart routing + A/B bucketing
```

## Run locally

```bash
pip install -r requirements.txt
uvicorn app.main:app --reload
# open http://127.0.0.1:8000  (API docs at /docs)
```

## Production database (permanent storage)

Serverless filesystems are temporary, so production uses free Turso
(libSQL, SQLite-compatible). Set these environment variables on the host
(never commit them):

```bash
TURSO_DATABASE_URL=libsql://<your-db>.turso.io
TURSO_AUTH_TOKEN=<token>
```

Without them the app falls back to a local SQLite file (dev/tests).

## Tests

```bash
python -m pytest -q   # 18 passed
```

## Key API endpoints

| Method | Path | Purpose |
|---|---|---|
| POST | `/shorten` | Create a short link |
| GET | `/{code}` | Redirect + record click |
| POST | `/api/auth/register` · `/api/auth/login` | Accounts |
| GET | `/api/my-links` | Your links (login or API key) |
| GET | `/api/links/{code}/analytics` | Device/browser/referrer stats |
| GET | `/api/links/{code}/qr` | QR code SVG |
| POST | `/api/bulk` | Bulk shorten |
| POST | `/api/api-keys` | Create a developer API key |
| GET | `/api/live` | Live click feed |
| GET | `/bio/{user_id}` | Link-in-bio page |

## Privacy

No raw IP addresses are stored. Referrer and user-agent headers are truncated,
passwords and API keys are stored only as hashes.

Built by **Avinash Reddy** · [GitHub](https://github.com/avinashreddych21)

# LinkPulse — URL Shortener with Click Analytics

Turn a long URL into a short link, redirect visitors, and see how many clicks it got.

## Features
- Shorten any URL, with an optional custom alias and expiry (1–3650 days)
- Random 6-character Base62 codes (~56 billion combinations) with collision retry
- Redirect with click tracking: time, referrer, user-agent (no raw IP stored)
- Stats API: total clicks and recent clicks per link
- Correct error handling: invalid URL `422`, duplicate alias `409`, unknown code `404`, expired link `410`
- Simple web UI, Docker support, GitHub Actions CI, pytest test suite

## Tech stack
Python · FastAPI · Pydantic · SQLite · pytest · Docker

## Run locally
```bash
python -m venv .venv
# Windows: .venv\Scripts\activate   |   macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --reload
```
Open http://127.0.0.1:8000 for the UI, or http://127.0.0.1:8000/docs for the API docs.

## API
| Method | Route | What it does |
|---|---|---|
| POST | `/shorten` | Create a short link. Body: `{"url": "...", "custom_alias": "optional", "expires_in_days": 30}` |
| GET | `/{code}` | Redirect to the long URL and record a click |
| GET | `/api/links/{code}` | Link details and expiry status |
| GET | `/api/links/{code}/stats` | Total and recent clicks |
| GET | `/health` | Health check |

## Tests
```bash
python -m pytest -q
```

## How it works
`POST /shorten` validates the URL, generates (or checks) a short code, and stores
`code -> long_url` in SQLite. `GET /{code}` looks the code up, records a click row,
and returns a `302` redirect. Stats are a `COUNT` over the clicks table.

## Roadmap
- [ ] Rate limiting on link creation
- [ ] QR code for each short link
- [ ] Click analytics chart in the UI
- [ ] PostgreSQL + Redis cache for hot links
- [ ] User accounts so people can manage their links


## Shipped
- Accounts (register/login), My Links dashboard
- Password-protected links with unlock page
- Max-clicks limit per link
- QR codes, click analytics dashboard, rate limiting, banned-alias protection

- Analytics by device/browser/referrer with bot filtering, UTM builder, CSV export
- Smart routing (Android/iOS/desktop), A/B split links, bulk shorten
- Developer API keys, live click feed, link-in-bio page, social preview pages
- In-memory redirect cache (60s TTL); PostgreSQL/Redis-ready data layer

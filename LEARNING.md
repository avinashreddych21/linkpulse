# ZynloLink — learn it before you claim it

Built with Muse on 27 Dec 2026. Read this and run the exercises so every
line can be explained in an interview.

## File map
- `app/codes.py` — Base62 short-code generation (`secrets`, not `random`) and alias validation.
- `app/db.py` — SQLite tables `links` and `clicks`, plus all database queries.
- `app/main.py` — FastAPI routes: `/shorten`, `/{code}` redirect, stats, health.
- `app/static/index.html` — the small web UI that calls `POST /shorten`.
- `tests/` — code-generator tests and full API tests (shorten → redirect → stats).

## Interview answers to practise
1. **How is the short code generated?** Random 6 characters from a 62-character
   alphabet = 62^6 ≈ 56 billion codes. If a generated code already exists, the
   insert fails on the primary key and we retry up to 5 times.
2. **Why 302 and not 301?** 301 is permanent and browsers cache it, so later
   clicks would skip our server and not be counted. 302 keeps every click visible.
3. **What happens with a duplicate alias?** The `code` primary key rejects the
   insert; we catch that and return `409 Conflict`.
4. **How are clicks counted?** Every redirect inserts one row into `clicks`;
   stats run `SELECT COUNT(*)` for that code.
5. **How would this scale?** PostgreSQL instead of SQLite, Redis cache for hot
   codes, rate limiting on creation, and click writes moved to a queue.

## Exercises (one per day = one real commit)
1. Change the default code length to 7 and update the test.
2. Reject aliases containing banned words; add a test.
3. Add `GET /api/links` listing the 20 most recent links.
4. Add a QR-code endpoint for a short link.
5. Add simple rate limiting: max 20 links per hour per client.

## Day 2 (29 Dec): accounts, My Links, password links, max clicks
- `users` + `sessions` tables; passwords PBKDF2-hashed, session tokens stored only as SHA-256 hashes.
- Bearer token in `Authorization` header; `/api/my-links` returns only the owner's links.
- Password links show an unlock page; wrong password = 401, click limit reached = 410.
- Exercise: explain why raw passwords/tokens are never stored, and trace one unlock request.

## Full product (29 Dec): analytics, routing, API
- Device/browser/referrer parsed from headers; bots flagged, human clicks reported separately.
- Smart routing picks Android/iOS URL by user-agent; A/B uses a stable hash bucket.
- API keys shown once, stored hashed; bio page lists only in_bio links; 60s redirect cache.
- Exercise: trace one Android click end to end and explain the A/B bucket.

## Persistent database (29 Dec): why links disappeared, and the fix
- Vercel serverless storage is temporary: a local SQLite file there is wiped
  between instances/restarts, so created links and accounts vanished.
- Fix: `app/db.py` now speaks to Turso (libSQL = hosted SQLite) over its
  HTTP pipeline API with only `urllib` when `TURSO_DATABASE_URL` and
  `TURSO_AUTH_TOKEN` are set; otherwise the local SQLite file is used, so
  tests and local runs are unchanged. Same SQL, same function signatures.
- Turso values are typed JSON (`integer` values travel as strings);
  `UNIQUE constraint` errors are re-raised as `sqlite3.IntegrityError` so
  the API still returns 409 for a duplicate alias.
- Exercise: explain why a file database fails on serverless, and what
  breaks if the auth token is committed to GitHub instead of an env var.

## Security hardening (31 Dec): escaping user-supplied values in the homepage
- Recent links, My Links and the live click feed build HTML with template
  strings. A stored `long_url`, alias or referrer domain containing `<`/`>`
  would have been inserted as markup (stored XSS).
- Fix: one `escapeHtml` helper in `app/static/index.html` escapes
  `& < > " '` and is applied to every user-supplied value before it reaches
  `innerHTML`; link hrefs use `encodeURIComponent(code)`.
- Rule to remember: `textContent` is safe by default; `innerHTML` is only
  safe when every interpolated value is escaped or a number you computed.
- Exercise: create a link whose URL contains `&` and quotes, open the
  homepage, and check the Recent links table shows it as plain text.

## Alias protection tests (2 Jan): case must not bypass the blocklist
- `is_valid_code` lowercases the alias before checking RESERVED_CODES and
  BANNED_ALIASES, so `PayPal`, `ADMIN` and `FREE-MONEY` are rejected just
  like their lowercase forms. Without that, changing letter case would
  bypass impersonation and route protection.
- New tests in `tests/test_codes.py` lock this in, plus the length bounds:
  32 characters is the longest alias, 33 is rejected, and `generate_code`
  refuses lengths below 4. Suite: 23 passed.
- Exercise: explain why a blocklist check should normalise case before
  comparing, and name one other place in this app where the same idea
  matters (hint: login email lookup).

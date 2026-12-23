# BioTrace Backend — Member 2 (Naman)

This is **only the backend** of BioTrace, the Amity University Rajasthan campus
tree identification & monitoring project. It is a Python **FastAPI** service
that the React frontend talks to over REST APIs.

It does **not** contain the frontend (Karan), does **not** choose the AI
identification API (Member 3), does **not** do Leaflet/GIS rendering
(Member 4), and does **not** replace Member 5's testing/documentation. It
provides clean contracts for all of them (see "Who uses what" below).

**Python:** 3.12, 3.13 and 3.14 are supported. Version 0.3.0 was tested on
Python 3.14 (SQLite and PostgreSQL 16); for 3.12 and 3.13 the pinned
dependencies were checked to be installable, and `.github/workflows/tests.yml`
runs the suite on all three once pushed to GitHub. One known advisory remains in Pillow 13.0.0
(CVE-2026-137940, an ImageMath/TIFF crash) — this backend never uses
ImageMath and rejects TIFF uploads, so that path is not reachable here; it
is the newest Pillow and older versions have more advisories.

## What it does

- **Auth** — register, login (JWT bearer token), roles: `student`, `reviewer`, `admin`
- **REST APIs** — species (search/filter), zones, verified trees, GIS map data, dashboard stats
- **Image uploads** — fully decoded and re-encoded (JPG/PNG/WEBP only, size
  and pixel caps), EXIF/GPS metadata stripped, unguessable filenames
- **Database** — SQLite by default for zero-setup local dev; PostgreSQL-ready via `DATABASE_URL`
- **AI API connection** — calls Member 3's identification API when configured;
  clearly-labelled **mock mode** until then (never invents a species)
- **Duplicate-tree detection** — shows reviewers verified trees near a new photo
- **Species CSV import** — load the team's dataset in one upload, with a dry run
- **Audit log** — logins, reviews, role changes and deletions, without personal data
- **Observations + verification** — upload → AI result → `pending` →
  reviewer approves / rejects / corrects → approved trees appear on the map data

## Quick start

### 1. Create your `.env` (required — the app refuses to start without it)

The app will **not** start with a missing or placeholder `JWT_SECRET`,
because a known secret lets anyone forge an admin login.

Windows (from this folder):

```bat
copy .env.example .env
py -c "import secrets; print(secrets.token_urlsafe(48))"
```

Mac / Linux:

```bash
cp .env.example .env
python3 -c "import secrets; print(secrets.token_urlsafe(48))"
```

Paste the printed value into `.env` after `JWT_SECRET=`. Never commit `.env`.

### 2. Install and run

Windows (PowerShell / CMD, from this folder):

```bat
py -m venv .venv
.venv\Scripts\activate
py -m pip install -r requirements.txt
py -m uvicorn app.main:app --reload
```

Mac / Linux:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --reload
```

Then open:

- API docs (Swagger, try every endpoint here): http://127.0.0.1:8000/docs
- Health check: http://127.0.0.1:8000/health

No database setup is needed to start: it creates a local SQLite file
(`biotrace.db`) and seeds zones **Z1–Z8** automatically.

> **Upgrading from an earlier version of this backend?** Delete the old dev
> `biotrace.db` first. Tables are created with SQLAlchemy `create_all`, which
> never alters existing tables, so an old database will be missing new
> columns/constraints. See "Migrations" below.
>
> **Contract changes in 0.3.0 (tell the team):** everyone must log in once
> more — tokens issued by earlier versions no longer work. Linking an
> observation to an `existing_tree_id` now returns 409 if that tree was
> removed or is a different species. Uploads/identifications can return 429
> after `AI_RATE_LIMIT` per user per window, and oversized requests return
> 413. `GET /health` returns 503 when the database is unavailable. New
> endpoints: `GET /verification/{id}/nearby-trees`, `POST /species/import`,
> `POST /auth/change-password`.

### Create the first admin

```bat
py scripts\create_admin.py --name "Your Name" --email you@example.com --role admin
```

It asks for a password (minimum 8 characters, not echoed). Use
`--role reviewer` for a reviewer. After that, an admin can change anyone's
role via `PATCH /api/v1/admin/users/{id}/role`. New self-registered accounts
are always `student` — nobody can register themselves as admin. An admin
cannot demote or deactivate themselves, and the last active admin cannot be
demoted/deactivated, so the project can never lock itself out of admin.

### Run the tests

```bat
py -m pytest -q
```

To run the same tests on PostgreSQL, create an **empty** database whose name ends
in `_test` (it is wiped before every test) and set `TEST_DATABASE_URL`:

```bat
docker compose up -d
docker compose exec db createdb -U biotrace biotrace_test
set TEST_DATABASE_URL=postgresql+psycopg://biotrace:biotrace@localhost:5432/biotrace_test
py -m pytest -q
```

(In PowerShell: `$env:TEST_DATABASE_URL = "postgresql+psycopg://..."`.)

### Load the species dataset

Fill in `data/species_template.csv` (only `common_name` is required), save it as
**CSV UTF-8**, then as admin call `POST /api/v1/species/import?dry_run=true` in
`/docs`. Fix any reported lines and repeat without `dry_run`. One bad line saves
nothing; species that already exist are skipped, never overwritten.

### Demo the AI path without a real AI API

```bat
py scripts\fake_ai_server.py
```

Set `AI_API_URL=http://127.0.0.1:9000/identify` in `.env` and restart the backend.
Every photo gets the same fixed answer, named "Neem (FAKE AI)" so nobody mistakes it
for identification. `--fail` and `--delay 5` show how the backend copes with a broken
or slow API. Say clearly in the demo that this is a stand-in.

## Environment variables

| Variable | Default | Meaning |
|---|---|---|
| `DATABASE_URL` | `sqlite:///./biotrace.db` | PostgreSQL: `postgresql+psycopg://biotrace:biotrace@localhost:5432/biotrace` |
| `JWT_SECRET` | *(none — required)* | 32+ random characters; app refuses to start otherwise |
| `JWT_EXPIRE_MINUTES` | `720` | Login token lifetime (12 hours) |
| `LOGIN_RATE_LIMIT` | `10` | Failed logins per IP+email per window before HTTP 429 |
| `LOGIN_RATE_WINDOW_SECONDS` | `300` | Rate-limit window |
| `AI_RATE_LIMIT` | `60` | Uploads + identifications per user per window before HTTP 429 |
| `AI_RATE_WINDOW_SECONDS` | `3600` | Window for the limit above |
| `CORS_ORIGINS` | `http://localhost:5173` | Comma-separated frontend origins (Karan's React dev server) |
| `UPLOAD_DIR` | `uploads` | Where observation photos are stored (served at `/uploads/...`) |
| `MAX_UPLOAD_MB` | `5` | Max image size |
| `AI_API_URL` | *(empty = mock mode)* | Member 3's identification endpoint |
| `AI_API_KEY` | *(empty)* | Sent as `Authorization: Bearer <key>`; never returned to clients |
| `AI_API_TIMEOUT` | `20` | Seconds before giving up on the AI API |
| `SEED_DEMO_DATA` | `false` | `true` adds 2 clearly-marked DEMO species (no campus counts) |

### PostgreSQL (with Member 4)

```bash
docker compose up -d
# then set DATABASE_URL=postgresql+psycopg://biotrace:biotrace@localhost:5432/biotrace
```

Tables and Z1–Z8 zones are created automatically on first start. The models
are plain SQLAlchemy, so Member 4 can evolve the Postgres schema from
`app/models.py`. The full test suite passes on PostgreSQL 16 as well as SQLite;
see "Run the tests" to repeat that yourself.

### Migrations

There is no Alembic setup yet — this is Member 4's to agree and own for
PostgreSQL. `create_all` creates missing tables but **never alters existing
ones**, so after any model change an existing database must either be
recreated (fine for local SQLite dev: delete `biotrace.db`) or migrated
properly once Member 4 sets up Alembic. Do not deploy model changes against
a live Postgres database without a migration.

## Endpoints (all under `/api/v1` except `/health` and `/uploads`)

Public = no login. Student = any logged-in user.
List endpoints accept `?limit=` (default 50, max 200) and `?offset=`, and
return the full count in the **`X-Total-Count`** response header; the body
stays a plain JSON list.

| Method & path | Who | What |
|---|---|---|
| `GET /health` | public | Service, database (`ok`/`unavailable`, then HTTP 503) + AI mode (`live`/`mock`) |
| `POST /auth/register` | public | `{name, email, password}` (password ≥ 8 chars) → user (role `student`) |
| `POST /auth/login` | public | `{email, password}` → `{access_token, token_type}`; rate-limited (429) |
| `GET /auth/me` | student | Current user |
| `POST /auth/change-password` | student | `{current_password, new_password}` → new token; all older tokens stop working. Wrong current password → 400 |
| `GET /species?q=&family=&is_native=&is_medicinal=&zone_code=&sort=name\|count` | public | Explore Trees search/filter (paginated) |
| `GET /species/{id}` | public | Species detail (+ verified tree count, zones present) |
| `POST/PATCH/DELETE /species[/{id}]` | admin | Species CRUD; PATCH is a true partial update; duplicate scientific name → 409; delete with recorded trees → 409 |
| `POST /species/import?dry_run=` (multipart `file`) | admin | Load species from CSV → `{dry_run, saved, new_species, skipped, errors}` |
| `GET /zones`, `GET /zones/{id}` | public | Zones with tree/species counts |
| `POST/PATCH /zones[/{id}]` | admin | Zone create/rename (zones are data, not code); duplicate code → 409 |
| `GET /trees?zone_code=&species_id=&status=verified` | public | Verified tree records (paginated) |
| `GET /trees/map` | public | **GeoJSON FeatureCollection** of verified trees with coordinates, incl. `image_url` + `verified_at` for popups |
| `PATCH/DELETE /trees/{id}` | admin | Correct or remove a wrongly verified tree |
| `GET /stats` | public | Dashboard totals + observations by status + AI mode |
| `POST /identify` (multipart `file`, `organ`) | student | AI identification preview, saves nothing |
| `POST /observations` (multipart, see below) | student | Submit observation → `pending` |
| `GET /observations/mine` | student | My observation history (paginated) |
| `GET /observations/{id}` | owner/reviewer/admin | One observation |
| `DELETE /observations/{id}` | owner | Withdraw own still-pending observation (deletes photo too) |
| `POST /observations/{id}/retry-ai` | owner/reviewer/admin | Retry AI identification after `ai_mode` error/mock (stays pending) |
| `GET /verification/queue` | reviewer/admin | Pending observations, oldest first (paginated) |
| `GET /verification/reviewed?status=approved\|rejected\|corrected` | reviewer/admin | Already-reviewed observations (paginated) |
| `GET /verification/{id}/history` | owner/reviewer/admin | Verification audit trail for one observation |
| `GET /verification/{id}/nearby-trees?radius_m=25` | reviewer/admin | Verified trees near this observation, nearest first, with `distance_m` and `same_species` |
| `POST /verification/{id}/approve` | reviewer/admin | Approve AI result → creates verified tree (409 if AI gave no species; use `/correct`). Body may include `existing_tree_id` to link to an already-recorded tree instead of creating a new one |
| `POST /verification/{id}/reject` | reviewer/admin | Reject (no tree created) |
| `POST /verification/{id}/correct` | reviewer/admin | `{corrected_species_name, corrected_scientific_name?, note?, existing_tree_id?}` → approved as `corrected` |
| `GET /admin/users` | admin | List users (paginated) |
| `PATCH /admin/users/{id}/role` | admin | `{role: student\|reviewer\|admin}` (self/last-admin demotion blocked) |
| `PATCH /admin/users/{id}/active` | admin | `{is_active: bool}`; deactivation blocks existing tokens immediately |
| `GET /uploads/{filename}` | public | Uploaded observation photo (unguessable filename; see limitations) |

Send the login token as `Authorization: Bearer <access_token>`.

**Observation upload** (`POST /observations`, `multipart/form-data`):
`file` (image, required), `organ` (`leaf|flower|fruit|bark|whole`, default
`leaf`), `zone_id` (optional), `latitude`/`longitude` (optional, but must be
sent **together** and in range, else 422), `notes` (optional). Response
includes the AI result fields, `ai_mode` (`live|mock|error`),
`status: "pending"`, and — after review — `verified_species_name`,
`verified_scientific_name`, `tree_id` and `warnings` (e.g. approved without
coordinates, so the tree cannot appear on the map).

**Image URLs are relative to the API host** (`/uploads/<file>`). Karan:
prepend the backend origin, e.g. `http://127.0.0.1:8000` + `image_url`.

**Timestamps** are UTC with an explicit offset (`...+00:00`), so
`new Date(...)` in the browser converts to IST correctly.

**Error shape** (for Karan): most errors are `{"detail": "message"}`.
Validation errors (HTTP 422) are `{"detail": [ {loc, msg, type}, ... ]}` —
FastAPI's default. Handle both shapes in the frontend. Unexpected errors (500) add
`request_id`; search the server log for it. HTTP 429 carries a `Retry-After` header
in seconds. On any 401, send the user to the login page.

**Identify vs submit flow** (for Karan): previewing with `/identify` and
then submitting with `/observations` calls the AI **twice** (double quota,
possibly two different answers). Prefer submitting the observation directly
and showing the AI result from its response. Use `/identify` only for a true
preview where nothing is saved.

**Map data**: `GET /trees/map` returns standard GeoJSON
(`coordinates: [longitude, latitude]`), ready for Leaflet's `L.geoJSON()`.
Verified trees without coordinates still appear in `GET /trees`.

## Who uses what

- **Karan (frontend)** — code against `/docs` (OpenAPI). Login/register →
  store the JWT → send it as a Bearer header. Upload UI posts multipart to
  `/observations` (submit) and/or `/identify` (preview only). Map page
  consumes `/trees/map` GeoJSON. Dashboard uses `/stats`. CORS already allows
  `http://localhost:5173`; add the deployed frontend origin to `CORS_ORIGINS`.
  On the review page, call `/verification/{id}/nearby-trees` first; if the reviewer
  says it is the same tree, send its `id` as `existing_tree_id`.
  Mind the notes above: relative `image_url`, two error shapes, pagination
  header, UTC timestamps.
- **Member 3 (AI API)** — pick the identification API, then either point
  `AI_API_URL` at it directly (if it matches the contract below) or put a
  thin adapter in front of it. Put the key in `AI_API_KEY` — it stays
  server-side and is never returned to clients, including in error responses.
  Contract: `POST` multipart with `image` (file) + `organ`; return a JSON
  **object** `{"species_name": "...", "scientific_name": "...", "confidence": 0.87}`
  (confidence 0–1 or 0–100; `common_name`/`score` aliases accepted; extra
  fields are stored sanitised in the observation's raw AI JSON).
  **Pl@ntNet warning:** Pl@ntNet's request/response formats do **not** match
  this contract (and it takes its key in the URL), so it needs an adapter —
  do not just point `AI_API_URL` at Pl@ntNet.
  Check your endpoint with
  `py scripts/check_ai_contract.py --image leaf.jpg --url <your endpoint>`.
  Until this is set, the backend runs in mock mode. If the API times out,
  errors, or returns nonsense, the observation is still saved as `pending`
  with `ai_mode: "error"` and can be retried via
  `POST /observations/{id}/retry-ai` — the upload never crashes, and a slow
  AI call never freezes the rest of the API. Image-quality checks and
  uncertain-result handling are Member 3's to define; low-confidence results
  simply wait for a reviewer.
- **Member 4 (database/GIS)** — PostgreSQL via `DATABASE_URL` +
  `docker-compose.yml`. Schema lives in `app/models.py` (`users`, `zones`,
  `species`, `trees`, `observations`, `verification_records`) with unique and
  CHECK constraints (roles, statuses, coordinate pairs/ranges, one tree per
  source observation, unique scientific names). Zones are seeded Z1–Z8 and
  are admin-editable rows. Verified trees with coordinates are served as
  GeoJSON for Leaflet; tree locations come from observation
  latitude/longitude at approval time. Version 0.3.0 changes no tables. Migrations (Alembic) are yours to set
  up — see "Migrations" above.
- **Member 5 (verification/testing/security)** — reviewer accounts approve /
  reject / correct via `/verification/...`; reviewers cannot review their
  own submissions, and two reviewers cannot both review the same observation
  (the second gets 409). Every action writes a `verification_records` row
  (reviewer, action, corrected names, approved species, note, time), readable
  via `GET /verification/{id}/history`. Use `/docs` or import the OpenAPI
  JSON (`/openapi.json`) into Postman. Role rules to test: students cannot
  verify or write species/zones; reviewers cannot change roles; observation
  detail/history is owner/reviewer/admin only; deactivated users are blocked
  even with a previously issued token.

## Roles

| Role | Can |
|---|---|
| `student` | Register/login, change own password, identify, submit/withdraw/retry own observations, see own observations, all public reads |
| `reviewer` | Student + verification queue/reviewed list, approve/reject/correct (not own submissions) |
| `admin` | Reviewer + species/zone/tree CRUD, user role/active management |

## Security notes

- No default JWT secret: the app refuses to start without a real 32+ char
  `JWT_SECRET`. JWT algorithm is pinned (HS256); roles/active status are read
  from the database on every request, so demotion/deactivation applies
  immediately even to already-issued tokens.
- Passwords: PBKDF2-HMAC-SHA256, 600,000 iterations, per-user salt (stdlib,
  no extra dependency — the viva answer for "why not Argon2"). Minimum
  password length 8. Login is rate-limited per IP+email and unknown emails
  cost the same hashing time as known ones (no email enumeration by timing).
- Uploads are fully decoded and re-encoded with Pillow: fake images are
  rejected, EXIF/GPS metadata is stripped, pixel/dimension caps stop
  decompression bombs, filenames are unguessable UUIDs.
- Changing a password revokes every older token: each token carries a keyed
  fingerprint of the password hash, compared on every request.
- Uploads/identifications are limited per user, and oversized requests are refused
  from their `Content-Length` before being read.
- Security events are logged as JSON lines under `app.audit` with user ids only —
  never emails, passwords or tokens.
- The AI API key is never stored in, returned in, or logged with any
  response — error payloads contain only the error type and HTTP status.

## Known limitations (say these honestly in the viva)

1. **No logout endpoint.** Logging out means the frontend forgets the token. A
   stolen token works until it expires (default 12 hours), unless the user changes
   their password or an admin deactivates them; both take effect immediately.
2. **Photo URLs are public to anyone with the link** (`/uploads/<uuid>`).
   UUIDs are unguessable, but the photos are not behind auth. Acceptable for
   campus tree photos; would need authenticated serving or signed URLs for
   private imagery.
3. **Duplicate trees are suggested, not merged.** `/nearby-trees` finds likely
   duplicates, but phone GPS is often 5–20 m off, so the reviewer decides. It cannot
   help when a photo has no coordinates.
4. **Rate limiting is in-memory**, per backend instance. Fine for one
   instance; a multi-instance deployment needs a shared store (e.g. Redis).
5. **Uploads live on local disk** (`UPLOAD_DIR`). On hosts with ephemeral
   disks, Member 4 should move uploads to object storage before real use.
6. **Mock AI mode is not identification.** It never invents a species;
   approving a mock observation requires the reviewer to use `/correct`.
   For demos, show the mock→correct→map flow and, if Member 3's API is not
   ready, a tiny fake AI server returning a contract-shaped result.
7. **No Alembic migrations yet** — see above.
8. **No self-service "forgot password"**, because that needs an email service. Reset
   it with `scripts/create_admin.py`, passing the person's **current** `--role`
   (the default is `admin`).

## Project structure

```
app/
  main.py            FastAPI app factory, CORS, routers, /health, /uploads
  config.py          env settings (refuses weak JWT_SECRET)
  database.py        SQLAlchemy engine/session (SQLite FK pragma / PostgreSQL)
  models.py          User, Zone, Species, Tree, Observation, VerificationRecord
  schemas.py         Pydantic request/response contract (UTC timestamps)
  security.py        PBKDF2 password hashing + JWT
  deps.py            current-user + role guards
  observability.py   request log, audit log, JSON 500s, request size limit
  seed.py            table creation, Z1–Z8 seed, optional demo species
  serializers.py     ORM -> response helpers (aggregate counts, no N+1)
  routers/auth.py    register/login/me/change-password, admin users
  routers/catalog.py species (+ CSV import), zones, trees/map, stats
  routers/observations.py  identify, observations, verification
  services/ai_client.py    Member 3 AI API client + mock/error modes
  services/uploads.py      Pillow decode/re-encode, EXIF strip, safe storage
  services/rate_limit.py   in-memory rate limiter (login, uploads)
  services/geo.py          distance maths for duplicate-tree detection
  services/species_import.py  CSV parsing and validation
data/species_template.csv  header for the species import (no data)
scripts/create_admin.py    first admin/reviewer account
scripts/fake_ai_server.py  labelled FAKE AI API for demos
scripts/check_ai_contract.py  Member 3: check an AI endpoint
.github/workflows/tests.yml   tests on Python 3.12–3.14 and PostgreSQL
tests/                     pytest suite (TestClient, temp SQLite or PostgreSQL)
docker-compose.yml         local PostgreSQL
```

## Open decisions for the team (flagged, not silently decided)

1. **Zones**: the work-division doc says **Z1–Z8** (seeded here); team chats
   also mention nine named zones + Main Gate. Zones are editable rows — an
   admin can rename/add once the team settles it. Zone names are currently
   generic ("Zone 1"…"Zone 8").
2. **AI API selection** is Member 3's (Pl@ntNet was discussed, not decided,
   and needs an adapter — see above). Mock mode covers demos until
   `AI_API_URL` is set.
3. **PostgreSQL hosting/credentials + migrations** are Member 4's; SQLite is
   only the zero-setup local default.
4. **Hosting** for this backend is undecided. Any host that runs
   `uvicorn app.main:app` works; set `JWT_SECRET`, `DATABASE_URL`,
   `CORS_ORIGINS` there.
5. **Species dataset** is not seeded (no invented campus counts). Load the
   team's real dataset via admin species CRUD / a seed script once final.
   `SEED_DEMO_DATA=true` adds two clearly-marked demo species for UI work.
6. **Registration policy** (open vs college-email-only) was not defined;
   registration is open and new users are `student`s.

# NetLab Two-Project Vercel Deployment & Postgres Architecture

NetLab deploys as **two separate Vercel projects** backed by **Postgres from the Vercel Marketplace (Neon)**:

1. **Frontend project** (`Root Directory: frontend`): static Vite + React + TypeScript SPA.
2. **Backend project** (`Root Directory: backend`): stateless FastAPI serverless function (`app/main.py` exposing `app` on Vercel's Python `3.12` runtime).
3. **Database**: Marketplace Postgres (Neon) storing `sessions` (with `JSONB sim_state_json`, `TIMESTAMPTZ` UTC timestamps, `version`, `flag_released_at`, `owner_token_hash`), `rate_limits`, and `schema_migrations`.

Because the simulation engine (`backend/app/simulation/`) is pure and deterministic `(LabSimState, TerminalContext, command) -> (LabSimState, TerminalContext, output)`, there are **zero WebSockets, zero SSE streams, zero background threads, zero in-memory session caches, and zero runtime local-filesystem writes**.

---

## 1. Vercel Project Settings

### Frontend Project (`Root Directory: frontend`)

| Setting | Value |
| --- | --- |
| Framework Preset | `Vite` |
| Root Directory | `frontend` |
| Install Command | `npm ci` |
| Build Command | `npm run build` |
| Output Directory | `dist` |
| SPA Rewrites | [`frontend/vercel.json`](../frontend/vercel.json) (`/((?!assets/).*) -> /index.html`) |

Required environment variables (Frontend):

| Variable | Example Value | Scope |
| --- | --- | --- |
| `VITE_API_BASE_URL` | `https://netlab-backend.vercel.app` | Production (`https://...`) & Preview (`https://<preview-backend>.vercel.app`) |

Missing `VITE_API_BASE_URL` in production builds raises `MissingApiConfigError` rather than falling back to `localhost`. No secrets belong in frontend variables.

---

### Backend Project (`Root Directory: backend`)

| Setting | Value |
| --- | --- |
| Framework Preset | `Other` / `FastAPI` (auto-detected `app/main.py` exporting `app`) |
| Root Directory | `backend` |
| Python Version | `3.12` (pinned via [`backend/.python-version`](../backend/.python-version)) |
| Dependencies | [`backend/requirements.txt`](../backend/requirements.txt) (pinned, ~6 runtime packages; well within Vercel's **500 MB** uncompressed Python bundle limit; dev deps live separately in `requirements-dev.txt`) |
| Function & Cron Config | [`backend/vercel.json`](../backend/vercel.json): `regions: ["iad1"]`, `maxDuration: 30`, cron `GET /internal/cleanup` daily (`0 0 * * *` for Vercel Hobby compatibility) |

**Why small `QueuePool` (`pool_size=2`) with `psycopg[binary]` & `prepare_threshold=None`?**
In [`backend/app/db/database.py`](../backend/app/db/database.py), PostgreSQL connections use a small per-worker SQLAlchemy pool (`pool_size=2`, `max_overflow=3`, `pool_pre_ping=True`, `pool_recycle=180`, `prepare_threshold=None`, `connect_timeout=10`) against Supabase Supavisor's transaction-mode pooler (`:6543`). Warm Vercel Fluid Compute instances reuse TLS+SCRAM connections across intra-request and sequential queries without exhausting server-side pool slots.

**Marketplace Postgres Variable Mapping (`backend/app/config.py`)**:
- `NETLAB_DATABASE_URL` takes precedence when explicitly set.
- Otherwise, `config.py` automatically maps Vercel Marketplace Postgres's `POSTGRES_URL` (pooled) or `DATABASE_URL`.
- For deploy-time migrations, `scripts/migrate.py` prefers `NETLAB_MIGRATION_DATABASE_URL` or Vercel/Neon's non-pooled `POSTGRES_URL_NON_POOLING`.

Required environment variables (Backend):

| Variable | Example Value | Notes |
| --- | --- | --- |
| `NETLAB_ENVIRONMENT` | `production` | Enables strict startup guardrails |
| `NETLAB_RUNTIME_DRIVER` | `simulator` | Production refuses `dev_stub` |
| `POSTGRES_URL` / `NETLAB_DATABASE_URL` | `postgresql://...@...-pooler.../neondb?sslmode=require` | Injected automatically when linking Marketplace Neon; SQLite is refused in `production` |
| `POSTGRES_URL_NON_POOLING` / `NETLAB_MIGRATION_DATABASE_URL` | `postgresql://.../neondb?sslmode=require` | Used by `python -m scripts.migrate` at deploy time |
| `NETLAB_FLAG_HMAC_SECRET` | `<32+ random characters>` | Refused in production if missing, `< 32` chars, or matching dev default |
| `NETLAB_CORS_ORIGINS` | `["https://netlab-frontend.vercel.app"]` | Explicit origin array; `"*"` is rejected at startup |
| `CRON_SECRET` / `NETLAB_CRON_SECRET` | `<random 32-char secret>` | Sent by Vercel Cron as `Authorization: Bearer <CRON_SECRET>` to `/internal/cleanup` |
| `NETLAB_ACTIVE_DURATION_SECONDS` | `3600` | Immutable 1-hour session lifetime |
| `NETLAB_CLEANUP_RETENTION_SECONDS` | `3600` | Grace window after `expires_at` before cron wipes `sim_state_json` & token hash |
| `NETLAB_MAX_CONCURRENT_SESSIONS` | `50` | Active capacity cap |

---

## 2. Database Migrations (Standalone Deploy Step)

Migrations **never** run inside request handlers or production app startup. They run once at deploy time via [`backend/scripts/migrate.py`](../backend/scripts/migrate.py) using the `schema_migrations` table (`001`–`005`, idempotent):

```bash
cd backend
# Export your Neon direct / non-pooling URL (or rely on `vercel env pull`)
export NETLAB_MIGRATION_DATABASE_URL="postgresql://user:pass@ep-example.us-east-1.aws.neon.tech/neondb?sslmode=require"
python -m scripts.migrate
```

Local development (`ENVIRONMENT=development`) continues using SQLite (`backend/netlab.db`) with auto-migrations on dev startup.

---

## 3. Stateless HTTPS Request Flow & Expiry

1. **Terminal Execution (`POST /api/sessions/{id}/nodes/{node}/command`)**:
   - Browser holds `TerminalContext` (`mode`, `interfaces`, `interface_kind`, `vlan_id`) per device tab in React state and sends it with `{ command, terminal_context }`.
   - Backend validates `X-Session-Token` (constant-time SHA-256 comparison), enforces lazy expiry (`410 Gone` before any engine execution if `now >= expires_at`), executes the pure simulator step, commits via atomic CAS (`UPDATE sessions SET sim_state_json=..., version=version+1 WHERE id=... AND version=<expected>`), retries once on conflict before returning `409`, evaluates all 6 tasks synchronously, releases the HMAC flag once (`WHERE flag_released_at IS NULL`), and returns `output_lines` (preserving `delay_ms` for client-side ping streaming & Ctrl+C abort).
2. **State Polling (`GET /api/sessions/{id}/state`)**:
   - Frontend polls every `5s` while visible (pauses completely when `document.visibilityState === "hidden"`), and syncs immediately after each command.
3. **Lazy Expiry & Cron Cleanup**:
   - Every session request checks `expires_at` against UTC server time first (`410 Gone` if expired). Access control **never** waits for cron.
   - Vercel Cron (`0 0 * * *` on Production for Hobby plan compatibility; Pro plans may configure `0 * * * *`) calls `GET /internal/cleanup` with `Authorization: Bearer <CRON_SECRET>`. Cleanup clears `sim_state_json`, `owner_token_hash`, and marks `status="stopped"` / `cleanup_status="clean"` only for sessions whose `expires_at <= now - NETLAB_CLEANUP_RETENTION_SECONDS`. Because Vercel Cron runs on a daily/hourly schedule depending on plan, expired sessions remain inaccessible immediately at `expires_at` and are scrubbed on the next scheduled cron run.

---

## 4. Exact Two-Project Deployment Steps

1. **Create two Vercel projects** from the repository:
   - Backend project with `Root Directory: backend`.
   - Frontend project with `Root Directory: frontend`.
2. **Add Vercel Marketplace Postgres (Neon)** and connect it to the **backend** project (ensure the Neon database region matches `regions` in `backend/vercel.json`, e.g. `iad1` / `us-east-1`).
3. **Configure environment variables separately for Production and Preview**:
   - Production Backend: `NETLAB_ENVIRONMENT=production`, `NETLAB_RUNTIME_DRIVER=simulator`, strong `NETLAB_FLAG_HMAC_SECRET`, `CRON_SECRET`, `NETLAB_ACTIVE_DURATION_SECONDS=3600`, `NETLAB_MAX_CONCURRENT_SESSIONS=50`, and linked Production Neon `POSTGRES_URL` / `POSTGRES_URL_NON_POOLING`.
   - Preview Backend: use a separate Neon preview branch (`POSTGRES_URL` / `POSTGRES_URL_NON_POOLING` scoped to Preview) and narrow Preview CORS (`NETLAB_CORS_ORIGINS=["https://<preview-frontend>.vercel.app"]`).
4. **Run database migrations against Production (and Preview if used)**:
   ```bash
   cd backend
   NETLAB_MIGRATION_DATABASE_URL="<non-pooling-neon-url>" python -m scripts.migrate
   ```
5. **Deploy the backend project**, copy its assigned `.vercel.app` (or custom) domain, set `VITE_API_BASE_URL=https://<backend-domain>` on the **frontend** project, and **deploy the frontend project**.
6. **Copy the deployed frontend domain**, set `NETLAB_CORS_ORIGINS=["https://<frontend-domain>"]` on the **backend** project, and **redeploy the backend** so browser preflight/credentialed requests are explicitly permitted.

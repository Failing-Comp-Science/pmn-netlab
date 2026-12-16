# NetLab Performance Pass

## 1. Before vs After Summary

Measured against live Vercel Production (`https://pmn-netlab-frontend.vercel.app` and `https://pmn-netlab-backend.vercel.app`, backend region `iad1`, database Supabase `dvrlollpwnuihoqdkeen` in `us-east-1`) using [`scripts/perf-check.sh`](../scripts/perf-check.sh) on 2026-12-16:

### Live Network & Server-Timing Comparison

| Request | Before Total | After Total | After `Server-Timing` | Change |
| --- | --- | --- | --- | --- |
| `GET /` (`index.html`) | 0.357s | 0.723s *(cold TLS from edge)* | - | Revalidating (`max-age=0, must-revalidate`) |
| Entry JS transferred (on `/`) | `181,258 B` (`646,626 B` raw) | `90,071 B` (`290,862 B` raw) across 3 chunks (`index`, `vendor-react`, `vendor`) | - | **-50.3% initial JS transferred (-55.0% raw)** |
| `GET /api/labs/etherchannel-vlan-routing` | 0.521s | 0.484s (`304` cached revalidation) | `total;dur=1.56, db;dur=0.00, engine;dur=0.00` | **0ms DB**, `ETag` + `Cache-Control: public, max-age=300` |
| `POST /api/sessions` | 0.747s | 0.648s (warm keep-alive: `0.427s–0.534s`) | `total;dur=80.64, db;dur=32.68, engine;dur=0.98` | Now returns initial `task_states`, `revision`, `flag`, `server_time` |
| `GET /api/sessions/<id>/state` | 0.643s | 0.552s (warm keep-alive: `0.364s–0.521s`) | `total;dur=31.11, db;dur=11.58, engine;dur=0.73` | Skipped on mount when `create/get` hydrates state; poll relaxed to `20s` |

*(Note: when local ISP routing hit dropped Vercel Anycast IPs such as `64.29.17.195` / `216.198.79.195` or `216.198.79.131` / `64.29.17.67`, TCP/TLS stalled 6s–30s regardless of server optimizations.)*

### Bundle & Asset Breakdown (Before vs After)

**Before (single monolithic bundle + external Google Fonts):**
- `assets/index-DB8Im0Q2.js`: `646,553 B` raw (`178,645 B` gzip)
- `assets/index-Dr5-RpE5.css`: `56,087 B` raw (`10,760 B` gzip)
- `index.html`: `784 B` raw (`455 B` gzip) + Google Fonts stylesheet + font requests
- **Initial lab load JS/CSS:** `702,640 B` raw (`189,405 B` gzip)

**After (code-split, self-hosted Latin `.woff2` only):**
- **Initial lab load (`/`):**
  - `assets/index-DSL339lu.js` (Vercel prod build): `60,563 B` raw (`17,289 B` transferred)
  - `assets/vendor-react-CI6SGl1L.js`: `223,078 B` raw (`69,756 B` transferred / `68,905 B` gzip)
  - `assets/vendor-Cas2Ijrb.js` (tree-shaken `lucide-react`): `7,221 B` raw (`3,026 B` transferred / `3,021 B` gzip)
  - `assets/index-BiLZ7wOt.css`: `39,497 B` raw (`7,967 B` gzip)
  - Above-the-fold preloaded fonts: `inter-latin-400-normal-*.woff2` (`23,664 B`) + `inter-latin-600-normal-*.woff2` (`24,452 B`)
  - **Initial JS+CSS subtotal:** `330,359 B` raw (`~98 KB` transferred, excluding the 2 preloaded `.woff2` fonts previously fetched from Google Fonts)
- **Deferred / Lazy Chunks (NOT downloaded on initial `/` load):**
  - `assets/vendor-xterm-CXiRQtAj.js`: `334,212 B` raw (`83,917 B` gzip) — loaded on hover of "Open Scenario", browser idle, or opening terminal
  - `assets/vendor-xterm-6GBZ9nXN.css`: `5,244 B` raw (`1,905 B` gzip)
  - `assets/TerminalView-CwyItx14.js`: `23,815 B` raw (`7,212 B` gzip)
  - `assets/CliPage-DpO4UT5U.js`: `5,598 B` raw (`2,409 B` gzip)
  - `vendor-xyflow` / `SandboxCanvas`: `0 B` on initial lab view
- **On-demand / extra font weights:** `inter-latin-500`, `inter-latin-700`, `jetbrains-mono-latin-400`, `jetbrains-mono-latin-500` (`~21–24 KB` `.woff2` each, `font-display: swap`, Latin subset only, no `.woff` fallback).

### Startup Waterfall & Request Count Before Usable Lab View

- **Before:** `index.html` → monolithic JS+CSS + Google Fonts → `GET /api/labs/<id>` → *then* `GET/POST /api/sessions` → *then* immediate `GET /api/sessions/<id>/state` (3 sequential backend round-trips + blocking full-screen spinner before showing the lab).
- **After:**
  - Workspace shell (`LabHeader`, status skeleton, lab card skeleton) renders immediately.
  - `getLab` (cached in memory + `sessionStorage` by `ETag` with `If-None-Match` background revalidation) and `ensureSessionForLab` run in parallel (`Promise.all` via `runParallelStartup`) with independent error handling.
  - `POST /api/sessions` / `GET /api/sessions/<id>` return initial `task_states`, `flag`, `revision`, and `server_time`, skipping the immediate `GET /state` call on mount (`skipInitialPoll: true`); background poll interval relaxed from `5s` to `20s` while visible (still paused when hidden).
  - `<link rel="preconnect" href="https://pmn-netlab-backend.vercel.app" crossorigin>` injected at build time from `VITE_API_BASE_URL` warms TCP+TLS during HTML parsing.
  - Repeat visits with cached `LabDetail` render the full lab view in **0 backend round-trips** for lab metadata and **1 request** (`POST /api/sessions` or `GET /api/sessions/{id}`) for session hydration.

---

## 2. Verified Live HTTP Headers (`curl -I`)

- **Frontend (`https://pmn-netlab-frontend.vercel.app`):**
  - `/` → `HTTP/2 200` | `cache-control: public, max-age=0, must-revalidate`
  - `/index.html` → `HTTP/2 200` | `cache-control: public, max-age=0, must-revalidate`
  - `/assets/index-DSL339lu.js` → `HTTP/2 200` | `cache-control: public, max-age=31536000, immutable`
  - `/assets/inter-latin-400-normal-C38fXH4l.woff2` → `HTTP/2 200` | `cache-control: public, max-age=31536000, immutable`
  - `/assets/xyz.js` → `HTTP/2 404` | `cache-control: public, max-age=0, must-revalidate`
  - `/scenario` → `HTTP/2 200` | `cache-control: public, max-age=0, must-revalidate`
  - `/labs/etherchannel-vlan-routing/scenario` → `HTTP/2 200` | `cache-control: public, max-age=0, must-revalidate`
- **Backend (`https://pmn-netlab-backend.vercel.app`):**
  - `GET /api/labs/etherchannel-vlan-routing`: `HTTP/2 200`, `cache-control: public, max-age=300`, `etag: "8011abfb46c8cdd56ec7e3ac"`, `server-timing: total;dur=1.45, db;dur=0.00, engine;dur=0.00`
  - `GET /api/labs/etherchannel-vlan-routing` with `If-None-Match: "8011abfb46c8cdd56ec7e3ac"`: `HTTP/2 304`
  - `OPTIONS /api/sessions` (`Origin: https://pmn-netlab-frontend.vercel.app`): `HTTP/2 200`, `access-control-allow-origin: https://pmn-netlab-frontend.vercel.app`, `access-control-max-age: 7200`

---

## 3. Region Analysis & Recommendation (No Region Changed)

- **Current deployed topology:**
  - **Backend Vercel Function (`pmn-netlab-backend`):** `iad1` (US East — Washington, D.C.) configured in [`backend/vercel.json`](../backend/vercel.json).
  - **Database (`netlab-simulator`, Supabase `dvrlollpwnuihoqdkeen`):** `us-east-1` (N. Virginia), Supavisor transaction pooler `aws-2-us-east-1.pooler.supabase.com:6543`.
- **Measured latency breakdown:**
  - Function ↔ DB round trips inside US East are fast: `db;dur=11.58ms` on `GET /state`, `db;dur=32.68ms` on `POST /api/sessions` (`total;dur=80.64ms`), and `db;dur=0.00ms` on `GET /api/labs/...`.
  - User browser ↔ `iad1` over the WAN from India (`bom1` → `iad1`) accounts for **~350–450 ms** of every API call (`~85%` of total request time on warm connections).
- **Recommendation:**
  - **Keep backend and database co-located** — never move only `backend/vercel.json` to `bom1`/`sin1` while Postgres remains in `us-east-1`, because every command makes 2–3 DB queries (`rate_limits` + session load + CAS update) which would multiply `db;dur` across continents (`+400–600 ms`).
  - If your learners are primarily in India/APAC and you want sub-150ms command latency, move **both** together after confirmation:
    1. Create a new Supabase Postgres project in **`ap-south-1` (Mumbai)** or **`ap-southeast-1` (Singapore)** in the Supabase Dashboard (note: changing region requires recreating the Supabase project because Postgres project regions are immutable after creation).
    2. Apply migrations (`python -m scripts.migrate`) and set the new pooler `:6543` URL in Vercel `pmn-netlab-backend` (`NETLAB_DATABASE_URL`, `NETLAB_MIGRATION_DATABASE_URL`).
    3. Update [`backend/vercel.json`](../backend/vercel.json) `"regions"` to `["bom1"]` (for `ap-south-1`) or `["sin1"]` (for `ap-southeast-1`) and redeploy `backend`.

---

## 4. Optional Experiment: Cross-Origin Direct vs Same-Origin `/api/*` Rewrite Proxy

Evaluated a Preview deployment of `pmn-netlab-frontend` (`https://pmn-netlab-frontend-ijekwxai6-chintankrjana-1592.vercel.app`) with an edge rewrite `/api/:path* -> https://pmn-netlab-backend.vercel.app/api/:path*` against the default direct cross-origin setup (keeping `VITE_SAME_ORIGIN_API_PROXY` **off by default** in [`frontend/src/config/api.ts`](../frontend/src/config/api.ts)):

| Mode | `OPTIONS /api/sessions` | `POST /api/sessions` | `GET /api/sessions/<id>/state` |
| --- | --- | --- | --- |
| **Direct cross-origin (default + `max_age=7200` + preconnect)** | `0.594s` *(once per 2 hours)* | **`0.534s`** | **`0.521s`** |
| **Same-origin `/api/*` Vercel rewrite proxy** | `0s` *(skipped)* | `0.953s` *(+419ms slower)* | `0.823s` *(+302ms slower)* |

**Recommendation:** **Keep direct cross-origin mode as the default.** Although the rewrite eliminates the initial `OPTIONS` preflight, external edge-to-origin rewrites add **~300–420 ms** to every single API request (`POST /command`, `POST /sessions`, `GET /state`). With `Access-Control-Max-Age: 7200` and `<link rel="preconnect">`, browsers cache preflights for 2 hours and get ~300ms faster interactive commands.

#!/usr/bin/env bash
set -euo pipefail

FRONTEND_URL="${FRONTEND_URL:-https://pmn-netlab-frontend.vercel.app}"
BACKEND_URL="${BACKEND_URL:-https://pmn-netlab-backend.onrender.com}"
LAB_ID="${LAB_ID:-etherchannel-vlan-routing}"
SKIP_MUTATING="${SKIP_MUTATING:-${CI:-0}}"
DIST_DIR="${DIST_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/frontend/dist}"

FRONTEND_URL="${FRONTEND_URL%/}"
BACKEND_URL="${BACKEND_URL%/}"

CURL_FMT='code=%{http_code} dns=%{time_namelookup}s connect=%{time_connect}s tls=%{time_appconnect}s ttfb=%{time_starttransfer}s total=%{time_total}s size_dl=%{size_download}B'

extract_server_timing() {
  awk 'BEGIN{IGNORECASE=1} /^server-timing:/ {sub(/\r$/,""); print $0}' "$1" | head -n 1
}

measure_url() {
  local label="$1"
  local url="$2"
  local method="${3:-GET}"
  local extra_hdr="${4:-}"
  local data="${5:-}"
  local hdr_file body_file
  hdr_file="$(mktemp)"
  body_file="$(mktemp)"
  trap 'rm -f "$hdr_file" "$body_file"' RETURN

  local curl_args=(-4 -sS --compressed --max-time 25 -D "$hdr_file" -o "$body_file" -w "$CURL_FMT" -X "$method" -H "Origin: $FRONTEND_URL")
  if [[ -n "$extra_hdr" ]]; then
    curl_args+=(-H "$extra_hdr")
  fi
  if [[ -n "$data" ]]; then
    curl_args+=(-H "Content-Type: application/json" -d "$data")
  fi

  local metrics
  if ! metrics="$(curl "${curl_args[@]}" "$url" 2>/dev/null)"; then
    echo "[$label] FAILED (timeout or network error) url=$url"
    return 1
  fi
  local raw_dl
  raw_dl="$(wc -c < "$body_file" | tr -d ' ')"
  local st
  st="$(extract_server_timing "$hdr_file" || true)"
  echo "[$label] $metrics uncompressed=${raw_dl}B${st:+ $st}"
}

echo "=== NetLab Performance Check ==="
echo "Frontend: $FRONTEND_URL"
echo "Backend:  $BACKEND_URL"
echo "Lab ID:   $LAB_ID"
echo ""

echo "-- Live Network Timings --"
html_tmp="$(mktemp)"
hdr_tmp="$(mktemp)"
trap 'rm -f "$html_tmp" "$hdr_tmp"' EXIT

html_metrics="$(curl -4 -sS --compressed --max-time 25 -D "$hdr_tmp" -o "$html_tmp" -w "$CURL_FMT" "$FRONTEND_URL/" 2>/dev/null || echo "FAILED")"
html_raw="$(wc -c < "$html_tmp" | tr -d ' ')"
echo "[index.html] $html_metrics uncompressed=${html_raw}B"

# Discover entry JS assets from live index.html (portable bash 3.2+)
js_paths=()
while IFS= read -r line; do
  [[ -n "$line" ]] && js_paths+=("$line")
done < <(grep -oE '/assets/[^"]+\.js' "$html_tmp" | sort -u || true)
for jp in "${js_paths[@]+"${js_paths[@]}"}"; do
  measure_url "asset:${jp}" "${FRONTEND_URL}${jp}" || true
done

measure_url "GET /api/labs/${LAB_ID}" "${BACKEND_URL}/api/labs/${LAB_ID}" || true

if [[ "$SKIP_MUTATING" != "1" && "$SKIP_MUTATING" != "true" ]]; then
  sess_body="$(mktemp)"
  sess_hdr="$(mktemp)"
  sess_metrics="$(curl -4 -sS --compressed --max-time 25 -D "$sess_hdr" -o "$sess_body" -w "$CURL_FMT" \
    -X POST -H "Origin: $FRONTEND_URL" -H "Content-Type: application/json" \
    -d "{\"lab_id\":\"${LAB_ID}\"}" "${BACKEND_URL}/api/sessions" 2>/dev/null || echo "FAILED")"
  sess_st="$(extract_server_timing "$sess_hdr" || true)"
  echo "[POST /api/sessions] $sess_metrics${sess_st:+ $sess_st}"

  sid="$(python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print(d.get("session_id",""))' "$sess_body" 2>/dev/null || true)"
  tok="$(python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print(d.get("session_token",""))' "$sess_body" 2>/dev/null || true)"
  rm -f "$sess_body" "$sess_hdr"

  if [[ -n "$sid" && -n "$tok" ]]; then
    measure_url "GET /api/sessions/<id>/state" "${BACKEND_URL}/api/sessions/${sid}/state" "GET" "X-Session-Token: ${tok}" || true
    curl -4 -sS --max-time 15 -X DELETE -H "Origin: $FRONTEND_URL" -H "X-Session-Token: ${tok}" "${BACKEND_URL}/api/sessions/${sid}" >/dev/null 2>&1 || true
  fi
else
  echo "[POST /api/sessions] SKIPPED (CI / SKIP_MUTATING)"
fi

echo ""
echo "-- Built Assets (${DIST_DIR}) --"
if [[ -d "${DIST_DIR}" ]]; then
  python3 - "$DIST_DIR" <<'PY'
import gzip, pathlib, sys
dist = pathlib.Path(sys.argv[1])
total_raw = 0
total_gz = 0
for p in sorted(dist.rglob("*")):
    if not p.is_file():
        continue
    data = p.read_bytes()
    raw = len(data)
    gz = len(gzip.compress(data, compresslevel=9))
    total_raw += raw
    total_gz += gz
    rel = p.relative_to(dist)
    print(f"  {str(rel):45s} raw={raw:8d} B  gzip={gz:8d} B")
print(f"  {'TOTAL':45s} raw={total_raw:8d} B  gzip={total_gz:8d} B")
PY
else
  echo "  (dist directory not found at ${DIST_DIR})"
fi

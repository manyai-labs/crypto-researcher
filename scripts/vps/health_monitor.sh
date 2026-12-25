#!/usr/bin/env bash
# Crux v2 Multi-Site VPS Container Health, Unexpected-Restart & Live HTTPS Monitor
# - Checks Crux containers + shared edge proxy container (edge-caddy by default when present)
# - Probes live HTTPS /healthz AND every hosted site in /opt/edge-caddy/sites.d/*.caddy
# - Sends deduplicated Telegram alerts (30-min cooldown) on failure/restart and a RECOVERED ping on restore
set -euo pipefail
umask 077

ENV_FILE="${CRUX_ENV_FILE:-/opt/crux/.env}"
STATE_DIR="${CRUX_MONITOR_STATE_DIR:-/var/lib/crux-monitor}"
STATE_FILE="${STATE_DIR}/state.tsv"
ALERT_STAMP_FILE="${STATE_DIR}/last_alert_epoch"
DEGRADED_FLAG="${STATE_DIR}/degraded"
HEALTH_URL="${CRUX_HEALTH_URL:-https://crux.aiglobe.tech/healthz}"
EDGE_SITES_DIR="${CRUX_EDGE_SITES_DIR:-/opt/edge-caddy/sites.d}"
COOLDOWN_SEC="${CRUX_ALERT_COOLDOWN_SEC:-1800}"
CRUX_DIR="${CRUX_DIR:-/opt/crux}"
BACKUP_DIR="${CRUX_BACKUP_DIR:-/var/backups/crux}"
STORAGE_WARN_GB="${CRUX_STORAGE_WARN_GB:-25}"
STORAGE_HARD_CAP_GB="${CRUX_STORAGE_HARD_CAP_GB:-45}"

INIT_ONLY=0
DRY_RUN=0
for arg in "$@"; do
  case "$arg" in
    --init) INIT_ONLY=1 ;;
    --dry-run) DRY_RUN=1 ;;
  esac
done

read_env_var() {
  local key="$1"
  [[ -f "$ENV_FILE" ]] || return 0
  local line
  line="$(grep -E "^${key}=" "$ENV_FILE" | tail -n 1 || true)"
  [[ -n "$line" ]] || return 0
  local val="${line#*=}"
  val="${val%$'\r'}"
  if [[ "${val:0:1}" == "'" && "${val: -1}" == "'" ]]; then
    val="${val:1:${#val}-2}"
  elif [[ "${val:0:1}" == '"' && "${val: -1}" == '"' ]]; then
    val="${val:1:${#val}-2}"
  fi
  printf '%s' "$val"
}

resolve_caddy_container() {
  if [[ -n "${CRUX_CADDY_CONTAINER:-}" ]]; then
    printf '%s' "$CRUX_CADDY_CONTAINER"
    return 0
  fi
  local env_val
  env_val="$(read_env_var CRUX_CADDY_CONTAINER)"
  if [[ -n "$env_val" ]]; then
    printf '%s' "$env_val"
    return 0
  fi
  if docker inspect edge-caddy >/dev/null 2>&1; then
    printf '%s' "edge-caddy"
  else
    printf '%s' "crux-caddy-1"
  fi
}

CONTAINERS=(
  "${CRUX_DASHBOARD_CONTAINER:-crux-crux-dashboard-1}"
  "$(resolve_caddy_container)"
)
if docker inspect "${CRUX_WORKER_CONTAINER:-crux-crux-worker-1}" >/dev/null 2>&1; then
  CONTAINERS=("${CRUX_WORKER_CONTAINER:-crux-crux-worker-1}" "${CONTAINERS[@]}")
fi
if docker inspect "${CRUX_POSTGRES_CONTAINER:-crux-postgres-1}" >/dev/null 2>&1; then
  CONTAINERS=("${CRUX_POSTGRES_CONTAINER:-crux-postgres-1}" "${CONTAINERS[@]}")
fi
if docker inspect "${CRUX_PROXY_CONTAINER:-crux-data-proxy-1}" >/dev/null 2>&1; then
  CONTAINERS=("${CRUX_PROXY_CONTAINER:-crux-data-proxy-1}" "${CONTAINERS[@]}")
fi

send_telegram() {
  local msg="$1"
  if [[ "$DRY_RUN" == "1" ]]; then
    echo "DRY_RUN_ALERT: $msg"
    return 0
  fi
  local token chat_id
  token="$(read_env_var TELEGRAM_BOT_TOKEN)"
  chat_id="$(read_env_var TELEGRAM_CHAT_ID)"
  [[ -n "$token" && -n "$chat_id" ]] || return 0
  curl -fsS --max-time 12 -X POST "https://api.telegram.org/bot${token}/sendMessage" \
    --data-urlencode "chat_id=${chat_id}" \
    --data-urlencode "text=${msg}" \
    --data-urlencode "disable_web_page_preview=true" >/dev/null || true
}

discover_edge_domains() {
  [[ -d "$EDGE_SITES_DIR" ]] || return 0
  shopt -s nullglob
  local files=("$EDGE_SITES_DIR"/*.caddy)
  shopt -u nullglob
  [[ "${#files[@]}" -gt 0 ]] || return 0
  # Extract ALL top-level Caddy site addresses (single, space-separated, comma-separated, and multiline)
  awk '
    {
      line = $0
      sub(/[[:space:]]*#.*/, "", line)
      gsub(/^[[:space:]]+|[[:space:]]+$/, "", line)
      if (line == "") next

      if (depth == 0) {
        if (index(line, "{") > 0) {
          before = line
          sub(/\{.*/, "", before)
          full_hdr = hdr " " before
          hdr = ""
          if (full_hdr !~ /^[[:space:]]*\(/ && full_hdr !~ /^[[:space:]]*$/) {
            n = split(full_hdr, parts, /[,[:space:]]+/)
            for (i = 1; i <= n; i++) {
              tok = parts[i]
              sub(/^https?:\/\//, "", tok)
              sub(/:[0-9]+$/, "", tok)
              if (tok ~ /^[a-zA-Z0-9-]+(\.[a-zA-Z0-9-]+)+$/ && !seen[tok]++) {
                print tok
              }
            }
          }
        } else {
          hdr = hdr " " line
        }
      }

      opens = gsub(/\{/, "{", line)
      closes = gsub(/\}/, "}", line)
      depth += opens - closes
      if (depth < 0) depth = 0
      if (depth == 0 && opens > 0) hdr = ""
    }
  ' "${files[@]}"
}

measure_crux_storage_mb() {
  local total_kb=0
  local path kb vol mp cname lp canon_crux canon_bak
  local -a dirs_to_sum=()

  canon_crux=""
  canon_bak=""
  [[ -d "$CRUX_DIR" ]] && canon_crux="$(readlink -f "$CRUX_DIR" 2>/dev/null || printf '%s' "${CRUX_DIR%/}")"
  [[ -d "$BACKUP_DIR" ]] && canon_bak="$(readlink -f "$BACKUP_DIR" 2>/dev/null || printf '%s' "${BACKUP_DIR%/}")"

  # Avoid double-counting when CRUX_BACKUP_DIR and CRUX_DIR are identical or nested inside one another
  if [[ -n "$canon_crux" && -n "$canon_bak" ]]; then
    if [[ "$canon_crux" == "$canon_bak" || "$canon_bak" == "$canon_crux"/* ]]; then
      dirs_to_sum=("$canon_crux")
    elif [[ "$canon_crux" == "$canon_bak"/* ]]; then
      dirs_to_sum=("$canon_bak")
    else
      dirs_to_sum=("$canon_crux" "$canon_bak")
    fi
  elif [[ -n "$canon_crux" ]]; then
    dirs_to_sum=("$canon_crux")
  elif [[ -n "$canon_bak" ]]; then
    dirs_to_sum=("$canon_bak")
  fi

  for path in "${dirs_to_sum[@]}"; do
    kb="$( (du -sk "$path" 2>/dev/null || true) | awk 'END {print ($1+0)}' )"
    total_kb=$((total_kb + kb))
  done

  for vol in crux_crux_pgdata crux_crux_runtime crux_caddy_data crux_caddy_config; do
    mp="$(docker volume inspect -f '{{.Mountpoint}}' "$vol" 2>/dev/null || true)"
    if [[ -n "$mp" && -d "$mp" ]]; then
      kb="$( (du -sk "$mp" 2>/dev/null || true) | awk 'END {print ($1+0)}' )"
      total_kb=$((total_kb + kb))
    fi
  done

  for cname in \
    "${CRUX_POSTGRES_CONTAINER:-crux-postgres-1}" \
    "${CRUX_DASHBOARD_CONTAINER:-crux-crux-dashboard-1}" \
    "${CRUX_WORKER_CONTAINER:-crux-crux-worker-1}" \
    "${CRUX_PROXY_CONTAINER:-crux-data-proxy-1}"; do
    lp="$(docker inspect -f '{{.LogPath}}' "$cname" 2>/dev/null || true)"
    if [[ -n "$lp" && -f "$lp" ]]; then
      kb="$( (du -skc "${lp}"* 2>/dev/null || true) | awk 'END {print ($1+0)}' )"
      total_kb=$((total_kb + kb))
    fi
  done

  echo $(( (total_kb + 1023) / 1024 ))
}

reclaim_crux_storage() {
  if [[ "$DRY_RUN" == "1" ]]; then
    return 0
  fi
  local pg_c="${CRUX_POSTGRES_CONTAINER:-crux-postgres-1}"
  local dash_c="${CRUX_DASHBOARD_CONTAINER:-crux-crux-dashboard-1}"
  local pg_user pg_db
  local -a enc_files=()
  pg_user="$(read_env_var CRUX_POSTGRES_USER)"
  pg_user="${pg_user:-crux}"
  pg_db="$(read_env_var CRUX_POSTGRES_DB)"
  pg_db="${pg_db:-crux}"

  if docker inspect -f '{{.State.Running}}' "$pg_c" 2>/dev/null | grep -qx "true"; then
    timeout 30s docker exec -e PGOPTIONS="-c lock_timeout=10000 -c statement_timeout=25000" "$pg_c" \
      psql -U "$pg_user" -d "$pg_db" -c \
      "SELECT drop_chunks('live_price_ticks', older_than => NOW() - INTERVAL '24 hours');" >/dev/null 2>&1 || true
  fi
  if docker inspect -f '{{.State.Running}}' "$dash_c" 2>/dev/null | grep -qx "true"; then
    timeout 45s docker exec -e PGOPTIONS="-c lock_timeout=10000 -c statement_timeout=35000" "$dash_c" python -c \
      "from crux.storage.factory import get_store; from crux.storage.postgres import close_all_postgres_pools
try:
    get_store('/runtime/crux.db').prune_old_runtime_rows()
finally:
    close_all_postgres_pools()" >/dev/null 2>&1 || true
  fi
  if [[ -d "$BACKUP_DIR" ]]; then
    mapfile -t enc_files < <(find "$BACKUP_DIR" -maxdepth 1 -type f -name 'crux-backup-*.tar.gz.enc' | sort)
    while (( ${#enc_files[@]} > 3 )); do
      rm -f "${enc_files[0]}" "${enc_files[0]}.sha256"
      enc_files=("${enc_files[@]:1}")
    done
  fi
  timeout 30s docker image prune -f >/dev/null 2>&1 || true
  timeout 30s docker builder prune -f --filter "until=72h" --keep-storage=2GB >/dev/null 2>&1 || true
}

mkdir -p "$STATE_DIR"

declare -A PREV_RESTARTS=()
declare -A PREV_STARTED=()
if [[ -f "$STATE_FILE" ]]; then
  while IFS=$'\t' read -r cname rcnt sat; do
    [[ -n "$cname" ]] || continue
    PREV_RESTARTS["$cname"]="$rcnt"
    PREV_STARTED["$cname"]="$sat"
  done < "$STATE_FILE"
fi

ISSUES=()
RESTARTS_DETECTED=()
NEW_STATE="$(mktemp)"
trap 'rm -f "$NEW_STATE"' EXIT

for cname in "${CONTAINERS[@]}"; do
  info="$(docker inspect --format '{{.State.Status}}|{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}|{{.RestartCount}}|{{.State.StartedAt}}' "$cname" 2>/dev/null || echo "missing|none|0|none")"
  IFS='|' read -r st hlth rcnt sat <<< "$info"
  printf '%s\t%s\t%s\n' "$cname" "$rcnt" "$sat" >> "$NEW_STATE"

  if [[ "$st" != "running" ]]; then
    ISSUES+=("${cname} status=${st}")
  elif [[ "$hlth" != "none" && "$hlth" != "healthy" ]]; then
    ISSUES+=("${cname} health=${hlth}")
  fi

  if [[ "$INIT_ONLY" == "0" && -n "${PREV_STARTED[$cname]:-}" ]]; then
    prev_r="${PREV_RESTARTS[$cname]:-0}"
    prev_s="${PREV_STARTED[$cname]:-}"
    if [[ "$rcnt" != "$prev_r" || ( "$sat" != "none" && "$sat" != "$prev_s" ) ]]; then
      RESTARTS_DETECTED+=("${cname} restarted (count ${prev_r}->${rcnt}, started ${sat})")
    fi
  fi
done

mv "$NEW_STATE" "$STATE_FILE"
chmod 600 "$STATE_FILE"

if [[ "$INIT_ONLY" == "1" ]]; then
  rm -f "$DEGRADED_FLAG" "$ALERT_STAMP_FILE"
  echo "HEALTH_MONITOR_INITIALIZED (${CONTAINERS[*]})"
  exit 0
fi

# 1. Live Crux HTTPS /healthz probe
HEALTH_BODY="$(curl -fsS --max-time 8 "$HEALTH_URL" 2>/dev/null || true)"
if [[ "$HEALTH_BODY" != *'"status":"ok"'* && "$HEALTH_BODY" != *'"status": "ok"'* ]]; then
  ISSUES+=("HTTPS /healthz probe failed (${HEALTH_URL})")
fi

# 2. Live HTTPS probe across EVERY website configured under /opt/edge-caddy/sites.d/*.caddy
CHECKED_SITES=0
while IFS= read -r domain; do
  [[ -n "$domain" ]] || continue
  CHECKED_SITES=$((CHECKED_SITES + 1))
  code="$(curl -sS -o /dev/null -w '%{http_code}' --max-time 10 "https://${domain}/" 2>/dev/null || echo "000")"
  case "$code" in
    200|204|301|302|303|307|308) ;;
    *) ISSUES+=("HTTPS site down: https://${domain}/ (HTTP ${code})") ;;
  esac
done < <(discover_edge_domains)

# 3. Crux VPS storage budget guardrail (auto-reclaim > STORAGE_WARN_GB; hard alert >= STORAGE_HARD_CAP_GB < 50GB)
CRUX_STORAGE_MB="$(measure_crux_storage_mb)"
WARN_MB=$((STORAGE_WARN_GB * 1024))
HARD_CAP_MB=$((STORAGE_HARD_CAP_GB * 1024))
if (( CRUX_STORAGE_MB >= WARN_MB )); then
  reclaim_crux_storage
  CRUX_STORAGE_MB="$(measure_crux_storage_mb)"
fi
if (( CRUX_STORAGE_MB >= HARD_CAP_MB )); then
  ISSUES+=("Crux storage ${CRUX_STORAGE_MB}MB exceeded hard cap ${STORAGE_HARD_CAP_GB}GB (<50GB limit)")
fi

NOW_EPOCH="$(date +%s)"

if [[ "${#RESTARTS_DETECTED[@]}" -gt 0 ]]; then
  restart_summary="$(IFS='; '; echo "${RESTARTS_DETECTED[*]}")"
  send_telegram "CRUX VPS RESTART ALERT ($(hostname)): ${restart_summary}"
fi

if [[ "${#ISSUES[@]}" -gt 0 ]]; then
  issue_summary="$(IFS='; '; echo "${ISSUES[*]}")"
  last_epoch=0
  [[ -f "$ALERT_STAMP_FILE" ]] && last_epoch="$(cat "$ALERT_STAMP_FILE" 2>/dev/null || echo 0)"
  if (( NOW_EPOCH - last_epoch >= COOLDOWN_SEC )) || [[ ! -f "$DEGRADED_FLAG" ]]; then
    send_telegram "CRUX VPS HEALTH ALERT ($(hostname)): ${issue_summary}"
    echo "$NOW_EPOCH" > "$ALERT_STAMP_FILE"
    touch "$DEGRADED_FLAG"
  fi
  echo "HEALTH_DEGRADED: ${issue_summary}"
  exit 1
fi

if [[ -f "$DEGRADED_FLAG" ]]; then
  rm -f "$DEGRADED_FLAG" "$ALERT_STAMP_FILE"
  send_telegram "CRUX VPS RECOVERED ($(hostname)): all containers healthy, ${HEALTH_URL} ok, and ${CHECKED_SITES} hosted site(s) responding."
fi

echo "HEALTH_OK ($(date -u '+%Y-%m-%d %H:%M:%S UTC') | containers=${CONTAINERS[*]} | sites_checked=${CHECKED_SITES} | crux_storage_mb=${CRUX_STORAGE_MB})"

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

echo "HEALTH_OK ($(date -u '+%Y-%m-%d %H:%M:%S UTC') | containers=${CONTAINERS[*]} | sites_checked=${CHECKED_SITES})"

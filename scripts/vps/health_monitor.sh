#!/usr/bin/env bash
# Crux v2 VPS Container Health & Unexpected-Restart Monitor
# - Checks Docker container status, healthcheck, restart count, and live HTTPS /healthz
# - Sends deduplicated Telegram alerts (30-min cooldown) on failure/restart and a RECOVERED ping on restore
set -euo pipefail
umask 077

ENV_FILE="${CRUX_ENV_FILE:-/opt/crux/.env}"
STATE_DIR="${CRUX_MONITOR_STATE_DIR:-/var/lib/crux-monitor}"
STATE_FILE="${STATE_DIR}/state.tsv"
ALERT_STAMP_FILE="${STATE_DIR}/last_alert_epoch"
DEGRADED_FLAG="${STATE_DIR}/degraded"
HEALTH_URL="${CRUX_HEALTH_URL:-https://crux.aiglobe.tech/healthz}"
COOLDOWN_SEC="${CRUX_ALERT_COOLDOWN_SEC:-1800}"
CONTAINERS=(
  "${CRUX_PROXY_CONTAINER:-crux-data-proxy-1}"
  "${CRUX_DASHBOARD_CONTAINER:-crux-crux-dashboard-1}"
  "${CRUX_CADDY_CONTAINER:-crux-caddy-1}"
)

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
  echo "HEALTH_MONITOR_INITIALIZED"
  exit 0
fi

# Live HTTPS /healthz probe
HEALTH_BODY="$(curl -fsS --max-time 8 "$HEALTH_URL" 2>/dev/null || true)"
if [[ "$HEALTH_BODY" != *'"status":"ok"'* && "$HEALTH_BODY" != *'"status": "ok"'* ]]; then
  ISSUES+=("HTTPS /healthz probe failed (${HEALTH_URL})")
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
  send_telegram "CRUX VPS RECOVERED ($(hostname)): all containers healthy and ${HEALTH_URL} returned status=ok."
fi

echo "HEALTH_OK ($(date -u '+%Y-%m-%d %H:%M:%S UTC'))"

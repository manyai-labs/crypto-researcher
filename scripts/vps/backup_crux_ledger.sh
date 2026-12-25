#!/usr/bin/env bash
# Crux v3 Daily Encrypted Ledger, TimescaleDB & Trade Journal Backup (Hostinger VPS)
# - Captures TimescaleDB PG16 (`pg_dump -Fc` -> crux_postgres.dump) whenever crux-postgres-1 is running
# - Uses SQLite's online .backup API inside crux-crux-dashboard-1 (WAL-safe, zero corruption) for crux.db / shadow_ratchet.db / ledger.jsonl
# - Encrypts archive with AES-256-CBC + PBKDF2 using root-only /root/.crux-backup-key (mode 600)
# - Verifies decrypt + tar listing integrity, rotates backups > 14 days, alerts Telegram on failure
set -euo pipefail
umask 077

ENV_FILE="${CRUX_ENV_FILE:-/opt/crux/.env}"
CONTAINER="${CRUX_DASHBOARD_CONTAINER:-crux-crux-dashboard-1}"
PG_CONTAINER="${CRUX_POSTGRES_CONTAINER:-crux-postgres-1}"
BACKUP_DIR="${CRUX_BACKUP_DIR:-/var/backups/crux}"
KEY_FILE="${CRUX_BACKUP_KEY_FILE:-/root/.crux-backup-key}"
RETENTION_DAYS="${CRUX_BACKUP_RETENTION_DAYS:-14}"
MAX_BACKUP_MB="${CRUX_BACKUP_MAX_TOTAL_MB:-4096}"
NOTIFY_OK=0
if [[ "${1:-}" == "--notify-ok" ]]; then
  NOTIFY_OK=1
fi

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
  local token chat_id
  token="$(read_env_var TELEGRAM_BOT_TOKEN)"
  chat_id="$(read_env_var TELEGRAM_CHAT_ID)"
  [[ -n "$token" && -n "$chat_id" ]] || return 0
  curl -fsS --max-time 12 -X POST "https://api.telegram.org/bot${token}/sendMessage" \
    --data-urlencode "chat_id=${chat_id}" \
    --data-urlencode "text=${msg}" \
    --data-urlencode "disable_web_page_preview=true" >/dev/null || true
}

TMP_DIR="$(mktemp -d)"
CONTAINER_TMP=""
cleanup() {
  rm -rf "$TMP_DIR"
  if [[ -n "$CONTAINER_TMP" ]]; then
    docker exec "$CONTAINER" rm -rf "$CONTAINER_TMP" >/dev/null 2>&1 || true
  fi
}
on_err() {
  local ec=$?
  send_telegram "CRUX VPS BACKUP FAILED on $(hostname) (exit ${ec}) at $(date -u '+%Y-%m-%d %H:%M UTC'). Inspect /var/log/crux-backup.log."
  cleanup
  exit "$ec"
}
trap on_err ERR
trap cleanup EXIT

mkdir -p "$BACKUP_DIR"
if [[ ! -f "$KEY_FILE" ]]; then
  openssl rand -hex 32 > "$KEY_FILE"
  chmod 600 "$KEY_FILE"
fi

TS="$(date -u '+%Y%m%dT%H%M%SZ')"
CONTAINER_TMP="/tmp/crux-backup-${TS}"

# 1. Detect active storage backend and dump TimescaleDB PG16 when running
DB_URL="$(read_env_var CRUX_DATABASE_URL)"
REQUIRE_POSTGRES=0
if [[ -n "$DB_URL" && "$DB_URL" == postgres* ]]; then
  REQUIRE_POSTGRES=1
fi
HAS_POSTGRES=0
PG_USER="$(read_env_var CRUX_POSTGRES_USER)"
PG_USER="${PG_USER:-crux}"
PG_DB="$(read_env_var CRUX_POSTGRES_DB)"
PG_DB="${PG_DB:-crux}"
if docker inspect -f '{{.State.Running}}' "$PG_CONTAINER" 2>/dev/null | grep -qx "true"; then
  HAS_POSTGRES=1
  docker exec "$PG_CONTAINER" pg_dump -U "$PG_USER" -d "$PG_DB" -Fc > "${TMP_DIR}/crux_postgres.dump"
  if [[ ! -s "${TMP_DIR}/crux_postgres.dump" ]]; then
    echo "ERROR: crux_postgres.dump is empty" >&2
    exit 1
  fi
elif [[ "$REQUIRE_POSTGRES" == "1" ]]; then
  echo "ERROR: CRUX_DATABASE_URL selects PostgreSQL but container ${PG_CONTAINER} is not running" >&2
  exit 1
fi

# 2. Perform WAL-safe online SQLite backups + SHA-256 ledger snapshot inside container (-i required for stdin heredoc)
SNAP_OUT="$(docker exec -i "$CONTAINER" python - "$CONTAINER_TMP" "$REQUIRE_POSTGRES" <<'PY'
import shutil, sqlite3, sys
from pathlib import Path

out_dir = Path(sys.argv[1])
require_postgres = sys.argv[2] == "1"
out_dir.mkdir(parents=True, exist_ok=True)

for db_name in ("crux.db", "shadow_ratchet.db"):
    src_path = Path("/runtime") / db_name
    if src_path.exists():
        src = sqlite3.connect(f"file:{src_path}?mode=ro", uri=True)
        dst = sqlite3.connect(str(out_dir / db_name))
        try:
            src.backup(dst)
        finally:
            dst.close()
            src.close()

ledger_path = Path("/runtime/ledger/ledger.jsonl")
if ledger_path.exists():
    shutil.copy2(ledger_path, out_dir / "ledger.jsonl")

files = sorted(p.name for p in out_dir.iterdir())
if not require_postgres and "crux.db" not in files:
    raise SystemExit(f"Expected crux.db in backup snapshot for SQLite backend, found: {files}")
print("SNAP_OK", files)
PY
)"
echo "$SNAP_OUT" | grep -q "SNAP_OK"

# 3. Copy snapshot out of container, include standalone /opt/edge-caddy configs if present, compress, and encrypt
docker cp "${CONTAINER}:${CONTAINER_TMP}/." "${TMP_DIR}/"
EDGE_CADDY_DIR="${CRUX_EDGE_CADDY_DIR:-/opt/edge-caddy}"
if [[ -d "$EDGE_CADDY_DIR" ]]; then
  mkdir -p "${TMP_DIR}/edge-caddy"
  for cfg in Caddyfile docker-compose.yml reload.sh add-site.sh README.md; do
    [[ -f "${EDGE_CADDY_DIR}/${cfg}" ]] && cp -a "${EDGE_CADDY_DIR}/${cfg}" "${TMP_DIR}/edge-caddy/"
  done
  if [[ -d "${EDGE_CADDY_DIR}/sites.d" ]]; then
    cp -a "${EDGE_CADDY_DIR}/sites.d" "${TMP_DIR}/edge-caddy/"
  fi
fi
ARCHIVE_OUT="${BACKUP_DIR}/crux-backup-${TS}.tar.gz.enc"
tar -C "$TMP_DIR" -czf - . | \
  openssl enc -aes-256-cbc -pbkdf2 -iter 200000 -salt -pass "file:${KEY_FILE}" -out "$ARCHIVE_OUT"
chmod 600 "$ARCHIVE_OUT"

# 4. Verify encrypted backup decrypts cleanly and lists required backend snapshot files
FILE_LIST="$(openssl enc -d -aes-256-cbc -pbkdf2 -iter 200000 -pass "file:${KEY_FILE}" -in "$ARCHIVE_OUT" | tar -tzf -)"
if [[ "$HAS_POSTGRES" == "1" ]]; then
  echo "$FILE_LIST" | grep -q "crux_postgres.dump"
fi
if [[ "$REQUIRE_POSTGRES" == "0" ]]; then
  echo "$FILE_LIST" | grep -q "crux.db"
fi
sha256sum "$ARCHIVE_OUT" > "${ARCHIVE_OUT}.sha256"
chmod 600 "${ARCHIVE_OUT}.sha256"

# 5. Rotate encrypted backups older than RETENTION_DAYS and enforce hard MAX_BACKUP_MB total cap (keep >= 2 newest)
find "$BACKUP_DIR" -maxdepth 1 -type f \( -name 'crux-backup-*.tar.gz.enc' -o -name 'crux-backup-*.tar.gz.enc.sha256' \) \
  -mtime "+${RETENTION_DAYS}" -delete

while true; do
  cur_mb="$( (du -sm "$BACKUP_DIR" 2>/dev/null || true) | awk 'END {print ($1+0)}' )"
  mapfile -t enc_files < <(find "$BACKUP_DIR" -maxdepth 1 -type f -name 'crux-backup-*.tar.gz.enc' | sort)
  if (( cur_mb <= MAX_BACKUP_MB || ${#enc_files[@]} <= 2 )); then
    break
  fi
  oldest="${enc_files[0]}"
  rm -f "$oldest" "${oldest}.sha256"
done

SIZE_BYTES="$(stat -c%s "$ARCHIVE_OUT")"
TOTAL_BACKUP_MB="$( (du -sm "$BACKUP_DIR" 2>/dev/null || true) | awk 'END {print ($1+0)}' )"
echo "BACKUP_OK ${ARCHIVE_OUT} (${SIZE_BYTES} bytes, dir_mb=${TOTAL_BACKUP_MB}/${MAX_BACKUP_MB}, postgres=${HAS_POSTGRES})"

if [[ "$NOTIFY_OK" == "1" ]]; then
  send_telegram "CRUX VPS BACKUP OK ($(hostname)): $(basename "$ARCHIVE_OUT") (${SIZE_BYTES} bytes, postgres=${HAS_POSTGRES}, AES-256 verified, ${RETENTION_DAYS}d retention)."
fi

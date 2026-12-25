#!/usr/bin/env bash
# Safe Crux v3 VPS Deploy Script (Multi-Site Edge-Proxy Safe)
# - Pulls origin/main cleanly without ever touching standalone /opt/edge-caddy or ports 80/443
# - Starts TimescaleDB (postgres), runs ONE-SHOT quiesced SQLite->Postgres cutover if needed,
#   and rebuilds ONLY Crux app services (crux-dashboard + crux-worker)
# - Waits for healthy status, refreshes health_monitor baseline, and verifies all hosted websites stay up
set -euo pipefail

CRUX_DIR="${CRUX_DIR:-/opt/crux}"
cd "$CRUX_DIR"

git fetch origin main
git reset --hard origin/main
git log -n 1 --oneline

chown -R 10001:10001 "${CRUX_DIR}/crux-vault"
chmod 700 "${CRUX_DIR}/scripts/vps/"*.sh

COMPOSE=(docker compose -p crux --env-file "${CRUX_DIR}/.env" -f "${CRUX_DIR}/docker/docker-compose.prod.yml")

# 1. Start internal PostgreSQL 16 / TimescaleDB first and wait until healthy
"${COMPOSE[@]}" up -d postgres
pg_st="starting"
for _ in $(seq 1 30); do
  pg_st="$(docker inspect --format='{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' crux-postgres-1 2>/dev/null || echo starting)"
  if [[ "$pg_st" == "healthy" ]]; then
    echo "crux-postgres-1 is healthy!"
    break
  fi
  sleep 2
done
if [[ "$pg_st" != "healthy" ]]; then
  echo "ERROR: crux-postgres-1 did not become healthy (status=${pg_st})" >&2
  exit 1
fi

# 2. Rebuild ONLY Crux app containers (NEVER pass --profile standalone-https on multi-site VPS!)
"${COMPOSE[@]}" build crux-dashboard crux-worker

# 3. Check container-resolved CRUX_DATABASE_URL & cutover marker; only quiesce + migrate on first cutover
needs_cutover="$("${COMPOSE[@]}" run --rm --no-deps --entrypoint python crux-dashboard -c "
import os
from pathlib import Path
from crux.storage.factory import is_postgres_dsn
from crux.storage.postgres import PostgresStore, close_all_postgres_pools
dsn = os.getenv('CRUX_DATABASE_URL', '').strip()
try:
    if is_postgres_dsn(dsn) and Path('/runtime/crux.db').is_file():
        pg = PostgresStore(dsn)
        print('YES' if not pg.get_state('sqlite_cutover_completed_utc') else 'NO')
    else:
        print('NO')
finally:
    close_all_postgres_pools()
" | tr -d '\r\n')"

if [[ "$needs_cutover" == "YES" ]]; then
  echo "First-time SQLite -> PostgreSQL/TimescaleDB cutover detected; quiescing app containers..."
  "${COMPOSE[@]}" stop crux-dashboard crux-worker || true
  "${COMPOSE[@]}" run --rm --no-deps --entrypoint python crux-dashboard \
    scripts/migrate_sqlite_to_postgres.py --sqlite /runtime/crux.db --archive-sqlite
fi

# 4. Recreate stateless API + dedicated WS/scanner worker
"${COMPOSE[@]}" up -d --no-build --force-recreate crux-dashboard crux-worker

for cname in crux-crux-dashboard-1 crux-crux-worker-1; do
  st="starting"
  for _ in $(seq 1 35); do
    st="$(docker inspect --format='{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "$cname" 2>/dev/null || echo starting)"
    if [[ "$st" == "healthy" ]]; then
      echo "${cname} is healthy!"
      break
    fi
    sleep 2
  done
  if [[ "$st" != "healthy" ]]; then
    echo "ERROR: ${cname} did not become healthy (status=${st})" >&2
    exit 1
  fi
done

# 5. Refresh planned-deploy restart baseline, then run live multi-site health verification immediately
"${CRUX_DIR}/scripts/vps/health_monitor.sh" --init
"${CRUX_DIR}/scripts/vps/health_monitor.sh"

# 6. Reclaim dangling Docker images and stale BuildKit layers (>72h, keeping up to 2GB hot cache)
docker image prune -f >/dev/null 2>&1 || true
docker builder prune -f --filter "until=72h" --keep-storage=2GB >/dev/null 2>&1 || true
echo "CRUX_DEPLOY_OK"

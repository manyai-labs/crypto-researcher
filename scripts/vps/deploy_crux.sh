#!/usr/bin/env bash
# Safe Crux v3 VPS Deploy Script (Multi-Site Edge-Proxy Safe)
# - Pulls origin/main cleanly without ever touching standalone /opt/edge-caddy or ports 80/443
# - Starts TimescaleDB (postgres), runs idempotent SQLite->Postgres migration if CRUX_DATABASE_URL is set,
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

# 3. If CRUX_DATABASE_URL is configured, run idempotent SQLite -> Postgres migration + Decimal parity check
if grep -Eq '^CRUX_DATABASE_URL=postgres' "${CRUX_DIR}/.env"; then
  echo "Running idempotent SQLite -> PostgreSQL/TimescaleDB migration check..."
  "${COMPOSE[@]}" run --rm --no-deps --entrypoint python crux-dashboard \
    -c "from pathlib import Path; import os, subprocess, sys; p = Path('/runtime/crux.db'); sys.exit(0) if not p.is_file() else sys.exit(subprocess.call(['python', 'scripts/migrate_sqlite_to_postgres.py', '--sqlite', '/runtime/crux.db', '--postgres', os.environ['CRUX_DATABASE_URL']]))"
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
echo "CRUX_DEPLOY_OK"

#!/usr/bin/env bash
# Safe Crux v2 VPS Deploy Script (Multi-Site Edge-Proxy Safe)
# - Pulls origin/main cleanly without ever touching standalone /opt/edge-caddy or ports 80/443
# - Rebuilds ONLY Crux services (data-proxy + crux-dashboard)
# - Waits for healthy status, refreshes health_monitor baseline, and verifies all hosted websites stay up
set -euo pipefail

CRUX_DIR="${CRUX_DIR:-/opt/crux}"
cd "$CRUX_DIR"

git fetch origin main
git reset --hard origin/main
git log -n 1 --oneline

chown -R 10001:10001 "${CRUX_DIR}/crux-vault"
chmod 700 "${CRUX_DIR}/scripts/vps/"*.sh

# Rebuild ONLY Crux app containers (NEVER pass --profile standalone-https on multi-site VPS!)
docker compose -p crux --env-file "${CRUX_DIR}/.env" -f "${CRUX_DIR}/docker/docker-compose.prod.yml" \
  up -d --build --force-recreate data-proxy crux-dashboard

st="starting"
for _ in $(seq 1 30); do
  st="$(docker inspect --format='{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' crux-crux-dashboard-1 2>/dev/null || echo starting)"
  if [[ "$st" == "healthy" ]]; then
    echo "crux-crux-dashboard-1 is healthy!"
    break
  fi
  sleep 2
done
if [[ "$st" != "healthy" ]]; then
  echo "ERROR: crux-crux-dashboard-1 did not become healthy (status=${st})" >&2
  exit 1
fi

# Refresh planned-deploy restart baseline, then run live multi-site health verification immediately
"${CRUX_DIR}/scripts/vps/health_monitor.sh" --init
"${CRUX_DIR}/scripts/vps/health_monitor.sh"
echo "CRUX_DEPLOY_OK"

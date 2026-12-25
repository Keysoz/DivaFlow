#!/usr/bin/env bash
# Install or upgrade dukkan_guard on the disposable dev ERPNext stack (TASK-E-14a).
#
# This script is for development/staging only. It never touches production:
# set CONTAINER, SITE and BENCH explicitly if your stack differs.
set -euo pipefail

CONTAINER="${CONTAINER:-frappe_docker-backend-1}"
SITE="${SITE:-frontend}"
BENCH="${BENCH:-/home/frappe/frappe-bench}"
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

if [[ ! -d "${ROOT}/apps/dukkan_guard" ]]; then
  echo "apps/dukkan_guard not found; run from the repository root" >&2
  exit 1
fi

echo "==> install rules-engine into ${CONTAINER}"
docker cp "${ROOT}/packages/rules-engine" "${CONTAINER}:/tmp/rules-engine"
docker exec "${CONTAINER}" "${BENCH}/env/bin/pip" install --quiet /tmp/rules-engine

echo "==> copy dukkan_guard into ${CONTAINER}:${BENCH}/apps/dukkan_guard"
docker exec "${CONTAINER}" mkdir -p "${BENCH}/apps/dukkan_guard"
docker cp "${ROOT}/apps/dukkan_guard/." "${CONTAINER}:${BENCH}/apps/dukkan_guard/"

if docker exec "${CONTAINER}" bash -lc "cd ${BENCH} && bench --site ${SITE} list-apps | grep -qx dukkan_guard"; then
  echo "==> dukkan_guard already installed; migrating"
  docker exec "${CONTAINER}" bash -lc "cd ${BENCH} && bench --site ${SITE} migrate"
else
  echo "==> installing dukkan_guard on ${SITE}"
  docker exec "${CONTAINER}" bash -lc "cd ${BENCH} && bench --site ${SITE} install-app dukkan_guard"
fi

echo "==> restarting the backend so gunicorn loads the app"
docker restart "${CONTAINER}" >/dev/null

bash "$(dirname "${BASH_SOURCE[0]}")/ensure-apps-registered.sh" >/dev/null

echo "done. Seed settings with scripts/seed_dukkan_guard.py (DUKKAN_MANAGER_PIN from the secret store)."

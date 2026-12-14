#!/usr/bin/env bash
# Sync the governed ERPNext config copy into the backend container (DEC-145 fix).
#
# `diva_guard.setup.apply_configuration` (first-run provisioning) reads
# /home/frappe/frappe-bench/infra/erpnext-config from inside the backend
# container. That copy is baked into the image, so after a container recreate
# it can be months stale — a provisioning run then rewrote the Diva Store
# workspace without its Custom HTML Block mount. This script refreshes the
# copy from the repository, drops the cached merged-hooks key (bench
# clear-cache does not), and restarts the backend so gunicorn reloads.
#
# Development/staging only — never run this against production.
#
#   CONTAINER=diva-store-backend-1 SITE=diva.local ./scripts/install_diva_config.sh
set -euo pipefail

CONTAINER="${CONTAINER:-frappe_docker-backend-1}"
SITE="${SITE:-frontend}"
BENCH="${BENCH:-/home/frappe/frappe-bench}"
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TARGET="${BENCH}/infra/erpnext-config"

if [[ ! -f "${ROOT}/infra/erpnext-config/desk.yaml" ]]; then
  echo "infra/erpnext-config not found; run from the repository root" >&2
  exit 1
fi

echo "==> copy infra/erpnext-config into ${CONTAINER}:${TARGET}"
docker exec "${CONTAINER}" mkdir -p "${TARGET}"
docker cp "${ROOT}/infra/erpnext-config/." "${CONTAINER}:${TARGET}/"

echo "==> clear cache and merged-hooks cache on ${SITE}"
docker exec "${CONTAINER}" bash -lc "cd ${BENCH} && bench --site ${SITE} clear-cache >/dev/null 2>&1"
docker exec "${CONTAINER}" bash -lc "cd ${BENCH} && bench --site ${SITE} execute frappe.cache.delete_value --args '[\"app_hooks\"]' >/dev/null 2>&1"

echo "==> restart backend so gunicorn loads the refreshed config copy"
docker restart "${CONTAINER}" >/dev/null

echo "done. Canonical apply stays from the repository root:"
echo "  ERPNEXT_URL=http://localhost:8080 uv run python infra/erpnext-config/apply_desk.py --config infra/erpnext-config/desk.yaml --apply"

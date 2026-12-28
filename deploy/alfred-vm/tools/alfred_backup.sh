#!/usr/bin/env bash
# Alfred Selective Single-Archive Backup & Restore CLI (Host Terminal)
#
# Przykłady użycia z terminala na hoście:
#   ./deploy/alfred-vm/tools/alfred_backup.sh components
#   ./deploy/alfred-vm/tools/alfred_backup.sh create --preset full --tag przed-aktualizacja
#   ./deploy/alfred-vm/tools/alfred_backup.sh create --include config,integrations,persons,memory_l3,assets
#   ./deploy/alfred-vm/tools/alfred_backup.sh create --include config,persons --no-secrets -o /tmp/alfred-cfg.tar.gz
#   ./deploy/alfred-vm/tools/alfred_backup.sh list
#   ./deploy/alfred-vm/tools/alfred_backup.sh inspect alfred-backup-20261228-100000.tar.gz
#   ./deploy/alfred-vm/tools/alfred_backup.sh restore alfred-backup-20261228-100000.tar.gz --include memory_l3,assets
#   ./deploy/alfred-vm/tools/alfred_backup.sh restore alfred-backup-20261228-100000.tar.gz --include memory_l3 --mode merge --apply
#   ./deploy/alfred-vm/tools/alfred_backup.sh sync-assets --limit 300

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEPLOY_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
REPO_ROOT="$(cd "${DEPLOY_DIR}/../.." && pwd)"
HOST_BACKUPS_DIR="${ALFRED_BACKUPS_DIR_HOST:-${DEPLOY_DIR}/data/backups}"
HOST_ASSETS_DIR="${ALFRED_ASSETS_DIR_HOST:-${DEPLOY_DIR}/data/assets}"
HOST_VOICEPRINTS_DIR="${ALFRED_VOICEPRINTS_DIR:-${DEPLOY_DIR}/data/voiceprints}"
HOST_ENV_FILE="${DEPLOY_DIR}/.env"

mkdir -p "${HOST_BACKUPS_DIR}" "${HOST_ASSETS_DIR}"
chmod 700 "${HOST_BACKUPS_DIR}" 2>/dev/null || true

if [[ $# -eq 0 || "${1:-}" == "-h" || "${1:-}" == "--help" ]]; then
  cat <<'EOF'
Alfred Selective Backup CLI — pojedyncze archiwum .tar.gz na hoście

Użycie:
  alfred_backup.sh components [--json]
  alfred_backup.sh list [--json]
  alfred_backup.sh create [--preset <preset> | --include <lista>] [--exclude <lista>]
                          [--tag <etykieta>] [--no-secrets] [--no-bridge-state]
                          [--include-thumbs] [-o /sciezka/plik.tar.gz] [--json]
  alfred_backup.sh inspect <archiwum.tar.gz> [--no-verify] [--json]
  alfred_backup.sh restore <archiwum.tar.gz> [--include <lista>] [--mode merge|replace]
                           [--include-secrets] [--no-bridge-state] [--apply] [--json]
  alfred_backup.sh sync-assets [--limit 200] [--json]

Komponenty (--include):
  config, integrations, persons, memory_l1, memory_l2, memory_l3,
  messages, sentiment, proactive, biometrics, assets, audit (lub: all)

Presety (--preset):
  full, core_no_media, config_and_integrations, memory_and_chats, media_and_biometrics

Domyślny katalog archiwów na hoście:
  deploy/alfred-vm/data/backups/
EOF
  exit 0
fi

# Prefer executing directly on host Python if available (handles arbitrary host paths naturally),
# falling back to `alfred-admin-ui-1` container when host python lacks stdlib/path or for `sync-assets`.
CMD="${1:-}"
ADMIN_RUNNING="0"
if docker inspect -f '{{.State.Running}}' alfred-admin-ui-1 2>/dev/null | grep -q '^true$'; then
  ADMIN_RUNNING="1"
fi

if [[ "${CMD}" == "sync-assets" ]]; then
  if [[ "${ADMIN_RUNNING}" != "1" ]]; then
    echo "❌ Kontener alfred-admin-ui-1 nie działa (wymagany do sync-assets)." >&2
    exit 1
  fi
  exec docker exec -e PYTHONDONTWRITEBYTECODE=1 alfred-admin-ui-1 \
    python3 -m orchestrator.backup_manager "$@"
fi

# Host Python runs zero-dependency backup_manager directly against host filesystem + `docker` CLI,
# so `-o /any/host/path.tar.gz` and `restore /any/host/path.tar.gz` work out of the box even when
# `alfred-admin-ui-1` is stopped!
if command -v python3 >/dev/null 2>&1; then
  # Load POSTGRES_USER / POSTGRES_DB from .env if present (without leaking values)
  PG_USER="alfred"
  PG_DB="alfred"
  if [[ -f "${HOST_ENV_FILE}" ]]; then
    _u="$(grep -E '^POSTGRES_USER=' "${HOST_ENV_FILE}" | tail -n1 | cut -d= -f2- | tr -d '"'\'' ' || true)"
    _d="$(grep -E '^POSTGRES_DB=' "${HOST_ENV_FILE}" | tail -n1 | cut -d= -f2- | tr -d '"'\'' ' || true)"
    [[ -n "${_u}" ]] && PG_USER="${_u}"
    [[ -n "${_d}" ]] && PG_DB="${_d}"
  fi
  exec env \
    PYTHONPATH="${REPO_ROOT}" \
    PYTHONDONTWRITEBYTECODE=1 \
    ALFRED_BACKUPS_DIR="${HOST_BACKUPS_DIR}" \
    ALFRED_ASSETS_DIR="${HOST_ASSETS_DIR}" \
    ALFRED_VOICEPRINTS_DIR="${HOST_VOICEPRINTS_DIR}" \
    ALFRED_VOICEPRINTS_FILE="${HOST_VOICEPRINTS_DIR}/profiles.json" \
    ALFRED_ENV_FILE="${HOST_ENV_FILE}" \
    POSTGRES_USER="${PG_USER}" \
    POSTGRES_DB="${PG_DB}" \
    python3 -m orchestrator.backup_manager "$@"
fi

if [[ "${ADMIN_RUNNING}" == "1" ]]; then
  exec docker exec -e PYTHONDONTWRITEBYTECODE=1 alfred-admin-ui-1 \
    python3 -m orchestrator.backup_manager "$@"
fi

echo "❌ Brak python3 na hoście i kontener alfred-admin-ui-1 nie działa." >&2
exit 1

#!/usr/bin/env bash
# Toggle Alfred Admin Console Debug Mode (L1 / L2 / L3 including personal vaults PRIVATE:*, Redis-L1, KG, vault_access_log, rich chat debug).
# In normal mode (ALFRED_ADMIN_DEBUG=0), personal vaults remain strictly locked!
#
# Usage:
#   bash deploy/alfred-vm/tools/admin_debug.sh on       # enable debug memory browser & recreate admin-ui
#   bash deploy/alfred-vm/tools/admin_debug.sh off      # return to normal mode (stats & purge only)
#   bash deploy/alfred-vm/tools/admin_debug.sh status   # check live admin-ui debug status
set -euo pipefail

DEPLOY_DIR="$(cd "$(dirname "$0")/.." && pwd)"
ENV_FILE="$DEPLOY_DIR/.env"
COMPOSE_FILE="$DEPLOY_DIR/compose.yaml"
CMD="${1:-status}"

set_env_val() {
    local val="$1"
    python3 - "$ENV_FILE" "$val" <<'PY'
import sys
from pathlib import Path
p, val = Path(sys.argv[1]), sys.argv[2]
lines = p.read_text(encoding="utf-8").splitlines() if p.is_file() else []
out, found = [], False
for line in lines:
    if line.startswith("ALFRED_ADMIN_DEBUG="):
        out.append(f"ALFRED_ADMIN_DEBUG={val}")
        found = True
    else:
        out.append(line)
if not found:
    out.append(f"ALFRED_ADMIN_DEBUG={val}")
p.write_text("\n".join(out) + "\n", encoding="utf-8")
PY
    chmod 600 "$ENV_FILE"
}

wait_healthy() {
    for _ in $(seq 1 30); do
        if docker exec alfred-admin-ui-1 python3 -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8090/health', timeout=2).read().decode())" 2>/dev/null; then
            return 0
        fi
        sleep 1
    done
    echo "WARNING: admin-ui did not respond on /health within 30s (check: docker logs alfred-admin-ui-1)" >&2
    return 1
}

case "$CMD" in
    on)
        set_env_val 1
        docker compose -f "$COMPOSE_FILE" up -d admin-ui
        wait_healthy
        echo "Admin UI DEBUG mode ENABLED (https://172.23.0.7:8444 — podgląd L1/L2/L3 włącznie z sejfami PRIVATE:*, Redis-L1, KG, audytem sejfów i rozbudowanym inspektorem czatu)."
        ;;
    off)
        set_env_val 0
        docker compose -f "$COMPOSE_FILE" up -d admin-ui
        wait_healthy
        echo "Admin UI DEBUG mode DISABLED (tryb normalny — tylko statystyki i kasowanie z zakresu dat)."
        ;;
    status)
        docker exec alfred-admin-ui-1 python3 -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8090/health', timeout=3).read().decode())"
        ;;
    *)
        echo "Usage: $0 {on|off|status}"
        exit 1
        ;;
esac

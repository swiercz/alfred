#!/usr/bin/env bash
# Idempotent bootstrap for Alfred's local Matrix + WhatsApp + Messenger Read-Only bridges (100% Docker).
#
# What it sets up safely in Docker volumes (ZERO secrets committed to git):
#   1. PostgreSQL databases on existing alfred-postgres-1:
#      - `synapse` (ENCODING 'UTF8' LC_COLLATE 'C' LC_CTYPE 'C' TEMPLATE template0)
#      - `mautrix_whatsapp`
#      - `mautrix_meta`
#      - Applies 007_messages_archive.sql to the `alfred` database.
#   2. Closed local Matrix homeserver (`matrix-synapse`, domain `alfred.local`, ZERO federation).
#   3. Go bridgev2 configs + appservice registrations for `mautrix-whatsapp` and `mautrix-meta`
#      with read receipts / typing presence OFF and Matrix-side E2EE OFF (external WA/Meta E2EE stays 100% ON!).
#   4. Local resident Matrix users (`@przemek:alfred.local`, `@marta:alfred.local`) and their read-only
#      sync tokens written to deploy/alfred-vm/.env (`MATRIX_SYNC_ACCOUNTS`) for `orchestrator`,
#      which can ONLY reach Synapse via Caddy's HTTP GET-only proxy (`http://webui:8009`).
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
DEPLOY_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
ENV_FILE="$DEPLOY_DIR/.env"
COMPOSE_FILE="$DEPLOY_DIR/compose.yaml"
MATRIX_DOMAIN="${MATRIX_DOMAIN:-alfred.local}"

if [ ! -f "$ENV_FILE" ]; then
    echo "ERROR: $ENV_FILE not found. Copy .env.example to .env first." >&2
    exit 1
fi

# Load non-empty vars from .env without printing secrets
set -a
# shellcheck disable=SC1090
. "$ENV_FILE"
set +a

PG_USER="${POSTGRES_USER:-alfred}"
PG_PASS="${POSTGRES_PASSWORD:-alfred_local_dev}"
PG_DB="${POSTGRES_DB:-alfred}"

echo "[1/6] Ensuring PostgreSQL databases and canonical 001_schema.sql..."
docker compose -f "$COMPOSE_FILE" up -d postgres
for _ in $(seq 1 30); do
    if docker exec alfred-postgres-1 pg_isready -U "$PG_USER" -d "$PG_DB" >/dev/null 2>&1; then
        break
    fi
    sleep 1
done

docker exec -i alfred-postgres-1 psql -U "$PG_USER" -d "$PG_DB" < "$DEPLOY_DIR/postgres/init/001_schema.sql" >/dev/null

for db_spec in "synapse:C" "mautrix_whatsapp:default" "mautrix_meta:default"; do
    db="${db_spec%%:*}"
    loc="${db_spec##*:}"
    exists="$(docker exec alfred-postgres-1 psql -U "$PG_USER" -d postgres -tAc "SELECT 1 FROM pg_database WHERE datname='${db}'")"
    if [ "$exists" != "1" ]; then
        if [ "$loc" = "C" ]; then
            docker exec alfred-postgres-1 psql -U "$PG_USER" -d postgres -c \
                "CREATE DATABASE ${db} ENCODING 'UTF8' LC_COLLATE 'C' LC_CTYPE 'C' TEMPLATE template0 OWNER ${PG_USER};" >/dev/null
        else
            docker exec alfred-postgres-1 psql -U "$PG_USER" -d postgres -c \
                "CREATE DATABASE ${db} OWNER ${PG_USER};" >/dev/null
        fi
        echo "  created database: $db"
    else
        echo "  database exists:  $db"
    fi
done

echo "[2/6] Ensuring Docker volumes exist..."
for vol in alfred_synapse_data alfred_bridge_registrations alfred_mautrix_whatsapp_data alfred_mautrix_meta_data; do
    docker volume create "$vol" >/dev/null
done

echo "[3/6] Generating/patching mautrix-whatsapp and mautrix-meta (bridgev2) configs & registrations..."
configure_bridge() {
    local name="$1"
    local image="$2"
    local vol="$3"
    local port="$4"
    local db="$5"
    local reg_file="$6"

    # First run creates default config.yaml if missing
    if ! docker run --rm -v "${vol}:/data" alpine sh -c 'test -f /data/config.yaml'; then
        docker run --rm -v "${vol}:/data" "$image" >/dev/null || true
    fi

    # Patch config.yaml cleanly in-place (preserving generated tokens/keys if already created)
    docker run --rm -i \
        -v "${vol}:/data" \
        -e "MATRIX_DOMAIN=${MATRIX_DOMAIN}" \
        -e "BRIDGE_HOST=${name}" \
        -e "BRIDGE_PORT=${port}" \
        -e "PG_URI=postgres://${PG_USER}:${PG_PASS}@postgres:5432/${db}?sslmode=disable" \
        python:3.12-slim python3 - <<'PY'
import os, re
from pathlib import Path

cfg_path = Path("/data/config.yaml")
text = cfg_path.read_text(encoding="utf-8")

domain = os.environ["MATRIX_DOMAIN"]
bridge_host = os.environ["BRIDGE_HOST"]
bridge_port = os.environ["BRIDGE_PORT"]
pg_uri = os.environ["PG_URI"]

def replace_in_section(src: str, section: str, key: str, new_val: str) -> str:
    lines = src.splitlines(keepends=True)
    in_sec = False
    out = []
    sec_re = re.compile(rf"^{re.escape(section)}:\s*$")
    top_re = re.compile(r"^[a-z0-9_]+:\s*")
    key_re = re.compile(rf"^(\s+{re.escape(key)}:\s*).*$")
    replaced = False
    for line in lines:
        if sec_re.match(line):
            in_sec = True
            out.append(line)
            continue
        if in_sec and top_re.match(line) and not line.startswith(" "):
            in_sec = False
        if in_sec and not replaced:
            m = key_re.match(line)
            if m:
                nl = "\n" if line.endswith("\n") else ""
                out.append(f"{m.group(1)}{new_val}{nl}")
                replaced = True
                continue
        out.append(line)
    return "".join(out)

text = replace_in_section(text, "database", "type", "postgres")
text = replace_in_section(text, "database", "uri", pg_uri)
text = replace_in_section(text, "homeserver", "address", "http://matrix-synapse:8008")
text = replace_in_section(text, "homeserver", "domain", domain)
text = replace_in_section(text, "appservice", "address", f"http://{bridge_host}:{bridge_port}")
text = replace_in_section(text, "appservice", "public_address", f"http://{bridge_host}:{bridge_port}")
text = replace_in_section(text, "appservice", "hostname", "0.0.0.0")
text = replace_in_section(text, "appservice", "port", bridge_port)
text = replace_in_section(text, "matrix", "delivery_receipts", "false")
text = replace_in_section(text, "matrix", "federate_rooms", "false")
text = replace_in_section(text, "backfill", "enabled", "true")
text = replace_in_section(text, "backfill", "max_initial_messages", "2500")
text = replace_in_section(text, "backfill", "max_catchup_messages", "2500")
if "history_sync:" in text:
    text = re.sub(r"(?m)^(\s+request_full_sync:\s*)false\s*$", r"\1true", text, count=1)
    text = re.sub(r"(?m)^(\s+backwards_on_demand:\s*)false\s*$", r"\1true", text, count=1)
    text = re.sub(r"(?m)^(\s+days_limit:\s*)null\s*$", r"\g<1>1095", text, count=1)
text = replace_in_section(text, "encryption", "allow", "false")
text = replace_in_section(text, "encryption", "default", "false")
text = replace_in_section(text, "encryption", "require", "false")
text = replace_in_section(text, "network", "force_active_delivery_receipts", "false")
text = replace_in_section(text, "network", "send_presence_on_typing", "false")
if bridge_host == "mautrix-whatsapp":
    text = replace_in_section(text, "network", "os_name", "Alfred")
    text = replace_in_section(text, "network", "browser_name", "desktop")
elif bridge_host == "mautrix-meta":
    text = replace_in_section(text, "network", "e2ee_backfill", "true")
text = replace_in_section(text, "logging", "min_level", "info")

# Replace default example.com permissions block with alfred.local residents
text = re.sub(
    r'(?ms)^    permissions:\n(?:        [^\n]+\n)+',
    (
        f'    permissions:\n'
        f'        "*": relay\n'
        f'        "{domain}": user\n'
        f'        "@przemek:{domain}": admin\n'
        f'        "@marta:{domain}": user\n'
    ),
    text,
    count=1,
)

# Remove file log writer so logs stay in Docker stdout with configured log rotation
text = re.sub(
    r'(?ms)^        - type: file\n(?:          [^\n]+\n)+',
    '',
    text,
)

cfg_path.write_text(text, encoding="utf-8")
PY

    # Generate registration.yaml if missing (bridgev2 writes /data/registration.yaml and exits 0)
    if ! docker run --rm -v "${vol}:/data" alpine sh -c 'test -f /data/registration.yaml'; then
        docker run --rm --entrypoint /usr/bin/mautrix-"${name#mautrix-}" -v "${vol}:/data" "$image" -g -c /data/config.yaml -r /data/registration.yaml >/dev/null
    fi

    # Copy registration into shared read-only volume for Synapse (world-readable for Synapse uid 991)
    docker run --rm -v "${vol}:/src:ro" -v "alfred_bridge_registrations:/dst" alpine sh -c \
        "cp /src/registration.yaml /dst/${reg_file} && chmod 644 /dst/${reg_file}"
    echo "  configured: $name (port $port, DB $db)"
}

configure_bridge "mautrix-whatsapp" "dock.mau.dev/mautrix/whatsapp:latest" "alfred_mautrix_whatsapp_data" "29318" "mautrix_whatsapp" "whatsapp-registration.yaml"
configure_bridge "mautrix-meta" "dock.mau.dev/mautrix/meta:latest" "alfred_mautrix_meta_data" "29319" "mautrix_meta" "meta-registration.yaml"

echo "[4/6] Generating/patching closed local Synapse config (0 federation, PostgreSQL)..."
if ! docker run --rm -v "alfred_synapse_data:/data" alpine sh -c 'test -f /data/homeserver.yaml'; then
    docker run --rm \
        -v "alfred_synapse_data:/data" \
        -e "SYNAPSE_SERVER_NAME=${MATRIX_DOMAIN}" \
        -e "SYNAPSE_REPORT_STATS=no" \
        matrixdotorg/synapse:latest generate >/dev/null
fi

docker run --rm -i \
    -v "alfred_synapse_data:/data" \
    -e "MATRIX_DOMAIN=${MATRIX_DOMAIN}" \
    -e "PG_USER=${PG_USER}" \
    -e "PG_PASS=${PG_PASS}" \
    python:3.12-slim python3 - <<'PY'
import os, re, secrets
from pathlib import Path

hs_path = Path("/data/homeserver.yaml")
text = hs_path.read_text(encoding="utf-8")
domain = os.environ["MATRIX_DOMAIN"]
pg_user = os.environ["PG_USER"]
pg_pass = os.environ["PG_PASS"]

# Replace sqlite database block with PostgreSQL
pg_block = f"""database:
  name: psycopg2
  args:
    user: {pg_user}
    password: "{pg_pass}"
    database: synapse
    host: postgres
    port: 5432
    cp_min: 3
    cp_max: 8
"""
text = re.sub(r"(?ms)^database:\n(?:  [^\n]*\n)+", pg_block, text, count=1)

# Replace listeners with client-only listener (ZERO federation!)
listener_block = """listeners:
  - port: 8008
    tls: false
    type: http
    x_forwarded: true
    bind_addresses: ['0.0.0.0']
    resources:
      - names: [client]
        compress: false
"""
text = re.sub(r"(?ms)^listeners:\n(?:(?:  |- )[^\n]*\n)+", listener_block, text, count=1)

# Ensure registration_shared_secret exists for local user provisioning
if not re.search(r"^registration_shared_secret:", text, re.M):
    secret = secrets.token_hex(32)
    text += f'\nregistration_shared_secret: "{secret}"\n'

# Enforce strictly closed local server (0 federation, no open registration, appservices registered)
def set_or_append(src: str, key: str, block: str) -> str:
    pat = re.compile(rf"(?ms)^{re.escape(key)}:.*?(?=^[a-z_]+:|\Z)")
    if pat.search(src):
        return pat.sub(block + "\n", src, count=1)
    return src.rstrip() + "\n\n" + block + "\n"

text = set_or_append(text, "enable_registration", "enable_registration: false")
text = set_or_append(text, "federation_domain_whitelist", "federation_domain_whitelist: []")
text = set_or_append(text, "allow_public_rooms_over_federation", "allow_public_rooms_over_federation: false")
text = set_or_append(text, "enable_metrics", "enable_metrics: false")
text = set_or_append(text, "report_stats", "report_stats: false")
text = set_or_append(text, "max_upload_size", "max_upload_size: 50M")
text = set_or_append(
    text,
    "app_service_config_files",
    "app_service_config_files:\n  - /appservices/whatsapp-registration.yaml\n  - /appservices/meta-registration.yaml",
)

# Relax local rate limiting so initial bridge backfill never gets throttled
rc_block = """rc_message:
  per_second: 50
  burst_count: 200
rc_joins:
  local:
    per_second: 50
    burst_count: 500
  remote:
    per_second: 50
    burst_count: 500
rc_login:
  address:
    per_second: 10
    burst_count: 50
"""
if not re.search(r"^rc_message:", text, re.M):
    text = text.rstrip() + "\n\n" + rc_block

hs_path.write_text(text, encoding="utf-8")
PY

# Fix Synapse volume ownership (Synapse runs as uid/gid 991)
docker run --rm -v "alfred_synapse_data:/data" alpine sh -c 'chown -R 991:991 /data'

echo "[5/6] Starting matrix-synapse, mautrix-whatsapp, mautrix-meta, and reloading webui..."
docker compose -f "$COMPOSE_FILE" up -d webui matrix-synapse mautrix-whatsapp mautrix-meta

for _ in $(seq 1 40); do
    if [ "$(docker inspect -f '{{.State.Health.Status}}' alfred-matrix-synapse-1 2>/dev/null || echo starting)" = "healthy" ]; then
        break
    fi
    sleep 1
done

echo "[6/6] Ensuring local resident Matrix accounts (@przemek, @marta) & saving Read-Only sync tokens to .env..."
ensure_user_and_token() {
    local user="$1"
    local admin_flag="$2"
    local cred_file="/data/.alfred_cred_${user}"

    # Generate persistent local password inside Synapse volume if not already created
    local pass
    pass="$(docker exec alfred-matrix-synapse-1 sh -c "
        if [ ! -f '${cred_file}' ]; then
            python3 -c 'import secrets; print(secrets.token_urlsafe(24))' > '${cred_file}'
            chmod 600 '${cred_file}'
        fi
        cat '${cred_file}'
    ")"

    # Register user idempotently via register_new_matrix_user
    docker exec alfred-matrix-synapse-1 register_new_matrix_user \
        -u "$user" -p "$pass" "$admin_flag" \
        -c /data/homeserver.yaml http://127.0.0.1:8008 >/dev/null 2>&1 || true

    # Obtain access token via local /_matrix/client/v3/login
    docker exec -i -e "M_USER=${user}" -e "M_PASS=${pass}" alfred-matrix-synapse-1 python3 - <<'PY'
import json, os, urllib.request
payload = json.dumps({
    "type": "m.login.password",
    "identifier": {"type": "m.id.user", "user": os.environ["M_USER"]},
    "password": os.environ["M_PASS"],
    "initial_device_display_name": "Alfred Read-Only Archiver",
}).encode("utf-8")
req = urllib.request.Request(
    "http://127.0.0.1:8008/_matrix/client/v3/login",
    data=payload,
    headers={"Content-Type": "application/json"},
    method="POST",
)
with urllib.request.urlopen(req, timeout=10) as resp:
    data = json.loads(resp.read().decode("utf-8"))
print(data["access_token"])
PY
}

# Validate existing MATRIX_SYNC_ACCOUNTS against live Synapse; re-provision automatically after fresh DB init!
tokens_valid="0"
if [ -n "${MATRIX_SYNC_ACCOUNTS:-}" ]; then
    first_tok="${MATRIX_SYNC_ACCOUNTS%%,*}"
    first_tok="${first_tok#*:}"
    if docker exec alfred-matrix-synapse-1 curl -fsS -H "Authorization: Bearer ${first_tok}" \
        "http://127.0.0.1:8008/_matrix/client/v3/account/whoami" >/dev/null 2>&1; then
        tokens_valid="1"
    fi
fi

if [ "$tokens_valid" != "1" ]; then
    tok_przemek="$(ensure_user_and_token "przemek" "-a")"
    tok_marta="$(ensure_user_and_token "marta" "--no-admin")"
    sync_val="przemek:${tok_przemek},marta:${tok_marta}"
    python3 - "$ENV_FILE" "$sync_val" <<'PY'
import sys
from pathlib import Path
env_path = Path(sys.argv[1])
sync_val = sys.argv[2]
lines = env_path.read_text(encoding="utf-8").splitlines()
updated = False
out = []
for line in lines:
    if line.startswith("MATRIX_SYNC_ACCOUNTS="):
        out.append(f"MATRIX_SYNC_ACCOUNTS={sync_val}")
        updated = True
    else:
        out.append(line)
if not updated:
    out.append(f"MATRIX_RO_URL=http://webui:8009")
    out.append(f"MATRIX_SYNC_ACCOUNTS={sync_val}")
env_path.write_text("\n".join(out) + "\n", encoding="utf-8")
PY
    chmod 600 "$ENV_FILE"
    echo "  saved fresh MATRIX_SYNC_ACCOUNTS (przemek + marta) to .env (chmod 600)"
else
    echo "  MATRIX_SYNC_ACCOUNTS already valid on Synapse (preserving existing tokens)"
fi

echo "Done! Next step: pair WhatsApp / Messenger via: bash deploy/alfred-vm/tools/pair_bridges.sh"

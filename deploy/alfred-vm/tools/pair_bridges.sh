#!/usr/bin/env bash
# Interactive helper to pair WhatsApp (QR code) or Facebook Messenger (cookies/E2EE)
# on Newton VM 107 without needing to install any external client.
#
# Usage:
#   bash deploy/alfred-vm/tools/pair_bridges.sh status
#   bash deploy/alfred-vm/tools/pair_bridges.sh whatsapp [przemek|marta]
#   bash deploy/alfred-vm/tools/pair_bridges.sh messenger [przemek|marta]
#   bash deploy/alfred-vm/tools/pair_bridges.sh credentials [przemek|marta]
set -euo pipefail

CMD="${1:-help}"
USER_NAME="${2:-przemek}"
DOMAIN="${MATRIX_DOMAIN:-alfred.local}"

case "$CMD" in
    status)
        echo "=== Local Matrix & Bridge Containers ==="
        docker ps --filter "name=alfred-(matrix-synapse|mautrix-|signal-api)" \
            --format 'table {{.Names}}\t{{.Status}}'
        echo
        echo "=== Read-Only Gateway Health Check (via orchestrator -> http://webui:8009) ==="
        docker exec -i alfred-orchestrator-1 python3 - <<'PY'
import urllib.request
for path in ("/health/synapse", "/health/mautrix-whatsapp", "/health/mautrix-meta"):
    url = "http://webui:8009" + path
    try:
        with urllib.request.urlopen(url, timeout=5) as r:
            print(f"  OK {path:26s} -> HTTP {r.status}")
    except Exception as exc:
        print(f"  ERR {path:25s} -> {exc}")
PY
        ;;

    credentials)
        echo "Homeserver (VPN HTTPS): https://172.23.0.7:8448"
        echo "Matrix User ID:         @${USER_NAME}:${DOMAIN}"
        echo -n "Password:               "
        docker exec alfred-matrix-synapse-1 cat "/data/.alfred_cred_${USER_NAME}"
        ;;

    whatsapp)
        echo "Starting WhatsApp QR login for @${USER_NAME}:${DOMAIN} via mautrix-whatsapp bot..."
        echo "Tip: You can also log in via Element Web -> https://172.23.0.7:8448 and DM @whatsappbot:${DOMAIN} with 'login'."
        docker exec -i -e "M_USER=${USER_NAME}" -e "M_DOMAIN=${DOMAIN}" alfred-matrix-synapse-1 python3 - <<'PY'
import json, os, time, urllib.parse, urllib.request

user = os.environ["M_USER"]
domain = os.environ["M_DOMAIN"]
pw = open(f"/data/.alfred_cred_{user}", encoding="utf-8").read().strip()

def req(path, method="GET", body=None, token=None):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    r = urllib.request.Request(
        f"http://127.0.0.1:8008{path}",
        data=json.dumps(body).encode("utf-8") if body is not None else None,
        headers=headers,
        method=method,
    )
    with urllib.request.urlopen(r, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))

tok = req("/_matrix/client/v3/login", "POST", {
    "type": "m.login.password",
    "identifier": {"type": "m.id.user", "user": user},
    "password": pw,
})["access_token"]

# Create DM with @whatsappbot and send `login`
room_id = req("/_matrix/client/v3/createRoom", "POST", {
    "is_direct": True,
    "invite": [f"@whatsappbot:{domain}"],
    "preset": "trusted_private_chat",
}, token=tok)["room_id"]
print(f"Created management room {room_id} with @whatsappbot:{domain}")
time.sleep(1.5)
txn = str(int(time.time() * 1000))
req(f"/_matrix/client/v3/rooms/{urllib.parse.quote(room_id)}/send/m.room.message/{txn}", "PUT", {
    "msgtype": "m.text",
    "body": "login",
}, token=tok)
print("Sent 'login' to @whatsappbot. Waiting for bot response (scan QR in Element or inspect message below)...")
time.sleep(3.0)
msgs = req(f"/_matrix/client/v3/rooms/{urllib.parse.quote(room_id)}/messages?dir=b&limit=5", token=tok)
for ev in reversed(msgs.get("chunk", [])):
    if ev.get("type") == "m.room.message":
        print(f"  [{ev.get('sender')}]: {ev.get('content', {}).get('body', '')}")
PY
        ;;

    messenger)
        echo "To pair Facebook Messenger (with E2EE) for @${USER_NAME}:${DOMAIN}:"
        echo "  1. Open Element (or any Matrix client over VPN) -> Homeserver: https://172.23.0.7:8448"
        echo "  2. Sign in as @${USER_NAME}:${DOMAIN} (run '$0 credentials ${USER_NAME}' to view password)"
        echo "  3. Start a DM with @facebookbot:${DOMAIN} and type: login"
        echo "  4. Follow the bridgev2 instructions to paste your Facebook/Messenger session cookies."
        echo "  5. Alfred automatically archives all incoming text & voice notes strictly READ-ONLY!"
        ;;

    *)
        echo "Usage: $0 {status|credentials|whatsapp|messenger} [przemek|marta]"
        exit 1
        ;;
esac

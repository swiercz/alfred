#!/usr/bin/env bash
# Interactive CLI helper to pair WhatsApp (QR code rendered directly in terminal OR 8-char phone code)
# and Facebook Messenger (cookies / E2EE) on Newton VM 107 without needing any Matrix client.
#
# Usage:
#   bash deploy/alfred-vm/tools/pair_bridges.sh status
#   bash deploy/alfred-vm/tools/pair_bridges.sh list [przemek|marta]
#   bash deploy/alfred-vm/tools/pair_bridges.sh whatsapp [przemek|marta] [qr|phone]
#   bash deploy/alfred-vm/tools/pair_bridges.sh messenger [przemek|marta] [facebook|messenger|messenger-lite|messenger-lite-android]
#   bash deploy/alfred-vm/tools/pair_bridges.sh credentials [przemek|marta]
set -euo pipefail

CMD="${1:-help}"
USER_NAME="${2:-przemek}"
FLOW="${3:-}"
DOMAIN="${MATRIX_DOMAIN:-alfred.local}"

run_matrix_helper() {
    local mode="$1"
    local bot_localpart="$2"
    local cmd_prefix="$3"
    local flow="$4"

    # Allocate -t only when stdin is a TTY so interactive prompts & Ctrl+C work cleanly over SSH.
    # Pass script via python3 -c (NOT stdin heredoc!) so stdin stays connected to the user's TTY!
    local tty_flag=""
    if [ -t 0 ]; then
        tty_flag="-t"
    fi

    local py_script
    py_script="$(cat <<'PY'
import getpass
import io
import json
import os
import sys
import time
import urllib.parse
import urllib.request
from PIL import Image

MODE = os.environ["M_MODE"]
USER = os.environ["M_USER"]
DOMAIN = os.environ["M_DOMAIN"]
BOT = f"@{os.environ['M_BOT']}:{DOMAIN}"
PREFIX = os.environ["M_PREFIX"]
FLOW = os.environ.get("M_FLOW", "").strip()

pw_path = f"/data/.alfred_cred_{USER}"
if not os.path.exists(pw_path):
    print(f"ERROR: Matrix user @{USER}:{DOMAIN} not provisioned yet. Run bootstrap_matrix_bridges.sh first.", file=sys.stderr)
    sys.exit(1)
PASSWORD = open(pw_path, encoding="utf-8").read().strip()


def api(path, method="GET", body=None, token=None):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(
        f"http://127.0.0.1:8008{path}",
        data=json.dumps(body).encode("utf-8") if body is not None else None,
        headers=headers,
        method=method,
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read().decode("utf-8"))


def download_mxc(mxc_url, token):
    srv, mid = mxc_url[len("mxc://"):].split("/", 1)
    req = urllib.request.Request(
        f"http://127.0.0.1:8008/_matrix/client/v1/media/download/{urllib.parse.quote(srv)}/{urllib.parse.quote(mid)}",
        headers={"Authorization": f"Bearer {token}"},
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        return resp.read()


def render_qr_png_to_terminal(png_bytes):
    """Convert a bridgev2 QR PNG into a crisp black-on-white Unicode half-block terminal QR."""
    img = Image.open(io.BytesIO(png_bytes)).convert("L")
    w, h = img.size
    px = img.load()
    dark_xs = [x for y in range(h) for x in range(w) if px[x, y] < 128]
    dark_ys = [y for y in range(h) for x in range(w) if px[x, y] < 128]
    if not dark_xs:
        return "[empty QR image]"
    x0, x1 = min(dark_xs), max(dark_xs)
    y0, y1 = min(dark_ys), max(dark_ys)

    # Top-left QR finder pattern outer bar is strictly 7 modules wide
    run = 0
    while x0 + run <= x1 and px[x0 + run, y0] < 128:
        run += 1
    mod = run / 7.0
    if mod < 1.0:
        return "[could not detect QR module grid]"

    # QR versions are strictly 4*V + 17 (odd integers: 21, 25, 29, ..., 61, ...)
    raw_n = (x1 - x0 + 1) / mod
    n = max(21, int(round((raw_n - 17) / 4.0)) * 4 + 17)
    step_x = (x1 - x0 + 1) / n
    step_y = (y1 - y0 + 1) / n

    # Build boolean matrix (True = dark module) with 2-module white quiet zone
    quiet = 2
    grid = [[False] * (n + 2 * quiet) for _ in range(n + 2 * quiet)]
    for r in range(n):
        sy = min(h - 1, int(y0 + (r + 0.5) * step_y))
        for c in range(n):
            sx = min(w - 1, int(x0 + (c + 0.5) * step_x))
            grid[r + quiet][c + quiet] = px[sx, sy] < 128

    # Render pairs of rows using Unicode half-blocks with explicit black-on-white ANSI colors
    reset = "\033[0m"
    bw = "\033[30;47m"
    lines = []
    rows = len(grid)
    cols = len(grid[0])
    for r in range(0, rows, 2):
        row_chars = [bw]
        top = grid[r]
        bot = grid[r + 1] if r + 1 < rows else [False] * cols
        for c in range(cols):
            t, b = top[c], bot[c]
            if t and b:
                row_chars.append("█")
            elif t and not b:
                row_chars.append("▀")
            elif not t and b:
                row_chars.append("▄")
            else:
                row_chars.append(" ")
        row_chars.append(reset)
        lines.append("".join(row_chars))
    return "\n".join(lines)


def get_or_create_mgmt_room(token, bot_mxid):
    joined = api("/_matrix/client/v3/joined_rooms", token=token).get("joined_rooms", [])
    for rid in joined:
        members = api(f"/_matrix/client/v3/rooms/{urllib.parse.quote(rid)}/joined_members", token=token).get("joined", {})
        if bot_mxid in members and len(members) <= 2:
            return rid
    rid = api("/_matrix/client/v3/createRoom", "POST", {
        "is_direct": True,
        "invite": [bot_mxid],
        "preset": "trusted_private_chat",
    }, token=token)["room_id"]
    time.sleep(1.5)
    return rid


_txn = [int(time.time() * 1000)]
def send_text(token, rid, body):
    _txn[0] += 1
    api(
        f"/_matrix/client/v3/rooms/{urllib.parse.quote(rid)}/send/m.room.message/{_txn[0]}",
        "PUT",
        {"msgtype": "m.text", "body": body},
        token=token,
    )


def get_recent_events(token, rid, limit=25):
    data = api(f"/_matrix/client/v3/rooms/{urllib.parse.quote(rid)}/messages?dir=b&limit={limit}", token=token)
    return list(reversed(data.get("chunk", [])))


def get_access_token():
    tok_path = f"/data/.alfred_pair_token_{USER}"
    if os.path.exists(tok_path):
        cached = open(tok_path, encoding="utf-8").read().strip()
        if cached:
            try:
                api("/_matrix/client/v3/account/whoami", token=cached)
                return cached
            except Exception:
                pass
    env_tok = os.environ.get("M_FALLBACK_TOKEN", "").strip()
    if env_tok:
        try:
            api("/_matrix/client/v3/account/whoami", token=env_tok)
            with open(tok_path, "w", encoding="utf-8") as f:
                f.write(env_tok + "\n")
            os.chmod(tok_path, 0o600)
            return env_tok
        except Exception:
            pass
    tok = api("/_matrix/client/v3/login", "POST", {
        "type": "m.login.password",
        "identifier": {"type": "m.id.user", "user": USER},
        "password": PASSWORD,
        "initial_device_display_name": "Alfred Bridge Pair CLI",
    })["access_token"]
    with open(tok_path, "w", encoding="utf-8") as f:
        f.write(tok + "\n")
    os.chmod(tok_path, 0o600)
    return tok


tok = get_access_token()

if MODE == "list":
    for label, bot_lp, pfx in (("WhatsApp", "whatsappbot", "!wa"), ("Messenger", "facebookbot", "!fb")):
        bot_id = f"@{bot_lp}:{DOMAIN}"
        rid = get_or_create_mgmt_room(tok, bot_id)
        before_ids = {ev.get("event_id") for ev in get_recent_events(tok, rid, limit=20)}
        send_text(tok, rid, f"{pfx} list-logins")
        time.sleep(2.0)
        new_evs = [ev for ev in get_recent_events(tok, rid, limit=20) if ev.get("event_id") not in before_ids and ev.get("sender") == bot_id]
        print(f"=== {label} (@{USER}:{DOMAIN}) ===")
        if not new_evs:
            print("  (brak odpowiedzi bota)")
        for ev in new_evs:
            print(" ", ev.get("content", {}).get("body", "").strip())
    sys.exit(0)

# Interactive login flow for WhatsApp or Messenger
rid = get_or_create_mgmt_room(tok, BOT)
print(f"Management room: {rid} ({BOT})")

# Cancel any previous abandoned login cleanly first
send_text(tok, rid, f"{PREFIX} cancel")
time.sleep(0.8)
seen_ids = {ev.get("event_id") for ev in get_recent_events(tok, rid, limit=30)}

login_cmd = f"{PREFIX} login {FLOW}".strip() if FLOW else f"{PREFIX} login"
print(f"Sending: {login_cmd}")
send_text(tok, rid, login_cmd)

done_markers = ("successfully logged in", "logged in as", "login cancelled", "login timed out", "failed to log in", "error:")
prompt_markers = (
    "please enter",
    "enter your",
    "input your",
    "paste",
    "send your",
    "reply with",
    "cookies",
    "phone number",
    "verification code",
    "two-factor",
    "2fa",
    "pin",
    "password",
    "specify a login flow",
    "please provide",
    "c_user",
)

deadline = time.time() + float(os.environ.get("PAIR_TIMEOUT_S", "180"))
try:
    while time.time() < deadline:
        time.sleep(1.5)
        events = get_recent_events(tok, rid, limit=30)
        got_prompt = False
        finished = False
        for ev in events:
            eid = ev.get("event_id")
            if eid in seen_ids:
                continue
            seen_ids.add(eid)
            if ev.get("type") != "m.room.message":
                continue
            if ev.get("sender") != BOT:
                continue
            c = ev.get("content") or {}
            msgtype = c.get("msgtype")
            body = str(c.get("body") or "").strip()

            if msgtype == "m.image" and str(c.get("url") or "").startswith("mxc://"):
                print("\n--- Zeskanuj kod QR w aplikacji WhatsApp (Urządzenia powiązane -> Połącz urządzenie) ---\n")
                try:
                    png = download_mxc(c["url"], tok)
                    print(render_qr_png_to_terminal(png))
                except Exception as exc:
                    print(f"[Nie udało się narysować QR w terminalu: {exc}]")
                print("\n(Czekam na zeskanowanie... QR odświeża się automatycznie; Ctrl+C przerywa)\n", flush=True)
                continue

            if body:
                print(f"\n[{BOT}]:\n{body}\n", flush=True)
                low = body.lower()
                if any(m in low for m in done_markers):
                    finished = True
                elif any(m in low for m in prompt_markers):
                    got_prompt = True

        if finished:
            break

        if got_prompt:
            if not sys.stdin.isatty():
                print("Non-interactive stdin — exiting after bot prompt.")
                break
            try:
                ans = input("Odpowiedź do bota (lub 'cancel' aby przerwać): ").strip()
                # Support multi-line `Copy as cURL` pasted from browser DevTools
                while ans.endswith("\\"):
                    ans = ans[:-1] + " " + input().strip()
            except EOFError:
                break
            if not ans or ans.lower() == "cancel":
                send_text(tok, rid, f"{PREFIX} cancel")
                print("Cancelled.")
                break
            send_text(tok, rid, ans)
except KeyboardInterrupt:
    print("\nPrzerwano (Ctrl+C) — wysyłam cancel do bota...")
    try:
        send_text(tok, rid, f"{PREFIX} cancel")
    except Exception:
        pass
PY
)"

    local env_file
    env_file="$(cd "$(dirname "$0")/.." && pwd)/.env"
    local fallback_tok=""
    if [ -f "$env_file" ]; then
        fallback_tok="$(python3 - "$env_file" "$USER_NAME" <<'PY'
import sys
from pathlib import Path
env_path, user = Path(sys.argv[1]), sys.argv[2]
for line in env_path.read_text(encoding="utf-8").splitlines():
    if line.startswith("MATRIX_SYNC_ACCOUNTS="):
        for item in line.split("=", 1)[1].split(","):
            if ":" in item:
                u, t = item.split(":", 1)
                if u.strip() == user:
                    print(t.strip())
                    sys.exit(0)
PY
)"
    fi

    docker exec -i ${tty_flag} \
        -e "PYTHONUNBUFFERED=1" \
        -e "PAIR_TIMEOUT_S=${PAIR_TIMEOUT_S:-180}" \
        -e "M_MODE=${mode}" \
        -e "M_USER=${USER_NAME}" \
        -e "M_DOMAIN=${DOMAIN}" \
        -e "M_BOT=${bot_localpart}" \
        -e "M_PREFIX=${cmd_prefix}" \
        -e "M_FLOW=${flow}" \
        -e "M_FALLBACK_TOKEN=${fallback_tok}" \
        alfred-matrix-synapse-1 python3 -u -c "$py_script"
}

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

    list)
        run_matrix_helper "list" "whatsappbot" "!wa" ""
        ;;

    credentials)
        echo "Homeserver (VPN HTTPS): https://172.23.0.7:8448"
        echo "Matrix User ID:         @${USER_NAME}:${DOMAIN}"
        echo -n "Password:               "
        docker exec alfred-matrix-synapse-1 cat "/data/.alfred_cred_${USER_NAME}"
        ;;

    whatsapp)
        wa_flow="${FLOW:-qr}"
        echo "Pairing WhatsApp (flow=${wa_flow}) for @${USER_NAME}:${DOMAIN}..."
        echo "Tip: use 'phone' instead of 'qr' for an 8-character pairing code without scanning QR."
        run_matrix_helper "login" "whatsappbot" "!wa" "$wa_flow"
        ;;

    messenger)
        fb_flow="${FLOW:-facebook}"
        echo "Pairing Facebook Messenger E2EE (flow=${fb_flow}) for @${USER_NAME}:${DOMAIN}..."
        echo "Available flows: facebook (cookies), messenger (cookies), messenger-lite (iOS), messenger-lite-android"
        run_matrix_helper "login" "facebookbot" "!fb" "$fb_flow"
        ;;

    *)
        echo "Usage:"
        echo "  $0 status"
        echo "  $0 list [przemek|marta]"
        echo "  $0 whatsapp [przemek|marta] [qr|phone]"
        echo "  $0 messenger [przemek|marta] [facebook|messenger|messenger-lite|messenger-lite-android]"
        echo "  $0 credentials [przemek|marta]"
        exit 1
        ;;
esac

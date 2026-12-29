"""Private channel & external schedule connectors: Signal (`signal-cli-rest-api`) and iCal/CalDAV calendar.

Security invariants:
- All incoming external text is sanitized via `sanitize_untrusted` before entering LLM prompts (U20).
- Receipt photos stay strictly local (processed only by local Gemma-4-12B `receipt-reading` skill).
- Dry-run mode when SIGNAL_API_URL / CALENDAR_ICS_URL are not configured (or no Signal account is paired).
- Pure stdlib RFC 6455 WebSocket client for real-time `signal-cli-rest-api` (`MODE: json-rpc`) reception.
"""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import json
import logging
import os
import re
import socket
import ssl
import struct
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Iterator, Sequence

from .egress import sanitize_untrusted
from .llm_client import LocalLLMClient

log = logging.getLogger("alfred.connectors")

_WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


def normalize_signal_account_entry(raw: Any) -> dict[str, str]:
    """Normalize one entry from `GET /v1/accounts` (handles both v0.102 dicts and legacy strings)."""
    if isinstance(raw, dict):
        num = str(raw.get("number") or raw.get("account") or "").strip()
        aci = str(raw.get("aci") or raw.get("uuid") or "").strip()
        return {"number": num, "aci": aci}
    s = str(raw or "").strip()
    return {"number": s, "aci": ""}


def normalize_signal_accounts_list(raw_items: Any) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    if not isinstance(raw_items, list):
        return out
    for item in raw_items:
        norm = normalize_signal_account_entry(item)
        if norm["number"]:
            out.append(norm)
    return out


def encode_signal_api_group_id(raw_group_id: str) -> str:
    """Convert raw base64 `internal_id` from Signal envelopes into `signal-cli-rest-api` `group.<b64>` ID."""
    gid = (raw_group_id or "").strip()
    if not gid:
        return ""
    if gid.startswith("group."):
        return gid
    return "group." + base64.b64encode(gid.encode("utf-8")).decode("ascii")


def parse_signal_envelope(
    item: dict[str, Any],
    *,
    own_number: str = "",
    own_aci: str = "",
) -> dict[str, Any] | None:
    """Parse one `signal-cli-rest-api` JSON envelope into a normalized message dict (1:1, Note-to-Self, or Group)."""
    if not isinstance(item, dict):
        return None
    env = item.get("envelope") if isinstance(item.get("envelope"), dict) else item
    if not isinstance(env, dict):
        return None

    own_num_clean = re.sub(r"\D+", "", own_number or "")
    own_aci_clean = (own_aci or "").strip().lower()

    def _matches_own(num: str, uuid_val: str) -> bool:
        if own_aci_clean and uuid_val and uuid_val.strip().lower() == own_aci_clean:
            return True
        nd = re.sub(r"\D+", "", num or "")
        return bool(own_num_clean and nd and nd[-9:] == own_num_clean[-9:])

    # 1. Standard incoming message (`dataMessage`: 1:1 DM from someone else OR Group message from another member)
    dm = env.get("dataMessage")
    if isinstance(dm, dict) and dm:
        text = sanitize_untrusted(str(dm.get("message") or ""))
        attachments = dm.get("attachments") if isinstance(dm.get("attachments"), list) else []
        dm_grp = dm.get("groupInfo") if isinstance(dm.get("groupInfo"), dict) else {}
        if text or attachments:
            src_num = str(env.get("sourceNumber") or env.get("source") or "").strip()
            src_uuid = str(env.get("sourceUuid") or "").strip()
            gid = str(dm_grp.get("groupId") or "").strip()
            return {
                "source": src_num or src_uuid,
                "source_uuid": src_uuid,
                "source_name": sanitize_untrusted(str(env.get("sourceName") or "")).strip(),
                "destination": own_number,
                "destination_uuid": own_aci,
                "timestamp": dm.get("timestamp") or env.get("timestamp"),
                "text": text,
                "attachments": attachments,
                "group_id": gid,
                "group_name": sanitize_untrusted(str(dm_grp.get("groupName") or dm_grp.get("name") or "")).strip(),
                "is_sync_sent": False,
                "is_note_to_self": (not gid) and _matches_own(src_num, src_uuid),
            }

    # 2. Linked-Device sync message (`syncMessage.sentMessage`: Note-to-Self, outgoing DM, or own message in a Group)
    sync_msg = env.get("syncMessage")
    sync_sent = sync_msg.get("sentMessage") if isinstance(sync_msg, dict) else None
    if isinstance(sync_sent, dict) and sync_sent:
        s_text = sanitize_untrusted(str(sync_sent.get("message") or ""))
        s_att = sync_sent.get("attachments") if isinstance(sync_sent.get("attachments"), list) else []
        s_grp = sync_sent.get("groupInfo") if isinstance(sync_sent.get("groupInfo"), dict) else {}
        if s_text or s_att:
            src_num = str(env.get("sourceNumber") or env.get("source") or own_number or "").strip()
            src_uuid = str(env.get("sourceUuid") or own_aci or "").strip()
            dest_num = str(sync_sent.get("destinationNumber") or sync_sent.get("destination") or "").strip()
            dest_uuid = str(sync_sent.get("destinationUuid") or "").strip()
            gid = str(s_grp.get("groupId") or "").strip()
            is_nts = (not gid) and _matches_own(dest_num, dest_uuid)
            return {
                "source": src_num or src_uuid,
                "source_uuid": src_uuid,
                "source_name": sanitize_untrusted(str(env.get("sourceName") or "")).strip(),
                "destination": dest_num or dest_uuid,
                "destination_uuid": dest_uuid,
                "timestamp": sync_sent.get("timestamp") or env.get("timestamp"),
                "text": s_text,
                "attachments": s_att,
                "group_id": gid,
                "group_name": sanitize_untrusted(str(s_grp.get("groupName") or s_grp.get("name") or "")).strip(),
                "is_sync_sent": True,
                "is_note_to_self": is_nts,
            }

    return None


class _StdlibWebSocketClient:
    """Minimal, zero-dependency RFC 6455 WebSocket client for `signal-cli-rest-api` json-rpc `/v1/receive`."""

    def __init__(self, url: str, *, timeout: float = 10.0) -> None:
        self.url = url
        self.timeout = float(timeout)
        self._sock: socket.socket | None = None
        self._buf = bytearray()

    def connect(self) -> None:
        parsed = urllib.parse.urlparse(self.url)
        use_tls = parsed.scheme in ("wss", "https")
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or (443 if use_tls else 80)
        path = parsed.path or "/"
        if parsed.query:
            path += "?" + parsed.query

        raw_sock = socket.create_connection((host, port), timeout=self.timeout)
        if use_tls:
            ctx = ssl.create_default_context()
            raw_sock = ctx.wrap_socket(raw_sock, server_hostname=host)

        key_bytes = base64.b64encode(os.urandom(16)).decode("ascii")
        expected_accept = base64.b64encode(
            hashlib.sha1((key_bytes + _WS_GUID).encode("ascii")).digest()
        ).decode("ascii")

        req = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            f"Upgrade: websocket\r\n"
            f"Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key_bytes}\r\n"
            f"Sec-WebSocket-Version: 13\r\n\r\n"
        ).encode("ascii")
        raw_sock.sendall(req)

        header_buf = bytearray()
        while b"\r\n\r\n" not in header_buf:
            chunk = raw_sock.recv(4096)
            if not chunk:
                raw_sock.close()
                raise ConnectionError("WebSocket handshake closed before response headers")
            header_buf.extend(chunk)
            if len(header_buf) > 32768:
                raw_sock.close()
                raise ConnectionError("WebSocket handshake header too large")

        head_end = header_buf.index(b"\r\n\r\n")
        head_text = header_buf[:head_end].decode("utf-8", errors="replace")
        leftover = bytes(header_buf[head_end + 4 :])
        lines = head_text.splitlines()
        if not lines or "101" not in lines[0]:
            raw_sock.close()
            raise ConnectionError(f"WebSocket upgrade rejected: {lines[0] if lines else 'empty'}")

        hdrs: dict[str, str] = {}
        for ln in lines[1:]:
            if ":" in ln:
                k, v = ln.split(":", 1)
                hdrs[k.strip().lower()] = v.strip()
        if hdrs.get("sec-websocket-accept") != expected_accept:
            raw_sock.close()
            raise ConnectionError("WebSocket Sec-WebSocket-Accept mismatch")

        self._sock = raw_sock
        self._buf = bytearray(leftover)

    def _read_exact(self, n: int) -> bytes:
        assert self._sock is not None
        while len(self._buf) < n:
            chunk = self._sock.recv(max(4096, n - len(self._buf)))
            if not chunk:
                raise EOFError("WebSocket closed by peer")
            self._buf.extend(chunk)
        out = bytes(self._buf[:n])
        del self._buf[:n]
        return out

    def _send_frame(self, opcode: int, payload: bytes = b"") -> None:
        if self._sock is None:
            return
        mask_key = os.urandom(4)
        length = len(payload)
        head = bytearray([0x80 | (opcode & 0x0F)])
        if length < 126:
            head.append(0x80 | length)
        elif length < 65536:
            head.append(0x80 | 126)
            head.extend(struct.pack("!H", length))
        else:
            head.append(0x80 | 127)
            head.extend(struct.pack("!Q", length))
        head.extend(mask_key)
        masked = bytes(b ^ mask_key[i & 3] for i, b in enumerate(payload))
        self._sock.sendall(bytes(head) + masked)

    def recv_text(self, *, timeout: float = 2.0) -> str | None:
        """Read next complete text message; returns None on timeout, raises EOFError on close."""
        if self._sock is None:
            raise ConnectionError("WebSocket not connected")
        self._sock.settimeout(timeout)
        fragments: list[bytes] = []
        frag_opcode: int | None = None
        while True:
            try:
                b1, b2 = self._read_exact(2)
            except socket.timeout:
                if not fragments:
                    return None
                continue
            fin = bool(b1 & 0x80)
            opcode = b1 & 0x0F
            masked = bool(b2 & 0x80)
            length = b2 & 0x7F
            if length == 126:
                length = struct.unpack("!H", self._read_exact(2))[0]
            elif length == 127:
                length = struct.unpack("!Q", self._read_exact(8))[0]
            mask_key = self._read_exact(4) if masked else b""
            payload = self._read_exact(length) if length > 0 else b""
            if masked and payload:
                payload = bytes(b ^ mask_key[i & 3] for i, b in enumerate(payload))

            if opcode == 0x8:  # CLOSE
                try:
                    self._send_frame(0x8, b"")
                except Exception:
                    pass
                raise EOFError("WebSocket closed by server")
            if opcode == 0x9:  # PING -> reply PONG
                try:
                    self._send_frame(0xA, payload)
                except Exception:
                    pass
                continue
            if opcode == 0xA:  # PONG
                continue
            if opcode in (0x1, 0x2):
                frag_opcode = opcode
                fragments = [payload]
            elif opcode == 0x0:
                fragments.append(payload)
            if fin and frag_opcode is not None:
                data = b"".join(fragments)
                return data.decode("utf-8", errors="replace")

    def close(self) -> None:
        if self._sock is not None:
            try:
                self._send_frame(0x8, b"")
            except Exception:
                pass
            try:
                self._sock.close()
            except Exception:
                pass
            self._sock = None


@dataclass
class SignalConnector:
    """REST + WebSocket client for local `signal-cli-rest-api` (1:1 private + Note-to-Self + Group chat)."""

    base_url: str = ""
    sender_number: str = ""
    timeout: int = 15
    dry_run: bool = False
    auto_discover: bool = True
    _explicit_dry_run: bool = field(default=False, init=False, repr=False)
    _discovered_aci: str = field(default="", init=False, repr=False)
    _last_discover_ts: float = field(default=0.0, init=False, repr=False)
    _groups_cache: list[dict[str, Any]] = field(default_factory=list, init=False, repr=False)
    _groups_cache_ts: float = field(default=0.0, init=False, repr=False)
    _contacts_cache: list[dict[str, Any]] = field(default_factory=list, init=False, repr=False)
    _contacts_cache_ts: float = field(default=0.0, init=False, repr=False)
    _mode_cache: str = field(default="", init=False, repr=False)

    def __post_init__(self) -> None:
        self._explicit_dry_run = bool(self.dry_run)
        if not self.base_url:
            self.base_url = os.environ.get("SIGNAL_API_URL", "").rstrip("/")
        if not self.sender_number:
            self.sender_number = os.environ.get("SIGNAL_SENDER_NUMBER", "").strip()
        if not self.base_url:
            self.dry_run = True
        elif not self.sender_number:
            # Stay dry_run until a paired account is discovered from /v1/accounts (lazy auto-discovery)
            self.dry_run = True

    def list_accounts(self) -> list[dict[str, str]]:
        if not self.base_url or self._explicit_dry_run:
            return []
        try:
            with urllib.request.urlopen(f"{self.base_url}/v1/accounts", timeout=min(self.timeout, 8)) as resp:
                raw = json.loads(resp.read().decode("utf-8"))
            return normalize_signal_accounts_list(raw)
        except Exception as exc:
            log.debug("Signal /v1/accounts probe failed: %s", exc)
            return []

    def get_about(self) -> dict[str, Any]:
        if not self.base_url or self._explicit_dry_run:
            return {}
        try:
            with urllib.request.urlopen(f"{self.base_url}/v1/about", timeout=min(self.timeout, 6)) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                if isinstance(data, dict):
                    self._mode_cache = str(data.get("mode") or "")
                    return data
        except Exception as exc:
            log.debug("Signal /v1/about probe failed: %s", exc)
        return {}

    def ensure_sender_number(self, *, force: bool = False) -> str:
        """Auto-discover the paired Signal account number & ACI from `/v1/accounts` when SIGNAL_SENDER_NUMBER is empty."""
        if self._explicit_dry_run or not self.base_url:
            return self.sender_number
        now = time.monotonic()
        if self.sender_number and (not force) and (self._discovered_aci or (now - self._last_discover_ts) < 60.0):
            self.dry_run = False
            return self.sender_number
        if not self.auto_discover:
            return self.sender_number
        if not force and (now - self._last_discover_ts) < 15.0:
            return self.sender_number
        self._last_discover_ts = now
        accounts = self.list_accounts()
        if not accounts:
            return self.sender_number
        if self.sender_number:
            for a in accounts:
                if a["number"] == self.sender_number:
                    self._discovered_aci = a.get("aci", "")
                    self.dry_run = False
                    return self.sender_number
        first = accounts[0]
        if first.get("number"):
            if not self.sender_number:
                self.sender_number = first["number"]
                log.info("Auto-discovered paired Signal account: %s", self.sender_number)
            self._discovered_aci = first.get("aci", "")
            self.dry_run = False
        return self.sender_number

    @property
    def account_aci(self) -> str:
        return self._discovered_aci

    def list_groups(self, *, force_refresh: bool = False) -> list[dict[str, Any]]:
        """List Signal groups joined by the paired account (cached 45s)."""
        num = self.ensure_sender_number()
        if self.dry_run or not num:
            return []
        now = time.monotonic()
        if not force_refresh and self._groups_cache and (now - self._groups_cache_ts) < 45.0:
            return list(self._groups_cache)
        qnum = urllib.parse.quote(num, safe="")
        req = urllib.request.Request(f"{self.base_url}/v1/groups/{qnum}", method="GET")
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            raw = json.loads(resp.read().decode("utf-8"))
        out: list[dict[str, Any]] = []
        for g in raw or []:
            if not isinstance(g, dict):
                continue
            out.append(
                {
                    "id": str(g.get("id") or ""),
                    "internal_id": str(g.get("internal_id") or ""),
                    "name": sanitize_untrusted(str(g.get("name") or "")).strip() or "(grupa bez nazwy)",
                    "description": sanitize_untrusted(str(g.get("description") or "")).strip(),
                    "members": [str(m) for m in (g.get("members") or []) if m],
                    "admins": [str(a) for a in (g.get("admins") or []) if a],
                    "blocked": bool(g.get("blocked", False)),
                    "member": bool(g.get("member", True)),
                }
            )
        self._groups_cache = out
        self._groups_cache_ts = now
        return list(out)

    def list_contacts(self, *, force_refresh: bool = False) -> list[dict[str, Any]]:
        """List Signal 1:1 contacts known to the paired account (cached 45s)."""
        num = self.ensure_sender_number()
        if self.dry_run or not num:
            return []
        now = time.monotonic()
        if not force_refresh and self._contacts_cache and (now - self._contacts_cache_ts) < 45.0:
            return list(self._contacts_cache)
        qnum = urllib.parse.quote(num, safe="")
        req = urllib.request.Request(f"{self.base_url}/v1/contacts/{qnum}", method="GET")
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            raw = json.loads(resp.read().decode("utf-8"))
        out: list[dict[str, Any]] = []
        for c in raw or []:
            if not isinstance(c, dict):
                continue
            phone = str(c.get("number") or "").strip()
            uid = str(c.get("uuid") or "").strip()
            if not phone and not uid:
                continue
            prof = c.get("profile") if isinstance(c.get("profile"), dict) else {}
            given = str(prof.get("given_name") or "").strip()
            family = str(prof.get("family_name") or "").strip()
            prof_full = " ".join(p for p in (given, family) if p).strip()
            raw_name = (
                str(c.get("name") or "").strip()
                or str(c.get("profile_name") or "").strip()
                or prof_full
                or str(c.get("username") or "").strip()
                or phone
                or uid
            )
            out.append(
                {
                    "number": phone,
                    "uuid": uid,
                    "name": sanitize_untrusted(raw_name).strip(),
                    "profile_name": sanitize_untrusted(str(c.get("profile_name") or prof_full)).strip(),
                    "username": sanitize_untrusted(str(c.get("username") or "")).strip(),
                    "blocked": bool(c.get("blocked", False)),
                }
            )
        self._contacts_cache = out
        self._contacts_cache_ts = now
        return list(out)

    def resolve_send_group_id(self, raw_group_id: str) -> str:
        """Resolve an envelope `groupId` (`internal_id`) to the `group.<b64>` ID accepted by `POST /v2/send`."""
        gid = (raw_group_id or "").strip()
        if not gid:
            return ""
        if gid.startswith("group."):
            return gid
        try:
            for g in self.list_groups():
                if g.get("internal_id") == gid or g.get("id") == gid:
                    if g.get("id"):
                        return str(g["id"])
        except Exception:
            pass
        return encode_signal_api_group_id(gid)

    def create_group(
        self,
        name: str,
        members: Sequence[str],
        *,
        description: str = "",
    ) -> dict[str, Any]:
        """Create a new Signal group (e.g. 'Dom (Alfred)') with the given phone numbers."""
        num = self.ensure_sender_number()
        if self.dry_run or not num:
            return {"status": "dry_run", "name": name, "members": list(members)}
        clean_name = (name or "").strip()
        if not clean_name:
            raise ValueError("Nazwa grupy Signal nie może być pusta")
        clean_members = [str(m).strip() for m in (members or ()) if str(m).strip()]
        if not clean_members:
            raise ValueError("Podaj przynajmniej jednego członka grupy (np. numer Marty +48...)")
        qnum = urllib.parse.quote(num, safe="")
        payload: dict[str, Any] = {
            "name": clean_name,
            "members": clean_members,
            "permissions": {
                "add_members": "every-member",
                "edit_group": "every-member",
                "send_messages": "every-member",
            },
        }
        if description.strip():
            payload["description"] = description.strip()
        req = urllib.request.Request(
            f"{self.base_url}/v1/groups/{qnum}",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            body_raw = resp.read().decode("utf-8", errors="replace").strip()
            parsed = json.loads(body_raw) if body_raw.startswith("{") else {"raw": body_raw}
        self._groups_cache_ts = 0.0  # invalidate cache
        return {"status": "ok", "id": parsed.get("id") or "", "name": clean_name, "members": clean_members, **parsed}

    def send_message(
        self,
        recipient: str,
        message: str,
        *,
        is_group: bool = False,
        quote_timestamp: int | None = None,
        quote_author: str | None = None,
        edit_timestamp: int | None = None,
    ) -> dict[str, Any]:
        """Send (or edit in-place via `edit_timestamp`) a 1:1, Note-to-Self, or Signal group message via `/v2/send`."""
        num = self.ensure_sender_number()
        target = (recipient or "").strip()
        if is_group or (target and not target.startswith("+") and not target.startswith("group.") and len(target) >= 24):
            target = self.resolve_send_group_id(target)
        payload: dict[str, Any] = {
            "message": message,
            "number": num,
            "recipients": [target],
        }
        if edit_timestamp is not None:
            payload["edit_timestamp"] = int(edit_timestamp)
        if quote_timestamp is not None and quote_author:
            payload["quote_timestamp"] = int(quote_timestamp)
            payload["quote_author"] = str(quote_author)
        if self.dry_run or not num:
            return {"status": "dry_run", "recipient": target, "message": message, "edited": bool(edit_timestamp)}
        req = urllib.request.Request(
            f"{self.base_url}/v2/send",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            body_raw = resp.read().decode("utf-8", errors="replace").strip()
            ts_val: int | None = None
            try:
                j = json.loads(body_raw) if body_raw else {}
                if isinstance(j, dict) and j.get("timestamp") is not None:
                    ts_val = int(str(j["timestamp"]))
            except Exception:
                pass
            return {
                "status": "ok",
                "http": resp.status,
                "recipient": target,
                "timestamp": ts_val,
                "edited": bool(edit_timestamp),
            }

    def download_attachment(self, attachment_id: str, *, max_bytes: int = 12 * 1024 * 1024) -> bytes:
        """Download a Signal voice-note or image attachment locally from `signal-api`."""
        aid = (attachment_id or "").strip()
        if not aid or self.dry_run:
            raise FileNotFoundError("Brak ID załącznika Signal")
        url = f"{self.base_url}/v1/attachments/{urllib.parse.quote(aid, safe='')}"
        with urllib.request.urlopen(url, timeout=self.timeout) as resp:
            data = resp.read(max_bytes + 1)
            if len(data) > max_bytes:
                raise ValueError("Załącznik Signal przekracza limit rozmiaru")
            return data

    def _ws_receive_url(self, number: str) -> str:
        ws_base = re.sub(r"^http://", "ws://", self.base_url)
        ws_base = re.sub(r"^https://", "wss://", ws_base)
        return f"{ws_base}/v1/receive/{urllib.parse.quote(number, safe='')}"

    def _receive_via_ws_drain(self, number: str, *, drain_timeout: float = 1.5, max_items: int = 60) -> list[dict[str, Any]]:
        """Briefly open a WebSocket to `/v1/receive/<number>` and drain any queued envelopes."""
        ws = _StdlibWebSocketClient(self._ws_receive_url(number), timeout=min(self.timeout, 8))
        out: list[dict[str, Any]] = []
        try:
            ws.connect()
            for _ in range(max_items):
                raw_txt = ws.recv_text(timeout=drain_timeout)
                if raw_txt is None:
                    break
                try:
                    parsed = json.loads(raw_txt)
                except ValueError:
                    continue
                msg = parse_signal_envelope(parsed, own_number=number, own_aci=self._discovered_aci)
                if msg is not None:
                    out.append(msg)
                drain_timeout = 0.25  # fast drain after first frame
        except EOFError:
            pass
        finally:
            ws.close()
        return out

    def receive_messages(self, *, ws_timeout: float = 1.5) -> list[dict[str, Any]]:
        """Poll incoming Signal messages (supports both REST normal/native mode AND json-rpc WebSocket mode)."""
        num = self.ensure_sender_number()
        if self.dry_run or not num:
            return []
        if self._mode_cache == "json-rpc":
            return self._receive_via_ws_drain(num, drain_timeout=ws_timeout)
        qnum = urllib.parse.quote(num, safe="")
        req = urllib.request.Request(f"{self.base_url}/v1/receive/{qnum}", method="GET")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body_err = ""
            try:
                body_err = exc.read().decode("utf-8", errors="replace")
            except Exception:
                pass
            if exc.code == 400 and "websocket" in body_err.lower():
                self._mode_cache = "json-rpc"
                return self._receive_via_ws_drain(num, drain_timeout=ws_timeout)
            raise
        out: list[dict[str, Any]] = []
        for item in raw or []:
            msg = parse_signal_envelope(item, own_number=num, own_aci=self._discovered_aci)
            if msg is not None:
                out.append(msg)
        return out

    def iter_messages_ws(
        self,
        *,
        stop_event: threading.Event | None = None,
        read_timeout: float = 2.0,
    ) -> Iterator[dict[str, Any]]:
        """Stream real-time incoming Signal messages over a persistent WebSocket (`MODE: json-rpc`)."""
        num = self.ensure_sender_number()
        if self.dry_run or not num:
            return
        ws = _StdlibWebSocketClient(self._ws_receive_url(num), timeout=min(self.timeout, 10))
        ws.connect()
        try:
            while stop_event is None or not stop_event.is_set():
                raw_txt = ws.recv_text(timeout=read_timeout)
                if raw_txt is None:
                    continue
                try:
                    parsed = json.loads(raw_txt)
                except ValueError:
                    continue
                msg = parse_signal_envelope(parsed, own_number=num, own_aci=self._discovered_aci)
                if msg is not None:
                    yield msg
        finally:
            ws.close()

    @staticmethod
    def normalize_receipt_unit(
        raw_unit: Any,
        *,
        quantity: float | int | None = None,
        name: str = "",
        unit_price: float | None = None,
        amount: float | None = None,
    ) -> str:
        """Canonical Polish unit label for receipt items (`szt.`, `kg`, `g`, `l`, `ml`, `opak.`, `m`)."""
        u = str(raw_unit or "").strip().lower().rstrip(".")
        unit_map = {
            "szt": "szt.",
            "sztuk": "szt.",
            "sztuka": "szt.",
            "sztuki": "szt.",
            "pcs": "szt.",
            "pc": "szt.",
            "ea": "szt.",
            "x": "szt.",
            "kg": "kg",
            "kilogram": "kg",
            "g": "g",
            "gr": "g",
            "gram": "g",
            "dag": "dag",
            "dkg": "dag",
            "l": "l",
            "ltr": "l",
            "litr": "l",
            "ml": "ml",
            "op": "opak.",
            "opak": "opak.",
            "opakowanie": "opak.",
            "pacz": "opak.",
            "paczka": "opak.",
            "m": "m",
            "mb": "m",
            "m2": "m²",
        }
        if u in unit_map:
            return unit_map[u]
        if u and len(u) <= 8:
            return u

        nm_low = str(name or "").lower()
        is_fractional = quantity is not None and abs(float(quantity) - round(float(quantity))) > 1e-6
        if is_fractional:
            if re.search(r"\b(pb\s*95|pb\s*98|on\b|diesel|lpg|benzyna|paliwo|verva|v-power|e10|e5)\b", nm_low):
                return "l"
            if re.search(r"\b(mb|metr|przewód|kabel|rura|listwa|tkanina)\b", nm_low):
                return "m"
            return "kg"

        if re.search(r"\b(luz|luzem|na\s+wag[ęe]|/\s*kg)\b", nm_low):
            if quantity is not None and unit_price is not None and amount is not None and unit_price > 0:
                if abs(float(quantity) * unit_price - amount) <= 0.15 or float(quantity) != 1.0:
                    return "kg"
            elif quantity is not None and float(quantity) != 1.0:
                return "kg"

        if re.search(r"\b(pb\s*95|pb\s*98|on\b|diesel|lpg|benzyna|paliwo|verva|v-power)\b", nm_low):
            return "l"
        return "szt."

    @staticmethod
    def format_receipt_qty(quantity: float | int | None, unit: str = "") -> str:
        """Format Polish quantity/weight string like `12 szt.`, `0,664 kg`, `1,1 kg`."""
        if quantity is None:
            return ""
        qf = float(quantity)
        if abs(qf - round(qf)) <= 1e-6:
            q_str = str(int(round(qf)))
        else:
            q_str = f"{qf:.3f}".rstrip("0").rstrip(".").replace(".", ",")
        u = str(unit or "").strip()
        return f"{q_str} {u}".strip()

    @staticmethod
    def normalize_receipt_item(it: Any) -> dict[str, Any] | None:
        """Normalize a single receipt line item preserving 3-decimal weights, quantities, units, and discounts."""
        def _parse_money(val: Any) -> float | None:
            if val is None or isinstance(val, bool):
                return None
            if isinstance(val, (int, float)):
                return round(float(val), 2)
            s = re.sub(r"(?:pln|zł|zl|eur|usd|€|\$|\s|\u00a0)", "", str(val or "").strip(), flags=re.IGNORECASE)
            if "," in s and "." in s:
                s = s.replace(".", "").replace(",", ".") if s.rfind(",") > s.rfind(".") else s.replace(",", "")
            elif "," in s:
                s = s.replace(",", ".")
            m = re.search(r"-?\d+(?:\.\d+)?", s)
            if not m:
                return None
            try:
                return round(float(m.group(0)), 2)
            except ValueError:
                return None

        def _parse_qty_and_unit(val: Any) -> tuple[float | int | None, str]:
            if val is None or isinstance(val, bool):
                return None, ""
            if isinstance(val, int):
                return val, ""
            if isinstance(val, float):
                r3 = round(val, 3)
                return (int(round(r3)) if abs(r3 - round(r3)) <= 1e-6 else r3), ""
            raw_s = str(val or "").strip()
            if not raw_s:
                return None, ""
            m_q = re.search(r"(-?\d+(?:[.,]\d+)?)\s*([a-zA-ZąćęłńóśźżĄĆĘŁŃÓŚŹŻ.²]*)", raw_s)
            if not m_q:
                return None, ""
            try:
                num = round(float(m_q.group(1).replace(",", ".")), 3)
            except ValueError:
                return None, ""
            q_val: float | int = int(round(num)) if abs(num - round(num)) <= 1e-6 else num
            inline_u = (m_q.group(2) or "").strip()
            return q_val, inline_u

        if isinstance(it, dict):
            nm = str(it.get("raw_name") or it.get("name") or "").strip()
            amt_v = _parse_money(it.get("amount") if it.get("amount") is not None else it.get("price"))
            raw_qty_field = next(
                (it.get(k) for k in ("quantity", "qty", "weight", "count", "ilosc", "waga") if it.get(k) is not None),
                None,
            )
            qty_v, inline_unit = _parse_qty_and_unit(raw_qty_field)
            raw_unit_field = next(
                (it.get(k) for k in ("unit", "jm", "uom", "jednostka") if it.get(k) not in (None, "")),
                "",
            ) or inline_unit
            up_v = _parse_money(it.get("unit_price") if it.get("unit_price") is not None else it.get("cena_jedn"))
            disc_raw = _parse_money(it.get("discount") if it.get("discount") is not None else it.get("rabat"))
            disc_v = abs(disc_raw) if disc_raw is not None else 0.0

            # Mathematically recover missing/defaulted quantity when unit_price and amount clearly disagree
            if up_v is not None and up_v > 0 and amt_v is not None and amt_v > 0:
                gross = round(amt_v + disc_v, 2)
                ratio = gross / up_v
                if qty_v is None or qty_v <= 0:
                    if 0.001 <= ratio <= 500.0:
                        r_int = round(ratio)
                        if r_int >= 1 and abs(ratio - r_int) <= 0.02:
                            qty_v = int(r_int)
                        else:
                            qty_v = round(ratio, 3)
                elif float(qty_v) == 1.0 and abs(gross - up_v) > 0.05 and 0.005 <= ratio <= 500.0:
                    # Common OCR slip: model leaves quantity=1 despite "2 * 2.09 = 4.18" or "0.664 * 4.49 = 2.98"
                    r_int = round(ratio)
                    if r_int >= 2 and abs(r_int * up_v - gross) <= 0.03:
                        qty_v = int(r_int)
                    elif ratio < 0.99 or (re.search(r"\b(luz|luzem|kg|waga)\b", nm, re.IGNORECASE) and abs(ratio - 1.0) > 0.02):
                        if abs(round(ratio, 3) * up_v - gross) <= 0.03:
                            qty_v = round(ratio, 3)

            if qty_v is None or qty_v <= 0:
                qty_v = 1

            unit_v = SignalConnector.normalize_receipt_unit(
                raw_unit_field,
                quantity=qty_v,
                name=nm,
                unit_price=up_v,
                amount=amt_v,
            )
            qty_disp = SignalConnector.format_receipt_qty(qty_v, unit_v)

            if not nm and amt_v is None:
                return None
            from .purchase_categories import (  # noqa: PLC0415
                classify_purchase_item,
                get_purchase_category_meta,
                normalize_purchase_category,
            )

            raw_ic = str(it.get("item_category") or it.get("category") or "").strip()
            manual_ic = normalize_purchase_category(raw_ic)
            eff_ic = manual_ic or classify_purchase_item(nm or "Pozycja")
            ic_meta = get_purchase_category_meta(eff_ic)
            return {
                "name": nm or "Pozycja",
                "raw_name": nm or "Pozycja",
                "quantity": qty_v,
                "unit": unit_v,
                "quantity_display": qty_disp,
                "unit_price": up_v,
                "discount": disc_v,
                "amount": amt_v,
                "price": amt_v,
                "vat_rate": it.get("vat_rate"),
                "item_category": manual_ic or None,
                "effective_category": eff_ic,
                "category_label": ic_meta["label"],
                "category_icon": ic_meta["icon"],
                "category_group": ic_meta["group"],
                "category_color": ic_meta["color"],
            }

        txt = str(it or "").strip()
        if txt:
            from .purchase_categories import classify_purchase_item, get_purchase_category_meta  # noqa: PLC0415

            eff_ic = classify_purchase_item(txt)
            ic_meta = get_purchase_category_meta(eff_ic)
            return {
                "name": txt,
                "raw_name": txt,
                "quantity": 1,
                "unit": "szt.",
                "quantity_display": "1 szt.",
                "unit_price": None,
                "discount": 0.0,
                "amount": None,
                "price": None,
                "vat_rate": None,
                "item_category": None,
                "effective_category": eff_ic,
                "category_label": ic_meta["label"],
                "category_icon": ic_meta["icon"],
                "category_group": ic_meta["group"],
                "category_color": ic_meta["color"],
            }
        return None

    @staticmethod
    def format_receipt_item_compact(it: Any, currency: str = "PLN") -> str:
        """Compact human-readable Polish line item with quantity/weight, e.g. `Mleko (12 szt., 23,88 zł)`."""
        norm = SignalConnector.normalize_receipt_item(it)
        if not norm:
            return ""
        nm = norm["name"]
        qty_disp = norm.get("quantity_display") or SignalConnector.format_receipt_qty(norm.get("quantity"), norm.get("unit") or "")
        pr = norm.get("amount") if norm.get("amount") is not None else norm.get("price")
        cur_s = "zł" if str(currency or "PLN").upper() == "PLN" else str(currency or "PLN").upper()
        parts: list[str] = []
        if qty_disp:
            parts.append(qty_disp)
        if pr is not None:
            parts.append(f"{float(pr):.2f}".replace(".", ",") + f" {cur_s}")
        return f"{nm} ({', '.join(parts)})" if parts else nm

    @staticmethod
    def normalize_receipt_ocr(raw_resp: Any) -> dict[str, Any]:
        """Extract & normalize structured receipt JSON from Gemma-4-12B or Gemini Vision response.

        Supports both `prompts/skills/receipt-reading/SKILL.md` schema (`merchant`, `purchased_at`,
        `total`, `payment_method`, `items[].raw_name` / `quantity` / `unit` / `unit_price` / `discount` / `amount`)
        and legacy/mock keys (`store`, `date`, `total_amount`, `items[].name` / `price` / `qty`).
        """
        data: dict[str, Any] | None = None
        if isinstance(raw_resp, dict):
            if "choices" in raw_resp and isinstance(raw_resp.get("choices"), list) and raw_resp["choices"]:
                msg = raw_resp["choices"][0].get("message") or {}
                content = str(msg.get("content") or "").strip()
                if content:
                    # Strip markdown code fences if present
                    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", content, flags=re.IGNORECASE | re.DOTALL).strip()
                    try:
                        parsed_obj = json.loads(cleaned)
                        if isinstance(parsed_obj, dict):
                            data = parsed_obj
                    except ValueError:
                        m = re.search(r"\{.*\}", cleaned, flags=re.DOTALL)
                        if m:
                            try:
                                parsed_obj = json.loads(m.group(0))
                                if isinstance(parsed_obj, dict):
                                    data = parsed_obj
                            except ValueError:
                                data = None
            else:
                data = dict(raw_resp)
        elif isinstance(raw_resp, str) and raw_resp.strip():
            cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw_resp.strip(), flags=re.IGNORECASE | re.DOTALL).strip()
            try:
                parsed_obj = json.loads(cleaned)
                if isinstance(parsed_obj, dict):
                    data = parsed_obj
            except ValueError:
                data = None

        if not isinstance(data, dict) or not data:
            return {}

        def _parse_num(val: Any) -> float | None:
            if val is None or isinstance(val, bool):
                return None
            if isinstance(val, (int, float)):
                return round(float(val), 2)
            s = re.sub(r"(?:pln|zł|zl|eur|usd|€|\$|\s|\u00a0)", "", str(val or "").strip(), flags=re.IGNORECASE)
            if "," in s and "." in s:
                s = s.replace(".", "").replace(",", ".") if s.rfind(",") > s.rfind(".") else s.replace(",", "")
            elif "," in s:
                s = s.replace(",", ".")
            m = re.search(r"-?\d+(?:\.\d+)?", s)
            if not m:
                return None
            try:
                return round(float(m.group(0)), 2)
            except ValueError:
                return None

        merchant = str(data.get("merchant") or data.get("store") or data.get("shop") or data.get("vendor") or "").strip()
        purchased_at = str(data.get("purchased_at") or data.get("date") or "").strip()
        date_iso = ""
        if purchased_at:
            m_iso = re.search(r"(\d{4})-(\d{2})-(\d{2})", purchased_at)
            if m_iso:
                date_iso = f"{m_iso.group(1)}-{m_iso.group(2)}-{m_iso.group(3)}"
            else:
                m_pl = re.search(r"(\d{1,2})[./-](\d{1,2})[./-](\d{4})", purchased_at)
                if m_pl:
                    date_iso = f"{int(m_pl.group(3)):04d}-{int(m_pl.group(2)):02d}-{int(m_pl.group(1)):02d}"

        raw_items = data.get("items") or []
        norm_items: list[dict[str, Any]] = []
        items_sum = 0.0
        has_item_prices = False
        if isinstance(raw_items, list):
            for it in raw_items:
                norm_it = SignalConnector.normalize_receipt_item(it)
                if norm_it is None:
                    continue
                if norm_it.get("amount") is not None:
                    items_sum = round(items_sum + float(norm_it["amount"]), 2)
                    has_item_prices = True
                norm_items.append(norm_it)

        total = _parse_num(
            data.get("total")
            if data.get("total") is not None
            else (data.get("total_amount") if data.get("total_amount") is not None else data.get("sum"))
        )
        if (total is None or total <= 0) and has_item_prices and items_sum > 0:
            total = round(items_sum, 2)

        currency = str(data.get("currency") or "PLN").strip().upper()[:8] or "PLN"
        payment_method = str(data.get("payment_method") or "").strip().lower() or None
        raw_cat = str(data.get("category") or "").strip().lower() or None
        raw_ben = str(data.get("suggested_beneficiary") or data.get("beneficiary") or "").strip().lower() or None
        explicit_is_receipt = data.get("is_receipt")
        needs_review = bool(total is not None and has_item_prices and abs(items_sum - total) > 0.05)
        if explicit_is_receipt is False:
            is_valid_receipt = False
        else:
            is_valid_receipt = bool(
                total is not None
                and total > 0
                and (bool(merchant) or bool(norm_items) or bool(payment_method) or bool(date_iso))
            )

        out = {
            "merchant": merchant,
            "store": merchant,
            "purchased_at": purchased_at or None,
            "date": date_iso or None,
            "total": total,
            "currency": currency,
            "payment_method": payment_method,
            "category": raw_cat,
            "suggested_beneficiary": raw_ben,
            "document_type": str(data.get("document_type") or "").strip().lower() or None,
            "expense_section": str(data.get("expense_section") or "").strip().lower() or None,
            "document_number": str(data.get("document_number") or data.get("invoice_number") or "").strip()[:80] or None,
            "due_date": str(data.get("due_date") or "").strip()[:10] or None,
            "is_recurring_hint": bool(data.get("is_recurring_hint", False)),
            "suggested_cadence": str(data.get("suggested_cadence") or "").strip().lower() or None,
            "vehicle_expense_type": str(data.get("vehicle_expense_type") or "").strip().lower() or None,
            "fuel_liters": _parse_num(data.get("fuel_liters")) if data.get("fuel_liters") not in (None, "") else None,
            "odometer_km": int(_parse_num(data.get("odometer_km"))) if _parse_num(data.get("odometer_km")) else None,
            "license_plate": str(data.get("license_plate") or "").strip().upper()[:24] or None,
            "vehicle_hint": str(data.get("vehicle_hint") or "").strip()[:80] or None,
            "valid_until": str(data.get("valid_until") or "").strip()[:10] or None,
            "items": norm_items,
            "items_sum": round(items_sum, 2) if has_item_prices else None,
            "needs_review": needs_review,
            "is_valid_receipt": is_valid_receipt,
        }
        if data.get("ocr_backend"):
            out["ocr_backend"] = str(data["ocr_backend"])
        if data.get("ocr_model"):
            out["ocr_model"] = str(data["ocr_model"])
        return out

    @staticmethod
    def parse_receipt_locally(local_llm: LocalLLMClient, image_b64: str, *, mime: str = "image/jpeg") -> dict[str, Any]:
        """Process a receipt photo strictly locally via Gemma-4-12B `receipt-reading` skill and normalize JSON."""
        raw = local_llm.run_skill(
            "receipt-reading",
            {},
            image_data_url=f"data:{mime};base64,{image_b64}",
        )
        out = SignalConnector.normalize_receipt_ocr(raw)
        if out:
            out.setdefault("ocr_backend", "local_gemma")
            out.setdefault("ocr_model", "gemma-4-12b")
        return out

    @staticmethod
    def parse_receipt_with_gemini(
        gemini_client: Any,
        image_b64: str,
        *,
        mime: str = "image/jpeg",
        model: str | None = None,
    ) -> dict[str, Any]:
        """Process a receipt, invoice, payment confirmation, utility bill, or vehicle document via Gemini Vision (image or PDF)."""
        system_prompt = (
            "Jesteś precyzyjnym systemem OCR i automatycznej kategoryzacji polskich dokumentów finansowych dla asystenta domowego Alfred "
            "(paragony, faktury VAT/imienne, potwierdzenia płatności/przelewu/BLIK, rachunki za media/czynsz/subskrypcje, "
            "paragony za paliwo, faktury z warsztatu/ASO/wulkanizacji/SKP oraz polisy OC/AC dla samochodów i motocykli). "
            "Zwracasz wyłącznie poprawny obiekt JSON bez żadnego dodatkowego komentarza. "
            "Jeśli plik NIE jest dokumentem finansowym (np. zwykłe zdjęcie rodzinne lub krajobraz), "
            "ustaw is_receipt=false, total=null, merchant=null i items=[]. "
            "Kwoty i ilości zapisuj jako liczby dziesiętne z kropką (np. kwota 145.50, waga 0.664, sztuki 12, paliwo 42.35). "
            "ZAWSZE dokładnie odczytuj liczbę sztuk lub wagę/objętość z linii typu '12 * 3,99', '2 x 2,99', '0,664 kg x 4,49', '43,25 l x 6,49' — "
            "dla wagi/paliwa zachowuj do 3 miejsc po przecinku, dla sztuk liczbę całkowitą. "
            "Rabat pod pozycją (np. 'RABAT -24,00') zapisz jako dodatnią liczbę w 'discount' (24.0), a w 'amount' wpisz kwotę końcową po rabacie. "
            "Rozpoznaj sekcję wydatku (`expense_section`): 'vehicles' dla paliwa/serwisu/części/opon/myjni/przeglądu/polisy OC/AC auta lub motocykla, "
            "'bills' dla rachunków za media/czynszu/podatków/przedszkola/internetu/telefonu/subskrypcji/opłat stałych i jednorazowych, "
            "'purchases' dla zakupów spożywczych, sklepów, restauracji, aptek, ubrań, elektroniki i pozostałych wydatków. "
            "Niczego nie zgaduj."
        )
        user_prompt = (
            "Odczytaj dokument finansowy (paragon / faktura / potwierdzenie płatności / rachunek / polisa / serwis pojazdu) i zwróć JSON: "
            '{"is_receipt": true/false, '
            '"document_type": "receipt"|"invoice"|"payment_confirmation"|"bill"|"policy"|"vehicle_service"|"other", '
            '"expense_section": "purchases"|"bills"|"vehicles", '
            '"merchant": nazwa sklepu/sprzedawcy/odbiorcy/ubezpieczyciela lub null, '
            '"purchased_at": "YYYY-MM-DDTHH:MM" lub "YYYY-MM-DD" (data zakupu/wystawienia/przelewu) lub null, '
            '"due_date": "YYYY-MM-DD" (termin płatności z faktury/rachunku) lub null, '
            '"document_number": numer faktury/polisy/dokumentu lub null, '
            '"total": końcowa kwota do zapłaty (liczba) lub null, '
            '"currency": "PLN" (lub inna waluta), '
            '"payment_method": "card"|"cash"|"blik"|"transfer"|null, '
            '"category": jedna z ["spożywcze","dom i rachunki","przedszkole i dziecko","zdrowie","transport i auto","rozrywka i wyjścia","ubrania","subskrypcje","inne"], '
            '"is_recurring_hint": true jeśli to rachunek cykliczny/abonament/polisa roczna, inaczej false, '
            '"suggested_cadence": "monthly"|"quarterly"|"yearly"|"once"|null, '
            '"vehicle_expense_type": jeśli dotyczy auta/motocykla jedna z ["fuel","service","insurance","inspection","tires","parts","wash","tolls","tax_fees","other"], inaczej null, '
            '"fuel_liters": ilość litrów paliwa (liczba) lub null, '
            '"odometer_km": przebieg w km jeśli podany na fakturze/SKP (liczba całkowita) lub null, '
            '"license_plate": numer rejestracyjny pojazdu jeśli widoczny na dokumencie lub null, '
            '"vehicle_hint": marka/model pojazdu jeśli widoczne na dokumencie lub null, '
            '"valid_until": "YYYY-MM-DD" data ważności polisy OC/AC lub badania technicznego jeśli widoczna, inaczej null, '
            '"items": [{"raw_name": nazwa pozycji, "quantity": dokładna liczba sztuk lub waga/objętość, '
            '"unit": "szt"|"kg"|"g"|"l"|"ml"|"opak"|"m"|null, "unit_price": cena jednostkowa lub null, '
            '"discount": rabat jako liczba dodatnia (0 gdy brak), "amount": kwota końcowa po rabacie, "vat_rate": litera VAT lub null}]}.'
        )
        parsed_raw, used_model = gemini_client.generate_json_with_image(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            image_b64=image_b64,
            mime=mime,
            purpose="receipt_ocr",
            data_classes={"receipt_ocr_opted_in"},
            model=(model or "").strip() or None,
            temperature=0.0,
            max_output_tokens=3072,
        )
        out = SignalConnector.normalize_receipt_ocr(parsed_raw)
        if out:
            out["ocr_backend"] = "gemini"
            out["ocr_model"] = used_model
        return out

    @staticmethod
    def parse_receipt_auto(
        *,
        image_b64: str,
        mime: str = "image/jpeg",
        local_llm: LocalLLMClient | None = None,
        gemini_client: Any = None,
        engine: str | None = None,
        gemini_model: str | None = None,
        scope: str = "HOUSEHOLD",
        redis_client: Any = None,
    ) -> dict[str, Any]:
        """Parse a receipt using the configured OCR policy (Gemini Vision and/or local Gemma-4-12B fallback)."""
        cfg = load_receipt_ocr_config(redis_client)
        eff_engine = (engine or "").strip().lower()
        if eff_engine not in VALID_RECEIPT_OCR_ENGINES:
            eff_engine = cfg["engine"]
        eff_gem_model = (gemini_model if gemini_model is not None else cfg.get("gemini_model") or "").strip() or None
        vault_local_only = bool(cfg.get("vault_local_only", True))

        # Vault privacy guard: PRIVATE:* receipts stay local unless user explicitly forced gemini_only
        if (scope or "").startswith("PRIVATE:") and vault_local_only and eff_engine != "gemini_only":
            eff_engine = "local_only"

        gem_ready = bool(
            gemini_client is not None
            and hasattr(gemini_client, "generate_json_with_image")
            and bool((getattr(gemini_client, "api_key", None) or "").strip())
        )
        local_ready = local_llm is not None

        def _run_gem() -> dict[str, Any]:
            if not gem_ready:
                raise RuntimeError("Gemini API key nie jest skonfigurowany")
            return SignalConnector.parse_receipt_with_gemini(
                gemini_client, image_b64, mime=mime, model=eff_gem_model
            )

        def _run_local() -> dict[str, Any]:
            if (mime or "").strip().lower() == "application/pdf":
                raise RuntimeError("Lokalny Gemma obsługuje tylko obrazy (JPG/PNG/WebP); dla PDF wybierz Gemini Vision")
            if not local_ready:
                raise RuntimeError("Lokalny model Gemma-4-12B nie jest skonfigurowany")
            assert local_llm is not None
            return SignalConnector.parse_receipt_locally(local_llm, image_b64, mime=mime)

        if eff_engine == "local_only":
            res = _run_local()
            if res:
                res["ocr_fallback_used"] = False
                res["ocr_fallback_reason"] = None
            return res

        if eff_engine == "gemini_only":
            res = _run_gem()
            if res:
                res["ocr_fallback_used"] = False
                res["ocr_fallback_reason"] = None
            return res

        if eff_engine == "local_fallback_gemini":
            local_err = ""
            res_local: dict[str, Any] = {}
            if local_ready:
                try:
                    res_local = _run_local()
                    if res_local and res_local.get("is_valid_receipt") and not res_local.get("needs_review"):
                        res_local["ocr_fallback_used"] = False
                        res_local["ocr_fallback_reason"] = None
                        return res_local
                    if res_local and not res_local.get("is_valid_receipt") and not gem_ready:
                        return res_local
                    local_err = "needs_review" if res_local.get("needs_review") else "incomplete_local_ocr"
                except Exception as exc:
                    local_err = str(exc)
                    log.warning("Local receipt OCR failed (%s); trying Gemini fallback", exc)
            if gem_ready:
                try:
                    res_gem = _run_gem()
                    if res_gem:
                        res_gem["ocr_fallback_used"] = bool(local_ready)
                        res_gem["ocr_fallback_reason"] = local_err or None
                    return res_gem
                except Exception as gexc:
                    if res_local:
                        res_local["ocr_fallback_used"] = False
                        res_local["ocr_fallback_reason"] = f"gemini_fallback_failed: {gexc}"
                        return res_local
                    raise
            if res_local:
                return res_local
            raise RuntimeError(local_err or "Brak dostępnego silnika OCR paragonów")

        # Default: "gemini_fallback_local" — fast, accurate Gemini Vision with automatic local Gemma failover!
        gem_err = ""
        if gem_ready:
            try:
                res_gem = _run_gem()
                if res_gem:
                    res_gem["ocr_fallback_used"] = False
                    res_gem["ocr_fallback_reason"] = None
                    return res_gem
                gem_err = "empty_gemini_response"
            except Exception as exc:
                gem_err = str(exc)
                log.warning("Gemini receipt OCR failed (%s); falling back to local Gemma-4-12B", exc)
        else:
            gem_err = "gemini_not_configured"

        if local_ready:
            res_loc = _run_local()
            if res_loc:
                res_loc["ocr_fallback_used"] = True
                res_loc["ocr_fallback_reason"] = gem_err or None
            return res_loc
        raise RuntimeError(gem_err or "Brak dostępnego silnika OCR paragonów")


RECEIPT_OCR_CONFIG_REDIS_KEY = "alfred:receipt_ocr:config"
VALID_RECEIPT_OCR_ENGINES: tuple[str, ...] = (
    "gemini_fallback_local",
    "local_fallback_gemini",
    "gemini_only",
    "local_only",
)


def normalize_receipt_ocr_config(raw: Mapping[str, Any] | None = None) -> dict[str, Any]:
    src = dict(raw or {})
    env_eng = os.environ.get("ALFRED_RECEIPT_OCR_ENGINE", "gemini_fallback_local").strip().lower()
    eng = str(src.get("engine") or env_eng or "gemini_fallback_local").strip().lower()
    if eng not in VALID_RECEIPT_OCR_ENGINES:
        eng = "gemini_fallback_local"
    gem_model = str(src.get("gemini_model") if "gemini_model" in src else os.environ.get("ALFRED_RECEIPT_OCR_GEMINI_MODEL", "")).strip()
    v_raw = src.get("vault_local_only") if "vault_local_only" in src else os.environ.get("ALFRED_RECEIPT_VAULT_LOCAL_ONLY", "1")
    if isinstance(v_raw, bool):
        vault_local_only = v_raw
    else:
        vault_local_only = str(v_raw).strip().lower() not in ("0", "false", "no", "off")
    return {
        "engine": eng,
        "gemini_model": gem_model,
        "vault_local_only": vault_local_only,
    }


def load_receipt_ocr_config(redis_client: Any = None) -> dict[str, Any]:
    if redis_client is not None:
        try:
            raw = redis_client.get(RECEIPT_OCR_CONFIG_REDIS_KEY)
            if raw:
                if isinstance(raw, bytes):
                    raw = raw.decode("utf-8", errors="replace")
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    return normalize_receipt_ocr_config(parsed)
        except Exception:
            pass
    return normalize_receipt_ocr_config(None)


def save_receipt_ocr_config(redis_client: Any, updates: Mapping[str, Any]) -> dict[str, Any]:
    cur = load_receipt_ocr_config(redis_client)
    merged = {**cur, **{k: v for k, v in (updates or {}).items() if v is not None}}
    norm = normalize_receipt_ocr_config(merged)
    if redis_client is not None:
        try:
            redis_client.set(RECEIPT_OCR_CONFIG_REDIS_KEY, json.dumps(norm, ensure_ascii=False))
        except Exception as exc:
            log.warning("Could not persist receipt OCR config in Redis: %s", exc)
    return norm


@dataclass(frozen=True)
class CalendarEvent:
    start: dt.datetime
    end: dt.datetime | None
    summary: str
    location: str = ""
    uid: str = ""
    description: str = ""
    owner: str = "household"  # 'household' | 'przemek' | 'marta'
    scope: str = "HOUSEHOLD"  # 'HOUSEHOLD' | 'PRIVATE:przemek' | 'PRIVATE:marta'
    is_work_busy: bool = False
    calendar_id: int | None = None
    calendar_name: str = ""
    category: str = "shared"  # 'shared' | 'private' | 'work' | 'family'
    source_type: str = "ics"  # 'ics' | 'google'
    google_event_id: str = ""
    html_link: str = ""
    all_day: bool = False
    color: str = "#3b82f6"
    attendees: tuple[str, ...] = ()
    organizer: str = ""
    concerns: tuple[str, ...] = ()
    concerns_label: str = ""
    concerns_method: str = ""
    concerns_confidence: float = 0.0
    concerns_reason: str = ""
    clean_summary: str = ""


_PL_WD_SHORT: tuple[str, ...] = ("pon.", "wt.", "śr.", "czw.", "pt.", "sob.", "ndz.")
_PL_WD_FULL: tuple[str, ...] = ("poniedziałek", "wtorek", "środa", "czwartek", "piątek", "sobota", "niedziela")


def _event_in_window(
    ev: CalendarEvent,
    *,
    ref: dt.datetime,
    win_start: dt.datetime,
    win_end: dt.datetime,
) -> bool:
    """True when `ev` overlaps `[win_start, win_end]` — preserves ongoing & today's all-day events!"""
    if ev.start > win_end:
        return False
    if ev.all_day:
        if ev.end is not None and ev.end.date() > ev.start.date():
            inc_end_date = ev.end.date() - dt.timedelta(days=1)
        else:
            inc_end_date = ev.start.date()
        return inc_end_date >= ref.date()
    if ev.end is not None and ev.end > ev.start:
        return ev.end > win_start
    return ev.start >= win_start


def describe_event_timing(
    start: dt.datetime,
    end: dt.datetime | None = None,
    *,
    all_day: bool = False,
    now: dt.datetime | None = None,
) -> dict[str, Any]:
    """Compute canonical Polish relative day/week labels for UI, briefings, and LLM context.

    Correctly handles:
    - All-day events today & multi-day events with exclusive ICS/Google DTEND (`11.01–13.01 (3 dni)`)
    - Exact ISO Monday–Sunday week boundaries across year rollovers (Dec -> Jan)
    - Clear Polish buckets: Dzisiaj, Jutro, Pojutrze / W tym tygodniu, Za tydzień, Za 2 tygodnie, Później
    """
    ref = now or dt.datetime.now()
    if ref.tzinfo is not None:
        ref = ref.astimezone().replace(tzinfo=None)
    st = start.astimezone().replace(tzinfo=None) if start.tzinfo is not None else start
    en = (end.astimezone().replace(tzinfo=None) if end.tzinfo is not None else end) if end is not None else None

    today = ref.date()
    st_date = st.date()
    if all_day:
        if en is not None and en.date() > st_date:
            inc_end_date = en.date() - dt.timedelta(days=1)
        else:
            inc_end_date = st_date
        span_days = max(1, (inc_end_date - st_date).days + 1)
        is_ongoing = st_date <= today <= inc_end_date
    else:
        inc_end_date = en.date() if (en is not None and en > st) else st_date
        span_days = max(1, (inc_end_date - st_date).days + 1)
        is_ongoing = (en is not None and st <= ref < en)

    eff_date = today if (is_ongoing and st_date < today) else st_date
    delta_days = (eff_date - today).days

    today_monday = today - dt.timedelta(days=today.weekday())
    ev_monday = eff_date - dt.timedelta(days=eff_date.weekday())
    week_diff = (ev_monday - today_monday).days // 7

    wd_short = _PL_WD_SHORT[st_date.weekday()]
    wd_full = _PL_WD_FULL[st_date.weekday()]

    # Determine human bucket & relative pill label
    if is_ongoing and st_date < today:
        day_bucket = "today"
        relative_label = "Trwa dziś"
        bucket_label = f"Dzisiaj ({_PL_WD_FULL[today.weekday()]}, {today.strftime('%d.%m')})"
        bucket_order = 0
    elif delta_days < 0:
        day_bucket = "past"
        relative_label = "Wczoraj" if delta_days == -1 else f"{abs(delta_days)} dni temu"
        bucket_label = "Minione"
        bucket_order = -1
    elif delta_days == 0:
        day_bucket = "today"
        relative_label = "Trwa teraz" if (not all_day and is_ongoing) else "Dzisiaj"
        bucket_label = f"Dzisiaj ({wd_full}, {st_date.strftime('%d.%m')})"
        bucket_order = 0
    elif delta_days == 1:
        day_bucket = "tomorrow"
        relative_label = "Jutro"
        bucket_label = f"Jutro ({wd_full}, {st_date.strftime('%d.%m')})"
        bucket_order = 1
    elif delta_days == 2 and week_diff == 0:
        day_bucket = "this_week"
        relative_label = "Pojutrze"
        bucket_label = "W tym tygodniu"
        bucket_order = 2
    elif week_diff == 0:
        day_bucket = "this_week"
        relative_label = "W tym tyg."
        bucket_label = "W tym tygodniu"
        bucket_order = 2
    elif delta_days == 2 and week_diff == 1:
        # e.g. Sunday -> Tuesday: both "Pojutrze" AND next calendar week
        day_bucket = "next_week"
        relative_label = "Pojutrze (za tydz.)"
        wk_end = ev_monday + dt.timedelta(days=6)
        bucket_label = f"Za tydzień ({ev_monday.strftime('%d.%m')}–{wk_end.strftime('%d.%m')})"
        bucket_order = 3
    elif week_diff == 1:
        day_bucket = "next_week"
        relative_label = "Za tydzień"
        wk_end = ev_monday + dt.timedelta(days=6)
        bucket_label = f"Za tydzień ({ev_monday.strftime('%d.%m')}–{wk_end.strftime('%d.%m')})"
        bucket_order = 3
    elif week_diff == 2:
        day_bucket = "in_2_weeks"
        relative_label = "Za 2 tyg."
        wk_end = ev_monday + dt.timedelta(days=6)
        bucket_label = f"Za 2 tygodnie ({ev_monday.strftime('%d.%m')}–{wk_end.strftime('%d.%m')})"
        bucket_order = 4
    elif week_diff == 3:
        day_bucket = "later"
        relative_label = "Za 3 tyg."
        wk_end = ev_monday + dt.timedelta(days=6)
        bucket_label = f"Za 3 tygodnie ({ev_monday.strftime('%d.%m')}–{wk_end.strftime('%d.%m')})"
        bucket_order = 5
    else:
        day_bucket = "later"
        wk_word = "tyg."
        relative_label = f"Za {week_diff} {wk_word}"
        bucket_label = f"Za {week_diff} tygodnie" if (week_diff % 10 in (2, 3, 4) and not (12 <= week_diff % 100 <= 14)) else f"Za {week_diff} tygodni"
        bucket_order = 6 + week_diff

    yr_suffix = f".{st_date.year}" if st_date.year != today.year else ""
    if span_days > 1:
        end_yr = f".{inc_end_date.year}" if inc_end_date.year != today.year else ""
        end_wd = _PL_WD_SHORT[inc_end_date.weekday()]
        if st_date.month == inc_end_date.month and st_date.year == inc_end_date.year:
            date_short = f"{wd_short}–{end_wd} {st_date.day:02d}–{inc_end_date.day:02d}.{st_date.month:02d}{end_yr}"
        else:
            date_short = f"{wd_short} {st_date.strftime('%d.%m')}{yr_suffix} – {end_wd} {inc_end_date.strftime('%d.%m')}{end_yr}"
    else:
        date_short = f"{wd_short} {st_date.strftime('%d.%m')}{yr_suffix}"

    if all_day:
        time_label = f"cały dzień ({span_days} dni)" if span_days > 1 else "cały dzień"
    elif en is not None and en > st and en.date() == st_date:
        time_label = f"{st.strftime('%H:%M')}–{en.strftime('%H:%M')}"
    else:
        time_label = st.strftime("%H:%M")

    when_human = f"{relative_label} ({date_short}) • {time_label}"
    return {
        "day_bucket": day_bucket,
        "bucket_label": bucket_label,
        "bucket_order": bucket_order,
        "relative_label": relative_label,
        "weekday_short": wd_short,
        "weekday_full": wd_full,
        "date_short": date_short,
        "end_date_inclusive": inc_end_date.isoformat(),
        "span_days": span_days,
        "time_label": time_label,
        "when_human": when_human,
        "days_from_today": delta_days,
        "week_diff": week_diff,
        "is_ongoing": is_ongoing,
    }


_ICS_BYDAY_MAP: dict[str, int] = {"MO": 0, "TU": 1, "WE": 2, "TH": 3, "FR": 4, "SA": 5, "SU": 6}


def _expand_ics_rrule(
    start: dt.datetime,
    rrule: str,
    *,
    window_start: dt.datetime,
    window_end: dt.datetime,
    max_occurrences: int = 120,
) -> list[dt.datetime]:
    """Expand common iCalendar RRULE patterns (DAILY/WEEKLY/MONTHLY/YEARLY) within [window_start, window_end]."""
    parts: dict[str, str] = {}
    for seg in (rrule or "").split(";"):
        if "=" in seg:
            k, v = seg.split("=", 1)
            parts[k.strip().upper()] = v.strip().upper()
    freq = parts.get("FREQ", "")
    if freq not in ("DAILY", "WEEKLY", "MONTHLY", "YEARLY"):
        return [start]
    try:
        interval = max(1, int(parts.get("INTERVAL", "1")))
    except ValueError:
        interval = 1
    count_limit: int | None = None
    if "COUNT" in parts:
        try:
            count_limit = max(1, int(parts["COUNT"]))
        except ValueError:
            count_limit = None
    until_dt: dt.datetime | None = _parse_ics_dt(parts["UNTIL"]) if "UNTIL" in parts else None
    eff_end = min(window_end, until_dt) if until_dt is not None else window_end
    if start > eff_end:
        return []

    bydays: list[int] = []
    if "BYDAY" in parts:
        for tok in parts["BYDAY"].split(","):
            code = re.sub(r"[^A-Z]", "", tok)[-2:]
            if code in _ICS_BYDAY_MAP:
                bydays.append(_ICS_BYDAY_MAP[code])

    out: list[dt.datetime] = []
    produced = 0
    if freq == "WEEKLY" and bydays:
        week_start = start - dt.timedelta(days=start.weekday())
        while week_start <= eff_end + dt.timedelta(days=7) and len(out) < max_occurrences:
            for wd in sorted(set(bydays)):
                cand = (week_start + dt.timedelta(days=wd)).replace(
                    hour=start.hour, minute=start.minute, second=start.second
                )
                if cand < start:
                    continue
                if until_dt is not None and cand > until_dt:
                    return out or ([start] if window_start <= start <= window_end else [])
                produced += 1
                if count_limit is not None and produced > count_limit:
                    return out
                if cand > eff_end:
                    return out
                if cand >= window_start:
                    out.append(cand)
            week_start += dt.timedelta(weeks=interval)
        return out

    cur = start
    while cur <= eff_end and len(out) < max_occurrences:
        produced += 1
        if count_limit is not None and produced > count_limit:
            break
        if cur >= window_start:
            out.append(cur)
        if freq == "DAILY":
            cur = cur + dt.timedelta(days=interval)
        elif freq == "WEEKLY":
            cur = cur + dt.timedelta(weeks=interval)
        elif freq == "MONTHLY":
            total_m = (cur.year * 12 + (cur.month - 1)) + interval
            ny, nm = divmod(total_m, 12)
            nm += 1
            nd = min(cur.day, 28 if nm == 2 else (30 if nm in (4, 6, 9, 11) else 31))
            cur = cur.replace(year=ny, month=nm, day=nd)
        elif freq == "YEARLY":
            try:
                cur = cur.replace(year=cur.year + interval)
            except ValueError:
                cur = cur.replace(year=cur.year + interval, day=28)
    return out


def parse_ics_events(
    ics_text: str,
    *,
    owner: str = "household",
    scope: str = "HOUSEHOLD",
    is_work_busy: bool = False,
    calendar_id: int | None = None,
    calendar_name: str = "",
    category: str = "shared",
    color: str = "#3b82f6",
    window_start: dt.datetime | None = None,
    window_end: dt.datetime | None = None,
) -> list[CalendarEvent]:
    """Zero-dependency iCalendar (.ics) parser supporting VEVENT UID/SUMMARY/DTSTART/DTEND/LOCATION/DESCRIPTION/RRULE."""
    unfolded = re.sub(r"\r?\n[ \t]", "", ics_text or "")
    events: list[CalendarEvent] = []
    in_event = False
    cur: dict[str, str] = {}
    cur_params: dict[str, str] = {}
    cur_attendees: list[str] = []

    for raw_line in unfolded.splitlines():
        line = raw_line.strip()
        if line == "BEGIN:VEVENT":
            in_event = True
            cur = {}
            cur_params = {}
            cur_attendees = []
            continue
        if line == "END:VEVENT":
            in_event = False
            raw_dtstart = cur.get("DTSTART", "")
            start = _parse_ics_dt(raw_dtstart)
            end = _parse_ics_dt(cur.get("DTEND", ""))
            is_all_day = ("VALUE=DATE" in cur_params.get("DTSTART", "").upper()) or (
                len(raw_dtstart.strip()) == 8 and raw_dtstart.strip().isdigit()
            )
            raw_summary = sanitize_untrusted(cur.get("SUMMARY", "")).strip()
            summary = "Spotkanie służbowe (zajęty termin)" if is_work_busy else raw_summary
            if start is not None and summary:
                uid = (cur.get("UID") or "").strip() or f"{start.isoformat()}:{summary[:48]}"
                duration = (end - start) if (end is not None and end >= start) else None
                rrule = cur.get("RRULE", "").strip()
                if rrule and window_start is not None and window_end is not None:
                    starts = _expand_ics_rrule(start, rrule, window_start=window_start, window_end=window_end)
                else:
                    starts = [start]
                org_str = "" if is_work_busy else sanitize_untrusted(
                    f"{cur_params.get('ORGANIZER', '')} {cur.get('ORGANIZER', '')}".strip()
                )[:180]
                att_tuple = () if is_work_busy else tuple(cur_attendees[:12])
                for occ_start in starts:
                    occ_end = (occ_start + duration) if duration is not None else None
                    occ_uid = uid if occ_start == start else f"{uid}@{occ_start.strftime('%Y%m%dT%H%M')}"
                    events.append(
                        CalendarEvent(
                            start=occ_start,
                            end=occ_end,
                            summary=summary,
                            location="" if is_work_busy else sanitize_untrusted(cur.get("LOCATION", "")).strip(),
                            uid=occ_uid,
                            description="" if is_work_busy else sanitize_untrusted(cur.get("DESCRIPTION", "")).strip()[:400],
                            owner=owner,
                            scope=scope,
                            is_work_busy=is_work_busy,
                            calendar_id=calendar_id,
                            calendar_name=calendar_name,
                            category=category,
                            source_type="ics",
                            all_day=is_all_day,
                            color=color,
                            attendees=att_tuple,
                            organizer=org_str,
                        )
                    )
            continue
        if in_event and ":" in line:
            key_part, val = line.split(":", 1)
            if ";" in key_part:
                key, param_str = key_part.split(";", 1)
            else:
                key, param_str = key_part, ""
            key = key.upper()
            clean_val = val.replace("\\,", ",").replace("\\;", ";").replace("\\n", " ").replace("\\N", " ")
            if key == "ATTENDEE":
                cn_m = re.search(r"CN=([^;]+)", param_str, re.IGNORECASE)
                cn_txt = cn_m.group(1).strip('" ') if cn_m else ""
                mail_txt = re.sub(r"^mailto:", "", clean_val.strip(), flags=re.IGNORECASE)
                att_str = sanitize_untrusted(f"{cn_txt} {mail_txt}".strip())[:140]
                if att_str:
                    cur_attendees.append(att_str)
            cur_params[key] = param_str
            cur[key] = clean_val

    events.sort(key=lambda e: e.start)
    return events


def _parse_ics_dt(val: str) -> dt.datetime | None:
    v = (val or "").strip()
    if not v:
        return None
    if v.endswith("Z"):
        try:
            utc_dt = dt.datetime.strptime(v, "%Y%m%dT%H%M%SZ").replace(tzinfo=dt.timezone.utc)
            return utc_dt.astimezone().replace(tzinfo=None)
        except ValueError:
            pass
    for fmt in ("%Y%m%dT%H%M%S", "%Y%m%d"):
        try:
            parsed = dt.datetime.strptime(v, fmt)
            return parsed
        except ValueError:
            continue
    return None


def parse_calendar_feed_spec(raw_spec: str) -> tuple[str, str, str, bool]:
    """Parse an ICS feed spec supporting optional owner prefix."""
    s = (raw_spec or "").strip()
    low = s.lower()
    for pfx, owner, scope, wb in (
        ("work_busy:", "przemek", "PRIVATE:przemek", True),
        ("przemek_work:", "przemek", "PRIVATE:przemek", True),
        ("przemek:", "przemek", "PRIVATE:przemek", False),
        ("marta:", "marta", "PRIVATE:marta", False),
        ("household:", "household", "HOUSEHOLD", False),
    ):
        if low.startswith(pfx):
            return s[len(pfx) :].strip(), owner, scope, wb
    return s, "household", "HOUSEHOLD", False


def normalize_ics_url(raw_url: str) -> str:
    """Normalize pasted ICS URLs (strip whitespace, upgrade `webcal://` -> `https://`)."""
    u = (raw_url or "").strip()
    if u.lower().startswith("webcal://"):
        u = "https://" + u[len("webcal://") :]
    return u


def explain_ics_fetch_error(url: str, exc: Exception) -> str:
    """Return a clear, actionable Polish error explanation for common ICS feed failures (e.g. Google /public/ 404)."""
    low = (url or "").strip().lower()
    err_s = str(exc)
    is_404 = isinstance(exc, urllib.error.HTTPError) and exc.code == 404
    if not is_404 and "404" in err_s:
        is_404 = True
    if "calendar.google.com/calendar/embed" in low:
        return (
            "Wklejono link osadzania HTML (/embed) zamiast pliku .ics. "
            "W ustawieniach kalendarza Google skopiuj „Tajny adres w formacie iCal” (.../private-.../basic.ics)."
        )
    if is_404 and "calendar.google.com/calendar/ical/" in low and "/public/" in low:
        return (
            "HTTP 404: Not Found — wklejono „Adres publiczny w formacie iCal” (.../public/basic.ics), "
            "który działa tylko dla kalendarzy udostępnionych publicznie całemu internetowi. "
            "Dla prywatnego/wspólnego kalendarza skopiuj z Ustawień kalendarza Google „Tajny adres w formacie iCal” "
            "(.../private-<token>/basic.ics) albo podepnij konto Google OAuth (R/W)."
        )
    return err_s


def _fetch_ics_text(url: str, *, timeout: int = 12) -> str:
    eff = normalize_ics_url(url)
    req = urllib.request.Request(
        eff,
        headers={"User-Agent": "Alfred-Calendar/1.0 (+https://alfred.local)", "Accept": "text/calendar,text/plain,*/*"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read(4 * 1024 * 1024).decode("utf-8", errors="replace")


@dataclass
class CalendarConnector:
    """Unified multi-calendar connector: Google Calendar API (R/W & R/O) + DB/ENV iCal (.ics) feeds."""

    ics_urls: tuple[str, ...] = ()
    timeout: int = 15
    pg: Any = None
    redis_client: Any = None
    google_client: Any = None
    embedder: Any = None
    person_registry_provider: Any = None

    def __post_init__(self) -> None:
        if not self.ics_urls:
            env = os.environ.get("ALFRED_CALENDAR_ICS_URLS", "")
            self.ics_urls = tuple(u.strip() for u in env.split(",") if u.strip())

    def _get_google_client(self) -> Any:
        if self.google_client is None:
            from .calendar_service import GoogleCalendarClient  # noqa: PLC0415

            self.google_client = GoogleCalendarClient(timeout=self.timeout)
        return self.google_client

    def list_db_sources(self, *, enabled_only: bool = True, include_vaults: bool = True) -> list[dict[str, Any]]:
        if self.pg is None or not hasattr(self.pg, "list_calendar_sources"):
            return []
        try:
            return self.pg.list_calendar_sources(enabled_only=enabled_only, include_vaults=include_vaults)
        except Exception as exc:
            log.debug("CalendarConnector.list_db_sources failed: %s", exc)
            return []

    def has_sources(self) -> bool:
        return bool(self.ics_urls) or bool(self.list_db_sources(enabled_only=True, include_vaults=True))

    def bump_cache_version(self) -> None:
        if self.redis_client is not None:
            try:
                self.redis_client.set("alfred:calendar:ver", str(time.time_ns()))
            except Exception:
                pass

    def upcoming_events(
        self,
        *,
        days: int = 2,
        now: dt.datetime | None = None,
        calendar_ids: Sequence[int] | None = None,
        include_vaults: bool = True,
    ) -> list[CalendarEvent]:
        ref = now or dt.datetime.now()
        if ref.tzinfo is not None:
            ref = ref.astimezone().replace(tzinfo=None)
        win_start = ref - dt.timedelta(hours=1)
        day_start = dt.datetime.combine(ref.date(), dt.time.min)
        win_end = dt.datetime.combine(ref.date() + dt.timedelta(days=max(1, int(days))), dt.time(23, 59, 59))
        id_filter = {int(x) for x in (calendar_ids or ())} if calendar_ids is not None else None

        all_events: list[CalendarEvent] = []
        seen_ics_urls: set[str] = set()
        fetch_timeout = min(float(self.timeout), 8.0)

        db_jobs: list[dict[str, Any]] = []
        # 1. Database-managed calendars (Google Calendar API R/W + R/O AND ICS feeds)
        for src in self.list_db_sources(enabled_only=True, include_vaults=include_vaults):
            cid = int(src["calendar_id"])
            if id_filter is not None and cid not in id_filter:
                continue
            stype = str(src.get("source_type") or "ics")
            if stype == "ics":
                url = normalize_ics_url(str(src.get("ics_url") or ""))
                if not url:
                    continue
                seen_ics_urls.add(url)
                db_jobs.append({"kind": "db_ics", "cid": cid, "src": src, "url": url})
            elif stype == "google":
                if str(src.get("account_status") or "") not in ("connected", ""):
                    continue
                db_jobs.append({"kind": "db_google", "cid": cid, "src": src})

        # 2. Legacy ALFRED_CALENDAR_ICS_URLS fallback (deduplicated against DB ICS URLs)
        if id_filter is None:
            for raw_spec in self.ics_urls:
                url, owner, scope, is_work_busy = parse_calendar_feed_spec(raw_spec)
                if not url or url in seen_ics_urls:
                    continue
                if not include_vaults and scope.startswith("PRIVATE:"):
                    continue
                seen_ics_urls.add(url)
                db_jobs.append(
                    {
                        "kind": "env_ics",
                        "url": url,
                        "owner": owner,
                        "scope": scope,
                        "is_work_busy": is_work_busy,
                    }
                )

        def _run_job(job: dict[str, Any]) -> list[CalendarEvent]:
            kind = job["kind"]
            if kind == "db_ics":
                cid = job["cid"]
                src = job["src"]
                url = job["url"]
                try:
                    text = _fetch_ics_text(url, timeout=fetch_timeout)
                    parsed = parse_ics_events(
                        text,
                        owner=str(src.get("owner_id") or "household"),
                        scope=str(src.get("scope") or "HOUSEHOLD"),
                        is_work_busy=bool(src.get("is_work_busy", False)),
                        calendar_id=cid,
                        calendar_name=str(src.get("name") or "ICS"),
                        category=str(src.get("category") or "shared"),
                        color=str(src.get("color") or "#3b82f6"),
                        window_start=day_start,
                        window_end=win_end,
                    )
                    in_win = [ev for ev in parsed if _event_in_window(ev, ref=ref, win_start=win_start, win_end=win_end)]
                    if hasattr(self.pg, "update_calendar_source_sync"):
                        self.pg.update_calendar_source_sync(cid, events_count=len(in_win), last_error="")
                    return in_win
                except Exception as exc:
                    friendly_err = explain_ics_fetch_error(url, exc)
                    log.warning("Failed to fetch DB ICS calendar #%d (%s): %s", cid, src.get("name"), friendly_err)
                    if hasattr(self.pg, "update_calendar_source_sync"):
                        self.pg.update_calendar_source_sync(cid, last_error=friendly_err)
                    return []
            if kind == "db_google":
                cid = job["cid"]
                src = job["src"]
                try:
                    gclient = self._get_google_client()
                    gevs = gclient.list_events(
                        self.pg,
                        src,
                        time_min=day_start,
                        time_max=win_end,
                    )
                    in_win_g = [ev for ev in gevs if _event_in_window(ev, ref=ref, win_start=win_start, win_end=win_end)]
                    if hasattr(self.pg, "update_calendar_source_sync"):
                        self.pg.update_calendar_source_sync(cid, events_count=len(in_win_g), last_error="")
                    return in_win_g
                except Exception as exc:
                    log.warning("Failed to fetch Google calendar #%d (%s): %s", cid, src.get("name"), exc)
                    if hasattr(self.pg, "update_calendar_source_sync"):
                        self.pg.update_calendar_source_sync(cid, last_error=str(exc))
                    return []
            # env_ics
            url = job["url"]
            try:
                with urllib.request.urlopen(url, timeout=fetch_timeout) as resp:
                    text = resp.read(4 * 1024 * 1024).decode("utf-8", errors="replace")
            except Exception as exc:
                log.warning("Failed to fetch iCal feed %s: %s", url, exc)
                return []
            return [
                ev
                for ev in parse_ics_events(
                    text,
                    owner=job["owner"],
                    scope=job["scope"],
                    is_work_busy=job["is_work_busy"],
                    calendar_name="Kalendarz ICS (.env)",
                    category="work" if job["is_work_busy"] else ("private" if job["scope"].startswith("PRIVATE:") else "shared"),
                    window_start=day_start,
                    window_end=win_end,
                )
                if _event_in_window(ev, ref=ref, win_start=win_start, win_end=win_end)
            ]

        if len(db_jobs) > 1:
            import concurrent.futures  # noqa: PLC0415

            with concurrent.futures.ThreadPoolExecutor(
                max_workers=min(6, len(db_jobs)),
                thread_name_prefix="alfred-cal",
            ) as ex:
                futs = [ex.submit(_run_job, j) for j in db_jobs]
                for fut in futs:
                    try:
                        all_events.extend(fut.result())
                    except Exception as exc:
                        log.warning("Calendar parallel fetch job failed: %s", exc)
        elif len(db_jobs) == 1:
            all_events.extend(_run_job(db_jobs[0]))

        all_events.sort(key=lambda e: e.start)
        if all_events:
            try:
                from .calendar_subjects import enrich_calendar_events_subjects  # noqa: PLC0415

                reg = None
                if callable(self.person_registry_provider):
                    try:
                        reg = self.person_registry_provider()
                    except Exception:
                        reg = None
                elif self.pg is not None and hasattr(self.pg, "load_persons"):
                    try:
                        reg = self.pg.load_persons()
                    except Exception:
                        reg = None
                all_events = enrich_calendar_events_subjects(
                    all_events,
                    embedder=self.embedder,
                    person_registry=reg,
                    pg=self.pg,
                )
            except Exception as exc:
                log.debug("Calendar event subject enrichment skipped: %s", exc)
        return all_events

    def resolve_write_calendar(
        self,
        *,
        calendar_id: int | None = None,
        target_hint: str = "",
        requester_id: str = "przemek",
        allowed_scopes: Sequence[str] | None = None,
    ) -> dict[str, Any]:
        """Resolve which Google Calendar R/W source should receive a newly created event."""
        from .calendar_service import resolve_target_write_calendar  # noqa: PLC0415

        sources = self.list_db_sources(enabled_only=True, include_vaults=True)
        return resolve_target_write_calendar(
            sources,
            calendar_id=calendar_id,
            target_hint=target_hint,
            requester_id=requester_id,
            allowed_scopes=allowed_scopes,
        )

    def create_event(
        self,
        *,
        title: str,
        start: str | dt.datetime,
        end: str | dt.datetime | None = None,
        duration_minutes: int = 60,
        location: str = "",
        description: str = "",
        all_day: bool = False,
        attendees: Sequence[str] = (),
        calendar_id: int | None = None,
        target_calendar: str = "",
        requester_id: str = "przemek",
        allowed_scopes: Sequence[str] | None = None,
    ) -> dict[str, Any]:
        """Create an event in an authorized R/W Google Calendar and invalidate agenda caches."""
        if self.pg is None:
            raise RuntimeError("Brak połączenia z bazą danych kalendarzy")
        cal_src = self.resolve_write_calendar(
            calendar_id=calendar_id,
            target_hint=target_calendar,
            requester_id=requester_id,
            allowed_scopes=allowed_scopes,
        )
        gclient = self._get_google_client()
        created = gclient.create_event(
            self.pg,
            cal_src,
            title=title,
            start=start,
            end=end,
            duration_minutes=duration_minutes,
            location=location,
            description=description,
            all_day=all_day,
            attendees=attendees,
        )
        self.bump_cache_version()
        return created

    def delete_event(
        self,
        *,
        calendar_id: int,
        google_event_id: str,
        requester_id: str = "przemek",
        allowed_scopes: Sequence[str] | None = None,
    ) -> dict[str, Any]:
        if self.pg is None:
            raise RuntimeError("Brak połączenia z bazą danych kalendarzy")
        cal_src = self.resolve_write_calendar(
            calendar_id=calendar_id,
            requester_id=requester_id,
            allowed_scopes=allowed_scopes,
        )
        gclient = self._get_google_client()
        res = gclient.delete_event(self.pg, cal_src, google_event_id)
        self.bump_cache_version()
        return res

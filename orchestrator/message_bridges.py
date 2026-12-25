"""Hard Read-Only Messaging Bridges (WhatsApp + Facebook Messenger via local Matrix/Mautrix) & Bridge Health Monitor.

Security & Privacy Invariants (DESIGN.md 1.5, 3.3.B, U20, F17/U22, F25):
1. **Strict Read-Only (Defense-in-Depth):**
   - `MatrixReadOnlyClient` ONLY issues HTTP `GET` requests against whitelisted read-only Matrix paths
     and raises `PermissionError` on any write attempt.
   - At the Docker network boundary (`deploy/alfred-vm/caddy/Caddyfile` `:8009`), Caddy independently
     rejects EVERY non-GET/HEAD request with HTTP 403 Forbidden, and `orchestrator` has zero direct
     network route to `matrix-synapse:8008`.
   - Zero read receipts (`m.read`) or typing indicators are ever emitted, so unread messages stay unread.
2. **STRICT_LOCAL Archive & F25 Voice Notes:**
   - Raw messages and voice-note transcripts stay 100% local in PostgreSQL `messages_archive` (never raw to Gemini).
   - Voice notes (`m.audio`) are downloaded in RAM, decoded via `ffmpeg` stdio pipes (0 temp files on disk),
     transcribed locally via Newton's Polish STT (`Parakeet INT8` / `FasterWhisper`), and audio bytes are discarded immediately.
3. **U20 Prompt-Injection Shield:**
   - Every incoming message body passes through `sanitize_untrusted()` before local Gemma-4-12B triage
     (`needs-action-today` + `message-digest`).
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import os
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Callable, Protocol

from audio.stt import PolishHouseDictionary, STTBackend

from .egress import sanitize_untrusted
from .llm_client import LocalLLMClient

log = logging.getLogger("alfred.message_bridges")

_POLISH_WEEKDAYS = (
    "poniedziałek",
    "wtorek",
    "środa",
    "czwartek",
    "piątek",
    "sobota",
    "niedziela",
)
_POLISH_MONTHS_GEN = (
    "",
    "stycznia",
    "lutego",
    "marca",
    "kwietnia",
    "maja",
    "czerwca",
    "lipca",
    "sierpnia",
    "września",
    "października",
    "listopada",
    "grudnia",
)

_FORBIDDEN_WRITE_SEGMENTS = (
    "/send/",
    "/receipt/",
    "/read_markers",
    "/typing/",
    "/redact/",
    "/join",
    "/leave",
    "/invite",
    "/kick",
    "/ban",
    "/createRoom",
)

_MANAGEMENT_BOT_PREFIXES = (
    "@whatsappbot:",
    "@facebookbot:",
    "@metabot:",
)

MAX_VOICE_MEDIA_BYTES = 25 * 1024 * 1024  # 25 MiB cap for voice note download in RAM


def _extract_llm_text(resp: Any) -> str:
    """Extract assistant text from a LocalLLMClient OpenAI completion dict (or raw string)."""
    if isinstance(resp, str):
        return resp
    if isinstance(resp, dict):
        choices = resp.get("choices")
        if isinstance(choices, list) and choices:
            msg = choices[0].get("message") or {}
            content = msg.get("content")
            if isinstance(content, str):
                return content
    return str(resp or "")


def _extract_llm_json(resp: Any) -> dict[str, Any] | None:
    """Extract parsed JSON object from a LocalLLMClient OpenAI completion dict (or already-parsed dict)."""
    if isinstance(resp, dict) and "choices" not in resp:
        return resp
    raw = _extract_llm_text(resp).strip()
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else None
    except ValueError:
        return None


def format_polish_today(now: dt.datetime | None = None) -> str:
    """Format Polish date string expected by message-digest / needs-action-today skills."""
    t = now or dt.datetime.now()
    return f"{_POLISH_WEEKDAYS[t.weekday()]}, {t.day} {_POLISH_MONTHS_GEN[t.month]} {t.year}"


def parse_matrix_sync_accounts(raw: str) -> list[tuple[str, str]]:
    """Parse `MATRIX_SYNC_ACCOUNTS` formatted as `przemek:<token>,marta:<token>`."""
    out: list[tuple[str, str]] = []
    for item in (raw or "").split(","):
        item = item.strip()
        if not item or ":" not in item:
            continue
        owner, token = item.split(":", 1)
        owner, token = owner.strip(), token.strip()
        if owner and token:
            out.append((owner, token))
    return out


def detect_bridge_platform(
    *,
    sender: str = "",
    room_members: list[str] | None = None,
    bridge_protocol: str = "",
) -> str | None:
    """Detect bridged platform ('whatsapp' or 'messenger') from Matrix identifiers or room bridge state."""
    proto = (bridge_protocol or "").lower()
    if "whatsapp" in proto:
        return "whatsapp"
    if "facebook" in proto or "messenger" in proto or "meta" in proto:
        return "messenger"

    candidates = [sender or ""] + list(room_members or [])
    for mxid in candidates:
        low = mxid.lower()
        if low.startswith("@whatsapp_"):
            return "whatsapp"
        if low.startswith("@facebook_") or low.startswith("@meta_"):
            return "messenger"
    return None


def is_management_room(*, sender: str = "", room_members: list[str] | None = None) -> bool:
    """Return True if the event/room is a bridge management DM (QR login / cookies) that must never be archived."""
    s_low = (sender or "").lower()
    if any(s_low.startswith(p) for p in _MANAGEMENT_BOT_PREFIXES):
        return True
    members = [m.lower() for m in (room_members or [])]
    if members and len(members) <= 2 and any(
        any(m.startswith(p) for p in _MANAGEMENT_BOT_PREFIXES) for m in members
    ):
        return True
    return False


def decode_audio_bytes_to_pcm16(audio_bytes: bytes, *, timeout_s: float = 20.0) -> bytes:
    """Decode arbitrary voice-note audio bytes (ogg/opus/m4a/mp3/wav) to 16 kHz mono PCM16 in RAM via ffmpeg pipes."""
    if not audio_bytes:
        return b""
    proc = subprocess.Popen(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            "pipe:0",
            "-f",
            "s16le",
            "-acodec",
            "pcm_s16le",
            "-ac",
            "1",
            "-ar",
            "16000",
            "pipe:1",
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        pcm, err = proc.communicate(input=audio_bytes, timeout=timeout_s)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.communicate()
        raise RuntimeError("ffmpeg voice-note decode timed out")
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg voice-note decode failed ({proc.returncode}): {err.decode('utf-8', 'replace').strip()}")
    return pcm


class MatrixReadOnlyClient:
    """Strictly Read-Only HTTP GET client for Alfred's local Matrix gateway (`http://webui:8009`).

    Contains ZERO write methods by construction; any path matching a Matrix write endpoint raises PermissionError.
    """

    def __init__(self, base_url: str, *, timeout: float = 35.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = float(timeout)

    def _assert_read_only_path(self, path: str) -> None:
        for forbidden in _FORBIDDEN_WRITE_SEGMENTS:
            if forbidden in path:
                raise PermissionError(
                    f"Hard Read-Only policy: Matrix write path {path!r} is forbidden (DESIGN.md 1.5)"
                )

    def get_json(
        self,
        path: str,
        *,
        token: str | None = None,
        params: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        self._assert_read_only_path(path)
        url = f"{self.base_url}{path}"
        if params:
            qs = urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
            if qs:
                url = f"{url}?{qs}"
        headers = {"Accept": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        req = urllib.request.Request(url, headers=headers, method="GET")
        with urllib.request.urlopen(req, timeout=timeout or self.timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def get_bytes(
        self,
        path: str,
        *,
        token: str | None = None,
        max_bytes: int = MAX_VOICE_MEDIA_BYTES,
        timeout: float | None = None,
    ) -> bytes:
        self._assert_read_only_path(path)
        url = f"{self.base_url}{path}"
        headers: dict[str, str] = {}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        req = urllib.request.Request(url, headers=headers, method="GET")
        with urllib.request.urlopen(req, timeout=timeout or self.timeout) as resp:
            data = resp.read(max_bytes + 1)
            if len(data) > max_bytes:
                raise ValueError(f"Voice note exceeds {max_bytes} byte safety limit")
            return data

    def download_mxc(self, mxc_url: str, *, token: str) -> bytes:
        """Download Matrix mxc://server/media_id attachment read-only (v1 authenticated media + v3 fallback)."""
        if not mxc_url.startswith("mxc://"):
            raise ValueError(f"Invalid mxc URL: {mxc_url!r}")
        rest = mxc_url[len("mxc://") :]
        if "/" not in rest:
            raise ValueError(f"Malformed mxc URL: {mxc_url!r}")
        server, media_id = rest.split("/", 1)
        s_q = urllib.parse.quote(server, safe="")
        m_q = urllib.parse.quote(media_id, safe="")
        try:
            return self.get_bytes(f"/_matrix/client/v1/media/download/{s_q}/{m_q}", token=token)
        except urllib.error.HTTPError as exc:
            if exc.code in (404, 405):
                return self.get_bytes(f"/_matrix/media/v3/download/{s_q}/{m_q}", token=token)
            raise

    def sync(self, *, token: str, since: str | None = None, timeout_ms: int = 10000) -> dict[str, Any]:
        params: dict[str, Any] = {"timeout": int(timeout_ms)}
        if since:
            params["since"] = since
        return self.get_json("/_matrix/client/v3/sync", token=token, params=params, timeout=(timeout_ms / 1000.0) + 15.0)

    def probe_health(self, path: str, *, timeout: float = 5.0) -> tuple[bool, int, str]:
        self._assert_read_only_path(path)
        url = f"{self.base_url}{path}"
        req = urllib.request.Request(url, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                body = resp.read(256).decode("utf-8", "replace").strip()
                return (200 <= resp.status < 300), int(resp.status), body
        except urllib.error.HTTPError as exc:
            return False, int(exc.code), str(exc.reason)
        except Exception as exc:
            return False, 0, str(exc)


@dataclass
class ArchivedChatMessage:
    platform: str
    external_event_id: str
    chat_id: str
    chat_name: str
    is_group: bool
    sender_name: str
    owner_user_id: str
    kind: str
    content: str
    asr_confidence: float | None = None
    sent_at: dt.datetime = field(default_factory=lambda: dt.datetime.now(dt.timezone.utc))


class MessageArchiveStore(Protocol):
    def save_archived_message(self, **kwargs: Any) -> int | None: ...
    def save_message_digest(self, **kwargs: Any) -> int: ...


@dataclass
class _RoomMeta:
    name: str = ""
    members: dict[str, str] = field(default_factory=dict)  # mxid -> displayname
    bridge_protocol: str = ""


class MatrixReadOnlyIngestor:
    """Strictly Read-Only WhatsApp & Messenger ingestor backed by local Synapse + Mautrix bridges.

    - Polls `/sync` over `MatrixReadOnlyClient` (GET-only, zero read receipts sent).
    - Transcribes F25 voice notes (`m.audio`) locally in RAM via Newton's Polish STT and discards audio.
    - Sanitizes all untrusted message text (U20) and runs Gemma-4-12B `needs-action-today` + `message-digest`.
    - Persists raw messages to `messages_archive` and summaries to `message_digests` in PostgreSQL.
    """

    def __init__(
        self,
        *,
        client: MatrixReadOnlyClient,
        accounts: list[tuple[str, str]],
        store: MessageArchiveStore,
        llm: LocalLLMClient | None = None,
        stt_backend: STTBackend | None = None,
        stt_factory: Callable[[], STTBackend | None] | None = None,
        audio_decoder: Callable[[bytes], bytes] = decode_audio_bytes_to_pcm16,
        sync_token_get: Callable[[str], str | None] | None = None,
        sync_token_set: Callable[[str, str], None] | None = None,
        on_urgent_digest: Callable[[dict[str, Any]], None] | None = None,
        house_dict: PolishHouseDictionary | None = None,
    ) -> None:
        self.client = client
        self.accounts = list(accounts)
        self.store = store
        self.llm = llm
        self._stt = stt_backend
        self._stt_factory = stt_factory
        self._stt_lock = threading.Lock()
        self.audio_decoder = audio_decoder
        self._sync_token_get = sync_token_get
        self._sync_token_set = sync_token_set
        self.on_urgent_digest = on_urgent_digest
        self.house_dict = house_dict or PolishHouseDictionary()

        self._since: dict[str, str] = {}
        self._rooms: dict[str, _RoomMeta] = {}
        self.stats = {
            "messages_archived": 0,
            "voice_notes_transcribed": 0,
            "digests_saved": 0,
            "urgent_alerts": 0,
            "skipped_management": 0,
            "skipped_unbridged": 0,
            "errors": 0,
        }

    def _get_stt(self) -> STTBackend | None:
        if self._stt is not None:
            return self._stt
        if self._stt_factory is None:
            return None
        with self._stt_lock:
            if self._stt is None:
                self._stt = self._stt_factory()
        return self._stt

    def _update_room_meta(self, room_id: str, events: list[dict[str, Any]]) -> _RoomMeta:
        meta = self._rooms.setdefault(room_id, _RoomMeta())
        for ev in events:
            etype = ev.get("type")
            content = ev.get("content") or {}
            if etype == "m.room.name" and content.get("name"):
                meta.name = str(content["name"]).strip()
            elif etype == "m.room.member":
                uid = str(ev.get("state_key") or "")
                membership = content.get("membership")
                if uid and membership == "join":
                    meta.members[uid] = str(content.get("displayname") or uid)
                elif uid and membership in ("leave", "ban"):
                    meta.members.pop(uid, None)
            elif etype in ("m.bridge", "uk.half-shot.bridge"):
                proto = content.get("protocol") or {}
                if isinstance(proto, dict):
                    meta.bridge_protocol = str(proto.get("id") or proto.get("displayname") or meta.bridge_protocol)
                elif proto:
                    meta.bridge_protocol = str(proto)
        return meta

    def _transcribe_voice_note(self, mxc_url: str, *, token: str) -> tuple[str, float | None]:
        stt = self._get_stt()
        if stt is None:
            return "[Wiadomość głosowa — brak załadowanego lokalnego STT]", None
        raw_bytes: bytes | None = None
        pcm16: bytes | None = None
        try:
            raw_bytes = self.client.download_mxc(mxc_url, token=token)
            pcm16 = self.audio_decoder(raw_bytes)
            if not pcm16:
                return "[Pusta wiadomość głosowa]", 0.0
            res = stt.transcribe(pcm16, language="pl")
            text = self.house_dict.normalize(res.text)
            if not text or res.is_hallucination:
                return "[Niezrozumiała wiadomość głosowa]", float(res.confidence)
            self.stats["voice_notes_transcribed"] += 1
            return text, float(res.confidence)
        finally:
            # F25 invariant: discard audio bytes immediately after local transcription
            raw_bytes = None
            pcm16 = None

    def process_sync_response(
        self,
        owner: str,
        token: str,
        sync_data: dict[str, Any],
        *,
        initial_sync: bool = False,
        now: dt.datetime | None = None,
    ) -> list[ArchivedChatMessage]:
        """Process one Matrix `/sync` payload for `owner` (strictly read-only)."""
        archived: list[ArchivedChatMessage] = []
        rooms_joined = ((sync_data.get("rooms") or {}).get("join")) or {}

        for room_id, rdata in rooms_joined.items():
            state_events = (rdata.get("state") or {}).get("events") or []
            timeline_events = (rdata.get("timeline") or {}).get("events") or []
            meta = self._update_room_meta(room_id, state_events)
            # State updates can also appear inside timeline events
            self._update_room_meta(room_id, [e for e in timeline_events if "state_key" in e])

            member_ids = list(meta.members.keys())
            room_batch: list[tuple[int, ArchivedChatMessage]] = []

            for ev in timeline_events:
                if ev.get("type") != "m.room.message":
                    continue
                sender = str(ev.get("sender") or "")
                event_id = str(ev.get("event_id") or "")
                content = ev.get("content") or {}
                if not event_id:
                    continue

                if is_management_room(sender=sender, room_members=member_ids):
                    self.stats["skipped_management"] += 1
                    continue

                platform = detect_bridge_platform(
                    sender=sender,
                    room_members=member_ids,
                    bridge_protocol=meta.bridge_protocol,
                )
                if platform is None:
                    self.stats["skipped_unbridged"] += 1
                    continue

                msgtype = str(content.get("msgtype") or "m.text")
                kind = "text"
                asr_conf: float | None = None
                if msgtype in ("m.text", "m.notice", "m.emote"):
                    raw_text = str(content.get("body") or "").strip()
                elif msgtype == "m.audio":
                    kind = "voice"
                    mxc_url = str(content.get("url") or "")
                    if mxc_url.startswith("mxc://"):
                        try:
                            raw_text, asr_conf = self._transcribe_voice_note(mxc_url, token=token)
                        except Exception as exc:
                            self.stats["errors"] += 1
                            log.warning("Voice-note F25 transcription failed (%s): %s", event_id, exc)
                            raw_text = "[Wiadomość głosowa — błąd lokalnej transkrypcji]"
                    else:
                        raw_text = str(content.get("body") or "[Wiadomość głosowa]")
                elif msgtype == "m.image":
                    kind = "image"
                    caption = str(content.get("body") or "").strip()
                    raw_text = f"[Zdjęcie: {caption}]" if caption else "[Zdjęcie]"
                else:
                    continue

                if not raw_text:
                    continue

                safe_text = sanitize_untrusted(raw_text)
                sender_name = sanitize_untrusted(meta.members.get(sender) or sender.split(":", 1)[0].lstrip("@"))
                # Determine chat name & group flag
                non_owner_members = [
                    name for uid, name in meta.members.items() if not uid.lower().startswith(f"@{owner.lower()}:")
                ]
                is_group = len(meta.members) > 2
                chat_name = sanitize_untrusted(meta.name or (non_owner_members[0] if non_owner_members else room_id))

                ts_ms = ev.get("origin_server_ts")
                sent_at = (
                    dt.datetime.fromtimestamp(float(ts_ms) / 1000.0, tz=dt.timezone.utc)
                    if ts_ms
                    else (now or dt.datetime.now(dt.timezone.utc))
                )

                msg_id = self.store.save_archived_message(
                    platform=platform,
                    external_event_id=event_id,
                    chat_id=room_id,
                    chat_name=chat_name,
                    is_group=is_group,
                    sender_name=sender_name,
                    owner_user_id=owner,
                    kind=kind,
                    content=safe_text,
                    asr_confidence=asr_conf,
                    sent_at=sent_at,
                )
                msg = ArchivedChatMessage(
                    platform=platform,
                    external_event_id=event_id,
                    chat_id=room_id,
                    chat_name=chat_name,
                    is_group=is_group,
                    sender_name=sender_name,
                    owner_user_id=owner,
                    kind=kind,
                    content=safe_text,
                    asr_confidence=asr_conf,
                    sent_at=sent_at,
                )
                if msg_id is not None:
                    self.stats["messages_archived"] += 1
                    archived.append(msg)
                    room_batch.append((msg_id, msg))

            # Triage & summarize new batch on local Gemma-4-12B (skip LLM flood on first historical catch-up)
            if room_batch and self.llm is not None and not initial_sync:
                self._triage_and_digest_room_batch(owner=owner, batch=room_batch, now=now)

        return archived

    def _triage_and_digest_room_batch(
        self,
        *,
        owner: str,
        batch: list[tuple[int, ArchivedChatMessage]],
        now: dt.datetime | None = None,
    ) -> None:
        assert self.llm is not None
        today_str = format_polish_today(now)
        first = batch[0][1]
        platform_label = "WhatsApp" if first.platform == "whatsapp" else "Messenger"
        source = f"{platform_label}: {first.chat_name}"
        audience = "domowników (Przemka i Marty)" if first.is_group else owner.capitalize()

        lines: list[str] = []
        msg_ids: list[int] = []
        for mid, m in batch:
            msg_ids.append(mid)
            hhmm = m.sent_at.astimezone().strftime("%H:%M")
            prefix = "[głosówka] " if m.kind == "voice" else ""
            lines.append(f"{hhmm} {m.sender_name}: {prefix}{m.content}")
        joined = sanitize_untrusted("\n".join(lines))

        action_today = False
        try:
            triage_resp = self.llm.run_skill(
                "needs-action-today",
                {"today": today_str, "source": source, "message": joined},
            )
            triage_raw = _extract_llm_text(triage_resp).strip().upper()
            action_today = triage_raw.startswith("TAK")
        except Exception as exc:
            self.stats["errors"] += 1
            log.warning("Gemma needs-action-today failed for %s: %s", source, exc)

        summary_text = ""
        deadline: str | None = None
        try:
            digest_resp = self.llm.run_skill(
                "message-digest",
                {"today": today_str, "audience": audience, "source": source, "messages": joined},
            )
            digest = _extract_llm_json(digest_resp)
            if isinstance(digest, dict):
                parts = [str(digest.get("summary") or "").strip()]
                pts = [str(p).strip() for p in (digest.get("points") or []) if str(p).strip()]
                if pts:
                    parts.append("; ".join(pts))
                if digest.get("action"):
                    parts.append(f"Działanie: {digest['action']}")
                summary_text = " ".join(p for p in parts if p).strip()
                due_val = digest.get("due")
                deadline = str(due_val).strip() if due_val else None
        except Exception as exc:
            self.stats["errors"] += 1
            log.warning("Gemma message-digest failed for %s: %s", source, exc)

        if not summary_text:
            summary_text = f"{source} — {first.sender_name}: {first.content[:180]}"

        urgency = "high" if action_today else "low"
        self.store.save_message_digest(
            platform=first.platform,
            chat_id=first.chat_id,
            chat_name=first.chat_name,
            owner_user_id=owner,
            summary=summary_text,
            action_today=action_today,
            urgency=urgency,
            deadline=deadline,
            source_msg_ids=msg_ids,
        )
        self.stats["digests_saved"] += 1

        if action_today and self.on_urgent_digest is not None:
            self.stats["urgent_alerts"] += 1
            try:
                self.on_urgent_digest(
                    {
                        "platform": first.platform,
                        "chat_name": first.chat_name,
                        "owner": owner,
                        "summary": summary_text,
                        "deadline": deadline,
                    }
                )
            except Exception as exc:
                log.warning("Urgent digest notification callback failed: %s", exc)

    def poll_once(self, *, timeout_ms: int = 3000) -> int:
        """Run one sync cycle across all configured resident Matrix accounts."""
        total = 0
        for owner, token in self.accounts:
            since = self._since.get(owner)
            if since is None and self._sync_token_get is not None:
                try:
                    since = self._sync_token_get(owner)
                except Exception as exc:
                    log.debug("Could not load sync token for %s: %s", owner, exc)
            initial = since is None
            data = self.client.sync(token=token, since=since, timeout_ms=0 if initial else timeout_ms)
            next_batch = str(data.get("next_batch") or "")
            archived = self.process_sync_response(owner, token, data, initial_sync=initial)
            total += len(archived)
            if next_batch:
                self._since[owner] = next_batch
                if self._sync_token_set is not None:
                    try:
                        self._sync_token_set(owner, next_batch)
                    except Exception as exc:
                        log.debug("Could not persist sync token for %s: %s", owner, exc)
        return total


class BridgeHealthMonitor:
    """F17 / U22 health monitor for Signal, Matrix Synapse, WhatsApp RO, and Messenger RO bridges."""

    def __init__(
        self,
        *,
        matrix_client: MatrixReadOnlyClient | None = None,
        signal_api_url: str = "",
        store: Any | None = None,
        on_status_drop: Callable[[str, str], None] | None = None,
    ) -> None:
        self.matrix_client = matrix_client
        self.signal_api_url = (signal_api_url or "").rstrip("/")
        self.store = store
        self.on_status_drop = on_status_drop
        self._last_status: dict[str, str] = {}

    def check_all(self) -> dict[str, dict[str, Any]]:
        results: dict[str, dict[str, Any]] = {}

        if self.signal_api_url:
            ok, code, info = self._probe_url(f"{self.signal_api_url}/v1/about")
            results["signal-api"] = {"status": "ok" if ok else "down", "http": code, "detail": info}

        if self.matrix_client is not None:
            for name, path in (
                ("matrix-synapse", "/health/synapse"),
                ("mautrix-whatsapp", "/health/mautrix-whatsapp"),
                ("mautrix-meta", "/health/mautrix-meta"),
            ):
                ok, code, info = self.matrix_client.probe_health(path)
                results[name] = {"status": "ok" if ok else "down", "http": code, "detail": info}

        for name, res in results.items():
            prev = self._last_status.get(name)
            cur = res["status"]
            self._last_status[name] = cur
            if self.store is not None:
                try:
                    self.store.upsert_bridge_health(bridge_name=name, status=cur, details=res)
                except Exception as exc:
                    log.debug("Could not persist bridge_health for %s: %s", name, exc)
            if prev == "ok" and cur != "ok" and self.on_status_drop is not None:
                try:
                    self.on_status_drop(name, f"Mostek {name} przestał odpowiadać (HTTP {res['http']}: {res['detail']})")
                except Exception as exc:
                    log.warning("Bridge alert callback failed for %s: %s", name, exc)
        return results

    @staticmethod
    def _probe_url(url: str, timeout: float = 5.0) -> tuple[bool, int, str]:
        req = urllib.request.Request(url, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return (200 <= resp.status < 300), int(resp.status), resp.read(200).decode("utf-8", "replace").strip()
        except urllib.error.HTTPError as exc:
            return False, int(exc.code), str(exc.reason)
        except Exception as exc:
            return False, 0, str(exc)


def build_local_voice_note_stt() -> STTBackend | None:
    """Lazy-build local Polish STT backend (Parakeet INT8 offline) for F25 chat voice notes."""
    models_dir = os.environ.get("ALFRED_STT_MODELS_DIR", "/models/stt")
    parakeet_dir = os.path.join(models_dir, "parakeet-tdt-0.6b-v3")
    if os.path.isdir(parakeet_dir):
        try:
            from audio.stt import SherpaOnnxBackend

            log.info("Loaded Parakeet INT8 STT for F25 chat voice notes from %s", parakeet_dir)
            return SherpaOnnxBackend(
                model_name="parakeet-tdt-0.6b-v3",
                model_dir=parakeet_dir,
                model_type="transducer",
                num_threads=2,
            )
        except Exception as exc:
            log.warning("Could not load Parakeet STT for voice notes: %s", exc)
    return None

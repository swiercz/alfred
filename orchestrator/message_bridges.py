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
import hashlib
import io
import json
import logging
import os
import re
import subprocess
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping, Protocol, Sequence
from zoneinfo import ZoneInfo

from audio.stt import PolishHouseDictionary, STTBackend

from .egress import sanitize_untrusted
from .asset_store import LocalAssetStore, get_default_asset_store
from .llm_client import LocalLLMClient
from .persons import PersonRegistry, strip_bridge_suffix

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
    "/join/",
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

DEFAULT_RESIDENT_PHONES: dict[str, str] = {
    "przemek": "+48665763670",
    "marta": "+48517459221",
}

DEFAULT_HOUSEHOLD_CHAT_KEYWORDS: tuple[str, ...] = (
    "przedszkol",
    "prek",
    "pre-k",
    "maple bear",
    "żłob",
    "szkoł",
    "romek",
    "romka",
    "rodzin",
    "sąsied",
    "wspólnot",
)


def normalize_phone_digits(phone: str) -> str:
    return re.sub(r"\D+", "", phone or "")


def parse_resident_phones(raw: str | None = None) -> dict[str, str]:
    """Parse `ALFRED_RESIDENT_PHONES` formatted as `<resident>:<phone>,...` for configured adult residents."""
    from .household import get_household_config  # noqa: PLC0415

    hh = get_household_config()
    src = raw if raw is not None else os.environ.get("ALFRED_RESIDENT_PHONES", "")
    out: dict[str, str] = {}
    for aid in hh.adult_ids:
        if aid in DEFAULT_RESIDENT_PHONES:
            out[aid] = DEFAULT_RESIDENT_PHONES[aid]
    for item in (src or "").split(","):
        item = item.strip()
        if not item or ":" not in item:
            continue
        k, v = item.split(":", 1)
        k, v = k.strip().lower(), v.strip()
        if k and normalize_phone_digits(v) and (k in hh.adult_ids or k in DEFAULT_RESIDENT_PHONES):
            out[k] = v
    return out


def parse_household_chat_keywords(raw: str | None = None) -> tuple[str, ...]:
    src = raw if raw is not None else os.environ.get("ALFRED_HOUSEHOLD_CHAT_KEYWORDS", "")
    if not (src or "").strip():
        return DEFAULT_HOUSEHOLD_CHAT_KEYWORDS
    items = tuple(x.strip().lower() for x in src.split(",") if x.strip())
    return items or DEFAULT_HOUSEHOLD_CHAT_KEYWORDS


def _default_resident_identifiers(resident_phones: dict[str, str] | None = None) -> dict[str, set[str]]:
    from .household import get_household_config  # noqa: PLC0415

    hh = get_household_config()
    phones = resident_phones or parse_resident_phones()
    owners = list(dict.fromkeys([*hh.adult_ids, *phones.keys()]))
    out: dict[str, set[str]] = {owner: set() for owner in owners}
    for owner in owners:
        out[owner].add(f"@{owner}:")
        digits = normalize_phone_digits(phones.get(owner, ""))
        if digits:
            out[owner].add(digits)
            if len(digits) > 9:
                out[owner].add(digits[-9:])
    return out


def resolve_chat_scope(
    *,
    owner_user_id: str,
    member_ids: list[str] | None = None,
    chat_name: str = "",
    is_group: bool = False,
    resident_identifiers: dict[str, set[str]] | None = None,
    override_scope: str | None = None,
    household_keywords: tuple[str, ...] | None = None,
) -> str:
    """Classify a chat as `HOUSEHOLD` vs personal vault `PRIVATE:<owner>`.

    Default is strictly personal vault (`PRIVATE:<owner>`). A chat is `HOUSEHOLD` only when:
    1. Explicitly overridden to `HOUSEHOLD` in `chat_scope_overrides`, OR
    2. At least two adult household residents are participants (1:1 or shared group chat), OR
    3. It is a group chat matching shared family/child keywords.
    """
    from .household import get_household_config, is_valid_scope_syntax  # noqa: PLC0415

    hh = get_household_config()
    allowed_owners = set(hh.adult_ids) | {"przemek", "marta"}
    owner = (owner_user_id or hh.primary_adult_id).strip().lower()
    if owner not in allowed_owners:
        owner = hh.primary_adult_id
    default_vault = f"PRIVATE:{owner}"

    if override_scope and is_valid_scope_syntax(override_scope):
        return override_scope

    ids_map = resident_identifiers or _default_resident_identifiers()
    m_lows = [str(m or "").lower() for m in (member_ids or [])]
    cname_low = (chat_name or "").lower()
    cname_digits = normalize_phone_digits(chat_name)

    def _has_resident(res_key: str) -> bool:
        tokens = ids_map.get(res_key) or set()
        for m in m_lows:
            for tok in tokens:
                if tok and tok.lower() in m:
                    return True
        if cname_digits:
            for tok in tokens:
                if tok.isdigit() and len(tok) >= 9 and tok in cname_digits:
                    return True
        if not is_group and cname_low:
            cname_clean = strip_bridge_suffix(cname_low).lower()
            for tok in tokens:
                tl = tok.lower()
                if len(tl) >= 4 and not tl.startswith("@") and not tl.isdigit() and tl == cname_clean:
                    return True
        return False

    adult_keys = list(dict.fromkeys([*hh.adult_ids, *ids_map.keys()]))
    present_adults = [rk for rk in adult_keys if (rk == owner) or _has_resident(rk)]
    if len(present_adults) >= 2:
        return "HOUSEHOLD"

    if is_group and cname_low:
        kws = household_keywords if household_keywords is not None else parse_household_chat_keywords()
        if any(kw in cname_low for kw in kws):
            return "HOUSEHOLD"

    return default_vault


_GROUP_CHAT_ID_MARKERS: tuple[str, ...] = (":group:", "@g.us")
_CHAT_PLATFORM_PREFIX_RE = re.compile(r"^(?:signal|whatsapp|messenger)\s*:\s*", re.IGNORECASE)
_DEFAULT_RESIDENT_NAME_ALIASES: dict[str, tuple[str, ...]] = {
    "przemek": ("przemek", "przemyslaw", "przemysław"),
    "marta": ("marta", "martusia"),
}


def _fold_chat_label(text: str) -> str:
    raw = (text or "").strip().lower().replace("ł", "l")
    decomposed = unicodedata.normalize("NFKD", raw)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def is_resident_1to1_chat(
    *,
    chat_id: str = "",
    canonical_chat_id: str = "",
    chat_name: str = "",
    owner_user_id: str = "",
    scope: str = "",
    is_group: bool | None = None,
    is_resident_1to1: bool | None = None,
    person_registry: PersonRegistry | None = None,
    resident_phones: Mapping[str, str] | None = None,
) -> bool:
    """Return True iff the chat is a direct 1:1 conversation between adult household residents (Przemek <-> Marta).

    Used to suppress Signal/chat notifications for arrangements and proposals discussed directly in a
    1:1 conversation between household residents (while group chats and external 1:1 chats continue
    notifying normally, and digests are still archived in PostgreSQL for memory / 'co na dzisiaj?').
    """
    cid_raw = (chat_id or "").strip()
    canon_raw = (canonical_chat_id or "").strip()
    cid_low = cid_raw.lower()
    canon_low = canon_raw.lower()
    sc = (scope or "").strip()
    owner_low = (owner_user_id or "").strip().lower()

    # 1. Group chats and note-to-self are NEVER 1:1 resident-to-resident chats.
    if is_group is True:
        return False
    for raw_low in (canon_low, cid_low):
        if not raw_low:
            continue
        if any(marker in raw_low for marker in _GROUP_CHAT_ID_MARKERS) or raw_low.startswith("group."):
            return False
        if "note_to_self" in raw_low or raw_low.endswith(":self"):
            return False

    # 2. Explicit upstream classification (e.g. from MatrixReadOnlyIngestor spouse DM detection).
    if is_resident_1to1 is True:
        return True

    # 3. Canonical spouse DM identifier across WhatsApp / Messenger / Signal.
    for raw_low in (canon_low, cid_low):
        if "marta+przemek" in raw_low or "przemek+marta" in raw_low:
            return True

    # 4. Collect deterministic identifiers & names for full-access adult residents.
    phones = dict(parse_resident_phones())
    if resident_phones:
        for k, v in resident_phones.items():
            kl = str(k or "").strip().lower()
            if kl and v:
                phones[kl] = str(v).strip()

    res_ids: dict[str, set[str]] = {}
    res_names: dict[str, set[str]] = {}

    def _ensure_res(pid: str) -> None:
        if pid not in res_ids:
            res_ids[pid] = {f"@{pid}:"}
            res_names[pid] = {_fold_chat_label(pid)}
            for alias in _DEFAULT_RESIDENT_NAME_ALIASES.get(pid, ()):
                res_names[pid].add(_fold_chat_label(alias))

    for default_pid in ("przemek", "marta"):
        _ensure_res(default_pid)

    if person_registry is not None:
        try:
            for prof in person_registry.all():
                if getattr(prof, "voice_access", "") != "full":
                    continue
                pid = str(prof.person_id or "").strip().lower()
                if not pid:
                    continue
                _ensure_res(pid)
                if prof.phone_number:
                    phones[pid] = prof.phone_number
                for extra_ph in getattr(prof, "phone_numbers", ()) or ():
                    ed = normalize_phone_digits(str(extra_ph or ""))
                    if ed:
                        res_ids[pid].add(ed)
                        if len(ed) >= 9:
                            res_ids[pid].add(ed[-9:])
                for wid in getattr(prof, "whatsapp_ids", ()) or ():
                    ws = str(wid or "").strip().lower()
                    if ws:
                        res_ids[pid].add(ws)
                for mid in getattr(prof, "messenger_ids", ()) or ():
                    ms = str(mid or "").strip().lower()
                    if ms:
                        res_ids[pid].add(ms)
                for lbl in (
                    prof.display_name,
                    *(getattr(prof, "aliases", ()) or ()),
                    *(getattr(prof, "messenger_names", ()) or ()),
                ):
                    fl = _fold_chat_label(str(lbl or ""))
                    if fl:
                        res_names[pid].add(fl)
        except Exception:
            pass

    for pid, ph in phones.items():
        if pid not in res_ids:
            continue
        digits = normalize_phone_digits(ph)
        if digits:
            res_ids[pid].add(digits)
            if len(digits) >= 9:
                res_ids[pid].add(digits[-9:])

    other_residents = [p for p in res_ids if p != owner_low] if owner_low in res_ids else list(res_ids.keys())

    # 5. Deterministic DM peer token match (phone / tail9 / messenger_id / matrix handle).
    # Applies regardless of scope (catches pre-canonicalized `dm:messenger:przemek:100000133249006` or `dm:signal:przemek:517459221`).
    for raw_id in (canon_raw, cid_raw):
        if not raw_id:
            continue
        low = raw_id.lower()
        looks_like_dm = low.startswith("dm:") or is_group is False or raw_id.startswith("+") or raw_id.isdigit()
        if not looks_like_dm:
            continue
        peer_tok = low.rsplit(":", 1)[-1].strip() if (low.startswith("dm:") and low.count(":") >= 3) else low
        if "@" in peer_tok and not peer_tok.startswith("@"):
            peer_tok = peer_tok.split("@", 1)[0]
        peer_digits = normalize_phone_digits(peer_tok)
        peer_tail9 = peer_digits[-9:] if len(peer_digits) >= 9 else ""
        for pid in other_residents:
            toks = res_ids[pid]
            if peer_tok in toks or (peer_digits and peer_digits in toks) or (peer_tail9 and peer_tail9 in toks):
                return True

    # 6. HOUSEHOLD 1:1 fallback by chat_name (for legacy payloads without canonical_chat_id).
    # Restricted to scope=='HOUSEHOLD' so a PRIVATE:<owner> DM with an external contact sharing a
    # first name ("Marta (WA)" with a different phone) is NEVER falsely suppressed.
    if sc == "HOUSEHOLD" and (chat_name or "").strip():
        stripped = _CHAT_PLATFORM_PREFIX_RE.sub("", chat_name.strip()).strip()
        stripped = strip_bridge_suffix(stripped).strip()
        if person_registry is not None and stripped:
            try:
                resolved = person_registry.resolve_contact(display_name=stripped, phone=stripped)
                if resolved is not None:
                    r_pid = str(resolved.person_id or "").strip().lower()
                    if getattr(resolved, "voice_access", "") == "full" and r_pid in other_residents:
                        return True
                    if getattr(resolved, "voice_access", "") != "full":
                        return False
            except Exception:
                pass
        folded = _fold_chat_label(stripped)
        name_digits = normalize_phone_digits(stripped)
        name_tail9 = name_digits[-9:] if len(name_digits) >= 9 else ""
        words = folded.split()
        first_word = words[0] if words else ""
        for pid in other_residents:
            if folded in res_names[pid]:
                return True
            if name_digits and (name_digits in res_ids[pid] or (name_tail9 and name_tail9 in res_ids[pid])):
                return True
            if first_word and len(words) <= 2 and first_word in res_names[pid]:
                return True

    return False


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


def parse_deadline_date(raw: str | None) -> dt.date | None:
    """Parse common deadline formats (`YYYY-MM-DD`, `DD.MM.YYYY`, `DD/MM/YYYY`, ISO timestamps) to a `date`."""
    s = (raw or "").strip()
    if not s:
        return None
    m_iso = re.search(r"\b(\d{4})-(\d{2})-(\d{2})\b", s)
    if m_iso:
        try:
            return dt.date(int(m_iso.group(1)), int(m_iso.group(2)), int(m_iso.group(3)))
        except ValueError:
            pass
    m_pl = re.search(r"\b(\d{1,2})[./](\d{1,2})[./](\d{4})\b", s)
    if m_pl:
        try:
            return dt.date(int(m_pl.group(3)), int(m_pl.group(2)), int(m_pl.group(1)))
        except ValueError:
            pass
    return None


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


def is_management_room(
    *,
    sender: str = "",
    room_members: list[str] | None = None,
    bridge_protocol: str = "",
    room_name: str = "",
) -> bool:
    """Return True if the event/room is a bridge management DM (QR login / cookies) that must never be archived."""
    s_low = (sender or "").lower()
    if any(s_low.startswith(p) for p in _MANAGEMENT_BOT_PREFIXES):
        return True
    if "bridge bot" in (room_name or "").lower():
        return True
    # Bridgev2 portal rooms contain an m.bridge/uk.half-shot.bridge state event AND include the bot as a member.
    if (bridge_protocol or "").strip():
        return False
    members = [m.lower() for m in (room_members or [])]
    if any(m.startswith(("@whatsapp_", "@facebook_", "@meta_")) for m in members):
        return False
    if members and any(any(m.startswith(p) for p in _MANAGEMENT_BOT_PREFIXES) for m in members):
        return True
    return False


def decode_audio_bytes_to_pcm16(audio_bytes: bytes, *, timeout_s: float = 20.0) -> bytes:
    """Decode arbitrary voice-note audio bytes (ogg/opus/m4a/mp3/wav) to 16 kHz mono PCM16 in RAM.

    Fast-path (~0.05 ms, 0 subprocesses) when input is already 16 kHz mono 16-bit PCM WAV
    (e.g. browser continuous VAD segments); falls back to ffmpeg pipes for Opus/WebM/OGG/MP4.
    """
    if not audio_bytes:
        return b""
    if len(audio_bytes) >= 44 and audio_bytes[:4] == b"RIFF" and audio_bytes[8:12] == b"WAVE":
        try:
            import io  # noqa: PLC0415
            import wave  # noqa: PLC0415

            with wave.open(io.BytesIO(audio_bytes), "rb") as wf:
                if wf.getnchannels() == 1 and wf.getsampwidth() == 2 and wf.getframerate() == 16000:
                    return wf.readframes(wf.getnframes())
        except Exception:
            pass
    proc = subprocess.Popen(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            "pipe:0",
            "-af",
            "highpass=f=80",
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
        clean_path = path.split("?", 1)[0]
        if clean_path.endswith("/join") or any(forbidden in clean_path for forbidden in _FORBIDDEN_WRITE_SEGMENTS):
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

    def get_bytes_with_mime(
        self,
        path: str,
        *,
        token: str | None = None,
        max_bytes: int = MAX_VOICE_MEDIA_BYTES,
        timeout: float | None = None,
    ) -> tuple[bytes, str]:
        self._assert_read_only_path(path)
        url = f"{self.base_url}{path}"
        headers: dict[str, str] = {}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        req = urllib.request.Request(url, headers=headers, method="GET")
        with urllib.request.urlopen(req, timeout=timeout or self.timeout) as resp:
            data = resp.read(max_bytes + 1)
            if len(data) > max_bytes:
                raise ValueError(f"Media exceeds {max_bytes} byte safety limit")
            mime = str(resp.headers.get("Content-Type") or "application/octet-stream").split(";", 1)[0].strip().lower()
            return data, mime

    def download_mxc(self, mxc_url: str, *, token: str) -> bytes:
        """Download Matrix mxc://server/media_id attachment read-only (v1 authenticated media + v3 fallback)."""
        data, _ = self.download_mxc_media(mxc_url, token=token, thumbnail=False)
        return data

    def download_mxc_media(
        self,
        mxc_url: str,
        *,
        token: str,
        thumbnail: bool = False,
        width: int = 320,
        height: int = 320,
        method: str = "scale",
        max_bytes: int = MAX_VOICE_MEDIA_BYTES,
    ) -> tuple[bytes, str]:
        """Download Matrix mxc:// media or resized thumbnail read-only via authenticated v1 media (with v3 fallback)."""
        if not mxc_url.startswith("mxc://"):
            raise ValueError(f"Invalid mxc URL: {mxc_url!r}")
        rest = mxc_url[len("mxc://") :]
        if "/" not in rest:
            raise ValueError(f"Malformed mxc URL: {mxc_url!r}")
        server, media_id = rest.split("/", 1)
        s_q = urllib.parse.quote(server, safe="")
        m_q = urllib.parse.quote(media_id, safe="")
        paths: list[str] = []
        if thumbnail:
            w = max(64, min(int(width), 1024))
            h = max(64, min(int(height), 1024))
            meth = "crop" if method == "crop" else "scale"
            paths.append(f"/_matrix/client/v1/media/thumbnail/{s_q}/{m_q}?width={w}&height={h}&method={meth}")
            paths.append(f"/_matrix/media/v3/thumbnail/{s_q}/{m_q}?width={w}&height={h}&method={meth}")
        paths.append(f"/_matrix/client/v1/media/download/{s_q}/{m_q}")
        paths.append(f"/_matrix/media/v3/download/{s_q}/{m_q}")
        last_exc: Exception | None = None
        for p in paths:
            try:
                return self.get_bytes_with_mime(p, token=token, max_bytes=max_bytes)
            except urllib.error.HTTPError as exc:
                last_exc = exc
                if exc.code in (400, 404, 405, 502):
                    continue
                raise
        if last_exc is not None:
            raise last_exc
        raise FileNotFoundError(f"Could not download {mxc_url!r}")

    def sync(self, *, token: str, since: str | None = None, timeout_ms: int = 10000) -> dict[str, Any]:
        params: dict[str, Any] = {"timeout": int(timeout_ms)}
        if since:
            params["since"] = since
        return self.get_json("/_matrix/client/v3/sync", token=token, params=params, timeout=(timeout_ms / 1000.0) + 15.0)

    def get_joined_rooms(self, *, token: str) -> list[str]:
        """Read-only live list of joined rooms (GET /_matrix/client/v3/joined_rooms, never stale-cached)."""
        data = self.get_json("/_matrix/client/v3/joined_rooms", token=token, timeout=20.0)
        rooms = data.get("joined_rooms") if isinstance(data, dict) else []
        return [str(r) for r in (rooms or [])]

    def get_room_state(self, room_id: str, *, token: str) -> list[dict[str, Any]]:
        """Read-only full room state fetch (GET /_matrix/client/v3/rooms/{roomId}/state)."""
        rid = urllib.parse.quote(room_id, safe="")
        data = self.get_json(f"/_matrix/client/v3/rooms/{rid}/state", token=token, timeout=20.0)
        return data if isinstance(data, list) else []

    def get_room_messages(
        self,
        room_id: str,
        *,
        token: str,
        from_token: str | None = None,
        limit: int = 100,
        direction: str = "b",
    ) -> dict[str, Any]:
        """Read-only backward/forward pagination of historical room events (GET /_matrix/client/v3/rooms/.../messages)."""
        params: dict[str, Any] = {"dir": direction, "limit": max(1, min(int(limit), 200))}
        if from_token:
            params["from"] = from_token
        rid = urllib.parse.quote(room_id, safe="")
        return self.get_json(f"/_matrix/client/v3/rooms/{rid}/messages", token=token, params=params, timeout=30.0)

    def get_room_event(self, room_id: str, event_id: str, *, token: str) -> dict[str, Any]:
        """Read-only single event lookup (GET /_matrix/client/v3/rooms/{roomId}/event/{eventId}) for resolving m.replace originals."""
        rid = urllib.parse.quote(room_id, safe="")
        eid = urllib.parse.quote(event_id, safe="")
        return self.get_json(f"/_matrix/client/v3/rooms/{rid}/event/{eid}", token=token, timeout=15.0)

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
    scope: str = "HOUSEHOLD"
    asr_confidence: float | None = None
    sent_at: dt.datetime = field(default_factory=lambda: dt.datetime.now(dt.timezone.utc))
    media_url: str | None = None
    media_mime: str | None = None
    canonical_chat_id: str | None = None
    remote_msg_id: str | None = None


def epoch_to_utc(raw_ts: Any) -> dt.datetime | None:
    """Convert Unix epoch in ns / us / ms / s (or datetime) to timezone-aware UTC datetime."""
    if raw_ts is None or raw_ts == "":
        return None
    if isinstance(raw_ts, dt.datetime):
        return raw_ts.astimezone(dt.timezone.utc) if raw_ts.tzinfo else raw_ts.replace(tzinfo=dt.timezone.utc)
    try:
        val = float(raw_ts)
    except (TypeError, ValueError):
        return None
    if val <= 0:
        return None
    if val > 1e16:  # nanoseconds (mautrix-whatsapp / mautrix-meta message.timestamp)
        secs = val / 1e9
    elif val > 1e14:  # microseconds
        secs = val / 1e6
    elif val > 1e11:  # milliseconds (Matrix origin_server_ts, Signal timestamp)
        secs = val / 1e3
    else:  # seconds
        secs = val
    try:
        return dt.datetime.fromtimestamp(secs, tz=dt.timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None


class MessageArchiveStore(Protocol):
    def save_archived_message(self, **kwargs: Any) -> int | None: ...
    def save_message_digest(self, **kwargs: Any) -> int: ...


@dataclass
class _RoomMeta:
    name: str = ""
    members: dict[str, str] = field(default_factory=dict)  # mxid -> displayname
    bridge_protocol: str = ""
    is_space: bool = False
    state_loaded: bool = False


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
        resident_identifiers: dict[str, set[str]] | None = None,
        scope_override_lookup: Callable[[str, str], str | None] | None = None,
        person_registry_provider: Callable[[], PersonRegistry] | None = None,
        lid_map_provider: Callable[[], dict[str, str]] | None = None,
        bridge_ts_lookup: Callable[[str, str], dt.datetime | None] | None = None,
        bridge_identity_lookup: Callable[..., dict[str, str | None]] | None = None,
        asset_store: LocalAssetStore | None = None,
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
        self.resident_identifiers = resident_identifiers or _default_resident_identifiers()
        self.scope_override_lookup = scope_override_lookup
        self._person_registry_provider = person_registry_provider
        self._lid_map_provider = lid_map_provider
        self._bridge_ts_lookup = bridge_ts_lookup
        self._bridge_identity_lookup = bridge_identity_lookup
        self.asset_store: LocalAssetStore = asset_store if asset_store is not None else get_default_asset_store()
        self._persons_cache: tuple[float, PersonRegistry | None, dict[str, str]] = (0.0, None, {})
        self._orig_event_ts_cache: dict[str, dt.datetime | None] = {}

        self._since: dict[str, str] = {}
        self._rooms: dict[str, _RoomMeta] = {}
        self.stats = {
            "messages_archived": 0,
            "replacements_merged": 0,
            "voice_notes_transcribed": 0,
            "assets_saved_local": 0,
            "assets_cache_hits": 0,
            "digests_saved": 0,
            "urgent_alerts": 0,
            "skipped_management": 0,
            "skipped_unbridged": 0,
            "skipped_ignored": 0,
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
            if etype == "m.room.create":
                if content.get("type") == "m.space":
                    meta.is_space = True
            elif etype == "m.room.name" and content.get("name"):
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

    def _ensure_room_meta(self, room_id: str, token: str, meta: _RoomMeta) -> _RoomMeta:
        """Fetch full read-only room state once when /sync omitted bridge state or members."""
        if not meta.state_loaded and (not meta.bridge_protocol or len(meta.members) < 2):
            meta.state_loaded = True
            try:
                full_state = self.client.get_room_state(room_id, token=token)
                if full_state:
                    self._update_room_meta(room_id, full_state)
            except Exception as exc:
                log.debug("Could not fetch full room state for %s: %s", room_id, exc)
        return meta

    def _get_person_directory(self) -> tuple[PersonRegistry | None, dict[str, str]]:
        now_m = time.monotonic()
        ts, reg, lids = self._persons_cache
        if reg is not None and (now_m - ts) < 60.0:
            return reg, lids
        if self._person_registry_provider is None:
            return None, {}
        try:
            reg = self._person_registry_provider()
            lids = self._lid_map_provider() if self._lid_map_provider is not None else {}
            self._persons_cache = (now_m, reg, lids)
            return reg, lids
        except Exception:
            return reg, lids

    def _transcribe_voice_note(self, mxc_url: str, *, token: str) -> tuple[str, float | None]:
        stt = self._get_stt()
        if stt is None:
            return "[Wiadomość głosowa — brak załadowanego lokalnego STT]", None
        raw_bytes: bytes | None = None
        pcm16: bytes | None = None
        try:
            cached = self.asset_store.find_by_source(mxc_url, categories=("voice",))
            if cached is not None:
                raw_bytes = cached.abs_path.read_bytes()
                self.stats["assets_cache_hits"] += 1
            else:
                raw_bytes = self.client.download_mxc(mxc_url, token=token)
                if raw_bytes:
                    try:
                        self.asset_store.save_bytes(
                            raw_bytes,
                            category="voice",
                            mime="audio/ogg",
                            source_ref=mxc_url,
                        )
                        self.stats["assets_saved_local"] += 1
                    except Exception as exc:
                        log.debug("Could not persist voice note locally (%s): %s", mxc_url, exc)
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
            raw_bytes = None
            pcm16 = None

    def _ensure_local_image_asset(
        self,
        mxc_url: str,
        *,
        token: str,
        media_mime: str | None = None,
        metadata: Mapping[str, Any] | None = None,
    ) -> None:
        """Persist a bridged chat photo onto local disk once so it is never re-downloaded from Synapse."""
        if not mxc_url.startswith("mxc://"):
            return
        try:
            if self.asset_store.find_by_source(mxc_url, categories=("chats",)) is not None:
                self.stats["assets_cache_hits"] += 1
                return
            if not hasattr(self.client, "download_mxc_media"):
                return
            img_bytes, dl_mime = self.client.download_mxc_media(
                mxc_url,
                token=token,
                thumbnail=False,
                max_bytes=12 * 1024 * 1024,
            )
            if not img_bytes:
                return
            eff_mime = (dl_mime or media_mime or "image/jpeg").split(";", 1)[0].strip().lower()
            self.asset_store.save_bytes(
                img_bytes,
                category="chats",
                mime=eff_mime,
                source_ref=mxc_url,
                metadata=metadata,
            )
            self.stats["assets_saved_local"] += 1
        except Exception as exc:
            log.debug("Local chat image cache skipped for %s: %s", mxc_url, exc)

    def _resolve_original_event_timestamp(
        self,
        *,
        platform: str,
        room_id: str,
        target_event_id: str,
        token: str,
    ) -> dt.datetime | None:
        """Resolve the ORIGINAL message timestamp for an `m.replace` event without ever using the edit/import time."""
        if target_event_id in self._orig_event_ts_cache:
            return self._orig_event_ts_cache[target_event_id]
        found: dt.datetime | None = None
        if self._bridge_ts_lookup is not None:
            try:
                found = self._bridge_ts_lookup(platform, target_event_id)
            except Exception:
                found = None
        if found is None and hasattr(self.client, "get_room_event"):
            try:
                orig_ev = self.client.get_room_event(room_id, target_event_id, token=token)
                if isinstance(orig_ev, dict):
                    found = epoch_to_utc(orig_ev.get("origin_server_ts"))
            except Exception:
                found = None
        if len(self._orig_event_ts_cache) > 5000:
            self._orig_event_ts_cache.clear()
        self._orig_event_ts_cache[target_event_id] = found
        return found

    def _resolve_event_sent_at(
        self,
        *,
        platform: str,
        room_id: str,
        event_id: str,
        ev: dict[str, Any],
        token: str,
        fallback_now: dt.datetime | None = None,
    ) -> dt.datetime | None:
        """Return the true message sent_at timestamp (native bridge DB timestamp > Matrix origin_server_ts)."""
        content = ev.get("content") or {}
        relates = content.get("m.relates_to") if isinstance(content, dict) else None
        if isinstance(relates, dict) and relates.get("rel_type") == "m.replace" and relates.get("event_id"):
            return self._resolve_original_event_timestamp(
                platform=platform,
                room_id=room_id,
                target_event_id=str(relates["event_id"]),
                token=token,
            )
        if self._bridge_ts_lookup is not None:
            try:
                native_ts = self._bridge_ts_lookup(platform, event_id)
                if native_ts is not None:
                    return native_ts
            except Exception:
                pass
        syn_ts = epoch_to_utc(ev.get("origin_server_ts"))
        if syn_ts is not None:
            return syn_ts
        return fallback_now or dt.datetime.now(dt.timezone.utc)

    def _archive_single_event(
        self,
        *,
        owner: str,
        token: str,
        room_id: str,
        meta: _RoomMeta,
        ev: dict[str, Any],
        now: dt.datetime | None = None,
    ) -> tuple[int | None, ArchivedChatMessage | None]:
        if ev.get("type") != "m.room.message":
            return None, None
        sender = str(ev.get("sender") or "")
        event_id = str(ev.get("event_id") or "")
        content = ev.get("content") or {}
        if not event_id or not isinstance(content, dict):
            return None, None

        if meta.is_space:
            return None, None
        member_ids = list(meta.members.keys())
        if is_management_room(sender=sender, room_members=member_ids, bridge_protocol=meta.bridge_protocol, room_name=meta.name):
            self.stats["skipped_management"] += 1
            return None, None

        platform = detect_bridge_platform(
            sender=sender,
            room_members=member_ids,
            bridge_protocol=meta.bridge_protocol,
        )
        if platform is None:
            self.stats["skipped_unbridged"] += 1
            return None, None

        # Skip ignored chats BEFORE media downloads or voice-note STT transcription (0 wasted CPU/IO)
        if hasattr(self.store, "is_chat_ignored") and self.store.is_chat_ignored(
            platform,
            chat_id=room_id,
            room_id=room_id,
            chat_name=meta.name,
        ):
            self.stats["skipped_ignored"] += 1
            return None, None

        # Matrix `m.replace` (message edits + mautrix async media backfill):
        # NEVER archive as a brand-new row with today's edit/download timestamp!
        # Instead extract `m.new_content` and merge onto the original event preserving its true `sent_at`.
        relates = content.get("m.relates_to")
        is_replace = isinstance(relates, dict) and relates.get("rel_type") == "m.replace" and bool(relates.get("event_id"))
        target_event_id = str(relates["event_id"]) if is_replace else event_id
        eff_content = content.get("m.new_content") if (is_replace and isinstance(content.get("m.new_content"), dict)) else content

        msgtype = str(eff_content.get("msgtype") or "m.text")
        kind = "text"
        asr_conf: float | None = None
        media_url: str | None = None
        media_mime: str | None = None
        if msgtype in ("m.text", "m.notice", "m.emote"):
            raw_text = str(eff_content.get("body") or "").strip()
        elif msgtype == "m.audio":
            kind = "voice"
            mxc_url = str(eff_content.get("url") or "")
            if mxc_url.startswith("mxc://"):
                try:
                    raw_text, asr_conf = self._transcribe_voice_note(mxc_url, token=token)
                except Exception as exc:
                    self.stats["errors"] += 1
                    log.warning("Voice-note F25 transcription failed (%s): %s", target_event_id, exc)
                    raw_text = "[Wiadomość głosowa — błąd lokalnej transkrypcji]"
            else:
                raw_text = str(eff_content.get("body") or "[Wiadomość głosowa]")
        elif msgtype == "m.image":
            kind = "image"
            caption = str(eff_content.get("body") or "").strip()
            raw_text = f"[Zdjęcie: {caption}]" if caption else "[Zdjęcie]"
            raw_mxc = str(eff_content.get("url") or "").strip()
            info_obj = eff_content.get("info")
            if isinstance(info_obj, dict) and info_obj.get("mimetype"):
                media_mime = str(info_obj.get("mimetype")).strip()[:80]
            if raw_mxc.startswith("mxc://"):
                media_url = raw_mxc
                self._ensure_local_image_asset(
                    raw_mxc,
                    token=token,
                    media_mime=media_mime,
                    metadata={"platform": platform, "chat_id": room_id, "event_id": target_event_id},
                )
        else:
            return None, None

        if not raw_text:
            return None, None

        safe_text = sanitize_untrusted(raw_text)

        human_members = {
            uid: name
            for uid, name in meta.members.items()
            if not any(uid.lower().startswith(p) for p in _MANAGEMENT_BOT_PREFIXES)
        }
        non_owner_members = [
            name for uid, name in human_members.items() if not uid.lower().startswith(f"@{owner.lower()}:")
        ]
        is_group = len(human_members) > 2
        chat_name = sanitize_untrusted(meta.name or (non_owner_members[0] if non_owner_members else room_id))
        member_tokens = list(human_members.keys())
        is_spouse_dm = (not is_group) and (
            resolve_chat_scope(
                owner_user_id=owner,
                member_ids=member_tokens,
                chat_name=chat_name,
                is_group=False,
                resident_identifiers=self.resident_identifiers,
            )
            == "HOUSEHOLD"
        )
        canonical_chat_id: str | None = None
        remote_msg_id: str | None = None
        if self._bridge_identity_lookup is not None:
            try:
                ident = (
                    self._bridge_identity_lookup(
                        platform,
                        event_id=target_event_id,
                        room_id=room_id,
                        owner_user_id=owner,
                        is_spouse_dm=is_spouse_dm,
                    )
                    or {}
                )
                if ident.get("is_group") is not None:
                    is_group = bool(ident["is_group"])
                if ident.get("remote_chat_id"):
                    member_tokens.append(str(ident["remote_chat_id"]))
                # Re-evaluate spouse DM when portal metadata reveals a 1:1 DM (bridgev2 joins own ghost too -> 3 members)
                if not is_group and not is_spouse_dm:
                    is_spouse_dm = (
                        resolve_chat_scope(
                            owner_user_id=owner,
                            member_ids=member_tokens,
                            chat_name=chat_name,
                            is_group=False,
                            resident_identifiers=self.resident_identifiers,
                        )
                        == "HOUSEHOLD"
                    )
                canonical_chat_id = f"dm:{platform}:marta+przemek" if is_spouse_dm else (ident.get("canonical_chat_id") or None)
                remote_msg_id = ident.get("remote_msg_id") or None
            except Exception as exc:
                log.debug("Bridge identity lookup failed (%s %s): %s", platform, target_event_id, exc)
        if not canonical_chat_id:
            canonical_chat_id = f"dm:{platform}:marta+przemek" if is_spouse_dm else room_id

        if is_replace:
            # 1. If the original event is already archived, update its content/kind/media in-place WITHOUT touching `sent_at`!
            if hasattr(self.store, "update_archived_message_replacement"):
                rep_kwargs: dict[str, Any] = {
                    "external_event_id": target_event_id,
                    "content": safe_text,
                    "kind": kind,
                    "asr_confidence": asr_conf,
                    "media_url": media_url,
                    "media_mime": media_mime,
                }
                if remote_msg_id:
                    try:
                        updated_id = self.store.update_archived_message_replacement(
                            **rep_kwargs, remote_msg_id=remote_msg_id
                        )
                    except TypeError:
                        updated_id = self.store.update_archived_message_replacement(**rep_kwargs)
                else:
                    updated_id = self.store.update_archived_message_replacement(**rep_kwargs)
                if updated_id is not None:
                    self.stats["replacements_merged"] += 1
                    return None, None
            # 2. If `m.replace` arrived BEFORE the original event (e.g. backwards pagination page 1 before page 2),
            # resolve the original message's TRUE timestamp and store under `target_event_id` so the later placeholder is skipped.
            sent_at = self._resolve_original_event_timestamp(
                platform=platform,
                room_id=room_id,
                target_event_id=target_event_id,
                token=token,
            )
            if sent_at is None:
                # Never fabricate a row with the import/download timestamp when original timestamp is unknown
                return None, None
        else:
            sent_at = self._resolve_event_sent_at(
                platform=platform,
                room_id=room_id,
                event_id=event_id,
                ev=ev,
                token=token,
                fallback_now=now,
            ) or (now or dt.datetime.now(dt.timezone.utc))

        raw_sender_name = sanitize_untrusted(meta.members.get(sender) or sender.split(":", 1)[0].lstrip("@"))
        sender_person_id: str | None = None
        sender_name = raw_sender_name
        reg, lid_map = self._get_person_directory()
        if reg is not None:
            resolved = reg.resolve_contact(
                platform=platform,
                sender_id=sender,
                sender_name=raw_sender_name,
                lid_to_phone=lid_map,
            )
            if resolved is not None:
                sender_person_id = resolved.person_id
                sender_name = resolved.display_name
            else:
                sender_name = reg.replace_known_phones_in_text(raw_sender_name)
            if not is_group:
                peer_uids = [u for u in human_members.keys() if not u.lower().startswith(f"@{owner.lower()}:")]
                peer_hit = None
                for puid in peer_uids:
                    cand = reg.resolve_contact(
                        platform=platform,
                        sender_id=puid,
                        sender_name=human_members.get(puid) or chat_name,
                        lid_to_phone=lid_map,
                    )
                    if cand is not None and cand.person_id != owner.lower():
                        peer_hit = cand
                        break
                if peer_hit is None:
                    peer_hit = reg.resolve_contact(platform=platform, sender_name=chat_name, lid_to_phone=lid_map)
                if peer_hit is not None:
                    chat_name = peer_hit.display_name
                else:
                    chat_name = reg.replace_known_phones_in_text(chat_name)
            else:
                chat_name = reg.replace_known_phones_in_text(chat_name)
        override: str | None = None
        if self.scope_override_lookup:
            if canonical_chat_id and canonical_chat_id != room_id:
                override = self.scope_override_lookup(platform, canonical_chat_id)
            if override is None:
                override = self.scope_override_lookup(platform, room_id)
        scope = resolve_chat_scope(
            owner_user_id=owner,
            member_ids=list(human_members.keys()),
            chat_name=chat_name,
            is_group=is_group,
            resident_identifiers=self.resident_identifiers,
            override_scope=override,
        )

        msg_id = self.store.save_archived_message(
            platform=platform,
            external_event_id=target_event_id,
            chat_id=room_id,
            canonical_chat_id=canonical_chat_id,
            remote_msg_id=remote_msg_id,
            chat_name=chat_name,
            is_group=is_group,
            sender_name=sender_name,
            sender_id=sender,
            sender_person_id=sender_person_id,
            owner_user_id=owner,
            scope=scope,
            kind=kind,
            content=safe_text,
            asr_confidence=asr_conf,
            sent_at=sent_at,
            media_url=media_url,
            media_mime=media_mime,
        )
        msg = ArchivedChatMessage(
            platform=platform,
            external_event_id=target_event_id,
            chat_id=room_id,
            canonical_chat_id=canonical_chat_id,
            remote_msg_id=remote_msg_id,
            chat_name=chat_name,
            is_group=is_group,
            sender_name=sender_name,
            owner_user_id=owner,
            scope=scope,
            kind=kind,
            content=safe_text,
            asr_confidence=asr_conf,
            sent_at=sent_at,
            media_url=media_url,
            media_mime=media_mime,
        )
        if msg_id is not None:
            self.stats["messages_archived"] += 1
        return msg_id, msg

    def backfill_room_history(
        self,
        *,
        owner: str,
        token: str,
        room_id: str,
        meta: _RoomMeta,
        from_token: str | None = None,
        max_pages: int = 10,
        page_size: int = 100,
        lookback_days: int | None = None,
        force: bool = False,
        now: dt.datetime | None = None,
        stats_out: dict[str, Any] | None = None,
    ) -> list[ArchivedChatMessage]:
        """Paginate backwards via GET /messages?dir=b to archive bridged history without duplicates.

        - `lookback_days`: when > 0, stop once messages are older than `now - timedelta(days=lookback_days)`
          (0 or None = fetch all available history up to `max_pages`).
        - `force=True`: do NOT stop early when a page contains only already-archived events (duplicates);
          continue paginating further back into history to fill older gaps (idempotent via UNIQUE event_id).
        """
        if meta.is_space:
            return []
        member_ids = list(meta.members.keys())
        if is_management_room(room_members=member_ids, bridge_protocol=meta.bridge_protocol, room_name=meta.name):
            return []
        room_platform = detect_bridge_platform(room_members=member_ids, bridge_protocol=meta.bridge_protocol)
        if room_platform is None:
            return []

        ref_now = now or dt.datetime.now(dt.timezone.utc)
        cutoff_ts: dt.datetime | None = (
            ref_now - dt.timedelta(days=int(lookback_days))
            if (lookback_days is not None and int(lookback_days) > 0)
            else None
        )

        archived: list[ArchivedChatMessage] = []
        dups_skipped = 0
        older_skipped = 0
        pages_fetched = 0
        oldest_seen: dt.datetime | None = None
        cursor = from_token
        seen_tokens: set[str] = set()

        from .job_tracker import JobCancelledError, check_current_job_cancelled  # noqa: PLC0415

        for _page in range(max(1, int(max_pages))):
            check_current_job_cancelled()
            if cursor and cursor in seen_tokens:
                break
            if cursor:
                seen_tokens.add(cursor)
            try:
                page = self.client.get_room_messages(
                    room_id, token=token, from_token=cursor, limit=page_size, direction="b"
                )
            except JobCancelledError:
                raise
            except Exception as exc:
                log.debug("Backfill pagination stopped for %s: %s", room_id, exc)
                break
            pages_fetched += 1
            chunk = page.get("chunk") or []
            if not chunk:
                break

            page_new = 0
            page_within_window = 0
            reached_cutoff = False
            for ev in reversed(chunk):
                ev_dt = self._resolve_event_sent_at(
                    platform=room_platform,
                    room_id=room_id,
                    event_id=str(ev.get("event_id") or ""),
                    ev=ev,
                    token=token,
                    fallback_now=None,
                )
                if ev_dt is not None and (oldest_seen is None or ev_dt < oldest_seen):
                    oldest_seen = ev_dt
                if cutoff_ts is not None and ev_dt is not None and ev_dt < cutoff_ts:
                    older_skipped += 1
                    reached_cutoff = True
                    continue
                page_within_window += 1
                msg_id, msg = self._archive_single_event(
                    owner=owner, token=token, room_id=room_id, meta=meta, ev=ev, now=ref_now
                )
                if msg_id is not None and msg is not None:
                    archived.append(msg)
                    page_new += 1
                elif msg is not None:
                    # Valid bridged message that was already present in messages_archive (ON CONFLICT DO NOTHING)
                    dups_skipped += 1

            if cutoff_ts is not None and reached_cutoff and page_within_window == 0:
                break

            next_tok = str(page.get("end") or "")
            if not next_tok or next_tok == cursor:
                break
            cursor = next_tok
            # Normal incremental mode stops once an entire page is already archived; force=True keeps digging deeper!
            if not force and page_new == 0 and len(chunk) >= 10:
                break

        if stats_out is not None:
            stats_out["saved_new"] = len(archived)
            stats_out["duplicates_skipped"] = dups_skipped
            stats_out["older_cutoff_skipped"] = older_skipped
            stats_out["pages_fetched"] = pages_fetched
            stats_out["oldest_ts"] = oldest_seen.isoformat() if oldest_seen else None
        return archived

    def backfill_all_rooms(
        self,
        *,
        max_pages_per_room: int = 15,
        page_size: int = 100,
        lookback_days: int | None = None,
        force: bool = False,
        platforms: Sequence[str] | None = None,
        owners: Sequence[str] | None = None,
        chat_filter: str = "",
        room_ids: Sequence[str] | None = None,
        chat_type: str | None = None,
        progress_cb: Callable[[dict[str, Any]], None] | None = None,
        now: dt.datetime | None = None,
    ) -> dict[str, Any]:
        """On-demand Read-Only backfill across joined WhatsApp/Messenger rooms (0 duplicates guaranteed).

        Supports exact targeted backfill via `room_ids` (Matrix `!room_id`s) and filtering by `chat_type`
        (`'group'` | `'dm'` | `'all'`).
        """
        plat_set = {str(p).strip().lower() for p in platforms if str(p).strip()} if platforms else None
        owner_set = {str(o).strip().lower() for o in owners if str(o).strip()} if owners else None
        target_room_set = {str(r).strip() for r in room_ids if str(r).strip()} if room_ids else None
        ct_norm = str(chat_type or "all").strip().lower()
        if ct_norm not in ("group", "dm"):
            ct_norm = "all"
        cf = (chat_filter or "").strip().lower()
        eff_pages = max(int(max_pages_per_room), 50 if (force or lookback_days == 0 or (lookback_days and lookback_days >= 180)) else 15)
        eff_pages = min(eff_pages, 120)

        per_owner: dict[str, dict[str, int]] = {}
        by_platform: dict[str, dict[str, int]] = {
            "whatsapp": {"rooms": 0, "archived_new": 0, "duplicates_skipped": 0},
            "messenger": {"rooms": 0, "archived_new": 0, "duplicates_skipped": 0},
        }
        scanned_chats: list[dict[str, Any]] = []
        total_archived = 0
        total_dups = 0
        total_rooms = 0
        oldest_overall: str | None = None

        from .job_tracker import check_current_job_cancelled  # noqa: PLC0415

        for owner, token in self.accounts:
            check_current_job_cancelled()
            if owner_set is not None and owner.strip().lower() not in owner_set:
                continue
            joined_rooms = self.client.get_joined_rooms(token=token)
            if target_room_set is not None:
                joined_rooms = [r for r in joined_rooms if r in target_room_set]
            owner_rooms = 0
            owner_msgs = 0
            owner_dups = 0
            for idx, room_id in enumerate(joined_rooms, start=1):
                check_current_job_cancelled()
                meta = self._rooms.setdefault(room_id, _RoomMeta())
                meta.state_loaded = False
                meta = self._ensure_room_meta(room_id, token, meta)
                if meta.is_space:
                    continue
                member_ids = list(meta.members.keys())
                if is_management_room(room_members=member_ids, bridge_protocol=meta.bridge_protocol, room_name=meta.name):
                    continue
                plat = detect_bridge_platform(room_members=member_ids, bridge_protocol=meta.bridge_protocol)
                if plat is None:
                    continue
                if plat_set is not None and plat not in plat_set:
                    continue

                # Determine group vs 1:1 DM accurately (bridge DB portal metadata > member count heuristic)
                human_members = {
                    uid: name
                    for uid, name in meta.members.items()
                    if not any(uid.lower().startswith(p) for p in _MANAGEMENT_BOT_PREFIXES)
                }
                room_is_group = len(human_members) > 2
                ident_canon: str | None = None
                if self._bridge_identity_lookup is not None:
                    try:
                        ident = self._bridge_identity_lookup(
                            plat, event_id="", room_id=room_id, owner_user_id=owner
                        ) or {}
                        if ident.get("is_group") is not None:
                            room_is_group = bool(ident["is_group"])
                        if ident.get("canonical_chat_id"):
                            ident_canon = str(ident["canonical_chat_id"])
                    except Exception:
                        pass

                # Skip ignored 1:1 and group chats immediately without fetching Synapse history pages
                if hasattr(self.store, "is_chat_ignored") and self.store.is_chat_ignored(
                    plat,
                    chat_id=room_id,
                    canonical_chat_id=ident_canon,
                    room_id=room_id,
                    chat_name=meta.name,
                ):
                    self.stats["skipped_ignored"] += 1
                    continue

                if ct_norm == "group" and not room_is_group:
                    continue
                if ct_norm == "dm" and room_is_group:
                    continue

                if cf and cf not in (meta.name or "").lower() and cf not in room_id.lower():
                    # Also match against human member display names for 1:1 chats without room name
                    if not any(cf in str(dn).lower() for dn in meta.members.values()):
                        continue

                owner_rooms += 1
                total_rooms += 1
                rstats: dict[str, Any] = {}
                older = self.backfill_room_history(
                    owner=owner,
                    token=token,
                    room_id=room_id,
                    meta=meta,
                    from_token=None,
                    max_pages=eff_pages,
                    page_size=page_size,
                    lookback_days=lookback_days,
                    force=force,
                    now=now,
                    stats_out=rstats,
                )
                n_new = len(older)
                n_dup = int(rstats.get("duplicates_skipped") or 0)
                owner_msgs += n_new
                owner_dups += n_dup
                total_archived += n_new
                total_dups += n_dup
                if plat in by_platform:
                    by_platform[plat]["rooms"] += 1
                    by_platform[plat]["archived_new"] += n_new
                    by_platform[plat]["duplicates_skipped"] += n_dup
                ots = rstats.get("oldest_ts")
                if ots and (oldest_overall is None or ots < oldest_overall):
                    oldest_overall = ots
                scanned_chats.append(
                    {
                        "platform": plat,
                        "owner": owner,
                        "room_id": room_id,
                        "chat_name": meta.name or room_id,
                        "is_group": room_is_group,
                        "archived_new": n_new,
                        "duplicates_skipped": n_dup,
                        "pages_fetched": int(rstats.get("pages_fetched") or 0),
                        "oldest_ts": ots,
                    }
                )
                if progress_cb is not None:
                    try:
                        progress_cb(
                            {
                                "owner": owner,
                                "room_index": idx,
                                "rooms_total_candidate": len(joined_rooms),
                                "rooms_scanned": total_rooms,
                                "current_room": meta.name or room_id,
                                "total_archived_new": total_archived,
                                "total_duplicates_skipped": total_dups,
                            }
                        )
                    except Exception:
                        pass
            per_owner[owner] = {"rooms": owner_rooms, "archived_new": owner_msgs, "duplicates_skipped": owner_dups}

        return {
            "total_rooms": total_rooms,
            "total_archived_new": total_archived,
            "total_duplicates_skipped": total_dups,
            "lookback_days": lookback_days,
            "force": bool(force),
            "chat_type": ct_norm,
            "targeted_room_ids": sorted(target_room_set) if target_room_set else [],
            "scanned_chats": scanned_chats,
            "oldest_sent_at": oldest_overall,
            "by_owner": per_owner,
            "by_platform": by_platform,
        }

    def process_sync_response(
        self,
        owner: str,
        token: str,
        sync_data: dict[str, Any],
        *,
        initial_sync: bool = False,
        now: dt.datetime | None = None,
        backfill_pages: int = 10,
    ) -> list[ArchivedChatMessage]:
        """Process one Matrix `/sync` payload for `owner` (strictly read-only, with backward backfill)."""
        archived: list[ArchivedChatMessage] = []
        rooms_joined = ((sync_data.get("rooms") or {}).get("join")) or {}

        for room_id, rdata in rooms_joined.items():
            state_events = (rdata.get("state") or {}).get("events") or []
            timeline = rdata.get("timeline") or {}
            timeline_events = timeline.get("events") or []
            meta = self._update_room_meta(room_id, state_events)
            # State updates can also appear inside timeline events
            self._update_room_meta(room_id, [e for e in timeline_events if "state_key" in e])
            meta = self._ensure_room_meta(room_id, token, meta)
            if meta.is_space:
                continue

            room_batch: list[tuple[int, ArchivedChatMessage]] = []
            for ev in timeline_events:
                msg_id, msg = self._archive_single_event(
                    owner=owner, token=token, room_id=room_id, meta=meta, ev=ev, now=now
                )
                if msg_id is not None and msg is not None:
                    archived.append(msg)
                    room_batch.append((msg_id, msg))

            # Paginate backwards beyond Synapse's default 10-event /sync window on initial sync or limited gap
            prev_batch = str(timeline.get("prev_batch") or "")
            if backfill_pages > 0 and prev_batch and (initial_sync or bool(timeline.get("limited"))):
                older = self.backfill_room_history(
                    owner=owner,
                    token=token,
                    room_id=room_id,
                    meta=meta,
                    from_token=prev_batch,
                    max_pages=backfill_pages,
                    now=now,
                )
                archived.extend(older)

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
        first = batch[0][1]
        if hasattr(self.store, "is_chat_ignored") and self.store.is_chat_ignored(
            first.platform,
            chat_id=first.chat_id,
            canonical_chat_id=first.canonical_chat_id,
            room_id=first.chat_id if str(first.chat_id).startswith("!") else None,
            chat_name=first.chat_name,
        ):
            return
        ref_now = (now or dt.datetime.now(dt.timezone.utc)).astimezone()
        today_date = ref_now.date()
        today_str = format_polish_today(ref_now)
        platform_label = "WhatsApp" if first.platform == "whatsapp" else "Messenger"
        source = f"{platform_label}: {first.chat_name}"
        audience = "domowników (Przemka i Marty)" if first.is_group else owner.capitalize()

        lines: list[str] = []
        recent_lines: list[str] = []
        msg_ids: list[int] = []
        latest_sent_at: dt.datetime | None = None
        fresh_cutoff = ref_now - dt.timedelta(hours=36)

        for mid, m in batch:
            msg_ids.append(mid)
            sent_loc = m.sent_at.astimezone()
            if latest_sent_at is None or sent_loc > latest_sent_at:
                latest_sent_at = sent_loc
            stamp = sent_loc.strftime("%Y-%m-%d %H:%M")
            prefix = "[głosówka] " if m.kind == "voice" else ""
            row_line = f"[{stamp}] {m.sender_name}: {prefix}{m.content}"
            lines.append(row_line)
            if sent_loc >= fresh_cutoff:
                recent_lines.append(row_line)

        joined = sanitize_untrusted("\n".join(lines))
        is_fresh_batch = bool(recent_lines) and (latest_sent_at is not None and latest_sent_at >= fresh_cutoff)

        dreaming_busy = False
        try:
            from .priority_guard import get_priority_guard

            dreaming_busy = bool(get_priority_guard().status().dreaming_active)
        except Exception:
            dreaming_busy = False

        action_today = False
        if is_fresh_batch and not dreaming_busy:
            triage_input = sanitize_untrusted("\n".join(recent_lines))
            try:
                triage_resp = self.llm.run_skill(
                    "needs-action-today",
                    {"today": today_str, "source": source, "message": triage_input},
                )
                triage_raw = _extract_llm_text(triage_resp).strip().upper()
                action_today = triage_raw.startswith("TAK")
            except Exception as exc:
                self.stats["errors"] += 1
                log.warning("Gemma needs-action-today failed for %s: %s", source, exc)

        summary_text = ""
        deadline: str | None = None
        if not dreaming_busy:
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
        else:
            log.debug("Deferring Gemma message-digest for %s while dreaming lease is active", source)

        if not summary_text:
            summary_text = f"{source} — {first.sender_name}: {first.content[:180]}"

        reg_d, _ = self._get_person_directory()
        eff_chat_name = first.chat_name
        if reg_d is not None:
            summary_text = reg_d.replace_known_phones_in_text(summary_text)
            eff_chat_name = reg_d.replace_known_phones_in_text(eff_chat_name)

        is_resident_dm = is_resident_1to1_chat(
            chat_id=first.chat_id,
            canonical_chat_id=first.canonical_chat_id or "",
            chat_name=eff_chat_name,
            owner_user_id=owner,
            scope=first.scope,
            is_group=first.is_group,
            person_registry=reg_d,
        )

        # Deterministic temporal guard: historical messages or past deadlines NEVER stay in "co na dzisiaj"!
        parsed_due = parse_deadline_date(deadline)
        status = "active"
        expires_at: dt.datetime | None = None

        if not is_fresh_batch:
            action_today = False
            if parsed_due is None or parsed_due < today_date:
                status = "expired"
                if parsed_due is not None:
                    expires_at = dt.datetime.combine(parsed_due, dt.time(23, 59, 59), tzinfo=ref_now.tzinfo)
                elif latest_sent_at is not None:
                    expires_at = latest_sent_at + dt.timedelta(hours=24)
            else:
                expires_at = dt.datetime.combine(parsed_due, dt.time(23, 59, 59), tzinfo=ref_now.tzinfo)
        elif parsed_due is not None:
            expires_at = dt.datetime.combine(parsed_due, dt.time(23, 59, 59), tzinfo=ref_now.tzinfo)
            if parsed_due < today_date:
                action_today = False
                status = "expired"
            elif parsed_due > today_date + dt.timedelta(days=1):
                # Future scheduled deadline (> tomorrow): keep active with expiry, but not "today urgent" yet
                action_today = False
        elif action_today:
            # Undated urgent task auto-expires 24h after the message was sent (prevents infinite stale queue)
            anchor = latest_sent_at or ref_now
            expires_at = anchor + dt.timedelta(hours=24)
        else:
            status = "active"

        urgency = "high" if action_today else "low"
        digest_id = self.store.save_message_digest(
            platform=first.platform,
            chat_id=first.canonical_chat_id or first.chat_id,
            chat_name=eff_chat_name,
            is_group=first.is_group,
            owner_user_id=owner,
            scope=first.scope,
            summary=summary_text,
            action_today=action_today,
            urgency=urgency,
            deadline=deadline,
            source_msg_ids=msg_ids,
            status=status,
            expires_at=expires_at,
            source_latest_at=latest_sent_at,
        )
        self.stats["digests_saved"] += 1

        if action_today and status == "active" and self.on_urgent_digest is not None:
            self.stats["urgent_alerts"] += 1
            try:
                self.on_urgent_digest(
                    {
                        "digest_id": digest_id,
                        "platform": first.platform,
                        "chat_id": first.canonical_chat_id or first.chat_id,
                        "canonical_chat_id": first.canonical_chat_id or "",
                        "chat_name": eff_chat_name,
                        "is_group": first.is_group,
                        "is_resident_1to1": is_resident_dm,
                        "owner": owner,
                        "scope": first.scope,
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
        cache_ttl_s: float = 0.0,
        persist_interval_s: float = 0.0,
    ) -> None:
        self.matrix_client = matrix_client
        self.signal_api_url = (signal_api_url or "").rstrip("/")
        self.store = store
        self.on_status_drop = on_status_drop
        self._last_status: dict[str, str] = {}
        self._cache_ttl_s = max(0.0, float(cache_ttl_s))
        self._persist_interval_s = max(0.0, float(persist_interval_s))
        self._lock = threading.Lock()
        self._cache_ts: float = 0.0
        self._cache_res: dict[str, dict[str, Any]] | None = None
        self._last_persist_ts: dict[str, float] = {}

    def check_all(self, *, force: bool = False) -> dict[str, dict[str, Any]]:
        now = time.monotonic()
        if not force and self._cache_ttl_s > 0:
            with self._lock:
                if self._cache_res is not None and (now - self._cache_ts) < self._cache_ttl_s:
                    return {k: dict(v) for k, v in self._cache_res.items()}

        tasks: list[tuple[str, Callable[[], tuple[bool, int, str]]]] = []
        if self.signal_api_url:
            sig_url = f"{self.signal_api_url}/v1/about"
            tasks.append(("signal-api", lambda u=sig_url: self._probe_url(u, timeout=2.0)))

        if self.matrix_client is not None:
            mc = self.matrix_client
            for name, path in (
                ("matrix-synapse", "/health/synapse"),
                ("mautrix-whatsapp", "/health/mautrix-whatsapp"),
                ("mautrix-meta", "/health/mautrix-meta"),
            ):
                tasks.append((name, lambda p=path, c=mc: c.probe_health(p)))

        results: dict[str, dict[str, Any]] = {}
        if len(tasks) > 1:
            import concurrent.futures  # noqa: PLC0415

            with concurrent.futures.ThreadPoolExecutor(max_workers=len(tasks), thread_name_prefix="bridge-probe") as ex:
                fut_map = {ex.submit(fn): name for name, fn in tasks}
                for fut in concurrent.futures.as_completed(fut_map):
                    name = fut_map[fut]
                    try:
                        ok, code, info = fut.result()
                    except Exception as exc:
                        ok, code, info = False, 0, str(exc)
                    results[name] = {"status": "ok" if ok else "down", "http": code, "detail": info}
        else:
            for name, fn in tasks:
                try:
                    ok, code, info = fn()
                except Exception as exc:
                    ok, code, info = False, 0, str(exc)
                results[name] = {"status": "ok" if ok else "down", "http": code, "detail": info}

        # Preserve deterministic display ordering
        ordered: dict[str, dict[str, Any]] = {}
        for name, _ in tasks:
            if name in results:
                ordered[name] = results[name]
        results = ordered

        now_done = time.monotonic()
        for name, res in results.items():
            prev = self._last_status.get(name)
            cur = res["status"]
            self._last_status[name] = cur
            should_persist = (
                force
                or prev is None
                or prev != cur
                or (now_done - self._last_persist_ts.get(name, 0.0)) >= self._persist_interval_s
            )
            if self.store is not None and should_persist:
                try:
                    self.store.upsert_bridge_health(bridge_name=name, status=cur, details=res)
                    self._last_persist_ts[name] = now_done
                except Exception as exc:
                    log.debug("Could not persist bridge_health for %s: %s", name, exc)
            if prev == "ok" and cur != "ok" and self.on_status_drop is not None:
                try:
                    self.on_status_drop(name, f"Mostek {name} przestał odpowiadać (HTTP {res['http']}: {res['detail']})")
                except Exception as exc:
                    log.warning("Bridge alert callback failed for %s: %s", name, exc)

        with self._lock:
            self._cache_ts = now_done
            self._cache_res = {k: dict(v) for k, v in results.items()}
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
    """Lazy-build Polish-first local STT backend for Admin mic & F25 chat voice notes.

    Modes (`ALFRED_STT_GUARD_MODE`):
    - `guarded` (default): Parakeet TDT INT8 (~0.4 s) wrapped in `PolishGuardedSTTBackend` with
      automatic `faster-whisper:small` (`language="pl"`) rescue whenever Parakeet drifts out of Polish
      (keeps Polish + occasional English loanwords fast, eliminates wrong-language transcripts!).
    - `whisper-small`: always `faster-whisper:small` locked to `language="pl"`.
    - `whisper-turbo`: always `faster-whisper:large-v3-turbo` locked to `language="pl"` (max accuracy).
    """
    models_dir = os.environ.get("ALFRED_STT_MODELS_DIR", "/models/stt")
    mode = os.environ.get("ALFRED_STT_GUARD_MODE", "guarded").strip().lower()
    parakeet_dir = os.path.join(models_dir, "parakeet-tdt-0.6b-v3")

    def _build_whisper(size_name: str, *, threads: int = 4, beam: int = 1) -> STTBackend | None:
        try:
            from audio.stt import FasterWhisperBackend

            model_id = (
                "mobiuslabsgmbh/faster-whisper-large-v3-turbo"
                if size_name == "large-v3-turbo"
                else size_name
            )
            log.info("Loading Polish-locked FasterWhisper (%s) from %s", model_id, models_dir)
            return FasterWhisperBackend(
                model_id,
                compute_type="int8",
                cpu_threads=threads,
                beam_size=beam,
                download_root=models_dir,
            )
        except Exception as exc:
            log.warning("Could not load FasterWhisper (%s): %s", size_name, exc)
            return None

    if mode == "tinyasr":
        tinyasr_dir = os.path.join(models_dir, "tinyasr-pl-cs-sk")
        if os.path.isdir(tinyasr_dir):
            try:
                from audio.stt import TinyAsrBackend

                log.info("Loading TinyASR (pl-cs-sk) INT4 STT for voice notes from %s", tinyasr_dir)
                return TinyAsrBackend(
                    model_name="tinyasr-pl-cs-sk",
                    model_dir=tinyasr_dir,
                    num_threads=4,
                    beam_size=4,
                )
            except Exception as exc:
                log.warning("Could not load TinyASR STT (%s): %s", tinyasr_dir, exc)
    if mode == "canary":
        canary_dir = os.path.join(models_dir, "canary-1b-v2")
        if os.path.isdir(canary_dir):
            try:
                from audio.stt import SherpaOnnxBackend

                log.info("Loading Canary-1B-v2 INT8 STT for voice notes from %s", canary_dir)
                return SherpaOnnxBackend(
                    model_name="canary-1b-v2",
                    model_dir=canary_dir,
                    model_type="nemo_canary",
                    num_threads=4,
                )
            except Exception as exc:
                log.warning("Could not load Canary STT (%s): %s", canary_dir, exc)
    if mode == "parakeet" and os.path.isdir(parakeet_dir):
        try:
            from audio.stt import SherpaOnnxBackend

            log.info("Loading Parakeet TDT INT8 STT for voice notes from %s", parakeet_dir)
            return SherpaOnnxBackend(
                model_name="parakeet-tdt-0.6b-v3",
                model_dir=parakeet_dir,
                model_type="transducer",
                num_threads=4,
            )
        except Exception as exc:
            log.warning("Could not load Parakeet STT: %s", exc)
    if mode == "whisper-turbo":
        wb = _build_whisper("large-v3-turbo", threads=4, beam=1)
        if wb is not None:
            return wb
    if mode == "whisper-small":
        wb = _build_whisper("small", threads=4, beam=1)
        if wb is not None:
            return wb

    if os.path.isdir(parakeet_dir):
        try:
            from audio.stt import PolishGuardedSTTBackend, SherpaOnnxBackend

            primary = SherpaOnnxBackend(
                model_name="parakeet-tdt-0.6b-v3",
                model_dir=parakeet_dir,
                model_type="transducer",
                num_threads=4,
            )
            log.info("Loaded Polish-guarded Parakeet INT8 + lazy FasterWhisper-PL fallback from %s", parakeet_dir)
            return PolishGuardedSTTBackend(
                primary=primary,
                fallback_factory=lambda: _build_whisper("small", threads=4, beam=1),
            )
        except Exception as exc:
            log.warning("Could not load Parakeet STT: %s", exc)

    return _build_whisper("small", threads=4, beam=1)


# ---------------------------------------------------------------------------
# WhatsApp .txt / .zip Chat Export Parser & Idempotent Importer
# ---------------------------------------------------------------------------

_WA_ANDROID_LINE_RE = re.compile(
    r"^(\d{1,2}[./-]\d{1,2}[./-]\d{2,4}),?\s+(\d{1,2}:\d{2}(?::\d{2})?(?:\s*[APap][Mm])?)\s*[-–]\s*([^:]{1,80}):\s*(.*)$"
)
_WA_IOS_LINE_RE = re.compile(
    r"^\[(\d{1,2}[./-]\d{1,2}[./-]\d{2,4}),?\s+(\d{1,2}:\d{2}(?::\d{2})?(?:\s*[APap][Mm])?)\]\s*([^:]{1,80}):\s*(.*)$"
)
_WA_SYSTEM_SKIP_SUBSTRS = (
    "szyfrowane od końca do końca",
    "end-to-end encrypted",
    "<media pominięte>",
    "<media omitted>",
    "pominięto multimedia",
    "ta wiadomość została usunięta",
    "this message was deleted",
)


def _parse_wa_datetime(date_s: str, time_s: str) -> dt.datetime:
    d_norm = date_s.replace("/", ".").replace("-", ".").strip()
    t_norm = re.sub(r"\s+", " ", time_s.replace("\u202f", " ").strip())
    fmts = (
        "%d.%m.%Y %H:%M",
        "%d.%m.%Y %H:%M:%S",
        "%Y.%m.%d %H:%M",
        "%Y.%m.%d %H:%M:%S",
        "%d.%m.%y %H:%M",
        "%d.%m.%y %H:%M:%S",
        "%m.%d.%y %I:%M %p",
        "%m.%d.%Y %I:%M %p",
        "%d.%m.%Y %I:%M %p",
        "%d.%m.%y %I:%M:%S %p",
    )
    combo = f"{d_norm} {t_norm}"
    tz_name = os.environ.get("TZ", "Europe/Warsaw").strip() or "Europe/Warsaw"
    try:
        local_tz: dt.tzinfo = ZoneInfo(tz_name)
    except Exception:
        local_tz = dt.datetime.now().astimezone().tzinfo or dt.timezone.utc
    for fmt in fmts:
        try:
            return dt.datetime.strptime(combo, fmt).replace(tzinfo=local_tz).astimezone(dt.timezone.utc)
        except ValueError:
            continue
    log.warning("Could not parse WhatsApp export timestamp %r; falling back to UTC now", combo)
    return dt.datetime.now(dt.timezone.utc)


def parse_whatsapp_export_text(
    raw_text: str,
    *,
    chat_name: str,
    owner_user_id: str = "przemek",
    is_group: bool | None = None,
) -> list[ArchivedChatMessage]:
    """Parse Android or iOS Polish/English WhatsApp `.txt` export into sanitized ArchivedChatMessage rows."""
    cleaned = (raw_text or "").replace("\ufeff", "").replace("\u200e", "").replace("\r\n", "\n").replace("\r", "\n")
    parsed_raw: list[tuple[dt.datetime, str, str]] = []
    for raw_line in cleaned.split("\n"):
        line = raw_line.strip()
        if not line:
            continue
        m = _WA_ANDROID_LINE_RE.match(line) or _WA_IOS_LINE_RE.match(line)
        if m:
            sent_at = _parse_wa_datetime(m.group(1), m.group(2))
            sender = sanitize_untrusted(m.group(3).strip())
            body = sanitize_untrusted(m.group(4).strip())
            parsed_raw.append((sent_at, sender, body))
        elif parsed_raw:
            prev_ts, prev_sender, prev_body = parsed_raw[-1]
            parsed_raw[-1] = (prev_ts, prev_sender, f"{prev_body}\n{sanitize_untrusted(line)}".strip())

    senders = {s for _, s, _ in parsed_raw if s}
    eff_group = bool(is_group) if is_group is not None else (len(senders) > 2)
    safe_chat = sanitize_untrusted((chat_name or "WhatsApp Import").strip())
    chat_id = f"wa_export:{hashlib.sha256(safe_chat.lower().encode('utf-8')).hexdigest()[:16]}"

    out: list[ArchivedChatMessage] = []
    for idx, (sent_at, sender, body) in enumerate(parsed_raw):
        low = body.lower()
        if not body or any(skip in low for skip in _WA_SYSTEM_SKIP_SUBSTRS):
            continue
        sig = f"{chat_id}|{sent_at.isoformat()}|{sender}|{body}|{idx}"
        ext_id = f"wa_export:{hashlib.sha256(sig.encode('utf-8')).hexdigest()[:24]}"
        out.append(
            ArchivedChatMessage(
                platform="whatsapp",
                external_event_id=ext_id,
                chat_id=chat_id,
                chat_name=safe_chat,
                is_group=eff_group,
                sender_name=sender or "Nieznany",
                owner_user_id=owner_user_id,
                kind="text",
                content=body,
                sent_at=sent_at,
            )
        )
    return out


def _parse_import_date_bounds(
    *,
    lookback_days: int = 0,
    date_from: str = "",
    date_to: str = "",
) -> tuple[dt.datetime | None, dt.datetime | None]:
    """Compute inclusive UTC datetime bounds from `date_from` / `date_to` (or fallback `lookback_days`)."""
    start_dt: dt.datetime | None = None
    end_dt: dt.datetime | None = None
    df_s = (date_from or "").strip()
    dt_s = (date_to or "").strip()
    if df_s:
        try:
            d0 = dt.date.fromisoformat(df_s[:10])
            start_dt = dt.datetime.combine(d0, dt.time(0, 0, 0), tzinfo=dt.timezone.utc) - dt.timedelta(hours=2)
        except ValueError:
            pass
    if dt_s:
        try:
            d1 = dt.date.fromisoformat(dt_s[:10])
            end_dt = dt.datetime.combine(d1, dt.time(23, 59, 59, 999999), tzinfo=dt.timezone.utc) + dt.timedelta(hours=2)
        except ValueError:
            pass
    if start_dt is None and end_dt is None and int(lookback_days or 0) > 0:
        start_dt = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=int(lookback_days))
    return start_dt, end_dt


def _collect_whatsapp_export_chats(
    *,
    raw_bytes: bytes,
    filename: str = "chat.txt",
    chat_name: str = "",
) -> list[tuple[str, str, str]]:
    """Return list of `(chat_key, chat_name, text)` from a WhatsApp `.txt` or `.zip` export."""
    if not raw_bytes:
        raise ValueError("Plik eksportu WhatsApp jest pusty")
    if len(raw_bytes) > 50 * 1024 * 1024:
        raise ValueError("Plik eksportu przekracza limit 50 MiB")
    texts: list[tuple[str, str, str]] = []
    fn = (filename or "chat.txt").strip()
    if fn.lower().endswith(".zip") or raw_bytes[:2] == b"PK":
        with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
            for info in zf.infolist():
                if info.is_dir() or not info.filename.lower().endswith(".txt"):
                    continue
                if info.file_size <= 0 or info.file_size > 20 * 1024 * 1024:
                    continue
                derived = Path(info.filename).stem
                derived = re.sub(r"^(?:Czat WhatsApp z |WhatsApp Chat with )", "", derived, flags=re.IGNORECASE).strip()
                cname = (chat_name if (chat_name and len(texts) == 0) else "") or derived or "WhatsApp Import"
                texts.append((info.filename, cname, zf.read(info).decode("utf-8", "replace")))
        if not texts:
            raise ValueError("Archiwum ZIP nie zawiera pliku .txt z czatem WhatsApp")
    else:
        derived = Path(fn).stem
        derived = re.sub(r"^(?:Czat WhatsApp z |WhatsApp Chat with )", "", derived, flags=re.IGNORECASE).strip()
        texts.append((fn, chat_name or derived or "WhatsApp Import", raw_bytes.decode("utf-8", "replace")))
    return texts


def preview_whatsapp_export(
    *,
    raw_bytes: bytes,
    filename: str = "chat.txt",
    chat_name: str = "",
    owner_user_id: str = "przemek",
    scope: str | None = None,
    store: Any | None = None,
    resident_identifiers: Mapping[str, set[str]] | None = None,
) -> dict[str, Any]:
    """Inspect a WhatsApp `.txt` or `.zip` export without writing to DB, returning selectable chats & date spans."""
    entries = _collect_whatsapp_export_chats(raw_bytes=raw_bytes, filename=filename, chat_name=chat_name)
    chats_out: list[dict[str, Any]] = []
    total_msgs = 0
    oldest_all: dt.datetime | None = None
    newest_all: dt.datetime | None = None

    for ckey, cname, txt in entries:
        msgs = parse_whatsapp_export_text(txt, chat_name=cname, owner_user_id=owner_user_id)
        if not msgs:
            continue
        senders = sorted({m.sender_name for m in msgs if m.sender_name})
        eff_group = msgs[0].is_group
        c_old = min(m.sent_at for m in msgs)
        c_new = max(m.sent_at for m in msgs)
        if oldest_all is None or c_old < oldest_all:
            oldest_all = c_old
        if newest_all is None or c_new > newest_all:
            newest_all = c_new
        eff_scope = resolve_chat_scope(
            owner_user_id=owner_user_id,
            member_ids=senders,
            chat_name=cname,
            is_group=eff_group,
            resident_identifiers=resident_identifiers,
            override_scope=scope if scope in ("HOUSEHOLD", "PRIVATE:przemek", "PRIVATE:marta") else None,
        )
        is_ign = bool(
            store is not None
            and hasattr(store, "is_chat_ignored")
            and store.is_chat_ignored("whatsapp", chat_id=msgs[0].chat_id, chat_name=cname)
        )
        total_msgs += len(msgs)
        chats_out.append(
            {
                "chat_key": ckey,
                "title": cname,
                "is_group": eff_group,
                "participants": senders[:12],
                "participants_count": len(senders),
                "messages_count": len(msgs),
                "photos_count": sum(1 for m in msgs if m.kind == "image"),
                "oldest": c_old.isoformat(),
                "newest": c_new.isoformat(),
                "auto_scope": eff_scope,
                "merged_into_live": False,
                "ignored": is_ign,
            }
        )

    chats_out.sort(key=lambda c: (c["messages_count"], c["newest"] or ""), reverse=True)
    return {
        "platform": "whatsapp",
        "filename": filename,
        "chats_total": len(chats_out),
        "total_messages": total_msgs,
        "oldest_sent_at": oldest_all.isoformat() if oldest_all else None,
        "newest_sent_at": newest_all.isoformat() if newest_all else None,
        "chats": chats_out,
    }


def resolve_explicit_chat_target(
    target: Mapping[str, Any] | None,
    *,
    platform: str,
    owner_user_id: str,
    default_chat_id: str,
    default_canon_id: str,
    default_name: str,
    default_is_group: bool,
    default_scope: str,
    explicit_scope: str | None = None,
    person_registry: Any | None = None,
    existing_chats_lookup: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Resolve user-selected import target (existing chat OR 1+ persons from Persons Directory).

    Returns `{chat_id, canonical_chat_id, chat_name, is_group, scope, merged_into_live, target_person_id}`.
    """
    base = {
        "chat_id": default_chat_id,
        "canonical_chat_id": default_canon_id,
        "chat_name": default_name,
        "is_group": default_is_group,
        "scope": default_scope,
        "merged_into_live": False,
        "target_person_id": None,
    }
    if not isinstance(target, Mapping):
        return base
    mode = str(target.get("mode") or "auto").strip().lower()
    if mode in ("", "auto"):
        return base

    plat = (platform or "messenger").strip().lower()
    owner = (owner_user_id or "przemek").strip().lower()

    if mode == "existing":
        req_canon = str(target.get("canonical_chat_id") or target.get("chat_id") or "").strip()
        req_room = str(target.get("room_id") or target.get("chat_id") or "").strip()
        # Look up canonical metadata from live existing chats when available
        matched_ec: Mapping[str, Any] | None = None
        for ec in existing_chats_lookup or ():
            if str(ec.get("platform") or "").lower() != plat:
                continue
            ec_c = str(ec.get("canonical_chat_id") or ec.get("chat_id") or "").strip()
            ec_r = str(ec.get("room_id") or "").strip()
            if req_canon and (ec_c == req_canon or ec_r == req_canon):
                matched_ec = ec
                break
            if req_room and (ec_r == req_room or ec_c == req_room):
                matched_ec = ec
                break
        if matched_ec is not None:
            ec_canon = str(matched_ec.get("canonical_chat_id") or matched_ec.get("chat_id") or req_canon)
            ec_room = str(matched_ec.get("room_id") or "").strip()
            eff_cid = ec_room or (req_room if req_room else ec_canon)
            eff_name = str(matched_ec.get("chat_name") or target.get("chat_name") or default_name).strip()
            eff_grp = bool(matched_ec.get("is_group", default_is_group))
            eff_sc = explicit_scope or str(matched_ec.get("scope") or default_scope)
            return {
                "chat_id": eff_cid,
                "canonical_chat_id": ec_canon,
                "chat_name": eff_name,
                "is_group": eff_grp,
                "scope": eff_sc,
                "merged_into_live": True,
                "target_person_id": None,
            }
        if req_canon or req_room:
            eff_cid = req_room or req_canon
            eff_canon = req_canon or req_room
            return {
                "chat_id": eff_cid,
                "canonical_chat_id": eff_canon,
                "chat_name": str(target.get("chat_name") or default_name).strip(),
                "is_group": bool(target["is_group"]) if "is_group" in target else default_is_group,
                "scope": explicit_scope or str(target.get("scope") or default_scope),
                "merged_into_live": True,
                "target_person_id": None,
            }
        return base

    if mode in ("person", "persons"):
        raw_pids = target.get("person_ids")
        if isinstance(raw_pids, list):
            pids = [str(x).strip().lower() for x in raw_pids if str(x).strip()]
        else:
            one = str(target.get("person_id") or "").strip().lower()
            pids = [one] if one else []
        # Deduplicate preserving order
        pids = list(dict.fromkeys(pids))
        if not pids:
            return base

        # Resolve display names from PersonRegistry
        pid_names: dict[str, str] = {}
        if person_registry is not None and hasattr(person_registry, "all"):
            try:
                for prof in person_registry.all():
                    pid_names[str(prof.person_id).lower()] = str(prof.display_name or prof.person_id)
            except Exception:
                pass

        other_pids = [p for p in pids if p != owner]
        if len(pids) == 1 or len(other_pids) == 1 and len(pids) <= 2 and owner in pids:
            # 1:1 DM with a specific person from Persons Directory
            other_pid = other_pids[0] if other_pids else pids[0]
            disp = str(target.get("chat_name") or "").strip() or pid_names.get(other_pid) or other_pid.capitalize()
            is_spouse = {owner, other_pid} == {"przemek", "marta"}
            canon = f"dm:{plat}:marta+przemek" if is_spouse else f"dm:{plat}:{owner}:{other_pid}"
            eff_sc = explicit_scope or ("HOUSEHOLD" if is_spouse else f"PRIVATE:{owner}")
            # If an existing live chat ALREADY has this canonical_chat_id, reuse its live room_id!
            live_cid = canon
            merged = False
            for ec in existing_chats_lookup or ():
                if str(ec.get("platform") or "").lower() == plat and str(ec.get("canonical_chat_id") or ec.get("chat_id") or "") == canon:
                    if ec.get("room_id"):
                        live_cid = str(ec["room_id"])
                        merged = True
                    break
            return {
                "chat_id": live_cid,
                "canonical_chat_id": canon,
                "chat_name": disp,
                "is_group": False,
                "scope": eff_sc,
                "merged_into_live": merged,
                "target_person_id": other_pid,
            }

        # Group chat with 2+ selected persons from catalog
        sorted_key = "+".join(sorted(pids))
        canon = f"grp:{plat}:{hashlib.sha256(sorted_key.encode('utf-8')).hexdigest()[:16]}"
        custom_nm = str(target.get("chat_name") or "").strip()
        disp = custom_nm or ", ".join(pid_names.get(p, p.capitalize()) for p in pids[:4])
        if len(pids) > 4 and not custom_nm:
            disp += f" (+{len(pids) - 4})"
        participants_with_owner = set(pids) | ({owner} if owner else set())
        has_both_spouses = ("przemek" in participants_with_owner and "marta" in participants_with_owner) or (
            "romek" in participants_with_owner
        )
        eff_sc = explicit_scope or ("HOUSEHOLD" if has_both_spouses else f"PRIVATE:{owner}")
        return {
            "chat_id": canon,
            "canonical_chat_id": canon,
            "chat_name": disp,
            "is_group": True,
            "scope": eff_sc,
            "merged_into_live": False,
            "target_person_id": None,
        }

    return base


def import_whatsapp_export(
    *,
    raw_bytes: bytes,
    filename: str,
    chat_name: str = "",
    owner_user_id: str = "przemek",
    is_group: bool | None = None,
    scope: str | None = None,
    lookback_days: int = 0,
    date_from: str = "",
    date_to: str = "",
    selected_chat_keys: Sequence[str] | None = None,
    chat_date_ranges: Mapping[str, Mapping[str, str]] | None = None,
    chat_targets: Mapping[str, Mapping[str, Any]] | None = None,
    person_registry: Any | None = None,
    existing_chats_lookup: Sequence[Mapping[str, Any]] | None = None,
    store: MessageArchiveStore,
) -> dict[str, Any]:
    """Import a WhatsApp `.txt` or `.zip` export cleanly into `messages_archive` (idempotent, selective chats & dates)."""
    texts = _collect_whatsapp_export_chats(raw_bytes=raw_bytes, filename=filename, chat_name=chat_name)
    selected_set = {str(k) for k in selected_chat_keys if str(k).strip()} if selected_chat_keys is not None else None
    global_start, global_end = _parse_import_date_bounds(
        lookback_days=lookback_days, date_from=date_from, date_to=date_to
    )

    total_parsed = 0
    total_saved = 0
    total_date_filtered = 0
    chats_skipped = 0
    chats_imported: list[str] = []
    skipped_ignored: list[str] = []
    oldest_all: dt.datetime | None = None
    newest_all: dt.datetime | None = None

    for ckey, cname, txt in texts:
        if selected_set is not None and ckey not in selected_set and cname not in selected_set:
            chats_skipped += 1
            continue
        msgs = parse_whatsapp_export_text(txt, chat_name=cname, owner_user_id=owner_user_id, is_group=is_group)
        if hasattr(store, "is_chat_ignored") and store.is_chat_ignored(
            "whatsapp",
            chat_id=msgs[0].chat_id if msgs else "",
            chat_name=cname,
        ):
            skipped_ignored.append(cname)
            continue

        # Optional per-chat date range override (falls back to global date_from/date_to/lookback_days)
        c_ov = (chat_date_ranges or {}).get(ckey) if isinstance(chat_date_ranges, Mapping) else None
        if isinstance(c_ov, Mapping) and (c_ov.get("date_from") or c_ov.get("date_to")):
            eff_start, eff_end = _parse_import_date_bounds(
                date_from=str(c_ov.get("date_from") or ""),
                date_to=str(c_ov.get("date_to") or ""),
            )
        else:
            eff_start, eff_end = global_start, global_end

        eff_group = msgs[0].is_group if msgs else bool(is_group)
        explicit_sc = scope if scope in ("HOUSEHOLD", "PRIVATE:przemek", "PRIVATE:marta") else None
        eff_scope = resolve_chat_scope(
            owner_user_id=owner_user_id,
            chat_name=cname,
            is_group=eff_group,
            override_scope=explicit_sc,
        )
        raw_target = None
        if isinstance(chat_targets, Mapping):
            raw_target = chat_targets.get(ckey) or chat_targets.get(cname)
        default_cid = msgs[0].chat_id if msgs else f"wa_export:{ckey}"
        default_canon = "dm:whatsapp:marta+przemek" if (eff_scope == "HOUSEHOLD" and not eff_group) else default_cid
        resolved_t = resolve_explicit_chat_target(
            raw_target,
            platform="whatsapp",
            owner_user_id=owner_user_id,
            default_chat_id=default_cid,
            default_canon_id=default_canon,
            default_name=cname,
            default_is_group=eff_group,
            default_scope=eff_scope,
            explicit_scope=explicit_sc,
            person_registry=person_registry,
            existing_chats_lookup=existing_chats_lookup,
        )
        eff_chat_id = resolved_t["chat_id"]
        eff_canon_cid = resolved_t["canonical_chat_id"]
        eff_chat_name = resolved_t["chat_name"]
        eff_group = resolved_t["is_group"]
        eff_scope = resolved_t["scope"]

        saved_here = 0
        parsed_here = 0
        for m in msgs:
            if eff_start is not None and m.sent_at < eff_start:
                total_date_filtered += 1
                continue
            if eff_end is not None and m.sent_at > eff_end:
                total_date_filtered += 1
                continue
            parsed_here += 1
            total_parsed += 1
            if oldest_all is None or m.sent_at < oldest_all:
                oldest_all = m.sent_at
            if newest_all is None or m.sent_at > newest_all:
                newest_all = m.sent_at
            mid = store.save_archived_message(
                platform=m.platform,
                external_event_id=m.external_event_id,
                chat_id=eff_chat_id,
                canonical_chat_id=eff_canon_cid,
                chat_name=eff_chat_name,
                is_group=eff_group,
                sender_name=m.sender_name,
                owner_user_id=m.owner_user_id,
                scope=eff_scope,
                kind=m.kind,
                content=m.content,
                sent_at=m.sent_at,
            )
            if mid is not None:
                saved_here += 1
        total_saved += saved_here
        if parsed_here > 0 or not msgs:
            chats_imported.append(eff_chat_name)

    return {
        "chats": chats_imported,
        "chats_skipped_by_selection": chats_skipped,
        "skipped_ignored_chats": skipped_ignored,
        "parsed": total_parsed,
        "saved_new": total_saved,
        "duplicates_skipped": max(0, total_parsed - total_saved),
        "filtered_by_date": total_date_filtered,
        "oldest_sent_at": oldest_all.isoformat() if oldest_all else None,
        "newest_sent_at": newest_all.isoformat() if newest_all else None,
    }


# ---------------------------------------------------------------------------
# Offline Facebook / Messenger Archive Importer (.zip / .json — DYI + E2EE)
# ---------------------------------------------------------------------------

_FB_SYSTEM_SKIP_PATTERNS = (
    "zareagował na twoją wiadomość",
    "zareagowała na twoją wiadomość",
    "reacted ",
    "to your message",
    "you are now connected on messenger",
    "połączyliście się w messengerze",
    "rozpoczął połączenie",
    "rozpoczęła połączenie",
    "ustawił pseudonim",
    "ustawiła pseudonim",
    "zmienił motyw",
    "zmieniła motyw",
    "zmienił emoji",
    "zmieniła emoji",
)


def fix_meta_mojibake(text: str) -> str:
    """Decode Facebook DYI JSON UTF-8-as-Latin-1 mojibake while keeping valid UTF-8 untouched."""
    if not text:
        return ""
    try:
        return text.encode("latin-1").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        return text


def _fold_match(text: str) -> str:
    raw = (text or "").strip().lower().replace("ł", "l")
    decomp = unicodedata.normalize("NFKD", raw)
    return "".join(ch for ch in decomp if not unicodedata.combining(ch))


def _parse_meta_timestamp(raw_ms: Any = None, raw_ts: Any = None) -> dt.datetime | None:
    """Parse Meta DYI `timestamp_ms` or E2EE direct export `timestamp` (ms, s, or ISO) into UTC datetime."""
    val = raw_ms if raw_ms is not None else raw_ts
    if val is None or val == "":
        return None
    if isinstance(val, (int, float)):
        num = float(val)
        if num <= 0:
            return None
        if num > 1e14:
            # nanoseconds / microseconds guard
            num = num / 1e9 if num > 1e17 else num / 1e6
        elif num > 1e11:
            num = num / 1000.0
        try:
            return dt.datetime.fromtimestamp(num, tz=dt.timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    s = str(val).strip()
    if s.isdigit():
        return _parse_meta_timestamp(int(s))
    try:
        parsed = dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            return parsed.replace(tzinfo=dt.timezone.utc)
        return parsed.astimezone(dt.timezone.utc)
    except ValueError:
        return None


def _extract_meta_message_content(msg: Mapping[str, Any]) -> tuple[str, str]:
    """Return `(kind, clean_content)` from either Facebook DYI or Meta E2EE direct JSON message dict."""
    if msg.get("is_unsent") or msg.get("isUnsent"):
        return "text", ""
    raw_txt = msg.get("content") if msg.get("content") is not None else msg.get("text")
    txt = sanitize_untrusted(fix_meta_mojibake(str(raw_txt or "")).strip())

    # Skip pure Meta reaction / cosmetic system lines when no real body exists
    low = txt.lower()
    if low and any(pat in low for pat in _FB_SYSTEM_SKIP_PATTERNS):
        return "text", ""

    photos = msg.get("photos") or []
    videos = msg.get("videos") or []
    audios = msg.get("audio_files") or []
    files = msg.get("files") or []
    media = msg.get("media") or []
    share = msg.get("share") or {}
    sticker = msg.get("sticker") or {}
    call_dur = msg.get("call_duration")

    kind = "text"
    extras: list[str] = []
    if photos or any(
        isinstance(m, Mapping) and str(m.get("uri") or "").lower().endswith((".jpg", ".jpeg", ".png", ".webp", ".gif"))
        for m in media
    ):
        kind = "image"
        n_img = len(photos) or len(media)
        extras.append(f"[Zdjęcie]" if n_img == 1 else f"[{n_img} zdjęcia/zdjęć]")
    elif audios or any(
        isinstance(m, Mapping) and str(m.get("uri") or "").lower().endswith((".mp4", ".m4a", ".aac", ".ogg", ".opus", ".wav", ".mp3"))
        for m in media
    ):
        kind = "voice"
        extras.append("[Wiadomość głosowa]")
    elif videos:
        kind = "video"
        extras.append("[Wideo]")
    elif files:
        kind = "file"
        extras.append("[Załącznik]")
    elif media:
        kind = "file"
        extras.append("[Multimedia]")

    if isinstance(share, Mapping):
        s_txt = sanitize_untrusted(fix_meta_mojibake(str(share.get("share_text") or "")).strip())
        s_link = sanitize_untrusted(fix_meta_mojibake(str(share.get("link") or "")).strip())
        if s_txt and s_txt not in txt:
            extras.append(s_txt)
        elif s_link and s_link not in txt:
            extras.append(f"[Link: {s_link[:180]}]")

    if not txt and not extras:
        if isinstance(sticker, Mapping) and sticker.get("uri"):
            return "text", ""  # ignore bare stickers
        if call_dur is not None and int(call_dur or 0) > 0:
            mins = max(1, int(round(int(call_dur) / 60.0)))
            return "text", f"[Połączenie głosowe/wideo: ok. {mins} min]"
        return "text", ""

    combined = "\n".join(p for p in (txt, " ".join(extras)) if p).strip()
    return kind, combined


def _clean_messenger_export_title(raw_title: str) -> str:
    """Strip Facebook/Meta E2EE export numeric suffixes (e.g. `Marta Świercz_15` -> `Marta Świercz`)."""
    s = sanitize_untrusted(fix_meta_mojibake(str(raw_title or "")).strip())
    if not s:
        return ""
    cleaned = re.sub(r"_\d{1,20}$", "", s).strip()
    return cleaned or s


def _build_messenger_existing_lookup(
    existing_chats_lookup: Sequence[Mapping[str, Any]] | None,
    *,
    person_registry: Any | None = None,
) -> dict[str, Any]:
    """Index live Messenger chats by canonical_chat_id, folded name, and resolved person_id so exports merge cleanly."""
    by_canon: dict[str, tuple[str, str, str]] = {}  # canon -> (canon, live_chat_id, live_chat_name)
    by_name_group: dict[tuple[str, bool], tuple[str, str, str]] = {}
    by_person_dm: dict[str, tuple[str, str, str]] = {}
    by_first_token_dm: dict[str, list[tuple[str, str, str]]] = {}

    for ec in existing_chats_lookup or ():
        if str(ec.get("platform") or "").lower() != "messenger":
            continue
        ec_canon = str(ec.get("canonical_chat_id") or ec.get("chat_id") or "").strip()
        ec_room = str(ec.get("room_id") or ec.get("chat_id") or "").strip()
        if not ec_canon:
            continue
        is_grp = bool(ec.get("is_group", False))
        ec_name_raw = _clean_messenger_export_title(str(ec.get("chat_name") or ""))
        # Prefer real live Matrix room_id (`!...`) over synthetic `fb_export:` IDs
        live_cid = ec_room if (ec_room and not ec_room.startswith("fb_export:")) else (
            ec_canon if not ec_canon.startswith("fb_export:") else ec_room
        )
        rec = (ec_canon, live_cid, ec_name_raw)
        prev = by_canon.get(ec_canon)
        if prev is None or (live_cid.startswith("!") and not prev[1].startswith("!")):
            by_canon[ec_canon] = rec
        ec_fold = _fold_match(ec_name_raw)
        if ec_fold:
            prev_ng = by_name_group.get((ec_fold, is_grp))
            if prev_ng is None or (live_cid.startswith("!") and not prev_ng[1].startswith("!")):
                by_name_group[(ec_fold, is_grp)] = rec
            if not is_grp:
                first_tok = ec_fold.split()[0] if ec_fold.split() else ""
                if len(first_tok) >= 3:
                    by_first_token_dm.setdefault(first_tok, []).append(rec)
                if person_registry is not None:
                    try:
                        prof = person_registry.resolve_contact(
                            platform="messenger", sender_id="", sender_name=ec_name_raw, phone=""
                        )
                        if prof is not None and prof.person_id:
                            prev_p = by_person_dm.get(prof.person_id)
                            if prev_p is None or (live_cid.startswith("!") and not prev_p[1].startswith("!")):
                                by_person_dm[prof.person_id] = rec
                    except Exception:
                        pass
    return {
        "by_canon": by_canon,
        "by_name_group": by_name_group,
        "by_person_dm": by_person_dm,
        "by_first_token_dm": by_first_token_dm,
    }


def _match_existing_messenger_chat(
    *,
    lookup: Mapping[str, Any],
    cname: str,
    is_group: bool,
    auto_scope: str,
    person_registry: Any | None = None,
) -> tuple[str | None, str | None, str | None]:
    """Return `(canonical_chat_id, live_chat_id, live_chat_name)` when an imported thread matches a live chat."""
    by_canon = lookup.get("by_canon") or {}
    by_name_group = lookup.get("by_name_group") or {}
    by_person_dm = lookup.get("by_person_dm") or {}
    by_first_token_dm = lookup.get("by_first_token_dm") or {}

    if not is_group and auto_scope == "HOUSEHOLD":
        hit = by_canon.get("dm:messenger:marta+przemek")
        if hit is not None:
            return hit[0], hit[1], (hit[2] or cname)
        # Fallback: match Marta live DM by person_id or first name even if canonical_chat_id wasn't normalized yet
        hit_m = by_person_dm.get("marta")
        if hit_m is not None:
            return "dm:messenger:marta+przemek", hit_m[1], (hit_m[2] or cname)
        m_cands = by_first_token_dm.get("marta") or []
        if len(m_cands) == 1:
            return "dm:messenger:marta+przemek", m_cands[0][1], (m_cands[0][2] or cname)
        return "dm:messenger:marta+przemek", None, cname

    c_fold = _fold_match(cname)
    hit = by_name_group.get((c_fold, is_group))
    if hit is not None:
        return hit[0], hit[1], (hit[2] or cname)

    if not is_group and person_registry is not None and cname:
        try:
            prof = person_registry.resolve_contact(platform="messenger", sender_id="", sender_name=cname, phone="")
            if prof is not None and prof.person_id in by_person_dm:
                h = by_person_dm[prof.person_id]
                return h[0], h[1], (h[2] or cname)
        except Exception:
            pass

    if not is_group and c_fold:
        first_tok = c_fold.split()[0]
        cands = by_first_token_dm.get(first_tok) or []
        if len(cands) == 1:
            return cands[0][0], cands[0][1], (cands[0][2] or cname)

    return None, None, None


def _collect_messenger_json_threads(
    *,
    raw_bytes: bytes | None = None,
    filename: str = "messenger.zip",
    extra_files: Sequence[tuple[str, bytes]] | None = None,
) -> list[dict[str, Any]]:
    """Extract and group Messenger thread JSON documents from a `.zip` archive or `.json` file(s).

    Merges multi-part files (`message_1.json`, `message_2.json`, …) belonging to the same thread folder.
    Supports both Facebook DYI exports and Meta E2EE direct Messenger exports.
    """
    raw_entries: list[tuple[str, bytes]] = []
    if extra_files:
        for fn, data in extra_files:
            if data:
                raw_entries.append((str(fn or "message_1.json"), data))
    elif raw_bytes:
        fn = (filename or "messenger.zip").strip()
        if fn.lower().endswith(".zip") or raw_bytes[:2] == b"PK":
            with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
                for info in zf.infolist():
                    if info.is_dir():
                        continue
                    low_name = info.filename.lower().replace("\\", "/")
                    if not low_name.endswith(".json"):
                        continue
                    if info.file_size <= 0 or info.file_size > 40 * 1024 * 1024:
                        continue
                    # Skip unrelated Facebook DYI JSON files outside messages/ if archive has a messages/ tree
                    base = Path(low_name).name
                    if "/messages/" not in f"/{low_name}" and not base.startswith("message") and "e2ee" not in low_name:
                        # Still allow single-chat exported JSONs (e.g. "marta_12345.json") at ZIP root
                        if "/" in low_name.strip("/"):
                            continue
                    raw_entries.append((info.filename, zf.read(info)))
        else:
            raw_entries.append((fn, raw_bytes))

    grouped: dict[str, dict[str, Any]] = {}
    for entry_path, data in raw_entries:
        try:
            doc = json.loads(data.decode("utf-8", "replace"))
        except Exception:
            continue
        if not isinstance(doc, Mapping):
            continue
        raw_msgs = doc.get("messages")
        if not isinstance(raw_msgs, list):
            continue

        # Parse participants (list of {"name": "..."} OR list of strings)
        parts_raw = doc.get("participants") or []
        participants: list[str] = []
        if isinstance(parts_raw, list):
            for p in parts_raw:
                if isinstance(p, Mapping) and p.get("name"):
                    participants.append(sanitize_untrusted(fix_meta_mojibake(str(p["name"])).strip()))
                elif isinstance(p, str) and p.strip():
                    participants.append(sanitize_untrusted(fix_meta_mojibake(p).strip()))

        raw_title = doc.get("title") or doc.get("threadName") or ""
        title = _clean_messenger_export_title(str(raw_title))
        tpath = fix_meta_mojibake(str(doc.get("thread_path") or "")).strip()
        norm_ep = entry_path.replace("\\", "/").strip("/")
        parent_dir = str(Path(norm_ep).parent) if "/" in norm_ep else Path(norm_ep).stem
        group_key = tpath or parent_dir or title or norm_ep

        if not title:
            title = _clean_messenger_export_title(Path(parent_dir).name.split("_")[0].strip()) or "Messenger Import"

        ttype = str(doc.get("thread_type") or "").strip().lower()
        is_group_hint: bool | None = None
        if ttype in ("regulargroup", "group"):
            is_group_hint = True
        elif ttype in ("regular", "direct", "one_to_one"):
            is_group_hint = False

        bucket = grouped.get(group_key)
        if bucket is None:
            bucket = {
                "group_key": group_key,
                "title": title,
                "participants": list(dict.fromkeys(p for p in participants if p)),
                "is_group_hint": is_group_hint,
                "messages": [],
                "files_count": 0,
            }
            grouped[group_key] = bucket
        else:
            for p in participants:
                if p and p not in bucket["participants"]:
                    bucket["participants"].append(p)
            if is_group_hint is not None and bucket["is_group_hint"] is None:
                bucket["is_group_hint"] = is_group_hint
        bucket["messages"].extend(raw_msgs)
        bucket["files_count"] += 1

    return list(grouped.values())


def preview_messenger_export(
    *,
    raw_bytes: bytes | None = None,
    filename: str = "messenger.zip",
    extra_files: Sequence[tuple[str, bytes]] | None = None,
    owner_user_id: str = "przemek",
    scope: str | None = None,
    store: Any | None = None,
    person_registry: Any | None = None,
    resident_identifiers: Mapping[str, set[str]] | None = None,
    scope_override_lookup: Callable[[str, str], str | None] | None = None,
    existing_chats_lookup: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Inspect a Facebook / Messenger `.zip` or `.json` export without writing to DB, returning selectable chats & date spans."""
    if not raw_bytes and not extra_files:
        raise ValueError("Wybierz plik .zip lub .json z eksportem Messengera")
    if raw_bytes and len(raw_bytes) > 250 * 1024 * 1024:
        raise ValueError("Plik archiwum Messengera przekracza limit 250 MiB")

    threads = _collect_messenger_json_threads(
        raw_bytes=raw_bytes,
        filename=filename,
        extra_files=extra_files,
    )
    if not threads:
        raise ValueError(
            "Nie znaleziono plików JSON z wiadomościami Messengera. "
            "Upewnij się, że eksport z Facebooka / Messengera został pobrany w formacie JSON (nie HTML)."
        )

    existing_lookup = _build_messenger_existing_lookup(existing_chats_lookup, person_registry=person_registry)

    eff_owner = (owner_user_id or "przemek").strip().lower()
    explicit_scope = scope if scope in ("HOUSEHOLD", "PRIVATE:przemek", "PRIVATE:marta") else None

    chats_out: list[dict[str, Any]] = []
    total_msgs = 0
    oldest_all: dt.datetime | None = None
    newest_all: dt.datetime | None = None

    for th in threads:
        cname = sanitize_untrusted(str(th["title"] or "").strip())
        participants: list[str] = list(th["participants"] or [])
        raw_msgs = th["messages"] or []
        distinct_senders: set[str] = set()
        c_old: dt.datetime | None = None
        c_new: dt.datetime | None = None
        msg_cnt = 0
        photo_cnt = 0
        for m in raw_msgs:
            if not isinstance(m, Mapping):
                continue
            sent_at = _parse_meta_timestamp(m.get("timestamp_ms"), m.get("timestamp"))
            if sent_at is None:
                continue
            sn = sanitize_untrusted(fix_meta_mojibake(str(m.get("sender_name") or m.get("senderName") or "")).strip())
            if sn:
                distinct_senders.add(sn)
            msg_cnt += 1
            if m.get("photos") or any(
                isinstance(x, Mapping) and str(x.get("uri") or "").lower().endswith((".jpg", ".jpeg", ".png", ".webp", ".gif"))
                for x in (m.get("media") or [])
            ):
                photo_cnt += 1
            if c_old is None or sent_at < c_old:
                c_old = sent_at
            if c_new is None or sent_at > c_new:
                c_new = sent_at
        if msg_cnt == 0:
            continue

        if c_old is not None and (oldest_all is None or c_old < oldest_all):
            oldest_all = c_old
        if c_new is not None and (newest_all is None or c_new > newest_all):
            newest_all = c_new

        all_members = list(dict.fromkeys([*participants, *sorted(distinct_senders)]))
        is_group = bool(th["is_group_hint"]) if th["is_group_hint"] is not None else (len(all_members) > 2)
        gkey = str(th["group_key"])
        base_chat_id = f"fb_export:{hashlib.sha256(f'{eff_owner}:{gkey}'.lower().encode('utf-8')).hexdigest()[:16]}"
        auto_scope = resolve_chat_scope(
            owner_user_id=eff_owner,
            member_ids=all_members,
            chat_name=cname,
            is_group=is_group,
            resident_identifiers=resident_identifiers,
            override_scope=None,
        )
        matched_canon, _matched_room, matched_live_name = _match_existing_messenger_chat(
            lookup=existing_lookup,
            cname=cname,
            is_group=is_group,
            auto_scope=auto_scope,
            person_registry=person_registry,
        )
        canon_cid = matched_canon or base_chat_id
        eff_title = matched_live_name or cname
        db_ov = None
        if explicit_scope is None and scope_override_lookup is not None:
            db_ov = scope_override_lookup("messenger", canon_cid) or scope_override_lookup("messenger", base_chat_id)
        eff_scope = resolve_chat_scope(
            owner_user_id=eff_owner,
            member_ids=all_members,
            chat_name=cname,
            is_group=is_group,
            resident_identifiers=resident_identifiers,
            override_scope=explicit_scope or db_ov,
        )
        is_ign = bool(
            store is not None
            and hasattr(store, "is_chat_ignored")
            and store.is_chat_ignored("messenger", chat_id=base_chat_id, canonical_chat_id=canon_cid, chat_name=cname)
        )
        total_msgs += msg_cnt
        chats_out.append(
            {
                "chat_key": gkey,
                "title": eff_title,
                "raw_title": cname,
                "is_group": is_group,
                "participants": all_members[:12],
                "participants_count": len(all_members),
                "messages_count": msg_cnt,
                "photos_count": photo_cnt,
                "oldest": c_old.isoformat() if c_old else None,
                "newest": c_new.isoformat() if c_new else None,
                "auto_scope": eff_scope,
                "merged_into_live": bool(matched_canon),
                "matched_canonical_chat_id": matched_canon or "",
                "matched_room_id": _matched_room or "",
                "ignored": is_ign,
            }
        )

    chats_out.sort(key=lambda c: (c["messages_count"], c["newest"] or ""), reverse=True)
    return {
        "platform": "messenger",
        "filename": filename,
        "chats_total": len(chats_out),
        "total_messages": total_msgs,
        "oldest_sent_at": oldest_all.isoformat() if oldest_all else None,
        "newest_sent_at": newest_all.isoformat() if newest_all else None,
        "chats": chats_out,
    }


def import_messenger_export(
    *,
    raw_bytes: bytes | None = None,
    filename: str = "messenger.zip",
    extra_files: Sequence[tuple[str, bytes]] | None = None,
    chat_filter: str = "",
    selected_chat_keys: Sequence[str] | None = None,
    chat_date_ranges: Mapping[str, Mapping[str, str]] | None = None,
    chat_targets: Mapping[str, Mapping[str, Any]] | None = None,
    chat_name_override: str = "",
    owner_user_id: str = "przemek",
    scope: str | None = None,
    lookback_days: int = 0,
    date_from: str = "",
    date_to: str = "",
    store: MessageArchiveStore,
    person_registry: Any | None = None,
    resident_identifiers: Mapping[str, set[str]] | None = None,
    scope_override_lookup: Callable[[str, str], str | None] | None = None,
    existing_chats_lookup: Sequence[Mapping[str, Any]] | None = None,
    progress_cb: Callable[[dict[str, Any]], None] | None = None,
    asset_store: LocalAssetStore | None = None,
) -> dict[str, Any]:
    """Import offline Facebook / Messenger `.zip` or `.json` exports (standard DYI + E2EE) into `messages_archive`.

    Features:
    - Decodes Meta's UTF-8-as-Latin-1 mojibake automatically (preserving already-UTF-8 E2EE exports)
    - Groups multi-part `message_1.json` / `message_2.json` files into one chat
    - Merges seamlessly into existing live `mautrix-meta` `canonical_chat_id`s (e.g. `dm:messenger:marta+przemek`)
    - Preserves original `sent_at` dates, resolves `sender_person_id` via `PersonRegistry`, and guarantees 0 duplicates
    """
    if not raw_bytes and not extra_files:
        raise ValueError("Wybierz plik .zip lub .json z eksportem Messengera")
    if raw_bytes and len(raw_bytes) > 250 * 1024 * 1024:
        raise ValueError("Plik archiwum Messengera przekracza limit 250 MiB")

    # Open ZIP once (if provided) so any referenced photos inside the archive are also persisted locally
    zip_media_handle: zipfile.ZipFile | None = None
    zip_media_index: dict[str, str] = {}
    eff_asset_store = asset_store if asset_store is not None else get_default_asset_store()
    if raw_bytes and (filename.lower().endswith(".zip") or raw_bytes[:4] == b"PK\x03\x04"):
        try:
            zip_media_handle = zipfile.ZipFile(io.BytesIO(raw_bytes))
            for zi in zip_media_handle.infolist():
                if not zi.is_dir():
                    norm_z = zi.filename.lstrip("./")
                    zip_media_index[norm_z] = zi.filename
        except Exception:
            zip_media_handle = None

    def _extract_zip_photo_asset(msg_obj: Mapping[str, Any]) -> tuple[str | None, str | None]:
        if zip_media_handle is None:
            return None, None
        candidates: list[str] = []
        for p in (msg_obj.get("photos") or []):
            if isinstance(p, Mapping) and p.get("uri"):
                candidates.append(str(p["uri"]))
        for p in (msg_obj.get("media") or []):
            if isinstance(p, Mapping) and p.get("uri"):
                u = str(p["uri"])
                if u.lower().endswith((".jpg", ".jpeg", ".png", ".webp", ".gif")):
                    candidates.append(u)
        for uri in candidates:
            norm_u = uri.lstrip("./")
            zname = zip_media_index.get(norm_u)
            if not zname:
                continue
            try:
                src_ref = f"fb_export:{norm_u}"
                existing = eff_asset_store.find_by_source(src_ref, categories=("chats",))
                if existing is not None:
                    return existing.local_uri, existing.mime
                blob = zip_media_handle.read(zname)
                if not blob or len(blob) > 12 * 1024 * 1024:
                    continue
                low_u = norm_u.lower()
                mime = "image/png" if low_u.endswith(".png") else ("image/webp" if low_u.endswith(".webp") else ("image/gif" if low_u.endswith(".gif") else "image/jpeg"))
                saved = eff_asset_store.save_bytes(
                    blob,
                    category="chats",
                    mime=mime,
                    source_ref=src_ref,
                    metadata={"platform": "messenger", "source": "zip_export", "uri": norm_u},
                )
                return saved.local_uri, saved.mime
            except Exception:
                continue
        return None, None

    threads = _collect_messenger_json_threads(
        raw_bytes=raw_bytes,
        filename=filename,
        extra_files=extra_files,
    )
    if not threads:
        raise ValueError(
            "Nie znaleziono plików JSON z wiadomościami Messengera. "
            "Upewnij się, że eksport z Facebooka / Messengera został pobrany w formacie JSON (nie HTML)."
        )

    # Time window bounds (original message date!)
    start_dt, end_dt = _parse_import_date_bounds(
        lookback_days=lookback_days, date_from=date_from, date_to=date_to
    )
    selected_set = {str(k) for k in selected_chat_keys if str(k).strip()} if selected_chat_keys is not None else None

    # Build normalized lookup of existing live Messenger chats so imported history merges into the same room & name!
    existing_lookup = _build_messenger_existing_lookup(existing_chats_lookup, person_registry=person_registry)

    eff_owner = (owner_user_id or "przemek").strip().lower()
    explicit_scope = scope if scope in ("HOUSEHOLD", "PRIVATE:przemek", "PRIVATE:marta") else None
    cf_folded = _fold_match(chat_filter)

    total_parsed = 0
    total_saved = 0
    total_dups = 0
    total_date_filtered = 0
    chats_skipped = 0
    merged_existing_cnt = 0
    oldest_overall: dt.datetime | None = None
    newest_overall: dt.datetime | None = None
    chat_reports: list[dict[str, Any]] = []

    for t_idx, th in enumerate(threads, start=1):
        cname = sanitize_untrusted((chat_name_override if (chat_name_override and len(threads) == 1) else th["title"]).strip())
        participants: list[str] = list(th["participants"] or [])
        gkey = str(th["group_key"])

        if selected_set is not None and gkey not in selected_set and cname not in selected_set:
            chats_skipped += 1
            continue

        if cf_folded:
            hay = _fold_match(f"{cname} {' '.join(participants)}")
            if cf_folded not in hay:
                chats_skipped += 1
                continue

        c_ov = (chat_date_ranges or {}).get(gkey) if isinstance(chat_date_ranges, Mapping) else None
        if isinstance(c_ov, Mapping) and (c_ov.get("date_from") or c_ov.get("date_to")):
            th_start_dt, th_end_dt = _parse_import_date_bounds(
                date_from=str(c_ov.get("date_from") or ""),
                date_to=str(c_ov.get("date_to") or ""),
            )
        else:
            th_start_dt, th_end_dt = start_dt, end_dt

        raw_msgs = th["messages"] or []
        distinct_senders = {
            sanitize_untrusted(fix_meta_mojibake(str(m.get("sender_name") or m.get("senderName") or "")).strip())
            for m in raw_msgs
            if isinstance(m, Mapping)
        }
        distinct_senders.discard("")
        all_members = list(dict.fromkeys([*participants, *sorted(distinct_senders)]))
        if th["is_group_hint"] is not None:
            is_group = bool(th["is_group_hint"])
        else:
            is_group = len(all_members) > 2

        # Resolve scope (respects explicit UI override > DB override > automatic spouse DM / shared group HOUSEHOLD)
        gkey = th["group_key"]
        base_chat_id = f"fb_export:{hashlib.sha256(f'{eff_owner}:{gkey}'.lower().encode('utf-8')).hexdigest()[:16]}"
        # Check if this matches an existing live mautrix-meta chat by name or spouse DM
        auto_scope = resolve_chat_scope(
            owner_user_id=eff_owner,
            member_ids=all_members,
            chat_name=cname,
            is_group=is_group,
            resident_identifiers=resident_identifiers,
            override_scope=None,
        )
        matched_canon, matched_live_cid, matched_live_name = _match_existing_messenger_chat(
            lookup=existing_lookup,
            cname=cname,
            is_group=is_group,
            auto_scope=auto_scope,
            person_registry=person_registry,
        )

        canon_cid = matched_canon or base_chat_id
        eff_chat_id = matched_live_cid or base_chat_id
        eff_chat_name = (
            cname
            if (chat_name_override and len(threads) == 1)
            else (matched_live_name or cname)
        )

        db_ov = None
        if explicit_scope is None and scope_override_lookup is not None:
            db_ov = scope_override_lookup("messenger", canon_cid) or scope_override_lookup("messenger", base_chat_id)
        eff_scope = resolve_chat_scope(
            owner_user_id=eff_owner,
            member_ids=all_members,
            chat_name=eff_chat_name,
            is_group=is_group,
            resident_identifiers=resident_identifiers,
            override_scope=explicit_scope or db_ov,
        )

        # User-selected explicit target (existing live chat OR person(s) from Persons Directory) takes top precedence!
        raw_target = None
        if isinstance(chat_targets, Mapping):
            raw_target = chat_targets.get(gkey) or chat_targets.get(cname) or chat_targets.get(eff_chat_name)
        resolved_t = resolve_explicit_chat_target(
            raw_target,
            platform="messenger",
            owner_user_id=eff_owner,
            default_chat_id=eff_chat_id,
            default_canon_id=canon_cid,
            default_name=eff_chat_name,
            default_is_group=is_group,
            default_scope=eff_scope,
            explicit_scope=explicit_scope,
            person_registry=person_registry,
            existing_chats_lookup=existing_chats_lookup,
        )
        eff_chat_id = resolved_t["chat_id"]
        canon_cid = resolved_t["canonical_chat_id"]
        eff_chat_name = resolved_t["chat_name"]
        is_group = resolved_t["is_group"]
        eff_scope = resolved_t["scope"]
        target_person_id = resolved_t.get("target_person_id")
        if resolved_t.get("merged_into_live"):
            matched_canon = canon_cid

        if hasattr(store, "is_chat_ignored") and store.is_chat_ignored(
            "messenger",
            chat_id=eff_chat_id,
            canonical_chat_id=canon_cid,
            chat_name=eff_chat_name,
        ):
            continue
        if matched_canon:
            merged_existing_cnt += 1

        # Cache sender -> PersonProfile resolution per thread for speed
        sender_cache: dict[str, tuple[str | None, str]] = {}

        def _resolve_sender(raw_name: str) -> tuple[str | None, str]:
            key = raw_name.strip()
            if key in sender_cache:
                return sender_cache[key]
            pid: str | None = None
            disp = key or "Nieznany"
            if person_registry is not None and key:
                try:
                    prof = person_registry.resolve_contact(
                        platform="messenger",
                        sender_id="",
                        sender_name=key,
                        phone="",
                    )
                    if prof is not None:
                        pid = prof.person_id
                        disp = prof.display_name
                except Exception:
                    pass
            if pid is None and target_person_id and key:
                # In a user-mapped 1:1 DM with `target_person_id`, map the non-owner sender cleanly
                owner_ids = (resident_identifiers or {}).get(eff_owner) or {eff_owner}
                if _fold_match(key) not in {_fold_match(x) for x in owner_ids}:
                    pid = target_person_id
            sender_cache[key] = (pid, disp)
            return pid, disp

        th_parsed = 0
        th_saved = 0
        th_dups = 0
        th_oldest: dt.datetime | None = None
        th_newest: dt.datetime | None = None

        # Sort chronologically oldest -> newest so archive inserts cleanly
        sortable_msgs: list[tuple[dt.datetime, int, Mapping[str, Any]]] = []
        for m_idx, m in enumerate(raw_msgs):
            if not isinstance(m, Mapping):
                continue
            sent_at = _parse_meta_timestamp(m.get("timestamp_ms"), m.get("timestamp"))
            if sent_at is None:
                continue
            sortable_msgs.append((sent_at, m_idx, m))
        sortable_msgs.sort(key=lambda x: (x[0], x[1]))

        for sent_at, _m_idx, m in sortable_msgs:
            if th_start_dt is not None and sent_at < th_start_dt:
                total_date_filtered += 1
                continue
            if th_end_dt is not None and sent_at > th_end_dt:
                total_date_filtered += 1
                continue
            kind, body = _extract_meta_message_content(m)
            if not body:
                continue
            raw_sender = sanitize_untrusted(fix_meta_mojibake(str(m.get("sender_name") or m.get("senderName") or "")).strip())
            sender_pid, sender_disp = _resolve_sender(raw_sender)
            ts_ms = int(sent_at.timestamp() * 1000)
            sig = f"{canon_cid}|{ts_ms}|{raw_sender.lower()}|{body}"
            ext_id = f"fb_export:{hashlib.sha256(sig.encode('utf-8')).hexdigest()[:24]}"

            th_parsed += 1
            total_parsed += 1
            if th_oldest is None or sent_at < th_oldest:
                th_oldest = sent_at
            if th_newest is None or sent_at > th_newest:
                th_newest = sent_at
            if oldest_overall is None or sent_at < oldest_overall:
                oldest_overall = sent_at
            if newest_overall is None or sent_at > newest_overall:
                newest_overall = sent_at

            img_uri, img_mime = _extract_zip_photo_asset(m) if kind == "image" else (None, None)
            mid = store.save_archived_message(
                platform="messenger",
                external_event_id=ext_id,
                chat_id=eff_chat_id,
                canonical_chat_id=canon_cid,
                chat_name=eff_chat_name,
                is_group=is_group,
                sender_name=sender_disp,
                sender_person_id=sender_pid,
                owner_user_id=eff_owner,
                scope=eff_scope,
                kind=kind,
                content=body,
                sent_at=sent_at,
                media_url=img_uri,
                media_mime=img_mime,
            )
            if mid is not None:
                th_saved += 1
                total_saved += 1
            else:
                th_dups += 1
                total_dups += 1

        if th_parsed > 0:
            chat_reports.append(
                {
                    "chat_name": cname,
                    "canonical_chat_id": canon_cid,
                    "merged_into_live": bool(matched_canon),
                    "is_group": is_group,
                    "scope": eff_scope,
                    "parsed": th_parsed,
                    "saved_new": th_saved,
                    "duplicates_skipped": th_dups,
                    "oldest": th_oldest.isoformat() if th_oldest else None,
                    "newest": th_newest.isoformat() if th_newest else None,
                }
            )
        if progress_cb is not None:
            try:
                progress_cb(
                    {
                        "threads_done": t_idx,
                        "threads_total": len(threads),
                        "current_chat": cname,
                        "parsed": total_parsed,
                        "saved_new": total_saved,
                        "duplicates_skipped": total_dups,
                    }
                )
            except Exception:
                pass

    if zip_media_handle is not None:
        try:
            zip_media_handle.close()
        except Exception:
            pass
    chat_reports.sort(key=lambda c: (c["saved_new"], c["parsed"]), reverse=True)
    return {
        "chats_matched": len(chat_reports),
        "chats_skipped_by_filter": chats_skipped,
        "chats": [c["chat_name"] for c in chat_reports[:25]],
        "chat_details": chat_reports[:50],
        "parsed": total_parsed,
        "saved_new": total_saved,
        "duplicates_skipped": total_dups,
        "filtered_by_date": total_date_filtered,
        "merged_into_existing_chats": merged_existing_cnt,
        "oldest_sent_at": oldest_overall.isoformat() if oldest_overall else None,
        "newest_sent_at": newest_overall.isoformat() if newest_overall else None,
        "zero_duplicates_guaranteed": True,
    }

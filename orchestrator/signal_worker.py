"""Real-time two-way Signal Chat Worker (1:1 Private, Note-to-Self, and Signal Group Chats).

Supports both deployment topologies seamlessly:
1. **Linked Device on a resident's own Signal phone** (e.g. Przemek's `+48665763670`):
   - **1:1 Private Chat**: Resident writes in Signal's **Note to Self („Notatka dla siebie”)** —
     Alfred responds with `🤖 Alfred:` prefix (`channel="private"`, unlocks requester's vault locally on Bocian,
     0 cloud leakage, multi-layer anti-loop protection so Alfred never replies to his own messages).
   - **1:1 DM with another resident (e.g. Marta ↔ Przemek)**: Silent by default unless explicitly called
     with `"Alfred, ..."` / `"@Alfred ..."` / `"/alfred ..."` (configurable via `dm_mention_enabled`).
   - **Signal Group Chat** (e.g. dedicated **„Dom (Alfred)”** group with Przemek + Marta, or any opted-in group):
     Per-group mode in Redis (`always` | `mention` | `archive_only` | `off`, default `off` for external groups!).
2. **Dedicated Signal phone number for Alfred**:
   - **1:1 Private Chat**: Przemek & Marta DM Alfred directly -> each gets their own `channel="private"` vault session!
   - **Signal Group Chat**: Add Alfred's number to any household group -> obeys per-group mode (`always`/`mention`/`off`).

Privacy & Security Invariants:
- Only authorized household residents (`voice_access == "full"`, i.e. Przemek & Marta) may trigger Alfred.
- Group chats ALWAYS run on `channel="public"` (`HouseMode.FAMILY` for residents-only groups, `HouseMode.GUESTS`
  if non-residents are members) — personal vaults (`PRIVATE:*`) are NEVER leaked into a group chat!
- If a resident asks a vault-gated question in a group chat, Alfred answers privately via 1:1 Signal DM/Note-to-Self.
- Voice notes are transcribed 100% locally (Parakeet/Whisper-PL) and receipt images are parsed 100% locally (Gemma-4-12B).
"""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import json
import logging
import os
import re
import threading
import time
from collections import deque
from typing import Any, Callable

from audio.stt import parse_wake_utterance

from .asset_store import LocalAssetStore, StoredAsset, get_default_asset_store
from .connectors import CalendarConnector, SignalConnector, encode_signal_api_group_id
from .fast_retrieval import FastMemoryRetriever
from .household_ledger import (
    ExpenseManager,
    SignalHouseholdBoard,
    ShoppingListManager,
    beneficiary_label,
    format_pln,
)
from .message_bridges import decode_audio_bytes_to_pcm16, epoch_to_utc, parse_resident_phones, resolve_chat_scope
from .persons import PersonProfile, PersonRegistry, default_household_registry
from .privacy import HouseMode, PrivacyState
from .turn_handler import TurnHandler

log = logging.getLogger("alfred.signal_worker")

SIGNAL_CONFIG_REDIS_KEY = "alfred:signal:chat_config"
SIGNAL_STATUS_REDIS_KEY = "alfred:signal:worker_status"
DEFAULT_REPLY_PREFIX = "🤖 Alfred:\n"
_BOT_SELF_PREFIXES = ("🤖 alfred:", "🤖 alfred ", "🔔 ")
_MENTION_RE = re.compile(
    r"^\s*(?:@?alfred(?:zie|ku)?|/alfred|hej\s+alfred(?:zie)?|cześć\s+alfred(?:zie)?|czesc\s+alfred(?:zie)?)\b[\s,:;!?.\-]*",
    re.IGNORECASE,
)
_RECEIPT_RE = re.compile(
    r"\b(paragon|rachun|faktur|zakup|sklep|receipt|wydatek|wydatki|koszt|zap[łl]aci)\w*",
    re.IGNORECASE,
)


def _extract_receipt_caption_hints(
    caption: str,
    *,
    default_payer: str,
    default_scope: str,
) -> tuple[str, str, str]:
    """Infer `(scope, paid_by, beneficiary)` overrides from optional Signal caption accompanying a receipt."""
    txt = (caption or "").strip().lower()
    scope = default_scope
    paid_by = default_payer
    beneficiary = ""
    if not txt:
        return scope, paid_by, beneficiary

    if re.search(r"\b(?:prywatn\w*|sejf\w*|tylko\s+dla\s+mnie)\b", txt):
        scope = f"PRIVATE:{default_payer}" if default_payer in ("przemek", "marta") else default_scope
        beneficiary = default_payer if default_payer in ("przemek", "marta") else beneficiary
    elif re.search(r"\b(?:wsp[óo]ln\w*|domow\w*|rodzinn\w*)\b", txt):
        scope = "HOUSEHOLD"

    if re.search(r"\b(?:p[łl]aci[łl]a|zap[łl]aci[łl]a|p[łl]atnik\s*[:=]?\s*)marta\b", txt):
        paid_by = "marta"
    elif re.search(r"\b(?:p[łl]aci[łl]|zap[łl]aci[łl]|p[łl]atnik\s*[:=]?\s*)przem(?:ek|ys[łl]aw)\b", txt):
        paid_by = "przemek"

    if re.search(r"\b(?:dla\s+romka|na\s+romka|romek|romk[a-z]*|przedszkol\w*)\b", txt):
        beneficiary = "romek"
    elif re.search(r"\b(?:dla\s+marty|na\s+mart[eę]|osobist\w*\s+marty)\b", txt):
        beneficiary = "marta"
    elif re.search(r"\b(?:dla\s+przemka|na\s+przemka|osobist\w*\s+przemka)\b", txt):
        beneficiary = "przemek"
    elif re.search(r"\b(?:na\s+dom|op[łl]at\w*|rachun\w*\s+za\s+dom|\bdom\b)\b", txt):
        beneficiary = "dom"
    elif re.search(r"\b(?:wsp[óo]ln\w*|razem|oboje)\b", txt):
        beneficiary = "wspolne"

    return scope, paid_by, beneficiary

VALID_GROUP_MODES = frozenset({"off", "archive_only", "mention", "always"})


def default_signal_chat_config() -> dict[str, Any]:
    return {
        "enabled": True,
        "note_to_self_enabled": True,
        "dm_mention_enabled": True,
        "archive_incoming": True,
        "edit_in_place_enabled": True,
        "sync_shopping_board_enabled": True,
        "reply_prefix": DEFAULT_REPLY_PREFIX,
        "household_group_id": "",  # empty = auto-detect residents-only Signal group (e.g. 'Dom (Alfred)')
        "group_modes": {},  # group_id (or internal_id) -> 'off' | 'archive_only' | 'mention' | 'always'
    }


def load_signal_chat_config(redis_client: Any) -> dict[str, Any]:
    cfg = default_signal_chat_config()
    if redis_client is None:
        return cfg
    try:
        raw = redis_client.get(SIGNAL_CONFIG_REDIS_KEY)
        if raw:
            parsed = json.loads(raw if isinstance(raw, str) else raw.decode("utf-8"))
            if isinstance(parsed, dict):
                cfg["enabled"] = bool(parsed.get("enabled", True))
                cfg["note_to_self_enabled"] = bool(parsed.get("note_to_self_enabled", True))
                cfg["dm_mention_enabled"] = bool(parsed.get("dm_mention_enabled", True))
                cfg["archive_incoming"] = bool(parsed.get("archive_incoming", True))
                cfg["edit_in_place_enabled"] = bool(parsed.get("edit_in_place_enabled", True))
                cfg["sync_shopping_board_enabled"] = bool(parsed.get("sync_shopping_board_enabled", True))
                if isinstance(parsed.get("reply_prefix"), str):
                    cfg["reply_prefix"] = parsed["reply_prefix"]
                if isinstance(parsed.get("household_group_id"), str):
                    cfg["household_group_id"] = parsed["household_group_id"].strip()
                gm = parsed.get("group_modes")
                if isinstance(gm, dict):
                    clean_gm: dict[str, str] = {}
                    for k, v in gm.items():
                        mode = str(v or "off").strip().lower()
                        if str(k).strip() and mode in VALID_GROUP_MODES:
                            clean_gm[str(k).strip()] = mode
                    cfg["group_modes"] = clean_gm
    except Exception as exc:
        log.debug("Could not load Signal chat config from Redis: %s", exc)
    return cfg


def save_signal_chat_config(redis_client: Any, updates: dict[str, Any]) -> dict[str, Any]:
    cfg = load_signal_chat_config(redis_client)
    for bool_key in (
        "enabled",
        "note_to_self_enabled",
        "dm_mention_enabled",
        "archive_incoming",
        "edit_in_place_enabled",
        "sync_shopping_board_enabled",
    ):
        if bool_key in updates and updates[bool_key] is not None:
            cfg[bool_key] = bool(updates[bool_key])
    if "reply_prefix" in updates and isinstance(updates["reply_prefix"], str):
        cfg["reply_prefix"] = updates["reply_prefix"][:40]
    if "household_group_id" in updates and updates["household_group_id"] is not None:
        cfg["household_group_id"] = str(updates["household_group_id"]).strip()[:160]
    if isinstance(updates.get("group_modes"), dict):
        gm = dict(cfg.get("group_modes") or {})
        for gid, mode_raw in updates["group_modes"].items():
            gkey = str(gid or "").strip()
            mode = str(mode_raw or "off").strip().lower()
            if not gkey:
                continue
            if mode not in VALID_GROUP_MODES:
                raise ValueError(f"Nieprawidłowy tryb grupy Signal: {mode_raw!r} (dozwolone: off, archive_only, mention, always)")
            gm[gkey] = mode
        cfg["group_modes"] = gm
    if redis_client is not None:
        redis_client.set(SIGNAL_CONFIG_REDIS_KEY, json.dumps(cfg, ensure_ascii=False))
    return cfg


def signal_message_hash(target: str, text: str) -> str:
    """Canonical anti-loop hash shared across SignalChatWorker, NotificationBroker, VoiceWorker, and Admin UI."""
    norm = " ".join((text or "").strip().lower().split())[:240]
    return hashlib.sha256(f"{(target or '').strip().lower()}|{norm}".encode("utf-8")).hexdigest()[:24]


def record_signal_outbound_echo(
    redis_client: Any,
    target: str,
    text: str,
    timestamp: int | None = None,
) -> None:
    """Record an outbound Alfred Signal message in Redis so SignalChatWorker ignores its Linked-Device sync echo."""
    if redis_client is None or not (target or "").strip() or not (text or "").strip():
        return
    h = signal_message_hash(target, text)
    try:
        if hasattr(redis_client, "setex"):
            redis_client.setex(f"alfred:signal:sent_hash:{h}", 180, "1")
            if timestamp is not None:
                redis_client.setex(f"alfred:signal:sent_ts:{int(timestamp)}", 3600, "1")
        elif hasattr(redis_client, "set"):
            redis_client.set(f"alfred:signal:sent_hash:{h}", "1", ex=180)
            if timestamp is not None:
                redis_client.set(f"alfred:signal:sent_ts:{int(timestamp)}", "1", ex=3600)
    except Exception:
        pass


def is_residents_only_signal_group(
    group: dict[str, Any],
    *,
    resident_phones: dict[str, str] | None = None,
    person_registry: PersonRegistry | None = None,
) -> bool:
    """Return True iff every member in `group` is a known full-access adult household resident."""
    members = [str(m).strip() for m in (group.get("members") or []) if str(m).strip()]
    if not members:
        return False
    res_tails: set[str] = set()
    for ph in (resident_phones or parse_resident_phones()).values():
        t = _digits_tail9(ph)
        if t:
            res_tails.add(t)
    reg = person_registry or default_household_registry()
    for p in reg.all():
        if p.voice_access == "full":
            for cand in (p.phone_number, p.signal_id):
                t = _digits_tail9(cand or "")
                if t:
                    res_tails.add(t)
    for m in members:
        mt = _digits_tail9(m)
        if mt and mt in res_tails:
            continue
        mp = reg.resolve_contact(platform="signal", sender_id=m, phone=m if mt else "")
        if mp is not None and mp.voice_access == "full":
            continue
        return False
    return True


_HOUSEHOLD_GROUP_NAME_CACHE: dict[tuple[int, str], tuple[float, str, str]] = {}


def resolve_household_signal_group(
    signal_connector: Any,
    *,
    redis_client: Any = None,
    person_registry: PersonRegistry | None = None,
    resident_phones: dict[str, str] | None = None,
    groups: list[dict[str, Any]] | None = None,
) -> tuple[str, str, str] | None:
    """Resolve the single household Signal group (`(api_group_id, group_name, source)`).

    Priority:
    1. Explicit `household_group_id` in Redis `alfred:signal:chat_config` (`source='config'`).
    2. Explicit `ALFRED_SIGNAL_HOUSEHOLD_GROUP_ID` env var (`source='env'`).
    3. Safe auto-detection strictly among `residents_only` groups (`source='auto'`):
       - mode == 'always' (e.g. 'Dom (Alfred)')
       - mode == 'mention'
       - name containing 'dom' / 'alfred' / 'rodzin'
       - residents-only group with >= 2 members
    Never auto-selects external groups containing non-residents!
    """
    cfg = load_signal_chat_config(redis_client)
    cfg_gid = str(cfg.get("household_group_id") or "").strip()
    env_gid = os.environ.get("ALFRED_SIGNAL_HOUSEHOLD_GROUP_ID", "").strip()
    gm = cfg.get("group_modes") or {}

    explicit_gid = cfg_gid or env_gid
    explicit_src = "config" if cfg_gid else ("env" if env_gid else "")
    if explicit_gid and groups is None:
        cache_key = (id(signal_connector), explicit_gid)
        cached = _HOUSEHOLD_GROUP_NAME_CACHE.get(cache_key)
        if cached is not None and (time.monotonic() - cached[0]) < 300.0:
            return (cached[1], cached[2], explicit_src)
        cached_name = str(cfg.get("household_group_name") or "").strip()
        if cfg_gid and cached_name:
            resolved = (
                signal_connector.resolve_send_group_id(cfg_gid)
                if signal_connector is not None and hasattr(signal_connector, "resolve_send_group_id")
                else encode_signal_api_group_id(cfg_gid)
            )
            api_id = resolved or cfg_gid
            _HOUSEHOLD_GROUP_NAME_CACHE[cache_key] = (time.monotonic(), api_id, cached_name)
            return (api_id, cached_name, "config")

    raw_groups: list[dict[str, Any]] = list(groups) if groups is not None else []
    if not raw_groups and signal_connector is not None and hasattr(signal_connector, "list_groups"):
        try:
            if not getattr(signal_connector, "dry_run", False):
                raw_groups = list(signal_connector.list_groups() or [])
        except Exception as exc:
            log.debug("Could not list Signal groups for household channel resolution: %s", exc)

    def _find_name(target_gid: str) -> tuple[str, str]:
        for g in raw_groups:
            gid = str(g.get("id") or "").strip()
            iid = str(g.get("internal_id") or "").strip()
            if target_gid in (gid, iid):
                return (gid or encode_signal_api_group_id(target_gid), str(g.get("name") or "Kanał domowy"))
        resolved = (
            signal_connector.resolve_send_group_id(target_gid)
            if signal_connector is not None and hasattr(signal_connector, "resolve_send_group_id")
            else encode_signal_api_group_id(target_gid)
        )
        return (resolved or target_gid, "Kanał domowy")

    if cfg_gid:
        api_id, gname = _find_name(cfg_gid)
        if groups is None:
            _HOUSEHOLD_GROUP_NAME_CACHE[(id(signal_connector), cfg_gid)] = (time.monotonic(), api_id, gname)
        return (api_id, gname, "config")
    if env_gid:
        api_id, gname = _find_name(env_gid)
        if groups is None:
            _HOUSEHOLD_GROUP_NAME_CACHE[(id(signal_connector), env_gid)] = (time.monotonic(), api_id, gname)
        return (api_id, gname, "env")

    # Safe auto-detect strictly within residents_only groups
    res_groups = [
        g
        for g in raw_groups
        if not g.get("blocked", False)
        and g.get("member", True)
        and is_residents_only_signal_group(g, resident_phones=resident_phones, person_registry=person_registry)
    ]
    if not res_groups:
        return None

    def _mode_of(g: dict[str, Any]) -> str:
        gid = str(g.get("id") or "").strip()
        iid = str(g.get("internal_id") or "").strip()
        return str(gm.get(gid) or gm.get(iid) or "off").strip().lower()

    def _score(g: dict[str, Any]) -> tuple[int, int, int]:
        mode = _mode_of(g)
        mode_rank = 3 if mode == "always" else (2 if mode == "mention" else (1 if mode == "archive_only" else 0))
        name_low = str(g.get("name") or "").lower()
        name_rank = 2 if ("dom" in name_low or "alfred" in name_low) else (1 if "rodzin" in name_low else 0)
        multi_rank = 1 if len(g.get("members") or []) >= 2 else 0
        return (mode_rank, name_rank, multi_rank)

    best = max(res_groups, key=_score)
    best_id = str(best.get("id") or "").strip() or encode_signal_api_group_id(str(best.get("internal_id") or ""))
    if not best_id:
        return None
    return (best_id, str(best.get("name") or "Kanał domowy"), "auto")


def strip_signal_mention(text: str) -> tuple[bool, str]:
    """Detect explicit Signal callout (`Alfred, ...`, `@Alfred ...`, `/alfred ...`, `Hej Alfred ...`)."""
    s = (text or "").strip()
    if not s:
        return False, ""
    m = _MENTION_RE.match(s)
    if m:
        return True, s[m.end() :].strip()
    parsed = parse_wake_utterance(s)
    if parsed.is_wake:
        return True, parsed.command.strip()
    return False, s


def _digits_tail9(val: str) -> str:
    d = re.sub(r"\D+", "", val or "")
    return d[-9:] if len(d) >= 9 else d


class SignalChatWorker:
    """Listens on `signal-cli-rest-api` (WebSocket json-rpc or REST fallback) and handles 1:1 & Group chats."""

    def __init__(
        self,
        *,
        signal_connector: SignalConnector,
        turn_handler: TurnHandler,
        retriever: FastMemoryRetriever,
        pg: Any,
        redis_client: Any = None,
        person_registry_provider: Callable[[], PersonRegistry] | None = None,
        calendar_connector: CalendarConnector | None = None,
        stt_factory: Callable[[], Any] | None = None,
        asset_store: LocalAssetStore | None = None,
        max_message_age_s: float = 180.0,
    ) -> None:
        self.signal = signal_connector
        self.turn_handler = turn_handler
        self.retriever = retriever
        self.pg = pg
        self.redis = redis_client
        self._registry_provider = person_registry_provider
        self.calendar = calendar_connector
        self._stt_factory = stt_factory
        self._stt_backend: Any = None
        self.asset_store: LocalAssetStore = asset_store if asset_store is not None else get_default_asset_store()
        self.signal_board = SignalHouseholdBoard(
            signal_connector=signal_connector,
            pg=pg,
            redis_client=redis_client,
        )
        self.expense_mgr: ExpenseManager | None = ExpenseManager(pg) if hasattr(pg, "_tx") else None
        self.shopping_mgr: ShoppingListManager | None = ShoppingListManager(pg) if hasattr(pg, "_tx") else None
        self.max_message_age_s = float(max_message_age_s)

        self._lock = threading.Lock()
        self._connectors: dict[str, SignalConnector] = {}
        if signal_connector.sender_number:
            self._connectors[signal_connector.sender_number] = signal_connector
        self._account_stats: dict[str, dict[str, Any]] = {}
        self._sent_ts: deque[int] = deque(maxlen=256)
        self._sent_hashes: deque[str] = deque(maxlen=256)
        self._seen_keys: deque[str] = deque(maxlen=512)
        self._stats: dict[str, Any] = {
            "connected": False,
            "account": "",
            "accounts_connected": [],
            "accounts": {},
            "topology": "unpaired",
            "owner_person_id": None,
            "messages_seen": 0,
            "replies_sent": 0,
            "last_event_at": None,
            "last_reply_at": None,
            "last_error": None,
        }

    def _get_account_connector(self, account_number: str) -> SignalConnector:
        num = (account_number or "").strip()
        if not num or num == self.signal.sender_number or not self.signal.base_url or getattr(self.signal, "_explicit_dry_run", False):
            return self.signal
        with self._lock:
            existing = self._connectors.get(num)
            if existing is not None:
                return existing
            conn = SignalConnector(
                base_url=self.signal.base_url,
                sender_number=num,
                timeout=getattr(self.signal, "timeout", 15),
                auto_discover=True,
            )
            self._connectors[num] = conn
            return conn

    def _connector_for_person(self, reg: PersonRegistry, person_id: str) -> tuple[SignalConnector, str] | None:
        """If `person_id` has their own linked Signal account, return `(connector, account_number)` for direct Note-to-Self delivery."""
        pid = (person_id or "").strip().lower()
        if not pid:
            return None
        prof = reg.get(pid)
        if prof is None:
            return None
        target_tails = {_digits_tail9(ph) for ph in prof.all_phones() if _digits_tail9(ph)}
        if not target_tails:
            return None
        with self._lock:
            known_nums = list(self._connectors.keys())
        if self.signal.sender_number and self.signal.sender_number not in known_nums:
            known_nums.append(self.signal.sender_number)
        for num in known_nums:
            if _digits_tail9(num) in target_tails:
                return self._get_account_connector(num), num
        return None

    def _get_registry(self) -> PersonRegistry:
        if self._registry_provider is not None:
            try:
                reg = self._registry_provider()
                if reg and reg.all():
                    return reg
            except Exception:
                pass
        if hasattr(self.pg, "load_persons"):
            try:
                reg = self.pg.load_persons()
                if reg and reg.all():
                    return reg
            except Exception:
                pass
        return default_household_registry()

    def _account_owner(self, reg: PersonRegistry, account_number: str) -> PersonProfile | None:
        if not account_number:
            return None
        p = reg.resolve_contact(platform="signal", sender_id=account_number, phone=account_number)
        if p is not None and p.voice_access == "full":
            return p
        return None

    def _resolve_sender(
        self,
        reg: PersonRegistry,
        msg: dict[str, Any],
        own_owner: PersonProfile | None,
        *,
        sig_conn: SignalConnector | None = None,
    ) -> PersonProfile | None:
        conn = sig_conn or self.signal
        src = str(msg.get("source") or "").strip()
        src_uuid = str(msg.get("source_uuid") or "").strip()
        src_name = str(msg.get("source_name") or "").strip()
        own_num = conn.sender_number
        if own_owner is not None and (
            msg.get("is_sync_sent")
            or (_digits_tail9(src) and _digits_tail9(src) == _digits_tail9(own_num))
            or (conn.account_aci and src_uuid.lower() == conn.account_aci.lower())
        ):
            return own_owner
        return reg.resolve_contact(
            platform="signal",
            sender_id=src or src_uuid,
            phone=src if src.startswith("+") or len(_digits_tail9(src)) >= 9 else "",
            sender_name=src_name,
        )

    @staticmethod
    def _msg_hash(target: str, text: str) -> str:
        return signal_message_hash(target, text)

    def _mark_sent(self, target: str, text: str, timestamp: int | None) -> None:
        h = self._msg_hash(target, text)
        with self._lock:
            self._sent_hashes.append(h)
            if timestamp is not None:
                self._sent_ts.append(int(timestamp))
        record_signal_outbound_echo(self.redis, target, text, timestamp=timestamp)

    def _is_own_bot_echo(self, target: str, text: str, timestamp: Any) -> bool:
        low = (text or "").lstrip().lower()
        if any(low.startswith(pfx) for pfx in _BOT_SELF_PREFIXES):
            return True
        ts_int: int | None = None
        if isinstance(timestamp, (int, float)) and timestamp > 0:
            ts_int = int(timestamp)
        h = self._msg_hash(target, text)
        with self._lock:
            if ts_int is not None and ts_int in self._sent_ts:
                return True
            if h in self._sent_hashes:
                return True
        if self.redis is not None:
            try:
                if ts_int is not None and self.redis.exists(f"alfred:signal:sent_ts:{ts_int}"):
                    return True
                if self.redis.exists(f"alfred:signal:sent_hash:{h}"):
                    return True
            except Exception:
                pass
        return False

    def _mark_and_check_seen(
        self,
        msg: dict[str, Any],
        *,
        sender: PersonProfile | None = None,
        owner_id: str = "",
    ) -> bool:
        """Return True if this exact Signal message was already processed (canonical across multi-account residents)."""
        src_raw = str(msg.get("source") or "").strip()
        src_key = sender.person_id if sender is not None else (_digits_tail9(src_raw) or src_raw)
        gid = str(msg.get("group_id") or "").strip()
        if gid:
            chat_key = f"grp:{gid}"
        elif msg.get("is_note_to_self"):
            chat_key = f"nts:{owner_id or src_key}"
        else:
            dst_raw = str(msg.get("destination") or "").strip()
            t_src = _digits_tail9(src_raw)
            t_dst = _digits_tail9(dst_raw)
            if t_src and t_dst:
                chat_key = "dm:" + "+".join(sorted((t_src, t_dst)))
            else:
                chat_key = f"dm:{dst_raw or src_raw}"
        key = f"{src_key}:{chat_key}:{msg.get('timestamp') or ''}"
        with self._lock:
            if key in self._seen_keys:
                return True
            self._seen_keys.append(key)
        if self.redis is not None:
            try:
                was_new = self.redis.set(f"alfred:signal:seen:{hashlib.sha1(key.encode()).hexdigest()[:20]}", "1", nx=True, ex=86400)
                if not was_new:
                    return True
            except Exception:
                pass
        return False

    def _publish_status(self) -> None:
        if self.redis is None:
            return
        try:
            with self._lock:
                acct_snap = {k: dict(v) for k, v in self._account_stats.items()}
                connected_accts = [k for k, v in acct_snap.items() if v.get("connected")]
                snap = dict(self._stats)
                snap["accounts"] = acct_snap
                snap["accounts_connected"] = connected_accts
                if acct_snap:
                    snap["connected"] = len(connected_accts) > 0
                    if not snap.get("account") and connected_accts:
                        snap["account"] = connected_accts[0]
            snap["updated_at"] = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
            self.redis.setex(SIGNAL_STATUS_REDIS_KEY, 180, json.dumps(snap, ensure_ascii=False))
        except Exception:
            pass

    def _group_mode_for(self, cfg: dict[str, Any], group_id: str, api_group_id: str) -> str:
        gm = cfg.get("group_modes") or {}
        for k in (api_group_id, group_id):
            if k and k in gm:
                return str(gm[k]).strip().lower()
        return "off"

    def _lookup_group_info(self, group_id: str, *, sig_conn: SignalConnector | None = None) -> dict[str, Any] | None:
        if not group_id:
            return None
        conn = sig_conn or self.signal
        api_gid = encode_signal_api_group_id(group_id)
        try:
            for g in conn.list_groups():
                if g.get("internal_id") == group_id or g.get("id") == group_id or g.get("id") == api_gid:
                    return g
        except Exception:
            pass
        return None

    def _download_or_load_attachment(
        self,
        att: dict[str, Any],
        *,
        category: str,
        default_mime: str,
        metadata: dict[str, Any] | None = None,
    ) -> tuple[bytes, StoredAsset | None]:
        """Download a Signal attachment ONCE and persist it permanently in LocalAssetStore."""
        att_id = str(att.get("id") or "").strip()
        if not att_id:
            return b"", None
        ctype = str(att.get("contentType") or default_mime).split(";", 1)[0].strip().lower() or default_mime
        src_ref = f"signal:{att_id}"
        cached = self.asset_store.find_by_source(src_ref, categories=(category, "receipts", "chats", "voice"))
        if cached is not None:
            try:
                return cached.abs_path.read_bytes(), cached
            except OSError:
                pass
        raw = self.signal.download_attachment(att_id)
        if not raw:
            return b"", None
        stored: StoredAsset | None = None
        try:
            meta = dict(metadata or {})
            if att.get("filename"):
                meta["filename"] = str(att.get("filename"))[:160]
            stored = self.asset_store.save_bytes(
                raw,
                category=category,
                mime=ctype,
                source_ref=src_ref,
                metadata=meta,
            )
        except Exception as exc:
            log.debug("Could not persist Signal attachment %s locally: %s", att_id, exc)
        return raw, stored

    def _transcribe_voice_attachment(self, att: dict[str, Any]) -> str:
        att_id = str(att.get("id") or "").strip()
        if not att_id:
            return ""
        try:
            raw, _stored = self._download_or_load_attachment(att, category="voice", default_mime="audio/aac")
            if not raw:
                return ""
            pcm16 = decode_audio_bytes_to_pcm16(raw, timeout_s=20.0)
            if len(pcm16) < 640:
                return ""
            if self._stt_backend is None and self._stt_factory is not None:
                self._stt_backend = self._stt_factory()
            if self._stt_backend is None:
                return ""
            res = self._stt_backend.transcribe(pcm16, language="pl")
            return "" if getattr(res, "is_hallucination", False) else str(getattr(res, "text", "") or "").strip()
        except Exception as exc:
            log.warning("Signal voice attachment %s transcription failed: %s", att_id, exc)
            return ""

    def _handle_receipt_attachment(
        self,
        att: dict[str, Any],
        *,
        out_asset: list[StoredAsset] | None = None,
        scope: str = "HOUSEHOLD",
        paid_by: str = "przemek",
        beneficiary: str = "",
        caption: str = "",
        require_valid_receipt: bool = False,
    ) -> tuple[str | None, dict[str, Any] | None]:
        att_id = str(att.get("id") or "").strip()
        ctype = str(att.get("contentType") or "image/jpeg").split(";", 1)[0].strip().lower()
        if not att_id or not ctype.startswith("image/"):
            return None, None
        try:
            raw, stored = self._download_or_load_attachment(
                att,
                category="receipts" if not require_valid_receipt else "chats",
                default_mime=ctype,
                metadata={"platform": "signal", "kind": "receipt" if not require_valid_receipt else "photo"},
            )
            if stored is not None and out_asset is not None:
                out_asset.append(stored)
            if not raw:
                return None, None
            eff_scope, eff_payer, eff_ben = _extract_receipt_caption_hints(
                caption,
                default_payer=paid_by,
                default_scope=scope,
            )
            if beneficiary and not eff_ben:
                eff_ben = beneficiary

            b64 = base64.b64encode(raw).decode("ascii")
            parsed = SignalConnector.parse_receipt_auto(
                image_b64=b64,
                mime=ctype,
                local_llm=self.turn_handler.local_llm,
                gemini_client=getattr(self.turn_handler, "gemini", None),
                scope=eff_scope,
                redis_client=self.redis,
            )
            if not isinstance(parsed, dict) or not parsed:
                return None, None
            if require_valid_receipt and not parsed.get("is_valid_receipt"):
                return None, None

            # If opportunistically detected as a real receipt from a group photo, also save under receipts/
            if require_valid_receipt:
                try:
                    rec_stored = self.asset_store.save_bytes(
                        raw,
                        category="receipts",
                        mime=ctype,
                        source_ref=f"signal:receipt:{att_id}",
                        metadata={"platform": "signal", "kind": "receipt", "receipt": parsed},
                    )
                    stored = rec_stored
                    if out_asset is not None:
                        out_asset.clear()
                        out_asset.append(rec_stored)
                except Exception:
                    pass
            elif stored is not None:
                try:
                    self.asset_store.update_metadata(stored.local_uri, {"receipt": parsed})
                except Exception:
                    pass

            store = str(parsed.get("merchant") or parsed.get("store") or "Sklep").strip()
            total = parsed.get("total")
            currency = str(parsed.get("currency") or "PLN").strip().upper() or "PLN"
            date_str = str(parsed.get("date") or parsed.get("purchased_at") or "").strip()
            items = parsed.get("items") or []
            ocr_backend = str(parsed.get("ocr_backend") or "local_gemma")
            ocr_model = str(parsed.get("ocr_model") or ("gemini" if ocr_backend == "gemini" else "gemma-4-12b"))
            ocr_lbl = f"Gemini ({ocr_model})" if ocr_backend == "gemini" else f"lokalnie ({ocr_model})"
            parsed_cat = str(parsed.get("category") or "").strip().lower()

            # Automatically classify & log parsed document (receipt / invoice / bill / vehicle expense)
            saved_exp: dict[str, Any] | None = None
            if self.expense_mgr is not None and total is not None:
                try:
                    from .household_ledger import VehicleManager, classify_scanned_document  # noqa: PLC0415

                    veh_list: list[dict[str, Any]] = []
                    try:
                        if getattr(self.expense_mgr, "pg", None) is not None and hasattr(self.expense_mgr.pg, "_tx"):
                            veh_list = VehicleManager(self.expense_mgr.pg).list_vehicles(active_only=True, include_vaults=True)
                    except Exception:
                        veh_list = []
                    clf = classify_scanned_document(parsed, vehicles=veh_list)
                    doc_lbl = clf.get("document_type_label") or "Paragon"
                    note_parts = [f"Automatyczny odczyt z Signala ({ocr_lbl})"]
                    if parsed.get("payment_method"):
                        note_parts.append(f"płatność: {parsed['payment_method']}")
                    if clf.get("reason"):
                        note_parts.append(f"auto: {clf['reason']}")
                    if parsed.get("needs_review"):
                        note_parts.append("⚠️ różnica sumy pozycji — sprawdź w panelu")
                    saved_exp = self.expense_mgr.add_expense(
                        title=f"{doc_lbl}: {store}",
                        amount=total,
                        currency=currency,
                        category=parsed_cat or clf.get("category") or "",
                        merchant=store,
                        scope=eff_scope,
                        paid_by=eff_payer,
                        beneficiary=eff_ben,
                        expense_date=date_str or None,
                        source=clf.get("source") or "receipt",
                        expense_section=clf.get("expense_section") or "purchases",
                        document_type=clf.get("document_type") or "receipt",
                        document_number=clf.get("document_number") or "",
                        vehicle_id=clf.get("vehicle_id"),
                        vehicle_expense_type=clf.get("vehicle_expense_type") or "",
                        odometer_km=clf.get("odometer_km"),
                        fuel_liters=clf.get("fuel_liters"),
                        valid_until=clf.get("valid_until"),
                        receipt_asset_uri=stored.local_uri if stored is not None else None,
                        items=items if isinstance(items, list) else [],
                        notes=" • ".join(note_parts),
                    )
                    if getattr(self.turn_handler, "on_expense_changed", None) is not None:
                        try:
                            self.turn_handler.on_expense_changed()
                        except Exception:
                            pass
                except Exception as exp_exc:
                    log.warning("Auto-saving receipt expense failed: %s", exp_exc)

            total_disp = format_pln(total, currency) if total is not None else f"? {currency}"
            lines = [f"🧾 Paragon odczytany ({ocr_lbl}): {store} — suma: {total_disp}".strip()]
            if date_str:
                lines.append(f"Data: {date_str[:10]}")
            if isinstance(items, list) and items:
                fmt_list = [
                    s for s in (SignalConnector.format_receipt_item_compact(it, currency) for it in items[:10]) if s
                ]
                more = f" (+{len(items) - 10} więcej)" if len(items) > 10 else ""
                lines.append(f"Pozycje ({len(items)}): {', '.join(fmt_list)}{more}")
            if saved_exp is not None:
                lines.append(
                    f"💾 Zapisano wydatek pojedynczy #{saved_exp['expense_id']} "
                    f"(płatnik: {saved_exp['paid_by']}, dotyczy: {saved_exp.get('beneficiary_label') or beneficiary_label(saved_exp.get('beneficiary', 'wspolne'))}, zakres: {saved_exp['scope']})."
                )
            elif total is None:
                lines.append("⚠️ Nie udało się pewnie odczytać kwoty końcowej — uzupełnij wydatek w Panelu Admina.")
            return "\n".join(lines), saved_exp
        except Exception as exc:
            log.warning("Local receipt parsing for Signal attachment %s failed: %s", att_id, exc)
            return None, None

    def _archive_message(
        self,
        *,
        msg: dict[str, Any],
        sender: PersonProfile | None,
        owner_id: str,
        reg: PersonRegistry,
        group_info: dict[str, Any] | None,
        text: str,
        kind: str = "text",
        media_url: str | None = None,
        media_mime: str | None = None,
    ) -> None:
        eff_content = (text or "").strip() or ("[Zdjęcie]" if media_url else "")
        if not hasattr(self.pg, "save_archived_message") or not eff_content:
            return
        try:
            ts_raw = msg.get("timestamp")
            sent_at = epoch_to_utc(ts_raw) or dt.datetime.now(dt.timezone.utc)
            ts_ms = int(ts_raw) if isinstance(ts_raw, (int, float)) else int(sent_at.timestamp() * 1000)
            src = str(msg.get("source") or "").strip()
            dest = str(msg.get("destination") or "").strip()
            gid = str(msg.get("group_id") or "").strip()
            is_group = bool(gid)
            gname = (group_info.get("name") if group_info else "") or str(msg.get("group_name") or "") or gid

            res_phones = parse_resident_phones()
            for r_id in ("przemek", "marta"):
                rp = reg.get(r_id)
                if rp and rp.phone_number:
                    res_phones[r_id] = rp.phone_number
            res_ids = (
                self.pg.load_resident_bridge_identifiers(res_phones)
                if hasattr(self.pg, "load_resident_bridge_identifiers")
                else None
            )
            members = list(group_info.get("members") or []) if group_info else [src, dest]
            members = [m for m in members if m]
            if is_group:
                raw_chat_id = encode_signal_api_group_id(gid)
                canonical_chat_id = f"signal:group:{gid}"
                chat_label = f"Signal: {gname}"
            elif msg.get("is_note_to_self"):
                raw_chat_id = f"note_to_self:{owner_id}"
                canonical_chat_id = f"dm:signal:{owner_id}:self"
                chat_label = f"Signal: Notatka dla siebie ({owner_id})"
            else:
                peer = dest if msg.get("is_sync_sent") and dest else src
                peer_p = reg.resolve_contact(platform="signal", sender_id=peer, phone=peer)
                raw_chat_id = peer
                is_spouse_dm = (
                    peer_p is not None
                    and peer_p.voice_access == "full"
                    and peer_p.person_id in ("przemek", "marta")
                    and peer_p.person_id != owner_id
                )
                canonical_chat_id = (
                    "dm:signal:marta+przemek"
                    if is_spouse_dm
                    else f"dm:signal:{owner_id}:{_digits_tail9(peer) or peer}"
                )
                chat_label = f"Signal: {peer_p.display_name if peer_p else peer}"

            if hasattr(self.pg, "is_chat_ignored") and self.pg.is_chat_ignored(
                "signal",
                chat_id=raw_chat_id,
                canonical_chat_id=canonical_chat_id,
                chat_name=gname if is_group else chat_label,
            ):
                return

            ov = None
            if hasattr(self.pg, "get_chat_scope_override"):
                ov = self.pg.get_chat_scope_override("signal", canonical_chat_id) or self.pg.get_chat_scope_override("signal", raw_chat_id)
            if msg.get("is_note_to_self"):
                scope = f"PRIVATE:{owner_id}" if owner_id in ("przemek", "marta") else "HOUSEHOLD"
            else:
                scope = resolve_chat_scope(
                    owner_user_id=owner_id,
                    member_ids=members,
                    chat_name=gname if is_group else chat_label,
                    is_group=is_group,
                    resident_identifiers=res_ids,
                    override_scope=ov,
                )
            self.pg.save_archived_message(
                platform="signal",
                external_event_id=f"signal:{owner_id}:{src}:{ts_ms}",
                chat_id=raw_chat_id,
                canonical_chat_id=canonical_chat_id,
                remote_msg_id=f"sig:{_digits_tail9(src) or src}:{ts_ms}",
                chat_name=chat_label,
                is_group=is_group,
                sender_name=sender.display_name if sender else (msg.get("source_name") or src),
                sender_id=src,
                sender_person_id=sender.person_id if sender else None,
                owner_user_id=owner_id,
                scope=scope,
                kind=kind,
                content=eff_content,
                sent_at=sent_at,
                media_url=media_url,
                media_mime=media_mime,
            )
        except Exception as exc:
            log.debug("Signal message archive skipped: %s", exc)

    def _send_reply(
        self,
        *,
        target: str,
        text: str,
        is_group: bool,
        use_prefix: bool,
        prefix: str,
        edit_in_place: bool = False,
        board_key: str | None = None,
        entry_key: str = "",
        sig_conn: SignalConnector | None = None,
    ) -> dict[str, Any]:
        clean = (text or "").strip()
        if not clean:
            return {"status": "empty"}
        eff_conn = sig_conn or self.signal
        body = f"{prefix}{clean}" if (use_prefix and prefix) else clean
        # Pre-record hash BEFORE sending so an ultra-fast syncMessage echo is always caught!
        self._mark_sent(target, body, None)
        if is_group and edit_in_place and self.signal_board is not None:
            # Pin group board edits to primary connector when available so Signal edit target_sent_timestamp always matches author
            board_conn = self.signal if (self.signal.sender_number and not self.signal.dry_run) else eff_conn
            self.signal_board.signal = board_conn
            if board_key:
                res = self.signal_board.upsert_board_message(
                    board_key=board_key,
                    target_chat=target,
                    text=body,
                    is_group=True,
                )
            else:
                res = self.signal_board.post_or_update_household_feed(
                    target_chat=target,
                    text=clean,
                    entry_key=entry_key,
                    icon="🤖",
                    is_group=True,
                    board_prefix="household:chat",
                )
        else:
            res = eff_conn.send_message(target, body, is_group=is_group)
        self._mark_sent(target, body, res.get("timestamp"))
        with self._lock:
            self._stats["replies_sent"] = int(self._stats.get("replies_sent") or 0) + 1
            now_iso = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
            self._stats["last_reply_at"] = now_iso
            snum = eff_conn.sender_number or ""
            if snum and snum in self._account_stats:
                self._account_stats[snum]["replies_sent"] = int(self._account_stats[snum].get("replies_sent") or 0) + 1
                self._account_stats[snum]["last_reply_at"] = now_iso
        self._publish_status()
        return res

    def handle_message(self, msg: dict[str, Any], *, signal_connector: SignalConnector | None = None) -> dict[str, Any]:
        """Process one incoming Signal message (1:1 DM, Note-to-Self, or Signal Group) from any paired resident account."""
        cfg = load_signal_chat_config(self.redis)
        if not cfg.get("enabled", True):
            return {"action": "disabled"}

        eff_conn = signal_connector or self.signal
        reg = self._get_registry()
        own_num = eff_conn.ensure_sender_number()
        own_owner = self._account_owner(reg, own_num)
        is_linked_resident_phone = own_owner is not None
        owner_id = own_owner.person_id if own_owner is not None else "przemek"
        if eff_conn is self.signal:
            self._stats["account"] = own_num
            self._stats["topology"] = "linked_device" if is_linked_resident_phone else "dedicated_number"
            self._stats["owner_person_id"] = own_owner.person_id if own_owner else None

        gid = str(msg.get("group_id") or "").strip()
        is_group = bool(gid)
        api_gid = eff_conn.resolve_send_group_id(gid) if is_group else ""
        is_nts = bool(msg.get("is_note_to_self"))
        is_sync = bool(msg.get("is_sync_sent"))
        raw_text = str(msg.get("text") or "").strip()
        attachments = list(msg.get("attachments") or [])

        # Determine logical reply target for anti-loop checks
        if is_group:
            reply_target = api_gid
        elif is_nts:
            reply_target = own_num
        elif is_sync:
            reply_target = str(msg.get("destination") or "").strip()
        else:
            reply_target = str(msg.get("source") or "").strip()

        sender = self._resolve_sender(reg, msg, own_owner, sig_conn=eff_conn)

        # 1. Anti-loop & canonical cross-account deduplication checks (MUST run first!)
        if self._is_own_bot_echo(reply_target, raw_text, msg.get("timestamp")):
            return {"action": "ignored_self_echo"}
        if self._mark_and_check_seen(msg, sender=sender, owner_id=owner_id):
            return {"action": "ignored_duplicate"}

        with self._lock:
            now_iso = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
            self._stats["messages_seen"] = int(self._stats.get("messages_seen") or 0) + 1
            self._stats["last_event_at"] = now_iso
            if own_num and own_num in self._account_stats:
                self._account_stats[own_num]["messages_seen"] = int(self._account_stats[own_num].get("messages_seen") or 0) + 1
                self._account_stats[own_num]["last_event_at"] = now_iso

        group_info = self._lookup_group_info(gid, sig_conn=eff_conn) if is_group else None

        # 2. Age guard (never reply to stale history sync messages older than max_message_age_s)
        sent_at = epoch_to_utc(msg.get("timestamp"))
        if sent_at is not None:
            age_s = (dt.datetime.now(dt.timezone.utc) - sent_at).total_seconds()
            if age_s > self.max_message_age_s:
                if cfg.get("archive_incoming", True) and raw_text:
                    self._archive_message(msg=msg, sender=sender, owner_id=owner_id, reg=reg, group_info=group_info, text=raw_text)
                return {"action": "archived_stale", "age_s": round(age_s, 1)}

        # 3. Handle audio/image attachments locally if present (and persist every asset locally!)
        eff_text = raw_text
        msg_kind = "text"
        receipt_reply: str | None = None
        receipt_saved_expense: dict[str, Any] | None = None
        saved_media_url: str | None = None
        saved_media_mime: str | None = None
        gmode_pre = self._group_mode_for(cfg, gid, api_gid) if is_group else ""
        is_resident_sender = sender is not None and sender.voice_access == "full"
        explicit_receipt_caption = bool(_RECEIPT_RE.search(eff_text))
        for att in attachments:
            if not isinstance(att, dict):
                continue
            ct = str(att.get("contentType") or "").split(";", 1)[0].strip().lower()
            if ct.startswith("audio/") and not eff_text:
                transcribed = self._transcribe_voice_attachment(att)
                if transcribed:
                    eff_text = transcribed
                    msg_kind = "voice"
                    explicit_receipt_caption = bool(_RECEIPT_RE.search(eff_text))
            elif ct.startswith("image/"):
                msg_kind = "image"
                # Parse receipt locally for any resident image in Note-to-Self, dedicated Alfred DM,
                # active Signal group (Dom (Alfred)), or explicit receipt caption!
                can_try_receipt = is_resident_sender and (
                    is_nts
                    or (not is_group and not is_linked_resident_phone)
                    or explicit_receipt_caption
                    or (is_group and gmode_pre in ("mention", "always"))
                )
                if can_try_receipt:
                    asset_holder: list[StoredAsset] = []
                    # Default scope is HOUSEHOLD so receipts appear in household budget immediately
                    # (unless caption explicitly asks for 'prywatny'/'sejf')
                    rec_scope = "HOUSEHOLD"
                    rec_payer = sender.person_id if sender else owner_id
                    # Opportunistic group photos without 'paragon' keyword only log/reply if Gemma confirms a real receipt
                    opportunistic = is_group and not explicit_receipt_caption
                    r_txt, r_exp = self._handle_receipt_attachment(
                        att,
                        out_asset=asset_holder,
                        scope=rec_scope,
                        paid_by=rec_payer,
                        caption=eff_text,
                        require_valid_receipt=opportunistic,
                    )
                    if r_txt:
                        receipt_reply = r_txt
                        receipt_saved_expense = r_exp
                    if asset_holder and not saved_media_url:
                        saved_media_url = asset_holder[0].local_uri
                        saved_media_mime = asset_holder[0].mime
                else:
                    try:
                        _raw_img, stored_img = self._download_or_load_attachment(
                            att,
                            category="chats",
                            default_mime=ct or "image/jpeg",
                            metadata={"platform": "signal", "group_id": gid or None},
                        )
                        if stored_img is not None and not saved_media_url:
                            saved_media_url = stored_img.local_uri
                            saved_media_mime = stored_img.mime
                    except Exception as exc:
                        log.debug("Signal image local persistence skipped: %s", exc)

        if not eff_text and not receipt_reply and not saved_media_url:
            return {"action": "ignored_empty"}

        # 4. Determine channel, trigger rules, and privacy mode
        prefix = str(cfg.get("reply_prefix", DEFAULT_REPLY_PREFIX))
        should_reply = False
        question = eff_text
        channel = "private"
        privacy: PrivacyState | None = None
        use_prefix = is_linked_resident_phone  # distinguish Alfred's replies when sharing Przemek's Signal account

        if is_group:
            if hasattr(self.pg, "is_chat_ignored") and self.pg.is_chat_ignored(
                "signal",
                chat_id=api_gid,
                canonical_chat_id=f"signal:group:{gid}",
                remote_id=gid,
                chat_name=(group_info.get("name") if group_info else "") or str(msg.get("group_name") or ""),
            ):
                return {"action": "ignored_chat", "group_id": api_gid}
            gmode = self._group_mode_for(cfg, gid, api_gid)
            if gmode == "off":
                return {"action": "ignored_group_off", "group_id": api_gid}
            if cfg.get("archive_incoming", True):
                self._archive_message(
                    msg=msg,
                    sender=sender,
                    owner_id=owner_id,
                    reg=reg,
                    group_info=group_info,
                    text=eff_text or (receipt_reply or ""),
                    kind=msg_kind,
                    media_url=saved_media_url,
                    media_mime=saved_media_mime,
                )
            if gmode == "archive_only":
                return {"action": "archived_only", "group_id": api_gid}
            # Only household residents can invoke Alfred in groups
            if sender is None or sender.voice_access != "full":
                return {"action": "ignored_non_resident_in_group", "group_id": api_gid}
            mentioned, stripped = strip_signal_mention(eff_text)
            if gmode == "mention":
                if not mentioned and not receipt_reply:
                    return {"action": "ignored_group_no_mention", "group_id": api_gid}
                question = stripped if mentioned else ("" if receipt_reply else eff_text)
            else:  # always
                question = stripped if (mentioned and stripped) else eff_text

            # Privacy mode in group: NEVER expose personal vaults!
            # FAMILY if every group member is a known resident (Przemek/Marta), otherwise GUESTS.
            res_tails = {
                _digits_tail9(p.phone_number or "")
                for p in reg.all()
                if p.voice_access == "full" and p.phone_number
            }
            members = list((group_info or {}).get("members") or [])
            non_residents = [m for m in members if _digits_tail9(m) and _digits_tail9(m) not in res_tails]
            channel = "public"
            if non_residents:
                privacy = PrivacyState(
                    mode=HouseMode.GUESTS,
                    present_ids=frozenset({sender.person_id, "guest"}),
                    children_present=False,
                    remote_audience=False,
                    private_mode=False,
                )
            else:
                privacy = PrivacyState(
                    mode=HouseMode.FAMILY,
                    present_ids=frozenset({"przemek", "marta"}),
                    children_present=False,
                    remote_audience=False,
                    private_mode=False,
                )
            should_reply = True

        elif is_nts:
            # Note-to-Self on a linked resident device -> 1:1 PRIVATE channel with requester's vault!
            if not cfg.get("note_to_self_enabled", True):
                return {"action": "ignored_nts_disabled"}
            if sender is None or sender.voice_access != "full":
                return {"action": "ignored_non_resident"}
            if cfg.get("archive_incoming", True):
                self._archive_message(
                    msg=msg,
                    sender=sender,
                    owner_id=owner_id,
                    reg=reg,
                    group_info=None,
                    text=eff_text or (receipt_reply or ""),
                    kind=msg_kind,
                    media_url=saved_media_url,
                    media_mime=saved_media_mime,
                )
            mentioned, stripped = strip_signal_mention(eff_text)
            question = stripped if (mentioned and stripped) else eff_text
            channel = "private"
            mode = HouseMode.SOLO_PRZEMEK if sender.person_id == "przemek" else HouseMode.SOLO_MARTA
            privacy = PrivacyState(mode=mode, present_ids=frozenset({sender.person_id}))
            should_reply = True
            use_prefix = True

        else:
            # Standard 1:1 DM (either dedicated Alfred number OR linked device DM with another person like Marta)
            if is_linked_resident_phone:
                # Linked to Przemek's own phone -> NEVER interrupt normal 1:1 chats unless explicitly invoked with "Alfred, ..."!
                if cfg.get("archive_incoming", True):
                    self._archive_message(
                        msg=msg,
                        sender=sender,
                        owner_id=owner_id,
                        reg=reg,
                        group_info=None,
                        text=eff_text or (receipt_reply or ""),
                        kind=msg_kind,
                        media_url=saved_media_url,
                        media_mime=saved_media_mime,
                    )
                if not cfg.get("dm_mention_enabled", True):
                    return {"action": "archived_dm_only"}
                if sender is None or sender.voice_access != "full":
                    return {"action": "ignored_non_resident_dm"}
                # Only allow mention-trigger in 1:1 DMs between residents (Przemek <-> Marta), NOT with strangers!
                peer_num = str(msg.get("destination") or "") if is_sync else str(msg.get("source") or "")
                peer_p = reg.resolve_contact(platform="signal", sender_id=peer_num, phone=peer_num)
                if peer_p is None or peer_p.voice_access != "full":
                    return {"action": "ignored_external_dm"}
                mentioned, stripped = strip_signal_mention(eff_text)
                if not mentioned or not stripped:
                    return {"action": "ignored_dm_no_mention"}
                question = stripped
                # Shared DM between Przemek & Marta -> treat as FAMILY public (no cross-vault leak!)
                channel = "public"
                privacy = PrivacyState(mode=HouseMode.FAMILY, present_ids=frozenset({"przemek", "marta"}))
                should_reply = True
                use_prefix = True
            else:
                # Dedicated Alfred SIM/number -> every DM from Przemek or Marta is their personal 1:1 private chat!
                if is_sync:
                    return {"action": "ignored_own_outbound_dm"}
                if sender is None or sender.voice_access != "full":
                    return {"action": "ignored_non_resident_dm"}
                if cfg.get("archive_incoming", True):
                    self._archive_message(
                        msg=msg,
                        sender=sender,
                        owner_id=sender.person_id,
                        reg=reg,
                        group_info=None,
                        text=eff_text or (receipt_reply or ""),
                        kind=msg_kind,
                        media_url=saved_media_url,
                        media_mime=saved_media_mime,
                    )
                mentioned, stripped = strip_signal_mention(eff_text)
                question = stripped if (mentioned and stripped) else eff_text
                channel = "private"
                mode = HouseMode.SOLO_PRZEMEK if sender.person_id == "przemek" else HouseMode.SOLO_MARTA
                privacy = PrivacyState(mode=mode, present_ids=frozenset({sender.person_id}))
                should_reply = True
                use_prefix = False

        if not should_reply or sender is None or privacy is None:
            return {"action": "ignored"}

        # 5. Fast-path local receipt photo result (0 cloud egress)
        edit_group = bool(is_group and cfg.get("edit_in_place_enabled", True))
        caption_only_receipt = bool(
            receipt_reply
            and (
                not question
                or (
                    "?" not in question
                    and len(question) <= 80
                    and bool(_RECEIPT_RE.search(question))
                )
            )
        )
        if caption_only_receipt and receipt_reply:
            send_res = self._send_reply(
                target=reply_target,
                text=receipt_reply,
                is_group=is_group,
                use_prefix=use_prefix,
                prefix=prefix,
                edit_in_place=edit_group,
                entry_key=f"receipt:{msg.get('timestamp') or ''}",
                sig_conn=eff_conn,
            )
            return {
                "action": "replied_receipt",
                "recipient": reply_target,
                "expense": receipt_saved_expense,
                "send": send_res,
            }

        # 6. Run full production FastMemoryRetriever + TurnHandler pipeline!
        cloud_ok = bool(self.turn_handler.gemini is not None and getattr(self.turn_handler.gemini, "api_key", ""))
        bundle = self.retriever.retrieve(
            question=question,
            zone="signal",
            requester_id=sender.person_id,
            channel=channel,
            privacy=privacy,
            cloud_available=cloud_ok,
            person_registry=reg,
            calendar=self.calendar,
        )
        _pl_days = ("poniedziałek", "wtorek", "środa", "czwartek", "piątek", "sobota", "niedziela")
        _now_dt = dt.datetime.now().astimezone()
        now_label = f"{_pl_days[_now_dt.weekday()]} {_now_dt.strftime('%d.%m.%Y %H:%M')}"
        presence_label = f"{sender.display_name} ({privacy.mode.value} / Signal {'grupa' if is_group else '1:1'})"
        res = self.turn_handler.handle_turn(
            question=question,
            requester_id=sender.person_id,
            speaker_name=sender.display_name,
            zone="signal",
            channel=channel,
            privacy=privacy,
            voice_access=sender.voice_access,
            now_label=now_label,
            presence_label=presence_label,
            l3_candidates=bundle.raw_l3,
            l2_summary=bundle.l2_summary,
            historical_l2=bundle.historical_l2,
            chat_messages=bundle.chat_messages,
            message_digests=bundle.message_digests,
            agenda_items=bundle.agenda_items,
            kg_relations=bundle.kg_relations,
            daily_agenda_query=bundle.daily_agenda_query,
            household_roster=bundle.household_roster,
            domain_context=bundle.domain_context,
            recent_l1=bundle.recent_l1,
            pre_decision=bundle.pre_decision,
            query_embedding=bundle.query_embedding,
        )

        # Combine voice answer + Signal overflow details cleanly into one chat reply
        reply_parts: list[str] = []
        if receipt_reply:
            reply_parts.append(receipt_reply)
        if res.text:
            reply_parts.append(res.text.strip())
        if res.signal_details:
            reply_parts.append(res.signal_details.strip())
        if not reply_parts and res.chime_confirm and res.tool_results:
            done_tools = ", ".join(str(t.get("tool") or "akcja") for t in res.tool_results)
            reply_parts.append(f"✅ Wykonano ({done_tools}).")

        # If personal vault was withheld inside a group chat, send private answer via 1:1 DM (or Note-to-Self)
        private_redirect_sent = False
        if is_group and bundle.vault_withheld:
            priv_target = sender.signal_id or sender.phone_number or ""
            if priv_target:
                try:
                    priv_mode = HouseMode.SOLO_PRZEMEK if sender.person_id == "przemek" else HouseMode.SOLO_MARTA
                    priv_state = PrivacyState(mode=priv_mode, present_ids=frozenset({sender.person_id}))
                    priv_bundle = self.retriever.retrieve(
                        question=question,
                        zone="signal",
                        requester_id=sender.person_id,
                        channel="private",
                        privacy=priv_state,
                        cloud_available=cloud_ok,
                        person_registry=reg,
                        calendar=self.calendar,
                    )
                    priv_res = self.turn_handler.handle_turn(
                        question=question,
                        requester_id=sender.person_id,
                        speaker_name=sender.display_name,
                        zone="signal",
                        channel="private",
                        privacy=priv_state,
                        voice_access=sender.voice_access,
                        now_label=now_label,
                        presence_label=f"{sender.display_name} (Signal 1:1 sejf)",
                        l3_candidates=priv_bundle.raw_l3,
                        l2_summary=priv_bundle.l2_summary,
                        historical_l2=priv_bundle.historical_l2,
                        chat_messages=priv_bundle.chat_messages,
                        message_digests=priv_bundle.message_digests,
                        agenda_items=priv_bundle.agenda_items,
                        kg_relations=priv_bundle.kg_relations,
                        daily_agenda_query=priv_bundle.daily_agenda_query,
                        household_roster=priv_bundle.household_roster,
                        domain_context=priv_bundle.domain_context,
                        recent_l1=priv_bundle.recent_l1,
                        pre_decision=priv_bundle.pre_decision,
                        query_embedding=priv_bundle.query_embedding,
                    )
                    priv_text = "\n\n".join(p for p in (priv_res.text.strip(), (priv_res.signal_details or "").strip()) if p)
                    if priv_text:
                        own_sender_conn = self._connector_for_person(reg, sender.person_id)
                        priv_conn = own_sender_conn[0] if own_sender_conn is not None else eff_conn
                        priv_dest = own_sender_conn[1] if own_sender_conn is not None else priv_target
                        self._send_reply(
                            target=priv_dest,
                            text=f"🔐 (Prywatna odpowiedź z sejfu na pytanie z grupy):\n{priv_text}",
                            is_group=False,
                            use_prefix=(own_sender_conn is not None or is_linked_resident_phone),
                            prefix=prefix,
                            sig_conn=priv_conn,
                        )
                        private_redirect_sent = True
                        reply_parts = ["🔐 Odpowiedź zawiera dane z Twojego sejfu osobistego — wysłałem ją prywatnie 1:1."]
                except Exception as exc:
                    log.warning("Private vault redirect from Signal group failed: %s", exc)

        final_reply = "\n\n".join(reply_parts).strip()
        if not final_reply:
            return {"action": "no_reply_text", "route": res.route.value}

        # On the household group, modify Alfred's existing message in-place (zero spam!)
        used_tools = {str(t.get("tool") or "") for t in (res.tool_results or [])}
        use_board_key: str | None = None
        reply_to_send = final_reply
        if edit_group and "update_shopping_list" in used_tools and self.shopping_mgr is not None and cfg.get("sync_shopping_board_enabled", True):
            use_board_key = "household:shopping"
            reply_to_send = self.shopping_mgr.format_signal_board(scope="HOUSEHOLD")
        elif edit_group and "log_expense" in used_tools and self.expense_mgr is not None:
            use_board_key = f"household:expenses:{dt.date.today().strftime('%Y-%m')}"
            reply_to_send = self.expense_mgr.format_signal_board(scope="HOUSEHOLD")

        send_res = self._send_reply(
            target=reply_target,
            text=reply_to_send,
            is_group=is_group,
            use_prefix=(use_prefix and not use_board_key),
            prefix=prefix,
            edit_in_place=edit_group,
            board_key=use_board_key,
            entry_key=f"q:{sender.person_id}:{question[:32].lower()}",
            sig_conn=eff_conn,
        )
        return {
            "action": "replied",
            "is_group": is_group,
            "is_note_to_self": is_nts,
            "requester": sender.person_id,
            "channel": channel,
            "route": res.route.value,
            "backend": res.backend,
            "recipient": reply_target,
            "private_redirect_sent": private_redirect_sent,
            "reply_preview": final_reply[:160],
            "send": send_res,
        }

    def _run_account_listener(self, account_number: str, acc_stop: threading.Event, global_stop: threading.Event) -> None:
        """Listen in real-time on a single paired Signal account (WebSocket json-rpc or REST fallback)."""
        conn = self._get_account_connector(account_number)
        while not (acc_stop.is_set() or global_stop.is_set()):
            try:
                num = conn.ensure_sender_number(force=not bool(conn.sender_number))
                if not num or conn.dry_run:
                    with self._lock:
                        self._account_stats[account_number] = {
                            **self._account_stats.get(account_number, {}),
                            "account": account_number,
                            "connected": False,
                            "last_error": "Konto niedostępne",
                        }
                    self._publish_status()
                    acc_stop.wait(5.0)
                    continue

                about = conn.get_about()
                mode = str(about.get("mode") or "")
                reg = self._get_registry()
                own_owner = self._account_owner(reg, num)
                topo = "linked_device" if own_owner else "dedicated_number"
                with self._lock:
                    cur = dict(self._account_stats.get(num) or {})
                    cur.update(
                        {
                            "account": num,
                            "connected": True,
                            "topology": topo,
                            "owner_person_id": own_owner.person_id if own_owner else None,
                            "last_error": None,
                        }
                    )
                    self._account_stats[num] = cur
                    if conn is self.signal or not self._stats.get("account"):
                        self._stats["account"] = num
                        self._stats["topology"] = topo
                        self._stats["owner_person_id"] = own_owner.person_id if own_owner else None
                        self._stats["last_error"] = None
                self._publish_status()

                combined_stop = threading.Event()
                if mode == "json-rpc":
                    log.info(
                        "SignalChatWorker connected via WebSocket (account=%s, owner=%s, topology=%s)",
                        num,
                        own_owner.person_id if own_owner else "bot",
                        topo,
                    )
                    last_hb = time.monotonic()
                    for msg in conn.iter_messages_ws(stop_event=acc_stop, read_timeout=2.0):
                        if acc_stop.is_set() or global_stop.is_set():
                            break
                        try:
                            out = self.handle_message(msg, signal_connector=conn)
                            if out.get("action") in ("replied", "replied_receipt"):
                                log.info(
                                    "SignalChatWorker replied (account=%s, %s, route=%s, group=%s, requester=%s)",
                                    num,
                                    out.get("action"),
                                    out.get("route"),
                                    out.get("is_group"),
                                    out.get("requester"),
                                )
                        except Exception as exc:
                            log.error("SignalChatWorker message handling error (%s): %s", num, exc)
                            with self._lock:
                                self._stats["last_error"] = str(exc)[:160]
                                if num in self._account_stats:
                                    self._account_stats[num]["last_error"] = str(exc)[:160]
                        if (time.monotonic() - last_hb) >= 30.0:
                            self._publish_status()
                            last_hb = time.monotonic()
                else:
                    msgs = conn.receive_messages()
                    for msg in msgs:
                        if acc_stop.is_set() or global_stop.is_set():
                            break
                        try:
                            self.handle_message(msg, signal_connector=conn)
                        except Exception as exc:
                            log.error("SignalChatWorker message error (%s): %s", num, exc)
                    acc_stop.wait(2.0)
            except Exception as exc:
                with self._lock:
                    cur = dict(self._account_stats.get(account_number) or {"account": account_number})
                    cur["connected"] = False
                    cur["last_error"] = str(exc)[:180]
                    self._account_stats[account_number] = cur
                    if account_number == self._stats.get("account"):
                        self._stats["last_error"] = str(exc)[:180]
                self._publish_status()
                log.warning("SignalChatWorker (%s) reconnecting after error: %s", account_number, exc)
                acc_stop.wait(4.0)

    def run_forever(self, stop_event: threading.Event) -> None:
        """Multi-account supervisor: dynamically discovers ALL paired Signal accounts and listens on each simultaneously."""
        workers: dict[str, tuple[threading.Event, threading.Thread]] = {}
        try:
            while not stop_event.is_set():
                try:
                    raw_accts = self.signal.list_accounts() if (self.signal.base_url and not getattr(self.signal, "_explicit_dry_run", False)) else []
                    acct_nums = [str(a.get("number") or "").strip() for a in raw_accts if str(a.get("number") or "").strip()]
                    if not acct_nums and self.signal.sender_number and not self.signal.dry_run:
                        acct_nums = [self.signal.sender_number]
                except Exception as exc:
                    log.debug("SignalChatWorker account discovery failed: %s", exc)
                    acct_nums = list(workers.keys())

                desired = set(acct_nums)

                # Stop listeners for removed/unlinked accounts
                for old_num in list(workers.keys()):
                    if old_num not in desired:
                        ev, _thr = workers.pop(old_num)
                        ev.set()
                        with self._lock:
                            self._account_stats.pop(old_num, None)
                            if old_num != self.signal.sender_number:
                                self._connectors.pop(old_num, None)
                        log.info("SignalChatWorker stopped listener for removed account: %s", old_num)

                # Keep primary connector aligned with first active account
                if acct_nums:
                    if not self.signal.sender_number or self.signal.sender_number not in desired:
                        self.signal.sender_number = acct_nums[0]
                        self.signal.dry_run = False
                        with self._lock:
                            self._connectors[acct_nums[0]] = self.signal
                else:
                    with self._lock:
                        self._stats["connected"] = False
                        self._stats["account"] = ""
                        self._stats["topology"] = "unpaired"
                        self._stats["last_error"] = "Brak sparowanego konta Signal"
                    self._publish_status()
                    stop_event.wait(8.0)
                    continue

                # Spawn listener thread for every newly paired resident account (0 restart needed!)
                for num in acct_nums:
                    existing = workers.get(num)
                    if existing is None or not existing[1].is_alive():
                        acc_stop = threading.Event()
                        t = threading.Thread(
                            target=self._run_account_listener,
                            args=(num, acc_stop, stop_event),
                            name=f"alfred-sig-{_digits_tail9(num) or num}",
                            daemon=True,
                        )
                        workers[num] = (acc_stop, t)
                        t.start()
                        log.info("SignalChatWorker started listener thread for account: %s", num)

                self._publish_status()
                stop_event.wait(8.0)
        finally:
            for ev, _thr in workers.values():
                ev.set()

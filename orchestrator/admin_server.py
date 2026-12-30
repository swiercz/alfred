"""Alfred Web Administration Console & Full-Flow Chat Server (100% Docker, VPN-only).

Serves:
- Modern offline Polish Admin Dashboard & Full-Flow Chat SPA (`orchestrator/admin_static/`)
- L1/L2/L3/KG/Messages statistics, manual Dreaming triggers, per-chat scope manager, and safe date-range purge
- Strict vault exclusion in normal mode (`ALFRED_ADMIN_DEBUG=0`); unlocked vault inspection & rich debug context in debug mode (`ALFRED_ADMIN_DEBUG=1` / `--debug`)
- Chat bridge management (WhatsApp QR/Phone, Messenger E2EE, Signal QR/status)
- Masked `.env` tokens/config editor, Home Assistant connectivity test, Docker container status & logs
- Full-Flow Web Chat executing the exact production `TurnHandler` pipeline (F16, Router L1, Bocian/HA
  with Hard Block U19, Gemini Tier-2 Router + PII scrubbing + SSE streaming, Mediator, Research)
  with mode/channel-based vault rules (`SOLO_*` / Signal 1:1 -> local Bocian only).

Usage:
  PYTHONDONTWRITEBYTECODE=1 python3 -m orchestrator.admin_server --host 0.0.0.0 --port 8090
"""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import gzip
import html
import http.client
import io
import json
import logging
import mimetypes
import os
import queue
import re
import secrets
import shutil
import signal
import socket
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Mapping, Sequence

from audio.chimes import DEFAULT_FILLER_PHRASES, make_chime_ack, make_chime_confirm, make_chime_error
from audio.gateway import L1UtteranceCoalescer
from audio.speaker_id import (
    DEFAULT_CLUSTER_THRESHOLD,
    DEFAULT_SPEAKER_MIN_MARGIN,
    DEFAULT_SPEAKER_THRESHOLD,
    MIN_IDENTIFY_PCM_BYTES,
    SpeakerIdentifier,
    UnknownSpeakerClusterStore,
    create_default_speaker_identifier,
    discover_speaker_model_path,
    format_cluster_display_name,
    is_unknown_cluster_id,
    load_biometrics_config,
    save_biometrics_config,
)
from audio.stt import (
    DualPassPolicy,
    FasterWhisperBackend,
    PolishHouseDictionary,
    SherpaOnnxBackend,
    TranscriptionResult,
    is_hallucination,
    parse_wake_utterance,
)
from audio.vad import pcm16_rms
from audio.tts import (
    DEFAULT_TTS_SPEED,
    StreamingTTSSynthesizer,
    TTS_ENGINE_META,
    VALID_TTS_ENGINES,
    create_tts_backend,
    default_tts_config,
    discover_tts_engines,
    normalize_tts_engine,
    normalize_tts_speed,
    resolve_tts_models_dir,
)

from .admin_auth import AdminAuthManager
from .apartment import build_default_safety_policy
from .asset_store import LOCAL_URI_PREFIX, LocalAssetStore, get_default_asset_store
from .connectors import CalendarConnector, SignalConnector, describe_event_timing, normalize_signal_accounts_list
from .dreaming import (
    DreamingJob,
    dreaming_engine_meta,
    normalize_dreaming_engine,
    resolve_dreaming_date_window,
)
from .egress import EgressGuard
from .embeddings import create_default_embedder
from .fast_retrieval import FastMemoryRetriever
from .ha_client import DEFAULT_HA_TOOLS_SCHEMA, HomeAssistantClient
from .household import (
    HouseholdConfig,
    get_household_config,
    invalidate_household_cache,
    is_valid_scope_syntax,
    parse_solo_mode_owner,
)
from .hps_bridge import HpsPresenceBridge
from .job_tracker import BackgroundJobTracker
from .llm_client import LocalLLMClient
from .mcp_server import (
    MCP_CONFIG_REDIS_KEY,
    AlfredMemoryMCPServer,
    generate_mcp_token,
    normalize_mcp_config,
)
from .memory_cache import HotMemoryCache
from .message_bridges import (
    BridgeHealthMonitor,
    MatrixReadOnlyClient,
    MatrixReadOnlyIngestor,
    build_local_voice_note_stt,
    decode_audio_bytes_to_pcm16,
    epoch_to_utc,
    import_messenger_export,
    import_whatsapp_export,
    parse_matrix_sync_accounts,
    parse_resident_phones,
    preview_messenger_export,
    preview_whatsapp_export,
    resolve_chat_scope,
)
from .persons import PersonProfile, normalize_phone
from .pii import PolishPiiScrubber
from .privacy import (
    ALLOWED_PRIVACY_FLAGS,
    VISIBILITY_PRESETS,
    HouseMode,
    PrivacyState,
    allowed_scopes_for_turn,
    filter_l3_facts,
    get_visibility_presets,
)
from .proactive import NotificationBroker, ProactiveAlert, ProactiveMonitor, TravelTimeEstimator
from .priority_guard import get_priority_guard
from .sentiment import (
    SENTIMENT_CONFIG_REDIS_KEY,
    SENTIMENT_MODEL_CATALOG,
    SentimentEngine,
    build_descriptive_summary,
    generate_gemma_narrative_summary,
    load_sentiment_model_config,
    normalize_sentiment_model_config,
    resolve_sentiment_model_chain,
)
from .router import (
    RouteTarget,
    agenda_horizon_days,
    classify_query,
    get_default_classifier,
    get_default_past_l2_detector,
    has_explicit_chat_cue,
    is_daily_agenda_query,
    needs_chat_archive_lookup,
    needs_past_l2,
)
from .signal_worker import (
    SIGNAL_STATUS_REDIS_KEY,
    is_residents_only_signal_group,
    load_signal_chat_config,
    record_signal_outbound_echo,
    resolve_household_signal_group,
    save_signal_chat_config,
)
from .storage import PostgresStore, RedisL1Buffer, RedisL1Stream, RedisPrivacyStore, RedisTtsBus
from .streaming import GeminiClient, GeminiModelRouter
from .turn_handler import (
    TurnHandler,
    collect_agenda_items,
    filter_l3_for_daily_agenda,
    has_sensitive_context,
    has_sensitive_items,
)

log = logging.getLogger("alfred.admin")

STATIC_DIR = Path(__file__).resolve().parent / "admin_static"
_VERSIONED_STATIC_ASSETS = ("style.css", "household_auth.js", "kg_graph.js", "list_kit.js", "app.js", "extensions.js", "workspace.js", "ledger.js")
_STATIC_FILE_CACHE: dict[str, tuple[int, int, str, bytes]] = {}
_STATIC_GZIP_CACHE: dict[str, tuple[str, bytes]] = {}


def _static_asset_version() -> str:
    """Short cache-busting version token derived from admin_static asset mtimes."""
    max_ns = 0
    for fname in ("index.html", *_VERSIONED_STATIC_ASSETS):
        try:
            st = (STATIC_DIR / fname).stat()
            if st.st_mtime_ns > max_ns:
                max_ns = st.st_mtime_ns
        except OSError:
            pass
    return format(max_ns // 1_000_000, "x") if max_ns else "0"


def _render_versioned_index_html(raw_html: bytes, asset_version: str | None = None) -> bytes:
    """Inject asset version attribute + `?v=` query strings onto static JS/CSS references."""
    ver = asset_version or _static_asset_version()
    text = raw_html.decode("utf-8")
    text = re.sub(r'(<html\s+lang="[^"]+")>', rf'\1 data-asset-version="{ver}">', text, count=1)
    for fname in _VERSIONED_STATIC_ASSETS:
        text = text.replace(f'"/static/{fname}"', f'"/static/{fname}?v={ver}"')
    return text.encode("utf-8")

RESTARTABLE_SERVICES = frozenset(
    {
        "orchestrator",
        "audio-gateway",
        "l1-archiver",
        "signal-api",
        "mautrix-whatsapp",
        "mautrix-meta",
        "matrix-synapse",
        "weekly-scheduler",
    }
)

LOGGABLE_SERVICES = RESTARTABLE_SERVICES | frozenset({"bocian", "gemma", "qwen-flash", "webui", "postgres", "redis", "redis-l1"})

# Whitelisted config keys displayed/managed in the Admin UI
CONFIG_SCHEMA: list[dict[str, Any]] = [
    {"key": "ALFRED_HOUSEHOLD_MEMBERS", "group": "admin", "label": "Domownicy (id:adult|child, np. przemek:adult,marta:adult,romek:child)", "secret": False, "editable": True},
    {"key": "ALFRED_ADMIN_AUTH_ENABLED", "group": "admin", "label": "Logowanie domowników PIN-em (1/0)", "secret": False, "editable": True},
    {"key": "ALFRED_ADMIN_PINS", "group": "admin", "label": "PIN-y domowników (id:pin, przecinki — np. przemek:1234,marta:5678)", "secret": True, "editable": True},
    {"key": "ALFRED_ADMIN_SESSION_DAYS", "group": "admin", "label": "Czas zapamiętania sesji logowania (dni, domyślnie 7)", "secret": False, "editable": True},
    {"key": "GEMINI_API_KEY", "group": "gemini", "label": "Gemini API Key", "secret": True, "editable": True},
    {"key": "GEMINI_MODEL", "group": "gemini", "label": "Domyślny model Gemini", "secret": False, "editable": True},
    {"key": "GEMINI_FALLBACK_MODEL", "group": "gemini", "label": "Model zapasowy Gemini", "secret": False, "editable": True},
    {"key": "GEMINI_VOICE_MODELS", "group": "gemini", "label": "Łańcuch voice_fast (przecinki)", "secret": False, "editable": True},
    {"key": "GEMINI_RESEARCH_MODELS", "group": "gemini", "label": "Łańcuch research/mediator", "secret": False, "editable": True},
    {"key": "GEMINI_DEEP_MODELS", "group": "gemini", "label": "Łańcuch deep_async (Signal)", "secret": False, "editable": True},
    {"key": "GEMINI_THINKING_LEVEL", "group": "gemini", "label": "Poziom myślenia (MINIMAL/LOW)", "secret": False, "editable": True},
    {"key": "GEMINI_ENABLE_SEARCH", "group": "gemini", "label": "Google Search Grounding (0/1)", "secret": False, "editable": True},
    {"key": "HA_URL", "group": "home_assistant", "label": "Home Assistant URL", "secret": False, "editable": True},
    {"key": "HA_TOKEN", "group": "home_assistant", "label": "Home Assistant Long-Lived Token", "secret": True, "editable": True},
    {"key": "SIGNAL_API_URL", "group": "signal", "label": "Signal API URL (wewn.)", "secret": False, "editable": True},
    {"key": "SIGNAL_SENDER_NUMBER", "group": "signal", "label": "Numer telefonu Alfreda (Signal)", "secret": False, "editable": True},
    {"key": "ALFRED_AUDIO_SOURCES", "group": "audio", "label": "Opcjonalne źródła pull (kamery RTSP / legacy TCP: node=zone=url)", "secret": False, "editable": True},
    {"key": "ALFRED_GATEWAY_TOKEN", "group": "audio", "label": "Token Bearer dla Push AudioGateway (:8095, opcjonalny)", "secret": True, "editable": True},
    {"key": "ALFRED_STT_BACKEND", "group": "audio", "label": "Backend STT (hybrid/faster-whisper/sherpa-onnx/tinyasr)", "secret": False, "editable": True},
    {"key": "ALFRED_STT_FAST_MODEL", "group": "audio", "label": "Model 1. biegu szybkiego STT (parakeet-guarded / parakeet-tdt-0.6b-v3 / canary-1b-v2 / tinyasr-pl-cs-sk / small / large-v3-turbo)", "secret": False, "editable": True},
    {"key": "ALFRED_STT_ACCURATE_MODEL", "group": "audio", "label": "Model 2. biegu dokładnego STT (canary-1b-v2 / tinyasr-pl-cs-sk / large-v3-turbo / parakeet-tdt-0.6b-v3 / none)", "secret": False, "editable": True},
    {"key": "ALFRED_STT_REFINE_MODE", "group": "audio", "label": "Polityka 2. biegu STT (always / selective)", "secret": False, "editable": True},
    {"key": "ALFRED_STT_GUARD_MODE", "group": "audio", "label": "STT dla głosówek czatów i mikrofonu (guarded / canary / parakeet / tinyasr / whisper-small / whisper-turbo)", "secret": False, "editable": True},
    {"key": "ALFRED_STT_FAST_THREADS", "group": "audio", "label": "Wątki CPU dla 1. biegu STT (1–8)", "secret": False, "editable": True},
    {"key": "ALFRED_STT_ACCURATE_THREADS", "group": "audio", "label": "Wątki CPU dla 2. biegu STT (1–8)", "secret": False, "editable": True},
    {"key": "ALFRED_STT_ACCURATE_BEAM", "group": "audio", "label": "Beam size dla Whisper w 2. biegu STT (1–5)", "secret": False, "editable": True},
    {"key": "ALFRED_SPEAKER_THRESHOLD", "group": "audio", "label": "Biometria głosu: próg dopasowania cosinusowego (0.30–0.95)", "secret": False, "editable": True},
    {"key": "ALFRED_SPEAKER_MIN_MARGIN", "group": "audio", "label": "Biometria głosu: minimalna przewaga nad 2. osobą (0.00–0.30)", "secret": False, "editable": True},
    {"key": "ALFRED_CLUSTER_THRESHOLD", "group": "audio", "label": "Biometria ciągła: próg grupowania nieznanych mówców Osoba# (0.30–0.90)", "secret": False, "editable": True},
    {"key": "ALFRED_TTS_ENGINE", "group": "audio", "label": "Globalny silnik TTS (piper / wilga / supertonic-3 / pokka)", "secret": False, "editable": True},
    {"key": "ALFRED_TTS_VOICE", "group": "audio", "label": "Globalny głos wybranego silnika TTS", "secret": False, "editable": True},
    {"key": "ALFRED_TTS_SPEED", "group": "audio", "label": "Szybkość mówienia Alfreda (0.50–2.00×, bez zmiany barwy)", "secret": False, "editable": True},
    {"key": "ALFRED_SUPERTONIC_STEPS", "group": "audio", "label": "Supertonic-3: liczba kroków dyfuzji (2–20)", "secret": False, "editable": True},
    {"key": "ALFRED_PIPER_VOICE", "group": "audio", "label": "Głos zapasowy / domyślny Piper PL", "secret": False, "editable": True},
    {"key": "ALFRED_CALENDAR_ICS_URLS", "group": "calendar", "label": "Kalendarze iCal / ICS (przecinki; opcj. przemek:/marta:/work_busy:)", "secret": False, "editable": True},
    {"key": "ALFRED_PROACTIVE_ENABLED", "group": "proactive", "label": "Proaktywne powiadomienia (1/0)", "secret": False, "editable": True},
    {"key": "ALFRED_QUIET_HOURS", "group": "proactive", "label": "Cisza nocna — fallback na Signal (np. 22:00-07:00 lub off)", "secret": False, "editable": True},
    {"key": "ALFRED_HOME_LOCATION", "group": "proactive", "label": "Adres / współrzędne domu (np. 52.4064,16.9252 do OSRM)", "secret": False, "editable": True},
    {"key": "ALFRED_KNOWN_PLACES_TRAVEL", "group": "proactive", "label": "Znane miejsca i czas dojazdu (miejsce=min, przecinki)", "secret": False, "editable": True},
    {"key": "ALFRED_DEFAULT_TRAVEL_MINUTES", "group": "proactive", "label": "Domyślny szacunkowy czas dojazdu (min)", "secret": False, "editable": True},
    {"key": "ALFRED_DEPARTURE_BUFFER_MINUTES", "group": "proactive", "label": "Zapas czasu przed wyjściem / parking (min)", "secret": False, "editable": True},
    {"key": "ALFRED_TRAVEL_PROVIDER", "group": "proactive", "label": "Silnik dojazdu (static / auto / osrm)", "secret": False, "editable": True},
    {"key": "ALFRED_OSRM_URL", "group": "proactive", "label": "URL serwera OSRM (opcjonalnie)", "secret": False, "editable": True},
    {"key": "ALFRED_HA_HOUSE_MODE_ENTITY", "group": "proactive", "label": "Encja trybu domu HA (np. input_select.tryb_domu)", "secret": False, "editable": True},
    {"key": "ALFRED_RESIDENT_PHONES", "group": "bridges", "label": "Telefony domowników (Sejf vs HOUSEHOLD)", "secret": False, "editable": True},
    {"key": "ALFRED_HOUSEHOLD_CHAT_KEYWORDS", "group": "bridges", "label": "Słowa-klucze wspólnych grup (HOUSEHOLD)", "secret": False, "editable": True},
    {"key": "ALFRED_BACKFILL_DAYS", "group": "bridges", "label": "Domyślna długość backfillu czatów (dni, 0=pełna)", "secret": False, "editable": True},
    {"key": "MATRIX_RO_URL", "group": "bridges", "label": "Bramka Matrix Hard Read-Only", "secret": False, "editable": False},
    {"key": "MATRIX_SYNC_ACCOUNTS", "group": "bridges", "label": "Tokeny sync Matrix (przemek/marta)", "secret": True, "editable": False},
]


def mask_secret(value: str) -> str:
    """Return a non-reversible masked representation of a secret token."""
    v = (value or "").strip()
    if not v:
        return ""
    if len(v) <= 8:
        return "••••••••"
    return f"{v[:4]}••••••{v[-3:]}"


def parse_iso_datetime(raw: str) -> dt.datetime:
    """Parse ISO-8601 / HTML datetime-local string into timezone-aware UTC/local datetime."""
    s = (raw or "").strip()
    if not s:
        raise ValueError("Empty datetime")
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    parsed = dt.datetime.fromisoformat(s)
    if parsed.tzinfo is None:
        local_tz = dt.datetime.now().astimezone().tzinfo
        parsed = parsed.replace(tzinfo=local_tz)
    return parsed


# ---------------------------------------------------------------------------
# Minimal Docker Engine Unix Socket Client (zero external dependencies)
# ---------------------------------------------------------------------------


class _UnixHTTPConnection(http.client.HTTPConnection):
    def __init__(self, socket_path: str, timeout: float = 10.0) -> None:
        super().__init__("localhost", timeout=timeout)
        self._socket_path = socket_path

    def connect(self) -> None:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        sock.connect(self._socket_path)
        self.sock = sock


class DockerUnixClient:
    """Read-only status/log inspection + strictly whitelisted service restarts via Docker socket."""

    def __init__(self, socket_path: str = "/var/run/docker.sock") -> None:
        self.socket_path = socket_path

    def available(self) -> bool:
        return os.path.exists(self.socket_path)

    def _request(
        self,
        method: str,
        path: str,
        *,
        body: bytes | None = None,
        headers: dict[str, str] | None = None,
        timeout: float = 10.0,
    ) -> tuple[int, bytes]:
        conn = _UnixHTTPConnection(self.socket_path, timeout=timeout)
        try:
            conn.request(method, path, body=body, headers=headers or {})
            resp = conn.getresponse()
            return resp.status, resp.read()
        finally:
            conn.close()

    def list_alfred_containers(self) -> list[dict[str, Any]]:
        if not self.available():
            return []
        try:
            status, body = self._request("GET", "/containers/json?all=1")
            if status != 200:
                return []
            items = json.loads(body.decode("utf-8"))
        except Exception as exc:
            log.warning("Docker container list failed: %s", exc)
            return []

        out: list[dict[str, Any]] = []
        for c in items:
            names = [n.lstrip("/") for n in (c.get("Names") or [])]
            name = names[0] if names else str(c.get("Id", ""))[:12]
            labels = c.get("Labels") or {}
            project = labels.get("com.docker.compose.project", "")
            service = labels.get("com.docker.compose.service", name)
            if project != "alfred" and not name.startswith("alfred-"):
                continue
            status_str = str(c.get("Status") or "")
            health = "none"
            if "(healthy)" in status_str:
                health = "healthy"
            elif "(unhealthy)" in status_str:
                health = "unhealthy"
            elif "(health: starting)" in status_str:
                health = "starting"
            out.append(
                {
                    "name": name,
                    "service": service,
                    "image": c.get("Image", ""),
                    "state": c.get("State", ""),
                    "status": status_str,
                    "health": health,
                    "restartable": service in RESTARTABLE_SERVICES,
                    "loggable": service in LOGGABLE_SERVICES,
                }
            )
        out.sort(key=lambda x: x["service"])
        return out

    def restart_service(self, service: str) -> dict[str, Any]:
        if service not in RESTARTABLE_SERVICES:
            raise PermissionError(f"Service {service!r} is not restartable from Admin UI")
        if not self.available():
            raise RuntimeError("Docker socket unavailable")
        cname = f"alfred-{service}-1"
        status, body = self._request("POST", f"/containers/{urllib.parse.quote(cname)}/restart?t=10", timeout=25.0)
        if status not in (200, 204):
            raise RuntimeError(f"Docker restart {cname} failed (HTTP {status}): {body.decode('utf-8', 'replace')}")
        return {"service": service, "container": cname, "restarted": True}

    def stop_service(self, service: str, *, timeout: int = 10) -> dict[str, Any]:
        if service not in RESTARTABLE_SERVICES:
            raise PermissionError(f"Service {service!r} cannot be stopped from Admin UI")
        if not self.available():
            raise RuntimeError("Docker socket unavailable")
        cname = f"alfred-{service}-1"
        status, body = self._request(
            "POST", f"/containers/{urllib.parse.quote(cname)}/stop?t={int(timeout)}", timeout=float(timeout) + 15.0
        )
        if status not in (200, 204, 304):
            raise RuntimeError(f"Docker stop {cname} failed (HTTP {status}): {body.decode('utf-8', 'replace')}")
        return {"service": service, "container": cname, "stopped": True}

    def start_service(self, service: str) -> dict[str, Any]:
        if service not in RESTARTABLE_SERVICES:
            raise PermissionError(f"Service {service!r} cannot be started from Admin UI")
        if not self.available():
            raise RuntimeError("Docker socket unavailable")
        cname = f"alfred-{service}-1"
        status, body = self._request("POST", f"/containers/{urllib.parse.quote(cname)}/start", timeout=20.0)
        if status not in (200, 204, 304):
            raise RuntimeError(f"Docker start {cname} failed (HTTP {status}): {body.decode('utf-8', 'replace')}")
        return {"service": service, "container": cname, "started": True}

    def wait_service_healthy(self, service: str, *, timeout_s: float = 45.0) -> bool:
        if service not in RESTARTABLE_SERVICES:
            raise PermissionError(f"Service {service!r} is not whitelisted")
        if not self.available():
            return False
        cname = f"alfred-{service}-1"
        deadline = time.monotonic() + float(timeout_s)
        while time.monotonic() < deadline:
            try:
                st, raw = self._request("GET", f"/containers/{urllib.parse.quote(cname)}/json", timeout=5.0)
                if st == 200:
                    info = json.loads(raw.decode("utf-8"))
                    state = info.get("State") or {}
                    health = (state.get("Health") or {}).get("Status")
                    if health == "healthy":
                        return True
                    if health is None and state.get("Running"):
                        return True
            except Exception:
                pass
            time.sleep(1.0)
        return False

    def exec_in_service(self, service: str, cmd: list[str], *, timeout: float = 30.0) -> tuple[int, str]:
        if service not in RESTARTABLE_SERVICES:
            raise PermissionError(f"Exec in service {service!r} is not permitted from Admin UI")
        if not self.available():
            raise RuntimeError("Docker socket unavailable")
        cname = f"alfred-{service}-1"
        payload = json.dumps({"AttachStdout": True, "AttachStderr": True, "Tty": False, "Cmd": list(cmd)}).encode("utf-8")
        st, raw = self._request(
            "POST",
            f"/containers/{urllib.parse.quote(cname)}/exec",
            body=payload,
            headers={"Content-Type": "application/json"},
            timeout=15.0,
        )
        if st not in (200, 201):
            raise RuntimeError(f"Docker exec create w {cname} failed (HTTP {st}): {raw.decode('utf-8', 'replace')}")
        exec_id = json.loads(raw.decode("utf-8")).get("Id")
        if not exec_id:
            raise RuntimeError("Docker exec did not return an Id")
        st2, out_raw = self._request(
            "POST",
            f"/exec/{urllib.parse.quote(exec_id)}/start",
            body=json.dumps({"Detach": False, "Tty": False}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            timeout=float(timeout),
        )
        out_txt = self._demux_docker_logs(out_raw)
        if st2 != 200:
            raise RuntimeError(f"Docker exec start w {cname} failed (HTTP {st2}): {out_txt[:300]}")
        exit_code = 0
        try:
            st3, insp = self._request("GET", f"/exec/{urllib.parse.quote(exec_id)}/json", timeout=10.0)
            if st3 == 200:
                exit_code = int(json.loads(insp.decode("utf-8")).get("ExitCode") or 0)
        except Exception:
            pass
        return exit_code, out_txt

    def tail_logs(self, service: str, *, tail: int = 80) -> str:
        if service not in LOGGABLE_SERVICES:
            raise PermissionError(f"Logs for service {service!r} are not permitted")
        if not self.available():
            return "(Docker socket niedostępny)"
        cname = f"alfred-{service}-1"
        n = max(10, min(int(tail), 400))
        status, raw = self._request(
            "GET",
            f"/containers/{urllib.parse.quote(cname)}/logs?stdout=1&stderr=1&timestamps=1&tail={n}",
            timeout=10.0,
        )
        if status != 200:
            raise RuntimeError(f"Docker logs {cname} failed (HTTP {status})")
        # Strip Docker multiplexed 8-byte stream framing headers when present
        return self._demux_docker_logs(raw)

    def run_weekly_qwen_swap(
        self,
        *,
        timeout: float = 3600.0,
        env_overrides: Mapping[str, str] | None = None,
    ) -> dict[str, Any]:
        """Strictly whitelisted exec inside `alfred-weekly-scheduler-1` running `run_weekly_qwen_flash.sh`."""
        if not self.available():
            raise RuntimeError("Docker socket niedostępny — nie można uruchomić swapa Qwen3.8-Flash-Next")
        cname = "alfred-weekly-scheduler-1"
        exec_cfg: dict[str, Any] = {
            "AttachStdout": True,
            "AttachStderr": True,
            "Tty": False,
            "Cmd": [
                "sh",
                "-c",
                'sh "${HOST_REPO_ROOT:-/home/swiercz/git/alfred}/deploy/alfred-vm/tools/run_weekly_qwen_flash.sh"',
            ],
        }
        if env_overrides:
            exec_cfg["Env"] = [f"{k}={v}" for k, v in env_overrides.items()]
        exec_payload = json.dumps(exec_cfg).encode("utf-8")
        st, raw = self._request(
            "POST",
            f"/containers/{urllib.parse.quote(cname)}/exec",
            body=exec_payload,
            headers={"Content-Type": "application/json"},
            timeout=15.0,
        )
        if st not in (200, 201):
            raise RuntimeError(f"Docker exec create w {cname} nie powiódł się (HTTP {st}): {raw.decode('utf-8', 'replace')}")
        exec_id = json.loads(raw.decode("utf-8")).get("Id")
        if not exec_id:
            raise RuntimeError("Docker exec nie zwrócił identyfikatora zadania")

        start_body = json.dumps({"Detach": False, "Tty": False}).encode("utf-8")
        st2, out_raw = self._request(
            "POST",
            f"/exec/{urllib.parse.quote(exec_id)}/start",
            body=start_body,
            headers={"Content-Type": "application/json"},
            timeout=timeout,
        )
        output = self._demux_docker_logs(out_raw)
        if st2 != 200:
            raise RuntimeError(f"Docker exec start nie powiódł się (HTTP {st2}): {output[:300]}")

        exit_code = 0
        try:
            st3, insp_raw = self._request("GET", f"/exec/{urllib.parse.quote(exec_id)}/json", timeout=10.0)
            if st3 == 200:
                exit_code = int(json.loads(insp_raw.decode("utf-8")).get("ExitCode") or 0)
        except Exception:
            pass
        if exit_code != 0:
            raise RuntimeError(f"run_weekly_qwen_flash.sh zakończył się kodem {exit_code}: {output[-500:]}")
        worker_result: dict[str, Any] | None = None
        for line in reversed(output.splitlines()):
            s_ln = line.strip()
            if s_ln.startswith("DREAMING_RESULT_JSON:"):
                try:
                    parsed = json.loads(s_ln[len("DREAMING_RESULT_JSON:") :])
                    if isinstance(parsed, dict):
                        worker_result = parsed
                        break
                except ValueError:
                    pass
        res_out: dict[str, Any] = {"exit_code": exit_code, "engine": "qwen-flash", "output_tail": output[-2000:]}
        if worker_result is not None:
            res_out["worker_result"] = worker_result
        return res_out

    def configure_bridge_backfill(self, bridge: str, *, days_limit: int) -> dict[str, Any]:
        """Safely update backfill & history_sync limits inside mautrix-whatsapp / mautrix-meta /data/config.yaml."""
        b = (bridge or "").strip().lower()
        if b == "whatsapp":
            svc = "mautrix-whatsapp"
        elif b == "messenger":
            svc = "mautrix-meta"
        else:
            raise ValueError(f"Nieobsługiwany mostek do konfiguracji backfillu: {bridge!r}")

        days = int(days_limit)
        if days < 0 or days > 3650:
            raise ValueError("days_limit musi być z zakresu 0..3650 (0 = pełna historia)")
        wa_days = 1095 if days == 0 else max(1, min(days, 1095))
        if days == 0 or days >= 365:
            max_initial = 10000 if days == 0 else 6000
        elif days >= 180:
            max_initial = 4000
        elif days >= 90:
            max_initial = 2500
        elif days >= 30:
            max_initial = 1000
        else:
            max_initial = 300
        max_catchup = max(1000, max_initial)

        if not self.available():
            return {
                "bridge": b,
                "service": svc,
                "days_limit": wa_days,
                "requested_days": days,
                "max_initial_messages": max_initial,
                "changed": False,
                "restarted": False,
                "skipped": "docker_socket_unavailable",
            }

        cname = f"alfred-{svc}-1"
        e2ee_clause = 'in_net && /^    e2ee_backfill:/ { print "    e2ee_backfill: true"; next; } ' if b == "messenger" else ""
        awk_prog = (
            f"BEGIN {{ in_bf=0; in_hs=0; in_net=0; }} "
            f"/^[a-zA-Z0-9_]+:/ {{ in_bf=($0 ~ /^backfill:/); in_net=($0 ~ /^network:/); in_hs=0; }} "
            f"/^    history_sync:/ {{ in_hs=1; }} "
            f"/^    [a-zA-Z0-9_]+:/ && !/^    history_sync:/ {{ in_hs=0; }} "
            f"{e2ee_clause}"
            f"in_hs && /^        request_full_sync:/ {{ print \"        request_full_sync: true\"; next; }} "
            f"in_hs && /^            days_limit:/ {{ print \"            days_limit: {wa_days}\"; next; }} "
            f"in_hs && /^        backwards_on_demand:/ {{ print \"        backwards_on_demand: true\"; next; }} "
            f"in_bf && /^    enabled:/ {{ print \"    enabled: true\"; next; }} "
            f"in_bf && /^    max_initial_messages:/ {{ print \"    max_initial_messages: {max_initial}\"; next; }} "
            f"in_bf && /^    max_catchup_messages:/ {{ print \"    max_catchup_messages: {max_catchup}\"; next; }} "
            f"{{ print; }}"
        )
        shell_cmd = (
            f"awk '{awk_prog}' /data/config.yaml > /tmp/config.yaml.new && "
            f"if cmp -s /data/config.yaml /tmp/config.yaml.new; then "
            f"rm -f /tmp/config.yaml.new; echo UNCHANGED; "
            f"else mv /tmp/config.yaml.new /data/config.yaml; echo CHANGED; fi"
        )
        exec_payload = json.dumps(
            {"AttachStdout": True, "AttachStderr": True, "Tty": False, "Cmd": ["sh", "-c", shell_cmd]}
        ).encode("utf-8")
        st, raw = self._request(
            "POST",
            f"/containers/{urllib.parse.quote(cname)}/exec",
            body=exec_payload,
            headers={"Content-Type": "application/json"},
            timeout=15.0,
        )
        if st not in (200, 201):
            raise RuntimeError(f"Konfiguracja backfillu w {cname} nie powiodła się (HTTP {st})")
        exec_id = json.loads(raw.decode("utf-8")).get("Id")
        st2, out_raw = self._request(
            "POST",
            f"/exec/{urllib.parse.quote(exec_id)}/start",
            body=json.dumps({"Detach": False, "Tty": False}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            timeout=20.0,
        )
        out_txt = self._demux_docker_logs(out_raw).strip()
        if st2 != 200:
            raise RuntimeError(f"Błąd uruchomienia aktualizacji backfillu w {cname}: {out_txt[:200]}")
        changed = "CHANGED" in out_txt and "UNCHANGED" not in out_txt
        restarted = False
        if changed:
            self.restart_service(svc)
            restarted = True
        return {
            "bridge": b,
            "service": svc,
            "days_limit": wa_days,
            "requested_days": days,
            "max_initial_messages": max_initial,
            "max_catchup_messages": max_catchup,
            "e2ee_backfill": True if b == "messenger" else None,
            "changed": changed,
            "restarted": restarted,
        }

    def read_messenger_e2ee_backfill(self) -> bool | None:
        """Read current `e2ee_backfill` boolean from live `mautrix-meta` `/data/config.yaml` (cached 300s)."""
        now = time.monotonic()
        cached = getattr(self, "_meta_e2ee_cache", None)
        if cached is not None and (now - float(cached[0])) < 300.0:
            return cached[1]
        if not self.available():
            return None
        try:
            exec_payload = json.dumps(
                {
                    "AttachStdout": True,
                    "AttachStderr": True,
                    "Tty": False,
                    "Cmd": ["sh", "-c", "grep -E '^[[:space:]]*e2ee_backfill:' /data/config.yaml | head -n 1"],
                }
            ).encode("utf-8")
            st, raw = self._request(
                "POST",
                "/containers/alfred-mautrix-meta-1/exec",
                body=exec_payload,
                headers={"Content-Type": "application/json"},
                timeout=6.0,
            )
            if st not in (200, 201):
                return None
            exec_id = json.loads(raw.decode("utf-8")).get("Id")
            st2, out_raw = self._request(
                "POST",
                f"/exec/{urllib.parse.quote(exec_id)}/start",
                body=json.dumps({"Detach": False, "Tty": False}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                timeout=6.0,
            )
            if st2 != 200:
                return None
            line = self._demux_docker_logs(out_raw).strip().lower()
            val = "true" in line if "e2ee_backfill" in line else None
            self._meta_e2ee_cache = (now, val)
            return val
        except Exception:
            return None

    @staticmethod
    def _demux_docker_logs(raw: bytes) -> str:
        if len(raw) >= 8 and raw[0] in (1, 2) and raw[1:4] == b"\x00\x00\x00":
            chunks: list[bytes] = []
            pos = 0
            n = len(raw)
            while pos + 8 <= n:
                if raw[pos] not in (1, 2) or raw[pos + 1 : pos + 4] != b"\x00\x00\x00":
                    chunks.append(raw[pos:])
                    break
                size = int.from_bytes(raw[pos + 4 : pos + 8], "big")
                pos += 8
                chunks.append(raw[pos : pos + size])
                pos += size
            return b"".join(chunks).decode("utf-8", "replace")
        return raw.decode("utf-8", "replace")


# ---------------------------------------------------------------------------
# Safe Masked .env Config Manager
# ---------------------------------------------------------------------------


class EnvConfigManager:
    """Reads and safely updates whitelisted keys in deploy/alfred-vm/.env without exposing secrets."""

    def __init__(self, env_path: Path) -> None:
        self.env_path = env_path
        self._lock = threading.Lock()
        self._by_key = {item["key"]: item for item in CONFIG_SCHEMA}

    def _read_raw_map(self) -> dict[str, str]:
        data: dict[str, str] = {}
        if not self.env_path.is_file():
            return data
        for line in self.env_path.read_text(encoding="utf-8").splitlines():
            s = line.strip()
            if not s or s.startswith("#") or "=" not in s:
                continue
            k, v = s.split("=", 1)
            data[k.strip()] = v.strip()
        return data

    def get_public_view(self) -> list[dict[str, Any]]:
        raw = self._read_raw_map()
        items: list[dict[str, Any]] = []
        for meta in CONFIG_SCHEMA:
            key = meta["key"]
            val = raw.get(key, os.environ.get(key, ""))
            is_secret = bool(meta["secret"])
            items.append(
                {
                    "key": key,
                    "group": meta["group"],
                    "label": meta["label"],
                    "secret": is_secret,
                    "editable": bool(meta["editable"]),
                    "is_set": bool(val),
                    "value": mask_secret(val) if is_secret else val,
                }
            )
        return items

    def update(self, updates: dict[str, Any]) -> list[str]:
        """Update whitelisted editable keys in-place (preserving inode, comments, and chmod 0600)."""
        clean: dict[str, str] = {}
        for key, val in updates.items():
            meta = self._by_key.get(key)
            if not meta or not meta["editable"]:
                continue
            if val is None:
                continue
            sval = str(val).strip()
            if "\n" in sval or "\r" in sval or "\x00" in sval:
                raise ValueError(f"Invalid control character in {key}")
            # Never overwrite an existing secret with a masked placeholder or blank unless explicitly cleared
            if meta["secret"] and (not sval or "••" in sval):
                continue
            clean[key] = sval

        if not clean:
            return []

        with self._lock:
            existing_lines = (
                self.env_path.read_text(encoding="utf-8").splitlines() if self.env_path.is_file() else []
            )
            seen: set[str] = set()
            out_lines: list[str] = []
            for line in existing_lines:
                m = re.match(r"^([A-Z0-9_]+)=(.*)$", line)
                if m and m.group(1) in clean:
                    k = m.group(1)
                    out_lines.append(f"{k}={clean[k]}")
                    seen.add(k)
                else:
                    out_lines.append(line)
            for k, v in clean.items():
                if k not in seen:
                    out_lines.append(f"{k}={v}")

            # In-place write keeps bind-mounted single-file inode intact inside Docker
            self.env_path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.env_path, "w", encoding="utf-8") as fh:
                fh.write("\n".join(out_lines) + "\n")
            try:
                os.chmod(self.env_path, 0o600)
            except OSError:
                pass
            # Also reflect updated env vars into current admin-ui process for immediate chat testing
            for k, v in clean.items():
                os.environ[k] = v
        return sorted(clean.keys())

    def set_internal_key(self, key: str, value: str) -> None:
        """Update an internal runtime key (e.g. MATRIX_SYNC_ACCOUNTS after Synapse DB reset) in-place (chmod 0600)."""
        allowed = {"MATRIX_SYNC_ACCOUNTS"}
        if key not in allowed:
            raise PermissionError(f"Internal env update not allowed for {key!r}")
        sval = str(value).strip()
        if "\n" in sval or "\r" in sval or "\x00" in sval:
            raise ValueError(f"Invalid control character in {key}")
        with self._lock:
            existing_lines = (
                self.env_path.read_text(encoding="utf-8").splitlines() if self.env_path.is_file() else []
            )
            out_lines: list[str] = []
            seen = False
            for line in existing_lines:
                m = re.match(r"^([A-Z0-9_]+)=(.*)$", line)
                if m and m.group(1) == key:
                    out_lines.append(f"{key}={sval}")
                    seen = True
                else:
                    out_lines.append(line)
            if not seen:
                out_lines.append(f"{key}={sval}")
            self.env_path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.env_path, "w", encoding="utf-8") as fh:
                fh.write("\n".join(out_lines) + "\n")
            try:
                os.chmod(self.env_path, 0o600)
            except OSError:
                pass
            os.environ[key] = sval


# ---------------------------------------------------------------------------
# Bridge Pairing Controller (WhatsApp QR/Phone, Messenger E2EE, Signal)
# ---------------------------------------------------------------------------


class BridgePairingController:
    """Drives local Matrix Mautrix bot pairing & Signal QR linking exclusively from Admin UI."""

    def __init__(
        self,
        *,
        synapse_url: str,
        signal_api_url: str,
        matrix_domain: str = "alfred.local",
        accounts_provider: Any = None,
    ) -> None:
        self.synapse_url = synapse_url.rstrip("/")
        self.signal_api_url = signal_api_url.rstrip("/")
        self.matrix_domain = matrix_domain
        self._accounts_provider = accounts_provider
        self._txn = int(time.time() * 1000)
        self._txn_lock = threading.Lock()

    def _tokens(self) -> dict[str, str]:
        raw = self._accounts_provider() if callable(self._accounts_provider) else os.environ.get("MATRIX_SYNC_ACCOUNTS", "")
        return dict(parse_matrix_sync_accounts(raw))

    def _token_for(self, user: str) -> str:
        u = user.strip().lower()
        allowed = get_household_config().adult_ids
        if u not in allowed:
            raise ValueError(f"Allowed users: {', '.join(allowed)}")
        tok = self._tokens().get(u)
        if not tok:
            raise RuntimeError(f"Brak tokenu Matrix dla użytkownika {u!r} (uruchom bootstrap_matrix_bridges.sh)")
        return tok

    def _synapse_json(self, path: str, *, token: str, method: str = "GET", body: dict[str, Any] | None = None) -> dict[str, Any]:
        headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
        req = urllib.request.Request(
            f"{self.synapse_url}{path}",
            data=json.dumps(body).encode("utf-8") if body is not None else None,
            headers=headers,
            method=method,
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def _download_mxc_data_url(self, mxc_url: str, *, token: str) -> str:
        srv, mid = mxc_url[len("mxc://") :].split("/", 1)
        req = urllib.request.Request(
            f"{self.synapse_url}/_matrix/client/v1/media/download/{urllib.parse.quote(srv)}/{urllib.parse.quote(mid)}",
            headers={"Authorization": f"Bearer {token}"},
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            mime = resp.headers.get("Content-Type", "image/png").split(";")[0]
            b64 = base64.b64encode(resp.read(2 * 1024 * 1024)).decode("ascii")
            return f"data:{mime};base64,{b64}"

    def _bot_meta(self, bridge: str) -> tuple[str, str]:
        b = bridge.strip().lower()
        if b == "whatsapp":
            return f"@whatsappbot:{self.matrix_domain}", "!wa"
        if b == "messenger":
            return f"@facebookbot:{self.matrix_domain}", "!fb"
        raise ValueError(f"Unsupported Matrix bridge: {bridge!r}")

    def _get_or_create_mgmt_room(self, token: str, bot_mxid: str) -> str:
        joined = self._synapse_json("/_matrix/client/v3/joined_rooms", token=token).get("joined_rooms", [])
        for rid in joined:
            members = self._synapse_json(
                f"/_matrix/client/v3/rooms/{urllib.parse.quote(rid)}/joined_members", token=token
            ).get("joined", {})
            if bot_mxid in members and len(members) <= 2:
                return rid
        rid = self._synapse_json(
            "/_matrix/client/v3/createRoom",
            token=token,
            method="POST",
            body={"is_direct": True, "invite": [bot_mxid], "preset": "trusted_private_chat"},
        )["room_id"]
        time.sleep(1.2)
        return rid

    def _send_text(self, token: str, rid: str, body: str) -> None:
        with self._txn_lock:
            self._txn += 1
            txn = self._txn
        self._synapse_json(
            f"/_matrix/client/v3/rooms/{urllib.parse.quote(rid)}/send/m.room.message/{txn}",
            token=token,
            method="PUT",
            body={"msgtype": "m.text", "body": body},
        )

    def poll_management_room(self, *, bridge: str, user: str, limit: int = 20) -> dict[str, Any]:
        bot_mxid, _ = self._bot_meta(bridge)
        token = self._token_for(user)
        joined = self._synapse_json("/_matrix/client/v3/joined_rooms", token=token).get("joined_rooms", [])
        rid: str | None = None
        for cand in joined:
            members = self._synapse_json(
                f"/_matrix/client/v3/rooms/{urllib.parse.quote(cand)}/joined_members", token=token
            ).get("joined", {})
            if bot_mxid in members and len(members) <= 2:
                rid = cand
                break
        if not rid:
            return {"room_id": None, "bot": bot_mxid, "messages": [], "qr_data_url": None, "state": "idle"}
        data = self._synapse_json(
            f"/_matrix/client/v3/rooms/{urllib.parse.quote(rid)}/messages?dir=b&limit={int(limit)}",
            token=token,
        )
        msgs: list[dict[str, Any]] = []
        # Walk chronologically and unpack Matrix m.replace (`m.new_content`) so refreshed QR images & statuses are always fresh!
        last_login_idx = -1
        for ev in reversed(data.get("chunk", [])):
            if ev.get("type") != "m.room.message":
                continue
            sender = str(ev.get("sender") or "")
            raw_c = ev.get("content") or {}
            is_edit = isinstance(raw_c.get("m.new_content"), dict)
            c = raw_c["m.new_content"] if is_edit else raw_c
            msgtype = str(c.get("msgtype") or ("" if is_edit else raw_c.get("msgtype")) or "m.text")
            body = str(c.get("body") or ("" if is_edit else raw_c.get("body")) or "")
            if sender != bot_mxid and (
                "c_user" in body
                or "curl " in body.lower()
                or "cookie" in body.lower()
                or re.fullmatch(r"\d{6}", body.strip())
                or re.fullmatch(r"[A-Za-z0-9]{36,44}", body.strip())
            ):
                body = "[przekazano dane sesji / PIN E2EE — ukryte]"
            mxc_url = str(c.get("url") or ("" if is_edit else raw_c.get("url")) or "")
            item: dict[str, Any] = {
                "event_id": ev.get("event_id"),
                "sender": sender,
                "is_bot": sender == bot_mxid,
                "msgtype": msgtype,
                "body": body,
                "ts": ev.get("origin_server_ts"),
            }
            if sender != bot_mxid and "login" in body.lower():
                last_login_idx = len(msgs)
            if msgtype == "m.image" and sender == bot_mxid and mxc_url.startswith("mxc://"):
                item["mxc_url"] = mxc_url
            msgs.append(item)

        # Evaluate active QR & pairing state strictly from the latest login attempt onward!
        recent = msgs[last_login_idx + 1 :] if last_login_idx >= 0 else msgs
        latest_qr_mxc: str | None = None
        state = "idle"
        for m in recent:
            if not m["is_bot"]:
                continue
            b_low = m["body"].lower()
            if m.get("mxc_url"):
                latest_qr_mxc = m["mxc_url"]
                state = "qr"
            if any(k in b_low for k in ("successfully logged in", "logged in as")):
                latest_qr_mxc = None
                state = "logged_in"
            elif any(
                k in b_low
                for k in ("secure storage pin", "40-character messenger recovery code", "encrypted chat history")
            ) and "couldn't restore" not in b_low:
                latest_qr_mxc = None
                state = "pin_required"
            elif any(k in b_low for k in ("timed out", "expired")):
                latest_qr_mxc = None
                state = "timed_out"
            elif "cancelled" in b_low or "canceled" in b_low:
                latest_qr_mxc = None
                state = "cancelled"

        latest_qr: str | None = None
        if latest_qr_mxc:
            try:
                latest_qr = self._download_mxc_data_url(latest_qr_mxc, token=token)
            except Exception as exc:
                log.warning("Failed to download bridge QR image %s: %s", latest_qr_mxc, exc)
                latest_qr = None

        # Strip internal mxc_url key before JSON output
        for m in msgs:
            m.pop("mxc_url", None)

        return {
            "room_id": rid,
            "bot": bot_mxid,
            "messages": msgs[-12:],
            "qr_data_url": latest_qr,
            "state": state,
        }

    def matrix_action(self, *, bridge: str, user: str, action: str, payload: str = "") -> dict[str, Any]:
        bot_mxid, prefix = self._bot_meta(bridge)
        token = self._token_for(user)
        rid = self._get_or_create_mgmt_room(token, bot_mxid)

        act = action.strip().lower()
        if act == "list":
            self._send_text(token, rid, f"{prefix} list-logins")
        elif act == "cancel":
            self._send_text(token, rid, f"{prefix} cancel")
        elif act == "logout":
            cmd = f"{prefix} logout {payload.strip()}".strip() if payload.strip() else f"{prefix} logout all"
            self._send_text(token, rid, cmd)
        elif act in ("login_qr", "login_phone", "login_facebook", "login_messenger", "login_messenger_lite"):
            self._send_text(token, rid, f"{prefix} cancel")
            time.sleep(0.5)
            flow_map = {
                "login_qr": "qr",
                "login_phone": "phone",
                "login_facebook": "facebook",
                "login_messenger": "messenger",
                "login_messenger_lite": "messenger-lite",
            }
            self._send_text(token, rid, f"{prefix} login {flow_map[act]}")
        elif act == "reply":
            text = payload.strip()
            if not text:
                raise ValueError("Empty reply payload")
            self._send_text(token, rid, text)
        else:
            raise ValueError(f"Unsupported action: {action!r}")

        # For login_qr wait briefly until the fresh QR image actually arrives (up to ~8s) so UI shows it immediately!
        if act == "login_qr":
            deadline = time.monotonic() + 8.0
            last_res: dict[str, Any] = {}
            while time.monotonic() < deadline:
                time.sleep(0.6)
                last_res = self.poll_management_room(bridge=bridge, user=user)
                if last_res.get("qr_data_url") or last_res.get("state") in ("logged_in", "timed_out"):
                    return last_res
            return last_res

        time.sleep(1.5)
        return self.poll_management_room(bridge=bridge, user=user)

    def signal_status(self, *, force: bool = False) -> dict[str, Any]:
        if not self.signal_api_url:
            return {"ok": False, "error": "SIGNAL_API_URL not set"}
        now = time.monotonic()
        cached = getattr(self, "_sig_status_cache", None)
        if not force and cached is not None and cached[0] == self.signal_api_url and (now - float(cached[1])) < 15.0:
            return dict(cached[2])
        out: dict[str, Any] = {"ok": False, "url": self.signal_api_url, "accounts": [], "accounts_detail": [], "about": {}}
        try:
            with urllib.request.urlopen(f"{self.signal_api_url}/v1/about", timeout=3) as r:
                out["about"] = json.loads(r.read().decode("utf-8"))
                out["ok"] = True
        except Exception as exc:
            out["error"] = str(exc)
            return out
        try:
            with urllib.request.urlopen(f"{self.signal_api_url}/v1/accounts", timeout=3) as r:
                raw_accs = json.loads(r.read().decode("utf-8"))
                norm = normalize_signal_accounts_list(raw_accs)
                out["accounts_detail"] = norm
                out["accounts"] = [a["number"] for a in norm]
        except Exception as exc:
            out["accounts_error"] = str(exc)
        self._sig_status_cache = (self.signal_api_url, time.monotonic(), dict(out))
        return out

    def signal_qr_data_url(self, device_name: str = "alfred") -> dict[str, Any]:
        self._sig_status_cache = None
        url = f"{self.signal_api_url}/v1/qrcodelink?device_name={urllib.parse.quote(device_name)}"
        with urllib.request.urlopen(url, timeout=15) as r:
            b64 = base64.b64encode(r.read(2 * 1024 * 1024)).decode("ascii")
            return {"qr_data_url": f"data:image/png;base64,{b64}", "device_name": device_name}

    def signal_remove_account(self, number: str) -> dict[str, Any]:
        """Delete local linked-device Signal session data on signal-api (never unregisters phone!)."""
        self._sig_status_cache = None
        num = (number or "").strip()
        if not num:
            raise ValueError("Missing Signal account number")
        url = f"{self.signal_api_url}/v1/devices/{urllib.parse.quote(num, safe='')}/local-data"
        req = urllib.request.Request(
            url,
            data=json.dumps({"ignore_registered": True}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="DELETE",
        )
        with urllib.request.urlopen(req, timeout=15) as r:
            return {"account": num, "status": "removed", "http": r.status}

    def _find_existing_mgmt_room(self, token: str, bot_mxid: str) -> str | None:
        joined = self._synapse_json("/_matrix/client/v3/joined_rooms", token=token).get("joined_rooms", [])
        for rid in joined:
            members = self._synapse_json(
                f"/_matrix/client/v3/rooms/{urllib.parse.quote(rid)}/joined_members", token=token
            ).get("joined", {})
            if bot_mxid in members and len(members) <= 2:
                return rid
        return None

    def accept_bridge_invites(self) -> dict[str, Any]:
        """Auto-accept local Synapse room invites created by WhatsApp/Messenger bridges (NO remote traffic!).

        Joining a local Synapse portal room lets Read-Only `orchestrator` read bridged chats via Caddy :8009
        without giving `orchestrator` any Matrix write access and without emitting read receipts to WhatsApp/Meta.
        """
        joined_by_user: dict[str, int] = {}
        total = 0
        for user, token in self._tokens().items():
            cnt = 0
            try:
                sync_data = self._synapse_json("/_matrix/client/v3/sync?timeout=0&full_state=true", token=token)
                invites = ((sync_data.get("rooms") or {}).get("invite")) or {}
                for rid, rdata in invites.items():
                    evs = (rdata.get("invite_state") or {}).get("events") or []
                    is_space = any(
                        e.get("type") == "m.room.create" and (e.get("content") or {}).get("type") == "m.space"
                        for e in evs
                    )
                    if is_space:
                        continue
                    is_bridge_invite = any(
                        str(e.get("sender") or "").lower().startswith(
                            ("@whatsapp", "@facebook", "@meta")
                        )
                        for e in evs
                    )
                    if not is_bridge_invite:
                        continue
                    try:
                        self._synapse_json(
                            f"/_matrix/client/v3/join/{urllib.parse.quote(rid, safe='')}",
                            token=token,
                            method="POST",
                            body={},
                        )
                        cnt += 1
                        total += 1
                    except Exception as exc:
                        log.debug("Could not auto-join invited bridge room %s for %s: %s", rid, user, exc)
            except Exception as exc:
                log.debug("accept_bridge_invites skipped for %s: %s", user, exc)
            joined_by_user[user] = cnt
        return {"joined_total": total, "by_user": joined_by_user}

    def purge_chat_logins(
        self,
        *,
        platforms: list[str],
        users: list[str] | None = None,
        redis_client: Any = None,
        clear_sync_tokens: bool = True,
    ) -> dict[str, Any]:
        """Log out and clear saved chat app sessions (WhatsApp, Messenger, Signal) without touching Alfred memory."""
        allowed_platforms = {"whatsapp", "messenger", "signal"}
        selected = [p.strip().lower() for p in platforms if p and p.strip().lower() in allowed_platforms]
        if not selected:
            raise ValueError("Wybierz przynajmniej jedną platformę: whatsapp, messenger, signal")

        hh_adults = list(get_household_config().adult_ids)
        target_users = [u.strip().lower() for u in (users or hh_adults) if u.strip().lower() in hh_adults]
        if not target_users:
            target_users = hh_adults

        results: dict[str, Any] = {}
        tokens = self._tokens()

        for bridge in ("whatsapp", "messenger"):
            if bridge not in selected:
                continue
            bot_mxid, prefix = self._bot_meta(bridge)
            bridge_res: dict[str, Any] = {}
            for u in target_users:
                tok = tokens.get(u)
                if not tok:
                    bridge_res[u] = {"status": "no_token"}
                    continue
                try:
                    rid = self._find_existing_mgmt_room(tok, bot_mxid)
                    if not rid:
                        bridge_res[u] = {"status": "no_session"}
                        continue
                    self._send_text(tok, rid, f"{prefix} cancel")
                    time.sleep(0.3)
                    self._send_text(tok, rid, f"{prefix} logout all")
                    bridge_res[u] = {"status": "logout_sent", "room_id": rid}
                except Exception as exc:
                    bridge_res[u] = {"status": "error", "error": str(exc)}
            results[bridge] = bridge_res

        if "signal" in selected:
            sig_res: list[dict[str, Any]] = []
            st = self.signal_status()
            if not st.get("ok"):
                results["signal"] = {"status": "offline", "error": st.get("error", "signal-api offline"), "removed": []}
            else:
                for acc in st.get("accounts") or []:
                    try:
                        sig_res.append(self.signal_remove_account(str(acc)))
                    except Exception as exc:
                        sig_res.append({"account": str(acc), "status": "error", "error": str(exc)})
                results["signal"] = {
                    "status": "cleared" if sig_res else "no_accounts",
                    "removed": sig_res,
                }

        sync_tokens_cleared = 0
        if clear_sync_tokens and redis_client is not None and any(p in selected for p in ("whatsapp", "messenger")):
            for u in target_users:
                try:
                    sync_tokens_cleared += int(redis_client.delete(f"alfred:matrix:sync_token:{u}"))
                except Exception:
                    pass

        return {
            "platforms": selected,
            "users": target_users,
            "results": results,
            "sync_tokens_cleared": sync_tokens_cleared,
            "memory_preserved": True,
        }


# ---------------------------------------------------------------------------
# Central Admin Context (Wires Postgres, Redis, TurnHandler, Router, Docker, Bridges)
# ---------------------------------------------------------------------------


class AlfredAdminContext:
    """Holds shared backend dependencies for Admin API & Full-Flow Web Chat (ZERO vault access!)."""

    def __init__(
        self,
        *,
        pg: PostgresStore | None = None,
        redis_host: str | None = None,
        redis_port: int | None = None,
        redis_l1_host: str | None = None,
        redis_l1_port: int | None = None,
        env_path: Path | None = None,
        docker: DockerUnixClient | None = None,
        llm: LocalLLMClient | None = None,
        gemini: GeminiClient | None = None,
        bridges: BridgePairingController | None = None,
        tts_backend: Any = None,
        stt_backend: Any = None,
        stt_accurate_backend: Any = None,
        speaker_identifier: SpeakerIdentifier | None = None,
        audio_gateway_url: str | None = None,
        audio_gateway_token: str | None = None,
        enable_embedder: bool = True,
        debug_mode: bool | None = None,
        asset_store: LocalAssetStore | None = None,
    ) -> None:
        if debug_mode is None:
            debug_mode = os.environ.get("ALFRED_ADMIN_DEBUG", "").strip().lower() in ("1", "true", "yes", "on")
        self.debug_mode = bool(debug_mode)
        self.asset_store: LocalAssetStore = asset_store if asset_store is not None else get_default_asset_store()
        self.audio_gateway_url = (
            audio_gateway_url
            if audio_gateway_url is not None
            else os.environ.get("ALFRED_AUDIO_GATEWAY_URL", "")
        ).strip().rstrip("/")
        self.audio_gateway_token = (
            audio_gateway_token
            if audio_gateway_token is not None
            else os.environ.get("ALFRED_GATEWAY_TOKEN", "")
        ).strip()
        self._remote_refine_clips: dict[str, str] = {}
        self._remote_refine_clips_order: list[str] = []
        self._tts_lock = threading.Lock()
        self._tts_override = tts_backend
        self._tts_cache: dict[str, Any] = {}
        self._filler_lock = threading.Lock()
        self._filler_cache: dict[str, list[dict[str, Any]]] = {}
        self._filler_idx: int = 0
        self.filler_delay_s: float = max(0.0, float(os.environ.get("ALFRED_FILLER_DELAY_S", "0.75")))
        self._stt_lock = threading.Lock()
        self._stt_override = stt_backend
        self._stt_backend = stt_backend
        self._stt_accurate_lock = threading.Lock()
        self._stt_accurate_override = stt_accurate_backend
        self._stt_accurate_backend = stt_accurate_backend
        self._stt_accurate_init_attempted = stt_accurate_backend is not None
        self._dual_pass_policy = DualPassPolicy(
            mode=os.environ.get("ALFRED_STT_REFINE_MODE", "always").strip().lower() or "always",
            min_refine_ms=int(os.environ.get("ALFRED_STT_MIN_REFINE_MS", "800") or "800"),
        )
        self._stt_refine_lock = threading.Lock()
        self._stt_refine_q: queue.Queue[dict[str, Any] | None] = queue.Queue(maxsize=64)
        self._stt_refine_results: dict[str, dict[str, Any]] = {}
        self._stt_refine_order: list[str] = []
        self._stt_refine_worker_started = False
        self._stt_refine_busy = False
        self._local_coalescer = L1UtteranceCoalescer()
        self._speaker_lock = threading.Lock()
        self._speaker_override = speaker_identifier
        self._speaker_id: SpeakerIdentifier | None = speaker_identifier
        self._speaker_init_attempted: bool = speaker_identifier is not None
        self._house_dict = PolishHouseDictionary()
        self._dreaming_lock = threading.Lock()
        self._dreaming_cancel_event = threading.Event()
        self._dreaming_state: dict[str, Any] = {
            "running": False,
            "job_id": None,
            "action": None,
            "engine": None,
            "phase": "idle",
            "status": "idle",
            "cancel_requested": False,
            "started_at": None,
            "finished_at": None,
            "started_mono": None,
            "elapsed_s": 0.0,
            "result": None,
            "error": None,
        }
        self._backfill_lock = threading.Lock()
        self._backfill_cancel_event = threading.Event()
        self._backfill_state: dict[str, Any] = {
            "running": False,
            "job_id": None,
            "phase": "idle",
            "status": "idle",
            "cancel_requested": False,
            "lookback_days": None,
            "force": False,
            "platforms": [],
            "progress": {},
            "started_at": None,
            "finished_at": None,
            "started_mono": None,
            "elapsed_s": 0.0,
            "result": None,
            "error": None,
        }
        self._sentiment_lock = threading.Lock()
        self._sentiment_state: dict[str, Any] = {
            "running": False,
            "job_id": None,
            "phase": "idle",
            "status": "idle",
            "category": "all",
            "days": 0,
            "force_recompute": False,
            "progress": {},
            "started_at": None,
            "finished_at": None,
            "started_mono": None,
            "elapsed_s": 0.0,
            "result": None,
            "error": None,
        }
        self.pg = pg or PostgresStore()
        self.redis_host = redis_host or os.environ.get("ALFRED_REDIS_HOST", "127.0.0.1")
        self.redis_port = int(redis_port or os.environ.get("ALFRED_REDIS_PORT", "6379"))
        self.redis_l1_host = redis_l1_host or os.environ.get("ALFRED_REDIS_L1_HOST", self.redis_host)
        self.redis_l1_port = int(redis_l1_port or os.environ.get("ALFRED_REDIS_L1_PORT", "6380"))

        self.privacy_store = RedisPrivacyStore(host=self.redis_host, port=self.redis_port)
        self.jobs = BackgroundJobTracker(redis_client=getattr(self.privacy_store, "_r", None), source="admin-ui")
        self.tts_bus = RedisTtsBus(host=self.redis_host, port=self.redis_port)
        self.redis_l1 = RedisL1Buffer(host=self.redis_l1_host, port=self.redis_l1_port)
        self.l1_stream = RedisL1Stream(
            host=self.redis_host, port=self.redis_port, stream_key="stream:l1_transcripts"
        )
        self.env_mgr = EnvConfigManager(
            env_path or Path(os.environ.get("ALFRED_ENV_FILE", "/config/.env"))
        )
        self.auth = AdminAuthManager(env_file=self.env_mgr.env_path)
        self.docker = docker or DockerUnixClient()

        self.llm = llm or LocalLLMClient()
        self.safety = build_default_safety_policy()
        self.egress = EgressGuard(log_sink=self.pg.log_egress)
        self.gemini_router = GeminiModelRouter(redis_client=self.privacy_store._r)
        self.gemini = gemini or GeminiClient(egress=self.egress, router=self.gemini_router)
        self.scrubber = PolishPiiScrubber(use_presidio=False)
        self.hps = HpsPresenceBridge(on_private_change=self.privacy_store.set_private)
        self.embedder = create_default_embedder() if enable_embedder else None
        self.travel = TravelTimeEstimator()
        self.proactive_broker = NotificationBroker(
            pg=self.pg,
            signal_connector=SignalConnector(),
            redis_client=self.privacy_store._r,
            tts=None,  # resolved lazily via get_tts_backend() so Piper only loads on demand
            on_voice=lambda z, res: self.tts_bus.publish_audio(z, res.pcm16, sample_rate=res.sample_rate),
            privacy_provider=self._live_privacy_state_for,
            occupied_zones_provider=self._live_occupied_zones,
            ha_house_mode_provider=self.privacy_store.get_house_mode,
            person_registry=self.hps.registry,
            resident_phones_provider=self._resident_phones,
        )
        self.proactive_monitor = ProactiveMonitor(
            broker=self.proactive_broker,
            calendar=CalendarConnector(
                pg=self.pg,
                redis_client=self.privacy_store._r,
                embedder=getattr(self, "embedder", None),
                person_registry_provider=self._effective_person_registry,
            ),
            travel=self.travel,
            pg=self.pg,
        )
        self._google_oauth_states: dict[str, dict[str, Any]] = {}
        self._staged_imports_lock = threading.Lock()
        self._staged_imports: dict[str, dict[str, Any]] = {}

        # Ensure KG provenance schema & scopes are healthy on startup, then initialize Redis HotMemoryCache + FastMemoryRetriever
        use_live_cache = isinstance(self.pg, PostgresStore)
        if use_live_cache:
            try:
                self.pg.ensure_kg_links_schema()
                kg_fix = self.pg.rebuild_kg_links_and_scopes()
                if kg_fix.get("links_created") or kg_fix.get("entities_repaired") or kg_fix.get("relations_repaired"):
                    log.info("Admin startup KG provenance/scope check: %s", kg_fix)
                bt_fix = self.pg.backfill_temporal_dates()
                if bt_fix.get("l2_updated") or bt_fix.get("l3_updated"):
                    log.info("Admin startup bi-temporal backfill: %s", bt_fix)
            except Exception as exc:
                log.warning("Admin startup KG/temporal schema check skipped: %s", exc)
        self.hot_cache = HotMemoryCache(
            pg=self.pg,
            redis_client=self.privacy_store._r if use_live_cache else None,
        )
        self.retriever = FastMemoryRetriever(
            pg=self.pg,
            cache=self.hot_cache,
            embedder=self.embedder,
            calendar=self.proactive_monitor.calendar,
        )
        if use_live_cache:
            try:
                self.hot_cache.get_kg_index()
                self.hot_cache.get_l3_index()
                log.info("Admin startup: warmed Redis/RAM hot KG + L3 memory indexes")
            except Exception as exc:
                log.debug("Admin startup cache warmup skipped: %s", exc)

        matrix_ro_url = os.environ.get("MATRIX_RO_URL", "http://webui:8009").strip()
        self.matrix_ro_client = MatrixReadOnlyClient(matrix_ro_url) if matrix_ro_url else None
        self.bridge_monitor = BridgeHealthMonitor(
            matrix_client=self.matrix_ro_client,
            signal_api_url=os.environ.get("SIGNAL_API_URL", "http://signal-api:8080"),
            store=self.pg,
            cache_ttl_s=20.0,
            persist_interval_s=120.0,
        )
        self.bridges = bridges or BridgePairingController(
            synapse_url=os.environ.get("MATRIX_ADMIN_SYNAPSE_URL", "http://matrix-synapse:8008"),
            signal_api_url=os.environ.get("SIGNAL_API_URL", "http://signal-api:8080"),
            accounts_provider=lambda: self.env_mgr._read_raw_map().get(
                "MATRIX_SYNC_ACCOUNTS", os.environ.get("MATRIX_SYNC_ACCOUNTS", "")
            ),
        )

        # Load persisted classifier examples and attach semantic E5 embedder on startup
        self.classifier = get_default_classifier()
        try:
            for q_text, lbl, src in self.pg.load_router_examples():
                try:
                    self.classifier.learn(q_text, RouteTarget(lbl), source=src or "db")
                except ValueError:
                    continue
        except Exception as exc:
            log.debug("Admin startup: could not load router examples: %s", exc)
        if self.embedder is not None:
            try:
                if self.classifier.attach_embedder(self.embedder):
                    log.info("Admin startup: attached %s semantic index to query router", type(self.embedder).__name__)
            except Exception as exc:
                log.warning("Admin startup: could not attach semantic embedder to router: %s", exc)
            try:
                if get_default_past_l2_detector().attach_embedder(self.embedder):
                    log.info("Admin startup: attached %s semantic index to NeedsPastL2Detector", type(self.embedder).__name__)
            except Exception as exc:
                log.warning("Admin startup: could not attach semantic embedder to past-L2 detector: %s", exc)

        get_priority_guard().attach_redis(self.privacy_store._r, source="admin-ui")
        self._sentiment_cancel_event = threading.Event()
        self.sentiment = SentimentEngine(
            pg=self.pg,
            embedder=self.embedder,
            llm=self.llm,
            priority_guard=get_priority_guard(),
            redis_client=self.privacy_store._r,
            model_config_provider=self.get_effective_sentiment_config,
        )
        if self.sentiment.analyzer.semantic_active:
            log.info("Admin startup: attached %s semantic index to PolishSentimentAnalyzer", type(self.embedder).__name__)

        try:
            from .product_classifier import ReceiptProductClassifier  # noqa: PLC0415
            from .purchase_categories import set_active_product_classifier  # noqa: PLC0415

            self.product_classifier = ReceiptProductClassifier(
                pg=self.pg,
                embedder=self.embedder,
                redis_client=self.privacy_store._r,
            )
            set_active_product_classifier(self.product_classifier)
            log.info(
                "Admin startup: loaded ReceiptProductClassifier (%d learned examples, e5=%s)",
                len(self.product_classifier._examples),
                bool(self.product_classifier.model._W_e5 is not None),
            )
        except Exception as exc:
            self.product_classifier = None
            log.warning("Admin startup: could not initialize ReceiptProductClassifier: %s", exc)

        from orchestrator.admin_extensions import AdminExtensions  # noqa: PLC0415

        self.ext = AdminExtensions(self)
        self.mcp_server = AlfredMemoryMCPServer(self, config_provider=self.get_effective_mcp_config)

    def get_effective_mcp_config(self) -> dict[str, Any]:
        """Return active Alfred Memory MCP config (Redis -> .env -> defaults), auto-seeding a Bearer token on first run."""
        raw_env = self.env_mgr._read_raw_map() if hasattr(self, "env_mgr") else {}
        env_seeded = {
            "enabled": raw_env.get("ALFRED_MCP_ENABLED") if "ALFRED_MCP_ENABLED" in raw_env else os.environ.get("ALFRED_MCP_ENABLED"),
            "read_only": raw_env.get("ALFRED_MCP_READ_ONLY") if "ALFRED_MCP_READ_ONLY" in raw_env else os.environ.get("ALFRED_MCP_READ_ONLY"),
            "allow_vaults": raw_env.get("ALFRED_MCP_ALLOW_VAULTS") if "ALFRED_MCP_ALLOW_VAULTS" in raw_env else os.environ.get("ALFRED_MCP_ALLOW_VAULTS"),
            "token": raw_env.get("ALFRED_MCP_TOKEN") or os.environ.get("ALFRED_MCP_TOKEN") or "",
        }
        r_cli = getattr(getattr(self, "privacy_store", None), "_r", None)
        cfg = normalize_mcp_config(env_seeded)
        if r_cli is not None:
            try:
                raw_r = r_cli.get(MCP_CONFIG_REDIS_KEY)
                if raw_r:
                    parsed = json.loads(raw_r.decode("utf-8") if isinstance(raw_r, bytes) else str(raw_r))
                    if isinstance(parsed, dict):
                        cfg = normalize_mcp_config(parsed)
            except Exception:
                pass
        if not cfg["token"] and hasattr(self, "env_mgr"):
            cfg["token"] = generate_mcp_token()
            try:
                self.env_mgr.update({"ALFRED_MCP_TOKEN": cfg["token"]})
                os.environ["ALFRED_MCP_TOKEN"] = cfg["token"]
            except Exception:
                pass
            if r_cli is not None:
                try:
                    r_cli.set(MCP_CONFIG_REDIS_KEY, json.dumps(cfg, ensure_ascii=False))
                except Exception:
                    pass
        return cfg

    def get_mcp_status_overview(self) -> dict[str, Any]:
        cfg = self.get_effective_mcp_config()
        ui_host = os.environ.get("UI_HOST", "172.23.0.7").strip() or "172.23.0.7"
        endpoint_url = f"https://{ui_host}:8444/mcp"
        summary = self.mcp_server.status_summary()
        tok = cfg["token"]
        snippets = {
            "antigravity_or_cursor_json": json.dumps(
                {
                    "mcpServers": {
                        "alfred-memory": {
                            "url": endpoint_url,
                            "headers": {"Authorization": f"Bearer {tok}"},
                        }
                    }
                },
                indent=2,
            ),
            "curl_test": (
                f"curl -sk -X POST {endpoint_url} "
                f'-H "Authorization: Bearer {tok}" -H "Content-Type: application/json" '
                '-d \'{"jsonrpc":"2.0","id":1,"method":"tools/list"}\''
            ),
            "stdio_cmd": "docker exec -i -e PYTHONDONTWRITEBYTECODE=1 alfred-admin-ui-1 python3 -m orchestrator.mcp_server --stdio",
        }
        return {
            **summary,
            "endpoint_url": endpoint_url,
            "token": tok,
            "token_masked": (f"{tok[:14]}…{tok[-4:]}" if len(tok) > 20 else ("***" if tok else "")),
            "snippets": snippets,
            "debug_mode": bool(self.debug_mode),
        }

    def save_mcp_config(self, body: Mapping[str, Any]) -> dict[str, Any]:
        cur = self.get_effective_mcp_config()
        merged = {**cur}
        for k in ("enabled", "read_only", "allow_vaults"):
            if k in body and body[k] is not None:
                merged[k] = bool(body[k])
        if body.get("rotate_token"):
            merged["token"] = generate_mcp_token()
        elif isinstance(body.get("token"), str) and body["token"].strip():
            merged["token"] = body["token"].strip()
        cfg = normalize_mcp_config(merged)
        updates = {
            "ALFRED_MCP_ENABLED": "1" if cfg["enabled"] else "0",
            "ALFRED_MCP_READ_ONLY": "1" if cfg["read_only"] else "0",
            "ALFRED_MCP_ALLOW_VAULTS": "1" if cfg["allow_vaults"] else "0",
            "ALFRED_MCP_TOKEN": cfg["token"],
        }
        for k, v in updates.items():
            os.environ[k] = v
        if hasattr(self, "env_mgr"):
            try:
                self.env_mgr.update(updates)
            except Exception as exc:
                log.warning("Could not persist MCP config to .env: %s", exc)
        r_cli = getattr(getattr(self, "privacy_store", None), "_r", None)
        if r_cli is not None:
            try:
                r_cli.set(MCP_CONFIG_REDIS_KEY, json.dumps(cfg, ensure_ascii=False))
            except Exception:
                pass
        return {"ok": True, **self.get_mcp_status_overview()}

    def compare_tts_ab(self, body: Mapping[str, Any]) -> dict[str, Any]:
        """Synthesize the same Polish phrase on two TTS engine/voice/speed presets side-by-side for A/B listening."""
        text = str(body.get("text") or "Cześć, tutaj Alfred. Sprawdzam barwę i tempo mowy w naszym mieszkaniu.").strip()
        if not text:
            raise ValueError("Wpisz tekst testowy do porównania A/B")
        text = text[:320]
        models_dir = self._tts_models_dir()

        def _synth_one(spec: Mapping[str, Any]) -> dict[str, Any]:
            eng = normalize_tts_engine(str(spec.get("engine") or "wilga"))
            voice = str(spec.get("voice") or "").strip()
            spd = normalize_tts_speed(spec.get("speed") if spec.get("speed") is not None else DEFAULT_TTS_SPEED)
            steps = max(2, min(20, int(spec.get("supertonic_steps") or 8)))
            t0 = time.monotonic()
            backend = create_tts_backend(
                engine=eng,
                voice=voice,
                speed=spd,
                supertonic_steps=steps,
                models_dir=models_dir,
                num_threads=4,
                allow_fallback=False,
            )
            res = backend.synthesize(text)
            lat_ms = round((time.monotonic() - t0) * 1000.0, 1)
            wav_buf = io.BytesIO()
            with wave.open(wav_buf, "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(int(res.sample_rate))
                wf.writeframes(res.pcm16)
            dur_ms = round(len(res.pcm16) / (2.0 * max(1, int(res.sample_rate))) * 1000.0, 1)
            return {
                "engine": eng,
                "voice": voice or getattr(backend, "model_name", eng),
                "model_name": getattr(backend, "model_name", eng),
                "speed": spd,
                "sample_rate": int(res.sample_rate),
                "latency_ms": lat_ms,
                "duration_ms": dur_ms,
                "audio_b64": base64.b64encode(wav_buf.getvalue()).decode("ascii"),
            }

        spec_a = body.get("a") if isinstance(body.get("a"), Mapping) else {}
        spec_b = body.get("b") if isinstance(body.get("b"), Mapping) else {}
        out_a = _synth_one(spec_a)
        out_b = _synth_one(spec_b)
        return {"ok": True, "text": text, "a": out_a, "b": out_b}

    def _job_tracker(self) -> BackgroundJobTracker:
        trk = getattr(self, "jobs", None)
        if trk is None:
            r_cli = getattr(getattr(self, "privacy_store", None), "_r", None)
            trk = BackgroundJobTracker(redis_client=r_cli, source="admin-ui")
            trk.clear_stale_for_source()
            try:
                from .sentiment import clear_stale_sentiment_run_lock  # noqa: PLC0415

                clear_stale_sentiment_run_lock(r_cli, "admin-ui")
            except Exception:
                pass
            try:
                from .job_tracker import clear_stale_schedule_locks  # noqa: PLC0415

                clear_stale_schedule_locks(r_cli, "admin-ui")
            except Exception:
                pass
            self.jobs = trk
        return trk

    # ------------------------------------------------------------------
    # Sentiment Analysis (100% Local: Ongoing + Backfill + Summaries)
    # ------------------------------------------------------------------

    @staticmethod
    def _sentiment_filter_key(
        *,
        category: str,
        days: int,
        date_from: str = "",
        date_to: str = "",
        platform: str,
        chat_id: str,
        zone: str,
        speaker: str,
        arc: str = "",
        override_filter: str = "",
        include_vaults: bool,
    ) -> str:
        return "|".join(
            [
                (category or "all").strip().lower(),
                str(int(days or 0)),
                (date_from or "").strip(),
                (date_to or "").strip(),
                (platform or "").strip().lower(),
                (chat_id or "").strip(),
                (zone or "").strip().lower(),
                (speaker or "").strip().lower(),
                (arc or "").strip().lower(),
                (override_filter or "").strip().lower(),
                "dbg" if include_vaults else "pub",
            ]
        )

    def _sentiment_job_snapshot(self) -> dict[str, Any]:
        with self._sentiment_lock:
            st = dict(self._sentiment_state)
            if st.get("running") and st.get("started_mono"):
                st["elapsed_s"] = round(max(0.0, time.monotonic() - float(st["started_mono"])), 1)
            st.pop("started_mono", None)
            return st

    def get_sentiment_backfill_status(self) -> dict[str, Any]:
        return {"job": self._sentiment_job_snapshot()}

    def get_sentiment_overview(
        self,
        *,
        category: str = "all",
        days: int = 30,
        date_from: str = "",
        date_to: str = "",
        platform: str = "",
        chat_id: str = "",
        zone: str = "",
        speaker: str = "",
        label: str = "",
        arc: str = "",
        override_filter: str = "",
        sort: str = "date_desc",
        q: str = "",
        view: str = "threads",
        limit: int = 60,
        include_both_views: bool = False,
        include_samples: bool = False,
        include_meta: bool = True,
        include_rows: bool = True,
        include_backfill_targets: bool = True,
    ) -> dict[str, Any]:
        include_vaults = bool(self.debug_mode)
        try:
            ov = self.pg.query_sentiment_overview(
                category=category,
                days=days,
                date_from=date_from,
                date_to=date_to,
                platform=platform,
                chat_id=chat_id,
                zone=zone,
                speaker=speaker,
                label=label,
                arc=arc,
                override_filter=override_filter,
                sort=sort,
                q=q,
                view=view,
                include_vaults=include_vaults,
                limit=limit,
                include_both_views=include_both_views,
                include_samples=include_samples,
                include_meta=include_meta,
                include_rows=include_rows,
            )
        except TypeError:
            ov = self.pg.query_sentiment_overview(
                category=category,
                days=days,
                date_from=date_from,
                date_to=date_to,
                platform=platform,
                chat_id=chat_id,
                zone=zone,
                speaker=speaker,
                label=label,
                arc=arc,
                override_filter=override_filter,
                sort=sort,
                q=q,
                view=view,
                include_vaults=include_vaults,
                limit=limit,
            )
        chat_lbl = ""
        if chat_id:
            for c in (ov.get("filters_meta") or {}).get("chats") or []:
                if c.get("chat_id") == chat_id:
                    chat_lbl = str(c.get("chat_name") or chat_id)
                    break
            if not chat_lbl:
                chat_lbl = chat_id
        elif zone:
            chat_lbl = f"Dom: {zone}"
        sp_lbl = ""
        if speaker:
            for s in (ov.get("filters_meta") or {}).get("speakers") or []:
                if (s.get("speaker_id") or "").lower() == speaker.lower() or (s.get("key") or "").lower() == speaker.lower():
                    sp_lbl = str(s.get("speaker_name") or speaker)
                    break
            if not sp_lbl:
                sp_lbl = speaker

        desc = build_descriptive_summary(
            category=ov["filters"]["category"],
            days=ov["filters"]["days"],
            summary=ov["summary"],
            by_category=ov["by_category"],
            by_speaker=ov["by_speaker"],
            by_chat=ov["by_chat"],
            timeline=ov["timeline"],
            chat_filter_label=chat_lbl,
            speaker_filter_label=sp_lbl,
        )
        fkey = self._sentiment_filter_key(
            category=ov["filters"]["category"],
            days=ov["filters"]["days"],
            date_from=ov["filters"].get("date_from", ""),
            date_to=ov["filters"].get("date_to", ""),
            platform=ov["filters"]["platform"],
            chat_id=ov["filters"]["chat_id"],
            zone=ov["filters"]["zone"],
            speaker=ov["filters"]["speaker"],
            arc=ov["filters"].get("arc", ""),
            override_filter=ov["filters"].get("override_filter", ""),
            include_vaults=include_vaults,
        )
        ai_rep = None
        if hasattr(self.pg, "load_latest_sentiment_report"):
            try:
                ai_rep = self.pg.load_latest_sentiment_report(fkey)
            except Exception:
                ai_rep = None
        ov["descriptive_summary"] = desc
        ov["latest_ai_report"] = ai_rep
        ov["backfill_job"] = self._sentiment_job_snapshot()
        ov["analyzer_mode"] = "e5+lexicon+thread" if self.sentiment.analyzer.semantic_active else "lexicon+thread"
        ov["model_config"] = self.get_effective_sentiment_config()
        ov["preemption"] = get_priority_guard().status().to_dict()
        if include_meta and include_backfill_targets:
            now_bf = time.monotonic()
            cached_bf = getattr(self, "_sentiment_bf_targets_cache", None)
            if cached_bf is not None and cached_bf[0] == include_vaults and (now_bf - float(cached_bf[1])) < 45.0:
                ov.setdefault("filters_meta", {})["backfill_targets"] = cached_bf[2]
            else:
                try:
                    targets = self.sentiment.list_backfill_targets(include_vaults=include_vaults)
                    self._sentiment_bf_targets_cache = (include_vaults, now_bf, targets)
                    ov.setdefault("filters_meta", {})["backfill_targets"] = targets
                except Exception:
                    ov.setdefault("filters_meta", {})["backfill_targets"] = []
        return ov

    def search_sentiment(
        self,
        *,
        category: str = "all",
        days: int = 90,
        date_from: str = "",
        date_to: str = "",
        platform: str = "",
        chat_id: str = "",
        zone: str = "",
        speaker: str = "",
        label: str = "",
        arc: str = "",
        override_filter: str = "",
        sort: str = "date_desc",
        q: str = "",
        view: str = "threads",
        limit: int = 40,
        offset: int = 0,
    ) -> dict[str, Any]:
        """Fast lightweight paginated search over threads or contextual messages."""
        if not hasattr(self.pg, "search_sentiment"):
            raise ValueError("Brak obsługi wyszukiwania sentymentu w storage")
        return self.pg.search_sentiment(
            category=category,
            days=days,
            date_from=date_from,
            date_to=date_to,
            platform=platform,
            chat_id=chat_id,
            zone=zone,
            speaker=speaker,
            label=label,
            arc=arc,
            override_filter=override_filter,
            sort=sort,
            q=q,
            view=view,
            include_vaults=bool(self.debug_mode),
            limit=limit,
            offset=offset,
        )

    def _rescore_sentiment_thread(self, thread_key: str) -> dict[str, Any]:
        """Fast single-thread re-score (<0.5s) used when resetting a manual override back to automatic."""
        if not thread_key or not hasattr(self.pg, "fetch_sentiment_thread_source_items"):
            return {"rescored": 0}
        items = self.pg.fetch_sentiment_thread_source_items(thread_key, include_vaults=True)
        if not items:
            return {"rescored": 0}
        res_names = self.sentiment._resident_names_map()
        th_rows, rec_rows, _, _, _ = self.sentiment._score_channel_threads(
            items,
            res_names=res_names,
            category_filter="all",
            reuse_existing_keys=True,
        )
        if th_rows:
            self.pg.upsert_sentiment_threads(th_rows)
        if rec_rows:
            self.pg.upsert_sentiment_records(rec_rows)
        return {"rescored": len(rec_rows), "threads_rescored": len(th_rows)}

    def override_sentiment_thread(
        self,
        *,
        thread_key: str,
        label: str | None = None,
        score: float | None = None,
        arc: str | None = None,
        emotions: list[str] | None = None,
        manual_note: str = "",
        propagate_to_turns: bool = False,
        reset: bool = False,
    ) -> dict[str, Any]:
        if not hasattr(self.pg, "override_sentiment_thread"):
            raise ValueError("Brak obsługi ręcznej korekty wątku w storage")
        res = self.pg.override_sentiment_thread(
            thread_key,
            label=label,
            score=score,
            arc=arc,
            emotions=emotions,
            manual_note=manual_note,
            propagate_to_turns=bool(propagate_to_turns),
            reset=bool(reset),
            include_vaults=bool(self.debug_mode),
        )
        if reset and res.get("reset"):
            if hasattr(self.pg, "delete_sentiment_training_example"):
                try:
                    self.pg.delete_sentiment_training_example(source_ref=f"thread:{thread_key}")
                except Exception:
                    pass
            if hasattr(self, "sentiment") and hasattr(self.sentiment, "reload_learned_examples"):
                self.sentiment.reload_learned_examples(bump_redis=True)
            with self._job_tracker().track(
                kind="sentiment_rescore",
                label="Przeliczanie wątku sentymentu",
                detail=str(res.get("thread_key") or thread_key),
                tab="sentiment",
                severity="blue",
            ) as jh:
                res["rescore"] = self._rescore_sentiment_thread(str(res.get("thread_key") or thread_key))
                jh.finish_detail = f"Przeliczono wątek ({res['rescore'].get('rescored', 0)} wiad.)"
            res.pop("started_at", None)
        elif res.get("learned_example_saved") and hasattr(self, "sentiment") and hasattr(self.sentiment, "reload_learned_examples"):
            res["learned_examples_total"] = self.sentiment.reload_learned_examples(bump_redis=True)
        return res

    def bulk_override_sentiment(self, body: Mapping[str, Any]) -> dict[str, Any]:
        """Bulk manual override or reset for multiple sentiment threads or individual records."""
        target = str(body.get("target") or "thread").strip().lower()
        if target not in ("thread", "record"):
            raise ValueError(f"Nieprawidłowy cel aktualizacji sentymentu: {target!r}")
        raw_ids: list[Any] = []
        if isinstance(body.get("ids"), list) and body.get("ids"):
            raw_ids = list(body["ids"])
        elif target == "record" and isinstance(body.get("sentiment_ids"), list):
            raw_ids = list(body["sentiment_ids"])
        elif target == "thread" and isinstance(body.get("thread_keys"), list):
            raw_ids = list(body["thread_keys"])
        # Deduplicate while preserving order
        deduped: list[Any] = []
        seen_keys: set[str] = set()
        for item in raw_ids[:200]:
            s = str(item).strip()
            if not s or s in seen_keys:
                continue
            seen_keys.add(s)
            deduped.append(item)
        if not deduped:
            raise ValueError("Wybierz co najmniej jeden element do aktualizacji sentymentu")
        reset = bool(body.get("reset", False))
        label = str(body.get("label") or "").strip().lower() or None
        if not reset and label not in ("positive", "neutral", "negative"):
            raise ValueError("Wybierz poprawną etykietę sentymentu (positive / neutral / negative)")
        raw_score = body.get("score")
        score = float(raw_score) if raw_score not in (None, "") else (
            0.55 if label == "positive" else (-0.55 if label == "negative" else (0.0 if label == "neutral" else None))
        )
        manual_note = str(body.get("manual_note") or body.get("note") or "").strip()
        updated = 0
        errors: list[str] = []
        rescored_threads: set[str] = set()
        for raw_item in deduped:
            try:
                if target == "record":
                    sid = int(raw_item)
                    r = self.pg.override_sentiment_record(
                        sid,
                        label=label,
                        score=score,
                        manual_note=manual_note,
                        recompute_parent_thread=True,
                        reset=reset,
                        include_vaults=bool(self.debug_mode),
                    )
                    if reset and r.get("reset"):
                        if hasattr(self.pg, "delete_sentiment_training_example"):
                            try:
                                self.pg.delete_sentiment_training_example(source_ref=f"record:{sid}")
                            except Exception:
                                pass
                        if r.get("thread_key"):
                            rescored_threads.add(str(r["thread_key"]))
                    updated += 1
                else:
                    tkey = str(raw_item).strip()
                    if not tkey:
                        continue
                    r = self.pg.override_sentiment_thread(
                        tkey,
                        label=label,
                        score=score,
                        manual_note=manual_note,
                        propagate_to_turns=bool(body.get("propagate_to_turns", False)),
                        reset=reset,
                        include_vaults=bool(self.debug_mode),
                    )
                    if reset and r.get("reset"):
                        if hasattr(self.pg, "delete_sentiment_training_example"):
                            try:
                                self.pg.delete_sentiment_training_example(source_ref=f"thread:{tkey}")
                            except Exception:
                                pass
                        rescored_threads.add(tkey)
                    updated += 1
            except Exception as exc:
                errors.append(f"{raw_item}: {exc}")

        loaded_cnt = 0
        if hasattr(self, "sentiment") and hasattr(self.sentiment, "reload_learned_examples"):
            loaded_cnt = self.sentiment.reload_learned_examples(bump_redis=True)
        for tk in list(rescored_threads)[:40]:
            try:
                self._rescore_sentiment_thread(tk)
            except Exception:
                pass
        return {
            "ok": True,
            "target": target,
            "updated": updated,
            "reset": reset,
            "errors": errors[:10],
            "learned_examples_total": loaded_cnt,
        }

    def override_sentiment_record(
        self,
        *,
        sentiment_id: int,
        label: str | None = None,
        score: float | None = None,
        emotions: list[str] | None = None,
        manual_note: str = "",
        recompute_parent_thread: bool = True,
        reset: bool = False,
    ) -> dict[str, Any]:
        if not hasattr(self.pg, "override_sentiment_record"):
            raise ValueError("Brak obsługi ręcznej korekty wiadomości w storage")
        res = self.pg.override_sentiment_record(
            int(sentiment_id),
            label=label,
            score=score,
            emotions=emotions,
            manual_note=manual_note,
            recompute_parent_thread=bool(recompute_parent_thread),
            reset=bool(reset),
            include_vaults=bool(self.debug_mode),
        )
        if reset and res.get("reset"):
            if hasattr(self.pg, "delete_sentiment_training_example"):
                try:
                    self.pg.delete_sentiment_training_example(source_ref=f"record:{int(sentiment_id)}")
                except Exception:
                    pass
            if hasattr(self, "sentiment") and hasattr(self.sentiment, "reload_learned_examples"):
                self.sentiment.reload_learned_examples(bump_redis=True)
            tkey = str(res.get("thread_key") or "")
            if tkey:
                with self._job_tracker().track(
                    kind="sentiment_rescore",
                    label="Przeliczanie wątku sentymentu",
                    detail=tkey,
                    tab="sentiment",
                    severity="blue",
                ) as jh:
                    res["rescore"] = self._rescore_sentiment_thread(tkey)
                    jh.finish_detail = f"Przeliczono wątek ({res['rescore'].get('rescored', 0)} wiad.)"
            else:
                res["rescore"] = {"rescored": 0}
            res.pop("occurred_at", None)
        elif res.get("learned_example_saved") and hasattr(self, "sentiment") and hasattr(self.sentiment, "reload_learned_examples"):
            res["learned_examples_total"] = self.sentiment.reload_learned_examples(bump_redis=True)
        return res

    def bulk_override_sentiment(self, body: Mapping[str, Any]) -> dict[str, Any]:
        """Bulk manual override or reset for multiple sentiment threads or individual records."""
        target = str(body.get("target") or "thread").strip().lower()
        if target not in ("thread", "record"):
            raise ValueError(f"Nieprawidłowy cel aktualizacji sentymentu: {target!r}")
        raw_ids: list[Any] = []
        if isinstance(body.get("ids"), list) and body.get("ids"):
            raw_ids = list(body["ids"])
        elif target == "record" and isinstance(body.get("sentiment_ids"), list):
            raw_ids = list(body["sentiment_ids"])
        elif target == "thread" and isinstance(body.get("thread_keys"), list):
            raw_ids = list(body["thread_keys"])
        # Deduplicate while preserving order
        deduped: list[Any] = []
        seen_keys: set[str] = set()
        for item in raw_ids[:200]:
            s = str(item).strip()
            if not s or s in seen_keys:
                continue
            seen_keys.add(s)
            deduped.append(item)
        if not deduped:
            raise ValueError("Wybierz co najmniej jeden element do aktualizacji sentymentu")
        reset = bool(body.get("reset", False))
        label = str(body.get("label") or "").strip().lower() or None
        if not reset and label not in ("positive", "neutral", "negative"):
            raise ValueError("Wybierz poprawną etykietę sentymentu (positive / neutral / negative)")
        raw_score = body.get("score")
        score = float(raw_score) if raw_score not in (None, "") else (
            0.55 if label == "positive" else (-0.55 if label == "negative" else (0.0 if label == "neutral" else None))
        )
        manual_note = str(body.get("manual_note") or body.get("note") or "").strip()
        updated = 0
        errors: list[str] = []
        rescored_threads: set[str] = set()
        for raw_item in deduped:
            try:
                if target == "record":
                    sid = int(raw_item)
                    r = self.pg.override_sentiment_record(
                        sid,
                        label=label,
                        score=score,
                        manual_note=manual_note,
                        recompute_parent_thread=True,
                        reset=reset,
                        include_vaults=bool(self.debug_mode),
                    )
                    if reset and r.get("reset"):
                        if hasattr(self.pg, "delete_sentiment_training_example"):
                            try:
                                self.pg.delete_sentiment_training_example(source_ref=f"record:{sid}")
                            except Exception:
                                pass
                        if r.get("thread_key"):
                            rescored_threads.add(str(r["thread_key"]))
                    updated += 1
                else:
                    tkey = str(raw_item).strip()
                    if not tkey:
                        continue
                    r = self.pg.override_sentiment_thread(
                        tkey,
                        label=label,
                        score=score,
                        manual_note=manual_note,
                        propagate_to_turns=bool(body.get("propagate_to_turns", False)),
                        reset=reset,
                        include_vaults=bool(self.debug_mode),
                    )
                    if reset and r.get("reset"):
                        if hasattr(self.pg, "delete_sentiment_training_example"):
                            try:
                                self.pg.delete_sentiment_training_example(source_ref=f"thread:{tkey}")
                            except Exception:
                                pass
                        rescored_threads.add(tkey)
                    updated += 1
            except Exception as exc:
                errors.append(f"{raw_item}: {exc}")

        loaded_cnt = 0
        if hasattr(self, "sentiment") and hasattr(self.sentiment, "reload_learned_examples"):
            loaded_cnt = self.sentiment.reload_learned_examples(bump_redis=True)
        for tk in list(rescored_threads)[:40]:
            try:
                self._rescore_sentiment_thread(tk)
            except Exception:
                pass
        return {
            "ok": True,
            "target": target,
            "updated": updated,
            "reset": reset,
            "errors": errors[:10],
            "learned_examples_total": loaded_cnt,
        }

    def get_sentiment_learning_overview(self, *, q: str = "", label: str = "", limit: int = 150) -> dict[str, Any]:
        data = (
            self.pg.list_sentiment_training_examples(q=q, label=label, limit=limit)
            if hasattr(self.pg, "list_sentiment_training_examples")
            else {"total": 0, "by_label": {"positive": 0, "neutral": 0, "negative": 0}, "items": []}
        )
        st = self.sentiment.analyzer.learned_stats() if hasattr(self, "sentiment") else {}
        return {
            **data,
            "loaded_in_memory": int(st.get("examples_count") or 0),
            "semantic_active": bool(st.get("semantic_active", False)),
        }

    def add_sentiment_learning_example(self, body: Mapping[str, Any]) -> dict[str, Any]:
        raw_emos = body.get("emotions")
        emos = [str(x).strip() for x in raw_emos if str(x).strip()] if isinstance(raw_emos, list) else []
        raw_sc = body.get("score")
        sc_val = float(raw_sc) if raw_sc not in (None, "") else None
        saved = self.pg.upsert_sentiment_training_example(
            text_sample=str(body.get("text_sample") or body.get("text") or ""),
            label=str(body.get("label") or ""),
            score=sc_val,
            emotions=emos,
            category=str(body.get("category") or "all"),
            source="manual",
            note=str(body.get("note") or ""),
        )
        loaded = self.sentiment.reload_learned_examples(bump_redis=True) if hasattr(self, "sentiment") else 0
        return {**saved, "loaded_in_memory": loaded}

    def delete_sentiment_learning_example(self, example_id: int) -> dict[str, Any]:
        res = self.pg.delete_sentiment_training_example(example_id=int(example_id))
        loaded = self.sentiment.reload_learned_examples(bump_redis=True) if hasattr(self, "sentiment") else 0
        return {**res, "loaded_in_memory": loaded}

    def sync_sentiment_learning_overrides(self) -> dict[str, Any]:
        res = self.pg.sync_sentiment_training_from_overrides(include_vaults=bool(self.debug_mode))
        loaded = self.sentiment.reload_learned_examples(bump_redis=True) if hasattr(self, "sentiment") else 0
        return {**res, "loaded_in_memory": loaded}

    def test_sentiment_learning(self, text: str) -> dict[str, Any]:
        t = (text or "").strip()
        if not t:
            raise ValueError("Wpisz przykładowe zdanie lub krótki dialog do sprawdzenia")
        if hasattr(self, "sentiment"):
            self.sentiment._maybe_sync_learned_from_redis()
            return self.sentiment.analyzer.explain_text(t)
        raise RuntimeError("Silnik sentymentu nie jest dostępny")

    def get_sentiment_thread_turns(self, thread_key: str) -> dict[str, Any]:
        """Return one conversation thread + all turns inside it with contextual vs standalone scores."""
        if not hasattr(self.pg, "fetch_sentiment_thread_turns"):
            raise ValueError("Brak obsługi wątków sentymentu w storage")
        data = self.pg.fetch_sentiment_thread_turns(thread_key, include_vaults=bool(self.debug_mode))
        if not data:
            raise ValueError("Nie znaleziono wątku rozmowy (lub brak dostępu w trybie bez Debug).")
        return data

    def get_effective_sentiment_config(self) -> dict[str, Any]:
        """Return effective sentiment model & preemption config (Redis live -> .env -> defaults)."""
        raw_env = self.env_mgr._read_raw_map() if hasattr(self, "env_mgr") else {}
        env_seeded = {
            "primary_model": raw_env.get("ALFRED_SENTIMENT_PRIMARY_MODEL") or os.environ.get("ALFRED_SENTIMENT_PRIMARY_MODEL"),
            "fallback_model": raw_env.get("ALFRED_SENTIMENT_FALLBACK_MODEL") or os.environ.get("ALFRED_SENTIMENT_FALLBACK_MODEL"),
            "model_policy": raw_env.get("ALFRED_SENTIMENT_MODEL_POLICY") or os.environ.get("ALFRED_SENTIMENT_MODEL_POLICY"),
            "llm_scope": raw_env.get("ALFRED_SENTIMENT_LLM_SCOPE") or os.environ.get("ALFRED_SENTIMENT_LLM_SCOPE"),
            "preempt_on_critical": raw_env.get("ALFRED_SENTIMENT_PREEMPT_CRITICAL") if "ALFRED_SENTIMENT_PREEMPT_CRITICAL" in raw_env else os.environ.get("ALFRED_SENTIMENT_PREEMPT_CRITICAL"),
            "preempt_on_dreaming": raw_env.get("ALFRED_SENTIMENT_PREEMPT_DREAMING") if "ALFRED_SENTIMENT_PREEMPT_DREAMING" in raw_env else os.environ.get("ALFRED_SENTIMENT_PREEMPT_DREAMING"),
            "preempt_action": raw_env.get("ALFRED_SENTIMENT_PREEMPT_ACTION") or os.environ.get("ALFRED_SENTIMENT_PREEMPT_ACTION"),
            "weekly_digest_enabled": raw_env.get("ALFRED_SENTIMENT_WEEKLY_DIGEST") if "ALFRED_SENTIMENT_WEEKLY_DIGEST" in raw_env else os.environ.get("ALFRED_SENTIMENT_WEEKLY_DIGEST"),
            "auto_enabled": raw_env.get("ALFRED_SENTIMENT_AUTO_ENABLED") if "ALFRED_SENTIMENT_AUTO_ENABLED" in raw_env else os.environ.get("ALFRED_SENTIMENT_AUTO_ENABLED"),
            "auto_interval_minutes": raw_env.get("ALFRED_SENTIMENT_INTERVAL_MINUTES") if "ALFRED_SENTIMENT_INTERVAL_MINUTES" in raw_env else os.environ.get("ALFRED_SENTIMENT_INTERVAL_MINUTES"),
        }
        # Redis live config takes precedence if saved from UI
        r_client = getattr(self.privacy_store, "_r", None) if hasattr(self, "privacy_store") else None
        if r_client is not None:
            try:
                raw_r = r_client.get(SENTIMENT_CONFIG_REDIS_KEY)
                if raw_r:
                    txt = raw_r.decode("utf-8") if isinstance(raw_r, bytes) else str(raw_r)
                    parsed = json.loads(txt)
                    if isinstance(parsed, dict):
                        return normalize_sentiment_model_config(parsed)
            except Exception:
                pass
        return normalize_sentiment_model_config(env_seeded)

    def get_sentiment_config_overview(self) -> dict[str, Any]:
        cfg = self.get_effective_sentiment_config()
        llms = self.probe_llms() if hasattr(self, "probe_llms") else {}
        models_out: list[dict[str, Any]] = []
        for mid, meta in SENTIMENT_MODEL_CATALOG.items():
            if mid == "e5_lexicon":
                avail = True
                busy = False
                detail = "Zawsze gotowy (CPU, 0 obciążenia LLM)"
            else:
                info = llms.get(mid) or {}
                avail = bool(info.get("ok"))
                busy = bool(info.get("busy"))
                detail = "Gotowy" if (avail and not busy) else ("Zajęty" if busy else "Offline / profil night")
            models_out.append({**meta, "available": avail, "busy": busy, "status_detail": detail})
        return {
            "config": cfg,
            "effective_chain": resolve_sentiment_model_chain(cfg),
            "models": models_out,
            "preemption": get_priority_guard().status().to_dict(),
        }

    def save_sentiment_config(self, body: Mapping[str, Any]) -> dict[str, Any]:
        cur = self.get_effective_sentiment_config()
        merged = {**cur, **{k: v for k, v in dict(body or {}).items() if v is not None}}
        cfg = normalize_sentiment_model_config(merged)
        updates = {
            "ALFRED_SENTIMENT_PRIMARY_MODEL": cfg["primary_model"],
            "ALFRED_SENTIMENT_FALLBACK_MODEL": cfg["fallback_model"],
            "ALFRED_SENTIMENT_MODEL_POLICY": cfg["model_policy"],
            "ALFRED_SENTIMENT_LLM_SCOPE": cfg["llm_scope"],
            "ALFRED_SENTIMENT_PREEMPT_CRITICAL": "1" if cfg["preempt_on_critical"] else "0",
            "ALFRED_SENTIMENT_PREEMPT_DREAMING": "1" if cfg["preempt_on_dreaming"] else "0",
            "ALFRED_SENTIMENT_PREEMPT_ACTION": cfg["preempt_action"],
            "ALFRED_SENTIMENT_WEEKLY_DIGEST": "1" if cfg.get("weekly_digest_enabled") else "0",
            "ALFRED_SENTIMENT_AUTO_ENABLED": "1" if cfg.get("auto_enabled", True) else "0",
            "ALFRED_SENTIMENT_INTERVAL_MINUTES": str(int(cfg.get("auto_interval_minutes") or 15)),
        }
        for k, v in updates.items():
            os.environ[k] = v
        if hasattr(self, "env_mgr"):
            try:
                self.env_mgr.update(updates)
            except Exception as exc:
                log.warning("Could not persist sentiment config to .env: %s", exc)
        r_client = getattr(self.privacy_store, "_r", None) if hasattr(self, "privacy_store") else None
        if r_client is not None:
            try:
                r_client.set(SENTIMENT_CONFIG_REDIS_KEY, json.dumps(cfg, ensure_ascii=False))
            except Exception as exc:
                log.warning("Could not publish sentiment config to Redis: %s", exc)
        return {"ok": True, **self.get_sentiment_config_overview()}

    def _get_sentiment_cancel_event(self) -> threading.Event:
        ev = getattr(self, "_sentiment_cancel_event", None)
        if ev is None:
            ev = threading.Event()
            self._sentiment_cancel_event = ev
        return ev

    def _get_dreaming_cancel_event(self) -> threading.Event:
        ev = getattr(self, "_dreaming_cancel_event", None)
        if ev is None:
            ev = threading.Event()
            self._dreaming_cancel_event = ev
        return ev

    def _get_backfill_cancel_event(self) -> threading.Event:
        ev = getattr(self, "_backfill_cancel_event", None)
        if ev is None:
            ev = threading.Event()
            self._backfill_cancel_event = ev
        return ev

    def cancel_dreaming_job(self) -> dict[str, Any]:
        self._get_dreaming_cancel_event().set()
        jid = ""
        with self._dreaming_lock:
            if self._dreaming_state.get("running"):
                jid = str(self._dreaming_state.get("job_id") or "")
                self._dreaming_state["cancel_requested"] = True
                self._dreaming_state["phase"] = "⏹️ Zatrzymywanie Dreamingu (zapisane paczki zostaną zachowane)…"
        if jid:
            self._job_tracker().request_cancel(jid)
        return {"ok": True, **self.get_dreaming_status()}

    def cancel_backfill_job(self) -> dict[str, Any]:
        self._get_backfill_cancel_event().set()
        jid = ""
        with self._backfill_lock:
            if self._backfill_state.get("running"):
                jid = str(self._backfill_state.get("job_id") or "")
                self._backfill_state["cancel_requested"] = True
                self._backfill_state["phase"] = "⏹️ Zatrzymywanie backfillu czatów…"
        if jid:
            self._job_tracker().request_cancel(jid)
        return {"ok": True, **self.get_backfill_status()}

    def cancel_sentiment_backfill(self) -> dict[str, Any]:
        self._get_sentiment_cancel_event().set()
        jid = ""
        with self._sentiment_lock:
            if self._sentiment_state.get("running"):
                jid = str(self._sentiment_state.get("job_id") or "")
                self._sentiment_state["cancel_requested"] = True
                self._sentiment_state["phase"] = "⏹️ Przerywanie backfillu sentymentu…"
        if jid:
            self._job_tracker().request_cancel(jid)
        return {"ok": True, **self.get_sentiment_backfill_status()}

    def get_sentiment_backfill_targets(self) -> dict[str, Any]:
        return {
            "debug_mode": bool(self.debug_mode),
            "targets": self.sentiment.list_backfill_targets(include_vaults=bool(self.debug_mode)),
        }

    def start_sentiment_backfill(
        self,
        *,
        days: int | None = None,
        date_from: str = "",
        date_to: str = "",
        category: str = "all",
        platform: str = "",
        chat_id: str = "",
        chat_ids: Sequence[str] | None = None,
        zone: str = "",
        speaker: str = "",
        force_recompute: bool = False,
        sync: bool = False,
    ) -> dict[str, Any]:
        eff_days = 0 if (days is None or int(days) <= 0) else min(int(days), 3650)
        cat = (category or "all").strip().lower()
        if cat not in ("all", "residents_dm", "home_voice", "group_chats", "other_dm"):
            cat = "all"
        plat_f = (platform or "").strip().lower()
        if plat_f not in ("", "voice", "whatsapp", "messenger", "signal"):
            plat_f = ""
        cid_f = (chat_id or "").strip()
        cids_list = [str(x).strip() for x in (chat_ids or []) if str(x or "").strip()]
        zone_f = (zone or "").strip()
        sp_f = (speaker or "").strip()
        df_s = (date_from or "").strip()
        dt_s = (date_to or "").strip()
        include_vaults = bool(self.debug_mode)

        # Build human-readable scope summary for progress / result banners & background jobs tray
        cat_labels = {
            "residents_dm": "1:1 domowników",
            "home_voice": "Wypowiedzi w domu (L1)",
            "group_chats": "Czaty grupowe",
            "other_dm": "Pozostałe 1:1",
        }
        scope_parts: list[str] = []
        if cids_list:
            scope_parts.append(f"{len(cids_list)} wybr. czat(y)")
        elif cid_f:
            # Resolve friendly chat name if available
            ch_lbl = cid_f.split("::", 1)[1] if "::" in cid_f else cid_f
            try:
                for tgt in self.sentiment.list_backfill_targets(include_vaults=include_vaults):
                    if cid_f in (tgt.get("target_key"), tgt.get("chat_id"), tgt.get("channel_key")):
                        ch_lbl = f"{tgt.get('chat_name')} ({tgt.get('platform')})"
                        break
            except Exception:
                pass
            scope_parts.append(f"Czat: {ch_lbl}")
        elif zone_f:
            scope_parts.append(f"Strefa: Dom {zone_f}")
        if cat != "all":
            scope_parts.append(cat_labels.get(cat, cat))
        if plat_f and not cid_f and not cids_list:
            scope_parts.append(f"Kanał: {plat_f}")
        if sp_f:
            scope_parts.append(f"Osoba: {sp_f}")
        if df_s or dt_s:
            scope_parts.append(f"{df_s or '…'} → {dt_s or 'dziś'}")
        elif eff_days > 0:
            scope_parts.append(f"ost. {eff_days} dni")
        else:
            scope_parts.append("cała historia")
        scope_label = " • ".join(scope_parts) if scope_parts else "wszystkie kanały"

        sent_cfg = self.get_effective_sentiment_config()
        _s_scope = str(sent_cfg.get("llm_scope") or "summary_only").strip().lower()
        _s_prim = str(sent_cfg.get("primary_model") or "gemma").strip().lower()
        if _s_scope == "summary_only" or _s_prim == "e5_lexicon":
            _s_model_lbl, _s_model_key = "E5-Large (CPU)", "embedder"
        elif _s_prim == "bocian":
            _s_model_lbl, _s_model_key = "Bocian-S-1.01", "bocian"
        elif _s_prim in ("qwen", "qwen-flash"):
            _s_model_lbl, _s_model_key = "Qwen3.8-Flash", "qwen-flash"
        else:
            _s_model_lbl, _s_model_key = "Gemma-4-12B", "gemma"

        from .sentiment import (  # noqa: PLC0415
            refresh_sentiment_run_lock,
            release_sentiment_run_lock,
            try_acquire_sentiment_run_lock,
        )

        r_cli = getattr(getattr(self, "privacy_store", None), "_r", None)

        with self._sentiment_lock:
            if self._sentiment_state.get("running"):
                raise RuntimeError("Backfill analizy sentymentu już działa — poczekaj na zakończenie.")
            cancel_ev = self._get_sentiment_cancel_event()
            cancel_ev.clear()
            job_id = f"sent-{uuid.uuid4().hex[:8]}"
            lock_owner = f"admin-ui:backfill:{job_id}"
            if not try_acquire_sentiment_run_lock(r_cli, lock_owner, ttl_s=1800):
                raise RuntimeError(
                    "W tle trwa już inne zadanie analizy sentymentu — poczekaj na jego zakończenie, aby uniknąć nakładania się zadań."
                )
            self._sentiment_state = {
                "running": True,
                "job_id": job_id,
                "phase": f"Uruchamianie analizy sentymentu [{scope_label}]…",
                "status": "running",
                "model": _s_model_lbl,
                "model_key": _s_model_key,
                "category": cat,
                "platform": plat_f,
                "chat_id": cid_f,
                "chat_ids": cids_list,
                "zone": zone_f,
                "speaker": sp_f,
                "days": eff_days,
                "date_from": df_s,
                "date_to": dt_s,
                "scope_label": scope_label,
                "force_recompute": bool(force_recompute),
                "progress": {},
                "started_at": dt.datetime.now().astimezone().isoformat(),
                "finished_at": None,
                "started_mono": time.monotonic(),
                "elapsed_s": 0.0,
                "result": None,
                "error": None,
            }

        def _on_prog(prog: dict[str, Any]) -> None:
            refresh_sentiment_run_lock(r_cli, lock_owner, ttl_s=1800)
            with self._sentiment_lock:
                self._sentiment_state["progress"] = dict(prog)
                if prog.get("paused_by"):
                    rsn = prog.get("paused_reason_pl") or prog.get("paused_by")
                    self._sentiment_state["phase"] = (
                        f"⏸️ Wstrzymano (ustępuje priorytetu: {rsn}, {prog.get('paused_s', 0)} s) — "
                        f"wznowi automatycznie po zakończeniu…"
                    )
                elif prog.get("channels_total"):
                    cur_ch = f" ({prog['current_channel']})" if prog.get("current_channel") else ""
                    self._sentiment_state["phase"] = (
                        f"Analizuję kanał {prog.get('channels_done', 0)}/{prog.get('channels_total', 0)}{cur_ch}: "
                        f"oceniono {prog.get('threads_scored', 0)} wątków ({prog.get('scored', 0)} wiad., "
                        f"skorygowano kontekstem: {prog.get('context_adjusted', 0)})…"
                    )
                else:
                    self._sentiment_state["phase"] = (
                        f"Analizuję paczkę #{prog.get('batches', 1)}: oceniono {prog.get('scored', 0)} wpisów "
                        f"(w domu L1: {prog.get('l1_scored', 0)}, czaty: {prog.get('messages_scored', 0)})…"
                    )

        def _runner() -> None:
            try:
                res = self.sentiment.run_backfill(
                    days=eff_days if (eff_days > 0 and not df_s and not dt_s) else None,
                    date_from=df_s,
                    date_to=dt_s,
                    category=cat,
                    platform=plat_f,
                    chat_id=cid_f,
                    chat_ids=cids_list or None,
                    zone=zone_f,
                    speaker=sp_f,
                    force_recompute=bool(force_recompute),
                    include_vaults=include_vaults,
                    batch_size=80,
                    progress_cb=_on_prog,
                    cancel_event=self._get_sentiment_cancel_event(),
                    model_config=self.get_effective_sentiment_config(),
                )
                res["scope_label"] = scope_label
                with self._sentiment_lock:
                    mono = self._sentiment_state.get("started_mono")
                    th_n = int(res.get("threads_scored") or 0)
                    was_cancelled = bool(res.get("cancelled"))
                    was_preempted = bool(res.get("preempted"))
                    if was_cancelled:
                        phase_txt = f"Przerwano ręcznie [{scope_label}]: zapisano dotychczas {th_n} wątków ({res.get('scored', 0)} wiad.)"
                        st_final = "cancelled"
                    elif was_preempted:
                        phase_txt = (
                            f"Przerwano przez priorytet ({res.get('preempted_by')}) [{scope_label}]: "
                            f"zapisano dotychczas {th_n} wątków ({res.get('scored', 0)} wiad.)"
                        )
                        st_final = "preempted"
                    else:
                        pause_note = f", wstrzymań dla priorytetu: {res['preempt_pauses']}" if res.get("preempt_pauses") else ""
                        phase_txt = (
                            f"Zakończono [{scope_label}]: oceniono {th_n} wątków ({res.get('scored', 0)} wiad., "
                            f"skorygowano kontekstem: {res.get('context_adjusted', 0)}{pause_note})"
                            if th_n > 0
                            else f"Zakończono [{scope_label}]: oceniono {res.get('scored', 0)} wpisów{pause_note}"
                        )
                        st_final = "done"
                    el_s = round(max(0.0, time.monotonic() - float(mono)), 1) if mono else 0.0
                    self._sentiment_state.update(
                        {
                            "running": False,
                            "phase": phase_txt,
                            "status": st_final,
                            "finished_at": dt.datetime.now().astimezone().isoformat(),
                            "elapsed_s": el_s,
                            "result": res,
                            "error": None,
                        }
                    )
                self._job_tracker().record_completed(
                    job_id=job_id,
                    kind="sentiment_backfill",
                    label=f"Backfill sentymentu ({scope_label})",
                    detail=phase_txt,
                    tab="sentiment",
                    status=st_final,
                    elapsed_s=el_s,
                    model=_s_model_lbl,
                    model_key=_s_model_key,
                    done=int(res.get("scored") or 0),
                    unit="wiad.",
                )
            except Exception as exc:
                log.exception("Sentiment backfill job %s failed", job_id)
                with self._sentiment_lock:
                    mono = self._sentiment_state.get("started_mono")
                    el_s = round(max(0.0, time.monotonic() - float(mono)), 1) if mono else 0.0
                    self._sentiment_state.update(
                        {
                            "running": False,
                            "phase": f"Błąd: {exc}",
                            "status": "error",
                            "finished_at": dt.datetime.now().astimezone().isoformat(),
                            "elapsed_s": el_s,
                            "error": str(exc),
                        }
                    )
                self._job_tracker().record_completed(
                    job_id=job_id,
                    kind="sentiment_backfill",
                    label=f"Backfill sentymentu ({scope_label})",
                    detail=str(exc)[:160],
                    tab="sentiment",
                    status="error",
                    elapsed_s=el_s,
                    model=_s_model_lbl,
                    model_key=_s_model_key,
                )
            finally:
                release_sentiment_run_lock(r_cli, lock_owner)

        if sync:
            _runner()
        else:
            threading.Thread(target=_runner, name=f"sentiment-bf-{job_id}", daemon=True).start()
        return self.get_sentiment_backfill_status()

    def generate_sentiment_narrative(
        self,
        *,
        category: str = "all",
        days: int = 30,
        date_from: str = "",
        date_to: str = "",
        platform: str = "",
        chat_id: str = "",
        zone: str = "",
        speaker: str = "",
        label: str = "",
        arc: str = "",
        override_filter: str = "",
        q: str = "",
    ) -> dict[str, Any]:
        scope_bits: list[str] = []
        if chat_id:
            scope_bits.append("wybrany czat")
        elif zone:
            scope_bits.append(f"Dom: {zone}")
        elif category and category != "all":
            scope_bits.append(category)
        if date_from or date_to:
            scope_bits.append(f"{date_from or '…'} → {date_to or 'dziś'}")
        elif days and int(days) > 0:
            scope_bits.append(f"ost. {int(days)} dni")
        else:
            scope_bits.append("cała historia")

        sent_cfg_pre = self.get_effective_sentiment_config()
        chain_pre = resolve_sentiment_model_chain(sent_cfg_pre)
        first_m = (chain_pre[0] if chain_pre else "gemma").lower()
        nar_m_key = "bocian" if "bocian" in first_m else ("qwen-flash" if "qwen" in first_m else ("embedder" if "fast" in first_m or "e5" in first_m else "gemma"))
        nar_m_lbl = {"bocian": "Bocian-S-1.01", "qwen-flash": "Qwen3.8-Flash", "embedder": "E5-Large (CPU)"}.get(nar_m_key, "Gemma-4-12B")
        with self._job_tracker().track(
            kind="sentiment_summary",
            label="Raport opisowy sentymentu (AI)",
            detail=f"Zbieranie danych ({' • '.join(scope_bits)})…",
            tab="sentiment",
            severity="purple",
            model=nar_m_lbl,
            model_key=nar_m_key,
            stage="Analiza narracji AI",
        ) as jh:
            ov = self.get_sentiment_overview(
                category=category,
                days=days,
                date_from=date_from,
                date_to=date_to,
                platform=platform,
                chat_id=chat_id,
                zone=zone,
                speaker=speaker,
                label=label,
                arc=arc,
                override_filter=override_filter,
                q=q,
                view="threads",
                limit=30,
                include_samples=True,
                include_backfill_targets=False,
            )
            chat_lbl = ""
            if chat_id:
                for c in (ov.get("filters_meta") or {}).get("chats") or []:
                    if c.get("chat_id") == chat_id:
                        chat_lbl = str(c.get("chat_name") or chat_id)
                        break
            elif zone:
                chat_lbl = f"Dom: {zone}"
            sp_lbl = ""
            if speaker:
                for s in (ov.get("filters_meta") or {}).get("speakers") or []:
                    if (s.get("speaker_id") or "").lower() == speaker.lower() or (s.get("key") or "").lower() == speaker.lower():
                        sp_lbl = str(s.get("speaker_name") or speaker)
                        break

            scope_disp = chat_lbl or sp_lbl or (ov["filters"]["category"] if ov["filters"]["category"] != "all" else "wszystkie rozmowy")
            n_threads = int((ov.get("summary") or {}).get("threads_total") or (ov.get("summary") or {}).get("total") or 0)
            sent_cfg = self.get_effective_sentiment_config()
            chain_str = " → ".join(resolve_sentiment_model_chain(sent_cfg))
            jh.update(f"Model ({chain_str}) analizuje: {scope_disp} ({n_threads} wątków)…")

            report = generate_gemma_narrative_summary(
                llm=self.llm,
                category=ov["filters"]["category"],
                days=ov["filters"]["days"],
                overview=ov,
                chat_filter_label=chat_lbl,
                speaker_filter_label=sp_lbl,
                model_config=sent_cfg,
                priority_guard=get_priority_guard(),
                redis_client=getattr(getattr(self, "privacy_store", None), "_r", None),
            )
            fkey = self._sentiment_filter_key(
                category=ov["filters"]["category"],
                days=ov["filters"]["days"],
                date_from=ov["filters"].get("date_from", ""),
                date_to=ov["filters"].get("date_to", ""),
                platform=ov["filters"]["platform"],
                chat_id=ov["filters"]["chat_id"],
                zone=ov["filters"]["zone"],
                speaker=ov["filters"]["speaker"],
                arc=ov["filters"].get("arc", ""),
                override_filter=ov["filters"].get("override_filter", ""),
                include_vaults=bool(self.debug_mode),
            )
            saved = report
            if hasattr(self.pg, "save_sentiment_report") and int(report.get("sample_count") or 0) > 0:
                saved = self.pg.save_sentiment_report(
                    filter_key=fkey,
                    category=ov["filters"]["category"],
                    platform=ov["filters"]["platform"] or None,
                    chat_id=ov["filters"]["chat_id"] or None,
                    speaker_id=ov["filters"]["speaker"] or None,
                    days=ov["filters"]["days"],
                    scope="PRIVATE:przemek" if self.debug_mode and ov["filters"]["category"] == "other_dm" else "HOUSEHOLD",
                    avg_score=float((ov.get("summary") or {}).get("avg_score") or 0.0),
                    report=report,
                )
            jh.finish_detail = f"{scope_disp} • {saved.get('model_used') or 'lokalny LLM'}"
            return {"ok": True, "report": saved}

    def _build_turn_handler(self) -> TurnHandler:
        ha = HomeAssistantClient(safety=self.safety, on_house_mode=self.privacy_store.set_house_mode)

        def _on_shopping_changed() -> None:
            try:
                self.hot_cache.invalidate_l3()
            except Exception:
                pass
            if hasattr(self, "ext") and hasattr(self.ext, "_maybe_sync_shopping_signal_board"):
                threading.Thread(
                    target=lambda: self.ext._maybe_sync_shopping_signal_board(force=False),
                    name="alfred-shop-board-sync",
                    daemon=True,
                ).start()

        return TurnHandler(
            local_llm=self.llm,
            safety=self.safety,
            gemini=self.gemini,
            pg=self.pg,
            calendar=self.proactive_monitor.calendar,
            ha_tools_schema=DEFAULT_HA_TOOLS_SCHEMA,
            tool_executor=ha.as_tool_executor(device_state_provider=ha.fetch_device_state),
            on_forget=lambda zone, secs: self.redis_l1.forget_last(zone, seconds=secs),
            on_private_mode=self.privacy_store.set_private,
            on_calendar_changed=self.hot_cache.invalidate_agenda,
            on_shopping_changed=_on_shopping_changed,
            on_expense_changed=self.hot_cache.invalidate_l3,
        )

    def _live_occupied_zones(self) -> dict[str, set[str]]:
        snap = self.privacy_store.get_presence_snapshot()
        if snap:
            self.hps.apply_presence_event({"zones": snap})
        return self.hps.snapshot_zones()

    def _live_privacy_state_for(self, zone: str | None = None) -> PrivacyState:
        hh = self.get_household()
        ov = self.ext.get_presence_override() if hasattr(self, "ext") else None
        priv_zones = self.privacy_store.list_private_zones()
        if ov is not None:
            raw_ov_mode = str(ov.get("mode") or "FAMILY").strip().upper()
            solo_owner = parse_solo_mode_owner(raw_ov_mode)
            try:
                ov_mode = HouseMode(raw_ov_mode)
            except ValueError:
                ov_mode = HouseMode.SOLO if solo_owner else HouseMode.FAMILY
            ov_present: set[str] = set(hh.adult_ids)
            if solo_owner:
                ov_present = {solo_owner}
            elif ov_mode == HouseMode.EMPTY:
                ov_present = set()
            elif ov_mode in (HouseMode.GUESTS, HouseMode.RELATIVES, HouseMode.STRANGERS):
                ov_present = set(hh.adult_ids) | {"guest"}
            if ov.get("children_present"):
                ov_present.update(hh.child_ids or ("child",))
            zone_priv = bool(ov.get("private_mode")) or (bool(priv_zones) if zone is None else (zone in priv_zones))
            return PrivacyState(
                mode=ov_mode,
                present_ids=frozenset(ov_present),
                children_present=bool(ov.get("children_present")),
                remote_audience=bool(ov.get("remote_audience")),
                private_mode=zone_priv,
                solo_owner_id=solo_owner,
            )
        snap = self.privacy_store.get_presence_snapshot()
        if snap:
            self.hps.apply_presence_event({"zones": snap})
        with self.hps._lock:
            self.hps._private_zones = set(priv_zones)
        if not self.hps.snapshot_zones():
            # Fallback when HPS hasn't published a presence snapshot yet: FAMILY during day
            return PrivacyState(
                mode=HouseMode.FAMILY,
                present_ids=frozenset(hh.adult_ids),
                children_present=False,
                remote_audience=False,
                private_mode=bool(priv_zones) if zone is None else (zone in priv_zones),
            )
        return self.hps.privacy_state_for(zone)

    def _ensure_proactive_tts(self) -> None:
        if self.proactive_broker.tts is None:
            try:
                self.proactive_broker.tts = StreamingTTSSynthesizer(self.get_tts_backend())
            except Exception as exc:
                log.debug("Could not attach TTS backend to proactive broker: %s", exc)

    def _refresh_proactive_signal_connector(self) -> None:
        """Keep `proactive_broker.signal_connector` and `redis_client` up-to-date without clobbering test mocks."""
        self.proactive_broker.redis_client = self.privacy_store._r
        cur = self.proactive_broker.signal_connector
        if cur is None or isinstance(cur, SignalConnector):
            sig_conn = self._make_signal_connector()
            self.proactive_broker.signal_connector = sig_conn

    def _refresh_calendar_connector(self) -> CalendarConnector:
        env_raw = self.env_mgr._read_raw_map().get("ALFRED_CALENDAR_ICS_URLS", os.environ.get("ALFRED_CALENDAR_ICS_URLS", ""))
        ics_tuple = tuple(u.strip() for u in (env_raw or "").split(",") if u.strip())
        cur = getattr(self.proactive_monitor, "calendar", None)
        if isinstance(cur, CalendarConnector):
            cur.ics_urls = ics_tuple
            cur.pg = self.pg
            cur.redis_client = self.privacy_store._r
            cur.embedder = getattr(self, "embedder", None)
            cur.person_registry_provider = self._effective_person_registry
            return cur
        cal = CalendarConnector(
            ics_urls=ics_tuple,
            pg=self.pg,
            redis_client=self.privacy_store._r,
            embedder=getattr(self, "embedder", None),
            person_registry_provider=self._effective_person_registry,
        )
        self.proactive_monitor.calendar = cal
        if hasattr(self, "retriever") and self.retriever is not None:
            self.retriever.calendar = cal
        return cal

    def _invalidate_calendar_caches(self) -> None:
        cal = self._refresh_calendar_connector()
        cal.bump_cache_version()
        if hasattr(self, "hot_cache") and self.hot_cache is not None and hasattr(self.hot_cache, "invalidate_agenda"):
            try:
                self.hot_cache.invalidate_agenda()
            except Exception:
                pass

    def proactive_overview(
        self,
        *,
        days: int = 7,
        force_refresh_calendar: bool = False,
        include_vaults: bool | None = None,
        include_notifications: bool = True,
    ) -> dict[str, Any]:
        eff_vaults = bool(self.debug_mode) if include_vaults is None else bool(include_vaults)
        horizon_days = max(1, min(31, int(days or 7)))
        self.travel.reload_from_env()
        cal = self._refresh_calendar_connector()
        self._refresh_proactive_signal_connector()
        policy = self.proactive_broker.current_policy_snapshot()
        try:
            upcoming = self.proactive_monitor.preview_upcoming_schedule(
                include_vaults=eff_vaults,
                force_refresh_calendar=force_refresh_calendar,
                days=horizon_days,
            )
        except TypeError:
            upcoming = self.proactive_monitor.preview_upcoming_schedule(
                include_vaults=eff_vaults,
                force_refresh_calendar=force_refresh_calendar,
            )
        action_digests = (
            self.pg.list_active_action_digests(include_vaults=eff_vaults, limit=30)
            if hasattr(self.pg, "list_active_action_digests")
            else []
        )
        notifications = (
            self.pg.list_notifications(limit=60, include_vaults=eff_vaults)
            if (include_notifications and hasattr(self.pg, "list_notifications"))
            else []
        )
        urgent_shopping: list[dict[str, Any]] = []
        due_recurring: list[dict[str, Any]] = []
        if hasattr(self.pg, "_tx"):
            try:
                from .household_ledger import ExpenseManager, ShoppingListManager  # noqa: PLC0415

                shop_res = ShoppingListManager(self.pg).list_items(status="open", include_vaults=eff_vaults, limit=40)
                urgent_shopping = [it for it in (shop_res.get("items") or []) if it.get("priority") == "urgent"][:10]
                today_d = dt.date.today()
                for rec in ExpenseManager(self.pg).list_recurring(active_only=True, include_vaults=eff_vaults):
                    raw_due = str(rec.get("next_due_date") or "").strip()[:10]
                    if not raw_due:
                        continue
                    try:
                        due_d = dt.date.fromisoformat(raw_due)
                    except ValueError:
                        continue
                    delta = (due_d - today_d).days
                    if -14 <= delta <= max(14, horizon_days):
                        due_recurring.append(
                            {
                                "recurring_id": rec.get("recurring_id"),
                                "title": rec.get("title"),
                                "amount": rec.get("amount"),
                                "currency": rec.get("currency") or "PLN",
                                "category": rec.get("category") or "",
                                "merchant": rec.get("merchant") or "",
                                "paid_by": rec.get("paid_by") or "",
                                "beneficiary": rec.get("beneficiary") or "household",
                                "next_due_date": raw_due,
                                "days_until": delta,
                                "status": "overdue" if delta < 0 else ("due_today" if delta == 0 else "upcoming"),
                                "scope": rec.get("scope") or "HOUSEHOLD",
                            }
                        )
                due_recurring.sort(key=lambda x: x["days_until"])
            except Exception as exc:
                log.debug("proactive_overview ledger enrichment skipped: %s", exc)

        enabled = os.environ.get("ALFRED_PROACTIVE_ENABLED", "1").strip().lower() not in ("0", "false", "off", "no")
        db_cals_cnt = len(cal.list_db_sources(enabled_only=True, include_vaults=True))
        return {
            "enabled": enabled,
            "policy": policy,
            "upcoming": upcoming,
            "action_digests": action_digests,
            "notifications": notifications,
            "urgent_shopping": urgent_shopping,
            "due_recurring": due_recurring,
            "travel_config": {
                "home_location": self.travel.home_location,
                "known_places": dict(self.travel.known_places),
                "default_travel_minutes": self.travel.default_travel_minutes,
                "departure_buffer_minutes": self.travel.departure_buffer_minutes,
                "provider": self.travel.provider,
                "calendar_feeds_count": len(cal.ics_urls) + db_cals_cnt,
            },
            "signal_ready": not self.proactive_broker.signal_connector.dry_run,
            "debug_mode": self.debug_mode,
        }

    def run_proactive_check_now(self) -> dict[str, Any]:
        self._ensure_proactive_tts()
        self.travel.reload_from_env()
        self._refresh_calendar_connector()
        self._refresh_proactive_signal_connector()
        return self.proactive_monitor.run_once(force_refresh_calendar=True)

    # ------------------------------------------------------------------
    # Multi-Calendar Integrations (Google Calendar R/W + ICS Feeds)
    # ------------------------------------------------------------------

    def get_calendars_overview(self, *, request_origin: str = "") -> dict[str, Any]:
        from .calendar_service import CALENDAR_CATEGORY_LABELS, DEFAULT_OAUTH_REDIRECT_URI  # noqa: PLC0415
        from .connectors import parse_calendar_feed_spec  # noqa: PLC0415

        accounts = self.pg.list_calendar_accounts(include_secrets=False) if hasattr(self.pg, "list_calendar_accounts") else []
        calendars = self.pg.list_calendar_sources(enabled_only=False, include_vaults=True) if hasattr(self.pg, "list_calendar_sources") else []
        existing_ics_urls = {str(c.get("ics_url") or "").strip() for c in calendars if c.get("source_type") == "ics"}

        env_raw = self.env_mgr._read_raw_map().get("ALFRED_CALENDAR_ICS_URLS", os.environ.get("ALFRED_CALENDAR_ICS_URLS", ""))
        legacy_ics: list[dict[str, Any]] = []
        for spec in (env_raw or "").split(","):
            s = spec.strip()
            if not s:
                continue
            url, owner, scope, is_wb = parse_calendar_feed_spec(s)
            if url and url not in existing_ics_urls:
                legacy_ics.append({"raw": s, "url": url, "owner": owner, "scope": scope, "is_work_busy": bool(is_wb)})

        rw_cnt = sum(1 for c in calendars if c.get("enabled") and c.get("source_type") == "google" and c.get("access_mode") == "read_write")
        google_cnt = sum(1 for c in calendars if c.get("source_type") == "google")
        ics_cnt = sum(1 for c in calendars if c.get("source_type") == "ics") + len(legacy_ics)
        conn_acc = sum(1 for a in accounts if a.get("status") == "connected")
        origin = (request_origin or "").rstrip("/")
        suggested_cb = f"{origin}/api/calendars/google/oauth/callback" if origin else DEFAULT_OAUTH_REDIRECT_URI
        return {
            "accounts": accounts,
            "calendars": calendars,
            "legacy_ics_feeds": legacy_ics,
            "category_labels": CALENDAR_CATEGORY_LABELS,
            "oauth_callback_url": suggested_cb,
            "oauth_localhost_callback_url": DEFAULT_OAUTH_REDIRECT_URI,
            "stats": {
                "total": len(calendars) + len(legacy_ics),
                "google_count": google_cnt,
                "ics_count": ics_cnt,
                "rw_count": rw_cnt,
                "accounts_total": len(accounts),
                "accounts_connected": conn_acc,
            },
            "debug_mode": bool(self.debug_mode),
        }

    def save_calendar_source(self, body: Mapping[str, Any]) -> dict[str, Any]:
        cid_raw = body.get("calendar_id")
        cid = int(cid_raw) if cid_raw not in (None, "", 0, "0") else None
        acc_raw = body.get("account_id")
        acc_id = int(acc_raw) if acc_raw not in (None, "", 0, "0") else None
        saved = self.pg.upsert_calendar_source(
            calendar_id=cid,
            name=str(body.get("name") or "").strip(),
            source_type=str(body.get("source_type") or "ics").strip().lower(),
            category=str(body.get("category") or "shared").strip().lower(),
            owner_id=str(body.get("owner_id") or "household").strip().lower(),
            scope=str(body.get("scope") or "").strip(),
            access_mode=str(body.get("access_mode") or "read_only").strip().lower(),
            is_work_busy=bool(body.get("is_work_busy", False)),
            is_default_write=bool(body.get("is_default_write", False)),
            enabled=bool(body.get("enabled", True)),
            color=str(body.get("color") or "#3b82f6").strip(),
            ics_url=(
                ("https://" + str(body.get("ics_url") or "").strip()[9:])
                if str(body.get("ics_url") or "").strip().lower().startswith("webcal://")
                else str(body.get("ics_url") or "").strip()
            ),
            account_id=acc_id,
            google_calendar_id=str(body.get("google_calendar_id") or "").strip(),
            timezone=str(body.get("timezone") or "Europe/Warsaw").strip(),
        )
        self._invalidate_calendar_caches()
        return {"ok": True, "calendar": saved}

    def delete_calendar_source(self, calendar_id: int) -> dict[str, Any]:
        res = self.pg.delete_calendar_source(int(calendar_id))
        self._invalidate_calendar_caches()
        return res

    def test_calendar_source(self, body: Mapping[str, Any]) -> dict[str, Any]:
        from .connectors import _fetch_ics_text, explain_ics_fetch_error, normalize_ics_url, parse_ics_events  # noqa: PLC0415

        t0 = time.monotonic()
        cal = self._refresh_calendar_connector()
        cid_raw = body.get("calendar_id")
        if cid_raw not in (None, "", 0, "0"):
            cid = int(cid_raw)
            src = self.pg.get_calendar_source(cid)
            if src is None:
                raise ValueError(f"Nie znaleziono kalendarza #{cid}")
            events = cal.upcoming_events(days=30, calendar_ids=[cid], include_vaults=True)
            refreshed = self.pg.get_calendar_source(cid) or src
            last_err = str(refreshed.get("last_error") or "").strip()
            if last_err:
                raise ValueError(last_err)
            return {
                "ok": True,
                "calendar_id": cid,
                "name": src["name"],
                "source_type": src["source_type"],
                "access_mode": src["access_mode"],
                "upcoming_count": len(events),
                "latency_ms": round((time.monotonic() - t0) * 1000, 1),
                "preview": [
                    {
                        "title": e.summary,
                        "start": e.start.isoformat(),
                        "location": e.location,
                        "all_day": bool(e.all_day),
                    }
                    for e in events[:8]
                ],
            }
        ics_url = normalize_ics_url(str(body.get("ics_url") or ""))
        if not (ics_url.startswith("http://") or ics_url.startswith("https://")):
            raise ValueError("Podaj poprawny URL .ics (http://, https:// lub webcal://)")
        try:
            raw_text = _fetch_ics_text(ics_url, timeout=12)
        except Exception as exc:
            raise ValueError(explain_ics_fetch_error(ics_url, exc)) from None
        now_naive = dt.datetime.now()
        events = parse_ics_events(
            raw_text,
            is_work_busy=bool(body.get("is_work_busy", False)),
            window_start=now_naive - dt.timedelta(hours=2),
            window_end=now_naive + dt.timedelta(days=30),
        )
        upcoming = [e for e in events if e.start >= now_naive - dt.timedelta(hours=2)]
        return {
            "ok": True,
            "source_type": "ics",
            "total_parsed": len(events),
            "upcoming_count": len(upcoming),
            "latency_ms": round((time.monotonic() - t0) * 1000, 1),
            "preview": [
                {"title": e.summary, "start": e.start.isoformat(), "location": e.location, "all_day": bool(e.all_day)}
                for e in upcoming[:8]
            ],
        }

    def init_google_oauth_account(self, body: Mapping[str, Any], *, request_origin: str = "") -> dict[str, Any]:
        from .calendar_service import (  # noqa: PLC0415
            DEFAULT_OAUTH_REDIRECT_URI,
            build_google_oauth_url,
            parse_google_oauth_client_json,
        )

        raw_json = str(body.get("client_json") or "").strip()
        if raw_json:
            parsed = parse_google_oauth_client_json(raw_json)
            client_id = parsed["client_id"]
            client_secret = parsed["client_secret"]
            default_redir = parsed["redirect_uri"]
        else:
            client_id = str(body.get("client_id") or "").strip()
            client_secret = str(body.get("client_secret") or "").strip()
            default_redir = ""

        acc_raw = body.get("account_id")
        acc_id = int(acc_raw) if acc_raw not in (None, "", 0, "0") else None
        if acc_id is not None and (not client_id or not client_secret):
            prev = self.pg.get_calendar_account(acc_id, include_secrets=True)
            if prev:
                pcreds = prev.get("credentials") or {}
                client_id = client_id or str(pcreds.get("client_id") or "")
                client_secret = client_secret or str(pcreds.get("client_secret") or "")
                default_redir = default_redir or str(pcreds.get("redirect_uri") or "")

        if not client_id or not client_secret:
            raise ValueError("Podaj Client ID i Client Secret (lub wklej JSON klienta OAuth2 z Google Cloud Console)")

        redir_in = str(body.get("redirect_uri") or "").strip()
        origin_cb = f"{request_origin.rstrip('/')}/api/calendars/google/oauth/callback" if request_origin else ""
        redirect_uri = redir_in or default_redir or origin_cb or DEFAULT_OAUTH_REDIRECT_URI
        read_write = bool(body.get("read_write", True))
        label = str(body.get("label") or "").strip() or "Konto Google"
        owner_id = str(body.get("owner_id") or "household").strip().lower()

        acc = self.pg.upsert_calendar_account(
            account_id=acc_id,
            provider="google",
            auth_type="oauth2",
            label=label,
            owner_id=owner_id,
            credentials={
                "client_id": client_id,
                "client_secret": client_secret,
                "redirect_uri": redirect_uri,
                "read_write": read_write,
            },
            status="pending",
            last_error="",
        )
        state = f"alfred_gcal_{acc['account_id']}_{secrets.token_urlsafe(16)}"
        # Prune old states (>30 min)
        now_m = time.monotonic()
        self._google_oauth_states = {
            k: v for k, v in self._google_oauth_states.items() if (now_m - float(v.get("created_m") or 0)) < 1800
        }
        self._google_oauth_states[state] = {
            "account_id": acc["account_id"],
            "redirect_uri": redirect_uri,
            "created_m": now_m,
        }
        auth_url = build_google_oauth_url(
            client_id=client_id,
            redirect_uri=redirect_uri,
            state=state,
            read_write=read_write,
        )
        return {
            "ok": True,
            "account": acc,
            "auth_url": auth_url,
            "redirect_uri": redirect_uri,
            "state": state,
        }

    def complete_google_oauth_account(
        self,
        *,
        account_id: int | None = None,
        code_or_url: str = "",
        state: str = "",
    ) -> dict[str, Any]:
        eff_acc_id = int(account_id) if account_id not in (None, 0) else None
        override_redir = ""
        if state and state in self._google_oauth_states:
            st_meta = self._google_oauth_states.pop(state)
            eff_acc_id = eff_acc_id or int(st_meta["account_id"])
            override_redir = str(st_meta.get("redirect_uri") or "")
        if eff_acc_id is None:
            raise ValueError("Brak ID konta Google (lub wygasł token state) — rozpocznij autoryzację ponownie")

        acc_full = self.pg.get_calendar_account(eff_acc_id, include_secrets=True)
        if acc_full is None:
            raise ValueError(f"Nie znaleziono konta Google #{eff_acc_id}")
        creds = dict(acc_full.get("credentials") or {})
        cal = self._refresh_calendar_connector()
        gclient = cal._get_google_client()
        tokens = gclient.exchange_oauth_code(
            client_id=str(creds.get("client_id") or ""),
            client_secret=str(creds.get("client_secret") or ""),
            code=code_or_url,
            redirect_uri=override_redir or str(creds.get("redirect_uri") or ""),
        )
        acc = self.pg.update_calendar_account_tokens(eff_acc_id, credentials=tokens, status="connected", last_error="")
        remote_cals: list[dict[str, Any]] = []
        try:
            remote_cals = gclient.list_remote_calendars(self.pg, eff_acc_id)
            acc = self.pg.get_calendar_account(eff_acc_id, include_secrets=False) or acc
        except Exception as exc:
            log.warning("Post-OAuth remote calendar discovery failed for #%d: %s", eff_acc_id, exc)
        self._invalidate_calendar_caches()
        return {"ok": True, "account": acc, "remote_calendars": remote_cals}

    def save_google_service_account(self, body: Mapping[str, Any]) -> dict[str, Any]:
        from .calendar_service import parse_google_service_account_json  # noqa: PLC0415

        raw_json = str(body.get("service_account_json") or "").strip()
        parsed = parse_google_service_account_json(raw_json)
        read_write = bool(body.get("read_write", True))
        label = str(body.get("label") or "").strip() or f"Service Account ({parsed['client_email'].split('@')[0]})"
        owner_id = str(body.get("owner_id") or "household").strip().lower()
        acc_raw = body.get("account_id")
        acc_id = int(acc_raw) if acc_raw not in (None, "", 0, "0") else None

        acc = self.pg.upsert_calendar_account(
            account_id=acc_id,
            provider="google",
            auth_type="service_account",
            label=label,
            owner_id=owner_id,
            email=parsed["client_email"],
            credentials={**parsed, "read_write": read_write},
            status="pending",
            last_error="",
        )
        cal = self._refresh_calendar_connector()
        gclient = cal._get_google_client()
        # Verify key & mint initial token immediately
        tok = gclient.fetch_service_account_token(
            client_email=parsed["client_email"],
            private_key=parsed["private_key"],
            token_uri=parsed["token_uri"],
            read_write=read_write,
        )
        acc = self.pg.update_calendar_account_tokens(
            acc["account_id"],
            credentials=tok,
            email=parsed["client_email"],
            status="connected",
            last_error="",
        )
        remote_cals: list[dict[str, Any]] = []
        try:
            remote_cals = gclient.list_remote_calendars(self.pg, acc["account_id"])
        except Exception as exc:
            log.debug("Service Account calendarList discovery returned warning: %s", exc)
        self._invalidate_calendar_caches()
        return {
            "ok": True,
            "account": acc,
            "service_email": parsed["client_email"],
            "remote_calendars": remote_cals,
        }

    def discover_google_account_calendars(self, account_id: int) -> dict[str, Any]:
        cal = self._refresh_calendar_connector()
        gclient = cal._get_google_client()
        remote = gclient.list_remote_calendars(self.pg, int(account_id))
        attached = {
            str(c.get("google_calendar_id") or ""): c["calendar_id"]
            for c in self.pg.list_calendar_sources(enabled_only=False, include_vaults=True, source_type="google")
            if c.get("account_id") == int(account_id)
        }
        for rc in remote:
            rc["attached_calendar_id"] = attached.get(rc["google_calendar_id"])
        acc = self.pg.get_calendar_account(int(account_id), include_secrets=False)
        return {"ok": True, "account": acc, "remote_calendars": remote}

    def delete_google_account(self, account_id: int) -> dict[str, Any]:
        res = self.pg.delete_calendar_account(int(account_id))
        self._invalidate_calendar_caches()
        return res

    def list_calendar_events_api(
        self,
        *,
        days: int = 14,
        calendar_id: int | str | Sequence[int] | None = None,
    ) -> dict[str, Any]:
        cal = self._refresh_calendar_connector()
        cids: list[int] | None = None
        if isinstance(calendar_id, (list, tuple, set)):
            parsed = [int(x) for x in calendar_id if str(x).strip().isdigit() and int(x) > 0]
            cids = parsed or None
        elif isinstance(calendar_id, str):
            parsed = [int(x.strip()) for x in calendar_id.split(",") if x.strip().isdigit() and int(x.strip()) > 0]
            cids = parsed or None
        elif calendar_id not in (None, 0):
            cids = [int(calendar_id)]
        now_ref = dt.datetime.now()
        events = cal.upcoming_events(
            now=now_ref,
            days=max(1, min(90, int(days or 14))),
            calendar_ids=cids,
            include_vaults=bool(self.debug_mode),
        )
        items: list[dict[str, Any]] = []
        for ev in events:
            est = self.travel.estimate(ev.location, description=ev.description)
            timing = describe_event_timing(ev.start, ev.end, all_day=bool(ev.all_day), now=now_ref)
            items.append(
                {
                    "uid": ev.uid,
                    "google_event_id": ev.google_event_id,
                    "html_link": ev.html_link,
                    "title": ev.summary,
                    "start": ev.start.isoformat(),
                    "end": ev.end.isoformat() if ev.end else None,
                    "all_day": bool(ev.all_day),
                    **timing,
                    "location": ev.location,
                    "description": ev.description,
                    "owner": ev.owner,
                    "scope": ev.scope,
                    "concerns": list(getattr(ev, "concerns", ()) or ()),
                    "concerns_label": str(getattr(ev, "concerns_label", "") or ""),
                    "concerns_method": str(getattr(ev, "concerns_method", "") or ""),
                    "concerns_confidence": float(getattr(ev, "concerns_confidence", 0.0) or 0.0),
                    "concerns_reason": str(getattr(ev, "concerns_reason", "") or ""),
                    "clean_summary": str(getattr(ev, "clean_summary", "") or ev.summary),
                    "is_work_busy": bool(ev.is_work_busy),
                    "calendar_id": ev.calendar_id,
                    "calendar_name": ev.calendar_name,
                    "category": ev.category,
                    "source_type": ev.source_type,
                    "color": ev.color,
                    "travel_label": "cały dzień" if ev.all_day else est.label,
                    "travel_minutes": 0 if ev.all_day else est.minutes,
                }
            )
        items.sort(key=lambda x: (int(x.get("bucket_order", 99)), x["start"]))
        return {"ok": True, "days": int(days), "count": len(items), "events": items}

    def create_calendar_event_api(self, body: Mapping[str, Any]) -> dict[str, Any]:
        cal = self._refresh_calendar_connector()
        hh = self.get_household()
        cid_raw = body.get("calendar_id")
        cid = int(cid_raw) if cid_raw not in (None, "", 0, "0") else None
        req_id = str(body.get("requester_id") or hh.primary_adult_id).strip().lower()
        allowed = hh.valid_scopes if self.debug_mode else ("HOUSEHOLD", f"PRIVATE:{req_id}")
        raw_att = body.get("attendees")
        att_list = (
            [str(x).strip() for x in raw_att if str(x).strip()]
            if isinstance(raw_att, list)
            else [x.strip() for x in str(raw_att or "").split(",") if x.strip()]
        )
        created = cal.create_event(
            title=str(body.get("title") or "").strip(),
            start=str(body.get("start") or "").strip(),
            end=str(body.get("end") or "").strip() or None,
            duration_minutes=int(body.get("duration_minutes") or 60),
            location=str(body.get("location") or "").strip(),
            description=str(body.get("description") or "").strip(),
            all_day=bool(body.get("all_day", False)),
            attendees=att_list,
            calendar_id=cid,
            target_calendar=str(body.get("target_calendar") or body.get("calendar") or "").strip(),
            requester_id=req_id,
            allowed_scopes=allowed,
        )
        self._invalidate_calendar_caches()
        return created

    def delete_calendar_event_api(self, body: Mapping[str, Any]) -> dict[str, Any]:
        cal = self._refresh_calendar_connector()
        hh = self.get_household()
        cid = int(body.get("calendar_id") or 0)
        gev_id = str(body.get("google_event_id") or "").strip()
        req_id = str(body.get("requester_id") or hh.primary_adult_id).strip().lower()
        allowed = hh.valid_scopes if self.debug_mode else ("HOUSEHOLD", f"PRIVATE:{req_id}")
        res = cal.delete_event(calendar_id=cid, google_event_id=gev_id, allowed_scopes=allowed)
        self._invalidate_calendar_caches()
        return res

    def simulate_or_send_proactive_test(self, body: dict[str, Any]) -> dict[str, Any]:
        self._ensure_proactive_tts()
        self.travel.reload_from_env()
        self._refresh_proactive_signal_connector()

        title = str(body.get("title") or "Wizyta u dentysty").strip()
        location = str(body.get("location") or "").strip()
        details = str(body.get("details") or "").strip()
        start_in = max(1, min(int(body.get("start_in_minutes") or 30), 1440))
        manual_travel = body.get("travel_minutes")
        manual_travel_int = int(manual_travel) if manual_travel not in (None, "") else None
        recipient = str(body.get("recipient") or "household").strip().lower()
        scope = str(body.get("scope") or "HOUSEHOLD").strip()
        flags = [str(f).strip().upper() for f in (body.get("flags") or []) if str(f).strip()]
        severity = str(body.get("severity") or "urgent").strip().lower()
        stage = str(body.get("stage") or "leave_now").strip().lower()
        dry_run = bool(body.get("dry_run", True))

        now_dt = dt.datetime.now()
        start_dt = now_dt + dt.timedelta(minutes=start_in)
        est = self.travel.estimate(location, manual_minutes=manual_travel_int)

        raw_hm = str(body.get("house_mode") or "LIVE").strip().upper()
        privacy_override: PrivacyState | None = None
        if raw_hm != "LIVE":
            hh = self.get_household()
            solo_owner = parse_solo_mode_owner(raw_hm)
            try:
                hm = HouseMode(raw_hm)
            except ValueError:
                hm = HouseMode.SOLO if solo_owner else HouseMode.FAMILY
            adults_fs = frozenset(hh.adult_ids)
            children_fs = frozenset(hh.child_ids or ("child",))
            present_map = {
                HouseMode.EMPTY: frozenset(),
                HouseMode.FAMILY: adults_fs,
                HouseMode.RELATIVES: adults_fs | {"relative_1"},
                HouseMode.CARETAKER: children_fs | {"caretaker_1"},
                HouseMode.GUESTS: adults_fs | {"guest_1"},
                HouseMode.STRANGERS: frozenset({"stranger_1"}),
            }
            present_ids = frozenset({solo_owner}) if solo_owner else present_map.get(hm, frozenset())
            privacy_override = PrivacyState(
                mode=hm,
                present_ids=present_ids,
                children_present=bool(body.get("children_present", False)),
                remote_audience=bool(body.get("remote_audience", False)),
                private_mode=bool(body.get("private_mode", False)),
                solo_owner_id=solo_owner,
            )

        raw_ha_mode = str(body.get("ha_house_mode") or "LIVE").strip().lower()
        ha_override = None if raw_ha_mode == "live" else raw_ha_mode

        alert = self.proactive_monitor.build_meeting_alert(
            title=title,
            start=start_dt,
            location=location,
            travel_est=est,
            stage=stage if stage in ("prep", "leave_now", "starting_soon") else "leave_now",
            recipient=recipient,
            scope=scope,
            source="manual_test",
            dedup_key="",
            details=details,
            flags=flags,
            severity=severity,
        )
        res = self.proactive_broker.dispatch(
            alert,
            now=now_dt,
            privacy_override=privacy_override,
            ha_house_mode_override=ha_override,
            dry_run=dry_run,
            ignore_dedup=True,
        )
        out: dict[str, Any] = {
            "dry_run": dry_run,
            "travel": {
                "minutes": est.minutes,
                "buffer_minutes": est.buffer_minutes,
                "total_lead_minutes": est.total_lead_minutes,
                "source": est.source,
                "is_online": est.is_online,
                "label": est.label,
            },
            "spoken_text": alert.spoken_text,
            "signal_text": alert.signal_text,
            "delivery": res.to_dict(),
        }
        if res.spoken_audio is not None and res.voice_sent:
            try:
                out["audio_wav_b64"] = base64.b64encode(res.spoken_audio.to_wav_bytes()).decode("ascii")
            except Exception:
                pass
        return out

    def probe_llms(self, *, containers: list[dict[str, Any]] | None = None) -> dict[str, dict[str, Any]]:
        from concurrent.futures import ThreadPoolExecutor  # noqa: PLC0415

        targets = {
            "bocian": self.llm.urls["continuous"],
            "gemma": self.llm.urls["night"],
            "qwen-flash": os.environ.get("QWEN_HEALTH_URL", "http://qwen-flash:8080"),
        }
        # Avoid 2.5s DNS timeout probing qwen-flash when Docker confirms its container is stopped (runs Sun 03:30)
        running_services: set[str] | None = None
        if containers:
            running_services = {
                str(c.get("service") or "").strip().lower()
                for c in containers
                if str(c.get("state") or "").strip().lower() == "running"
            }

        def _probe_one(name: str, base: str) -> tuple[str, dict[str, Any]]:
            if name == "qwen-flash" and running_services is not None and "qwen-flash" not in running_services:
                return name, {"ok": False, "status": "stopped", "error": "wyłączony (harmonogram ndz 03:30)"}

            def _probe_props_fallback() -> dict[str, Any] | None:
                """ik_llama.cpp /health blocks during prompt prefill (llama_decode on -np 1),
                while /props answers in ~1-2 ms once weights are loaded."""
                tp = time.monotonic()
                try:
                    preq = urllib.request.Request(f"{base.rstrip('/')}/props", method="GET")
                    with urllib.request.urlopen(preq, timeout=0.8, context=self.llm._ssl_context(base)) as pr:
                        pbody = json.loads(pr.read().decode("utf-8"))
                        total_slots = int(pbody.get("total_slots") or 0)
                        if pr.status == 200 and (total_slots > 0 or pbody.get("model_alias")):
                            return {
                                "ok": True,
                                "busy": True,
                                "status": "processing",
                                "slots_idle": 0,
                                "slots_processing": max(1, total_slots),
                                "model_alias": pbody.get("model_alias"),
                                "latency_ms": round((time.monotonic() - tp) * 1000, 1),
                            }
                except urllib.error.HTTPError as pexc:
                    try:
                        pbody = json.loads(pexc.read().decode("utf-8"))
                        raw_msg = f"{pbody.get('status') or ''} {pbody.get('error') or ''}".lower()
                        if "loading" in raw_msg:
                            return {
                                "ok": False,
                                "loading": True,
                                "status": "loading model",
                                "error": "ładowanie modelu do RAM",
                            }
                    except Exception:
                        pass
                except Exception:
                    pass
                return None

            t0 = time.monotonic()
            try:
                req = urllib.request.Request(f"{base.rstrip('/')}/health", method="GET")
                with urllib.request.urlopen(req, timeout=0.35, context=self.llm._ssl_context(base)) as r:
                    body = json.loads(r.read().decode("utf-8"))
                    st_str = str(body.get("status") or "").lower()
                    slots_proc = int(body.get("slots_processing") or 0)
                    slots_idle = body.get("slots_idle")
                    is_busy = st_str == "no slot available" or (slots_proc > 0 and slots_idle == 0)
                    is_ok = r.status == 200 and (st_str == "ok" or is_busy)
                    return name, {
                        "ok": is_ok,
                        "busy": bool(is_busy),
                        "latency_ms": round((time.monotonic() - t0) * 1000, 1),
                        **body,
                    }
            except urllib.error.HTTPError as exc:
                try:
                    body = json.loads(exc.read().decode("utf-8"))
                    st_str = str(body.get("status") or "").lower()
                    err_str = str(body.get("error") or "").lower()
                    if st_str == "no slot available" or int(body.get("slots_processing") or 0) > 0:
                        return name, {
                            "ok": True,
                            "busy": True,
                            "latency_ms": round((time.monotonic() - t0) * 1000, 1),
                            **body,
                        }
                    if "loading" in st_str or "loading" in err_str:
                        return name, {
                            "ok": False,
                            "loading": True,
                            "status": "loading model",
                            "error": "ładowanie modelu do RAM",
                        }
                except Exception:
                    pass
                return name, {"ok": False, "error": str(exc)[:120]}
            except Exception as exc:
                is_timeout = isinstance(exc, (TimeoutError, socket.timeout)) or (
                    isinstance(exc, urllib.error.URLError)
                    and (
                        isinstance(exc.reason, (TimeoutError, socket.timeout))
                        or "timed out" in str(exc.reason).lower()
                    )
                ) or "timed out" in str(exc).lower()
                if is_timeout:
                    fb = _probe_props_fallback()
                    if fb is not None:
                        return name, fb
                return name, {"ok": False, "error": str(exc)[:120]}

        res: dict[str, dict[str, Any]] = {}
        with ThreadPoolExecutor(max_workers=len(targets)) as pool:
            futs = [pool.submit(_probe_one, name, base) for name, base in targets.items()]
            for fut in futs:
                k, v = fut.result()
                res[k] = v
        return res

    def probe_llm_slots(
        self,
        *,
        llms: dict[str, Any] | None = None,
        containers: list[dict[str, Any]] | None = None,
        force: bool = False,
    ) -> list[dict[str, Any]]:
        """Probe live per-slot telemetry from llama.cpp `/slots` for Bocian, Gemma, and Qwen (cached 2.5s)."""
        from concurrent.futures import ThreadPoolExecutor  # noqa: PLC0415

        now_m = time.monotonic()
        cached = getattr(self, "_llm_slots_cache", None)
        if not force and cached is not None and (now_m - float(cached[0])) < 2.5:
            return [dict(m, slots=[dict(s) for s in (m.get("slots") or [])]) for m in cached[1]]

        # Avoid blocking DNS lookup on stopped qwen-flash when container list wasn't provided
        running_services: set[str] | None = None
        if containers:
            running_services = {
                str(c.get("service") or "").strip().lower()
                for c in containers
                if str(c.get("state") or "").strip().lower() == "running"
            }

        specs = [
            {
                "key": "bocian",
                "name": "Bocian-S-1.01",
                "role": "Ścieżka krytyczna (Głos / Czat / HA)",
                "numa": "NUMA 1 • 14 rdzeni (24–37)",
                "url": self.llm.urls["continuous"],
                "default_slots": 2,
                "default_ctx": 32768,
                "kind": "llm",
            },
            {
                "key": "gemma",
                "name": "Gemma-4-12B",
                "role": "Tło (Dreaming / L2→L3 / Sentyment / Paragony)",
                "numa": "NUMA 0 • 5 rdzeni (0–4)",
                "url": self.llm.urls["night"],
                "default_slots": 1,
                "default_ctx": 16384,
                "kind": "llm",
            },
            {
                "key": "qwen-flash",
                "name": "Qwen3.8-Flash",
                "role": "Weekly 90 dni (ndz 03:30, on-demand)",
                "numa": "NUMA 0+1 • 14 rdzeni (swap)",
                "url": os.environ.get("QWEN_HEALTH_URL", "http://qwen-flash:8080"),
                "default_slots": 1,
                "default_ctx": 32768,
                "kind": "llm",
            },
        ]

        if not hasattr(self, "_slot_tok_samples"):
            self._slot_tok_samples: dict[tuple[str, int], tuple[float, Any, int]] = {}
        if not hasattr(self, "_slot_tok_lock"):
            self._slot_tok_lock = threading.Lock()

        def _parse_slot_item(model_key: str, idx: int, raw: dict[str, Any], def_ctx: int) -> dict[str, Any]:
            sid = int(raw.get("id", idx))
            raw_state = int(raw.get("state") or 0)
            is_busy = bool(raw.get("is_processing")) or raw_state != 0
            n_ctx = int(raw.get("n_ctx") or def_ctx)
            task_id = raw.get("id_task")
            max_tokens = int(raw.get("max_tokens") or 0)
            nxt = raw.get("next_token") if isinstance(raw.get("next_token"), dict) else {}
            n_decoded = int(nxt.get("n_decoded") or 0) if nxt else 0
            n_remain = int(nxt.get("n_remain") or 0) if nxt else 0
            # Fallback for newer llama.cpp where next_token is a list
            if isinstance(raw.get("next_token"), list) and raw["next_token"]:
                nt0 = raw["next_token"][0]
                if isinstance(nt0, dict):
                    n_decoded = int(nt0.get("n_decoded") or 0)
                    n_remain = int(nt0.get("n_remain") or 0)

            tok_s: float | None = None
            timings = raw.get("timings") if isinstance(raw.get("timings"), dict) else {}
            if timings.get("predicted_per_second"):
                try:
                    tok_s = round(float(timings["predicted_per_second"]), 1)
                except (TypeError, ValueError):
                    tok_s = None

            # Estimate live tok/s from delta n_decoded across polls for the same active task_id
            if is_busy and task_id is not None and n_decoded > 0:
                sample_key = (model_key, sid)
                ts_now = time.monotonic()
                with self._slot_tok_lock:
                    prev = self._slot_tok_samples.get(sample_key)
                    if prev is not None:
                        p_ts, p_task, p_dec = prev
                        dt_s = ts_now - p_ts
                        if p_task == task_id and n_decoded > p_dec and dt_s >= 0.35:
                            if tok_s is None:
                                tok_s = round((n_decoded - p_dec) / dt_s, 1)
                            self._slot_tok_samples[sample_key] = (ts_now, task_id, n_decoded)
                        elif p_task != task_id:
                            self._slot_tok_samples[sample_key] = (ts_now, task_id, n_decoded)
                    else:
                        self._slot_tok_samples[sample_key] = (ts_now, task_id, n_decoded)
            elif not is_busy:
                with self._slot_tok_lock:
                    self._slot_tok_samples.pop((model_key, sid), None)

            slot_pct: float | None = None
            if is_busy and max_tokens > 0 and n_decoded > 0:
                slot_pct = round(min(100.0, (100.0 * n_decoded) / max_tokens), 1)
            elif is_busy and n_decoded > 0 and n_remain > 0:
                slot_pct = round(min(100.0, (100.0 * n_decoded) / (n_decoded + n_remain)), 1)

            state_lbl = "processing" if is_busy else "idle"
            if is_busy and n_decoded == 0:
                state_lbl = "prefill"

            return {
                "id": sid,
                "busy": is_busy,
                "state": state_lbl,
                "n_ctx": n_ctx,
                "task_id": task_id if is_busy else None,
                "n_decoded": n_decoded if is_busy else 0,
                "n_remain": n_remain if is_busy else 0,
                "max_tokens": max_tokens if (is_busy and max_tokens > 0) else None,
                "progress_pct": slot_pct,
                "tok_s": tok_s,
            }

        def _probe_spec(sp: dict[str, Any]) -> dict[str, Any]:
            key = sp["key"]
            base = str(sp["url"] or "").rstrip("/")
            def_slots = int(sp["default_slots"])
            def_ctx = int(sp["default_ctx"])
            llm_info = (llms or {}).get(key) if isinstance(llms, dict) else None

            if isinstance(llm_info, dict) and llm_info.get("status") == "stopped":
                return {
                    **{k: sp[k] for k in ("key", "name", "role", "numa", "kind")},
                    "status": "stopped",
                    "online": False,
                    "busy": False,
                    "slots_total": def_slots,
                    "slots_busy": 0,
                    "slots_free": 0,
                    "n_ctx": def_ctx,
                    "note": llm_info.get("error") or "wyłączony (on-demand)",
                    "slots": [{"id": i, "busy": False, "state": "offline", "n_ctx": def_ctx} for i in range(def_slots)],
                }

            if key == "qwen-flash" and running_services is not None and "qwen-flash" not in running_services:
                return {
                    **{k: sp[k] for k in ("key", "name", "role", "numa", "kind")},
                    "status": "stopped",
                    "online": False,
                    "busy": False,
                    "slots_total": def_slots,
                    "slots_busy": 0,
                    "slots_free": 0,
                    "n_ctx": def_ctx,
                    "note": "wyłączony (harmonogram ndz 03:30)",
                    "slots": [{"id": i, "busy": False, "state": "offline", "n_ctx": def_ctx} for i in range(def_slots)],
                }

            if isinstance(llm_info, dict) and llm_info.get("loading"):
                return {
                    **{k: sp[k] for k in ("key", "name", "role", "numa", "kind")},
                    "status": "loading",
                    "online": False,
                    "busy": True,
                    "slots_total": def_slots,
                    "slots_busy": 0,
                    "slots_free": 0,
                    "n_ctx": def_ctx,
                    "note": llm_info.get("error") or "ładowanie modelu do RAM",
                    "slots": [{"id": i, "busy": False, "state": "loading", "n_ctx": def_ctx} for i in range(def_slots)],
                }

            # Skip probing qwen-flash if llm_info already proved it unreachable/stopped to avoid DNS delay
            if key == "qwen-flash" and isinstance(llm_info, dict) and not llm_info.get("ok"):
                return {
                    **{k: sp[k] for k in ("key", "name", "role", "numa", "kind")},
                    "status": "stopped",
                    "online": False,
                    "busy": False,
                    "slots_total": def_slots,
                    "slots_busy": 0,
                    "slots_free": 0,
                    "n_ctx": def_ctx,
                    "note": llm_info.get("error") or "wyłączony (harmonogram ndz 03:30)",
                    "slots": [{"id": i, "busy": False, "state": "offline", "n_ctx": def_ctx} for i in range(def_slots)],
                }

            try:
                req = urllib.request.Request(f"{base}/slots", method="GET")
                with urllib.request.urlopen(req, timeout=0.75, context=self.llm._ssl_context(base)) as r:
                    raw_slots = json.loads(r.read().decode("utf-8"))
                if isinstance(raw_slots, list) and raw_slots:
                    parsed = [_parse_slot_item(key, i, s, def_ctx) for i, s in enumerate(raw_slots) if isinstance(s, dict)]
                    tot = len(parsed)
                    bsy = sum(1 for s in parsed if s["busy"])
                    fre = max(0, tot - bsy)
                    max_ctx = max((int(s.get("n_ctx") or def_ctx) for s in parsed), default=def_ctx)
                    tok_rates = [float(s["tok_s"]) for s in parsed if s.get("tok_s")]
                    return {
                        **{k: sp[k] for k in ("key", "name", "role", "numa", "kind")},
                        "status": "processing" if bsy > 0 else "ok",
                        "online": True,
                        "busy": bsy > 0,
                        "slots_total": tot,
                        "slots_busy": bsy,
                        "slots_free": fre,
                        "n_ctx": max_ctx,
                        "tok_s": round(sum(tok_rates), 1) if tok_rates else None,
                        "note": "",
                        "slots": parsed,
                    }
            except Exception as exc:
                # ik_llama.cpp on -np 1 can stall /slots briefly during heavy prompt prefill; fall back to /health snapshot
                is_timeout = "timed out" in str(exc).lower() or isinstance(exc, (TimeoutError, socket.timeout))
                if isinstance(llm_info, dict) and (llm_info.get("ok") or llm_info.get("busy") or is_timeout):
                    tot = max(
                        def_slots,
                        int(llm_info.get("slots_processing") or 0) + int(llm_info.get("slots_idle") or 0),
                    )
                    bsy = max(1 if (is_timeout or llm_info.get("busy")) else 0, int(llm_info.get("slots_processing") or 0))
                    bsy = min(tot, bsy)
                    fre = max(0, tot - bsy)
                    synth_slots = [
                        {
                            "id": i,
                            "busy": i < bsy,
                            "state": "prefill" if i < bsy else "idle",
                            "n_ctx": def_ctx,
                            "note": "prefill / wnioskowanie" if i < bsy else "",
                        }
                        for i in range(tot)
                    ]
                    return {
                        **{k: sp[k] for k in ("key", "name", "role", "numa", "kind")},
                        "status": "processing" if bsy > 0 else "ok",
                        "online": True,
                        "busy": bsy > 0,
                        "slots_total": tot,
                        "slots_busy": bsy,
                        "slots_free": fre,
                        "n_ctx": def_ctx,
                        "note": "prefill (wysokie obciążenie)" if is_timeout else "",
                        "slots": synth_slots,
                    }
                return {
                    **{k: sp[k] for k in ("key", "name", "role", "numa", "kind")},
                    "status": "stopped" if key == "qwen-flash" else "offline",
                    "online": False,
                    "busy": False,
                    "slots_total": def_slots,
                    "slots_busy": 0,
                    "slots_free": 0,
                    "n_ctx": def_ctx,
                    "note": "wyłączony (harmonogram ndz 03:30)" if key == "qwen-flash" else str(exc)[:90],
                    "slots": [{"id": i, "busy": False, "state": "offline", "n_ctx": def_ctx} for i in range(def_slots)],
                }

            return {
                **{k: sp[k] for k in ("key", "name", "role", "numa", "kind")},
                "status": "offline",
                "online": False,
                "busy": False,
                "slots_total": def_slots,
                "slots_busy": 0,
                "slots_free": 0,
                "n_ctx": def_ctx,
                "note": "brak odpowiedzi /slots",
                "slots": [{"id": i, "busy": False, "state": "offline", "n_ctx": def_ctx} for i in range(def_slots)],
            }

        out: list[dict[str, Any]] = []
        with ThreadPoolExecutor(max_workers=len(specs)) as pool:
            futs = [pool.submit(_probe_spec, sp) for sp in specs]
            for fut in futs:
                out.append(fut.result())

        self._llm_slots_cache = (now_m, out)
        return [dict(m, slots=[dict(s) for s in (m.get("slots") or [])]) for m in out]

    def header_status(self) -> dict[str, Any]:
        """Ultra-fast topbar status payload (containers + parallel LLM health cached 12s; active_jobs ALWAYS fresh)."""
        now = time.monotonic()
        asset_ver = _static_asset_version()
        cached = getattr(self, "_header_status_cache", None)
        if cached is not None and (now - float(cached[0])) < 12.0:
            fresh_jobs = (
                self.ext.get_active_jobs(llms=cached[1].get("llms"))
                if hasattr(self, "ext")
                else {"count": 0, "items": [], "recent": []}
            )
            return {**cached[1], "asset_version": asset_ver, "active_jobs": fresh_jobs}
        containers = self.docker.list_alfred_containers()
        llms = self.probe_llms(containers=containers)
        up = sum(1 for c in containers if c.get("state") == "running")
        payload = {
            "timestamp": dt.datetime.now().astimezone().isoformat(),
            "debug_mode": self.debug_mode,
            "asset_version": asset_ver,
            "containers_running": up,
            "containers_total": len(containers),
            "llms": llms,
            "active_jobs": self.ext.get_active_jobs(llms=llms) if hasattr(self, "ext") else {"count": 0, "items": [], "recent": []},
            "sidebar_badges": (
                self.ext.get_sidebar_badges(containers=containers) if hasattr(self, "ext") else {}
            ),
        }
        self._header_status_cache = (now, payload)
        return payload

    def redis_stats(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "private_zones": sorted(self.privacy_store.list_private_zones()),
            "streams": {},
            "l1_ram_keys": 0,
            "l1_ram_memory_human": "?",
            "gemini_cooldowns": {},
        }
        try:
            r = self.privacy_store._r
            for skey in ("stream:l1_transcripts", "stream:wake_commands"):
                try:
                    out["streams"][skey] = int(r.xlen(skey))
                except Exception:
                    out["streams"][skey] = 0
            for ckey in r.keys("alfred:gemini:cooldown:*"):
                ttl = r.ttl(ckey)
                if ttl and ttl > 0:
                    model = ckey.split("alfred:gemini:cooldown:", 1)[1]
                    out["gemini_cooldowns"][model] = {"ttl_s": int(ttl), "reason": r.get(ckey) or ""}
        except Exception as exc:
            out["redis_error"] = str(exc)

        try:
            rl1 = self.redis_l1._r
            info = rl1.info("memory")
            out["l1_ram_memory_human"] = info.get("used_memory_human", "?")
            out["l1_ram_keys"] = int(rl1.dbsize())
        except Exception as exc:
            out["redis_l1_error"] = str(exc)
        return out

    def reset_gemini_cooldowns(self) -> int:
        cleared = 0
        try:
            r = self.privacy_store._r
            keys = list(r.keys("alfred:gemini:cooldown:*"))
            if keys:
                cleared = int(r.delete(*keys))
        except Exception as exc:
            log.warning("Redis cooldown clear failed: %s", exc)
        with self.gemini_router._lock:
            self.gemini_router._blocked_until.clear()
        return cleared

    def _resident_phones(self) -> dict[str, str]:
        raw = self.env_mgr._read_raw_map().get("ALFRED_RESIDENT_PHONES", os.environ.get("ALFRED_RESIDENT_PHONES", ""))
        merged = dict(parse_resident_phones(raw))
        if hasattr(self.pg, "load_persons"):
            try:
                reg = self.pg.load_persons()
                for owner in self.get_household().adult_ids:
                    p = reg.get(owner)
                    if p is not None and p.phone_number:
                        merged[owner] = p.phone_number
            except Exception:
                pass
        return merged

    def _split_csv_list(self, val: Any) -> tuple[str, ...]:
        if isinstance(val, list):
            return tuple(str(x).strip() for x in val if str(x).strip())
        if isinstance(val, str):
            return tuple(x.strip() for x in re.split(r"[\n,;]+", val) if x.strip())
        return ()

    def list_persons_overview(self) -> dict[str, Any]:
        rows = self.pg.list_persons_with_stats() if hasattr(self.pg, "list_persons_with_stats") else []
        with_phone = sum(1 for r in rows if r.get("phone_number"))
        with_msg = sum(1 for r in rows if (r.get("messenger_ids") or r.get("messenger_names")))
        mapped_msgs = sum(int((r.get("message_counts") or {}).get("total") or 0) for r in rows)
        return {
            "persons": rows,
            "summary": {
                "total": len(rows),
                "with_phone": with_phone,
                "with_messenger": with_msg,
                "mapped_messages": mapped_msgs,
            },
        }

    def save_person_from_payload(self, body: dict[str, Any]) -> dict[str, Any]:
        import unicodedata  # noqa: PLC0415

        display_name = str(body.get("display_name") or "").strip()
        if not display_name:
            raise ValueError("Imię / nazwa wyświetlana nie może być pusta")
        raw_pid = str(body.get("person_id") or "").strip().lower()
        if not raw_pid:
            folded = unicodedata.normalize("NFKD", display_name.lower().replace("ł", "l"))
            folded = "".join(ch for ch in folded if not unicodedata.combining(ch))
            raw_pid = re.sub(r"[^a-z0-9_]+", "_", folded).strip("_")[:40]
        if not raw_pid or not re.match(r"^[a-z0-9][a-z0-9_-]{0,47}$", raw_pid):
            raise ValueError("Nieprawidłowy identyfikator person_id (dozwolone: małe litery, cyfry, _ i -)")

        hh_adults = set(self.get_household().adult_ids)
        voice_access = str(body.get("voice_access") or ("full" if raw_pid in hh_adults else "none")).strip().lower()
        if raw_pid not in hh_adults and voice_access == "full":
            voice_access = "basic"
        relation = str(body.get("relation") or "znajomy").strip()
        gender = str(body.get("grammatical_gender") or "m").strip().lower()
        if gender not in ("m", "f"):
            gender = "m"
        addr_form = str(body.get("address_form") or "ty").strip().lower()
        if addr_form not in ("ty", "pan", "pani"):
            addr_form = "ty"

        name_forms_in = body.get("name_forms")
        name_forms: dict[str, str] = {}
        if isinstance(name_forms_in, dict):
            for k in ("D", "C", "B", "N", "Ms", "W"):
                v = str(name_forms_in.get(k) or "").strip()
                if v:
                    name_forms[k] = v

        prim_phone = normalize_phone(body.get("phone_number")) or None
        extra_phones = self._split_csv_list(body.get("phone_numbers"))
        wa_ids = self._split_csv_list(body.get("whatsapp_ids"))
        fb_ids = self._split_csv_list(body.get("messenger_ids"))
        fb_names = self._split_csv_list(body.get("messenger_names"))
        aliases = self._split_csv_list(body.get("aliases"))
        sig_id = str(body.get("signal_id") or "").strip() or prim_phone
        notify_svc = str(body.get("notify_service") or "").strip() or (f"signal:{raw_pid}" if raw_pid in hh_adults else None)

        prof = PersonProfile(
            person_id=raw_pid,
            display_name=display_name,
            voice_access=voice_access,  # type: ignore[arg-type]
            relation=relation,
            grammatical_gender=gender,  # type: ignore[arg-type]
            name_forms=name_forms,
            address_form=addr_form,  # type: ignore[arg-type]
            greet_by_name=bool(body.get("greet_by_name", True)),
            notify_service=notify_svc,
            phone_number=prim_phone,
            phone_numbers=extra_phones,
            signal_id=sig_id,
            whatsapp_ids=wa_ids,
            messenger_ids=fb_ids,
            messenger_names=fb_names,
            aliases=aliases,
            notes=str(body.get("notes") or "").strip()[:500],
        )
        self.pg.upsert_person(prof)
        try:
            self.hps.registry = self.pg.load_persons()
        except Exception:
            pass
        # Optional KG entity sync for person aliases (non-fatal)
        if bool(body.get("sync_kg", True)) and hasattr(self.pg, "upsert_kg_entity"):
            try:
                kg_aliases = list(dict.fromkeys([*prof.aliases, *prof.messenger_names]))
                self.pg.upsert_kg_entity(kind="person", name=prof.display_name, aliases=kg_aliases, scope="HOUSEHOLD")
            except Exception:
                pass
        remap_res = None
        if bool(body.get("remap_messages", True)) and hasattr(self.pg, "remap_archived_messages_to_persons"):
            try:
                remap_res = self.pg.remap_archived_messages_to_persons()
            except Exception as exc:
                log.debug("Auto remap after person save failed: %s", exc)
        scopes_res = None
        if bool(body.get("reclassify_scopes", raw_pid in hh_adults)) and hasattr(
            self.pg, "reclassify_archived_chat_scopes"
        ):
            try:
                scopes_res = self.pg.reclassify_archived_chat_scopes(self._resident_phones())
            except Exception as exc:
                log.debug("Auto scope reclassify after person save failed: %s", exc)
        return {"person": prof.to_dict(), "remap": remap_res, "scopes": scopes_res}

    def merge_persons(
        self,
        *,
        source_person_id: str,
        target_person_id: str,
        dry_run: bool = False,
        merge_voiceprints: bool = True,
        merge_kg: bool = True,
        remap_messages: bool = True,
    ) -> dict[str, Any]:
        """Manually merge `source_person_id` into `target_person_id` across PostgreSQL, KG, Redis L1, and Voiceprints."""
        src_id = (source_person_id or "").strip().lower()
        dst_id = (target_person_id or "").strip().lower()
        if not hasattr(self.pg, "merge_persons"):
            raise RuntimeError("Baza danych nie obsługuje scalania kontaktów")

        # Count voiceprint samples & profile presence for preview or actual merge
        samples_root = self._voiceprint_samples_root()
        src_wav_dir = (samples_root / src_id) if samples_root is not None else None
        dst_wav_dir = (samples_root / dst_id) if samples_root is not None else None
        src_wavs = sorted(src_wav_dir.glob("*.wav")) if (src_wav_dir is not None and src_wav_dir.is_dir()) else []
        dst_wavs = sorted(dst_wav_dir.glob("*.wav")) if (dst_wav_dir is not None and dst_wav_dir.is_dir()) else []

        sid = self._get_speaker_identifier() if hasattr(self, "_get_speaker_identifier") else None
        src_has_vp = bool(sid is not None and src_id in getattr(sid, "profiles", {}))
        dst_has_vp = bool(sid is not None and dst_id in getattr(sid, "profiles", {}))

        if dry_run:
            prev = self.pg.merge_persons(
                source_person_id=src_id,
                target_person_id=dst_id,
                dry_run=True,
                merge_kg=bool(merge_kg),
                allow_vaults=bool(self.debug_mode),
            )
            prev["counts"]["voiceprint_wavs_source"] = len(src_wavs)
            prev["counts"]["voiceprint_wavs_target"] = len(dst_wavs)
            prev["counts"]["voiceprint_profile_source"] = src_has_vp
            prev["counts"]["voiceprint_profile_target"] = dst_has_vp
            return prev

        with self._job_tracker().track(
            kind="persons_merge",
            label=f"Scalanie kontaktów ({src_id} → {dst_id})",
            detail="Przepinanie danych i identyfikatorów…",
            tab="persons",
            severity="blue",
        ) as jh:
            # Capture pre-merge Safety Undo snapshot so contact merges can be reverted in 1 click
            undo_snap_id = None
            if hasattr(self, "ext") and hasattr(self.ext, "save_safety_snapshot"):
                try:
                    reg_before = self.pg.load_persons()
                    p_src_b = reg_before.get(src_id)
                    p_dst_b = reg_before.get(dst_id)
                    moved_msg_ids: list[int] = []
                    if hasattr(self.pg, "_tx"):
                        with self.pg._tx() as _c:
                            _c.execute("SELECT msg_id FROM messages_archive WHERE sender_person_id = %s LIMIT 2000", (src_id,))
                            moved_msg_ids = [int(r[0]) for r in _c.fetchall()]
                    if p_src_b is not None and p_dst_b is not None:
                        undo_snap_id = self.ext.save_safety_snapshot(
                            kind="person_merge",
                            label=f"Scalenie kontaktu „{p_src_b.display_name}” → „{p_dst_b.display_name}”",
                            payload={
                                "source_person": p_src_b.to_dict(),
                                "target_person": p_dst_b.to_dict(),
                                "moved_msg_ids": moved_msg_ids,
                            },
                        ).get("snapshot_id")
                except Exception as exc:
                    log.debug("Safety snapshot before person merge skipped: %s", exc)
            res = self.pg.merge_persons(
                source_person_id=src_id,
                target_person_id=dst_id,
                dry_run=False,
                merge_kg=bool(merge_kg),
                allow_vaults=bool(self.debug_mode),
            )
            res["undo_snapshot_id"] = undo_snap_id

            # Transfer & rebuild local voiceprints (WAVs + centroid)
            vp_moved = 0
            vp_merged = False
            if merge_voiceprints and (src_wavs or src_has_vp):
                try:
                    if src_wavs and dst_wav_dir is not None:
                        dst_wav_dir.mkdir(parents=True, exist_ok=True)
                        for wf in src_wavs:
                            target_wf = dst_wav_dir / wf.name
                            if target_wf.exists():
                                target_wf = dst_wav_dir / f"{wf.stem}_{uuid.uuid4().hex[:4]}.wav"
                            target_wf.write_bytes(wf.read_bytes())
                            try:
                                os.chmod(target_wf, 0o600)
                            except OSError:
                                pass
                            # Copy companion JSON metadata if present
                            meta_src = wf.with_suffix(".json")
                            if meta_src.is_file():
                                meta_dst = target_wf.with_suffix(".json")
                                try:
                                    m_obj = json.loads(meta_src.read_text(encoding="utf-8"))
                                    if isinstance(m_obj, dict):
                                        m_obj["person_id"] = dst_id
                                        m_obj["merged_from_person_id"] = src_id
                                        meta_dst.write_text(json.dumps(m_obj, ensure_ascii=False), encoding="utf-8")
                                except Exception:
                                    pass
                            vp_moved += 1
                        shutil.rmtree(src_wav_dir, ignore_errors=True)
                    if sid is not None:
                        if dst_wav_dir is not None and dst_wav_dir.is_dir() and list(dst_wav_dir.glob("*.wav")):
                            pcms = [
                                decode_audio_bytes_to_pcm16(wf.read_bytes(), timeout_s=15.0)
                                for wf in sorted(dst_wav_dir.glob("*.wav"))
                            ]
                            sid.rebuild_profile_from_pcms(dst_id, [p for p in pcms if p])
                            vp_merged = True
                        elif src_has_vp:
                            src_vec = list(sid.profiles.get(src_id) or [])
                            src_w = int(getattr(sid, "sample_counts", {}).get(src_id, 1))
                            if src_vec:
                                sid.merge_embedding(dst_id, src_vec, weight=src_w)
                                vp_merged = True
                        if src_id in sid.profiles:
                            sid.profiles.pop(src_id, None)
                            if hasattr(sid, "sample_counts"):
                                sid.sample_counts.pop(src_id, None)
                            if hasattr(sid, "updated_at"):
                                sid.updated_at.pop(src_id, None)
                        if sid.profiles_path is not None:
                            sid.save_profiles()
                        self._bump_biometrics_version()
                except Exception as exc:
                    log.warning("Voiceprints merge %s -> %s skipped: %s", src_id, dst_id, exc)

            # Retroactive Redis L1 + biometrics inbox rewrite
            redis_l1_upd = 0
            if hasattr(self.redis_l1, "rename_speaker"):
                try:
                    redis_l1_upd = int(self.redis_l1.rename_speaker(src_id, dst_id))
                except Exception:
                    pass
            inbox_upd = 0
            if hasattr(self, "_rewrite_inbox_cluster_speaker"):
                try:
                    inbox_upd = int(self._rewrite_inbox_cluster_speaker(src_id, dst_id, mark_assigned=False))
                except Exception:
                    pass

            # Refresh in-memory person registry & optional archive remap / scope reclassify
            try:
                self.hps.registry = self.pg.load_persons()
            except Exception:
                pass
            remap_res = None
            if remap_messages and hasattr(self.pg, "remap_archived_messages_to_persons"):
                try:
                    remap_res = self.pg.remap_archived_messages_to_persons()
                except Exception as exc:
                    log.debug("Remap after person merge failed: %s", exc)
            scopes_res = None
            if dst_id in self.get_household().adult_ids and hasattr(self.pg, "reclassify_archived_chat_scopes"):
                try:
                    scopes_res = self.pg.reclassify_archived_chat_scopes(self._resident_phones())
                except Exception:
                    pass
            try:
                self.hot_cache.invalidate_all()
            except Exception:
                pass
            if hasattr(self, "ext"):
                self.ext._sidebar_badges_cache = None

            res["voiceprints"] = {"wavs_moved": vp_moved, "profile_merged": vp_merged}
            res["redis_l1_updated"] = redis_l1_upd
            res["biometrics_inbox_updated"] = inbox_upd
            res["remap"] = remap_res
            res["scopes"] = scopes_res
            jh.finish_detail = f"Scalono „{res.get('source_display_name')}” → „{res.get('target_display_name')}”"
            return res

    def overview(self) -> dict[str, Any]:
        from concurrent.futures import ThreadPoolExecutor  # noqa: PLC0415

        containers = self.docker.list_alfred_containers()
        with ThreadPoolExecutor(max_workers=5, thread_name_prefix="alfred-ov") as ex:
            f_persons = ex.submit(self.list_persons_overview)
            f_llms = ex.submit(self.probe_llms, containers=containers)
            f_redis = ex.submit(self.redis_stats)
            f_bridges = ex.submit(self.bridge_monitor.check_all)
            f_chat_apps = ex.submit(self.pg.admin_chat_apps_stats, include_vaults=self.debug_mode)
            persons_ov = f_persons.result()
            llms = f_llms.result()
            redis_st = f_redis.result()
            bridges_st = f_bridges.result()
            chat_apps_st = f_chat_apps.result()

        ts_iso = dt.datetime.now().astimezone().isoformat()
        up = sum(1 for c in containers if c.get("state") == "running")
        active_jobs = self.ext.get_active_jobs(llms=llms) if hasattr(self, "ext") else {"count": 0, "items": [], "recent": []}
        sidebar_badges = self.ext.get_sidebar_badges(containers=containers) if hasattr(self, "ext") else {}
        self._header_status_cache = (
            time.monotonic(),
            {
                "timestamp": ts_iso,
                "debug_mode": self.debug_mode,
                "asset_version": _static_asset_version(),
                "containers_running": up,
                "containers_total": len(containers),
                "llms": llms,
                "active_jobs": active_jobs,
                "sidebar_badges": sidebar_badges,
            },
        )
        return {
            "timestamp": ts_iso,
            "vaults_accessible": bool(self.debug_mode),
            "debug_mode": self.debug_mode,
            "household": self.get_household().to_api_dict(),
            "containers": containers,
            "llms": llms,
            "active_jobs": active_jobs,
            "sidebar_badges": sidebar_badges,
            "redis": redis_st,
            "gemini_router": {
                "api_key_set": bool(self.gemini.api_key),
                "voice_models": list(self.gemini_router.profiles.get("voice_fast", ())),
                "research_models": list(self.gemini_router.profiles.get("research", ())),
                "deep_models": list(self.gemini_router.profiles.get("deep_async", ())),
                "thinking_level": self.gemini.thinking_level,
                "search_enabled": bool(self.gemini.use_google_search),
            },
            "bridges": bridges_st,
            "chat_apps": chat_apps_st,
            "persons": {
                "summary": persons_ov["summary"],
                "items": [
                    {
                        "person_id": p["person_id"],
                        "display_name": p["display_name"],
                        "relation": p["relation"],
                        "has_phone": bool(p.get("phone_number")),
                        "has_messenger": bool(p.get("messenger_ids") or p.get("messenger_names")),
                        "msg_total": int((p.get("message_counts") or {}).get("total") or 0),
                    }
                    for p in persons_ov["persons"][:12]
                ],
            },
        }

    def fetch_archived_message_media(
        self,
        msg_id: int,
        *,
        thumbnail: bool = True,
        width: int = 320,
        height: int = 320,
    ) -> tuple[bytes, str]:
        """Vault-isolated media loader: checks persistent local disk (`/data/assets`) FIRST, downloading from Synapse at most once."""
        _SAFE_IMAGE_MIMES = frozenset({"image/jpeg", "image/png", "image/webp", "image/gif", "image/avif"})
        meta = self.pg.get_archived_message_media(int(msg_id), include_vaults=self.debug_mode)
        if meta is None or not meta.get("media_url"):
            raise FileNotFoundError(f"Brak zapisanego zdjęcia dla wiadomości #{msg_id}")
        raw_url = str(meta["media_url"]).strip()

        # 1. Persistent local:// asset (Signal receipts/photos, Messenger ZIP exports, migrated media)
        if raw_url.startswith(LOCAL_URI_PREFIX):
            asset = self.asset_store.resolve_asset(raw_url)
            if asset is None:
                raise FileNotFoundError(f"Brak lokalnego pliku zdjęcia dla wiadomości #{msg_id}")
            eff_mime = (asset.mime or meta.get("media_mime") or "image/jpeg").split(";", 1)[0].strip().lower()
            if eff_mime not in _SAFE_IMAGE_MIMES:
                raise PermissionError(f"Zablokowany typ MIME media: {eff_mime!r}")
            raw_bytes = asset.abs_path.read_bytes()
            if thumbnail:
                return self.asset_store.get_or_create_thumbnail(
                    raw_bytes, eff_mime, cache_key=asset.rel_path, width=width, height=height
                )
            return raw_bytes, eff_mime

        if not raw_url.startswith("mxc://"):
            raise FileNotFoundError(f"Nieobsługiwany adres media dla wiadomości #{msg_id}")

        # 2. Check persistent local cache by deterministic source_key(mxc_url) -> ZERO Synapse network traffic!
        cached = self.asset_store.find_by_source(raw_url, categories=("chats", "receipts", "media"))
        if cached is not None:
            eff_mime = (cached.mime or meta.get("media_mime") or "image/jpeg").split(";", 1)[0].strip().lower()
            if eff_mime not in _SAFE_IMAGE_MIMES:
                raise PermissionError(f"Zablokowany typ MIME media: {eff_mime!r}")
            raw_bytes = cached.abs_path.read_bytes()
            if thumbnail:
                return self.asset_store.get_or_create_thumbnail(
                    raw_bytes, eff_mime, cache_key=raw_url, width=width, height=height
                )
            return raw_bytes, eff_mime

        # 3. Cache miss -> download full photo ONCE from Synapse RO gateway, persist permanently to /data/assets!
        if self.matrix_ro_client is None:
            raise RuntimeError("Brak skonfigurowanego klienta MATRIX_RO_URL")
        accounts = parse_matrix_sync_accounts(os.environ.get("MATRIX_SYNC_ACCOUNTS", ""))
        if not accounts:
            raise RuntimeError("Brak tokenów MATRIX_SYNC_ACCOUNTS do odczytu mediów z Synapse")
        owner = str(meta.get("owner_user_id") or "przemek").strip().lower()
        ordered_tokens = [tok for u, tok in accounts if u.lower() == owner] + [
            tok for u, tok in accounts if u.lower() != owner
        ]
        last_exc: Exception | None = None
        for tok in ordered_tokens:
            try:
                data, mime = self.matrix_ro_client.download_mxc_media(
                    raw_url,
                    token=tok,
                    thumbnail=False,
                    max_bytes=12 * 1024 * 1024,
                )
                eff_mime = (mime or meta.get("media_mime") or "image/jpeg").split(";", 1)[0].strip().lower()
                if eff_mime not in _SAFE_IMAGE_MIMES:
                    stored_mime = str(meta.get("media_mime") or "").split(";", 1)[0].strip().lower()
                    if stored_mime in _SAFE_IMAGE_MIMES:
                        eff_mime = stored_mime
                    else:
                        raise PermissionError(f"Zablokowany typ MIME media: {eff_mime!r}")
                try:
                    self.asset_store.save_bytes(
                        data,
                        category="chats",
                        mime=eff_mime,
                        source_ref=raw_url,
                        metadata={
                            "msg_id": int(msg_id),
                            "platform": meta.get("platform"),
                            "chat_name": meta.get("chat_name"),
                        },
                    )
                except Exception as save_exc:
                    log.debug("Could not cache chat photo #%s locally: %s", msg_id, save_exc)
                if thumbnail:
                    return self.asset_store.get_or_create_thumbnail(
                        data, eff_mime, cache_key=raw_url, width=width, height=height
                    )
                return data, eff_mime
            except (PermissionError, FileNotFoundError):
                raise
            except Exception as exc:
                last_exc = exc
                if thumbnail:
                    # Graceful fallback to Synapse thumbnail if full download failed
                    try:
                        tdata, tmime = self.matrix_ro_client.download_mxc_media(
                            raw_url,
                            token=tok,
                            thumbnail=True,
                            width=width,
                            height=height,
                            max_bytes=4 * 1024 * 1024,
                        )
                        teff = (tmime or meta.get("media_mime") or "image/jpeg").split(";", 1)[0].strip().lower()
                        if teff in _SAFE_IMAGE_MIMES and tdata:
                            try:
                                self.asset_store.save_bytes(
                                    tdata,
                                    category="chats",
                                    mime=teff,
                                    source_ref=raw_url,
                                    metadata={"msg_id": int(msg_id), "fallback_thumbnail": True},
                                )
                            except Exception:
                                pass
                            return tdata, teff
                    except Exception:
                        pass
        if last_exc is not None:
            raise FileNotFoundError(f"Nie udało się pobrać zdjęcia z Synapse: {last_exc}") from last_exc
        raise FileNotFoundError(f"Brak dostępu do zdjęcia #{msg_id}")

    def get_assets_status(self) -> dict[str, Any]:
        """Return persistent local asset storage summary + count of archived chat photos cached vs pending."""
        summary = self.asset_store.summary()
        media_total = 0
        media_local_uri = 0
        media_cached = 0
        media_pending = 0
        if hasattr(self.pg, "_tx"):
            try:
                with self.pg._tx() as cur:
                    cur.execute(
                        """
                        SELECT DISTINCT media_url
                        FROM messages_archive
                        WHERE media_url IS NOT NULL AND media_url <> ''
                        """
                    )
                    urls = [str(r[0]).strip() for r in cur.fetchall() if r[0]]
                media_total = len(urls)
                for u in urls:
                    if u.startswith(LOCAL_URI_PREFIX):
                        media_local_uri += 1
                        if self.asset_store.resolve_asset(u) is not None:
                            media_cached += 1
                        else:
                            media_pending += 1
                    elif u.startswith("mxc://"):
                        if self.asset_store.find_by_source(u, categories=("chats", "receipts", "media")) is not None:
                            media_cached += 1
                        else:
                            media_pending += 1
            except Exception as exc:
                log.debug("Could not compute archived media cache coverage: %s", exc)
        return {
            **summary,
            "archived_media_unique": media_total,
            "archived_media_local_uri": media_local_uri,
            "archived_media_cached": media_cached,
            "archived_media_pending": media_pending,
            "receipts_recent": self.asset_store.list_receipts(limit=10),
        }

    def sync_missing_chat_assets(self, *, limit: int = 200) -> dict[str, Any]:
        """Download any uncached `mxc://` chat photos into `/data/assets/chats/` once so they survive container/bridge rebuilds."""
        lim = max(1, min(int(limit or 200), 2000))
        if self.matrix_ro_client is None:
            raise RuntimeError("Brak skonfigurowanego klienta MATRIX_RO_URL")
        accounts = parse_matrix_sync_accounts(os.environ.get("MATRIX_SYNC_ACCOUNTS", ""))
        if not accounts:
            raise RuntimeError("Brak tokenów MATRIX_SYNC_ACCOUNTS")

        rows: list[tuple[int, str, str, str, str, str]] = []
        with self.pg._tx() as cur:
            cur.execute(
                """
                SELECT DISTINCT ON (media_url)
                       msg_id, media_url, COALESCE(media_mime, 'image/jpeg'),
                       COALESCE(owner_user_id, 'przemek'), COALESCE(platform, ''), COALESCE(chat_name, '')
                FROM messages_archive
                WHERE media_url LIKE 'mxc://%%'
                ORDER BY media_url, sent_at DESC
                """
            )
            rows = [(int(r[0]), str(r[1]), str(r[2]), str(r[3]), str(r[4]), str(r[5])) for r in cur.fetchall()]

        already_cached = 0
        downloaded = 0
        failed = 0
        total_bytes = 0
        pending_rows: list[tuple[int, str, str, str, str, str]] = []
        for row in rows:
            if self.asset_store.find_by_source(row[1], categories=("chats", "receipts", "media")) is not None:
                already_cached += 1
            else:
                pending_rows.append(row)

        batch = pending_rows[:lim]
        with self._job_tracker().track(
            kind="assets_sync",
            label="Lokalne buforowanie zdjęć z czatów",
            detail=f"Do pobrania: {len(batch)} (już na dysku: {already_cached})",
            tab="system",
            subtab="config",
            severity="blue",
            model="Matrix / Dysk",
            model_key="cpu",
            done=0,
            total=len(batch),
            unit="zdjęć",
            stage="Buforowanie mediów",
        ) as jh:
            for idx, (mid, mxc_url, mime_hint, owner, platform, chat_name) in enumerate(batch, start=1):
                jh.check_cancelled()
                ordered_tokens = [tok for u, tok in accounts if u.lower() == owner.lower()] + [
                    tok for u, tok in accounts if u.lower() != owner.lower()
                ]
                ok = False
                for tok in ordered_tokens:
                    try:
                        data, dl_mime = self.matrix_ro_client.download_mxc_media(
                            mxc_url, token=tok, thumbnail=False, max_bytes=12 * 1024 * 1024
                        )
                        if not data:
                            continue
                        eff_mime = (dl_mime or mime_hint or "image/jpeg").split(";", 1)[0].strip().lower()
                        self.asset_store.save_bytes(
                            data,
                            category="chats",
                            mime=eff_mime,
                            source_ref=mxc_url,
                            metadata={"msg_id": mid, "platform": platform, "chat_name": chat_name},
                        )
                        downloaded += 1
                        total_bytes += len(data)
                        ok = True
                        break
                    except Exception:
                        continue
                if not ok:
                    failed += 1
                if idx % 5 == 0 or idx == len(batch):
                    jh.update(
                        detail=f"{idx}/{len(batch)} • zapisano: {downloaded}, błędów: {failed}",
                        done=idx,
                        total=len(batch),
                    )
            jh.finish_done = downloaded
            jh.finish_total = len(batch)
            jh.finish_unit = "zdjęć"
            jh.finish_detail = f"Zapisano lokalnie: {downloaded} ({round(total_bytes / (1024 * 1024), 2)} MiB), już obecne: {already_cached}, błędów: {failed}"

        return {
            "ok": True,
            "total_mxc_unique": len(rows),
            "already_cached": already_cached,
            "attempted": len(batch),
            "downloaded": downloaded,
            "failed": failed,
            "remaining": max(0, len(pending_rows) - len(batch)),
            "downloaded_mib": round(total_bytes / (1024 * 1024), 2),
            "assets": self.get_assets_status(),
        }

    def _effective_person_registry(self) -> PersonRegistry:
        reg = self.hps.registry
        try:
            if hasattr(self.pg, "load_persons"):
                db_reg = self.pg.load_persons()
                if db_reg and db_reg.all():
                    reg = db_reg
        except Exception:
            pass
        return reg

    def record_audit(self, action: str, details: dict[str, Any] | None = None) -> None:
        """Record an admin security/auth event to structured logs (never raises)."""
        try:
            log.info("ADMIN_AUDIT action=%s details=%s", action, json.dumps(details or {}, ensure_ascii=False))
        except Exception:
            pass

    def get_household(self) -> HouseholdConfig:
        """Return dynamic `HouseholdConfig` loaded from `.env` + enriched with persisted DB residents."""
        persons_all: list[Any] | None = None
        try:
            if hasattr(self.pg, "load_persons"):
                db_reg = self.pg.load_persons()
                if db_reg and db_reg.all():
                    persons_all = list(db_reg.all())
        except Exception:
            persons_all = None
        return get_household_config(env_file=self.env_mgr.env_path, persons=persons_all)

    def _household_residents_for_bridges(self) -> list[dict[str, Any]]:
        """Return ordered adult household residents from dynamic `HouseholdConfig` + `persons`."""
        reg = self._effective_person_registry()
        res_phones = self._resident_phones()
        hh = self.get_household()
        ordered_ids: list[str] = list(hh.adult_ids)
        for p in reg.all():
            pid = str(p.person_id or "").strip().lower()
            if not pid or pid in ordered_ids:
                continue
            rel = str(p.relation or "").strip().lower()
            if p.voice_access == "full" or rel == "domownik":
                ordered_ids.append(pid)

        out: list[dict[str, Any]] = []
        for pid in ordered_ids:
            prof = reg.get(pid)
            primary_ph = (prof.phone_number if prof and prof.phone_number else "") or str(res_phones.get(pid) or "")
            all_ph: list[str] = []
            if primary_ph:
                all_ph.append(primary_ph)
            if prof is not None:
                for ph in prof.all_phones():
                    if ph and ph not in all_ph:
                        all_ph.append(ph)
            out.append(
                {
                    "owner": pid,
                    "display_name": hh.display_name(pid),
                    "phone_number": primary_ph,
                    "all_phones": all_ph,
                }
            )
        return out

    def remove_signal_account(self, number: str) -> dict[str, Any]:
        """Unlink a single Signal Linked Device without touching other residents' paired Signal accounts."""
        num = (number or "").strip()
        if not num:
            raise ValueError("Podaj numer konta Signal do odłączenia")
        res = self.bridges.signal_remove_account(num)
        self._signal_connector_cache = {}
        self._backfill_targets_cache = None
        return res

    def bridges_accounts_summary(self) -> dict[str, Any]:
        """Unified visual summary of paired WhatsApp, Messenger, and Signal accounts + archive stats & chat scopes."""
        health = self.bridge_monitor.check_all()
        chat_stats = self.pg.admin_chat_apps_stats(include_vaults=self.debug_mode)
        paired = self.pg.admin_bridge_paired_accounts()
        sig = self._call_signal_status(force=False)
        configured_mx = dict(parse_matrix_sync_accounts(
            self.env_mgr._read_raw_map().get("MATRIX_SYNC_ACCOUNTS", os.environ.get("MATRIX_SYNC_ACCOUNTS", ""))
        ))
        chats_list = (
            self.pg.list_archived_chats_with_scopes(include_vaults=self.debug_mode)
            if hasattr(self.pg, "list_archived_chats_with_scopes")
            else []
        )
        household_residents = self._household_residents_for_bridges()
        reg = self._effective_person_registry()

        def _build_matrix_platform(plat: str, health_key: str) -> dict[str, Any]:
            db_logins = paired.get(plat, [])
            by_owner: dict[str, list[dict[str, Any]]] = {}
            for row in db_logins:
                by_owner.setdefault(row["owner"], []).append(row)
            residents: list[dict[str, Any]] = []
            for r_info in household_residents:
                owner = r_info["owner"]
                owner_logins = by_owner.get(owner, [])
                residents.append(
                    {
                        "owner": owner,
                        "display_name": r_info["display_name"],
                        "mxid": f"@{owner}:alfred.local",
                        "has_matrix_token": owner in configured_mx,
                        "connected": len(owner_logins) > 0,
                        "logins": owner_logins,
                        "bridged_chats": sum(int(x.get("bridged_chats") or 0) for x in owner_logins),
                    }
                )
            return {
                "platform": plat,
                "mode": "read_only",
                "health": health.get(health_key, {"status": "unknown", "http": 0}),
                "paired_count": len(db_logins),
                "residents": residents,
                "stats": chat_stats.get(plat, {}),
            }

        sig_chat_ov: dict[str, Any] = {}
        try:
            sig_chat_ov = self.signal_chat_overview(force_refresh_groups=False, sig_status=sig)
        except Exception as exc:
            log.debug("Signal chat overview enrichment skipped: %s", exc)

        worker_accts = ((sig_chat_ov.get("worker") or {}).get("accounts") or {}) if isinstance(sig_chat_ov, dict) else {}
        sig_accounts: list[dict[str, Any]] = []
        detail_by_num = {a["number"]: a for a in (sig.get("accounts_detail") or []) if isinstance(a, dict) and a.get("number")}
        for num in sig.get("accounts") or []:
            n_str = str(num.get("number") if isinstance(num, dict) else num).strip()
            if not n_str:
                continue
            prof = reg.resolve_contact(platform="signal", sender_id=n_str, phone=n_str)
            w_info = worker_accts.get(n_str) or {}
            sig_accounts.append(
                {
                    "number": n_str,
                    "aci": (detail_by_num.get(n_str) or {}).get("aci", ""),
                    "connected": True,
                    "owner": prof.person_id if prof is not None else None,
                    "display_name": prof.display_name if prof is not None else None,
                    "worker_connected": bool(w_info.get("connected", False)),
                }
            )

        # Match paired Signal accounts to each adult household resident so EVERY resident has a dedicated pair/unlink row!
        matched_sig_nums: set[str] = set()
        sig_residents: list[dict[str, Any]] = []
        for r_info in household_residents:
            owner = r_info["owner"]
            tails = {re.sub(r"\D+", "", ph)[-9:] for ph in (r_info.get("all_phones") or []) if len(re.sub(r"\D+", "", ph)) >= 9}
            hit = None
            for sa in sig_accounts:
                sa_tail = re.sub(r"\D+", "", sa["number"])[-9:]
                if sa.get("owner") == owner or (sa_tail and sa_tail in tails):
                    hit = sa
                    break
            if hit is not None:
                matched_sig_nums.add(hit["number"])
            sig_residents.append(
                {
                    "owner": owner,
                    "display_name": r_info["display_name"],
                    "expected_phone": r_info.get("phone_number") or "",
                    "connected": hit is not None,
                    "number": hit["number"] if hit is not None else "",
                    "aci": hit.get("aci", "") if hit is not None else "",
                    "worker_connected": bool(hit.get("worker_connected", False)) if hit is not None else False,
                }
            )
        sig_extra_accounts = [sa for sa in sig_accounts if sa["number"] not in matched_sig_nums]

        meta_plat = _build_matrix_platform("messenger", "mautrix-meta")
        meta_plat["e2ee_backfill_enabled"] = (
            self.docker.read_messenger_e2ee_backfill()
            if hasattr(self.docker, "read_messenger_e2ee_backfill")
            else None
        )
        ignored_list = self.pg.list_ignored_chats() if hasattr(self.pg, "list_ignored_chats") else []
        return {
            "debug_mode": self.debug_mode,
            "vaults_accessible": bool(self.debug_mode),
            "resident_phones": self._resident_phones(),
            "residents": [
                {"owner": r["owner"], "display_name": r["display_name"], "phone_number": r["phone_number"]}
                for r in household_residents
            ],
            "default_backfill_days": self._default_backfill_days(),
            "backfill_job": self._backfill_state_snapshot(),
            "chats": chats_list,
            "ignored_chats": ignored_list,
            "health": health,
            "whatsapp": _build_matrix_platform("whatsapp", "mautrix-whatsapp"),
            "messenger": meta_plat,
            "signal": {
                "platform": "signal",
                "mode": "two_way_1to1_and_groups",
                "health": health.get("signal-api", {"status": "ok" if sig.get("ok") else "down", "http": 200 if sig.get("ok") else 0}),
                "ok": bool(sig.get("ok")),
                "about": sig.get("about") or {},
                "error": sig.get("error"),
                "paired_count": len(sig_accounts),
                "accounts": sig_accounts,
                "residents": sig_residents,
                "extra_accounts": sig_extra_accounts,
                "stats": chat_stats.get("signal", {}),
                "chat": sig_chat_ov,
            },
        }

    def _make_signal_connector(self, sender_number: str = "") -> SignalConnector:
        base_url = (self.bridges.signal_api_url or "").strip()
        snum = (sender_number or "").strip()
        cache = getattr(self, "_signal_connector_cache", None)
        if cache is None:
            cache = {}
            self._signal_connector_cache = cache
        key = (base_url, snum)
        conn = cache.get(key)
        if conn is not None and isinstance(conn, SignalConnector):
            if conn.base_url and not conn.sender_number:
                try:
                    conn.ensure_sender_number()
                except Exception:
                    pass
            return conn
        conn = SignalConnector(base_url=base_url, sender_number=snum)
        if conn.base_url and not conn.sender_number:
            try:
                conn.ensure_sender_number()
            except Exception:
                pass
        cache[key] = conn
        return conn

    def _call_signal_status(self, *, force: bool = False) -> dict[str, Any]:
        if not hasattr(self, "bridges"):
            return {"ok": False, "accounts": []}
        try:
            return self.bridges.signal_status(force=force)
        except TypeError:
            return self.bridges.signal_status()

    def signal_chat_overview(
        self,
        *,
        force_refresh_groups: bool = False,
        sig_status: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Return live Signal 1:1 + Group Chat topology, worker status, Redis config, and discovered groups."""
        sig_st = sig_status if sig_status is not None else self._call_signal_status(force=force_refresh_groups)
        accounts = [str(a) for a in (sig_st.get("accounts") or []) if a]
        primary = accounts[0] if accounts else ""
        cfg = load_signal_chat_config(self.privacy_store._r)

        worker_status: dict[str, Any] = {"connected": False}
        try:
            raw_ws = self.privacy_store._r.get(SIGNAL_STATUS_REDIS_KEY)
            if raw_ws:
                worker_status = json.loads(raw_ws if isinstance(raw_ws, str) else raw_ws.decode("utf-8"))
        except Exception:
            pass

        reg = self._effective_person_registry()

        accounts_detail: list[dict[str, Any]] = []
        linked_resident_count = 0
        worker_accts = worker_status.get("accounts") if isinstance(worker_status.get("accounts"), dict) else {}
        for acc in accounts:
            ap = reg.resolve_contact(platform="signal", sender_id=acc, phone=acc)
            is_res = bool(ap is not None and ap.voice_access == "full")
            if is_res:
                linked_resident_count += 1
            wa = worker_accts.get(acc) if isinstance(worker_accts, dict) else None
            accounts_detail.append(
                {
                    "number": acc,
                    "owner_person_id": ap.person_id if ap else None,
                    "display_name": ap.display_name if ap else acc,
                    "is_resident": is_res,
                    "worker_connected": bool(wa.get("connected")) if isinstance(wa, dict) else bool(worker_status.get("connected") and acc == primary),
                    "replies_sent": int(wa.get("replies_sent") or 0) if isinstance(wa, dict) else 0,
                }
            )

        owner_prof = (
            reg.resolve_contact(platform="signal", sender_id=primary, phone=primary)
            if primary
            else None
        )
        if not primary:
            topology = "unpaired"
        elif linked_resident_count >= 2:
            topology = "multi_linked_device"
        elif owner_prof is not None and owner_prof.voice_access == "full":
            topology = "linked_device"
        else:
            topology = "dedicated_number"

        res_phones = self._resident_phones()
        res_tails = {re.sub(r"\D+", "", ph)[-9:] for ph in res_phones.values() if re.sub(r"\D+", "", ph)}

        groups_out: list[dict[str, Any]] = []
        raw_groups: list[dict[str, Any]] = []
        groups_error: str | None = None
        conn_for_hh: SignalConnector | None = None
        if accounts and sig_st.get("ok"):
            gm = cfg.get("group_modes") or {}
            seen_group_keys: dict[str, dict[str, Any]] = {}
            for acc in accounts:
                try:
                    conn = self._make_signal_connector(sender_number=acc)
                    if conn_for_hh is None:
                        conn_for_hh = conn
                    acc_groups = conn.list_groups(force_refresh=force_refresh_groups)
                    for g in acc_groups:
                        gid = str(g.get("id") or "")
                        iid = str(g.get("internal_id") or "")
                        gkey = iid or gid
                        if not gkey:
                            continue
                        if gkey in seen_group_keys:
                            if acc not in seen_group_keys[gkey]["via_accounts"]:
                                seen_group_keys[gkey]["via_accounts"].append(acc)
                            continue
                        raw_groups.append(g)
                        members = list(g.get("members") or [])
                        member_labels: list[str] = []
                        for m in members:
                            mp = reg.resolve_contact(platform="signal", sender_id=m, phone=m)
                            member_labels.append(mp.display_name if mp is not None else m)
                        res_only = is_residents_only_signal_group(g, resident_phones=res_phones, person_registry=reg)
                        cur_mode = str(gm.get(gid) or gm.get(iid) or "off")
                        entry = {
                            "id": gid,
                            "internal_id": iid,
                            "name": g.get("name") or "(grupa)",
                            "description": g.get("description") or "",
                            "members": members,
                            "member_labels": member_labels,
                            "members_count": len(members),
                            "residents_only": res_only,
                            "mode": cur_mode,
                            "via_accounts": [acc],
                        }
                        seen_group_keys[gkey] = entry
                        groups_out.append(entry)
                except Exception as exc:
                    if not groups_error:
                        groups_error = str(exc)

        hh_resolved = resolve_household_signal_group(
            conn_for_hh,
            redis_client=self.privacy_store._r,
            person_registry=reg,
            resident_phones=res_phones,
            groups=raw_groups,
        )
        eff_hh_id = hh_resolved[0] if hh_resolved else None
        for g_item in groups_out:
            g_item["is_household_group"] = bool(eff_hh_id and eff_hh_id in (g_item["id"], g_item["internal_id"]))

        from .household_ledger import SignalHouseholdBoard  # noqa: PLC0415

        editable_boards = SignalHouseholdBoard(
            signal_connector=conn_for_hh, pg=self.pg, redis_client=self.privacy_store._r
        ).list_boards()
        return {
            "ok": bool(sig_st.get("ok")),
            "account": primary,
            "accounts": accounts,
            "accounts_detail": accounts_detail,
            "topology": topology,
            "owner_person_id": owner_prof.person_id if owner_prof else None,
            "owner_display_name": owner_prof.display_name if owner_prof else None,
            "resident_phones": res_phones,
            "config": cfg,
            "effective_household_group": (
                {"id": hh_resolved[0], "name": hh_resolved[1], "source": hh_resolved[2]}
                if hh_resolved
                else None
            ),
            "editable_boards": editable_boards,
            "worker": worker_status,
            "groups": groups_out,
            "groups_error": groups_error,
        }

    def update_signal_chat_config(self, updates: dict[str, Any]) -> dict[str, Any]:
        cfg = save_signal_chat_config(self.privacy_store._r, updates)
        return {"ok": True, "config": cfg, "overview": self.signal_chat_overview(force_refresh_groups=False)}

    def create_signal_group(
        self,
        *,
        name: str,
        members: list[str],
        description: str = "",
        mode: str = "always",
        sender_number: str = "",
    ) -> dict[str, Any]:
        conn = self._make_signal_connector(sender_number=sender_number)
        if conn.dry_run or not conn.sender_number:
            raise RuntimeError("Brak sparowanego konta Signal — najpierw zeskanuj kod QR.")
        res = conn.create_group(name=name, members=members, description=description)
        gid = str(res.get("id") or "").strip()
        if gid:
            cfg_now = load_signal_chat_config(self.privacy_store._r)
            upd: dict[str, Any] = {"group_modes": {gid: mode}}
            if not cfg_now.get("household_group_id"):
                reg = self._effective_person_registry()
                if is_residents_only_signal_group(
                    {"members": list(members) + ([conn.sender_number] if conn.sender_number else [])},
                    resident_phones=self._resident_phones(),
                    person_registry=reg,
                ):
                    upd["household_group_id"] = gid
            save_signal_chat_config(self.privacy_store._r, upd)
        return {
            "ok": True,
            "group": res,
            "mode": mode,
            "overview": self.signal_chat_overview(force_refresh_groups=True),
        }

    def preview_ignore_chat(self, body: Mapping[str, Any]) -> dict[str, Any]:
        return self.pg.purge_chat_data(
            platform=str(body.get("platform") or "").strip().lower(),
            chat_id=str(body.get("chat_id") or "").strip(),
            canonical_chat_id=(str(body.get("canonical_chat_id") or "").strip() or None),
            room_id=(str(body.get("room_id") or "").strip() or None),
            chat_name=str(body.get("chat_name") or "").strip(),
            delete_db=True,
            delete_memory=True,
            include_vaults=bool(self.debug_mode),
            dry_run=True,
        )

    def ignore_chat(self, body: Mapping[str, Any]) -> dict[str, Any]:
        plat = str(body.get("platform") or "").strip().lower()
        cid = str(body.get("chat_id") or "").strip()
        canon = str(body.get("canonical_chat_id") or "").strip() or None
        room_id = str(body.get("room_id") or "").strip() or None
        chat_name = str(body.get("chat_name") or "").strip()
        is_group = body.get("is_group") if isinstance(body.get("is_group"), bool) else None
        owner = str(body.get("owner_user_id") or body.get("owner") or "").strip().lower()
        reason = str(body.get("reason") or "").strip()
        delete_db = bool(body.get("delete_db", False))
        delete_memory = bool(body.get("delete_memory", False))

        ign = self.pg.set_chat_ignored(
            platform=plat,
            chat_id=cid,
            canonical_chat_id=canon,
            room_id=room_id,
            chat_name=chat_name,
            is_group=is_group,
            owner_user_id=owner,
            reason=reason,
        )
        purge_res: dict[str, Any] | None = None
        undo_snapshot_id: str | None = None
        if delete_db or delete_memory:
            purge_res = self.pg.purge_chat_data(
                platform=plat,
                chat_id=cid,
                canonical_chat_id=ign.get("canonical_chat_id") or canon,
                room_id=ign.get("room_id") or room_id,
                chat_name=ign.get("chat_name") or chat_name,
                delete_db=delete_db,
                delete_memory=delete_memory,
                include_vaults=bool(self.debug_mode),
                dry_run=False,
            )
            deleted_l3 = purge_res.pop("deleted_l3_facts", None) or []
            if deleted_l3 and hasattr(self, "ext") and hasattr(self.ext, "save_safety_snapshot"):
                snap = self.ext.save_safety_snapshot(
                    kind="l3_bulk_delete",
                    label=f"Ignorowanie czatu {ign.get('chat_name') or cid} ({len(deleted_l3)} faktów L3)",
                    payload={"facts": deleted_l3},
                )
                undo_snapshot_id = snap.get("snapshot_id")
            if getattr(self, "hot_cache", None) is not None:
                try:
                    self.hot_cache.invalidate("l2", "l3", "kg", "agenda")
                except Exception:
                    pass
        return {
            "ok": True,
            "ignored": ign,
            "purged": purge_res,
            "undo_snapshot_id": undo_snapshot_id,
        }

    def unignore_chat(self, body: Mapping[str, Any]) -> dict[str, Any]:
        return self.pg.remove_chat_ignored(
            platform=str(body.get("platform") or "").strip().lower(),
            chat_id=str(body.get("chat_id") or "").strip(),
        )

    def purge_ignored_chat(self, body: Mapping[str, Any]) -> dict[str, Any]:
        plat = str(body.get("platform") or "").strip().lower()
        cid = str(body.get("chat_id") or "").strip()
        delete_db = bool(body.get("delete_db", True))
        delete_memory = bool(body.get("delete_memory", True))
        res = self.pg.purge_chat_data(
            platform=plat,
            chat_id=cid,
            canonical_chat_id=(str(body.get("canonical_chat_id") or "").strip() or None),
            room_id=(str(body.get("room_id") or "").strip() or None),
            chat_name=str(body.get("chat_name") or "").strip(),
            delete_db=delete_db,
            delete_memory=delete_memory,
            include_vaults=bool(self.debug_mode),
            dry_run=False,
        )
        deleted_l3 = res.pop("deleted_l3_facts", None) or []
        undo_snapshot_id: str | None = None
        if deleted_l3 and hasattr(self, "ext") and hasattr(self.ext, "save_safety_snapshot"):
            snap = self.ext.save_safety_snapshot(
                kind="l3_bulk_delete",
                label=f"Czyszczenie ignorowanego czatu {res.get('chat_name') or cid} ({len(deleted_l3)} L3)",
                payload={"facts": deleted_l3},
            )
            undo_snapshot_id = snap.get("snapshot_id")
        if getattr(self, "hot_cache", None) is not None:
            try:
                self.hot_cache.invalidate("l2", "l3", "kg", "agenda")
            except Exception:
                pass
        res["undo_snapshot_id"] = undo_snapshot_id
        return res

    def bulk_chats_action(self, body: Mapping[str, Any]) -> dict[str, Any]:
        """Execute bulk scope change, ignore (+optional DB/memory purge), unignore, or purge across multiple chats."""
        action = str(body.get("action") or "").strip().lower()
        chats = body.get("chats") if isinstance(body.get("chats"), list) else []
        if not chats:
            raise ValueError("Wybierz co najmniej jeden czat")
        if action not in ("set_scope", "ignore", "unignore", "purge_ignored"):
            raise ValueError(f"Nieznana akcja zbiorcza na czatach: {action!r}")

        scope_val = str(body.get("scope") or "").strip()
        if action == "set_scope" and not is_valid_scope_syntax(scope_val):
            raise ValueError(f"Nieprawidłowy zakres: {scope_val!r}")
        delete_db = bool(body.get("delete_db", False))
        delete_memory = bool(body.get("delete_memory", False))
        reason = str(body.get("reason") or "").strip()

        affected = 0
        errors: list[str] = []
        undo_ids: list[str] = []
        seen_chats: set[tuple[str, str]] = set()
        purged_totals: dict[str, int] = {
            "messages_deleted": 0,
            "l2_deleted": 0,
            "l3_deleted": 0,
            "digests_deleted": 0,
            "sentiment_records_deleted": 0,
            "sentiment_threads_deleted": 0,
        }
        for item in chats[:200]:
            if not isinstance(item, dict):
                continue
            plat = str(item.get("platform") or "").strip().lower()
            cid = str(item.get("chat_id") or "").strip()
            if not plat or not cid or (plat, cid) in seen_chats:
                continue
            seen_chats.add((plat, cid))
            try:
                if action == "set_scope":
                    self.pg.set_chat_scope_override(platform=plat, chat_id=cid, scope=scope_val)
                    affected += 1
                elif action == "ignore":
                    r = self.ignore_chat(
                        {
                            **item,
                            "reason": reason or str(item.get("reason") or ""),
                            "delete_db": delete_db,
                            "delete_memory": delete_memory,
                        }
                    )
                    if r.get("undo_snapshot_id"):
                        undo_ids.append(str(r["undo_snapshot_id"]))
                    p = r.get("purged") if isinstance(r.get("purged"), dict) else {}
                    for k in purged_totals:
                        purged_totals[k] += int(p.get(k) or 0)
                    affected += 1
                elif action == "unignore":
                    self.unignore_chat({"platform": plat, "chat_id": cid})
                    affected += 1
                elif action == "purge_ignored":
                    r = self.purge_ignored_chat(
                        {
                            **item,
                            "delete_db": bool(body.get("delete_db", True)),
                            "delete_memory": bool(body.get("delete_memory", True)),
                        }
                    )
                    if r.get("undo_snapshot_id"):
                        undo_ids.append(str(r["undo_snapshot_id"]))
                    p = r.get("purged") if isinstance(r.get("purged"), dict) else {}
                    for k in purged_totals:
                        purged_totals[k] += int(p.get(k) or 0)
                    affected += 1
            except Exception as exc:
                errors.append(f"{plat}/{cid}: {exc}")

        if action == "set_scope" and getattr(self, "hot_cache", None) is not None:
            try:
                self.hot_cache.invalidate({"l2", "l3", "kg", "agenda"})
            except Exception:
                pass
        return {
            "ok": True,
            "action": action,
            "affected": affected,
            "purged": purged_totals,
            "errors": errors[:10],
            "undo_snapshot_ids": undo_ids[:10],
        }

    def _default_backfill_days(self) -> int:
        raw = self.env_mgr._read_raw_map().get("ALFRED_BACKFILL_DAYS", os.environ.get("ALFRED_BACKFILL_DAYS", "90"))
        try:
            v = int(str(raw).strip() or "90")
            return max(0, min(v, 3650))
        except ValueError:
            return 90

    def _backfill_state_snapshot(self) -> dict[str, Any]:
        with self._backfill_lock:
            st = dict(self._backfill_state)
        mono = st.pop("started_mono", None)
        if st.get("running") and mono is not None:
            st["elapsed_s"] = round(max(0.0, time.monotonic() - float(mono)), 1)
        return st

    def get_backfill_status(self) -> dict[str, Any]:
        return {
            "job": self._backfill_state_snapshot(),
            "default_backfill_days": self._default_backfill_days(),
        }

    def configure_bridge_backfill_days(self, bridge: str, days: int) -> dict[str, Any]:
        """Persist chosen backfill window and apply it to the selected bridge container (WA/Messenger) or Signal hint."""
        b = (bridge or "all").strip().lower()
        d = max(0, min(int(days), 3650))
        try:
            self.env_mgr.update({"ALFRED_BACKFILL_DAYS": str(d)})
        except Exception as exc:
            log.debug("Could not persist ALFRED_BACKFILL_DAYS in .env: %s", exc)
        results: dict[str, Any] = {}
        targets = ["whatsapp", "messenger"] if b == "all" else ([b] if b in ("whatsapp", "messenger") else [])
        for t in targets:
            try:
                results[t] = self.docker.configure_bridge_backfill(t, days_limit=d)
            except Exception as exc:
                results[t] = {"bridge": t, "error": str(exc), "changed": False, "restarted": False}
        if b in ("signal", "all"):
            results["signal"] = {
                "bridge": "signal",
                "requested_days": d,
                "note": "Signal Linked Device synchronizuje historię do ~45 dni podczas parowania QR (opcja 'Transfer message history' w telefonie); po sparowaniu wymuszony backfill pobiera zaległe wiadomości z kolejki signal-api bez duplikatów.",
            }
        return {"days": d, "results": results}

    def list_backfill_chats(
        self,
        *,
        platform: str = "",
        chat_type: str = "all",
        owner: str = "",
        person_id: str = "",
        q: str = "",
        force_refresh: bool = False,
    ) -> dict[str, Any]:
        """Return unified catalog of backfillable chats across WhatsApp, Messenger, and Signal.

        Supports filtering by messenger (`platform`), type (`group` | `dm` | `all`), paired `owner`,
        specific 1:1 `person_id` (or contact key), and free-text query `q`.
        Strictly respects `self.debug_mode` for vault (`PRIVATE:*`) visibility.
        """
        plat_f = (platform or "").strip().lower()
        if plat_f in ("all", "*"):
            plat_f = ""
        ct_f = (chat_type or "all").strip().lower()
        if ct_f not in ("group", "dm"):
            ct_f = "all"
        owner_f = (owner or "").strip().lower()
        if owner_f in ("all", "*"):
            owner_f = ""
        person_f = (person_id or "").strip().lower()
        q_f = (q or "").strip().lower()

        include_vaults = bool(self.debug_mode)
        now_bf = time.monotonic()
        bf_cache = getattr(self, "_backfill_targets_cache", None)
        all_targets: list[dict[str, Any]] | None = None
        if not force_refresh and bf_cache is not None and bf_cache[0] == include_vaults and (now_bf - float(bf_cache[1])) < 45.0:
            all_targets = [dict(x) for x in bf_cache[2]]

        if all_targets is None:
            res_phones = self._resident_phones()
            # 1. WhatsApp & Messenger targets from bridge DBs + archive stats
            all_targets = []
            if hasattr(self.pg, "list_bridge_backfill_targets"):
                try:
                    all_targets.extend(
                        self.pg.list_bridge_backfill_targets(res_phones, include_vaults=include_vaults)
                    )
                except Exception as exc:
                    log.debug("list_bridge_backfill_targets failed: %s", exc)

            # 2. Signal groups + 1:1 contacts + archived Signal chats
            reg = self.hps.registry
            try:
                if hasattr(self.pg, "load_persons"):
                    db_reg = self.pg.load_persons()
                    if db_reg and db_reg.all():
                        reg = db_reg
            except Exception:
                pass
            res_ids = (
                self.pg.load_resident_bridge_identifiers(res_phones)
                if hasattr(self.pg, "load_resident_bridge_identifiers")
                else None
            )

            # Archived stats for Signal chats
            sig_arch: dict[str, dict[str, Any]] = {}
            sig_overrides: dict[str, str] = {}
            if hasattr(self.pg, "_tx"):
                try:
                    with self.pg._tx() as cur:
                        cur.execute(
                            "SELECT chat_id, scope FROM chat_scope_overrides WHERE platform = 'signal'"
                        )
                        for cid, sc in cur.fetchall():
                            sig_overrides[str(cid)] = str(sc)
                        cur.execute(
                            """
                            SELECT chat_id,
                                   COALESCE(canonical_chat_id, chat_id) AS canon_id,
                                   MAX(chat_name) AS chat_name,
                                   BOOL_OR(is_group) AS is_group,
                                   MAX(owner_user_id) AS owner_user_id,
                                   MIN(CASE WHEN scope = 'HOUSEHOLD' THEN '0' ELSE '1' || scope END) AS scope_sort,
                                   MAX(scope) AS scope_any,
                                   COUNT(DISTINCT msg_id) AS msg_cnt,
                                   MIN(sent_at) AS min_sent,
                                   MAX(sent_at) AS max_sent
                            FROM messages_archive
                            WHERE platform = 'signal'
                            GROUP BY chat_id, COALESCE(canonical_chat_id, chat_id)
                            """
                        )
                        for r in cur.fetchall():
                            eff_sc = "HOUSEHOLD" if r[5] == "0" else str(r[6] or "HOUSEHOLD")
                            rec = {
                                "chat_id": str(r[0]),
                                "canonical_chat_id": str(r[1]),
                                "chat_name": str(r[2] or r[0]),
                                "is_group": bool(r[3]),
                                "owner": str(r[4] or "przemek"),
                                "scope": eff_sc,
                                "msg_count": int(r[7] or 0),
                                "oldest_at": r[8].isoformat() if r[8] else None,
                                "newest_at": r[9].isoformat() if r[9] else None,
                            }
                            sig_arch[str(r[0])] = rec
                            sig_arch[str(r[1])] = rec
                except Exception as exc:
                    log.debug("Could not load Signal archive stats for backfill catalog: %s", exc)

            sig_seen: set[str] = set()
            sig_st = self._call_signal_status(force=force_refresh)
            sig_accounts = [str(a) for a in (sig_st.get("accounts") or []) if a]
            if sig_st.get("ok") and sig_accounts:
                for acc in sig_accounts:
                    acc_digits = re.sub(r"\D+", "", acc)
                    acc_owner = "przemek"
                    for rname, ph in res_phones.items():
                        p_dig = re.sub(r"\D+", "", str(ph or ""))
                        if acc_digits and p_dig and p_dig.endswith(acc_digits[-9:]):
                            acc_owner = rname.strip().lower()
                            break
                    conn = self._make_signal_connector(sender_number=acc)

                    # 2a. Signal groups
                    try:
                        for g in conn.list_groups(force_refresh=force_refresh):
                            gid = str(g.get("id") or "").strip()
                            iid = str(g.get("internal_id") or "").strip()
                            if not gid or gid in sig_seen:
                                continue
                            sig_seen.add(gid)
                            if iid:
                                sig_seen.add(iid)
                            members = list(g.get("members") or [])
                            mem_labels: list[str] = []
                            for m in members:
                                mp = reg.resolve_contact(platform="signal", sender_id=m, phone=m)
                                mem_labels.append(mp.display_name if mp is not None else str(m))
                            res_only = is_residents_only_signal_group(g, resident_phones=res_phones, person_registry=reg)
                            arch = sig_arch.get(gid) or sig_arch.get(iid) or sig_arch.get(f"signal:group:{gid}") or sig_arch.get(f"signal:group:{iid}")
                            ov = sig_overrides.get(gid) or sig_overrides.get(iid) or sig_overrides.get(f"signal:group:{gid}")
                            if ov:
                                eff_scope = ov
                            elif arch:
                                eff_scope = str(arch["scope"])
                            elif res_only:
                                eff_scope = "HOUSEHOLD"
                            else:
                                eff_scope = resolve_chat_scope(
                                    owner_user_id=acc_owner,
                                    member_ids=[f"@{acc_owner}:alfred.local", *members],
                                    chat_name=str(g.get("name") or ""),
                                    is_group=True,
                                    resident_identifiers=res_ids,
                                )
                            if (not include_vaults) and eff_scope.startswith("PRIVATE:"):
                                continue
                            all_targets.append(
                                {
                                    "platform": "signal",
                                    "chat_id": gid,
                                    "room_id": None,
                                    "remote_id": iid or gid,
                                    "chat_name": str(g.get("name") or "(grupa Signal)"),
                                    "raw_name": str(g.get("name") or ""),
                                    "is_group": True,
                                    "chat_type": "group",
                                    "owner": acc_owner,
                                    "owners": [acc_owner],
                                    "scope": eff_scope,
                                    "person_id": None,
                                    "person_name": None,
                                    "peer_phone": None,
                                    "peer_remote_id": iid or gid,
                                    "participants_preview": ", ".join(mem_labels[:6]) + (f" +{len(mem_labels) - 6}" if len(mem_labels) > 6 else ""),
                                    "bridge_msg_count": None,
                                    "bridge_oldest_at": None,
                                    "bridge_newest_at": None,
                                    "archived_msg_count": int(arch["msg_count"]) if arch else 0,
                                    "archived_oldest_at": arch["oldest_at"] if arch else None,
                                    "archived_newest_at": arch["newest_at"] if arch else None,
                                    "missing_estimate": 0,
                                }
                            )
                    except Exception as exc:
                        log.debug("Signal list_groups failed in backfill catalog: %s", exc)

                    # 2b. Signal 1:1 contacts + Note to Self
                    try:
                        raw_contacts = conn.list_contacts(force_refresh=force_refresh)
                    except Exception as exc:
                        log.debug("Signal list_contacts failed in backfill catalog: %s", exc)
                        raw_contacts = []

                    # Ensure own Note-to-Self entry is available
                    if acc and not any(re.sub(r"\D+", "", str(c.get("number") or "")).endswith(acc_digits[-9:]) for c in raw_contacts if acc_digits):
                        raw_contacts = [{"number": acc, "uuid": "", "name": "Notatka dla siebie (Note to Self)", "blocked": False}, *raw_contacts]

                    for c in raw_contacts:
                        if c.get("blocked"):
                            continue
                        c_phone = str(c.get("number") or "").strip()
                        c_uuid = str(c.get("uuid") or "").strip()
                        c_key = c_phone or c_uuid
                        if not c_key:
                            continue
                        c_dig = re.sub(r"\D+", "", c_phone)
                        dedup_key = f"dm:{c_dig[-9:]}" if len(c_dig) >= 9 else f"dm:{c_key.lower()}"
                        if dedup_key in sig_seen:
                            continue
                        sig_seen.add(dedup_key)

                        is_self = bool(acc_digits and c_dig and acc_digits[-9:] == c_dig[-9:])
                        prof = reg.resolve_contact(platform="signal", sender_id=c_key, sender_name=str(c.get("name") or ""), phone=c_phone)
                        pid_s = prof.person_id if prof is not None else None
                        pname_s = prof.display_name if prof is not None else None
                        raw_cname = str(c.get("name") or "").strip()
                        if is_self:
                            chat_lbl = f"Notatka dla siebie ({pname_s or acc_owner})"
                        elif pname_s:
                            chat_lbl = pname_s
                        elif raw_cname:
                            chat_lbl = raw_cname
                        else:
                            chat_lbl = c_phone or c_uuid

                        arch = sig_arch.get(c_key) or sig_arch.get(c_phone) or sig_arch.get(c_uuid)
                        if arch is None and pid_s in ("przemek", "marta") and pid_s != acc_owner:
                            arch = sig_arch.get("dm:signal:marta+przemek")
                        ov = sig_overrides.get(c_key) or (sig_overrides.get("dm:signal:marta+przemek") if pid_s in ("przemek", "marta") and pid_s != acc_owner else None)
                        if ov:
                            eff_scope = ov
                        elif arch:
                            eff_scope = str(arch["scope"])
                        elif is_self:
                            eff_scope = f"PRIVATE:{acc_owner}"
                        else:
                            eff_scope = resolve_chat_scope(
                                owner_user_id=acc_owner,
                                member_ids=[f"@{acc_owner}:alfred.local", c_key] + ([f"@{pid_s}:alfred.local"] if pid_s else []),
                                chat_name=chat_lbl,
                                is_group=False,
                                resident_identifiers=res_ids,
                            )
                        if (not include_vaults) and eff_scope.startswith("PRIVATE:"):
                            continue

                        all_targets.append(
                            {
                                "platform": "signal",
                                "chat_id": c_key,
                                "room_id": None,
                                "remote_id": c_uuid or c_phone,
                                "chat_name": chat_lbl,
                                "raw_name": raw_cname or c_key,
                                "is_group": False,
                                "chat_type": "dm",
                                "owner": acc_owner,
                                "owners": [acc_owner],
                                "scope": eff_scope,
                                "person_id": pid_s,
                                "person_name": pname_s,
                                "peer_phone": c_phone or None,
                                "peer_remote_id": c_uuid or c_phone,
                                "participants_preview": "",
                                "bridge_msg_count": None,
                                "bridge_oldest_at": None,
                                "bridge_newest_at": None,
                                "archived_msg_count": int(arch["msg_count"]) if arch else 0,
                                "archived_oldest_at": arch["oldest_at"] if arch else None,
                                "archived_newest_at": arch["newest_at"] if arch else None,
                                "missing_estimate": 0,
                            }
                        )

            # Also include any archived Signal chats not returned by live API
            seen_sig_arch_ids: set[str] = set()
            for rec in sig_arch.values():
                cid = rec["chat_id"]
                if cid in seen_sig_arch_ids:
                    continue
                seen_sig_arch_ids.add(cid)
                dig = re.sub(r"\D+", "", cid)
                dk = f"dm:{dig[-9:]}" if (not rec["is_group"] and len(dig) >= 9) else (cid if rec["is_group"] else f"dm:{cid.lower()}")
                if cid in sig_seen or dk in sig_seen:
                    continue
                if (not include_vaults) and str(rec.get("scope") or "").startswith("PRIVATE:"):
                    continue
                prof = None if rec["is_group"] else reg.resolve_contact(platform="signal", sender_id=cid, sender_name=rec["chat_name"], phone=cid)
                all_targets.append(
                    {
                        "platform": "signal",
                        "chat_id": cid,
                        "room_id": None,
                        "remote_id": cid,
                        "chat_name": (prof.display_name if prof else rec["chat_name"]),
                        "raw_name": rec["chat_name"],
                        "is_group": bool(rec["is_group"]),
                        "chat_type": "group" if rec["is_group"] else "dm",
                        "owner": rec["owner"],
                        "owners": [rec["owner"]],
                        "scope": rec["scope"],
                        "person_id": prof.person_id if prof else None,
                        "person_name": prof.display_name if prof else None,
                        "peer_phone": cid if (not rec["is_group"] and cid.startswith("+")) else None,
                        "peer_remote_id": cid,
                        "participants_preview": "",
                        "bridge_msg_count": None,
                        "bridge_oldest_at": None,
                        "bridge_newest_at": None,
                        "archived_msg_count": int(rec["msg_count"]),
                        "archived_oldest_at": rec["oldest_at"],
                        "archived_newest_at": rec["newest_at"],
                        "missing_estimate": 0,
                    }
                )
            self._backfill_targets_cache = (include_vaults, time.monotonic(), [dict(x) for x in all_targets])

        # Tag every target (WhatsApp, Messenger, Signal) with live `ignored` status
        ignored_rows = self.pg.list_ignored_chats() if hasattr(self.pg, "list_ignored_chats") else []
        ign_ids_by_plat: dict[str, set[str]] = {}
        ign_names_by_plat: dict[str, set[str]] = {}
        ign_sig_tails: set[str] = set()
        _norm_nm = getattr(self.pg, "_normalize_ignored_chat_name", lambda s: str(s or "").strip().lower())
        for ir in ignored_rows:
            pl_k = str(ir.get("platform") or "").lower()
            id_set = ign_ids_by_plat.setdefault(pl_k, set())
            for f_k in ("chat_id", "canonical_chat_id", "room_id"):
                val = str(ir.get(f_k) or "").strip()
                if val:
                    id_set.add(val)
                    if pl_k == "signal" and not ir.get("is_group"):
                        digs = re.sub(r"\D+", "", val)
                        if len(digs) >= 9:
                            ign_sig_tails.add(digs[-9:])
            nm_n = _norm_nm(ir.get("chat_name") or "")
            if nm_n and len(nm_n) >= 2:
                ign_names_by_plat.setdefault(pl_k, set()).add(nm_n)

        for t in all_targets:
            pl_k = str(t.get("platform") or "").lower()
            id_set = ign_ids_by_plat.get(pl_k) or set()
            nm_set = ign_names_by_plat.get(pl_k) or set()
            cand_vals = [
                str(t.get(k) or "").strip()
                for k in ("chat_id", "room_id", "remote_id", "canonical_chat_id", "peer_phone")
            ]
            if t.get("remote_id"):
                cand_vals.append(f"{pl_k}:{t['remote_id']}")
                if pl_k == "signal":
                    cand_vals.append(f"signal:group:{t['remote_id']}")
            is_ign = any(v and v in id_set for v in cand_vals)
            if not is_ign and pl_k == "signal" and not t.get("is_group") and ign_sig_tails:
                for v in cand_vals:
                    digs = re.sub(r"\D+", "", v)
                    if len(digs) >= 9 and digs[-9:] in ign_sig_tails:
                        is_ign = True
                        break
            if not is_ign and nm_set:
                for nm_k in ("chat_name", "raw_name"):
                    if _norm_nm(t.get(nm_k) or "") in nm_set:
                        is_ign = True
                        break
            t["ignored"] = is_ign

        # Build platform+owner-scoped dropdown options (Groups & 1:1 Persons) before narrowing by specific group/person/search
        scoped_for_opts = [
            t
            for t in all_targets
            if (not plat_f or t["platform"] == plat_f)
            and (not owner_f or owner_f in [o.lower() for o in (t.get("owners") or [t.get("owner") or ""])])
        ]

        groups_options = [
            {
                "platform": t["platform"],
                "chat_id": t["chat_id"],
                "chat_name": t["chat_name"],
                "owner": t["owner"],
                "bridge_msg_count": t.get("bridge_msg_count"),
                "archived_msg_count": t.get("archived_msg_count", 0),
            }
            for t in scoped_for_opts
            if t["is_group"]
        ]
        groups_options.sort(key=lambda g: (str(g["chat_name"]).lower(), g["platform"]))

        persons_map: dict[str, dict[str, Any]] = {}
        for t in scoped_for_opts:
            if t["is_group"]:
                continue
            pkey = (t.get("person_id") or "").strip().lower() or f"contact:{str(t.get('chat_name') or t['chat_id']).strip().lower()}"
            entry = persons_map.get(pkey)
            if entry is None:
                entry = {
                    "key": pkey,
                    "person_id": t.get("person_id"),
                    "label": t.get("person_name") or t["chat_name"],
                    "linked": bool(t.get("person_id")),
                    "peer_phone": t.get("peer_phone"),
                    "platforms": [],
                    "chat_count": 0,
                }
                persons_map[pkey] = entry
            if t["platform"] not in entry["platforms"]:
                entry["platforms"].append(t["platform"])
            entry["chat_count"] += 1
        persons_options = sorted(
            persons_map.values(),
            key=lambda p: (0 if p["linked"] else 1, str(p["label"]).lower()),
        )

        # Apply full filter set
        filtered: list[dict[str, Any]] = []
        for t in scoped_for_opts:
            if ct_f == "group" and not t["is_group"]:
                continue
            if ct_f == "dm" and t["is_group"]:
                continue
            if person_f:
                if person_f.startswith("contact:"):
                    target_nm = person_f[len("contact:"):]
                    if t["is_group"] or str(t.get("chat_name") or "").strip().lower() != target_nm:
                        continue
                else:
                    p_match = (
                        str(t.get("person_id") or "").strip().lower() == person_f
                        or str(t.get("chat_id") or "").strip().lower() == person_f
                        or str(t.get("peer_phone") or "").strip().lower() == person_f
                    )
                    if not p_match:
                        continue
            if q_f:
                hay = " ".join(
                    str(v or "")
                    for v in (
                        t.get("chat_name"),
                        t.get("raw_name"),
                        t.get("person_name"),
                        t.get("person_id"),
                        t.get("peer_phone"),
                        t.get("participants_preview"),
                        t.get("chat_id"),
                        t.get("remote_id"),
                    )
                ).lower()
                if q_f not in hay:
                    continue
            filtered.append(t)

        counts = {
            "whatsapp": sum(1 for t in all_targets if t["platform"] == "whatsapp"),
            "messenger": sum(1 for t in all_targets if t["platform"] == "messenger"),
            "signal": sum(1 for t in all_targets if t["platform"] == "signal"),
            "groups": sum(1 for t in filtered if t["is_group"]),
            "dms": sum(1 for t in filtered if not t["is_group"]),
        }
        return {
            "debug_mode": include_vaults,
            "total_unfiltered": len(all_targets),
            "total": len(filtered),
            "counts": counts,
            "chats": filtered,
            "groups_options": groups_options,
            "persons_options": persons_options,
        }

    def _backfill_signal_queue(
        self,
        *,
        lookback_days: int | None = None,
        account_filter: str | None = None,
        chat_ids: list[str] | None = None,
        chat_type: str | None = None,
        chat_filter: str = "",
    ) -> dict[str, Any]:
        """Pull pending messages from signal-api and archive idempotently into messages_archive (0 duplicates).

        Because `signal-cli-rest-api`'s `/v1/receive` consumes messages from the queue, every valid received
        message is archived safely (zero data loss, zero duplicates) while `matched_archived_new` reports
        how many matched the requested Signal chat/type filter.
        """
        sig_st = self.bridges.signal_status()
        accounts = [str(a) for a in (sig_st.get("accounts") or []) if a]
        if not sig_st.get("ok") or not accounts:
            return {"ok": False, "reason": "no_paired_signal_account", "archived_new": 0, "duplicates_skipped": 0}
        res_phones = self._resident_phones()
        if account_filter and account_filter.strip().lower() not in ("all", "*"):
            af_low = account_filter.strip().lower()
            target_phone = res_phones.get(af_low, account_filter)
            target_digits = re.sub(r"\D+", "", str(target_phone or ""))
            if target_digits:
                accounts = [a for a in accounts if re.sub(r"\D+", "", a).endswith(target_digits[-9:])]
            else:
                accounts = [a for a in accounts if a.lower() == af_low]
            if not accounts:
                return {"ok": True, "accounts": 0, "archived_new": 0, "duplicates_skipped": 0, "reason": "no_matching_signal_account"}
        res_ids = (
            self.pg.load_resident_bridge_identifiers(res_phones)
            if hasattr(self.pg, "load_resident_bridge_identifiers")
            else None
        )
        override_fn = getattr(self.pg, "get_chat_scope_override", None)
        cutoff_ts = (
            dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=int(lookback_days))
            if (lookback_days is not None and int(lookback_days) > 0)
            else None
        )
        target_ids = {str(x).strip() for x in (chat_ids or []) if str(x).strip()}
        target_digits = {re.sub(r"\D+", "", x)[-9:] for x in target_ids if len(re.sub(r"\D+", "", x)) >= 9}
        ct_norm = str(chat_type or "all").strip().lower()
        if ct_norm not in ("group", "dm"):
            ct_norm = "all"
        cf_low = (chat_filter or "").strip().lower()
        has_target_filter = bool(target_ids or ct_norm != "all" or cf_low)

        saved_new = 0
        dups = 0
        matched_new = 0
        matched_dups = 0
        reg_persons = self.pg.load_persons() if hasattr(self.pg, "load_persons") else None
        for acc in accounts:
            acc_digits = re.sub(r"\D+", "", acc)
            acc_owner = "przemek"
            for res_name, ph in res_phones.items():
                p_dig = re.sub(r"\D+", "", ph)
                if acc_digits and p_dig and p_dig.endswith(acc_digits[-9:]):
                    acc_owner = res_name
                    break
            try:
                conn = SignalConnector(base_url=self.bridges.signal_api_url, sender_number=acc)
                msgs = conn.receive_messages()
            except Exception as exc:
                log.debug("Signal backfill receive failed for %s: %s", acc, exc)
                continue
            for m in msgs:
                src = str(m.get("source") or "").strip()
                txt = str(m.get("text") or "").strip()
                if not src or not txt:
                    continue
                ts_raw = m.get("timestamp")
                sent_at = epoch_to_utc(ts_raw) or dt.datetime.now(dt.timezone.utc)
                if cutoff_ts is not None and sent_at < cutoff_ts:
                    continue
                resolved_p = (
                    reg_persons.resolve_contact(platform="signal", sender_id=src, phone=src)
                    if reg_persons is not None
                    else None
                )
                src_digits = re.sub(r"\D+", "", src)
                dest = str(m.get("destination") or "").strip()
                group_id = str(m.get("group_id") or "").strip()
                group_name = str(m.get("group_name") or "").strip()
                is_group = bool(group_id)
                owner = acc_owner
                src_is_self = bool(acc_digits and src_digits and acc_digits[-9:] == src_digits[-9:])
                peer = dest if (src_is_self and dest) else src
                peer_digits = re.sub(r"\D+", "", peer)
                peer_person = (
                    reg_persons.resolve_contact(platform="signal", sender_id=peer, phone=peer)
                    if (reg_persons is not None and peer)
                    else resolved_p
                )
                raw_chat_id = group_id if is_group else (peer or src)
                chat_label = (
                    f"Signal: {group_name or group_id}"
                    if is_group
                    else (f"Signal: {peer_person.display_name}" if peer_person else f"Signal {raw_chat_id}")
                )
                members_sig = [f"@{owner}:alfred.local", src]
                if dest:
                    members_sig.append(dest)
                is_spouse_dm = (not is_group) and (
                    resolve_chat_scope(
                        owner_user_id=owner,
                        member_ids=members_sig,
                        chat_name=peer_person.display_name if peer_person else peer,
                        is_group=False,
                        resident_identifiers=res_ids,
                    )
                    == "HOUSEHOLD"
                )
                if is_group:
                    canonical_chat_id = f"signal:group:{group_id}"
                elif is_spouse_dm:
                    canonical_chat_id = "dm:signal:marta+przemek"
                else:
                    canonical_chat_id = f"dm:signal:{owner}:{peer_digits or peer}"
                ts_ms = int(ts_raw) if isinstance(ts_raw, (int, float)) else int(sent_at.timestamp() * 1000)
                remote_msg_id = f"sig:{src_digits or src}:{ts_ms}"
                eid = f"signal:{owner}:{src}:{ts_ms}"
                if hasattr(self.pg, "is_chat_ignored") and self.pg.is_chat_ignored(
                    "signal",
                    chat_id=raw_chat_id,
                    canonical_chat_id=canonical_chat_id,
                    remote_id=group_id or None,
                    chat_name=group_name if is_group else chat_label,
                ):
                    continue
                ov = None
                if override_fn:
                    ov = override_fn("signal", canonical_chat_id) or override_fn("signal", raw_chat_id)
                scope = resolve_chat_scope(
                    owner_user_id=owner,
                    member_ids=members_sig,
                    chat_name=group_name if is_group else (peer_person.display_name if peer_person else peer),
                    is_group=is_group,
                    resident_identifiers=res_ids,
                    override_scope=ov,
                )
                mid = self.pg.save_archived_message(
                    platform="signal",
                    external_event_id=eid,
                    chat_id=raw_chat_id,
                    canonical_chat_id=canonical_chat_id,
                    remote_msg_id=remote_msg_id,
                    chat_name=chat_label,
                    is_group=is_group,
                    sender_name=resolved_p.display_name if resolved_p else src,
                    sender_id=src,
                    sender_person_id=resolved_p.person_id if resolved_p else None,
                    owner_user_id=owner,
                    scope=scope,
                    kind="text",
                    content=txt,
                    sent_at=sent_at,
                )
                matches_target = True
                if ct_norm == "group" and not is_group:
                    matches_target = False
                elif ct_norm == "dm" and is_group:
                    matches_target = False
                if matches_target and target_ids:
                    cand_ids = {raw_chat_id, canonical_chat_id, group_id, peer, src}
                    if group_id and not group_id.startswith("group."):
                        try:
                            cand_ids.add(conn.resolve_send_group_id(group_id))
                        except Exception:
                            pass
                    if not (cand_ids & target_ids):
                        if not (peer_digits and len(peer_digits) >= 9 and peer_digits[-9:] in target_digits):
                            matches_target = False
                if matches_target and cf_low:
                    hay = f"{chat_label} {group_name} {peer} {peer_person.display_name if peer_person else ''}".lower()
                    if cf_low not in hay:
                        matches_target = False

                if mid is not None:
                    saved_new += 1
                    if matches_target:
                        matched_new += 1
                else:
                    dups += 1
                    if matches_target:
                        matched_dups += 1
        out_sig: dict[str, Any] = {
            "ok": True,
            "accounts": len(accounts),
            "archived_new": saved_new,
            "duplicates_skipped": dups,
        }
        if has_target_filter:
            out_sig["targeted"] = True
            out_sig["matched_archived_new"] = matched_new
            out_sig["matched_duplicates_skipped"] = matched_dups
            out_sig["note"] = (
                "Signal (Linked Device) nie udostępnia API do pobierania starszej historii z serwera — "
                "pobrano oczekującą kolejkę signal-api bez utraty innych czatów i bez duplikatów."
            )
        return out_sig

    def trigger_bridges_backfill(
        self,
        *,
        max_pages_per_room: int = 15,
        lookback_days: int | None = None,
        force: bool = False,
        platforms: list[str] | None = None,
        account: str = "all",
        chat_filter: str = "",
        room_ids: list[str] | None = None,
        chat_ids: list[str] | None = None,
        chat_type: str = "all",
        apply_bridge_config: bool = False,
        progress_cb: Any = None,
    ) -> dict[str, Any]:
        """Accept pending local Synapse portal invites, optionally update bridge limits, then run Read-Only backfill (0 duplicates)."""
        selected_plats = [
            str(p).strip().lower()
            for p in (platforms or ["whatsapp", "messenger", "signal"])
            if str(p).strip().lower() in ("whatsapp", "messenger", "signal")
        ]
        if not selected_plats:
            selected_plats = ["whatsapp", "messenger", "signal"]

        # Parse optional account filter: "all", "przemek", "marta", "whatsapp:przemek", "messenger:marta", "signal:+48..."
        acct_raw = (account or "all").strip()
        matrix_owners: list[str] | None = None
        signal_acct_filter: str | None = None
        if acct_raw and acct_raw.lower() not in ("all", "*"):
            if ":" in acct_raw:
                p_prefix, target = acct_raw.split(":", 1)
                p_low = p_prefix.strip().lower()
                t_val = target.strip()
                if p_low in ("whatsapp", "messenger"):
                    selected_plats = [p_low]
                    matrix_owners = [t_val.lower()]
                elif p_low == "signal":
                    selected_plats = ["signal"]
                    signal_acct_filter = t_val
            else:
                matrix_owners = [acct_raw.lower()]
                signal_acct_filter = acct_raw

        # Normalize exact targeted chat/room IDs (Matrix room IDs start with '!', Signal IDs are group.* / phone / uuid)
        raw_targets = [str(x).strip() for x in (*(room_ids or ()), *(chat_ids or ())) if str(x).strip()]
        matrix_room_ids = list(dict.fromkeys(x for x in raw_targets if x.startswith("!")))
        signal_chat_ids = list(dict.fromkeys(x for x in raw_targets if not x.startswith("!")))
        ct_norm = str(chat_type or "all").strip().lower()
        if ct_norm not in ("group", "dm"):
            ct_norm = "all"

        eff_days = self._default_backfill_days() if lookback_days is None else max(0, min(int(lookback_days), 3650))
        cfg_applied: dict[str, Any] = {}
        if apply_bridge_config:
            for p in selected_plats:
                if p in ("whatsapp", "messenger"):
                    try:
                        cfg_applied[p] = self.docker.configure_bridge_backfill(p, days_limit=eff_days)
                    except Exception as exc:
                        cfg_applied[p] = {"error": str(exc)}
            if any(v.get("restarted") for v in cfg_applied.values() if isinstance(v, dict)):
                time.sleep(2.5)

        invites_res = self.bridges.accept_bridge_invites()
        matrix_plats = [p for p in selected_plats if p in ("whatsapp", "messenger")]
        res: dict[str, Any] = {
            "total_rooms": 0,
            "total_archived_new": 0,
            "total_duplicates_skipped": 0,
            "lookback_days": eff_days,
            "force": bool(force),
            "platforms": selected_plats,
            "account": acct_raw or "all",
            "chat_type": ct_norm,
            "targeted_chat_ids": raw_targets,
            "oldest_sent_at": None,
            "by_owner": {},
            "by_platform": {},
        }

        if matrix_plats and (not raw_targets or matrix_room_ids):
            if self.matrix_ro_client is None:
                raise RuntimeError("MATRIX_RO_URL nie jest skonfigurowany")
            raw_acc = self.env_mgr._read_raw_map().get("MATRIX_SYNC_ACCOUNTS", os.environ.get("MATRIX_SYNC_ACCOUNTS", ""))
            accounts = parse_matrix_sync_accounts(raw_acc)
            if not accounts:
                raise RuntimeError("Brak skonfigurowanych kont MATRIX_SYNC_ACCOUNTS w .env")
            res_ids = (
                self.pg.load_resident_bridge_identifiers(self._resident_phones())
                if hasattr(self.pg, "load_resident_bridge_identifiers")
                else None
            )
            override_fn = getattr(self.pg, "get_chat_scope_override", None)
            ingestor = MatrixReadOnlyIngestor(
                client=self.matrix_ro_client,
                accounts=accounts,
                store=self.pg,
                llm=None,  # archive history cleanly without LLM triage flood
                resident_identifiers=res_ids,
                scope_override_lookup=override_fn,
                person_registry_provider=self.pg.load_persons if hasattr(self.pg, "load_persons") else None,
                lid_map_provider=self.pg.load_whatsapp_lid_map if hasattr(self.pg, "load_whatsapp_lid_map") else None,
                bridge_ts_lookup=(
                    self.pg.lookup_bridge_message_timestamp
                    if hasattr(self.pg, "lookup_bridge_message_timestamp")
                    else None
                ),
                bridge_identity_lookup=(
                    self.pg.lookup_bridge_event_identity
                    if hasattr(self.pg, "lookup_bridge_event_identity")
                    else None
                ),
            )
            mres = ingestor.backfill_all_rooms(
                max_pages_per_room=max_pages_per_room,
                lookback_days=eff_days,
                force=force,
                platforms=matrix_plats,
                owners=matrix_owners,
                chat_filter=chat_filter,
                room_ids=matrix_room_ids or None,
                chat_type=ct_norm,
                progress_cb=progress_cb,
            )
            res.update(mres)

        if "signal" in selected_plats and (not raw_targets or signal_chat_ids):
            sres = self._backfill_signal_queue(
                lookback_days=eff_days,
                account_filter=signal_acct_filter,
                chat_ids=signal_chat_ids or None,
                chat_type=ct_norm,
                chat_filter=chat_filter,
            )
            res["signal"] = sres
            res["total_archived_new"] = int(res.get("total_archived_new") or 0) + int(sres.get("archived_new") or 0)
            res["total_duplicates_skipped"] = int(res.get("total_duplicates_skipped") or 0) + int(
                sres.get("duplicates_skipped") or 0
            )
            if signal_chat_ids:
                res["total_rooms"] = int(res.get("total_rooms") or 0) + len(signal_chat_ids)

        res["invites_accepted"] = invites_res
        if cfg_applied:
            res["bridge_config_applied"] = cfg_applied
        res["zero_duplicates_guaranteed"] = True
        return res

    def start_backfill_job(
        self,
        *,
        lookback_days: int | None = None,
        force: bool = False,
        platforms: list[str] | None = None,
        account: str = "all",
        chat_filter: str = "",
        room_ids: list[str] | None = None,
        chat_ids: list[str] | None = None,
        chat_type: str = "all",
        chat_label: str = "",
        max_pages_per_room: int = 20,
        apply_bridge_config: bool = False,
        sync: bool = False,
    ) -> dict[str, Any]:
        """Run bridge backfill asynchronously (with live progress polling) or synchronously for tests."""
        eff_days = self._default_backfill_days() if lookback_days is None else max(0, min(int(lookback_days), 3650))
        acct_str = (account or "all").strip() or "all"
        plats = [
            str(p).strip().lower()
            for p in (platforms or ["whatsapp", "messenger", "signal"])
            if str(p).strip().lower() in ("whatsapp", "messenger", "signal")
        ] or ["whatsapp", "messenger", "signal"]
        eff_room_ids = [str(x).strip() for x in (room_ids or []) if str(x).strip()]
        eff_chat_ids = [str(x).strip() for x in (chat_ids or []) if str(x).strip()]
        ct_norm = str(chat_type or "all").strip().lower()
        if ct_norm not in ("group", "dm"):
            ct_norm = "all"

        with self._backfill_lock:
            if self._backfill_state.get("running"):
                raise RuntimeError("Backfill czatów już działa — poczekaj na zakończenie.")
            cancel_ev = self._get_backfill_cancel_event()
            cancel_ev.clear()
            job_id = f"bf-{uuid.uuid4().hex[:8]}"
            acct_lbl = "" if acct_str == "all" else f", konto: {acct_str}"
            target_lbl = f", czat: {chat_label.strip()}" if (chat_label or "").strip() else (
                f", zaznaczone czaty: {len(eff_room_ids) + len(eff_chat_ids)}"
                if (eff_room_ids or eff_chat_ids)
                else ""
            )
            self._backfill_state = {
                "running": True,
                "job_id": job_id,
                "phase": f"Uruchamianie {'wymuszonego ' if force else ''}backfillu ({'pełna historia' if eff_days == 0 else f'{eff_days} dni'}{acct_lbl}{target_lbl})…",
                "status": "running",
                "cancel_requested": False,
                "lookback_days": eff_days,
                "force": bool(force),
                "platforms": plats,
                "account": acct_str,
                "chat_type": ct_norm,
                "chat_label": (chat_label or "").strip(),
                "progress": {},
                "started_at": dt.datetime.now().astimezone().isoformat(),
                "finished_at": None,
                "started_mono": time.monotonic(),
                "elapsed_s": 0.0,
                "result": None,
                "error": None,
            }

        def _on_progress(prog: dict[str, Any]) -> None:
            with self._backfill_lock:
                self._backfill_state["progress"] = dict(prog)
                self._backfill_state["phase"] = (
                    f"Skanuję ({prog.get('owner')}): {prog.get('current_room', '?')} "
                    f"[{prog.get('room_index', 0)}/{prog.get('rooms_total_candidate', '?')}] • "
                    f"nowe: {prog.get('total_archived_new', 0)} • duplikaty pominięte: {prog.get('total_duplicates_skipped', 0)}"
                )

        def _runner() -> None:
            from .job_tracker import JobCancelledError, bind_job_cancel_check  # noqa: PLC0415

            cancel_ev = self._get_backfill_cancel_event()
            try:
                with bind_job_cancel_check(lambda: cancel_ev.is_set() or self._job_tracker().is_cancelled(job_id)):
                    res = self.trigger_bridges_backfill(
                        max_pages_per_room=max_pages_per_room,
                        lookback_days=eff_days,
                        force=force,
                        platforms=plats,
                        account=acct_str,
                        chat_filter=chat_filter,
                        room_ids=eff_room_ids or None,
                        chat_ids=eff_chat_ids or None,
                        chat_type=ct_norm,
                        apply_bridge_config=apply_bridge_config,
                        progress_cb=_on_progress,
                    )
                with self._backfill_lock:
                    mono = self._backfill_state.get("started_mono")
                    el_s = round(max(0.0, time.monotonic() - float(mono)), 1) if mono else 0.0
                    self._backfill_state.update(
                        {
                            "running": False,
                            "cancel_requested": False,
                            "phase": "Zakończono pomyślnie",
                            "status": "done",
                            "finished_at": dt.datetime.now().astimezone().isoformat(),
                            "elapsed_s": el_s,
                            "result": res,
                            "error": None,
                        }
                    )
                self._job_tracker().record_completed(
                    job_id=job_id,
                    kind="backfill",
                    label=f"Backfill czatów ({', '.join(plats) or 'all'})",
                    detail=f"Nowe: {res.get('total_archived_new', 0)} • pokoje: {res.get('total_rooms', 0)}",
                    tab="bridges",
                    subtab="backfill",
                    status="done",
                    elapsed_s=el_s,
                    model="Matrix / PostgreSQL",
                    model_key="cpu",
                    done=int(res.get("total_archived_new") or 0),
                    unit="wiad.",
                )
            except JobCancelledError:
                with self._backfill_lock:
                    mono = self._backfill_state.get("started_mono")
                    el_s = round(max(0.0, time.monotonic() - float(mono)), 1) if mono else 0.0
                    prog_now = dict(self._backfill_state.get("progress") or {})
                    new_so_far = int(prog_now.get("total_archived_new") or 0)
                    phase_c = f"⏹️ Zatrzymano ręcznie (zachowano dotychczas: {new_so_far} nowych wiad.)"
                    self._backfill_state.update(
                        {
                            "running": False,
                            "cancel_requested": False,
                            "phase": phase_c,
                            "status": "cancelled",
                            "finished_at": dt.datetime.now().astimezone().isoformat(),
                            "elapsed_s": el_s,
                            "error": None,
                        }
                    )
                self._job_tracker().clear_cancel(job_id)
                self._job_tracker().record_completed(
                    job_id=job_id,
                    kind="backfill",
                    label=f"Backfill czatów ({', '.join(plats) or 'all'})",
                    detail=phase_c,
                    tab="bridges",
                    subtab="backfill",
                    status="cancelled",
                    elapsed_s=el_s,
                    model="Matrix / PostgreSQL",
                    model_key="cpu",
                    done=new_so_far,
                    unit="wiad.",
                )
            except Exception as exc:
                log.exception("Bridge backfill job %s failed", job_id)
                with self._backfill_lock:
                    mono = self._backfill_state.get("started_mono")
                    el_s = round(max(0.0, time.monotonic() - float(mono)), 1) if mono else 0.0
                    self._backfill_state.update(
                        {
                            "running": False,
                            "phase": f"Błąd: {exc}",
                            "status": "error",
                            "finished_at": dt.datetime.now().astimezone().isoformat(),
                            "elapsed_s": el_s,
                            "error": str(exc),
                        }
                    )
                self._job_tracker().record_completed(
                    job_id=job_id,
                    kind="backfill",
                    label=f"Backfill czatów ({', '.join(plats) or 'all'})",
                    detail=str(exc)[:160],
                    tab="bridges",
                    subtab="backfill",
                    status="error",
                    elapsed_s=el_s,
                )

        if sync:
            _runner()
            return self.get_backfill_status()
        threading.Thread(target=_runner, name="admin-bridge-backfill", daemon=True).start()
        return self.get_backfill_status()

    def compress_chat_archives(
        self,
        *,
        max_batches: int = 8,
        platform: str | None = None,
        run_l3: bool = True,
        progress_cb: Any = None,
    ) -> dict[str, Any]:
        """On-demand compression of archived WA/Messenger/Signal chats -> L2 (Gemma + pgvector) -> L3 + KG."""
        job = DreamingJob(
            llm=self.llm,
            pg=self.pg,
            classifier=self.classifier,
            embedder=self.embedder,
        )
        chat_l2 = job.compress_chat_messages_to_l2(
            max_batches=max(1, min(int(max_batches), 40)),
            platform=platform or None,
            progress_cb=progress_cb,
        )
        l3_stats: dict[str, Any] = {
            "new_facts": 0,
            "updates": 0,
            "entities": 0,
            "relations": 0,
            "skipped": True,
        }
        if run_l3 and chat_l2.get("l2_sessions_created", 0) > 0:
            l3_stats = job.run_consolidation(kind="manual", lookback_days=1, lookback_hours=1, progress_cb=progress_cb)
        chat_stats = self.pg.admin_chat_apps_stats(include_vaults=self.debug_mode)
        remaining = sum(int(v.get("uncompressed_count") or 0) for v in chat_stats.values())
        return {
            **chat_l2,
            "l3": l3_stats,
            "remaining_uncompressed": remaining,
        }

    def _prune_staged_imports(self, *, ttl_s: float = 1800.0, max_items: int = 4) -> None:
        now_m = time.monotonic()
        with self._staged_imports_lock:
            to_drop = [
                sid
                for sid, rec in self._staged_imports.items()
                if (now_m - float(rec.get("created_mono") or 0.0)) > ttl_s
            ]
            if len(self._staged_imports) - len(to_drop) > max_items:
                ordered = sorted(
                    ((sid, float(rec.get("created_mono") or 0.0)) for sid, rec in self._staged_imports.items() if sid not in to_drop),
                    key=lambda kv: kv[1],
                )
                extra = len(ordered) - max_items
                to_drop.extend(sid for sid, _ in ordered[: max(0, extra)])
            for sid in to_drop:
                rec = self._staged_imports.pop(sid, None)
                if rec and rec.get("dir"):
                    shutil.rmtree(str(rec["dir"]), ignore_errors=True)

    def discard_staged_chat_import(self, staging_id: str) -> dict[str, Any]:
        sid = str(staging_id or "").strip()
        with self._staged_imports_lock:
            rec = self._staged_imports.pop(sid, None)
        if rec and rec.get("dir"):
            shutil.rmtree(str(rec["dir"]), ignore_errors=True)
        return {"ok": True, "discarded": bool(rec)}

    def stage_and_preview_chat_import(
        self,
        *,
        platform: str,
        raw_bytes: bytes | None = None,
        filename: str = "",
        extra_files: Sequence[tuple[str, bytes]] | None = None,
        owner_user_id: str = "przemek",
        scope: str = "",
        chat_name: str = "",
    ) -> dict[str, Any]:
        """Stage uploaded chat export file(s) once on disk and return interactive preview of chats & date spans."""
        plat = (platform or "").strip().lower()
        if plat not in ("messenger", "whatsapp"):
            raise ValueError(f"Nieobsługiwana platforma importu: {platform!r}")
        self._prune_staged_imports()

        res_ids = (
            self.pg.load_resident_bridge_identifiers(self._resident_phones())
            if hasattr(self.pg, "load_resident_bridge_identifiers")
            else None
        )
        override_fn = getattr(self.pg, "get_chat_scope_override", None)
        reg = self.hps.registry
        try:
            db_reg = self.pg.load_persons()
            if db_reg and db_reg.all():
                reg = db_reg
        except Exception:
            pass
        existing_chats: list[dict[str, Any]] = []
        try:
            if hasattr(self.pg, "list_archived_chats_with_scopes"):
                existing_chats = [
                    c for c in self.pg.list_archived_chats_with_scopes(include_vaults=True)
                    if str(c.get("platform") or "").lower() == plat
                ]
            elif hasattr(self.pg, "admin_list_archived_chats"):
                existing_chats = [
                    c for c in self.pg.admin_list_archived_chats(include_vaults=True, limit=400)
                    if str(c.get("platform") or "").lower() == plat
                ]
        except Exception:
            existing_chats = []

        persons_catalog: list[dict[str, Any]] = []
        try:
            if reg is not None and hasattr(reg, "all"):
                role_rank = {"resident": 0, "child": 1, "family": 2, "friend": 3}
                for p in sorted(
                    reg.all(),
                    key=lambda x: (role_rank.get(str(getattr(x, "role", "")).lower(), 9), str(getattr(x, "display_name", "")).lower()),
                ):
                    persons_catalog.append(
                        {
                            "person_id": str(p.person_id),
                            "display_name": str(p.display_name or p.person_id),
                            "role": str(getattr(p, "role", "") or ""),
                        }
                    )
        except Exception:
            persons_catalog = []

        if plat == "messenger":
            preview = preview_messenger_export(
                raw_bytes=raw_bytes,
                filename=filename or "messenger.zip",
                extra_files=extra_files,
                owner_user_id=owner_user_id or "przemek",
                scope=scope.strip() or None,
                store=self.pg,
                person_registry=reg,
                resident_identifiers=res_ids,
                scope_override_lookup=override_fn,
                existing_chats_lookup=existing_chats,
            )
        else:
            if not raw_bytes:
                raise ValueError("Wybierz plik .txt lub .zip z eksportem WhatsApp")
            preview = preview_whatsapp_export(
                raw_bytes=raw_bytes,
                filename=filename or "chat.txt",
                chat_name=chat_name,
                owner_user_id=owner_user_id or "przemek",
                scope=scope.strip() or None,
                store=self.pg,
                resident_identifiers=res_ids,
            )

        sid = uuid.uuid4().hex[:16]
        tdir = Path(tempfile.mkdtemp(prefix=f"alfred_chat_imp_{sid}_"))
        try:
            os.chmod(tdir, 0o700)
        except OSError:
            pass
        staged_main: Path | None = None
        staged_extra: list[tuple[str, Path]] = []
        total_sz = 0
        if extra_files:
            for idx, (fn_i, data_i) in enumerate(extra_files):
                p_i = tdir / f"f_{idx}.bin"
                p_i.write_bytes(data_i)
                staged_extra.append((str(fn_i or f"file_{idx}.json"), p_i))
                total_sz += len(data_i)
        elif raw_bytes:
            staged_main = tdir / "archive.bin"
            staged_main.write_bytes(raw_bytes)
            total_sz = len(raw_bytes)

        with self._staged_imports_lock:
            self._staged_imports[sid] = {
                "platform": plat,
                "filename": filename or ("messenger.zip" if plat == "messenger" else "chat.txt"),
                "dir": str(tdir),
                "main_path": str(staged_main) if staged_main else None,
                "extra_paths": [(n, str(p)) for n, p in staged_extra],
                "size_bytes": total_sz,
                "created_mono": time.monotonic(),
            }
        return {
            **preview,
            "staging_id": sid,
            "size_bytes": total_sz,
            "existing_chats": [
                {
                    "chat_id": str(c.get("chat_id") or ""),
                    "canonical_chat_id": str(c.get("canonical_chat_id") or c.get("chat_id") or ""),
                    "room_id": str(c.get("room_id") or ""),
                    "chat_name": str(c.get("chat_name") or c.get("chat_id") or ""),
                    "is_group": bool(c.get("is_group", False)),
                    "scope": str(c.get("scope") or "HOUSEHOLD"),
                    "messages_count": int(c.get("messages_count") or 0),
                }
                for c in existing_chats[:120]
            ],
            "persons_catalog": persons_catalog,
        }

    def import_staged_chat_archive(
        self,
        *,
        platform: str,
        staging_id: str,
        selected_chat_keys: Sequence[str] | None = None,
        chat_date_ranges: Mapping[str, Mapping[str, str]] | None = None,
        chat_targets: Mapping[str, Mapping[str, Any]] | None = None,
        chat_filter: str = "",
        chat_name_override: str = "",
        owner_user_id: str = "przemek",
        scope: str = "",
        lookback_days: int = 0,
        date_from: str = "",
        date_to: str = "",
    ) -> dict[str, Any]:
        sid = str(staging_id or "").strip()
        with self._staged_imports_lock:
            rec = self._staged_imports.get(sid)
            if rec is not None:
                rec["created_mono"] = time.monotonic()
        if rec is None:
            raise FileNotFoundError("Sesja podglądu pliku wygasła — wczytaj plik ponownie.")
        if rec.get("platform") != platform:
            raise ValueError("Niezgodna platforma dla podanego staging_id")

        raw_bytes: bytes | None = None
        extra_files: list[tuple[str, bytes]] | None = None
        if rec.get("main_path"):
            raw_bytes = Path(rec["main_path"]).read_bytes()
        elif rec.get("extra_paths"):
            extra_files = [(n, Path(p).read_bytes()) for n, p in rec["extra_paths"]]

        if platform == "messenger":
            return self.import_messenger_archive(
                raw_bytes=raw_bytes,
                filename=str(rec.get("filename") or "messenger.zip"),
                extra_files=extra_files,
                chat_filter=chat_filter,
                selected_chat_keys=selected_chat_keys,
                chat_date_ranges=chat_date_ranges,
                chat_targets=chat_targets,
                chat_name_override=chat_name_override,
                owner_user_id=owner_user_id,
                scope=scope,
                lookback_days=lookback_days,
                date_from=date_from,
                date_to=date_to,
            )

        if not raw_bytes:
            raise ValueError("Brak danych pliku WhatsApp")
        reg = self.hps.registry
        try:
            db_reg = self.pg.load_persons()
            if db_reg and db_reg.all():
                reg = db_reg
        except Exception:
            pass
        wa_existing: list[dict[str, Any]] = []
        try:
            if hasattr(self.pg, "list_archived_chats_with_scopes"):
                wa_existing = self.pg.list_archived_chats_with_scopes(include_vaults=True)
        except Exception:
            wa_existing = []
        with self._job_tracker().track(
            kind="wa_import",
            label="Import archiwum WhatsApp (wybrane czaty)",
            detail=f"{rec.get('filename') or 'eksport'} ({len(selected_chat_keys) if selected_chat_keys else 'wszystkie'} czatów)",
            tab="bridges",
            subtab="backfill",
            severity="blue",
        ) as jh:
            res = import_whatsapp_export(
                raw_bytes=raw_bytes,
                filename=str(rec.get("filename") or "chat.txt"),
                chat_name=chat_name_override,
                owner_user_id=owner_user_id or "przemek",
                scope=scope.strip() or None,
                lookback_days=int(lookback_days or 0),
                date_from=date_from,
                date_to=date_to,
                selected_chat_keys=selected_chat_keys,
                chat_date_ranges=chat_date_ranges,
                chat_targets=chat_targets,
                person_registry=reg,
                existing_chats_lookup=wa_existing,
                store=self.pg,
            )
            jh.finish_detail = f"Zaimportowano: {res.get('saved_new', 0)} (duplikaty: {res.get('duplicates_skipped', 0)})"
            return res

    def import_messenger_archive(
        self,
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
        scope: str = "",
        lookback_days: int = 0,
        date_from: str = "",
        date_to: str = "",
    ) -> dict[str, Any]:
        """Run offline Facebook / Messenger JSON/ZIP archive import with full PersonRegistry, scope & Jobs Tray tracking."""
        reg = self.hps.registry
        try:
            db_reg = self.pg.load_persons()
            if db_reg and db_reg.all():
                reg = db_reg
        except Exception:
            pass
        res_ids = (
            self.pg.load_resident_bridge_identifiers(self._resident_phones())
            if hasattr(self.pg, "load_resident_bridge_identifiers")
            else None
        )
        override_fn = getattr(self.pg, "get_chat_scope_override", None)
        existing_chats: list[dict[str, Any]] = []
        try:
            if hasattr(self.pg, "list_archived_chats_with_scopes"):
                existing_chats = self.pg.list_archived_chats_with_scopes(include_vaults=True)
            elif hasattr(self.pg, "admin_list_archived_chats"):
                existing_chats = self.pg.admin_list_archived_chats(include_vaults=True, limit=400)
        except Exception:
            existing_chats = []

        det_label = chat_filter or chat_name_override or filename or "archiwum Messengera"
        with self._job_tracker().track(
            kind="messenger_import",
            label="Import archiwum Messengera (JSON/ZIP)",
            detail=f"Parsowanie: {det_label}…",
            tab="bridges",
            subtab="backfill",
            severity="blue",
            model="Parser / PostgreSQL",
            model_key="cpu",
            unit="wątków",
            stage="Import Messengera",
        ) as jh:
            def _on_prog(p: dict[str, Any]) -> None:
                jh.update(
                    f"Wątek {p.get('threads_done', 0)}/{p.get('threads_total', '?')} ({p.get('current_chat', '')}) • "
                    f"nowe: {p.get('saved_new', 0)}, duplikaty: {p.get('duplicates_skipped', 0)}",
                    done=p.get("threads_done"),
                    total=p.get("threads_total"),
                    unit="wątków",
                )

            res = import_messenger_export(
                raw_bytes=raw_bytes,
                filename=filename,
                extra_files=extra_files,
                chat_filter=chat_filter,
                selected_chat_keys=selected_chat_keys,
                chat_date_ranges=chat_date_ranges,
                chat_targets=chat_targets,
                chat_name_override=chat_name_override,
                owner_user_id=owner_user_id or "przemek",
                scope=scope.strip() or None,
                lookback_days=int(lookback_days or 0),
                date_from=date_from,
                date_to=date_to,
                store=self.pg,
                person_registry=reg,
                resident_identifiers=res_ids,
                scope_override_lookup=override_fn,
                existing_chats_lookup=existing_chats,
                progress_cb=_on_prog,
            )
            jh.finish_done = int(res.get("saved_new") or 0)
            jh.finish_unit = "wiad."
            jh.finish_detail = (
                f"Czaty: {res.get('chats_matched', 0)} • zapisano: {res.get('saved_new', 0)} "
                f"(pominięto duplikatów: {res.get('duplicates_skipped', 0)})"
            )
            return res

    # --- Manual Dreaming Triggers (L1->L2, L2->L3, Weekly 90d Gemma/Qwen-Flash) ---

    def _dreaming_state_snapshot(self) -> dict[str, Any]:
        with self._dreaming_lock:
            st = dict(self._dreaming_state)
        mono = st.pop("started_mono", None)
        if st.get("running") and mono is not None:
            st["elapsed_s"] = round(max(0.0, time.monotonic() - float(mono)), 1)
        return st

    def _dreaming_available_models(self) -> list[dict[str, Any]]:
        gemini_ready = bool(getattr(self, "gemini", None) and str(getattr(self.gemini, "api_key", "") or "").strip())
        gemini_chain = list(self.gemini_router.profiles.get("deep_async", ())) if hasattr(self, "gemini_router") else []
        qwen_ready = bool(getattr(self.llm, "weekly_url", None) or (hasattr(self, "docker") and self.docker.available()))
        return [
            {
                "id": "gemma",
                "label": "Gemma-4-12B (lokalny, domyślny)",
                "short_label": "Gemma-4-12B",
                "available": True,
                "local": True,
                "swap_required": False,
                "note": "100% lokalnie (HOUSEHOLD + sejfy PRIVATE:*), bez pauzy Bociana.",
            },
            {
                "id": "bocian",
                "label": "Bocian S 1.01 (lokalny, szybki)",
                "short_label": "Bocian S 1.01",
                "available": True,
                "local": True,
                "swap_required": False,
                "note": "100% lokalnie na węźle 1 (HOUSEHOLD + sejfy PRIVATE:*); uwaga: dzieli slot z głosem/HA.",
            },
            {
                "id": "qwen-flash",
                "label": "Qwen3.8-Flash-Next (lokalny, głęboki — swap Bociana)",
                "short_label": "Qwen3.8-Flash",
                "available": qwen_ready,
                "local": True,
                "swap_required": not bool(getattr(self.llm, "weekly_url", None)),
                "note": "Najwyższa jakość łączenia wątków 100% lokalnie; pauzuje Bociana na ~6–10 min i automatycznie go przywraca.",
            },
            {
                "id": "gemini",
                "label": f"Gemini API (chmura — {', '.join(gemini_chain[:2]) or 'deep_async'})",
                "short_label": "Gemini API",
                "available": gemini_ready,
                "local": False,
                "swap_required": False,
                "models": gemini_chain,
                "note": "Szybka analiza L2→L3/Weekly dla HOUSEHOLD (z maskowaniem PII); surowe L1/czaty oraz sejfy PRIVATE:* zawsze pozostają lokalnie na Gemmie!",
            },
        ]

    def get_dreaming_status(self) -> dict[str, Any]:
        queues = (
            self.pg.dreaming_queue_summary(include_vaults=self.debug_mode)
            if hasattr(self.pg, "dreaming_queue_summary")
            else {}
        )
        return {
            "job": self._dreaming_state_snapshot(),
            "queues": queues,
            "models": self._dreaming_available_models(),
        }

    def start_dreaming_job(
        self,
        action: str,
        *,
        max_batches: int = 8,
        include_chats: bool = True,
        zone: str | None = None,
        lookback_days: int | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
        all_time: bool = False,
        range_preset: str | None = None,
        force: bool = False,
        only_pending: bool = False,
        engine: str = "gemma",
        sync: bool = False,
    ) -> dict[str, Any]:
        """Start a tracked manual dreaming job (`l1_to_l2`, `l2_to_l3`, `weekly`, or `full`) with chosen model & date range."""
        act = action.strip().lower()
        if act not in ("l1_to_l2", "l2_to_l3", "weekly", "full"):
            raise ValueError(f"Nieznany etap dreaming: {action!r}")

        eng = normalize_dreaming_engine(engine)
        if eng == "gemini" and not (getattr(self, "gemini", None) and str(getattr(self.gemini, "api_key", "") or "").strip()):
            raise ValueError("Wybrano Gemini API, ale brak skonfigurowanego klucza GEMINI_API_KEY.")

        default_days = 90 if act == "weekly" else (0 if act == "l1_to_l2" else 7)
        eff_all_flag = bool(all_time) or (str(range_preset or "").strip().lower() == "all")
        win = resolve_dreaming_date_window(
            lookback_days=lookback_days,
            date_from=date_from,
            date_to=date_to,
            all_time=eff_all_flag,
            default_days=default_days,
        )
        range_label = str(win["label"])
        eff_days = int(win["lookback_days"])
        eff_all = bool(win["all_time"])
        eff_from = win["date_from"]
        eff_to = win["date_to"]
        eff_batches = max(1, min(int(max_batches or 8), 500))

        from .job_tracker import (  # noqa: PLC0415
            get_schedule_lock_owner,
            refresh_schedule_lock,
            release_schedule_lock,
            try_acquire_schedule_lock,
        )

        r_cli = getattr(getattr(self, "privacy_store", None), "_r", None)
        sched_type = {"l2_to_l3": "hourly_l3", "l1_to_l2": "nightly", "weekly": "weekly", "full": "nightly"}[act]
        sched_ttl = 14400 if (act == "weekly" or eng == "qwen-flash" or eff_all or eff_days >= 180) else 3600
        _d_model_lbl, _d_model_key = dreaming_engine_meta(eng)
        if act == "l1_to_l2" and eng == "gemini":
            _d_model_lbl = "Gemma-4-12B (ochrona L1)"
            _d_model_key = "gemma"

        with self._dreaming_lock:
            if self._dreaming_state.get("running"):
                raise RuntimeError(
                    f"Zadanie dreaming ({self._dreaming_state.get('action')}) już działa — poczekaj na zakończenie."
                )
            job_id = f"dream-{uuid.uuid4().hex[:8]}"
            sched_owner = f"admin-ui:{sched_type}:{job_id}"
            if not try_acquire_schedule_lock(r_cli, sched_type, sched_owner, ttl_s=sched_ttl):
                cur_own = get_schedule_lock_owner(r_cli, sched_type) or "harmonogram"
                raise RuntimeError(
                    f"Poprzednie zadanie tego typu ({sched_type}) jeszcze trwa ({cur_own}) — nie uruchomiono nakładającego się zadania."
                )
            cancel_ev = self._get_dreaming_cancel_event()
            cancel_ev.clear()
            now_iso = dt.datetime.now().astimezone().isoformat()
            self._dreaming_state = {
                "running": True,
                "job_id": job_id,
                "action": act,
                "engine": eng,
                "model_label": _d_model_lbl,
                "date_from": eff_from,
                "date_to": eff_to,
                "lookback_days": eff_days,
                "all_time": eff_all,
                "range_label": range_label,
                "range_preset": (range_preset or "").strip() or None,
                "phase": f"Uruchamianie ({_d_model_lbl} • {range_label})…",
                "status": "running",
                "cancel_requested": False,
                "started_at": now_iso,
                "finished_at": None,
                "started_mono": time.monotonic(),
                "elapsed_s": 0.0,
                "result": None,
                "error": None,
            }

        def _set_phase(txt: str) -> None:
            with self._dreaming_lock:
                self._dreaming_state["phase"] = txt

        def _on_dream_prog(prog: dict[str, Any]) -> None:
            refresh_schedule_lock(r_cli, sched_type, sched_owner, ttl_s=sched_ttl)
            with self._dreaming_lock:
                self._dreaming_state["progress"] = dict(prog)
                if prog.get("detail"):
                    self._dreaming_state["phase"] = str(prog["detail"])

        def _runner() -> None:
            from .job_tracker import JobCancelledError, bind_job_cancel_check  # noqa: PLC0415

            cancel_ev = self._get_dreaming_cancel_event()
            try:
                with bind_job_cancel_check(lambda: cancel_ev.is_set() or self._job_tracker().is_cancelled(job_id)):
                    if eng == "qwen-flash" and not getattr(self.llm, "weekly_url", None):
                        _set_phase(
                            f"Swap Bocian → Qwen3.8-Flash-Next (ładowanie ~5–6 min) i Dreaming {act} ({range_label})…"
                        )
                        env_ov = {
                            "DREAMING_ACTION": act,
                            "DREAMING_ENGINE": "qwen-flash",
                            "DREAMING_DATE_FROM": eff_from or "",
                            "DREAMING_DATE_TO": eff_to or "",
                            "DREAMING_LOOKBACK_DAYS": str(eff_days),
                            "DREAMING_ALL_TIME": "1" if eff_all else "0",
                            "DREAMING_ONLY_PENDING": "1" if only_pending else "0",
                            "DREAMING_FORCE": "1" if force else "0",
                            "DREAMING_MAX_BATCHES": str(eff_batches),
                            "DREAMING_INCLUDE_CHATS": "1" if include_chats else "0",
                            "DREAMING_ZONE": (zone or "").strip(),
                            "DREAMING_SKIP_LOCK": "1",
                        }
                        res = self.docker.run_weekly_qwen_swap(env_overrides=env_ov)
                        w_res = res.get("worker_result") if isinstance(res, dict) else None
                        fin_done = (
                            int(w_res.get("l2_processed") or w_res.get("voice_l2_created", 0) + w_res.get("chat_l2_created", 0))
                            if isinstance(w_res, dict)
                            else None
                        )
                        fin_unit = "L2"
                        fin_det = f"Zakończono {act} na Qwen3.8-Flash ({range_label})"
                    else:
                        job = DreamingJob(
                            llm=self.llm,
                            pg=self.pg,
                            classifier=self.classifier,
                            embedder=self.embedder,
                            gemini=getattr(self, "gemini", None),
                            model_engine=eng,
                        )
                        max_l2_cap = 1200 if (eff_all or eff_days >= 180 or eff_from) else 300
                        if act == "l1_to_l2":
                            priv_note = " (surowe L1/czaty zawsze lokalnie na Gemmie)" if eng == "gemini" else ""
                            _set_phase(f"Kompresja L1 → L2 ({_d_model_lbl} • {range_label}){priv_note}…")
                            res = job.compress_l1_to_l2(
                                max_batches=eff_batches,
                                zone=(zone or "").strip() or None,
                                include_chats=bool(include_chats),
                                max_chat_batches=eff_batches,
                                date_from=eff_from,
                                date_to=eff_to,
                                lookback_days=eff_days,
                                all_time=eff_all,
                                model_engine=eng,
                                record_job=True,
                                progress_cb=_on_dream_prog,
                            )
                            fin_done = int(res.get("voice_l2_created") or 0) + int(res.get("chat_l2_created") or 0) + int(res.get("recompressed_l2") or 0)
                            fin_unit = "L2"
                            fin_det = f"L1→L2 ({_d_model_lbl}, {range_label}): utworzono {fin_done} L2 (głos: {res.get('voice_l2_created', 0)}, czaty: {res.get('chat_l2_created', 0)})"
                        elif act == "l2_to_l3":
                            _set_phase(
                                f"Konsolidacja L2 → L3 + KG ({_d_model_lbl} • {range_label} • "
                                f"{'wszystkie wątki' if force else 'tylko oczekujące'})…"
                            )
                            res = job.run_consolidation(
                                kind="manual",
                                lookback_days=eff_days,
                                date_from=eff_from,
                                date_to=eff_to,
                                all_time=eff_all,
                                strict_date_window=True,
                                model_engine=eng,
                                only_pending=not bool(force),
                                max_l2=max_l2_cap,
                                progress_cb=_on_dream_prog,
                            )
                            fin_done = int(res.get("l2_processed") or 0)
                            fin_unit = "L2"
                            fin_det = f"L2→L3 ({_d_model_lbl}, {range_label}): {fin_done} L2 • fakty: {res.get('new_facts', 0)}, encje KG: {res.get('entities', 0)}"
                        elif act == "full":
                            _set_phase(f"Pełny Dreaming 1/2: L1 → L2 ({range_label})…")
                            l1_res = job.compress_l1_to_l2(
                                max_batches=eff_batches,
                                zone=(zone or "").strip() or None,
                                include_chats=bool(include_chats),
                                max_chat_batches=eff_batches,
                                date_from=eff_from,
                                date_to=eff_to,
                                lookback_days=eff_days,
                                all_time=eff_all,
                                model_engine=eng,
                                record_job=True,
                                progress_cb=_on_dream_prog,
                            )
                            _set_phase(f"Pełny Dreaming 2/2: L2 → L3 + KG ({_d_model_lbl} • {range_label})…")
                            l2_res = job.run_consolidation(
                                kind="manual",
                                lookback_days=eff_days,
                                date_from=eff_from,
                                date_to=eff_to,
                                all_time=eff_all,
                                strict_date_window=True,
                                model_engine=eng,
                                only_pending=not bool(force),
                                max_l2=max_l2_cap,
                                progress_cb=_on_dream_prog,
                            )
                            res = {
                                "stage": "full",
                                "engine": eng,
                                "date_range": range_label,
                                "l1_to_l2": {k: v for k, v in l1_res.items() if k != "chat_l2"},
                                "l2_to_l3": l2_res,
                            }
                            l1_cnt = int(l1_res.get("voice_l2_created") or 0) + int(l1_res.get("chat_l2_created") or 0)
                            fin_done = int(l2_res.get("l2_processed") or 0)
                            fin_unit = "L2"
                            fin_det = f"Pełny ({_d_model_lbl}, {range_label}): +{l1_cnt} L2, skonsolidowano {fin_done} L2 → {l2_res.get('new_facts', 0)} faktów"
                        else:  # weekly
                            _set_phase(f"Głębokie Weekly Dreaming ({_d_model_lbl} • {range_label})…")
                            res = job.run_weekly_deep(
                                lookback_days=eff_days,
                                date_from=eff_from,
                                date_to=eff_to,
                                all_time=eff_all,
                                model_engine=eng,
                                only_pending=bool(only_pending),
                                max_l2=max_l2_cap,
                                progress_cb=_on_dream_prog,
                            )
                            fin_done = int(res.get("l2_processed") or 0)
                            fin_unit = "L2"
                            fin_det = f"Weekly ({_d_model_lbl}, {range_label}): {fin_done} L2 • fakty: {res.get('new_facts', 0)}, scalenia KG: {res.get('entity_merges', 0)}"

                with self._dreaming_lock:
                    mono = self._dreaming_state.get("started_mono")
                    el_s = round(max(0.0, time.monotonic() - float(mono)), 1) if mono else 0.0
                    self._dreaming_state.update(
                        {
                            "running": False,
                            "cancel_requested": False,
                            "phase": fin_det or "Zakończono pomyślnie",
                            "status": "done",
                            "finished_at": dt.datetime.now().astimezone().isoformat(),
                            "elapsed_s": el_s,
                            "result": res,
                            "error": None,
                        }
                    )
                self._job_tracker().record_completed(
                    job_id=job_id,
                    kind="dreaming",
                    label=f"Dreaming: {act} ({range_label})",
                    detail=fin_det or "Zakończono pomyślnie",
                    tab="memory",
                    subtab="dreaming",
                    status="done",
                    elapsed_s=el_s,
                    model=_d_model_lbl,
                    model_key=_d_model_key,
                    done=fin_done,
                    unit=fin_unit,
                )
            except JobCancelledError:
                with self._dreaming_lock:
                    mono = self._dreaming_state.get("started_mono")
                    el_s = round(max(0.0, time.monotonic() - float(mono)), 1) if mono else 0.0
                    prog_now = dict(self._dreaming_state.get("progress") or {})
                    done_so_far = prog_now.get("done")
                    phase_c = "⏹️ Zatrzymano ręcznie (dotychczas ukończone paczki zostały zapisane)"
                    self._dreaming_state.update(
                        {
                            "running": False,
                            "cancel_requested": False,
                            "phase": phase_c,
                            "status": "cancelled",
                            "finished_at": dt.datetime.now().astimezone().isoformat(),
                            "elapsed_s": el_s,
                            "error": None,
                        }
                    )
                self._job_tracker().clear_cancel(job_id)
                self._job_tracker().record_completed(
                    job_id=job_id,
                    kind="dreaming",
                    label=f"Dreaming: {act} ({range_label})",
                    detail=phase_c,
                    tab="memory",
                    subtab="dreaming",
                    status="cancelled",
                    elapsed_s=el_s,
                    model=_d_model_lbl,
                    model_key=_d_model_key,
                    done=int(done_so_far) if done_so_far is not None else None,
                    unit=str(prog_now.get("unit") or "L2"),
                )
            except Exception as exc:
                log.exception("Manual dreaming job %s (%s) failed", job_id, act)
                with self._dreaming_lock:
                    mono = self._dreaming_state.get("started_mono")
                    el_s = round(max(0.0, time.monotonic() - float(mono)), 1) if mono else 0.0
                    self._dreaming_state.update(
                        {
                            "running": False,
                            "phase": f"Błąd: {exc}",
                            "status": "error",
                            "finished_at": dt.datetime.now().astimezone().isoformat(),
                            "elapsed_s": el_s,
                            "error": str(exc),
                        }
                    )
                self._job_tracker().record_completed(
                    job_id=job_id,
                    kind="dreaming",
                    label=f"Dreaming: {act} ({range_label})",
                    detail=str(exc)[:160],
                    tab="memory",
                    subtab="dreaming",
                    status="error",
                    elapsed_s=el_s,
                    model=_d_model_lbl,
                    model_key=_d_model_key,
                )
            finally:
                release_schedule_lock(r_cli, sched_type, sched_owner)

        if sync:
            _runner()
            return self.get_dreaming_status()

        threading.Thread(target=_runner, name=f"admin-dreaming-{act}", daemon=True).start()
        return self.get_dreaming_status()

    # --- Local Polish Voice I/O (Piper / Wilga / Supertonic-3 / Pokka + Parakeet/Whisper STT, 100% offline) ---

    def _tts_models_dir(self) -> Path:
        return resolve_tts_models_dir()

    def _effective_global_tts(self) -> dict[str, Any]:
        """Read global TTS config prioritizing `.env` file over process env so UI always reflects live config."""
        raw_env = self.env_mgr._read_raw_map()
        raw_eng = raw_env.get("ALFRED_TTS_ENGINE", os.environ.get("ALFRED_TTS_ENGINE", "piper")).strip()
        try:
            engine = normalize_tts_engine(raw_eng)
        except ValueError:
            engine = "piper"
        raw_voice = raw_env.get("ALFRED_TTS_VOICE", os.environ.get("ALFRED_TTS_VOICE", "")).strip()
        if not raw_voice:
            if engine == "piper":
                pv = raw_env.get("ALFRED_PIPER_VOICE", os.environ.get("ALFRED_PIPER_VOICE", "pl_PL-darkman-medium")).strip()
                raw_voice = Path(pv or "pl_PL-darkman-medium").stem
            else:
                raw_voice = str(TTS_ENGINE_META[engine]["default_voice"])
        elif engine == "piper" and raw_voice.endswith(".onnx"):
            raw_voice = Path(raw_voice).stem
        try:
            steps = max(
                2,
                min(int(raw_env.get("ALFRED_SUPERTONIC_STEPS", os.environ.get("ALFRED_SUPERTONIC_STEPS", "8")) or "8"), 20),
            )
        except ValueError:
            steps = 8
        speed = normalize_tts_speed(
            raw_env.get("ALFRED_TTS_SPEED", os.environ.get("ALFRED_TTS_SPEED", str(DEFAULT_TTS_SPEED))),
            default=DEFAULT_TTS_SPEED,
        )
        return {
            "engine": engine,
            "voice": raw_voice,
            "speed": speed,
            "supertonic_steps": steps,
            "models_dir": str(self._tts_models_dir()),
        }

    def _stt_models_dir(self) -> str:
        return os.environ.get("ALFRED_STT_MODELS_DIR", "/models/stt").strip() or "/models/stt"

    def get_stt_config(self) -> dict[str, Any]:
        """Return active global dual-pass STT configuration + catalog of installed local models in `/models/stt`."""
        from audio.stt import discover_stt_models, normalize_stt_config  # noqa: PLC0415

        env_map = self.env_mgr._read_raw_map() if hasattr(self, "env_mgr") else {}
        raw: dict[str, Any] = {
            "backend": env_map.get("ALFRED_STT_BACKEND") or os.environ.get("ALFRED_STT_BACKEND") or "hybrid",
            "fast_model": env_map.get("ALFRED_STT_FAST_MODEL") or os.environ.get("ALFRED_STT_FAST_MODEL") or "small",
            "accurate_model": env_map.get("ALFRED_STT_ACCURATE_MODEL") or os.environ.get("ALFRED_STT_ACCURATE_MODEL") or "canary-1b-v2",
            "refine_mode": env_map.get("ALFRED_STT_REFINE_MODE") or os.environ.get("ALFRED_STT_REFINE_MODE") or "always",
            "guard_mode": env_map.get("ALFRED_STT_GUARD_MODE") or os.environ.get("ALFRED_STT_GUARD_MODE") or "guarded",
            "fast_threads": env_map.get("ALFRED_STT_FAST_THREADS") or os.environ.get("ALFRED_STT_FAST_THREADS") or 2,
            "accurate_threads": env_map.get("ALFRED_STT_ACCURATE_THREADS") or os.environ.get("ALFRED_STT_ACCURATE_THREADS") or 4,
            "accurate_beam": env_map.get("ALFRED_STT_ACCURATE_BEAM") or os.environ.get("ALFRED_STT_ACCURATE_BEAM") or 2,
            "fast_cpus": env_map.get("ALFRED_STT_FAST_CPUS") or os.environ.get("ALFRED_STT_FAST_CPUS") or "",
            "accurate_cpus": env_map.get("ALFRED_STT_ACCURATE_CPUS") or os.environ.get("ALFRED_STT_ACCURATE_CPUS") or "",
        }
        cfg = normalize_stt_config(raw)
        models = discover_stt_models(self._stt_models_dir())
        gw_health = None
        if getattr(self, "audio_gateway_url", "") and hasattr(self, "_use_remote_audio_gateway") and self._use_remote_audio_gateway():
            try:
                gw_raw = self._audio_gateway_json("/health", timeout=2.5)
                gw_health = {"ok": bool(gw_raw.get("status") == "ok" or gw_raw.get("ok")), **gw_raw}
            except Exception as exc:
                gw_health = {"ok": False, "error": str(exc)}
        return {
            **cfg,
            "models_dir": self._stt_models_dir(),
            "models": models,
            "gateway": gw_health,
        }

    def set_global_stt_config(self, body: Mapping[str, Any]) -> dict[str, Any]:
        """Validate & save global dual-pass STT models to `.env`, refresh local STT cache, and optionally restart audio-gateway + orchestrator."""
        from audio.stt import discover_stt_models, normalize_stt_config  # noqa: PLC0415

        cfg = normalize_stt_config(body)
        models = discover_stt_models(self._stt_models_dir())
        by_id = {m["id"]: m for m in models}
        p1_meta = by_id.get(cfg["pass1_model"])
        p2_meta = by_id.get(cfg["pass2_model"])
        if p1_meta and not p1_meta.get("installed") and cfg["pass1_model"] in ("parakeet-guarded", "parakeet-tdt-0.6b-v3", "canary-1b-v2", "tinyasr-pl-cs-sk"):
            raise ValueError(f"Model Pass 1 ({cfg['pass1_model']}) nie jest pobrany w {self._stt_models_dir()}")
        if p2_meta and not p2_meta.get("installed") and cfg["pass2_model"] in ("parakeet-tdt-0.6b-v3", "canary-1b-v2", "tinyasr-pl-cs-sk"):
            raise ValueError(f"Model Pass 2 ({cfg['pass2_model']}) nie jest pobrany w {self._stt_models_dir()}")

        updates = {
            "ALFRED_STT_BACKEND": cfg["backend"],
            "ALFRED_STT_FAST_MODEL": cfg["fast_model"],
            "ALFRED_STT_ACCURATE_MODEL": cfg["accurate_model"],
            "ALFRED_STT_REFINE_MODE": cfg["refine_mode"],
            "ALFRED_STT_GUARD_MODE": cfg["guard_mode"],
            "ALFRED_STT_FAST_THREADS": str(cfg["fast_threads"]),
            "ALFRED_STT_ACCURATE_THREADS": str(cfg["accurate_threads"]),
            "ALFRED_STT_ACCURATE_BEAM": str(cfg["accurate_beam"]),
        }
        for k, v in updates.items():
            os.environ[k] = v
        if hasattr(self, "env_mgr"):
            self.env_mgr.update(updates)
        # Drop lazy STT backend inside admin-ui so next local mic/voice-note immediately picks up the new model
        self._stt_backend = None

        restarted: dict[str, Any] = {}
        if bool(body.get("restart_services", True)) and hasattr(self, "docker"):
            for svc in ("audio-gateway", "orchestrator"):
                try:
                    restarted[svc] = self.docker.restart_service(svc)
                except Exception as exc:
                    restarted[svc] = {"ok": False, "error": str(exc)}
        return {
            "ok": True,
            **self.get_stt_config(),
            "restarted": restarted,
        }

    def get_tts_config(self) -> dict[str, Any]:
        """Return active global TTS engine/voice/speed plus full catalog of all 4 local engines & Polish voices."""
        cfg = self._effective_global_tts()
        engines = discover_tts_engines(self._tts_models_dir())
        if self._tts_override is not None:
            return {
                "engine": "mock",
                "voice": getattr(self._tts_override, "model_name", "mock"),
                "speed": cfg["speed"],
                "supertonic_steps": cfg["supertonic_steps"],
                "models_dir": cfg["models_dir"],
                "engines": engines,
                "active_installed": True,
            }
        active_meta = next((e for e in engines if e["id"] == cfg["engine"]), None)
        return {
            **cfg,
            "engines": engines,
            "active_installed": bool(active_meta and active_meta.get("installed")),
        }

    def set_global_tts_config(
        self,
        *,
        engine: str,
        voice: str = "",
        speed: float | None = None,
        supertonic_steps: int | None = None,
        restart_orchestrator: bool = True,
    ) -> dict[str, Any]:
        """Save global TTS engine + voice + speed to `.env`, refresh Admin UI & Proactive TTS, and restart orchestrator."""
        eng = normalize_tts_engine(engine)
        engines = discover_tts_engines(self._tts_models_dir())
        meta = next((e for e in engines if e["id"] == eng), None)
        if meta is None:
            raise ValueError(f"Nieznany silnik TTS: {engine!r}")
        if self._tts_override is None and not meta.get("installed"):
            missing = []
            if not meta.get("package_installed"):
                missing.append("pakiet Python w obrazie Docker")
            if not meta.get("weights_present"):
                missing.append(f"wagi modelu w {self._tts_models_dir()}")
            raise ValueError(f"Silnik TTS {eng!r} nie jest jeszcze gotowy (brak: {', '.join(missing)})")

        v_clean = (voice or "").strip()
        avail_voices = [str(v["id"]) for v in (meta.get("voices") or [])]
        if not v_clean:
            v_clean = str(meta.get("default_voice") or (avail_voices[0] if avail_voices else ""))
        elif avail_voices and v_clean not in avail_voices:
            raise ValueError(f"Nieznany głos {v_clean!r} dla silnika {eng} (dostępne: {', '.join(avail_voices[:12])})")

        cur = self._effective_global_tts()
        eff_steps = cur["supertonic_steps"]
        if supertonic_steps is not None:
            eff_steps = max(2, min(int(supertonic_steps), 20))
        eff_speed = cur["speed"]
        if speed is not None:
            eff_speed = normalize_tts_speed(speed, strict=True)

        updates: dict[str, Any] = {
            "ALFRED_TTS_ENGINE": eng,
            "ALFRED_TTS_VOICE": v_clean,
            "ALFRED_TTS_SPEED": f"{eff_speed:.2f}",
            "ALFRED_SUPERTONIC_STEPS": str(eff_steps),
        }
        if eng == "piper":
            updates["ALFRED_PIPER_VOICE"] = v_clean

        updated_keys = self.env_mgr.update(updates)
        self.reset_tts_cache()

        # Publish global TTS metadata to Redis for diagnostics / live inspection
        try:
            self.privacy_store._r.set(
                "alfred:config:tts",
                json.dumps(
                    {"engine": eng, "voice": v_clean, "speed": eff_speed, "supertonic_steps": eff_steps},
                    ensure_ascii=False,
                ),
            )
        except Exception:
            pass

        # Refresh proactive broker's TTS instance in admin-ui immediately & warm anti-silence fillers
        if self._tts_override is None:
            try:
                self.proactive_broker.tts = StreamingTTSSynthesizer(self.get_tts_backend())
            except Exception as exc:
                log.warning("Could not refresh proactive broker TTS after switch: %s", exc)
            threading.Thread(target=self.preload_fillers, name="admin-filler-rewarm", daemon=True).start()

        orchestrator_restarted = False
        if restart_orchestrator and self.docker and self.docker.available():
            try:
                self.docker.restart_service("orchestrator")
                orchestrator_restarted = True
            except Exception as exc:
                log.warning("Could not restart orchestrator after global TTS change: %s", exc)

        return {
            "ok": True,
            "updated": updated_keys,
            "orchestrator_restarted": orchestrator_restarted,
            **self.get_tts_config(),
        }

    def reset_tts_cache(self) -> None:
        with self._tts_lock:
            self._tts_cache.clear()
        with self._filler_lock:
            self._filler_cache.clear()

    def list_tts_voices(self, *, engine: str | None = None) -> list[dict[str, str]]:
        """List available voices for the active global TTS engine (or a requested engine)."""
        if self._tts_override is not None:
            return [{"id": getattr(self._tts_override, "model_name", "mock"), "label": "Test TTS"}]
        cfg = self._effective_global_tts()
        target_eng = normalize_tts_engine(engine) if engine else cfg["engine"]
        engines = discover_tts_engines(self._tts_models_dir())
        meta = next((e for e in engines if e["id"] == target_eng), None)
        if meta and meta.get("voices"):
            return list(meta["voices"])
        p_meta = next((e for e in engines if e["id"] == "piper"), None)
        return list(p_meta.get("voices") or []) if p_meta else []

    def default_tts_voice_id(self) -> str:
        return self._effective_global_tts()["voice"]

    def get_tts_backend(
        self,
        voice: str | None = None,
        *,
        engine: str | None = None,
        speed: float | None = None,
        supertonic_steps: int | None = None,
    ) -> Any:
        if self._tts_override is not None:
            return self._tts_override
        cfg = self._effective_global_tts()
        explicit_preview = bool((engine or "").strip())
        if explicit_preview:
            eff_eng = normalize_tts_engine(engine)
        else:
            eff_eng = cfg["engine"]
        eff_voice = (voice or "").strip()
        if not eff_voice:
            eff_voice = cfg["voice"] if eff_eng == cfg["engine"] else str(TTS_ENGINE_META[eff_eng]["default_voice"])
        # Backwards compatibility: if a legacy client passed a Piper voice id (`pl_PL-...`) while no engine specified
        if not explicit_preview and eff_voice.startswith("pl_PL-") and eff_eng != "piper":
            eff_eng = "piper"
        eff_steps = (
            max(2, min(int(supertonic_steps), 20))
            if supertonic_steps is not None
            else int(cfg["supertonic_steps"])
        )
        eff_speed = normalize_tts_speed(speed, strict=True) if speed is not None else float(cfg["speed"])
        cache_key = f"{eff_eng}:{eff_voice}:{eff_steps if eff_eng == 'supertonic-3' else 0}:{eff_speed:.2f}"
        with self._tts_lock:
            if cache_key in self._tts_cache:
                return self._tts_cache[cache_key]
            backend = create_tts_backend(
                engine=eff_eng,
                voice=eff_voice,
                speed=eff_speed,
                models_dir=self._tts_models_dir(),
                num_threads=4,
                supertonic_steps=eff_steps,
                allow_fallback=not explicit_preview,
            )
            self._tts_cache[cache_key] = backend
            log.info("Loaded local TTS backend %s (%d Hz, speed=%.2fx)", backend.model_name, backend.sample_rate, eff_speed)
            return backend

    def synthesize_tts_wav(
        self,
        text: str,
        *,
        voice: str | None = None,
        engine: str | None = None,
        speed: float | None = None,
        supertonic_steps: int | None = None,
    ) -> dict[str, Any]:
        cleaned = " ".join((text or "").split())
        if not cleaned:
            raise ValueError("Tekst do syntezy mowy nie może być pusty")
        eff_speed = normalize_tts_speed(speed, strict=True) if speed is not None else float(self._effective_global_tts()["speed"])
        backend = self.get_tts_backend(voice=voice, engine=engine, speed=eff_speed, supertonic_steps=supertonic_steps)
        res = backend.synthesize(cleaned)
        wav_bytes = res.to_wav_bytes()
        dur_ms = res.duration_ms
        rtf = round((res.latency_ms / dur_ms), 3) if dur_ms > 0 else 0.0
        return {
            "wav_b64": base64.b64encode(wav_bytes).decode("ascii"),
            "sample_rate": res.sample_rate,
            "duration_ms": dur_ms,
            "latency_ms": round(res.latency_ms, 1),
            "rtf": rtf,
            "speed": eff_speed,
            "model": res.model,
            "text": res.text,
        }

    def synthesize_chime_wav(self, kind: str = "confirm") -> dict[str, Any]:
        k = (kind or "confirm").strip().lower()
        if k == "ack":
            ch = make_chime_ack(sample_rate=22050)
        elif k == "error":
            ch = make_chime_error(sample_rate=22050)
        else:
            ch = make_chime_confirm(sample_rate=22050)
        return {
            "wav_b64": base64.b64encode(ch.to_wav_bytes()).decode("ascii"),
            "sample_rate": ch.sample_rate,
            "duration_ms": ch.duration_ms,
            "latency_ms": 0.0,
            "model": ch.model,
            "text": "",
            "is_chime": True,
            "kind": k if k in ("ack", "error") else "confirm",
        }

    def _filler_cache_key(self, voice: str | None = None) -> str:
        if self._tts_override is not None:
            return f"override:{getattr(self._tts_override, 'model_name', 'mock')}"
        cfg = self._effective_global_tts()
        eff_eng = cfg["engine"]
        eff_voice = (voice or "").strip() or cfg["voice"]
        if eff_voice.startswith("pl_PL-") and eff_eng != "piper":
            eff_eng = "piper"
        eff_steps = int(cfg["supertonic_steps"]) if eff_eng == "supertonic-3" else 0
        eff_speed = float(cfg["speed"])
        return f"{eff_eng}:{eff_voice}:{eff_steps}:{eff_speed:.2f}"

    def preload_fillers(
        self,
        voice: str | None = None,
        *,
        phrases: tuple[str, ...] = DEFAULT_FILLER_PHRASES,
    ) -> int:
        """Pre-synthesize short Polish anti-silence fillers into RAM (0 ms playback latency, parity with VoiceWorker)."""
        key = self._filler_cache_key(voice=voice)
        with self._filler_lock:
            existing = self._filler_cache.get(key)
            if existing:
                return len(existing)
        backend = self.get_tts_backend(voice=voice)
        built: list[dict[str, Any]] = []
        for phrase in phrases:
            try:
                res = backend.synthesize(phrase)
                if not res.pcm16:
                    continue
                wav_b64 = base64.b64encode(res.to_wav_bytes()).decode("ascii")
                built.append(
                    {
                        "wav_b64": wav_b64,
                        "sample_rate": res.sample_rate,
                        "duration_ms": res.duration_ms,
                        "latency_ms": 0.0,
                        "model": res.model,
                        "text": phrase,
                        "is_filler": True,
                    }
                )
            except Exception as exc:
                log.warning("Admin filler pre-synthesis failed for %r: %s", phrase, exc)
        if built:
            with self._filler_lock:
                self._filler_cache[key] = built
            log.info("Preloaded %d anti-silence voice fillers in RAM for %s", len(built), key)
        return len(built)

    def next_filler_wav(self, voice: str | None = None) -> dict[str, Any] | None:
        """Return next pre-cached filler WAV payload in ~0 ms (round-robin, auto-populates if cold)."""
        key = self._filler_cache_key(voice=voice)
        with self._filler_lock:
            items = self._filler_cache.get(key)
        if not items:
            self.preload_fillers(voice=voice)
            with self._filler_lock:
                items = self._filler_cache.get(key)
        if not items:
            return None
        with self._filler_lock:
            item = dict(items[self._filler_idx % len(items)])
            self._filler_idx += 1
        return item

    def next_filler_text(self) -> str:
        """Return next short Polish filler phrase round-robin (text-only simulation mode)."""
        with self._filler_lock:
            phrase = DEFAULT_FILLER_PHRASES[self._filler_idx % len(DEFAULT_FILLER_PHRASES)]
            self._filler_idx += 1
        return phrase

    def get_stt_backend(self) -> Any:
        if self._stt_backend is not None:
            return self._stt_backend
        with self._stt_lock:
            if self._stt_backend is None:
                stt = build_local_voice_note_stt()
                if stt is None:
                    raise RuntimeError("Lokalny model polskiego STT jest niedostępny")
                self._stt_backend = stt
        return self._stt_backend

    def reset_stt_backend(self) -> None:
        with self._stt_lock:
            self._stt_backend = None

    def _accurate_stt_model_name(self) -> str:
        raw_env = self.env_mgr._read_raw_map()
        val = raw_env.get(
            "ALFRED_STT_ACCURATE_MODEL",
            os.environ.get("ALFRED_STT_ACCURATE_MODEL", "canary-1b-v2"),
        ).strip()
        return val

    def _accurate_stt_label(self, mname: str | None = None) -> str:
        raw = (mname if mname is not None else self._accurate_stt_model_name()) or "canary-1b-v2"
        if ":" in raw:
            return raw
        if raw.lower().startswith("canary"):
            return f"sherpa-onnx:{raw}"
        return f"faster-whisper:{raw}"

    def _has_accurate_stt_available(self) -> bool:
        if self._stt_accurate_override is not None or self._stt_accurate_backend is not None:
            return True
        if self._stt_backend is not None and not hasattr(self._stt_backend, "primary") and type(self._stt_backend).__name__.startswith("_"):
            # Unit test injected mock fast STT without an accurate backend -> skip heavy real model load
            return False
        mname = self._accurate_stt_model_name()
        if not mname or mname.lower() in ("none", "off", "disabled", "0"):
            return False
        stt_root = Path(os.environ.get("ALFRED_STT_MODELS_DIR", "/models/stt"))
        if not stt_root.is_dir():
            return False
        # Verify cached model directory exists locally (strictly offline, never downloads during request)
        low = mname.lower().replace("sherpa-onnx:", "").replace("faster-whisper:", "")
        return any(low in p.name.lower() for p in stt_root.iterdir())

    def get_accurate_stt_backend(self) -> Any:
        """Lazily load accurate Polish Pass-2 STT (`sherpa-onnx:canary-1b-v2` or `faster-whisper:large-v3-turbo` INT8)."""
        if self._stt_accurate_override is not None:
            return self._stt_accurate_override
        with self._stt_accurate_lock:
            if not self._stt_accurate_init_attempted:
                self._stt_accurate_init_attempted = True
                mname = self._accurate_stt_model_name()
                if mname and mname.lower() not in ("none", "off", "disabled", "0") and self._has_accurate_stt_available():
                    threads = max(1, min(int(os.environ.get("ALFRED_STT_ACCURATE_THREADS", "4") or "4"), 8))
                    models_dir = os.environ.get("ALFRED_STT_MODELS_DIR", "/models/stt")
                    clean_name = mname.split(":", 1)[1].strip() if ":" in mname else mname
                    try:
                        if clean_name.lower().startswith("canary"):
                            canary_dir = os.path.join(models_dir, clean_name)
                            self._stt_accurate_backend = SherpaOnnxBackend(
                                model_name=clean_name,
                                model_dir=canary_dir,
                                model_type="nemo_canary",
                                num_threads=threads,
                                dictionary=self._house_dict,
                            )
                        else:
                            self._stt_accurate_backend = FasterWhisperBackend(
                                clean_name,
                                compute_type="int8",
                                cpu_threads=threads,
                                beam_size=2,
                                download_root=models_dir,
                                dictionary=self._house_dict,
                            )
                        log.info("Loaded 2nd-pass accurate Polish STT backend: %s (int8, beam=3, threads=%d)", self._stt_accurate_backend.model_name, threads)
                    except Exception as exc:
                        log.warning("Could not load accurate 2nd-pass STT (%s): %s", mname, exc)
                        self._stt_accurate_backend = None
            return self._stt_accurate_backend

    def _ensure_stt_refine_worker(self) -> None:
        with self._stt_refine_lock:
            if self._stt_refine_worker_started:
                return
            self._stt_refine_worker_started = True
            t = threading.Thread(target=self._stt_refine_loop, name="admin-stt-accurate", daemon=True)
            t.start()

    def _update_inbox_clip_refined_text(self, clip_id: str | None, text_refined: str, model_name: str) -> None:
        if not clip_id or not text_refined:
            return
        inbox = self._voiceprint_inbox_root()
        if inbox is None or not inbox.is_dir():
            return
        with self._speaker_lock:
            items = self._read_inbox_meta(inbox)
            changed = False
            for it in items:
                if it.get("clip_id") == clip_id:
                    it["text_fast"] = it.get("text_fast") or it.get("text") or ""
                    it["text"] = text_refined[:260]
                    it["stt_model_refined"] = model_name
                    changed = True
                    break
            if changed:
                self._write_inbox_meta(inbox, items)

    def _apply_refinement_to_l1(self, rec: dict[str, Any]) -> None:
        ext_uid = str(rec.get("external_utterance_id") or "").strip()
        latest_full, _ = self._local_coalescer.get_full_texts(ext_uid, fallback_text="")
        text_ref = str(latest_full or rec.get("full_text_refined") or rec.get("text_refined") or "").strip()
        model_ref = str(rec.get("model") or "accurate").strip()
        if not ext_uid or not text_ref or rec.get("l1_applied"):
            return
        try:
            if hasattr(self.pg, "apply_l1_refinement"):
                self.pg.apply_l1_refinement(
                    external_utterance_id=ext_uid,
                    text_refined=text_ref,
                    stt_model_refined=model_ref,
                    confidence=rec.get("confidence"),
                )
            try:
                self.l1_stream.publish_refined(
                    utterance_id=ext_uid,
                    zone=str(rec.get("zone") or "biuro"),
                    speaker=str(rec.get("speaker") or "unknown"),
                    text=text_ref,
                    stt_model=model_ref,
                    confidence=rec.get("confidence"),
                    ts=time.time(),
                )
            except Exception:
                pass
            rec["l1_applied"] = True
        except Exception as exc:
            log.debug("Could not apply L1 refinement for %s: %s", ext_uid, exc)

    def _stt_refine_loop(self) -> None:
        """Background 2nd-pass accurate Polish STT loop (never blocks live voice/chat responses)."""
        while True:
            task = self._stt_refine_q.get()
            if task is None:
                self._stt_refine_q.task_done()
                break
            job_id = str(task["job_id"])
            self._stt_refine_busy = True
            try:
                acc_backend = self.get_accurate_stt_backend()
                if acc_backend is None:
                    with self._stt_refine_lock:
                        rec = self._stt_refine_results.get(job_id)
                        if rec is not None:
                            rec["status"] = "skipped"
                            rec["reason"] = "accurate_model_unavailable"
                    continue
                t0 = time.monotonic()
                res = acc_backend.transcribe(task["pcm16"], language="pl")
                dt_ms = round((time.monotonic() - t0) * 1000, 1)
                refined = self._house_dict.normalize(getattr(res, "text", "") or "")
                is_hall = bool(getattr(res, "is_hallucination", False)) or is_hallucination(refined)
                fast_text = str(task.get("fast_text") or "")
                is_valid = (not is_hall) and bool(refined)
                eff_text = refined if is_valid else fast_text
                model_used = str(getattr(res, "model", None) or getattr(acc_backend, "model_name", "accurate"))
                conf = round(float(getattr(res, "confidence", 0.9)), 3)
                changed = eff_text.strip() != fast_text.strip()
                t_uid = str(task.get("utterance_id") or "").strip()
                t_cidx = int(task.get("chunk_index", 0))
                if t_uid and is_valid:
                    full_refined, full_fast, full_changed = self._local_coalescer.apply_chunk_refinement(
                        t_uid, t_cidx, eff_text
                    )
                    changed = changed or full_changed
                elif t_uid:
                    full_refined, full_fast = self._local_coalescer.get_full_texts(t_uid, fallback_text=eff_text)
                else:
                    full_refined, full_fast = eff_text, fast_text
                clip_id: str | None = None
                with self._stt_refine_lock:
                    rec = self._stt_refine_results.get(job_id)
                    if rec is not None:
                        rec.update(
                            {
                                "status": "done",
                                "text_refined": eff_text,
                                "full_text_refined": full_refined,
                                "fast_text": fast_text,
                                "full_fast_text": full_fast,
                                "changed": changed,
                                "model": model_used,
                                "confidence": conf,
                                "latency_ms": dt_ms,
                                "finished_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
                            }
                        )
                        clip_id = rec.get("inbox_clip_id")
                        rec_copy = rec
                    else:
                        rec_copy = None
                if rec_copy is not None and eff_text:
                    self._apply_refinement_to_l1(rec_copy)
                    if clip_id:
                        self._update_inbox_clip_refined_text(clip_id, eff_text, model_used)
            except Exception as exc:
                log.warning("Background 2nd-pass STT failed for %s: %s", job_id, exc)
                with self._stt_refine_lock:
                    rec = self._stt_refine_results.get(job_id)
                    if rec is not None:
                        rec["status"] = "error"
                        rec["error"] = str(exc)[:160]
            finally:
                self._stt_refine_busy = False
                self._stt_refine_q.task_done()

    def _enqueue_stt_refinement(
        self,
        *,
        pcm16: bytes,
        fast_text: str,
        fast_confidence: float,
        fast_model: str,
        duration_ms: int,
        zone: str = "biuro",
        speaker: str = "unknown",
        inbox_clip_id: str | None = None,
        utterance_id: str | None = None,
        chunk_index: int = 0,
        full_fast_text: str | None = None,
        merged: bool = False,
    ) -> tuple[str | None, str | None]:
        """Enqueue a non-blocking 2nd-pass accurate STT job; returns (job_id, accurate_model_label)."""
        if not self._has_accurate_stt_available():
            return None, None
        fast_tr = TranscriptionResult(
            text=fast_text,
            model=fast_model,
            confidence=fast_confidence,
            latency_ms=0.0,
            is_hallucination=is_hallucination(fast_text),
        )
        if not self._dual_pass_policy.should_refine(fast_tr, duration_ms=duration_ms):
            return None, None
        self._ensure_stt_refine_worker()
        job_id = f"ref_{uuid.uuid4().hex[:10]}"
        acc_label = (
            getattr(self._stt_accurate_backend, "model_name", None)
            or self._accurate_stt_label()
        )
        rec = {
            "job_id": job_id,
            "status": "pending",
            "utterance_id": utterance_id,
            "chunk_index": int(chunk_index),
            "merged": bool(merged),
            "fast_text": fast_text,
            "full_fast_text": full_fast_text or fast_text,
            "text_refined": None,
            "full_text_refined": None,
            "changed": False,
            "model": acc_label,
            "confidence": None,
            "latency_ms": None,
            "zone": zone,
            "speaker": speaker,
            "inbox_clip_id": inbox_clip_id,
            "external_utterance_id": None,
            "l1_applied": False,
            "created_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        }
        with self._stt_refine_lock:
            self._stt_refine_results[job_id] = rec
            self._stt_refine_order.append(job_id)
            while len(self._stt_refine_order) > 200:
                old_id = self._stt_refine_order.pop(0)
                self._stt_refine_results.pop(old_id, None)
        try:
            self._stt_refine_q.put_nowait(
                {
                    "job_id": job_id,
                    "pcm16": pcm16,
                    "fast_text": fast_text,
                    "utterance_id": utterance_id,
                    "chunk_index": int(chunk_index),
                }
            )
        except queue.Full:
            with self._stt_refine_lock:
                self._stt_refine_results.pop(job_id, None)
            return None, None
        return job_id, acc_label

    def _use_remote_audio_gateway(self) -> bool:
        """Use the single unified `audio-gateway` HTTP Push pipeline whenever configured (and not overridden in tests)."""
        return bool(self.audio_gateway_url) and self._stt_override is None and self._stt_accurate_override is None

    def _audio_gateway_json(
        self,
        path: str,
        *,
        method: str = "GET",
        body: dict[str, Any] | None = None,
        timeout: float = 25.0,
    ) -> dict[str, Any]:
        headers = {"Accept": "application/json"}
        if body is not None:
            headers["Content-Type"] = "application/json"
        if self.audio_gateway_token:
            headers["Authorization"] = f"Bearer {self.audio_gateway_token}"
        req = urllib.request.Request(
            f"{self.audio_gateway_url}{path}",
            data=json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None,
            headers=headers,
            method=method,
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            return json.loads(raw) if raw else {}

    def _enrich_biometrics_names(self, bio: dict[str, Any]) -> dict[str, Any]:
        out = dict(bio or {})
        det = str(out.get("detected_speaker") or "unknown").strip().lower()
        if is_unknown_cluster_id(det):
            out["detected_name"] = format_cluster_display_name(det)
            out["is_unknown_cluster"] = True
            out["cluster_id"] = det
            out["confident"] = False
        elif det and det != "unknown":
            prof = self.hps.registry.get(det)
            if prof is not None:
                out["detected_name"] = prof.display_name
            out.setdefault("is_unknown_cluster", False)
        else:
            out.setdefault("is_unknown_cluster", False)
        return out

    def link_stt_refinement_l1(
        self,
        job_id: str | None,
        *,
        external_utterance_id: str | None,
        speaker: str = "unknown",
        zone: str = "biuro",
    ) -> None:
        """Attach an L1 `external_utterance_id` to an in-flight or finished 2nd-pass STT job."""
        if not job_id or not external_utterance_id:
            return
        if self._use_remote_audio_gateway():
            try:
                self._audio_gateway_json(
                    "/v1/refinements/link",
                    method="POST",
                    body={
                        "job_id": str(job_id),
                        "external_utterance_id": str(external_utterance_id),
                        "speaker": speaker,
                        "zone": zone,
                    },
                    timeout=5.0,
                )
            except Exception as exc:
                log.debug("Remote AudioGateway refinement link failed for %s: %s", job_id, exc)
            return
        rec_ready: dict[str, Any] | None = None
        with self._stt_refine_lock:
            rec = self._stt_refine_results.get(job_id)
            if rec is None:
                return
            rec["external_utterance_id"] = str(external_utterance_id)
            if speaker:
                rec["speaker"] = speaker
            if zone:
                rec["zone"] = zone
            if rec.get("status") == "done" and not rec.get("l1_applied"):
                rec_ready = rec
        if rec_ready is not None:
            self._apply_refinement_to_l1(rec_ready)

    def get_stt_refinements(self, job_ids: list[str]) -> dict[str, dict[str, Any]]:
        clean_ids = [jid.strip() for jid in job_ids[:50] if jid and jid.strip()]
        if not clean_ids:
            return {}
        if self._use_remote_audio_gateway():
            try:
                qs = urllib.parse.urlencode({"ids": ",".join(clean_ids)})
                data = self._audio_gateway_json(f"/v1/refinements?{qs}", method="GET", timeout=5.0)
                jobs = dict(data.get("jobs") or {})
                for jid, rec in jobs.items():
                    if isinstance(rec, dict) and rec.get("status") == "done" and rec.get("text_refined"):
                        with self._stt_refine_lock:
                            clip_id = self._remote_refine_clips.pop(jid, None)
                        if clip_id:
                            self._update_inbox_clip_refined_text(
                                clip_id,
                                str(rec["text_refined"]),
                                str(rec.get("model") or "accurate"),
                            )
                return jobs
            except Exception as exc:
                log.debug("Remote AudioGateway refinements poll failed: %s", exc)
                return {}
        out: dict[str, dict[str, Any]] = {}
        with self._stt_refine_lock:
            for jid in clean_ids:
                rec = self._stt_refine_results.get(jid)
                if rec is not None:
                    out[jid] = {
                        "job_id": rec["job_id"],
                        "status": rec["status"],
                        "utterance_id": rec.get("utterance_id"),
                        "chunk_index": int(rec.get("chunk_index", 0)),
                        "merged": bool(rec.get("merged", False)),
                        "fast_text": rec["fast_text"],
                        "full_fast_text": rec.get("full_fast_text") or rec["fast_text"],
                        "text_refined": rec["text_refined"],
                        "full_text_refined": rec.get("full_text_refined") or rec["text_refined"],
                        "changed": bool(rec.get("changed", False)),
                        "model": rec["model"],
                        "confidence": rec["confidence"],
                        "latency_ms": rec["latency_ms"],
                        "l1_applied": bool(rec.get("l1_applied", False)),
                    }
        return out

    def get_speaker_identifier(self) -> SpeakerIdentifier | None:
        """Lazily load local CPU ONNX voice biometrics (CAM++_LM) + persisted local voiceprints & config.json."""
        if self._speaker_override is not None:
            return self._speaker_override
        with self._speaker_lock:
            if not self._speaker_init_attempted:
                self._speaker_init_attempted = True
                try:
                    raw_env = self.env_mgr._read_raw_map()
                    vp_file_raw = (
                        raw_env.get("ALFRED_VOICEPRINTS_FILE")
                        or os.environ.get("ALFRED_VOICEPRINTS_FILE")
                        or "/data/voiceprints/profiles.json"
                    ).strip()
                    vp_path = Path(vp_file_raw)
                    persisted_cfg = load_biometrics_config(vp_path.parent)
                    th_raw = persisted_cfg.get("threshold") or raw_env.get("ALFRED_SPEAKER_THRESHOLD") or os.environ.get("ALFRED_SPEAKER_THRESHOLD")
                    mg_raw = persisted_cfg.get("min_margin") if "min_margin" in persisted_cfg else (raw_env.get("ALFRED_SPEAKER_MIN_MARGIN") or os.environ.get("ALFRED_SPEAKER_MIN_MARGIN"))
                    cl_raw = persisted_cfg.get("cluster_threshold") or raw_env.get("ALFRED_CLUSTER_THRESHOLD") or os.environ.get("ALFRED_CLUSTER_THRESHOLD")
                    th = float(th_raw) if th_raw is not None else DEFAULT_SPEAKER_THRESHOLD
                    mg = float(mg_raw) if mg_raw is not None else DEFAULT_SPEAKER_MIN_MARGIN
                    cl_th = float(cl_raw) if cl_raw is not None else DEFAULT_CLUSTER_THRESHOLD
                    self._speaker_id = create_default_speaker_identifier(
                        profiles_path=vp_path,
                        threshold=th,
                        min_margin=mg,
                        cluster_threshold=cl_th,
                    )
                except Exception as exc:
                    log.warning("Could not initialize local speaker biometrics: %s", exc)
                    self._speaker_id = None
            elif self._speaker_id is not None:
                self._speaker_id.reload_if_changed()
            return self._speaker_id

    def _bump_biometrics_version(self) -> None:
        self._bio_summary_cache = None
        try:
            self.privacy_store._r.incr("alfred:biometrics:version")
        except Exception:
            pass

    def _display_name_for_speaker(self, person_id: str) -> str:
        pid = (person_id or "").strip().lower()
        if not pid or pid == "unknown":
            return "Nieznany głos"
        if is_unknown_cluster_id(pid):
            return format_cluster_display_name(pid)
        prof = self.hps.registry.get(pid)
        return prof.display_name if prof is not None else pid

    def _get_unknown_cluster_store(self) -> UnknownSpeakerClusterStore | None:
        sid = self.get_speaker_identifier()
        if sid is not None and sid.cluster_store is not None:
            return sid.cluster_store
        sroot = self._voiceprint_samples_root()
        if sroot is not None:
            return UnknownSpeakerClusterStore(sroot.parent)
        return None

    def identify_speaker_pcm(
        self,
        pcm16: bytes,
        *,
        allow_cluster: bool = True,
        allow_create: bool = True,
        allow_mutate: bool = True,
        zone: str = "",
        text_preview: str = "",
    ) -> dict[str, Any]:
        """Run 100% local voice biometrics + optional continuous unknown clustering (never leaks embeddings)."""
        sid = self.get_speaker_identifier()
        if sid is None:
            return {
                "available": False,
                "model": None,
                "enrolled_count": 0,
                "enrolled_persons": [],
                "detected_speaker": "unknown",
                "detected_name": "Nieznany głos",
                "score": 0.0,
                "margin": 0.0,
                "confident": False,
                "is_unknown_cluster": False,
                "threshold": DEFAULT_SPEAKER_THRESHOLD,
                "min_margin": DEFAULT_SPEAKER_MIN_MARGIN,
                "cluster_threshold": DEFAULT_CLUSTER_THRESHOLD,
                "scores": {},
                "latency_ms": 0.0,
                "reason": "model_unavailable",
            }
        res = sid.identify_dict(
            pcm16,
            zone=zone,
            text_preview=text_preview,
            allow_cluster=allow_cluster,
            allow_create=allow_create,
            allow_mutate=allow_mutate,
        )
        res["second_best_id"] = res.get("second_best")
        return self._enrich_biometrics_names(res)

    def _voiceprint_samples_root(self) -> Path | None:
        sid = self.get_speaker_identifier()
        if sid is not None and sid.profiles_path is not None:
            return sid.profiles_path.parent / "samples"
        try:
            env_vp = self.env_mgr._read_raw_map().get("ALFRED_VOICEPRINTS_FILE", "").strip()
        except Exception:
            env_vp = ""
        env_p = env_vp or os.environ.get("ALFRED_VOICEPRINTS_FILE", "").strip()
        if env_p:
            return Path(env_p).parent / "samples"
        return None

    def _voiceprint_inbox_root(self) -> Path | None:
        sroot = self._voiceprint_samples_root()
        return (sroot.parent / "inbox") if sroot is not None else None

    def _read_inbox_meta(self, inbox_root: Path) -> list[dict[str, Any]]:
        mpath = inbox_root / "clips.json"
        if not mpath.is_file():
            return []
        try:
            raw = json.loads(mpath.read_text(encoding="utf-8"))
            return [x for x in raw if isinstance(x, dict)] if isinstance(raw, list) else []
        except Exception:
            return []

    def _write_inbox_meta(self, inbox_root: Path, items: list[dict[str, Any]]) -> None:
        mpath = inbox_root / "clips.json"
        tmp = mpath.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, mpath)
        self._bio_summary_cache = None
        try:
            os.chmod(mpath, 0o600)
        except OSError:
            pass

    def _capture_biometrics_inbox_clip(
        self,
        pcm16: bytes,
        *,
        source: str,
        text: str = "",
        zone: str = "biuro",
        bio: dict[str, Any] | None = None,
        l1_utterance_id: int | None = None,
        max_clips: int = 30,
    ) -> dict[str, Any] | None:
        """Save a recent spoken clip to the STRICT_LOCAL ring-buffer inbox for post-factum attribution."""
        inbox = self._voiceprint_inbox_root()
        if inbox is None or not pcm16:
            return None
        audio_ms = int(len(pcm16) / 32)
        if audio_ms < 700:
            return None
        rms = pcm16_rms(pcm16)
        if rms < 120.0:
            return None
        inbox.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(inbox.parent, 0o700)
            os.chmod(inbox, 0o700)
        except OSError:
            pass
        stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d_%H%M%S")
        clip_id = f"{stamp}_{uuid.uuid4().hex[:6]}"
        wav_bytes = self._pcm16_to_wav_bytes(pcm16, sample_rate=16000)
        wav_path = inbox / f"{clip_id}.wav"
        wav_path.write_bytes(wav_bytes)
        try:
            os.chmod(wav_path, 0o600)
        except OSError:
            pass
        b = bio or {}
        rec = {
            "clip_id": clip_id,
            "created_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
            "source": (source or "mic").strip().lower()[:24],
            "zone": (zone or "biuro").strip()[:32],
            "text": " ".join((text or "").split())[:260],
            "duration_ms": audio_ms,
            "rms": round(float(rms), 1),
            "size_bytes": len(wav_bytes),
            "detected_speaker": str(b.get("detected_speaker") or "unknown"),
            "detected_name": str(b.get("detected_name") or "Nieznany głos"),
            "score": round(float(b.get("score") or 0.0), 4),
            "margin": round(float(b.get("margin") or 0.0), 4),
            "confident": bool(b.get("confident", False)),
            "reason": str(b.get("reason") or ""),
            "scores": dict(b.get("scores") or {}),
            "l1_utterance_id": int(l1_utterance_id) if l1_utterance_id is not None else None,
            "assigned_person_id": None,
            "assigned_at": None,
        }
        with self._speaker_lock:
            items = self._read_inbox_meta(inbox)
            items.insert(0, rec)
            while len(items) > max_clips:
                dropped = items.pop()
                did = str(dropped.get("clip_id") or "")
                if did:
                    try:
                        (inbox / f"{did}.wav").unlink(missing_ok=True)
                    except OSError:
                        pass
            self._write_inbox_meta(inbox, items)
        return rec

    def _link_inbox_clip_l1(self, clip_id: str | None, l1_utterance_id: int | None) -> None:
        if not clip_id or l1_utterance_id is None:
            return
        inbox = self._voiceprint_inbox_root()
        if inbox is None or not inbox.is_dir():
            return
        with self._speaker_lock:
            items = self._read_inbox_meta(inbox)
            changed = False
            for it in items:
                if it.get("clip_id") == clip_id:
                    it["l1_utterance_id"] = int(l1_utterance_id)
                    changed = True
                    break
            if changed:
                self._write_inbox_meta(inbox, items)

    @staticmethod
    def _is_inbox_clip_unassigned(item: dict[str, Any]) -> bool:
        """True only for clips that actually need post-factum review (neither manually assigned nor confidently recognized)."""
        return not bool(item.get("assigned_person_id")) and not bool(item.get("confident", False))

    def list_biometrics_inbox(
        self,
        *,
        only_unassigned: bool = False,
        include_recognized: bool | None = None,
        include_assigned: bool | None = None,
        limit: int = 30,
    ) -> list[dict[str, Any]]:
        inbox = self._voiceprint_inbox_root()
        if inbox is None or not inbox.is_dir():
            return []
        eff_rec = (not only_unassigned) if include_recognized is None else bool(include_recognized)
        eff_asg = (not only_unassigned) if include_assigned is None else bool(include_assigned)
        with self._speaker_lock:
            items = self._read_inbox_meta(inbox)
        out: list[dict[str, Any]] = []
        for it in items:
            cid = str(it.get("clip_id") or "")
            if not cid or not (inbox / f"{cid}.wav").is_file():
                continue
            is_assigned = bool(it.get("assigned_person_id"))
            is_recognized = (not is_assigned) and bool(it.get("confident", False))
            if is_assigned and not eff_asg:
                continue
            if is_recognized and not eff_rec:
                continue
            row = dict(it)
            ap = row.get("assigned_person_id")
            row["assigned_display_name"] = self._display_name_for_speaker(ap) if ap else None
            row["detected_name"] = self._display_name_for_speaker(row.get("detected_speaker") or "unknown")
            row["needs_review"] = self._is_inbox_clip_unassigned(it)
            out.append(row)
            if len(out) >= max(1, min(int(limit), 100)):
                break
        return out

    def get_biometrics_inbox_wav(self, clip_id: str) -> tuple[bytes, str]:
        inbox = self._voiceprint_inbox_root()
        if inbox is None:
            raise FileNotFoundError("Kolejka klipów post factum jest niedostępna")
        cid = self._sanitize_biometric_token(clip_id, field_name="clip_id")
        wav_path = (inbox / f"{cid}.wav").resolve()
        if not str(wav_path).startswith(str(inbox.resolve())) or not wav_path.is_file():
            raise FileNotFoundError(f"Nie znaleziono klipu {cid}")
        return wav_path.read_bytes(), f"alfred-inbox-{cid}.wav"

    def assign_biometrics_inbox_clip(
        self,
        clip_id: str,
        person_id: str,
        *,
        enroll_sample: bool = True,
        update_l1: bool = True,
        label: str = "",
        remove_after_assign: bool = False,
    ) -> dict[str, Any]:
        """Post-factum attribution: enroll inbox clip to chosen person and retroactively update linked memory_l1."""
        inbox = self._voiceprint_inbox_root()
        if inbox is None:
            raise FileNotFoundError("Kolejka klipów post factum jest niedostępna")
        cid = self._sanitize_biometric_token(clip_id, field_name="clip_id")
        pid = self._sanitize_biometric_token(person_id, field_name="person_id")
        if pid in ("auto", "unknown"):
            raise ValueError("Wybierz konkretną osobę z Katalogu osób")
        wav_path = inbox / f"{cid}.wav"
        if not wav_path.is_file():
            raise FileNotFoundError(f"Nie znaleziono klipu {cid}")
        with self._speaker_lock:
            items = self._read_inbox_meta(inbox)
            rec = next((x for x in items if x.get("clip_id") == cid), None)
        eff_label = " ".join((label or (rec.get("text") if rec else "") or f"Post factum ({cid})").split())[:120]
        enrolled_res: dict[str, Any] | None = None
        if enroll_sample:
            enrolled_res = self.enroll_speaker_audio(
                pid,
                wav_path.read_bytes(),
                source="post_factum",
                label=eff_label,
            )
        l1_res: dict[str, Any] | None = None
        l1_uid = rec.get("l1_utterance_id") if rec else None
        if update_l1 and l1_uid is not None and hasattr(self.pg, "admin_reassign_l1_speaker"):
            try:
                l1_res = self.pg.admin_reassign_l1_speaker([int(l1_uid)], pid, allow_vaults=self.debug_mode)
            except Exception as exc:
                l1_res = {"ok": False, "error": str(exc)}
        with self._speaker_lock:
            items = self._read_inbox_meta(inbox)
            if remove_after_assign:
                items = [x for x in items if x.get("clip_id") != cid]
                try:
                    wav_path.unlink(missing_ok=True)
                except OSError:
                    pass
            else:
                now_iso = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
                for it in items:
                    if it.get("clip_id") == cid:
                        it["assigned_person_id"] = pid
                        it["assigned_at"] = now_iso
                        break
            self._write_inbox_meta(inbox, items)
        self._bio_summary_cache = None
        return {
            "ok": True,
            "clip_id": cid,
            "person_id": pid,
            "display_name": self._display_name_for_speaker(pid),
            "enrolled": enrolled_res is not None,
            "enroll_result": enrolled_res,
            "l1_updated": l1_res,
            "biometrics": self.biometrics_status(),
            "inbox": self.list_biometrics_inbox(),
        }

    def delete_biometrics_inbox_clip(self, *, clip_id: str | None = None, delete_all: bool = False) -> dict[str, Any]:
        inbox = self._voiceprint_inbox_root()
        if inbox is None or not inbox.is_dir():
            return {"ok": True, "deleted": 0, "inbox": []}
        deleted = 0
        with self._speaker_lock:
            if delete_all:
                for wf in list(inbox.glob("*.wav")):
                    try:
                        wf.unlink()
                        deleted += 1
                    except OSError:
                        pass
                self._write_inbox_meta(inbox, [])
            else:
                if not clip_id:
                    raise ValueError("Wymagane clip_id lub all=true")
                cid = self._sanitize_biometric_token(clip_id, field_name="clip_id")
                items = self._read_inbox_meta(inbox)
                new_items = [x for x in items if x.get("clip_id") != cid]
                wf = inbox / f"{cid}.wav"
                if wf.is_file():
                    wf.unlink()
                    deleted = 1
                elif len(new_items) != len(items):
                    deleted = 1
                self._write_inbox_meta(inbox, new_items)
        self._bio_summary_cache = None
        return {"ok": True, "deleted": deleted, "inbox": self.list_biometrics_inbox()}

    def update_speaker_sample_meta(self, person_id: str, sample_id: str, *, label: str) -> dict[str, Any]:
        """Update label/note metadata for an existing saved voice sample WAV."""
        root = self._voiceprint_samples_root()
        if root is None:
            raise FileNotFoundError("Magazyn próbek głosu jest niedostępny")
        pid = self._sanitize_biometric_token(person_id, field_name="person_id")
        sid_tok = self._sanitize_biometric_token(sample_id, field_name="sample_id")
        pdir = root / pid
        if not (pdir / f"{sid_tok}.wav").is_file():
            raise FileNotFoundError(f"Nie znaleziono próbki głosu {pid}/{sid_tok}")
        meta_path = pdir / "meta.json"
        meta_map: dict[str, dict[str, Any]] = {}
        if meta_path.is_file():
            try:
                loaded = json.loads(meta_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    meta_map = loaded
            except Exception:
                meta_map = {}
        rec = dict(meta_map.get(sid_tok) or {"sample_id": sid_tok, "person_id": pid})
        rec["label"] = " ".join((label or "").split())[:120]
        meta_map[sid_tok] = rec
        meta_path.write_text(json.dumps(meta_map, ensure_ascii=False, indent=2), encoding="utf-8")
        try:
            os.chmod(meta_path, 0o600)
        except OSError:
            pass
        return {"ok": True, "person_id": pid, "sample_id": sid_tok, "label": rec["label"], "biometrics": self.biometrics_status()}

    def reassign_speaker_sample(self, from_person_id: str, sample_id: str, to_person_id: str) -> dict[str, Any]:
        """Move one saved WAV sample from Person A -> Person B and rebuild BOTH voiceprint centroids."""
        root = self._voiceprint_samples_root()
        if root is None:
            raise FileNotFoundError("Magazyn próbek głosu jest niedostępny")
        src_pid = self._sanitize_biometric_token(from_person_id, field_name="from_person_id")
        dst_pid = self._sanitize_biometric_token(to_person_id, field_name="to_person_id")
        sid_tok = self._sanitize_biometric_token(sample_id, field_name="sample_id")
        if dst_pid in ("auto", "unknown") or src_pid == dst_pid:
            raise ValueError("Wybierz inną docelową osobę z Katalogu osób")
        src_dir = root / src_pid
        src_wav = src_dir / f"{sid_tok}.wav"
        if not src_wav.is_file():
            raise FileNotFoundError(f"Nie znaleziono próbki {src_pid}/{sid_tok}")
        dst_dir = root / dst_pid
        dst_dir.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(dst_dir, 0o700)
        except OSError:
            pass
        new_sid = sid_tok if not (dst_dir / f"{sid_tok}.wav").exists() else f"{sid_tok}_{uuid.uuid4().hex[:4]}"
        dst_wav = dst_dir / f"{new_sid}.wav"
        dst_wav.write_bytes(src_wav.read_bytes())
        try:
            os.chmod(dst_wav, 0o600)
        except OSError:
            pass
        src_wav.unlink()

        # Move metadata record
        src_meta_path = src_dir / "meta.json"
        dst_meta_path = dst_dir / "meta.json"
        moved_meta: dict[str, Any] = {}
        if src_meta_path.is_file():
            try:
                sm = json.loads(src_meta_path.read_text(encoding="utf-8"))
                if isinstance(sm, dict):
                    moved_meta = dict(sm.pop(sid_tok, None) or {})
                    src_meta_path.write_text(json.dumps(sm, ensure_ascii=False, indent=2), encoding="utf-8")
            except Exception:
                pass
        dst_meta: dict[str, Any] = {}
        if dst_meta_path.is_file():
            try:
                dm = json.loads(dst_meta_path.read_text(encoding="utf-8"))
                if isinstance(dm, dict):
                    dst_meta = dm
            except Exception:
                pass
        moved_meta["sample_id"] = new_sid
        moved_meta["person_id"] = dst_pid
        moved_meta["source"] = moved_meta.get("source") or "reassigned"
        dst_meta[new_sid] = moved_meta
        dst_meta_path.write_text(json.dumps(dst_meta, ensure_ascii=False, indent=2), encoding="utf-8")
        try:
            os.chmod(dst_meta_path, 0o600)
        except OSError:
            pass

        sid = self.get_speaker_identifier()
        if sid is not None:
            for p_key, p_folder in ((src_pid, src_dir), (dst_pid, dst_dir)):
                wavs = sorted(p_folder.glob("*.wav")) if p_folder.is_dir() else []
                pcms = [decode_audio_bytes_to_pcm16(wf.read_bytes()) for wf in wavs]
                sid.rebuild_profile_from_pcms(p_key, pcms)
            if sid.profiles_path is not None:
                sid.save_profiles()
            self._bump_biometrics_version()
        return {
            "ok": True,
            "from_person_id": src_pid,
            "to_person_id": dst_pid,
            "sample_id": new_sid,
            "biometrics": self.biometrics_status(),
        }

    def reassign_speaker_profile(self, from_person_id: str, to_person_id: str) -> dict[str, Any]:
        """Move/merge an entire voiceprint + all its WAV samples from Person A -> Person B."""
        src_pid = self._sanitize_biometric_token(from_person_id, field_name="from_person_id")
        dst_pid = self._sanitize_biometric_token(to_person_id, field_name="to_person_id")
        if dst_pid in ("auto", "unknown") or src_pid == dst_pid:
            raise ValueError("Wybierz inną docelową osobę z Katalogu osób")
        root = self._voiceprint_samples_root()
        moved_samples = 0
        if root is not None and (root / src_pid).is_dir():
            for wf in sorted((root / src_pid).glob("*.wav")):
                self.reassign_speaker_sample(src_pid, wf.stem, dst_pid)
                moved_samples += 1
            self._remove_person_samples_dir(person_id=src_pid)
        sid = self.get_speaker_identifier()
        if sid is not None and moved_samples == 0 and src_pid in sid.profiles:
            with sid._lock:
                vec = list(sid.profiles.pop(src_pid))
                cnt = int(sid.sample_counts.pop(src_pid, 1))
                sid.updated_at.pop(src_pid, None)
                if dst_pid not in sid.profiles:
                    sid.profiles[dst_pid] = vec
                    sid.sample_counts[dst_pid] = cnt
                    sid.updated_at[dst_pid] = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
            if sid.profiles_path is not None:
                sid.save_profiles()
            self._bump_biometrics_version()
        return {
            "ok": True,
            "from_person_id": src_pid,
            "to_person_id": dst_pid,
            "moved_samples": moved_samples,
            "biometrics": self.biometrics_status(),
        }

    def biometrics_storage_summary(self, *, force: bool = False) -> dict[str, Any]:
        """Return safe file & profile counts for Cleanup Center and Biometrics dashboard (0 float vectors, cached 15s)."""
        now = time.monotonic()
        cached = getattr(self, "_bio_summary_cache", None)
        if not force and cached is not None and (now - float(cached[0])) < 15.0:
            return dict(cached[1])
        sid = self.get_speaker_identifier()
        profiles_cnt = len(sid.profiles) if sid is not None else 0
        wav_samples = 0
        size_bytes = 0
        sroot = self._voiceprint_samples_root()
        if sroot is not None and sroot.is_dir():
            for wf in sroot.rglob("*.wav"):
                wav_samples += 1
                try:
                    size_bytes += int(wf.stat().st_size)
                except OSError:
                    pass
        if sid is not None and sid.profiles_path is not None and sid.profiles_path.is_file():
            try:
                size_bytes += int(sid.profiles_path.stat().st_size)
            except OSError:
                pass
        inbox_items = self.list_biometrics_inbox(limit=100)
        unassigned = sum(1 for x in inbox_items if self._is_inbox_clip_unassigned(x))
        size_bytes += sum(int(x.get("size_bytes") or 0) for x in inbox_items)
        cl_store = self._get_unknown_cluster_store()
        cl_sum = cl_store.storage_summary() if cl_store is not None else {"clusters": 0, "wav_samples": 0, "size_bytes": 0}
        size_bytes += int(cl_sum.get("size_bytes") or 0)
        out = {
            "profiles": profiles_cnt,
            "wav_samples": wav_samples,
            "inbox_clips": len(inbox_items),
            "unassigned_inbox_clips": unassigned,
            "unknown_clusters": int(cl_sum.get("clusters") or 0),
            "cluster_wav_samples": int(cl_sum.get("wav_samples") or 0),
            "size_bytes": size_bytes,
            "total_items": profiles_cnt + wav_samples + len(inbox_items) + int(cl_sum.get("clusters") or 0) + int(cl_sum.get("wav_samples") or 0),
        }
        self._bio_summary_cache = (time.monotonic(), dict(out))
        return out

    def wipe_all_biometrics(self) -> dict[str, Any]:
        """Delete ALL voiceprint centroids, ALL WAV samples, ALL unknown speaker clusters, and ALL inbox clips (STRICT_LOCAL)."""
        self._bio_summary_cache = None
        del_vp = self.delete_speaker_voiceprint(delete_all=True)
        del_inbox = self.delete_biometrics_inbox_clip(delete_all=True)
        del_cl = self.delete_unknown_speaker_cluster(delete_all=True)
        return {
            "ok": True,
            "profiles_deleted": int(del_vp.get("deleted") or 0),
            "wav_samples_deleted": int(del_vp.get("wav_samples_deleted") or 0),
            "inbox_clips_deleted": int(del_inbox.get("deleted") or 0),
            "clusters_deleted": int(del_cl.get("deleted") or 0),
            "cluster_wav_samples_deleted": int(del_cl.get("wav_samples_deleted") or 0),
            "total_deleted": int(del_vp.get("deleted") or 0)
            + int(del_vp.get("wav_samples_deleted") or 0)
            + int(del_inbox.get("deleted") or 0)
            + int(del_cl.get("deleted") or 0)
            + int(del_cl.get("wav_samples_deleted") or 0),
        }

    # ------------------------------------------------------------------
    # Continuous Unknown-Speaker Clusters (`Osoba#1`, `Osoba#2`, ...) & Retroactive Promotion
    # ------------------------------------------------------------------

    def list_unknown_speaker_clusters(self) -> list[dict[str, Any]]:
        store = self._get_unknown_cluster_store()
        if store is None:
            return []
        return store.list_clusters()

    def get_unknown_cluster_sample_wav(self, cluster_id: str, sample_id: str) -> tuple[bytes, str]:
        store = self._get_unknown_cluster_store()
        if store is None:
            raise FileNotFoundError("Magazyn klastrów nieznanych mówców jest niedostępny")
        return store.get_cluster_sample_wav(cluster_id, sample_id)

    def _rewrite_inbox_cluster_speaker(self, cluster_id: str, target_person_id: str, *, mark_assigned: bool) -> int:
        inbox = self._voiceprint_inbox_root()
        if inbox is None or not inbox.is_dir():
            return 0
        cid = cluster_id.strip().lower()
        now_iso = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
        updated = 0
        with self._speaker_lock:
            items = self._read_inbox_meta(inbox)
            for it in items:
                if str(it.get("detected_speaker") or "").strip().lower() == cid:
                    if mark_assigned:
                        it["assigned_person_id"] = target_person_id
                        it["assigned_at"] = now_iso
                    else:
                        it["detected_speaker"] = target_person_id
                        it["detected_name"] = self._display_name_for_speaker(target_person_id)
                    updated += 1
            if updated:
                self._write_inbox_meta(inbox, items)
        return updated

    def promote_unknown_speaker_cluster(
        self,
        cluster_id: str,
        person_id: str = "",
        *,
        create_person: dict[str, Any] | None = None,
        add_voice_samples: bool = True,
        retroactive: bool = True,
    ) -> dict[str, Any]:
        """Promote `Osoba#N` (`speaker_N`) to a real person: transfer passive WAVs + voiceprint AND rewrite L1/L2/L3/KG/Redis."""
        cid = (cluster_id or "").strip().lower()
        if not is_unknown_cluster_id(cid):
            raise ValueError(f"Nieprawidłowy identyfikator klastra nieznanego mówcy: {cluster_id!r}")
        store = self._get_unknown_cluster_store()
        if store is None:
            raise RuntimeError("Magazyn klastrów nieznanych mówców jest niedostępny")
        cluster = store.get_cluster_for_promotion(cid)
        if cluster is None:
            raise FileNotFoundError(f"Nie znaleziono klastra {format_cluster_display_name(cid)} ({cid})")

        created_person_info: dict[str, Any] | None = None
        if isinstance(create_person, dict) and str(create_person.get("display_name") or "").strip():
            created_person_info = self.save_person_from_payload(create_person)
            pid = str(created_person_info["person"]["person_id"]).strip().lower()
        else:
            pid = self._sanitize_biometric_token(person_id, field_name="person_id")
        if pid in ("auto", "unknown") or is_unknown_cluster_id(pid):
            raise ValueError("Wybierz konkretną osobę z Katalogu osób (lub podaj dane nowej osoby)")
        display_name = self._display_name_for_speaker(pid)
        cluster_disp = str(cluster.get("display_name") or format_cluster_display_name(cid))

        # 1. Transfer passive conversational WAV clips + rebuild/merge target voiceprint profile
        wavs_transferred = 0
        sid = self.get_speaker_identifier()
        if add_voice_samples:
            wav_items = list(cluster.get("wav_items") or [])
            for wi in wav_items:
                wp: Path = wi["wav_path"]
                if not wp.is_file():
                    continue
                try:
                    pcm = decode_audio_bytes_to_pcm16(wp.read_bytes(), timeout_s=15.0)
                    if len(pcm) < MIN_IDENTIFY_PCM_BYTES:
                        continue
                    dur_ms = int(wi.get("duration_ms") or int(len(pcm) / 32))
                    rms_val = float(wi.get("rms") or pcm16_rms(pcm))
                    q_txt = str(wi.get("text") or "").strip()
                    lbl = f"Z {cluster_disp}: {q_txt}" if q_txt else f"Pasywna próbka z {cluster_disp}"
                    self._save_person_sample_wav(
                        pid,
                        pcm,
                        duration_ms=dur_ms,
                        rms=rms_val,
                        source="passive_cluster",
                        label=lbl,
                    )
                    wavs_transferred += 1
                except Exception as exc:
                    log.debug("Could not transfer passive WAV %s from %s: %s", wp, cid, exc)

            if sid is not None:
                root = self._voiceprint_samples_root()
                pdir = (root / pid) if root is not None else None
                if pdir is not None and pdir.is_dir() and list(pdir.glob("*.wav")):
                    pcms = [decode_audio_bytes_to_pcm16(wf.read_bytes(), timeout_s=15.0) for wf in sorted(pdir.glob("*.wav"))]
                    sid.rebuild_profile_from_pcms(pid, pcms)
                elif cluster.get("centroid"):
                    sid.merge_embedding(pid, cluster["centroid"], weight=int(cluster.get("embedding_count") or 1))
                if sid.profiles_path is not None:
                    sid.save_profiles()
                self._bump_biometrics_version()

        # 2. Remove promoted unknown cluster from local cluster store
        store.delete_cluster(cid)

        # 3. Retroactive rewrite across PostgreSQL (L1/L2/L3/KG), Redis L1 buffer, Inbox, and HotMemoryCache
        retro: dict[str, Any] = {
            "applied": False,
            "l1_updated": 0,
            "l2_updated": 0,
            "l2_marked_recompress": 0,
            "l3_updated": 0,
            "kg_entities_updated": 0,
            "kg_relations_updated": 0,
            "redis_l1_updated": 0,
            "inbox_updated": 0,
        }
        if retroactive:
            if hasattr(self.pg, "admin_promote_speaker_cluster"):
                pg_res = self.pg.admin_promote_speaker_cluster(
                    cid,
                    pid,
                    display_name,
                    allow_vaults=self.debug_mode,
                )
                retro.update(
                    {
                        "applied": True,
                        "l1_updated": int(pg_res.get("l1_updated") or 0),
                        "l2_updated": int(pg_res.get("l2_updated") or 0),
                        "l2_marked_recompress": int(pg_res.get("l2_marked_recompress") or 0),
                        "l3_updated": int(pg_res.get("l3_updated") or 0),
                        "kg_entities_updated": int(pg_res.get("kg_entities_updated") or 0),
                        "kg_relations_updated": int(pg_res.get("kg_relations_updated") or 0),
                    }
                )
            if hasattr(self.redis_l1, "rename_speaker"):
                try:
                    retro["redis_l1_updated"] = int(self.redis_l1.rename_speaker(cid, pid))
                except Exception as exc:
                    log.debug("Redis L1 rename_speaker skipped: %s", exc)
            retro["inbox_updated"] = self._rewrite_inbox_cluster_speaker(cid, pid, mark_assigned=True)
            try:
                self.hot_cache.invalidate_all()
            except Exception:
                pass

        bio_st = self.biometrics_status()
        vp_cnt = int((bio_st.get("profiles_by_id") or {}).get(pid, {}).get("samples_count") or 0)
        return {
            "ok": True,
            "cluster_id": cid,
            "cluster_display_name": cluster_disp,
            "person_id": pid,
            "display_name": display_name,
            "person_created": created_person_info is not None,
            "wav_samples_transferred": wavs_transferred,
            "voiceprint_samples_count": vp_cnt,
            "retroactive": retro,
            "biometrics": bio_st,
            "inbox": self.list_biometrics_inbox(),
        }

    def merge_unknown_speaker_clusters(
        self,
        source_cluster_id: str,
        target_cluster_id: str,
        *,
        retroactive: bool = True,
    ) -> dict[str, Any]:
        """Merge two unknown speaker clusters (`Osoba#A -> Osoba#B`) including passive WAVs + DB/Redis history."""
        store = self._get_unknown_cluster_store()
        if store is None:
            raise RuntimeError("Magazyn klastrów nieznanych mówców jest niedostępny")
        src = (source_cluster_id or "").strip().lower()
        dst = (target_cluster_id or "").strip().lower()
        merged = store.merge_clusters(src, dst)
        dst_disp = str(merged.get("target_display_name") or format_cluster_display_name(dst))
        retro: dict[str, Any] = {
            "l1_updated": 0,
            "l2_updated": 0,
            "l3_updated": 0,
            "kg_entities_updated": 0,
            "kg_relations_updated": 0,
            "redis_l1_updated": 0,
            "inbox_updated": 0,
        }
        if retroactive:
            if hasattr(self.pg, "admin_promote_speaker_cluster"):
                pg_res = self.pg.admin_promote_speaker_cluster(src, dst, dst_disp, allow_vaults=self.debug_mode)
                retro.update(
                    {
                        "l1_updated": int(pg_res.get("l1_updated") or 0),
                        "l2_updated": int(pg_res.get("l2_updated") or 0),
                        "l3_updated": int(pg_res.get("l3_updated") or 0),
                        "kg_entities_updated": int(pg_res.get("kg_entities_updated") or 0),
                        "kg_relations_updated": int(pg_res.get("kg_relations_updated") or 0),
                    }
                )
            if hasattr(self.redis_l1, "rename_speaker"):
                try:
                    retro["redis_l1_updated"] = int(self.redis_l1.rename_speaker(src, dst))
                except Exception:
                    pass
            retro["inbox_updated"] = self._rewrite_inbox_cluster_speaker(src, dst, mark_assigned=False)
            try:
                self.hot_cache.invalidate_all()
            except Exception:
                pass
        return {
            **merged,
            "retroactive": retro,
            "biometrics": self.biometrics_status(),
        }

    def delete_unknown_speaker_cluster(
        self,
        *,
        cluster_id: str | None = None,
        delete_all: bool = False,
    ) -> dict[str, Any]:
        store = self._get_unknown_cluster_store()
        if store is None:
            return {"ok": True, "deleted": 0, "wav_samples_deleted": 0, "biometrics": self.biometrics_status()}
        if delete_all:
            res = store.clear_all()
        else:
            if not cluster_id:
                raise ValueError("Wymagane cluster_id lub all=true")
            res = store.delete_cluster(cluster_id)
        return {**res, "biometrics": self.biometrics_status()}

    @staticmethod
    def _sanitize_biometric_token(raw: str, *, field_name: str = "id") -> str:
        tok = re.sub(r"[^a-z0-9_-]+", "", (raw or "").strip().lower())
        if not tok or len(tok) > 64:
            raise ValueError(f"Nieprawidłowa wartość {field_name}: {raw!r}")
        return tok

    @staticmethod
    def _pcm16_to_wav_bytes(pcm16: bytes, sample_rate: int = 16000) -> bytes:
        import io  # noqa: PLC0415
        import wave  # noqa: PLC0415

        buf = io.BytesIO()
        with wave.open(buf, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(sample_rate)
            wf.writeframes(pcm16)
        return buf.getvalue()

    def _list_person_samples(self, person_id: str) -> list[dict[str, Any]]:
        root = self._voiceprint_samples_root()
        if root is None:
            return []
        try:
            pid = self._sanitize_biometric_token(person_id, field_name="person_id")
        except ValueError:
            return []
        pdir = root / pid
        if not pdir.is_dir():
            return []
        meta_path = pdir / "meta.json"
        meta_map: dict[str, dict[str, Any]] = {}
        if meta_path.is_file():
            try:
                loaded = json.loads(meta_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    meta_map = loaded
            except Exception:
                meta_map = {}
        items: list[dict[str, Any]] = []
        for wf in sorted(pdir.glob("*.wav"), reverse=True):
            sid_tok = wf.stem
            st_f = wf.stat()
            m = meta_map.get(sid_tok) or {}
            dur_ms = int(m.get("duration_ms") or max(0, int((max(0, st_f.st_size - 44)) / 32)))
            items.append(
                {
                    "sample_id": sid_tok,
                    "person_id": pid,
                    "created_at": m.get("created_at") or dt.datetime.fromtimestamp(st_f.st_mtime, tz=dt.timezone.utc).isoformat(timespec="seconds"),
                    "duration_ms": dur_ms,
                    "rms": m.get("rms"),
                    "source": m.get("source") or "mic",
                    "label": m.get("label") or "",
                    "size_bytes": int(st_f.st_size),
                }
            )
        return items

    def _save_person_sample_wav(
        self,
        person_id: str,
        pcm16: bytes,
        *,
        duration_ms: int,
        rms: float,
        source: str = "mic",
        label: str = "",
        max_samples: int = 15,
    ) -> dict[str, Any] | None:
        root = self._voiceprint_samples_root()
        if root is None:
            return None
        pid = self._sanitize_biometric_token(person_id, field_name="person_id")
        pdir = root / pid
        pdir.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(root, 0o700)
            os.chmod(pdir, 0o700)
        except OSError:
            pass
        stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d_%H%M%S")
        sample_id = f"{stamp}_{uuid.uuid4().hex[:6]}"
        wav_bytes = self._pcm16_to_wav_bytes(pcm16, sample_rate=16000)
        wav_path = pdir / f"{sample_id}.wav"
        wav_path.write_bytes(wav_bytes)
        try:
            os.chmod(wav_path, 0o600)
        except OSError:
            pass
        meta_path = pdir / "meta.json"
        meta_map: dict[str, dict[str, Any]] = {}
        if meta_path.is_file():
            try:
                loaded = json.loads(meta_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    meta_map = loaded
            except Exception:
                meta_map = {}
        now_iso = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
        clean_src = (source or "mic").strip().lower()[:24]
        clean_lbl = " ".join((label or "").split())[:120]
        rec = {
            "sample_id": sample_id,
            "person_id": pid,
            "created_at": now_iso,
            "duration_ms": int(duration_ms),
            "rms": round(float(rms), 1),
            "source": clean_src,
            "label": clean_lbl,
            "size_bytes": len(wav_bytes),
        }
        meta_map[sample_id] = rec
        # Enforce bounded per-person sample cap (keep newest `max_samples`)
        all_wavs = sorted(pdir.glob("*.wav"))
        while len(all_wavs) > max_samples:
            old = all_wavs.pop(0)
            meta_map.pop(old.stem, None)
            try:
                old.unlink()
            except OSError:
                pass
        meta_path.write_text(json.dumps(meta_map, ensure_ascii=False, indent=2), encoding="utf-8")
        try:
            os.chmod(meta_path, 0o600)
        except OSError:
            pass
        return rec

    def _remove_person_samples_dir(self, *, person_id: str | None = None, delete_all: bool = False) -> int:
        import shutil  # noqa: PLC0415

        root = self._voiceprint_samples_root()
        if root is None or not root.is_dir():
            return 0
        removed = 0
        if delete_all:
            for sub in list(root.iterdir()):
                if sub.is_dir():
                    removed += len(list(sub.glob("*.wav")))
                    shutil.rmtree(sub, ignore_errors=True)
            return removed
        if not person_id:
            return 0
        pid = self._sanitize_biometric_token(person_id, field_name="person_id")
        pdir = root / pid
        if pdir.is_dir():
            removed = len(list(pdir.glob("*.wav")))
            shutil.rmtree(pdir, ignore_errors=True)
        return removed

    def get_speaker_sample_wav(self, person_id: str, sample_id: str) -> tuple[bytes, str]:
        """Read one saved 16 kHz mono WAV reference voice sample for playback or download."""
        root = self._voiceprint_samples_root()
        if root is None:
            raise FileNotFoundError("Magazyn próbek głosu jest niedostępny")
        pid = self._sanitize_biometric_token(person_id, field_name="person_id")
        sid_tok = self._sanitize_biometric_token(sample_id, field_name="sample_id")
        wav_path = (root / pid / f"{sid_tok}.wav").resolve()
        if not str(wav_path).startswith(str(root.resolve())) or not wav_path.is_file():
            raise FileNotFoundError(f"Nie znaleziono próbki głosu {pid}/{sid_tok}")
        return wav_path.read_bytes(), f"alfred-voice-{pid}-{sid_tok}.wav"

    def delete_speaker_sample(self, person_id: str, sample_id: str) -> dict[str, Any]:
        """Delete one saved WAV sample and recompute the person's voiceprint centroid from remaining WAVs."""
        root = self._voiceprint_samples_root()
        if root is None:
            raise FileNotFoundError("Magazyn próbek głosu jest niedostępny")
        pid = self._sanitize_biometric_token(person_id, field_name="person_id")
        sid_tok = self._sanitize_biometric_token(sample_id, field_name="sample_id")
        pdir = root / pid
        wav_path = pdir / f"{sid_tok}.wav"
        if not wav_path.is_file():
            raise FileNotFoundError(f"Nie znaleziono próbki głosu {pid}/{sid_tok}")
        wav_path.unlink()
        meta_path = pdir / "meta.json"
        if meta_path.is_file():
            try:
                mm = json.loads(meta_path.read_text(encoding="utf-8"))
                if isinstance(mm, dict):
                    mm.pop(sid_tok, None)
                    meta_path.write_text(json.dumps(mm, ensure_ascii=False, indent=2), encoding="utf-8")
            except Exception:
                pass
        sid = self.get_speaker_identifier()
        rebuilt = False
        if sid is not None:
            remaining_pcms = [decode_audio_bytes_to_pcm16(wf.read_bytes()) for wf in sorted(pdir.glob("*.wav"))]
            sid.rebuild_profile_from_pcms(pid, remaining_pcms)
            if sid.profiles_path is not None:
                sid.save_profiles()
            self._bump_biometrics_version()
            rebuilt = True
        return {
            "ok": True,
            "person_id": pid,
            "sample_id": sid_tok,
            "rebuilt": rebuilt,
            "biometrics": self.biometrics_status(),
        }

    def rebuild_speaker_voiceprints(self) -> dict[str, Any]:
        """Rebuild all voiceprint centroids from saved WAV samples (useful after swapping ONNX speaker model)."""
        sid = self.get_speaker_identifier()
        if sid is None:
            raise RuntimeError("Model biometrii głosu nie jest dostępny")
        root = self._voiceprint_samples_root()
        rebuilt_persons: dict[str, int] = {}
        if root is not None and root.is_dir():
            for sub in sorted(root.iterdir()):
                if not sub.is_dir():
                    continue
                wavs = sorted(sub.glob("*.wav"))
                if not wavs:
                    continue
                pcms = [decode_audio_bytes_to_pcm16(wf.read_bytes()) for wf in wavs]
                vec = sid.rebuild_profile_from_pcms(sub.name, pcms)
                if vec is not None:
                    rebuilt_persons[sub.name] = len(pcms)
        if sid.profiles_path is not None:
            sid.save_profiles()
        self._bump_biometrics_version()
        return {
            "ok": True,
            "rebuilt_persons": rebuilt_persons,
            "total_persons": len(rebuilt_persons),
            "total_samples": sum(rebuilt_persons.values()),
            "biometrics": self.biometrics_status(),
        }

    def biometrics_status(self) -> dict[str, Any]:
        """Return safe voice biometrics status, enrolled profiles, and unknown clusters (ZERO raw float vectors)."""
        sid = self.get_speaker_identifier()
        model_path = discover_speaker_model_path()
        unknown_clusters = self.list_unknown_speaker_clusters()
        if sid is None:
            return {
                "available": False,
                "model": model_path.stem if model_path else None,
                "model_path": str(model_path) if model_path else None,
                "threshold": DEFAULT_SPEAKER_THRESHOLD,
                "min_margin": DEFAULT_SPEAKER_MIN_MARGIN,
                "cluster_threshold": DEFAULT_CLUSTER_THRESHOLD,
                "enrolled_count": 0,
                "profiles": [],
                "profiles_by_id": {},
                "unknown_clusters_count": len(unknown_clusters),
                "unknown_clusters": unknown_clusters,
                "storage": "local_file_only (STRICT_LOCAL, never in PostgreSQL)",
            }
        summary = sid.profile_summary()
        for item in summary:
            item["display_name"] = self._display_name_for_speaker(item["person_id"])
            prof = self.hps.registry.get(item["person_id"])
            item["voice_access"] = prof.voice_access if prof else "none"
            item["samples"] = self._list_person_samples(item["person_id"])
        return {
            "available": True,
            "model": sid.model_name,
            "model_path": str(model_path) if model_path else sid.model_name,
            "threshold": round(float(sid.threshold), 3),
            "min_margin": round(float(sid.min_margin), 3),
            "cluster_threshold": round(float(sid.cluster_threshold), 3),
            "enrolled_count": len(summary),
            "profiles": summary,
            "profiles_by_id": {item["person_id"]: item for item in summary},
            "unknown_clusters_count": len(unknown_clusters),
            "unknown_clusters": unknown_clusters,
            "storage": str(sid.profiles_path or "memory"),
            "storage_summary": self.biometrics_storage_summary(),
        }

    def enroll_speaker_audio(
        self,
        person_id: str,
        raw_bytes: bytes,
        *,
        source: str = "mic",
        label: str = "",
    ) -> dict[str, Any]:
        """Enroll one speech sample (mic, uploaded file, or continuous clip) into local voiceprint + WAV archive."""
        pid = (person_id or "").strip().lower()
        if not pid or pid in ("auto", "unknown"):
            raise ValueError("Wybierz konkretną osobę z katalogu do rejestracji wzoru głosu")
        if not raw_bytes:
            raise ValueError("Nagranie audio jest puste")
        if len(raw_bytes) > 12 * 1024 * 1024:
            raise ValueError("Nagranie przekracza limit 12 MiB")
        sid = self.get_speaker_identifier()
        if sid is None:
            raise RuntimeError("Model biometrii głosu (CAM++_LM ONNX) nie jest dostępny")
        pcm16 = decode_audio_bytes_to_pcm16(raw_bytes, timeout_s=20.0)
        audio_ms = int(len(pcm16) / 32)
        if audio_ms < 700:
            raise ValueError(f"Nagranie jest za krótkie ({audio_ms} ms) — mów wyraźnie przez min. 1–2 sekundy")
        rms = pcm16_rms(pcm16)
        if rms < 120.0:
            raise ValueError("W nagraniu wykryto ciszę — sprawdź mikrofon i powiedz zdanie wyraźniej")

        # Measure consistency with previous centroid before merging (if already enrolled)
        prev_score: float | None = None
        if pid in sid.profiles:
            pre_m = sid.identify(pcm16)
            prev_score = round(float(pre_m.scores.get(pid, 0.0)), 4)

        saved_sample = self._save_person_sample_wav(
            pid,
            pcm16,
            duration_ms=audio_ms,
            rms=rms,
            source=source,
            label=label,
        )
        vec = sid.enroll(pid, pcm16)
        if sid.profiles_path is not None:
            sid.save_profiles()
        self._bump_biometrics_version()
        st = self.biometrics_status()
        prof_meta = st["profiles_by_id"].get(pid, {"person_id": pid, "samples_count": 1, "dim": len(vec)})
        return {
            "ok": True,
            "person_id": pid,
            "display_name": self._display_name_for_speaker(pid),
            "audio_ms": audio_ms,
            "rms": round(rms, 1),
            "samples_count": prof_meta.get("samples_count", 1),
            "sample": saved_sample,
            "dim": len(vec),
            "consistency_with_previous": prev_score,
            "biometrics": st,
        }

    def verify_speaker_audio(self, raw_bytes: bytes, *, capture_inbox: bool = True) -> dict[str, Any]:
        """Test live voice biometrics against enrolled profiles + existing unknown clusters (read-only: never spawns test clusters)."""
        if not raw_bytes:
            raise ValueError("Nagranie audio jest puste")
        pcm16 = decode_audio_bytes_to_pcm16(raw_bytes, timeout_s=20.0)
        bio = self.identify_speaker_pcm(pcm16, allow_cluster=True, allow_create=False, allow_mutate=False)
        bio["audio_ms"] = int(len(pcm16) / 32)
        bio["rms"] = round(pcm16_rms(pcm16), 1)
        if capture_inbox:
            try:
                clip = self._capture_biometrics_inbox_clip(
                    pcm16, source="verify", text="(próbka testowa biometrii)", zone="biuro", bio=bio
                )
                if clip is not None:
                    bio["inbox_clip_id"] = clip["clip_id"]
            except Exception as exc:
                log.debug("Inbox capture on verify skipped: %s", exc)
        return bio

    def delete_speaker_voiceprint(self, *, person_id: str | None = None, delete_all: bool = False) -> dict[str, Any]:
        sid = self.get_speaker_identifier()
        if sid is None:
            return {"ok": True, "deleted": 0, "biometrics": self.biometrics_status()}
        if delete_all:
            n = sid.clear_profiles()
            wav_deleted = self._remove_person_samples_dir(delete_all=True)
        else:
            pid = (person_id or "").strip().lower()
            if not pid:
                raise ValueError("Wymagane person_id lub all=true")
            n = 1 if sid.remove_profile(pid) else 0
            wav_deleted = self._remove_person_samples_dir(person_id=pid)
        if sid.profiles_path is not None:
            sid.save_profiles()
        self._bump_biometrics_version()
        return {"ok": True, "deleted": n, "wav_samples_deleted": wav_deleted, "biometrics": self.biometrics_status()}

    def update_biometrics_config(
        self,
        *,
        threshold: float | None = None,
        min_margin: float | None = None,
        cluster_threshold: float | None = None,
    ) -> dict[str, Any]:
        updates: dict[str, str] = {}
        sid = self.get_speaker_identifier()
        if threshold is not None:
            th = float(threshold)
            if not (0.30 <= th <= 0.95):
                raise ValueError("Próg biometrii musi być w zakresie 0.30–0.95")
            updates["ALFRED_SPEAKER_THRESHOLD"] = f"{th:.2f}"
            if sid is not None:
                sid.threshold = th
        if min_margin is not None:
            mg = float(min_margin)
            if not (0.0 <= mg <= 0.30):
                raise ValueError("Minimalna przewaga (margin) musi być w zakresie 0.00–0.30")
            updates["ALFRED_SPEAKER_MIN_MARGIN"] = f"{mg:.2f}"
            if sid is not None:
                sid.min_margin = mg
        if cluster_threshold is not None:
            cth = float(cluster_threshold)
            if not (0.30 <= cth <= 0.90):
                raise ValueError("Próg grupowania nieznanych mówców (Osoba#) musi być w zakresie 0.30–0.90")
            updates["ALFRED_CLUSTER_THRESHOLD"] = f"{cth:.2f}"
            if sid is not None:
                sid.cluster_threshold = cth
        if updates:
            try:
                self.env_mgr.update(updates)
            except Exception as exc:
                log.debug("Could not persist speaker thresholds to .env: %s", exc)
            eff_th = float(sid.threshold) if sid is not None else float(updates.get("ALFRED_SPEAKER_THRESHOLD", DEFAULT_SPEAKER_THRESHOLD))
            eff_mg = float(sid.min_margin) if sid is not None else float(updates.get("ALFRED_SPEAKER_MIN_MARGIN", DEFAULT_SPEAKER_MIN_MARGIN))
            eff_cl = float(sid.cluster_threshold) if sid is not None else float(updates.get("ALFRED_CLUSTER_THRESHOLD", DEFAULT_CLUSTER_THRESHOLD))
            # Persist thresholds right next to profiles.json (`config.json`) so they survive rebuilds, .env resets, and Redis flushes!
            sroot = self._voiceprint_samples_root()
            if sroot is not None:
                try:
                    save_biometrics_config(
                        sroot.parent,
                        threshold=eff_th,
                        min_margin=eff_mg,
                        cluster_threshold=eff_cl,
                    )
                except Exception as exc:
                    log.debug("Could not persist biometrics config.json: %s", exc)
            # Sync live threshold/margin/cluster_threshold to unified AudioGateway via Redis
            try:
                cfg_payload = {
                    "threshold": eff_th,
                    "min_margin": eff_mg,
                    "cluster_threshold": eff_cl,
                }
                self.privacy_store._r.set("alfred:biometrics:config", json.dumps(cfg_payload))
            except Exception:
                pass
        return {"ok": True, "updated": sorted(updates.keys()), "biometrics": self.biometrics_status()}

    def transcribe_audio_bytes(
        self,
        raw_bytes: bytes,
        *,
        capture_source: str = "mic_chat",
        capture_zone: str = "biuro",
        speaker_override: str | None = None,
        start_ts_ms: int | None = None,
        end_ts_ms: int | None = None,
        coalesce: bool = False,
        force_new_utterance: bool = False,
    ) -> dict[str, Any]:
        if not raw_bytes:
            raise ValueError("Nagranie audio jest puste")
        if len(raw_bytes) > 12 * 1024 * 1024:
            raise ValueError("Nagranie przekracza limit 12 MiB")
        t0 = time.monotonic()
        # Accept raw 16kHz WAV (0.1 ms fast-path) or WebM/Opus/MP4/OGG via ffmpeg pipes (0 temp files)
        pcm16 = decode_audio_bytes_to_pcm16(raw_bytes, timeout_s=20.0)
        t_dec = time.monotonic()
        if len(pcm16) < 640:  # < 20 ms of 16 kHz mono PCM16
            return {
                "text": "",
                "chunk_text": "",
                "merged": False,
                "chunk_index": 0,
                "chunks_count": 0,
                "confidence": 0.0,
                "model": "none",
                "language": "pl",
                "guard_mode": os.environ.get("ALFRED_STT_GUARD_MODE", "guarded"),
                "fallback_used": False,
                "decode_ms": round((t_dec - t0) * 1000, 1),
                "stt_ms": 0.0,
                "audio_ms": int(len(pcm16) / 32),
                "biometrics": self.identify_speaker_pcm(pcm16),
            }
        # Unified pipeline: delegate to AudioGateway (:8095) — EXACT SAME path as Dell Wyse!
        if self._use_remote_audio_gateway():
            gw_payload: dict[str, Any] = {
                "audio_b64": base64.b64encode(pcm16).decode("ascii"),
                "format": "pcm16",
                "zone": capture_zone,
                "node_id": f"admin-{capture_source}",
                "source_type": "admin",
                "publish_l1": False,
                "publish_wake": False,
                "respect_privacy": False,
                "enqueue_refine": True,
                "use_dedup": False,
                "coalesce": bool(coalesce),
                "force_new_utterance": bool(force_new_utterance),
            }
            if speaker_override is not None:
                gw_payload["speaker_override"] = speaker_override
            if start_ts_ms is not None:
                gw_payload["start_ts_ms"] = int(start_ts_ms)
            if end_ts_ms is not None:
                gw_payload["end_ts_ms"] = int(end_ts_ms)
            gw_res = self._audio_gateway_json(
                "/v1/ingest",
                method="POST",
                body=gw_payload,
                timeout=30.0,
            )
            t_gw = time.monotonic()
            text = str(gw_res.get("text") or "").strip()
            chunk_text = str(gw_res.get("chunk_text") or text).strip()
            bio = self._enrich_biometrics_names(gw_res.get("biometrics") or {})
            inbox_clip_id: str | None = None
            if chunk_text or (bio.get("available") and not bio.get("confident")):
                try:
                    clip = self._capture_biometrics_inbox_clip(
                        pcm16,
                        source=capture_source,
                        text=chunk_text,
                        zone=capture_zone,
                        bio=bio,
                    )
                    if clip is not None:
                        inbox_clip_id = clip["clip_id"]
                except Exception as exc:
                    log.debug("Biometrics inbox capture skipped: %s", exc)
            refine_job_id = gw_res.get("refine_job_id")
            if refine_job_id and inbox_clip_id:
                with self._stt_refine_lock:
                    self._remote_refine_clips[str(refine_job_id)] = inbox_clip_id
                    self._remote_refine_clips_order.append(str(refine_job_id))
                    while len(self._remote_refine_clips_order) > 200:
                        old_jid = self._remote_refine_clips_order.pop(0)
                        self._remote_refine_clips.pop(old_jid, None)
            return {
                "text": text,
                "chunk_text": chunk_text,
                "text_fast": str(gw_res.get("text_fast") or text),
                "merged": bool(gw_res.get("merged", False)),
                "chunk_index": int(gw_res.get("chunk_index") or 0),
                "chunks_count": int(gw_res.get("chunks_count") or 1),
                "total_audio_ms": int(gw_res.get("total_audio_ms") or gw_res.get("audio_ms") or (len(pcm16) / 32)),
                "merge_gap_ms": gw_res.get("merge_gap_ms"),
                "merge_reset_reason": gw_res.get("merge_reset_reason"),
                "confidence": round(float(gw_res.get("confidence") or 0.0), 3),
                "model": str(gw_res.get("model") or "audio-gateway"),
                "language": str(gw_res.get("language") or "pl"),
                "guard_mode": os.environ.get("ALFRED_STT_GUARD_MODE", "guarded"),
                "fallback_used": bool(gw_res.get("fallback_used", False)),
                "decode_ms": round((t_dec - t0) * 1000, 1),
                "stt_ms": round(float(gw_res.get("stt_ms") or ((t_gw - t_dec) * 1000)), 1),
                "audio_ms": int(gw_res.get("audio_ms") or (len(pcm16) / 32)),
                "biometrics": bio,
                "inbox_clip_id": inbox_clip_id,
                "utterance_id": gw_res.get("utterance_id"),
                "refine_job_id": refine_job_id,
                "refine_pending": bool(gw_res.get("refine_pending", refine_job_id is not None)),
                "refine_model": gw_res.get("refine_model"),
                "pipeline": "unified_audio_gateway",
            }
        # Local in-process fallback (only when ALFRED_AUDIO_GATEWAY_URL is unset or mocked in unit tests)
        bio_holder: dict[str, Any] = {}
        sid_local = self.get_speaker_identifier()

        def _run_bio() -> None:
            try:
                if sid_local is not None:
                    b_res, b_vec = sid_local.identify_with_embedding(pcm16)
                    bio_holder["res"] = self._enrich_biometrics_names(b_res)
                    bio_holder["vec"] = b_vec
                else:
                    bio_holder["res"] = self.identify_speaker_pcm(pcm16, allow_cluster=False)
                    bio_holder["vec"] = []
            except Exception as exc:
                log.debug("Parallel speaker biometrics failed: %s", exc)
                bio_holder["res"] = {"available": False, "detected_speaker": "unknown", "confident": False, "is_unknown_cluster": False, "reason": "error"}
                bio_holder["vec"] = []

        bio_thread = threading.Thread(target=_run_bio, name="admin-speaker-bio", daemon=True)
        bio_thread.start()
        stt = self.get_stt_backend()
        res = stt.transcribe(pcm16, language="pl")
        t_stt = time.monotonic()
        bio_thread.join(timeout=5.0)
        bio = bio_holder.get("res") or self.identify_speaker_pcm(b"", allow_cluster=False)
        bio_vec: list[float] = list(bio_holder.get("vec") or [])

        text = self._house_dict.normalize(res.text or "")
        if getattr(res, "is_hallucination", False):
            text = ""
        # Commit continuous unknown-speaker clustering (`Osoba#N`) ONLY on validated speech (identical to AudioGateway)
        if text and sid_local is not None and bio_vec and not bio.get("confident"):
            try:
                bio = self._enrich_biometrics_names(
                    sid_local.apply_unknown_clustering(
                        bio,
                        bio_vec,
                        pcm16,
                        zone=capture_zone,
                        text_preview=text,
                        allow_create=True,
                        allow_mutate=True,
                    )
                )
            except Exception as exc:
                log.debug("Local unknown-speaker clustering skipped: %s", exc)
        inbox_clip_id: str | None = None
        if text or (bio.get("available") and not bio.get("confident")):
            try:
                clip = self._capture_biometrics_inbox_clip(
                    pcm16,
                    source=capture_source,
                    text=text,
                    zone=capture_zone,
                    bio=bio,
                )
                if clip is not None:
                    inbox_clip_id = clip["clip_id"]
            except Exception as exc:
                log.debug("Biometrics inbox capture skipped: %s", exc)
        res_model = getattr(res, "model", None) or getattr(stt, "model_name", "polish-guarded-stt")
        conf_val = round(float(getattr(res, "confidence", 1.0)), 3)
        audio_ms = int(len(pcm16) / 32)  # 16000 Hz * 2 B = 32 B/ms
        now_ms = int(time.time() * 1000)
        eff_end_ms = int(end_ts_ms) if end_ts_ms is not None else now_ms
        eff_start_ms = int(start_ts_ms) if start_ts_ms is not None else max(0, eff_end_ms - audio_ms)
        ov_sp = (speaker_override or "").strip().lower()
        eff_sp = ov_sp if (ov_sp and ov_sp != "auto") else (str(bio.get("detected_speaker") or "unknown").strip().lower() or "unknown")
        local_parsed = parse_wake_utterance(text) if text else None
        if text:
            coal = self._local_coalescer.ingest_chunk(
                zone=capture_zone,
                source_type="admin",
                speaker=eff_sp,
                fast_text=text,
                start_ts_ms=eff_start_ms,
                end_ts_ms=eff_end_ms,
                duration_ms=audio_ms,
                is_wake=bool(local_parsed and local_parsed.is_wake),
                is_stop=bool(local_parsed and local_parsed.is_stop),
                coalesce=bool(coalesce),
                force_new=bool(force_new_utterance),
            )
        else:
            coal = {
                "utterance_id": None,
                "merged": False,
                "chunk_index": 0,
                "chunks_count": 0,
                "chunk_text": "",
                "full_text": "",
                "full_fast_text": "",
                "total_duration_ms": audio_ms,
                "gap_ms": None,
                "reset_reason": None,
            }
        refine_job_id, refine_model = (
            self._enqueue_stt_refinement(
                pcm16=pcm16,
                fast_text=text,
                fast_confidence=conf_val,
                fast_model=str(res_model),
                duration_ms=audio_ms,
                zone=capture_zone,
                speaker=eff_sp,
                inbox_clip_id=inbox_clip_id,
                utterance_id=coal["utterance_id"],
                chunk_index=int(coal["chunk_index"]),
                full_fast_text=str(coal["full_fast_text"]),
                merged=bool(coal["merged"]),
            )
            if text
            else (None, None)
        )
        return {
            "text": str(coal["full_text"]),
            "chunk_text": text,
            "text_fast": str(coal["full_fast_text"]),
            "utterance_id": coal["utterance_id"],
            "merged": bool(coal["merged"]),
            "chunk_index": int(coal["chunk_index"]),
            "chunks_count": int(coal["chunks_count"]),
            "total_audio_ms": int(coal["total_duration_ms"]),
            "merge_gap_ms": coal["gap_ms"],
            "merge_reset_reason": coal["reset_reason"],
            "confidence": conf_val,
            "model": str(res_model),
            "language": str(getattr(res, "language", "pl") or "pl"),
            "guard_mode": os.environ.get("ALFRED_STT_GUARD_MODE", "guarded"),
            "fallback_used": "whisper" in str(res_model).lower() and "guarded" in str(getattr(stt, "model_name", "")).lower(),
            "decode_ms": round((t_dec - t0) * 1000, 1),
            "stt_ms": round((t_stt - t_dec) * 1000, 1),
            "audio_ms": audio_ms,
            "biometrics": bio,
            "inbox_clip_id": inbox_clip_id,
            "refine_job_id": refine_job_id,
            "refine_pending": refine_job_id is not None,
            "refine_model": refine_model,
        }

    def process_continuous_audio_bytes(
        self,
        raw_bytes: bytes,
        *,
        speaker: str = "przemek",
        zone: str = "biuro",
        house_mode: str = "SOLO_PRZEMEK",
        private_mode: bool = False,
        remote_audience: bool = False,
        save_to_memory: bool = False,
        armed: bool = False,
        barge_in_only: bool = False,
        start_ts_ms: int | None = None,
        end_ts_ms: int | None = None,
        force_new_utterance: bool = False,
    ) -> dict[str, Any]:
        """Process one browser-VAD speech segment identically to home `AudioGateway` + `VoiceWorker` wake rules.

        Flow:
        1. Local Polish-guarded STT + local voice biometrics (CAM++_LM) IN PARALLEL
        2. Unified single-speaker L1 utterance coalescing (< 4 s gap, same speaker, no wake word)
        3. Wake-word & voice-stop detection (`Alfred`, `Hej Alfred`, `Alfred?`, `Alfred, stop`)
        4. Resident-Only Wake authorization (`PersonRegistry` — child/guest/unknown ignored with 0 chime & 0 reply)
        5. Ambient speech without wake word: never speaks aloud; if `save_to_memory=True` and recording is
           allowed (respecting DESIGN.md 1.2 private_mode & remote_audience), archives/updates L1 in place.
        """
        zone_priv_pre = bool(private_mode) or self.privacy_store.is_private(zone)
        allow_coalesce = not (zone_priv_pre or remote_audience or barge_in_only or armed)
        stt = self.transcribe_audio_bytes(
            raw_bytes,
            capture_source="continuous",
            capture_zone=zone,
            speaker_override=speaker,
            start_ts_ms=start_ts_ms,
            end_ts_ms=end_ts_ms,
            coalesce=allow_coalesce,
            force_new_utterance=bool(armed or force_new_utterance),
        )
        text = str(stt.get("text") or "").strip()
        chunk_text = str(stt.get("chunk_text") or text).strip()
        bio = stt.get("biometrics") or {}
        req_sp = (speaker or "przemek").strip().lower()
        auto_mode = req_sp == "auto"

        if auto_mode:
            det_id = str(bio.get("detected_speaker") or "unknown").strip().lower()
            sp_key = det_id if det_id else "unknown"
        else:
            sp_key = req_sp

        profile = self.hps.registry.get(sp_key) if sp_key != "unknown" and not is_unknown_cluster_id(sp_key) else None
        voice_access = profile.voice_access if profile is not None else "none"
        if profile is not None:
            speaker_name = profile.display_name
            requester_id = profile.person_id
        elif is_unknown_cluster_id(sp_key):
            speaker_name = format_cluster_display_name(sp_key)
            requester_id = sp_key
        elif sp_key == "unknown":
            speaker_name = "Nieznany głos"
            requester_id = "unknown"
        else:
            speaker_name = speaker.strip() or "Gość"
            requester_id = sp_key or "guest"

        def _deny_reason_text() -> str:
            if auto_mode and is_unknown_cluster_id(requester_id):
                sc = round(float(bio.get("cluster_score") or bio.get("score") or 0.0) * 100)
                smp = int(bio.get("cluster_samples") or 1)
                return (
                    f"Resident-Only Wake (biometria Auto): wykryto nieznanego mówcę {speaker_name} "
                    f"({sc}% • {smp} prób.) — przypisz go w zakładce 🧬 Biometria głosu, jeśli to domownik."
                )
            if auto_mode and requester_id == "unknown":
                r = str(bio.get("reason") or "")
                sc = round(float(bio.get("score") or 0.0) * 100)
                th = round(float(bio.get("threshold") or DEFAULT_SPEAKER_THRESHOLD) * 100)
                if r == "no_profiles_enrolled":
                    return "Biometria (Auto): brak nagranych wzorców głosu — nagraj głos domowników w zakładce 👥 Osoby."
                if r == "ambiguous_margin":
                    return f"Biometria (Auto): niejednoznaczny głos ({sc}%, zbyt mała różnica między osobami) — zignorowano."
                return f"Resident-Only Wake (biometria Auto): nierozpoznany głos ({sc}% < próg {th}%) — zignorowano."
            if auto_mode:
                sc = round(float(bio.get("score") or 0.0) * 100)
                return f"Resident-Only Wake (biometria Auto): rozpoznano {speaker_name} ({sc}%), ale voice_access='none' — zignorowano."
            return f"Resident-Only Wake: {speaker_name} ma voice_access='none' (ignorowany)."

        try:
            mode_enum = HouseMode(house_mode)
        except ValueError:
            mode_enum = HouseMode.SOLO_PRZEMEK
        zone_priv = bool(private_mode) or self.privacy_store.is_private(zone)
        privacy = PrivacyState(
            mode=mode_enum,
            present_ids=frozenset({requester_id}),
            remote_audience=bool(remote_audience),
            private_mode=zone_priv,
        )

        base_out: dict[str, Any] = {
            **stt,
            "speaker": requester_id,
            "speaker_name": speaker_name,
            "speaker_mode": "auto" if auto_mode else "manual",
            "biometric_attributed": auto_mode,
            "voice_access": voice_access,
            "zone": zone,
            "allow_recording": bool(privacy.allow_recording),
            "is_wake": False,
            "wake_only": False,
            "is_stop": False,
            "command": "",
            "triggered_by": None,
            "deny_reason": None,
            "saved_to_memory": False,
            "memory_save": {"requested": bool(save_to_memory), "saved": False, "reason": "disabled"},
            "ack_wav_b64": None,
        }

        if not chunk_text:
            base_out["action"] = "ignore"
            base_out["reason"] = "silence_or_hallucination"
            return base_out

        parsed = parse_wake_utterance(chunk_text)
        base_out["is_wake"] = parsed.is_wake
        base_out["wake_only"] = parsed.wake_only
        base_out["is_stop"] = parsed.is_stop

        # 1. Explicit barge-in / stop command ("Alfred, stop", "Alfred, cisza", or bare "stop"/"cisza" while armed)
        if parsed.is_stop and (parsed.is_wake or armed):
            if voice_access == "none":
                base_out["action"] = "wake_denied"
                base_out["deny_reason"] = _deny_reason_text()
                return base_out
            base_out["action"] = "stop_speaking"
            base_out["command"] = parsed.command
            base_out["triggered_by"] = "wake_word" if parsed.is_wake else "armed_window"
            return base_out

        # 2. Standalone wake word ("Alfred!" / "Hej Alfred?") -> play ack chime & open armed command window
        if parsed.is_wake and parsed.wake_only:
            if voice_access == "none":
                base_out["action"] = "wake_denied"
                base_out["deny_reason"] = _deny_reason_text()
                return base_out
            base_out["action"] = "wake_armed"
            base_out["triggered_by"] = "wake_word"
            base_out["ack_wav_b64"] = self.synthesize_chime_wav("ack")["wav_b64"]
            return base_out

        # 3. Wake word + command OR armed follow-up window command
        if parsed.is_wake or (armed and not barge_in_only):
            if voice_access == "none":
                base_out["action"] = "wake_denied"
                base_out["deny_reason"] = _deny_reason_text()
                return base_out
            cmd = parsed.command if parsed.is_wake else text
            base_out["action"] = "command"
            base_out["command"] = cmd
            base_out["triggered_by"] = "wake_word" if parsed.is_wake else "armed_window"
            if parsed.is_wake:
                base_out["ack_wav_b64"] = self.synthesize_chime_wav("ack")["wav_b64"]
            return base_out

        # 4. Ambient speech without wake word (real home passive listening)
        if barge_in_only:
            base_out["action"] = "ignore"
            base_out["reason"] = "ambient_during_tts"
            return base_out

        if save_to_memory:
            if not privacy.allow_recording:
                base_out["action"] = "ambient_private_dropped"
                base_out["memory_save"] = {"requested": True, "saved": False, "reason": "privacy_blocked"}
                return base_out
            mem_res = self._record_chat_to_memory(
                zone=zone,
                speaker=requester_id,
                text=text,
                text_fast=str(stt.get("text_fast") or text),
                stt_model=str(stt.get("model") or "audio-gateway"),
                confidence=float(stt.get("confidence") or 1.0),
                node_id="admin-continuous",
                external_utterance_id=stt.get("utterance_id"),
                is_continuation=bool(stt.get("merged", False)),
                audio_duration_ms=int(stt.get("total_audio_ms") or stt.get("audio_ms") or 0) or None,
            )
            if mem_res.get("utterance_id") is not None:
                self._link_inbox_clip_l1(stt.get("inbox_clip_id"), mem_res.get("utterance_id"))
            if mem_res.get("external_utterance_id") and stt.get("refine_job_id"):
                self.link_stt_refinement_l1(
                    stt.get("refine_job_id"),
                    external_utterance_id=mem_res.get("external_utterance_id"),
                    speaker=requester_id,
                    zone=zone,
                )
            base_out["action"] = "ambient_recorded" if mem_res.get("saved") else "ambient_ignored"
            base_out["saved_to_memory"] = bool(mem_res.get("saved"))
            base_out["memory_save"] = mem_res
            return base_out

        base_out["action"] = "ambient_ignored"
        return base_out

    def audio_status(self) -> dict[str, Any]:
        tts_cfg = self.get_tts_config()
        voices = self.list_tts_voices()
        bio_st = self.biometrics_status()
        if self._use_remote_audio_gateway():
            gw_ok = False
            gw_info: dict[str, Any] = {}
            try:
                gw_info = self._audio_gateway_json("/health", method="GET", timeout=2.0)
                gw_ok = gw_info.get("status") == "ok"
            except Exception as exc:
                log.debug("AudioGateway /health unreachable (%s): %s", self.audio_gateway_url, exc)
            return {
                "tts_available": bool(tts_cfg.get("active_installed")) or len(voices) > 0,
                "tts_engine": tts_cfg["engine"],
                "tts_voice": tts_cfg["voice"],
                "supertonic_steps": tts_cfg["supertonic_steps"],
                "tts_engines": tts_cfg["engines"],
                "tts_voices": voices,
                "default_voice": tts_cfg["voice"],
                "stt_pipeline": "unified_audio_gateway",
                "audio_gateway_url": self.audio_gateway_url,
                "audio_gateway_ok": gw_ok,
                "stt_available": gw_ok,
                "stt_guard_mode": os.environ.get("ALFRED_STT_GUARD_MODE", "guarded"),
                "stt_model": gw_info.get("fast_model") if gw_ok else None,
                "stt_dual_pass": bool(gw_info.get("dual_pass", False)) if gw_ok else False,
                "stt_accurate_model": gw_info.get("accurate_model") if gw_ok else None,
                "connected_edge_nodes": list(gw_info.get("connected_tts_nodes") or []) if gw_ok else [],
                "audio_gateway_stats": gw_info.get("stats") if gw_ok else {},
                "biometrics_available": bool(bio_st.get("available")),
                "biometrics_model": bio_st.get("model"),
                "biometrics_enrolled_count": int(bio_st.get("enrolled_count") or 0),
            }
        stt_root = Path(os.environ.get("ALFRED_STT_MODELS_DIR", "/models/stt"))
        stt_ok = (self._stt_backend is not None) or (stt_root / "parakeet-tdt-0.6b-v3").is_dir() or (stt_root / "small").is_dir()
        return {
            "tts_available": bool(tts_cfg.get("active_installed")) or len(voices) > 0,
            "tts_engine": tts_cfg["engine"],
            "tts_voice": tts_cfg["voice"],
            "supertonic_steps": tts_cfg["supertonic_steps"],
            "tts_engines": tts_cfg["engines"],
            "tts_voices": voices,
            "default_voice": tts_cfg["voice"],
            "stt_pipeline": "local_fallback",
            "audio_gateway_url": None,
            "audio_gateway_ok": False,
            "stt_available": stt_ok,
            "stt_guard_mode": os.environ.get("ALFRED_STT_GUARD_MODE", "guarded"),
            "stt_model": getattr(self._stt_backend, "model_name", "polish-guarded(parakeet+whisper-pl)") if stt_ok else None,
            "stt_dual_pass": self._has_accurate_stt_available(),
            "stt_accurate_model": self._accurate_stt_label() if self._has_accurate_stt_available() else None,
            "connected_edge_nodes": [],
            "audio_gateway_stats": {},
            "biometrics_available": bool(bio_st.get("available")),
            "biometrics_model": bio_st.get("model"),
            "biometrics_enrolled_count": int(bio_st.get("enrolled_count") or 0),
        }

    def debug_redis_l1_dump(
        self,
        *,
        zone: str | None = None,
        limit: int = 80,
        query: str = "",
    ) -> list[dict[str, Any]]:
        """Read current RAM-only Redis L1 sorted-set buffer entries (available ONLY in debug_mode)."""
        if not self.debug_mode:
            raise PermissionError("Podgląd bufora RAM Redis L1 wymaga trybu debug (--debug / ALFRED_ADMIN_DEBUG=1).")
        rl1 = self.redis_l1._r
        zones = [zone] if zone else sorted(
            {k.split("l1:", 1)[1] for k in rl1.keys("l1:*") if k.startswith("l1:")}
        )
        q_low = query.strip().lower()
        rows: list[dict[str, Any]] = []
        for z in zones:
            try:
                items = rl1.zrevrange(f"l1:{z}", 0, max(1, int(limit)) - 1)
            except Exception:
                continue
            for raw in items:
                try:
                    parsed = json.loads(raw) if isinstance(raw, str) else {}
                except ValueError:
                    parsed = {"text": str(raw)}
                text = str(parsed.get("text", ""))
                speaker = str(parsed.get("speaker", "?"))
                if q_low and q_low not in text.lower() and q_low not in speaker.lower():
                    continue
                rows.append(
                    {
                        "zone": z,
                        "speaker": speaker,
                        "text": text,
                        "ts": parsed.get("ts"),
                    }
                )
        rows.sort(key=lambda r: float(r.get("ts") or 0.0), reverse=True)
        return rows[: int(limit)]

    def wipe_all_memory(
        self,
        *,
        dry_run: bool = True,
        include_vaults: bool = False,
        include_biometrics: bool = False,
    ) -> dict[str, Any]:
        """Preview or wipe ALL memory (L1/L2/L3/KG/messages/digests/router/jobs/Redis) preserving chat logins."""
        res = self.pg.admin_wipe_all_memory(dry_run=dry_run, include_vaults=include_vaults)
        bio_sum = self.biometrics_storage_summary()
        res["biometrics_included"] = bool(include_biometrics)
        res["biometrics"] = bio_sum
        if include_biometrics:
            res.setdefault("counts", {})["biometrics_profiles"] = bio_sum["profiles"]
            res["counts"]["biometrics_samples"] = bio_sum["wav_samples"]
            res["counts"]["biometrics_inbox"] = bio_sum["inbox_clips"]
            res["counts"]["total"] = int(res["counts"].get("total") or 0) + int(bio_sum["total_items"])
        if dry_run:
            return res

        if include_biometrics:
            res["biometrics_wiped"] = self.wipe_all_biometrics()

        redis_l1_flushed = False
        streams_trimmed: list[str] = []
        orchestrator_restarted = False

        try:
            self.redis_l1._r.flushdb()
            redis_l1_flushed = True
        except Exception as exc:
            log.warning("Could not flush redis-l1 during wipe-all: %s", exc)

        r = self.privacy_store._r
        for skey in ("stream:l1_transcripts", "stream:wake_commands"):
            try:
                r.xtrim(skey, maxlen=0)
                streams_trimmed.append(skey)
            except Exception:
                pass
        self.hot_cache.invalidate_all()

        # Restart orchestrator so in-RAM L2 ZoneSessions & classifier reset cleanly
        try:
            self.docker.restart_service("orchestrator")
            orchestrator_restarted = True
        except Exception as exc:
            log.debug("Orchestrator restart skipped after wipe-all: %s", exc)

        res["redis_l1_flushed"] = redis_l1_flushed
        res["streams_trimmed"] = streams_trimmed
        res["orchestrator_restarted"] = orchestrator_restarted
        return res

    def _reprovision_synapse_after_reset(self) -> dict[str, Any]:
        """Clear Synapse media_store on disk and re-register @przemek / @marta + fresh MATRIX_SYNC_ACCOUNTS."""
        if not self.docker.available():
            return {"reprovisioned": False, "reason": "docker_socket_unavailable"}

        # Wait for freshly reset Synapse to finish migrating its schema and pass /health
        healthy = self.docker.wait_service_healthy("matrix-synapse", timeout_s=50.0)
        if not healthy:
            # Also allow direct HTTP /health probe in case Docker healthcheck interval lags
            syn_url = self.bridges.synapse_url.rstrip("/")
            for _ in range(15):
                try:
                    with urllib.request.urlopen(f"{syn_url}/health", timeout=3) as resp:
                        if 200 <= resp.status < 300:
                            healthy = True
                            break
                except Exception:
                    time.sleep(1.0)
        if not healthy:
            return {"reprovisioned": False, "reason": "synapse_not_healthy_timeout"}

        # Clear cached bridged media files inside /data/media_store
        media_cleared = False
        try:
            rc_m, _ = self.docker.exec_in_service(
                "matrix-synapse",
                ["sh", "-c", "rm -rf /data/media_store/* 2>/dev/null || true"],
                timeout=20.0,
            )
            media_cleared = rc_m == 0
        except Exception as exc:
            log.warning("Could not clear Synapse media_store: %s", exc)

        # Register @przemek (admin) and @marta (non-admin) and log in to obtain fresh access tokens
        prov_script = """
import json, os, secrets, subprocess, urllib.request
tokens = {}
for user, admin_flag in (("przemek", "-a"), ("marta", "--no-admin")):
    cred = f"/data/.alfred_cred_{user}"
    if os.path.isfile(cred):
        pw = open(cred, encoding="utf-8").read().strip()
    else:
        pw = ""
    if not pw:
        pw = secrets.token_urlsafe(24)
        with open(cred, "w", encoding="utf-8") as fh:
            fh.write(pw + "\\n")
        try:
            os.chmod(cred, 0o600)
        except OSError:
            pass
    subprocess.run(
        ["register_new_matrix_user", "-u", user, "-p", pw, admin_flag, "-c", "/data/homeserver.yaml", "http://127.0.0.1:8008"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    payload = json.dumps({
        "type": "m.login.password",
        "identifier": {"type": "m.id.user", "user": user},
        "password": pw,
        "initial_device_display_name": "Alfred Read-Only Archiver",
    }).encode("utf-8")
    req = urllib.request.Request(
        "http://127.0.0.1:8008/_matrix/client/v3/login",
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        tokens[user] = json.loads(resp.read().decode("utf-8"))["access_token"]
print(json.dumps(tokens))
"""
        rc, out = self.docker.exec_in_service("matrix-synapse", ["python3", "-c", prov_script], timeout=35.0)
        if rc != 0:
            return {"reprovisioned": False, "media_cleared": media_cleared, "error": f"synapse_provision_rc_{rc}"}
        lines = [ln.strip() for ln in out.splitlines() if ln.strip().startswith("{")]
        if not lines:
            return {"reprovisioned": False, "media_cleared": media_cleared, "error": "synapse_provision_no_json"}
        toks = json.loads(lines[-1])
        sync_val = f"przemek:{toks['przemek']},marta:{toks['marta']}"
        self.env_mgr.set_internal_key("MATRIX_SYNC_ACCOUNTS", sync_val)
        return {
            "reprovisioned": True,
            "media_cleared": media_cleared,
            "accounts_provisioned": ["przemek", "marta"],
            "env_updated": True,
        }

    def wipe_all_databases(
        self,
        *,
        dry_run: bool = True,
        wipe_alfred_db: bool = True,
        reset_persons: bool = False,
        wipe_bridges_db: bool = True,
        wipe_redis: bool = True,
        wipe_signal: bool = True,
        wipe_biometrics: bool = True,
    ) -> dict[str, Any]:
        """Preview (`dry_run=True`) or execute (`dry_run=False`) a complete Factory Reset across ALL Alfred databases:
        PostgreSQL (`alfred`, `synapse`, `mautrix_whatsapp`, `mautrix_meta`), Redis (`:6379` + RAM `:6380`), Signal, and Voice Biometrics.
        Preserves `.env` (API keys), LLM/STT/TTS models, and auto-reprovisions Matrix accounts after Synapse reset.
        """
        pg_overview = (
            self.pg.admin_all_databases_overview(include_vaults=self.debug_mode)
            if hasattr(self.pg, "admin_all_databases_overview")
            else {}
        )
        redis_main_keys = 0
        redis_l1_keys = 0
        try:
            redis_main_keys = int(self.privacy_store._r.dbsize())
        except Exception:
            pass
        try:
            redis_l1_keys = int(self.redis_l1._r.dbsize())
        except Exception:
            pass
        sig_accounts: list[str] = []
        sig_online = False
        try:
            sst = self.bridges.signal_status()
            sig_online = bool(sst.get("ok"))
            sig_accounts = [str(a) for a in (sst.get("accounts") or []) if a]
        except Exception:
            pass
        bio_summary = self.biometrics_storage_summary()

        preview_payload = {
            "dry_run": dry_run,
            "targets": {
                "wipe_alfred_db": bool(wipe_alfred_db),
                "reset_persons": bool(reset_persons),
                "wipe_bridges_db": bool(wipe_bridges_db),
                "wipe_redis": bool(wipe_redis),
                "wipe_signal": bool(wipe_signal),
                "wipe_biometrics": bool(wipe_biometrics),
            },
            "postgres": pg_overview,
            "redis": {
                "main_keys": redis_main_keys,
                "l1_ram_keys": redis_l1_keys,
                "total_keys": redis_main_keys + redis_l1_keys,
            },
            "signal": {
                "online": sig_online,
                "accounts_count": len(sig_accounts),
            },
            "biometrics": bio_summary,
            "env_preserved": True,
            "models_preserved": True,
        }
        if dry_run:
            return preview_payload

        if not any((wipe_alfred_db, wipe_bridges_db, wipe_redis, wipe_signal, wipe_biometrics)):
            raise ValueError("Wybierz przynajmniej jedną bazę danych lub magazyn do wyczyszczenia")

        docker_avail = bool(self.docker and self.docker.available())
        stopped_services: list[str] = []
        started_services: list[str] = []
        errors: list[str] = []

        # 1. Stop writers cleanly before wiping databases
        to_stop: list[str] = []
        if wipe_alfred_db or wipe_redis or wipe_bridges_db:
            to_stop.extend(["orchestrator", "l1-archiver"])
        if wipe_bridges_db:
            to_stop.extend(["mautrix-whatsapp", "mautrix-meta", "matrix-synapse"])

        if docker_avail:
            for svc in to_stop:
                try:
                    self.docker.stop_service(svc, timeout=10)
                    stopped_services.append(svc)
                except Exception as exc:
                    errors.append(f"stop {svc}: {exc}")

        alfred_res: dict[str, Any] = {"skipped": True}
        sibling_res: dict[str, Any] = {}
        redis_res: dict[str, Any] = {"main_flushed": False, "l1_flushed": False}
        signal_res: dict[str, Any] = {"skipped": True}
        biometrics_res: dict[str, Any] = {"skipped": True}
        synapse_reprov: dict[str, Any] = {"skipped": True}

        try:
            # 2. Clear local voice biometrics (STRICT_LOCAL voiceprints + WAV samples + post-factum inbox)
            if wipe_biometrics:
                try:
                    biometrics_res = self.wipe_all_biometrics()
                except Exception as exc:
                    biometrics_res = {"error": str(exc)}
                    errors.append(f"biometrics: {exc}")

            # 2b. Clear Signal linked sessions (local only, does not unregister phone number)
            if wipe_signal:
                try:
                    signal_res = self.bridges.purge_chat_logins(
                        platforms=["signal"],
                        users=["przemek", "marta"],
                        redis_client=None,
                        clear_sync_tokens=False,
                    )
                except Exception as exc:
                    signal_res = {"error": str(exc)}
                    errors.append(f"signal: {exc}")

            # 3. Truncate ALL operational/memory/audit tables in `alfred` PostgreSQL DB
            if wipe_alfred_db:
                alfred_res = self.pg.admin_wipe_alfred_database_complete(reset_persons=bool(reset_persons))

            # 4. Wipe ALL bridge PostgreSQL databases (`synapse`, `mautrix_whatsapp`, `mautrix_meta`)
            if wipe_bridges_db:
                for sdb in ("mautrix_whatsapp", "mautrix_meta", "synapse"):
                    try:
                        sibling_res[sdb] = self.pg.admin_reset_sibling_database(sdb)
                    except Exception as exc:
                        sibling_res[sdb] = {"wiped": False, "error": str(exc)}
                        errors.append(f"pg:{sdb}: {exc}")

            # 5. FLUSHALL on BOTH Redis instances (`redis:6379` + `redis-l1:6380`)
            if wipe_redis:
                try:
                    self.privacy_store._r.flushall()
                    redis_res["main_flushed"] = True
                except Exception as exc:
                    redis_res["main_error"] = str(exc)
                    errors.append(f"redis-main: {exc}")
                try:
                    self.redis_l1._r.flushall()
                    redis_res["l1_flushed"] = True
                except Exception as exc:
                    redis_res["l1_error"] = str(exc)
                    errors.append(f"redis-l1: {exc}")
            self.hot_cache.invalidate_all()

            # 6. Bring Matrix Synapse back first & auto-reprovision @przemek / @marta + fresh MATRIX_SYNC_ACCOUNTS
            if wipe_bridges_db and docker_avail:
                try:
                    self.docker.start_service("matrix-synapse")
                    started_services.append("matrix-synapse")
                    synapse_reprov = self._reprovision_synapse_after_reset()
                except Exception as exc:
                    synapse_reprov = {"reprovisioned": False, "error": str(exc)}
                    errors.append(f"synapse-reprovision: {exc}")
                for bsvc in ("mautrix-whatsapp", "mautrix-meta"):
                    try:
                        self.docker.start_service(bsvc)
                        started_services.append(bsvc)
                    except Exception as exc:
                        errors.append(f"start {bsvc}: {exc}")
        finally:
            # 7. Always bring core Alfred daemons (`l1-archiver`, `orchestrator`) back online cleanly!
            if docker_avail:
                for core_svc in ("l1-archiver", "orchestrator"):
                    if core_svc in stopped_services:
                        try:
                            self.docker.start_service(core_svc)
                            started_services.append(core_svc)
                        except Exception as exc:
                            errors.append(f"start {core_svc}: {exc}")

        return {
            "dry_run": False,
            "ok": len(errors) == 0,
            "targets": preview_payload["targets"],
            "alfred_db": alfred_res,
            "sibling_dbs": sibling_res,
            "redis": redis_res,
            "signal": signal_res,
            "biometrics": biometrics_res,
            "synapse_reprovision": synapse_reprov,
            "services_stopped": stopped_services,
            "services_started": started_services,
            "errors": errors,
            "env_preserved": True,
            "models_preserved": True,
        }

    def _record_chat_to_memory(
        self,
        *,
        zone: str,
        speaker: str,
        text: str,
        text_fast: str | None = None,
        stt_model: str = "web-chat",
        confidence: float = 1.0,
        node_id: str = "admin-web-chat",
        external_utterance_id: str | None = None,
        is_continuation: bool = False,
        audio_duration_ms: int | None = None,
    ) -> dict[str, Any]:
        """Persist a Web Chat user utterance into permanent L1 (PG) and feed stream:l1_transcripts (L2/L3)."""
        uid = (external_utterance_id or "").strip() or f"webchat:{uuid.uuid4().hex[:12]}"
        now_ts = time.time()
        l1_id: int | None = None
        stream_ok = False
        try:
            save_kw: dict[str, Any] = {
                "zone": zone,
                "speaker": speaker,
                "text": text,
                "external_utterance_id": uid,
                "stt_model_fast": stt_model,
                "confidence": confidence,
                "node_id": node_id,
                "audio_duration_ms": audio_duration_ms,
                "text_fast": text_fast if text_fast is not None else text,
                "replace_on_conflict": bool(is_continuation),
            }
            try:
                l1_id = self.pg.save_l1_utterance(**save_kw)
            except TypeError:
                save_kw.pop("text_fast", None)
                save_kw.pop("replace_on_conflict", None)
                l1_id = self.pg.save_l1_utterance(**save_kw)
        except Exception as exc:
            log.warning("Admin chat L1 PG save failed: %s", exc)

        try:
            self.l1_stream.publish(
                zone=zone,
                speaker=speaker,
                text=text,
                ts=now_ts,
                utterance_id=uid,
                event="utterance_append" if is_continuation else "utterance_draft",
                stt_model=stt_model,
                confidence=confidence,
                node_id=node_id,
                duration_ms=audio_duration_ms,
            )
            stream_ok = True
        except Exception as exc:
            log.warning("Admin chat stream:l1_transcripts publish failed (%s); falling back to redis-l1", exc)
            try:
                self.redis_l1.append_utterance(zone, speaker, text, ts=now_ts, external_utterance_id=uid)
            except Exception:
                pass

        saved = (l1_id is not None) or stream_ok
        return {
            "requested": True,
            "saved": saved,
            "merged": bool(is_continuation),
            "utterance_id": l1_id,
            "external_utterance_id": uid,
            "stream_published": stream_ok,
            "reason": ("updated_l1_continuation" if is_continuation else "saved_to_l1_pipeline") if saved else "storage_error",
        }

    def run_full_flow_chat(
        self,
        *,
        question: str,
        speaker: str = "przemek",
        zone: str = "biuro",
        house_mode: str = "SOLO_PRZEMEK",
        channel: str = "public",  # 'public' (room voice) | 'private' (1:1 Signal DM)
        children_present: bool = False,
        remote_audience: bool = False,
        private_mode: bool = False,
        save_to_memory: bool = False,
        chat_mode: str = "auto",  # 'auto' | 'mediator' | 'research'
        biometrics: dict[str, Any] | None = None,
        refine_job_id: str | None = None,
        inbox_clip_id: str | None = None,
        on_sentence: Any = None,
    ) -> dict[str, Any]:
        """Execute the COMPLETE Alfred production pipeline (respecting mode-based vault access!).

        While admin memory-browsing endpoints strictly forbid reading personal vaults,
        the interactive Web Chat runs the exact production `TurnHandler` + `filter_l3_facts`:
        - `SOLO_PRZEMEK` / `SOLO_MARTA` (without REMOTE_AUDIENCE) or `channel='private'` unlocks
          the matching owner's vault (and forces 100% local Bocian, zero Gemini egress).
        - `FAMILY`, `GUESTS`, `RELATIVES`, `STRANGERS`, `REMOTE_AUDIENCE` on `channel='public'`
          withhold personal vaults cleanly.
        """
        t0 = time.monotonic()
        first_sent_ms: float | None = None
        ch = "private" if str(channel or "public").strip().lower() == "private" else "public"

        def _wrapped_sentence(sent: str) -> None:
            nonlocal first_sent_ms
            if first_sent_ms is None:
                first_sent_ms = round((time.monotonic() - t0) * 1000, 1)
            if on_sentence is not None:
                on_sentence(sent)

        q = (question or "").strip()
        if not q:
            raise ValueError("Pytanie nie może być puste")

        # 1. Resident-Only Wake authorization check (exact production PersonRegistry rules)
        sp_key = speaker.strip().lower()
        if sp_key == "auto":
            sp_key = str((biometrics or {}).get("detected_speaker") or "unknown").strip().lower() or "unknown"
        profile = self.hps.registry.get(sp_key) if sp_key != "unknown" else None
        if profile is None:
            voice_access = "none"
            speaker_name = "Nieznany głos" if sp_key == "unknown" else (speaker.strip() or "Gość")
            requester_id = sp_key or "guest"
        else:
            voice_access = profile.voice_access
            speaker_name = profile.display_name
            requester_id = profile.person_id

        if voice_access == "none":
            return {
                "text": "",
                "sentences": [],
                "denied": True,
                "deny_reason": f"Resident-Only Wake: mówca {speaker_name!r} ma voice_access={voice_access!r} (ignorowany — 0 reakcji głosowej, DESIGN.md 1.6).",
                "route": "WAKE_DENIED",
                "backend": "policy_block",
                "speaker": requester_id,
                "speaker_name": speaker_name,
                "biometrics": biometrics,
                "ttft_ms": round((time.monotonic() - t0) * 1000, 1),
                "total_ms": round((time.monotonic() - t0) * 1000, 1),
                "pii_masked": [],
                "l3_used": 0,
                "l3_public_used": 0,
                "vault_used": False,
                "vault_withheld": False,
                "channel": ch,
                "tool_results": [],
                "blocked_tools": [],
                "signal_details": None,
                "chime_confirm": False,
                "has_more": False,
                "saved_to_memory": False,
                "memory_save": {
                    "requested": bool(save_to_memory),
                    "saved": False,
                    "reason": "wake_denied" if save_to_memory else "disabled",
                },
            }

        # 2. Construct PrivacyState (also respects live Redis private_mode for the zone)
        hh = self.get_household()
        raw_hm_str = str(house_mode or "").strip().upper()
        solo_owner = parse_solo_mode_owner(raw_hm_str)
        try:
            mode_enum = HouseMode(raw_hm_str)
        except ValueError:
            mode_enum = HouseMode.SOLO if solo_owner else HouseMode.SOLO_PRZEMEK
            if not solo_owner:
                solo_owner = requester_id if requester_id in hh.adult_ids else hh.primary_adult_id
        zone_priv = private_mode or self.privacy_store.is_private(zone)
        present = {requester_id}
        if solo_owner:
            present = {solo_owner}
        elif mode_enum == HouseMode.FAMILY:
            present = set(hh.adult_ids)
        elif mode_enum in (HouseMode.GUESTS, HouseMode.RELATIVES, HouseMode.STRANGERS):
            present = {requester_id, "guest"}
        if children_present:
            present.update(hh.child_ids or ("child",))
        privacy = PrivacyState(
            mode=mode_enum,
            present_ids=frozenset(present),
            children_present=bool(children_present),
            remote_audience=bool(remote_audience),
            private_mode=bool(zone_priv),
            solo_owner_id=solo_owner,
        )

        # 3. Hierarchical fast memory retrieval: T0 Pre-Gate -> T1 Redis/RAM KG -> T2 RAM L3/Agenda -> T3 L2 -> T4 Archive
        cloud_ok = bool(self.gemini.api_key)
        bundle = self.retriever.retrieve(
            question=q,
            zone=zone,
            requester_id=requester_id,
            channel=ch,
            privacy=privacy,
            cloud_available=cloud_ok,
            person_registry=self.hps.registry,
            calendar=self.proactive_monitor.calendar,
        )
        allowed_scopes = bundle.allowed_scopes
        q_emb = bundle.query_embedding
        pre_decision = bundle.pre_decision
        is_agenda = bundle.daily_agenda_query
        raw_l3 = bundle.raw_l3
        eff_allowed = bundle.eff_allowed_l3
        public_allowed = bundle.public_allowed_l3
        l3_withheld = bundle.l3_withheld
        vault_used = bundle.vault_used
        vault_withheld = bundle.vault_withheld
        past_l2_dec = bundle.past_l2_decision
        l2_summary = bundle.l2_summary
        active_l2_sid = bundle.active_l2_session_id
        historical_l2 = bundle.historical_l2
        chat_messages = bundle.chat_messages
        message_digests = bundle.message_digests
        agenda_items = bundle.agenda_items
        kg_entities = bundle.kg_entities
        kg_relations = bundle.kg_relations
        household_roster = bundle.household_roster
        domain_context = list(getattr(bundle, "domain_context", None) or [])
        recent_l1 = list(getattr(bundle, "recent_l1", None) or [])

        # 4. PII scrub preview & exact Layer-0 downgrade diagnostics (mirrors TurnHandler 1:1)
        t_pii0 = time.monotonic()
        scrubbed_q, pii_map = self.scrubber.anonymize(q)
        pii_tags = list(pii_map.placeholder_to_original.keys())
        pii_ms = round((time.monotonic() - t_pii0) * 1000, 1)

        allow_cloud = (not privacy.private_mode) and cloud_ok
        sensitive_kg = has_sensitive_items(kg_relations)
        sensitive_agenda = has_sensitive_items(agenda_items)
        sensitive_digests = has_sensitive_items(message_digests)
        sensitive_domain = any(
            bool(d.get("strict_local"))
            or str(d.get("scope") or "").startswith("PRIVATE:")
            or str(d.get("category") or "") in ("finance", "health", "contacts", "sentiment")
            for d in domain_context
        )
        downgrade_reasons: list[str] = []
        if privacy.private_mode:
            downgrade_reasons.append("private_mode")
        if has_sensitive_context(eff_allowed):
            downgrade_reasons.append("vault_or_sensitive_l3")
        if sensitive_kg:
            downgrade_reasons.append("private_kg_relations")
        if sensitive_agenda:
            downgrade_reasons.append("private_agenda")
        if sensitive_digests:
            downgrade_reasons.append("private_digests")
        if sensitive_domain:
            downgrade_reasons.append(f"domain_context({len(domain_context)})")
        if historical_l2:
            downgrade_reasons.append(f"historical_l2({len(historical_l2)})")
        if recent_l1:
            downgrade_reasons.append(f"recent_l1({len(recent_l1)})")
        if chat_messages:
            downgrade_reasons.append(f"messages_archive({len(chat_messages)})")
        if not cloud_ok:
            downgrade_reasons.append("gemini_api_key_missing")

        _wd_pl = ("poniedziałek", "wtorek", "środa", "czwartek", "piątek", "sobota", "niedziela")
        now = dt.datetime.now().astimezone()
        now_label = f"{_wd_pl[now.weekday()]} {now.strftime('%d.%m.%Y %H:%M')}"
        presence_label = f"{speaker_name} ({mode_enum.value})"
        handler = self._build_turn_handler()

        t_llm0 = time.monotonic()
        llm_first_ms: float | None = None

        def _tracked_sentence(sent: str) -> None:
            nonlocal llm_first_ms
            if llm_first_ms is None:
                llm_first_ms = round((time.monotonic() - t_llm0) * 1000, 1)
            _wrapped_sentence(sent)

        if chat_mode == "mediator":
            res = handler.handle_mediator_turn(
                topic=q,
                positions=l2_summary or f"{speaker_name}: {q}",
                requester_id=requester_id,
                speaker_name=speaker_name,
                channel=ch,
                privacy=privacy,
                now_label=now_label,
                presence_label=presence_label,
                on_sentence=_tracked_sentence,
            )
        elif chat_mode == "research":
            res = handler.handle_research_turn(
                question=q,
                requester_id=requester_id,
                speaker_name=speaker_name,
                channel=ch,
                privacy=privacy,
                now_label=now_label,
                presence_label=presence_label,
                l3_candidates=raw_l3,
                l2_summary=l2_summary,
                on_sentence=_tracked_sentence,
            )
        else:
            res = handler.handle_turn(
                question=q,
                requester_id=requester_id,
                speaker_name=speaker_name,
                zone=zone,
                channel=ch,
                privacy=privacy,
                voice_access=voice_access,
                now_label=now_label,
                presence_label=presence_label,
                l3_candidates=raw_l3,
                l2_summary=l2_summary,
                historical_l2=historical_l2,
                chat_messages=chat_messages,
                message_digests=message_digests,
                agenda_items=agenda_items,
                kg_relations=kg_relations,
                domain_context=domain_context,
                recent_l1=recent_l1,
                daily_agenda_query=is_agenda,
                household_roster=household_roster,
                pre_decision=pre_decision,
                query_embedding=q_emb,
                on_sentence=_tracked_sentence,
            )
        llm_total_ms = round((time.monotonic() - t_llm0) * 1000, 1)

        # 5. Optional L1 -> L2 -> L3 memory ingestion (strictly respects privacy & F16 guards!)
        t_mem0 = time.monotonic()
        if not save_to_memory:
            memory_save: dict[str, Any] = {"requested": False, "saved": False, "reason": "disabled"}
        elif not privacy.allow_recording:
            memory_save = {"requested": True, "saved": False, "reason": "privacy_blocked"}
        elif res.backend == "system_command":
            memory_save = {"requested": True, "saved": False, "reason": "privacy_cmd_skipped"}
        else:
            memory_save = self._record_chat_to_memory(zone=zone, speaker=requester_id, text=q)
            if memory_save.get("utterance_id") is not None and inbox_clip_id:
                self._link_inbox_clip_l1(inbox_clip_id, memory_save.get("utterance_id"))
            if memory_save.get("external_utterance_id") and refine_job_id:
                self.link_stt_refinement_l1(
                    refine_job_id,
                    external_utterance_id=memory_save.get("external_utterance_id"),
                    speaker=requester_id,
                    zone=zone,
                )
        memory_save_ms = round((time.monotonic() - t_mem0) * 1000, 1)

        total_ms = round((time.monotonic() - t0) * 1000, 1)
        model_used = (
            self.gemini.last_used_model
            if res.backend == "gemini"
            else ("bocian-s-1.01" if res.backend == "bocian" else res.backend)
        )
        timings_ms = {
            **bundle.timings_ms,
            "pii_ms": pii_ms,
            "llm_ttft_ms": llm_first_ms if llm_first_ms is not None else llm_total_ms,
            "llm_total_ms": llm_total_ms,
            "memory_save_ms": memory_save_ms,
            "total_ms": total_ms,
        }
        out: dict[str, Any] = {
            "text": res.text,
            "sentences": res.sentences,
            "denied": False,
            "route": res.route.value,
            "pre_router_confidence": round(pre_decision.confidence, 3),
            "pre_router_reason": pre_decision.reason,
            "sensitive_context_downgrade": (
                has_sensitive_context(eff_allowed)
                or sensitive_kg
                or sensitive_agenda
                or sensitive_digests
                or sensitive_domain
                or bool(chat_messages)
                or bool(historical_l2)
                or bool(recent_l1)
            ),
            "backend": res.backend,
            "model_used": model_used,
            "ttft_ms": first_sent_ms if first_sent_ms is not None else total_ms,
            "total_ms": total_ms,
            "timings_ms": timings_ms,
            "allowed_scopes": allowed_scopes,
            "pii_masked": pii_tags,
            "kg_used": len(kg_relations),
            "l3_used": len(eff_allowed),
            "l3_public_used": len(public_allowed),
            "historical_l2_used": len(historical_l2),
            "past_l2_triggered": bool(past_l2_dec.triggered),
            "messages_used": len(chat_messages),
            "digests_used": len(message_digests),
            "agenda_used": len(agenda_items),
            "daily_agenda_query": is_agenda,
            "max_tier_reached": bundle.max_tier_reached,
            "stopped_early": bundle.stopped_early,
            "stop_reason": bundle.stop_reason,
            "vault_used": vault_used,
            "vault_withheld": vault_withheld,
            "channel": ch,
            "speaker": requester_id,
            "speaker_name": speaker_name,
            "biometrics": biometrics,
            "tool_results": res.tool_results,
            "blocked_tools": res.blocked_tools,
            "signal_details": res.signal_details,
            "private_channel_note": res.private_channel_note,
            "chime_confirm": res.chime_confirm,
            "has_more": res.has_more,
            "saved_to_memory": bool(memory_save["saved"]),
            "memory_save": memory_save,
        }
        if self.debug_mode:
            def _withhold_reason(f: Any) -> str:
                if f.scope.startswith("PRIVATE:"):
                    owner = f.scope.split(":", 1)[1]
                    if owner != requester_id:
                        return f"vault_other_owner({owner})"
                    if ch != "private" and privacy.mode not in (HouseMode.SOLO_PRZEMEK, HouseMode.SOLO_MARTA):
                        return f"vault_requires_solo_or_1to1(mode={privacy.mode.value})"
                    if privacy.remote_audience:
                        return "vault_blocked_remote_audience"
                    return "vault_restricted"
                if "SECRET" in (f.flags or ()):
                    return "secret_flag"
                if requester_id in (f.hidden_from or ()):
                    return f"hidden_from({requester_id})"
                if privacy.children_present:
                    return "children_present"
                if privacy.remote_audience:
                    return "remote_audience"
                return f"mode_restricted({privacy.mode.value})"

            prompt_facts_preview = TurnHandler._format_facts(
                eff_allowed,
                l2_summary,
                res.private_channel_note,
                historical_l2=historical_l2,
                chat_messages=chat_messages,
                message_digests=message_digests,
                agenda_items=agenda_items,
                kg_relations=kg_relations,
                domain_context=domain_context,
                recent_l1=recent_l1,
                daily_agenda_query=is_agenda,
                household_roster=household_roster if res.route != RouteTarget.LOCAL_HA else "",
            )
            out["debug_context"] = {
                "biometrics": biometrics,
                # Legacy flat fields preserved for compatibility
                "router_target": pre_decision.target.value,
                "router_confidence": round(pre_decision.confidence, 3),
                "router_reason": pre_decision.reason,
                "router_semantic_active": self.classifier.semantic_active,
                "router_probabilities": (
                    {k: round(v, 3) for k, v in pre_decision.probabilities.items()}
                    if pre_decision.probabilities
                    else {}
                ),
                "channel": ch,
                "vault_used": vault_used,
                "vault_withheld": vault_withheld,
                "past_l2_triggered": bool(past_l2_dec.triggered),
                "past_l2_score": past_l2_dec.score,
                "past_l2_reason": past_l2_dec.reason,
                "past_l2_hits": [
                    {
                        "session_id": h.get("session_id"),
                        "zone": h.get("zone"),
                        "scope": h.get("scope", "HOUSEHOLD"),
                        "topic": h.get("topic"),
                        "updated_at": h.get("updated_at"),
                        "summary": str(h.get("summary") or "")[:280],
                    }
                    for h in historical_l2
                ],
                "messages_archive_hits": len(chat_messages),
                "digests_hits": len(message_digests),
                "memory_save": memory_save,
                "l2_summary": l2_summary or "(brak bieżącej sesji L2 w strefie)",
                # In debug_mode, all effective L3 facts (including unlocked vaults!) are visible with clear scope & vault flag
                "l3_facts": [
                    {
                        "id": f.fact_id,
                        "scope": f.scope,
                        "category": f.category,
                        "owner_id": f.owner_id,
                        "content": f.content,
                        "is_vault": f.scope.startswith("PRIVATE:") or "SECRET" in f.flags,
                        "flags": list(f.flags),
                    }
                    for f in eff_allowed
                ],
                # Rich structured diagnostics for Admin Chat Debug Inspector
                "timings_ms": timings_ms,
                "retrieval": {
                    "max_tier_reached": bundle.max_tier_reached,
                    "stopped_early": bundle.stopped_early,
                    "stop_reason": bundle.stop_reason,
                    "cache_hits": bundle.cache_hits,
                    "kg_entities_matched": [
                        {"id": e.get("id"), "kind": e.get("kind"), "name": e.get("name"), "scope": e.get("scope")}
                        for e in kg_entities
                    ],
                    "kg_relations_used": [
                        {
                            "id": r.get("id"),
                            "subject": r.get("subject"),
                            "predicate": r.get("predicate"),
                            "object": r.get("object"),
                            "scope": r.get("scope"),
                        }
                        for r in kg_relations
                    ],
                    "kg_linked_l3_ids": bundle.kg_linked_l3_ids,
                    "kg_linked_l2_ids": bundle.kg_linked_l2_ids,
                },
                "privacy": {
                    "house_mode": mode_enum.value,
                    "zone": zone,
                    "channel": ch,
                    "speaker": speaker_name,
                    "requester_id": requester_id,
                    "voice_access": voice_access,
                    "present_ids": sorted(privacy.present_ids),
                    "children_present": bool(privacy.children_present),
                    "remote_audience": bool(privacy.remote_audience),
                    "private_mode": bool(privacy.private_mode),
                    "allow_recording": bool(privacy.allow_recording),
                    "allow_cloud": bool(allow_cloud),
                    "allowed_scopes": allowed_scopes,
                },
                "router": {
                    "pre_target": pre_decision.target.value,
                    "final_route": res.route.value,
                    "confidence": round(pre_decision.confidence, 3),
                    "reason": pre_decision.reason,
                    "semantic_active": self.classifier.semantic_active,
                    "embedder": type(self.embedder).__name__ if self.embedder is not None else "none",
                    "probabilities": (
                        {k: round(v, 3) for k, v in pre_decision.probabilities.items()}
                        if pre_decision.probabilities
                        else {}
                    ),
                    "cloud_available": cloud_ok,
                    "downgrade_reasons": downgrade_reasons,
                },
                "pii": {
                    "masked_tags": pii_tags,
                    "scrubbed_query": scrubbed_q,
                    "changed": scrubbed_q != q,
                },
                "context_injected": {
                    "l2_active_session_id": active_l2_sid,
                    "l2_active_summary": l2_summary or None,
                    "l3_candidates_total": len(raw_l3),
                    "l3_allowed": [
                        {
                            "id": f.fact_id,
                            "scope": f.scope,
                            "category": f.category,
                            "owner_id": f.owner_id,
                            "content": f.content,
                            "source_date": getattr(f, "source_date", None),
                            "is_vault": f.scope.startswith("PRIVATE:") or "SECRET" in f.flags,
                            "flags": list(f.flags),
                            "known_to": list(f.known_to),
                            "hidden_from": list(f.hidden_from),
                        }
                        for f in eff_allowed
                    ],
                    "agenda_items": [
                        {
                            "kind": it.get("kind"),
                            "when": it.get("when"),
                            "title": it.get("title"),
                            "location": it.get("location", ""),
                            "scope": it.get("scope", "HOUSEHOLD"),
                        }
                        for it in agenda_items
                    ],
                    "domain_context": [
                        {
                            "kind": d.get("kind"),
                            "title": d.get("title"),
                            "scope": d.get("scope"),
                            "category": d.get("category"),
                            "strict_local": bool(d.get("strict_local")),
                            "chars": len(str(d.get("text") or "")),
                            "preview": str(d.get("text") or "")[:400],
                        }
                        for d in domain_context
                        if isinstance(d, Mapping)
                    ],
                    "daily_agenda_query": is_agenda,
                    "household_roster": household_roster if res.route != RouteTarget.LOCAL_HA else "",
                    "l3_withheld": [
                        {
                            "id": f.fact_id,
                            "scope": f.scope,
                            "category": f.category,
                            "content": f.content,
                            "flags": list(f.flags),
                            "reason": _withhold_reason(f),
                        }
                        for f in l3_withheld
                    ],
                    "messages_archive": [
                        {
                            "msg_id": m.get("msg_id"),
                            "platform": m.get("platform"),
                            "chat_name": m.get("chat_name"),
                            "sender_name": m.get("sender_name"),
                            "scope": m.get("scope", "HOUSEHOLD"),
                            "sent_at": m.get("sent_at"),
                            "content": str(m.get("content") or "")[:240],
                        }
                        for m in chat_messages
                    ],
                    "digests": [
                        {
                            "digest_id": d.get("digest_id"),
                            "platform": d.get("platform"),
                            "chat_name": d.get("chat_name"),
                            "scope": d.get("scope", "HOUSEHOLD"),
                            "action_today": bool(d.get("action_today")),
                            "summary": str(d.get("summary") or "")[:240],
                        }
                        for d in message_digests
                    ],
                    "prompt_facts_preview": prompt_facts_preview[:2000],
                },
                "llm": {
                    "backend": res.backend,
                    "model_used": model_used,
                    "chat_mode": chat_mode,
                    "sentences_count": len(res.sentences),
                    "chars_count": len(res.text or ""),
                    "chime_confirm": bool(res.chime_confirm),
                    "has_more": bool(res.has_more),
                    "tool_calls_count": len(res.tool_results or []),
                    "blocked_tools": list(res.blocked_tools or []),
                },
            }
        if hasattr(self, "ext"):
            self.ext.record_latency(
                "chat",
                backend=str(res.backend or ""),
                model=str(model_used or ""),
                route=res.route.value,
                ttft_ms=out.get("ttft_ms"),
                total_ms=out.get("total_ms"),
            )
        return out
# ---------------------------------------------------------------------------


def make_admin_handler(ctx: AlfredAdminContext) -> type[BaseHTTPRequestHandler]:
    class AdminHTTPHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt: str, *args: Any) -> None:
            log.info("%s - %s", self.address_string(), fmt % args)

        def _accepts_gzip(self) -> bool:
            ae = (self.headers.get("Accept-Encoding") or "").lower()
            return "gzip" in ae

        def _is_https_request(self) -> bool:
            proto = (self.headers.get("X-Forwarded-Proto") or "").strip().lower()
            return proto == "https"

        def _current_session_user(self) -> dict[str, Any] | None:
            if not ctx.auth.is_enabled():
                hh = ctx.get_household()
                prim = hh.get_member(hh.primary_adult_id)
                return prim.to_dict() if prim else None
            tok = ctx.auth.extract_cookie_token(self.headers.get("Cookie"))
            return ctx.auth.verify_session_token(tok, household=ctx.get_household())

        def _check_api_auth(self, path: str, *, drain_body: bool = False) -> dict[str, Any] | None:
            """Verify resident PIN session for protected `/api/*` endpoints. Returns user dict or sends 401 and returns None."""
            if not path.startswith("/api/"):
                return {"id": "static"}
            if path in ("/api/auth/status", "/api/auth/login", "/api/auth/logout"):
                return {"id": "public"}
            if not ctx.auth.is_enabled():
                return self._current_session_user() or {"id": ctx.get_household().primary_adult_id}
            user = self._current_session_user()
            if user is not None:
                return user
            if drain_body:
                try:
                    length = int(self.headers.get("Content-Length", "0") or 0)
                    if 0 < length <= 2 * 1024 * 1024:
                        self.rfile.read(length)
                except Exception:
                    pass
            self._send_json(
                {"error": "Wymagane logowanie domownika (PIN)", "auth_required": True},
                status=401,
            )
            return None

        def _send_json(
            self,
            payload: Any,
            status: int = 200,
            *,
            extra_headers: list[tuple[str, str]] | None = None,
        ) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            use_gz = self._accepts_gzip() and len(body) >= 1024
            if use_gz:
                body = gzip.compress(body, compresslevel=5)
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            if use_gz:
                self.send_header("Content-Encoding", "gzip")
                self.send_header("Vary", "Accept-Encoding")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            for hk, hv in extra_headers or ():
                self.send_header(hk, hv)
            self.end_headers()
            self.wfile.write(body)

        def _read_json(self, max_bytes: int = 2 * 1024 * 1024) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0") or 0)
            if length <= 0:
                return {}
            if length > max_bytes:
                raise ValueError("Payload too large")
            raw = self.rfile.read(length)
            data = json.loads(raw.decode("utf-8"))
            if not isinstance(data, dict):
                raise ValueError("JSON body must be an object")
            return data

        def _serve_static(self, rel_path: str, *, query_v: str = "", head_only: bool = False) -> None:
            clean = rel_path.lstrip("/") or "index.html"
            if ".." in clean or clean.startswith("/"):
                self._send_json({"error": "Invalid path"}, 400)
                return
            target = (STATIC_DIR / clean).resolve()
            if not str(target).startswith(str(STATIC_DIR.resolve())) or not target.is_file():
                self._send_json({"error": "Not found"}, 404)
                return
            ctype, _ = mimetypes.guess_type(str(target))
            st = target.stat()
            asset_ver = _static_asset_version() if clean == "index.html" else ""
            cache_key = f"{clean}:{asset_ver}" if clean == "index.html" else clean
            cached = _STATIC_FILE_CACHE.get(cache_key)
            if cached and cached[0] == st.st_mtime_ns and cached[1] == st.st_size:
                etag, data = cached[2], cached[3]
            else:
                raw = target.read_bytes()
                data = _render_versioned_index_html(raw, asset_version=asset_ver) if clean == "index.html" else raw
                etag = f'W/"{st.st_mtime_ns:x}-{len(data):x}"'
                _STATIC_FILE_CACHE[cache_key] = (st.st_mtime_ns, st.st_size, etag, data)

            is_versioned_asset = clean != "index.html" and bool(query_v) and query_v == _static_asset_version()
            cache_hdr = (
                "public, max-age=31536000, immutable"
                if is_versioned_asset
                else ("no-store, must-revalidate" if clean == "index.html" else "no-cache")
            )
            if clean != "index.html" and self.headers.get("If-None-Match") == etag:
                self.send_response(304)
                self.send_header("ETag", etag)
                self.send_header("Cache-Control", cache_hdr)
                self.end_headers()
                return

            compressible = (ctype or "").startswith(("text/", "application/javascript", "application/json", "image/svg")) or clean.endswith((".js", ".css", ".html", ".svg"))
            use_gz = compressible and self._accepts_gzip() and len(data) >= 1024
            payload = data
            if use_gz:
                gz_hit = _STATIC_GZIP_CACHE.get(cache_key)
                if gz_hit and gz_hit[0] == etag:
                    payload = gz_hit[1]
                else:
                    payload = gzip.compress(data, compresslevel=6)
                    _STATIC_GZIP_CACHE[cache_key] = (etag, payload)

            self.send_response(200)
            self.send_header("Content-Type", f"{ctype or 'application/octet-stream'}; charset=utf-8")
            if use_gz:
                self.send_header("Content-Encoding", "gzip")
                self.send_header("Vary", "Accept-Encoding")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("ETag", etag)
            self.send_header("Cache-Control", cache_hdr)
            self.end_headers()
            if not head_only:
                self.wfile.write(payload)

        def do_HEAD(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            qs = urllib.parse.parse_qs(parsed.query)
            if path in ("/", "/index.html"):
                self._serve_static("index.html", head_only=True)
            elif path.startswith("/static/"):
                self._serve_static(path[len("/static/"):], query_v=(qs.get("v") or [""])[0], head_only=True)
            elif path == "/health":
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
            else:
                self.send_response(404)
                self.end_headers()

        def do_GET(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            qs = urllib.parse.parse_qs(parsed.query)
            try:
                if path == "/health":
                    self._send_json({"status": "ok", "vaults_accessible": bool(ctx.debug_mode), "debug_mode": ctx.debug_mode})
                    return
                if path == "/api/auth/status":
                    self._send_json(
                        ctx.auth.status_payload(
                            cookie_header=self.headers.get("Cookie"),
                            household=ctx.get_household(),
                        )
                    )
                    return
                if self._check_api_auth(path, drain_body=False) is None:
                    return
                if path == "/api/household":
                    self._send_json(ctx.get_household().to_api_dict())
                elif path == "/mcp":
                    ok_auth, auth_msg = ctx.mcp_server.check_auth(dict(self.headers.items()))
                    if not ok_auth:
                        self._send_json({"error": auth_msg}, 401)
                        return
                    self._send_json(ctx.mcp_server.status_summary())
                elif path == "/api/mcp/status":
                    self._send_json(ctx.get_mcp_status_overview())
                elif path == "/api/persons/360":
                    self._send_json(ctx.ext.get_person_360((qs.get("person_id") or qs.get("person") or [""])[0]))
                elif path == "/api/system/schedule":
                    self._send_json(ctx.ext.get_schedule_overview())
                elif path == "/api/router/examples":
                    self._send_json(
                        ctx.ext.list_router_examples(
                            q=(qs.get("q") or [""])[0],
                            label=(qs.get("label") or [""])[0],
                            limit=int((qs.get("limit") or ["150"])[0]),
                        )
                    )
                elif path == "/api/memory/inbox/hygiene":
                    self._send_json({"rules": ctx.ext.get_inbox_hygiene_rules()})
                elif path == "/api/safety/snapshots":
                    self._send_json({"snapshots": ctx.ext.list_safety_snapshots(limit=int((qs.get("limit") or ["15"])[0]))})
                elif path in ("/", "/index.html"):
                    self._serve_static("index.html")
                elif path.startswith("/static/"):
                    self._serve_static(path[len("/static/") :], query_v=(qs.get("v") or [""])[0])
                elif path == "/api/status/header":
                    self._send_json(ctx.header_status())
                elif path == "/api/jobs/active":
                    cached = getattr(ctx, "_header_status_cache", None)
                    llms_snap = cached[1].get("llms") if cached is not None else None
                    rec_lim = max(1, min(50, int((qs.get("recent_limit") or ["20"])[0])))
                    force_slots = (qs.get("force_slots") or ["0"])[0] in ("1", "true", "yes")
                    self._send_json(ctx.ext.get_active_jobs(llms=llms_snap, recent_limit=rec_lim, force_slots=force_slots))
                elif path == "/api/home":
                    self._send_json(ctx.ext.get_home_summary())
                elif path == "/api/overview":
                    self._send_json(ctx.overview())
                elif path == "/api/memory/stats":
                    stats = ctx.pg.admin_memory_stats(include_vaults=ctx.debug_mode)
                    stats["redis"] = ctx.redis_stats()
                    stats["biometrics"] = ctx.biometrics_storage_summary()
                    stats["debug_mode"] = ctx.debug_mode
                    self._send_json(stats)
                elif path in ("/api/memory/browse", "/api/debug/memory/browse"):
                    if not ctx.debug_mode:
                        self._send_json(
                            {
                                "error": "Przeglądanie surowej pamięci L1/L2/L3 i sejfów wymaga trybu debug (uruchom z --debug lub ALFRED_ADMIN_DEBUG=1).",
                                "debug_required": True,
                            },
                            403,
                        )
                        return
                    layer = (qs.get("layer") or ["l1"])[0]
                    limit = int((qs.get("limit") or ["50"])[0])
                    zone = (qs.get("zone") or [""])[0]
                    q = (qs.get("q") or [""])[0]
                    scope = (qs.get("scope") or [""])[0]
                    date_from = (qs.get("date_from") or [""])[0]
                    date_to = (qs.get("date_to") or [""])[0]
                    if layer == "redis_l1":
                        rows = ctx.debug_redis_l1_dump(zone=zone or None, limit=limit, query=q)
                    else:
                        rows = ctx.pg.admin_browse_memory(
                            layer,
                            limit=limit,
                            zone=zone or None,
                            query=q,
                            include_vaults=True,
                            scope_filter=scope,
                            date_from=date_from,
                            date_to=date_to,
                        )
                    self._send_json(
                        {
                            "layer": layer,
                            "scope": scope,
                            "debug_mode": True,
                            "vaults_excluded": False,
                            "vaults_included": True,
                            "rows": rows,
                        }
                    )
                elif path == "/api/debug/redis-l1":
                    if not ctx.debug_mode:
                        self._send_json(
                            {
                                "error": "Podgląd bufora RAM Redis L1 wymaga trybu debug (--debug lub ALFRED_ADMIN_DEBUG=1).",
                                "debug_required": True,
                            },
                            403,
                        )
                        return
                    zone = (qs.get("zone") or [""])[0]
                    limit = int((qs.get("limit") or ["80"])[0])
                    q = (qs.get("q") or [""])[0]
                    self._send_json({"debug_mode": True, "rows": ctx.debug_redis_l1_dump(zone=zone or None, limit=limit, query=q)})
                elif path in ("/api/memory/lineage", "/api/debug/memory/lineage"):
                    if not ctx.debug_mode:
                        self._send_json(
                            {
                                "error": "Podgląd źródeł pamięci (L3 ↔ L2 ↔ L1 / czaty) wymaga trybu debug (ALFRED_ADMIN_DEBUG=1).",
                                "debug_required": True,
                            },
                            403,
                        )
                        return
                    layer = (qs.get("layer") or ["l3"])[0]
                    raw_id = (qs.get("id") or [""])[0].strip()
                    if not raw_id:
                        raise ValueError("Wymagany parametr id")
                    limit = int((qs.get("limit") or ["80"])[0])
                    self._send_json(
                        ctx.pg.admin_memory_lineage(
                            layer=layer,
                            item_id=raw_id,
                            include_vaults=True,
                            limit=limit,
                        )
                    )
                elif path == "/api/memory/visibility-presets":
                    self._send_json(
                        {
                            "presets": list(get_visibility_presets().values()),
                            "flags": sorted(ALLOWED_PRIVACY_FLAGS),
                            "debug_mode": ctx.debug_mode,
                            "household": ctx.get_household().to_api_dict(),
                        }
                    )
                elif path == "/api/kg":
                    q = (qs.get("q") or [""])[0]
                    kind = (qs.get("kind") or [""])[0]
                    limit = int((qs.get("limit") or ["400"])[0])
                    inc_v = (qs.get("include_vaults") or ["0"])[0].strip().lower() in ("1", "true", "yes")
                    eff_vaults = bool(inc_v and ctx.debug_mode)
                    kg_res = ctx.pg.admin_kg_list(query=q, kind=kind, limit=limit, include_vaults=eff_vaults)
                    kg_res["vaults_included"] = eff_vaults
                    self._send_json(kg_res)
                elif path == "/api/kg/node-context":
                    nm = (qs.get("name") or [""])[0]
                    inc_v = (qs.get("include_vaults") or ["0"])[0].strip().lower() in ("1", "true", "yes")
                    eff_vaults = bool(inc_v and ctx.debug_mode)
                    lim = int((qs.get("limit") or ["12"])[0])
                    if hasattr(ctx.pg, "admin_kg_node_context"):
                        nc = ctx.pg.admin_kg_node_context(name=nm, include_vaults=eff_vaults, limit=lim)
                    else:
                        nc = {"name": nm, "aliases": [], "l3_facts": [], "l2_threads": [], "vaults_excluded": not eff_vaults}
                    self._send_json(nc)
                elif path == "/api/audit":
                    limit = int((qs.get("limit") or ["40"])[0])
                    audit_res = ctx.pg.admin_recent_audit(limit=limit, include_vault_log=ctx.debug_mode)
                    audit_res["debug_mode"] = ctx.debug_mode
                    self._send_json(audit_res)
                elif path == "/api/config":
                    self._send_json({"items": ctx.env_mgr.get_public_view()})
                elif path == "/api/docker/logs":
                    svc = (qs.get("service") or ["orchestrator"])[0]
                    tail = int((qs.get("tail") or ["80"])[0])
                    self._send_json({"service": svc, "logs": ctx.docker.tail_logs(svc, tail=tail)})
                elif path == "/api/audio/status":
                    self._send_json(ctx.audio_status())
                elif path == "/api/audio/stt/refinements":
                    raw_ids = (qs.get("ids") or [""])[0]
                    jids = [x.strip() for x in raw_ids.split(",") if x.strip()]
                    self._send_json({"jobs": ctx.get_stt_refinements(jids)})
                elif path == "/api/audio/chime":
                    kind = (qs.get("kind") or ["ack"])[0]
                    self._send_json(ctx.synthesize_chime_wav(kind))
                elif path == "/api/audio/biometrics":
                    self._send_json(ctx.biometrics_status())
                elif path == "/api/audio/biometrics/clusters":
                    self._send_json({"clusters": ctx.list_unknown_speaker_clusters()})
                elif path == "/api/audio/biometrics/clusters/sample":
                    cid = (qs.get("cluster_id") or [""])[0]
                    sid_tok = (qs.get("sample_id") or [""])[0]
                    dl = ((qs.get("download") or ["0"])[0]).strip().lower() in ("1", "true", "yes")
                    wav_bytes, fname = ctx.get_unknown_cluster_sample_wav(cid, sid_tok)
                    self.send_response(200)
                    self.send_header("Content-Type", "audio/wav")
                    self.send_header("Content-Length", str(len(wav_bytes)))
                    self.send_header("Cache-Control", "no-store")
                    if dl:
                        self.send_header("Content-Disposition", f'attachment; filename="{fname}"')
                    self.end_headers()
                    self.wfile.write(wav_bytes)
                elif path == "/api/audio/biometrics/inbox":
                    only_un = ((qs.get("only_unassigned") or ["0"])[0]).strip().lower() in ("1", "true", "yes")
                    inc_rec_raw = qs.get("include_recognized")
                    inc_asg_raw = qs.get("include_assigned")
                    inc_rec = (inc_rec_raw[0].strip().lower() in ("1", "true", "yes")) if inc_rec_raw else None
                    inc_asg = (inc_asg_raw[0].strip().lower() in ("1", "true", "yes")) if inc_asg_raw else None
                    lim = int((qs.get("limit") or ["30"])[0])
                    self._send_json(
                        {
                            "clips": ctx.list_biometrics_inbox(
                                only_unassigned=only_un,
                                include_recognized=inc_rec,
                                include_assigned=inc_asg,
                                limit=lim,
                            )
                        }
                    )
                elif path == "/api/audio/biometrics/inbox/audio":
                    cid = (qs.get("clip_id") or [""])[0]
                    dl = ((qs.get("download") or ["0"])[0]).strip().lower() in ("1", "true", "yes")
                    wav_bytes, fname = ctx.get_biometrics_inbox_wav(cid)
                    self.send_response(200)
                    self.send_header("Content-Type", "audio/wav")
                    self.send_header("Content-Length", str(len(wav_bytes)))
                    self.send_header("Cache-Control", "no-store")
                    if dl:
                        self.send_header("Content-Disposition", f'attachment; filename="{fname}"')
                    self.end_headers()
                    self.wfile.write(wav_bytes)
                elif path == "/api/audio/biometrics/unattributed-l1":
                    sp_f = (qs.get("speaker") or ["unknown"])[0]
                    q_l1 = (qs.get("q") or [""])[0]
                    lim = int((qs.get("limit") or ["60"])[0])
                    d_from = (qs.get("date_from") or [""])[0]
                    d_to = (qs.get("date_to") or [""])[0]
                    rows = (
                        ctx.pg.admin_list_l1_for_speaker_attribution(
                            speaker_filter=sp_f,
                            query=q_l1,
                            limit=lim,
                            include_vaults=ctx.debug_mode,
                            date_from=d_from,
                            date_to=d_to,
                        )
                        if hasattr(ctx.pg, "admin_list_l1_for_speaker_attribution")
                        else []
                    )
                    self._send_json({"rows": rows, "speaker_filter": sp_f})
                elif path == "/api/audio/biometrics/sample":
                    pid = (qs.get("person_id") or [""])[0]
                    sid_tok = (qs.get("sample_id") or [""])[0]
                    dl = ((qs.get("download") or ["0"])[0]).strip().lower() in ("1", "true", "yes")
                    wav_bytes, fname = ctx.get_speaker_sample_wav(pid, sid_tok)
                    self.send_response(200)
                    self.send_header("Content-Type", "audio/wav")
                    self.send_header("Content-Length", str(len(wav_bytes)))
                    self.send_header("Cache-Control", "no-store")
                    if dl:
                        self.send_header("Content-Disposition", f'attachment; filename="{fname}"')
                    self.end_headers()
                    self.wfile.write(wav_bytes)
                elif path == "/api/audio/tts/config":
                    self._send_json(ctx.get_tts_config())
                elif path == "/api/audio/stt/config":
                    self._send_json(ctx.get_stt_config())
                elif path == "/api/dreaming/status":
                    self._send_json(ctx.get_dreaming_status())
                elif path == "/api/bridges/backfill/status":
                    self._send_json(ctx.get_backfill_status())
                elif path == "/api/bridges/backfill/chats":
                    self._send_json(
                        ctx.list_backfill_chats(
                            platform=(qs.get("platform") or [""])[0],
                            chat_type=(qs.get("chat_type") or ["all"])[0],
                            owner=(qs.get("owner") or [""])[0],
                            person_id=(qs.get("person_id") or [""])[0],
                            q=(qs.get("q") or [""])[0],
                            force_refresh=((qs.get("refresh") or ["0"])[0]).strip().lower() in ("1", "true", "yes"),
                        )
                    )
                elif path == "/api/bridges/accounts":
                    self._send_json(ctx.bridges_accounts_summary())
                elif path == "/api/bridges/ignored-chats":
                    self._send_json(
                        {
                            "items": ctx.pg.list_ignored_chats(
                                platform=(qs.get("platform") or [""])[0],
                                chat_type=(qs.get("chat_type") or ["all"])[0],
                            )
                            if hasattr(ctx.pg, "list_ignored_chats")
                            else []
                        }
                    )
                elif path == "/api/bridges/signal/status":
                    refresh_s = ((qs.get("refresh") or ["0"])[0]).strip().lower() in ("1", "true", "yes")
                    self._send_json(ctx._call_signal_status(force=refresh_s))
                elif path == "/api/bridges/signal/chat-config":
                    refresh_g = ((qs.get("refresh") or ["0"])[0]).strip().lower() in ("1", "true", "yes")
                    self._send_json(ctx.signal_chat_overview(force_refresh_groups=refresh_g))
                elif path == "/api/bridges/signal/qr":
                    owner_q = re.sub(r"[^a-z0-9_-]+", "", ((qs.get("owner") or [""])[0]).strip().lower())
                    raw_dev = ((qs.get("device_name") or [""])[0]).strip()
                    dev = raw_dev or (f"alfred-{owner_q}" if owner_q else "alfred")
                    bf_days_q = (qs.get("backfill_days") or [""])[0].strip()
                    if bf_days_q != "":
                        try:
                            ctx.configure_bridge_backfill_days("signal", int(bf_days_q))
                        except Exception:
                            pass
                    out_qr = ctx.bridges.signal_qr_data_url(device_name=dev)
                    out_qr["owner"] = owner_q or None
                    out_qr["backfill_days"] = ctx._default_backfill_days()
                    who_hint = f" na telefonie domownika @{owner_q}" if owner_q else " na telefonie"
                    out_qr["history_transfer_hint"] = (
                        f"Zeskanuj kod QR w aplikacji Signal{who_hint} (Ustawienia → Powiązane urządzenia → +) "
                        "i zatwierdź opcję 'Przenieś historię wiadomości' (~45 dni). "
                        "Możesz sparować osobne urządzenie Linked Device dla każdego z domowników — Alfred obsłuży oba konta równolegle bez duplikatów."
                    )
                    self._send_json(out_qr)
                elif path == "/api/bridges/matrix/poll":
                    bridge = (qs.get("bridge") or ["whatsapp"])[0]
                    user = (qs.get("user") or ["przemek"])[0]
                    self._send_json(ctx.bridges.poll_management_room(bridge=bridge, user=user))
                elif path == "/api/proactive/overview":
                    refresh = (qs.get("refresh") or ["0"])[0] in ("1", "true", "yes")
                    days_p = int((qs.get("days") or ["7"])[0])
                    inc_notif = (qs.get("include_notifications") or ["1"])[0].strip().lower() not in ("0", "false", "no")
                    self._send_json(
                        ctx.proactive_overview(
                            days=days_p,
                            force_refresh_calendar=refresh,
                            include_notifications=inc_notif,
                        )
                    )
                elif path == "/api/sentiment/overview":
                    self._send_json(
                        ctx.get_sentiment_overview(
                            category=(qs.get("category") or ["all"])[0],
                            days=int((qs.get("days") or ["30"])[0]),
                            date_from=(qs.get("date_from") or [""])[0],
                            date_to=(qs.get("date_to") or [""])[0],
                            platform=(qs.get("platform") or [""])[0],
                            chat_id=(qs.get("chat_id") or [""])[0],
                            zone=(qs.get("zone") or [""])[0],
                            speaker=(qs.get("speaker") or [""])[0],
                            label=(qs.get("label") or [""])[0],
                            arc=(qs.get("arc") or [""])[0],
                            override_filter=(qs.get("override_filter") or [""])[0],
                            sort=(qs.get("sort") or ["date_desc"])[0],
                            q=(qs.get("q") or [""])[0],
                            view=(qs.get("view") or ["threads"])[0],
                            limit=int((qs.get("limit") or ["60"])[0]),
                            include_rows=(qs.get("include_rows") or ["1"])[0].strip().lower() not in ("0", "false", "no"),
                            include_meta=(qs.get("include_meta") or ["1"])[0].strip().lower() not in ("0", "false", "no"),
                            include_backfill_targets=(qs.get("include_backfill_targets") or ["1"])[0].strip().lower() not in ("0", "false", "no"),
                        )
                    )
                elif path == "/api/sentiment/search":
                    self._send_json(
                        ctx.search_sentiment(
                            category=(qs.get("category") or ["all"])[0],
                            days=int((qs.get("days") or ["90"])[0]),
                            date_from=(qs.get("date_from") or [""])[0],
                            date_to=(qs.get("date_to") or [""])[0],
                            platform=(qs.get("platform") or [""])[0],
                            chat_id=(qs.get("chat_id") or [""])[0],
                            zone=(qs.get("zone") or [""])[0],
                            speaker=(qs.get("speaker") or [""])[0],
                            label=(qs.get("label") or [""])[0],
                            arc=(qs.get("arc") or [""])[0],
                            override_filter=(qs.get("override_filter") or [""])[0],
                            sort=(qs.get("sort") or ["date_desc"])[0],
                            q=(qs.get("q") or [""])[0],
                            view=(qs.get("view") or ["threads"])[0],
                            limit=int((qs.get("limit") or ["40"])[0]),
                            offset=int((qs.get("offset") or ["0"])[0]),
                        )
                    )
                elif path == "/api/sentiment/thread":
                    tkey = (qs.get("thread_key") or [""])[0]
                    self._send_json(ctx.get_sentiment_thread_turns(tkey))
                elif path == "/api/sentiment/backfill/status":
                    self._send_json(ctx.get_sentiment_backfill_status())
                elif path == "/api/sentiment/backfill/targets":
                    self._send_json(ctx.get_sentiment_backfill_targets())
                elif path == "/api/sentiment/config":
                    self._send_json(ctx.get_sentiment_config_overview())
                elif path == "/api/sentiment/learning":
                    self._send_json(
                        ctx.get_sentiment_learning_overview(
                            q=(qs.get("q") or [""])[0],
                            label=(qs.get("label") or [""])[0],
                            limit=int((qs.get("limit") or ["150"])[0]),
                        )
                    )
                elif path == "/api/calendars/overview":
                    proto = self.headers.get("X-Forwarded-Proto") or "https"
                    host_hdr = self.headers.get("X-Forwarded-Host") or self.headers.get("Host") or ""
                    origin = f"{proto}://{host_hdr}" if host_hdr else ""
                    self._send_json(ctx.get_calendars_overview(request_origin=origin))
                elif path == "/api/calendars/events":
                    days_v = int((qs.get("days") or ["14"])[0])
                    cid_q = (qs.get("calendar_id") or [""])[0].strip()
                    cid_list = [int(x.strip()) for x in cid_q.split(",") if x.strip().isdigit() and int(x.strip()) > 0]
                    cid_v: Any = cid_list if len(cid_list) > 1 else (cid_list[0] if cid_list else None)
                    self._send_json(ctx.list_calendar_events_api(days=days_v, calendar_id=cid_v))
                elif path == "/api/calendars/google/account/discover":
                    aid_v = int((qs.get("account_id") or ["0"])[0])
                    self._send_json(ctx.discover_google_account_calendars(aid_v))
                elif path == "/api/calendars/google/oauth/callback":
                    err_q = (qs.get("error") or [""])[0]
                    code_q = (qs.get("code") or [""])[0]
                    state_q = (qs.get("state") or [""])[0]
                    if err_q:
                        html_msg = (
                            "<!doctype html><meta charset='utf-8'><body style='font-family:sans-serif;background:#0f172a;color:#f8fafc;padding:32px'>"
                            f"<h2>❌ Autoryzacja Google przerwana</h2><p>{html.escape(err_q)}</p>"
                            "<p><a href='/#calendars/accounts' style='color:#60a5fa'>← Wróć do panelu Alfreda</a></p></body>"
                        )
                    else:
                        try:
                            res_cb = ctx.complete_google_oauth_account(code_or_url=code_q, state=state_q)
                            em = html.escape(str((res_cb.get("account") or {}).get("email") or "Google"))
                            n_rc = len(res_cb.get("remote_calendars") or [])
                            html_msg = (
                                "<!doctype html><meta charset='utf-8'><meta http-equiv='refresh' content='2;url=/#calendars/accounts'>"
                                "<body style='font-family:sans-serif;background:#0f172a;color:#f8fafc;padding:32px'>"
                                f"<h2>✅ Połączono konto Google ({em})</h2>"
                                f"<p>Wykryto kalendarzy: <strong>{n_rc}</strong>. Przekierowanie do panelu Alfreda…</p>"
                                "<p><a href='/#calendars/accounts' style='color:#60a5fa'>Przejdź teraz →</a></p></body>"
                            )
                        except Exception as exc_cb:
                            html_msg = (
                                "<!doctype html><meta charset='utf-8'><body style='font-family:sans-serif;background:#0f172a;color:#f8fafc;padding:32px'>"
                                f"<h2>❌ Błąd wymiany tokenu Google OAuth2</h2><p>{html.escape(str(exc_cb))}</p>"
                                "<p><a href='/#calendars/accounts' style='color:#60a5fa'>← Wróć do panelu Alfreda</a></p></body>"
                            )
                    raw_b = html_msg.encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(raw_b)))
                    self.end_headers()
                    self.wfile.write(raw_b)
                elif path == "/api/persons":
                    self._send_json(ctx.list_persons_overview())
                elif path == "/api/persons/contacts":
                    plat = (qs.get("platform") or [""])[0]
                    q_s = (qs.get("q") or [""])[0]
                    only_unm = (qs.get("only_unmapped") or ["0"])[0] in ("1", "true", "yes")
                    lim = int((qs.get("limit") or ["120"])[0])
                    contacts = (
                        ctx.pg.discover_bridge_contacts(platform=plat, query=q_s, only_unmapped=only_unm, limit=lim)
                        if hasattr(ctx.pg, "discover_bridge_contacts")
                        else []
                    )
                    self._send_json({"contacts": contacts})
                elif path == "/api/memory/inbox":
                    lim = int((qs.get("limit") or ["50"])[0])
                    min_c_raw = (qs.get("min_confidence") or [""])[0].strip()
                    max_c_raw = (qs.get("max_confidence") or [""])[0].strip()
                    self._send_json(
                        ctx.ext.get_knowledge_inbox(
                            limit=lim,
                            fact_date_from=(qs.get("fact_date_from") or [""])[0],
                            fact_date_to=(qs.get("fact_date_to") or [""])[0],
                            scope=(qs.get("scope") or [""])[0],
                            category=(qs.get("category") or [""])[0],
                            date_source=(qs.get("date_source") or [""])[0],
                            min_confidence=float(min_c_raw) if min_c_raw else None,
                            max_confidence=float(max_c_raw) if max_c_raw else None,
                            q=(qs.get("q") or [""])[0],
                        )
                    )
                elif path == "/api/timeline":
                    pid_q = (qs.get("person_id") or [""])[0]
                    q_s = (qs.get("q") or [""])[0]
                    lim = int((qs.get("limit") or ["80"])[0])
                    self._send_json(ctx.ext.get_timeline(person_id=pid_q, query=q_s, limit=lim))
                elif path == "/api/memory/chat-thread":
                    plat = (qs.get("platform") or [""])[0]
                    cid = (qs.get("chat_id") or [""])[0]
                    cname = (qs.get("chat_name") or [""])[0]
                    lim = int((qs.get("limit") or ["100"])[0])
                    self._send_json(ctx.ext.get_chat_thread(platform=plat, chat_id=cid, chat_name=cname, limit=lim))
                elif path == "/api/system/telemetry":
                    self._send_json(ctx.ext.get_system_telemetry())
                elif path == "/api/audio/zones":
                    self._send_json(ctx.ext.get_audio_zones_map())
                elif path == "/api/presence/status":
                    self._send_json(ctx.ext.get_presence_status())
                elif path == "/api/audit/summary":
                    self._send_json(ctx.ext.get_audit_summary())
                elif path == "/api/proactive/places-calendars":
                    self._send_json(ctx.ext.get_places_and_calendars())
                elif path == "/api/audio/biometrics/matrix":
                    self._send_json(ctx.ext.get_biometrics_matrix())
                elif path == "/api/persons/match-suggestions":
                    lim = int((qs.get("limit") or ["40"])[0])
                    self._send_json(ctx.ext.get_person_match_suggestions(limit=lim))
                elif path == "/api/backup/status":
                    self._send_json(ctx.ext.get_backup_status())
                elif path == "/api/backup/components":
                    self._send_json(ctx.ext.get_backup_overview())
                elif path == "/api/backup/archive/status":
                    self._send_json(ctx.ext.get_archive_backup_job_status())
                elif path == "/api/backup/archive/download":
                    fname = (qs.get("file") or qs.get("filename") or [""])[0].strip()
                    arch_path = ctx.ext.resolve_host_archive_path(fname)
                    fsize = arch_path.stat().st_size
                    self.send_response(200)
                    self.send_header("Content-Type", "application/gzip")
                    self.send_header("Content-Disposition", f'attachment; filename="{arch_path.name}"')
                    self.send_header("Content-Length", str(fsize))
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    with arch_path.open("rb") as fh:
                        while True:
                            chunk = fh.read(512 * 1024)
                            if not chunk:
                                break
                            self.wfile.write(chunk)
                    return
                elif path == "/api/assets/status":
                    self._send_json(ctx.get_assets_status())
                elif path == "/api/assets/local":
                    raw_uri = (qs.get("uri") or [""])[0].strip()
                    thumb = (qs.get("thumb") or ["0"])[0].strip().lower() in ("1", "true", "yes")
                    if not raw_uri.startswith(LOCAL_URI_PREFIX):
                        self._send_json({"error": "Invalid local asset URI"}, 400)
                        return
                    # Vault isolation: block receipts belonging to PRIVATE:* expenses when debug_mode=False
                    if not ctx.debug_mode and hasattr(ctx.pg, "_tx"):
                        try:
                            with ctx.pg._tx() as cur:
                                cur.execute(
                                    "SELECT scope FROM expenses WHERE receipt_asset_uri = %s LIMIT 1",
                                    (raw_uri,),
                                )
                                er = cur.fetchone()
                            if er and str(er[0] or "").startswith("PRIVATE:"):
                                self._send_json({"error": "Dostęp do paragonu w sejfie zablokowany (wymagany tryb DEBUG)"}, 403)
                                return
                        except Exception:
                            pass
                    asset = ctx.asset_store.resolve_asset(raw_uri)
                    if asset is None:
                        self._send_json({"error": "Asset not found"}, 404)
                        return
                    data = asset.abs_path.read_bytes()
                    mime = asset.mime
                    if thumb and mime.startswith("image/"):
                        data, mime = ctx.asset_store.get_or_create_thumbnail(data, mime, cache_key=asset.rel_path)
                    self.send_response(200)
                    self.send_header("Content-Type", mime)
                    self.send_header("Content-Length", str(len(data)))
                    self.send_header("X-Content-Type-Options", "nosniff")
                    self.send_header("Cache-Control", "private, max-age=3600")
                    self.end_headers()
                    self.wfile.write(data)
                    return
                elif path == "/api/shopping":
                    self._send_json(
                        ctx.ext.get_shopping_overview(
                            status=(qs.get("status") or ["all"])[0],
                            scope=(qs.get("scope") or [""])[0],
                            category=(qs.get("category") or [""])[0],
                            store=(qs.get("store") or [""])[0],
                            q=(qs.get("q") or [""])[0],
                            date_from=(qs.get("date_from") or [""])[0],
                            date_to=(qs.get("date_to") or [""])[0],
                        )
                    )
                elif path == "/api/shopping/analytics":
                    self._send_json(
                        ctx.ext.get_shopping_analytics(
                            period_mode=(qs.get("period_mode") or [""])[0],
                            month=(qs.get("month") or [""])[0],
                            year=(qs.get("year") or [""])[0],
                            date_from=(qs.get("date_from") or [""])[0],
                            date_to=(qs.get("date_to") or [""])[0],
                            scope=(qs.get("scope") or [""])[0],
                            group=(qs.get("group") or ["all"])[0],
                            merchant=(qs.get("merchant") or [""])[0],
                        )
                    )
                elif path == "/api/shopping/classifier/status":
                    raw_bs = (qs.get("batch_size") or [""])[0].strip()
                    self._send_json(
                        ctx.ext.get_product_classifier_status(
                            batch_size=int(raw_bs) if raw_bs.isdigit() else None,
                        )
                    )
                elif path == "/api/shopping/classifier/examples":
                    self._send_json(
                        ctx.ext.list_product_classifier_examples(
                            q=(qs.get("q") or [""])[0],
                            category=(qs.get("category") or [""])[0],
                            source=(qs.get("source") or [""])[0],
                            merchant=(qs.get("merchant") or [""])[0],
                            date_from=(qs.get("date_from") or [""])[0],
                            date_to=(qs.get("date_to") or [""])[0],
                            sort=(qs.get("sort") or [""])[0],
                            limit=int((qs.get("limit") or ["120"])[0] or 120),
                            offset=int((qs.get("offset") or ["0"])[0] or 0),
                        )
                    )
                elif path == "/api/expenses/overview":
                    self._send_json(
                        ctx.ext.get_expenses_overview(
                            month=(qs.get("month") or [""])[0],
                            year=(qs.get("year") or [""])[0],
                            period_mode=(qs.get("period_mode") or [""])[0],
                            ov_mode=(qs.get("ov_mode") or [""])[0],
                            ov_month=(qs.get("ov_month") or [""])[0],
                            ov_year=(qs.get("ov_year") or [""])[0],
                            ov_date_from=(qs.get("ov_date_from") or [""])[0],
                            ov_date_to=(qs.get("ov_date_to") or [""])[0],
                            ov_scope=(qs.get("ov_scope") or [""])[0],
                            single_scope=(qs.get("single_scope") or [""])[0],
                            scope=(qs.get("scope") or [""])[0],
                            section=(qs.get("section") or [""])[0],
                            document_type=(qs.get("document_type") or [""])[0],
                            vehicle_id=(qs.get("vehicle_id") or [""])[0],
                            vehicle_expense_type=(qs.get("vehicle_expense_type") or [""])[0],
                            category=(qs.get("category") or [""])[0],
                            paid_by=(qs.get("paid_by") or [""])[0],
                            beneficiary=(qs.get("beneficiary") or [""])[0],
                            source=(qs.get("source") or [""])[0],
                            q=(qs.get("q") or [""])[0],
                            date_from=(qs.get("date_from") or [""])[0],
                            date_to=(qs.get("date_to") or [""])[0],
                        )
                    )
                elif path == "/api/expenses/vehicles":
                    self._send_json(
                        ctx.ext.get_vehicles_overview(
                            vehicle_id=(qs.get("vehicle_id") or [""])[0],
                            vehicle_expense_type=(qs.get("vehicle_expense_type") or [""])[0],
                            paid_by=(qs.get("paid_by") or [""])[0],
                            scope=(qs.get("scope") or [""])[0],
                            date_from=(qs.get("date_from") or [""])[0],
                            date_to=(qs.get("date_to") or [""])[0],
                            q=(qs.get("q") or [""])[0],
                        )
                    )
                elif path == "/api/expenses/utilities/analytics":
                    self._send_json(
                        ctx.ext.get_utilities_analytics(
                            utility_type=(qs.get("utility_type") or ["gas"])[0],
                            period_mode=(qs.get("period_mode") or ["rolling_12m"])[0],
                            year=(qs.get("year") or [""])[0],
                            include_forecasts=(qs.get("include_forecasts") or ["1"])[0].lower() not in ("0", "false", "no"),
                            include_interest_notes=(qs.get("include_interest_notes") or ["0"])[0].lower() in ("1", "true", "yes"),
                            allocation_mode=(qs.get("allocation_mode") or ["period"])[0],
                            agreement_number=(qs.get("agreement_number") or [""])[0],
                            scope=(qs.get("scope") or [""])[0],
                        )
                    )
                elif path == "/api/expenses/ereceipts/accounts":
                    self._send_json(ctx.ext.list_ereceipt_accounts())
                elif path == "/api/agents/overview":
                    self._send_json(ctx.ext.get_agents_overview())
                elif path == "/api/pantry/overview":
                    self._send_json(ctx.ext.get_pantry_overview())
                elif path == "/api/expenses/export.csv":
                    raw_csv, fname = ctx.ext.export_expenses_csv(
                        month=(qs.get("month") or [""])[0],
                        year=(qs.get("year") or [""])[0],
                        scope=(qs.get("scope") or [""])[0],
                        section=(qs.get("section") or [""])[0],
                        document_type=(qs.get("document_type") or [""])[0],
                        vehicle_id=(qs.get("vehicle_id") or [""])[0],
                        vehicle_expense_type=(qs.get("vehicle_expense_type") or [""])[0],
                        category=(qs.get("category") or [""])[0],
                        paid_by=(qs.get("paid_by") or [""])[0],
                        beneficiary=(qs.get("beneficiary") or [""])[0],
                        source=(qs.get("source") or [""])[0],
                        q=(qs.get("q") or [""])[0],
                        date_from=(qs.get("date_from") or [""])[0],
                        date_to=(qs.get("date_to") or [""])[0],
                    )
                    self.send_response(200)
                    self.send_header("Content-Type", "text/csv; charset=utf-8")
                    self.send_header("Content-Disposition", f'attachment; filename="{fname}"')
                    self.send_header("Content-Length", str(len(raw_csv)))
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    self.wfile.write(raw_csv)
                    return
                elif path == "/api/backup/export":
                    snap = ctx.ext.export_config_snapshot()
                    raw_b = json.dumps(snap, ensure_ascii=False, indent=2).encode("utf-8")
                    fname = f"alfred-config-snapshot-{dt.datetime.now().strftime('%Y%m%d-%H%M%S')}.json"
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.send_header("Content-Disposition", f'attachment; filename="{fname}"')
                    self.send_header("Content-Length", str(len(raw_b)))
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    self.wfile.write(raw_b)
                    return
                elif path == "/api/backup/pg-dump":
                    with ctx._job_tracker().track(
                        kind="pg_dump",
                        label="Eksport kopii bazy (pg_dump)",
                        detail="Zrzut PostgreSQL SQL…",
                        tab="config",
                        subtab="backup",
                        severity="blue",
                    ) as jh:
                        sql_bytes, fname = ctx.ext.run_pg_dump_sql()
                        jh.finish_detail = f"{fname} ({round(len(sql_bytes)/1024, 1)} KB)"
                    self.send_response(200)
                    self.send_header("Content-Type", "application/sql; charset=utf-8")
                    self.send_header("Content-Disposition", f'attachment; filename="{fname}"')
                    self.send_header("Content-Length", str(len(sql_bytes)))
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    self.wfile.write(sql_bytes)
                    return
                elif path.startswith("/api/media/message/"):
                    raw_mid = path[len("/api/media/message/") :].strip().strip("/")
                    if not raw_mid.isdigit():
                        self._send_json({"error": "Invalid message id"}, 400)
                        return
                    thumb = (qs.get("thumb") or ["1"])[0].strip().lower() not in ("0", "false", "no")
                    w = int((qs.get("w") or ["320"])[0])
                    h = int((qs.get("h") or ["320"])[0])
                    try:
                        img_bytes, img_mime = ctx.fetch_archived_message_media(
                            int(raw_mid), thumbnail=thumb, width=w, height=h
                        )
                    except PermissionError as exc:
                        self._send_json({"error": str(exc)}, 403)
                        return
                    except FileNotFoundError as exc:
                        self._send_json({"error": str(exc)}, 404)
                        return
                    self.send_response(200)
                    self.send_header("Content-Type", img_mime)
                    self.send_header("Content-Length", str(len(img_bytes)))
                    self.send_header("X-Content-Type-Options", "nosniff")
                    self.send_header("Content-Security-Policy", "default-src 'none'; img-src 'self'")
                    self.send_header("Cache-Control", "private, max-age=3600")
                    self.end_headers()
                    self.wfile.write(img_bytes)
                    return
                else:
                    self._send_json({"error": f"Unknown endpoint: {path}"}, 404)
            except PermissionError as exc:
                self._send_json({"error": str(exc)}, 403)
            except ValueError as exc:
                self._send_json({"error": str(exc)}, 400)
            except Exception as exc:
                log.exception("GET %s failed", path)
                self._send_json({"error": str(exc)}, 500)

        def do_POST(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            try:
                if path == "/api/auth/login":
                    body = self._read_json(max_bytes=16 * 1024)
                    rid = str(body.get("resident_id") or body.get("user") or "").strip().lower()
                    pin = str(body.get("pin") or "")
                    remember = bool(body.get("remember", True))
                    ip = str(self.headers.get("X-Forwarded-For") or self.client_address[0] or "local").split(",")[0].strip()
                    hh = ctx.get_household()
                    try:
                        user, token, max_age = ctx.auth.authenticate(
                            rid,
                            pin,
                            client_ip=ip,
                            remember=remember,
                            household=hh,
                        )
                    except PermissionError as auth_err:
                        ctx.record_audit("admin_login_failed", {"resident_id": rid, "ip": ip, "reason": str(auth_err)})
                        self._send_json({"error": str(auth_err), "authenticated": False}, status=401)
                        return
                    cookie_hdr = ctx.auth.build_set_cookie_header(
                        token, max_age=max_age, secure=self._is_https_request()
                    )
                    ctx.record_audit("admin_login", {"resident_id": user["id"], "remember": remember, "ip": ip})
                    self._send_json(
                        {
                            "ok": True,
                            "authenticated": True,
                            "user": user,
                            "session_days": ctx.auth.session_days(),
                            "household": hh.to_api_dict(),
                        },
                        status=200,
                        extra_headers=[("Set-Cookie", cookie_hdr)],
                    )
                    return

                if path == "/api/auth/logout":
                    _ = self._read_json(max_bytes=4096)
                    cur_u = self._current_session_user()
                    if cur_u:
                        ctx.record_audit("admin_logout", {"resident_id": cur_u.get("id")})
                    clr_hdr = ctx.auth.build_clear_cookie_header(secure=self._is_https_request())
                    self._send_json(
                        {"ok": True, "authenticated": False},
                        status=200,
                        extra_headers=[("Set-Cookie", clr_hdr)],
                    )
                    return

                if path != "/mcp":
                    if self._check_api_auth(path, drain_body=True) is None:
                        return

                if path == "/mcp":
                    # Always drain the request body first so HTTP/1.1 keep-alive via Caddy never desyncs on 401
                    length = int(self.headers.get("Content-Length", "0") or 0)
                    raw_mcp = self.rfile.read(min(length, 2 * 1024 * 1024)) if length > 0 else b"{}"
                    ok_auth, auth_msg = ctx.mcp_server.check_auth(dict(self.headers.items()))
                    if not ok_auth:
                        self._send_json({"jsonrpc": "2.0", "id": None, "error": {"code": -32001, "message": auth_msg}}, 401)
                        return
                    try:
                        mcp_body = json.loads(raw_mcp.decode("utf-8"))
                    except json.JSONDecodeError:
                        self._send_json({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}, 400)
                        return
                    cli_lbl = str(self.headers.get("User-Agent") or self.client_address[0])
                    if isinstance(mcp_body, list):
                        resps = [r for it in mcp_body if (r := ctx.mcp_server.handle_jsonrpc(it, client=cli_lbl)) is not None]
                        self._send_json(resps)
                    else:
                        resp = ctx.mcp_server.handle_jsonrpc(mcp_body, client=cli_lbl)
                        if resp is None:
                            self.send_response(202)
                            self.end_headers()
                        else:
                            self._send_json(resp)
                    return

                if path == "/api/backup/archive/upload":
                    qs = urllib.parse.parse_qs(parsed.query)
                    length = int(self.headers.get("Content-Length", "0") or 0)
                    if length <= 0:
                        raise ValueError("Przesłany plik archiwum jest pusty")
                    if length > 500 * 1024 * 1024:
                        raise ValueError("Archiwum przekracza limit 500 MiB dla przesyłania przez przeglądarkę (dla większych użyj CLI alfred_backup.sh)")
                    raw_arch = self.rfile.read(length)
                    res = ctx.ext.save_uploaded_archive(
                        raw_arch,
                        filename=(qs.get("filename") or ["uploaded-backup.tar.gz"])[0],
                    )
                    self._send_json(res)
                    return

                if path in ("/api/bridges/messenger/preview-file", "/api/bridges/whatsapp/preview-file"):
                    qs = urllib.parse.parse_qs(parsed.query)
                    plat = "messenger" if "messenger" in path else "whatsapp"
                    length = int(self.headers.get("Content-Length", "0") or 0)
                    if length <= 0:
                        raise ValueError("Przesłany plik archiwum jest pusty")
                    max_lim = 250 * 1024 * 1024 if plat == "messenger" else 50 * 1024 * 1024
                    if length > max_lim:
                        raise ValueError(f"Plik archiwum przekracza limit {max_lim // (1024 * 1024)} MiB")
                    raw_upload = self.rfile.read(length)
                    res = ctx.stage_and_preview_chat_import(
                        platform=plat,
                        raw_bytes=raw_upload,
                        filename=(qs.get("filename") or ["messenger.zip" if plat == "messenger" else "chat.txt"])[0],
                        owner_user_id=(qs.get("owner_user_id") or ["przemek"])[0],
                        scope=(qs.get("scope") or [""])[0],
                        chat_name=(qs.get("chat_name") or [""])[0],
                    )
                    self._send_json(res)
                    return

                if path == "/api/bridges/messenger/import-file":
                    qs = urllib.parse.parse_qs(parsed.query)
                    length = int(self.headers.get("Content-Length", "0") or 0)
                    if length <= 0:
                        raise ValueError("Plik archiwum Messengera jest pusty")
                    if length > 250 * 1024 * 1024:
                        raise ValueError("Plik archiwum Messengera przekracza limit 250 MiB")
                    raw_upload = self.rfile.read(length)
                    res = ctx.import_messenger_archive(
                        raw_bytes=raw_upload,
                        filename=(qs.get("filename") or ["messenger.zip"])[0],
                        chat_filter=(qs.get("chat_filter") or [""])[0],
                        chat_name_override=(qs.get("chat_name") or [""])[0],
                        owner_user_id=(qs.get("owner_user_id") or ["przemek"])[0],
                        scope=(qs.get("scope") or [""])[0],
                        lookback_days=int((qs.get("lookback_days") or ["0"])[0] or 0),
                        date_from=(qs.get("date_from") or [""])[0],
                        date_to=(qs.get("date_to") or [""])[0],
                    )
                    self._send_json(res)
                    return

                max_len = (
                    80 * 1024 * 1024
                    if path in ("/api/bridges/messenger/import", "/api/bridges/messenger/preview")
                    else (
                        50 * 1024 * 1024
                        if path in ("/api/bridges/whatsapp/import", "/api/bridges/whatsapp/preview")
                        else (
                            24 * 1024 * 1024
                            if path.startswith("/api/expenses/receipt/")
                            else (16 * 1024 * 1024 if path.startswith("/api/audio/") else 2 * 1024 * 1024)
                        )
                    )
                )
                body = self._read_json(max_bytes=max_len)

                if path == "/api/memory/purge/preview":
                    start_ts = parse_iso_datetime(body.get("start", ""))
                    end_ts = parse_iso_datetime(body.get("end", ""))
                    layers = list(body.get("layers") or ["l1", "l2"])
                    zone = body.get("zone") or None
                    counts = ctx.pg.admin_purge_time_range(
                        start_ts=start_ts, end_ts=end_ts, layers=layers, zone=zone, dry_run=True
                    )
                    self._send_json({"dry_run": True, "vaults_untouched": True, "counts": counts})
                elif path == "/api/memory/purge":
                    if not body.get("confirm"):
                        raise ValueError("Wymagane jawne potwierdzenie (confirm=true)")
                    start_ts = parse_iso_datetime(body.get("start", ""))
                    end_ts = parse_iso_datetime(body.get("end", ""))
                    layers = list(body.get("layers") or [])
                    zone = body.get("zone") or None
                    deleted = ctx.pg.admin_purge_time_range(
                        start_ts=start_ts, end_ts=end_ts, layers=layers, zone=zone, dry_run=False
                    )
                    # Also flush matching Redis L1 RAM cache when L1 is purged
                    redis_flushed = False
                    if "l1" in layers:
                        try:
                            if zone:
                                ctx.redis_l1._r.delete(f"l1:{zone}")
                            else:
                                ctx.redis_l1._r.flushdb()
                            redis_flushed = True
                        except Exception as exc:
                            log.warning("Could not flush Redis L1 after purge: %s", exc)
                    self._send_json(
                        {
                            "dry_run": False,
                            "vaults_untouched": True,
                            "deleted": deleted,
                            "redis_l1_flushed": redis_flushed,
                        }
                    )
                elif path == "/api/memory/messages/delete/preview":
                    inc_v = bool(body.get("include_vaults", False)) and ctx.debug_mode
                    self._send_json(
                        ctx.pg.admin_delete_chat_messages(
                            platform=str(body.get("platform") or "all"),
                            chat_name=str(body.get("chat_name") or ""),
                            dry_run=True,
                            include_vaults=inc_v,
                            include_l2=bool(body.get("include_l2", False)),
                        )
                    )
                elif path == "/api/memory/messages/delete":
                    if not body.get("confirm"):
                        raise ValueError("Wymagane potwierdzenie (confirm=true)")
                    inc_v = bool(body.get("include_vaults", False)) and ctx.debug_mode
                    self._send_json(
                        ctx.pg.admin_delete_chat_messages(
                            platform=str(body.get("platform") or "all"),
                            chat_name=str(body.get("chat_name") or ""),
                            dry_run=False,
                            include_vaults=inc_v,
                            include_l2=bool(body.get("include_l2", False)),
                        )
                    )
                elif path in ("/api/memory/selective-wipe/preview", "/api/memory/selective-wipe"):
                    is_exec = path == "/api/memory/selective-wipe"
                    if is_exec and not body.get("confirm"):
                        raise ValueError("Wymagane potwierdzenie (confirm=true)")
                    raw_cats = [str(c).strip().lower() for c in (body.get("categories") or []) if str(c).strip()]
                    want_bio = "biometrics" in raw_cats
                    pg_cats = [c for c in raw_cats if c != "biometrics"]
                    inc_v = bool(body.get("include_vaults", False))
                    if pg_cats:
                        res = ctx.pg.admin_selective_wipe(
                            categories=pg_cats,
                            dry_run=not is_exec,
                            include_vaults=inc_v,
                        )
                    elif want_bio:
                        res = {
                            "dry_run": not is_exec,
                            "categories": [],
                            "counts": {"total": 0},
                            "vaults_included": bool(inc_v),
                            "persons_preserved": True,
                            "chat_logins_preserved": True,
                        }
                    else:
                        raise ValueError("Wybierz przynajmniej jedną kategorię danych do usunięcia")
                    if want_bio:
                        bio_sum = ctx.biometrics_storage_summary()
                        res.setdefault("categories", []).append("biometrics")
                        if is_exec:
                            bw = ctx.wipe_all_biometrics()
                            res["biometrics_wiped"] = bw
                            res["counts"]["biometrics_profiles"] = bw["profiles_deleted"]
                            res["counts"]["biometrics_samples"] = bw["wav_samples_deleted"]
                            res["counts"]["biometrics_inbox"] = bw["inbox_clips_deleted"]
                            res["counts"]["total"] = int(res["counts"].get("total") or 0) + bw["total_deleted"]
                        else:
                            res["counts"]["biometrics_profiles"] = bio_sum["profiles"]
                            res["counts"]["biometrics_samples"] = bio_sum["wav_samples"]
                            res["counts"]["biometrics_inbox"] = bio_sum["inbox_clips"]
                            res["counts"]["total"] = int(res["counts"].get("total") or 0) + bio_sum["total_items"]
                    if is_exec and "l1" in (res.get("categories") or []):
                        try:
                            ctx.redis_l1._r.flushdb()
                            res["redis_l1_flushed"] = True
                        except Exception:
                            res["redis_l1_flushed"] = False
                    self._send_json(res)
                elif path == "/api/debug/memory/item/update":
                    if not ctx.debug_mode:
                        raise PermissionError("Edycja wpisów w przeglądarce wymaga trybu Debug (ALFRED_ADMIN_DEBUG=1)")
                    layer = str(body.get("layer") or "").strip().lower()
                    item_id = body.get("id") if body.get("id") is not None else body.get("item_id")
                    if item_id is None or str(item_id).strip() == "":
                        raise ValueError("Wymagane pole id")
                    self._send_json(
                        ctx.pg.admin_update_memory_item(
                            layer=layer,
                            item_id=item_id,
                            updates=dict(body.get("updates") or {}),
                            allow_vaults=ctx.debug_mode,
                            embedder=ctx.embedder,
                        )
                    )
                elif path == "/api/debug/memory/item/delete":
                    if not ctx.debug_mode:
                        raise PermissionError("Usuwanie pojedynczych wpisów wymaga trybu Debug (ALFRED_ADMIN_DEBUG=1)")
                    layer = str(body.get("layer") or "").strip().lower()
                    raw_ids = body.get("ids")
                    if not isinstance(raw_ids, list) or not raw_ids:
                        single_id = body.get("id") if body.get("id") is not None else body.get("item_id")
                        raw_ids = [single_id] if single_id is not None else []
                    self._send_json(
                        ctx.pg.admin_delete_memory_items(
                            layer=layer,
                            item_ids=raw_ids,
                            allow_vaults=ctx.debug_mode,
                        )
                    )
                elif path == "/api/memory/reclassify":
                    layer = str(body.get("layer") or "l3")
                    preset = str(body.get("preset") or "") or None
                    scope = str(body.get("scope") or "") or None
                    flags = list(body["flags"]) if isinstance(body.get("flags"), list) else None
                    hidden_from = list(body["hidden_from"]) if isinstance(body.get("hidden_from"), list) else None
                    known_to = list(body["known_to"]) if isinstance(body.get("known_to"), list) else None
                    cascade = bool(body.get("cascade", True))
                    dry_run = bool(body.get("dry_run", False))

                    raw_ids = body.get("item_ids")
                    if isinstance(raw_ids, list) and raw_ids:
                        agg_counts = {"l3": 0, "l2": 0, "l1": 0, "messages": 0, "kg_entities": 0, "kg_relations": 0}
                        agg_l2: list[dict[str, Any]] = []
                        agg_l3: list[dict[str, Any]] = []
                        target_info: dict[str, Any] = {}
                        for one_id in raw_ids[:100]:
                            r1 = ctx.pg.reclassify_memory_item(
                                layer=layer,
                                item_id=one_id,
                                preset=preset,
                                scope=scope,
                                flags=flags,
                                hidden_from=hidden_from,
                                known_to=known_to,
                                cascade=cascade,
                                dry_run=dry_run,
                                allow_vault_source=ctx.debug_mode,
                            )
                            target_info = r1.get("target") or target_info
                            for ck in agg_counts:
                                agg_counts[ck] += int((r1.get("counts") or {}).get(ck) or 0)
                            agg_l2.extend((r1.get("affected") or {}).get("l2") or [])
                            agg_l3.extend((r1.get("affected") or {}).get("l3") or [])
                        self._send_json(
                            {
                                "dry_run": dry_run,
                                "layer": layer,
                                "item_ids": raw_ids[:100],
                                "batch_count": len(raw_ids[:100]),
                                "cascade": cascade,
                                "target": target_info,
                                "counts": agg_counts,
                                "total": sum(agg_counts.values()),
                                "affected": {"l2": agg_l2[:10], "l3": agg_l3[:10]},
                            }
                        )
                    else:
                        raw_id = body.get("item_id") if body.get("item_id") is not None else body.get("id")
                        if raw_id is None or str(raw_id).strip() == "":
                            raise ValueError("Wymagane pole item_id lub item_ids")
                        res = ctx.pg.reclassify_memory_item(
                            layer=layer,
                            item_id=raw_id,
                            preset=preset,
                            scope=scope,
                            flags=flags,
                            hidden_from=hidden_from,
                            known_to=known_to,
                            cascade=cascade,
                            dry_run=dry_run,
                            allow_vault_source=ctx.debug_mode,
                        )
                        self._send_json(res)
                elif path == "/api/bridges/backfill-config":
                    bridge = str(body.get("bridge") or "all").strip().lower()
                    days = int(body.get("days") if body.get("days") is not None else 90)
                    self._send_json(ctx.configure_bridge_backfill_days(bridge, days))
                elif path == "/api/bridges/backfill":
                    pages = max(1, min(int(body.get("max_pages_per_room") or 20), 120))
                    raw_days = body.get("lookback_days")
                    lookback_days = int(raw_days) if raw_days is not None and str(raw_days).strip() != "" else None
                    force = bool(body.get("force", False))
                    platforms = list(body["platforms"]) if isinstance(body.get("platforms"), list) else None
                    account = str(body.get("account") or body.get("owner") or "all").strip()
                    chat_filter = str(body.get("chat_filter") or "")
                    raw_rids = body.get("room_ids")
                    room_ids = [str(x).strip() for x in raw_rids if str(x).strip()] if isinstance(raw_rids, list) else []
                    raw_cids = body.get("chat_ids")
                    chat_ids = [str(x).strip() for x in raw_cids if str(x).strip()] if isinstance(raw_cids, list) else []
                    single_cid = str(body.get("chat_id") or "").strip()
                    if single_cid:
                        chat_ids.append(single_cid)
                    chat_type = str(body.get("chat_type") or "all").strip().lower()
                    chat_label = str(body.get("chat_label") or "").strip()
                    apply_cfg = bool(body.get("apply_bridge_config", False))
                    if body.get("async"):
                        try:
                            st = ctx.start_backfill_job(
                                lookback_days=lookback_days,
                                force=force,
                                platforms=platforms,
                                account=account,
                                chat_filter=chat_filter,
                                room_ids=room_ids or None,
                                chat_ids=chat_ids or None,
                                chat_type=chat_type,
                                chat_label=chat_label,
                                max_pages_per_room=pages,
                                apply_bridge_config=apply_cfg,
                                sync=bool(body.get("sync", False)),
                            )
                            self._send_json(st, status=200 if body.get("sync") else 202)
                        except RuntimeError as conflict_exc:
                            self._send_json({"error": str(conflict_exc), **ctx.get_backfill_status()}, status=409)
                    else:
                        self._send_json(
                            ctx.trigger_bridges_backfill(
                                max_pages_per_room=pages,
                                lookback_days=lookback_days,
                                force=force,
                                platforms=platforms,
                                account=account,
                                chat_filter=chat_filter,
                                room_ids=room_ids or None,
                                chat_ids=chat_ids or None,
                                chat_type=chat_type,
                                apply_bridge_config=apply_cfg,
                            )
                        )
                elif path == "/api/bridges/chat-scope":
                    res = ctx.pg.set_chat_scope_override(
                        platform=str(body.get("platform") or "").strip().lower(),
                        chat_id=str(body.get("chat_id") or "").strip(),
                        scope=str(body.get("scope") or "").strip(),
                    )
                    self._send_json(res)
                elif path == "/api/bridges/ignored-chats/preview":
                    self._send_json(ctx.preview_ignore_chat(body))
                elif path == "/api/bridges/ignored-chats":
                    self._send_json(ctx.ignore_chat(body))
                elif path == "/api/bridges/ignored-chats/remove":
                    self._send_json(ctx.unignore_chat(body))
                elif path == "/api/bridges/ignored-chats/purge":
                    self._send_json(ctx.purge_ignored_chat(body))
                elif path == "/api/bridges/chats/bulk-action":
                    self._send_json(ctx.bulk_chats_action(body))
                elif path == "/api/bridges/reclassify-scopes":
                    with ctx._job_tracker().track(
                        kind="reclassify_scopes",
                        label="Przeklasyfikowanie zakresów czatów",
                        detail="Analiza numerów Przemka i Marty…",
                        tab="bridges",
                        subtab="scopes",
                        severity="blue",
                    ) as jh:
                        res = ctx.pg.reclassify_archived_chat_scopes(ctx._resident_phones())
                        jh.finish_detail = f"Czaty: {res.get('chats_total', 0)} (HOUSEHOLD: {res.get('household_chats', 0)})"
                    self._send_json(res)
                elif path == "/api/bridges/deduplicate":
                    with ctx._job_tracker().track(
                        kind="deduplicate",
                        label="Deduplikacja czatów z parowań",
                        detail="Łączenie duplikatów między kontami…",
                        tab="bridges",
                        subtab="scopes",
                        severity="blue",
                    ) as jh:
                        res = ctx.pg.deduplicate_archived_messages(ctx._resident_phones())
                        merged = int(res.get("duplicates_merged_remote_id") or 0) + int(res.get("duplicates_merged_content_hash") or 0)
                        jh.finish_detail = f"Scalono duplikatów: {merged}"
                    self._send_json(res)
                elif path == "/api/bridges/compress":
                    max_b = max(1, min(int(body.get("max_batches") or 8), 40))
                    plat = str(body.get("platform") or "").strip().lower() or None
                    run_l3 = bool(body.get("run_l3", True))
                    with ctx._job_tracker().track(
                        kind="bridges_compress",
                        label="Kompresja czatów → L2/L3",
                        detail=f"Gemma-4-12B • do {max_b} paczek{f' ({plat})' if plat else ''}…",
                        tab="bridges",
                        subtab="accounts",
                        severity="warn",
                        model="Gemma-4-12B",
                        model_key="gemma",
                        done=0,
                        total=max_b,
                        unit="paczek",
                        stage="Kompresja czatów → L2/L3",
                    ) as jh:
                        res_c = ctx.compress_chat_archives(
                            max_batches=max_b,
                            platform=plat,
                            run_l3=run_l3,
                            progress_cb=lambda p, _jh=jh: _jh.update(
                                detail=p.get("detail"),
                                done=p.get("done"),
                                total=p.get("total"),
                                unit=p.get("unit"),
                                stage=p.get("stage"),
                            ),
                        )
                        jh.finish_done = int(res_c.get("batches_processed") or 0)
                        jh.finish_unit = "paczek"
                        jh.finish_detail = f"Paczek: {res_c.get('batches_processed', 0)} • L2: {res_c.get('l2_sessions_created', 0)} • L3: {'tak' if run_l3 else 'nie'}"
                    self._send_json(res_c)
                elif path in ("/api/dreaming/l1-to-l2", "/api/dreaming/l2-to-l3", "/api/dreaming/weekly", "/api/dreaming/full"):
                    act_map = {
                        "/api/dreaming/l1-to-l2": "l1_to_l2",
                        "/api/dreaming/l2-to-l3": "l2_to_l3",
                        "/api/dreaming/weekly": "weekly",
                        "/api/dreaming/full": "full",
                    }
                    act = act_map[path]
                    try:
                        sync_mode = bool(body.get("sync", False))
                        raw_lb = body.get("lookback_days")
                        lb_val = int(raw_lb) if raw_lb not in (None, "") else None
                        raw_eng = body.get("engine") or body.get("model") or "gemma"
                        st = ctx.start_dreaming_job(
                            act,
                            max_batches=int(body.get("max_batches") or 8),
                            include_chats=bool(body.get("include_chats", True)),
                            zone=str(body.get("zone") or "") or None,
                            lookback_days=lb_val,
                            date_from=str(body.get("date_from") or "").strip() or None,
                            date_to=str(body.get("date_to") or "").strip() or None,
                            all_time=bool(body.get("all_time", False)),
                            range_preset=str(body.get("range_preset") or "").strip() or None,
                            force=bool(body.get("force", False)),
                            only_pending=bool(body.get("only_pending", False)),
                            engine=str(raw_eng),
                            sync=sync_mode,
                        )
                        self._send_json(st, status=200 if sync_mode else 202)
                    except ValueError as val_exc:
                        self._send_json({"error": str(val_exc)}, status=400)
                    except RuntimeError as conflict_exc:
                        self._send_json({"error": str(conflict_exc), **ctx.get_dreaming_status()}, status=409)
                elif path == "/api/bridges/whatsapp/preview":
                    b64 = str(body.get("file_b64") or "")
                    text_raw = str(body.get("text") or "")
                    raw_bytes = base64.b64decode(b64) if b64 else (text_raw.encode("utf-8") if text_raw else b"")
                    self._send_json(
                        ctx.stage_and_preview_chat_import(
                            platform="whatsapp",
                            raw_bytes=raw_bytes,
                            filename=str(body.get("filename") or "chat.txt"),
                            owner_user_id=str(body.get("owner_user_id") or "przemek"),
                            scope=str(body.get("scope") or ""),
                            chat_name=str(body.get("chat_name") or ""),
                        )
                    )
                elif path == "/api/bridges/messenger/preview":
                    raw_files_in = body.get("files")
                    extra_f: list[tuple[str, bytes]] = []
                    if isinstance(raw_files_in, list) and raw_files_in:
                        for fobj in raw_files_in:
                            if not isinstance(fobj, dict):
                                continue
                            fname_i = str(fobj.get("filename") or "message_1.json")
                            if fobj.get("file_b64"):
                                extra_f.append((fname_i, base64.b64decode(str(fobj["file_b64"]))))
                            elif fobj.get("text"):
                                extra_f.append((fname_i, str(fobj["text"]).encode("utf-8")))
                    raw_b: bytes | None = None
                    if not extra_f:
                        b64 = str(body.get("file_b64") or "")
                        txt_raw = str(body.get("json_text") or body.get("text") or "")
                        if b64:
                            raw_b = base64.b64decode(b64)
                        elif txt_raw:
                            raw_b = txt_raw.encode("utf-8")
                    self._send_json(
                        ctx.stage_and_preview_chat_import(
                            platform="messenger",
                            raw_bytes=raw_b,
                            filename=str(body.get("filename") or "messenger.zip"),
                            extra_files=extra_f or None,
                            owner_user_id=str(body.get("owner_user_id") or "przemek"),
                            scope=str(body.get("scope") or ""),
                        )
                    )
                elif path in ("/api/bridges/messenger/import-staged", "/api/bridges/whatsapp/import-staged"):
                    plat = "messenger" if "messenger" in path else "whatsapp"
                    sel_keys = body.get("selected_chat_keys")
                    if sel_keys is not None and not isinstance(sel_keys, list):
                        sel_keys = None
                    cd_ranges = body.get("chat_date_ranges") if isinstance(body.get("chat_date_ranges"), dict) else None
                    c_targets = body.get("chat_targets") if isinstance(body.get("chat_targets"), dict) else None
                    self._send_json(
                        ctx.import_staged_chat_archive(
                            platform=plat,
                            staging_id=str(body.get("staging_id") or ""),
                            selected_chat_keys=sel_keys,
                            chat_date_ranges=cd_ranges,
                            chat_targets=c_targets,
                            chat_filter=str(body.get("chat_filter") or ""),
                            chat_name_override=str(body.get("chat_name") or ""),
                            owner_user_id=str(body.get("owner_user_id") or "przemek"),
                            scope=str(body.get("scope") or ""),
                            lookback_days=int(body.get("lookback_days") or 0),
                            date_from=str(body.get("date_from") or ""),
                            date_to=str(body.get("date_to") or ""),
                        )
                    )
                elif path == "/api/bridges/import-staged/discard":
                    self._send_json(ctx.discard_staged_chat_import(str(body.get("staging_id") or "")))
                elif path == "/api/bridges/whatsapp/import":
                    b64 = str(body.get("file_b64") or "")
                    text_raw = str(body.get("text") or "")
                    if b64:
                        raw_bytes = base64.b64decode(b64)
                    elif text_raw:
                        raw_bytes = text_raw.encode("utf-8")
                    else:
                        raise ValueError("Wybierz plik .txt lub .zip z eksportem WhatsApp")
                    sel_keys = body.get("selected_chat_keys") if isinstance(body.get("selected_chat_keys"), list) else None
                    cd_ranges = body.get("chat_date_ranges") if isinstance(body.get("chat_date_ranges"), dict) else None
                    with ctx._job_tracker().track(
                        kind="wa_import",
                        label="Import archiwum WhatsApp",
                        detail=str(body.get("chat_name") or body.get("filename") or "plik eksportu"),
                        tab="bridges",
                        subtab="backfill",
                        severity="blue",
                    ) as jh:
                        res = import_whatsapp_export(
                            raw_bytes=raw_bytes,
                            filename=str(body.get("filename") or "chat.txt"),
                            chat_name=str(body.get("chat_name") or ""),
                            owner_user_id=str(body.get("owner_user_id") or "przemek"),
                            scope=str(body.get("scope") or "").strip() or None,
                            lookback_days=int(body.get("lookback_days") or 0),
                            date_from=str(body.get("date_from") or ""),
                            date_to=str(body.get("date_to") or ""),
                            selected_chat_keys=sel_keys,
                            chat_date_ranges=cd_ranges,
                            store=ctx.pg,
                        )
                        jh.finish_detail = f"Zaimportowano: {res.get('saved_new', 0)} (pominięto: {res.get('duplicates_skipped', 0)})"
                    self._send_json(res)
                elif path == "/api/bridges/messenger/import":
                    raw_files_in = body.get("files")
                    extra_f: list[tuple[str, bytes]] = []
                    if isinstance(raw_files_in, list) and raw_files_in:
                        for fobj in raw_files_in:
                            if not isinstance(fobj, dict):
                                continue
                            fname_i = str(fobj.get("filename") or "message_1.json")
                            if fobj.get("file_b64"):
                                extra_f.append((fname_i, base64.b64decode(str(fobj["file_b64"]))))
                            elif fobj.get("text"):
                                extra_f.append((fname_i, str(fobj["text"]).encode("utf-8")))
                    raw_b: bytes | None = None
                    if not extra_f:
                        b64 = str(body.get("file_b64") or "")
                        txt_raw = str(body.get("json_text") or body.get("text") or "")
                        if b64:
                            raw_b = base64.b64decode(b64)
                        elif txt_raw:
                            raw_b = txt_raw.encode("utf-8")
                    sel_keys = body.get("selected_chat_keys") if isinstance(body.get("selected_chat_keys"), list) else None
                    cd_ranges = body.get("chat_date_ranges") if isinstance(body.get("chat_date_ranges"), dict) else None
                    res = ctx.import_messenger_archive(
                        raw_bytes=raw_b,
                        filename=str(body.get("filename") or "messenger.zip"),
                        extra_files=extra_f or None,
                        chat_filter=str(body.get("chat_filter") or ""),
                        selected_chat_keys=sel_keys,
                        chat_date_ranges=cd_ranges,
                        chat_name_override=str(body.get("chat_name") or ""),
                        owner_user_id=str(body.get("owner_user_id") or "przemek"),
                        scope=str(body.get("scope") or ""),
                        lookback_days=int(body.get("lookback_days") or 0),
                        date_from=str(body.get("date_from") or ""),
                        date_to=str(body.get("date_to") or ""),
                    )
                    self._send_json(res)
                elif path == "/api/memory/wipe-all/preview":
                    self._send_json(
                        ctx.wipe_all_memory(
                            dry_run=True,
                            include_vaults=bool(body.get("include_vaults", False)),
                            include_biometrics=bool(body.get("include_biometrics", False)),
                        )
                    )
                elif path == "/api/memory/wipe-all":
                    if not body.get("confirm") or str(body.get("confirm_phrase") or "").strip().upper() != "USUN":
                        raise ValueError("Wymagane potwierdzenie confirm=true oraz wpisanie frazy 'USUN'")
                    with ctx._job_tracker().track(
                        kind="wipe_memory",
                        label="Czyszczenie całej pamięci Alfreda",
                        detail="Usuwanie L1/L2/L3/KG/czatów (zachowując loginy)…",
                        tab="cleanup",
                        subtab="wipe",
                        severity="warn",
                    ):
                        res_w = ctx.wipe_all_memory(
                            dry_run=False,
                            include_vaults=bool(body.get("include_vaults", False)),
                            include_biometrics=bool(body.get("include_biometrics", False)),
                        )
                    self._send_json(res_w)
                elif path == "/api/system/wipe-all-databases/preview":
                    self._send_json(
                        ctx.wipe_all_databases(
                            dry_run=True,
                            wipe_alfred_db=bool(body.get("wipe_alfred_db", True)),
                            reset_persons=bool(body.get("reset_persons", False)),
                            wipe_bridges_db=bool(body.get("wipe_bridges_db", True)),
                            wipe_redis=bool(body.get("wipe_redis", True)),
                            wipe_signal=bool(body.get("wipe_signal", True)),
                            wipe_biometrics=bool(body.get("wipe_biometrics", True)),
                        )
                    )
                elif path == "/api/system/wipe-all-databases":
                    phrase = str(body.get("confirm_phrase") or "").strip().upper()
                    if not body.get("confirm") or phrase != "USUN WSZYSTKO":
                        raise ValueError(
                            "Wymagane potwierdzenie confirm=true oraz wpisanie dokładnej frazy 'USUN WSZYSTKO'"
                        )
                    with ctx._job_tracker().track(
                        kind="wipe_all_dbs",
                        label="Pełny reset wszystkich baz danych",
                        detail="Czyszczenie PostgreSQL / Redis / mostków…",
                        tab="cleanup",
                        subtab="nuke",
                        severity="warn",
                    ):
                        res_nuke = ctx.wipe_all_databases(
                            dry_run=False,
                            wipe_alfred_db=bool(body.get("wipe_alfred_db", True)),
                            reset_persons=bool(body.get("reset_persons", False)),
                            wipe_bridges_db=bool(body.get("wipe_bridges_db", True)),
                            wipe_redis=bool(body.get("wipe_redis", True)),
                            wipe_signal=bool(body.get("wipe_signal", True)),
                            wipe_biometrics=bool(body.get("wipe_biometrics", True)),
                        )
                    self._send_json(res_nuke)
                elif path == "/api/kg/entity/merge":
                    res = ctx.pg.admin_kg_merge_entities(
                        source_entity_id=int(body["source_entity_id"]),
                        target_entity_id=int(body["target_entity_id"]),
                        allow_vaults=ctx.debug_mode,
                    )
                    self._send_json(res)
                elif path == "/api/kg/duplicates/ignore":
                    self._send_json(
                        ctx.ext.ignore_kg_duplicate(
                            entity_a_id=int(body.get("entity_a_id") or 0),
                            entity_b_id=int(body.get("entity_b_id") or 0),
                            reason=str(body.get("reason") or ""),
                        )
                    )
                elif path == "/api/kg/duplicates/unignore":
                    self._send_json(
                        ctx.ext.unignore_kg_duplicate(
                            entity_a_id=int(body.get("entity_a_id") or 0),
                            entity_b_id=int(body.get("entity_b_id") or 0),
                        )
                    )
                elif path == "/api/kg/entity/save":
                    eid = body.get("entity_id")
                    aliases_raw = body.get("aliases")
                    if isinstance(aliases_raw, str):
                        aliases = [a.strip() for a in aliases_raw.split(",") if a.strip()]
                    elif isinstance(aliases_raw, list):
                        aliases = [str(a).strip() for a in aliases_raw if str(a).strip()]
                    else:
                        aliases = []
                    if eid not in (None, ""):
                        out = ctx.pg.admin_kg_update_entity(
                            int(eid),
                            kind=str(body.get("kind") or ""),
                            name=str(body.get("name") or ""),
                            aliases=aliases,
                            rename_relations=bool(body.get("rename_relations", True)),
                        )
                    else:
                        out = ctx.pg.admin_kg_create_entity(
                            kind=str(body.get("kind") or ""),
                            name=str(body.get("name") or ""),
                            aliases=aliases,
                        )
                    self._send_json({"entity": out})
                elif path == "/api/kg/entity/delete":
                    eid = body.get("entity_id")
                    if eid in (None, ""):
                        raise ValueError("Wymagane entity_id")
                    out = ctx.pg.admin_kg_delete_entity(
                        int(eid),
                        delete_relations=bool(body.get("delete_relations", False)),
                    )
                    self._send_json(out)
                elif path == "/api/kg/relation/save":
                    rid = body.get("relation_id")
                    if rid not in (None, ""):
                        out = ctx.pg.admin_kg_update_relation(
                            int(rid),
                            subject_name=str(body.get("subject_name") or ""),
                            predicate=str(body.get("predicate") or ""),
                            object_name=str(body.get("object_name") or ""),
                            confirmed=bool(body.get("confirmed", True)),
                        )
                    else:
                        out = ctx.pg.admin_kg_create_relation(
                            subject_name=str(body.get("subject_name") or ""),
                            predicate=str(body.get("predicate") or ""),
                            object_name=str(body.get("object_name") or ""),
                            confirmed=bool(body.get("confirmed", True)),
                        )
                    self._send_json({"relation": out})
                elif path == "/api/kg/relation/delete":
                    rid = body.get("relation_id")
                    if rid in (None, ""):
                        raise ValueError("Wymagane relation_id")
                    self._send_json({"deleted": ctx.pg.admin_kg_delete_relation(int(rid))})
                elif path == "/api/bridges/repair-timestamps":
                    with ctx._job_tracker().track(
                        kind="repair_meta",
                        label="Naprawa dat i mediów czatów",
                        detail="Synchronizacja dat z mostków…",
                        tab="bridges",
                        subtab="backfill",
                        severity="blue",
                    ):
                        res_rep = ctx.pg.repair_chat_message_timestamps()
                        res_media = ctx.pg.backfill_archived_media_urls()
                    self._send_json({**res_rep, "media_backfill": res_media})
                elif path == "/api/bridges/backfill-media-urls":
                    with ctx._job_tracker().track(
                        kind="backfill_media",
                        label="Uzupełnianie miniatur mediów",
                        detail="Indeksowanie obrazów z mostków…",
                        tab="bridges",
                        subtab="backfill",
                        severity="blue",
                    ):
                        res_m = ctx.pg.backfill_archived_media_urls()
                    self._send_json(res_m)
                elif path == "/api/bridges/logins/purge":
                    if not body.get("confirm") or str(body.get("confirm_phrase") or "").strip().upper() != "WYLOGUJ":
                        raise ValueError("Wymagane potwierdzenie confirm=true oraz wpisanie frazy 'WYLOGUJ'")
                    platforms = list(body.get("platforms") or ["whatsapp", "messenger", "signal"])
                    users = list(body.get("users") or ctx.get_household().adult_ids)
                    clear_sync = bool(body.get("clear_sync_tokens", True))
                    self._send_json(
                        ctx.bridges.purge_chat_logins(
                            platforms=platforms,
                            users=users,
                            redis_client=ctx.privacy_store._r,
                            clear_sync_tokens=clear_sync,
                        )
                    )
                elif path == "/api/config":
                    updated = ctx.env_mgr.update(body.get("updates") or {})
                    if "ALFRED_HOUSEHOLD_MEMBERS" in updated:
                        invalidate_household_cache()
                    # Reload Gemini client if API key / router models changed
                    ctx.gemini_router = GeminiModelRouter(redis_client=ctx.privacy_store._r)
                    ctx.gemini = GeminiClient(egress=ctx.egress, router=ctx.gemini_router)
                    if "ALFRED_STT_GUARD_MODE" in updated:
                        ctx.reset_stt_backend()
                    if any(k in updated for k in ("ALFRED_TTS_ENGINE", "ALFRED_TTS_VOICE", "ALFRED_TTS_SPEED", "ALFRED_SUPERTONIC_STEPS", "ALFRED_PIPER_VOICE")):
                        ctx.reset_tts_cache()
                    self._send_json(
                        {
                            "updated": updated,
                            "items": ctx.env_mgr.get_public_view(),
                            "household": ctx.get_household().to_api_dict(),
                        }
                    )
                elif path == "/api/config/test-ha":
                    ha_url = str(body.get("ha_url") or os.environ.get("HA_URL", "")).rstrip("/")
                    ha_tok = str(body.get("ha_token") or os.environ.get("HA_TOKEN", ""))
                    if "••" in ha_tok:
                        ha_tok = os.environ.get("HA_TOKEN", "")
                    if not ha_url or not ha_tok:
                        self._send_json({"ok": False, "error": "Brak HA_URL lub HA_TOKEN"}, 200)
                        return
                    req = urllib.request.Request(
                        f"{ha_url}/api/",
                        headers={"Authorization": f"Bearer {ha_tok}"},
                        method="GET",
                    )
                    try:
                        with urllib.request.urlopen(req, timeout=5) as r:
                            self._send_json({"ok": r.status == 200, "http": r.status, "response": r.read(200).decode("utf-8", "replace")})
                    except Exception as exc:
                        self._send_json({"ok": False, "error": str(exc)})
                elif path == "/api/gemini/reset-cooldowns":
                    cleared = ctx.reset_gemini_cooldowns()
                    self._send_json({"cleared": cleared})
                elif path == "/api/privacy/zone":
                    zone = str(body.get("zone") or "").strip()
                    if not zone:
                        raise ValueError("Missing zone")
                    enabled = bool(body.get("private"))
                    ctx.privacy_store.set_private(zone, enabled)
                    self._send_json({"zone": zone, "private": enabled, "private_zones": sorted(ctx.privacy_store.list_private_zones())})
                elif path == "/api/proactive/house-mode":
                    mode = str(body.get("mode") or "day").strip().lower()
                    ctx.privacy_store.set_house_mode(mode)
                    self._send_json({"ha_house_mode": ctx.privacy_store.get_house_mode(), "policy": ctx.proactive_broker.current_policy_snapshot()})
                elif path == "/api/proactive/reminders":
                    due_at = parse_iso_datetime(str(body.get("due_at") or ""))
                    tm = body.get("travel_minutes")
                    tm_int = int(tm) if tm not in (None, "") else None
                    rem = ctx.pg.create_reminder(
                        title=str(body.get("title") or "").strip(),
                        due_at=due_at,
                        details=str(body.get("details") or ""),
                        location=str(body.get("location") or ""),
                        travel_minutes=tm_int,
                        lead_minutes=int(body.get("lead_minutes") or 15),
                        recipient_person_id=str(body.get("recipient") or "household").strip().lower(),
                        scope=str(body.get("scope") or "HOUSEHOLD").strip(),
                        flags=[str(f).strip().upper() for f in (body.get("flags") or []) if str(f).strip()],
                        severity=str(body.get("severity") or "urgent").strip().lower(),
                        source="manual",
                        recurrence=str(body.get("recurrence") or "none").strip().lower(),
                    )
                    self._send_json({"reminder": rem})
                elif path == "/api/proactive/reminders/status":
                    rid = int(body["id"])
                    act = str(body.get("action") or body.get("status") or "done").strip().lower()
                    if act == "delete":
                        self._send_json({"deleted": ctx.pg.delete_reminder(rid), "id": rid})
                    else:
                        self._send_json(
                            {
                                "updated": ctx.pg.update_reminder_status(
                                    rid,
                                    act,
                                    snooze_hours=int(body.get("snooze_hours") or 24),
                                ),
                                "id": rid,
                                "status": act,
                            }
                        )
                elif path == "/api/proactive/digests/status":
                    did = int(body["id"])
                    act = str(body.get("action") or "done").strip().lower()
                    rec = body.get("recurrence")
                    res = ctx.pg.update_digest_lifecycle(
                        did,
                        action=act,
                        recurrence=str(rec) if rec is not None else None,
                        snooze_hours=int(body.get("snooze_hours") or 24),
                    )
                    self._send_json(res)
                elif path == "/api/proactive/check":
                    self._send_json(ctx.run_proactive_check_now())
                elif path == "/api/proactive/test":
                    self._send_json(ctx.simulate_or_send_proactive_test(body))
                elif path == "/api/persons/save":
                    self._send_json(ctx.save_person_from_payload(body))
                elif path == "/api/persons/merge":
                    self._send_json(
                        ctx.merge_persons(
                            source_person_id=str(body.get("source_person_id") or ""),
                            target_person_id=str(body.get("target_person_id") or ""),
                            dry_run=bool(body.get("dry_run", False)),
                            merge_voiceprints=bool(body.get("merge_voiceprints", True)),
                            merge_kg=bool(body.get("merge_kg", True)),
                            remap_messages=bool(body.get("remap_messages", True)),
                        )
                    )
                elif path == "/api/persons/delete":
                    pid = str(body.get("person_id") or "").strip().lower()
                    if not pid:
                        raise ValueError("Wymagane person_id")
                    deleted = ctx.pg.delete_person(pid)
                    try:
                        ctx.hps.registry = ctx.pg.load_persons()
                    except Exception:
                        pass
                    self._send_json({"deleted": deleted, "person_id": pid})
                elif path == "/api/persons/link-contact":
                    pid = str(body.get("person_id") or "").strip().lower()
                    plat = str(body.get("platform") or "whatsapp").strip().lower()
                    cid = str(body.get("contact_id") or "").strip()
                    cname = str(body.get("contact_name") or "").strip()
                    phone = str(body.get("phone") or "").strip()
                    if not pid:
                        # Create a brand-new person directly from the discovered contact!
                        new_payload: dict[str, Any] = {
                            "display_name": cname or phone or cid,
                            "relation": str(body.get("relation") or "znajomy"),
                            "grammatical_gender": str(body.get("grammatical_gender") or "m"),
                            "voice_access": "none",
                            "phone_number": phone,
                            "whatsapp_ids": [cid] if (plat == "whatsapp" and cid) else [],
                            "messenger_ids": [cid] if (plat == "messenger" and cid) else [],
                            "messenger_names": [cname] if (plat == "messenger" and cname) else [],
                            "signal_id": phone or (cid if plat == "signal" else ""),
                            "remap_messages": True,
                        }
                        self._send_json(ctx.save_person_from_payload(new_payload))
                    else:
                        linked_res = ctx.pg.link_contact_to_person(
                            person_id=pid,
                            platform=plat,
                            contact_id=cid,
                            contact_name=cname,
                            phone=phone,
                            remap_messages=bool(body.get("remap_messages", True)),
                        )
                        try:
                            ctx.hps.registry = ctx.pg.load_persons()
                        except Exception:
                            pass
                        self._send_json(linked_res)
                elif path == "/api/persons/unlink-contact":
                    pid = str(body.get("person_id") or "").strip().lower()
                    fld = str(body.get("field") or "").strip().lower()
                    val = str(body.get("value") or "").strip()
                    if not pid or not fld or not val:
                        raise ValueError("Wymagane person_id, field oraz value")
                    unlinked = ctx.pg.unlink_contact_from_person(person_id=pid, field=fld, value=val)
                    try:
                        ctx.hps.registry = ctx.pg.load_persons()
                    except Exception:
                        pass
                    self._send_json(unlinked)
                elif path == "/api/persons/remap-messages":
                    with ctx._job_tracker().track(
                        kind="persons_remap",
                        label="Przemapowanie wiadomości do osób",
                        detail="Dopasowanie numerów i kontaktów…",
                        tab="persons",
                        severity="blue",
                    ) as jh:
                        remap = ctx.pg.remap_archived_messages_to_persons(
                            normalize_sender_names=bool(body.get("normalize_sender_names", True))
                        )
                        reclass = None
                        if bool(body.get("reclassify_scopes", True)) and hasattr(ctx.pg, "reclassify_archived_chat_scopes"):
                            try:
                                reclass = ctx.pg.reclassify_archived_chat_scopes(ctx._resident_phones())
                            except Exception as exc:
                                log.debug("Scope reclassify during remap failed: %s", exc)
                        jh.finish_detail = f"Zmapowano: {remap.get('mapped', 0)} / {remap.get('checked', 0)}"
                    self._send_json({"remap": remap, "scopes": reclass})
                elif path == "/api/docker/restart":
                    svc = str(body.get("service") or "").strip()
                    with ctx._job_tracker().track(
                        kind="docker_restart",
                        label=f"Restart kontenera: {svc}",
                        detail="Restartowanie usługi Docker…",
                        tab="overview",
                        subtab="containers",
                        severity="warn",
                    ):
                        res_r = ctx.docker.restart_service(svc)
                    self._send_json(res_r)
                elif path == "/api/bridges/matrix/action":
                    br = str(body.get("bridge") or "whatsapp")
                    act = str(body.get("action") or "list")
                    bf_cfg = None
                    if act.startswith("login_") and body.get("backfill_days") is not None and str(body.get("backfill_days")).strip() != "":
                        bf_days = int(body.get("backfill_days"))
                        bf_cfg = ctx.configure_bridge_backfill_days(br, bf_days)
                        if any(
                            v.get("restarted")
                            for v in (bf_cfg.get("results") or {}).values()
                            if isinstance(v, dict)
                        ):
                            time.sleep(3.0)
                    res = ctx.bridges.matrix_action(
                        bridge=br,
                        user=str(body.get("user") or "przemek"),
                        action=act,
                        payload=str(body.get("payload") or ""),
                    )
                    if bf_cfg is not None:
                        res["backfill_config"] = bf_cfg
                    self._send_json(res)
                elif path == "/api/bridges/signal/chat-config":
                    self._send_json(ctx.update_signal_chat_config(body))
                elif path == "/api/bridges/signal/remove":
                    num = str(body.get("number") or "").strip()
                    self._send_json(ctx.remove_signal_account(num))
                elif path == "/api/bridges/signal/groups/create":
                    raw_m = body.get("members")
                    if isinstance(raw_m, str):
                        members = [x.strip() for x in re.split(r"[\n,;]+", raw_m) if x.strip()]
                    elif isinstance(raw_m, list):
                        members = [str(x).strip() for x in raw_m if str(x).strip()]
                    else:
                        members = []
                    self._send_json(
                        ctx.create_signal_group(
                            name=str(body.get("name") or "Dom (Alfred)").strip(),
                            members=members,
                            description=str(body.get("description") or "").strip(),
                            mode=str(body.get("mode") or "always").strip().lower(),
                            sender_number=str(body.get("sender") or body.get("account") or "").strip(),
                        )
                    )
                elif path == "/api/bridges/signal/test":
                    recipient = str(body.get("recipient") or "").strip()
                    sender_acc = str(body.get("sender") or body.get("account") or "").strip()
                    message = str(body.get("message") or "Test połączenia Alfred Signal.").strip()
                    is_grp = bool(body.get("is_group", False)) or recipient.startswith("group.")
                    if not recipient:
                        raise ValueError("Podaj numer odbiorcy (+48...) lub wybierz grupę Signal")
                    conn = ctx._make_signal_connector(sender_number=sender_acc)
                    canonical = conn.resolve_send_group_id(recipient) if is_grp else recipient
                    record_signal_outbound_echo(ctx.privacy_store._r, canonical, message, timestamp=None)
                    send_res = conn.send_message(canonical, message, is_group=is_grp)
                    if isinstance(send_res, dict) and send_res.get("timestamp") is not None:
                        record_signal_outbound_echo(ctx.privacy_store._r, canonical, message, timestamp=int(send_res["timestamp"]))
                    self._send_json(send_res)
                elif path == "/api/audio/tts/config":
                    steps_raw = body.get("supertonic_steps")
                    steps_val = int(steps_raw) if steps_raw not in (None, "") else None
                    speed_raw = body.get("speed")
                    speed_val = normalize_tts_speed(speed_raw, strict=True) if speed_raw not in (None, "") else None
                    self._send_json(
                        ctx.set_global_tts_config(
                            engine=str(body.get("engine") or "piper"),
                            voice=str(body.get("voice") or ""),
                            speed=speed_val,
                            supertonic_steps=steps_val,
                            restart_orchestrator=bool(body.get("restart_orchestrator", True)),
                        )
                    )
                elif path == "/api/audio/stt/config":
                    self._send_json(ctx.set_global_stt_config(body))
                elif path == "/api/sentiment/learning/add":
                    self._send_json(ctx.add_sentiment_learning_example(body))
                elif path == "/api/sentiment/learning/delete":
                    self._send_json(ctx.delete_sentiment_learning_example(int(body.get("example_id") or 0)))
                elif path == "/api/sentiment/learning/sync-overrides":
                    self._send_json(ctx.sync_sentiment_learning_overrides())
                elif path == "/api/sentiment/learning/test":
                    self._send_json(ctx.test_sentiment_learning(str(body.get("text") or "")))
                elif path == "/api/calendars/source/save":
                    self._send_json(ctx.save_calendar_source(body))
                elif path == "/api/calendars/source/delete":
                    self._send_json(ctx.delete_calendar_source(int(body.get("calendar_id") or 0)))
                elif path == "/api/calendars/source/test":
                    self._send_json(ctx.test_calendar_source(body))
                elif path == "/api/calendars/google/account/oauth/init":
                    proto = self.headers.get("X-Forwarded-Proto") or "https"
                    host_hdr = self.headers.get("X-Forwarded-Host") or self.headers.get("Host") or ""
                    origin = f"{proto}://{host_hdr}" if host_hdr else ""
                    self._send_json(ctx.init_google_oauth_account(body, request_origin=origin))
                elif path == "/api/calendars/google/account/oauth/complete":
                    acc_raw = body.get("account_id")
                    acc_v = int(acc_raw) if acc_raw not in (None, "", 0, "0") else None
                    self._send_json(
                        ctx.complete_google_oauth_account(
                            account_id=acc_v,
                            code_or_url=str(body.get("code_or_url") or body.get("code") or ""),
                            state=str(body.get("state") or ""),
                        )
                    )
                elif path == "/api/calendars/google/account/service-account":
                    self._send_json(ctx.save_google_service_account(body))
                elif path == "/api/calendars/google/account/delete":
                    self._send_json(ctx.delete_google_account(int(body.get("account_id") or 0)))
                elif path == "/api/calendars/events/create":
                    self._send_json(ctx.create_calendar_event_api(body))
                elif path == "/api/calendars/events/delete":
                    self._send_json(ctx.delete_calendar_event_api(body))
                elif path == "/api/audio/tts":
                    steps_raw = body.get("supertonic_steps")
                    steps_val = int(steps_raw) if steps_raw not in (None, "") else None
                    speed_raw = body.get("speed")
                    speed_val = normalize_tts_speed(speed_raw, strict=True) if speed_raw not in (None, "") else None
                    self._send_json(
                        ctx.synthesize_tts_wav(
                            str(body.get("text") or ""),
                            voice=str(body.get("voice") or "") or None,
                            engine=str(body.get("engine") or "") or None,
                            speed=speed_val,
                            supertonic_steps=steps_val,
                        )
                    )
                elif path == "/api/audio/stt":
                    b64 = str(body.get("audio_b64") or "")
                    if not b64:
                        raise ValueError("Brak danych audio (audio_b64)")
                    raw_audio = base64.b64decode(b64)
                    self._send_json(
                        ctx.transcribe_audio_bytes(
                            raw_audio,
                            capture_zone=str(body.get("zone") or "biuro"),
                        )
                    )
                elif path == "/api/audio/listen":
                    b64 = str(body.get("audio_b64") or "")
                    if not b64:
                        raise ValueError("Brak danych audio (audio_b64)")
                    raw_audio = base64.b64decode(b64)
                    self._send_json(
                        ctx.process_continuous_audio_bytes(
                            raw_audio,
                            speaker=str(body.get("speaker") or "przemek"),
                            zone=str(body.get("zone") or "biuro"),
                            house_mode=str(body.get("house_mode") or "SOLO_PRZEMEK"),
                            private_mode=bool(body.get("private_mode", False)),
                            remote_audience=bool(body.get("remote_audience", False)),
                            save_to_memory=bool(body.get("save_to_memory", False)),
                            armed=bool(body.get("armed", False)),
                            barge_in_only=bool(body.get("barge_in_only", False)),
                            start_ts_ms=int(body["start_ts_ms"]) if body.get("start_ts_ms") is not None else None,
                            end_ts_ms=int(body["end_ts_ms"]) if body.get("end_ts_ms") is not None else None,
                            force_new_utterance=bool(body.get("force_new_utterance", False)),
                        )
                    )
                elif path == "/api/audio/biometrics/enroll":
                    pid = str(body.get("person_id") or "").strip().lower()
                    b64 = str(body.get("audio_b64") or "")
                    if not b64:
                        raise ValueError("Brak danych audio (audio_b64)")
                    self._send_json(
                        ctx.enroll_speaker_audio(
                            pid,
                            base64.b64decode(b64),
                            source=str(body.get("source") or "mic"),
                            label=str(body.get("label") or ""),
                        )
                    )
                elif path == "/api/audio/biometrics/sample/delete":
                    pid = str(body.get("person_id") or "").strip().lower()
                    sid_tok = str(body.get("sample_id") or "").strip().lower()
                    if not pid or not sid_tok:
                        raise ValueError("Wymagane person_id oraz sample_id")
                    self._send_json(ctx.delete_speaker_sample(pid, sid_tok))
                elif path == "/api/audio/biometrics/sample/update":
                    pid = str(body.get("person_id") or "").strip().lower()
                    sid_tok = str(body.get("sample_id") or "").strip().lower()
                    if not pid or not sid_tok:
                        raise ValueError("Wymagane person_id oraz sample_id")
                    self._send_json(ctx.update_speaker_sample_meta(pid, sid_tok, label=str(body.get("label") or "")))
                elif path == "/api/audio/biometrics/sample/reassign":
                    self._send_json(
                        ctx.reassign_speaker_sample(
                            str(body.get("from_person_id") or ""),
                            str(body.get("sample_id") or ""),
                            str(body.get("to_person_id") or ""),
                        )
                    )
                elif path == "/api/audio/biometrics/profile/reassign":
                    self._send_json(
                        ctx.reassign_speaker_profile(
                            str(body.get("from_person_id") or ""),
                            str(body.get("to_person_id") or ""),
                        )
                    )
                elif path == "/api/audio/biometrics/inbox/assign":
                    self._send_json(
                        ctx.assign_biometrics_inbox_clip(
                            str(body.get("clip_id") or ""),
                            str(body.get("person_id") or ""),
                            enroll_sample=bool(body.get("enroll_sample", True)),
                            update_l1=bool(body.get("update_l1", True)),
                            label=str(body.get("label") or ""),
                            remove_after_assign=bool(body.get("remove_after_assign", False)),
                        )
                    )
                elif path == "/api/audio/biometrics/inbox/delete":
                    self._send_json(
                        ctx.delete_biometrics_inbox_clip(
                            clip_id=str(body.get("clip_id") or "") or None,
                            delete_all=bool(body.get("all", False)),
                        )
                    )
                elif path == "/api/audio/biometrics/l1/reassign":
                    raw_ids = body.get("utterance_ids")
                    if not isinstance(raw_ids, list):
                        single = body.get("utterance_id")
                        raw_ids = [single] if single is not None else []
                    pid = str(body.get("person_id") or "").strip().lower()
                    if not hasattr(ctx.pg, "admin_reassign_l1_speaker"):
                        raise RuntimeError("Baza nie obsługuje zmiany mówcy L1")
                    self._send_json(ctx.pg.admin_reassign_l1_speaker(raw_ids, pid, allow_vaults=ctx.debug_mode))
                elif path == "/api/audio/biometrics/rebuild":
                    with ctx._job_tracker().track(
                        kind="bio_rebuild",
                        label="Przeliczanie wzorców biometrii",
                        detail="Odbudowa wektorów CAM++ z próbek WAV…",
                        tab="biometrics",
                        subtab="profiles",
                        severity="purple",
                    ) as jh:
                        res_b = ctx.rebuild_speaker_voiceprints()
                        jh.finish_detail = f"Osób: {res_b.get('total_persons', 0)} • WAV: {res_b.get('total_samples', 0)}"
                    self._send_json(res_b)
                elif path == "/api/audio/biometrics/verify":
                    b64 = str(body.get("audio_b64") or "")
                    if not b64:
                        raise ValueError("Brak danych audio (audio_b64)")
                    self._send_json(ctx.verify_speaker_audio(base64.b64decode(b64)))
                elif path == "/api/audio/biometrics/delete":
                    self._send_json(
                        ctx.delete_speaker_voiceprint(
                            person_id=str(body.get("person_id") or "") or None,
                            delete_all=bool(body.get("all", False)),
                        )
                    )
                elif path == "/api/audio/biometrics/clusters/promote":
                    self._send_json(
                        ctx.promote_unknown_speaker_cluster(
                            str(body.get("cluster_id") or ""),
                            str(body.get("person_id") or ""),
                            create_person=body.get("create_person") if isinstance(body.get("create_person"), dict) else None,
                            add_voice_samples=bool(body.get("add_voice_samples", True)),
                            retroactive=bool(body.get("retroactive", True)),
                        )
                    )
                elif path == "/api/audio/biometrics/clusters/merge":
                    self._send_json(
                        ctx.merge_unknown_speaker_clusters(
                            str(body.get("source_cluster_id") or ""),
                            str(body.get("target_cluster_id") or ""),
                            retroactive=bool(body.get("retroactive", True)),
                        )
                    )
                elif path == "/api/audio/biometrics/clusters/delete":
                    self._send_json(
                        ctx.delete_unknown_speaker_cluster(
                            cluster_id=str(body.get("cluster_id") or "") or None,
                            delete_all=bool(body.get("all", False)),
                        )
                    )
                elif path == "/api/audio/biometrics/config":
                    th_raw = body.get("threshold")
                    mg_raw = body.get("min_margin")
                    cl_raw = body.get("cluster_threshold")
                    self._send_json(
                        ctx.update_biometrics_config(
                            threshold=float(th_raw) if th_raw not in (None, "") else None,
                            min_margin=float(mg_raw) if mg_raw not in (None, "") else None,
                            cluster_threshold=float(cl_raw) if cl_raw not in (None, "") else None,
                        )
                    )
                elif path == "/api/memory/inbox/confirm-fact":
                    self._send_json(
                        ctx.ext.handle_inbox_fact_action(
                            int(body.get("fact_id") or 0),
                            str(body.get("action") or "confirm"),
                        )
                    )
                elif path == "/api/memory/inbox/bulk-facts":
                    raw_ids = body.get("fact_ids")
                    ids_arg = [int(x) for x in raw_ids] if isinstance(raw_ids, list) else None
                    raw_flt = body.get("filters") if isinstance(body.get("filters"), dict) else {}
                    self._send_json(
                        ctx.ext.bulk_inbox_facts_action(
                            action=str(body.get("action") or "confirm"),
                            dry_run=bool(body.get("dry_run", False)),
                            fact_ids=ids_arg,
                            filters=raw_flt,
                        )
                    )
                elif path == "/api/memory/l3/create":
                    raw_flags = body.get("flags") if isinstance(body.get("flags"), list) else []
                    raw_hid = body.get("hidden_from")
                    if isinstance(raw_hid, str):
                        raw_hid = [x.strip() for x in raw_hid.split(",") if x.strip()]
                    raw_kn = body.get("known_to")
                    if isinstance(raw_kn, str):
                        raw_kn = [x.strip() for x in raw_kn.split(",") if x.strip()]
                    self._send_json(
                        ctx.ext.create_permanent_l3_fact(
                            content=str(body.get("content") or ""),
                            category=str(body.get("category") or "fact"),
                            scope=str(body.get("scope") or "HOUSEHOLD"),
                            owner_id=str(body.get("owner_id") or "przemek"),
                            flags=raw_flags,
                            hidden_from=raw_hid if isinstance(raw_hid, list) else [],
                            known_to=raw_kn if isinstance(raw_kn, list) else [],
                            fact_date=str(body.get("fact_date") or "").strip() or None,
                        )
                    )
                elif path == "/api/memory/backfill-embeddings":
                    self._send_json(ctx.ext.backfill_missing_embeddings(limit=int(body.get("limit") or 50)))
                elif path == "/api/sentiment/backfill":
                    raw_days = body.get("days")
                    d_val = int(raw_days) if raw_days is not None and str(raw_days).strip() != "" else None
                    raw_cids = body.get("chat_ids")
                    cids_val = [str(x) for x in raw_cids] if isinstance(raw_cids, list) else None
                    try:
                        st = ctx.start_sentiment_backfill(
                            days=d_val,
                            date_from=str(body.get("date_from") or ""),
                            date_to=str(body.get("date_to") or ""),
                            category=str(body.get("category") or "all"),
                            platform=str(body.get("platform") or ""),
                            chat_id=str(body.get("chat_id") or ""),
                            chat_ids=cids_val,
                            zone=str(body.get("zone") or ""),
                            speaker=str(body.get("speaker") or ""),
                            force_recompute=bool(body.get("force_recompute", False)),
                            sync=bool(body.get("sync", False)),
                        )
                        self._send_json(st, status=200 if body.get("sync") else 202)
                    except RuntimeError as conflict_exc:
                        self._send_json({"error": str(conflict_exc), **ctx.get_sentiment_backfill_status()}, status=409)
                elif path == "/api/jobs/cancel":
                    self._send_json(
                        ctx.ext.cancel_job(
                            job_id=str(body.get("job_id") or body.get("id") or ""),
                            kind=str(body.get("kind") or ""),
                            cancel_all=bool(body.get("cancel_all", False)),
                            reason=str(body.get("reason") or ""),
                        )
                    )
                elif path == "/api/dreaming/cancel":
                    self._send_json(ctx.cancel_dreaming_job())
                elif path == "/api/bridges/backfill/cancel":
                    self._send_json(ctx.cancel_backfill_job())
                elif path == "/api/sentiment/backfill/cancel":
                    self._send_json(ctx.cancel_sentiment_backfill())
                elif path == "/api/sentiment/config":
                    self._send_json(ctx.save_sentiment_config(body))
                elif path == "/api/mcp/config":
                    self._send_json(ctx.save_mcp_config(body))
                elif path == "/api/mcp/test":
                    tname = str(body.get("name") or "alfred_memory_stats").strip()
                    targs = body.get("arguments") if isinstance(body.get("arguments"), dict) else {}
                    self._send_json(ctx.mcp_server.call_tool(tname, targs, client="admin-ui-tester"))
                elif path == "/api/system/schedule/trigger":
                    self._send_json(ctx.ext.trigger_scheduled_job(str(body.get("trigger_id") or "")))
                elif path == "/api/audio/tts/compare":
                    self._send_json(ctx.compare_tts_ab(body))
                elif path == "/api/router/examples/delete":
                    self._send_json(ctx.ext.delete_router_example(int(body.get("id") or 0)))
                elif path == "/api/memory/inbox/hygiene":
                    self._send_json(ctx.ext.save_inbox_hygiene_rules(body))
                elif path == "/api/memory/inbox/hygiene/run":
                    self._send_json(ctx.ext.run_inbox_hygiene(dry_run=bool(body.get("dry_run", True))))
                elif path == "/api/safety/undo":
                    self._send_json(ctx.ext.undo_safety_snapshot(str(body.get("snapshot_id") or "")))
                elif path == "/api/sentiment/summary":
                    self._send_json(
                        ctx.generate_sentiment_narrative(
                            category=str(body.get("category") or "all"),
                            days=int(body.get("days") if body.get("days") is not None else 30),
                            date_from=str(body.get("date_from") or ""),
                            date_to=str(body.get("date_to") or ""),
                            platform=str(body.get("platform") or ""),
                            chat_id=str(body.get("chat_id") or ""),
                            zone=str(body.get("zone") or ""),
                            speaker=str(body.get("speaker") or ""),
                            label=str(body.get("label") or ""),
                            arc=str(body.get("arc") or ""),
                            override_filter=str(body.get("override_filter") or ""),
                            q=str(body.get("q") or ""),
                        )
                    )
                elif path == "/api/sentiment/thread/override":
                    raw_emos = body.get("emotions")
                    emos_list = [str(x) for x in raw_emos] if isinstance(raw_emos, list) else None
                    raw_sc = body.get("score")
                    sc_val = float(raw_sc) if raw_sc is not None and str(raw_sc).strip() != "" else None
                    self._send_json(
                        ctx.override_sentiment_thread(
                            thread_key=str(body.get("thread_key") or ""),
                            label=str(body.get("label") or "") or None,
                            score=sc_val,
                            arc=str(body.get("arc") or "") or None,
                            emotions=emos_list,
                            manual_note=str(body.get("manual_note") or ""),
                            propagate_to_turns=bool(body.get("propagate_to_turns", False)),
                            reset=bool(body.get("reset", False)),
                        )
                    )
                elif path == "/api/sentiment/record/override":
                    raw_emos = body.get("emotions")
                    emos_list = [str(x) for x in raw_emos] if isinstance(raw_emos, list) else None
                    raw_sc = body.get("score")
                    sc_val = float(raw_sc) if raw_sc is not None and str(raw_sc).strip() != "" else None
                    self._send_json(
                        ctx.override_sentiment_record(
                            sentiment_id=int(body.get("sentiment_id") or 0),
                            label=str(body.get("label") or "") or None,
                            score=sc_val,
                            emotions=emos_list,
                            manual_note=str(body.get("manual_note") or ""),
                            recompute_parent_thread=bool(body.get("recompute_parent_thread", True)),
                            reset=bool(body.get("reset", False)),
                        )
                    )
                elif path == "/api/sentiment/bulk-override":
                    self._send_json(ctx.bulk_override_sentiment(body))
                elif path == "/api/memory/rag-test":
                    self._send_json(
                        ctx.ext.rag_playground_search(
                            question=str(body.get("question") or ""),
                            speaker=str(body.get("speaker") or "przemek"),
                            zone=str(body.get("zone") or "biuro"),
                            house_mode=str(body.get("house_mode") or "SOLO_PRZEMEK"),
                            channel=str(body.get("channel") or "public"),
                            children_present=bool(body.get("children_present", False)),
                            remote_audience=bool(body.get("remote_audience", False)),
                            private_mode=bool(body.get("private_mode", False)),
                            top_k=int(body.get("top_k") or 8),
                        )
                    )
                elif path == "/api/memory/messages/ignore":
                    self._send_json(
                        ctx.ext.set_messages_ignore_l2(
                            list(body.get("msg_ids") or []),
                            ignore=bool(body.get("ignore", True)),
                        )
                    )
                elif path == "/api/audio/zones/announce":
                    self._send_json(
                        ctx.ext.announce_test_to_zone(
                            str(body.get("zone") or "biuro"),
                            str(body.get("text") or ""),
                        )
                    )
                elif path == "/api/router/feedback":
                    self._send_json(
                        ctx.ext.submit_router_feedback(
                            query=str(body.get("query") or ""),
                            expected_label=str(body.get("expected_label") or ""),
                            previous_label=str(body.get("previous_label") or ""),
                        )
                    )
                elif path == "/api/presence/override":
                    self._send_json(
                        ctx.ext.set_presence_override(
                            mode=str(body.get("mode") or ""),
                            duration_minutes=int(body.get("duration_minutes") or 60),
                            remote_audience=bool(body.get("remote_audience", False)),
                            private_mode=bool(body.get("private_mode", False)),
                            children_present=bool(body.get("children_present", False)),
                            reason=str(body.get("reason") or ""),
                            clear=bool(body.get("clear", False)),
                        )
                    )
                elif path == "/api/audit/test-pii":
                    self._send_json(ctx.ext.test_pii_scrubber(str(body.get("text") or "")))
                elif path == "/api/system/smoke-test":
                    self._send_json(ctx.ext.run_smoke_tests())
                elif path == "/api/proactive/places/save":
                    self._send_json(
                        ctx.ext.save_known_places(
                            places=list(body.get("places") or []),
                            default_travel_minutes=body.get("default_travel_minutes"),
                            departure_buffer_minutes=body.get("departure_buffer_minutes"),
                            travel_provider=body.get("travel_provider"),
                            home_location=body.get("home_location"),
                        )
                    )
                elif path == "/api/proactive/calendars/save":
                    self._send_json(ctx.ext.save_calendar_feeds(calendars=list(body.get("calendars") or [])))
                elif path == "/api/proactive/calendars/test":
                    self._send_json(ctx.ext.test_calendar_feed(str(body.get("spec") or "")))
                elif path == "/api/proactive/briefing":
                    self._send_json(
                        ctx.ext.generate_morning_briefing(
                            speaker=str(body.get("speaker") or "przemek"),
                            speak=bool(body.get("speak", False)),
                        )
                    )
                elif path == "/api/assets/sync":
                    self._send_json(ctx.sync_missing_chat_assets(limit=int(body.get("limit") or 200)))
                elif path == "/api/shopping/add":
                    self._send_json(ctx.ext.add_shopping_items(body))
                elif path == "/api/shopping/update":
                    self._send_json(ctx.ext.update_shopping_item(body))
                elif path == "/api/shopping/bulk":
                    self._send_json(ctx.ext.bulk_shopping_action(body))
                elif path == "/api/shopping/to-expense":
                    self._send_json(ctx.ext.convert_shopping_to_expense(body))
                elif path == "/api/shopping/sync-signal":
                    self._send_json(ctx.ext.sync_shopping_signal_board(force_new=bool(body.get("force_new", False))))
                elif path == "/api/shopping/classifier/train-gemini":
                    self._send_json(ctx.ext.train_product_classifier_gemini(body))
                elif path == "/api/shopping/classifier/reclassify-local":
                    self._send_json(ctx.ext.reclassify_products_local(body))
                elif path == "/api/shopping/classifier/example/upsert":
                    self._send_json(ctx.ext.upsert_product_classifier_example(body))
                elif path == "/api/shopping/classifier/example/delete":
                    self._send_json(ctx.ext.delete_product_classifier_example(body))
                elif path == "/api/shopping/classifier/examples/bulk":
                    self._send_json(ctx.ext.bulk_product_classifier_examples(body))
                elif path == "/api/shopping/classifier/config":
                    self._send_json(ctx.ext.save_product_classifier_config(body))
                elif path == "/api/expenses/add":
                    self._send_json(ctx.ext.add_expense_entry(body))
                elif path == "/api/expenses/update":
                    self._send_json(ctx.ext.update_expense_entry(body))
                elif path == "/api/expenses/item/recategorize":
                    self._send_json(ctx.ext.recategorize_expense_item(body))
                elif path == "/api/expenses/items/recategorize-bulk":
                    self._send_json(ctx.ext.bulk_recategorize_expense_items(body))
                elif path == "/api/expenses/receipt/parse":
                    self._send_json(ctx.ext.parse_uploaded_receipt(body))
                elif path == "/api/expenses/receipt/ocr-config":
                    self._send_json(ctx.ext.save_receipt_ocr_settings(body))
                elif path == "/api/expenses/bulk":
                    self._send_json(ctx.ext.bulk_expenses_action(body))
                elif path == "/api/expenses/recurring/add":
                    self._send_json(ctx.ext.add_recurring_expense(body))
                elif path == "/api/expenses/recurring/update":
                    self._send_json(ctx.ext.update_recurring_expense(body))
                elif path == "/api/expenses/recurring/log-now":
                    self._send_json(ctx.ext.log_recurring_expense_now(body))
                elif path == "/api/expenses/recurring/bulk":
                    self._send_json(ctx.ext.bulk_recurring_action(body))
                elif path == "/api/expenses/recurring/materialize":
                    self._send_json(ctx.ext.materialize_recurring_now())
                elif path == "/api/expenses/recurring/backfill":
                    self._send_json(ctx.ext.backfill_recurring_expenses(body))
                elif path == "/api/expenses/utilities/book-forecast":
                    self._send_json(ctx.ext.book_pending_utility_forecast(body))
                elif path == "/api/expenses/vehicles/add":
                    self._send_json(ctx.ext.add_vehicle_entry(body))
                elif path == "/api/expenses/vehicles/update":
                    self._send_json(ctx.ext.update_vehicle_entry(body))
                elif path == "/api/expenses/vehicles/delete":
                    self._send_json(ctx.ext.delete_vehicle_entry(body))
                elif path == "/api/expenses/sync-signal":
                    self._send_json(
                        ctx.ext.sync_expenses_signal_board(
                            month=str(body.get("month") or ""),
                            force_new=bool(body.get("force_new", False)),
                        )
                    )
                elif path == "/api/expenses/ereceipts/oauth/init":
                    self._send_json(ctx.ext.start_ereceipt_oauth(body))
                elif path == "/api/expenses/ereceipts/oauth/complete":
                    self._send_json(ctx.ext.complete_ereceipt_oauth(body))
                elif path == "/api/expenses/ereceipts/rossmann/login":
                    self._send_json(ctx.ext.login_rossmann_ereceipt_account(body))
                elif path == "/api/expenses/ereceipts/myorlen/login":
                    self._send_json(ctx.ext.login_myorlen_ereceipt_account(body))
                elif path == "/api/expenses/ereceipts/tauron/login":
                    self._send_json(ctx.ext.login_tauron_ereceipt_account(body))
                elif path == "/api/expenses/ereceipts/accounts/save":
                    self._send_json(ctx.ext.save_ereceipt_account(body))
                elif path == "/api/expenses/ereceipts/accounts/delete":
                    self._send_json(ctx.ext.delete_ereceipt_account(int(body.get("account_id") or 0)))
                elif path == "/api/expenses/ereceipts/accounts/bulk":
                    self._send_json(ctx.ext.bulk_ereceipt_accounts_action(body))
                elif path == "/api/expenses/ereceipts/keepalive":
                    self._send_json(ctx.ext.keepalive_ereceipt_account(body))
                elif path == "/api/expenses/ereceipts/sync":
                    aid_raw = body.get("account_id")
                    aids_raw = body.get("account_ids")
                    raw_days = body.get("days")
                    eff_days = int(raw_days) if raw_days is not None and str(raw_days).strip() != "" else 90
                    raw_mp = body.get("max_pages")
                    eff_mp = int(raw_mp) if raw_mp is not None and str(raw_mp).strip() != "" and int(raw_mp) > 0 else None
                    if isinstance(aids_raw, list) and aids_raw:
                        clean_aids = [int(x) for x in aids_raw if str(x).strip().isdigit()]
                        if not clean_aids:
                            raise ValueError("Zaznacz przynajmniej jedno konto do backfillu")
                        self._send_json(
                            ctx.ext.sync_all_ereceipt_accounts(
                                force=bool(body.get("force", True)),
                                max_pages=eff_mp,
                                days=eff_days,
                                account_ids=clean_aids,
                            )
                        )
                    elif aid_raw not in (None, "", 0, "0"):
                        self._send_json(
                            ctx.ext.sync_ereceipt_account(
                                int(aid_raw),
                                max_pages=eff_mp,
                                days=eff_days,
                            )
                        )
                    else:
                        self._send_json(
                            ctx.ext.sync_all_ereceipt_accounts(
                                force=bool(body.get("force", True)),
                                max_pages=eff_mp,
                                days=eff_days,
                            )
                        )
                elif path == "/api/expenses/ereceipts/import":
                    self._send_json(ctx.ext.import_ereceipt_files(body))
                elif path == "/api/agents/run":
                    self._send_json(
                        ctx.ext.run_domain_agent(
                            str(body.get("agent_name") or ""),
                            force=bool(body.get("force", True)),
                        )
                    )
                elif path == "/api/agents/config":
                    self._send_json(ctx.ext.update_domain_agent_config(body))
                elif path == "/api/agents/proposals/resolve":
                    self._send_json(ctx.ext.resolve_agent_proposal(body))
                elif path == "/api/agents/proposals/bulk":
                    self._send_json(ctx.ext.bulk_resolve_agent_proposals(body))
                elif path == "/api/pantry/recompute":
                    self._send_json(ctx.ext.recompute_pantry_and_calendar())
                elif path == "/api/pantry/product/save":
                    self._send_json(ctx.ext.save_pantry_product(body))
                elif path == "/api/pantry/product/add_to_shopping":
                    self._send_json(ctx.ext.add_pantry_product_to_shopping(body))
                elif path == "/api/pantry/products/bulk":
                    self._send_json(ctx.ext.bulk_pantry_products_action(body))
                elif path == "/api/pantry/alias/save":
                    self._send_json(ctx.ext.save_pantry_alias(body))
                elif path == "/api/backup/archive/create":
                    self._send_json(ctx.ext.create_selective_backup_archive(body))
                elif path == "/api/backup/archive/inspect":
                    self._send_json(ctx.ext.inspect_selective_archive(body))
                elif path == "/api/backup/archive/restore":
                    self._send_json(ctx.ext.restore_selective_archive(body))
                elif path == "/api/backup/archive/delete":
                    fnames = body.get("filenames")
                    if not isinstance(fnames, list):
                        one = str(body.get("filename") or body.get("file") or "").strip()
                        fnames = [one] if one else []
                    self._send_json(ctx.ext.delete_host_archives([str(x) for x in fnames]))
                elif path == "/api/backup/import":
                    snap = body.get("snapshot") if isinstance(body.get("snapshot"), dict) else body
                    self._send_json(
                        ctx.ext.import_config_snapshot(
                            snap,
                            dry_run=not bool(body.get("confirm", False)),
                            import_persons=bool(body.get("import_persons", True)),
                            import_overrides=bool(body.get("import_overrides", True)),
                            import_config=bool(body.get("import_config", True)),
                        )
                    )
                elif path == "/api/chat":
                    res = ctx.run_full_flow_chat(
                        question=str(body.get("question") or ""),
                        speaker=str(body.get("speaker") or "przemek"),
                        zone=str(body.get("zone") or "biuro"),
                        house_mode=str(body.get("house_mode") or "SOLO_PRZEMEK"),
                        channel=str(body.get("channel") or "public"),
                        children_present=bool(body.get("children_present", False)),
                        remote_audience=bool(body.get("remote_audience", False)),
                        private_mode=bool(body.get("private_mode", False)),
                        save_to_memory=bool(body.get("save_to_memory", False)),
                        chat_mode=str(body.get("chat_mode") or "auto"),
                        biometrics=body.get("biometrics") if isinstance(body.get("biometrics"), dict) else None,
                        refine_job_id=str(body.get("refine_job_id") or "") or None,
                        inbox_clip_id=str(body.get("inbox_clip_id") or "") or None,
                    )
                    self._send_json(res)
                elif path == "/api/chat/stream":
                    self._handle_chat_sse(body)
                else:
                    self._send_json({"error": f"Unknown endpoint: {path}"}, 404)
            except PermissionError as exc:
                self._send_json({"error": str(exc)}, 403)
            except ValueError as exc:
                self._send_json({"error": str(exc)}, 400)
            except Exception as exc:
                from .job_tracker import JobCancelledError  # noqa: PLC0415

                if isinstance(exc, JobCancelledError):
                    self._send_json({"ok": False, "cancelled": True, "message": str(exc), "job_id": exc.job_id}, 200)
                else:
                    log.exception("POST %s failed", path)
                    self._send_json({"error": str(exc)}, 500)

        def _handle_chat_sse(self, body: dict[str, Any]) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store, must-revalidate")
            self.send_header("X-Accel-Buffering", "no")
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True

            emit_lock = threading.Lock()

            def _emit(event: str, payload: dict[str, Any]) -> None:
                chunk = f"event: {event}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n".encode("utf-8")
                with emit_lock:
                    self.wfile.write(chunk)
                    self.wfile.flush()

            voice_reply = bool(body.get("voice_reply", False))
            voice_id = str(body.get("voice") or "").strip() or None
            enable_fillers = bool(body.get("enable_fillers", True))
            if body.get("filler_delay_ms") is not None:
                try:
                    filler_delay_s = max(0.0, float(body["filler_delay_ms"]) / 1000.0)
                except (TypeError, ValueError):
                    filler_delay_s = ctx.filler_delay_s
            else:
                filler_delay_s = ctx.filler_delay_s

            tts_q: queue.Queue[str | None] | None = queue.Queue() if voice_reply else None
            tts_thread: threading.Thread | None = None
            audio_sent = 0

            if voice_reply and tts_q is not None:
                def _tts_worker() -> None:
                    nonlocal audio_sent
                    while True:
                        sent_text = tts_q.get()
                        if sent_text is None:
                            tts_q.task_done()
                            break
                        try:
                            wav_payload = ctx.synthesize_tts_wav(sent_text, voice=voice_id)
                            audio_sent += 1
                            _emit("audio", wav_payload)
                        except Exception as exc:
                            log.warning("Admin chat TTS failed: %s", exc)
                        finally:
                            tts_q.task_done()

                tts_thread = threading.Thread(target=_tts_worker, name="admin-chat-tts", daemon=True)
                tts_thread.start()

            # Anti-silence filler timer (1:1 parity with home VoiceWorker: fires at ~0.75 s if no output yet)
            first_output = threading.Event()
            filler_state_lock = threading.Lock()
            filler_played = False
            filler_text: str | None = None
            filler_delay_actual_ms: float | None = None
            t_stream_start = time.monotonic()
            filler_timer: threading.Timer | None = None

            # Respect Resident-Only Wake: never speak/emit a filler to an unauthorized speaker (e.g. guest/child)
            raw_bio = body.get("biometrics") if isinstance(body.get("biometrics"), dict) else None
            sp_key = str(body.get("speaker") or "przemek").strip().lower()
            if sp_key == "auto":
                sp_key = str((raw_bio or {}).get("detected_speaker") or "unknown").strip().lower() or "unknown"
            sp_profile = ctx.hps.registry.get(sp_key) if sp_key != "unknown" else None
            speaker_wake_allowed = sp_profile is not None and sp_profile.voice_access != "none"

            if enable_fillers and filler_delay_s > 0 and speaker_wake_allowed:
                def _maybe_filler() -> None:
                    nonlocal filler_played, filler_text, filler_delay_actual_ms
                    if first_output.is_set():
                        return
                    payload: dict[str, Any] | None = None
                    if voice_reply:
                        try:
                            payload = ctx.next_filler_wav(voice=voice_id)
                        except Exception as exc:
                            log.warning("Admin chat filler TTS failed: %s", exc)
                            payload = {"text": ctx.next_filler_text(), "is_filler": True}
                    else:
                        payload = {"text": ctx.next_filler_text(), "is_filler": True}
                    if not payload:
                        return
                    with filler_state_lock:
                        if first_output.is_set():
                            return
                        filler_played = True
                        filler_text = str(payload.get("text") or "")
                        filler_delay_actual_ms = round((time.monotonic() - t_stream_start) * 1000, 1)
                        payload["delay_ms"] = filler_delay_actual_ms
                        try:
                            _emit("filler", payload)
                        except Exception as exc:
                            log.debug("Admin chat filler SSE emit skipped: %s", exc)

                filler_timer = threading.Timer(filler_delay_s, _maybe_filler)
                filler_timer.daemon = True
                filler_timer.start()

            def _on_sentence(s: str) -> None:
                with filler_state_lock:
                    first_output.set()
                if filler_timer is not None:
                    filler_timer.cancel()
                _emit("sentence", {"sentence": s})
                if tts_q is not None:
                    tts_q.put(s)

            try:
                res = ctx.run_full_flow_chat(
                    question=str(body.get("question") or ""),
                    speaker=str(body.get("speaker") or "przemek"),
                    zone=str(body.get("zone") or "biuro"),
                    house_mode=str(body.get("house_mode") or "SOLO_PRZEMEK"),
                    channel=str(body.get("channel") or "public"),
                    children_present=bool(body.get("children_present", False)),
                    remote_audience=bool(body.get("remote_audience", False)),
                    private_mode=bool(body.get("private_mode", False)),
                    save_to_memory=bool(body.get("save_to_memory", False)),
                    chat_mode=str(body.get("chat_mode") or "auto"),
                    biometrics=raw_bio,
                    refine_job_id=str(body.get("refine_job_id") or "") or None,
                    inbox_clip_id=str(body.get("inbox_clip_id") or "") or None,
                    on_sentence=_on_sentence,
                )
                with filler_state_lock:
                    first_output.set()
                if filler_timer is not None:
                    filler_timer.cancel()
                if tts_q is not None and tts_thread is not None:
                    tts_q.put(None)
                    tts_thread.join(timeout=20.0)
                    if res.get("chime_confirm") and audio_sent == 0:
                        try:
                            _emit("audio", ctx.synthesize_chime_wav())
                        except Exception as exc:
                            log.warning("Admin chat chime synthesis failed: %s", exc)
                res["filler_played"] = filler_played
                res["filler_text"] = filler_text
                res["filler_delay_ms"] = filler_delay_actual_ms
                if isinstance(res.get("debug_context"), dict):
                    res["debug_context"]["filler"] = {
                        "enabled": bool(enable_fillers),
                        "delay_threshold_ms": round(filler_delay_s * 1000, 1),
                        "played": filler_played,
                        "text": filler_text,
                        "emitted_at_ms": filler_delay_actual_ms,
                        "voice_audio": bool(voice_reply and filler_played),
                    }
                _emit("done", res)
            except Exception as exc:
                with filler_state_lock:
                    first_output.set()
                if filler_timer is not None:
                    filler_timer.cancel()
                if tts_q is not None:
                    tts_q.put(None)
                _emit("error", {"error": str(exc)})

    return AdminHTTPHandler


def create_server(ctx: AlfredAdminContext, *, host: str = "0.0.0.0", port: int = 8090) -> ThreadingHTTPServer:
    ThreadingHTTPServer.allow_reuse_address = True
    return ThreadingHTTPServer((host, port), make_admin_handler(ctx))


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    parser = argparse.ArgumentParser(description="Alfred Web Administration Console & Full-Flow Chat")
    parser.add_argument("--host", default=os.environ.get("ALFRED_ADMIN_HOST", "0.0.0.0"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("ALFRED_ADMIN_PORT", "8090")))
    parser.add_argument(
        "--debug",
        action="store_true",
        default=os.environ.get("ALFRED_ADMIN_DEBUG", "").strip().lower() in ("1", "true", "yes", "on"),
        help="Enable debug memory browser for L1 (PG + Redis RAM), L2, L3 (including personal vaults PRIVATE:*), KG, vault audit log, and rich chat context inspector.",
    )
    args = parser.parse_args()

    ctx = AlfredAdminContext(debug_mode=args.debug)
    srv = create_server(ctx, host=args.host, port=args.port)
    stop_bg = threading.Event()

    def _bridge_invite_loop() -> None:
        while not stop_bg.is_set():
            try:
                res = ctx.bridges.accept_bridge_invites()
                if res.get("joined_total", 0) > 0:
                    log.info("Auto-accepted %d local Synapse bridge portal invite(s): %s", res["joined_total"], res["by_user"])
            except Exception as exc:
                log.debug("Bridge invite auto-join check skipped: %s", exc)
            stop_bg.wait(30.0)

    threading.Thread(target=_bridge_invite_loop, name="bridge-invite-autojoin", daemon=True).start()

    def _warmup_voice_models() -> None:
        try:
            ctx.get_tts_backend()
            ctx.preload_fillers()
        except Exception as exc:
            log.debug("Admin voice TTS/filler warmup skipped: %s", exc)
        if ctx._use_remote_audio_gateway():
            log.info("Admin voice STT delegated to unified AudioGateway (%s) — 0 duplicate STT models loaded", ctx.audio_gateway_url)
        else:
            try:
                ctx.get_stt_backend()
            except Exception as exc:
                log.debug("Admin voice STT warmup skipped: %s", exc)
        try:
            ctx.get_speaker_identifier()
        except Exception as exc:
            log.debug("Admin speaker biometrics warmup skipped: %s", exc)

    threading.Thread(target=_warmup_voice_models, name="admin-voice-warmup", daemon=True).start()
    log.info(
        "Alfred Admin Console & Full-Flow Chat listening on http://%s:%d (debug_mode=%s, vaults_in_ui=%s)",
        args.host,
        args.port,
        "ENABLED" if ctx.debug_mode else "DISABLED",
        "UNLOCKED_DEBUG" if ctx.debug_mode else "LOCKED",
    )

    def _shutdown(_sig: int, _frame: Any) -> None:
        stop_bg.set()
        threading.Thread(target=srv.shutdown, daemon=True).start()

    signal.signal(signal.SIGINT, _shutdown)
    signal.signal(signal.SIGTERM, _shutdown)
    try:
        srv.serve_forever()
    finally:
        stop_bg.set()
        srv.server_close()
        log.info("Alfred Admin Console stopped.")


if __name__ == "__main__":
    main()

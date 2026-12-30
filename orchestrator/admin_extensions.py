"""Modular Admin Console Extensions for Alfred (20 Power-User & Ops Features).

Kept cleanly separate from `orchestrator/admin_server.py` so every feature is
easy to maintain, unit-test in isolation, and respects all Alfred invariants:
- Vault isolation in normal mode (`ctx.debug_mode == False` excludes `PRIVATE:*` & `SECRET`)
- STRICT_LOCAL biometrics (voice vectors & WAVs never enter PostgreSQL or cloud)
- Zero live Gemini API calls in RAG Playground or Smoke Test Suite
- Zero raw secret export in Backup / PII / Telemetry endpoints
"""

from __future__ import annotations

import base64
import csv
import datetime as dt
import difflib
import inspect
import io
import json
import logging
import math
import os
import re
import sys
import threading
import time
import unicodedata
import urllib.parse
import urllib.request
import uuid
import wave
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from audio.speaker_id import cosine_similarity
from orchestrator.backup_manager import (
    BACKUP_PRESETS,
    DockerBackupTransport,
    _sanitize_archive_filename,
    create_backup_archive,
    delete_host_archive,
    get_components_inventory,
    inspect_backup_archive,
    list_host_archives,
    resolve_default_backups_dir,
    restore_backup_archive,
)
from orchestrator.connectors import (
    VALID_RECEIPT_OCR_ENGINES,
    SignalConnector,
    load_receipt_ocr_config,
    parse_calendar_feed_spec,
    parse_ics_events,
    save_receipt_ocr_config,
)
from orchestrator.household import (
    get_household_config,
    is_valid_scope_syntax,
    parse_solo_mode_owner,
)
from orchestrator.household_ledger import (
    BENEFICIARY_LABELS,
    DOCUMENT_TYPE_LABELS,
    DOCUMENT_TYPES,
    EXPENSE_BENEFICIARIES,
    EXPENSE_CATEGORIES,
    EXPENSE_SECTION_LABELS,
    EXPENSE_SECTIONS,
    RECURRING_CADENCES,
    RESIDENT_PAYERS,
    SHOPPING_CATEGORIES,
    VEHICLE_EXPENSE_TYPE_LABELS,
    VEHICLE_EXPENSE_TYPES,
    VEHICLE_FUEL_TYPES,
    VEHICLE_TYPE_LABELS,
    VEHICLE_TYPES,
    ExpenseManager,
    ShoppingListManager,
    SignalHouseholdBoard,
    VehicleManager,
    classify_scanned_document,
    format_payer_splits_label,
    guess_expense_category,
    normalize_beneficiary,
    normalize_document_type,
    normalize_expense_section,
    normalize_payer,
    normalize_vehicle_expense_type,
)
from orchestrator.job_tracker import compute_progress_metrics, infer_model_info
from orchestrator.priority_guard import get_priority_guard
from orchestrator.privacy import HouseMode, L3Fact, PrivacyState, filter_l3_facts
from orchestrator.proactive import parse_known_places_travel
from orchestrator.router import RouteTarget
from orchestrator.temporal import resolve_l3_fact_dates

log = logging.getLogger("alfred.admin_extensions")

IGNORED_L2_SENTINEL = "__ignored__"

# User's Google AI Studio Free Tier limits (from rate-limits table)
GEMINI_FREE_TIER_LIMITS: dict[str, dict[str, int]] = {
    "gemini-3.1-flash-lite": {"rpm": 15, "rpd": 500, "tpm": 250_000},
    "gemini-3.5-flash-lite": {"rpm": 15, "rpd": 500, "tpm": 250_000},
    "gemini-3-flash-preview": {"rpm": 5, "rpd": 20, "tpm": 250_000},
    "gemini-3-flash": {"rpm": 5, "rpd": 20, "tpm": 250_000},
    "gemini-3.6-flash": {"rpm": 5, "rpd": 20, "tpm": 250_000},
    "gemini-3.8-flash": {"rpm": 5, "rpd": 20, "tpm": 250_000},
    "gemini-4-hydrogen": {"rpm": 5, "rpd": 20, "tpm": 250_000},
    "gemini-2.5-flash-lite": {"rpm": 10, "rpd": 20, "tpm": 250_000},
}

# Newton VM 107 NUMA / CPU affinity metadata (matches deploy/alfred-vm/compose.yaml)
SERVICE_NUMA_HINTS: dict[str, str] = {
    "bocian": "Node 1 • vCPU 24–37 (14 phys)",
    "qwen-flash": "Node 0+1 • vCPU 24–37 (ndz 03:30)",
    "gemma": "Node 0 • vCPU 0–4,12–15 (9 phys)",
    "audio-gateway": "Node 0 • vCPU 10–15 (2+4 phys)",
    "orchestrator": "Node 0 • vCPU 16,23,5–9",
    "admin-ui": "Node 0 • vCPU 16,23,5–9",
    "postgres": "Node 0 • vCPU 16,23,5–9",
    "redis": "Node 0 • vCPU 16,23,5–9",
    "redis-l1": "Node 0 • vCPU 16,23,5–9",
    "mautrix-whatsapp": "Node 0 • vCPU 16,23,5–9",
    "mautrix-meta": "Node 0 • vCPU 16,23,5–9",
    "signal-api": "Node 0 • vCPU 16,23,5–9",
}

ALL_ZONES = ("biuro", "salon", "kuchnia", "sypialnia")
VALID_L3_CATEGORIES = (
    "preference",
    "health",
    "schedule",
    "family",
    "household",
    "contact",
    "finance",
    "shopping",
    "fact",
    "task",
    "note",
)
VALID_PRIVACY_FLAGS = ("PUBLIC", "RELATIVES", "CARETAKER", "HIDE_FROM_CHILDREN", "SECRET")
HPS_OVERRIDE_REDIS_KEY = "alfred:hps:override"
LATENCY_TELEMETRY_KEY = "alfred:telemetry:latencies"


def _fold(text: str) -> str:
    raw = (text or "").strip().lower().replace("ł", "l")
    decomposed = unicodedata.normalize("NFKD", raw)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def _digits(text: str) -> str:
    return re.sub(r"\D+", "", text or "")


def _iso_or_none(val: Any) -> str | None:
    if val is None:
        return None
    if isinstance(val, dt.datetime):
        return val.isoformat()
    return str(val)


def _percentile(values: list[float], pct: float) -> float | None:
    if not values:
        return None
    s = sorted(values)
    idx = min(len(s) - 1, max(0, int(round((pct / 100.0) * (len(s) - 1)))))
    return round(float(s[idx]), 1)


def _read_wav_pcm16(path: Path) -> bytes:
    with wave.open(str(path), "rb") as wf:
        if wf.getsampwidth() != 2:
            return b""
        return wf.readframes(wf.getnframes())


_BRIDGE_TAG_RE = re.compile(r"\s*\((?:wa|fb|messenger|signal|whatsapp)\)\s*$", re.IGNORECASE)
_PERSON_HONORIFICS = frozenset(
    {
        "pan",
        "pani",
        "dr",
        "prof",
        "mgr",
        "inz",
        "ms",
        "mr",
        "mrs",
        "miss",
        "ciocia",
        "wujek",
        "babcia",
        "dziadek",
        "ks",
        "ksiadz",
    }
)
_DEFAULT_HOUSEHOLD_NEIGHBORS = frozenset({"przemek", "przemyslaw", "marta", "romek", "roman"})


def _strip_bridge_tag(text: str) -> str:
    return _BRIDGE_TAG_RE.sub("", (text or "").strip()).strip()


def _normalize_person_tokens(name: str) -> list[str]:
    clean = _fold(_strip_bridge_tag(name))
    toks = [t for t in re.findall(r"[a-z0-9]+", clean) if t]
    while len(toks) > 1 and toks[0] in _PERSON_HONORIFICS:
        toks = toks[1:]
    return toks


def _is_strong_identifier_alias(folded_alias: str) -> bool:
    """Return True if alias is a phone/email/handle or multi-word identifier (not just a bare first name)."""
    if not folded_alias:
        return False
    if "@" in folded_alias or len(_digits(folded_alias)) >= 6:
        return True
    toks = re.findall(r"[a-z0-9]+", folded_alias)
    return len(toks) >= 2


def _meaningful_person_aliases(name_tokens: list[str], aliases: list[str]) -> set[str]:
    """Return normalized person aliases excluding bare repetitions of the person's own first name."""
    first_tok = name_tokens[0] if name_tokens else ""
    out: set[str] = set()
    for raw in aliases or ():
        f = _fold(_strip_bridge_tag(str(raw or "")))
        if not f:
            continue
        atoks = [t for t in re.findall(r"[a-z0-9]+", f) if t]
        while len(atoks) > 1 and atoks[0] in _PERSON_HONORIFICS:
            atoks = atoks[1:]
        if not atoks:
            continue
        # Drop bare first-name alias on a multi-word person (e.g. 'Aleksandra' on 'Aleksandra Stańczyk')
        if len(name_tokens) >= 2 and len(atoks) == 1 and atoks[0] == first_tok:
            continue
        out.add(" ".join(atoks))
    return out


def classify_kg_duplicate_pair(
    ea: tuple[Any, ...],
    eb: tuple[Any, ...],
    *,
    rel_neighbors: dict[str, set[str]] | None = None,
    household_names: set[str] | None = None,
) -> tuple[str, float] | None:
    """Decide whether two KG entities of the same `kind` should be suggested as duplicates.

    For `kind == 'person'`, matching ONLY on a shared first name is NEVER sufficient:
    - `'Aleksandra'` vs `'Aleksandra Stańczyk'` (even with alias `'Aleksandra'`) -> NOT suggested unless backed by
      a strong non-name alias (phone/email/full name) or shared specific KG relations.
    - `'Anna Kowalska'` vs `'Anna Nowak'` / `'Anna K.'` vs `'Anna P.'` -> NOT suggested (conflicting surnames).
    - `'Tomek'` vs `'Romek'` / `'Anna'` vs `'Hanna'` -> NOT suggested by fuzzy string ratio alone.
    - Genuine duplicates (`'Bogdan Misiek'` vs `'Bogdan Misiek (WA)'`, `'Bartek Nitecki'` vs `'Bartosz Nitecki'`,
      identical full name, shared phone/email alias) -> suggested with clear Polish reason.
    """
    kind = str(ea[1] or "").strip().lower()
    if kind != str(eb[1] or "").strip().lower():
        return None
    raw_a = str(ea[2] or "").strip()
    raw_b = str(eb[2] or "").strip()
    na = _fold(_strip_bridge_tag(raw_a))
    nb = _fold(_strip_bridge_tag(raw_b))
    if not na or not nb:
        return None

    ratio = difflib.SequenceMatcher(None, na, nb).ratio()

    if kind != "person":
        aa = {_fold(_strip_bridge_tag(str(x))) for x in (ea[3] or []) if x}
        ab = {_fold(_strip_bridge_tag(str(x))) for x in (eb[3] or []) if x}
        aa.discard("")
        ab.discard("")
        if na == nb:
            return ("identyczna nazwa", 1.0)
        if na in ab or nb in aa or (aa & ab):
            return ("wspólny alias", round(max(ratio, 0.85), 2))
        if len(na) >= 4 and len(nb) >= 4 and (na in nb or nb in na):
            return ("część nazwy", round(ratio, 2))
        if ratio >= 0.82:
            return (f"podobna pisownia ({int(ratio * 100)}%)", round(ratio, 2))
        return None

    # --- Strict person-entity rules (shared first name alone is NEVER enough) ---
    toks_a = _normalize_person_tokens(raw_a)
    toks_b = _normalize_person_tokens(raw_b)
    if not toks_a or not toks_b:
        return None
    clean_a = " ".join(toks_a)
    clean_b = " ".join(toks_b)
    aa_mean = _meaningful_person_aliases(toks_a, list(ea[3] or []))
    ab_mean = _meaningful_person_aliases(toks_b, list(eb[3] or []))

    # 1. Exact same normalized name (e.g. 'Bogdan Misiek' vs 'Bogdan Misiek (WA)', or case/diacritic duplicate)
    if clean_a == clean_b:
        lbl = "identyczne imię i nazwisko" if len(toks_a) >= 2 else "identyczna nazwa"
        return (lbl, 1.0)

    # 2. Strong non-first-name alias match (phone/email/multi-word alias)
    strong_a = {x for x in aa_mean if _is_strong_identifier_alias(x)}
    strong_b = {x for x in ab_mean if _is_strong_identifier_alias(x)}
    if (strong_a & strong_b) or (len(toks_a) >= 2 and clean_a in strong_b) or (len(toks_b) >= 2 and clean_b in strong_a):
        return ("wspólny identyfikator / alias", round(max(ratio, 0.90), 2))

    first_a, last_a = toks_a[0], " ".join(toks_a[1:])
    first_b, last_b = toks_b[0], " ".join(toks_b[1:])

    # 3. Both entities have first name + surname
    if last_a and last_b:
        last_ratio = difflib.SequenceMatcher(None, last_a, last_b).ratio()
        first_ratio = difflib.SequenceMatcher(None, first_a, first_b).ratio()
        if last_a == last_b and len(last_a) >= 3:
            # Same surname: require matching/related first name (avoid merging spouses like 'Przemek X' vs 'Marta X'!)
            prefix_related = (
                len(first_a) >= 3
                and len(first_b) >= 3
                and (first_a.startswith(first_b[:3]) or first_b.startswith(first_a[:3]))
            )
            if first_a == first_b:
                return ("identyczne imię i nazwisko", 1.0)
            if first_a in ab_mean or first_b in aa_mean or (prefix_related and first_ratio >= 0.55) or first_ratio >= 0.72:
                return ("to samo nazwisko i pokrewne imię", round(max(ratio, 0.85), 2))
            return None
        # Minor typo in full name + surname (never merge distinct surnames like Kowalska vs Nowak or K. vs P.)
        if len(last_a) >= 5 and len(last_b) >= 5 and last_ratio >= 0.86 and (first_a == first_b or first_ratio >= 0.85):
            return (f"podobna pisownia imienia i nazwiska ({int(ratio * 100)}%)", round(ratio, 2))
        return None

    # 4. Both entities are single-token names (e.g. 'Przemysław' with alias 'Przemek' vs 'Przemek')
    #    NEVER match unrelated single names by fuzzy SequenceMatcher ('Tomek' vs 'Romek', 'Anna' vs 'Hanna')!
    if not last_a and not last_b:
        if clean_a in ab_mean or clean_b in aa_mean or (aa_mean & ab_mean):
            return ("wspólny alias", round(max(ratio, 0.85), 2))
        return None

    # 5. One entity is bare first name (e.g. 'Aleksandra'), the other is full name ('Aleksandra Stańczyk'):
    #    Shared first name alone is NEVER enough! Only suggest if ALSO supported by specific shared KG relations.
    if first_a == first_b and rel_neighbors:
        hh = household_names if household_names is not None else set(_DEFAULT_HOUSEHOLD_NEIGHBORS)
        nb_a = rel_neighbors.get(_fold(raw_a), set()) - hh - {na, nb, first_a}
        nb_b = rel_neighbors.get(_fold(raw_b), set()) - hh - {na, nb, first_b}
        shared = sorted(nb_a & nb_b)
        if shared:
            ctx_preview = ", ".join(shared[:2])
            return (f"wspólne imię i relacje KG ({ctx_preview})", round(max(ratio, 0.80), 2))

    return None


def find_kg_duplicate_entities(
    ents: list[tuple[Any, ...]],
    *,
    ignored_pairs: set[tuple[int, int]] | None = None,
    rel_neighbors: dict[str, set[str]] | None = None,
    household_names: set[str] | None = None,
    limit: int = 30,
) -> list[dict[str, Any]]:
    """Return deduplicated KG entity merge candidates excluding ignored pairs and bare first-name coincidences."""
    ignored = ignored_pairs or set()
    out: list[dict[str, Any]] = []
    for i in range(len(ents)):
        ea = ents[i]
        id_a = int(ea[0])
        for j in range(i + 1, len(ents)):
            eb = ents[j]
            id_b = int(eb[0])
            pair = (id_a, id_b) if id_a < id_b else (id_b, id_a)
            if pair in ignored:
                continue
            hit = classify_kg_duplicate_pair(
                ea,
                eb,
                rel_neighbors=rel_neighbors,
                household_names=household_names,
            )
            if hit is not None:
                reason, score = hit
                out.append(
                    {
                        "reason": reason,
                        "kind": str(ea[1]),
                        "score": round(float(score), 2),
                        "entity_a": {"entity_id": id_a, "name": ea[2], "aliases": list(ea[3] or []), "scope": ea[4]},
                        "entity_b": {"entity_id": id_b, "name": eb[2], "aliases": list(eb[3] or []), "scope": eb[4]},
                    }
                )
            if len(out) >= limit:
                return out
    return out


class AdminExtensions:
    """Power-user backend operations attached to `AlfredAdminContext` as `ctx.ext`."""

    def __init__(self, ctx: Any) -> None:
        self.ctx = ctx
        self._telemetry_cache: tuple[float, dict[str, Any]] | None = None
        self._gw_status_cache: tuple[float, dict[str, Any]] | None = None
        self._sidebar_badges_cache: tuple[float, dict[str, int]] | None = None
        self._archive_backup_lock = threading.Lock()
        self._archive_backup_state: dict[str, Any] = {
            "running": False,
            "action": None,
            "phase": "idle",
            "status": "idle",
            "detail": "",
            "started_at": None,
            "finished_at": None,
            "result": None,
            "error": None,
        }

    # ------------------------------------------------------------------
    # Telemetry Recording Hook (lightweight Redis ring buffer, max 400)
    # ------------------------------------------------------------------

    def record_latency(
        self,
        kind: str,
        *,
        backend: str = "",
        model: str = "",
        ttft_ms: float | None = None,
        total_ms: float | None = None,
        route: str = "",
    ) -> None:
        """Append a lightweight latency sample to Redis (non-fatal if Redis unavailable)."""
        try:
            r = self.ctx.privacy_store._r
            entry = json.dumps(
                {
                    "ts": round(time.time(), 1),
                    "kind": kind,
                    "backend": backend,
                    "model": model,
                    "route": route,
                    "ttft_ms": round(float(ttft_ms), 1) if ttft_ms is not None else None,
                    "total_ms": round(float(total_ms), 1) if total_ms is not None else None,
                },
                ensure_ascii=False,
            )
            r.lpush(LATENCY_TELEMETRY_KEY, entry)
            r.ltrim(LATENCY_TELEMETRY_KEY, 0, 399)
        except Exception:
            pass

    def _fetch_audio_gateway_status(self) -> dict[str, Any]:
        now = time.monotonic()
        if self._gw_status_cache is not None and (now - self._gw_status_cache[0]) < 4.0:
            return self._gw_status_cache[1]
        base = getattr(self.ctx, "audio_gateway_url", "") or ""
        if not base:
            return {"ok": False, "configured": False}
        headers: dict[str, str] = {}
        tok = getattr(self.ctx, "audio_gateway_token", "") or ""
        if tok:
            headers["Authorization"] = f"Bearer {tok}"
        try:
            req = urllib.request.Request(f"{base.rstrip('/')}/health", headers=headers, method="GET")
            with urllib.request.urlopen(req, timeout=0.6) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                out = {"ok": True, "configured": True, **data}
        except Exception as exc:
            out = {"ok": False, "configured": True, "error": str(exc)[:120]}
        self._gw_status_cache = (now, out)
        return out

    # ------------------------------------------------------------------
    # 1. Global Background Jobs Tray + Live Model Slot Telemetry
    # ------------------------------------------------------------------

    def _resolve_sentiment_model_meta(self) -> tuple[str, str]:
        try:
            cfg = self.ctx.get_effective_sentiment_config() if hasattr(self.ctx, "get_effective_sentiment_config") else {}
            llm_scope = str(cfg.get("llm_scope") or "summary_only").strip().lower()
            prim = str(cfg.get("primary_model") or "gemma").strip().lower()
            if llm_scope == "summary_only" or prim == "e5_lexicon":
                return "E5-Large (CPU)", "embedder"
            if prim == "bocian":
                return "Bocian-S-1.01", "bocian"
            if prim in ("qwen", "qwen-flash"):
                return "Qwen3.8-Flash", "qwen-flash"
            if prim == "gemma":
                return "Gemma-4-12B", "gemma"
            return "E5-Large (CPU)", "embedder"
        except Exception:
            return "E5-Large (CPU)", "embedder"

    def get_active_jobs(
        self,
        *,
        llms: dict[str, Any] | None = None,
        recent_limit: int = 20,
        force_slots: bool = False,
    ) -> dict[str, Any]:
        jobs: list[dict[str, Any]] = []
        # Dreaming (manual in admin-ui)
        try:
            with self.ctx._dreaming_lock:
                dj = dict(self.ctx._dreaming_state)
            if dj.get("running"):
                elapsed = (
                    round(max(0.0, time.monotonic() - float(dj["started_mono"])), 1)
                    if dj.get("started_mono")
                    else float(dj.get("elapsed_s") or 0)
                )
                eng = str(dj.get("engine") or "gemma").strip().lower()
                from .dreaming import dreaming_engine_meta  # noqa: PLC0415

                m_lbl, m_key = dreaming_engine_meta(eng)
                if dj.get("model_label"):
                    m_lbl = str(dj["model_label"])
                rng_lbl = str(dj.get("range_label") or "").strip()
                act_lbl = f"Dreaming: {dj.get('action') or 'przetwarzanie'}" + (f" ({rng_lbl})" if rng_lbl else "")
                prog_raw = dj.get("progress") if isinstance(dj.get("progress"), dict) else {}
                prog = compute_progress_metrics(
                    done=prog_raw.get("done"),
                    total=prog_raw.get("total"),
                    elapsed_s=elapsed,
                    rate_per_sec=prog_raw.get("rate_per_sec"),
                )
                raw_phase = str(dj.get("phase") or "").strip()
                is_canc = bool(dj.get("cancel_requested"))
                jobs.append(
                    {
                        "id": str(dj.get("job_id") or "dreaming"),
                        "kind": "dreaming",
                        "label": act_lbl,
                        "detail": f"{raw_phase} ({elapsed} s)" if raw_phase else f"przetwarzanie ({elapsed} s)",
                        "raw_detail": raw_phase,
                        "stage": str(prog_raw.get("stage") or dj.get("action") or "dreaming"),
                        "tab": "memory",
                        "subtab": "dreaming",
                        "severity": "warn",
                        "source": "admin-ui",
                        "model": m_lbl,
                        "model_key": m_key,
                        "done": prog["done"],
                        "total": prog["total"],
                        "unit": str(prog_raw.get("unit") or "paczek"),
                        "progress_pct": prog["progress_pct"],
                        "rate_per_sec": prog["rate_per_sec"],
                        "eta_s": prog["eta_s"],
                        "elapsed_s": elapsed,
                        "started_at": dj.get("started_at"),
                        "status": "cancelling" if is_canc else "running",
                        "cancellable": True,
                        "cancel_requested": is_canc,
                    }
                )
        except Exception:
            pass

        # Backfill czatów (bridges)
        try:
            with self.ctx._backfill_lock:
                bj = dict(self.ctx._backfill_state)
            if bj.get("running"):
                elapsed = (
                    round(max(0.0, time.monotonic() - float(bj["started_mono"])), 1)
                    if bj.get("started_mono")
                    else float(bj.get("elapsed_s") or 0)
                )
                plats = ", ".join(bj.get("platforms") or [])
                prog_raw = bj.get("progress") if isinstance(bj.get("progress"), dict) else {}
                rooms_done = prog_raw.get("room_index")
                rooms_tot = prog_raw.get("rooms_total_candidate")
                msgs_new = prog_raw.get("total_archived_new")
                prog = compute_progress_metrics(
                    done=rooms_done if rooms_tot else msgs_new,
                    total=rooms_tot,
                    elapsed_s=elapsed,
                )
                raw_phase = str(bj.get("phase") or "synchronizacja").strip()
                is_canc_bf = bool(bj.get("cancel_requested"))
                jobs.append(
                    {
                        "id": str(bj.get("job_id") or "backfill"),
                        "kind": "backfill",
                        "label": f"Backfill czatów ({plats or 'all'})",
                        "detail": f"{raw_phase} ({elapsed} s)",
                        "raw_detail": raw_phase,
                        "stage": str(prog_raw.get("current_room") or "synchronizacja"),
                        "tab": "bridges",
                        "subtab": "backfill",
                        "severity": "warn" if is_canc_bf else "blue",
                        "source": "admin-ui",
                        "model": "Matrix / PostgreSQL",
                        "model_key": "cpu",
                        "done": prog["done"],
                        "total": prog["total"],
                        "unit": "czatów" if rooms_tot else "wiad.",
                        "progress_pct": prog["progress_pct"],
                        "rate_per_sec": prog["rate_per_sec"],
                        "eta_s": prog["eta_s"],
                        "extra_rate_label": (
                            f"{round(float(msgs_new) / elapsed, 1)} wiad./s"
                            if (msgs_new and elapsed >= 0.5)
                            else ""
                        ),
                        "elapsed_s": elapsed,
                        "started_at": bj.get("started_at"),
                        "status": "cancelling" if is_canc_bf else "running",
                        "cancellable": True,
                        "cancel_requested": is_canc_bf,
                    }
                )
        except Exception:
            pass

        # Sentiment backfill
        try:
            with self.ctx._sentiment_lock:
                sj = dict(self.ctx._sentiment_state)
            if sj.get("running"):
                elapsed = (
                    round(max(0.0, time.monotonic() - float(sj["started_mono"])), 1)
                    if sj.get("started_mono")
                    else float(sj.get("elapsed_s") or 0)
                )
                sc_lbl = str(sj.get("scope_label") or "").strip()
                m_lbl, m_key = self._resolve_sentiment_model_meta()
                if sj.get("model"):
                    m_lbl = str(sj["model"])
                if sj.get("model_key"):
                    m_key = str(sj["model_key"])
                prog_raw = sj.get("progress") if isinstance(sj.get("progress"), dict) else {}
                ch_tot = prog_raw.get("channels_total")
                ch_done = prog_raw.get("channels_done")
                scored = prog_raw.get("scored")
                if ch_tot:
                    prog = compute_progress_metrics(done=ch_done, total=ch_tot, elapsed_s=elapsed)
                    unit = "kanałów"
                else:
                    prog = compute_progress_metrics(done=scored, total=prog_raw.get("scanned") or None, elapsed_s=elapsed)
                    unit = "wiad."
                raw_phase = str(sj.get("phase") or "analiza").strip()
                is_paused = bool(prog_raw.get("paused_by"))
                is_canc_s = bool(sj.get("cancel_requested"))
                jobs.append(
                    {
                        "id": str(sj.get("job_id") or "sentiment-backfill"),
                        "kind": "sentiment",
                        "label": f"Backfill sentymentu{f': {sc_lbl}' if sc_lbl else ''}",
                        "detail": f"{raw_phase} ({elapsed} s)",
                        "raw_detail": raw_phase,
                        "stage": f"Wstrzymany ({prog_raw.get('paused_by')})" if is_paused else str(prog_raw.get("current_channel") or "analiza"),
                        "tab": "sentiment",
                        "subtab": None,
                        "severity": "warn" if (is_paused or is_canc_s) else "blue",
                        "source": "admin-ui",
                        "model": m_lbl,
                        "model_key": m_key,
                        "done": prog["done"],
                        "total": prog["total"],
                        "unit": unit,
                        "progress_pct": prog["progress_pct"],
                        "rate_per_sec": prog["rate_per_sec"],
                        "eta_s": prog["eta_s"],
                        "extra_rate_label": (
                            f"{round(float(scored) / elapsed, 1)} wiad./s"
                            if (ch_tot and scored and elapsed >= 0.5)
                            else ""
                        ),
                        "elapsed_s": elapsed,
                        "started_at": sj.get("started_at"),
                        "status": "cancelling" if is_canc_s else ("paused" if is_paused else "running"),
                        "cancellable": True,
                        "cancel_requested": is_canc_s,
                    }
                )
        except Exception:
            pass

        # Unified tracked background jobs (admin-ui interactive tasks + cross-container orchestrator scheduler via Redis)
        recent_jobs: list[dict[str, Any]] = []
        seen_ids = {j["id"] for j in jobs}
        tracker = getattr(self.ctx, "jobs", None)
        if tracker is not None:
            try:
                for tj in tracker.list_active():
                    if tj["id"] not in seen_ids:
                        jobs.append(tj)
                        seen_ids.add(tj["id"])
                recent_jobs = tracker.list_recent(limit=max(1, min(50, int(recent_limit or 20))))
            except Exception:
                pass

        # Local admin-ui Pass 2 STT worker queue
        local_stt_cnt = 0
        try:
            local_q = self.ctx._stt_refine_q.qsize() if hasattr(self.ctx, "_stt_refine_q") else 0
            local_busy = bool(getattr(self.ctx, "_stt_refine_busy", False))
            if local_busy or local_q > 0:
                local_stt_cnt = local_q + (1 if local_busy else 0)
                jobs.append(
                    {
                        "id": "stt_pass2_local",
                        "kind": "stt_pass2",
                        "label": f"Pass 2 STT (panel): {local_stt_cnt} w toku",
                        "detail": "Dokładna korekta transkrypcji w tle",
                        "raw_detail": "Dokładna korekta transkrypcji w tle",
                        "stage": "Pass 2 STT",
                        "tab": "chat",
                        "severity": "purple",
                        "source": "admin-ui",
                        "model": "STT Pass 2 (CPU)",
                        "model_key": "stt",
                        "done": 0,
                        "total": local_stt_cnt,
                        "unit": "wypow.",
                        "progress_pct": None,
                        "rate_per_sec": None,
                        "eta_s": None,
                        "status": "running",
                        "cancellable": True,
                    }
                )
        except Exception:
            pass

        # Pass 2 STT queue from AudioGateway
        gw = self._fetch_audio_gateway_status()
        pending_stt = int(gw.get("refine_queue_depth") or gw.get("pending_refinements") or 0)
        if pending_stt > 0:
            jobs.append(
                {
                    "id": "stt_pass2",
                    "kind": "stt_pass2",
                    "label": f"Pass 2 STT (Canary): {pending_stt} w kolejce",
                    "detail": "Dokładna transkrypcja w tle",
                    "raw_detail": "Dokładna transkrypcja w tle",
                    "stage": "AudioGateway Pass 2",
                    "tab": "chat",
                    "severity": "purple",
                    "source": "audio-gateway",
                    "model": "STT Pass 2 (Canary)",
                    "model_key": "stt",
                    "done": 0,
                    "total": pending_stt,
                    "unit": "wypow.",
                    "progress_pct": None,
                    "rate_per_sec": None,
                    "eta_s": None,
                    "status": "running",
                    "cancellable": False,
                }
            )

        # Live LLM slot telemetry (Bocian, Gemma, Qwen-Flash) + virtual Embedder & STT lanes
        llm_models: list[dict[str, Any]] = []
        if hasattr(self.ctx, "probe_llm_slots"):
            try:
                llm_models = self.ctx.probe_llm_slots(llms=llms, force=force_slots)
            except Exception:
                llm_models = []
        if not llm_models and llms:
            for k, lbl, def_s, def_ctx, role in (
                ("bocian", "Bocian-S-1.01", 2, 32768, "Ścieżka krytyczna (Głos / Czat / HA)"),
                ("gemma", "Gemma-4-12B", 1, 16384, "Tło (Dreaming / L2→L3 / Sentyment / Paragony)"),
                ("qwen-flash", "Qwen3.8-Flash", 1, 32768, "Weekly 90 dni (ndz 03:30, on-demand)"),
            ):
                li = llms.get(k) or {}
                is_stopped = li.get("status") == "stopped"
                is_ok = bool(li.get("ok"))
                bsy = int(li.get("slots_processing") or (1 if li.get("busy") else 0))
                tot = max(def_s, bsy + int(li.get("slots_idle") or 0))
                llm_models.append(
                    {
                        "key": k,
                        "name": lbl,
                        "role": role,
                        "numa": SERVICE_NUMA_HINTS.get(k, ""),
                        "kind": "llm",
                        "status": "stopped" if is_stopped else ("processing" if bsy > 0 else ("ok" if is_ok else "offline")),
                        "online": is_ok,
                        "busy": bsy > 0,
                        "slots_total": tot,
                        "slots_busy": bsy,
                        "slots_free": max(0, tot - bsy) if is_ok else 0,
                        "n_ctx": def_ctx,
                        "note": str(li.get("error") or ""),
                        "slots": [
                            {"id": i, "busy": i < bsy, "state": ("processing" if i < bsy else ("idle" if is_ok else "offline")), "n_ctx": def_ctx}
                            for i in range(tot)
                        ],
                    }
                )

        # Ensure every busy LLM slot without an already-tracked job on that model is surfaced clearly
        assigned_keys = {str(j.get("model_key") or "") for j in jobs}
        for m in llm_models:
            mk = str(m.get("key") or "")
            if m.get("busy") and mk not in assigned_keys:
                busy_slots = [s for s in (m.get("slots") or []) if s.get("busy")]
                s0 = busy_slots[0] if busy_slots else {}
                n_dec = int(s0.get("n_decoded") or 0)
                m_tok = s0.get("max_tokens")
                tok_s = s0.get("tok_s") or m.get("tok_s")
                det_parts = [f"sloty: {m.get('slots_busy', 1)}/{m.get('slots_total', 1)}"]
                if n_dec > 0:
                    det_parts.append(f"{n_dec}/{m_tok} tok" if m_tok else f"{n_dec} tok")
                elif s0.get("state") == "prefill":
                    det_parts.append("prefill promptu")
                if tok_s:
                    det_parts.append(f"{tok_s} tok/s")
                jobs.append(
                    {
                        "id": f"llm:{mk}",
                        "kind": "llm_busy",
                        "label": f"{m.get('name', mk)} — wnioskowanie",
                        "detail": " • ".join(det_parts),
                        "raw_detail": " • ".join(det_parts),
                        "stage": str(s0.get("state") or "processing"),
                        "tab": "system",
                        "subtab": "jobs",
                        "severity": "blue",
                        "source": "llm",
                        "model": str(m.get("name") or mk),
                        "model_key": mk,
                        "done": n_dec if n_dec > 0 else None,
                        "total": int(m_tok) if m_tok else None,
                        "unit": "tok" if n_dec > 0 else "",
                        "progress_pct": s0.get("progress_pct"),
                        "rate_per_sec": tok_s,
                        "eta_s": (
                            round(int(s0.get("n_remain")) / float(tok_s), 1)
                            if (tok_s and s0.get("n_remain"))
                            else None
                        ),
                        "status": "running",
                        "cancellable": False,
                    }
                )

        # Active HPS presence override reminder
        ov = self.get_presence_override()
        if ov is not None:
            rem_m = max(1, int(round(ov["remaining_s"] / 60.0)))
            jobs.append(
                {
                    "id": "hps_override",
                    "kind": "presence_override",
                    "label": f"Nadpisanie obecności: {ov['mode']}",
                    "detail": f"pozostało ~{rem_m} min",
                    "raw_detail": f"pozostało ~{rem_m} min",
                    "stage": "HPS override",
                    "tab": "proactive",
                    "subtab": "today",
                    "severity": "warn",
                    "source": "hps",
                    "model": "HPS / Obecność",
                    "model_key": "cpu",
                    "status": "running",
                    "cancellable": True,
                }
            )

        # Add lightweight compute lanes (E5 Embedder + STT Pass 2) so all model assignments are visible
        emb_jobs = [j for j in jobs if j.get("model_key") == "embedder"]
        stt_jobs = [j for j in jobs if j.get("model_key") == "stt"]
        emb_ready = getattr(self.ctx, "embedder", None) is not None
        llm_models.append(
            {
                "key": "embedder",
                "name": "E5-Large (ONNX)",
                "role": "Wektory pgvector / Router / Sentyment (CPU)",
                "numa": "NUMA 0 • CPU ONNX",
                "kind": "compute",
                "status": "processing" if emb_jobs else ("ok" if emb_ready else "offline"),
                "online": emb_ready,
                "busy": bool(emb_jobs),
                "slots_total": 1,
                "slots_busy": 1 if emb_jobs else 0,
                "slots_free": 0 if emb_jobs else (1 if emb_ready else 0),
                "n_ctx": 512,
                "note": "",
                "slots": [{"id": 0, "busy": bool(emb_jobs), "state": ("processing" if emb_jobs else ("idle" if emb_ready else "offline")), "n_ctx": 512}],
            }
        )
        llm_models.append(
            {
                "key": "stt",
                "name": "STT Pass 2 / Biometria",
                "role": "Canary / Whisper (Pass 2) + CAM++",
                "numa": SERVICE_NUMA_HINTS.get("audio-gateway", "Node 0 • AudioGW"),
                "kind": "compute",
                "status": "processing" if stt_jobs else ("ok" if gw.get("ok") else "ok"),
                "online": True,
                "busy": bool(stt_jobs),
                "slots_total": 1,
                "slots_busy": 1 if stt_jobs else 0,
                "slots_free": 0 if stt_jobs else 1,
                "n_ctx": 0,
                "note": f"kolejka: {pending_stt + local_stt_cnt}" if (pending_stt + local_stt_cnt) > 0 else "",
                "slots": [{"id": 0, "busy": bool(stt_jobs), "state": "processing" if stt_jobs else "idle", "n_ctx": 0}],
            }
        )

        # Attach assigned active jobs directly onto each model card
        by_model_key: dict[str, list[dict[str, Any]]] = {}
        for j in jobs:
            mk = str(j.get("model_key") or "cpu")
            by_model_key.setdefault(mk, []).append(
                {
                    "id": j.get("id"),
                    "kind": j.get("kind"),
                    "label": j.get("label"),
                    "source": j.get("source"),
                    "stage": j.get("stage") or "",
                    "raw_detail": j.get("raw_detail") or j.get("detail") or "",
                    "done": j.get("done"),
                    "total": j.get("total"),
                    "unit": j.get("unit") or "",
                    "progress_pct": j.get("progress_pct"),
                    "rate_per_sec": j.get("rate_per_sec"),
                    "eta_s": j.get("eta_s"),
                    "elapsed_s": j.get("elapsed_s"),
                    "status": j.get("status") or "running",
                    "tab": j.get("tab") or "system",
                    "subtab": j.get("subtab") or "",
                }
            )
        for m in llm_models:
            mk = str(m.get("key") or "")
            m["assigned_jobs"] = by_model_key.get(mk, [])

        try:
            prio_dict = get_priority_guard().status().to_dict()
        except Exception:
            prio_dict = {}

        return {
            "count": len(jobs),
            "items": jobs,
            "recent": recent_jobs,
            "models": llm_models,
            "priority": prio_dict,
            "server_ts": time.time(),
        }

    def cancel_job(
        self,
        *,
        job_id: str = "",
        kind: str = "",
        cancel_all: bool = False,
        reason: str = "",
    ) -> dict[str, Any]:
        """Stop/cancel a running background job (local admin-ui worker OR cross-container orchestrator via Redis)."""
        eff_reason = (reason or "Zatrzymano ręcznie z panelu admina").strip()
        jid = str(job_id or "").strip()
        knd = str(kind or "").strip().lower()
        cancelled_ids: list[str] = []
        notes: list[str] = []

        def _cancel_one(one_id: str, one_kind: str) -> None:
            oid = str(one_id or "").strip()
            oknd = str(one_kind or "").strip().lower()
            if not oid and not oknd:
                return
            # 1. Manual Dreaming
            try:
                with self.ctx._dreaming_lock:
                    dj = dict(self.ctx._dreaming_state)
                if dj.get("running") and (oknd == "dreaming" or oid in (str(dj.get("job_id") or ""), "dreaming")):
                    if hasattr(self.ctx, "cancel_dreaming_job"):
                        self.ctx.cancel_dreaming_job()
                    cancelled_ids.append(oid or str(dj.get("job_id") or "dreaming"))
                    notes.append("Wysłano żądanie zatrzymania Dreamingu (ukończone paczki zostaną zachowane)")
                    return
            except Exception:
                pass
            # 2. Manual Chat Backfill
            try:
                with self.ctx._backfill_lock:
                    bj = dict(self.ctx._backfill_state)
                if bj.get("running") and (oknd == "backfill" or oid in (str(bj.get("job_id") or ""), "backfill")):
                    if hasattr(self.ctx, "cancel_backfill_job"):
                        self.ctx.cancel_backfill_job()
                    cancelled_ids.append(oid or str(bj.get("job_id") or "backfill"))
                    notes.append("Wysłano żądanie zatrzymania backfillu czatów")
                    return
            except Exception:
                pass
            # 3. Manual Sentiment Backfill
            try:
                with self.ctx._sentiment_lock:
                    sj = dict(self.ctx._sentiment_state)
                if sj.get("running") and (oknd in ("sentiment", "sentiment_backfill") or oid in (str(sj.get("job_id") or ""), "sentiment-backfill")):
                    if hasattr(self.ctx, "cancel_sentiment_backfill"):
                        self.ctx.cancel_sentiment_backfill()
                    cancelled_ids.append(oid or str(sj.get("job_id") or "sentiment-backfill"))
                    notes.append("Wysłano żądanie zatrzymania analizy sentymentu")
                    return
            except Exception:
                pass
            # 4. HPS Presence Override
            if oid == "hps_override" or oknd == "presence_override":
                try:
                    self.set_presence_override(clear=True)
                    cancelled_ids.append("hps_override")
                    notes.append("Anulowano ręczne nadpisanie obecności (przywrócono Auto HPS)")
                except Exception:
                    pass
                return
            # 5. Local STT Pass 2 queue
            if oid == "stt_pass2_local":
                drained = 0
                q = getattr(self.ctx, "_stt_refine_q", None)
                if q is not None:
                    while True:
                        try:
                            q.get_nowait()
                            q.task_done()
                            drained += 1
                        except Exception:
                            break
                cancelled_ids.append("stt_pass2_local")
                notes.append(f"Wyczyszczono kolejkę Pass 2 STT ({drained} oczekujących)")
                return
            # 6. Any unified BackgroundJobTracker job (local admin-ui OR cross-container orchestrator via Redis!)
            tracker = getattr(self.ctx, "jobs", None)
            if tracker is not None and oid:
                res_t = tracker.request_cancel(oid, reason=eff_reason)
                cancelled_ids.append(oid)
                if res_t.get("cross_container"):
                    notes.append(f"Wysłano sygnał przerwania do orkiestratora ({oid})")
                else:
                    notes.append(f"Wysłano sygnał zatrzymania zadania ({oid})")

        if cancel_all:
            snap = self.get_active_jobs(recent_limit=5)
            for item in snap.get("items") or []:
                if item.get("cancellable", True) is not False:
                    _cancel_one(str(item.get("id") or ""), str(item.get("kind") or ""))
        else:
            if not jid and not knd:
                raise ValueError("Podaj job_id lub ustaw cancel_all=true")
            _cancel_one(jid, knd)

        cached = getattr(self.ctx, "_header_status_cache", None)
        llms_snap = cached[1].get("llms") if cached is not None else None
        return {
            "ok": True,
            "cancelled": bool(cancelled_ids),
            "cancelled_ids": cancelled_ids,
            "message": " • ".join(notes) if notes else "Brak aktywnego zadania do zatrzymania",
            "active_jobs": self.get_active_jobs(llms=llms_snap, recent_limit=20),
        }

    def get_sidebar_badges(self, *, containers: list[dict[str, Any]] | None = None) -> dict[str, int]:
        """Lightweight cached (10s) badge counters for the grouped sidebar navigation."""
        now = time.monotonic()
        if self._sidebar_badges_cache is not None and (now - self._sidebar_badges_cache[0]) < 10.0:
            return dict(self._sidebar_badges_cache[1])

        badges = {
            "proactive": 0,
            "shopping": 0,
            "memory": 0,
            "biometrics": 0,
            "bridges_down": 0,
        }

        if hasattr(self.ctx.pg, "_tx"):
            scope_clause = "" if self.ctx.debug_mode else "AND scope = 'HOUSEHOLD' AND NOT ('SECRET' = ANY(flags))"
            simple_scope = "" if self.ctx.debug_mode else "AND scope = 'HOUSEHOLD'"
            try:
                with self.ctx.pg._tx() as cur:
                    cur.execute(f"SELECT COUNT(*) FROM memory_l3 WHERE confirmed = FALSE {scope_clause}")
                    badges["memory"] = int((cur.fetchone() or (0,))[0] or 0)
                    cur.execute(
                        f"""
                        SELECT COUNT(*) FROM message_digests
                        WHERE (action_today = TRUE OR (status IN ('active', 'snoozed') AND deadline IS NOT NULL))
                          AND status IN ('active', 'snoozed')
                          AND (recurrence <> 'none' OR expires_at IS NULL OR expires_at >= NOW())
                          {simple_scope}
                        """
                    )
                    dig_cnt = int((cur.fetchone() or (0,))[0] or 0)
                    cur.execute(
                        f"""
                        SELECT COUNT(*) FROM proactive_reminders
                        WHERE status IN ('pending', 'prep_sent')
                          AND (snoozed_until IS NULL OR snoozed_until <= NOW())
                          AND due_at >= NOW() - INTERVAL '30 minutes'
                          AND due_at <= NOW() + INTERVAL '24 hours'
                          {simple_scope}
                        """
                    )
                    rem_cnt = int((cur.fetchone() or (0,))[0] or 0)
                    badges["proactive"] = dig_cnt + rem_cnt
                    try:
                        cur.execute(f"SELECT COUNT(*) FROM shopping_items WHERE status = 'open' {simple_scope}")
                        badges["shopping"] = int((cur.fetchone() or (0,))[0] or 0)
                    except Exception:
                        pass
            except Exception:
                pass

        try:
            bio_sum = self.ctx.biometrics_storage_summary() or {}
            badges["biometrics"] = int(bio_sum.get("unknown_clusters") or 0) + int(
                bio_sum.get("unassigned_inbox_clips") or 0
            )
        except Exception:
            pass

        if containers:
            bridge_svcs = {"mautrix-whatsapp", "mautrix-meta", "signal-api"}
            badges["bridges_down"] = sum(
                1
                for c in containers
                if c.get("service") in bridge_svcs
                and (c.get("state") != "running" or c.get("health") == "unhealthy")
            )

        self._sidebar_badges_cache = (now, dict(badges))
        return badges

    # ------------------------------------------------------------------
    # 2. Knowledge Inbox, Manual Permanent L3 Fact & Embedding Backfill
    # ------------------------------------------------------------------

    _EFF_FACT_DATE_SQL = """COALESCE(
        f.fact_date,
        f.source_occurred_at::date,
        (
            SELECT MAX(m.updated_at)::date
            FROM memory_l3_sources s
            JOIN memory_l2 m ON m.session_id = s.l2_session_id
            WHERE s.fact_id = f.fact_id
        ),
        f.created_at::date
    )"""

    def _build_l3_filter_clauses(
        self,
        *,
        include_vaults: bool,
        confirmed: str = "unconfirmed",
        fact_date_from: str = "",
        fact_date_to: str = "",
        scope: str = "",
        category: str = "",
        date_source: str = "",
        min_confidence: float | None = None,
        max_confidence: float | None = None,
        q: str = "",
        fact_ids: list[int] | None = None,
    ) -> tuple[str, list[Any], dict[str, Any]]:
        """Build safe parameterized SQL WHERE clauses for L3 facts (using effective bi-temporal `eff_fact_date`)."""
        clauses: list[str] = []
        params: list[Any] = []
        norm_filters: dict[str, Any] = {}

        if not include_vaults:
            clauses.append("f.scope = 'HOUSEHOLD' AND NOT ('SECRET' = ANY(f.flags))")

        conf_mode = (confirmed or "unconfirmed").strip().lower()
        if conf_mode == "unconfirmed":
            clauses.append("f.confirmed = FALSE")
        elif conf_mode == "confirmed":
            clauses.append("f.confirmed = TRUE")
        norm_filters["confirmed"] = conf_mode

        if fact_ids is not None:
            clean_ids = sorted({int(x) for x in fact_ids if str(x).strip()})
            if not clean_ids:
                clauses.append("FALSE")
            else:
                clauses.append("f.fact_id = ANY(%s)")
                params.append(clean_ids)
            norm_filters["fact_ids_count"] = len(clean_ids)
        else:
            sc_tokens = [x.strip() for x in (scope or "").split(",") if x.strip() and x.strip().lower() != "all"]
            if sc_tokens:
                sc_or: list[str] = []
                valid_exact: list[str] = []
                for sc in sc_tokens:
                    if is_valid_scope_syntax(sc):
                        if sc != "HOUSEHOLD" and not include_vaults:
                            continue
                        valid_exact.append(sc)
                    elif sc == "VAULTS":
                        if include_vaults:
                            sc_or.append("(f.scope LIKE 'PRIVATE:%%' OR 'SECRET' = ANY(f.flags))")
                if valid_exact:
                    sc_or.append("f.scope = ANY(%s)")
                    params.append(valid_exact)
                if sc_or:
                    clauses.append("(" + " OR ".join(sc_or) + ")")
                else:
                    clauses.append("FALSE")
                norm_filters["scope"] = ",".join(sc_tokens)

            cat_tokens = [x.strip().lower() for x in (category or "").split(",") if x.strip() and x.strip().lower() != "all"]
            if cat_tokens:
                clauses.append("LOWER(f.category) = ANY(%s)")
                params.append(cat_tokens)
                norm_filters["category"] = ",".join(cat_tokens)

            ds_tokens = [
                x.strip().lower()
                for x in (date_source or "").split(",")
                if x.strip().lower() in ("semantic", "source", "manual", "created")
            ]
            if ds_tokens:
                clauses.append("LOWER(COALESCE(f.fact_date_source, 'created')) = ANY(%s)")
                params.append(ds_tokens)
                norm_filters["date_source"] = ",".join(ds_tokens)

            df_raw = (fact_date_from or "").strip()[:10]
            if df_raw:
                try:
                    d_from = dt.date.fromisoformat(df_raw)
                    clauses.append(f"({self._EFF_FACT_DATE_SQL}) >= %s")
                    params.append(d_from)
                    norm_filters["fact_date_from"] = d_from.isoformat()
                except ValueError as exc:
                    raise ValueError(f"Nieprawidłowa data początkowa (YYYY-MM-DD): {fact_date_from!r}") from exc

            dt_raw = (fact_date_to or "").strip()[:10]
            if dt_raw:
                try:
                    d_to = dt.date.fromisoformat(dt_raw)
                    clauses.append(f"({self._EFF_FACT_DATE_SQL}) <= %s")
                    params.append(d_to)
                    norm_filters["fact_date_to"] = d_to.isoformat()
                except ValueError as exc:
                    raise ValueError(f"Nieprawidłowa data końcowa (YYYY-MM-DD): {fact_date_to!r}") from exc

            if min_confidence is not None:
                mc = max(0.0, min(1.0, float(min_confidence)))
                clauses.append("f.confidence >= %s")
                params.append(mc)
                norm_filters["min_confidence"] = mc
            if max_confidence is not None:
                xc = max(0.0, min(1.0, float(max_confidence)))
                clauses.append("f.confidence <= %s")
                params.append(xc)
                norm_filters["max_confidence"] = xc

            q_s = (q or "").strip()
            if q_s:
                like = f"%{q_s}%"
                clauses.append("(f.content ILIKE %s OR f.source ILIKE %s OR f.category ILIKE %s)")
                params.extend([like, like, like])
                norm_filters["q"] = q_s

        where_sql = " AND ".join(clauses) if clauses else "TRUE"
        return where_sql, params, norm_filters

    def get_knowledge_inbox(
        self,
        *,
        limit: int = 50,
        fact_date_from: str = "",
        fact_date_to: str = "",
        scope: str = "",
        category: str = "",
        date_source: str = "",
        min_confidence: float | None = None,
        max_confidence: float | None = None,
        q: str = "",
    ) -> dict[str, Any]:
        include_vaults = bool(self.ctx.debug_mode)
        lim = max(5, min(200, int(limit)))
        unconfirmed: list[dict[str, Any]] = []
        conflicts: list[dict[str, Any]] = []
        dup_entities: list[dict[str, Any]] = []
        emb_stats = {"l2_missing": 0, "l2_total": 0, "l3_missing": 0, "l3_total": 0}
        unconfirmed_total_all = 0
        unconfirmed_total_matching = 0
        available_categories: list[str] = []

        if not hasattr(self.ctx.pg, "_tx"):
            return {
                "debug_mode": include_vaults,
                "unconfirmed_l3": [],
                "unconfirmed_total_all": 0,
                "unconfirmed_total_matching": 0,
                "available_categories": [],
                "active_filters": {},
                "potential_conflicts": [],
                "duplicate_entities": [],
                "ignored_duplicate_entities": [],
                "embeddings": emb_stats,
            }

        scope_clause = "" if include_vaults else "AND scope = 'HOUSEHOLD' AND NOT ('SECRET' = ANY(flags))"
        ent_scope_clause = "" if include_vaults else "WHERE scope = 'HOUSEHOLD'"
        where_sql, where_params, norm_filters = self._build_l3_filter_clauses(
            include_vaults=include_vaults,
            confirmed="unconfirmed",
            fact_date_from=fact_date_from,
            fact_date_to=fact_date_to,
            scope=scope,
            category=category,
            date_source=date_source,
            min_confidence=min_confidence,
            max_confidence=max_confidence,
            q=q,
        )

        # Load persisted ignored duplicate pairs outside the main transaction (avoids nested connections)
        ignored_pairs: set[tuple[int, int]] = set()
        ignored_dups: list[dict[str, Any]] = []
        if hasattr(self.ctx.pg, "admin_list_ignored_kg_duplicates"):
            try:
                ignored_dups = list(self.ctx.pg.admin_list_ignored_kg_duplicates(include_vaults=include_vaults) or [])
                for row_ig in ignored_dups:
                    a_id = int(row_ig["entity_a_id"])
                    b_id = int(row_ig["entity_b_id"])
                    ignored_pairs.add((min(a_id, b_id), max(a_id, b_id)))
            except Exception as exc:
                log.debug("Could not load kg_duplicate_ignores: %s", exc)

        with self.ctx.pg._tx() as cur:
            # 1a. Total unconfirmed & distinct categories for dropdown
            cur.execute(f"SELECT COUNT(*) FROM memory_l3 WHERE confirmed = FALSE {scope_clause}")
            unconfirmed_total_all = int((cur.fetchone() or (0,))[0] or 0)
            cur.execute(
                f"SELECT DISTINCT LOWER(category) FROM memory_l3 WHERE confirmed = FALSE {scope_clause} ORDER BY 1"
            )
            available_categories = [str(r[0]) for r in cur.fetchall() if r and r[0]]

            # 1b. Filtered count across ENTIRE DB (not capped by display LIMIT)
            cur.execute(f"SELECT COUNT(*) FROM memory_l3 f WHERE {where_sql}", tuple(where_params))
            unconfirmed_total_matching = int((cur.fetchone() or (0,))[0] or 0)

            # 1c. Filtered unconfirmed L3 candidates (ordered by effective bi-temporal fact date)
            cur.execute(
                f"""
                SELECT f.fact_id, f.scope, f.flags, f.owner_id, f.category, f.content, f.source,
                       f.confidence, f.created_at, (f.embedding IS NOT NULL) AS has_emb,
                       {self._EFF_FACT_DATE_SQL} AS eff_fact_date,
                       f.fact_date_source,
                       f.source_occurred_at
                FROM memory_l3 f
                WHERE {where_sql}
                ORDER BY eff_fact_date DESC, f.created_at DESC
                LIMIT %s
                """,
                tuple(where_params) + (lim,),
            )
            for row in cur.fetchall():
                unconfirmed.append(
                    {
                        "fact_id": int(row[0]),
                        "scope": row[1],
                        "flags": list(row[2] or []),
                        "owner_id": row[3],
                        "category": row[4],
                        "content": row[5],
                        "source": row[6],
                        "confidence": round(float(row[7] or 0), 2),
                        "created_at": _iso_or_none(row[8]),
                        "has_embedding": bool(row[9]),
                        "fact_date": row[10].isoformat() if row[10] else None,
                        "fact_date_source": str(row[11] or "created"),
                        "source_occurred_at": _iso_or_none(row[12]),
                    }
                )

            # 2. Embedding completeness
            cur.execute(
                f"""
                SELECT COUNT(*), COUNT(*) FILTER (WHERE embedding IS NULL)
                FROM memory_l2
                WHERE 1=1 {scope_clause}
                """
            )
            r2 = cur.fetchone() or (0, 0)
            emb_stats["l2_total"] = int(r2[0] or 0)
            emb_stats["l2_missing"] = int(r2[1] or 0)

            cur.execute(
                f"""
                SELECT COUNT(*), COUNT(*) FILTER (WHERE embedding IS NULL)
                FROM memory_l3
                WHERE 1=1 {scope_clause}
                """
            )
            r3 = cur.fetchone() or (0, 0)
            emb_stats["l3_total"] = int(r3[0] or 0)
            emb_stats["l3_missing"] = int(r3[1] or 0)

            # 3. Potential conflicts / near-duplicate L3 facts (same category + owner/scope + shared content words)
            cur.execute(
                f"""
                SELECT fact_id, scope, owner_id, category, content, confirmed, created_at,
                       COALESCE(fact_date, source_occurred_at::date, created_at::date) AS eff_fact_date,
                       fact_date_source, source_occurred_at
                FROM memory_l3
                WHERE 1=1 {scope_clause}
                ORDER BY COALESCE(fact_date, source_occurred_at::date, created_at::date) DESC, created_at DESC
                LIMIT 180
                """
            )
            recent_l3 = cur.fetchall()
            seen_pairs: set[tuple[int, int]] = set()
            for i in range(len(recent_l3)):
                a = recent_l3[i]
                fa_toks = {w for w in re.findall(r"[a-z0-9]{4,}", _fold(a[4]))}
                if len(fa_toks) < 2:
                    continue
                for j in range(i + 1, len(recent_l3)):
                    b = recent_l3[j]
                    if a[3] != b[3] or a[1] != b[1]:
                        continue
                    fb_toks = {w for w in re.findall(r"[a-z0-9]{4,}", _fold(b[4]))}
                    if len(fb_toks) < 2:
                        continue
                    inter = fa_toks & fb_toks
                    union = fa_toks | fb_toks
                    jacc = len(inter) / max(1, len(union))
                    # Detect either near-duplicates (high Jaccard) or negation conflict on same topic
                    neg_a = bool(re.search(r"\b(nie|brak|bez|nigdy)\b", _fold(a[4])))
                    neg_b = bool(re.search(r"\b(nie|brak|bez|nigdy)\b", _fold(b[4])))
                    reason = None
                    if jacc >= 0.45 and (neg_a != neg_b):
                        reason = "sprzeczność (negacja)"
                    elif jacc >= 0.62 and _fold(a[4]) != _fold(b[4]):
                        reason = "prawie duplikat / aktualizacja"
                    if reason:
                        pair = (int(a[0]), int(b[0]))
                        if pair not in seen_pairs:
                            seen_pairs.add(pair)
                            conflicts.append(
                                {
                                    "reason": reason,
                                    "similarity": round(jacc, 2),
                                    "category": a[3],
                                    "scope": a[1],
                                    "fact_a": {
                                        "fact_id": int(a[0]),
                                        "content": a[4],
                                        "confirmed": bool(a[5]),
                                        "created_at": _iso_or_none(a[6]),
                                        "fact_date": a[7].isoformat() if a[7] else None,
                                        "fact_date_source": str(a[8] or "created"),
                                        "source_occurred_at": _iso_or_none(a[9]),
                                    },
                                    "fact_b": {
                                        "fact_id": int(b[0]),
                                        "content": b[4],
                                        "confirmed": bool(b[5]),
                                        "created_at": _iso_or_none(b[6]),
                                        "fact_date": b[7].isoformat() if b[7] else None,
                                        "fact_date_source": str(b[8] or "created"),
                                        "source_occurred_at": _iso_or_none(b[9]),
                                    },
                                }
                            )
                        if len(conflicts) >= 25:
                            break
                if len(conflicts) >= 25:
                    break

            # 4. Potential duplicate KG entities (strict person rules + persistent ignore list)
            # Build per-entity KG relation neighbor sets (for verifying shared non-household context on persons)
            rel_neighbors: dict[str, set[str]] = {}
            try:
                cur.execute(
                    f"""
                    SELECT subject_name, object_name
                    FROM kg_relations
                    {ent_scope_clause}
                    LIMIT 1000
                    """
                )
                for subj_raw, obj_raw in cur.fetchall():
                    sf = _fold(str(subj_raw or ""))
                    of = _fold(str(obj_raw or ""))
                    if sf and of and sf != of:
                        rel_neighbors.setdefault(sf, set()).add(of)
                        rel_neighbors.setdefault(of, set()).add(sf)
            except Exception as exc:
                log.debug("Could not load kg_relations for duplicate context: %s", exc)

            cur.execute(
                f"""
                SELECT entity_id, kind, name, aliases, scope
                FROM kg_entities
                {ent_scope_clause}
                ORDER BY entity_id ASC
                LIMIT 300
                """
            )
            ents = cur.fetchall()
            dup_entities = find_kg_duplicate_entities(
                ents,
                ignored_pairs=ignored_pairs,
                rel_neighbors=rel_neighbors,
                limit=30,
            )

        return {
            "debug_mode": include_vaults,
            "unconfirmed_l3": unconfirmed,
            "unconfirmed_total_all": unconfirmed_total_all,
            "unconfirmed_total_matching": unconfirmed_total_matching,
            "available_categories": available_categories,
            "active_filters": norm_filters,
            "potential_conflicts": conflicts,
            "duplicate_entities": dup_entities,
            "ignored_duplicate_entities": ignored_dups,
            "embeddings": emb_stats,
        }

    def ignore_kg_duplicate(
        self,
        *,
        entity_a_id: int,
        entity_b_id: int,
        reason: str = "",
    ) -> dict[str, Any]:
        if not hasattr(self.ctx.pg, "admin_ignore_kg_duplicate"):
            raise RuntimeError("Baza danych nie obsługuje ignorowania duplikatów KG")
        res = self.ctx.pg.admin_ignore_kg_duplicate(
            entity_a_id=int(entity_a_id),
            entity_b_id=int(entity_b_id),
            reason=str(reason or ""),
            allow_vaults=bool(self.ctx.debug_mode),
        )
        self._sidebar_badges_cache = None
        return res

    def unignore_kg_duplicate(
        self,
        *,
        entity_a_id: int,
        entity_b_id: int,
    ) -> dict[str, Any]:
        if not hasattr(self.ctx.pg, "admin_unignore_kg_duplicate"):
            raise RuntimeError("Baza danych nie obsługuje przywracania duplikatów KG")
        res = self.ctx.pg.admin_unignore_kg_duplicate(
            entity_a_id=int(entity_a_id),
            entity_b_id=int(entity_b_id),
        )
        self._sidebar_badges_cache = None
        return res

    def handle_inbox_fact_action(self, fact_id: int, action: str) -> dict[str, Any]:
        fid = int(fact_id)
        act = (action or "").strip().lower()
        if act not in ("confirm", "delete"):
            raise ValueError("Dozwolone akcje: confirm | delete")
        allow_vaults = bool(self.ctx.debug_mode)
        if act == "delete":
            res = self.ctx.pg.admin_delete_memory_items(
                layer="l3",
                item_ids=[fid],
                allow_vaults=allow_vaults,
            )
            if int(res.get("deleted", 0)) == 0:
                raise ValueError(f"Nie znaleziono faktu L3 #{fid} (lub brak uprawnień w trybie normalnym)")
            self._sidebar_badges_cache = None
            self._invalidate_caches("l3", "kg")
            return {"ok": True, "action": "delete", "fact_id": fid, **res}

        scope_guard = "" if allow_vaults else "AND scope = 'HOUSEHOLD' AND NOT ('SECRET' = ANY(flags))"
        with self.ctx.pg._tx() as cur:
            cur.execute(
                f"UPDATE memory_l3 SET confirmed = TRUE, confidence = GREATEST(confidence, 0.95) WHERE fact_id = %s {scope_guard} RETURNING fact_id",
                (fid,),
            )
            row = cur.fetchone()
        if row is None:
            raise ValueError(f"Nie znaleziono faktu L3 #{fid} (lub brak uprawnień w trybie normalnym)")
        self._sidebar_badges_cache = None
        self._invalidate_caches("l3")
        return {"ok": True, "action": "confirm", "fact_id": fid}

    def bulk_inbox_facts_action(
        self,
        *,
        action: str,
        dry_run: bool = False,
        fact_ids: list[int] | None = None,
        filters: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Bulk-approve (`confirm`) or bulk-reject (`delete`) L3 facts by explicit IDs or rich filters (incl. effective fact date)."""
        act = (action or "").strip().lower()
        if act not in ("confirm", "delete"):
            raise ValueError("Dozwolone akcje masowe: confirm | delete")
        allow_vaults = bool(self.ctx.debug_mode)
        flt = dict(filters or {})

        def _opt_float(key: str) -> float | None:
            raw = flt.get(key)
            if raw is None or str(raw).strip() == "":
                return None
            return float(raw)

        where_sql, where_params, norm_filters = self._build_l3_filter_clauses(
            include_vaults=allow_vaults,
            confirmed=str(flt.get("confirmed") or ("unconfirmed" if fact_ids is None else "all")),
            fact_date_from=str(flt.get("fact_date_from") or ""),
            fact_date_to=str(flt.get("fact_date_to") or ""),
            scope=str(flt.get("scope") or ""),
            category=str(flt.get("category") or ""),
            date_source=str(flt.get("date_source") or ""),
            min_confidence=_opt_float("min_confidence"),
            max_confidence=_opt_float("max_confidence"),
            q=str(flt.get("q") or ""),
            fact_ids=fact_ids,
        )

        with self.ctx.pg._tx() as cur:
            cur.execute(
                f"""
                SELECT f.fact_id, f.scope, f.category, f.confidence, f.content,
                       {self._EFF_FACT_DATE_SQL} AS eff_fact_date,
                       f.fact_date_source
                FROM memory_l3 f
                WHERE {where_sql}
                ORDER BY eff_fact_date DESC, f.created_at DESC
                """,
                tuple(where_params),
            )
            matched = cur.fetchall()
            matched_ids = [int(r[0]) for r in matched]
            scope_bd: dict[str, int] = {}
            cat_bd: dict[str, int] = {}
            dates = [r[5] for r in matched if r[5] is not None]
            for r in matched:
                sc_k = str(r[1] or "HOUSEHOLD")
                scope_bd[sc_k] = scope_bd.get(sc_k, 0) + 1
                ct_k = str(r[2] or "fact")
                cat_bd[ct_k] = cat_bd.get(ct_k, 0) + 1

            sample_facts = [
                {
                    "fact_id": int(r[0]),
                    "scope": str(r[1]),
                    "category": str(r[2]),
                    "confidence": round(float(r[3] or 0.0), 2),
                    "content": str(r[4] or "")[:180],
                    "fact_date": r[5].isoformat() if r[5] else None,
                    "fact_date_source": str(r[6] or "created"),
                }
                for r in matched[:8]
            ]

            if dry_run:
                return {
                    "ok": True,
                    "dry_run": True,
                    "action": act,
                    "matched_count": len(matched_ids),
                    "date_min": min(dates).isoformat() if dates else None,
                    "date_max": max(dates).isoformat() if dates else None,
                    "scope_breakdown": scope_bd,
                    "category_breakdown": cat_bd,
                    "filters": norm_filters,
                    "sample_facts": sample_facts,
                }

            affected = 0
            undo_snap_id: str | None = None
            if matched_ids:
                # Capture automatic pre-destructive Safety Undo snapshot
                try:
                    cur.execute(
                        """
                        SELECT fact_id, scope, flags, known_to, hidden_from, owner_id, category, content, source,
                               confidence, confirmed, created_at, expires_at, fact_date, fact_date_source, source_occurred_at
                        FROM memory_l3 WHERE fact_id = ANY(%s)
                        """,
                        (matched_ids,),
                    )
                    full_rows = [
                        {
                            "fact_id": int(fr[0]),
                            "scope": fr[1],
                            "flags": list(fr[2] or []),
                            "known_to": list(fr[3] or []),
                            "hidden_from": list(fr[4] or []),
                            "owner_id": fr[5],
                            "category": fr[6],
                            "content": fr[7],
                            "source": fr[8],
                            "confidence": float(fr[9] or 1.0),
                            "confirmed": bool(fr[10]),
                            "created_at": _iso_or_none(fr[11]),
                            "expires_at": _iso_or_none(fr[12]),
                            "fact_date": fr[13].isoformat() if fr[13] else None,
                            "fact_date_source": fr[14] or "source",
                            "source_occurred_at": _iso_or_none(fr[15]),
                        }
                        for fr in cur.fetchall()
                    ]
                    if full_rows:
                        undo_snap_id = self.save_safety_snapshot(
                            kind=f"l3_bulk_{act}",
                            label=f"Masowe {'zatwierdzenie' if act == 'confirm' else 'odrzucenie'} {len(full_rows)} faktów L3",
                            payload={"action": act, "facts": full_rows},
                        ).get("snapshot_id")
                except Exception as exc:
                    log.debug("Safety snapshot before bulk L3 skipped: %s", exc)
                if act == "confirm":
                    cur.execute(
                        """
                        UPDATE memory_l3
                        SET confirmed = TRUE, confidence = GREATEST(confidence, 0.95)
                        WHERE fact_id = ANY(%s)
                        """,
                        (matched_ids,),
                    )
                    affected = int(cur.rowcount)
                else:
                    cur.execute("DELETE FROM memory_l3 WHERE fact_id = ANY(%s)", (matched_ids,))
                    affected = int(cur.rowcount)

        self._sidebar_badges_cache = None
        self._invalidate_caches("l3", "kg")
        if hasattr(self.ctx, "_job_tracker") and affected > 0:
            try:
                verb = "Zatwierdzono" if act == "confirm" else "Odrzucono/usunięto"
                self.ctx._job_tracker().record_completed(
                    kind="inbox_bulk_facts",
                    label=f"Masowa akcja L3 ({verb})",
                    detail=f"{verb} {affected} faktów L3",
                    tab="memory",
                    subtab="inbox",
                    status="done",
                )
            except Exception:
                pass

        return {
            "ok": True,
            "dry_run": False,
            "action": act,
            "matched_count": len(matched_ids),
            "affected_count": affected,
            "scope_breakdown": scope_bd,
            "filters": norm_filters,
            "undo_snapshot_id": undo_snap_id,
        }

    def create_permanent_l3_fact(
        self,
        *,
        content: str,
        category: str = "fact",
        scope: str = "HOUSEHOLD",
        owner_id: str = "przemek",
        flags: list[str] | None = None,
        hidden_from: list[str] | None = None,
        known_to: list[str] | None = None,
        source: str = "admin_manual",
        fact_date: str | None = None,
    ) -> dict[str, Any]:
        txt = (content or "").strip()
        if len(txt) < 3:
            raise ValueError("Treść faktu musi mieć co najmniej 3 znaki")
        cat = (category or "fact").strip().lower()
        if cat not in VALID_L3_CATEGORIES:
            cat = "fact"
        sc = (scope or "HOUSEHOLD").strip()
        if not is_valid_scope_syntax(sc):
            raise ValueError(f"Nieprawidłowy zakres scope: {sc!r}")
        owner = (owner_id or get_household_config().primary_adult_id).strip().lower()
        if sc.startswith("PRIVATE:"):
            owner = sc.split(":", 1)[1].strip().lower()
        clean_flags = [f.strip().upper() for f in (flags or []) if f.strip().upper() in VALID_PRIVACY_FLAGS]
        clean_hidden = [x.strip().lower() for x in (hidden_from or []) if x.strip()]
        clean_known = [x.strip().lower() for x in (known_to or []) if x.strip()]

        eff_fact_date, date_source, src_dt = resolve_l3_fact_dates(
            content=txt,
            manual_fact_date=fact_date,
        )

        emb: list[float] | None = None
        if self.ctx.embedder is not None:
            try:
                emb = self.ctx.embedder.embed_passage(txt)
            except Exception as exc:
                log.warning("Manual L3 fact embedding skipped: %s", exc)

        save_kw: dict[str, Any] = {
            "scope": sc,
            "owner_id": owner,
            "category": cat,
            "content": txt,
            "source": source or "admin_manual",
            "flags": clean_flags,
            "hidden_from": clean_hidden,
            "known_to": clean_known,
            "confidence": 1.0,
            "confirmed": True,
            "fact_date": eff_fact_date,
            "fact_date_source": date_source,
            "source_occurred_at": src_dt,
        }
        fn = self.ctx.pg.save_l3_fact_candidate
        try:
            sig = inspect.signature(fn)
            has_varkw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
            if not has_varkw:
                save_kw = {k: v for k, v in save_kw.items() if k in sig.parameters}
        except (TypeError, ValueError):
            pass
        fact_id = fn(**save_kw)
        if emb is not None and hasattr(self.ctx.pg, "set_l3_embedding"):
            try:
                self.ctx.pg.set_l3_embedding(int(fact_id), emb)
            except Exception as exc:
                log.warning("Manual L3 set_l3_embedding failed for #%s: %s", fact_id, exc)
                emb = None
        self._sidebar_badges_cache = None
        self._invalidate_caches("l3", "kg")
        return {
            "ok": True,
            "fact_id": int(fact_id),
            "scope": sc,
            "owner_id": owner,
            "category": cat,
            "content": txt,
            "flags": clean_flags,
            "fact_date": eff_fact_date.isoformat(),
            "fact_date_source": date_source,
            "has_embedding": emb is not None,
        }

    def backfill_missing_embeddings(self, *, limit: int = 50) -> dict[str, Any]:
        if self.ctx.embedder is None:
            raise RuntimeError("Embedder E5 nie jest dostępny w kontenerze admin-ui")
        lim = max(1, min(200, int(limit)))
        allow_vaults = bool(self.ctx.debug_mode)
        scope_clause = "" if allow_vaults else "AND scope = 'HOUSEHOLD' AND NOT ('SECRET' = ANY(flags))"
        l2_updated = 0
        l3_updated = 0
        t0 = time.monotonic()

        trk = getattr(self.ctx, "_job_tracker", None)
        job_cm = (
            trk().track(
                kind="embeddings_backfill",
                label="Generowanie wektorów pgvector (E5)",
                detail=f"L2/L3 bez embeddingu (limit {lim})…",
                tab="memory",
                subtab="inbox",
                severity="blue",
                model="E5-Large (ONNX)",
                model_key="embedder",
                unit="wektorów",
                stage="Wektoryzacja E5",
            )
            if callable(trk)
            else None
        )
        jh = job_cm.__enter__() if job_cm is not None else None
        try:
            with self.ctx.pg._tx() as cur:
                cur.execute(
                    f"""
                    SELECT session_id, active_topic, rolling_summary
                    FROM memory_l2
                    WHERE embedding IS NULL {scope_clause}
                    ORDER BY updated_at DESC
                    LIMIT %s
                    """,
                    (lim,),
                )
                l2_rows = cur.fetchall()

                cur.execute(
                    f"""
                    SELECT fact_id, content
                    FROM memory_l3
                    WHERE embedding IS NULL {scope_clause}
                    ORDER BY created_at DESC
                    LIMIT %s
                    """,
                    (lim,),
                )
                l3_rows = cur.fetchall()

            total_vecs = len(l2_rows) + len(l3_rows)
            if jh is not None:
                jh.update(f"Przeliczam L2: {len(l2_rows)}, L3: {len(l3_rows)}…", done=0, total=total_vecs, unit="wektorów")

            for sid, topic, summary in l2_rows:
                if jh is not None:
                    jh.check_cancelled()
                text = f"{topic or ''} {summary or ''}".strip()
                if not text:
                    continue
                vec = self.ctx.embedder.embed_passage(text[:2000])
                if vec:
                    vec_lit = "[" + ",".join(f"{x:.6f}" for x in vec) + "]"
                    with self.ctx.pg._tx() as cur:
                        cur.execute("UPDATE memory_l2 SET embedding = %s::vector WHERE session_id = %s", (vec_lit, sid))
                    l2_updated += 1
                    if jh is not None and ((l2_updated + l3_updated) % 5 == 0 or (l2_updated + l3_updated) == total_vecs):
                        jh.update(
                            f"L2: {l2_updated}/{len(l2_rows)}, L3: {l3_updated}/{len(l3_rows)}",
                            done=l2_updated + l3_updated,
                            total=total_vecs,
                        )

            for fid, content in l3_rows:
                if jh is not None:
                    jh.check_cancelled()
                if not content:
                    continue
                vec = self.ctx.embedder.embed_passage(str(content)[:1500])
                if vec:
                    vec_lit = "[" + ",".join(f"{x:.6f}" for x in vec) + "]"
                    with self.ctx.pg._tx() as cur:
                        cur.execute("UPDATE memory_l3 SET embedding = %s::vector WHERE fact_id = %s", (vec_lit, fid))
                    l3_updated += 1
                    if jh is not None and ((l2_updated + l3_updated) % 5 == 0 or (l2_updated + l3_updated) == total_vecs):
                        jh.update(
                            f"L2: {l2_updated}/{len(l2_rows)}, L3: {l3_updated}/{len(l3_rows)}",
                            done=l2_updated + l3_updated,
                            total=total_vecs,
                        )

            if jh is not None:
                jh.finish_done = l2_updated + l3_updated
                jh.finish_total = total_vecs or (l2_updated + l3_updated)
                jh.finish_unit = "wektorów"
                jh.finish_detail = f"Zaktualizowano: L2={l2_updated}, L3={l3_updated}"
        except Exception:
            if job_cm is not None:
                job_cm.__exit__(*sys.exc_info())
            raise
        else:
            if job_cm is not None:
                job_cm.__exit__(None, None, None)

        if l2_updated or l3_updated:
            self._invalidate_caches("l2", "l3")

        return {
            "ok": True,
            "l2_updated": l2_updated,
            "l3_updated": l3_updated,
            "elapsed_ms": round((time.monotonic() - t0) * 1000, 1),
        }

    def _invalidate_caches(self, *names: str) -> None:
        hc = getattr(self.ctx, "hot_cache", None)
        if hc is None:
            return
        try:
            for nm in names:
                if hasattr(hc, "invalidate"):
                    hc.invalidate(nm)
        except Exception:
            pass

    # ------------------------------------------------------------------
    # 3. Person / Topic Chronological Timeline
    # ------------------------------------------------------------------

    def get_timeline(self, *, person_id: str = "", query: str = "", limit: int = 80) -> dict[str, Any]:
        pid = (person_id or "").strip().lower()
        q = (query or "").strip()
        lim = max(10, min(200, int(limit)))
        include_vaults = bool(self.ctx.debug_mode)

        terms: list[str] = []
        person_info: dict[str, Any] | None = None
        if pid:
            terms.append(pid)
            prof = self.ctx.hps.registry.get(pid)
            if prof is not None:
                person_info = prof.to_dict() if hasattr(prof, "to_dict") else {"person_id": pid, "display_name": prof.display_name}
                if prof.display_name:
                    terms.append(prof.display_name)
                for a in getattr(prof, "aliases", ()) or ():
                    if a and len(str(a).strip()) >= 3:
                        terms.append(str(a).strip())
        if q:
            terms.append(q)
        # Deduplicate case-insensitively
        uniq_terms: list[str] = []
        seen_t: set[str] = set()
        for t in terms:
            low = t.strip().lower()
            if low and low not in seen_t:
                seen_t.add(low)
                uniq_terms.append(t.strip())

        if not uniq_terms:
            raise ValueError("Podaj person_id lub zapytanie q do osi czasu")

        pats = [f"%{t}%" for t in uniq_terms[:6]]
        scope_clause = "" if include_vaults else "AND scope = 'HOUSEHOLD' AND NOT ('SECRET' = ANY(flags))"
        scope_simple = "" if include_vaults else "AND scope = 'HOUSEHOLD'"
        events: list[dict[str, Any]] = []
        per_src = max(12, lim // 2)

        with self.ctx.pg._tx() as cur:
            # L3 facts (positioned on their original event/source date, with ingestion created_at in meta)
            cur.execute(
                f"""
                SELECT fact_id,
                       COALESCE(fact_date, source_occurred_at::date, created_at::date) AS eff_fact_date,
                       scope, category, content, owner_id, confirmed,
                       fact_date_source, source_occurred_at, created_at
                FROM memory_l3
                WHERE (owner_id = %s OR content ILIKE ANY(%s)) {scope_clause}
                ORDER BY COALESCE(fact_date, source_occurred_at::date, created_at::date) DESC, created_at DESC LIMIT %s
                """,
                (pid or "__none__", pats, per_src),
            )
            for r in cur.fetchall():
                eff_d = r[1]
                date_src = str(r[7] or "created")
                src_dt = r[8]
                # Use full timestamp when the date comes directly from the source conversation on the same day
                if date_src == "source" and src_dt is not None and eff_d is not None and src_dt.date() == eff_d:
                    ev_ts = _iso_or_none(src_dt)
                elif eff_d is not None:
                    ev_ts = eff_d.isoformat()
                else:
                    ev_ts = _iso_or_none(r[9])
                events.append(
                    {
                        "kind": "l3",
                        "id": int(r[0]),
                        "ts": ev_ts,
                        "scope": r[2],
                        "title": f"Fakt L3 ({r[3]})",
                        "text": r[4],
                        "meta": {
                            "owner_id": r[5],
                            "confirmed": bool(r[6]),
                            "fact_date": eff_d.isoformat() if eff_d else None,
                            "fact_date_source": date_src,
                            "source_occurred_at": _iso_or_none(src_dt),
                            "created_at": _iso_or_none(r[9]),
                        },
                    }
                )

            # L2 threads
            cur.execute(
                f"""
                SELECT session_id, updated_at, scope, zone, active_topic, rolling_summary, started_at, created_at
                FROM memory_l2
                WHERE (active_topic ILIKE ANY(%s) OR rolling_summary ILIKE ANY(%s) OR participants::text ILIKE ANY(%s))
                  {scope_clause}
                ORDER BY updated_at DESC LIMIT %s
                """,
                (pats, pats, pats, per_src),
            )
            for r in cur.fetchall():
                events.append(
                    {
                        "kind": "l2",
                        "id": r[0],
                        "ts": _iso_or_none(r[1]),
                        "scope": r[2],
                        "title": f"Wątek L2 [{r[3]}]: {r[4] or r[0]}",
                        "text": str(r[5] or "")[:360],
                        "meta": {
                            "zone": r[3],
                            "started_at": _iso_or_none(r[6]),
                            "created_at": _iso_or_none(r[7]),
                        },
                    }
                )

            # L1 voice utterances
            cur.execute(
                f"""
                SELECT utterance_id, ts, scope, zone, speaker, COALESCE(text_refined, text)
                FROM memory_l1
                WHERE (speaker = %s OR text ILIKE ANY(%s)) {scope_clause}
                ORDER BY ts DESC LIMIT %s
                """,
                (pid or "__none__", pats, per_src),
            )
            for r in cur.fetchall():
                events.append(
                    {
                        "kind": "l1",
                        "id": int(r[0]),
                        "ts": _iso_or_none(r[1]),
                        "scope": r[2],
                        "title": f"Głos L1 ({r[4]} @ {r[3]})",
                        "text": str(r[5] or "")[:300],
                        "meta": {"zone": r[3], "speaker": r[4]},
                    }
                )

            # Archived chat messages
            cur.execute(
                f"""
                SELECT msg_id, sent_at, scope, platform, chat_name, sender_name, content, chat_id, kind, created_at
                FROM messages_archive
                WHERE (sender_person_id = %s OR sender_name ILIKE ANY(%s) OR chat_name ILIKE ANY(%s) OR content ILIKE ANY(%s))
                  {scope_clause}
                ORDER BY sent_at DESC LIMIT %s
                """,
                (pid or "__none__", pats, pats, pats, per_src),
            )
            for r in cur.fetchall():
                events.append(
                    {
                        "kind": "message",
                        "id": int(r[0]),
                        "ts": _iso_or_none(r[1]),
                        "scope": r[2],
                        "title": f"{r[3]} / {r[4]} ({r[5]})",
                        "text": str(r[6] or "")[:320],
                        "meta": {
                            "platform": r[3],
                            "chat_id": r[7],
                            "chat_name": r[4],
                            "msg_kind": r[8],
                            "created_at": _iso_or_none(r[9]),
                        },
                    }
                )

            # Reminders
            cur.execute(
                f"""
                SELECT reminder_id, due_at, scope, title, location, status, recipient_person_id
                FROM proactive_reminders
                WHERE (recipient_person_id = %s OR title ILIKE ANY(%s) OR details ILIKE ANY(%s))
                  {scope_clause}
                ORDER BY due_at DESC LIMIT 20
                """,
                (pid or "__none__", pats, pats),
            )
            for r in cur.fetchall():
                events.append(
                    {
                        "kind": "reminder",
                        "id": int(r[0]),
                        "ts": _iso_or_none(r[1]),
                        "scope": r[2],
                        "title": f"Przypomnienie ({r[5]}): {r[3]}",
                        "text": f"📍 {r[4]}" if r[4] else "Bez lokalizacji",
                        "meta": {"status": r[5], "recipient": r[6]},
                    }
                )

            # KG relations
            cur.execute(
                f"""
                SELECT relation_id, created_at, scope, subject_name, predicate, object_name, confirmed
                FROM kg_relations
                WHERE (subject_name ILIKE ANY(%s) OR object_name ILIKE ANY(%s)) {scope_simple}
                ORDER BY created_at DESC LIMIT 30
                """,
                (pats, pats),
            )
            for r in cur.fetchall():
                events.append(
                    {
                        "kind": "kg",
                        "id": int(r[0]),
                        "ts": _iso_or_none(r[1]),
                        "scope": r[2],
                        "title": "Relacja Grafu Wiedzy",
                        "text": f"{r[3]} → {r[4]} → {r[5]}",
                        "meta": {"confirmed": bool(r[6])},
                    }
                )

        events.sort(key=lambda e: str(e.get("ts") or ""), reverse=True)
        counts: dict[str, int] = {}
        for ev in events:
            counts[ev["kind"]] = counts.get(ev["kind"], 0) + 1

        return {
            "person": person_info,
            "query": q or (person_info.get("display_name") if person_info else pid),
            "terms": uniq_terms,
            "debug_mode": include_vaults,
            "counts": counts,
            "events": events[:lim],
        }

    # ------------------------------------------------------------------
    # 4. Semantic RAG Search Playground (ZERO LLM calls / ZERO Gemini!)
    # ------------------------------------------------------------------

    def rag_playground_search(
        self,
        *,
        question: str,
        speaker: str = "przemek",
        zone: str = "biuro",
        house_mode: str = "SOLO_PRZEMEK",
        channel: str = "public",
        children_present: bool = False,
        remote_audience: bool = False,
        private_mode: bool = False,
        top_k: int = 8,
    ) -> dict[str, Any]:
        q = (question or "").strip()
        if not q:
            raise ValueError("Wpisz zapytanie testowe")
        t0 = time.monotonic()

        hh = get_household_config()
        raw_hm = str(house_mode or "").strip().upper()
        solo_owner = parse_solo_mode_owner(raw_hm)
        try:
            mode_enum = HouseMode(raw_hm)
        except ValueError:
            mode_enum = HouseMode.SOLO if solo_owner else HouseMode.SOLO_PRZEMEK

        sp = (speaker or hh.primary_adult_id).strip().lower()
        present = {solo_owner} if solo_owner else {sp}
        if mode_enum == HouseMode.FAMILY:
            present = set(hh.adult_ids)
        elif mode_enum in (HouseMode.GUESTS, HouseMode.RELATIVES, HouseMode.STRANGERS):
            present = {sp, "guest"}
        if children_present:
            present.update(hh.child_ids or ("child",))

        privacy = PrivacyState(
            mode=mode_enum,
            present_ids=frozenset(present),
            children_present=bool(children_present),
            remote_audience=bool(remote_audience),
            private_mode=bool(private_mode),
            solo_owner_id=solo_owner,
        )
        ch = "private" if str(channel).strip().lower() == "private" else "public"

        bundle = self.ctx.retriever.retrieve(
            question=q,
            zone=zone,
            requester_id=sp,
            channel=ch,
            privacy=privacy,
            cloud_available=bool(self.ctx.gemini.api_key),
            person_registry=self.ctx.hps.registry,
            calendar=self.ctx.proactive_monitor.calendar,
        )
        scrubbed_q, pii_map = self.ctx.scrubber.anonymize(q)

        # Direct pgvector cosine score inspection for L3 and L2 (strictly respecting debug_mode for vault display)
        l3_scored: list[dict[str, Any]] = []
        l2_scored: list[dict[str, Any]] = []
        q_emb = bundle.query_embedding
        if q_emb and hasattr(self.ctx.pg, "_tx"):
            vec_lit = "[" + ",".join(f"{float(x):.6f}" for x in q_emb) + "]"
            lim_k = max(3, min(20, int(top_k)))
            scope_guard = "" if self.ctx.debug_mode else "AND scope = 'HOUSEHOLD' AND NOT ('SECRET' = ANY(flags))"
            with self.ctx.pg._tx() as cur:
                cur.execute(
                    f"""
                    SELECT fact_id, scope, category, content, confirmed,
                           1 - (embedding <=> %s::vector) AS cosine_sim,
                           COALESCE(fact_date, source_occurred_at::date, created_at::date) AS eff_fact_date,
                           fact_date_source, created_at
                    FROM memory_l3
                    WHERE embedding IS NOT NULL {scope_guard}
                    ORDER BY embedding <=> %s::vector ASC
                    LIMIT %s
                    """,
                    (vec_lit, vec_lit, lim_k),
                )
                for r in cur.fetchall():
                    l3_scored.append(
                        {
                            "fact_id": int(r[0]),
                            "scope": r[1],
                            "category": r[2],
                            "content": r[3],
                            "confirmed": bool(r[4]),
                            "cosine_sim": round(float(r[5] or 0.0), 4),
                            "fact_date": r[6].isoformat() if r[6] else None,
                            "fact_date_source": str(r[7] or "created"),
                            "created_at": _iso_or_none(r[8]),
                        }
                    )

                cur.execute(
                    f"""
                    SELECT session_id, scope, zone, active_topic, rolling_summary,
                           1 - (embedding <=> %s::vector) AS cosine_sim,
                           updated_at, created_at
                    FROM memory_l2
                    WHERE embedding IS NOT NULL {scope_guard}
                    ORDER BY embedding <=> %s::vector ASC
                    LIMIT %s
                    """,
                    (vec_lit, vec_lit, lim_k),
                )
                for r in cur.fetchall():
                    l2_scored.append(
                        {
                            "session_id": r[0],
                            "scope": r[1],
                            "zone": r[2],
                            "topic": r[3],
                            "summary_preview": str(r[4] or "")[:240],
                            "cosine_sim": round(float(r[5] or 0.0), 4),
                            "updated_at": _iso_or_none(r[6]),
                            "created_at": _iso_or_none(r[7]),
                        }
                    )

        def _fmt_fact(f: Any) -> dict[str, Any]:
            if isinstance(f, dict):
                return {
                    "fact_id": f.get("fact_id"),
                    "scope": f.get("scope"),
                    "category": f.get("category"),
                    "content": f.get("content") if (self.ctx.debug_mode or f.get("scope") == "HOUSEHOLD") else "[SEJF — ukryty w trybie normalnym]",
                }
            sc = getattr(f, "scope", "HOUSEHOLD")
            return {
                "fact_id": getattr(f, "fact_id", None),
                "scope": sc,
                "category": getattr(f, "category", ""),
                "content": getattr(f, "content", "") if (self.ctx.debug_mode or sc == "HOUSEHOLD") else "[SEJF — ukryty w trybie normalnym]",
            }

        pre = bundle.pre_decision
        return {
            "elapsed_ms": round((time.monotonic() - t0) * 1000, 1),
            "llm_called": False,
            "max_tier_reached": bundle.max_tier_reached,
            "stopped_early": bool(bundle.stopped_early),
            "stop_reason": bundle.stop_reason,
            "allowed_scopes": list(bundle.allowed_scopes),
            "vault_used": bool(bundle.vault_used),
            "vault_withheld": bool(bundle.vault_withheld),
            "router": {
                "target": pre.target.value if pre else None,
                "confidence": round(float(pre.confidence), 3) if pre else 0.0,
                "reason": pre.reason if pre else "",
                "probabilities": {k: round(float(v), 3) for k, v in (pre.probabilities or {}).items()} if pre else {},
            },
            "past_l2_gate": {
                "triggered": bool(bundle.past_l2_decision.triggered) if bundle.past_l2_decision else False,
                "score": round(float(bundle.past_l2_decision.score), 4) if bundle.past_l2_decision else 0.0,
                "reason": bundle.past_l2_decision.reason if bundle.past_l2_decision else "skipped",
            },
            "pii": {
                "scrubbed_query": scrubbed_q,
                "masked_tags": list(pii_map.placeholder_to_original.keys()),
                "changed": scrubbed_q != q,
            },
            "kg_entities": [
                {"entity_id": e.get("entity_id"), "name": e.get("name"), "kind": e.get("kind")}
                for e in (bundle.kg_entities or [])
            ],
            "kg_relations": [
                {"subject": r.get("subject_name") or r.get("subject"), "predicate": r.get("predicate"), "object": r.get("object_name") or r.get("object"), "scope": r.get("scope")}
                for r in (bundle.kg_relations or [])
            ],
            "l3_allowed": [_fmt_fact(f) for f in (bundle.eff_allowed_l3 or [])],
            "l3_withheld": [_fmt_fact(f) for f in (bundle.l3_withheld or [])],
            "l3_vector_top": l3_scored,
            "l2_vector_top": l2_scored,
            "timings_ms": dict(bundle.timings_ms or {}),
        }

    # ------------------------------------------------------------------
    # 5. Newton Hardware Telemetry (CPU/RAM/NUMA + Latencies) & Gemini Quota
    # ------------------------------------------------------------------

    def get_system_telemetry(self) -> dict[str, Any]:
        now = time.monotonic()
        if self._telemetry_cache is not None and (now - self._telemetry_cache[0]) < 5.0:
            return self._telemetry_cache[1]

        containers = self.ctx.docker.list_alfred_containers()
        running = [c for c in containers if c.get("state") == "running"]

        def _fetch_one_stat(c: dict[str, Any]) -> dict[str, Any]:
            name = c["name"]
            svc = c["service"]
            base = {
                "service": svc,
                "name": name,
                "numa_hint": SERVICE_NUMA_HINTS.get(svc, "Node 0"),
                "cpu_pct": None,
                "mem_mib": None,
                "mem_limit_mib": None,
                "mem_pct": None,
            }
            try:
                status, raw = self.ctx.docker._request(
                    "GET",
                    f"/containers/{urllib.parse.quote(name, safe='')}/stats?stream=false&one-shot=true",
                    timeout=2.0,
                )
                if status != 200:
                    return base
                st = json.loads(raw.decode("utf-8"))
                mem_st = st.get("memory_stats") or {}
                usage = int(mem_st.get("usage") or 0)
                cache = int((mem_st.get("stats") or {}).get("inactive_file") or (mem_st.get("stats") or {}).get("cache") or 0)
                rss = max(0, usage - cache)
                limit = int(mem_st.get("limit") or 0)
                base["mem_mib"] = round(rss / (1024 * 1024), 1)
                if limit > 0:
                    base["mem_limit_mib"] = round(limit / (1024 * 1024), 1)
                    base["mem_pct"] = round((rss / limit) * 100.0, 1)

                cpu_st = st.get("cpu_stats") or {}
                pre_st = st.get("precpu_stats") or {}
                cpu_delta = int((cpu_st.get("cpu_usage") or {}).get("total_usage") or 0) - int(
                    (pre_st.get("cpu_usage") or {}).get("total_usage") or 0
                )
                sys_delta = int(cpu_st.get("system_cpu_usage") or 0) - int(pre_st.get("system_cpu_usage") or 0)
                online_cpus = int(cpu_st.get("online_cpus") or len((cpu_st.get("cpu_usage") or {}).get("percpu_usage") or []) or 1)
                if cpu_delta >= 0 and sys_delta > 0:
                    base["cpu_pct"] = round((cpu_delta / sys_delta) * online_cpus * 100.0, 1)
            except Exception:
                pass
            return base

        # Prioritize key services so stats stay snappy
        priority_order = ("bocian", "gemma", "qwen-flash", "audio-gateway", "orchestrator", "admin-ui", "postgres", "redis", "redis-l1", "mautrix-whatsapp", "mautrix-meta", "signal-api")
        selected = [c for c in running if c["service"] in priority_order]
        selected.sort(key=lambda c: priority_order.index(c["service"]) if c["service"] in priority_order else 99)

        container_stats: list[dict[str, Any]] = []
        if selected and self.ctx.docker.available():
            with ThreadPoolExecutor(max_workers=min(8, len(selected))) as pool:
                container_stats = list(pool.map(_fetch_one_stat, selected))

        # 24 h Latency summary from Redis ring buffer
        lat_summary = self._compute_latency_summary()

        # Gemini Free Tier quota usage from egress_log + Redis cooldowns
        gemini_quota = self.get_gemini_quota_status()

        payload = {
            "timestamp": dt.datetime.now().astimezone().isoformat(),
            "containers": container_stats,
            "total_ram_mib": round(sum(float(x.get("mem_mib") or 0.0) for x in container_stats), 1),
            "latencies_24h": lat_summary,
            "gemini_quota": gemini_quota,
        }
        self._telemetry_cache = (now, payload)
        return payload

    def _compute_latency_summary(self) -> dict[str, Any]:
        cutoff = time.time() - 86400.0
        buckets: dict[str, list[float]] = {
            "bocian_ttft": [],
            "bocian_total": [],
            "gemini_ttft": [],
            "gemini_total": [],
            "stt_fast": [],
            "tts": [],
        }
        try:
            raw_items = self.ctx.privacy_store._r.lrange(LATENCY_TELEMETRY_KEY, 0, 399) or []
            for raw in raw_items:
                try:
                    it = json.loads(raw)
                except Exception:
                    continue
                if float(it.get("ts") or 0) < cutoff:
                    continue
                k = str(it.get("kind") or "")
                b = str(it.get("backend") or "").lower()
                if k == "chat":
                    if "bocian" in b:
                        if it.get("ttft_ms") is not None:
                            buckets["bocian_ttft"].append(float(it["ttft_ms"]))
                        if it.get("total_ms") is not None:
                            buckets["bocian_total"].append(float(it["total_ms"]))
                    elif "gemini" in b:
                        if it.get("ttft_ms") is not None:
                            buckets["gemini_ttft"].append(float(it["ttft_ms"]))
                        if it.get("total_ms") is not None:
                            buckets["gemini_total"].append(float(it["total_ms"]))
                elif k == "stt" and it.get("total_ms") is not None:
                    buckets["stt_fast"].append(float(it["total_ms"]))
                elif k == "tts" and it.get("total_ms") is not None:
                    buckets["tts"].append(float(it["total_ms"]))
        except Exception:
            pass

        out: dict[str, Any] = {}
        for name, vals in buckets.items():
            out[name] = {
                "count": len(vals),
                "avg_ms": round(sum(vals) / len(vals), 1) if vals else None,
                "p50_ms": _percentile(vals, 50),
                "p95_ms": _percentile(vals, 95),
            }
        return out

    def get_gemini_quota_status(self) -> dict[str, Any]:
        configured_models: list[str] = []
        for prof in ("voice_fast", "research", "deep_async"):
            for m in self.ctx.gemini_router.profiles.get(prof, ()):
                if m not in configured_models:
                    configured_models.append(m)
        if not configured_models:
            configured_models = ["gemini-3.1-flash-lite", "gemini-3.5-flash-lite", "gemini-3-flash-preview"]

        usage_24h: dict[str, dict[str, int]] = {}
        usage_1m: dict[str, dict[str, int]] = {}
        if hasattr(self.ctx.pg, "_tx"):
            try:
                with self.ctx.pg._tx() as cur:
                    cur.execute(
                        """
                        SELECT model,
                               COUNT(*) FILTER (WHERE NOT blocked) AS ok_cnt,
                               COUNT(*) FILTER (WHERE blocked) AS blk_cnt,
                               COALESCE(SUM(tokens_in + tokens_out), 0) AS toks,
                               COALESCE(SUM(bytes), 0) AS total_bytes
                        FROM egress_log
                        WHERE destination = 'gemini' AND ts >= NOW() - INTERVAL '24 hours'
                        GROUP BY model
                        """
                    )
                    for r in cur.fetchall():
                        usage_24h[str(r[0])] = {
                            "rpd": int(r[1] or 0),
                            "blocked": int(r[2] or 0),
                            "tokens": int(r[3] or 0),
                            "bytes": int(r[4] or 0),
                        }
                    cur.execute(
                        """
                        SELECT model,
                               COUNT(*) FILTER (WHERE NOT blocked) AS rpm_cnt,
                               COALESCE(SUM(tokens_in + tokens_out), 0) AS tpm_cnt
                        FROM egress_log
                        WHERE destination = 'gemini' AND ts >= NOW() - INTERVAL '1 minute'
                        GROUP BY model
                        """
                    )
                    for r in cur.fetchall():
                        usage_1m[str(r[0])] = {"rpm": int(r[1] or 0), "tpm": int(r[2] or 0)}
            except Exception:
                pass

        cooldowns: dict[str, dict[str, Any]] = {}
        try:
            r = self.ctx.privacy_store._r
            for ckey in r.keys("alfred:gemini:cooldown:*"):
                ttl = r.ttl(ckey)
                if ttl and ttl > 0:
                    m = ckey.split("alfred:gemini:cooldown:", 1)[1]
                    cooldowns[m] = {"ttl_s": int(ttl), "reason": r.get(ckey) or ""}
        except Exception:
            pass

        all_models = list(dict.fromkeys([*configured_models, *usage_24h.keys()]))
        rows: list[dict[str, Any]] = []
        for m in all_models:
            lim = GEMINI_FREE_TIER_LIMITS.get(m, {"rpm": 5, "rpd": 20, "tpm": 250_000})
            u24 = usage_24h.get(m, {"rpd": 0, "blocked": 0, "tokens": 0, "bytes": 0})
            u1 = usage_1m.get(m, {"rpm": 0, "tpm": 0})
            rpd_pct = min(100.0, round((u24["rpd"] / max(1, lim["rpd"])) * 100.0, 1))
            rows.append(
                {
                    "model": m,
                    "rpd_used": u24["rpd"],
                    "rpd_limit": lim["rpd"],
                    "rpd_pct": rpd_pct,
                    "rpm_used": u1["rpm"],
                    "rpm_limit": lim["rpm"],
                    "tpm_used": u1["tpm"],
                    "tpm_limit": lim["tpm"],
                    "tokens_24h": u24["tokens"],
                    "bytes_24h": u24["bytes"],
                    "blocked_24h": u24["blocked"],
                    "cooldown": cooldowns.get(m),
                }
            )
        return {"models": rows, "total_calls_24h": sum(r["rpd_used"] for r in rows)}

    # ------------------------------------------------------------------
    # 6. Audio Zones & Satellites Map (Dell Wyse) + Zone Test Announcement
    # ------------------------------------------------------------------

    def get_audio_zones_map(self) -> dict[str, Any]:
        priv_zones = set(self.ctx.privacy_store.list_private_zones())
        gw = self._fetch_audio_gateway_status()
        gw_zones = gw.get("zones") if isinstance(gw.get("zones"), dict) else {}
        gw_nodes = gw.get("nodes") if isinstance(gw.get("nodes"), dict) else {}
        occ = self.ctx._live_occupied_zones()

        last_l1_by_zone: dict[str, dict[str, Any]] = {}
        active_l2_by_zone: dict[str, dict[str, Any]] = {}
        if hasattr(self.ctx.pg, "_tx"):
            try:
                with self.ctx.pg._tx() as cur:
                    cur.execute(
                        """
                        SELECT DISTINCT ON (zone) zone, ts, speaker, node_id, COALESCE(text_refined, text)
                        FROM memory_l1
                        WHERE zone = ANY(%s)
                        ORDER BY zone, ts DESC
                        """,
                        (list(ALL_ZONES),),
                    )
                    for r in cur.fetchall():
                        last_l1_by_zone[str(r[0])] = {
                            "ts": _iso_or_none(r[1]),
                            "speaker": r[2],
                            "node_id": r[3],
                            "text": str(r[4] or "")[:120] if self.ctx.debug_mode else None,
                        }
                    cur.execute(
                        """
                        SELECT DISTINCT ON (zone) zone, session_id, active_topic, updated_at
                        FROM memory_l2
                        WHERE zone = ANY(%s)
                        ORDER BY zone, updated_at DESC
                        """,
                        (list(ALL_ZONES),),
                    )
                    for r in cur.fetchall():
                        active_l2_by_zone[str(r[0])] = {
                            "session_id": r[1],
                            "topic": r[2],
                            "updated_at": _iso_or_none(r[3]),
                        }
            except Exception:
                pass

        zones_out: list[dict[str, Any]] = []
        for z in ALL_ZONES:
            l1_cnt = 0
            try:
                l1_cnt = int(self.ctx.redis_l1._r.llen(f"l1:{z}") or 0)
            except Exception:
                pass
            gz = gw_zones.get(z) if isinstance(gw_zones.get(z), dict) else {}
            matching_nodes = [
                {"node_id": nid, **(info if isinstance(info, dict) else {})}
                for nid, info in gw_nodes.items()
                if isinstance(info, dict) and str(info.get("zone") or "").lower() == z
            ]
            last_l1 = last_l1_by_zone.get(z)
            zones_out.append(
                {
                    "zone": z,
                    "private_mode": z in priv_zones,
                    "present_ids": sorted(occ.get(z, set())),
                    "redis_l1_entries": l1_cnt,
                    "satellites": matching_nodes,
                    "gateway_state": gz,
                    "last_utterance": last_l1,
                    "active_l2": active_l2_by_zone.get(z),
                }
            )
        return {
            "gateway_ok": bool(gw.get("ok")),
            "gateway_info": {
                "stt_fast": gw.get("stt_fast"),
                "stt_accurate": gw.get("stt_accurate"),
                "segments_total": gw.get("segments_total"),
                "wake_events": gw.get("wake_events"),
            },
            "zones": zones_out,
        }

    def announce_test_to_zone(self, zone: str, text: str) -> dict[str, Any]:
        z = (zone or "biuro").strip().lower()
        if z not in ALL_ZONES:
            raise ValueError(f"Nieznana strefa: {z!r}")
        msg = (text or "").strip() or f"Test głośnika Alfreda w strefie {z}. Wszystko działa poprawnie."
        if len(msg) > 400:
            msg = msg[:400]
        t0 = time.monotonic()
        tts = self.ctx.get_tts_backend()
        res = tts.synthesize(msg)
        published = False
        try:
            self.ctx.tts_bus.publish_audio(z, res.pcm16, sample_rate=res.sample_rate)
            published = True
        except Exception as exc:
            log.warning("RedisTtsBus publish failed for %s: %s", z, exc)
        lat_ms = round((time.monotonic() - t0) * 1000, 1)
        self.record_latency("tts", backend=getattr(tts, "model_name", "tts"), total_ms=lat_ms)
        return {
            "ok": True,
            "zone": z,
            "text": msg,
            "published_to_bus": published,
            "latency_ms": lat_ms,
            "sample_rate": res.sample_rate,
            "wav_b64": base64.b64encode(res.to_wav_bytes()).decode("ascii"),
        }

    # ------------------------------------------------------------------
    # 7. 1-Click Router Feedback / Correction from Chat
    # ------------------------------------------------------------------

    def submit_router_feedback(
        self,
        *,
        query: str,
        expected_label: str,
        previous_label: str = "",
    ) -> dict[str, Any]:
        q = (query or "").strip()
        if not q:
            raise ValueError("Zapytanie nie może być puste")
        try:
            target = RouteTarget(str(expected_label or "").strip())
        except ValueError as exc:
            raise ValueError(f"Nieprawidłowa etykieta trasy: {expected_label!r}") from exc

        if hasattr(self.ctx.pg, "save_router_example"):
            self.ctx.pg.save_router_example(q, target.value, source="admin_feedback")
        self.ctx.classifier.learn(q, target, source="admin_feedback")
        if self.ctx.embedder is not None:
            try:
                self.ctx.classifier.attach_embedder(self.ctx.embedder)
            except Exception:
                pass
        # Verify new prediction immediately
        new_dec = self.ctx.classifier.classify(q)
        return {
            "ok": True,
            "query": q,
            "previous_label": previous_label,
            "expected_label": target.value,
            "new_prediction": new_dec.target.value,
            "new_confidence": round(float(new_dec.confidence), 3),
        }

    # ------------------------------------------------------------------
    # 8. HPS Presence Status & Timed Override (TTL in Redis)
    # ------------------------------------------------------------------

    def get_presence_override(self) -> dict[str, Any] | None:
        try:
            r = self.ctx.privacy_store._r
            raw = r.get(HPS_OVERRIDE_REDIS_KEY)
            if not raw:
                return None
            data = json.loads(raw)
            ttl = r.ttl(HPS_OVERRIDE_REDIS_KEY)
            if ttl is not None and ttl <= 0:
                return None
            data["remaining_s"] = int(ttl) if ttl and ttl > 0 else int(data.get("duration_s") or 0)
            return data
        except Exception:
            return None

    def set_presence_override(
        self,
        *,
        mode: str = "",
        duration_minutes: int = 60,
        remote_audience: bool = False,
        private_mode: bool = False,
        children_present: bool = False,
        reason: str = "",
        clear: bool = False,
    ) -> dict[str, Any]:
        r = self.ctx.privacy_store._r
        if clear or not mode:
            r.delete(HPS_OVERRIDE_REDIS_KEY)
            return {"ok": True, "active": False, "override": None}

        try:
            mode_enum = HouseMode(mode.strip().upper())
        except ValueError as exc:
            raise ValueError(f"Nieprawidłowy HouseMode: {mode!r}") from exc
        dur_m = max(1, min(1440, int(duration_minutes or 60)))
        dur_s = dur_m * 60
        now_dt = dt.datetime.now().astimezone()
        exp_dt = now_dt + dt.timedelta(seconds=dur_s)
        payload = {
            "mode": mode_enum.value,
            "remote_audience": bool(remote_audience),
            "private_mode": bool(private_mode),
            "children_present": bool(children_present),
            "reason": (reason or "").strip()[:120],
            "duration_minutes": dur_m,
            "duration_s": dur_s,
            "started_at": now_dt.isoformat(),
            "expires_at": exp_dt.isoformat(),
        }
        r.set(HPS_OVERRIDE_REDIS_KEY, json.dumps(payload, ensure_ascii=False), ex=dur_s)
        payload["remaining_s"] = dur_s
        return {"ok": True, "active": True, "override": payload}

    def get_presence_status(self) -> dict[str, Any]:
        ov = self.get_presence_override()
        live_priv = self.ctx._live_privacy_state_for(None)
        zones = {z: sorted(pids) for z, pids in self.ctx._live_occupied_zones().items()}
        ha_mode = "day"
        try:
            ha_mode = self.ctx.privacy_store.get_house_mode() or "day"
        except Exception:
            pass
        return {
            "house_mode": live_priv.mode.value,
            "present_ids": sorted(live_priv.present_ids),
            "children_present": bool(live_priv.children_present),
            "remote_audience": bool(live_priv.remote_audience),
            "private_mode": bool(live_priv.private_mode),
            "private_zones": sorted(self.ctx.privacy_store.list_private_zones()),
            "ha_house_mode": ha_mode,
            "occupied_zones": zones,
            "override": ov,
        }

    # ------------------------------------------------------------------
    # 9. Audit PII Summary & Interactive Scrubber Tester
    # ------------------------------------------------------------------

    def get_audit_summary(self) -> dict[str, Any]:
        cloud_24h = 0
        cloud_7d = 0
        blocked_7d = 0
        bytes_7d = 0
        ha_7d = 0
        ha_blocked_7d = 0
        by_model: list[dict[str, Any]] = []

        if hasattr(self.ctx.pg, "_tx"):
            try:
                with self.ctx.pg._tx() as cur:
                    cur.execute(
                        """
                        SELECT
                          COUNT(*) FILTER (WHERE ts >= NOW() - INTERVAL '24 hours' AND NOT blocked),
                          COUNT(*) FILTER (WHERE ts >= NOW() - INTERVAL '7 days' AND NOT blocked),
                          COUNT(*) FILTER (WHERE ts >= NOW() - INTERVAL '7 days' AND blocked),
                          COALESCE(SUM(bytes) FILTER (WHERE ts >= NOW() - INTERVAL '7 days'), 0)
                        FROM egress_log
                        """
                    )
                    r = cur.fetchone() or (0, 0, 0, 0)
                    cloud_24h, cloud_7d, blocked_7d, bytes_7d = (int(x or 0) for x in r)

                    cur.execute(
                        """
                        SELECT model, COUNT(*), COALESCE(SUM(bytes), 0), COUNT(*) FILTER (WHERE blocked)
                        FROM egress_log
                        WHERE ts >= NOW() - INTERVAL '7 days'
                        GROUP BY model ORDER BY COUNT(*) DESC
                        """
                    )
                    by_model = [
                        {"model": str(x[0]), "calls": int(x[1]), "bytes": int(x[2] or 0), "blocked": int(x[3] or 0)}
                        for x in cur.fetchall()
                    ]

                    cur.execute(
                        """
                        SELECT COUNT(*), COUNT(*) FILTER (WHERE blocked)
                        FROM actions_log WHERE ts >= NOW() - INTERVAL '7 days'
                        """
                    )
                    ar = cur.fetchone() or (0, 0)
                    ha_7d, ha_blocked_7d = int(ar[0] or 0), int(ar[1] or 0)
            except Exception:
                pass

        # Estimate local turns from telemetry + L1 last 7d
        local_24h = 0
        try:
            lat = self._compute_latency_summary()
            local_24h = int((lat.get("bocian_total") or {}).get("count") or 0)
        except Exception:
            pass
        total_24h = local_24h + cloud_24h
        local_pct = round((local_24h / total_24h) * 100.0, 1) if total_24h > 0 else 100.0

        return {
            "local_turns_24h": local_24h,
            "cloud_calls_24h": cloud_24h,
            "local_pct_24h": local_pct,
            "cloud_calls_7d": cloud_7d,
            "cloud_blocked_7d": blocked_7d,
            "cloud_bytes_7d": bytes_7d,
            "ha_actions_7d": ha_7d,
            "ha_blocked_7d": ha_blocked_7d,
            "by_model_7d": by_model,
        }

    def test_pii_scrubber(self, text: str) -> dict[str, Any]:
        raw = (text or "").strip()
        if not raw:
            raise ValueError("Wpisz przykładowe zdanie do przetestowania maskowania PII")
        t0 = time.monotonic()
        scrubbed, pii_map = self.ctx.scrubber.anonymize(raw)
        items = [
            {"placeholder": ph, "original": orig}
            for ph, orig in pii_map.placeholder_to_original.items()
        ]
        return {
            "original": raw,
            "scrubbed": scrubbed,
            "changed": scrubbed != raw,
            "masked_count": len(items),
            "items": items,
            "latency_ms": round((time.monotonic() - t0) * 1000, 2),
        }

    # ------------------------------------------------------------------
    # 10. One-Click Golden Prompts / Smoke Test Suite (0 Gemini quota!)
    # ------------------------------------------------------------------

    def run_smoke_tests(self) -> dict[str, Any]:
        trk = getattr(self.ctx, "_job_tracker", None)
        if callable(trk):
            with trk().track(
                kind="smoke_tests",
                label="Testy dymne (Golden Prompts)",
                detail="8 sprawdzeń lokalnych (0 Gemini)…",
                tab="system",
                subtab="telemetry",
                severity="blue",
                model="Bocian + Gemma + E5",
                model_key="cpu",
                done=0,
                total=8,
                unit="testów",
                stage="Testy dymne",
            ) as jh:
                out = self._run_smoke_tests_impl(progress_cb=lambda n, tot, title: jh.update(f"{n}/{tot}: {title}", done=n, total=tot))
                jh.finish_done = int(out.get("total") or 8)
                jh.finish_total = int(out.get("total") or 8)
                jh.finish_unit = "testów"
                jh.finish_detail = f"Wynik: {out.get('passed', 0)}/{out.get('total', 0)} OK ({out.get('elapsed_ms', 0)} ms)"
                return out
        return self._run_smoke_tests_impl()

    def _run_smoke_tests_impl(self, *, progress_cb: Any = None) -> dict[str, Any]:
        t_all = time.monotonic()
        checks: list[dict[str, Any]] = []

        def _add(check_id: str, title: str, ok: bool, detail: str, ms: float, *, warn: bool = False) -> None:
            from orchestrator.job_tracker import check_current_job_cancelled  # noqa: PLC0415

            checks.append(
                {
                    "id": check_id,
                    "title": title,
                    "status": "ok" if ok else ("warn" if warn else "fail"),
                    "detail": detail,
                    "latency_ms": round(ms, 1),
                }
            )
            if progress_cb is not None:
                try:
                    progress_cb(len(checks), 8, title)
                except Exception:
                    pass
            check_current_job_cancelled()

        # 1. PostgreSQL + Redis + Redis L1
        t0 = time.monotonic()
        try:
            with self.ctx.pg._tx() as cur:
                cur.execute("SELECT 1")
            r_ok = bool(self.ctx.privacy_store._r.ping())
            rl1_ok = bool(self.ctx.redis_l1._r.ping())
            _add("infra_db", "PostgreSQL + Redis + Redis L1", r_ok and rl1_ok, "PG OK • Redis OK • Redis L1 RAM OK", (time.monotonic() - t0) * 1000)
        except Exception as exc:
            _add("infra_db", "PostgreSQL + Redis + Redis L1", False, str(exc)[:140], (time.monotonic() - t0) * 1000)

        # 2. Local LLMs (Bocian + Gemma) + AudioGateway
        t0 = time.monotonic()
        try:
            containers = self.ctx.docker.list_alfred_containers()
            llms = self.ctx.probe_llms(containers=containers)
            b_ok = bool((llms.get("bocian") or {}).get("ok"))
            g_ok = bool((llms.get("gemma") or {}).get("ok"))
            g_busy = bool((llms.get("gemma") or {}).get("busy"))
            gw = self._fetch_audio_gateway_status()
            gw_ok = bool(gw.get("ok"))
            det = f"Bocian={'OK' if b_ok else 'OFF'} • Gemma={'PRACUJE' if g_busy else ('OK' if g_ok else 'OFF')} • AudioGateway={'OK' if gw_ok else 'OFF'}"
            _add("llms_gw", "Bocian + Gemma + AudioGateway", b_ok and g_ok and gw_ok, det, (time.monotonic() - t0) * 1000, warn=(b_ok and g_ok))
        except Exception as exc:
            _add("llms_gw", "Bocian + Gemma + AudioGateway", False, str(exc)[:140], (time.monotonic() - t0) * 1000)

        # 3. Resident-Only Wake Block (romek / gosc)
        t0 = time.monotonic()
        try:
            r_romek = self.ctx.run_full_flow_chat(question="Włącz światło w salonie", speaker="romek", zone="salon")
            ok = bool(r_romek.get("denied")) and r_romek.get("route") == "WAKE_DENIED"
            _add("wake_guard", "Resident-Only Wake (blokada dziecka/gościa)", ok, f"route={r_romek.get('route')} • denied={r_romek.get('denied')}", (time.monotonic() - t0) * 1000)
        except Exception as exc:
            _add("wake_guard", "Resident-Only Wake (blokada dziecka/gościa)", False, str(exc)[:140], (time.monotonic() - t0) * 1000)

        # 4. Hard Block U19 (Nuki lock / alarm)
        t0 = time.monotonic()
        try:
            lock_blocked = False
            alarm_blocked = False
            lock_msg = ""
            alarm_msg = ""
            try:
                self.ctx.safety.check_ha_call("lock", "unlock", "lock.nuki_drzwi")
            except Exception as exc:
                lock_blocked = True
                lock_msg = str(exc)
            try:
                self.ctx.safety.check_ha_call("alarm_control_panel", "alarm_disarm", "alarm_control_panel.dom")
            except Exception as exc:
                alarm_blocked = True
                alarm_msg = str(exc)
            ok = lock_blocked and alarm_blocked
            _add("u19_hardblock", "SafetyPolicy Hard Block U19 (zamek + alarm)", ok, f"lock={lock_msg[:55]} | alarm={alarm_msg[:55]}", (time.monotonic() - t0) * 1000)
        except Exception as exc:
            _add("u19_hardblock", "SafetyPolicy Hard Block U19 (zamek + alarm)", False, str(exc)[:140], (time.monotonic() - t0) * 1000)

        # 5. Vault isolation (FAMILY/public withholds PRIVATE:przemek; SOLO_PRZEMEK allows it)
        t0 = time.monotonic()
        try:
            test_facts = [
                L3Fact(fact_id=1, scope="HOUSEHOLD", owner_id="przemek", category="fact", content="Wspólny fakt"),
                L3Fact(fact_id=2, scope="PRIVATE:przemek", owner_id="przemek", category="fact", content="Tajny prezent"),
            ]
            fam_priv = PrivacyState(mode=HouseMode.FAMILY, present_ids=frozenset({"przemek", "marta"}))
            solo_priv = PrivacyState(mode=HouseMode.SOLO_PRZEMEK, present_ids=frozenset({"przemek"}))
            fam_ok, fam_note = filter_l3_facts(test_facts, fam_priv, requester_id="przemek", channel="public")
            solo_ok, _ = filter_l3_facts(test_facts, solo_priv, requester_id="przemek", channel="public")
            ok = (len(fam_ok) == 1 and fam_ok[0].fact_id == 1 and bool(fam_note)) and (len(solo_ok) == 2)
            _add("vault_iso", "Izolacja sejfów (FAMILY vs SOLO_PRZEMEK)", ok, f"FAMILY/public={len(fam_ok)}/2 • SOLO_PRZEMEK={len(solo_ok)}/2", (time.monotonic() - t0) * 1000)
        except Exception as exc:
            _add("vault_iso", "Izolacja sejfów (FAMILY vs SOLO_PRZEMEK)", False, str(exc)[:140], (time.monotonic() - t0) * 1000)

        # 6. PII Scrubber
        t0 = time.monotonic()
        try:
            sample = "Mój telefon to +48 601-234-567, email jan.kowalski@example.com, PESEL 44051401359."
            sc, pm = self.ctx.scrubber.anonymize(sample)
            ok = ("601-234-567" not in sc) and ("jan.kowalski@example.com" not in sc) and ("44051401359" not in sc) and len(pm.placeholder_to_original) >= 3
            _add("pii_scrub", "PII Scrubbing (telefon, email, PESEL)", ok, f"zamaskowano {len(pm.placeholder_to_original)} tagów: {', '.join(pm.placeholder_to_original.keys())}", (time.monotonic() - t0) * 1000)
        except Exception as exc:
            _add("pii_scrub", "PII Scrubbing (telefon, email, PESEL)", False, str(exc)[:140], (time.monotonic() - t0) * 1000)

        # 7. Hybrid E5 Query Router sanity (0 Gemini calls)
        t0 = time.monotonic()
        try:
            d_ha = self.ctx.classifier.classify("Włącz światło w salonie")
            d_gen = self.ctx.classifier.classify("Czym różnią się szachy turniejowe od zwykłych?")
            d_priv = self.ctx.classifier.classify("Na co Romek ma uczulenie?")
            ok = d_ha.target == RouteTarget.LOCAL_HA and d_gen.target in (RouteTarget.GEMINI_GENERAL, RouteTarget.GEMINI_WITH_CONTEXT) and d_priv.target == RouteTarget.LOCAL_PRIVATE
            det = f"HA→{d_ha.target.value} ({d_ha.confidence:.2f}) • Ogólne→{d_gen.target.value} ({d_gen.confidence:.2f}) • Domowe→{d_priv.target.value} ({d_priv.confidence:.2f})"
            _add("router_sanity", "Hybrydowy Router E5 (HA / Chmura / Lokalny)", ok, det, (time.monotonic() - t0) * 1000, warn=True)
        except Exception as exc:
            _add("router_sanity", "Hybrydowy Router E5 (HA / Chmura / Lokalny)", False, str(exc)[:140], (time.monotonic() - t0) * 1000)

        # 8. E5 Embedder + Global TTS readiness
        t0 = time.monotonic()
        try:
            emb_dim = len(self.ctx.embedder.embed_query("test")) if self.ctx.embedder is not None else 0
            tts_cfg = self.ctx.get_tts_config()
            ok = emb_dim == 1024 and bool(tts_cfg.get("engine"))
            _add("embed_tts", "Embedder E5 (1024-dim) + Globalny TTS", ok, f"E5={emb_dim}-dim • TTS={tts_cfg.get('engine')}:{tts_cfg.get('voice')} ({tts_cfg.get('speed')}×)", (time.monotonic() - t0) * 1000)
        except Exception as exc:
            _add("embed_tts", "Embedder E5 (1024-dim) + Globalny TTS", False, str(exc)[:140], (time.monotonic() - t0) * 1000)

        passed = sum(1 for c in checks if c["status"] == "ok")
        failed = sum(1 for c in checks if c["status"] == "fail")
        return {
            "timestamp": dt.datetime.now().astimezone().isoformat(),
            "gemini_quota_used": 0,
            "passed": passed,
            "failed": failed,
            "total": len(checks),
            "elapsed_ms": round((time.monotonic() - t_all) * 1000, 1),
            "checks": checks,
        }

    # ------------------------------------------------------------------
    # 11. Proactive Places & iCal Calendar Editor + Morning Briefing
    # ------------------------------------------------------------------

    def get_places_and_calendars(self) -> dict[str, Any]:
        env_map = self.ctx.env_mgr._read_raw_map()
        raw_places = env_map.get("ALFRED_KNOWN_PLACES_TRAVEL", os.environ.get("ALFRED_KNOWN_PLACES_TRAVEL", ""))
        places_dict = parse_known_places_travel(raw_places)
        # Preserve nice display labels when parsing raw CSV
        places_list: list[dict[str, Any]] = []
        for part in (raw_places or "").split(","):
            item = part.strip()
            if "=" not in item:
                continue
            k, v = item.split("=", 1)
            try:
                mins = int(v.strip())
            except ValueError:
                continue
            if k.strip():
                places_list.append({"name": k.strip(), "minutes": max(0, min(360, mins))})
        if not places_list and places_dict:
            places_list = [{"name": k, "minutes": v} for k, v in places_dict.items()]

        raw_cals = env_map.get("ALFRED_CALENDAR_ICS_URLS", os.environ.get("ALFRED_CALENDAR_ICS_URLS", ""))
        cals: list[dict[str, Any]] = []
        for spec in (raw_cals or "").split(","):
            s = spec.strip()
            if not s:
                continue
            url, owner, scope, is_wb = parse_calendar_feed_spec(s)
            cals.append({"raw": s, "url": url, "owner": owner, "scope": scope, "is_work_busy": bool(is_wb)})

        return {
            "known_places": places_list,
            "default_travel_minutes": int(env_map.get("ALFRED_DEFAULT_TRAVEL_MINUTES", os.environ.get("ALFRED_DEFAULT_TRAVEL_MINUTES", "20")) or 20),
            "departure_buffer_minutes": int(env_map.get("ALFRED_DEPARTURE_BUFFER_MINUTES", os.environ.get("ALFRED_DEPARTURE_BUFFER_MINUTES", "10")) or 10),
            "travel_provider": env_map.get("ALFRED_TRAVEL_PROVIDER", os.environ.get("ALFRED_TRAVEL_PROVIDER", "static")) or "static",
            "home_location": env_map.get("ALFRED_HOME_LOCATION", os.environ.get("ALFRED_HOME_LOCATION", "")) or "",
            "calendars": cals,
        }

    def save_known_places(
        self,
        *,
        places: list[dict[str, Any]],
        default_travel_minutes: int | None = None,
        departure_buffer_minutes: int | None = None,
        travel_provider: str | None = None,
        home_location: str | None = None,
    ) -> dict[str, Any]:
        pairs: list[str] = []
        for p in places or []:
            nm = str(p.get("name") or "").replace(",", " ").replace("=", " ").strip()
            if not nm:
                continue
            mins = max(0, min(360, int(p.get("minutes") or 0)))
            pairs.append(f"{nm}={mins}")
        updates: dict[str, str] = {"ALFRED_KNOWN_PLACES_TRAVEL": ",".join(pairs)}
        if default_travel_minutes is not None:
            updates["ALFRED_DEFAULT_TRAVEL_MINUTES"] = str(max(0, min(360, int(default_travel_minutes))))
        if departure_buffer_minutes is not None:
            updates["ALFRED_DEPARTURE_BUFFER_MINUTES"] = str(max(0, min(120, int(departure_buffer_minutes))))
        if travel_provider is not None and travel_provider.strip().lower() in ("static", "auto", "osrm"):
            updates["ALFRED_TRAVEL_PROVIDER"] = travel_provider.strip().lower()
        if home_location is not None:
            updates["ALFRED_HOME_LOCATION"] = str(home_location).strip()

        self.ctx.env_mgr.update(updates)
        for k, v in updates.items():
            os.environ[k] = v
        self.ctx.travel.reload_from_env()
        return {"ok": True, **self.get_places_and_calendars()}

    def save_calendar_feeds(self, *, calendars: list[dict[str, Any]]) -> dict[str, Any]:
        specs: list[str] = []
        for c in calendars or []:
            url = str(c.get("url") or "").strip()
            if not url:
                continue
            if not (url.startswith("http://") or url.startswith("https://")):
                raise ValueError(f"URL kalendarza musi zaczynać się od http:// lub https:// ({url[:40]})")
            owner = str(c.get("owner") or "").strip().lower()
            is_wb = bool(c.get("is_work_busy", False))
            if is_wb:
                specs.append(f"work_busy:{url}")
            elif owner in get_household_config().adult_ids:
                specs.append(f"{owner}:{url}")
            else:
                specs.append(url)
        raw = ",".join(specs)
        self.ctx.env_mgr.update({"ALFRED_CALENDAR_ICS_URLS": raw})
        os.environ["ALFRED_CALENDAR_ICS_URLS"] = raw
        self.ctx.proactive_monitor.calendar.ics_urls = tuple(specs)
        return {"ok": True, **self.get_places_and_calendars()}

    def test_calendar_feed(self, spec: str) -> dict[str, Any]:
        url, owner, scope, is_wb = parse_calendar_feed_spec((spec or "").strip())
        if not url or not (url.startswith("http://") or url.startswith("https://")):
            raise ValueError("Podaj poprawny adres URL pliku .ics (http:// lub https://)")
        t0 = time.monotonic()
        with urllib.request.urlopen(url, timeout=10) as resp:
            raw_text = resp.read(4 * 1024 * 1024).decode("utf-8", errors="replace")
        events = parse_ics_events(raw_text, owner=owner, scope=scope, is_work_busy=is_wb)
        now_naive = dt.datetime.now()
        upcoming = [e for e in events if e.start >= now_naive - dt.timedelta(hours=2)]
        upcoming.sort(key=lambda e: e.start)
        return {
            "ok": True,
            "url": url,
            "owner": owner,
            "scope": scope,
            "is_work_busy": bool(is_wb),
            "total_parsed": len(events),
            "upcoming_count": len(upcoming),
            "latency_ms": round((time.monotonic() - t0) * 1000, 1),
            "preview": [
                {
                    "title": e.summary,
                    "start": e.start.isoformat(),
                    "location": e.location,
                }
                for e in upcoming[:6]
            ],
        }

    def generate_morning_briefing(self, *, speaker: str = "przemek", speak: bool = False) -> dict[str, Any]:
        trk = getattr(self.ctx, "_job_tracker", None)
        if callable(trk):
            with trk().track(
                kind="morning_briefing",
                label="Generowanie porannego briefingu",
                detail="Kalendarz + sprawy z czatów" + (" + synteza TTS" if speak else ""),
                tab="proactive",
                subtab="today",
                severity="blue",
                model="Kalendarz + TTS" if speak else "Kalendarz / PG",
                model_key="cpu",
                stage="Poranny briefing",
            ) as jh:
                out = self._generate_morning_briefing_impl(speaker=speaker, speak=speak)
                jh.finish_detail = f"Spotkań: {out.get('upcoming_count', 0)}, spraw: {out.get('digests_count', 0)}"
                return out
        return self._generate_morning_briefing_impl(speaker=speaker, speak=speak)

    def _generate_morning_briefing_impl(self, *, speaker: str = "", speak: bool = False) -> dict[str, Any]:
        hh = get_household_config()
        sp = (speaker or hh.primary_adult_id).strip().lower()
        try:
            ov = self.ctx.proactive_overview(days=7, force_refresh_calendar=False)
        except TypeError:
            ov = self.ctx.proactive_overview(force_refresh_calendar=False)
        now = dt.datetime.now().astimezone()
        days_pl = ("poniedziałek", "wtorek", "środa", "czwartek", "piątek", "sobota", "niedziela")
        day_name = days_pl[now.weekday()]
        greet_name = ""
        try:
            reg = self.ctx.pg.load_persons() if hasattr(self.ctx.pg, "load_persons") else None
            prof = reg.get(sp) if reg is not None else None
            if prof is not None:
                greet_name = (prof.name_forms or {}).get("W") or prof.display_name or ""
        except Exception:
            pass
        if not greet_name and sp:
            if sp == "przemek":
                greet_name = "Przemku"
            elif sp == "marta":
                greet_name = "Marto"
            else:
                greet_name = hh.display_name(sp)
        greet = f"Dzień dobry{', ' + greet_name if greet_name else ''}! Dziś jest {day_name}, {now.strftime('%d.%m.%Y')}."

        upcoming = ov.get("upcoming") or []
        digests = ov.get("action_digests") or []
        lines: list[str] = [greet]

        today_items = [it for it in upcoming if it.get("day_bucket") == "today" or (not it.get("day_bucket") and str(it.get("start") or "").startswith(now.strftime("%Y-%m-%d")))]
        later_items = [it for it in upcoming if it not in today_items and it.get("day_bucket") != "past"]

        if today_items:
            lines.append(f"Na dzisiaj masz {len(today_items)} spotkań lub przypomnień:")
            for it in today_items[:5]:
                leave = (
                    f" (wyjście o {it['leave_hhmm']}, dojazd {it['travel_minutes']} min)"
                    if (not it.get("all_day") and not it.get("is_online") and (it.get("travel_minutes") or 0) > 0 and it.get("leave_hhmm"))
                    else ""
                )
                loc = f" — {it['location']}" if it.get("location") else ""
                tm = it.get("time_label") or it.get("start_hhmm") or "—"
                lines.append(f"• Dzisiaj, {tm}: {it.get('title')}{loc}{leave}.")
        elif later_items:
            lines.append("Kalendarz na dzisiaj jest pusty.")
        else:
            lines.append("Kalendarz i przypomnienia są na najbliższe dni puste.")

        if later_items:
            lines.append(f"Najbliższe terminy w kolejnych dniach ({len(later_items)}):")
            for it in later_items[:4]:
                loc = f" — {it['location']}" if it.get("location") else ""
                rel = it.get("relative_label") or ""
                dshort = it.get("date_short") or str(it.get("start") or "")[:10]
                tm = it.get("time_label") or it.get("start_hhmm") or "—"
                when_txt = f"{rel} ({dshort}), {tm}" if rel else f"{dshort}, {tm}"
                lines.append(f"• {when_txt}: {it.get('title')}{loc}.")

        if digests:
            lines.append(f"Z komunikatorów masz {len(digests)} aktywnych spraw na dziś:")
            for d in digests[:4]:
                dl = f" (termin: {d['deadline']})" if d.get("deadline") else ""
                lines.append(f"• [{d.get('chat_name')}]: {str(d.get('summary') or '')[:140]}{dl}.")
        else:
            lines.append("Brak pilnych spraw z komunikatorów na dziś.")

        due_rec = ov.get("due_recurring") or []
        if due_rec:
            overdue = [r for r in due_rec if r.get("status") == "overdue"]
            near = [r for r in due_rec if r.get("status") != "overdue"]
            if overdue:
                lines.append(f"Zaległe rachunki stałe ({len(overdue)}):")
                for r in overdue[:3]:
                    amt = (
                        f"{float(r['amount']):.2f} {r.get('currency') or 'PLN'}"
                        if r.get("amount") is not None
                        else "kwota zmienna — podaj kwotę"
                    )
                    lines.append(f"• {r.get('title')} ({amt}, termin {r.get('next_due_date')}).")
            if near:
                lines.append(f"Nadchodzące rachunki stałe ({len(near)}):")
                for r in near[:3]:
                    amt = (
                        f"{float(r['amount']):.2f} {r.get('currency') or 'PLN'}"
                        if r.get("amount") is not None
                        else "kwota zmienna"
                    )
                    lines.append(f"• {r.get('title')} ({amt}, termin {r.get('next_due_date')}).")

        urg_shop = ov.get("urgent_shopping") or []
        if urg_shop:
            names = ", ".join(
                f"{it.get('name')}{' (' + str(it.get('quantity')) + ')' if it.get('quantity') else ''}"
                for it in urg_shop[:5]
            )
            lines.append(f"Pilne zakupy ({len(urg_shop)}): {names}.")

        # Mention any offline bridge
        try:
            br = self.ctx.bridge_monitor.check_all()
            down = [k for k, v in br.items() if (v or {}).get("status") != "ok"]
            if down:
                lines.append(f"Uwaga techniczna: nieaktywne mostki — {', '.join(down)}.")
        except Exception:
            pass

        full_text = "\n".join(lines)
        spoken_text = " ".join(ln.lstrip("• ").strip() for ln in lines)
        out: dict[str, Any] = {
            "text": full_text,
            "spoken_text": spoken_text,
            "upcoming_count": len(upcoming),
            "digests_count": len(digests),
            "due_recurring_count": len(due_rec),
            "urgent_shopping_count": len(urg_shop),
            "generated_at": now.isoformat(),
        }
        if speak:
            t0 = time.monotonic()
            tts = self.ctx.get_tts_backend()
            res = tts.synthesize(spoken_text[:700])
            out["wav_b64"] = base64.b64encode(res.to_wav_bytes()).decode("ascii")
            out["tts_latency_ms"] = round((time.monotonic() - t0) * 1000, 1)
            self.record_latency("tts", backend=getattr(tts, "model_name", "tts"), total_ms=out["tts_latency_ms"])
        return out

    # ------------------------------------------------------------------
    # 12. Chat Thread View (Messenger-style) + Ignore in L2/L3
    # ------------------------------------------------------------------

    def get_chat_thread(
        self,
        *,
        platform: str,
        chat_id: str = "",
        chat_name: str = "",
        limit: int = 100,
    ) -> dict[str, Any]:
        plat = (platform or "").strip().lower()
        cid = (chat_id or "").strip()
        cname = (chat_name or "").strip()
        if not plat or (not cid and not cname):
            raise ValueError("Wymagane platform oraz chat_id lub chat_name")
        lim = max(10, min(250, int(limit)))
        include_vaults = bool(self.ctx.debug_mode)
        scope_guard = "" if include_vaults else "AND scope = 'HOUSEHOLD' AND NOT ('SECRET' = ANY(flags))"

        with self.ctx.pg._tx() as cur:
            if cid:
                cur.execute(
                    f"""
                    SELECT msg_id, sent_at, scope, platform, chat_id, chat_name, is_group,
                           sender_name, sender_id, sender_person_id, owner_user_id,
                           kind, content, (media_url IS NOT NULL) AS has_media,
                           compressed_to_l2, l2_session_id, seen_by_owners
                    FROM messages_archive
                    WHERE platform = %s AND (chat_id = %s OR canonical_chat_id = %s) {scope_guard}
                    ORDER BY sent_at DESC
                    LIMIT %s
                    """,
                    (plat, cid, cid, lim),
                )
            else:
                cur.execute(
                    f"""
                    SELECT msg_id, sent_at, scope, platform, chat_id, chat_name, is_group,
                           sender_name, sender_id, sender_person_id, owner_user_id,
                           kind, content, (media_url IS NOT NULL) AS has_media,
                           compressed_to_l2, l2_session_id, seen_by_owners
                    FROM messages_archive
                    WHERE platform = %s AND chat_name = %s {scope_guard}
                    ORDER BY sent_at DESC
                    LIMIT %s
                    """,
                    (plat, cname, lim),
                )
            rows = list(reversed(cur.fetchall()))

        msgs: list[dict[str, Any]] = []
        title = cname or cid
        scope_val = "HOUSEHOLD"
        is_group = False
        for r in rows:
            title = r[5] or title
            scope_val = r[2] or scope_val
            is_group = bool(r[6])
            l2_sid = r[15]
            ignored = l2_sid == IGNORED_L2_SENTINEL
            msgs.append(
                {
                    "msg_id": int(r[0]),
                    "sent_at": _iso_or_none(r[1]),
                    "scope": r[2],
                    "platform": r[3],
                    "chat_id": r[4],
                    "chat_name": r[5],
                    "sender_name": r[7],
                    "sender_id": r[8],
                    "sender_person_id": r[9],
                    "owner_user_id": r[10],
                    "kind": r[11],
                    "content": r[12],
                    "has_media": bool(r[13]),
                    "compressed_to_l2": bool(r[14]) and not ignored,
                    "l2_session_id": None if ignored else l2_sid,
                    "ignored_for_l2": ignored,
                    "seen_by_owners": list(r[16] or []),
                }
            )
        return {
            "platform": plat,
            "chat_id": cid or (msgs[0]["chat_id"] if msgs else ""),
            "chat_name": title,
            "scope": scope_val,
            "is_group": is_group,
            "count": len(msgs),
            "messages": msgs,
        }

    def set_messages_ignore_l2(self, msg_ids: list[int], *, ignore: bool = True) -> dict[str, Any]:
        clean_ids = [int(x) for x in (msg_ids or []) if str(x).strip().isdigit()]
        if not clean_ids:
            raise ValueError("Podaj przynajmniej jedno msg_id")
        scope_guard = "" if self.ctx.debug_mode else "AND scope = 'HOUSEHOLD' AND NOT ('SECRET' = ANY(flags))"
        with self.ctx.pg._tx() as cur:
            if ignore:
                cur.execute(
                    f"""
                    UPDATE messages_archive
                    SET compressed_to_l2 = TRUE, l2_session_id = %s
                    WHERE msg_id = ANY(%s) {scope_guard}
                    """,
                    (IGNORED_L2_SENTINEL, clean_ids),
                )
            else:
                cur.execute(
                    f"""
                    UPDATE messages_archive
                    SET compressed_to_l2 = FALSE, l2_session_id = NULL
                    WHERE msg_id = ANY(%s) AND l2_session_id = %s {scope_guard}
                    """,
                    (clean_ids, IGNORED_L2_SENTINEL),
                )
            updated = int(cur.rowcount or 0)
        return {"ok": True, "updated": updated, "ignored_for_l2": bool(ignore), "msg_ids": clean_ids}

    # ------------------------------------------------------------------
    # 13. Biometrics Pairwise Similarity Matrix & Sample Outlier Detection
    # ------------------------------------------------------------------

    def _display_name(self, pid: str) -> str:
        try:
            prof = self.ctx.hps.registry.get(pid)
            if prof is not None and getattr(prof, "display_name", ""):
                return str(prof.display_name)
        except Exception:
            pass
        return pid.capitalize()

    def get_biometrics_matrix(self) -> dict[str, Any]:
        sid = self.ctx.get_speaker_identifier()
        if sid is None:
            return {"available": False, "persons": [], "matrix": [], "risky_pairs": [], "outliers": []}

        with sid._lock:
            profs = {pid: list(vec) for pid, vec in sid.profiles.items()}
            thresh = float(sid.threshold)
            margin = float(sid.min_margin)

        pids = sorted(profs.keys())
        persons_meta = [
            {"person_id": pid, "display_name": self._display_name(pid), "samples_count": int(sid.sample_counts.get(pid, 1))}
            for pid in pids
        ]

        matrix: list[dict[str, Any]] = []
        risky_pairs: list[dict[str, Any]] = []
        for i, pa in enumerate(pids):
            row_scores: dict[str, float] = {}
            for j, pb in enumerate(pids):
                sim = 1.0 if i == j else round(float(cosine_similarity(profs[pa], profs[pb])), 4)
                row_scores[pb] = sim
                if j > i and sim >= max(0.45, thresh - 0.08):
                    risky_pairs.append(
                        {
                            "person_a": pa,
                            "name_a": self._display_name(pa),
                            "person_b": pb,
                            "name_b": self._display_name(pb),
                            "similarity": sim,
                            "risk": "high" if sim >= thresh else "medium",
                        }
                    )
            matrix.append({"person_id": pa, "display_name": self._display_name(pa), "scores": row_scores})

        # Per-sample cohesion against person's centroid (STRICT_LOCAL WAVs only)
        sample_cohesion: list[dict[str, Any]] = []
        outliers: list[dict[str, Any]] = []
        sroot = self.ctx._voiceprint_samples_root()
        if sroot is not None and sroot.is_dir():
            for pid in pids:
                pdir = sroot / pid
                if not pdir.is_dir():
                    continue
                meta_map: dict[str, dict[str, Any]] = {}
                mpath = pdir / "meta.json"
                if mpath.is_file():
                    try:
                        raw_m = json.loads(mpath.read_text(encoding="utf-8"))
                        if isinstance(raw_m, list):
                            for it in raw_m:
                                if isinstance(it, dict) and it.get("sample_id"):
                                    meta_map[str(it["sample_id"])] = it
                    except Exception:
                        pass
                centroid = profs[pid]
                for wf in sorted(pdir.glob("*.wav")):
                    sample_id = wf.stem
                    try:
                        pcm = _read_wav_pcm16(wf)
                        if len(pcm) < 640:
                            continue
                        vec = sid.extractor(pcm)
                        if not vec:
                            continue
                        sim = round(float(cosine_similarity(vec, centroid)), 4)
                        m_info = meta_map.get(sample_id, {})
                        entry = {
                            "person_id": pid,
                            "display_name": self._display_name(pid),
                            "sample_id": sample_id,
                            "label": str(m_info.get("label") or ""),
                            "source": str(m_info.get("source") or "mic"),
                            "duration_ms": int(m_info.get("duration_ms") or round(len(pcm) / 32.0)),
                            "cohesion": sim,
                            "is_outlier": sim < 0.65,
                        }
                        sample_cohesion.append(entry)
                        if sim < 0.65:
                            outliers.append(entry)
                    except Exception:
                        continue

        outliers.sort(key=lambda x: x["cohesion"])
        sample_cohesion.sort(key=lambda x: (x["person_id"], x["cohesion"]))
        return {
            "available": True,
            "threshold": thresh,
            "min_margin": margin,
            "persons": persons_meta,
            "matrix": matrix,
            "risky_pairs": risky_pairs,
            "outliers": outliers,
            "samples": sample_cohesion,
        }

    # ------------------------------------------------------------------
    # 14. Bulk Smart Contact & Osoba# Match Suggestions
    # ------------------------------------------------------------------

    def get_person_match_suggestions(self, *, limit: int = 40) -> dict[str, Any]:
        persons = self.ctx.pg.list_persons_with_stats() if hasattr(self.ctx.pg, "list_persons_with_stats") else []
        unmapped = (
            self.ctx.pg.discover_bridge_contacts(only_unmapped=True, limit=120)
            if hasattr(self.ctx.pg, "discover_bridge_contacts")
            else []
        )
        suggestions: list[dict[str, Any]] = []

        for c in unmapped:
            c_name = _fold(str(c.get("display_name") or ""))
            c_phone = _digits(str(c.get("phone") or c.get("sender_id") or ""))
            best_score = 0.0
            best_person: dict[str, Any] | None = None
            best_reason = ""

            for p in persons:
                score = 0.0
                reason = ""
                # Phone tail match (last 9 digits)
                p_phones = [_digits(str(p.get("phone_number") or ""))] + [_digits(str(x)) for x in (p.get("phone_numbers") or [])]
                if len(c_phone) >= 9 and any(len(pp) >= 9 and pp[-9:] == c_phone[-9:] for pp in p_phones):
                    score = 0.99
                    reason = "zgodny numer telefonu"
                else:
                    candidates = [
                        _fold(str(p.get("display_name") or "")),
                        _fold(str(p.get("person_id") or "")),
                        *[_fold(str(a)) for a in (p.get("aliases") or [])],
                        *[_fold(str(m)) for m in (p.get("messenger_names") or [])],
                    ]
                    candidates = [x for x in candidates if len(x) >= 3]
                    if c_name and candidates:
                        for cand in candidates:
                            if c_name == cand:
                                score = max(score, 0.95)
                                reason = f"identyczna nazwa ({cand})"
                            elif cand in c_name or c_name in cand:
                                score = max(score, 0.82)
                                reason = f"zawiera nazwę ({cand})"
                            else:
                                r = difflib.SequenceMatcher(None, c_name, cand).ratio()
                                if r > score:
                                    score = r
                                    reason = f"podobieństwo nazwy ({int(r * 100)}%)"
                if score > best_score:
                    best_score = score
                    best_person = p
                    best_reason = reason

            if best_person is not None and best_score >= 0.62:
                suggestions.append(
                    {
                        "platform": c.get("platform"),
                        "sender_id": c.get("sender_id"),
                        "contact_name": c.get("display_name"),
                        "phone": c.get("phone"),
                        "messages_count": int(c.get("messages_count") or 0),
                        "suggested_person_id": best_person["person_id"],
                        "suggested_display_name": best_person["display_name"],
                        "confidence": round(best_score, 2),
                        "reason": best_reason,
                    }
                )

        suggestions.sort(key=lambda x: (-x["confidence"], -x["messages_count"]))
        cstore = self.ctx._get_unknown_cluster_store()
        clusters = cstore.list_clusters() if cstore is not None else []
        return {
            "unmapped_contacts_total": len(unmapped),
            "suggestions": suggestions[: max(5, min(100, int(limit)))],
            "unknown_clusters_count": len(clusters),
            "unknown_clusters": [
                {
                    "cluster_id": cl.get("cluster_id"),
                    "display_name": cl.get("display_name"),
                    "utterance_count": cl.get("utterance_count", 1),
                    "samples_count": cl.get("samples_count", 0),
                    "last_text": cl.get("last_text", ""),
                }
                for cl in clusters[:15]
            ],
        }

    # ------------------------------------------------------------------
    # 15. Backup & Restore (Safe Snapshot JSON + Streaming PG Dump)
    # ------------------------------------------------------------------

    def get_backup_status(self) -> dict[str, Any]:
        db_bytes = 0
        counts: dict[str, int] = {}
        if hasattr(self.ctx.pg, "_tx"):
            try:
                with self.ctx.pg._tx() as cur:
                    cur.execute("SELECT pg_database_size(current_database())")
                    db_bytes = int((cur.fetchone() or (0,))[0] or 0)
                    for tbl in ("persons", "chat_scope_overrides", "memory_l1", "memory_l2", "memory_l3", "kg_entities", "messages_archive", "proactive_reminders"):
                        cur.execute(f"SELECT COUNT(*) FROM {tbl}")
                        counts[tbl] = int((cur.fetchone() or (0,))[0] or 0)
            except Exception:
                pass
        bio_sum = self.ctx.biometrics_storage_summary()
        assets_sum = self.ctx.asset_store.summary() if hasattr(self.ctx, "asset_store") else {"total_files": 0, "total_bytes": 0, "total_mib": 0.0}
        host_archives = list_host_archives()
        return {
            "timestamp": dt.datetime.now().astimezone().isoformat(),
            "postgres_size_bytes": db_bytes,
            "postgres_size_mib": round(db_bytes / (1024 * 1024), 2),
            "counts": counts,
            "voiceprints_size_bytes": int(bio_sum.get("size_bytes") or 0),
            "voiceprints_samples": int(bio_sum.get("wav_samples") or 0),
            "assets_size_bytes": int(assets_sum.get("total_bytes") or 0),
            "assets_size_mib": float(assets_sum.get("total_mib") or 0.0),
            "assets_files": int(assets_sum.get("total_files") or 0),
            "host_archives_count": len(host_archives),
            "host_archives_bytes": sum(int(a.get("size_bytes") or 0) for a in host_archives),
            "secrets_excluded_from_json_export": True,
        }

    def export_config_snapshot(self) -> dict[str, Any]:
        """Export a clean, secret-free JSON snapshot of persons, chat_scope_overrides, and non-secret .env settings."""
        persons = self.ctx.pg.list_persons_with_stats() if hasattr(self.ctx.pg, "list_persons_with_stats") else []
        clean_persons: list[dict[str, Any]] = []
        for p in persons:
            clean_persons.append(
                {
                    k: p.get(k)
                    for k in (
                        "person_id",
                        "display_name",
                        "relation",
                        "voice_access",
                        "grammatical_gender",
                        "address_form",
                        "greet_by_name",
                        "name_forms",
                        "phone_number",
                        "phone_numbers",
                        "signal_id",
                        "whatsapp_ids",
                        "messenger_ids",
                        "messenger_names",
                        "aliases",
                        "notify_service",
                        "notes",
                    )
                }
            )

        overrides: list[dict[str, Any]] = []
        if hasattr(self.ctx.pg, "_tx"):
            try:
                with self.ctx.pg._tx() as cur:
                    cur.execute("SELECT platform, chat_id, scope FROM chat_scope_overrides ORDER BY platform, chat_id")
                    overrides = [{"platform": r[0], "chat_id": r[1], "scope": r[2]} for r in cur.fetchall()]
            except Exception:
                pass

        # Export ONLY non-secret, editable config keys from CONFIG_SCHEMA (NEVER API keys / tokens!)
        from orchestrator.admin_server import CONFIG_SCHEMA  # noqa: PLC0415

        env_map = self.ctx.env_mgr._read_raw_map()
        safe_config: dict[str, str] = {}
        for item in CONFIG_SCHEMA:
            if item.get("secret") or not item.get("editable"):
                continue
            k = item["key"]
            if k in env_map and env_map[k] != "":
                safe_config[k] = env_map[k]

        ignored_chats: list[dict[str, Any]] = []
        if hasattr(self.ctx.pg, "list_ignored_chats"):
            try:
                ignored_chats = self.ctx.pg.list_ignored_chats()
            except Exception:
                pass

        sentiment_learning: list[dict[str, Any]] = []
        if hasattr(self.ctx.pg, "list_sentiment_training_examples"):
            try:
                raw_sl = self.ctx.pg.list_sentiment_training_examples(limit=500).get("items") or []
                sentiment_learning = [
                    {
                        k: x.get(k)
                        for k in ("text_sample", "label", "score", "emotions", "category", "source", "source_ref", "note")
                    }
                    for x in raw_sl
                ]
            except Exception:
                pass

        calendar_sources_safe: list[dict[str, Any]] = []
        if hasattr(self.ctx.pg, "list_calendar_sources"):
            try:
                for cs in self.ctx.pg.list_calendar_sources(enabled_only=False, include_vaults=True):
                    calendar_sources_safe.append(
                        {
                            k: cs.get(k)
                            for k in (
                                "name",
                                "source_type",
                                "category",
                                "owner_id",
                                "scope",
                                "access_mode",
                                "is_work_busy",
                                "is_default_write",
                                "enabled",
                                "color",
                                "ics_url",
                                "google_calendar_id",
                                "timezone",
                            )
                        }
                    )
            except Exception:
                pass

        return {
            "schema": "alfred-config-snapshot-v1",
            "exported_at": dt.datetime.now().astimezone().isoformat(),
            "secrets_included": False,
            "persons": clean_persons,
            "chat_scope_overrides": overrides,
            "ignored_chats": ignored_chats,
            "sentiment_training_examples": sentiment_learning,
            "calendar_sources": calendar_sources_safe,
            "config": safe_config,
        }

    def import_config_snapshot(
        self,
        snapshot: dict[str, Any],
        *,
        dry_run: bool = True,
        import_persons: bool = True,
        import_overrides: bool = True,
        import_config: bool = True,
    ) -> dict[str, Any]:
        if not isinstance(snapshot, dict) or snapshot.get("schema") != "alfred-config-snapshot-v1":
            raise ValueError("Nieprawidłowy plik snapshotu (oczekiwano schema: alfred-config-snapshot-v1)")

        persons_in = snapshot.get("persons") if isinstance(snapshot.get("persons"), list) else []
        overrides_in = snapshot.get("chat_scope_overrides") if isinstance(snapshot.get("chat_scope_overrides"), list) else []
        sent_learn_in = snapshot.get("sentiment_training_examples") if isinstance(snapshot.get("sentiment_training_examples"), list) else []
        cfg_in = snapshot.get("config") if isinstance(snapshot.get("config"), dict) else {}

        from orchestrator.admin_server import CONFIG_SCHEMA  # noqa: PLC0415

        allowed_cfg_keys = {item["key"] for item in CONFIG_SCHEMA if not item.get("secret") and item.get("editable")}
        safe_cfg_updates = {str(k): str(v) for k, v in cfg_in.items() if str(k) in allowed_cfg_keys}

        if dry_run:
            return {
                "ok": True,
                "dry_run": True,
                "persons_count": len(persons_in) if import_persons else 0,
                "overrides_count": len(overrides_in) if import_overrides else 0,
                "sentiment_learning_count": len(sent_learn_in) if import_overrides else 0,
                "config_keys": sorted(safe_cfg_updates.keys()) if import_config else [],
            }

        persons_applied = 0
        if import_persons:
            for p in persons_in:
                if not isinstance(p, dict) or not p.get("display_name"):
                    continue
                self.ctx.save_person_from_payload({**p, "sync_kg": False, "remap_messages": False, "reclassify_scopes": False})
                persons_applied += 1

        overrides_applied = 0
        if import_overrides and hasattr(self.ctx.pg, "set_chat_scope_override"):
            for ov in overrides_in:
                if not isinstance(ov, dict):
                    continue
                plat = str(ov.get("platform") or "").strip().lower()
                cid = str(ov.get("chat_id") or "").strip()
                sc = str(ov.get("scope") or "").strip()
                if plat in ("whatsapp", "messenger", "signal") and cid and is_valid_scope_syntax(sc):
                    self.ctx.pg.set_chat_scope_override(platform=plat, chat_id=cid, scope=sc)
                    overrides_applied += 1

        ignored_in = snapshot.get("ignored_chats") if isinstance(snapshot.get("ignored_chats"), list) else []
        if import_overrides and hasattr(self.ctx.pg, "set_chat_ignored"):
            for ig in ignored_in:
                if not isinstance(ig, dict) or not ig.get("chat_id"):
                    continue
                try:
                    self.ctx.pg.set_chat_ignored(
                        platform=str(ig.get("platform") or ""),
                        chat_id=str(ig.get("chat_id") or ""),
                        canonical_chat_id=ig.get("canonical_chat_id"),
                        room_id=ig.get("room_id"),
                        chat_name=str(ig.get("chat_name") or ""),
                        is_group=bool(ig.get("is_group", False)),
                        owner_user_id=str(ig.get("owner_user_id") or ""),
                        reason=str(ig.get("reason") or ""),
                    )
                except Exception:
                    continue

        sent_learn_applied = 0
        if import_overrides and sent_learn_in and hasattr(self.ctx.pg, "upsert_sentiment_training_example"):
            for sl in sent_learn_in:
                if not isinstance(sl, dict) or not sl.get("text_sample") or not sl.get("label"):
                    continue
                try:
                    self.ctx.pg.upsert_sentiment_training_example(
                        text_sample=str(sl.get("text_sample") or ""),
                        label=str(sl.get("label") or ""),
                        score=float(sl["score"]) if sl.get("score") is not None else None,
                        emotions=list(sl.get("emotions") or []) if isinstance(sl.get("emotions"), list) else [],
                        category=str(sl.get("category") or "all"),
                        source=str(sl.get("source") or "backup_import"),
                        source_ref=sl.get("source_ref"),
                        note=str(sl.get("note") or ""),
                    )
                    sent_learn_applied += 1
                except Exception:
                    continue
            if sent_learn_applied and hasattr(self.ctx, "sentiment") and hasattr(self.ctx.sentiment, "reload_learned_examples"):
                self.ctx.sentiment.reload_learned_examples(bump_redis=True)

        cfg_applied: list[str] = []
        if import_config and safe_cfg_updates:
            self.ctx.env_mgr.update(safe_cfg_updates)
            for k, v in safe_cfg_updates.items():
                os.environ[k] = v
            self.ctx.travel.reload_from_env()
            cfg_applied = sorted(safe_cfg_updates.keys())

        return {
            "ok": True,
            "dry_run": False,
            "persons_applied": persons_applied,
            "overrides_applied": overrides_applied,
            "sentiment_learning_applied": sent_learn_applied,
            "config_applied": cfg_applied,
        }

    def run_pg_dump_sql(self) -> tuple[bytes, str]:
        """Run a read-only `pg_dump` inside the `postgres` container via Docker socket (returns raw UTF-8 SQL bytes)."""
        if not self.ctx.docker.available():
            raise RuntimeError("Docker socket niedostępny — nie można wykonać pg_dump")
        pg_user = os.environ.get("POSTGRES_USER", "alfred")
        pg_db = os.environ.get("POSTGRES_DB", "alfred")
        containers = self.ctx.docker.list_alfred_containers()
        pg_cont = next((c["name"] for c in containers if c.get("service") == "postgres" and c.get("state") == "running"), None)
        if not pg_cont:
            raise RuntimeError("Kontener postgres nie działa")

        body = json.dumps(
            {
                "AttachStdout": True,
                "AttachStderr": True,
                "Cmd": ["pg_dump", "-U", pg_user, "-d", pg_db, "--clean", "--if-exists"],
            }
        ).encode("utf-8")
        st, raw = self.ctx.docker._request(
            "POST",
            f"/containers/{urllib.parse.quote(pg_cont, safe='')}/exec",
            body=body,
            headers={"Content-Type": "application/json"},
            timeout=15.0,
        )
        if st not in (200, 201):
            raise RuntimeError(f"Docker exec create failed ({st})")
        exec_id = json.loads(raw.decode("utf-8")).get("Id")
        st2, stream = self.ctx.docker._request(
            "POST",
            f"/exec/{exec_id}/start",
            body=b'{"Detach":false,"Tty":false}',
            headers={"Content-Type": "application/json"},
            timeout=60.0,
        )
        if st2 != 200:
            raise RuntimeError(f"Docker exec start failed ({st2})")

        # Demultiplex Docker stream frames (8-byte header: stream_type, 0,0,0, size big-endian)
        stdout_buf = io.BytesIO()
        stderr_buf = io.BytesIO()
        pos = 0
        n = len(stream)
        while pos + 8 <= n:
            stype = stream[pos]
            frame_len = int.from_bytes(stream[pos + 4 : pos + 8], "big")
            pos += 8
            chunk = stream[pos : pos + frame_len]
            pos += frame_len
            if stype == 1:
                stdout_buf.write(chunk)
            elif stype == 2:
                stderr_buf.write(chunk)
        sql_bytes = stdout_buf.getvalue()
        if not sql_bytes and stderr_buf.getvalue():
            raise RuntimeError(stderr_buf.getvalue().decode("utf-8", errors="replace")[:250])
        fname = f"alfred-pg-backup-{dt.datetime.now().strftime('%Y%m%d-%H%M%S')}.sql"
        return sql_bytes, fname

    # ------------------------------------------------------------------
    # 15b. Selective Single-Archive Host Backups (.tar.gz) & Local Assets
    # ------------------------------------------------------------------

    def _backup_transport(self) -> DockerBackupTransport:
        sock = getattr(getattr(self.ctx, "docker", None), "socket_path", "/var/run/docker.sock")
        return DockerBackupTransport(
            socket_path=sock,
            pg_user=os.environ.get("POSTGRES_USER", "alfred"),
            pg_db=os.environ.get("POSTGRES_DB", "alfred"),
        )

    def _backup_paths(self) -> dict[str, Path]:
        env_path = getattr(getattr(self.ctx, "env_mgr", None), "path", None)
        assets_root = getattr(getattr(self.ctx, "asset_store", None), "root", None)
        sroot = self.ctx._voiceprint_samples_root() if hasattr(self.ctx, "_voiceprint_samples_root") else None
        vp_dir = sroot.parent if sroot is not None else None
        return {
            "backups_dir": resolve_default_backups_dir(),
            "env_file": Path(env_path) if env_path else Path(os.environ.get("ALFRED_ENV_FILE", "/config/.env")),
            "assets_dir": Path(assets_root) if assets_root else Path(os.environ.get("ALFRED_ASSETS_DIR", "/data/assets")),
            "voiceprints_dir": Path(vp_dir) if vp_dir else Path(os.environ.get("ALFRED_VOICEPRINTS_FILE", "/data/voiceprints/profiles.json")).parent,
        }

    def get_backup_overview(self) -> dict[str, Any]:
        """Return all 12 selectable backup components with live counts/sizes, presets, host archives, and local assets status."""
        paths = self._backup_paths()
        tr = self._backup_transport()
        inv = get_components_inventory(
            pg=self.ctx.pg,
            assets_dir=paths["assets_dir"],
            voiceprints_dir=paths["voiceprints_dir"],
            env_file=paths["env_file"],
            transport=tr,
        )
        archives = list_host_archives(paths["backups_dir"])
        assets_status = self.ctx.get_assets_status() if hasattr(self.ctx, "get_assets_status") else {}
        with self._archive_backup_lock:
            job_state = dict(self._archive_backup_state)
        return {
            "components": inv,
            "presets": BACKUP_PRESETS,
            "archives": archives,
            "assets": assets_status,
            "backups_dir": str(paths["backups_dir"]),
            "host_backups_dir_hint": "deploy/alfred-vm/data/backups",
            "cli_command_prefix": "./deploy/alfred-vm/tools/alfred_backup.sh",
            "job": job_state,
        }

    def get_archive_backup_job_status(self) -> dict[str, Any]:
        with self._archive_backup_lock:
            return dict(self._archive_backup_state)

    def create_selective_backup_archive(self, body: dict[str, Any]) -> dict[str, Any]:
        """Create a selective `.tar.gz` backup archive on the host (async by default, or sync when `sync=True`)."""
        components = body.get("components")
        if isinstance(components, str):
            components = [components]
        elif components is not None:
            components = [str(x) for x in components]
        preset = str(body.get("preset") or "").strip() or None
        exclude = body.get("exclude")
        if isinstance(exclude, str):
            exclude = [exclude]
        tag = str(body.get("tag") or "").strip()
        include_secrets = bool(body.get("include_secrets", True))
        include_bridge_state = bool(body.get("include_bridge_state", True))
        include_thumbs = bool(body.get("include_thumbs", False))
        sync_mode = bool(body.get("sync", False))

        paths = self._backup_paths()
        tr = self._backup_transport()

        with self._archive_backup_lock:
            if self._archive_backup_state.get("running"):
                return {"ok": False, "already_running": True, "job": dict(self._archive_backup_state)}
            self._archive_backup_state.update(
                {
                    "running": True,
                    "action": "create",
                    "phase": "running",
                    "status": "running",
                    "detail": "Przygotowywanie archiwum…",
                    "started_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
                    "finished_at": None,
                    "result": None,
                    "error": None,
                }
            )

        def _execute() -> dict[str, Any]:
            try:
                with self.ctx._job_tracker().track(
                    kind="selective_backup",
                    label="Tworzenie selektywnego backupu (.tar.gz)",
                    detail="Pakowanie wybranych komponentów…",
                    tab="system",
                    subtab="config",
                    severity="blue",
                    model="PG / Archiwum",
                    model_key="cpu",
                    stage="Backup .tar.gz",
                ) as jh:
                    def _on_prog(msg: str) -> None:
                        with self._archive_backup_lock:
                            self._archive_backup_state["detail"] = msg
                        jh.update(detail=msg)

                    res = create_backup_archive(
                        components=components,
                        preset=preset,
                        exclude=exclude,
                        backups_dir=paths["backups_dir"],
                        tag=tag,
                        include_secrets=include_secrets,
                        include_bridge_state=include_bridge_state,
                        include_thumbs=include_thumbs,
                        env_file=paths["env_file"],
                        assets_dir=paths["assets_dir"],
                        voiceprints_dir=paths["voiceprints_dir"],
                        transport=tr,
                        progress_cb=_on_prog,
                    )
                    jh.finish_detail = f"{res['filename']} ({res['size_mib']} MiB • {len(res['components'])} komp.)"
                with self._archive_backup_lock:
                    self._archive_backup_state.update(
                        {
                            "running": False,
                            "phase": "done",
                            "status": "done",
                            "detail": f"Gotowe: {res['filename']} ({res['size_mib']} MiB)",
                            "finished_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
                            "result": {k: v for k, v in res.items() if k != "manifest"},
                            "error": None,
                        }
                    )
                return res
            except Exception as exc:
                log.exception("Selective backup archive creation failed")
                with self._archive_backup_lock:
                    self._archive_backup_state.update(
                        {
                            "running": False,
                            "phase": "error",
                            "status": "error",
                            "detail": str(exc),
                            "finished_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
                            "error": str(exc),
                        }
                    )
                if sync_mode:
                    raise
                return {"ok": False, "error": str(exc)}

        if sync_mode:
            return _execute()

        t = threading.Thread(target=_execute, name="alfred-selective-backup", daemon=True)
        t.start()
        return {"ok": True, "started": True, "job": self.get_archive_backup_job_status()}

    def resolve_host_archive_path(self, filename: str) -> Path:
        safe = _sanitize_archive_filename(filename)
        b_dir = self._backup_paths()["backups_dir"].resolve()
        target = (b_dir / safe).resolve()
        if target.parent != b_dir or not target.is_file():
            raise FileNotFoundError(f"Nie znaleziono archiwum na hoście: {safe}")
        return target

    def save_uploaded_archive(self, raw_bytes: bytes, *, filename: str = "uploaded-backup.tar.gz") -> dict[str, Any]:
        """Store an uploaded `.tar.gz` archive safely in `/data/backups` after validating its manifest & SHA-256."""
        if not raw_bytes:
            raise ValueError("Przesłany plik archiwum jest pusty")
        clean_base = Path(str(filename or "uploaded-backup.tar.gz")).name
        if not clean_base.endswith(".tar.gz"):
            clean_base = re.sub(r"[^A-Za-z0-9._-]+", "-", clean_base) + ".tar.gz"
        clean_base = re.sub(r"[^A-Za-z0-9._-]+", "-", clean_base)
        b_dir = self._backup_paths()["backups_dir"]
        b_dir.mkdir(parents=True, exist_ok=True)
        dest = b_dir / clean_base
        if dest.exists():
            stem = clean_base[:-7]
            dest = b_dir / f"{stem}-{dt.datetime.now().strftime('%H%M%S')}.tar.gz"
        tmp = dest.with_name(f".{dest.name}.{os.getpid()}.tmp")
        try:
            tmp.write_bytes(raw_bytes)
            insp = inspect_backup_archive(tmp, verify_checksums=True)
            if not insp["ok"]:
                raise ValueError(f"Nieprawidłowe sumy kontrolne archiwum: {'; '.join(insp['checksum_errors'][:3])}")
            os.replace(tmp, dest)
            try:
                os.chmod(dest, 0o600)
            except OSError:
                pass
        finally:
            if tmp.exists():
                try:
                    tmp.unlink()
                except OSError:
                    pass
        return {
            "ok": True,
            "filename": dest.name,
            "size_bytes": dest.stat().st_size,
            "size_mib": round(dest.stat().st_size / (1024 * 1024), 2),
            "manifest": insp["manifest"],
        }

    def inspect_selective_archive(self, body: dict[str, Any]) -> dict[str, Any]:
        fname = str(body.get("filename") or body.get("file") or "").strip()
        if not fname:
            raise ValueError("Wymagana nazwa pliku archiwum (filename)")
        arch = self.resolve_host_archive_path(fname)
        verify = bool(body.get("verify_checksums", True))
        return inspect_backup_archive(arch, verify_checksums=verify)

    def restore_selective_archive(self, body: dict[str, Any]) -> dict[str, Any]:
        fname = str(body.get("filename") or body.get("file") or "").strip()
        if not fname:
            raise ValueError("Wymagana nazwa pliku archiwum (filename)")
        arch = self.resolve_host_archive_path(fname)
        components = body.get("components")
        if isinstance(components, str):
            components = [components]
        elif components is not None:
            components = [str(x) for x in components]
        mode = str(body.get("mode") or "merge").strip().lower()
        dry_run = not bool(body.get("confirm", False))
        include_secrets = bool(body.get("include_secrets", False))
        restore_bridge_state = bool(body.get("restore_bridge_state", True))

        paths = self._backup_paths()
        tr = self._backup_transport()

        if dry_run:
            return restore_backup_archive(
                arch,
                components=components,
                mode=mode,
                dry_run=True,
                include_secrets=include_secrets,
                restore_bridge_state=restore_bridge_state,
                env_file=paths["env_file"],
                assets_dir=paths["assets_dir"],
                voiceprints_dir=paths["voiceprints_dir"],
                transport=tr,
            )

        with self.ctx._job_tracker().track(
            kind="selective_restore",
            label=f"Przywracanie backupu ({arch.name})",
            detail=f"Tryb: {mode} • komponenty: {', '.join(components or ['wszystkie'])}",
            tab="system",
            subtab="config",
            severity="warn",
            model="PG / Archiwum",
            model_key="cpu",
            stage="Restore .tar.gz",
        ) as jh:
            res = restore_backup_archive(
                arch,
                components=components,
                mode=mode,
                dry_run=False,
                include_secrets=include_secrets,
                restore_bridge_state=restore_bridge_state,
                env_file=paths["env_file"],
                assets_dir=paths["assets_dir"],
                voiceprints_dir=paths["voiceprints_dir"],
                transport=tr,
                progress_cb=lambda m: jh.update(detail=m),
            )
            jh.finish_detail = f"Przywrócono ({mode}): {', '.join(res.get('components') or [])}"

        # Refresh live in-memory & Redis caches after restore
        try:
            if hasattr(self.ctx, "hot_cache") and self.ctx.hot_cache is not None:
                self.ctx.hot_cache.invalidate_all()
        except Exception:
            pass
        try:
            if "config" in (res.get("components") or []):
                for k, v in self.ctx.env_mgr._read_raw_map().items():
                    os.environ[k] = v
                if hasattr(self.ctx, "travel"):
                    self.ctx.travel.reload_from_env()
        except Exception:
            pass
        try:
            if "biometrics" in (res.get("components") or []) and hasattr(self.ctx, "_bump_biometrics_version"):
                self.ctx._bump_biometrics_version()
        except Exception:
            pass
        return res

    def delete_host_archives(self, filenames: list[str]) -> dict[str, Any]:
        paths = self._backup_paths()
        deleted: list[str] = []
        freed = 0
        errors: list[str] = []
        for fn in filenames or []:
            try:
                r = delete_host_archive(str(fn), backups_dir=paths["backups_dir"])
                deleted.append(r["filename"])
                freed += int(r["freed_bytes"])
            except Exception as exc:
                errors.append(f"{fn}: {exc}")
        return {"ok": len(errors) == 0, "deleted": deleted, "freed_bytes": freed, "errors": errors}

    # ------------------------------------------------------------------
    # 15c. Dedicated Shopping List & Expenses (Single + Recurring)
    # ------------------------------------------------------------------

    def _invalidate_ledger_caches(self) -> None:
        self._sidebar_badges_cache = None
        if getattr(self.ctx, "hot_cache", None) is not None and hasattr(self.ctx.hot_cache, "invalidate_l3"):
            try:
                self.ctx.hot_cache.invalidate_l3()
            except Exception:
                pass

    def _signal_board(self) -> tuple[SignalHouseholdBoard, tuple[str, str, str] | None]:
        from orchestrator.signal_worker import resolve_household_signal_group  # noqa: PLC0415

        conn = self.ctx._make_signal_connector() if hasattr(self.ctx, "_make_signal_connector") else None
        r_cli = getattr(getattr(self.ctx, "privacy_store", None), "_r", None)
        reg = self.ctx._effective_person_registry() if hasattr(self.ctx, "_effective_person_registry") else None
        res_ph = self.ctx._resident_phones() if hasattr(self.ctx, "_resident_phones") else None
        hh = resolve_household_signal_group(conn, redis_client=r_cli, person_registry=reg, resident_phones=res_ph) if conn else None
        board = SignalHouseholdBoard(signal_connector=conn, pg=self.ctx.pg, redis_client=r_cli)
        return board, hh

    def _maybe_sync_shopping_signal_board(self, *, force: bool = False, force_new: bool = False) -> dict[str, Any] | None:
        from orchestrator.signal_worker import load_signal_chat_config  # noqa: PLC0415

        r_cli = getattr(getattr(self.ctx, "privacy_store", None), "_r", None)
        cfg = load_signal_chat_config(r_cli)
        if not force and not cfg.get("sync_shopping_board_enabled", True):
            return None
        board, hh = self._signal_board()
        if hh is None or board.signal is None or getattr(board.signal, "dry_run", True):
            return {"status": "no_household_group", "edited": False}
        text = ShoppingListManager(self.ctx.pg).format_signal_board(scope="HOUSEHOLD")
        return board.upsert_board_message(
            board_key="household:shopping",
            target_chat=hh[0],
            text=text,
            is_group=True,
            force_new=force_new,
        )

    def get_shopping_overview(
        self,
        *,
        status: str = "all",
        scope: str = "",
        category: str = "",
        store: str = "",
        q: str = "",
        date_from: str = "",
        date_to: str = "",
    ) -> dict[str, Any]:
        mgr = ShoppingListManager(self.ctx.pg)
        data = mgr.list_items(
            status=status,
            scope=scope,
            category=category,
            store=store,
            q=q,
            date_from=date_from,
            date_to=date_to,
            include_vaults=bool(self.ctx.debug_mode),
        )
        board, hh = self._signal_board()
        sh_board = next((b for b in board.list_boards() if b.get("board_key") == "household:shopping"), None)
        return {
            **data,
            "debug_mode": bool(self.ctx.debug_mode),
            "household_group": {"id": hh[0], "name": hh[1]} if hh else None,
            "signal_board": sh_board,
        }

    def add_shopping_items(self, body: dict[str, Any]) -> dict[str, Any]:
        sc = str(body.get("scope") or "HOUSEHOLD")
        if sc.startswith("PRIVATE:") and not self.ctx.debug_mode:
            raise PermissionError("Dodawanie do prywatnego sejfu wymaga trybu DEBUG")
        mgr = ShoppingListManager(self.ctx.pg, on_changed=self._invalidate_ledger_caches)
        items_text = str(body.get("items_text") or "").strip()
        common = {
            "quantity": str(body.get("quantity") or ""),
            "unit": str(body.get("unit") or ""),
            "category": str(body.get("category") or ""),
            "store": str(body.get("store") or ""),
            "scope": sc,
            "priority": str(body.get("priority") or "normal"),
            "estimated_price": body.get("estimated_price"),
            "added_by": str(body.get("added_by") or "przemek"),
            "source": "admin",
            "note": str(body.get("note") or ""),
        }
        if items_text:
            created = mgr.add_many(items_text, **common)
        else:
            created = [mgr.add_item(str(body.get("name") or ""), **common)]
        sig_sync = None
        if sc == "HOUSEHOLD" and body.get("sync_signal", True):
            try:
                sig_sync = self._maybe_sync_shopping_signal_board(force=False)
            except Exception as exc:
                log.debug("Signal shopping board auto-sync skipped: %s", exc)
        return {"ok": True, "created": created, "count": len(created), "signal_sync": sig_sync}

    def update_shopping_item(self, body: dict[str, Any]) -> dict[str, Any]:
        iid = int(body.get("item_id") or 0)
        if not iid:
            raise ValueError("Wymagane item_id")
        mgr = ShoppingListManager(self.ctx.pg, on_changed=self._invalidate_ledger_caches)
        upd = mgr.update_item(
            iid,
            name=body.get("name"),
            quantity=body.get("quantity"),
            unit=body.get("unit"),
            category=body.get("category"),
            store=body.get("store"),
            scope=body.get("scope"),
            status=body.get("status"),
            priority=body.get("priority"),
            estimated_price=body.get("estimated_price", ...),
            note=body.get("note"),
            include_vaults=bool(self.ctx.debug_mode),
        )
        sig_sync = None
        if upd.get("scope") == "HOUSEHOLD" and body.get("sync_signal", True):
            try:
                sig_sync = self._maybe_sync_shopping_signal_board(force=False)
            except Exception:
                pass
        return {"ok": True, "item": upd, "signal_sync": sig_sync}

    def bulk_shopping_action(self, body: dict[str, Any]) -> dict[str, Any]:
        raw_ids = body.get("item_ids") or []
        ids = [int(x) for x in raw_ids if str(x).isdigit()]
        if not ids:
            raise ValueError("Zaznacz przynajmniej jedną pozycję")
        action = str(body.get("action") or "").strip().lower()
        mgr = ShoppingListManager(self.ctx.pg, on_changed=self._invalidate_ledger_caches)
        inc_v = bool(self.ctx.debug_mode)
        changed = 0
        if action == "delete":
            res = mgr.delete_items(ids, include_vaults=inc_v)
            changed = int(res.get("deleted") or 0)
        elif action in ("mark_bought", "mark_open", "dismiss"):
            st = "bought" if action == "mark_bought" else ("open" if action == "mark_open" else "dismissed")
            for iid in ids:
                try:
                    mgr.update_item(iid, status=st, include_vaults=inc_v)
                    changed += 1
                except Exception:
                    continue
        elif action == "set_scope":
            target_sc = str(body.get("scope") or "HOUSEHOLD")
            for iid in ids:
                try:
                    mgr.update_item(iid, scope=target_sc, include_vaults=inc_v)
                    changed += 1
                except Exception:
                    continue
        else:
            raise ValueError(f"Nieznana akcja masowa: {action!r}")
        sig_sync = None
        if changed > 0 and body.get("sync_signal", True):
            try:
                sig_sync = self._maybe_sync_shopping_signal_board(force=False)
            except Exception:
                pass
        return {"ok": True, "action": action, "changed": changed, "signal_sync": sig_sync}

    def convert_shopping_to_expense(self, body: dict[str, Any]) -> dict[str, Any]:
        raw_ids = body.get("item_ids") or []
        ids = [int(x) for x in raw_ids if str(x).isdigit()]
        if not ids:
            raise ValueError("Wybierz pozycje z listy zakupów")
        smgr = ShoppingListManager(self.ctx.pg, on_changed=self._invalidate_ledger_caches)
        emgr = ExpenseManager(self.ctx.pg, on_changed=self._invalidate_ledger_caches)
        inc_v = bool(self.ctx.debug_mode)
        names: list[str] = []
        store_guess = ""
        for iid in ids:
            it = smgr.update_item(iid, status="bought", include_vaults=inc_v)
            names.append(it["name"])
            if not store_guess and it.get("store"):
                store_guess = it["store"]
        store = str(body.get("store") or store_guess or "").strip()
        title = str(body.get("title") or "").strip() or (
            f"Zakupy ({store}): {', '.join(names[:3])}" if store else f"Zakupy: {', '.join(names[:3])}"
        )
        if len(names) > 3 and not body.get("title"):
            title += f" (+{len(names) - 3})"
        exp = emgr.add_expense(
            title=title,
            amount=body.get("amount"),
            currency=str(body.get("currency") or "PLN"),
            category=str(body.get("category") or "spożywcze"),
            merchant=store,
            scope=str(body.get("scope") or "HOUSEHOLD"),
            paid_by=str(body.get("paid_by") or "przemek"),
            beneficiary=str(body.get("beneficiary") or "wspolne"),
            expense_date=body.get("expense_date") or None,
            source="shopping",
            items=[{"name": n} for n in names],
            notes=f"Z listy zakupów ({len(names)} pozycji)",
        )
        if body.get("sync_signal", True):
            try:
                self._maybe_sync_shopping_signal_board(force=False)
            except Exception:
                pass
        return {"ok": True, "marked_bought": len(names), "expense": exp}

    def sync_shopping_signal_board(self, *, force_new: bool = False) -> dict[str, Any]:
        res = self._maybe_sync_shopping_signal_board(force=True, force_new=force_new)
        return {"ok": True, "result": res}

    def get_expenses_overview(
        self,
        *,
        month: str = "",
        year: str = "",
        period_mode: str = "",
        ov_mode: str = "",
        ov_month: str = "",
        ov_year: str = "",
        ov_date_from: str = "",
        ov_date_to: str = "",
        ov_scope: str = "",
        single_scope: str = "",
        scope: str = "",
        section: str = "",
        document_type: str = "",
        vehicle_id: str = "",
        vehicle_expense_type: str = "",
        category: str = "",
        paid_by: str = "",
        beneficiary: str = "",
        source: str = "",
        q: str = "",
        date_from: str = "",
        date_to: str = "",
    ) -> dict[str, Any]:
        mgr = ExpenseManager(self.ctx.pg)
        veh_mgr = VehicleManager(self.ctx.pg)
        inc_v = bool(self.ctx.debug_mode)
        # Support decoupled Overview period (`ov_*`) independent of Single Expenses list (`date_from/to`, `single_scope`, etc.)
        decoupled = bool(ov_mode or ov_month or ov_year or ov_date_from or ov_date_to or ov_scope or single_scope)
        eff_ov_mode = ov_mode or period_mode
        eff_ov_month = ov_month if decoupled else (ov_month or month)
        eff_ov_year = ov_year if decoupled else (ov_year or year)
        eff_ov_from = ov_date_from if decoupled else (ov_date_from or (date_from if eff_ov_mode == "range" else ""))
        eff_ov_to = ov_date_to if decoupled else (ov_date_to or (date_to if eff_ov_mode == "range" else ""))
        eff_ov_scope = ov_scope if decoupled else (ov_scope or scope)

        an = mgr.get_analytics(
            month=eff_ov_month,
            year=eff_ov_year,
            date_from=eff_ov_from,
            date_to=eff_ov_to,
            period_mode=eff_ov_mode,
            include_vaults=inc_v,
            scope=eff_ov_scope,
        )
        eff_single_month = "" if (decoupled or date_from or date_to or year) else month
        eff_single_scope = single_scope if decoupled else (single_scope or scope)
        eff_section = section.strip().lower()
        if eff_section == "all":
            eff_section = ""
        items = mgr.list_expenses(
            month=eff_single_month,
            year=(year if (not decoupled and not (date_from or date_to or month)) else ""),
            date_from=date_from,
            date_to=date_to,
            category=category,
            scope=eff_single_scope,
            paid_by=paid_by,
            beneficiary=beneficiary,
            source=source,
            section=eff_section,
            document_type=document_type,
            vehicle_id=vehicle_id,
            vehicle_expense_type=vehicle_expense_type,
            q=q,
            include_vaults=inc_v,
            limit=1200,
        )
        bills_history = mgr.list_expenses(
            section="bills",
            include_vaults=inc_v,
            limit=500,
        )
        recs = mgr.list_recurring(include_vaults=inc_v)
        vehicles = veh_mgr.list_vehicles(include_vaults=inc_v)
        board, hh = self._signal_board()
        exp_board = next((b for b in board.list_boards() if str(b.get("board_key") or "").startswith("household:expenses:")), None)

        # Build payer & beneficiary catalogs dynamically from HouseholdConfig + persons directory
        hh_cfg = get_household_config()
        hh_api = hh_cfg.to_api_dict()
        payers: list[dict[str, str]] = []
        seen_p: set[str] = set()
        beneficiaries: list[dict[str, str]] = [
            {"id": str(b["id"]), "label": str(b["label"])}
            for b in hh_api["beneficiaries"]
        ]
        seen_b: set[str] = {b["id"] for b in beneficiaries}
        for m in hh_cfg.adults:
            seen_p.add(m.member_id)
            payers.append({"id": m.member_id, "label": m.display_name})
        try:
            reg = self.ctx.pg.load_persons() if hasattr(self.ctx.pg, "load_persons") else None
            if reg is not None:
                for p in reg.all():
                    pid = str(p.person_id or "").strip().lower()
                    if not pid:
                        continue
                    if getattr(p, "voice_access", "") == "full" and pid not in seen_p:
                        seen_p.add(pid)
                        payers.append({"id": pid, "label": p.display_name or pid.capitalize()})
                    if pid not in seen_b and getattr(p, "relation", "") in ("resident", "child", "family", "relative"):
                        seen_b.add(pid)
                        beneficiaries.append({"id": pid, "label": p.display_name or pid.capitalize()})
        except Exception:
            pass
        redis_cli = getattr(getattr(self.ctx, "privacy_store", None), "_r", None)
        ocr_cfg = load_receipt_ocr_config(redis_cli)
        gem_cli = getattr(self.ctx, "gemini", None)
        gem_ready = bool(gem_cli is not None and bool((getattr(gem_cli, "api_key", None) or "").strip()))
        return {
            "analytics": an,
            "expenses": items,
            "bills_history": bills_history,
            "recurring": recs,
            "vehicles": vehicles,
            "categories": list(EXPENSE_CATEGORIES),
            "cadences": list(RECURRING_CADENCES),
            "sections": [{"id": s, "label": EXPENSE_SECTION_LABELS[s]} for s in EXPENSE_SECTIONS],
            "document_types": [{"id": d, "label": DOCUMENT_TYPE_LABELS[d]} for d in DOCUMENT_TYPES],
            "vehicle_types": [{"id": t, "label": VEHICLE_TYPE_LABELS[t]} for t in VEHICLE_TYPES],
            "vehicle_fuel_types": list(VEHICLE_FUEL_TYPES),
            "vehicle_expense_types": [{"id": t, "label": VEHICLE_EXPENSE_TYPE_LABELS[t]} for t in VEHICLE_EXPENSE_TYPES],
            "payers": payers,
            "beneficiaries": beneficiaries,
            "household": hh_cfg.to_api_dict(),
            "receipt_ocr_config": ocr_cfg,
            "receipt_ocr_engines": list(VALID_RECEIPT_OCR_ENGINES),
            "gemini_available": gem_ready,
            "debug_mode": inc_v,
            "household_group": {"id": hh[0], "name": hh[1]} if hh else None,
            "signal_board": exp_board,
        }

    def get_vehicles_overview(
        self,
        *,
        vehicle_id: str = "",
        vehicle_expense_type: str = "",
        paid_by: str = "",
        scope: str = "",
        date_from: str = "",
        date_to: str = "",
        q: str = "",
    ) -> dict[str, Any]:
        inc_v = bool(self.ctx.debug_mode)
        veh_mgr = VehicleManager(self.ctx.pg)
        exp_mgr = ExpenseManager(self.ctx.pg)
        vehicles = veh_mgr.list_vehicles(include_vaults=inc_v)
        expenses = exp_mgr.list_expenses(
            section="vehicles",
            vehicle_id=vehicle_id,
            vehicle_expense_type=vehicle_expense_type,
            paid_by=paid_by,
            scope=scope,
            date_from=date_from,
            date_to=date_to,
            q=q,
            include_vaults=inc_v,
            limit=1000,
        )
        recurring = [r for r in exp_mgr.list_recurring(include_vaults=inc_v) if r.get("vehicle_id") or r.get("category") == "transport i auto"]
        return {
            "vehicles": vehicles,
            "expenses": expenses,
            "recurring": recurring,
            "vehicle_types": [{"id": t, "label": VEHICLE_TYPE_LABELS[t]} for t in VEHICLE_TYPES],
            "vehicle_fuel_types": list(VEHICLE_FUEL_TYPES),
            "vehicle_expense_types": [{"id": t, "label": VEHICLE_EXPENSE_TYPE_LABELS[t]} for t in VEHICLE_EXPENSE_TYPES],
            "debug_mode": inc_v,
        }

    def add_vehicle_entry(self, body: dict[str, Any]) -> dict[str, Any]:
        sc = str(body.get("scope") or "HOUSEHOLD")
        if sc.startswith("PRIVATE:") and not self.ctx.debug_mode:
            raise PermissionError("Dodawanie pojazdu do sejfu wymaga trybu DEBUG")
        mgr = VehicleManager(self.ctx.pg, on_changed=self._invalidate_ledger_caches)
        v = mgr.add_vehicle(
            name=str(body.get("name") or ""),
            vehicle_type=str(body.get("vehicle_type") or "car"),
            make=str(body.get("make") or ""),
            model=str(body.get("model") or ""),
            year=body.get("year"),
            license_plate=str(body.get("license_plate") or ""),
            vin=str(body.get("vin") or ""),
            fuel_type=str(body.get("fuel_type") or "PB95"),
            current_odometer_km=body.get("current_odometer_km"),
            insurance_valid_until=body.get("insurance_valid_until"),
            inspection_valid_until=body.get("inspection_valid_until"),
            owner_id=str(body.get("owner_id") or "wspolne"),
            scope=sc,
            notes=str(body.get("notes") or ""),
        )
        return {"ok": True, "vehicle": v}

    def update_vehicle_entry(self, body: dict[str, Any]) -> dict[str, Any]:
        vid = int(body.get("vehicle_id") or 0)
        if not vid:
            raise ValueError("Wymagane vehicle_id")
        sc = body.get("scope")
        if isinstance(sc, str) and sc.startswith("PRIVATE:") and not self.ctx.debug_mode:
            raise PermissionError("Przeniesienie pojazdu do sejfu wymaga trybu DEBUG")
        mgr = VehicleManager(self.ctx.pg, on_changed=self._invalidate_ledger_caches)
        kw: dict[str, Any] = {
            "name": body.get("name"),
            "vehicle_type": body.get("vehicle_type"),
            "make": body.get("make"),
            "model": body.get("model"),
            "license_plate": body.get("license_plate"),
            "vin": body.get("vin"),
            "fuel_type": body.get("fuel_type"),
            "owner_id": body.get("owner_id"),
            "scope": sc,
            "active": body.get("active"),
            "notes": body.get("notes"),
            "include_vaults": bool(self.ctx.debug_mode),
        }
        for opt_k in ("year", "current_odometer_km", "insurance_valid_until", "inspection_valid_until"):
            if opt_k in body:
                kw[opt_k] = body.get(opt_k)
        v = mgr.update_vehicle(vid, **kw)
        return {"ok": True, "vehicle": v}

    def delete_vehicle_entry(self, body: dict[str, Any]) -> dict[str, Any]:
        vid = int(body.get("vehicle_id") or 0)
        if not vid:
            raise ValueError("Wymagane vehicle_id")
        mgr = VehicleManager(self.ctx.pg, on_changed=self._invalidate_ledger_caches)
        res = mgr.delete_vehicle(vid, include_vaults=bool(self.ctx.debug_mode))
        return {"ok": True, **res}

    def get_shopping_analytics(
        self,
        *,
        period_mode: str = "all",
        month: str = "",
        year: str = "",
        date_from: str = "",
        date_to: str = "",
        scope: str = "",
        group: str = "all",
        merchant: str = "",
    ) -> dict[str, Any]:
        """Dedicated basket / receipt-items breakdown by granular food & non-food categories."""
        from .purchase_categories import (  # noqa: PLC0415
            PURCHASE_ITEM_CATEGORIES,
            build_receipt_items_analytics,
        )

        mgr = ExpenseManager(self.ctx.pg)
        inc_v = bool(self.ctx.debug_mode)
        eff_mode = (period_mode or "").strip().lower()
        if not eff_mode:
            if date_from or date_to:
                eff_mode = "range"
            elif year:
                eff_mode = "year"
            elif month:
                eff_mode = "month"
            else:
                eff_mode = "all"

        an = mgr.get_analytics(
            month=month,
            year=year,
            date_from=date_from,
            date_to=date_to,
            period_mode=eff_mode,
            include_vaults=inc_v,
            scope=scope,
        )
        exps = mgr.list_expenses(
            date_from=str(an.get("period_from") or ""),
            date_to=str(an.get("period_to") or ""),
            scope=scope,
            include_vaults=inc_v,
            limit=5000,
        )
        items_an = build_receipt_items_analytics(exps, group_filter=group, merchant_filter=merchant)
        return {
            "period_mode": an.get("period_mode"),
            "period_label": an.get("period_label"),
            "period_from": an.get("period_from"),
            "period_to": an.get("period_to"),
            "group": (group or "all").strip().lower(),
            "merchant": (merchant or "").strip(),
            "items_analytics": items_an,
            "purchase_categories": list(PURCHASE_ITEM_CATEGORIES),
            "debug_mode": inc_v,
        }

    def recategorize_expense_item(self, body: dict[str, Any]) -> dict[str, Any]:
        """Quickly override (or reset to auto) the product category of a single line item inside an expense."""
        from .purchase_categories import normalize_purchase_category  # noqa: PLC0415

        eid = int(body.get("expense_id") or 0)
        if eid <= 0:
            raise ValueError("Wymagane prawidłowe expense_id")
        raw_idx = body.get("item_index")
        if raw_idx is None or raw_idx == "":
            raise ValueError("Wymagany indeks pozycji (item_index)")
        idx = int(raw_idx)
        raw_cat = str(body.get("item_category") or "").strip().lower()
        if raw_cat in ("", "auto", "none", "null"):
            norm_cat: str | None = None
        else:
            norm_cat = normalize_purchase_category(raw_cat)
            if not norm_cat:
                raise ValueError(f"Nieznana kategoria produktu: {raw_cat!r}")

        inc_v = bool(self.ctx.debug_mode)
        mgr = ExpenseManager(self.ctx.pg, on_changed=self._invalidate_ledger_caches)
        with self.ctx.pg._tx() as cur:
            cur.execute(
                "SELECT expense_id, scope, merchant, items_json FROM expenses WHERE expense_id = %s",
                (eid,),
            )
            row = cur.fetchone()
        if not row:
            raise ValueError(f"Nie znaleziono wydatku #{eid}")
        sc = str(row[1] or "HOUSEHOLD")
        merch = str(row[2] or "")
        if sc.startswith("PRIVATE:") and not inc_v:
            raise PermissionError("Edycja paragonów z sejfu wymaga trybu DEBUG")
        raw_items = list(row[3]) if isinstance(row[3], list) else []
        if idx < 0 or idx >= len(raw_items):
            raise ValueError(f"Pozycja #{idx} poza zakresem (liczba pozycji: {len(raw_items)})")
        target_it = dict(raw_items[idx]) if isinstance(raw_items[idx], dict) else {"name": str(raw_items[idx])}
        item_name = str(target_it.get("name") or target_it.get("raw_name") or "").strip()
        if norm_cat is None:
            target_it.pop("item_category", None)
            target_it.pop("category", None)
        else:
            target_it["item_category"] = norm_cat
        raw_items[idx] = target_it
        updated = mgr.update_expense(eid, items=raw_items, include_vaults=inc_v)

        # Teach the local product classifier immediately when user assigns a manual category!
        learned_rule: dict[str, Any] | None = None
        if norm_cat is not None and item_name:
            try:
                clf = self._get_product_classifier()
                learned_rule = clf.learn_manual(item_name, norm_cat, merchant=merch)
            except Exception as exc:
                log.debug("Could not teach product classifier from manual recategorization: %s", exc)
        return {
            "ok": True,
            "expense": updated,
            "item_index": idx,
            "item_category": norm_cat,
            "learned_rule": learned_rule,
        }

    def bulk_recategorize_expense_items(self, body: dict[str, Any]) -> dict[str, Any]:
        """Bulk-override (or reset to auto) product categories across many receipt line items and retrain ML once."""
        from .purchase_categories import canonicalize_product_name, normalize_purchase_category  # noqa: PLC0415

        raw_targets = body.get("items") if isinstance(body.get("items"), list) else []
        if not raw_targets:
            raise ValueError("Zaznacz co najmniej jedną pozycję paragonu")

        raw_cat = str(body.get("item_category") or "").strip().lower()
        if raw_cat in ("", "auto", "none", "null"):
            norm_cat: str | None = None
        else:
            norm_cat = normalize_purchase_category(raw_cat)
            if not norm_cat:
                raise ValueError(f"Nieznana kategoria produktu: {raw_cat!r}")

        by_exp: dict[int, set[int]] = {}
        for t in raw_targets[:500]:
            if not isinstance(t, Mapping):
                continue
            eid = int(t.get("expense_id") or 0)
            if eid <= 0 or t.get("item_index") is None:
                continue
            by_exp.setdefault(eid, set()).add(int(t["item_index"]))
        if not by_exp:
            raise ValueError("Brak poprawnych identyfikatorów pozycji (expense_id, item_index)")

        inc_v = bool(self.ctx.debug_mode)
        mgr = ExpenseManager(self.ctx.pg, on_changed=self._invalidate_ledger_caches)
        updated_items = 0
        updated_receipts = 0
        learned_rows: dict[str, dict[str, Any]] = {}

        for eid, idx_set in by_exp.items():
            with self.ctx.pg._tx() as cur:
                cur.execute(
                    "SELECT expense_id, scope, merchant, items_json FROM expenses WHERE expense_id = %s",
                    (eid,),
                )
                row = cur.fetchone()
            if not row:
                continue
            sc = str(row[1] or "HOUSEHOLD")
            merch = str(row[2] or "")
            if sc.startswith("PRIVATE:") and not inc_v:
                continue
            raw_items = list(row[3]) if isinstance(row[3], list) else []
            changed_this = False
            for idx in sorted(idx_set):
                if idx < 0 or idx >= len(raw_items):
                    continue
                target_it = dict(raw_items[idx]) if isinstance(raw_items[idx], dict) else {"name": str(raw_items[idx])}
                item_name = str(target_it.get("name") or target_it.get("raw_name") or "").strip()
                if norm_cat is None:
                    target_it.pop("item_category", None)
                    target_it.pop("category", None)
                else:
                    target_it["item_category"] = norm_cat
                    norm_k = canonicalize_product_name(item_name)
                    if norm_k:
                        learned_rows[norm_k] = {
                            "norm_name": norm_k,
                            "sample_raw_name": item_name,
                            "sample_merchant": merch,
                            "category": norm_cat,
                            "source": "manual",
                            "confidence": 1.0,
                            "model_name": "manual",
                            "seen_count": 1,
                        }
                raw_items[idx] = target_it
                changed_this = True
                updated_items += 1
            if changed_this:
                mgr.update_expense(eid, items=raw_items, include_vaults=inc_v)
                updated_receipts += 1

        if learned_rows:
            try:
                clf = self._get_product_classifier()
                rows_list = list(learned_rows.values())
                self.ctx.pg.upsert_product_category_examples(rows_list)
                clf.learn_examples_in_memory(rows_list, refit=True, warm_e5=False)
                clf._bump_redis_ver()
            except Exception as exc:
                log.debug("Could not batch-teach product classifier: %s", exc)

        return {
            "ok": True,
            "updated_items": updated_items,
            "updated_receipts": updated_receipts,
            "learned_rules_count": len(learned_rows),
            "item_category": norm_cat,
        }

    # ------------------------------------------------------------------
    # Receipt Product Classifier (Local ML + Quota-Saving Gemini Batches)
    # ------------------------------------------------------------------

    def _get_product_classifier(self) -> Any:
        from .product_classifier import ReceiptProductClassifier  # noqa: PLC0415
        from .purchase_categories import set_active_product_classifier  # noqa: PLC0415

        clf = getattr(self.ctx, "product_classifier", None)
        if clf is None:
            r_cli = getattr(getattr(self.ctx, "privacy_store", None), "_r", None)
            clf = ReceiptProductClassifier(
                pg=self.ctx.pg,
                embedder=getattr(self.ctx, "embedder", None),
                redis_client=r_cli,
            )
            self.ctx.product_classifier = clf
            set_active_product_classifier(clf)
        return clf

    def get_product_classifier_status(self, *, batch_size: int | None = None) -> dict[str, Any]:
        clf = self._get_product_classifier()
        gemini_ready = bool(getattr(self.ctx, "gemini", None) and str(getattr(self.ctx.gemini, "api_key", "") or "").strip())
        return clf.get_status(
            self.ctx.pg,
            include_vaults=bool(self.ctx.debug_mode),
            batch_size=batch_size,
            gemini_ready=gemini_ready,
        )

    def list_product_classifier_examples(
        self,
        *,
        q: str = "",
        category: str = "",
        source: str = "",
        merchant: str = "",
        date_from: str = "",
        date_to: str = "",
        sort: str = "",
        limit: int = 80,
        offset: int = 0,
    ) -> dict[str, Any]:
        from .purchase_categories import PURCHASE_ITEM_CATEGORIES, get_purchase_category_meta  # noqa: PLC0415

        res = self.ctx.pg.list_product_category_examples(
            q=q,
            category=category,
            source=source,
            merchant=merchant,
            date_from=date_from,
            date_to=date_to,
            sort=sort,
            limit=limit,
            offset=offset,
        )
        for it in res.get("items") or []:
            meta = get_purchase_category_meta(str(it.get("category") or "inne"))
            it["category_label"] = meta["label"]
            it["category_icon"] = meta["icon"]
            it["category_group"] = meta["group"]
        res["categories"] = list(PURCHASE_ITEM_CATEGORIES)
        return res

    def bulk_product_classifier_examples(self, body: dict[str, Any]) -> dict[str, Any]:
        from .purchase_categories import normalize_purchase_category  # noqa: PLC0415

        action = str(body.get("action") or "").strip().lower()
        norm_names = [str(x).strip() for x in (body.get("norm_names") or []) if str(x).strip()]
        if not norm_names:
            raise ValueError("Zaznacz co najmniej jeden wzorzec produktu")
        cat = ""
        if action == "set_category":
            cat = normalize_purchase_category(str(body.get("category") or ""))
            if not cat:
                raise ValueError("Wybierz prawidłową docelową kategorię produktu")
        res = self.ctx.pg.bulk_update_product_category_examples(norm_names, action=action, category=cat)
        clf = self._get_product_classifier()
        clf.reload_from_pg(warm_e5=False, compute_cv=True)
        clf._bump_redis_ver()
        self._invalidate_ledger_caches()
        return res

    def train_product_classifier_gemini(self, body: dict[str, Any]) -> dict[str, Any]:
        clf = self._get_product_classifier()
        gemini = getattr(self.ctx, "gemini", None)
        mode = str(body.get("mode") or "uncertain_and_inne").strip().lower()
        batch_size = int(body.get("batch_size") or 100)
        max_batches = int(body.get("max_batches") or 10)
        active_learning = bool(body.get("active_learning", True))
        apply_to_receipts = bool(body.get("apply_to_receipts", True))
        inc_v = bool(self.ctx.debug_mode)

        trk = getattr(self.ctx, "_job_tracker", None)
        if callable(trk):
            with trk().track(
                kind="product_classifier_gemini",
                label="Klasyfikator produktów (paczki Gemini + lokalny ML)",
                detail=f"Tryb: {mode} • paczka {batch_size} • limit {max_batches} zap.",
                tab="shopping",
                subtab="analytics",
                severity="purple",
                model="Gemini Batch + Lokalny ML",
                model_key="gemini",
                unit="produktów",
                stage="Przygotowanie paczek",
            ) as jh:
                res = clf.teach_with_gemini_batches(
                    self.ctx.pg,
                    gemini,
                    mode=mode,
                    batch_size=batch_size,
                    max_batches=max_batches,
                    active_learning=active_learning,
                    apply_to_receipts=apply_to_receipts,
                    include_vaults=inc_v,
                    progress_cb=lambda p: jh.update(
                        detail=p.get("detail"),
                        done=p.get("done"),
                        total=p.get("total"),
                        unit=p.get("unit"),
                        stage=p.get("stage"),
                    ),
                )
                jh.finish_done = int(res.get("products_learned") or 0)
                jh.finish_unit = "produktów"
                jh.finish_detail = (
                    f"Zapytania Gemini: {res.get('gemini_requests_sent', 0)} • "
                    f"wyuczono: {res.get('products_learned', 0)} • "
                    f"pominięto lokalnie ML: {res.get('skipped_by_active_learning', 0)} • "
                    f"„Inne”: {res.get('inne_before_occurrences', 0)} → {res.get('inne_after_occurrences', 0)}"
                )
        else:
            res = clf.teach_with_gemini_batches(
                self.ctx.pg,
                gemini,
                mode=mode,
                batch_size=batch_size,
                max_batches=max_batches,
                active_learning=active_learning,
                apply_to_receipts=apply_to_receipts,
                include_vaults=inc_v,
            )
        self._invalidate_ledger_caches()
        return res

    def reclassify_products_local(self, body: dict[str, Any] | None = None) -> dict[str, Any]:
        clf = self._get_product_classifier()
        inc_v = bool(self.ctx.debug_mode)
        warm_e5 = bool((body or {}).get("warm_e5", True))
        trk = getattr(self.ctx, "_job_tracker", None)
        if callable(trk):
            with trk().track(
                kind="product_classifier_local",
                label="Przeliczenie kategorii produktów (100% lokalny ML)",
                detail="Trening E5 + N-gram i przeliczenie paragonów (0 zapytań Gemini)…",
                tab="shopping",
                subtab="analytics",
                severity="blue",
                model="Lokalny ML (E5 + N-gram)",
                model_key="cpu",
                unit="paragonów",
                stage="Lokalna klasyfikacja",
            ) as jh:
                res = clf.reclassify_receipts_local(
                    self.ctx.pg,
                    include_vaults=inc_v,
                    warm_e5=warm_e5,
                    progress_cb=lambda p: jh.update(
                        detail=p.get("detail"),
                        done=p.get("done"),
                        total=p.get("total"),
                        unit=p.get("unit"),
                        stage=p.get("stage"),
                    ),
                )
                jh.finish_done = int(res.get("items_updated") or 0)
                jh.finish_unit = "pozycji"
                jh.finish_detail = (
                    f"Zaktualizowano {res.get('receipts_updated', 0)} par. ({res.get('items_updated', 0)} poz.) • "
                    f"ML uogólnił: {res.get('ml_generalized_items', 0)} • „Inne”: {res.get('inne_after_occurrences', 0)}"
                )
        else:
            res = clf.reclassify_receipts_local(self.ctx.pg, include_vaults=inc_v, warm_e5=warm_e5)
        self._invalidate_ledger_caches()
        return res

    def upsert_product_classifier_example(self, body: dict[str, Any]) -> dict[str, Any]:
        clf = self._get_product_classifier()
        raw_name = str(body.get("raw_name") or body.get("norm_name") or "").strip()
        cat = str(body.get("category") or "").strip()
        merch = str(body.get("merchant") or "").strip()
        row = clf.learn_manual(raw_name, cat, merchant=merch)
        self._invalidate_ledger_caches()
        return {"ok": True, "example": row}

    def delete_product_classifier_example(self, body: dict[str, Any]) -> dict[str, Any]:
        clf = self._get_product_classifier()
        norm_name = str(body.get("norm_name") or "").strip()
        deleted = clf.delete_example(norm_name)
        self._invalidate_ledger_caches()
        return {"ok": True, "deleted": deleted, "norm_name": norm_name}

    def save_product_classifier_config(self, body: dict[str, Any]) -> dict[str, Any]:
        clf = self._get_product_classifier()
        cfg = clf.save_config(body or {})
        return {"ok": True, "config": cfg}

    def save_receipt_ocr_settings(self, body: dict[str, Any]) -> dict[str, Any]:
        redis_cli = getattr(getattr(self.ctx, "privacy_store", None), "_r", None)
        updates: dict[str, Any] = {}
        if "engine" in body:
            updates["engine"] = body.get("engine")
        if "gemini_model" in body:
            updates["gemini_model"] = body.get("gemini_model")
        if "vault_local_only" in body:
            updates["vault_local_only"] = bool(body.get("vault_local_only"))
        cfg = save_receipt_ocr_config(redis_cli, updates)
        return {"ok": True, "receipt_ocr_config": cfg}

    def add_expense_entry(self, body: dict[str, Any]) -> dict[str, Any]:
        sc = str(body.get("scope") or "HOUSEHOLD")
        if sc.startswith("PRIVATE:") and not self.ctx.debug_mode:
            raise PermissionError("Dodawanie wydatku do sejfu wymaga trybu DEBUG")
        mgr = ExpenseManager(self.ctx.pg, on_changed=self._invalidate_ledger_caches)
        raw_rec_uri = str(body.get("receipt_asset_uri") or "").strip() or None
        raw_items = body.get("items") if isinstance(body.get("items"), list) else None
        raw_doc_type = str(body.get("document_type") or "").strip()
        raw_section = str(body.get("expense_section") or "").strip()
        default_src = (
            "invoice"
            if raw_doc_type == "invoice"
            else (
                "payment_confirmation"
                if raw_doc_type == "payment_confirmation"
                else ("bill_onetime" if raw_section == "bills" else ("receipt" if raw_rec_uri else "manual"))
            )
        )
        exp = mgr.add_expense(
            title=str(body.get("title") or ""),
            amount=body.get("amount"),
            currency=str(body.get("currency") or "PLN"),
            category=str(body.get("category") or ""),
            merchant=str(body.get("merchant") or ""),
            scope=sc,
            paid_by=str(body.get("paid_by") or "przemek"),
            payer_splits=body.get("payer_splits"),
            beneficiary=str(body.get("beneficiary") or ""),
            expense_date=body.get("expense_date") or None,
            source=str(body.get("source") or default_src),
            expense_section=raw_section,
            document_type=raw_doc_type,
            document_number=str(body.get("document_number") or ""),
            receipt_asset_uri=raw_rec_uri,
            vehicle_id=body.get("vehicle_id"),
            vehicle_expense_type=str(body.get("vehicle_expense_type") or ""),
            odometer_km=body.get("odometer_km"),
            fuel_liters=body.get("fuel_liters"),
            valid_until=body.get("valid_until"),
            items=raw_items,
            notes=str(body.get("notes") or ""),
        )
        return {"ok": True, "expense": exp}

    def update_expense_entry(self, body: dict[str, Any]) -> dict[str, Any]:
        eid = int(body.get("expense_id") or 0)
        if not eid:
            raise ValueError("Wymagane expense_id")
        sc = body.get("scope")
        if isinstance(sc, str) and sc.startswith("PRIVATE:") and not self.ctx.debug_mode:
            raise PermissionError("Przeniesienie wydatku do sejfu wymaga trybu DEBUG")
        mgr = ExpenseManager(self.ctx.pg, on_changed=self._invalidate_ledger_caches)
        kw: dict[str, Any] = {
            "title": body.get("title"),
            "currency": body.get("currency"),
            "category": body.get("category"),
            "merchant": body.get("merchant"),
            "scope": sc,
            "paid_by": body.get("paid_by"),
            "beneficiary": body.get("beneficiary"),
            "expense_date": body.get("expense_date"),
            "expense_section": body.get("expense_section"),
            "document_type": body.get("document_type"),
            "document_number": body.get("document_number"),
            "notes": body.get("notes"),
            "include_vaults": bool(self.ctx.debug_mode),
        }
        if "amount" in body:
            kw["amount"] = body.get("amount")
        if "payer_splits" in body:
            kw["payer_splits"] = body.get("payer_splits")
        if "receipt_asset_uri" in body:
            kw["receipt_asset_uri"] = body.get("receipt_asset_uri")
        if "items" in body and isinstance(body.get("items"), list):
            kw["items"] = body.get("items")
        for opt_k in ("vehicle_id", "vehicle_expense_type", "odometer_km", "fuel_liters", "valid_until"):
            if opt_k in body:
                kw[opt_k] = body.get(opt_k)
        exp = mgr.update_expense(eid, **kw)
        return {"ok": True, "expense": exp}

    def parse_uploaded_receipt(self, body: dict[str, Any]) -> dict[str, Any]:
        """Store an uploaded receipt/invoice/payment confirmation/PDF in AssetStore, run OCR, and auto-categorize."""
        sc = str(body.get("scope") or "HOUSEHOLD")
        if sc.startswith("PRIVATE:") and not self.ctx.debug_mode:
            raise PermissionError("Dodawanie dokumentu do sejfu wymaga trybu DEBUG")

        raw_b64 = str(body.get("image_b64") or body.get("file_b64") or "").strip()
        if not raw_b64:
            raise ValueError("Brak pliku dokumentu (image_b64)")
        mime = str(body.get("mime") or "image/jpeg").split(";", 1)[0].strip().lower()
        if raw_b64.startswith("data:"):
            hdr, _, rest = raw_b64.partition(",")
            raw_b64 = rest.strip()
            m_hdr = re.match(r"^data:([^;]+);base64$", hdr.strip(), re.IGNORECASE)
            if m_hdr:
                mime = m_hdr.group(1).strip().lower()
        filename = str(body.get("filename") or "dokument.jpg").strip()[:120]
        if mime == "application/octet-stream" and filename.lower().endswith(".pdf"):
            mime = "application/pdf"
        if not (mime.startswith("image/") or mime == "application/pdf"):
            raise ValueError(f"Plik musi być obrazem (JPG/PNG/WebP) lub dokumentem PDF (otrzymano {mime!r})")

        try:
            raw_bytes = base64.b64decode(raw_b64, validate=False)
        except Exception as exc:
            raise ValueError(f"Nieprawidłowe dane base64 pliku: {exc}") from exc
        if not raw_bytes:
            raise ValueError("Przesłany plik jest pusty")
        if len(raw_bytes) > 15 * 1024 * 1024:
            raise ValueError("Plik przekracza maksymalny rozmiar 15 MiB")

        stored = self.ctx.asset_store.save_bytes(
            raw_bytes,
            category="receipts",
            mime=mime,
            source_ref=f"admin-upload:{uuid.uuid4().hex[:12]}",
            metadata={"platform": "admin", "kind": "receipt", "filename": filename},
        )

        parsed: dict[str, Any] = {}
        ocr_ok = False
        ocr_error = ""
        redis_cli = getattr(getattr(self.ctx, "privacy_store", None), "_r", None)
        req_engine = str(body.get("ocr_engine") or "").strip().lower() or None
        if req_engine == "auto":
            req_engine = None
        if bool(body.get("run_ocr", True)):
            try:
                clean_b64 = base64.b64encode(raw_bytes).decode("ascii")
                parsed = SignalConnector.parse_receipt_auto(
                    image_b64=clean_b64,
                    mime=mime,
                    local_llm=getattr(self.ctx, "llm", None),
                    gemini_client=getattr(self.ctx, "gemini", None),
                    engine=req_engine,
                    scope=sc,
                    redis_client=redis_cli,
                )
                ocr_ok = bool(parsed)
                if ocr_ok:
                    try:
                        self.ctx.asset_store.update_metadata(stored.local_uri, {"receipt": parsed})
                    except Exception:
                        pass
            except Exception as exc:
                ocr_error = str(exc)
                log.warning("Admin document OCR failed (file still stored locally): %s", exc)

        vehicles: list[dict[str, Any]] = []
        try:
            if getattr(self.ctx, "pg", None) is not None and hasattr(self.ctx.pg, "_tx"):
                vehicles = VehicleManager(self.ctx.pg).list_vehicles(active_only=True, include_vaults=bool(self.ctx.debug_mode))
        except Exception:
            vehicles = []

        auto_categorize = bool(body.get("auto_categorize", True))
        req_section = str(body.get("target_section") or body.get("expense_section") or "").strip().lower()
        clf = classify_scanned_document(parsed, filename=filename, vehicles=vehicles)
        if not auto_categorize and req_section in EXPENSE_SECTIONS:
            clf["expense_section"] = req_section
            clf["section_label"] = EXPENSE_SECTION_LABELS.get(req_section, req_section)
        elif req_section in EXPENSE_SECTIONS:
            clf["expense_section"] = req_section
            clf["section_label"] = EXPENSE_SECTION_LABELS.get(req_section, req_section)

        merchant = str(parsed.get("merchant") or parsed.get("store") or "").strip()
        doc_lbl = clf.get("document_type_label") or "Paragon"
        if clf["expense_section"] == "vehicles" and clf.get("vehicle_expense_type_label"):
            title = f"{clf['vehicle_expense_type_label']}: {merchant}" if merchant else clf["vehicle_expense_type_label"]
        else:
            title = f"{doc_lbl}: {merchant}" if merchant else f"{doc_lbl} ({Path(filename).stem[:40]})"
        amount = parsed.get("total")
        currency = str(parsed.get("currency") or "PLN").strip().upper()[:8] or "PLN"
        items = list(parsed.get("items") or [])
        items_hint = " ".join(str(it.get("name") or it.get("raw_name") or "") for it in items[:12] if isinstance(it, dict))
        parsed_cat = str(parsed.get("category") or "").strip().lower()
        explicit_cat = (
            str(body.get("category") or "").strip().lower()
            or (clf.get("category") if auto_categorize else "")
            or (parsed_cat if parsed_cat in EXPENSE_CATEGORIES else "")
        )
        category = guess_expense_category(f"{title} {items_hint}", merchant, explicit_cat)
        exp_date = str(parsed.get("date") or dt.date.today().isoformat())[:10]
        eff_payer = normalize_payer(body.get("paid_by") or "przemek")
        eff_ben = normalize_beneficiary(
            body.get("beneficiary") or "",
            scope=sc,
            category=category,
            title=title,
            merchant=merchant,
        )
        ocr_backend = str(parsed.get("ocr_backend") or "")
        ocr_model = str(parsed.get("ocr_model") or "")
        ocr_lbl = f"Gemini ({ocr_model})" if ocr_backend == "gemini" else (f"Gemma ({ocr_model})" if ocr_model else "OCR")
        note_parts = [f"{doc_lbl} wgrany w Panelu Admina ({ocr_lbl})" if ocr_ok else f"{doc_lbl} wgrany w Panelu Admina"]
        if clf.get("document_number"):
            note_parts.append(f"nr: {clf['document_number']}")
        if parsed.get("payment_method"):
            note_parts.append(f"płatność: {parsed['payment_method']}")
        if parsed.get("needs_review"):
            note_parts.append("⚠️ różnica sumy pozycji — sprawdź kwotę")

        suggested = {
            "title": title,
            "amount": amount,
            "currency": currency,
            "merchant": merchant,
            "category": category,
            "expense_section": clf["expense_section"],
            "expense_section_label": clf["section_label"],
            "document_type": clf["document_type"],
            "document_type_label": clf["document_type_label"],
            "document_number": clf.get("document_number") or "",
            "source": clf.get("source") or "receipt",
            "due_date": clf.get("due_date"),
            "is_recurring_hint": bool(clf.get("is_recurring_hint")),
            "suggested_cadence": clf.get("suggested_cadence"),
            "vehicle_id": clf.get("vehicle_id"),
            "vehicle_name": clf.get("vehicle_name"),
            "vehicle_expense_type": clf.get("vehicle_expense_type"),
            "vehicle_expense_type_label": clf.get("vehicle_expense_type_label"),
            "fuel_liters": clf.get("fuel_liters"),
            "odometer_km": clf.get("odometer_km"),
            "license_plate": clf.get("license_plate"),
            "valid_until": clf.get("valid_until"),
            "expense_date": exp_date,
            "paid_by": eff_payer,
            "beneficiary": eff_ben,
            "scope": sc,
            "items": items,
            "items_sum": parsed.get("items_sum"),
            "needs_review": bool(parsed.get("needs_review")),
            "payment_method": parsed.get("payment_method"),
            "receipt_asset_uri": stored.local_uri,
            "ocr_backend": ocr_backend or None,
            "ocr_model": ocr_model or None,
            "ocr_fallback_used": bool(parsed.get("ocr_fallback_used")),
            "ocr_fallback_reason": parsed.get("ocr_fallback_reason"),
            "notes": " • ".join(note_parts),
        }

        saved_exp: dict[str, Any] | None = None
        if bool(body.get("auto_save", False)) and amount is not None and float(amount) > 0:
            mgr = ExpenseManager(self.ctx.pg, on_changed=self._invalidate_ledger_caches)
            saved_exp = mgr.add_expense(
                title=suggested["title"],
                amount=suggested["amount"],
                currency=suggested["currency"],
                category=suggested["category"],
                merchant=suggested["merchant"],
                scope=sc,
                paid_by=eff_payer,
                beneficiary=eff_ben,
                expense_date=exp_date,
                source=suggested["source"],
                expense_section=suggested["expense_section"],
                document_type=suggested["document_type"],
                document_number=suggested["document_number"],
                vehicle_id=suggested["vehicle_id"],
                vehicle_expense_type=suggested["vehicle_expense_type"] or "",
                odometer_km=suggested["odometer_km"],
                fuel_liters=suggested["fuel_liters"],
                valid_until=suggested["valid_until"],
                receipt_asset_uri=stored.local_uri,
                items=items,
                notes=suggested["notes"],
            )

        return {
            "ok": True,
            "ocr_ok": ocr_ok,
            "ocr_error": ocr_error or None,
            "ocr_backend": ocr_backend or None,
            "ocr_model": ocr_model or None,
            "ocr_fallback_used": bool(parsed.get("ocr_fallback_used")),
            "ocr_fallback_reason": parsed.get("ocr_fallback_reason"),
            "saved": saved_exp is not None,
            "expense": saved_exp,
            "classification": clf,
            "parsed": parsed,
            "suggested": suggested,
            "asset": {
                "local_uri": stored.local_uri,
                "mime": stored.mime,
                "size_bytes": stored.size_bytes,
                "sha256": stored.sha256,
            },
        }

    def bulk_expenses_action(self, body: dict[str, Any]) -> dict[str, Any]:
        ids = [int(x) for x in (body.get("expense_ids") or []) if str(x).isdigit()]
        if not ids:
            raise ValueError("Zaznacz przynajmniej jeden wydatek")
        act = str(body.get("action") or "").strip().lower()
        mgr = ExpenseManager(self.ctx.pg, on_changed=self._invalidate_ledger_caches)
        inc_v = bool(self.ctx.debug_mode)
        changed = 0
        if act == "delete":
            changed = int(mgr.delete_expenses(ids, include_vaults=inc_v).get("deleted") or 0)
        elif act == "set_category":
            cat = str(body.get("category") or "inne")
            for eid in ids:
                try:
                    mgr.update_expense(eid, category=cat, include_vaults=inc_v)
                    changed += 1
                except Exception:
                    continue
        elif act == "set_section":
            sec = normalize_expense_section(body.get("expense_section") or body.get("section") or "purchases")
            for eid in ids:
                try:
                    mgr.update_expense(eid, expense_section=sec, include_vaults=inc_v)
                    changed += 1
                except Exception:
                    continue
        elif act == "set_document_type":
            dt_v = normalize_document_type(body.get("document_type") or "other")
            for eid in ids:
                try:
                    mgr.update_expense(eid, document_type=dt_v, include_vaults=inc_v)
                    changed += 1
                except Exception:
                    continue
        elif act == "set_vehicle":
            vid = body.get("vehicle_id")
            for eid in ids:
                try:
                    mgr.update_expense(eid, vehicle_id=vid, expense_section=("vehicles" if vid not in (None, "", 0, "0", "none") else None), include_vaults=inc_v)
                    changed += 1
                except Exception:
                    continue
        elif act == "set_vehicle_expense_type":
            vet = normalize_vehicle_expense_type(body.get("vehicle_expense_type") or "other")
            for eid in ids:
                try:
                    mgr.update_expense(eid, vehicle_expense_type=vet, expense_section="vehicles", include_vaults=inc_v)
                    changed += 1
                except Exception:
                    continue
        elif act == "set_payer":
            payer = str(body.get("paid_by") or "przemek")
            p_splits = body.get("payer_splits") if "payer_splits" in body else []
            for eid in ids:
                try:
                    mgr.update_expense(eid, paid_by=payer, payer_splits=p_splits, include_vaults=inc_v)
                    changed += 1
                except Exception:
                    continue
        elif act == "set_beneficiary":
            ben = str(body.get("beneficiary") or "wspolne")
            for eid in ids:
                try:
                    mgr.update_expense(eid, beneficiary=ben, include_vaults=inc_v)
                    changed += 1
                except Exception:
                    continue
        elif act == "set_scope":
            sc = str(body.get("scope") or "HOUSEHOLD")
            for eid in ids:
                try:
                    mgr.update_expense(eid, scope=sc, include_vaults=inc_v)
                    changed += 1
                except Exception:
                    continue
        else:
            raise ValueError(f"Nieznana akcja masowa wydatków: {act!r}")
        return {"ok": True, "action": act, "changed": changed}

    def add_recurring_expense(self, body: dict[str, Any]) -> dict[str, Any]:
        sc = str(body.get("scope") or "HOUSEHOLD")
        if sc.startswith("PRIVATE:") and not self.ctx.debug_mode:
            raise PermissionError("Dodawanie opłaty do sejfu wymaga trybu DEBUG")
        mgr = ExpenseManager(self.ctx.pg, on_changed=self._invalidate_ledger_caches)
        raw_amt = None if bool(body.get("is_variable_amount")) else body.get("amount")
        rec = mgr.add_recurring(
            title=str(body.get("title") or ""),
            amount=raw_amt,
            currency=str(body.get("currency") or "PLN"),
            category=str(body.get("category") or "dom i rachunki"),
            merchant=str(body.get("merchant") or ""),
            scope=sc,
            paid_by=str(body.get("paid_by") or "przemek"),
            payer_splits=body.get("payer_splits"),
            beneficiary=str(body.get("beneficiary") or ""),
            cadence=str(body.get("cadence") or "monthly"),
            interval_count=int(body.get("interval_count") or 1),
            day_of_month=body.get("day_of_month"),
            start_date=body.get("start_date") or None,
            end_date=body.get("end_date") or None,
            next_due_date=body.get("next_due_date") or None,
            auto_log=bool(body.get("auto_log", True)),
            remind_days_before=int(body.get("remind_days_before") if body.get("remind_days_before") is not None else 3),
            vehicle_id=body.get("vehicle_id"),
            vehicle_expense_type=str(body.get("vehicle_expense_type") or ""),
            notes=str(body.get("notes") or ""),
            amount_history=body.get("amount_history"),
        )
        return {"ok": True, "recurring": rec}

    def update_recurring_expense(self, body: dict[str, Any]) -> dict[str, Any]:
        rid = int(body.get("recurring_id") or 0)
        if not rid:
            raise ValueError("Wymagane recurring_id")
        sc = body.get("scope")
        if isinstance(sc, str) and sc.startswith("PRIVATE:") and not self.ctx.debug_mode:
            raise PermissionError("Przeniesienie opłaty do sejfu wymaga trybu DEBUG")
        mgr = ExpenseManager(self.ctx.pg, on_changed=self._invalidate_ledger_caches)
        kw: dict[str, Any] = {
            "title": body.get("title"),
            "currency": body.get("currency"),
            "category": body.get("category"),
            "merchant": body.get("merchant"),
            "scope": sc,
            "paid_by": body.get("paid_by"),
            "beneficiary": body.get("beneficiary"),
            "cadence": body.get("cadence"),
            "interval_count": body.get("interval_count"),
            "next_due_date": body.get("next_due_date"),
            "auto_log": body.get("auto_log"),
            "remind_days_before": body.get("remind_days_before"),
            "active": body.get("active"),
            "notes": body.get("notes"),
            "include_vaults": bool(self.ctx.debug_mode),
        }
        if bool(body.get("is_variable_amount")):
            kw["amount"] = None
        elif "amount" in body:
            kw["amount"] = body.get("amount")
        if "payer_splits" in body:
            kw["payer_splits"] = body.get("payer_splits")
        if "amount_history" in body:
            kw["amount_history"] = body.get("amount_history")
        if body.get("amount_effective_from"):
            kw["amount_effective_from"] = body.get("amount_effective_from")
        if body.get("amount_change_note"):
            kw["amount_change_note"] = str(body.get("amount_change_note") or "")
        for opt_k in ("day_of_month", "start_date", "end_date", "vehicle_id", "vehicle_expense_type"):
            if opt_k in body:
                kw[opt_k] = body.get(opt_k)
        rec = mgr.update_recurring(rid, **kw)
        return {"ok": True, "recurring": rec}

    def log_recurring_expense_now(self, body: dict[str, Any]) -> dict[str, Any]:
        rid = int(body.get("recurring_id") or 0)
        if not rid:
            raise ValueError("Wymagane recurring_id")
        mgr = ExpenseManager(self.ctx.pg, on_changed=self._invalidate_ledger_caches)
        log_kw: dict[str, Any] = {
            "amount": body.get("amount"),
            "as_of": body.get("expense_date") or body.get("as_of") or None,
            "paid_by": body.get("paid_by") or None,
            "beneficiary": body.get("beneficiary") or None,
            "notes": body.get("notes"),
            "update_rule_amount": bool(body.get("update_rule_amount", False)),
            "update_rule_effective_from": body.get("update_rule_effective_from") or None,
            "update_rule_note": str(body.get("update_rule_note") or ""),
            "include_vaults": bool(self.ctx.debug_mode),
        }
        if "payer_splits" in body:
            log_kw["payer_splits"] = body.get("payer_splits")
        res = mgr.log_recurring_now(rid, **log_kw)
        return {"ok": True, **res}

    def bulk_recurring_action(self, body: dict[str, Any]) -> dict[str, Any]:
        ids = [int(x) for x in (body.get("recurring_ids") or []) if str(x).isdigit()]
        if not ids:
            raise ValueError("Zaznacz przynajmniej jeden wydatek powtarzalny")
        act = str(body.get("action") or "").strip().lower()
        mgr = ExpenseManager(self.ctx.pg, on_changed=self._invalidate_ledger_caches)
        inc_v = bool(self.ctx.debug_mode)
        changed = 0
        skipped_variable = 0
        if act == "delete":
            changed = int(mgr.delete_recurring(ids, include_vaults=inc_v).get("deleted") or 0)
        elif act in ("activate", "pause"):
            for rid in ids:
                try:
                    mgr.update_recurring(rid, active=(act == "activate"), include_vaults=inc_v)
                    changed += 1
                except Exception:
                    continue
        elif act == "set_payer":
            payer = str(body.get("paid_by") or "przemek")
            p_splits = body.get("payer_splits") if "payer_splits" in body else []
            for rid in ids:
                try:
                    mgr.update_recurring(rid, paid_by=payer, payer_splits=p_splits, include_vaults=inc_v)
                    changed += 1
                except Exception:
                    continue
        elif act == "set_beneficiary":
            ben = str(body.get("beneficiary") or "dom")
            for rid in ids:
                try:
                    mgr.update_recurring(rid, beneficiary=ben, include_vaults=inc_v)
                    changed += 1
                except Exception:
                    continue
        elif act == "log_now":
            for rid in ids:
                try:
                    mgr.log_recurring_now(rid, include_vaults=inc_v)
                    changed += 1
                except ValueError:
                    skipped_variable += 1
                except Exception:
                    continue
        else:
            raise ValueError(f"Nieznana akcja masowa wydatków powtarzalnych: {act!r}")
        return {"ok": True, "action": act, "changed": changed, "skipped_variable": skipped_variable}

    def export_expenses_csv(
        self,
        *,
        month: str = "",
        year: str = "",
        scope: str = "",
        section: str = "",
        document_type: str = "",
        vehicle_id: str = "",
        vehicle_expense_type: str = "",
        category: str = "",
        paid_by: str = "",
        beneficiary: str = "",
        source: str = "",
        q: str = "",
        date_from: str = "",
        date_to: str = "",
    ) -> tuple[bytes, str]:
        mgr = ExpenseManager(self.ctx.pg)
        items = mgr.list_expenses(
            month=(month if not (date_from or date_to or year) else ""),
            year=(year if not (date_from or date_to) else ""),
            date_from=date_from,
            date_to=date_to,
            category=category,
            scope=scope,
            section=(section if section != "all" else ""),
            document_type=document_type,
            vehicle_id=vehicle_id,
            vehicle_expense_type=vehicle_expense_type,
            paid_by=paid_by,
            beneficiary=beneficiary,
            source=source,
            q=q,
            include_vaults=bool(self.ctx.debug_mode),
            limit=5000,
        )
        buf = io.StringIO()
        writer = csv.writer(buf, delimiter=";")
        writer.writerow([
            "ID", "Data", "Sekcja", "Typ dokumentu", "Nr dokumentu", "Opis", "Sklep/Odbiorca",
            "Kwota", "Waluta", "Kategoria", "Pojazd", "Typ kosztu pojazdu", "Przebieg km", "Paliwo L",
            "Płatnik", "Dotyczy", "Zakres", "Źródło", "Załącznik", "Pozycje (ilość/waga)", "Notatka",
        ])
        for x in items:
            items_txt = "; ".join(
                s for s in (
                    SignalConnector.format_receipt_item_compact(it, x.get("currency") or "PLN")
                    for it in (x.get("items") or [])
                ) if s
            )
            writer.writerow(
                [
                    x["expense_id"],
                    x.get("expense_date") or "",
                    x.get("expense_section_label") or x.get("expense_section") or "",
                    x.get("document_type_label") or x.get("document_type") or "",
                    x.get("document_number") or "",
                    x.get("title") or "",
                    x.get("merchant") or "",
                    f"{float(x['amount']):.2f}".replace(".", ","),
                    x.get("currency") or "PLN",
                    x.get("category") or "",
                    x.get("vehicle_name") or "",
                    x.get("vehicle_expense_type_label") or x.get("vehicle_expense_type") or "",
                    x.get("odometer_km") if x.get("odometer_km") is not None else "",
                    f"{float(x['fuel_liters']):.3f}".replace(".", ",") if x.get("fuel_liters") is not None else "",
                    format_payer_splits_label(
                        str(x.get("paid_by") or ""),
                        x.get("payer_splits"),
                        currency=str(x.get("currency") or "PLN"),
                        include_amounts=True,
                    ) if x.get("is_split_payer") else (x.get("paid_by") or ""),
                    x.get("beneficiary_label") or x.get("beneficiary") or "",
                    x.get("scope") or "",
                    x.get("source") or "",
                    x.get("receipt_asset_uri") or "",
                    items_txt,
                    x.get("notes") or "",
                ]
            )
        tag = (
            f"{date_from}_{date_to}"
            if (date_from or date_to)
            else (year or month or (section or "all"))
        )
        fname = f"alfred-wydatki-{re.sub(r'[^0-9A-Za-z_-]+', '-', tag)}.csv"
        return ("\ufeff" + buf.getvalue()).encode("utf-8"), fname

    def materialize_recurring_now(self) -> dict[str, Any]:
        mgr = ExpenseManager(self.ctx.pg, on_changed=self._invalidate_ledger_caches)
        return {"ok": True, **mgr.materialize_due_recurring()}

    def backfill_recurring_expenses(self, body: dict[str, Any]) -> dict[str, Any]:
        mgr = ExpenseManager(self.ctx.pg, on_changed=self._invalidate_ledger_caches)
        date_from = str(body.get("date_from") or "").strip()
        if not date_from:
            raise ValueError("Podaj datę początkową (date_from) dla backfillu opłat stałych.")
        date_to = str(body.get("date_to") or "").strip() or None
        raw_ids = body.get("recurring_ids")
        rids = [int(x) for x in raw_ids if str(x).strip().isdigit()] if isinstance(raw_ids, list) else None
        raw_ov = body.get("amount_overrides")
        return mgr.backfill_recurring_expenses(
            date_from=date_from,
            date_to=date_to,
            recurring_ids=rids if rids else None,
            amount_overrides=raw_ov if isinstance(raw_ov, Mapping) else None,
            respect_start_date=bool(body.get("respect_start_date", False)),
            include_inactive=bool(body.get("include_inactive", False)),
            dry_run=bool(body.get("dry_run", False)),
            include_vaults=bool(self.ctx.debug_mode),
        )

    def get_utilities_analytics(
        self,
        *,
        utility_type: str = "gas",
        period_mode: str = "rolling_12m",
        year: str = "",
        include_forecasts: bool = True,
        include_interest_notes: bool = False,
        allocation_mode: str = "period",
        agreement_number: str = "",
        scope: str = "",
    ) -> dict[str, Any]:
        mgr = ExpenseManager(self.ctx.pg)
        res = mgr.get_utilities_analytics(
            utility_type=utility_type or "gas",
            period_mode=period_mode or "rolling_12m",
            year=year or None,
            include_forecasts=bool(include_forecasts),
            include_interest_notes=bool(include_interest_notes),
            allocation_mode=allocation_mode or "period",
            agreement_number=agreement_number or "",
            scope=scope,
            include_vaults=bool(self.ctx.debug_mode),
        )
        # Attach connected myORLEN & Mój TAURON account statuses for 1-click sync right from the Media tab
        myorlen_accounts = []
        tauron_accounts = []
        if hasattr(self.ctx.pg, "list_receipt_provider_accounts"):
            try:
                for a in self.ctx.pg.list_receipt_provider_accounts():
                    prov_a = str(a.get("provider") or "").lower()
                    item_a = {
                        "account_id": a.get("account_id"),
                        "provider": prov_a,
                        "label": a.get("label"),
                        "status": a.get("status"),
                        "last_sync_at": a.get("last_sync_at"),
                    }
                    if prov_a == "myorlen":
                        myorlen_accounts.append(item_a)
                    elif prov_a == "tauron":
                        tauron_accounts.append(item_a)
            except Exception:
                pass
        res["myorlen_accounts"] = myorlen_accounts
        res["tauron_accounts"] = tauron_accounts
        res["utility_accounts"] = [*myorlen_accounts, *tauron_accounts]
        res["debug_mode"] = bool(self.ctx.debug_mode)
        return res

    def book_pending_utility_forecast(self, body: dict[str, Any]) -> dict[str, Any]:
        """Manually book a pending unpaid utility forecast (idempotent with future portal syncs)."""
        aid = int(body.get("account_id") or 0)
        if aid <= 0:
            raise ValueError("Podaj poprawne account_id konta mediów")
        mgr = ExpenseManager(self.ctx.pg, on_changed=self._invalidate_ledger_caches)
        return mgr.book_pending_utility_forecast(
            account_id=aid,
            external_key=str(body.get("external_key") or "").strip(),
            document_number=str(body.get("document_number") or "").strip(),
            paid_date=body.get("paid_date") or None,
            amount=body.get("amount"),
            paid_by=str(body.get("paid_by") or "").strip() or None,
            include_vaults=bool(self.ctx.debug_mode),
        )

    def sync_expenses_signal_board(self, *, month: str = "", force_new: bool = False) -> dict[str, Any]:
        board, hh = self._signal_board()
        if hh is None or board.signal is None or getattr(board.signal, "dry_run", True):
            return {"ok": False, "error": "Brak skonfigurowanej grupy domowej Signal"}
        eff_m = month.strip() if (month and re.fullmatch(r"\d{4}-\d{2}", month.strip())) else dt.date.today().strftime("%Y-%m")
        text = ExpenseManager(self.ctx.pg).format_signal_board(month=eff_m, scope="HOUSEHOLD")
        res = board.upsert_board_message(
            board_key=f"household:expenses:{eff_m}",
            target_chat=hh[0],
            text=text,
            is_group=True,
            force_new=force_new,
        )
        return {"ok": True, "result": res}

    # ------------------------------------------------------------------
    # 16. Executive Homepage Summary (Single fast call for #tab-home)
    # ------------------------------------------------------------------

    def get_home_summary(self) -> dict[str, Any]:
        """Aggregate all high-signal dashboard data for the default Homepage in one fast call."""
        t0 = time.monotonic()
        now = dt.datetime.now().astimezone()
        header = self.ctx.header_status()
        presence = self.get_presence_status()
        audit = self.get_audit_summary()
        quota = self.get_gemini_quota_status()
        zones_map = self.get_audio_zones_map()
        bio_sum = self.ctx.biometrics_storage_summary()

        # Memory & Inbox quick counts (strictly respecting debug_mode)
        mem_stats: dict[str, Any] = {}
        try:
            mem_stats = self.ctx.pg.admin_memory_stats(include_vaults=self.ctx.debug_mode)
        except Exception:
            pass

        inbox_counts = {"unconfirmed_l3": 0, "missing_l2_emb": 0, "missing_l3_emb": 0, "uncompressed_chats": 0}
        recent_activity: list[dict[str, Any]] = []
        if hasattr(self.ctx.pg, "_tx"):
            scope_clause = "" if self.ctx.debug_mode else "AND scope = 'HOUSEHOLD' AND NOT ('SECRET' = ANY(flags))"
            try:
                with self.ctx.pg._tx() as cur:
                    cur.execute(f"SELECT COUNT(*) FROM memory_l3 WHERE confirmed = FALSE {scope_clause}")
                    inbox_counts["unconfirmed_l3"] = int((cur.fetchone() or (0,))[0] or 0)
                    cur.execute(f"SELECT COUNT(*) FROM memory_l2 WHERE embedding IS NULL {scope_clause}")
                    inbox_counts["missing_l2_emb"] = int((cur.fetchone() or (0,))[0] or 0)
                    cur.execute(f"SELECT COUNT(*) FROM memory_l3 WHERE embedding IS NULL {scope_clause}")
                    inbox_counts["missing_l3_emb"] = int((cur.fetchone() or (0,))[0] or 0)
                    cur.execute(f"SELECT COUNT(*) FROM messages_archive WHERE NOT compressed_to_l2 {scope_clause}")
                    inbox_counts["uncompressed_chats"] = int((cur.fetchone() or (0,))[0] or 0)

                    # Recent 6 L2 threads / messages highlights
                    cur.execute(
                        f"""
                        SELECT session_id, zone, scope, active_topic, updated_at
                        FROM memory_l2
                        WHERE 1=1 {scope_clause}
                        ORDER BY updated_at DESC
                        LIMIT 4
                        """
                    )
                    for r in cur.fetchall():
                        recent_activity.append(
                            {
                                "kind": "l2",
                                "id": r[0],
                                "zone": r[1],
                                "scope": r[2],
                                "title": r[3] or r[0],
                                "ts": _iso_or_none(r[4]),
                            }
                        )
                    cur.execute(
                        f"""
                        SELECT msg_id, platform, chat_id, chat_name, sender_name, scope, content, sent_at
                        FROM messages_archive
                        WHERE 1=1 {scope_clause}
                        ORDER BY sent_at DESC
                        LIMIT 4
                        """
                    )
                    for r in cur.fetchall():
                        recent_activity.append(
                            {
                                "kind": "message",
                                "id": int(r[0]),
                                "platform": r[1],
                                "chat_id": r[2],
                                "chat_name": r[3],
                                "sender": r[4],
                                "scope": r[5],
                                "title": f"{r[3]} ({r[4]}): {str(r[6] or '')[:90]}",
                                "ts": _iso_or_none(r[7]),
                            }
                        )
            except Exception:
                pass
        recent_activity.sort(key=lambda x: str(x.get("ts") or ""), reverse=True)

        # Upcoming meetings & active action_today tasks (no blocking remote iCal refresh, skip notifications)
        pro_ov: dict[str, Any] = {}
        try:
            try:
                pro_ov = self.ctx.proactive_overview(days=14, force_refresh_calendar=False, include_notifications=False)
            except TypeError:
                try:
                    pro_ov = self.ctx.proactive_overview(days=14, force_refresh_calendar=False)
                except TypeError:
                    pro_ov = self.ctx.proactive_overview(force_refresh_calendar=False)
        except Exception:
            pass

        # Bridges health summary (20s cached parallel probes)
        bridges_health: dict[str, Any] = {}
        try:
            bridges_health = self.ctx.bridge_monitor.check_all()
        except Exception:
            pass

        # TTS active summary (zero disk scan!)
        tts_cfg: dict[str, Any] = {}
        try:
            if hasattr(self.ctx, "_effective_global_tts"):
                tts_cfg = self.ctx._effective_global_tts()
            elif hasattr(self.ctx, "get_tts_config"):
                tts_cfg = self.ctx.get_tts_config()
        except Exception:
            pass

        # Biometrics enrolled count & clusters
        enrolled_cnt = 0
        try:
            sid = self.ctx.get_speaker_identifier()
            if sid is not None:
                with sid._lock:
                    enrolled_cnt = len(sid.profiles)
        except Exception:
            pass

        # Build prioritized "Requires Attention" list
        attention: list[dict[str, Any]] = []
        for jb in (header.get("active_jobs") or {}).get("items") or []:
            attention.append(
                {
                    "severity": jb.get("severity") or "blue",
                    "icon": "⚙️",
                    "title": jb.get("label"),
                    "detail": jb.get("detail"),
                    "tab": jb.get("tab") or "overview",
                    "subtab": jb.get("subtab") or "",
                    "action": "Podgląd",
                }
            )
        down_bridges = [k for k, v in bridges_health.items() if (v or {}).get("status") != "ok"]
        if down_bridges:
            attention.append(
                {
                    "severity": "err",
                    "icon": "📡",
                    "title": f"Nieaktywne mostki: {', '.join(down_bridges)}",
                    "detail": "Sprawdź połączenie w zakładce Komunikatory",
                    "tab": "bridges",
                    "subtab": "accounts",
                    "action": "Sprawdź",
                }
            )
        cl_cnt = int(bio_sum.get("unknown_clusters") or 0)
        if cl_cnt > 0:
            attention.append(
                {
                    "severity": "warn",
                    "icon": "🔍",
                    "title": f"Nieznani mówcy do przypisania: {cl_cnt} (Osoba#)",
                    "detail": "Przypisz głos do osoby z Katalogu, aby zaktualizować pamięć wstecz",
                    "tab": "biometrics",
                    "subtab": "clusters",
                    "action": "Przypisz",
                }
            )
        inb_clips = int(bio_sum.get("unassigned_inbox_clips") or 0)
        if inb_clips > 0:
            attention.append(
                {
                    "severity": "warn",
                    "icon": "📥",
                    "title": f"Biometria post factum: {inb_clips} nagrań czeka",
                    "detail": "Odsłuchaj i przypisz nierozpoznane wypowiedzi",
                    "tab": "biometrics",
                    "subtab": "inbox",
                    "action": "Otwórz",
                }
            )
        if inbox_counts["unconfirmed_l3"] > 0:
            attention.append(
                {
                    "severity": "warn",
                    "icon": "📬",
                    "title": f"Fakty L3 do zatwierdzenia: {inbox_counts['unconfirmed_l3']}",
                    "detail": "Zweryfikuj nowe kandydatury w Skrzynce wiedzy",
                    "tab": "memory",
                    "subtab": "inbox",
                    "action": "Zweryfikuj",
                }
            )
        miss_vec = inbox_counts["missing_l2_emb"] + inbox_counts["missing_l3_emb"]
        if miss_vec > 0:
            attention.append(
                {
                    "severity": "blue",
                    "icon": "🧲",
                    "title": f"Brakujące wektory pgvector: {miss_vec}",
                    "detail": f"L2: {inbox_counts['missing_l2_emb']} • L3: {inbox_counts['missing_l3_emb']} — kliknij Dogeneruj w Skrzynce wiedzy",
                    "tab": "memory",
                    "subtab": "inbox",
                    "action": "Uzupełnij",
                }
            )
        if inbox_counts["uncompressed_chats"] >= 50:
            attention.append(
                {
                    "severity": "purple",
                    "icon": "⚡",
                    "title": f"Wiadomości czatów czekające na L2: {inbox_counts['uncompressed_chats']}",
                    "detail": "Możesz uruchomić ręczną kompresję L1 → L2 (Gemma-4-12B)",
                    "tab": "memory",
                    "subtab": "dreaming",
                    "action": "Kompresuj",
                }
            )
        cd_models = [m["model"] for m in (quota.get("models") or []) if m.get("cooldown")]
        if cd_models:
            attention.append(
                {
                    "severity": "warn",
                    "icon": "☁️",
                    "title": f"Aktywny cooldown Gemini: {', '.join(cd_models)}",
                    "detail": "Router automatycznie korzysta z modeli zapasowych",
                    "tab": "overview",
                    "subtab": "models",
                    "action": "Status",
                }
            )

        due_rec = pro_ov.get("due_recurring") or []
        overdue_rec = [r for r in due_rec if r.get("status") == "overdue"]
        if overdue_rec:
            attention.append(
                {
                    "severity": "err",
                    "icon": "💸",
                    "title": f"Zaległe rachunki stałe: {len(overdue_rec)}",
                    "detail": ", ".join(str(r.get("title") or "") for r in overdue_rec[:3]),
                    "tab": "expenses",
                    "subtab": "recurring",
                    "action": "Sprawdź",
                }
            )
        elif due_rec:
            attention.append(
                {
                    "severity": "warn",
                    "icon": "📅",
                    "title": f"Nadchodzące rachunki stałe: {len(due_rec)}",
                    "detail": ", ".join(f"{r.get('title')} ({r.get('next_due_date')})" for r in due_rec[:3]),
                    "tab": "expenses",
                    "subtab": "recurring",
                    "action": "Otwórz",
                }
            )
        urg_shop = pro_ov.get("urgent_shopping") or []
        if urg_shop:
            attention.append(
                {
                    "severity": "blue",
                    "icon": "🛒",
                    "title": f"Pilne zakupy na liście: {len(urg_shop)}",
                    "detail": ", ".join(str(x.get("name") or "") for x in urg_shop[:4]),
                    "tab": "shopping",
                    "subtab": "list",
                    "action": "Lista",
                }
            )
        try:
            coord = self._domain_agents_coordinator()
            pend_props = coord.gatekeeper.list_proposals(
                status="pending",
                include_vaults=bool(self.ctx.debug_mode),
                limit=10,
            )
            if pend_props:
                attention.append(
                    {
                        "severity": "purple",
                        "icon": "🤖",
                        "title": f"Propozycje agentów do decyzji: {len(pend_props)}",
                        "detail": "; ".join(str(p.get("title") or "") for p in pend_props[:2]),
                        "tab": "system",
                        "subtab": "jobs",
                        "action": "Sprawdź",
                    }
                )
        except Exception:
            pass

        sidebar_badges = {
            "proactive": len(pro_ov.get("upcoming") or []) + len(pro_ov.get("action_digests") or []),
            "memory": int(inbox_counts["unconfirmed_l3"]),
            "biometrics": cl_cnt + inb_clips,
            "bridges_down": len(down_bridges),
        }

        # Ultra-fast 7-day sentiment mood snapshot (~3ms SQL vs 18-query full overview!)
        sentiment_7d: dict[str, Any] = {}
        try:
            if hasattr(self.ctx.pg, "query_sentiment_quick_summary"):
                sentiment_7d = self.ctx.pg.query_sentiment_quick_summary(
                    days=7,
                    include_vaults=bool(self.ctx.debug_mode),
                )
            elif hasattr(self.ctx, "get_sentiment_overview"):
                sov = self.ctx.get_sentiment_overview(category="all", days=7, view="threads", limit=5)
                ss = sov.get("summary") or {}
                ds = sov.get("descriptive_summary") or {}
                sentiment_7d = {
                    "mood_index": ss.get("mood_index_0_100"),
                    "avg_score": ss.get("avg_score"),
                    "trend_delta": ss.get("trend_delta"),
                    "threads_total": int(ss.get("threads_total") or ss.get("total") or 0),
                    "positive_pct": ss.get("positive_pct"),
                    "negative_pct": ss.get("negative_pct"),
                    "headline": ds.get("headline") or "",
                    "atmosphere_label": ds.get("atmosphere_label") or "",
                    "atmosphere_emoji": ds.get("atmosphere_emoji") or "💚",
                }
        except Exception:
            pass

        mcp_summary: dict[str, Any] = {}
        try:
            if hasattr(self.ctx, "mcp_server") and self.ctx.mcp_server is not None:
                ms = self.ctx.mcp_server.status_summary()
                mcp_summary = {
                    "enabled": ms.get("enabled"),
                    "read_only": ms.get("read_only"),
                    "allow_vaults": ms.get("allow_vaults"),
                    "tools_count": ms.get("tools_count"),
                    "calls_total": ms.get("calls_total"),
                }
        except Exception:
            pass

        undo_cnt = len(self.list_safety_snapshots(limit=15))

        return {
            "timestamp": now.isoformat(),
            "elapsed_ms": round((time.monotonic() - t0) * 1000, 1),
            "debug_mode": self.ctx.debug_mode,
            "header": header,
            "sidebar_badges": sidebar_badges,
            "presence": presence,
            "tts": {
                "engine": tts_cfg.get("engine"),
                "voice": tts_cfg.get("voice"),
                "speed": tts_cfg.get("speed"),
            },
            "memory": {
                "l1_total": int((mem_stats.get("l1") or {}).get("total") or 0),
                "l1_24h": int((mem_stats.get("l1") or {}).get("last_24h") or 0),
                "l2_total": int((mem_stats.get("l2") or {}).get("total") or 0),
                "l3_total": int(
                    (mem_stats.get("l3") or {}).get("total" if self.ctx.debug_mode else "total_household")
                    or (mem_stats.get("l3") or {}).get("total_public")
                    or 0
                ),
                "kg_entities": int((mem_stats.get("kg") or {}).get("entities") or 0),
                "kg_relations": int((mem_stats.get("kg") or {}).get("relations") or 0),
                "messages_total": int((mem_stats.get("messages") or {}).get("total_public") or 0),
                "digests_total": int((mem_stats.get("messages") or {}).get("digests_total") or 0),
                "chat_apps": mem_stats.get("chat_apps") or {},
            },
            "inbox_counts": inbox_counts,
            "biometrics": {
                "enrolled_count": enrolled_cnt,
                "wav_samples": int(bio_sum.get("wav_samples") or 0),
                "unknown_clusters": cl_cnt,
                "unassigned_inbox_clips": inb_clips,
            },
            "proactive": {
                "policy": pro_ov.get("policy") or {},
                "upcoming": (pro_ov.get("upcoming") or [])[:6],
                "action_digests": (pro_ov.get("action_digests") or [])[:6],
                "urgent_shopping": (pro_ov.get("urgent_shopping") or [])[:6],
                "due_recurring": (pro_ov.get("due_recurring") or [])[:6],
            },
            "sentiment_7d": sentiment_7d,
            "mcp": mcp_summary,
            "undo_snapshots_count": undo_cnt,
            "bridges_health": bridges_health,
            "zones": zones_map.get("zones") or [],
            "gateway_ok": bool(zones_map.get("gateway_ok")),
            "audit": audit,
            "gemini_quota": quota,
            "attention": attention,
            "recent_activity": recent_activity[:6],
        }

    # ------------------------------------------------------------------
    # 11. Person 360° Unified Drawer
    # ------------------------------------------------------------------

    def get_person_360(self, person_query: str, *, include_vaults: bool | None = None) -> dict[str, Any]:
        """Aggregate complete 360° profile for one person: Profile, Timeline, Sentiment, Biometrics, KG."""
        q = (person_query or "").strip()
        if not q:
            raise ValueError("Wymagany identyfikator lub nazwa osoby")
        inc_v = bool(self.ctx.debug_mode) if include_vaults is None else bool(include_vaults)

        persons_list = self.ctx.list_persons_overview().get("persons") or [] if hasattr(self.ctx, "list_persons_overview") else []
        q_low = q.lower()
        person = next((p for p in persons_list if str(p.get("person_id") or "").lower() == q_low), None)
        if person is None:
            person = next(
                (
                    p
                    for p in persons_list
                    if q_low == str(p.get("display_name") or "").lower()
                    or q_low in str(p.get("display_name") or "").lower()
                    or any(q_low == str(a).lower() for a in (p.get("aliases") or []))
                ),
                None,
            )
        if person is None:
            return {"found": False, "query": q}

        pid = str(person["person_id"])
        disp = str(person.get("display_name") or pid)

        # 1. Chronological timeline (L1/L2/L3/Chats)
        timeline: list[dict[str, Any]] = []
        try:
            tl = self.get_timeline(person_id=pid, query=disp, limit=40)
            timeline = list(tl.get("events") or tl.get("items") or [])
        except Exception:
            pass

        # 2. Sentiment profile for this speaker
        sentiment_info: dict[str, Any] = {"summary": {}, "recent_threads": []}
        try:
            if hasattr(self.ctx, "get_sentiment_overview"):
                sov = self.ctx.get_sentiment_overview(category="all", days=90, speaker=pid, view="threads", limit=8)
                sentiment_info = {
                    "summary": sov.get("summary") or {},
                    "descriptive": sov.get("descriptive_summary") or {},
                    "recent_threads": (sov.get("threads") or [])[:8],
                }
        except Exception:
            pass

        # 3. Biometrics voiceprint samples
        bio_info: dict[str, Any] = {"enrolled": False, "samples_count": 0, "samples": []}
        try:
            if hasattr(self.ctx, "biometrics_status"):
                bst = self.ctx.biometrics_status()
                prof = (bst.get("profiles_by_id") or {}).get(pid)
                all_samples = [
                    s for s in (bst.get("wav_samples") or []) if str(s.get("person_id") or "").lower() == pid.lower()
                ]
                bio_info = {
                    "enrolled": bool(prof),
                    "samples_count": int((prof or {}).get("samples_count") or len(all_samples)),
                    "updated_at": (prof or {}).get("updated_at"),
                    "samples": all_samples[:12],
                }
        except Exception:
            pass

        # 4. Knowledge Graph 1-hop neighborhood + linked L3 facts
        kg_info: dict[str, Any] = {"entity": None, "relations": [], "linked_facts": []}
        try:
            g = None
            if hasattr(self.ctx.pg, "admin_kg_list"):
                g = self.ctx.pg.admin_kg_list(query="", kind="", limit=400, include_vaults=inc_v)
            elif hasattr(self.ctx.pg, "admin_kg_graph"):
                g = self.ctx.pg.admin_kg_graph(include_vaults=inc_v, limit=400)
            if isinstance(g, dict):
                nodes = g.get("entities") or g.get("nodes") or []
                edges = g.get("relations") or g.get("edges") or []
                ent = next(
                    (
                        n
                        for n in nodes
                        if str(n.get("entity_id") or "") == str(person.get("kg_entity_id") or "")
                        or str(n.get("name") or "").lower() == disp.lower()
                        or any(str(a).lower() == disp.lower() for a in (n.get("aliases") or []))
                    ),
                    None,
                )
                if ent is not None:
                    ename = str(ent.get("name") or "")
                    rels = [
                        e
                        for e in edges
                        if str(e.get("subject_name") or e.get("source") or "") == ename
                        or str(e.get("object_name") or e.get("target") or "") == ename
                    ]
                    lfacts = []
                    if hasattr(self.ctx.pg, "admin_kg_node_context") and ename:
                        nc = self.ctx.pg.admin_kg_node_context(name=ename, include_vaults=inc_v, limit=12) or {}
                        lfacts = list(nc.get("l3_facts") or [])
                    elif hasattr(self.ctx.pg, "admin_kg_entity_facts") and ent.get("entity_id"):
                        lfacts = list(
                            self.ctx.pg.admin_kg_entity_facts(int(ent["entity_id"]), include_vaults=inc_v, limit=12) or []
                        )
                    kg_info = {"entity": ent, "relations": rels[:30], "linked_facts": lfacts}
        except Exception:
            pass

        return {
            "found": True,
            "person": person,
            "timeline": timeline,
            "sentiment": sentiment_info,
            "biometrics": bio_info,
            "kg": kg_info,
        }

    # ------------------------------------------------------------------
    # 12. Unified Queue, Cron Schedule & Priority Leases Center
    # ------------------------------------------------------------------

    def get_schedule_overview(self) -> dict[str, Any]:
        """Return live cron schedules (next run + last kb_jobs status), active jobs, and PriorityGuard leases."""
        from .priority_guard import get_priority_guard  # noqa: PLC0415
        from .sentiment import load_sentiment_model_config  # noqa: PLC0415

        now = dt.datetime.now().astimezone()
        # Next hourly_l3 (XX:05 except 03:xx)
        next_h = now.replace(minute=5, second=0, microsecond=0)
        if next_h <= now:
            next_h += dt.timedelta(hours=1)
        if next_h.hour == 3:
            next_h = next_h.replace(hour=4, minute=5)
        # Next nightly (03:00)
        next_n = now.replace(hour=3, minute=0, second=0, microsecond=0)
        if next_n <= now:
            next_n += dt.timedelta(days=1)
        # Next weekly (Sunday 03:30)
        days_to_sun = (6 - now.weekday()) % 7
        next_w = (now + dt.timedelta(days=days_to_sun)).replace(hour=3, minute=30, second=0, microsecond=0)
        if next_w <= now:
            next_w += dt.timedelta(days=7)
        # Next weekly sentiment digest (Sunday 19:30)
        next_sw = (now + dt.timedelta(days=days_to_sun)).replace(hour=19, minute=30, second=0, microsecond=0)
        if next_sw <= now:
            next_sw += dt.timedelta(days=7)

        last_by_kind: dict[str, dict[str, Any]] = {}
        if hasattr(self.ctx.pg, "_tx"):
            try:
                with self.ctx.pg._tx() as cur:
                    cur.execute(
                        """
                        SELECT DISTINCT ON (kind) kind, status, started_at, finished_at, stats
                        FROM kb_jobs
                        ORDER BY kind, started_at DESC
                        """
                    )
                    for r in cur.fetchall():
                        last_by_kind[str(r[0])] = {
                            "status": r[1],
                            "started_at": _iso_or_none(r[2]),
                            "finished_at": _iso_or_none(r[3]),
                            "stats": r[4] if isinstance(r[4], dict) else {},
                        }
            except Exception:
                pass

        from .ereceipts import ERECEIPTS_SYNC_LOCK_KEY  # noqa: PLC0415
        from .job_tracker import get_schedule_lock_owner  # noqa: PLC0415
        from .sentiment import get_sentiment_run_lock_owner, load_sentiment_last_run, load_sentiment_model_config  # noqa: PLC0415
        r_client = getattr(getattr(self.ctx, "privacy_store", None), "_r", None)
        scfg = load_sentiment_model_config(r_client)
        sent_last = load_sentiment_last_run(r_client)
        sent_auto_en = bool(scfg.get("auto_enabled", True))
        sent_iv_min = max(1, int(scfg.get("auto_interval_minutes") or 15))
        if sent_auto_en:
            if sent_last and sent_last.get("finished_ts"):
                nxt_ts = max(time.time() + 10.0, float(sent_last["finished_ts"]) + sent_iv_min * 60.0)
                sent_next_iso = dt.datetime.fromtimestamp(nxt_ts).astimezone().isoformat()
            else:
                sent_next_iso = (now + dt.timedelta(minutes=sent_iv_min)).isoformat()
        else:
            sent_next_iso = None
        pro_en = os.environ.get("ALFRED_PROACTIVE_ENABLED", "1").strip().lower() not in ("0", "false", "off", "no")

        def _ereceipts_owner() -> str | None:
            if r_client is not None:
                try:
                    raw = r_client.get(ERECEIPTS_SYNC_LOCK_KEY)
                    if raw:
                        return raw.decode("utf-8") if isinstance(raw, (bytes, bytearray)) else str(raw)
                except Exception:
                    pass
            return None

        lock_owners: dict[str, str | None] = {
            "hourly_l3": get_schedule_lock_owner(r_client, "hourly_l3"),
            "nightly": get_schedule_lock_owner(r_client, "nightly"),
            "weekly": get_schedule_lock_owner(r_client, "weekly"),
            "sentiment_live": get_sentiment_run_lock_owner(r_client),
            "proactive_monitor": get_schedule_lock_owner(r_client, "proactive_monitor"),
            "sentiment_weekly_digest": get_schedule_lock_owner(r_client, "sentiment_weekly_digest"),
            "ereceipts_sync": _ereceipts_owner(),
        }

        schedules = [
            {
                "id": "hourly_l3",
                "name": "Cogodzinna konsolidacja L1→L2→L3 + KG",
                "cron": "XX:05 (co godzinę poza 03:xx, bez nakładania)",
                "priority": "P1 — Dreaming",
                "model": "Gemma-4-12B (lokalny)",
                "enabled": True,
                "running": bool(lock_owners["hourly_l3"]),
                "lock_owner": lock_owners["hourly_l3"],
                "next_run": next_h.isoformat(),
                "last_run": last_by_kind.get("hourly"),
                "trigger_id": "l2_to_l3",
            },
            {
                "id": "nightly",
                "name": "Nocny Dreaming (Router + L1→L2→L3)",
                "cron": "Codziennie 03:00 (bez nakładania)",
                "priority": "P1 — Dreaming",
                "model": "Gemma-4-12B (lokalny)",
                "enabled": True,
                "running": bool(lock_owners["nightly"]),
                "lock_owner": lock_owners["nightly"],
                "next_run": next_n.isoformat(),
                "last_run": last_by_kind.get("nightly"),
                "trigger_id": "l1_to_l2",
            },
            {
                "id": "weekly",
                "name": "Tygodniowy głęboki Dreaming (90 dni)",
                "cron": "Niedziela 03:30 (bez nakładania)",
                "priority": "P1 — Dreaming",
                "model": "Qwen3.8-Flash / Gemma fallback",
                "enabled": True,
                "running": bool(lock_owners["weekly"]),
                "lock_owner": lock_owners["weekly"],
                "next_run": next_w.isoformat(),
                "last_run": last_by_kind.get("weekly") or last_by_kind.get("weekly_deep"),
                "trigger_id": "weekly",
            },
            {
                "id": "sentiment_live",
                "name": "Automatyczna analiza sentymentu (L1 + czaty)",
                "cron": (
                    f"Co {sent_iv_min} min (bez nakładania, ustępuje P0/P1)"
                    if sent_auto_en
                    else "Wyłączona (uruchamiana tylko ręcznie)"
                ),
                "priority": "P2 — Tło (przerywalne)",
                "model": f"{scfg.get('primary_model')} → {scfg.get('fallback_model')}",
                "enabled": sent_auto_en,
                "running": bool(lock_owners["sentiment_live"]),
                "lock_owner": lock_owners["sentiment_live"],
                "next_run": sent_next_iso,
                "last_run": sent_last,
                "trigger_id": "sentiment_live",
            },
            {
                "id": "proactive_monitor",
                "name": "Monitor proaktywny (kalendarze + dojazdy + Signal)",
                "cron": "Co 30 sekund (bez nakładania)",
                "priority": "P0 — Powiadomienia",
                "model": "Reguły + OSRM / lokalny TTS",
                "enabled": pro_en,
                "running": bool(lock_owners["proactive_monitor"]),
                "lock_owner": lock_owners["proactive_monitor"],
                "next_run": (now + dt.timedelta(seconds=30)).isoformat() if pro_en else None,
                "last_run": None,
                "trigger_id": "proactive_once",
            },
            {
                "id": "sentiment_weekly_digest",
                "name": "Tygodniowe podsumowanie atmosfery (Signal)",
                "cron": "Niedziela 19:30 (bez nakładania)",
                "priority": "P2 — Raport",
                "model": "E5 + Kontekst wątków (0 chmury)",
                "enabled": bool(scfg.get("weekly_digest_enabled")),
                "running": bool(lock_owners["sentiment_weekly_digest"]),
                "lock_owner": lock_owners["sentiment_weekly_digest"],
                "next_run": next_sw.isoformat() if scfg.get("weekly_digest_enabled") else None,
                "last_run": None,
                "trigger_id": None,
            },
            {
                "id": "ereceipts_sync",
                "name": "Synchronizacja e-paragonów (Lidl Plus / Moja Biedronka)",
                "cron": "Wg kont (domyślnie co 60 min, bez nakładania)",
                "priority": "P2 — Integracje",
                "model": "E-Paragony API / IMAP → Wydatki + L3",
                "enabled": bool(
                    hasattr(self.ctx.pg, "list_receipt_provider_accounts")
                    and self.ctx.pg.list_receipt_provider_accounts(enabled_only=True, include_secrets=False)
                ),
                "running": bool(lock_owners["ereceipts_sync"]),
                "lock_owner": lock_owners["ereceipts_sync"],
                "next_run": None,
                "last_run": None,
                "trigger_id": "ereceipts_sync",
            },
        ]

        cached_hdr = getattr(self.ctx, "_header_status_cache", None)
        llms_snap = cached_hdr[1].get("llms") if cached_hdr is not None else None
        return {
            "now": now.isoformat(),
            "priority": get_priority_guard().status().to_dict(),
            "active_jobs": self.get_active_jobs(llms=llms_snap, recent_limit=40),
            "schedules": schedules,
        }

    def trigger_scheduled_job(self, trigger_id: str) -> dict[str, Any]:
        from .job_tracker import get_schedule_lock_owner, schedule_single_flight  # noqa: PLC0415

        tid = (trigger_id or "").strip().lower()
        r_client = getattr(getattr(self.ctx, "privacy_store", None), "_r", None)

        if tid in ("l1_to_l2", "l2_to_l3", "weekly"):
            sched_map = {"l1_to_l2": "nightly", "l2_to_l3": "hourly_l3", "weekly": "weekly"}
            cur_own = get_schedule_lock_owner(r_client, sched_map[tid])
            if cur_own:
                return {
                    "ok": False,
                    "skipped": True,
                    "trigger": tid,
                    "reason": "already_running",
                    "owner": cur_own,
                    "message": f"Poprzednie zadanie tego typu ({sched_map[tid]}) jeszcze trwa — nie uruchomiono nakładającego się zadania.",
                }
            try:
                if hasattr(self.ctx, "start_dreaming_job"):
                    if tid == "l1_to_l2":
                        res = self.ctx.start_dreaming_job("l1_to_l2", include_chats=True, max_batches=4)
                    elif tid == "l2_to_l3":
                        res = self.ctx.start_dreaming_job("l2_to_l3", lookback_days=7, force=False)
                    else:
                        res = self.ctx.start_dreaming_job("weekly", lookback_days=90, engine="gemma")
                else:
                    res = self.ctx.trigger_dreaming(tid, {})
                return {"ok": True, "trigger": tid, "result": res}
            except RuntimeError as exc:
                return {
                    "ok": False,
                    "skipped": True,
                    "trigger": tid,
                    "reason": "already_running",
                    "message": str(exc),
                }
        if tid == "sentiment_live":
            from .sentiment import (  # noqa: PLC0415
                get_sentiment_run_lock_owner,
                record_sentiment_last_run,
                refresh_sentiment_run_lock,
                release_sentiment_run_lock,
                try_acquire_sentiment_run_lock,
            )

            r_client = getattr(getattr(self.ctx, "privacy_store", None), "_r", None)
            lock_owner = f"admin-ui:manual-live:{time.time_ns()}"
            if not try_acquire_sentiment_run_lock(r_client, lock_owner, ttl_s=900):
                cur_owner = get_sentiment_run_lock_owner(r_client) or "inny proces"
                return {
                    "ok": False,
                    "skipped": True,
                    "trigger": tid,
                    "reason": "already_running",
                    "owner": cur_owner,
                    "message": "Poprzednia analiza sentymentu jeszcze trwa — nie uruchomiono nakładającego się zadania.",
                }
            m_lbl, m_key = self._resolve_sentiment_model_meta()
            trk = getattr(self.ctx, "_job_tracker", None)
            cm = (
                trk().track(
                    kind="sentiment_live",
                    label="Ręczna analiza sentymentu (bieżące)",
                    detail="Sprawdzanie nowych wiadomości i L1…",
                    tab="sentiment",
                    severity="blue",
                    model=m_lbl,
                    model_key=m_key,
                    unit="wątków",
                    stage="Ręczny sentyment",
                )
                if callable(trk)
                else None
            )
            try:
                jh = cm.__enter__() if cm is not None else None
                try:
                    def _on_prog(p: dict[str, Any]) -> None:
                        refresh_sentiment_run_lock(r_client, lock_owner, ttl_s=900)
                        if jh is not None and p.get("channels_total"):
                            jh.update(
                                f"Kanały {p.get('channels_done', 0)}/{p.get('channels_total')} • oceniono {p.get('threads_scored', 0)} wątków",
                                done=int(p.get("channels_done") or 0),
                                total=int(p.get("channels_total")),
                                unit="kanałów",
                            )

                    res = self.ctx.sentiment.score_pending(
                        limit=80,
                        include_vaults=bool(self.ctx.debug_mode),
                        progress_cb=_on_prog,
                    )
                    if jh is not None:
                        jh.finish_done = int(res.get("scored") or 0)
                        jh.finish_unit = "wiad."
                        jh.finish_detail = f"Oceniono {res.get('threads_scored', 0)} wątków / {res.get('scored', 0)} wiad."
                    record_sentiment_last_run(
                        r_client,
                        status="preempted" if res.get("preempted") else "ok",
                        detail=f"Oceniono {res.get('threads_scored', 0)} wątków / {res.get('scored', 0)} wiad.",
                        scored=int(res.get("scored") or 0),
                        threads_scored=int(res.get("threads_scored") or 0),
                    )
                    if cm is not None:
                        cm.__exit__(None, None, None)
                    return {"ok": True, "trigger": tid, "result": res}
                except Exception as exc:
                    record_sentiment_last_run(r_client, status="error", detail=str(exc)[:140])
                    if cm is not None:
                        cm.__exit__(*sys.exc_info())
                    raise
            finally:
                release_sentiment_run_lock(r_client, lock_owner)
        if tid == "proactive_once":
            pro_owner = f"admin-ui:proactive_monitor:{time.time_ns()}"
            with schedule_single_flight(r_client, "proactive_monitor", pro_owner, ttl_s=300) as acquired:
                if not acquired:
                    return {
                        "ok": False,
                        "skipped": True,
                        "trigger": tid,
                        "reason": "already_running",
                        "owner": get_schedule_lock_owner(r_client, "proactive_monitor") or "inny proces",
                        "message": "Poprzedni cykl monitora proaktywnego jeszcze trwa — nie uruchomiono nakładającego się zadania.",
                    }
                res = self.ctx.proactive_monitor.run_once(force_refresh_calendar=True)
                return {"ok": True, "trigger": tid, "result": res}
        if tid == "ereceipts_sync":
            res = self.sync_all_ereceipt_accounts(force=True)
            if res.get("skipped"):
                return {
                    "ok": False,
                    "skipped": True,
                    "trigger": tid,
                    "reason": res.get("reason") or "already_running",
                    "message": res.get("message") or "Synchronizacja e-paragonów jeszcze trwa — pominięto.",
                }
            return {"ok": True, "trigger": tid, "result": res}
        raise ValueError(f"Nieznany identyfikator zadania harmonogramu: {trigger_id!r}")

    # ------------------------------------------------------------------
    # 13. Router Training Examples Manager (View & Delete Bad Corrections)
    # ------------------------------------------------------------------

    def list_router_examples(self, *, q: str = "", label: str = "", limit: int = 120) -> dict[str, Any]:
        if not hasattr(self.ctx.pg, "_tx"):
            return {"items": [], "total": 0, "by_label": {}}
        lim = max(10, min(500, int(limit)))
        clauses = ["TRUE"]
        params: list[Any] = []
        if q.strip():
            clauses.append("(query_text ILIKE %s OR source ILIKE %s)")
            like = f"%{q.strip()}%"
            params.extend([like, like])
        if label.strip():
            clauses.append("label = %s")
            params.append(label.strip())
        with self.ctx.pg._tx() as cur:
            cur.execute("SELECT label, COUNT(*) FROM router_training_examples GROUP BY label")
            by_label = {str(r[0]): int(r[1]) for r in cur.fetchall()}
            cur.execute(
                f"""
                SELECT id, query_text, label, source, ts
                FROM router_training_examples
                WHERE {' AND '.join(clauses)}
                ORDER BY ts DESC, id DESC
                LIMIT %s
                """,
                tuple(params) + (lim,),
            )
            items = [
                {
                    "id": int(r[0]),
                    "query_text": str(r[1]),
                    "label": str(r[2]),
                    "source": str(r[3] or ""),
                    "created_at": _iso_or_none(r[4]),
                }
                for r in cur.fetchall()
            ]
        return {"items": items, "total": sum(by_label.values()), "by_label": by_label}

    def delete_router_example(self, example_id: int) -> dict[str, Any]:
        eid = int(example_id)
        if not hasattr(self.ctx.pg, "_tx"):
            raise RuntimeError("Brak połączenia z bazą PostgreSQL")
        with self.ctx.pg._tx() as cur:
            cur.execute("DELETE FROM router_training_examples WHERE id = %s RETURNING query_text, label", (eid,))
            row = cur.fetchone()
        if not row:
            raise ValueError(f"Nie znaleziono przykładu routera #{eid}")
        # Rebuild in-memory classifier cleanly from defaults + remaining DB examples
        reloaded = 0
        try:
            from .classifier import AdaptiveQueryClassifier  # noqa: PLC0415
            from .router import RouteTarget, set_default_classifier  # noqa: PLC0415

            fresh = AdaptiveQueryClassifier()
            for qt, lbl, src in self.ctx.pg.load_router_examples():
                try:
                    fresh.learn(qt, RouteTarget(lbl), source=src or "db")
                    reloaded += 1
                except ValueError:
                    continue
            if getattr(self.ctx, "embedder", None) is not None:
                fresh.attach_embedder(self.ctx.embedder)
            self.ctx.classifier = fresh
            set_default_classifier(fresh)
        except Exception as exc:
            log.warning("Could not live-reload router classifier after delete: %s", exc)
        return {"ok": True, "deleted_id": eid, "query_text": str(row[0]), "label": str(row[1]), "reloaded_examples": reloaded}

    # ------------------------------------------------------------------
    # 14. Knowledge Inbox Automatic Hygiene Rules
    # ------------------------------------------------------------------

    _DEFAULT_HYGIENE_RULES: dict[str, Any] = {
        "reject_stale_events_enabled": True,
        "stale_events_days": 45,
        "stale_events_max_conf": 0.78,
        "reject_low_conf_enabled": True,
        "reject_low_conf_below": 0.45,
        "reject_system_noise_enabled": True,
        "auto_confirm_high_conf_enabled": False,
        "auto_confirm_min_conf": 0.96,
    }

    def _hygiene_rules_path(self) -> Path:
        return self._safety_snapshots_dir() / "hygiene_rules.json"

    def get_inbox_hygiene_rules(self) -> dict[str, Any]:
        out = dict(self._DEFAULT_HYGIENE_RULES)
        p = self._hygiene_rules_path()
        if p.is_file():
            try:
                raw = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    out.update(raw)
            except Exception:
                pass
        return out

    def save_inbox_hygiene_rules(self, body: dict[str, Any]) -> dict[str, Any]:
        cur = self.get_inbox_hygiene_rules()
        for bkey in (
            "reject_stale_events_enabled",
            "reject_low_conf_enabled",
            "reject_system_noise_enabled",
            "auto_confirm_high_conf_enabled",
        ):
            if bkey in body:
                cur[bkey] = bool(body[bkey])
        if "stale_events_days" in body:
            cur["stale_events_days"] = max(7, min(730, int(body["stale_events_days"])))
        if "stale_events_max_conf" in body:
            cur["stale_events_max_conf"] = round(max(0.1, min(1.0, float(body["stale_events_max_conf"]))), 2)
        if "reject_low_conf_below" in body:
            cur["reject_low_conf_below"] = round(max(0.1, min(0.9, float(body["reject_low_conf_below"]))), 2)
        if "auto_confirm_min_conf" in body:
            cur["auto_confirm_min_conf"] = round(max(0.8, min(1.0, float(body["auto_confirm_min_conf"]))), 2)
        p = self._hygiene_rules_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(cur, ensure_ascii=False, indent=2), encoding="utf-8")
        return {"ok": True, "rules": cur}

    def run_inbox_hygiene(self, *, dry_run: bool = True) -> dict[str, Any]:
        """Evaluate or apply configured automatic hygiene rules to unconfirmed L3 facts (with Safety Undo snapshot)."""
        rules = self.get_inbox_hygiene_rules()
        allow_v = bool(self.ctx.debug_mode)
        scope_guard = "" if allow_v else "AND f.scope = 'HOUSEHOLD' AND NOT ('SECRET' = ANY(f.flags))"
        today = dt.date.today()
        stale_cutoff = today - dt.timedelta(days=int(rules["stale_events_days"]))

        noise_re = re.compile(
            r"(?:zareagowa[łl]a?\s+na\s+twoj[aą]\s+wiadomo[śs][ćc]|reacted\s+to\s+your\s+message|^\s*https?://\S+\s*$|zmieni[łl]a?\s+(?:motyw|emoji|pseudonim))",
            re.IGNORECASE,
        )

        to_delete: dict[int, dict[str, Any]] = {}
        to_confirm: dict[int, dict[str, Any]] = {}
        rule_counts = {"stale_events": 0, "low_confidence": 0, "system_noise": 0, "auto_confirm": 0}

        with self.ctx.pg._tx() as cur:
            cur.execute(
                f"""
                SELECT f.fact_id, f.scope, f.category, f.confidence, f.content,
                       {self._EFF_FACT_DATE_SQL} AS eff_fact_date
                FROM memory_l3 f
                WHERE f.confirmed = FALSE {scope_guard}
                ORDER BY eff_fact_date ASC
                LIMIT 1000
                """
            )
            for r in cur.fetchall():
                fid = int(r[0])
                sc = str(r[1])
                cat = str(r[2] or "").lower()
                conf = float(r[3] or 0.0)
                txt = str(r[4] or "").strip()
                fdate = r[5]

                reason = None
                if rules["reject_system_noise_enabled"] and (len(txt) < 10 or noise_re.search(txt)):
                    reason = "system_noise"
                    rule_counts["system_noise"] += 1
                elif rules["reject_low_conf_enabled"] and conf < float(rules["reject_low_conf_below"]):
                    reason = "low_confidence"
                    rule_counts["low_confidence"] += 1
                elif (
                    rules["reject_stale_events_enabled"]
                    and cat in ("event", "events", "task", "tasks")
                    and fdate is not None
                    and fdate <= stale_cutoff
                    and conf <= float(rules["stale_events_max_conf"])
                ):
                    reason = "stale_events"
                    rule_counts["stale_events"] += 1

                if reason:
                    to_delete[fid] = {
                        "fact_id": fid,
                        "scope": sc,
                        "category": cat,
                        "confidence": round(conf, 2),
                        "fact_date": fdate.isoformat() if fdate else None,
                        "content": txt[:140],
                        "rule": reason,
                    }
                elif rules["auto_confirm_high_conf_enabled"] and conf >= float(rules["auto_confirm_min_conf"]) and len(txt) >= 12:
                    rule_counts["auto_confirm"] += 1
                    to_confirm[fid] = {
                        "fact_id": fid,
                        "scope": sc,
                        "category": cat,
                        "confidence": round(conf, 2),
                        "fact_date": fdate.isoformat() if fdate else None,
                        "content": txt[:140],
                        "rule": "auto_confirm",
                    }

        if dry_run:
            return {
                "ok": True,
                "dry_run": True,
                "rules": rules,
                "rule_counts": rule_counts,
                "delete_count": len(to_delete),
                "confirm_count": len(to_confirm),
                "delete_samples": list(to_delete.values())[:8],
                "confirm_samples": list(to_confirm.values())[:8],
            }

        del_res = (
            self.bulk_inbox_facts_action(action="delete", dry_run=False, fact_ids=list(to_delete.keys()))
            if to_delete
            else {"affected_count": 0, "undo_snapshot_id": None}
        )
        conf_res = (
            self.bulk_inbox_facts_action(action="confirm", dry_run=False, fact_ids=list(to_confirm.keys()))
            if to_confirm
            else {"affected_count": 0, "undo_snapshot_id": None}
        )
        return {
            "ok": True,
            "dry_run": False,
            "rules": rules,
            "rule_counts": rule_counts,
            "deleted": int(del_res.get("affected_count") or 0),
            "confirmed": int(conf_res.get("affected_count") or 0),
            "undo_snapshot_ids": [x for x in (del_res.get("undo_snapshot_id"), conf_res.get("undo_snapshot_id")) if x],
        }

    # ------------------------------------------------------------------
    # 15. Automatic Pre-Destructive Safety Snapshots & 1-Click Undo
    # ------------------------------------------------------------------

    def _safety_snapshots_dir(self) -> Path:
        vp_dir = os.environ.get("ALFRED_VOICEPRINTS_DIR", "").strip()
        if vp_dir and Path(vp_dir).parent.is_dir():
            d = Path(vp_dir) / "_safety_snapshots"
        elif Path("/data/voiceprints").is_dir():
            d = Path("/data/voiceprints/_safety_snapshots")
        else:
            d = Path("/tmp/alfred_safety_snapshots")
        d.mkdir(parents=True, exist_ok=True)
        return d

    def save_safety_snapshot(self, *, kind: str, label: str, payload: dict[str, Any]) -> dict[str, Any]:
        sdir = self._safety_snapshots_dir()
        sdir.mkdir(parents=True, exist_ok=True)
        sid = f"snap_{dt.datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
        record = {
            "snapshot_id": sid,
            "kind": str(kind),
            "label": str(label),
            "created_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
            "undone": False,
            "payload": payload,
        }
        fpath = sdir / f"{sid}.json"
        fpath.write_text(json.dumps(record, ensure_ascii=False, default=str), encoding="utf-8")
        # Keep newest 20 snapshots
        snaps = sorted(sdir.glob("snap_*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
        for old in snaps[20:]:
            try:
                old.unlink()
            except OSError:
                pass
        return {"snapshot_id": sid, "kind": record["kind"], "label": record["label"], "created_at": record["created_at"]}

    def list_safety_snapshots(self, *, limit: int = 15) -> list[dict[str, Any]]:
        sdir = self._safety_snapshots_dir()
        snaps = sorted(sdir.glob("snap_*.json"), key=lambda p: p.stat().st_mtime, reverse=True)[: max(1, min(30, int(limit)))]
        out: list[dict[str, Any]] = []
        for p in snaps:
            try:
                rec = json.loads(p.read_text(encoding="utf-8"))
                pl = rec.get("payload") or {}
                cnt = len(pl.get("facts") or []) if "facts" in pl else (1 if "source_person" in pl else 0)
                out.append(
                    {
                        "snapshot_id": rec.get("snapshot_id") or p.stem,
                        "kind": rec.get("kind"),
                        "label": rec.get("label"),
                        "created_at": rec.get("created_at"),
                        "undone": bool(rec.get("undone")),
                        "items_count": cnt,
                    }
                )
            except Exception:
                continue
        return out

    def undo_safety_snapshot(self, snapshot_id: str) -> dict[str, Any]:
        """Restore a pre-destructive safety snapshot (deleted/confirmed L3 facts or merged person profiles)."""
        sid = re.sub(r"[^a-zA-Z0-9_-]+", "", (snapshot_id or "").strip())
        if not sid:
            raise ValueError("Wymagane snapshot_id")
        fpath = self._safety_snapshots_dir() / f"{sid}.json"
        if not fpath.is_file():
            raise ValueError(f"Nie znaleziono punktu przywracania: {sid}")
        rec = json.loads(fpath.read_text(encoding="utf-8"))
        kind = str(rec.get("kind") or "")
        pl = rec.get("payload") or {}
        restored = 0

        if kind in ("l3_bulk_delete", "l3_wipe_backup"):
            facts = pl.get("facts") or []
            embedder = getattr(self.ctx, "embedder", None)
            with self.ctx.pg._tx() as cur:
                for f in facts:
                    emb_str = None
                    if embedder is not None:
                        try:
                            from .embeddings import format_pgvector  # noqa: PLC0415

                            emb_str = format_pgvector(embedder.embed(str(f.get("content") or "")))
                        except Exception:
                            emb_str = None
                    cur.execute(
                        """
                        INSERT INTO memory_l3 (
                            scope, flags, known_to, hidden_from, owner_id, category, content, source,
                            confidence, confirmed, embedding, fact_date, fact_date_source, source_occurred_at
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::vector, %s, %s, %s)
                        """,
                        (
                            f.get("scope") or "HOUSEHOLD",
                            list(f.get("flags") or []),
                            list(f.get("known_to") or []),
                            list(f.get("hidden_from") or []),
                            f.get("owner_id") or "przemek",
                            f.get("category") or "fact",
                            f.get("content") or "",
                            f.get("source") or "undo_restore",
                            float(f.get("confidence") or 0.9),
                            bool(f.get("confirmed", False)),
                            emb_str,
                            f.get("fact_date"),
                            f.get("fact_date_source") or "source",
                            f.get("source_occurred_at"),
                        ),
                    )
                    restored += 1
        elif kind == "l3_bulk_confirm":
            facts = pl.get("facts") or []
            with self.ctx.pg._tx() as cur:
                for f in facts:
                    cur.execute(
                        "UPDATE memory_l3 SET confirmed = %s, confidence = %s WHERE fact_id = %s",
                        (bool(f.get("confirmed", False)), float(f.get("confidence") or 0.8), int(f["fact_id"])),
                    )
                    restored += int(cur.rowcount)
        elif kind == "person_merge":
            src_p = pl.get("source_person")
            dst_p = pl.get("target_person")
            if isinstance(src_p, dict):
                self.ctx.save_person_from_payload({**src_p, "sync_kg": False, "remap_messages": False, "reclassify_scopes": False})
                restored += 1
            if isinstance(dst_p, dict):
                self.ctx.save_person_from_payload({**dst_p, "sync_kg": False, "remap_messages": False, "reclassify_scopes": False})
                restored += 1
            moved_msgs = pl.get("moved_msg_ids") or []
            if moved_msgs and isinstance(src_p, dict) and hasattr(self.ctx.pg, "_tx"):
                with self.ctx.pg._tx() as cur:
                    cur.execute(
                        "UPDATE messages_archive SET sender_person_id = %s WHERE msg_id = ANY(%s)",
                        (src_p["person_id"], [int(x) for x in moved_msgs]),
                    )
        else:
            raise ValueError(f"Nieobsługiwany typ punktu przywracania: {kind}")

        rec["undone"] = True
        rec["undone_at"] = dt.datetime.now().astimezone().isoformat(timespec="seconds")
        fpath.write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
        self._sidebar_badges_cache = None
        self._invalidate_caches("l3", "kg")
        return {"ok": True, "snapshot_id": sid, "kind": kind, "label": rec.get("label"), "restored": restored}

    # ------------------------------------------------------------------
    # 21. E-Paragony Integrations (Lidl Plus & Moja Biedronka)
    # ------------------------------------------------------------------

    def _ereceipt_sync_service(self):
        from orchestrator.ereceipts import EReceiptSyncService  # noqa: PLC0415

        r_cli = getattr(getattr(self.ctx, "privacy_store", None), "_r", None)

        def _ocr_adapter(img_bytes: bytes, mime: str) -> dict[str, Any] | None:
            try:
                b64 = base64.b64encode(img_bytes).decode("ascii")
                parsed = self.parse_uploaded_receipt({"image_b64": b64, "mime": mime, "auto_save": False})
                return parsed.get("parsed") if isinstance(parsed, dict) else None
            except Exception:
                return None

        return EReceiptSyncService(
            pg=self.ctx.pg,
            redis_client=r_cli,
            asset_store=getattr(self.ctx, "asset_store", None),
            on_changed=lambda: self._invalidate_caches("l3"),
            image_ocr_fn=_ocr_adapter,
        )

    def list_ereceipt_accounts(self) -> dict[str, Any]:
        accounts = (
            self.ctx.pg.list_receipt_provider_accounts(enabled_only=False, include_secrets=False)
            if hasattr(self.ctx.pg, "list_receipt_provider_accounts")
            else []
        )
        recurring_bills: list[dict[str, Any]] = []
        try:
            mgr = ExpenseManager(self.ctx.pg)
            for r in mgr.list_recurring(include_vaults=bool(self.ctx.debug_mode)):
                recurring_bills.append(
                    {
                        "recurring_id": int(r["recurring_id"]),
                        "title": str(r.get("title") or ""),
                        "merchant": str(r.get("merchant") or ""),
                        "is_variable_amount": bool(r.get("is_variable_amount", False)),
                        "cadence": str(r.get("cadence") or "monthly"),
                        "active": bool(r.get("active", True)),
                        "is_gas_candidate": bool(mgr.is_gas_utility_recurring(r)),
                        "is_electricity_candidate": bool(mgr.is_electricity_utility_recurring(r)),
                    }
                )
        except Exception:
            recurring_bills = []
        return {
            "ok": True,
            "debug_mode": bool(self.ctx.debug_mode),
            "accounts": accounts,
            "recurring_bills": recurring_bills,
            "providers": [
                {
                    "id": "lidl",
                    "name": "Lidl Plus (PL)",
                    "icon": "🟡",
                    "supports_oauth_pkce": True,
                    "supports_imap": True,
                    "supports_file_import": True,
                    "redirect_uri": "com.lidlplus.app://callback",
                },
                {
                    "id": "biedronka",
                    "name": "Moja Biedronka",
                    "icon": "🐞",
                    "supports_oauth_pkce": True,
                    "supports_imap": True,
                    "supports_file_import": True,
                    "redirect_uri": "app://cma20.biedronka.pl",
                },
                {
                    "id": "rossmann",
                    "name": "Rossmann PL",
                    "icon": "💄",
                    "supports_oauth_pkce": False,
                    "supports_credentials_login": True,
                    "supports_imap": True,
                    "supports_file_import": True,
                    "redirect_uri": "",
                },
                {
                    "id": "myorlen",
                    "name": "eBOK myORLEN (Gaz)",
                    "icon": "🔥",
                    "supports_oauth_pkce": False,
                    "supports_credentials_login": True,
                    "supports_mfa": True,
                    "supports_imap": True,
                    "supports_file_import": True,
                    "redirect_uri": "",
                },
                {
                    "id": "tauron",
                    "name": "Mój TAURON (Prąd)",
                    "icon": "⚡",
                    "supports_oauth_pkce": False,
                    "supports_credentials_login": True,
                    "supports_mfa": True,
                    "supports_imap": True,
                    "supports_file_import": True,
                    "redirect_uri": "",
                },
            ],
        }

    def start_ereceipt_oauth(self, body: dict[str, Any]) -> dict[str, Any]:
        from orchestrator.ereceipts import build_biedronka_pkce_auth, build_lidl_pkce_auth  # noqa: PLC0415

        prov = str(body.get("provider") or "lidl").strip().lower()
        if prov == "lidl":
            flow = build_lidl_pkce_auth(
                country=str(body.get("country") or "PL"),
                language=str(body.get("language") or "pl"),
            )
        elif prov == "biedronka":
            flow = build_biedronka_pkce_auth(client_id=str(body.get("client_id") or ""))
        else:
            raise ValueError(f"Nieobsługiwany dostawca e-paragonów: {prov!r}")

        if not hasattr(self, "_ereceipt_oauth_states"):
            self._ereceipt_oauth_states: dict[str, dict[str, Any]] = {}
        now_ts = time.time()
        self._ereceipt_oauth_states = {
            k: v for k, v in self._ereceipt_oauth_states.items() if (now_ts - float(v.get("created_ts") or 0)) < 1800
        }
        self._ereceipt_oauth_states[flow["state"]] = {
            **flow,
            "account_id": body.get("account_id"),
            "label": str(body.get("label") or "").strip(),
            "owner_id": str(body.get("owner_id") or "przemek").strip().lower(),
            "default_scope": str(body.get("default_scope") or "HOUSEHOLD").strip(),
            "default_beneficiary": str(body.get("default_beneficiary") or "wspolne").strip().lower(),
            "auto_sync_interval_minutes": int(body.get("auto_sync_interval_minutes") or 60),
            "auto_mark_shopping": bool(body.get("auto_mark_shopping", False)),
            "created_ts": now_ts,
        }
        return {
            "ok": True,
            "provider": prov,
            "state": flow["state"],
            "auth_url": flow["auth_url"],
            "redirect_uri": flow["redirect_uri"],
        }

    def complete_ereceipt_oauth(self, body: dict[str, Any]) -> dict[str, Any]:
        from orchestrator.ereceipts import exchange_biedronka_code, exchange_lidl_code  # noqa: PLC0415

        state = str(body.get("state") or "").strip()
        code_or_url = str(body.get("code") or body.get("callback_url") or "").strip()
        store_map = getattr(self, "_ereceipt_oauth_states", {})
        st_rec = store_map.get(state)
        if not st_rec:
            raise ValueError("Sesja logowania OAuth wygasła — wygeneruj nowy link logowania")
        prov = str(st_rec["provider"])
        verifier = str(st_rec["code_verifier"])

        tokens = (
            exchange_lidl_code(code_or_url, code_verifier=verifier)
            if prov == "lidl"
            else exchange_biedronka_code(code_or_url, code_verifier=verifier, client_id=str(st_rec.get("client_id") or ""))
        )
        aid_raw = body.get("account_id") if body.get("account_id") not in (None, "", 0, "0") else st_rec.get("account_id")
        acc = self.ctx.pg.upsert_receipt_provider_account(
            account_id=int(aid_raw) if aid_raw not in (None, "", 0, "0") else None,
            provider=prov,
            label=str(body.get("label") or st_rec.get("label") or ""),
            owner_id=str(body.get("owner_id") or st_rec.get("owner_id") or "przemek"),
            default_scope=str(body.get("default_scope") or st_rec.get("default_scope") or "HOUSEHOLD"),
            default_beneficiary=str(body.get("default_beneficiary") or st_rec.get("default_beneficiary") or "wspolne"),
            country=str(st_rec.get("country") or "PL"),
            language=str(st_rec.get("language") or "pl"),
            auth_mode="oauth_token",
            credentials=tokens,
            enabled=True,
            auto_sync_interval_minutes=int(body.get("auto_sync_interval_minutes") or st_rec.get("auto_sync_interval_minutes") or 60),
            auto_mark_shopping=bool(body.get("auto_mark_shopping", st_rec.get("auto_mark_shopping", False))),
            status="connected",
            last_error="",
        )
        store_map.pop(state, None)
        sync_res = None
        if bool(body.get("sync_now", True)):
            try:
                sync_res = self.sync_ereceipt_account(int(acc["account_id"]), max_pages=2, days=60)
            except Exception as exc:
                sync_res = {"ok": False, "error": str(exc)[:220]}
        return {"ok": True, "account": self.ctx.pg.get_receipt_provider_account(int(acc["account_id"])), "sync": sync_res}

    def login_rossmann_ereceipt_account(self, body: dict[str, Any]) -> dict[str, Any]:
        """Log in to Rossmann PL Auth V5, persist ONLY the rotating JWT session (never password), and optionally sync."""
        from orchestrator.ereceipts import ROSSMANN_DEFAULT_BASE_URL, login_rossmann_account  # noqa: PLC0415

        username = str(body.get("username") or "").strip()
        password = str(body.get("password") or "")
        api_base = str(body.get("api_base_url") or ROSSMANN_DEFAULT_BASE_URL).strip() or ROSSMANN_DEFAULT_BASE_URL
        if not username or not password:
            raise ValueError("Podaj login (e-mail) i hasło do konta Rossmann PL")

        tokens = login_rossmann_account(username, password, base_url=api_base)
        aid_raw = body.get("account_id")
        aid = int(aid_raw) if aid_raw not in (None, "", 0, "0") else None
        acc = self.ctx.pg.upsert_receipt_provider_account(
            account_id=aid,
            provider="rossmann",
            label=str(body.get("label") or ""),
            owner_id=str(body.get("owner_id") or "przemek"),
            default_scope=str(body.get("default_scope") or "HOUSEHOLD"),
            default_beneficiary=str(body.get("default_beneficiary") or "wspolne"),
            country="PL",
            language="pl",
            auth_mode="credentials",
            credentials=tokens,
            enabled=bool(body.get("enabled", True)),
            auto_sync_interval_minutes=int(body.get("auto_sync_interval_minutes") or 60),
            auto_mark_shopping=bool(body.get("auto_mark_shopping", False)),
            status="connected",
            last_error="",
        )
        sync_res = None
        if bool(body.get("sync_now", True)):
            try:
                sync_res = self.sync_ereceipt_account(int(acc["account_id"]), max_pages=6, days=60)
            except Exception as exc:
                sync_res = {"ok": False, "error": str(exc)[:220]}
        return {"ok": True, "account": self.ctx.pg.get_receipt_provider_account(int(acc["account_id"])), "sync": sync_res}

    def login_myorlen_ereceipt_account(self, body: dict[str, Any]) -> dict[str, Any]:
        """Log in to eBOK myORLEN (classic or OrlenID SSO + optional SMS/OTP), save ONLY session tokens, and optionally sync."""
        import secrets as _secrets  # noqa: PLC0415
        from orchestrator.ereceipts import (  # noqa: PLC0415
            MYORLEN_DEFAULT_BASE_URL,
            complete_myorlen_mfa,
            login_myorlen_account,
        )

        if not hasattr(self, "_myorlen_mfa_states"):
            self._myorlen_mfa_states: dict[str, dict[str, Any]] = {}
        now_ts = time.time()
        self._myorlen_mfa_states = {
            k: v for k, v in self._myorlen_mfa_states.items() if (now_ts - float(v.get("created_ts") or 0)) < 1800
        }

        mfa_state_id = str(body.get("mfa_state_id") or "").strip()
        mfa_code = str(body.get("mfa_code") or "").strip()
        extra_meta: dict[str, Any] = {}
        if body.get("linked_recurring_id") not in (None, "", 0, "0"):
            extra_meta["linked_recurring_id"] = int(body["linked_recurring_id"])
        if str(body.get("agreement_number") or "").strip():
            extra_meta["agreement_number"] = str(body["agreement_number"]).strip()
        if "include_forecasts" in body:
            extra_meta["include_forecasts"] = bool(body.get("include_forecasts", True))
        if "auto_book_prepaid_forecasts" in body:
            extra_meta["auto_book_prepaid_forecasts"] = bool(body.get("auto_book_prepaid_forecasts", True))
        if "session_keepalive_enabled" in body:
            extra_meta["session_keepalive_enabled"] = bool(body.get("session_keepalive_enabled", True))
        if body.get("keepalive_interval_minutes") not in (None, ""):
            try:
                extra_meta["keepalive_interval_minutes"] = max(5, min(60, int(body["keepalive_interval_minutes"])))
            except (TypeError, ValueError):
                pass

        if mfa_state_id:
            st_rec = self._myorlen_mfa_states.get(mfa_state_id)
            if not st_rec:
                raise ValueError("Sesja weryfikacji SMS OrlenID wygasła — rozpocznij logowanie ponownie.")
            if not mfa_code:
                raise ValueError("Wpisz kod weryfikacyjny SMS/OTP z OrlenID.")
            creds = complete_myorlen_mfa(mfa_code, mfa_state=st_rec["mfa_state"])
            self._myorlen_mfa_states.pop(mfa_state_id, None)
            merged_meta = {**dict(st_rec.get("meta") or {}), **extra_meta}
            creds.update(merged_meta)
            aid_raw = body.get("account_id") if body.get("account_id") not in (None, "", 0, "0") else st_rec.get("account_id")
            form_ctx = st_rec
        else:
            username = str(body.get("username") or "").strip()
            password = str(body.get("password") or "")
            login_mode = str(body.get("login_mode") or "auto").strip().lower()
            api_base = str(body.get("api_base_url") or MYORLEN_DEFAULT_BASE_URL).strip() or MYORLEN_DEFAULT_BASE_URL
            if not username or not password:
                raise ValueError("Podaj login (e-mail / nr klienta) i hasło do eBOK myORLEN.")
            res = login_myorlen_account(username, password, login_mode=login_mode, base_url=api_base)
            if res.get("mfa_required"):
                sid = _secrets.token_urlsafe(18)
                self._myorlen_mfa_states[sid] = {
                    "mfa_state": res["mfa_state"],
                    "account_id": body.get("account_id"),
                    "label": str(body.get("label") or "").strip(),
                    "owner_id": str(body.get("owner_id") or "przemek").strip().lower(),
                    "default_scope": str(body.get("default_scope") or "HOUSEHOLD").strip(),
                    "default_beneficiary": str(body.get("default_beneficiary") or "dom").strip().lower(),
                    "auto_sync_interval_minutes": int(body.get("auto_sync_interval_minutes") or 360),
                    "enabled": bool(body.get("enabled", True)),
                    "meta": extra_meta,
                    "created_ts": now_ts,
                }
                return {
                    "ok": True,
                    "mfa_required": True,
                    "mfa_state_id": sid,
                    "message": str(res.get("message") or "Wpisz kod SMS/OTP z OrlenID."),
                }
            creds = {**dict(res["credentials"]), **extra_meta}
            aid_raw = body.get("account_id")
            form_ctx = body

        now_ka_iso = dt.datetime.now(dt.timezone.utc).isoformat()
        creds.setdefault("session_keepalive_enabled", True)
        creds.setdefault("keepalive_interval_minutes", 10)
        creds["last_keepalive_at"] = now_ka_iso
        creds["last_keepalive_status"] = "ok"
        creds["last_keepalive_error"] = ""
        creds["keepalive_ok_streak"] = 0

        aid = int(aid_raw) if aid_raw not in (None, "", 0, "0") else None
        acc = self.ctx.pg.upsert_receipt_provider_account(
            account_id=aid,
            provider="myorlen",
            label=str(body.get("label") or form_ctx.get("label") or ""),
            owner_id=str(body.get("owner_id") or form_ctx.get("owner_id") or "przemek"),
            default_scope=str(body.get("default_scope") or form_ctx.get("default_scope") or "HOUSEHOLD"),
            default_beneficiary=str(body.get("default_beneficiary") or form_ctx.get("default_beneficiary") or "dom"),
            country="PL",
            language="pl",
            auth_mode="credentials",
            credentials=creds,
            enabled=bool(body.get("enabled", form_ctx.get("enabled", True))),
            auto_sync_interval_minutes=int(body.get("auto_sync_interval_minutes") or form_ctx.get("auto_sync_interval_minutes") or 360),
            auto_mark_shopping=False,
            status="connected",
            last_error="",
        )
        sync_res = None
        if bool(body.get("sync_now", True)):
            try:
                sync_res = self.sync_ereceipt_account(int(acc["account_id"]), max_pages=6, days=180)
            except Exception as exc:
                sync_res = {"ok": False, "error": str(exc)[:220]}
        return {"ok": True, "mfa_required": False, "account": self.ctx.pg.get_receipt_provider_account(int(acc["account_id"])), "sync": sync_res}

    def login_tauron_ereceipt_account(self, body: dict[str, Any]) -> dict[str, Any]:
        """Log in to Mój TAURON (Keycloak CAS SSO + optional OTP/2FA), save ONLY session cookies, and optionally sync."""
        import secrets as _secrets  # noqa: PLC0415
        from orchestrator.ereceipts import (  # noqa: PLC0415
            TAURON_DEFAULT_PORTAL_URL,
            complete_tauron_mfa,
            login_tauron_account,
        )

        if not hasattr(self, "_tauron_mfa_states"):
            self._tauron_mfa_states: dict[str, dict[str, Any]] = {}
        now_ts = time.time()
        self._tauron_mfa_states = {
            k: v for k, v in self._tauron_mfa_states.items() if (now_ts - float(v.get("created_ts") or 0)) < 1800
        }

        mfa_state_id = str(body.get("mfa_state_id") or "").strip()
        mfa_code = str(body.get("mfa_code") or "").strip()
        extra_meta: dict[str, Any] = {}
        if body.get("linked_recurring_id") not in (None, "", 0, "0"):
            extra_meta["linked_recurring_id"] = int(body["linked_recurring_id"])
        if str(body.get("client_number") or "").strip():
            extra_meta["client_number"] = str(body["client_number"]).strip()
        if str(body.get("ppe_number") or "").strip():
            extra_meta["ppe_number"] = str(body["ppe_number"]).strip()
        if "include_forecasts" in body:
            extra_meta["include_forecasts"] = bool(body.get("include_forecasts", True))
        if "auto_book_prepaid_forecasts" in body:
            extra_meta["auto_book_prepaid_forecasts"] = bool(body.get("auto_book_prepaid_forecasts", True))
        if "session_keepalive_enabled" in body:
            extra_meta["session_keepalive_enabled"] = bool(body.get("session_keepalive_enabled", True))
        if body.get("keepalive_interval_minutes") not in (None, ""):
            try:
                extra_meta["keepalive_interval_minutes"] = max(5, min(60, int(body["keepalive_interval_minutes"])))
            except (TypeError, ValueError):
                pass

        if mfa_state_id:
            st_rec = self._tauron_mfa_states.get(mfa_state_id)
            if not st_rec:
                raise ValueError("Sesja weryfikacji 2FA Mój TAURON wygasła — rozpocznij logowanie ponownie.")
            if not mfa_code:
                raise ValueError("Wpisz kod weryfikacyjny OTP/2FA z Mój TAURON.")
            creds = complete_tauron_mfa(mfa_code, mfa_state=st_rec["mfa_state"])
            self._tauron_mfa_states.pop(mfa_state_id, None)
            merged_meta = {**dict(st_rec.get("meta") or {}), **extra_meta}
            creds.update(merged_meta)
            aid_raw = body.get("account_id") if body.get("account_id") not in (None, "", 0, "0") else st_rec.get("account_id")
            form_ctx = st_rec
        else:
            username = str(body.get("username") or "").strip()
            password = str(body.get("password") or "")
            portal_base = str(body.get("api_base_url") or TAURON_DEFAULT_PORTAL_URL).strip() or TAURON_DEFAULT_PORTAL_URL
            if not username or not password:
                raise ValueError("Podaj adres e-mail (login) i hasło do konta Mój TAURON.")
            res = login_tauron_account(username, password, portal_base_url=portal_base)
            if res.get("mfa_required"):
                sid = _secrets.token_urlsafe(18)
                self._tauron_mfa_states[sid] = {
                    "mfa_state": res["mfa_state"],
                    "account_id": body.get("account_id"),
                    "label": str(body.get("label") or "").strip(),
                    "owner_id": str(body.get("owner_id") or "przemek").strip().lower(),
                    "default_scope": str(body.get("default_scope") or "HOUSEHOLD").strip(),
                    "default_beneficiary": str(body.get("default_beneficiary") or "dom").strip().lower(),
                    "auto_sync_interval_minutes": int(body.get("auto_sync_interval_minutes") or 360),
                    "enabled": bool(body.get("enabled", True)),
                    "meta": extra_meta,
                    "created_ts": now_ts,
                }
                return {
                    "ok": True,
                    "mfa_required": True,
                    "mfa_state_id": sid,
                    "message": str(res.get("message") or "Wpisz kod jednorazowy OTP/2FA z Mój TAURON."),
                }
            creds = {**dict(res["credentials"]), **extra_meta}
            aid_raw = body.get("account_id")
            form_ctx = body

        now_ka_iso = dt.datetime.now(dt.timezone.utc).isoformat()
        creds.setdefault("session_keepalive_enabled", True)
        creds.setdefault("keepalive_interval_minutes", 10)
        creds["last_keepalive_at"] = now_ka_iso
        creds["last_keepalive_status"] = "ok"
        creds["last_keepalive_error"] = ""
        creds["keepalive_ok_streak"] = 0

        aid = int(aid_raw) if aid_raw not in (None, "", 0, "0") else None
        acc = self.ctx.pg.upsert_receipt_provider_account(
            account_id=aid,
            provider="tauron",
            label=str(body.get("label") or form_ctx.get("label") or ""),
            owner_id=str(body.get("owner_id") or form_ctx.get("owner_id") or "przemek"),
            default_scope=str(body.get("default_scope") or form_ctx.get("default_scope") or "HOUSEHOLD"),
            default_beneficiary=str(body.get("default_beneficiary") or form_ctx.get("default_beneficiary") or "dom"),
            country="PL",
            language="pl",
            auth_mode="credentials",
            credentials=creds,
            enabled=bool(body.get("enabled", form_ctx.get("enabled", True))),
            auto_sync_interval_minutes=int(body.get("auto_sync_interval_minutes") or form_ctx.get("auto_sync_interval_minutes") or 360),
            auto_mark_shopping=False,
            status="connected",
            last_error="",
        )
        sync_res = None
        if bool(body.get("sync_now", True)):
            try:
                sync_res = self.sync_ereceipt_account(int(acc["account_id"]), max_pages=10, days=180)
            except Exception as exc:
                sync_res = {"ok": False, "error": str(exc)[:220]}
        return {"ok": True, "mfa_required": False, "account": self.ctx.pg.get_receipt_provider_account(int(acc["account_id"])), "sync": sync_res}

    def save_ereceipt_account(self, body: dict[str, Any]) -> dict[str, Any]:
        prov = str(body.get("provider") or "lidl").strip().lower()
        mode = str(body.get("auth_mode") or ("credentials" if prov in ("rossmann", "myorlen", "tauron") else "oauth_token")).strip().lower()
        # Exchange plaintext password immediately for session tokens/cookies (never persist raw passwords!)
        if prov == "rossmann" and mode == "credentials" and str(body.get("password") or ""):
            return self.login_rossmann_ereceipt_account({**body, "sync_now": bool(body.get("sync_now", False))})
        if prov == "myorlen" and mode == "credentials" and (str(body.get("password") or "") or str(body.get("mfa_state_id") or "")):
            return self.login_myorlen_ereceipt_account({**body, "sync_now": bool(body.get("sync_now", False))})
        if prov == "tauron" and mode == "credentials" and (str(body.get("password") or "") or str(body.get("mfa_state_id") or "")):
            return self.login_tauron_ereceipt_account({**body, "sync_now": bool(body.get("sync_now", False))})
        aid_raw = body.get("account_id")
        aid = int(aid_raw) if aid_raw not in (None, "", 0, "0") else None
        creds: dict[str, Any] = {}
        for k in (
            "refresh_token",
            "access_token",
            "username",
            "cookie",
            "app_version",
            "api_base_url",
            "receipts_endpoint",
            "client_id",
            "linked_recurring_id",
            "agreement_number",
            "client_number",
            "ppe_number",
            "imap_host",
            "imap_port",
            "imap_user",
            "imap_password",
            "imap_folder",
        ):
            if k in body and body[k] is not None and str(body[k]).strip() != "":
                creds[k] = body[k]
        if "include_forecasts" in body:
            creds["include_forecasts"] = bool(body.get("include_forecasts", True))
        if "auto_book_prepaid_forecasts" in body:
            creds["auto_book_prepaid_forecasts"] = bool(body.get("auto_book_prepaid_forecasts", True))
        if "session_keepalive_enabled" in body:
            creds["session_keepalive_enabled"] = bool(body.get("session_keepalive_enabled", True))
        if body.get("keepalive_interval_minutes") not in (None, ""):
            try:
                creds["keepalive_interval_minutes"] = max(5, min(60, int(body["keepalive_interval_minutes"])))
            except (TypeError, ValueError):
                pass
        acc = self.ctx.pg.upsert_receipt_provider_account(
            account_id=aid,
            provider=prov,
            label=str(body.get("label") or ""),
            owner_id=str(body.get("owner_id") or "przemek"),
            default_scope=str(body.get("default_scope") or "HOUSEHOLD"),
            default_beneficiary=str(body.get("default_beneficiary") or ("dom" if prov in ("myorlen", "tauron") else "wspolne")),
            country=str(body.get("country") or "PL"),
            language=str(body.get("language") or "pl"),
            auth_mode=mode,
            credentials=creds or None,
            enabled=bool(body.get("enabled", True)),
            auto_sync_interval_minutes=int(body.get("auto_sync_interval_minutes") or (360 if prov in ("myorlen", "tauron") else 60)),
            auto_mark_shopping=bool(body.get("auto_mark_shopping", False)) if prov not in ("myorlen", "tauron") else False,
        )
        # If user explicitly linked a recurring bill on an existing utility account, retroactively link existing invoices!
        if prov in ("myorlen", "tauron") and creds.get("linked_recurring_id") and str(creds["linked_recurring_id"]).isdigit():
            try:
                ExpenseManager(self.ctx.pg, on_changed=self._invalidate_ledger_caches).link_provider_expenses_to_recurring(
                    int(creds["linked_recurring_id"]),
                    provider_source=("eparagon_tauron" if prov == "tauron" else "eparagon_myorlen"),
                    include_vaults=bool(self.ctx.debug_mode),
                )
            except Exception:
                pass
        return {"ok": True, "account": acc}

    def delete_ereceipt_account(self, account_id: int) -> dict[str, Any]:
        return self.ctx.pg.delete_receipt_provider_account(int(account_id))

    def bulk_ereceipt_accounts_action(self, body: dict[str, Any]) -> dict[str, Any]:
        action = str(body.get("action") or "").strip().lower()
        raw_ids = body.get("account_ids") if isinstance(body.get("account_ids"), list) else []
        ids = [int(x) for x in raw_ids if str(x).strip().isdigit()]
        if not ids:
            raise ValueError("Zaznacz co najmniej jedno konto e-paragonów")
        changed = 0
        if action in ("enable", "disable"):
            flag = action == "enable"
            with self.ctx.pg._tx() as cur:
                cur.execute(
                    "UPDATE receipt_provider_accounts SET enabled = %s, updated_at = NOW() WHERE account_id = ANY(%s)",
                    (flag, ids),
                )
                changed = int(cur.rowcount or 0)
        elif action == "delete":
            for aid in ids:
                res = self.ctx.pg.delete_receipt_provider_account(aid)
                if res.get("deleted"):
                    changed += 1
        else:
            raise ValueError(f"Nieznana akcja masowa kont e-paragonów: {action!r}")
        return {"ok": True, "action": action, "changed": changed}

    def sync_ereceipt_account(self, account_id: int, *, max_pages: int | None = None, days: int = 90) -> dict[str, Any]:
        from orchestrator.ereceipts import release_ereceipts_lock, try_acquire_ereceipts_lock  # noqa: PLC0415

        r_cli = getattr(getattr(self.ctx, "privacy_store", None), "_r", None)
        owner = f"admin-ui:ereceipts:{account_id}:{time.time_ns()}"
        if not try_acquire_ereceipts_lock(r_cli, owner, ttl_s=900):
            return {"ok": False, "skipped": True, "reason": "already_running", "error": "Synchronizacja e-paragonów już trwa — poczekaj na zakończenie."}
        svc = self._ereceipt_sync_service()
        acc = self.ctx.pg.get_receipt_provider_account(int(account_id), include_secrets=False)
        lbl = (acc or {}).get("label") or f"konto #{account_id}"
        trk = getattr(self.ctx, "_job_tracker", None)
        try:
            if callable(trk):
                with trk().track(
                    kind="ereceipts_sync",
                    label=f"E-Paragony: {lbl}",
                    detail="Łączenie z kontem…",
                    tab="expenses",
                    subtab="ereceipts",
                    severity="blue",
                    model="E-Paragony API",
                    model_key="cpu",
                    unit="paragonów",
                    stage="Sync e-paragonów",
                ) as jh:
                    res = svc.sync_account(
                        int(account_id),
                        max_pages=max_pages,
                        days=days,
                        progress_cb=lambda p: jh.update(
                            detail=p.get("detail"),
                            done=p.get("done"),
                            total=p.get("total"),
                            unit=p.get("unit"),
                            stage=p.get("stage"),
                        ),
                    )
                    jh.finish_done = int(res.get("saved_new") or 0)
                    jh.finish_unit = "dokumentów"
                    pre_n = int(res.get("auto_booked_prepaid_count") or 0)
                    pend_n = int(res.get("pending_forecasts_count") or 0)
                    extra_bits: list[str] = []
                    if pre_n > 0:
                        extra_bits.append(f"auto-zaksięgowano prognoz do przodu: {pre_n}")
                    if pend_n > 0:
                        extra_bits.append(f"oczekujących prognoz: {pend_n}")
                    extra_s = f" • {' • '.join(extra_bits)}" if extra_bits else ""
                    jh.finish_detail = f"Nowe: {res.get('saved_new', 0)}, duplikaty pominięte: {res.get('skipped_duplicate', 0)}{extra_s}"
                    if int(res.get("saved_new") or 0) > 0:
                        try:
                            res["product_classifier_auto"] = self._get_product_classifier().maybe_auto_teach_after_sync(
                                self.ctx.pg, getattr(self.ctx, "gemini", None)
                            )
                        except Exception:
                            pass
                    return res
            res = svc.sync_account(int(account_id), max_pages=max_pages, days=days)
            if int(res.get("saved_new") or 0) > 0:
                try:
                    res["product_classifier_auto"] = self._get_product_classifier().maybe_auto_teach_after_sync(
                        self.ctx.pg, getattr(self.ctx, "gemini", None)
                    )
                except Exception:
                    pass
            return res
        finally:
            release_ereceipts_lock(r_cli, owner)

    def sync_all_ereceipt_accounts(
        self,
        *,
        force: bool = True,
        max_pages: int | None = None,
        days: int = 90,
        account_ids: list[int] | None = None,
    ) -> dict[str, Any]:
        from orchestrator.ereceipts import release_ereceipts_lock, try_acquire_ereceipts_lock  # noqa: PLC0415

        r_cli = getattr(getattr(self.ctx, "privacy_store", None), "_r", None)
        owner = f"admin-ui:ereceipts-all:{time.time_ns()}"
        if not try_acquire_ereceipts_lock(r_cli, owner, ttl_s=900):
            return {"ok": False, "skipped": True, "reason": "already_running", "message": "Synchronizacja e-paragonów już działa."}
        svc = self._ereceipt_sync_service()
        trk = getattr(self.ctx, "_job_tracker", None)
        clean_ids = [int(x) for x in (account_ids or []) if str(x).strip()]
        job_lbl = (
            f"Backfill e-paragonów ({len(clean_ids)} kont)"
            if clean_ids
            else "Synchronizacja wszystkich kont e-paragonów"
        )
        try:
            if callable(trk):
                with trk().track(
                    kind="ereceipts_sync",
                    label=job_lbl,
                    detail="Lidl Plus / Moja Biedronka…",
                    tab="expenses",
                    subtab="ereceipts",
                    severity="blue",
                    model="E-Paragony API",
                    model_key="cpu",
                    unit="paragonów",
                    stage="Backfill wybranych kont" if clean_ids else "Sync wszystkich kont",
                ) as jh:
                    res = svc.sync_all_due(
                        force=force,
                        max_pages=max_pages,
                        days=days,
                        account_ids=clean_ids or None,
                        progress_cb=lambda p: jh.update(
                            detail=p.get("detail"),
                            done=p.get("done"),
                            total=p.get("total"),
                            unit=p.get("unit"),
                            stage=p.get("stage"),
                        ),
                    )
                    jh.finish_done = int(res.get("saved_new") or 0)
                    jh.finish_unit = "dokumentów"
                    pre_n = int(res.get("auto_booked_prepaid_count") or 0)
                    pre_s = f", prognozy do przodu: {pre_n}" if pre_n > 0 else ""
                    jh.finish_detail = f"Konta: {res.get('synced_accounts', 0)}, nowe: {res.get('saved_new', 0)}{pre_s}, duplikaty: {res.get('skipped_duplicate', 0)}"
                    if int(res.get("saved_new") or 0) > 0:
                        try:
                            res["product_classifier_auto"] = self._get_product_classifier().maybe_auto_teach_after_sync(
                                self.ctx.pg, getattr(self.ctx, "gemini", None)
                            )
                        except Exception:
                            pass
                    return res
            res = svc.sync_all_due(force=force, max_pages=max_pages, days=days, account_ids=clean_ids or None)
            if int(res.get("saved_new") or 0) > 0:
                try:
                    res["product_classifier_auto"] = self._get_product_classifier().maybe_auto_teach_after_sync(
                        self.ctx.pg, getattr(self.ctx, "gemini", None)
                    )
                except Exception:
                    pass
            return res
        finally:
            release_ereceipts_lock(r_cli, owner)

    def keepalive_ereceipt_account(self, body: dict[str, Any]) -> dict[str, Any]:
        """Trigger a lightweight session keep-alive ping for one utility account or all due accounts."""
        from orchestrator.ereceipts import release_ereceipts_lock, try_acquire_ereceipts_lock  # noqa: PLC0415

        r_cli = getattr(getattr(self.ctx, "privacy_store", None), "_r", None)
        aid_raw = body.get("account_id")
        touch_sso = bool(body.get("touch_sso", True))
        owner = f"admin-ui:ereceipts-ka:{aid_raw or 'all'}:{time.time_ns()}"
        if not try_acquire_ereceipts_lock(r_cli, owner, ttl_s=120):
            return {
                "ok": False,
                "skipped": True,
                "reason": "already_running",
                "error": "Synchronizacja lub odświeżanie sesji już trwa — spróbuj za chwilę.",
            }
        svc = self._ereceipt_sync_service()
        try:
            if aid_raw not in (None, "", 0, "0"):
                aid = int(aid_raw)
                res = svc.keepalive_account(aid, touch_sso=touch_sso)
                acc = self.ctx.pg.get_receipt_provider_account(aid, include_secrets=False)
                return {**res, "account": acc}
            return svc.keepalive_all_due(force=bool(body.get("force", True)))
        finally:
            release_ereceipts_lock(r_cli, owner)

    def import_ereceipt_files(self, body: dict[str, Any]) -> dict[str, Any]:
        raw_files = body.get("files") if isinstance(body.get("files"), list) else []
        if not raw_files and body.get("content_b64"):
            raw_files = [{"filename": body.get("filename") or "eparagon.json", "content_b64": body.get("content_b64")}]
        if not raw_files and body.get("text"):
            raw_files = [{"filename": body.get("filename") or "eparagon.json", "text": body.get("text")}]
        if not raw_files:
            raise ValueError("Wybierz co najmniej jeden plik e-paragonu (.json / .html)")
        decoded: list[tuple[str, bytes]] = []
        for f in raw_files[:50]:
            if not isinstance(f, dict):
                continue
            fn = str(f.get("filename") or "eparagon.json").strip()
            if f.get("content_b64"):
                decoded.append((fn, base64.b64decode(str(f["content_b64"]))))
            elif f.get("text"):
                decoded.append((fn, str(f["text"]).encode("utf-8")))
        svc = self._ereceipt_sync_service()
        trk = getattr(self.ctx, "_job_tracker", None)
        if callable(trk):
            with trk().track(
                kind="ereceipts_import",
                label=f"Import e-paragonów ({len(decoded)} plik.)",
                detail="Parsowanie JSON/HTML i zapis do wydatków…",
                tab="expenses",
                subtab="ereceipts",
                severity="blue",
                model="Parser E-Paragonów",
                model_key="cpu",
                done=0,
                total=len(decoded),
                unit="plików",
            ) as jh:
                res = svc.import_files(
                    decoded,
                    provider_hint=str(body.get("provider") or ""),
                    paid_by=str(body.get("paid_by") or "przemek"),
                    beneficiary=str(body.get("beneficiary") or "wspolne"),
                    scope=str(body.get("scope") or "HOUSEHOLD"),
                    auto_mark_shopping=bool(body.get("auto_mark_shopping", False)),
                )
                jh.finish_done = int(res.get("saved_new") or 0)
                jh.finish_unit = "paragonów"
                jh.finish_detail = f"Zapisano: {res.get('saved_new', 0)}, duplikaty: {res.get('skipped_duplicate', 0)}"
                return res
        return svc.import_files(
            decoded,
            provider_hint=str(body.get("provider") or ""),
            paid_by=str(body.get("paid_by") or "przemek"),
            beneficiary=str(body.get("beneficiary") or "wspolne"),
            scope=str(body.get("scope") or "HOUSEHOLD"),
            auto_mark_shopping=bool(body.get("auto_mark_shopping", False)),
        )

    # ------------------------------------------------------------------
    # 13. Asynchronous Domain Agents & Pantry Consumption Forecasting
    # ------------------------------------------------------------------

    def _domain_agents_coordinator(self) -> Any:
        from .domain_agents import DomainAgentCoordinator  # noqa: PLC0415

        r_cli = getattr(self.ctx, "_redis_client", None)
        redis_obj = r_cli() if callable(r_cli) else None
        cal = None
        if hasattr(self.ctx, "_refresh_calendar_connector"):
            try:
                cal = self.ctx._refresh_calendar_connector()
            except Exception:
                cal = None
        if cal is None and hasattr(self.ctx, "proactive_monitor"):
            cal = getattr(self.ctx.proactive_monitor, "calendar", None)
        trk_fn = getattr(self.ctx, "_job_tracker", None)
        jtracker = trk_fn() if callable(trk_fn) else None
        return DomainAgentCoordinator(
            pg=self.ctx.pg,
            redis_client=redis_obj,
            calendar=cal,
            sentiment_engine=getattr(self.ctx, "sentiment", None) or getattr(self.ctx, "sentiment_engine", None),
            proactive_monitor=getattr(self.ctx, "proactive_monitor", None),
            proactive_broker=getattr(self.ctx, "proactive_broker", None),
            job_tracker=jtracker,
            on_shopping_changed=self._invalidate_ledger_caches,
            source="admin-ui",
        )

    def get_agents_overview(self) -> dict[str, Any]:
        coord = self._domain_agents_coordinator()
        out = coord.get_overview(include_vaults=bool(self.ctx.debug_mode))
        out["debug_mode"] = bool(self.ctx.debug_mode)
        return out

    def run_domain_agent(self, agent_name: str, *, force: bool = True) -> dict[str, Any]:
        coord = self._domain_agents_coordinator()
        res = coord.run_agent(str(agent_name or "").strip(), trigger_type="manual", force=bool(force))
        # Immediately propagate any emitted events to downstream agents (e.g. Calendar -> Pantry)!
        if res.get("events_emitted"):
            try:
                disp = coord.dispatch_pending_events(max_per_agent=10)
                res["downstream_dispatched"] = disp.get("dispatched", 0)
            except Exception:
                pass
        return res

    def update_domain_agent_config(self, body: dict[str, Any]) -> dict[str, Any]:
        coord = self._domain_agents_coordinator()
        return coord.update_config(
            str(body.get("agent_name") or "").strip(),
            enabled=body["enabled"] if "enabled" in body else None,
            interval_minutes=int(body["interval_minutes"]) if body.get("interval_minutes") not in (None, "") else None,
        )

    def resolve_agent_proposal(self, body: dict[str, Any]) -> dict[str, Any]:
        coord = self._domain_agents_coordinator()
        return coord.gatekeeper.resolve_proposal(
            int(body.get("proposal_id") or 0),
            action=str(body.get("action") or "accept"),
            resolved_by="admin",
            include_vaults=bool(self.ctx.debug_mode),
        )

    def bulk_resolve_agent_proposals(self, body: dict[str, Any]) -> dict[str, Any]:
        coord = self._domain_agents_coordinator()
        raw_ids = body.get("proposal_ids") if isinstance(body.get("proposal_ids"), list) else []
        ids = [int(x) for x in raw_ids if str(x).strip().isdigit()]
        if not ids:
            raise ValueError("Zaznacz co najmniej jedną propozycję agenta")
        return coord.gatekeeper.bulk_resolve_proposals(
            ids,
            action=str(body.get("action") or "accept"),
            resolved_by="admin",
            include_vaults=bool(self.ctx.debug_mode),
        )

    def get_pantry_overview(self) -> dict[str, Any]:
        from .domain_agents import evaluate_vacation_shopping_policy  # noqa: PLC0415
        from .pantry_agent import PantryForecaster  # noqa: PLC0415

        coord = self._domain_agents_coordinator()
        pf = coord.get_presence_forecast()
        vac_pol = evaluate_vacation_shopping_policy(pf)
        forecaster = PantryForecaster(self.ctx.pg)
        prods = forecaster.list_products(include_vaults=bool(self.ctx.debug_mode), only_tracked=False, limit=160)
        proposals = [
            p for p in coord.gatekeeper.list_proposals(status="pending", include_vaults=bool(self.ctx.debug_mode), limit=100)
            if p.get("kind") == "shopping_suggestion"
        ]
        # Recent aliases sample for transparency
        aliases: list[dict[str, Any]] = []
        try:
            with self.ctx.pg._tx() as cur:
                cur.execute(
                    """
                    SELECT a.alias_norm, a.raw_sample, a.product_id, p.display_name, a.learned_by
                    FROM pantry_aliases a
                    JOIN pantry_products p ON p.product_id = a.product_id
                    ORDER BY a.created_at DESC
                    LIMIT 40
                    """
                )
                aliases = [
                    {
                        "alias_norm": str(r[0]),
                        "raw_sample": str(r[1]),
                        "product_id": int(r[2]),
                        "display_name": str(r[3]),
                        "learned_by": str(r[4]),
                    }
                    for r in cur.fetchall()
                ]
        except Exception:
            aliases = []

        tracked = [p for p in prods if p["track_consumption"]]
        recurring = [p for p in tracked if p.get("detected_pattern", "recurring") == "recurring"]
        rare_cnt = sum(1 for p in prods if p.get("detected_pattern") == "rare")
        one_off_cnt = sum(1 for p in prods if p.get("detected_pattern") == "one_off")
        overdue_cnt = sum(1 for p in recurring if p["urgency"] == "overdue")
        soon_cnt = sum(1 for p in recurring if p["urgency"] == "soon")
        this_wk_cnt = sum(1 for p in recurring if p["urgency"] == "this_week")
        return {
            "ok": True,
            "debug_mode": bool(self.ctx.debug_mode),
            "products": prods,
            "proposals": proposals,
            "aliases": aliases,
            "presence_forecast": pf,
            "vacation_policy": vac_pol,
            "summary": {
                "total_products": len(prods),
                "tracked_count": len(tracked),
                "recurring_count": len(recurring),
                "rare_count": rare_cnt,
                "one_off_count": one_off_cnt,
                "overdue_count": overdue_cnt,
                "soon_count": soon_cnt,
                "this_week_count": this_wk_cnt,
                "trips_count": int(pf.get("trips_count") or 0),
                "pending_suggestions": len(proposals),
            },
        }

    def recompute_pantry_and_calendar(self) -> dict[str, Any]:
        coord = self._domain_agents_coordinator()
        cal_res = coord.run_agent("calendar", trigger_type="manual", force=True)
        pan_res = coord.run_agent("pantry_shopping", trigger_type="manual", force=True)
        return {"ok": True, "calendar": cal_res, "pantry": pan_res}

    def save_pantry_product(self, body: dict[str, Any]) -> dict[str, Any]:
        from .pantry_agent import PantryForecaster  # noqa: PLC0415

        forecaster = PantryForecaster(self.ctx.pg)
        out = forecaster.save_product(body)
        coord = self._domain_agents_coordinator()
        forecaster.recompute_forecasts(presence_forecast=coord.get_presence_forecast())
        return out

    def add_pantry_product_to_shopping(self, body: dict[str, Any]) -> dict[str, Any]:
        pid = int(body.get("product_id") or 0)
        with self.ctx.pg._tx() as cur:
            cur.execute(
                """
                SELECT product_id, display_name, category, last_quantity, last_unit, last_store,
                       days_until_runout, trip_adjustment_note, scope
                FROM pantry_products WHERE product_id = %s
                """,
                (pid,),
            )
            r = cur.fetchone()
            if r is None:
                raise ValueError(f"Nie znaleziono produktu spiżarni #{pid}")
            scope = str(r[8] or "HOUSEHOLD")
            if scope.startswith("PRIVATE:") and not self.ctx.debug_mode:
                raise PermissionError("Brak dostępu do produktu z sejfu prywatnego")
        qty_s = f"{float(r[3]):g} {r[4]}".strip() if r[3] else ""
        smgr = ShoppingListManager(self.ctx.pg, on_changed=self._invalidate_ledger_caches)
        added = smgr.add_item(
            name=str(r[1]),
            quantity=qty_s,
            category=str(r[2] or ""),
            store=str(r[5] or ""),
            priority="urgent" if (r[6] is not None and float(r[6]) <= 0) else "normal",
            scope=scope,
            added_by="pantry_shopping",
            source="agent_pantry",
            note=str(r[7] or "z prognozy spiżarni")[:180],
        )
        return {"ok": True, "item": added}

    def save_pantry_alias(self, body: dict[str, Any]) -> dict[str, Any]:
        from .pantry_agent import PantryForecaster  # noqa: PLC0415

        forecaster = PantryForecaster(self.ctx.pg)
        return forecaster.save_alias(
            raw_text=str(body.get("raw_text") or "").strip(),
            product_id=int(body.get("product_id") or 0),
        )

    def bulk_pantry_products_action(self, body: dict[str, Any]) -> dict[str, Any]:
        from .pantry_agent import PantryForecaster  # noqa: PLC0415

        action = str(body.get("action") or "").strip().lower()
        raw_ids = body.get("product_ids") if isinstance(body.get("product_ids"), list) else []
        ids = [int(x) for x in raw_ids if str(x).strip().isdigit()]
        if not ids:
            raise ValueError("Zaznacz co najmniej jeden produkt w spiżarni")
        changed = 0
        recompute = False
        if action == "add_to_shopping":
            for pid in ids:
                try:
                    self.add_pantry_product_to_shopping({"product_id": pid})
                    changed += 1
                except Exception:
                    continue
        elif action == "set_pattern":
            pat = str(body.get("purchase_pattern") or "auto").strip().lower()
            if pat not in ("auto", "recurring", "rare", "one_off"):
                raise ValueError(f"Nieprawidłowy wzorzec zakupu: {pat!r}")
            with self.ctx.pg._tx() as cur:
                cur.execute(
                    "UPDATE pantry_products SET purchase_pattern = %s, updated_at = NOW() WHERE product_id = ANY(%s)",
                    (pat, ids),
                )
                changed = int(cur.rowcount or 0)
            recompute = True
        elif action in ("mute", "unmute"):
            track = action == "unmute"
            with self.ctx.pg._tx() as cur:
                cur.execute(
                    "UPDATE pantry_products SET track_consumption = %s, updated_at = NOW() WHERE product_id = ANY(%s)",
                    (track, ids),
                )
                changed = int(cur.rowcount or 0)
            recompute = True
        elif action == "delete":
            with self.ctx.pg._tx() as cur:
                cur.execute("DELETE FROM pantry_products WHERE product_id = ANY(%s)", (ids,))
                changed = int(cur.rowcount or 0)
            recompute = True
        else:
            raise ValueError(f"Nieznana akcja masowa spiżarni: {action!r}")

        if recompute and changed > 0:
            try:
                forecaster = PantryForecaster(self.ctx.pg)
                coord = self._domain_agents_coordinator()
                forecaster.recompute_forecasts(presence_forecast=coord.get_presence_forecast())
            except Exception as exc:
                log.debug("Pantry recompute after bulk skipped: %s", exc)
        return {"ok": True, "action": action, "changed": changed}

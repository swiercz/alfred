"""Unified cross-container Background Job Tracker for Alfred (in-memory + Redis).

Used by BOTH `alfred-admin-ui-1` (interactive admin operations such as AI
sentiment narrative generation, embeddings backfill, smoke tests, morning
briefing, chat compression/import, biometrics rebuild, scope reclassification)
AND `alfred-orchestrator-1` (`orchestrator/scheduler.py`: hourly L3, nightly
dreaming, weekly 90-day dreaming, live sentiment scoring, L2 compression).

Design guarantees:
- Zero crashes when Redis is unavailable or mocked (`redis_client=None`)
- Auto-expiring Redis keys (`alfred:jobs:active:<id>`, TTL=900s) so crashed
  containers never leave stale ghost jobs behind
- Wall-clock `started_ts` for accurate cross-container elapsed seconds
- Structured progress, processing rate (`rate_per_sec`), ETA (`eta_s`),
  and model attribution (`model`, `model_key`) for live telemetry in both
  the topbar popover and Administration
- 24-hour rolling `recent` history (up to 40 items) persisted in Redis so
  Administration keeps full history independently of client-side popover clearing
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import threading
import time
import uuid
from collections import deque
from contextlib import contextmanager
from typing import Any, Iterator

log = logging.getLogger("alfred.jobs")

ACTIVE_KEY_PREFIX = "alfred:jobs:active:"
RECENT_LIST_KEY = "alfred:jobs:recent"
DEFAULT_ACTIVE_TTL_S = 900
RECENT_MAX_ITEMS = 40
RECENT_WINDOW_S = 86400  # keep 24h history for Administration


def infer_model_info(
    *,
    kind: str = "",
    label: str = "",
    detail: str = "",
    model: str = "",
    model_key: str = "",
) -> tuple[str, str]:
    """Resolve human model display name and canonical slot key (`bocian`, `gemma`, `qwen-flash`, `embedder`, `stt`, `gemini`, `cpu`)."""
    m_lbl = str(model or "").strip()
    m_key = str(model_key or "").strip().lower()
    if m_key in ("qwen", "qwen3", "qwen3.8", "qwen-flash", "qwen3.8-flash", "weekly"):
        m_key = "qwen-flash"
    elif m_key in ("gemma", "gemma-4-12b", "gemma4", "night"):
        m_key = "gemma"
    elif m_key in ("bocian", "bocian-s", "bocian-s-1.01", "continuous"):
        m_key = "bocian"
    elif m_key in ("e5", "e5-large", "embedder", "fast"):
        m_key = "embedder"
    elif m_key in ("stt", "stt_pass2", "canary", "whisper", "cam++", "biometrics"):
        m_key = "stt"
    elif m_key in ("gemini", "cloud"):
        m_key = "gemini"
    elif m_key in ("cpu", "pg", "system", "io", "matrix", "docker"):
        m_key = "cpu"

    if m_lbl and m_key:
        return m_lbl, m_key

    hay = f"{kind} {label} {detail} {m_lbl}".lower()
    if not m_key:
        if "qwen" in hay:
            m_key = "qwen-flash"
        elif "bocian" in hay:
            m_key = "bocian"
        elif "gemma" in hay or any(
            k in str(kind or "").lower()
            for k in ("dreaming", "sched_hourly_l3", "sched_nightly", "l1_compress", "bridges_compress")
        ):
            m_key = "gemma"
        elif "gemini" in hay:
            m_key = "gemini"
        elif "embed" in hay or "pgvector" in hay or "e5" in hay or "sentiment_live" in str(kind or "").lower():
            m_key = "embedder"
        elif "stt" in hay or "whisper" in hay or "canary" in hay or "bio" in str(kind or "").lower() or "cam++" in hay:
            m_key = "stt"
        else:
            m_key = "cpu"

    if not m_lbl:
        default_labels = {
            "bocian": "Bocian-S-1.01",
            "gemma": "Gemma-4-12B",
            "qwen-flash": "Qwen3.8-Flash",
            "embedder": "E5-Large (CPU)",
            "stt": "STT / Biometria (CPU)",
            "gemini": "Gemini (Chmura)",
            "cpu": "System / PG",
        }
        m_lbl = default_labels.get(m_key, "System / PG")

    return m_lbl, m_key


def compute_progress_metrics(
    *,
    done: int | float | None = None,
    total: int | float | None = None,
    elapsed_s: float = 0.0,
    rate_per_sec: float | None = None,
) -> dict[str, Any]:
    """Compute consistent `done`, `total`, `progress_pct`, `rate_per_sec`, and `eta_s`."""
    d_val: int | None = None
    t_val: int | None = None
    try:
        if done is not None:
            d_val = max(0, int(done))
    except (TypeError, ValueError):
        d_val = None
    try:
        if total is not None:
            t_val = max(0, int(total))
    except (TypeError, ValueError):
        t_val = None

    pct: float | None = None
    if d_val is not None and t_val is not None and t_val > 0:
        pct = round(min(100.0, max(0.0, (100.0 * d_val) / t_val)), 1)

    rate: float | None = None
    if rate_per_sec is not None:
        try:
            r_f = float(rate_per_sec)
            if r_f >= 0:
                rate = round(r_f, 2)
        except (TypeError, ValueError):
            rate = None
    if rate is None and d_val is not None and d_val > 0 and elapsed_s >= 0.25:
        rate = round(d_val / float(elapsed_s), 2)

    eta: float | None = None
    if d_val is not None and t_val is not None and t_val > d_val and rate is not None and rate > 0:
        eta = round((t_val - d_val) / rate, 1)

    return {
        "done": d_val,
        "total": t_val,
        "progress_pct": pct,
        "rate_per_sec": rate,
        "eta_s": eta,
    }


class TrackedJobHandle:
    """Mutable handle yielded inside `BackgroundJobTracker.track(...)`."""

    def __init__(self, tracker: "BackgroundJobTracker", job_id: str) -> None:
        self._tracker = tracker
        self.job_id = job_id
        self.finish_detail: str | None = None
        self.finish_done: int | None = None
        self.finish_total: int | None = None
        self.finish_unit: str | None = None
        self.record_recent: bool = True

    def update(
        self,
        detail: str | None = None,
        *,
        label: str | None = None,
        severity: str | None = None,
        model: str | None = None,
        model_key: str | None = None,
        done: int | None = None,
        total: int | None = None,
        unit: str | None = None,
        stage: str | None = None,
        rate_per_sec: float | None = None,
    ) -> None:
        self._tracker.update_job(
            self.job_id,
            detail=detail,
            label=label,
            severity=severity,
            model=model,
            model_key=model_key,
            done=done,
            total=total,
            unit=unit,
            stage=stage,
            rate_per_sec=rate_per_sec,
        )


class BackgroundJobTracker:
    """Thread-safe local + Redis registry of active and recently finished background jobs."""

    def __init__(
        self,
        *,
        redis_client: Any = None,
        source: str = "admin-ui",
        default_ttl_s: int = DEFAULT_ACTIVE_TTL_S,
    ) -> None:
        self._r = redis_client
        self.source = source
        self.default_ttl_s = max(30, int(default_ttl_s))
        self._lock = threading.Lock()
        self._active: dict[str, dict[str, Any]] = {}
        self._recent: deque[dict[str, Any]] = deque(maxlen=RECENT_MAX_ITEMS)

    def attach_redis(self, redis_client: Any) -> None:
        self._r = redis_client

    def clear_stale_for_source(self, source: str | None = None) -> int:
        """Delete orphaned Redis `active` keys belonging to `source` left behind by a restarted/crashed container."""
        if self._r is None:
            return 0
        target_src = str(source or self.source or "").strip()
        if not target_src:
            return 0
        removed = 0
        with self._lock:
            local_ids = set(self._active.keys())
        try:
            if hasattr(self._r, "scan_iter"):
                keys = list(self._r.scan_iter(match=f"{ACTIVE_KEY_PREFIX}*", count=100))
            else:
                keys = list(self._r.keys(f"{ACTIVE_KEY_PREFIX}*") or [])
            if not keys:
                return 0
            raw_vals = self._r.mget(keys)
            for k, raw in zip(keys, raw_vals):
                if not raw:
                    continue
                try:
                    obj = json.loads(raw.decode("utf-8") if isinstance(raw, bytes) else str(raw))
                except Exception:
                    continue
                jid = str(obj.get("id") or "")
                if str(obj.get("source") or "").strip() == target_src and jid not in local_ids:
                    self._r.delete(k)
                    removed += 1
        except Exception:
            pass
        return removed

    def _redis_set_active(self, job_id: str, payload: dict[str, Any], ttl_s: int) -> None:
        if self._r is None:
            return
        try:
            self._r.setex(f"{ACTIVE_KEY_PREFIX}{job_id}", ttl_s, json.dumps(payload, ensure_ascii=False))
        except Exception:
            pass

    def _redis_del_active(self, job_id: str) -> None:
        if self._r is None:
            return
        try:
            self._r.delete(f"{ACTIVE_KEY_PREFIX}{job_id}")
        except Exception:
            pass

    def _redis_push_recent(self, payload: dict[str, Any]) -> None:
        if self._r is None:
            return
        try:
            self._r.lpush(RECENT_LIST_KEY, json.dumps(payload, ensure_ascii=False))
            self._r.ltrim(RECENT_LIST_KEY, 0, RECENT_MAX_ITEMS - 1)
            self._r.expire(RECENT_LIST_KEY, RECENT_WINDOW_S + 300)
        except Exception:
            pass

    def start_job(
        self,
        *,
        kind: str,
        label: str,
        detail: str = "",
        tab: str = "overview",
        subtab: str | None = None,
        severity: str = "blue",
        source: str | None = None,
        job_id: str | None = None,
        ttl_s: int | None = None,
        model: str = "",
        model_key: str = "",
        done: int | None = None,
        total: int | None = None,
        unit: str = "",
        stage: str = "",
        rate_per_sec: float | None = None,
    ) -> str:
        jid = job_id or f"{kind}-{uuid.uuid4().hex[:8]}"
        now_ts = time.time()
        m_lbl, m_key = infer_model_info(kind=kind, label=label, detail=detail, model=model, model_key=model_key)
        entry: dict[str, Any] = {
            "id": jid,
            "kind": str(kind or "task"),
            "label": str(label or kind or "Zadanie w tle"),
            "detail": str(detail or ""),
            "stage": str(stage or ""),
            "tab": str(tab or "overview"),
            "subtab": subtab,
            "severity": str(severity or "blue"),
            "source": str(source or self.source),
            "model": m_lbl,
            "model_key": m_key,
            "done": int(done) if done is not None else None,
            "total": int(total) if total is not None else None,
            "unit": str(unit or ""),
            "rate_per_sec": float(rate_per_sec) if rate_per_sec is not None else None,
            "status": "running",
            "started_ts": now_ts,
            "started_at": dt.datetime.now().astimezone().isoformat(),
            "updated_ts": now_ts,
            "ttl_s": int(ttl_s or self.default_ttl_s),
        }
        with self._lock:
            self._active[jid] = entry
        self._redis_set_active(jid, entry, entry["ttl_s"])
        return jid

    def update_job(
        self,
        job_id: str,
        *,
        detail: str | None = None,
        label: str | None = None,
        severity: str | None = None,
        model: str | None = None,
        model_key: str | None = None,
        done: int | None = None,
        total: int | None = None,
        unit: str | None = None,
        stage: str | None = None,
        rate_per_sec: float | None = None,
    ) -> None:
        with self._lock:
            entry = self._active.get(job_id)
            if entry is None:
                return
            if detail is not None:
                entry["detail"] = str(detail)
            if label is not None:
                entry["label"] = str(label)
            if severity is not None:
                entry["severity"] = str(severity)
            if model is not None or model_key is not None:
                m_lbl, m_key = infer_model_info(
                    kind=str(entry.get("kind") or ""),
                    label=str(entry.get("label") or ""),
                    detail=str(entry.get("detail") or ""),
                    model=model if model is not None else str(entry.get("model") or ""),
                    model_key=model_key if model_key is not None else str(entry.get("model_key") or ""),
                )
                entry["model"] = m_lbl
                entry["model_key"] = m_key
            if done is not None:
                entry["done"] = max(0, int(done))
            if total is not None:
                entry["total"] = max(0, int(total))
            if unit is not None:
                entry["unit"] = str(unit)
            if stage is not None:
                entry["stage"] = str(stage)
            if rate_per_sec is not None:
                entry["rate_per_sec"] = float(rate_per_sec)
            entry["updated_ts"] = time.time()
            snap = dict(entry)
        self._redis_set_active(job_id, snap, int(snap.get("ttl_s") or self.default_ttl_s))

    def finish_job(
        self,
        job_id: str,
        *,
        status: str = "done",
        detail: str | None = None,
        error: str | None = None,
        done: int | None = None,
        total: int | None = None,
        unit: str | None = None,
        record_recent: bool = True,
    ) -> None:
        now_ts = time.time()
        with self._lock:
            entry = self._active.pop(job_id, None)
        self._redis_del_active(job_id)
        if not record_recent or entry is None:
            return
        elapsed = round(max(0.0, now_ts - float(entry.get("started_ts") or now_ts)), 1)
        fin_done = done if done is not None else entry.get("done")
        fin_total = total if total is not None else entry.get("total")
        if status != "error" and fin_done is None and fin_total is not None:
            fin_done = fin_total
        fin_unit = str(unit if unit is not None else (entry.get("unit") or ""))
        prog = compute_progress_metrics(
            done=fin_done,
            total=fin_total,
            elapsed_s=elapsed,
            rate_per_sec=entry.get("rate_per_sec"),
        )
        m_lbl, m_key = infer_model_info(
            kind=str(entry.get("kind") or ""),
            label=str(entry.get("label") or ""),
            detail=str(detail if detail is not None else (error or entry.get("detail") or "")),
            model=str(entry.get("model") or ""),
            model_key=str(entry.get("model_key") or ""),
        )
        rec = {
            "id": entry["id"],
            "kind": entry["kind"],
            "label": entry["label"],
            "detail": str(detail if detail is not None else (error or entry.get("detail") or "")),
            "stage": str(entry.get("stage") or ""),
            "tab": entry.get("tab") or "overview",
            "subtab": entry.get("subtab"),
            "severity": "err" if status == "error" else "ok",
            "source": entry.get("source") or self.source,
            "model": m_lbl,
            "model_key": m_key,
            "done": prog["done"],
            "total": prog["total"],
            "unit": fin_unit,
            "progress_pct": 100.0 if (status != "error" and prog["total"]) else prog["progress_pct"],
            "rate_per_sec": prog["rate_per_sec"],
            "status": "error" if status == "error" else "done",
            "elapsed_s": elapsed,
            "started_at": entry.get("started_at"),
            "finished_ts": now_ts,
            "finished_at": dt.datetime.now().astimezone().isoformat(),
        }
        with self._lock:
            self._recent.appendleft(rec)
        self._redis_push_recent(rec)

    def record_completed(
        self,
        *,
        kind: str,
        label: str,
        detail: str = "",
        tab: str = "overview",
        subtab: str | None = None,
        status: str = "done",
        elapsed_s: float = 0.0,
        source: str | None = None,
        job_id: str | None = None,
        model: str = "",
        model_key: str = "",
        done: int | None = None,
        total: int | None = None,
        unit: str = "",
        rate_per_sec: float | None = None,
    ) -> None:
        """Directly append a finished external/async job (e.g. Dreaming, Backfill) to recent history."""
        now_ts = time.time()
        el = round(max(0.0, float(elapsed_s or 0.0)), 1)
        m_lbl, m_key = infer_model_info(kind=kind, label=label, detail=detail, model=model, model_key=model_key)
        prog = compute_progress_metrics(done=done, total=total, elapsed_s=el, rate_per_sec=rate_per_sec)
        rec = {
            "id": job_id or f"{kind}-{uuid.uuid4().hex[:8]}",
            "kind": str(kind or "task"),
            "label": str(label or kind),
            "detail": str(detail or ""),
            "tab": str(tab or "overview"),
            "subtab": subtab,
            "severity": "err" if status == "error" else "ok",
            "source": str(source or self.source),
            "model": m_lbl,
            "model_key": m_key,
            "done": prog["done"],
            "total": prog["total"],
            "unit": str(unit or ""),
            "progress_pct": 100.0 if (status != "error" and prog["total"]) else prog["progress_pct"],
            "rate_per_sec": prog["rate_per_sec"],
            "status": "error" if status == "error" else "done",
            "elapsed_s": el,
            "finished_ts": now_ts,
            "finished_at": dt.datetime.now().astimezone().isoformat(),
        }
        with self._lock:
            self._recent.appendleft(rec)
        self._redis_push_recent(rec)

    @contextmanager
    def track(
        self,
        *,
        kind: str,
        label: str,
        detail: str = "",
        tab: str = "overview",
        subtab: str | None = None,
        severity: str = "blue",
        source: str | None = None,
        ttl_s: int | None = None,
        record_recent: bool = True,
        model: str = "",
        model_key: str = "",
        done: int | None = None,
        total: int | None = None,
        unit: str = "",
        stage: str = "",
    ) -> Iterator[TrackedJobHandle]:
        jid = self.start_job(
            kind=kind,
            label=label,
            detail=detail,
            tab=tab,
            subtab=subtab,
            severity=severity,
            source=source,
            ttl_s=ttl_s,
            model=model,
            model_key=model_key,
            done=done,
            total=total,
            unit=unit,
            stage=stage,
        )
        handle = TrackedJobHandle(self, jid)
        handle.record_recent = bool(record_recent)
        try:
            yield handle
        except Exception as exc:
            self.finish_job(
                jid,
                status="error",
                error=str(exc)[:180],
                done=handle.finish_done,
                total=handle.finish_total,
                unit=handle.finish_unit,
                record_recent=handle.record_recent,
            )
            raise
        else:
            self.finish_job(
                jid,
                status="done",
                detail=handle.finish_detail,
                done=handle.finish_done,
                total=handle.finish_total,
                unit=handle.finish_unit,
                record_recent=handle.record_recent,
            )

    def list_active(self) -> list[dict[str, Any]]:
        """Return merged live active jobs from this process AND other containers via Redis."""
        now_ts = time.time()
        merged: dict[str, dict[str, Any]] = {}
        with self._lock:
            for jid, entry in self._active.items():
                merged[jid] = dict(entry)

        if self._r is not None:
            try:
                if hasattr(self._r, "scan_iter"):
                    keys = list(self._r.scan_iter(match=f"{ACTIVE_KEY_PREFIX}*", count=50))
                else:
                    keys = list(self._r.keys(f"{ACTIVE_KEY_PREFIX}*") or [])
                if keys:
                    raw_vals = self._r.mget(keys)
                    for raw in raw_vals:
                        if not raw:
                            continue
                        try:
                            obj = json.loads(raw.decode("utf-8") if isinstance(raw, bytes) else str(raw))
                        except Exception:
                            continue
                        jid = str(obj.get("id") or "")
                        if jid and jid not in merged:
                            merged[jid] = obj
            except Exception:
                pass

        out: list[dict[str, Any]] = []
        for obj in merged.values():
            started = float(obj.get("started_ts") or now_ts)
            elapsed = round(max(0.0, now_ts - started), 1)
            det = str(obj.get("detail") or "").strip()
            det_with_time = f"{det} ({elapsed} s)" if det else f"w trakcie ({elapsed} s)"
            m_lbl, m_key = infer_model_info(
                kind=str(obj.get("kind") or ""),
                label=str(obj.get("label") or ""),
                detail=det,
                model=str(obj.get("model") or ""),
                model_key=str(obj.get("model_key") or ""),
            )
            prog = compute_progress_metrics(
                done=obj.get("done"),
                total=obj.get("total"),
                elapsed_s=elapsed,
                rate_per_sec=obj.get("rate_per_sec"),
            )
            out.append(
                {
                    "id": str(obj.get("id") or ""),
                    "kind": str(obj.get("kind") or "task"),
                    "label": str(obj.get("label") or "Zadanie w tle"),
                    "detail": det_with_time,
                    "raw_detail": det,
                    "stage": str(obj.get("stage") or ""),
                    "tab": str(obj.get("tab") or "overview"),
                    "subtab": obj.get("subtab"),
                    "severity": str(obj.get("severity") or "blue"),
                    "source": str(obj.get("source") or ""),
                    "model": m_lbl,
                    "model_key": m_key,
                    "done": prog["done"],
                    "total": prog["total"],
                    "unit": str(obj.get("unit") or ""),
                    "progress_pct": prog["progress_pct"],
                    "rate_per_sec": prog["rate_per_sec"],
                    "eta_s": prog["eta_s"],
                    "status": "running",
                    "elapsed_s": elapsed,
                    "started_ts": started,
                    "started_at": obj.get("started_at"),
                }
            )
        out.sort(key=lambda x: x["started_ts"], reverse=True)
        return out

    def list_recent(self, *, limit: int = 12, max_age_s: int = RECENT_WINDOW_S) -> list[dict[str, Any]]:
        """Return recently completed/errored jobs (newest first, deduplicated across Redis + local)."""
        now_ts = time.time()
        cutoff = now_ts - max(30, int(max_age_s))
        by_id: dict[str, dict[str, Any]] = {}

        if self._r is not None:
            try:
                raw_list = self._r.lrange(RECENT_LIST_KEY, 0, RECENT_MAX_ITEMS - 1) or []
                for raw in raw_list:
                    try:
                        obj = json.loads(raw.decode("utf-8") if isinstance(raw, bytes) else str(raw))
                    except Exception:
                        continue
                    fts = float(obj.get("finished_ts") or 0)
                    jid = str(obj.get("id") or "")
                    if jid and fts >= cutoff and jid not in by_id:
                        by_id[jid] = obj
            except Exception:
                pass

        with self._lock:
            for obj in self._recent:
                fts = float(obj.get("finished_ts") or 0)
                jid = str(obj.get("id") or "")
                if jid and fts >= cutoff and jid not in by_id:
                    by_id[jid] = dict(obj)

        items = sorted(by_id.values(), key=lambda x: float(x.get("finished_ts") or 0), reverse=True)
        enriched: list[dict[str, Any]] = []
        for obj in items[: max(1, int(limit))]:
            m_lbl, m_key = infer_model_info(
                kind=str(obj.get("kind") or ""),
                label=str(obj.get("label") or ""),
                detail=str(obj.get("detail") or ""),
                model=str(obj.get("model") or ""),
                model_key=str(obj.get("model_key") or ""),
            )
            el = float(obj.get("elapsed_s") or 0.0)
            prog = compute_progress_metrics(
                done=obj.get("done"),
                total=obj.get("total"),
                elapsed_s=el,
                rate_per_sec=obj.get("rate_per_sec"),
            )
            enriched.append(
                {
                    **obj,
                    "model": m_lbl,
                    "model_key": m_key,
                    "done": prog["done"],
                    "total": prog["total"],
                    "unit": str(obj.get("unit") or ""),
                    "progress_pct": obj.get("progress_pct") if obj.get("progress_pct") is not None else prog["progress_pct"],
                    "rate_per_sec": prog["rate_per_sec"],
                }
            )
        return enriched

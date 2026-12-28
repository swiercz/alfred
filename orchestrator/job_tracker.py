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
- Compact rolling `recent` history (last 10 min, max 8 entries) so fast jobs
  remain visible in the Admin UI "Zadania w tle" popover after completion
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
RECENT_MAX_ITEMS = 12
RECENT_WINDOW_S = 600  # show completed/errored jobs for 10 minutes


class TrackedJobHandle:
    """Mutable handle yielded inside `BackgroundJobTracker.track(...)`."""

    def __init__(self, tracker: "BackgroundJobTracker", job_id: str) -> None:
        self._tracker = tracker
        self.job_id = job_id
        self.finish_detail: str | None = None
        self.record_recent: bool = True

    def update(
        self,
        detail: str | None = None,
        *,
        label: str | None = None,
        severity: str | None = None,
    ) -> None:
        self._tracker.update_job(self.job_id, detail=detail, label=label, severity=severity)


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
            self._r.expire(RECENT_LIST_KEY, RECENT_WINDOW_S + 120)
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
    ) -> str:
        jid = job_id or f"{kind}-{uuid.uuid4().hex[:8]}"
        now_ts = time.time()
        entry: dict[str, Any] = {
            "id": jid,
            "kind": str(kind or "task"),
            "label": str(label or kind or "Zadanie w tle"),
            "detail": str(detail or ""),
            "tab": str(tab or "overview"),
            "subtab": subtab,
            "severity": str(severity or "blue"),
            "source": str(source or self.source),
            "status": "running",
            "started_ts": now_ts,
            "started_at": dt.datetime.now().astimezone().isoformat(),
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
            snap = dict(entry)
        self._redis_set_active(job_id, snap, int(snap.get("ttl_s") or self.default_ttl_s))

    def finish_job(
        self,
        job_id: str,
        *,
        status: str = "done",
        detail: str | None = None,
        error: str | None = None,
        record_recent: bool = True,
    ) -> None:
        now_ts = time.time()
        with self._lock:
            entry = self._active.pop(job_id, None)
        self._redis_del_active(job_id)
        if not record_recent or entry is None:
            return
        elapsed = round(max(0.0, now_ts - float(entry.get("started_ts") or now_ts)), 1)
        rec = {
            "id": entry["id"],
            "kind": entry["kind"],
            "label": entry["label"],
            "detail": str(detail if detail is not None else (error or entry.get("detail") or "")),
            "tab": entry.get("tab") or "overview",
            "subtab": entry.get("subtab"),
            "severity": "err" if status == "error" else "ok",
            "source": entry.get("source") or self.source,
            "status": "error" if status == "error" else "done",
            "elapsed_s": elapsed,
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
    ) -> None:
        """Directly append a finished external/async job (e.g. Dreaming, Backfill) to recent history."""
        now_ts = time.time()
        rec = {
            "id": job_id or f"{kind}-{uuid.uuid4().hex[:8]}",
            "kind": str(kind or "task"),
            "label": str(label or kind),
            "detail": str(detail or ""),
            "tab": str(tab or "overview"),
            "subtab": subtab,
            "severity": "err" if status == "error" else "ok",
            "source": str(source or self.source),
            "status": "error" if status == "error" else "done",
            "elapsed_s": round(max(0.0, float(elapsed_s or 0.0)), 1),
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
                record_recent=handle.record_recent,
            )
            raise
        else:
            self.finish_job(
                jid,
                status="done",
                detail=handle.finish_detail,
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
            out.append(
                {
                    "id": str(obj.get("id") or ""),
                    "kind": str(obj.get("kind") or "task"),
                    "label": str(obj.get("label") or "Zadanie w tle"),
                    "detail": det_with_time,
                    "raw_detail": det,
                    "tab": str(obj.get("tab") or "overview"),
                    "subtab": obj.get("subtab"),
                    "severity": str(obj.get("severity") or "blue"),
                    "source": str(obj.get("source") or ""),
                    "status": "running",
                    "elapsed_s": elapsed,
                    "started_ts": started,
                }
            )
        out.sort(key=lambda x: x["started_ts"], reverse=True)
        return out

    def list_recent(self, *, limit: int = 6, max_age_s: int = RECENT_WINDOW_S) -> list[dict[str, Any]]:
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
        return items[: max(1, int(limit))]

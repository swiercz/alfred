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
from typing import Any, Callable, Iterator

log = logging.getLogger("alfred.jobs")

ACTIVE_KEY_PREFIX = "alfred:jobs:active:"
CANCEL_KEY_PREFIX = "alfred:jobs:cancel:"
RECENT_LIST_KEY = "alfred:jobs:recent"
DEFAULT_ACTIVE_TTL_S = 900
DEFAULT_CANCEL_TTL_S = 600
RECENT_MAX_ITEMS = 40
RECENT_WINDOW_S = 86400  # keep 24h history for Administration

_THREAD_LOCAL = threading.local()


class JobCancelledError(RuntimeError):
    """Raised cooperatively when a running background job is stopped/cancelled by the user."""

    def __init__(self, job_id: str = "", reason: str = "Zatrzymano ręcznie przez użytkownika") -> None:
        self.job_id = str(job_id or "")
        self.reason = str(reason or "Zatrzymano ręcznie przez użytkownika")
        super().__init__(self.reason)


def current_job_cancel_check() -> Callable[[], bool] | None:
    """Return the active thread's cooperative cancel predicate (or None outside a cancellable job)."""
    fn = getattr(_THREAD_LOCAL, "cancel_check", None)
    return fn if callable(fn) else None


def is_current_job_cancelled() -> bool:
    """Check whether the currently executing background job on this thread has been cancelled."""
    fn = current_job_cancel_check()
    if fn is None:
        return False
    try:
        return bool(fn())
    except Exception:
        return False


def check_current_job_cancelled(job_id: str = "", reason: str = "Zatrzymano ręcznie przez użytkownika") -> None:
    """Raise `JobCancelledError` immediately if the current thread's background job was cancelled."""
    if is_current_job_cancelled():
        raise JobCancelledError(job_id=job_id, reason=reason)


@contextmanager
def bind_job_cancel_check(fn: Callable[[], bool] | None) -> Iterator[None]:
    """Bind a thread-local cancellation predicate for the duration of a background job."""
    prev = getattr(_THREAD_LOCAL, "cancel_check", None)
    _THREAD_LOCAL.cancel_check = fn
    try:
        yield
    finally:
        _THREAD_LOCAL.cancel_check = prev


class _CancelEventAdapter:
    """Minimal `threading.Event`-compatible adapter backed by a cooperative cancel check callable."""

    def __init__(self, check_fn: Callable[[], bool]) -> None:
        self._check_fn = check_fn

    def is_set(self) -> bool:
        try:
            return bool(self._check_fn())
        except Exception:
            return False

    def wait(self, timeout: float | None = None) -> bool:
        if self.is_set():
            return True
        if timeout is None:
            while not self.is_set():
                time.sleep(0.1)
            return True
        deadline = time.monotonic() + max(0.0, float(timeout))
        while time.monotonic() < deadline:
            if self.is_set():
                return True
            time.sleep(min(0.1, max(0.01, deadline - time.monotonic())))
        return self.is_set()


# ---------------------------------------------------------------------------
# Cross-container per-job-type single-flight schedule locks (never overlap!)
# ---------------------------------------------------------------------------

SCHED_LOCK_KEY_PREFIX = "alfred:sched:lock:"
_SCHED_LOCK_GUARD = threading.Lock()
_SCHED_LOCAL_OWNERS: dict[str, str] = {}

_SCHED_JOB_ALIASES: dict[str, str] = {
    "hourly": "hourly_l3",
    "hourly_l3": "hourly_l3",
    "l2_to_l3": "hourly_l3",
    "sched_hourly_l3": "hourly_l3",
    "nightly": "nightly",
    "l1_to_l2": "nightly",
    "sched_nightly": "nightly",
    "weekly": "weekly",
    "weekly_deep": "weekly",
    "sched_weekly": "weekly",
    "sentiment": "sentiment_live",
    "sentiment_live": "sentiment_live",
    "sentiment_backfill": "sentiment_live",
    "proactive": "proactive_monitor",
    "proactive_once": "proactive_monitor",
    "proactive_monitor": "proactive_monitor",
    "sentiment_weekly_digest": "sentiment_weekly_digest",
    "ereceipts": "ereceipts_sync",
    "ereceipts_sync": "ereceipts_sync",
}


def normalize_schedule_job_type(job_type: str) -> str:
    raw = str(job_type or "").strip().lower()
    return _SCHED_JOB_ALIASES.get(raw, raw or "unknown")


def try_acquire_schedule_lock(
    redis_client: Any,
    job_type: str,
    owner: str,
    *,
    ttl_s: int = 1800,
) -> bool:
    """Atomically acquire a non-overlapping single-flight lock for scheduled `job_type`.

    Guarantees at most ONE run of `job_type` executes at a time across both local threads
    and all containers (`orchestrator`, `admin-ui`, `worker.py`, `weekly-scheduler`) via Redis `SET NX EX`.
    """
    jt = normalize_schedule_job_type(job_type)
    owner_s = str(owner or f"sched:{jt}:{time.time_ns()}").strip()
    eff_ttl = max(60, int(ttl_s or 1800))

    with _SCHED_LOCK_GUARD:
        if jt in _SCHED_LOCAL_OWNERS:
            return False
        _SCHED_LOCAL_OWNERS[jt] = owner_s

    if redis_client is not None:
        key = f"{SCHED_LOCK_KEY_PREFIX}{jt}"
        try:
            ok = bool(redis_client.set(key, owner_s, nx=True, ex=eff_ttl))
            if not ok:
                with _SCHED_LOCK_GUARD:
                    if _SCHED_LOCAL_OWNERS.get(jt) == owner_s:
                        _SCHED_LOCAL_OWNERS.pop(jt, None)
                return False
        except Exception as exc:
            log.debug("Redis schedule lock acquire fallback to local for %s: %s", jt, exc)
    return True


def refresh_schedule_lock(
    redis_client: Any,
    job_type: str,
    owner: str,
    *,
    ttl_s: int = 1800,
) -> bool:
    """Extend TTL on an active single-flight schedule lock while `owner` is still running."""
    if redis_client is None:
        return True
    jt = normalize_schedule_job_type(job_type)
    owner_s = str(owner or "").strip()
    if not owner_s:
        return False
    key = f"{SCHED_LOCK_KEY_PREFIX}{jt}"
    try:
        cur = redis_client.get(key)
        cur_s = cur.decode("utf-8") if isinstance(cur, (bytes, bytearray)) else (str(cur) if cur is not None else "")
        if cur_s == owner_s:
            redis_client.expire(key, max(60, int(ttl_s or 1800)))
            return True
    except Exception:
        pass
    return False


def release_schedule_lock(redis_client: Any, job_type: str, owner: str) -> None:
    """Release a single-flight schedule lock iff currently owned by `owner`."""
    jt = normalize_schedule_job_type(job_type)
    owner_s = str(owner or "").strip()
    if redis_client is not None and owner_s:
        key = f"{SCHED_LOCK_KEY_PREFIX}{jt}"
        try:
            cur = redis_client.get(key)
            cur_s = cur.decode("utf-8") if isinstance(cur, (bytes, bytearray)) else (str(cur) if cur is not None else "")
            if cur_s == owner_s:
                redis_client.delete(key)
        except Exception:
            pass
    with _SCHED_LOCK_GUARD:
        if _SCHED_LOCAL_OWNERS.get(jt) == owner_s:
            _SCHED_LOCAL_OWNERS.pop(jt, None)


def get_schedule_lock_owner(redis_client: Any, job_type: str) -> str | None:
    """Return the active owner holding the single-flight lock for `job_type`, or None if idle."""
    jt = normalize_schedule_job_type(job_type)
    with _SCHED_LOCK_GUARD:
        loc = _SCHED_LOCAL_OWNERS.get(jt)
    if loc:
        return loc
    if redis_client is not None:
        try:
            cur = redis_client.get(f"{SCHED_LOCK_KEY_PREFIX}{jt}")
            if cur:
                return cur.decode("utf-8") if isinstance(cur, (bytes, bytearray)) else str(cur)
        except Exception:
            pass
    return None


def clear_stale_schedule_locks(redis_client: Any, source_prefix: str) -> int:
    """Clear orphaned `alfred:sched:lock:*` keys left behind by a crashed/restarted container."""
    if redis_client is None or not source_prefix:
        return 0
    pfx = f"{str(source_prefix).strip()}:"
    removed = 0
    with _SCHED_LOCK_GUARD:
        active_local_owners = set(_SCHED_LOCAL_OWNERS.values())
    try:
        if hasattr(redis_client, "scan_iter"):
            keys = list(redis_client.scan_iter(match=f"{SCHED_LOCK_KEY_PREFIX}*", count=50))
        else:
            keys = list(redis_client.keys(f"{SCHED_LOCK_KEY_PREFIX}*") or [])
        for k in keys:
            cur = redis_client.get(k)
            if not cur:
                continue
            cur_s = cur.decode("utf-8") if isinstance(cur, (bytes, bytearray)) else str(cur)
            if cur_s.startswith(pfx) and cur_s not in active_local_owners:
                redis_client.delete(k)
                removed += 1
    except Exception:
        pass
    return removed


@contextmanager
def schedule_single_flight(
    redis_client: Any,
    job_type: str,
    owner: str,
    *,
    ttl_s: int = 1800,
) -> Iterator[bool]:
    """Context manager yielding True iff the single-flight lock for `job_type` was acquired."""
    acquired = try_acquire_schedule_lock(redis_client, job_type, owner, ttl_s=ttl_s)
    try:
        yield acquired
    finally:
        if acquired:
            release_schedule_lock(redis_client, job_type, owner)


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

    def is_cancelled(self) -> bool:
        return self._tracker.is_cancelled(self.job_id)

    def check_cancelled(self, reason: str = "Zatrzymano ręcznie przez użytkownika") -> None:
        if self._tracker.is_cancelled(self.job_id):
            raise JobCancelledError(self.job_id, reason=reason)

    def as_cancel_event(self) -> _CancelEventAdapter:
        return _CancelEventAdapter(self.is_cancelled)

    def register_cancel_callback(self, cb: Callable[[], None]) -> None:
        self._tracker.register_cancel_callback(self.job_id, cb)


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
        self._cancelled: set[str] = set()
        self._cancel_check_ts: dict[str, float] = {}
        self._cancel_callbacks: dict[str, list[Callable[[], None]]] = {}

    def attach_redis(self, redis_client: Any) -> None:
        self._r = redis_client

    def register_cancel_callback(self, job_id: str, cb: Callable[[], None]) -> None:
        jid = str(job_id or "").strip()
        if not jid or not callable(cb):
            return
        already = False
        with self._lock:
            self._cancel_callbacks.setdefault(jid, []).append(cb)
            already = jid in self._cancelled
        if already:
            try:
                cb()
            except Exception:
                pass

    def request_cancel(self, job_id: str, *, reason: str = "Zatrzymano ręcznie przez użytkownika") -> dict[str, Any]:
        """Request cooperative cancellation of a local OR cross-container (Redis) background job."""
        jid = str(job_id or "").strip()
        if not jid:
            return {"ok": False, "found_active": False, "cancel_requested": False}
        found_local = False
        found_redis = False
        callbacks: list[Callable[[], None]] = []
        with self._lock:
            self._cancelled.add(jid)
            entry = self._active.get(jid)
            if entry is not None:
                found_local = True
                entry["cancel_requested"] = True
                entry["status"] = "cancelling"
                entry["detail"] = "⏹️ Zatrzymywanie zadania…"
                entry["updated_ts"] = time.time()
                snap = dict(entry)
            else:
                snap = None
            callbacks = list(self._cancel_callbacks.get(jid) or [])

        if self._r is not None:
            try:
                self._r.setex(
                    f"{CANCEL_KEY_PREFIX}{jid}",
                    DEFAULT_CANCEL_TTL_S,
                    json.dumps({"job_id": jid, "reason": str(reason), "ts": time.time()}, ensure_ascii=False),
                )
            except Exception:
                pass
            if snap is not None:
                self._redis_set_active(jid, snap, int(snap.get("ttl_s") or self.default_ttl_s))
            else:
                # Cross-container job in another container (e.g. orchestrator) — mark its Redis active key as cancelling!
                try:
                    raw = self._r.get(f"{ACTIVE_KEY_PREFIX}{jid}")
                    if raw:
                        obj = json.loads(raw.decode("utf-8") if isinstance(raw, bytes) else str(raw))
                        if isinstance(obj, dict):
                            found_redis = True
                            obj["cancel_requested"] = True
                            obj["status"] = "cancelling"
                            obj["detail"] = "⏹️ Zatrzymywanie zadania…"
                            obj["updated_ts"] = time.time()
                            ttl = max(60, int(obj.get("ttl_s") or self.default_ttl_s))
                            self._redis_set_active(jid, obj, ttl)
                except Exception:
                    pass

        for cb in callbacks:
            try:
                cb()
            except Exception:
                pass

        return {
            "ok": True,
            "job_id": jid,
            "found_active": found_local or found_redis,
            "cancel_requested": True,
            "cross_container": bool(found_redis and not found_local),
        }

    def is_cancelled(self, job_id: str) -> bool:
        """Check whether cancellation has been requested for `job_id` (local + cross-container Redis)."""
        jid = str(job_id or "").strip()
        if not jid:
            return False
        now_m = time.monotonic()
        with self._lock:
            if jid in self._cancelled:
                return True
            last_chk = self._cancel_check_ts.get(jid, 0.0)
            if self._r is None or (now_m - last_chk) < 0.25:
                return False
            self._cancel_check_ts[jid] = now_m
        try:
            hit = bool(self._r.exists(f"{CANCEL_KEY_PREFIX}{jid}")) if hasattr(self._r, "exists") else bool(self._r.get(f"{CANCEL_KEY_PREFIX}{jid}"))
            if hit:
                with self._lock:
                    self._cancelled.add(jid)
                return True
        except Exception:
            pass
        return False

    def clear_cancel(self, job_id: str) -> None:
        jid = str(job_id or "").strip()
        if not jid:
            return
        with self._lock:
            self._cancelled.discard(jid)
            self._cancel_check_ts.pop(jid, None)
            self._cancel_callbacks.pop(jid, None)
        if self._r is not None:
            try:
                self._r.delete(f"{CANCEL_KEY_PREFIX}{jid}")
            except Exception:
                pass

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
        cancellable: bool = True,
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
            "cancellable": bool(cancellable),
            "cancel_requested": False,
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
            if detail is not None and not entry.get("cancel_requested"):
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
        self.clear_cancel(job_id)
        if not record_recent or entry is None:
            return
        norm_status = str(status or "done").strip().lower()
        if norm_status not in ("done", "error", "cancelled", "preempted"):
            norm_status = "done"
        elapsed = round(max(0.0, now_ts - float(entry.get("started_ts") or now_ts)), 1)
        fin_done = done if done is not None else entry.get("done")
        fin_total = total if total is not None else entry.get("total")
        if norm_status == "done" and fin_done is None and fin_total is not None:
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
        rec_sev = "err" if norm_status == "error" else ("warn" if norm_status in ("cancelled", "preempted") else "ok")
        rec = {
            "id": entry["id"],
            "kind": entry["kind"],
            "label": entry["label"],
            "detail": str(detail if detail is not None else (error or entry.get("detail") or "")),
            "stage": str(entry.get("stage") or ""),
            "tab": entry.get("tab") or "overview",
            "subtab": entry.get("subtab"),
            "severity": rec_sev,
            "source": entry.get("source") or self.source,
            "model": m_lbl,
            "model_key": m_key,
            "done": prog["done"],
            "total": prog["total"],
            "unit": fin_unit,
            "progress_pct": 100.0 if (norm_status == "done" and prog["total"]) else prog["progress_pct"],
            "rate_per_sec": prog["rate_per_sec"],
            "status": norm_status,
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
        norm_status = str(status or "done").strip().lower()
        if norm_status not in ("done", "error", "cancelled", "preempted"):
            norm_status = "done"
        m_lbl, m_key = infer_model_info(kind=kind, label=label, detail=detail, model=model, model_key=model_key)
        prog = compute_progress_metrics(done=done, total=total, elapsed_s=el, rate_per_sec=rate_per_sec)
        rec_sev = "err" if norm_status == "error" else ("warn" if norm_status in ("cancelled", "preempted") else "ok")
        rec = {
            "id": job_id or f"{kind}-{uuid.uuid4().hex[:8]}",
            "kind": str(kind or "task"),
            "label": str(label or kind),
            "detail": str(detail or ""),
            "tab": str(tab or "overview"),
            "subtab": subtab,
            "severity": rec_sev,
            "source": str(source or self.source),
            "model": m_lbl,
            "model_key": m_key,
            "done": prog["done"],
            "total": prog["total"],
            "unit": str(unit or ""),
            "progress_pct": 100.0 if (norm_status == "done" and prog["total"]) else prog["progress_pct"],
            "rate_per_sec": prog["rate_per_sec"],
            "status": norm_status,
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
        cancellable: bool = True,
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
            cancellable=cancellable,
        )
        handle = TrackedJobHandle(self, jid)
        handle.record_recent = bool(record_recent)
        try:
            with bind_job_cancel_check(handle.is_cancelled if cancellable else None):
                yield handle
        except JobCancelledError as cexc:
            self.finish_job(
                jid,
                status="cancelled",
                detail=handle.finish_detail or str(cexc) or "Zatrzymano ręcznie",
                done=handle.finish_done,
                total=handle.finish_total,
                unit=handle.finish_unit,
                record_recent=True,
            )
            raise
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
            fin_st = "cancelled" if self.is_cancelled(jid) else "done"
            self.finish_job(
                jid,
                status=fin_st,
                detail=handle.finish_detail or ("Zatrzymano ręcznie" if fin_st == "cancelled" else None),
                done=handle.finish_done,
                total=handle.finish_total,
                unit=handle.finish_unit,
                record_recent=True if fin_st == "cancelled" else handle.record_recent,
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
            jid_item = str(obj.get("id") or "")
            is_cancelling = bool(obj.get("cancel_requested")) or (jid_item in self._cancelled)
            out.append(
                {
                    "id": jid_item,
                    "kind": str(obj.get("kind") or "task"),
                    "label": str(obj.get("label") or "Zadanie w tle"),
                    "detail": det_with_time,
                    "raw_detail": det,
                    "stage": str(obj.get("stage") or ""),
                    "tab": str(obj.get("tab") or "overview"),
                    "subtab": obj.get("subtab"),
                    "severity": "warn" if is_cancelling else str(obj.get("severity") or "blue"),
                    "source": str(obj.get("source") or ""),
                    "model": m_lbl,
                    "model_key": m_key,
                    "done": prog["done"],
                    "total": prog["total"],
                    "unit": str(obj.get("unit") or ""),
                    "progress_pct": prog["progress_pct"],
                    "rate_per_sec": prog["rate_per_sec"],
                    "eta_s": prog["eta_s"],
                    "status": "cancelling" if is_cancelling else "running",
                    "cancellable": bool(obj.get("cancellable", True)),
                    "cancel_requested": is_cancelling,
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

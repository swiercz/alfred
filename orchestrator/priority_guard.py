"""Cross-container workload priority & preemption guard for Alfred (Critical Path > Dreaming > Sentiment).

Guarantees that low-priority background work (specifically Sentiment Analysis — live ticks,
backfills, and on-demand LLM narrative reports) NEVER starves or delays:
1. Critical Path (`critical`): real-time voice STT->LLM->TTS, live web chat, Signal 1:1/group turns.
2. Dreaming (`dreaming`): L1->L2 compression, chat compression, hourly L3, nightly, and weekly dreaming.

Works both:
- In-process (instant `threading.Lock` + local lease counters & wake callbacks, zero Redis needed in unit tests), AND
- Cross-container via Redis TTL-bounded lease keys (`alfred:prio:critical:*` / `alfred:prio:dreaming:*`),
  so a voice turn or scheduled dreaming job inside `alfred-orchestrator-1` immediately preempts a sentiment
  job running in `alfred-admin-ui-1` (and vice versa), while crashed processes auto-expire safely.
"""

from __future__ import annotations

import json
import logging
import threading
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Callable, Iterator

log = logging.getLogger("alfred.priority")

CRITICAL_KEY_PREFIX = "alfred:prio:critical:"
DREAMING_KEY_PREFIX = "alfred:prio:dreaming:"
DEFAULT_CRITICAL_TTL_S = 60
DEFAULT_DREAMING_TTL_S = 900


class SentimentPreemptedError(RuntimeError):
    """Raised when an in-flight sentiment analysis step is preempted by a higher-priority workload."""

    def __init__(self, reason: str, detail: str = "") -> None:
        self.reason = reason or "higher_priority"
        self.detail = detail
        msg = f"Analiza sentymentu przerwana przez ważniejsze zadanie ({self.reason})"
        if detail:
            msg = f"{msg}: {detail}"
        super().__init__(msg)


@dataclass(frozen=True)
class PreemptionStatus:
    """Snapshot of active higher-priority leases that should preempt sentiment analysis."""

    preempted: bool = False
    reason: str | None = None  # "critical_path" | "dreaming" | None
    critical_active: bool = False
    dreaming_active: bool = False
    critical_labels: tuple[str, ...] = ()
    dreaming_labels: tuple[str, ...] = ()
    blocking_slots: frozenset[str] = field(default_factory=frozenset)

    def to_dict(self) -> dict[str, Any]:
        return {
            "preempted": self.preempted,
            "reason": self.reason,
            "critical_active": self.critical_active,
            "dreaming_active": self.dreaming_active,
            "critical_labels": list(self.critical_labels),
            "dreaming_labels": list(self.dreaming_labels),
            "blocking_slots": sorted(self.blocking_slots),
        }

    def human_reason_pl(self) -> str:
        if self.reason == "critical_path":
            lbl = f" ({self.critical_labels[0]})" if self.critical_labels else ""
            return f"ścieżka krytyczna — głos/czat{lbl}"
        if self.reason == "dreaming":
            lbl = f" ({self.dreaming_labels[0]})" if self.dreaming_labels else ""
            return f"Dreaming / kompresja pamięci{lbl}"
        return "ważniejsze zadanie w systemie"


class PriorityGuard:
    """Thread-safe local + Redis priority lease manager for preemptible background tasks."""

    def __init__(self, *, redis_client: Any = None, source: str = "alfred") -> None:
        self._r = redis_client
        self.source = source
        self._lock = threading.Lock()
        self._critical_leases: dict[str, str] = {}
        self._dreaming_leases: dict[str, str] = {}
        self._listeners: list[Callable[[str, str], None]] = []

    def attach_redis(self, redis_client: Any, *, source: str | None = None) -> None:
        self._r = redis_client
        if source:
            self.source = source

    def register_preempt_listener(self, cb: Callable[[str, str], None]) -> Callable[[], None]:
        """Register an in-process instant callback invoked whenever a critical/dreaming lease starts."""
        with self._lock:
            self._listeners.append(cb)

        def _unsub() -> None:
            with self._lock:
                try:
                    self._listeners.remove(cb)
                except ValueError:
                    pass

        return _unsub

    def _notify_listeners(self, reason: str, label: str) -> None:
        with self._lock:
            cbs = list(self._listeners)
        for cb in cbs:
            try:
                cb(reason, label)
            except Exception:
                pass

    def _redis_set(self, key: str, label: str, ttl_s: int) -> None:
        if self._r is None:
            return
        try:
            payload = json.dumps({"label": label, "source": self.source, "ts": time.time()}, ensure_ascii=False)
            self._r.setex(key, max(10, int(ttl_s)), payload)
        except Exception:
            pass

    def _redis_del(self, key: str) -> None:
        if self._r is None:
            return
        try:
            self._r.delete(key)
        except Exception:
            pass

    def _redis_labels(self, prefix: str) -> list[str]:
        if self._r is None:
            return []
        try:
            keys = self._r.keys(f"{prefix}*")
            if not keys:
                return []
            vals = self._r.mget(keys)
            out: list[str] = []
            for v in vals:
                if not v:
                    continue
                try:
                    raw = v.decode("utf-8") if isinstance(v, bytes) else str(v)
                    obj = json.loads(raw)
                    lbl = str(obj.get("label") or "").strip()
                    if lbl:
                        out.append(lbl)
                    else:
                        out.append("active")
                except Exception:
                    out.append("active")
            return out
        except Exception:
            return []

    @contextmanager
    def critical_lease(self, label: str = "voice_or_chat", *, ttl_s: int = DEFAULT_CRITICAL_TTL_S) -> Iterator[str]:
        """Mark an active critical-path request (live voice / chat / Signal turn)."""
        lid = f"crit-{uuid.uuid4().hex[:10]}"
        lbl = str(label or "voice_or_chat")[:80]
        rkey = f"{CRITICAL_KEY_PREFIX}{lid}"
        with self._lock:
            self._critical_leases[lid] = lbl
        self._redis_set(rkey, lbl, ttl_s)
        self._notify_listeners("critical_path", lbl)
        try:
            yield lid
        finally:
            with self._lock:
                self._critical_leases.pop(lid, None)
            self._redis_del(rkey)

    @contextmanager
    def dreaming_lease(self, label: str = "dreaming", *, ttl_s: int = DEFAULT_DREAMING_TTL_S) -> Iterator[str]:
        """Mark an active Dreaming / memory compression workload (L1->L2, L2->L3, nightly, weekly)."""
        lid = f"drm-{uuid.uuid4().hex[:10]}"
        lbl = str(label or "dreaming")[:80]
        rkey = f"{DREAMING_KEY_PREFIX}{lid}"
        with self._lock:
            self._dreaming_leases[lid] = lbl
        self._redis_set(rkey, lbl, ttl_s)
        self._notify_listeners("dreaming", lbl)
        try:
            yield lid
        finally:
            with self._lock:
                self._dreaming_leases.pop(lid, None)
            self._redis_del(rkey)

    def status(
        self,
        *,
        check_critical: bool = True,
        check_dreaming: bool = True,
    ) -> PreemptionStatus:
        """Inspect whether any higher-priority critical or dreaming workload is currently active."""
        with self._lock:
            loc_crit = list(self._critical_leases.values())
            loc_drm = list(self._dreaming_leases.values())

        rem_crit = self._redis_labels(CRITICAL_KEY_PREFIX) if check_critical else []
        rem_drm = self._redis_labels(DREAMING_KEY_PREFIX) if check_dreaming else []

        crit_labels = tuple(dict.fromkeys([*loc_crit, *rem_crit])) if check_critical else ()
        drm_labels = tuple(dict.fromkeys([*loc_drm, *rem_drm])) if check_dreaming else ()

        crit_on = bool(crit_labels)
        drm_on = bool(drm_labels)

        slots: set[str] = set()
        if crit_on:
            slots.add("continuous")  # Bocian serves real-time voice/chat
        if drm_on:
            slots.add("night")       # Gemma serves dreaming/compression
            slots.add("weekly")      # Qwen-Flash serves weekly deep dreaming

        reason: str | None = None
        if crit_on:
            reason = "critical_path"
        elif drm_on:
            reason = "dreaming"

        return PreemptionStatus(
            preempted=bool(crit_on or drm_on),
            reason=reason,
            critical_active=crit_on,
            dreaming_active=drm_on,
            critical_labels=crit_labels,
            dreaming_labels=drm_labels,
            blocking_slots=frozenset(slots),
        )

    def is_preempted(
        self,
        *,
        check_critical: bool = True,
        check_dreaming: bool = True,
    ) -> bool:
        return self.status(check_critical=check_critical, check_dreaming=check_dreaming).preempted

    def wait_until_clear(
        self,
        *,
        check_critical: bool = True,
        check_dreaming: bool = True,
        cancel_event: threading.Event | None = None,
        max_wait_s: float = 300.0,
        poll_s: float = 0.25,
        on_wait: Callable[[PreemptionStatus, float], None] | None = None,
    ) -> bool:
        """Yield until higher-priority leases finish. Returns True if clear, False if cancelled/timed out."""
        t0 = time.monotonic()
        last_notify = 0.0
        while True:
            if cancel_event is not None and cancel_event.is_set():
                return False
            st = self.status(check_critical=check_critical, check_dreaming=check_dreaming)
            if not st.preempted:
                return True
            elapsed = time.monotonic() - t0
            if elapsed >= max_wait_s:
                return False
            if on_wait is not None and (elapsed - last_notify >= 1.5 or last_notify == 0.0):
                last_notify = elapsed
                try:
                    on_wait(st, elapsed)
                except Exception:
                    pass
            if cancel_event is not None:
                if cancel_event.wait(poll_s):
                    return False
            else:
                time.sleep(poll_s)


_DEFAULT_GUARD = PriorityGuard()


def get_priority_guard() -> PriorityGuard:
    """Return the process-wide shared `PriorityGuard` instance."""
    return _DEFAULT_GUARD

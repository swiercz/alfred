"""Multi-node utterance deduplication (DESIGN.md 3.2, docs/transkrypcja.md sec. 3).

When multiple microphones (e.g. table, rtv, camera_salon) hear the same utterance within
`window_ms`, keep only the segment with the highest SNR/RMS so STT does not duplicate work
or flood L1 with repeated lines.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass

from .vad import UtteranceSegment


@dataclass
class _Cluster:
    zone: str
    best: UtteranceSegment
    last_end_ts_ms: int


class MultiNodeDeduplicator:
    """Thread-safe best-node selector across overlapping utterances in the same acoustic space.

    Fast-path: if `passthrough_zones` contains `seg.zone` (single-microphone isolated zone),
    segments are emitted immediately with 0 ms dedup wait for minimum voice latency.
    """

    def __init__(
        self,
        *,
        window_ms: int = 180,
        shared_zones: tuple[frozenset[str], ...] | None = None,
        passthrough_zones: frozenset[str] = frozenset(),
    ) -> None:
        self.window_ms = window_ms
        # Salon, kuchnia and przedpokój are acoustically open to each other (DESIGN.md 1.1)
        self.shared_zones = shared_zones or (frozenset({"salon", "kuchnia", "przedpokoj"}),)
        self.passthrough_zones = frozenset(passthrough_zones)
        self._lock = threading.Lock()
        self._pending: list[_Cluster] = []

    def _same_acoustic_space(self, z1: str, z2: str) -> bool:
        if z1 == z2:
            return True
        return any(z1 in group and z2 in group for group in self.shared_zones)

    def _score(self, seg: UtteranceSegment) -> tuple[int, float, float]:
        # Prefer explicit local wake, then higher SNR, then higher RMS
        return (1 if seg.local_wake else 0, seg.snr_db, seg.rms)

    def submit(self, seg: UtteranceSegment) -> list[UtteranceSegment]:
        """Submit a completed segment and return any matured winning segments ready for STT."""
        if seg.zone in self.passthrough_zones:
            return [seg]
        with self._lock:
            matched: _Cluster | None = None
            for cluster in self._pending:
                if not self._same_acoustic_space(cluster.zone, seg.zone):
                    continue
                overlaps = (
                    seg.start_ts_ms <= cluster.last_end_ts_ms + self.window_ms
                    and seg.end_ts_ms >= cluster.best.start_ts_ms - self.window_ms
                )
                if overlaps:
                    matched = cluster
                    break

            if matched is None:
                self._pending.append(_Cluster(zone=seg.zone, best=seg, last_end_ts_ms=seg.end_ts_ms))
            else:
                if self._score(seg) > self._score(matched.best):
                    matched.best = seg
                matched.last_end_ts_ms = max(matched.last_end_ts_ms, seg.end_ts_ms)

            return self._pop_ready_locked(now_ms=seg.end_ts_ms)

    def flush_ready(self, *, now_ms: int) -> list[UtteranceSegment]:
        """Flush all pending clusters older than `window_ms`."""
        with self._lock:
            return self._pop_ready_locked(now_ms=now_ms)

    def flush_all(self) -> list[UtteranceSegment]:
        with self._lock:
            out = [c.best for c in self._pending]
            self._pending.clear()
            return out

    def _pop_ready_locked(self, *, now_ms: int) -> list[UtteranceSegment]:
        ready: list[UtteranceSegment] = []
        still_pending: list[_Cluster] = []
        for cluster in self._pending:
            if now_ms - cluster.last_end_ts_ms >= self.window_ms:
                ready.append(cluster.best)
            else:
                still_pending.append(cluster)
        self._pending = still_pending
        return ready

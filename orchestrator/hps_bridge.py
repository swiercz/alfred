"""HPS (Home Positioning System) presence bridge -> live PrivacyState per zone (DESIGN.md 1.1, 3.2).

Consumes zone-level presence events (from Redis Pub/Sub `hps:presence` or direct push)
and resolves `PrivacyState` without ever storing raw (x, y) coordinates.
"""

from __future__ import annotations

import json
import logging
import threading
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping

from .persons import PersonRegistry, default_household_registry
from .privacy import CallSignals, PresentPerson, PrivacyState, resolve_privacy_state

log = logging.getLogger("alfred.hps_bridge")

_ACOUSTIC_GROUPS: tuple[frozenset[str], ...] = (
    frozenset({"salon", "kuchnia", "aneks", "przedpokoj"}),
)


def _audible_zones(zone: str) -> frozenset[str]:
    for grp in _ACOUSTIC_GROUPS:
        if zone in grp:
            return grp
    return frozenset({zone})


def _relation_to_category(relation: str) -> tuple[str, bool]:
    rel = (relation or "").lower()
    if rel in ("owner", "domownik"):
        return "owner", False
    if rel in ("child", "dziecko"):
        return "child", True
    if rel in ("relative", "rodzina"):
        return "relative", False
    if rel in ("caretaker", "opiekunka"):
        return "caretaker", False
    if rel in ("guest", "gosc", "gość"):
        return "guest", False
    return "stranger", False


@dataclass
class HpsPresenceBridge:
    """Maintains live zone occupancy & private-mode overrides from HPS presence events."""

    registry: PersonRegistry = field(default_factory=default_household_registry)
    zone_occupants: dict[str, set[str]] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _private_zones: set[str] = field(default_factory=set, repr=False)
    _remote_audience_zones: set[str] = field(default_factory=set, repr=False)
    on_private_change: Callable[[str, bool], None] | None = field(default=None, repr=False)
    on_presence_change: Callable[[dict[str, list[str]]], None] | None = field(default=None, repr=False)

    def apply_presence_event(self, payload: Mapping[str, Any]) -> None:
        """Apply a zone presence snapshot: `{"zones": {"salon": ["przemek", "marta"], "biuro": ["przemek"]}}`."""
        zones = payload.get("zones")
        if not isinstance(zones, Mapping):
            return
        snap: dict[str, list[str]] = {}
        with self._lock:
            self.zone_occupants.clear()
            for zone, ids in zones.items():
                if isinstance(ids, (list, tuple, set)):
                    clean = {str(p) for p in ids}
                    self.zone_occupants[str(zone)] = clean
                    snap[str(zone)] = sorted(clean)
        if self.on_presence_change is not None:
            self.on_presence_change(snap)

    def snapshot_zones(self) -> dict[str, set[str]]:
        with self._lock:
            return {z: set(ids) for z, ids in self.zone_occupants.items() if ids}

    def set_private_mode(self, zone: str, enabled: bool) -> None:
        with self._lock:
            if enabled:
                self._private_zones.add(zone)
            else:
                self._private_zones.discard(zone)
        if self.on_private_change is not None:
            self.on_private_change(zone, enabled)

    def set_remote_audience(self, zone: str, active: bool) -> None:
        with self._lock:
            if active:
                self._remote_audience_zones.add(zone)
            else:
                self._remote_audience_zones.discard(zone)

    def is_private(self, zone: str) -> bool:
        with self._lock:
            return zone in self._private_zones

    def _to_present_person(self, person_id: str, zone: str) -> PresentPerson:
        prof = self.registry.get(person_id)
        if prof is not None:
            cat, is_child = _relation_to_category(prof.relation)
            return PresentPerson(person_id=person_id, category=cat, is_child=is_child, zone=zone)
        # Fail-safe: unknown person ID treated as guest/stranger
        cat = "guest" if person_id.startswith("guest") else "stranger"
        return PresentPerson(person_id=person_id, category=cat, is_child=False, zone=zone)

    def privacy_state_for(self, zone: str | None) -> PrivacyState:
        """Compute effective PrivacyState for `zone` (or the whole apartment when `zone is None`)."""
        with self._lock:
            target_zones = set(self.zone_occupants.keys()) if zone is None else _audible_zones(zone)
            present: list[PresentPerson] = []
            seen: set[str] = set()
            for z in sorted(target_zones):
                for pid in sorted(self.zone_occupants.get(z, ())):
                    if pid not in seen:
                        seen.add(pid)
                        present.append(self._to_present_person(pid, z))
            priv_mode = bool(self._private_zones) if zone is None else (zone in self._private_zones)
            remote_aud = bool(self._remote_audience_zones) if zone is None else (zone in self._remote_audience_zones)
        return resolve_privacy_state(
            present,
            call_signals=CallSignals(one_sided_speech=remote_aud),
            active_zone=zone,
            private_mode=priv_mode,
        )

    def listen_redis_pubsub(
        self,
        *,
        host: str = "127.0.0.1",
        port: int = 6379,
        channel: str = "hps:presence",
        stop_event: threading.Event,
    ) -> None:
        """Subscribe to Redis Pub/Sub channel `hps:presence` with automatic reconnect until `stop_event`."""
        import redis  # noqa: PLC0415

        backoff = 0.5
        while not stop_event.is_set():
            pubsub = None
            try:
                r = redis.Redis(host=host, port=port, decode_responses=True, socket_connect_timeout=3)
                pubsub = r.pubsub(ignore_subscribe_messages=True)
                pubsub.subscribe(channel)
                backoff = 0.5
                while not stop_event.is_set():
                    msg = pubsub.get_message(timeout=0.5)
                    if msg and msg.get("type") == "message":
                        try:
                            data = json.loads(str(msg["data"]))
                            self.apply_presence_event(data)
                        except ValueError:
                            continue
            except Exception as exc:
                if stop_event.is_set():
                    break
                log.warning("HPS Redis Pub/Sub disconnected (%s); reconnecting in %.1fs", exc, backoff)
                stop_event.wait(backoff)
                backoff = min(10.0, backoff * 2.0)
            finally:
                if pubsub is not None:
                    try:
                        pubsub.close()
                    except Exception:
                        pass

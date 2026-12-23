"""Hardcoded physical safety guardrails for Home Assistant control (DESIGN.md 1.4, 4.3, U19).

Default-deny allowlist: anything not explicitly allowed is blocked with SecurityViolationError.
"""

from __future__ import annotations

import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

# Fixed spoken refusal for disallowed actions (DESIGN.md 1.4 / prompts/skills/house-control)
REFUSAL_TEXT = "Tego nie mogę zrobić."

# Allowed (domain, service) pairs for full voice access (Przemek, Marta)
ALLOWED_SERVICES: dict[str, frozenset[str]] = {
    "light": frozenset({"turn_on", "turn_off", "toggle"}),
    "media_player": frozenset({"turn_on", "turn_off", "toggle", "volume_set", "volume_mute", "select_source"}),
    "climate": frozenset({"turn_on", "turn_off", "set_temperature", "set_hvac_mode"}),
    "cover": frozenset({"open_cover", "close_cover", "stop_cover", "set_cover_position"}),
    "alarm_control_panel": frozenset({"alarm_arm_home", "alarm_arm_away", "alarm_arm_night"}),
    "lock": frozenset({"lock"}),
}

# Basic voice access (trusted relatives/guests granted 'basic') cannot arm alarm or lock Nuki (DESIGN.md 4.3)
BASIC_ACCESS_DOMAINS: frozenset[str] = frozenset({"light", "media_player", "climate", "cover"})

# Explicitly hard-blocked services regardless of allowlist changes
HARD_BLOCKED_SERVICES: dict[str, frozenset[str]] = {
    "alarm_control_panel": frozenset({"alarm_disarm", "alarm_trigger"}),
    "lock": frozenset({"unlock", "open", "unlatch"}),
    "camera": frozenset({"turn_off", "disable_motion_detection", "record"}),
    "automation": frozenset({"turn_off", "toggle"}),
    "siren": frozenset({"turn_off"}),
    "switch": frozenset({"turn_off"}),
}

# Entity ID fragments that are unconditionally forbidden (intercom, gates, sensors, heating/DHW valves)
FORBIDDEN_ENTITY_FRAGMENTS: tuple[str, ...] = (
    "domofon",
    "intercom",
    "brama",
    "klatka",
    "drzwi_klatki",
    "camera",
    "kamera",
    "siren",
    "syrena",
    "sensor",
    "czujnik",
    "mmwave",
    "smoke",
    "dym",
    "flood",
    "zalani",
    "kociol",
    "boiler",
    "cwu",
    "zawor",
    "grzalka",
    "podlogowk",
)

CLIMATE_MIN_C = 18.0
CLIMATE_MAX_C = 28.0
ALLOWED_HOUSE_MODES = frozenset({"day", "night", "movie", "away", "holiday"})


class SecurityViolationError(PermissionError):
    """Raised when a tool call violates Alfred's hardcoded physical or access safety policy."""


@dataclass
class DeviceState:
    """Minimal live state needed for sequence guardrails (DESIGN.md 1.4)."""

    projector_on: bool = False
    projector_cooling: bool = False
    balcony_door_open: bool = False
    people_home: bool = True


@dataclass
class SafetyPolicy:
    """Enforces hardcoded HA guardrails, value ranges, sequence locks, and rate limits."""

    allowed_entities: frozenset[str] = field(default_factory=frozenset)
    projector_lift_entities: frozenset[str] = field(
        default_factory=lambda: frozenset({"cover.winda_projektora"})
    )
    max_changes_per_minute: int = 10
    _recent_calls: dict[str, deque[float]] = field(default_factory=dict, repr=False)

    def check_ha_call(
        self,
        domain: str,
        service: str,
        entity_id: str,
        data: Mapping[str, Any] | None = None,
        *,
        voice_access: str = "full",
        device_state: DeviceState | None = None,
        now: float | None = None,
    ) -> None:
        """Validate a Home Assistant MCP call; raises SecurityViolationError if disallowed."""
        dom = (domain or "").strip().lower()
        svc = (service or "").strip().lower()
        ent = (entity_id or "").strip().lower()
        payload = dict(data or {})

        if voice_access not in ("full", "basic"):
            raise SecurityViolationError(f"voice_access={voice_access!r} is not allowed to control devices")
        if voice_access == "basic" and dom not in BASIC_ACCESS_DOMAINS:
            raise SecurityViolationError(f"basic access cannot control domain {dom!r}")

        if svc in HARD_BLOCKED_SERVICES.get(dom, ()):
            raise SecurityViolationError(f"hard-blocked service: {dom}.{svc}")

        if not ent or "." not in ent or ent.split(".", 1)[0] != dom:
            raise SecurityViolationError(f"entity_id {ent!r} does not match domain {dom!r}")

        for frag in FORBIDDEN_ENTITY_FRAGMENTS:
            if frag in ent:
                raise SecurityViolationError(f"forbidden entity pattern {frag!r} in {ent!r}")

        if svc not in ALLOWED_SERVICES.get(dom, ()):
            raise SecurityViolationError(f"service {dom}.{svc} is not on the allowlist (default deny)")

        if self.allowed_entities and ent not in self.allowed_entities:
            raise SecurityViolationError(f"entity {ent!r} is not on the configured entity allowlist")

        if dom == "climate" and svc == "set_temperature":
            temp = payload.get("temperature")
            if not isinstance(temp, (int, float)) or isinstance(temp, bool):
                raise SecurityViolationError("climate.set_temperature requires numeric temperature")
            if not (CLIMATE_MIN_C <= float(temp) <= CLIMATE_MAX_C):
                raise SecurityViolationError(
                    f"temperature {temp} C outside allowed range {CLIMATE_MIN_C}-{CLIMATE_MAX_C} C"
                )

        state = device_state or DeviceState()
        if ent in self.projector_lift_entities and (state.projector_on or state.projector_cooling):
            raise SecurityViolationError("projector lift blocked while projector is on or cooling down")

        if dom == "alarm_control_panel":
            if state.balcony_door_open:
                raise SecurityViolationError("cannot arm alarm while balcony door is open")
            if svc == "alarm_arm_away" and state.people_home:
                raise SecurityViolationError("cannot full-arm (away) alarm while people are home; use partial arm")

        self._check_rate_limit(ent, now=now)

    def check_house_mode(self, mode: str, *, voice_access: str = "full") -> None:
        """Validate a set_house_mode call."""
        if voice_access != "full":
            raise SecurityViolationError("only full-access household members can change house mode")
        if mode not in ALLOWED_HOUSE_MODES:
            raise SecurityViolationError(f"house mode {mode!r} is not allowed")

    def _check_rate_limit(self, entity_id: str, *, now: float | None = None) -> None:
        ts = time.monotonic() if now is None else now
        q = self._recent_calls.setdefault(entity_id, deque())
        while q and ts - q[0] > 60.0:
            q.popleft()
        if len(q) >= self.max_changes_per_minute:
            raise SecurityViolationError(
                f"rate limit exceeded for {entity_id!r} ({self.max_changes_per_minute}/min)"
            )
        q.append(ts)


def check_allowed_tools(tools: Sequence[str], *, voice_access: str, voice_only_verified: bool = False) -> list[str]:
    """Filter tool names based on caller verification and voice_access level (DESIGN.md 4.3, U2)."""
    if voice_access == "none":
        return []
    if voice_only_verified or voice_access == "basic":
        return [t for t in tools if t == "ha_mcp_call"]
    return list(tools)

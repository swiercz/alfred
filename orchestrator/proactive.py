"""Proactive Notification Broker, Travel Time Estimator (+dojazd), and Urgent Alert Monitor.

Implements DESIGN.md pkt 1.2, 3.3.M, 4.2:
- Proactively alerts residents about urgent matters: upcoming meetings (+ travel time / departure),
  explicit reminders/deadlines, urgent `action_today` chat digests (WhatsApp/Messenger/Signal),
  and critical bridge/system health errors.
- Evaluates live apartment state (`HouseMode`, `REMOTE_AUDIENCE`, `private_mode`, `CHILDREN_PRESENT`,
  HA operating mode `day`/`night`/`movie`/`away`/`holiday`, quiet hours, and Vault `PRIVATE:*` scopes).
- Whenever voice playback in the apartment is disallowed (or recipient is away, or voice output fails),
  transparently falls back to private **Signal 1:1** messages to the appropriate resident(s).
- Deduplicates alerts via PostgreSQL `notifications` table + in-memory cache so the same alert never
  fires twice across restarts.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import os
import re
import threading
import time
import unicodedata
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Sequence

from audio.chimes import make_chime_confirm
from audio.tts import StreamingTTSSynthesizer, SynthesisResult

from .connectors import CalendarConnector, CalendarEvent, SignalConnector, describe_event_timing
from .household_ledger import ExpenseManager, SignalHouseholdBoard, format_pln
from .message_bridges import is_resident_1to1_chat, parse_resident_phones
from .persons import PersonRegistry, default_household_registry
from .privacy import HouseMode, PrivacyState
from .signal_worker import load_signal_chat_config, record_signal_outbound_echo, resolve_household_signal_group

log = logging.getLogger("alfred.proactive")

HOUSEHOLD_GROUP_TARGET = "household_group"

_CHILD_TOPIC_RE = re.compile(
    r"\b(?:romek|romk[a-z]*|romus[a-z]*|roman(?:a|owi|em|ie)?|"
    r"przedszkol[a-z]*|maple\s+bear|zlobk[a-z]*|zlobek|"
    r"opiekunk[a-z]*|nian[ia][a-z]*|synk[a-z]*|synek|syna|synowi|synem)\b",
    re.IGNORECASE,
)
_PRZEMEK_MENTION_RE = re.compile(r"\bprzem(?:ek|k[a-z]*|yslaw[a-z]*)\b", re.IGNORECASE)
_MARTA_MENTION_RE = re.compile(r"\bmart(?:a|y|e|cie|o|usia|usi[a-z]*)\b", re.IGNORECASE)
_BOTH_MENTION_RE = re.compile(r"\b(?:oboje|obojg[aou]|obydwoje|obydwojga|nas\s+oboj|rodzinn[aeyio]\w*)\b", re.IGNORECASE)

_ONLINE_LOC_RE = re.compile(
    r"(https?://|meet\.google|zoom\.us|teams\.microsoft|webex|discord|skype|facetime|"
    r"\bonline\b|\bzdaln|\bcall\b|\btelefon|\bw domu\b|\bdom\b|\bhome\b)",
    re.IGNORECASE,
)

_FALLBACK_LABELS_PL: dict[str, str] = {
    "explicit_signal": "wymuszony kanał Signal",
    "remote_audience": "trwa rozmowa online / call (REMOTE_AUDIENCE)",
    "private_mode": "aktywny tryb prywatny",
    "quiet_hours": "cisza nocna",
    "house_empty": "mieszkanie puste (EMPTY / AWAY)",
    "strangers_present": "osoba obca w mieszkaniu (STRANGERS)",
    "guests_present": "goście w mieszkaniu (GUESTS)",
    "relatives_present": "dalsza rodzina w mieszkaniu (RELATIVES)",
    "caretaker_present": "opiekunka w mieszkaniu (CARETAKER)",
    "children_present": "obecne dzieci (HIDE_FROM_CHILDREN)",
    "vault_scope_mismatch": "dane z prywatnego sejfu — brak trybu SOLO właściciela",
    "recipient_not_home": "adresat poza mieszkaniem",
    "voice_delivery_failed": "awaryjny fallback z głosu na Signal",
    "ha_house_mode:night": "tryb domu HA: noc (night)",
    "ha_house_mode:movie": "tryb domu HA: kino (movie)",
    "ha_house_mode:away": "tryb domu HA: wyjście (away)",
    "ha_house_mode:holiday": "tryb domu HA: urlop (holiday)",
    "resident_1to1_no_chat_push": "czat 1:1 pomiędzy domownikami — bez powiadomień na Signal/czat",
}


def human_fallback_reason(reason: str | None) -> str:
    if not reason:
        return ""
    return _FALLBACK_LABELS_PL.get(reason, reason)


def _fold_pl(text: str) -> str:
    raw = (text or "").strip().lower()
    raw = raw.replace("ł", "l")
    decomposed = unicodedata.normalize("NFKD", raw)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def parse_known_places_travel(raw: str | None = None) -> dict[str, int]:
    """Parse `ALFRED_KNOWN_PLACES_TRAVEL` (e.g. `przedszkole=10,biuro=25,lotnisko=30`)."""
    src = os.environ.get("ALFRED_KNOWN_PLACES_TRAVEL", "") if raw is None else raw
    out: dict[str, int] = {}
    for part in (src or "").split(","):
        item = part.strip()
        if not item or "=" not in item:
            continue
        k, v = item.split("=", 1)
        key = _fold_pl(k)
        try:
            mins = int(v.strip())
        except ValueError:
            continue
        if key and 0 <= mins <= 360:
            out[key] = mins
    return out


def is_in_quiet_hours(now: dt.datetime, spec: str | None = None) -> bool:
    """Return True if local time `now` falls within `HH:MM-HH:MM` (supports overnight wrap like 22:00-07:00)."""
    s = (spec if spec is not None else os.environ.get("ALFRED_QUIET_HOURS", "22:00-07:00")).strip().lower()
    if not s or s in ("off", "none", "0", "false", "disabled"):
        return False
    m = re.match(r"^(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})$", s)
    if not m:
        return False
    sh, sm, eh, em = (int(x) for x in m.groups())
    if not (0 <= sh <= 23 and 0 <= sm <= 59 and 0 <= eh <= 23 and 0 <= em <= 59):
        return False
    cur_m = now.hour * 60 + now.minute
    start_m = sh * 60 + sm
    end_m = eh * 60 + em
    if start_m == end_m:
        return False
    if start_m < end_m:
        return start_m <= cur_m < end_m
    return cur_m >= start_m or cur_m < end_m


# ---------------------------------------------------------------------------
# Travel Time Estimator (+dojazd)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class TravelTimeEstimate:
    minutes: int
    buffer_minutes: int
    source: str  # 'online' | 'manual' | 'known_place' | 'osrm' | 'estimated'
    is_online: bool = False
    label: str = ""

    @property
    def total_lead_minutes(self) -> int:
        return 0 if self.is_online else (self.minutes + self.buffer_minutes)


class TravelTimeEstimator:
    """Computes door-to-door travel time for physical meetings without leaking personal titles."""

    def __init__(
        self,
        *,
        home_location: str | None = None,
        known_places: Mapping[str, int] | None = None,
        default_travel_minutes: int | None = None,
        departure_buffer_minutes: int | None = None,
        provider: str | None = None,
        osrm_url: str | None = None,
        timeout: int = 4,
    ) -> None:
        self.home_location = (
            os.environ.get("ALFRED_HOME_LOCATION", "") if home_location is None else home_location
        ).strip()
        self.known_places: dict[str, int] = (
            parse_known_places_travel() if known_places is None else {_fold_pl(k): int(v) for k, v in known_places.items()}
        )
        self.default_travel_minutes = (
            int(os.environ.get("ALFRED_DEFAULT_TRAVEL_MINUTES", "20") or 20)
            if default_travel_minutes is None
            else int(default_travel_minutes)
        )
        self.departure_buffer_minutes = (
            int(os.environ.get("ALFRED_DEPARTURE_BUFFER_MINUTES", "10") or 10)
            if departure_buffer_minutes is None
            else int(departure_buffer_minutes)
        )
        self.provider = (
            os.environ.get("ALFRED_TRAVEL_PROVIDER", "static") if provider is None else provider
        ).strip().lower()
        self.osrm_url = (
            os.environ.get("ALFRED_OSRM_URL", "https://router.project-osrm.org") if osrm_url is None else osrm_url
        ).rstrip("/")
        self.timeout = int(timeout)
        self._cache: dict[str, tuple[float, TravelTimeEstimate]] = {}
        self._geo_cache: dict[str, tuple[float, float]] = {}
        self._lock = threading.Lock()

    def reload_from_env(self) -> None:
        self.home_location = os.environ.get("ALFRED_HOME_LOCATION", "").strip()
        self.known_places = parse_known_places_travel()
        try:
            self.default_travel_minutes = max(0, int(os.environ.get("ALFRED_DEFAULT_TRAVEL_MINUTES", "20") or 20))
        except ValueError:
            self.default_travel_minutes = 20
        try:
            self.departure_buffer_minutes = max(0, int(os.environ.get("ALFRED_DEPARTURE_BUFFER_MINUTES", "10") or 10))
        except ValueError:
            self.departure_buffer_minutes = 10
        self.provider = os.environ.get("ALFRED_TRAVEL_PROVIDER", "static").strip().lower() or "static"
        self.osrm_url = (os.environ.get("ALFRED_OSRM_URL", "") or "https://router.project-osrm.org").rstrip("/")

    @staticmethod
    def is_virtual_location(location: str, description: str = "") -> bool:
        loc = (location or "").strip()
        if not loc:
            return True
        if _ONLINE_LOC_RE.search(loc):
            return True
        return False

    def estimate(
        self,
        location: str,
        *,
        description: str = "",
        manual_minutes: int | None = None,
    ) -> TravelTimeEstimate:
        if manual_minutes is not None:
            m = max(0, int(manual_minutes))
            if m == 0:
                return TravelTimeEstimate(minutes=0, buffer_minutes=0, source="manual", is_online=True, label="bez dojazdu")
            return TravelTimeEstimate(
                minutes=m,
                buffer_minutes=self.departure_buffer_minutes,
                source="manual",
                is_online=False,
                label=f"ustawiony ręcznie ({m} min)",
            )

        loc = (location or "").strip()
        if self.is_virtual_location(loc, description):
            return TravelTimeEstimate(minutes=0, buffer_minutes=0, source="online", is_online=True, label="spotkanie online / bez dojazdu")

        folded = _fold_pl(loc)
        # 1. Instant local known-places lookup (longest key match wins)
        matched_key = ""
        matched_mins: int | None = None
        for k, mins in self.known_places.items():
            if k and k in folded and len(k) > len(matched_key):
                matched_key = k
                matched_mins = mins
        if matched_mins is not None:
            return TravelTimeEstimate(
                minutes=matched_mins,
                buffer_minutes=self.departure_buffer_minutes,
                source="known_place",
                is_online=matched_mins == 0,
                label=f"znane miejsce ({matched_key}: {matched_mins} min)",
            )

        # 2. Optional cached OSRM live route duration (ONLY when explicitly enabled + home coords set)
        if self.provider in ("osrm", "auto") and self.home_location:
            now_mono = time.monotonic()
            with self._lock:
                cached = self._cache.get(folded)
                if cached and (now_mono - cached[0]) < 1800.0:
                    return cached[1]
            osrm_mins = self._query_osrm_minutes(loc)
            if osrm_mins is not None:
                est = TravelTimeEstimate(
                    minutes=osrm_mins,
                    buffer_minutes=self.departure_buffer_minutes,
                    source="osrm",
                    is_online=False,
                    label=f"trasa OSRM ({osrm_mins} min)",
                )
                with self._lock:
                    self._cache[folded] = (now_mono, est)
                return est

        # 3. Deterministic local fallback buffer
        return TravelTimeEstimate(
            minutes=self.default_travel_minutes,
            buffer_minutes=self.departure_buffer_minutes,
            source="estimated",
            is_online=False,
            label=f"szacunkowy dojazd ({self.default_travel_minutes} min)",
        )

    def _parse_latlon(self, text: str) -> tuple[float, float] | None:
        m = re.match(r"^\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*$", text or "")
        if not m:
            return None
        lat, lon = float(m.group(1)), float(m.group(2))
        if -90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0:
            return lat, lon
        return None

    def _geocode(self, place: str) -> tuple[float, float] | None:
        direct = self._parse_latlon(place)
        if direct is not None:
            return direct
        key = _fold_pl(place)
        now_m = time.monotonic()
        with self._lock:
            if key in self._geo_cache:
                return self._geo_cache[key]
            neg_ts = getattr(self, "_geo_neg_cache", {}).get(key)
            if neg_ts is not None and (now_m - neg_ts) < 1800.0:
                return None
        url = f"https://nominatim.openstreetmap.org/search?format=json&limit=1&q={urllib.parse.quote(place)}"
        req = urllib.request.Request(url, headers={"User-Agent": "AlfredHomeAssistant/1.0"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                rows = json.loads(resp.read().decode("utf-8"))
            if rows and isinstance(rows, list):
                coords = (float(rows[0]["lat"]), float(rows[0]["lon"]))
                with self._lock:
                    self._geo_cache[key] = coords
                return coords
        except Exception as exc:
            log.debug("Geocode failed for %r: %s", place, exc)
        with self._lock:
            if not hasattr(self, "_geo_neg_cache"):
                self._geo_neg_cache: dict[str, float] = {}
            self._geo_neg_cache[key] = now_m
        return None

    def _query_osrm_minutes(self, destination: str) -> int | None:
        src = self._geocode(self.home_location)
        dst = self._geocode(destination)
        if src is None or dst is None:
            return None
        # OSRM expects lon,lat order
        url = (
            f"{self.osrm_url}/route/v1/driving/"
            f"{src[1]:.6f},{src[0]:.6f};{dst[1]:.6f},{dst[0]:.6f}?overview=false"
        )
        req = urllib.request.Request(url, headers={"User-Agent": "AlfredHomeAssistant/1.0"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            routes = data.get("routes") or []
            if routes:
                secs = float(routes[0].get("duration") or 0.0)
                return max(1, int(round(secs / 60.0)))
        except Exception as exc:
            log.debug("OSRM route lookup failed for %r: %s", destination, exc)
        return None


# ---------------------------------------------------------------------------
# Voice vs Signal Channel Policy (Fail-Safe Privacy & House Mode Enforcement)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class VoiceChannelDecision:
    allow_voice: bool
    target_zone: str | None
    fallback_reason: str | None
    signal_recipients: tuple[str, ...]
    effective_mode: str

    @property
    def fallback_label(self) -> str:
        return human_fallback_reason(self.fallback_reason)

    @property
    def chosen_channel(self) -> str:
        if self.allow_voice and self.signal_recipients:
            return "voice+signal"
        if self.allow_voice:
            return "voice"
        if self.signal_recipients:
            return "signal"
        return "suppressed"


def _pick_target_zone(
    recipients: Sequence[str],
    occupied_zones: Mapping[str, set[str]] | None,
    default_zone: str = "salon",
) -> str:
    if not occupied_zones:
        return default_zone
    rec_set = {r.lower() for r in recipients}
    # Prefer room where an intended adult recipient is currently detected
    for zone, people in occupied_zones.items():
        if rec_set & {str(p).lower() for p in people}:
            return str(zone)
    for zone, people in occupied_zones.items():
        if people:
            return str(zone)
    return default_zone


def _is_child_profile(prof: Any) -> bool:
    rel = _fold_pl(str(getattr(prof, "relation", "") or ""))
    return any(tok in rel for tok in ("syn", "cork", "dzieck", "child"))


def is_household_or_child_topic(
    recipient: str,
    scope: str,
    *,
    topic_text: str = "",
    flags: Sequence[str] = (),
    person_registry: PersonRegistry | None = None,
) -> bool:
    """Return True iff the message belongs on the shared household Signal channel.

    Routing rules:
    1. Personal vaults (`PRIVATE:*`) and `SECRET`-flagged alerts NEVER go to the household group (strict 1:1).
    2. Explicit shared/child recipients (`household`, `romek`, `both`, `all`, `family`, multi-recipient, or any
       child in `PersonRegistry`) ALWAYS go to the household group.
    3. For non-vault (`HOUSEHOLD`) messages addressed to one adult (`przemek`/`marta`), if the topic/text clearly
       concerns Romek (or another household child / preschool) OR both residents together, route to the household
       channel; otherwise route to that individual resident's 1:1 chat.
    """
    sc = (scope or "HOUSEHOLD").strip()
    flag_set = {str(f).strip().upper() for f in (flags or ()) if str(f).strip()}
    if sc.startswith("PRIVATE:") or "SECRET" in flag_set:
        return False

    rec = (recipient or "household").strip().lower()
    if rec in ("", "household", "romek", "both", "all", "family", "dom"):
        return True
    if any(sep in rec for sep in (",", "+", ";", "/")):
        return True
    if person_registry is not None:
        prof = person_registry.get(rec)
        if prof is not None and _is_child_profile(prof):
            return True
    if rec not in ("przemek", "marta"):
        return True

    folded = _fold_pl(topic_text or "")
    if not folded:
        return False
    if _CHILD_TOPIC_RE.search(folded):
        return True
    if person_registry is not None:
        for p in person_registry.all():
            if _is_child_profile(p):
                forms = list((getattr(p, "name_forms", None) or {}).values())
                for tok in (p.person_id, p.display_name, *(p.aliases or ()), *forms):
                    tf = _fold_pl(str(tok or ""))
                    if len(tf) >= 3 and re.search(rf"\b{re.escape(tf)}\w*\b", folded):
                        return True
    has_p = bool(_PRZEMEK_MENTION_RE.search(folded))
    has_m = bool(_MARTA_MENTION_RE.search(folded))
    if has_p and has_m:
        return True
    if _BOTH_MENTION_RE.search(folded):
        return True
    return False


def _default_signal_recipients(
    recipient: str,
    scope: str,
    *,
    topic_text: str = "",
    flags: Sequence[str] = (),
    person_registry: PersonRegistry | None = None,
) -> tuple[str, ...]:
    """Always returns EXACTLY ONE logical Signal target: `(HOUSEHOLD_GROUP_TARGET,)` or `('przemek',)` / `('marta',)`."""
    sc = (scope or "HOUSEHOLD").strip()
    if sc == "PRIVATE:przemek":
        return ("przemek",)
    if sc == "PRIVATE:marta":
        return ("marta",)
    if is_household_or_child_topic(
        recipient,
        sc,
        topic_text=topic_text,
        flags=flags,
        person_registry=person_registry,
    ):
        return (HOUSEHOLD_GROUP_TARGET,)
    rec = (recipient or "przemek").strip().lower()
    if rec in ("przemek", "marta"):
        return (rec,)
    return (HOUSEHOLD_GROUP_TARGET,)


def evaluate_voice_channel(
    privacy: PrivacyState,
    *,
    ha_house_mode: str = "day",
    quiet_hours: str | None = None,
    now: dt.datetime | None = None,
    recipient: str = "household",
    scope: str = "HOUSEHOLD",
    flags: Sequence[str] = (),
    severity: str = "urgent",
    desired_channel: str = "auto",
    occupied_zones: Mapping[str, set[str]] | None = None,
    default_zone: str = "salon",
    topic_text: str = "",
    person_registry: PersonRegistry | None = None,
) -> VoiceChannelDecision:
    """Determine whether a proactive alert may be spoken aloud or MUST route to a SINGLE Signal channel.

    Fail-safe & single-chat invariants:
    - Personal vaults (`PRIVATE:przemek`, `PRIVATE:marta`) NEVER speak aloud unless ONLY that owner is home,
      and on Signal ALWAYS go strictly to that owner's 1:1 chat.
    - Alerts concerning BOTH residents or Romek (child / preschool) go to the single household Signal group
      (`HOUSEHOLD_GROUP_TARGET`), NEVER duplicated across multiple 1:1 chats.
    - Individual alerts go strictly to that single resident's 1:1 chat.
    - `REMOTE_AUDIENCE`, `private_mode`, `EMPTY`, `STRANGERS`, `GUESTS` (unless `PUBLIC`),
      HA modes (`night`, `movie`, `away`, `holiday`), and quiet hours force Signal delivery.
    - For household/child alerts where one adult is at home and the other is away, speaks aloud for the
      resident at home AND sends ONE Signal message to the household channel (`voice+signal`).
    """
    ref_now = now or dt.datetime.now()
    rec = (recipient or "household").strip().lower()
    sc = (scope or "HOUSEHOLD").strip()
    flag_set = {str(f).strip().upper() for f in (flags or ()) if str(f).strip()}
    sev = (severity or "urgent").strip().lower()
    ha_mode = (ha_house_mode or "day").strip().lower()
    sig_target = _default_signal_recipients(
        rec,
        sc,
        topic_text=topic_text,
        flags=flags,
        person_registry=person_registry,
    )
    is_shared_topic = sig_target == (HOUSEHOLD_GROUP_TARGET,)
    eff_mode = privacy.mode.value

    def _signal(reason: str, targets: tuple[str, ...] | None = None) -> VoiceChannelDecision:
        chosen = targets if targets is not None else sig_target
        # Hard invariant: never send the same Signal message to more than 1 chat
        if len(chosen) > 1:
            chosen = (HOUSEHOLD_GROUP_TARGET,)
        return VoiceChannelDecision(
            allow_voice=False,
            target_zone=None,
            fallback_reason=reason,
            signal_recipients=chosen,
            effective_mode=eff_mode,
        )

    # 1. Explicit Signal preference
    if (desired_channel or "auto").strip().lower() == "signal":
        return _signal("explicit_signal")

    # 2. Active overlays that ALWAYS suppress spoken interruptions
    if privacy.remote_audience:
        return _signal("remote_audience")
    if privacy.private_mode:
        return _signal("private_mode")

    # 3. HA operating mode & quiet hours (bypassed only for life-safety 'critical' alerts)
    if sev != "critical":
        if ha_mode in ("night", "movie", "away", "holiday"):
            return _signal(f"ha_house_mode:{ha_mode}")
        if is_in_quiet_hours(ref_now, quiet_hours):
            return _signal("quiet_hours")

    # 4. Apartment social presence mode (HouseMode)
    if privacy.mode == HouseMode.EMPTY:
        return _signal("house_empty")
    if privacy.mode == HouseMode.STRANGERS:
        return _signal("strangers_present")
    if privacy.mode == HouseMode.GUESTS:
        if not (sc == "HOUSEHOLD" and "PUBLIC" in flag_set and "SECRET" not in flag_set):
            return _signal("guests_present")
    elif privacy.mode == HouseMode.RELATIVES:
        if not (sc == "HOUSEHOLD" and bool(flag_set & {"PUBLIC", "RELATIVES"}) and "SECRET" not in flag_set):
            return _signal("relatives_present")
    elif privacy.mode == HouseMode.CARETAKER:
        if not (sc == "HOUSEHOLD" and bool(flag_set & {"PUBLIC", "RELATIVES", "CARETAKER"}) and "SECRET" not in flag_set):
            return _signal("caretaker_present")

    # 5. Children-present overlay
    if privacy.children_present and "HIDE_FROM_CHILDREN" in flag_set:
        return _signal("children_present")

    # 6. Personal Vault isolation (STRICT: only owner alone in apartment!)
    if sc == "PRIVATE:przemek":
        if privacy.mode != HouseMode.SOLO_PRZEMEK:
            return _signal("vault_scope_mismatch", ("przemek",))
        return VoiceChannelDecision(
            allow_voice=True,
            target_zone=_pick_target_zone(("przemek",), occupied_zones, default_zone),
            fallback_reason=None,
            signal_recipients=(),
            effective_mode=eff_mode,
        )
    if sc == "PRIVATE:marta":
        if privacy.mode != HouseMode.SOLO_MARTA:
            return _signal("vault_scope_mismatch", ("marta",))
        return VoiceChannelDecision(
            allow_voice=True,
            target_zone=_pick_target_zone(("marta",), occupied_zones, default_zone),
            fallback_reason=None,
            signal_recipients=(),
            effective_mode=eff_mode,
        )

    # 7. HOUSEHOLD / SECRET check: SECRET never goes aloud in FAMILY mode
    if "SECRET" in flag_set and privacy.mode not in (HouseMode.SOLO_PRZEMEK, HouseMode.SOLO_MARTA):
        return _signal("vault_scope_mismatch")

    # 8. Recipient presence check & hybrid voice+signal for absent spouse
    present_low = {p.lower() for p in privacy.present_ids}
    if not is_shared_topic and rec in ("przemek", "marta"):
        if present_low and rec not in present_low:
            return _signal("recipient_not_home", (rec,))
        if not present_low:
            # Mode without explicit present_ids (e.g., synthetic SOLO_MARTA when recipient is przemek)
            if rec == "przemek" and privacy.mode == HouseMode.SOLO_MARTA:
                return _signal("recipient_not_home", ("przemek",))
            if rec == "marta" and privacy.mode == HouseMode.SOLO_PRZEMEK:
                return _signal("recipient_not_home", ("marta",))
        return VoiceChannelDecision(
            allow_voice=True,
            target_zone=_pick_target_zone((rec,), occupied_zones, default_zone),
            fallback_reason=None,
            signal_recipients=(),
            effective_mode=eff_mode,
        )

    # Household / child-topic alert: speak to resident(s) at home; if any adult owner is away, post ONCE to household Signal group!
    if present_low:
        owners_home = [o for o in ("przemek", "marta") if o in present_low]
        owners_away = tuple(o for o in ("przemek", "marta") if o not in present_low)
        if not owners_home:
            return _signal("recipient_not_home", (HOUSEHOLD_GROUP_TARGET,))
        return VoiceChannelDecision(
            allow_voice=True,
            target_zone=_pick_target_zone(owners_home, occupied_zones, default_zone),
            fallback_reason=None,
            signal_recipients=(HOUSEHOLD_GROUP_TARGET,) if owners_away else (),
            effective_mode=eff_mode,
        )

    if privacy.mode == HouseMode.SOLO_PRZEMEK:
        return VoiceChannelDecision(
            allow_voice=True,
            target_zone=_pick_target_zone(("przemek",), occupied_zones, default_zone),
            fallback_reason=None,
            signal_recipients=(HOUSEHOLD_GROUP_TARGET,),
            effective_mode=eff_mode,
        )
    if privacy.mode == HouseMode.SOLO_MARTA:
        return VoiceChannelDecision(
            allow_voice=True,
            target_zone=_pick_target_zone(("marta",), occupied_zones, default_zone),
            fallback_reason=None,
            signal_recipients=(HOUSEHOLD_GROUP_TARGET,),
            effective_mode=eff_mode,
        )

    return VoiceChannelDecision(
        allow_voice=True,
        target_zone=_pick_target_zone(("przemek", "marta"), occupied_zones, default_zone),
        fallback_reason=None,
        signal_recipients=(),
        effective_mode=eff_mode,
    )


# ---------------------------------------------------------------------------
# Proactive Alert & Notification Broker
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ProactiveAlert:
    source: str  # 'calendar' | 'reminder' | 'message_digest' | 'system_health' | 'manual_test'
    title: str
    spoken_text: str
    signal_text: str
    recipient: str = "household"  # 'przemek' | 'marta' | 'household'
    scope: str = "HOUSEHOLD"  # 'HOUSEHOLD' | 'PRIVATE:przemek' | 'PRIVATE:marta'
    flags: tuple[str, ...] = ()
    severity: str = "urgent"  # 'info' | 'normal' | 'urgent' | 'critical'
    desired_channel: str = "auto"  # 'auto' | 'voice' | 'signal'
    dedup_key: str = ""
    dedup_hours: int = 12
    allow_chat_delivery: bool = True
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class DeliveryResult:
    delivered: bool
    deduplicated: bool
    channel: str
    fallback_reason: str | None
    fallback_label: str
    house_mode: str
    target_zone: str | None
    voice_sent: bool
    signal_sent_to: list[str]
    status: str
    notification_id: int | None = None
    spoken_audio: SynthesisResult | None = None
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "delivered": self.delivered,
            "deduplicated": self.deduplicated,
            "channel": self.channel,
            "fallback_reason": self.fallback_reason,
            "fallback_label": self.fallback_label,
            "house_mode": self.house_mode,
            "target_zone": self.target_zone,
            "voice_sent": self.voice_sent,
            "signal_sent_to": list(self.signal_sent_to),
            "status": self.status,
            "notification_id": self.notification_id,
            "error": self.error,
        }


class NotificationBroker:
    """Central proactive dispatcher: privacy/mode gate -> Voice TTS or SINGLE-target Signal channel + audit log."""

    def __init__(
        self,
        *,
        pg: Any = None,
        signal_connector: SignalConnector | None = None,
        redis_client: Any = None,
        tts: StreamingTTSSynthesizer | None = None,
        on_voice: Callable[[str, SynthesisResult], Any] | None = None,
        privacy_provider: Callable[[str | None], PrivacyState] | None = None,
        occupied_zones_provider: Callable[[], Mapping[str, set[str]]] | None = None,
        ha_house_mode_provider: Callable[[], str] | None = None,
        person_registry: PersonRegistry | None = None,
        resident_phones_provider: Callable[[], dict[str, str]] | None = None,
        quiet_hours_provider: Callable[[], str] | None = None,
        household_group_provider: Callable[[], tuple[str, str, str] | None] | None = None,
    ) -> None:
        self.pg = pg
        self.signal_connector = signal_connector
        self.redis_client = redis_client
        self.tts = tts
        self.on_voice = on_voice
        self.privacy_provider = privacy_provider or (
            lambda _z=None: PrivacyState(mode=HouseMode.FAMILY, present_ids=frozenset({"przemek", "marta"}))
        )
        self.occupied_zones_provider = occupied_zones_provider or (lambda: {})
        self.ha_house_mode_provider = ha_house_mode_provider or (lambda: "day")
        self.person_registry = person_registry or default_household_registry()
        self.resident_phones_provider = resident_phones_provider or parse_resident_phones
        self.quiet_hours_provider = quiet_hours_provider or (
            lambda: os.environ.get("ALFRED_QUIET_HOURS", "22:00-07:00")
        )
        self.household_group_provider = household_group_provider
        self.signal_board = SignalHouseholdBoard(
            signal_connector=signal_connector,
            pg=pg,
            redis_client=redis_client,
        )
        self._dedup_mem: dict[str, float] = {}
        self._inflight_dedup: set[str] = set()
        self._lock = threading.Lock()
        self.stats = {
            "dispatched": 0,
            "voice_sent": 0,
            "signal_sent": 0,
            "signal_fallbacks": 0,
            "deduplicated": 0,
            "suppressed": 0,
            "errors": 0,
        }

    def _is_duplicate(self, dedup_key: str, *, within_hours: int = 12) -> bool:
        dk = (dedup_key or "").strip()
        if not dk:
            return False
        now_ts = time.time()
        with self._lock:
            prev = self._dedup_mem.get(dk)
            if prev is not None and (now_ts - prev) < within_hours * 3600:
                return True
        if self.pg is not None and hasattr(self.pg, "notification_exists_dedup"):
            try:
                if self.pg.notification_exists_dedup(dk, within_hours=within_hours):
                    with self._lock:
                        self._dedup_mem[dk] = now_ts
                    return True
            except Exception as exc:
                log.debug("Dedup DB lookup failed for %s: %s", dk, exc)
        return False

    def _mark_dedup(self, dedup_key: str) -> None:
        dk = (dedup_key or "").strip()
        if not dk:
            return
        with self._lock:
            self._dedup_mem[dk] = time.time()

    def _effective_registry(self) -> PersonRegistry:
        if self.pg is not None and hasattr(self.pg, "load_persons"):
            try:
                reg = self.pg.load_persons()
                if reg and reg.all():
                    return reg
            except Exception:
                pass
        return self.person_registry or default_household_registry()

    def resolve_household_group(self) -> tuple[str, str, str] | None:
        """Resolve `(api_group_id, group_name, source)` for the shared household Signal group."""
        if self.household_group_provider is not None:
            try:
                return self.household_group_provider()
            except Exception as exc:
                log.debug("household_group_provider failed: %s", exc)
        return resolve_household_signal_group(
            self.signal_connector,
            redis_client=self.redis_client,
            person_registry=self._effective_registry(),
            resident_phones=self.resident_phones_provider() or {},
        )

    def _resolve_single_fallback_resident(self, privacy: PrivacyState | None = None) -> str:
        """Pick exactly ONE 1:1 adult resident when no household Signal group exists (never duplicate to 2 chats!)."""
        if privacy is not None:
            present = {p.lower() for p in privacy.present_ids}
            if "przemek" in present and "marta" not in present:
                return "marta"
            if "marta" in present and "przemek" not in present:
                return "przemek"
            if privacy.mode == HouseMode.SOLO_PRZEMEK:
                return "marta"
            if privacy.mode == HouseMode.SOLO_MARTA:
                return "przemek"
        return "przemek"

    def _resolve_signal_target(
        self,
        logical_target: str,
        *,
        privacy: PrivacyState | None = None,
    ) -> tuple[str, str, bool]:
        """Map logical target (`'household_group'` / `'przemek'` / `'marta'`) to `(address, display_label, is_group)`."""
        t = (logical_target or "").strip().lower()
        if t == HOUSEHOLD_GROUP_TARGET:
            grp = self.resolve_household_group()
            if grp is not None and grp[0]:
                gid, gname, _src = grp
                short_id = f"{gid[:18]}…" if len(gid) > 20 else gid
                return (gid, f"🏠 {gname} ({short_id})", True)
            fb_pid = self._resolve_single_fallback_resident(privacy)
            fb_addr = self._resolve_signal_address(fb_pid)
            log.warning(
                "No household Signal group configured/detected — falling back to single 1:1 chat (%s) to avoid multi-chat duplicates",
                fb_pid,
            )
            return (fb_addr, f"{fb_pid} ({fb_addr}) [brak grupy domowej]", False)
        addr = self._resolve_signal_address(t)
        return (addr, f"{t} ({addr})", False)

    def _resolve_signal_address(self, person_id: str) -> str:
        pid = (person_id or "").strip().lower()
        # 1. Canonical persons directory in PostgreSQL (live phone_number / signal_id!)
        if self.pg is not None and hasattr(self.pg, "load_persons"):
            try:
                prof_db = self.pg.load_persons().get(pid)
                if prof_db is not None:
                    addr = prof_db.primary_signal_recipient()
                    if addr and not addr.startswith("signal:"):
                        return addr
            except Exception:
                pass
        # 2. Fallback to ALFRED_RESIDENT_PHONES env
        phones = self.resident_phones_provider() or {}
        if pid in phones and phones[pid]:
            return phones[pid]
        # 3. Fallback to in-memory PersonRegistry
        prof = self.person_registry.get(pid) if self.person_registry is not None else None
        if prof is not None:
            addr = prof.primary_signal_recipient()
            if addr:
                return addr
        return pid

    def _synthesize_with_chime(self, text: str, *, strict_local: bool = True) -> SynthesisResult | None:
        if self.tts is None:
            return None
        speech = self.tts.synthesize_one(text, strict_local=strict_local)
        if speech is None or not speech.pcm16:
            return None
        try:
            chime = make_chime_confirm(sample_rate=speech.sample_rate)
            gap_samples = int(speech.sample_rate * 0.16)
            gap = b"\x00\x00" * gap_samples
            combined = chime.pcm16 + gap + speech.pcm16
            return SynthesisResult(
                pcm16=combined,
                sample_rate=speech.sample_rate,
                model=speech.model,
                latency_ms=speech.latency_ms,
                text=speech.text,
            )
        except Exception:
            return speech

    def current_policy_snapshot(
        self,
        *,
        recipient: str = "household",
        scope: str = "HOUSEHOLD",
        flags: Sequence[str] = (),
        severity: str = "urgent",
        now: dt.datetime | None = None,
        privacy_override: PrivacyState | None = None,
        ha_house_mode_override: str | None = None,
    ) -> dict[str, Any]:
        """Return live (or simulated) decision summary for Admin UI and diagnostics."""
        ref = now or dt.datetime.now()
        zones = dict(self.occupied_zones_provider() or {})
        priv = privacy_override or self.privacy_provider(None)
        ha_mode = (ha_house_mode_override if ha_house_mode_override is not None else self.ha_house_mode_provider()) or "day"
        qh = self.quiet_hours_provider()
        dec = evaluate_voice_channel(
            priv,
            ha_house_mode=ha_mode,
            quiet_hours=qh,
            now=ref,
            recipient=recipient,
            scope=scope,
            flags=flags,
            severity=severity,
            occupied_zones=zones,
            person_registry=self._effective_registry(),
        )
        hh_grp = self.resolve_household_group()
        return {
            "house_mode": priv.mode.value,
            "present_ids": sorted(priv.present_ids),
            "children_present": bool(priv.children_present),
            "remote_audience": bool(priv.remote_audience),
            "private_mode": bool(priv.private_mode),
            "ha_house_mode": ha_mode,
            "quiet_hours": qh,
            "in_quiet_hours": is_in_quiet_hours(ref, qh),
            "occupied_zones": {k: sorted(v) for k, v in zones.items() if v},
            "allow_voice": dec.allow_voice,
            "chosen_channel": dec.chosen_channel,
            "target_zone": dec.target_zone,
            "fallback_reason": dec.fallback_reason,
            "fallback_label": dec.fallback_label,
            "signal_recipients": list(dec.signal_recipients),
            "household_group_id": hh_grp[0] if hh_grp else None,
            "household_group_name": hh_grp[1] if hh_grp else None,
            "household_group_source": hh_grp[2] if hh_grp else None,
        }

    def dispatch(
        self,
        alert: ProactiveAlert,
        *,
        now: dt.datetime | None = None,
        privacy_override: PrivacyState | None = None,
        ha_house_mode_override: str | None = None,
        dry_run: bool = False,
        ignore_dedup: bool = False,
    ) -> DeliveryResult:
        """Evaluate privacy/house mode, deliver via Voice or Signal fallback, and record in PostgreSQL."""
        ref = now or dt.datetime.now()
        dk = (alert.dedup_key or "").strip()
        claimed_inflight = False
        if not ignore_dedup and dk:
            if self._is_duplicate(dk, within_hours=alert.dedup_hours):
                self.stats["deduplicated"] += 1
                return DeliveryResult(
                    delivered=False,
                    deduplicated=True,
                    channel="suppressed",
                    fallback_reason="deduplicated",
                    fallback_label="duplikat (już wysłano)",
                    house_mode="",
                    target_zone=None,
                    voice_sent=False,
                    signal_sent_to=[],
                    status="suppressed",
                )
            if not dry_run:
                now_ts = time.time()
                with self._lock:
                    prev = self._dedup_mem.get(dk)
                    if dk in self._inflight_dedup or (prev is not None and (now_ts - prev) < alert.dedup_hours * 3600):
                        self.stats["deduplicated"] += 1
                        return DeliveryResult(
                            delivered=False,
                            deduplicated=True,
                            channel="suppressed",
                            fallback_reason="deduplicated",
                            fallback_label="duplikat (już wysłano)",
                            house_mode="",
                            target_zone=None,
                            voice_sent=False,
                            signal_sent_to=[],
                            status="suppressed",
                        )
                    self._inflight_dedup.add(dk)
                    claimed_inflight = True

        try:
            zones = dict(self.occupied_zones_provider() or {})
            priv = privacy_override or self.privacy_provider(None)
            ha_mode = (ha_house_mode_override if ha_house_mode_override is not None else self.ha_house_mode_provider()) or "day"
            qh = self.quiet_hours_provider()
            eff_reg = self._effective_registry()
            meta = dict(alert.metadata or {})
            topic_text = " ".join(
                p
                for p in (
                    alert.title,
                    alert.spoken_text,
                    alert.signal_text,
                    str(meta.get("chat_name") or ""),
                )
                if p
            )

            # Defense in depth: NEVER push arrangements/proposals from a 1:1 resident-to-resident chat
            # onto Signal or any other chat (neither directly nor via voice->Signal fallback or hybrid).
            is_resident_dm_digest = alert.source == "message_digest" and is_resident_1to1_chat(
                chat_id=str(meta.get("chat_id") or ""),
                canonical_chat_id=str(meta.get("canonical_chat_id") or ""),
                chat_name=str(meta.get("chat_name") or ""),
                owner_user_id=str(meta.get("owner") or alert.recipient or ""),
                scope=alert.scope,
                is_group=(bool(meta["is_group"]) if meta.get("is_group") is not None else None),
                is_resident_1to1=(bool(meta["is_resident_1to1"]) if meta.get("is_resident_1to1") is not None else None),
                person_registry=eff_reg,
                resident_phones=self.resident_phones_provider() or {},
            )
            block_chat_delivery = (not alert.allow_chat_delivery) or is_resident_dm_digest

            decision = evaluate_voice_channel(
                priv,
                ha_house_mode=ha_mode,
                quiet_hours=qh,
                now=ref,
                recipient=alert.recipient,
                scope=alert.scope,
                flags=alert.flags,
                severity=alert.severity,
                desired_channel=alert.desired_channel,
                occupied_zones=zones,
                topic_text=topic_text,
                person_registry=eff_reg,
            )

            voice_sent = False
            spoken_audio: SynthesisResult | None = None
            fallback_reason = decision.fallback_reason
            signal_targets = [] if block_chat_delivery else list(decision.signal_recipients)
            signal_sent_to: list[str] = []
            errors: list[str] = []

            # 1. Voice delivery when allowed by HouseMode + overlays + quiet hours
            if decision.allow_voice and decision.target_zone:
                try:
                    spoken_audio = self._synthesize_with_chime(alert.spoken_text, strict_local=True)
                    if dry_run:
                        voice_sent = True
                    elif spoken_audio is not None and self.on_voice is not None:
                        self.on_voice(decision.target_zone, spoken_audio)
                        voice_sent = True
                        self.stats["voice_sent"] += 1
                    else:
                        raise RuntimeError("voice_sink_or_tts_unavailable")
                except Exception as exc:
                    if block_chat_delivery:
                        log.info(
                            "Proactive voice delivery unavailable for chat-suppressed alert (%s); skipping Signal fallback",
                            exc,
                        )
                        errors.append(f"voice: {exc}")
                        fallback_reason = "resident_1to1_no_chat_push"
                        signal_targets = []
                    else:
                        log.warning("Proactive voice delivery failed (%s); falling back to Signal", exc)
                        errors.append(f"voice: {exc}")
                        fallback_reason = "voice_delivery_failed"
                        signal_targets = list(
                            _default_signal_recipients(
                                alert.recipient,
                                alert.scope,
                                topic_text=topic_text,
                                flags=alert.flags,
                                person_registry=eff_reg,
                            )
                        )

            # Hard single-chat invariant: NEVER send the same Signal message to multiple Signal chats!
            if len(signal_targets) > 1:
                signal_targets = [HOUSEHOLD_GROUP_TARGET]

            # 2. Signal delivery (ALWAYS at most ONE Signal chat: household group OR single 1:1; strictly skipped when blocked)
            if signal_targets and not block_chat_delivery:
                sig_msg = alert.signal_text or alert.spoken_text
                if fallback_reason and fallback_reason != "explicit_signal":
                    self.stats["signal_fallbacks"] += 1
                logical_target = signal_targets[0]
                addr, label, is_group = self._resolve_signal_target(logical_target, privacy=priv)
                if dry_run:
                    signal_sent_to.append(label)
                elif self.signal_connector is None:
                    errors.append(f"signal({logical_target}): connector not configured")
                else:
                    try:
                        canonical_target = (
                            self.signal_connector.resolve_send_group_id(addr)
                            if is_group and hasattr(self.signal_connector, "resolve_send_group_id")
                            else addr
                        )
                        # Pre-record anti-loop echo in Redis so SignalChatWorker ignores Linked-Device sync echo on Dom (Alfred)!
                        record_signal_outbound_echo(self.redis_client, canonical_target, sig_msg, timestamp=None)
                        if is_group:
                            sig_cfg = load_signal_chat_config(self.redis_client)
                            if sig_cfg.get("edit_in_place_enabled", True) and self.signal_board is not None:
                                self.signal_board.signal = self.signal_connector
                                res = self.signal_board.post_or_update_household_feed(
                                    target_chat=canonical_target,
                                    text=sig_msg,
                                    entry_key=alert.dedup_key or f"{alert.source}:{alert.title[:30]}",
                                    title=alert.title,
                                    icon="🚨" if alert.severity == "urgent" else "🔔",
                                    is_group=True,
                                )
                            else:
                                try:
                                    res = self.signal_connector.send_message(canonical_target, sig_msg, is_group=True)
                                except TypeError:
                                    res = self.signal_connector.send_message(canonical_target, sig_msg)
                        else:
                            # If target resident has their own linked Signal account, send straight to their own Note-to-Self
                            # so private alerts never appear in the other resident's DM chat!
                            send_conn = self.signal_connector
                            if isinstance(self.signal_connector, SignalConnector) and not self.signal_connector.dry_run and self.signal_connector.base_url:
                                t_tail = re.sub(r"\D+", "", str(canonical_target or ""))[-9:]
                                if t_tail and t_tail != re.sub(r"\D+", "", str(self.signal_connector.sender_number or ""))[-9:]:
                                    try:
                                        accts = self.signal_connector.list_accounts()
                                        for a in accts:
                                            anum = str(a.get("number") or "").strip()
                                            if anum and re.sub(r"\D+", "", anum)[-9:] == t_tail:
                                                send_conn = SignalConnector(
                                                    base_url=self.signal_connector.base_url,
                                                    sender_number=anum,
                                                    timeout=self.signal_connector.timeout,
                                                )
                                                canonical_target = anum
                                                break
                                    except Exception:
                                        pass
                            res = send_conn.send_message(canonical_target, sig_msg)
                        if isinstance(res, dict) and res.get("timestamp") is not None:
                            record_signal_outbound_echo(
                                self.redis_client,
                                canonical_target,
                                sig_msg,
                                timestamp=int(res["timestamp"]),
                            )
                        st_sig = str(res.get("status") or "") if isinstance(res, dict) else ""
                        signal_sent_to.append(label + (" [dry_run]" if st_sig == "dry_run" else ""))
                        self.stats["signal_sent"] += 1
                    except Exception as exc:
                        log.warning("Proactive Signal delivery to %s (%s) failed: %s", logical_target, addr, exc)
                        errors.append(f"signal({logical_target}): {exc}")

            if voice_sent and signal_sent_to:
                final_channel = "voice+signal"
            elif voice_sent:
                final_channel = "voice"
            elif signal_sent_to:
                final_channel = "signal"
            else:
                final_channel = "suppressed"

            delivered = voice_sent or bool(signal_sent_to)
            if dry_run:
                status = "dry_run"
                if not delivered and block_chat_delivery:
                    fallback_reason = "resident_1to1_no_chat_push"
            elif delivered:
                status = "sent"
                self.stats["dispatched"] += 1
                if dk:
                    self._mark_dedup(dk)
            elif block_chat_delivery:
                status = "suppressed"
                fallback_reason = "resident_1to1_no_chat_push"
                self.stats["suppressed"] = int(self.stats.get("suppressed") or 0) + 1
                if dk:
                    self._mark_dedup(dk)
            else:
                status = "failed"
                self.stats["errors"] += 1

            notif_id: int | None = None
            if self.pg is not None and hasattr(self.pg, "log_notification"):
                try:
                    notif_id = self.pg.log_notification(
                        source=alert.source,
                        severity=alert.severity,
                        title=alert.title,
                        message=alert.signal_text if final_channel == "signal" else alert.spoken_text,
                        recipient_person_id=alert.recipient,
                        scope=alert.scope,
                        flags=alert.flags,
                        desired_channel=alert.desired_channel,
                        channel=final_channel,
                        fallback_reason=fallback_reason,
                        house_mode=f"{priv.mode.value}" + (f" / HA:{ha_mode}" if ha_mode != "day" else ""),
                        zone=decision.target_zone,
                        dedup_key=None if dry_run else (dk or None),
                        status=status,
                        metadata={
                            **meta,
                            "chat_delivery_blocked": block_chat_delivery,
                            "is_resident_1to1": bool(is_resident_dm_digest or meta.get("is_resident_1to1")),
                            "signal_sent_to": signal_sent_to,
                            "dry_run": dry_run,
                            "errors": errors,
                        },
                    )
                except Exception as exc:
                    log.warning("Could not log proactive notification to PostgreSQL: %s", exc)

            return DeliveryResult(
                delivered=delivered,
                deduplicated=False,
                channel=final_channel,
                fallback_reason=fallback_reason,
                fallback_label=human_fallback_reason(fallback_reason),
                house_mode=priv.mode.value,
                target_zone=decision.target_zone if voice_sent else None,
                voice_sent=voice_sent,
                signal_sent_to=signal_sent_to,
                status=status,
                notification_id=notif_id,
                spoken_audio=spoken_audio,
                error="; ".join(errors) if errors else None,
            )
        finally:
            if claimed_inflight:
                with self._lock:
                    self._inflight_dedup.discard(dk)


# ---------------------------------------------------------------------------
# Proactive Monitor (Meetings + Travel Time, Reminders, Urgent Chat Digests, Health)
# ---------------------------------------------------------------------------


def _to_local_naive(val: dt.datetime) -> dt.datetime:
    if val.tzinfo is not None:
        return val.astimezone().replace(tzinfo=None)
    return val


def _fmt_hhmm(val: dt.datetime) -> str:
    return _to_local_naive(val).strftime("%H:%M")


def _min_word_pl(n: int) -> str:
    if n == 1:
        return "minutę"
    if 2 <= (n % 10) <= 4 and not (12 <= (n % 100) <= 14):
        return "minuty"
    return "minut"


class ProactiveMonitor:
    """Periodic 24/7 scanner evaluating meetings (+dojazd), reminders, urgent chats, and bridge health."""

    def __init__(
        self,
        *,
        broker: NotificationBroker,
        calendar: CalendarConnector | None = None,
        travel: TravelTimeEstimator | None = None,
        pg: Any = None,
        calendar_cache_seconds: int = 300,
    ) -> None:
        self.broker = broker
        self.calendar = calendar
        self.travel = travel or TravelTimeEstimator()
        self.pg = pg
        self.calendar_cache_seconds = max(30, int(calendar_cache_seconds))
        self._cal_cache_at = 0.0
        self._cal_ver_seen: str | None = None
        self._cal_events: list[CalendarEvent] = []
        self._cal_lock = threading.Lock()
        self._last_recurring_check_at: float = 0.0
        self._last_urgent_shop_check_at: float = 0.0

    def _get_calendar_events(
        self,
        *,
        now: dt.datetime,
        force_refresh: bool = False,
        days: int = 2,
    ) -> list[CalendarEvent]:
        if self.calendar is None:
            return []
        has_src = self.calendar.has_sources() if hasattr(self.calendar, "has_sources") else bool(self.calendar.ics_urls)
        if not has_src:
            return []
        cal_ver: str | None = None
        r_client = getattr(self.calendar, "redis_client", None)
        if r_client is not None:
            try:
                raw_v = r_client.get("alfred:calendar:ver")
                if raw_v is not None:
                    cal_ver = raw_v.decode("utf-8") if isinstance(raw_v, (bytes, bytearray)) else str(raw_v)
            except Exception:
                pass
        req_days = max(1, min(int(days or 7), 31))
        fetch_days = max(14, req_days)
        ref_naive = _to_local_naive(now)
        horizon_end = dt.datetime.combine(ref_naive.date() + dt.timedelta(days=req_days), dt.time(23, 59, 59))
        mono = time.monotonic()
        with self._cal_lock:
            ver_same = cal_ver is None or cal_ver == self._cal_ver_seen
            cached_days = getattr(self, "_cal_cached_days", 0)
            if (
                not force_refresh
                and ver_same
                and cached_days >= req_days
                and (mono - self._cal_cache_at) < self.calendar_cache_seconds
            ):
                return [e for e in self._cal_events if _to_local_naive(e.start) <= horizon_end]
        events = self.calendar.upcoming_events(days=fetch_days, now=now)
        with self._cal_lock:
            self._cal_events = list(events)
            self._cal_cached_days = fetch_days
            self._cal_cache_at = mono
            if cal_ver is not None:
                self._cal_ver_seen = cal_ver
        return [e for e in events if _to_local_naive(e.start) <= horizon_end]

    def build_meeting_alert(
        self,
        *,
        title: str,
        start: dt.datetime,
        location: str,
        travel_est: TravelTimeEstimate,
        stage: str,  # 'prep' | 'leave_now' | 'starting_soon'
        recipient: str,
        scope: str,
        source: str,
        dedup_key: str,
        is_work_busy: bool = False,
        details: str = "",
        flags: Sequence[str] = (),
        severity: str = "urgent",
    ) -> ProactiveAlert:
        start_hhmm = _fmt_hhmm(start)
        leave_dt = _to_local_naive(start) - dt.timedelta(minutes=travel_est.total_lead_minutes)
        leave_hhmm = _fmt_hhmm(leave_dt)
        loc_part = f" ({location})" if location else ""
        extra_part = f" {details}" if details else ""

        if is_work_busy:
            spoken = f"Za 10 minut zaczyna się Twoje spotkanie służbowe o {start_hhmm}."
            sig = f"📅 Spotkanie służbowe o {start_hhmm} (za ~10 min)."
        elif not travel_est.is_online and travel_est.minutes > 0:
            approx = "około " if travel_est.source == "estimated" else ""
            if stage == "prep":
                spoken = (
                    f"Za 15 minut trzeba wyjść na {title} o {start_hhmm}{loc_part}. "
                    f"Dojazd zajmie {approx}{travel_est.minutes} {_min_word_pl(travel_est.minutes)}, "
                    f"wyjście najpóźniej o {leave_hhmm}.{extra_part}"
                )
                sig = (
                    f"🚗 Za 15 min wyjście na: {title} ({start_hhmm})\n"
                    f"📍 Miejsce: {location}\n"
                    f"⏱️ Dojazd: {approx}{travel_est.minutes} min (wyjście o {leave_hhmm})"
                    + (f"\n📝 {details}" if details else "")
                )
            else:
                spoken = (
                    f"Pora wyjść na {title} o {start_hhmm}{loc_part}. "
                    f"Dojazd zajmie {approx}{travel_est.minutes} {_min_word_pl(travel_est.minutes)}.{extra_part}"
                )
                sig = (
                    f"🚨 Pora wyjść na: {title} ({start_hhmm})\n"
                    f"📍 Miejsce: {location}\n"
                    f"⏱️ Dojazd: {approx}{travel_est.minutes} min (+{travel_est.buffer_minutes} min zapasu)"
                    + (f"\n📝 {details}" if details else "")
                )
        else:
            spoken = f"Za chwilę zaczyna się {title} o {start_hhmm}.{extra_part}"
            sig = f"⏰ {title} — start o {start_hhmm}" + (f"\n📍 {location}" if location else "") + (f"\n📝 {details}" if details else "")

        return ProactiveAlert(
            source=source,
            title=f"{title} ({start_hhmm})",
            spoken_text=spoken.strip(),
            signal_text=sig.strip(),
            recipient=recipient,
            scope=scope,
            flags=tuple(flags),
            severity=severity,
            dedup_key=dedup_key,
            dedup_hours=18,
            metadata={
                "stage": stage,
                "start": _to_local_naive(start).isoformat(),
                "location": location,
                "travel_minutes": travel_est.minutes,
                "travel_buffer_minutes": travel_est.buffer_minutes,
                "travel_source": travel_est.source,
                "leave_at": leave_hhmm if not travel_est.is_online else start_hhmm,
            },
        )

    def notify_urgent_digest(self, payload: Mapping[str, Any], *, now: dt.datetime | None = None) -> DeliveryResult:
        """Callback wired directly into MatrixReadOnlyIngestor.on_urgent_digest for immediate urgent alerts."""
        platform = str(payload.get("platform") or "czat").capitalize()
        chat_id = str(payload.get("chat_id") or "").strip()
        canonical_chat_id = str(payload.get("canonical_chat_id") or "").strip()
        chat_name = str(payload.get("chat_name") or "").strip()
        owner = str(payload.get("owner") or "household").strip().lower()
        scope = str(payload.get("scope") or "HOUSEHOLD").strip()
        summary = str(payload.get("summary") or "").strip()
        deadline = str(payload.get("deadline") or "").strip()
        digest_id = payload.get("digest_id")
        flags = tuple(str(f) for f in (payload.get("flags") or ()))
        raw_is_group = payload.get("is_group")
        is_group = bool(raw_is_group) if raw_is_group is not None else None
        raw_res_dm = payload.get("is_resident_1to1")
        is_res_dm_hint = bool(raw_res_dm) if raw_res_dm is not None else None

        is_resident_dm = is_resident_1to1_chat(
            chat_id=chat_id,
            canonical_chat_id=canonical_chat_id,
            chat_name=chat_name,
            owner_user_id=owner,
            scope=scope,
            is_group=is_group,
            is_resident_1to1=is_res_dm_hint,
            person_registry=self.broker._effective_registry(),
            resident_phones=self.broker.resident_phones_provider() or {},
        )

        recipient = "household" if scope == "HOUSEHOLD" else (owner if owner in ("przemek", "marta") else "household")
        where = f"{platform} ({chat_name})" if chat_name else platform
        due_part = f" Termin: {deadline}." if deadline else ""
        spoken = f"Pilna wiadomość z {where}: {summary}{due_part}"
        sig = f"💬 Pilne ({where}):\n{summary}" + (f"\n⏳ Termin: {deadline}" if deadline else "")
        dkey = f"digest:{digest_id}" if digest_id is not None else f"digest:{platform}:{chat_name}:{summary[:60]}"

        alert = ProactiveAlert(
            source="message_digest",
            title=f"Pilna wiadomość — {where}",
            spoken_text=spoken,
            signal_text=sig,
            recipient=recipient,
            scope=scope,
            flags=flags,
            severity="urgent",
            dedup_key=dkey,
            dedup_hours=24,
            allow_chat_delivery=not is_resident_dm,
            metadata={
                "platform": platform,
                "chat_id": chat_id,
                "canonical_chat_id": canonical_chat_id or chat_id,
                "chat_name": chat_name,
                "owner": owner,
                "is_group": is_group,
                "is_resident_1to1": is_resident_dm,
                "deadline": deadline or None,
            },
        )
        return self.broker.dispatch(alert, now=now)

    def preview_upcoming_schedule(
        self,
        *,
        now: dt.datetime | None = None,
        include_vaults: bool = False,
        force_refresh_calendar: bool = False,
        days: int = 7,
    ) -> list[dict[str, Any]]:
        """Build unified upcoming schedule (calendar events + reminders) with computed travel & departure times."""
        ref = _to_local_naive(now or dt.datetime.now())
        horizon_days = max(1, min(31, int(days or 7)))
        items: list[dict[str, Any]] = []

        for ev in self._get_calendar_events(now=ref, force_refresh=force_refresh_calendar, days=horizon_days):
            if ev.scope.startswith("PRIVATE:") and not include_vaults:
                continue
            start_dt = _to_local_naive(ev.start)
            end_dt = _to_local_naive(ev.end) if getattr(ev, "end", None) is not None else None
            is_all_day = bool(getattr(ev, "all_day", False))
            if is_all_day:
                inc_end_date = (
                    (end_dt.date() - dt.timedelta(days=1))
                    if (end_dt is not None and end_dt.date() > start_dt.date())
                    else start_dt.date()
                )
                if inc_end_date < ref.date():
                    continue
            else:
                if end_dt is not None and end_dt > start_dt:
                    if end_dt <= ref - dt.timedelta(minutes=15):
                        continue
                elif start_dt < ref - dt.timedelta(minutes=15):
                    continue
            if is_all_day:
                is_online = True
                travel_minutes = 0
                buffer_minutes = 0
                travel_label = "cały dzień"
                leave_at_iso = ""
                leave_hhmm = ""
                mins_to_leave: int | None = None
            else:
                est = self.travel.estimate(ev.location, description=ev.description)
                leave_dt = start_dt - dt.timedelta(minutes=est.total_lead_minutes)
                is_online = est.is_online
                travel_minutes = est.minutes
                buffer_minutes = est.buffer_minutes
                travel_label = est.label
                leave_at_iso = leave_dt.isoformat()
                leave_hhmm = _fmt_hhmm(leave_dt)
                mins_to_leave = int(round((leave_dt - ref).total_seconds() / 60.0))
            timing = describe_event_timing(start_dt, end_dt, all_day=is_all_day, now=ref)
            ev_concerns = tuple(getattr(ev, "concerns", ()) or ())
            ev_conf = float(getattr(ev, "concerns_confidence", 0.0) or 0.0)
            eff_recipient = (
                ev_concerns[0]
                if (ev.owner == "household" and len(ev_concerns) == 1 and ev_concerns[0] in ("przemek", "marta") and ev_conf >= 0.72)
                else ev.owner
            )
            items.append(
                {
                    "kind": "calendar",
                    "id": ev.uid,
                    "title": ev.summary,
                    "clean_title": str(getattr(ev, "clean_summary", "") or ev.summary),
                    "start": start_dt.isoformat(),
                    "end": end_dt.isoformat() if end_dt else None,
                    "start_hhmm": "cały dzień" if is_all_day else _fmt_hhmm(start_dt),
                    "all_day": is_all_day,
                    **timing,
                    "location": ev.location,
                    "is_online": is_online,
                    "travel_minutes": travel_minutes,
                    "buffer_minutes": buffer_minutes,
                    "travel_label": travel_label,
                    "leave_at": leave_at_iso,
                    "leave_hhmm": leave_hhmm,
                    "minutes_until_departure": mins_to_leave,
                    "recipient": eff_recipient,
                    "concerns": list(ev_concerns),
                    "concerns_label": str(getattr(ev, "concerns_label", "") or ""),
                    "concerns_method": str(getattr(ev, "concerns_method", "") or ""),
                    "concerns_confidence": ev_conf,
                    "concerns_reason": str(getattr(ev, "concerns_reason", "") or ""),
                    "scope": ev.scope,
                    "calendar_id": getattr(ev, "calendar_id", None),
                    "calendar_name": getattr(ev, "calendar_name", ""),
                    "category": getattr(ev, "category", "shared"),
                    "source_type": getattr(ev, "source_type", "ics"),
                    "color": getattr(ev, "color", "#3b82f6"),
                    "status": "scheduled",
                }
            )

        if self.pg is not None and hasattr(self.pg, "list_reminders"):
            try:
                for rem in self.pg.list_reminders(include_done=False, include_vaults=include_vaults, limit=50):
                    raw_due = rem.get("due_at")
                    if not raw_due:
                        continue
                    due_dt = _to_local_naive(dt.datetime.fromisoformat(str(raw_due)))
                    est = self.travel.estimate(
                        str(rem.get("location") or ""),
                        manual_minutes=rem.get("travel_minutes"),
                    )
                    lead = est.total_lead_minutes if not est.is_online else int(rem.get("lead_minutes") or 10)
                    leave_dt = due_dt - dt.timedelta(minutes=lead)
                    mins_to_leave = int(round((leave_dt - ref).total_seconds() / 60.0))
                    timing = describe_event_timing(due_dt, None, all_day=False, now=ref)
                    items.append(
                        {
                            "kind": "reminder",
                            "id": rem["id"],
                            "title": rem["title"],
                            "details": rem.get("details", ""),
                            "start": due_dt.isoformat(),
                            "end": None,
                            "start_hhmm": _fmt_hhmm(due_dt),
                            "all_day": False,
                            **timing,
                            "location": rem.get("location", ""),
                            "is_online": est.is_online,
                            "travel_minutes": est.minutes,
                            "buffer_minutes": est.buffer_minutes,
                            "travel_label": est.label,
                            "leave_at": leave_dt.isoformat(),
                            "leave_hhmm": _fmt_hhmm(leave_dt),
                            "minutes_until_departure": mins_to_leave,
                            "recipient": rem.get("recipient", "household"),
                            "scope": rem.get("scope", "HOUSEHOLD"),
                            "severity": rem.get("severity", "urgent"),
                            "status": rem.get("status", "pending"),
                            "recurrence": rem.get("recurrence", "none"),
                            "expires_at": rem.get("expires_at"),
                        }
                    )
            except Exception as exc:
                log.warning("Could not load reminders for schedule preview: %s", exc)

        items.sort(key=lambda x: (int(x.get("bucket_order", 99)), x["start"]))
        return items

    def run_once(
        self,
        *,
        now: dt.datetime | None = None,
        force_refresh_calendar: bool = False,
    ) -> dict[str, Any]:
        """Execute one proactive sweep across calendar (+travel), reminders, urgent digests, and bridge health."""
        ref = _to_local_naive(now or dt.datetime.now())
        dispatched: list[dict[str, Any]] = []
        checked = {"calendar": 0, "reminders": 0, "digests": 0, "health": 0}
        expired_stats: dict[str, int] = {}

        # 0. Auto-expire stale one-off tasks & advance recurring reminders before evaluating due alerts
        if self.pg is not None and hasattr(self.pg, "expire_stale_tasks"):
            try:
                expired_stats = self.pg.expire_stale_tasks()
            except Exception as exc:
                log.debug("expire_stale_tasks failed: %s", exc)

        # 1. Calendar meetings + travel time (skip midnight 00:00 triggers for all-day events!)
        for ev in self._get_calendar_events(now=ref, force_refresh=force_refresh_calendar, days=2):
            checked["calendar"] += 1
            start_dt = _to_local_naive(ev.start)
            ev_concerns = tuple(getattr(ev, "concerns", ()) or ())
            ev_concerns_lbl = str(getattr(ev, "concerns_label", "") or "")
            ev_conf = float(getattr(ev, "concerns_confidence", 0.0) or 0.0)
            eff_recipient = (
                ev_concerns[0]
                if (ev.owner == "household" and len(ev_concerns) == 1 and ev_concerns[0] in ("przemek", "marta") and ev_conf >= 0.72)
                else ev.owner
            )
            concerns_note = (
                f"Dotyczy: {ev_concerns_lbl}"
                if (ev.owner == "household" and ev_concerns_lbl and ev_concerns != ("household",))
                else ""
            )
            if getattr(ev, "all_day", False):
                # Announce all-day events gently once in the morning (08:15-09:15) instead of 00:00!
                if start_dt.date() == ref.date() and (8 * 60 + 15) <= (ref.hour * 60 + ref.minute) <= (9 * 60 + 15):
                    al_day = ProactiveAlert(
                        source="calendar",
                        title=f"Dzisiaj (cały dzień): {ev.summary}",
                        spoken_text=f"Przypominam o dzisiejszym wydarzeniu całodniowym: {ev.summary}.",
                        signal_text=(
                            f"📅 Dzisiaj (cały dzień): {ev.summary}"
                            + (f" ({ev.location})" if ev.location else "")
                            + (f"\n👤 {concerns_note}" if concerns_note else "")
                        ),
                        recipient=eff_recipient,
                        scope=ev.scope,
                        severity="info",
                        dedup_key=f"cal:{ev.uid}:allday:{ref.strftime('%Y-%m-%d')}",
                        dedup_hours=24,
                        metadata={"concerns": list(ev_concerns), "concerns_label": ev_concerns_lbl},
                    )
                    res_d = self.broker.dispatch(al_day, now=ref)
                    if not res_d.deduplicated:
                        dispatched.append({"source": "calendar", "title": al_day.title, **res_d.to_dict()})
                continue
            est = self.travel.estimate(ev.location, description=ev.description)
            if not est.is_online and est.minutes > 0:
                leave_dt = start_dt - dt.timedelta(minutes=est.total_lead_minutes)
                mins_to_leave = (leave_dt - ref).total_seconds() / 60.0
                if -5.0 <= mins_to_leave <= 3.0:
                    stage = "leave_now"
                elif 12.0 <= mins_to_leave <= 18.0:
                    stage = "prep"
                else:
                    continue
            else:
                mins_to_start = (start_dt - ref).total_seconds() / 60.0
                if -2.0 <= mins_to_start <= 12.0:
                    stage = "starting_soon"
                else:
                    continue

            alert = self.build_meeting_alert(
                title=ev.summary,
                start=start_dt,
                location=ev.location,
                travel_est=est,
                stage=stage,
                recipient=eff_recipient,
                scope=ev.scope,
                source="calendar",
                dedup_key=f"cal:{ev.uid}:{stage}",
                is_work_busy=ev.is_work_busy,
                details=concerns_note,
            )
            res = self.broker.dispatch(alert, now=ref)
            if not res.deduplicated:
                dispatched.append({"source": "calendar", "title": alert.title, **res.to_dict()})

        # 2. Explicit proactive reminders (+ optional travel time)
        if self.pg is not None and hasattr(self.pg, "fetch_pending_reminders"):
            try:
                reminders = self.pg.fetch_pending_reminders(horizon_hours=24)
            except Exception as exc:
                log.warning("fetch_pending_reminders failed: %s", exc)
                reminders = []
            for rem in reminders:
                checked["reminders"] += 1
                due_dt = _to_local_naive(rem["due_at"])
                est = self.travel.estimate(
                    str(rem.get("location") or ""),
                    manual_minutes=rem.get("travel_minutes"),
                )
                rid = int(rem["id"])
                status = str(rem.get("status") or "pending")
                stage: str | None = None
                next_status: str | None = None

                if not est.is_online and est.minutes > 0:
                    leave_dt = due_dt - dt.timedelta(minutes=est.total_lead_minutes)
                    mins_to_leave = (leave_dt - ref).total_seconds() / 60.0
                    if mins_to_leave <= 3.0:
                        stage = "leave_now"
                        next_status = "notified"
                    elif status == "pending" and 3.0 < mins_to_leave <= 18.0:
                        stage = "prep"
                        next_status = "prep_sent"
                else:
                    lead = int(rem.get("lead_minutes") or 15)
                    mins_to_due = (due_dt - ref).total_seconds() / 60.0
                    if mins_to_due <= lead:
                        stage = "starting_soon"
                        next_status = "notified"

                if stage is None:
                    continue
                alert = self.build_meeting_alert(
                    title=str(rem["title"]),
                    start=due_dt,
                    location=str(rem.get("location") or ""),
                    travel_est=est,
                    stage=stage,
                    recipient=str(rem.get("recipient") or "household"),
                    scope=str(rem.get("scope") or "HOUSEHOLD"),
                    source="reminder",
                    dedup_key=f"reminder:{rid}:{stage}",
                    details=str(rem.get("details") or ""),
                    flags=tuple(rem.get("flags") or ()),
                    severity=str(rem.get("severity") or "urgent"),
                )
                res = self.broker.dispatch(alert, now=ref)
                if next_status and (res.delivered or res.deduplicated) and hasattr(self.pg, "update_reminder_status"):
                    try:
                        self.pg.update_reminder_status(rid, next_status)
                    except Exception:
                        pass
                if not res.deduplicated:
                    dispatched.append({"source": "reminder", "title": alert.title, **res.to_dict()})

        # 3. Urgent chat digests (`action_today=TRUE`) not yet dispatched
        if self.pg is not None and hasattr(self.pg, "recent_urgent_digests_all_scopes"):
            try:
                digests = self.pg.recent_urgent_digests_all_scopes(hours=6, limit=15)
            except Exception as exc:
                log.debug("recent_urgent_digests_all_scopes failed: %s", exc)
                digests = []
            for d in digests:
                checked["digests"] += 1
                res = self.notify_urgent_digest(d, now=ref)
                if not res.deduplicated and res.status != "suppressed":
                    dispatched.append({"source": "message_digest", "title": d.get("chat_name", ""), **res.to_dict()})

        # 4. Critical bridge/system health alerts (F17)
        if self.pg is not None and hasattr(self.pg, "admin_recent_audit"):
            try:
                bh = self.pg.admin_recent_audit(limit=10).get("bridge_health") or []
            except Exception:
                bh = []
            day_tag = ref.strftime("%Y-%m-%d-%H")[:12]  # dedup per ~6h bucket below
            bucket = f"{ref.strftime('%Y-%m-%d')}-b{ref.hour // 6}"
            for row in bh:
                checked["health"] += 1
                if str(row.get("status") or "").lower() != "error":
                    continue
                bname = str(row.get("bridge_name") or "mostek")
                alert = ProactiveAlert(
                    source="system_health",
                    title=f"Awaria mostka: {bname}",
                    spoken_text=f"Uwaga, mostek {bname} zgłosił błąd połączenia. Sprawdź integracje w panelu Alfreda.",
                    signal_text=f"⚠️ Awaria mostka Alfreda: {bname}\nSprawdź status w panelu admina.",
                    recipient="przemek",
                    scope="PRIVATE:przemek",
                    severity="urgent",
                    dedup_key=f"health:{bname}:{bucket}",
                    dedup_hours=6,
                    metadata={"bridge_name": bname, "bucket": day_tag},
                )
                res = self.broker.dispatch(alert, now=ref)
                if not res.deduplicated:
                    dispatched.append({"source": "system_health", "title": alert.title, **res.to_dict()})

        # 5. Optional gentle weekly Sunday evening household atmosphere digest via Signal (100% local, opt-in)
        try:
            from .job_tracker import schedule_single_flight  # noqa: PLC0415
            from .sentiment import build_descriptive_summary, load_sentiment_model_config  # noqa: PLC0415

            r_dig = getattr(self.broker, "redis_client", None)
            scfg = load_sentiment_model_config(r_dig)
            if (
                scfg.get("weekly_digest_enabled")
                and ref.weekday() == 6
                and ref.hour == 19
                and ref.minute >= 30
                and self.pg is not None
                and hasattr(self.pg, "query_sentiment_overview")
            ):
                dig_owner = f"proactive:sentiment_weekly_digest:{time.time_ns()}"
                with schedule_single_flight(r_dig, "sentiment_weekly_digest", dig_owner, ttl_s=600) as dig_acq:
                    if dig_acq:
                        iso_wk = ref.isocalendar()
                        dedup_wk = f"sent_weekly:{iso_wk.year}-W{iso_wk.week:02d}"
                        ov = self.pg.query_sentiment_overview(
                            category="all",
                            days=7,
                            include_vaults=False,
                            view="threads",
                            limit=10,
                            include_both_views=False,
                            include_samples=False,
                            include_meta=False,
                        )
                        if int((ov.get("summary") or {}).get("total") or 0) > 0:
                            desc = build_descriptive_summary(
                                category="all",
                                days=7,
                                summary=ov.get("summary") or {},
                                by_category=ov.get("by_category") or [],
                                by_speaker=ov.get("by_speaker") or [],
                                by_chat=ov.get("by_chat") or [],
                                timeline=ov.get("timeline") or [],
                            )
                            al = ProactiveAlert(
                                source="sentiment_weekly",
                                title=f"Tygodniowe podsumowanie nastroju: {desc.get('headline') or ''}",
                                spoken_text="",
                                signal_text=f"💚 {desc.get('headline') or 'Tygodniowy nastrój domu'}\n\n{str(desc.get('narrative') or '')[:520]}",
                                recipient="household",
                                scope="HOUSEHOLD",
                                severity="info",
                                desired_channel="signal",
                                dedup_key=dedup_wk,
                                dedup_hours=144,
                            )
                            res_w = self.broker.dispatch(al, now=ref)
                            if not res_w.deduplicated:
                                dispatched.append({"source": "sentiment_weekly", "title": al.title, **res_w.to_dict()})
        except Exception as exc:
            log.debug("Weekly sentiment digest check skipped: %s", exc)

        # 6. Recurring expenses materialization (auto_log) + upcoming/overdue bill reminders (throttled every 15 min)
        mono_now = time.monotonic()
        if self.pg is not None and hasattr(self.pg, "_tx") and (mono_now - self._last_recurring_check_at) >= 900.0:
            self._last_recurring_check_at = mono_now
            try:
                emgr = ExpenseManager(self.pg)
                mat = emgr.materialize_due_recurring(today=ref.date())
                for rem in mat.get("upcoming_reminders") or []:
                    days_left = int(rem.get("days_until") or 0)
                    stage_tag = str(rem.get("status") or ("overdue" if days_left < 0 else ("due_today" if days_left == 0 else "upcoming")))
                    if days_left < 0:
                        when_s = f"{abs(days_left)} dni po terminie ({rem['due_date']})"
                    elif days_left == 0:
                        when_s = "dzisiaj"
                    elif days_left == 1:
                        when_s = "jutro"
                    else:
                        when_s = f"za {days_left} dni ({rem['due_date']})"
                    sc = str(rem.get("scope") or "HOUSEHOLD")
                    rec_target = sc.split(":", 1)[1] if sc.startswith("PRIVATE:") else "household"
                    if rem.get("amount") is not None:
                        amt_s = format_pln(rem["amount"], rem.get("currency", "PLN"))
                        spoken_amt = f"na kwotę {amt_s}"
                    elif rem.get("last_actual_amount") is not None:
                        last_s = format_pln(rem["last_actual_amount"], rem.get("currency", "PLN"))
                        amt_s = f"kwota zmienna (ostatnio {last_s}) — wpisz kwotę i zaksięguj"
                        spoken_amt = f"o zmiennej kwocie, ostatnio {last_s}"
                    else:
                        amt_s = "kwota zmienna — wpisz kwotę i zaksięguj"
                        spoken_amt = "o zmiennej kwocie"
                    prefix = "⚠️ Zaległy rachunek" if days_left < 0 else "💳 Nadchodzący stały wydatek"
                    al_rec = ProactiveAlert(
                        source="recurring_expense",
                        title=f"Stały wydatek: {rem['title']}",
                        spoken_text=f"Przypominam o płatności {rem['title']} {spoken_amt}, termin {when_s}.",
                        signal_text=f"{prefix} ({when_s}): {rem['title']} — {amt_s}",
                        recipient=rec_target,
                        scope=sc,
                        severity="urgent" if days_left <= 1 else "normal",
                        dedup_key=f"rec_exp:{rem['recurring_id']}:{rem['due_date']}:{stage_tag}",
                        dedup_hours=24 if days_left < 0 else 36,
                    )
                    res_r = self.broker.dispatch(al_rec, now=ref)
                    if not res_r.deduplicated:
                        dispatched.append({"source": "recurring_expense", "title": al_rec.title, **res_r.to_dict()})
            except Exception as exc:
                log.debug("Recurring expense check skipped: %s", exc)

        # 7. Urgent shopping items daily reminder (09:00-19:00, once per day per item set)
        if (
            self.pg is not None
            and hasattr(self.pg, "_tx")
            and 9 <= ref.hour <= 19
            and (mono_now - self._last_urgent_shop_check_at) >= 1800.0
        ):
            self._last_urgent_shop_check_at = mono_now
            try:
                from .household_ledger import ShoppingListManager  # noqa: PLC0415

                s_res = ShoppingListManager(self.pg).list_items(status="open", allowed_scopes=["HOUSEHOLD"], limit=30)
                urg_items = [it for it in (s_res.get("items") or []) if it.get("priority") == "urgent"]
                if urg_items:
                    names = [str(it.get("name") or "") for it in urg_items[:6] if it.get("name")]
                    sig_tag = ",".join(sorted(n.lower() for n in names))[:80]
                    al_shop = ProactiveAlert(
                        source="shopping_urgent",
                        title=f"Pilne zakupy ({len(urg_items)})",
                        spoken_text=f"Na liście zakupów są pilne rzeczy do kupienia: {', '.join(names)}.",
                        signal_text=f"🛒 Pilne zakupy ({len(urg_items)}): {', '.join(names)}",
                        recipient="household",
                        scope="HOUSEHOLD",
                        severity="normal",
                        desired_channel="signal",
                        dedup_key=f"shop_urg:{ref.strftime('%Y-%m-%d')}:{sig_tag}",
                        dedup_hours=24,
                    )
                    res_s = self.broker.dispatch(al_shop, now=ref)
                    if not res_s.deduplicated:
                        dispatched.append({"source": "shopping_urgent", "title": al_shop.title, **res_s.to_dict()})
            except Exception as exc:
                log.debug("Urgent shopping check skipped: %s", exc)

        return {
            "checked": checked,
            "expired": expired_stats,
            "dispatched_count": len(dispatched),
            "dispatched": dispatched,
            "checked_at": ref.isoformat(),
        }

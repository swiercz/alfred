"""House mode engine, REMOTE_AUDIENCE detector, and L3 privacy filter (DESIGN.md 1.2, 1.6, 1.10, 4.3)."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Callable, Iterable, Sequence


class HouseMode(str, Enum):
    EMPTY = "EMPTY"
    SOLO_PRZEMEK = "SOLO_PRZEMEK"
    SOLO_MARTA = "SOLO_MARTA"
    FAMILY = "FAMILY"
    RELATIVES = "RELATIVES"
    CARETAKER = "CARETAKER"
    GUESTS = "GUESTS"
    STRANGERS = "STRANGERS"


@dataclass(frozen=True)
class PresentPerson:
    """A human currently detected by HPS (cats and robots are excluded before mode resolution)."""

    person_id: str
    category: str  # 'owner' | 'child' | 'relative' | 'caretaker' | 'guest' | 'stranger'
    is_child: bool = False
    zone: str = "salon"


@dataclass(frozen=True)
class CallSignals:
    """Signals used to activate the REMOTE_AUDIENCE overlay (DESIGN.md 1.10)."""

    one_sided_speech: bool = False
    laptop_call_audio: bool = False
    desk_call_button: bool = False
    calendar_busy_now: bool = False
    speech_pauses_monologue: bool = False


@dataclass(frozen=True)
class PrivacyState:
    """Effective house mode and active privacy overlays."""

    mode: HouseMode
    present_ids: frozenset[str]
    children_present: bool = False
    remote_audience: bool = False
    private_mode: bool = False

    @property
    def allow_recording(self) -> bool:
        """L1/L2/L3 recording is strictly disabled during REMOTE_AUDIENCE or manual PRIVATE_MODE."""
        return not (self.remote_audience or self.private_mode)


@dataclass(frozen=True)
class L3Fact:
    """A single L3 memory record evaluated by the privacy filter."""

    fact_id: int
    scope: str  # 'HOUSEHOLD' | 'PRIVATE:przemek' | 'PRIVATE:marta'
    content: str
    owner_id: str
    category: str = "other"
    flags: frozenset[str] = field(default_factory=frozenset)
    known_to: frozenset[str] = field(default_factory=frozenset)
    hidden_from: frozenset[str] = field(default_factory=frozenset)
    source_date: str | None = None


def detect_remote_audience(
    present: Sequence[PresentPerson],
    signals: CallSignals,
    *,
    zone: str | None = None,
) -> bool:
    """Activate REMOTE_AUDIENCE when a one-sided call/monologue is heard (especially when alone).

    Rules:
    - Manual desk call button always activates REMOTE_AUDIENCE.
    - Explicit one-sided conversation (`one_sided_speech`) activates REMOTE_AUDIENCE
      (both with a single person in the apartment or a single person in the active zone).
    - Monologue with pauses when alone in the apartment/zone + laptop audio or calendar busy
      also activates REMOTE_AUDIENCE.
    """
    if signals.desk_call_button:
        return True
    if signals.one_sided_speech:
        return True

    adults_in_home = [p for p in present if not p.is_child]
    adults_in_zone = [p for p in adults_in_home if zone is None or p.zone == zone]
    alone = len(adults_in_home) == 1 or len(adults_in_zone) == 1
    if alone and signals.speech_pauses_monologue and (signals.laptop_call_audio or signals.calendar_busy_now):
        return True
    return False


def resolve_privacy_state(
    present: Sequence[PresentPerson],
    *,
    call_signals: CallSignals | None = None,
    active_zone: str | None = None,
    private_mode: bool = False,
) -> PrivacyState:
    """Compute the strictest applicable HouseMode and active overlays (Fail-Safe)."""
    ids = frozenset(p.person_id for p in present)
    cats = {p.category for p in present}
    children_present = any(p.is_child or p.category == "child" for p in present)
    remote_audience = detect_remote_audience(present, call_signals or CallSignals(), zone=active_zone)

    if not present:
        mode = HouseMode.EMPTY
    elif "stranger" in cats:
        mode = HouseMode.STRANGERS
    elif "guest" in cats:
        mode = HouseMode.GUESTS
    elif "caretaker" in cats:
        mode = HouseMode.CARETAKER
    elif "relative" in cats:
        mode = HouseMode.RELATIVES
    elif ids == {"przemek"}:
        mode = HouseMode.SOLO_PRZEMEK
    elif ids == {"marta"}:
        mode = HouseMode.SOLO_MARTA
    else:
        mode = HouseMode.FAMILY

    return PrivacyState(
        mode=mode,
        present_ids=ids,
        children_present=children_present,
        remote_audience=remote_audience,
        private_mode=private_mode,
    )


def filter_l3_facts(
    facts: Iterable[L3Fact],
    state: PrivacyState,
    *,
    channel: str,  # 'public' | 'private'
    requester_id: str,
    on_vault_read: Callable[[L3Fact], None] | None = None,
) -> tuple[list[L3Fact], str | None]:
    """Filter L3 facts according to channel, HouseMode, overlays, known_to and hidden_from.

    Returns `(allowed_facts, private_channel_note)`. When facts are withheld on a public
    channel due to mode/guests/call, `private_channel_note` tells the model to refer the user
    to Signal (DESIGN.md 3.3.A).
    """
    allowed: list[L3Fact] = []
    withheld = False

    for fact in facts:
        if channel == "private":
            if requester_id in fact.hidden_from:
                continue
            if fact.scope == "HOUSEHOLD" or fact.scope == f"PRIVATE:{requester_id}":
                if fact.scope.startswith("PRIVATE:") and on_vault_read is not None:
                    on_vault_read(fact)
                allowed.append(fact)
            continue

        # Public spoken channel
        if state.remote_audience or state.mode == HouseMode.STRANGERS:
            withheld = True
            continue

        if state.children_present and "HIDE_FROM_CHILDREN" in fact.flags:
            withheld = True
            continue

        if state.present_ids & fact.hidden_from:
            withheld = True
            continue

        if state.mode == HouseMode.SOLO_PRZEMEK:
            ok = fact.scope in ("HOUSEHOLD", "PRIVATE:przemek")
        elif state.mode == HouseMode.SOLO_MARTA:
            ok = fact.scope in ("HOUSEHOLD", "PRIVATE:marta")
        elif state.mode == HouseMode.FAMILY:
            ok = fact.scope == "HOUSEHOLD" and "SECRET" not in fact.flags
        elif state.mode == HouseMode.RELATIVES:
            ok = fact.scope == "HOUSEHOLD" and bool(fact.flags & {"PUBLIC", "RELATIVES"}) and "SECRET" not in fact.flags
        elif state.mode == HouseMode.CARETAKER:
            ok = fact.scope == "HOUSEHOLD" and bool(fact.flags & {"PUBLIC", "RELATIVES", "CARETAKER"}) and "SECRET" not in fact.flags
        elif state.mode == HouseMode.GUESTS:
            # U13: facts explicitly marked PUBLIC or known to every single person present
            ok = (
                fact.scope == "HOUSEHOLD"
                and "SECRET" not in fact.flags
                and ("PUBLIC" in fact.flags or state.present_ids.issubset(fact.known_to))
            )
        else:
            ok = False

        if ok:
            if fact.scope.startswith("PRIVATE:") and on_vault_read is not None:
                on_vault_read(fact)
            allowed.append(fact)
        else:
            withheld = True

    note = None
    if channel == "public" and withheld:
        note = "Część informacji jest prywatna w tym trybie: system wysyła szczegóły tylko na Signal domownika."
    return allowed, note


def allowed_scopes_for_turn(
    state: PrivacyState,
    *,
    channel: str,
    requester_id: str,
) -> list[str]:
    """Return allowed memory/chat scopes (`HOUSEHOLD`, `PRIVATE:<owner>`) for the current turn.

    - Private 1:1 channel (Signal): `HOUSEHOLD` + requester's own vault (`PRIVATE:<requester>`).
    - Public room voice:
      * `REMOTE_AUDIENCE` or `GUESTS`/`RELATIVES`/`CARETAKER`/`STRANGERS`/`EMPTY` -> `[]` (no private chats/L2).
      * `SOLO_PRZEMEK` -> `['HOUSEHOLD', 'PRIVATE:przemek']`.
      * `SOLO_MARTA` -> `['HOUSEHOLD', 'PRIVATE:marta']`.
      * `FAMILY` -> `['HOUSEHOLD']` only (neither personal vault!).
    """
    req = (requester_id or "").strip().lower()
    if channel == "private":
        if req in ("przemek", "marta"):
            return ["HOUSEHOLD", f"PRIVATE:{req}"]
        return []
    if state.remote_audience:
        return []
    if state.mode == HouseMode.SOLO_PRZEMEK:
        return ["HOUSEHOLD", "PRIVATE:przemek"]
    if state.mode == HouseMode.SOLO_MARTA:
        return ["HOUSEHOLD", "PRIVATE:marta"]
    if state.mode == HouseMode.FAMILY:
        return ["HOUSEHOLD"]
    return []


# Predefined visibility presets used for 1-click & cascading reclassification across L3/L2/L1/KG/chats
ALLOWED_MEMORY_SCOPES = frozenset({"HOUSEHOLD", "PRIVATE:przemek", "PRIVATE:marta"})
ALLOWED_PRIVACY_FLAGS = frozenset({"PUBLIC", "RELATIVES", "CARETAKER", "HIDE_FROM_CHILDREN", "SECRET"})

VISIBILITY_PRESETS: dict[str, dict[str, object]] = {
    "public": {
        "id": "public",
        "label": "🌍 Publiczny (Goście, Bliscy, Rodzina)",
        "scope": "HOUSEHOLD",
        "owner_id": None,
        "flags": ["PUBLIC", "RELATIVES", "CARETAKER"],
        "hidden_from": [],
        "description": "Dostępny przy gościach (GUESTS), bliskich (RELATIVES), opiekunce i domownikach.",
    },
    "relatives": {
        "id": "relatives",
        "label": "👴 Bliscy / Rodzina dalsza (RELATIVES)",
        "scope": "HOUSEHOLD",
        "owner_id": None,
        "flags": ["RELATIVES", "CARETAKER"],
        "hidden_from": [],
        "description": "Dostępny przy dziadkach/rodzinie (RELATIVES), opiekunce i domownikach; ukryty przy gościach.",
    },
    "caretaker": {
        "id": "caretaker",
        "label": "🧸 Opiekunka + Domownicy (CARETAKER)",
        "scope": "HOUSEHOLD",
        "owner_id": None,
        "flags": ["CARETAKER"],
        "hidden_from": [],
        "description": "Dostępny przy opiekunce (CARETAKER) oraz w trybach FAMILY / SOLO.",
    },
    "family": {
        "id": "family",
        "label": "👨‍👩‍👦 Rodzina / Wspólne domowe (FAMILY / HOUSEHOLD)",
        "scope": "HOUSEHOLD",
        "owner_id": None,
        "flags": [],
        "hidden_from": [],
        "description": "Standardowe fakty wspólne dla Przemka i Marty (FAMILY / SOLO); ukryte przy bliskich i gościach.",
    },
    "family_adults": {
        "id": "family_adults",
        "label": "🔞 Tylko dorośli domownicy (ukryte przed dziećmi)",
        "scope": "HOUSEHOLD",
        "owner_id": None,
        "flags": ["HIDE_FROM_CHILDREN"],
        "hidden_from": ["romek"],
        "description": "Wspólne dla Przemka i Marty, ale wstrzymywane przy CHILDREN_PRESENT (Romku).",
    },
    "private_przemek": {
        "id": "private_przemek",
        "label": "🔐 Sejf Przemka (PRIVATE:przemek)",
        "scope": "PRIVATE:przemek",
        "owner_id": "przemek",
        "flags": [],
        "hidden_from": ["marta", "romek"],
        "description": "Dostępny tylko dla Przemka w trybie SOLO_PRZEMEK lub na prywatnym kanale Signal 1:1 (0 chmury).",
    },
    "secret_przemek": {
        "id": "secret_przemek",
        "label": "🗝️ Tajny Sejf Przemka (PRIVATE:przemek + SECRET)",
        "scope": "PRIVATE:przemek",
        "owner_id": "przemek",
        "flags": ["SECRET", "HIDE_FROM_CHILDREN"],
        "hidden_from": ["marta", "romek"],
        "description": "Ściśle tajny wpis w sejfie Przemka z flagą SECRET (0 chmury, ukryty poza trybem Debug).",
    },
    "private_marta": {
        "id": "private_marta",
        "label": "🔐 Sejf Marty (PRIVATE:marta)",
        "scope": "PRIVATE:marta",
        "owner_id": "marta",
        "flags": [],
        "hidden_from": ["przemek", "romek"],
        "description": "Dostępny tylko dla Marty w trybie SOLO_MARTA lub na prywatnym kanale Signal 1:1 (0 chmury).",
    },
    "secret_marta": {
        "id": "secret_marta",
        "label": "🗝️ Tajny Sejf Marty (PRIVATE:marta + SECRET)",
        "scope": "PRIVATE:marta",
        "owner_id": "marta",
        "flags": ["SECRET", "HIDE_FROM_CHILDREN"],
        "hidden_from": ["przemek", "romek"],
        "description": "Ściśle tajny wpis w sejfie Marty z flagą SECRET (0 chmury, ukryty poza trybem Debug).",
    },
}


def resolve_visibility_spec(
    *,
    preset: str | None = None,
    scope: str | None = None,
    flags: Sequence[str] | None = None,
    hidden_from: Sequence[str] | None = None,
    known_to: Sequence[str] | None = None,
) -> dict[str, object]:
    """Validate and normalize a reclassification target from a preset and/or explicit scope/flags."""
    p_key = (preset or "").strip().lower()
    if p_key:
        if p_key not in VISIBILITY_PRESETS:
            raise ValueError(f"Nieznany poziom prywatności: {preset!r}")
        base = VISIBILITY_PRESETS[p_key]
        eff_scope = str(base["scope"])
        eff_owner = base["owner_id"]
        eff_flags = list(base["flags"])  # type: ignore[arg-type]
        eff_hidden = list(base["hidden_from"])  # type: ignore[arg-type]
        eff_known: list[str] = []
    else:
        eff_scope = (scope or "HOUSEHOLD").strip()
        eff_owner = eff_scope.split(":", 1)[1] if eff_scope.startswith("PRIVATE:") else None
        eff_flags = []
        eff_hidden = []
        eff_known = []

    if scope is not None and scope.strip():
        eff_scope = scope.strip()
        eff_owner = eff_scope.split(":", 1)[1] if eff_scope.startswith("PRIVATE:") else None
    if eff_scope not in ALLOWED_MEMORY_SCOPES:
        raise ValueError(f"Nieprawidłowy zakres: {eff_scope!r} (dozwolone: {', '.join(sorted(ALLOWED_MEMORY_SCOPES))})")

    if flags is not None:
        eff_flags = sorted({str(f).strip().upper() for f in flags if str(f).strip().upper() in ALLOWED_PRIVACY_FLAGS})
    else:
        eff_flags = sorted(set(eff_flags))

    if hidden_from is not None:
        eff_hidden = sorted({str(x).strip().lower() for x in hidden_from if str(x).strip()})
    else:
        eff_hidden = sorted(set(eff_hidden))

    if known_to is not None:
        eff_known = sorted({str(x).strip().lower() for x in known_to if str(x).strip()})

    # Enforce consistency for personal vaults
    if eff_scope == "PRIVATE:przemek":
        eff_owner = "przemek"
        eff_flags = [f for f in eff_flags if f not in ("PUBLIC", "RELATIVES", "CARETAKER")]
        if "marta" not in eff_hidden:
            eff_hidden = sorted(set(eff_hidden) | {"marta"})
    elif eff_scope == "PRIVATE:marta":
        eff_owner = "marta"
        eff_flags = [f for f in eff_flags if f not in ("PUBLIC", "RELATIVES", "CARETAKER")]
        if "przemek" not in eff_hidden:
            eff_hidden = sorted(set(eff_hidden) | {"przemek"})

    return {
        "preset": p_key or None,
        "scope": eff_scope,
        "owner_id": eff_owner,
        "flags": eff_flags,
        "hidden_from": eff_hidden,
        "known_to": eff_known,
    }


def visibility_label_for(scope: str, flags: Sequence[str] = ()) -> str:
    """Human-readable Polish visibility badge label for UI rendering."""
    sc = (scope or "HOUSEHOLD").strip()
    fl = {str(f).upper() for f in (flags or ())}
    if sc == "PRIVATE:przemek":
        return "🗝️ Tajny Sejf Przemka" if "SECRET" in fl else "🔐 Sejf Przemka"
    if sc == "PRIVATE:marta":
        return "🗝️ Tajny Sejf Marty" if "SECRET" in fl else "🔐 Sejf Marty"
    if "SECRET" in fl:
        return "🗝️ Tajne (SECRET)"
    if "PUBLIC" in fl:
        return "🌍 Publiczny"
    if "RELATIVES" in fl:
        return "👴 Bliscy (RELATIVES)"
    if "CARETAKER" in fl:
        return "🧸 Opiekunka"
    if "HIDE_FROM_CHILDREN" in fl:
        return "🔞 Tylko dorośli"
    return "👨‍👩‍👦 Rodzina (HOUSEHOLD)"

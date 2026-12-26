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
            ok = fact.scope == "HOUSEHOLD"
        elif state.mode == HouseMode.RELATIVES:
            ok = fact.scope == "HOUSEHOLD" and "RELATIVES" in fact.flags
        elif state.mode == HouseMode.CARETAKER:
            ok = fact.scope == "HOUSEHOLD" and bool(fact.flags & {"CARETAKER", "RELATIVES"})
        elif state.mode == HouseMode.GUESTS:
            # U13: only facts known to every single person present
            ok = fact.scope == "HOUSEHOLD" and state.present_ids.issubset(fact.known_to)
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

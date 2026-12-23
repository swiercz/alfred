"""Sub-millisecond query router (DESIGN.md 1.7, 1.8, docs/modele.md).

Decides in <1 ms (zero LLM tokens!) whether a user utterance should go to:
- LOCAL_HA: Home Assistant / shopping list / house mode control (Bocian or fast parser)
- LOCAL_PRIVATE: sensitive health/finance/vault/private-mode queries (Bocian only, never cloud)
- GEMINI_GENERAL: general knowledge with no house context (stream straight to Gemini API!)
- GEMINI_WITH_CONTEXT: household/calendar/memory question using synthesized context -> Gemini API
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum


class RouteTarget(str, Enum):
    LOCAL_HA = "LOCAL_HA"
    LOCAL_PRIVATE = "LOCAL_PRIVATE"
    GEMINI_GENERAL = "GEMINI_GENERAL"
    GEMINI_WITH_CONTEXT = "GEMINI_WITH_CONTEXT"


@dataclass(frozen=True)
class RouteDecision:
    target: RouteTarget
    reason: str
    needs_house_context: bool = False
    allow_cloud: bool = False


_HA_RE = re.compile(
    r"\b(zgaś|zapal|włącz|wyłącz|przyciemn|rozjaśn|ustaw\s+(?:w\s+\w+\s+)?\d+|"
    r"stopni|ekran|projektor|telewizor|tv|tryb\s+(?:nocny|filmowy|wyjazdowy|urlop|dzienny)|"
    r"puszczamy\s+film|dobranoc|wychodzimy|zamknij\s+zamek|uzbrój|rozbrój|otwórz\s+drzwi|"
    r"dopisz\s+.*zakup|odhacz\s+.*zakup)",
    re.IGNORECASE,
)

_SENSITIVE_RE = re.compile(
    r"\b(lekarz|antybiotyk|alergi|uczuleni|wyniki\s+badań|recepta|chorob|gorączk|"
    r"konto\s+bankow|przelew|faktura|rachunek|wydatki|paragon|pensj|podwyżk|"
    r"sejf|tajne|prywatn|zapomnij\s+ostatni|tryb\s+prywatny)",
    re.IGNORECASE,
)

_HOUSE_CONTEXT_RE = re.compile(
    r"\b(kalendarz|zebranie|przedszkol|basen|kiedy\s+mamy|co\s+mamy|co\s+mam\s+jutro|"
    r"co\s+pisał|wiadomoś|whatsapp|signal|mail|paczkomat|paczk|lista\s+zakup|"
    r"przemek|marta|romek|babci|cioci|domu|u\s+nas|wywóz\s+śmieci)",
    re.IGNORECASE,
)


def classify_query(
    text: str,
    *,
    private_mode: bool = False,
    cloud_available: bool = True,
) -> RouteDecision:
    """Classify an incoming command/question in <1 ms without invoking any LLM."""
    q = (text or "").strip()

    if _HA_RE.search(q):
        return RouteDecision(
            target=RouteTarget.LOCAL_HA,
            reason="home control or shopping command",
            needs_house_context=False,
            allow_cloud=False,
        )

    if private_mode or not cloud_available or _SENSITIVE_RE.search(q):
        return RouteDecision(
            target=RouteTarget.LOCAL_PRIVATE,
            reason="sensitive/private topic or offline fallback",
            needs_house_context=True,
            allow_cloud=False,
        )

    if _HOUSE_CONTEXT_RE.search(q):
        return RouteDecision(
            target=RouteTarget.GEMINI_WITH_CONTEXT,
            reason="household question (fetch synthesized L2/L3/calendar context in parallel)",
            needs_house_context=True,
            allow_cloud=True,
        )

    return RouteDecision(
        target=RouteTarget.GEMINI_GENERAL,
        reason="general knowledge (direct streaming to Gemini)",
        needs_house_context=False,
        allow_cloud=True,
    )

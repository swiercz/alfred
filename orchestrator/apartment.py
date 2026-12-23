"""Apartment zone topology and Home Assistant entity allowlist (DESIGN.md 2.2, 1.4)."""

from __future__ import annotations

from dataclasses import dataclass

from .safety import SafetyPolicy


@dataclass(frozen=True)
class ZoneConfig:
    zone_id: str
    label_pl: str
    has_microphone: bool = True
    has_speaker: bool = True


APARTMENT_ZONES: dict[str, ZoneConfig] = {
    "salon": ZoneConfig("salon", "salon"),
    "kuchnia": ZoneConfig("kuchnia", "kuchnia"),
    "aneks": ZoneConfig("aneks", "aneks kuchenny"),
    "biuro": ZoneConfig("biuro", "biuro"),
    "sypialnia": ZoneConfig("sypialnia", "sypialnia"),
    "pokoj_romka": ZoneConfig("pokoj_romka", "pokój Romka"),
    "lazienka": ZoneConfig("lazienka", "łazienka", has_microphone=False, has_speaker=False),
    "przedpokoj": ZoneConfig("przedpokoj", "przedpokój", has_microphone=False, has_speaker=False),
}

# Explicit Home Assistant entity allowlist for Alfred (DESIGN.md 1.4, 2.2)
ALLOWED_HA_ENTITIES: frozenset[str] = frozenset({
    "light.salon",
    "light.kuchnia",
    "light.biuro",
    "light.sypialnia",
    "light.pokoj_romka",
    "light.kinkiety_hue",
    "media_player.tv_salon",
    "media_player.denon_avr",
    "climate.salon",
    "climate.sypialnia",
    "cover.ekran_projekcyjny",
    "cover.winda_projektora",
    "lock.drzwi_wejsciowe",
    "alarm_control_panel.dom",
})


def build_default_safety_policy() -> SafetyPolicy:
    """Create a SafetyPolicy pre-loaded with the apartment's HA entity allowlist."""
    return SafetyPolicy(allowed_entities=ALLOWED_HA_ENTITIES)

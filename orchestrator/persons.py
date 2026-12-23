"""Household person profiles, Polish name declensions, and voice_access invariants (DESIGN.md 4.2)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

VoiceAccess = Literal["none", "basic", "full"]
GrammaticalGender = Literal["m", "f"]
AddressForm = Literal["ty", "pan", "pani"]

# Only primary adult household owners may hold voice_access='full' (DESIGN.md 4.2)
FULL_ACCESS_OWNERS = frozenset({"przemek", "marta"})


@dataclass(frozen=True)
class PersonProfile:
    """Alfred's profile for a person (biometrics live exclusively in HPS)."""

    person_id: str
    display_name: str
    voice_access: VoiceAccess
    relation: str
    grammatical_gender: GrammaticalGender
    name_forms: dict[str, str]
    address_form: AddressForm = "ty"
    greet_by_name: bool = True
    notify_service: str | None = None

    def __post_init__(self) -> None:
        if self.voice_access == "full" and self.person_id not in FULL_ACCESS_OWNERS:
            raise ValueError(
                f"voice_access='full' is restricted to {sorted(FULL_ACCESS_OWNERS)}, got {self.person_id!r}"
            )
        if self.voice_access not in ("none", "basic", "full"):
            raise ValueError(f"invalid voice_access: {self.voice_access!r}")
        if self.grammatical_gender not in ("m", "f"):
            raise ValueError(f"invalid grammatical_gender: {self.grammatical_gender!r}")

    def form(self, case: str) -> str:
        """Return Polish grammatical case form (D, C, B, N, Ms, W), falling back to display_name."""
        return self.name_forms.get(case, self.display_name)


@dataclass
class PersonRegistry:
    """In-memory registry of household and known person profiles (backed by PostgreSQL in Etap 1+)."""

    _profiles: dict[str, PersonProfile] = field(default_factory=dict)

    def add(self, profile: PersonProfile) -> None:
        self._profiles[profile.person_id] = profile

    def get(self, person_id: str) -> PersonProfile | None:
        return self._profiles.get(person_id)

    def remove(self, person_id: str) -> bool:
        return self._profiles.pop(person_id, None) is not None

    def all(self) -> list[PersonProfile]:
        return list(self._profiles.values())


def default_household_registry() -> PersonRegistry:
    """Default synthetic/household profiles matching DESIGN.md 4.2."""
    reg = PersonRegistry()
    reg.add(
        PersonProfile(
            person_id="przemek",
            display_name="Przemek",
            voice_access="full",
            relation="domownik",
            grammatical_gender="m",
            name_forms={"D": "Przemka", "C": "Przemkowi", "B": "Przemka", "N": "Przemkiem", "Ms": "Przemku", "W": "Przemku"},
            notify_service="signal:przemek",
        )
    )
    reg.add(
        PersonProfile(
            person_id="marta",
            display_name="Marta",
            voice_access="full",
            relation="domownik",
            grammatical_gender="f",
            name_forms={"D": "Marty", "C": "Marcie", "B": "Martę", "N": "Martą", "Ms": "Marcie", "W": "Marto"},
            notify_service="signal:marta",
        )
    )
    reg.add(
        PersonProfile(
            person_id="romek",
            display_name="Romek",
            voice_access="none",
            relation="syn",
            grammatical_gender="m",
            name_forms={"D": "Romka", "C": "Romkowi", "B": "Romka", "N": "Romkiem", "Ms": "Romku", "W": "Romku"},
        )
    )
    return reg

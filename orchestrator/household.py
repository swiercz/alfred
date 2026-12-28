"""Dynamic, household-agnostic resident registry loaded from `.env` / environment / PostgreSQL.

Single source of truth for household members so the entire Alfred system works unchanged for
any household without hardcoding names (`przemek`, `marta`, `romek`, etc.).

Configuration via `ALFRED_HOUSEHOLD_MEMBERS` in `.env`:
  Format: comma-separated `id:role[:DisplayName]`
  Roles:
    - `adult` (or `owner`/`domownik`/`parent`): full voice access, personal vault `PRIVATE:<id>`,
      admin login capability, payer & 50/50 expense settlement participant.
    - `child` (or `kid`/`dziecko`): household resident without private vault or admin login.
  Display name defaults to `id.capitalize()` (e.g. `przemek` -> `Przemek`, `anna` -> `Anna`).

Example:
  ALFRED_HOUSEHOLD_MEMBERS=przemek:adult,marta:adult,romek:child
  ALFRED_HOUSEHOLD_MEMBERS=anna:adult,tomek:adult,zosia:child
"""

from __future__ import annotations

import os
import re
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

DEFAULT_HOUSEHOLD_SPEC = "przemek:adult,marta:adult,romek:child"

ADULT_ROLES = frozenset({"adult", "owner", "domownik", "parent", "wlasciciel", "właściciel", "partner", "maz", "mąż", "zona", "żona"})
CHILD_ROLES = frozenset({"child", "kid", "dziecko", "syn", "corka", "córka"})
ADULT_RESIDENT_RELATIONS = frozenset({"domownik", "właściciel", "wlasciciel", "partner", "mąż", "maz", "żona", "zona", "owner", "adult", "parent"})
CHILD_RESIDENT_RELATIONS = frozenset({"syn", "córka", "corka", "dziecko", "child", "kid"})

_MEMBER_ID_RE = re.compile(r"^[a-z0-9_]{2,32}$")
_PRIVATE_SCOPE_RE = re.compile(r"^PRIVATE:([a-z0-9_]{2,32})$")

# Curated palette for per-resident vault/speaker badges in the Admin UI
_MEMBER_COLORS: tuple[str, ...] = (
    "#38bdf8",  # sky
    "#f472b6",  # pink
    "#a78bfa",  # violet
    "#34d399",  # emerald
    "#fbbf24",  # amber
    "#fb7185",  # rose
    "#2dd4bf",  # teal
    "#818cf8",  # indigo
)


@dataclass(frozen=True)
class HouseholdMember:
    member_id: str
    role: str  # "adult" | "child"
    display_name: str
    color: str

    @property
    def is_adult(self) -> bool:
        return self.role == "adult"

    @property
    def is_child(self) -> bool:
        return self.role == "child"

    @property
    def vault_scope(self) -> str | None:
        return f"PRIVATE:{self.member_id}" if self.is_adult else None

    @property
    def solo_mode(self) -> str | None:
        return f"SOLO_{self.member_id.upper()}" if self.is_adult else None

    @property
    def initials(self) -> str:
        parts = [p for p in re.split(r"[\s_-]+", self.display_name.strip()) if p]
        if not parts:
            return self.member_id[:1].upper()
        if len(parts) == 1:
            return parts[0][:1].upper()
        return (parts[0][0] + parts[-1][0]).upper()

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.member_id,
            "role": self.role,
            "display_name": self.display_name,
            "is_adult": self.is_adult,
            "is_child": self.is_child,
            "vault_scope": self.vault_scope,
            "solo_mode": self.solo_mode,
            "initials": self.initials,
            "color": self.color,
        }


@dataclass(frozen=True)
class HouseholdConfig:
    members: tuple[HouseholdMember, ...]

    @property
    def adults(self) -> tuple[HouseholdMember, ...]:
        return tuple(m for m in self.members if m.is_adult)

    @property
    def children(self) -> tuple[HouseholdMember, ...]:
        return tuple(m for m in self.members if m.is_child)

    @property
    def adult_ids(self) -> tuple[str, ...]:
        return tuple(m.member_id for m in self.adults)

    @property
    def child_ids(self) -> tuple[str, ...]:
        return tuple(m.member_id for m in self.children)

    @property
    def all_ids(self) -> tuple[str, ...]:
        return tuple(m.member_id for m in self.members)

    @property
    def primary_adult_id(self) -> str:
        return self.adult_ids[0] if self.adult_ids else "przemek"

    @property
    def primary_solo_mode(self) -> str:
        return f"SOLO_{self.primary_adult_id.upper()}"

    @property
    def valid_scopes(self) -> tuple[str, ...]:
        return ("HOUSEHOLD", *(f"PRIVATE:{aid}" for aid in self.adult_ids))

    @property
    def solo_modes(self) -> tuple[str, ...]:
        return tuple(f"SOLO_{aid.upper()}" for aid in self.adult_ids)

    @property
    def beneficiaries(self) -> tuple[str, ...]:
        return ("wspolne", "dom", *self.all_ids)

    @property
    def adults_label_plus(self) -> str:
        names = [m.display_name for m in self.adults]
        return " + ".join(names) if names else "Domownicy"

    @property
    def adults_label_pair(self) -> str:
        names = [m.display_name for m in self.adults]
        return " ↔ ".join(names) if len(names) >= 2 else (names[0] if names else "Domownicy")

    @property
    def adults_label_amp(self) -> str:
        names = [m.display_name for m in self.adults]
        return " & ".join(names) if names else "Domownicy"

    def get_member(self, member_id: str | None) -> HouseholdMember | None:
        mid = (member_id or "").strip().lower()
        for m in self.members:
            if m.member_id == mid:
                return m
        return None

    def display_name(self, member_id: str | None) -> str:
        raw = (member_id or "").strip()
        if not raw:
            return ""
        hit = self.get_member(raw)
        if hit is not None:
            return hit.display_name
        return raw[:1].upper() + raw[1:]

    def is_adult(self, member_id: str | None) -> bool:
        hit = self.get_member(member_id)
        return bool(hit and hit.is_adult)

    def is_member(self, member_id: str | None) -> bool:
        return self.get_member(member_id) is not None

    def is_valid_scope(self, scope: str | None) -> bool:
        sc = (scope or "").strip()
        if sc == "HOUSEHOLD":
            return True
        m = _PRIVATE_SCOPE_RE.match(sc)
        if not m:
            return False
        owner = m.group(1)
        return owner in self.adult_ids

    def canonical_residents_dm_key(self, platform: str) -> str:
        plat = (platform or "chat").strip().lower()
        ids = sorted(self.adult_ids[:2]) if len(self.adult_ids) >= 2 else sorted(self.adult_ids)
        return f"dm:{plat}:{'+'.join(ids)}"

    def beneficiary_labels(self) -> dict[str, str]:
        out = {"wspolne": "Wspólne", "dom": "Dom"}
        for m in self.members:
            out[m.member_id] = m.display_name
        return out

    def to_api_dict(self) -> dict[str, Any]:
        return {
            "members": [m.to_dict() for m in self.members],
            "adults": [m.to_dict() for m in self.adults],
            "children": [m.to_dict() for m in self.children],
            "adult_ids": list(self.adult_ids),
            "child_ids": list(self.child_ids),
            "all_ids": list(self.all_ids),
            "primary_adult_id": self.primary_adult_id,
            "primary_solo_mode": self.primary_solo_mode,
            "valid_scopes": list(self.valid_scopes),
            "solo_modes": [
                {"value": f"SOLO_{m.member_id.upper()}", "owner_id": m.member_id, "label": f"Solo {m.display_name}"}
                for m in self.adults
            ],
            "beneficiaries": [
                {"id": "wspolne", "label": "Wspólne", "icon": "👥"},
                {"id": "dom", "label": "Dom", "icon": "🏠"},
                *[
                    {"id": m.member_id, "label": m.display_name, "icon": "🧒" if m.is_child else "👤"}
                    for m in self.members
                ],
            ],
            "adults_label_plus": self.adults_label_plus,
            "adults_label_pair": self.adults_label_pair,
            "adults_label_amp": self.adults_label_amp,
        }


def is_valid_scope_syntax(scope: str | None) -> bool:
    """Syntax-only check for `HOUSEHOLD` or `PRIVATE:<slug>` (accepts any valid household slug)."""
    sc = (scope or "").strip()
    return sc == "HOUSEHOLD" or bool(_PRIVATE_SCOPE_RE.match(sc))


def parse_private_scope_owner(scope: str | None) -> str | None:
    m = _PRIVATE_SCOPE_RE.match((scope or "").strip())
    return m.group(1) if m else None


def parse_solo_mode_owner(mode: str | None) -> str | None:
    s = (mode or "").strip().upper()
    if s.startswith("SOLO_") and len(s) > 5:
        slug = s[5:].lower()
        if _MEMBER_ID_RE.match(slug):
            return slug
    if s.startswith("SOLO:") and len(s) > 5:
        slug = s[5:].lower()
        if _MEMBER_ID_RE.match(slug):
            return slug
    return None


def _read_env_value(key: str, *, env_file: Path | None = None) -> str:
    """Read key prioritizing live `.env` file (when ALFRED_ENV_FILE is mounted) over process os.environ."""
    p = env_file
    if p is None:
        raw_p = os.environ.get("ALFRED_ENV_FILE", "").strip()
        if raw_p:
            p = Path(raw_p)
    if p is not None and p.is_file():
        try:
            for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
                s = line.strip()
                if not s or s.startswith("#") or "=" not in s:
                    continue
                k, _, v = s.partition("=")
                if k.strip() == key:
                    val = v.strip()
                    if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
                        val = val[1:-1]
                    return val.strip()
        except OSError:
            pass
    return (os.environ.get(key) or "").strip()


def parse_household_spec(spec: str | None) -> HouseholdConfig:
    """Parse `ALFRED_HOUSEHOLD_MEMBERS` spec string into a `HouseholdConfig`."""
    raw = (spec or "").strip() or DEFAULT_HOUSEHOLD_SPEC
    members: list[HouseholdMember] = []
    seen: set[str] = set()
    for token in re.split(r"[,;\n]+", raw):
        t = token.strip()
        if not t:
            continue
        parts = [p.strip() for p in t.split(":")]
        mid = re.sub(r"[^a-z0-9_]+", "", parts[0].lower())
        if not _MEMBER_ID_RE.match(mid) or mid in seen:
            continue
        raw_role = parts[1].lower() if len(parts) >= 2 and parts[1] else "adult"
        role = "child" if raw_role in CHILD_ROLES else "adult"
        disp = parts[2].strip() if len(parts) >= 3 and parts[2].strip() else (mid[:1].upper() + mid[1:])
        color = _MEMBER_COLORS[len(members) % len(_MEMBER_COLORS)]
        seen.add(mid)
        members.append(HouseholdMember(member_id=mid, role=role, display_name=disp, color=color))

    if not any(m.is_adult for m in members):
        return parse_household_spec(DEFAULT_HOUSEHOLD_SPEC)
    return HouseholdConfig(members=tuple(members))


_CACHE_LOCK = threading.Lock()
_CACHE_TS: float = 0.0
_CACHE_SPEC: str = ""
_CACHE_CFG: HouseholdConfig | None = None


def invalidate_household_cache() -> None:
    global _CACHE_TS, _CACHE_SPEC, _CACHE_CFG
    with _CACHE_LOCK:
        _CACHE_TS = 0.0
        _CACHE_SPEC = ""
        _CACHE_CFG = None


def get_household_config(
    *,
    env_file: Path | None = None,
    persons: Sequence[Any] | None = None,
) -> HouseholdConfig:
    """Return live `HouseholdConfig`, optionally enriched with adult/child residents from `persons`."""
    global _CACHE_TS, _CACHE_SPEC, _CACHE_CFG
    now = time.monotonic()
    if env_file is None:
        with _CACHE_LOCK:
            if _CACHE_CFG is not None and (now - _CACHE_TS) < 2.0:
                base = _CACHE_CFG
            else:
                spec = _read_env_value("ALFRED_HOUSEHOLD_MEMBERS")
                if not spec:
                    # Also infer adults from ALFRED_RESIDENT_PHONES if ALFRED_HOUSEHOLD_MEMBERS not set explicitly
                    rp = _read_env_value("ALFRED_RESIDENT_PHONES")
                    if rp:
                        inferred_adults = [
                            re.sub(r"[^a-z0-9_]+", "", part.split(":", 1)[0].strip().lower())
                            for part in rp.split(",")
                            if ":" in part
                        ]
                        inferred_adults = [a for a in inferred_adults if _MEMBER_ID_RE.match(a)]
                        if inferred_adults and set(inferred_adults) != {"przemek", "marta"}:
                            spec = ",".join(f"{a}:adult" for a in dict.fromkeys(inferred_adults))
                base = parse_household_spec(spec)
                _CACHE_CFG = base
                _CACHE_SPEC = spec
                _CACHE_TS = now
    else:
        spec = _read_env_value("ALFRED_HOUSEHOLD_MEMBERS", env_file=env_file)
        base = parse_household_spec(spec)

    if not persons:
        return base

    # Enrich with any additional adult/child residents registered in PostgreSQL `persons` table
    by_id: dict[str, HouseholdMember] = {m.member_id: m for m in base.members}
    ordered: list[HouseholdMember] = list(base.members)
    for p in persons:
        pid = str(getattr(p, "person_id", None) or (p.get("person_id") if isinstance(p, Mapping) else "") or "").strip().lower()
        if not _MEMBER_ID_RE.match(pid):
            continue
        rel = str(getattr(p, "relation", None) or (p.get("relation") if isinstance(p, Mapping) else "") or "").strip().lower()
        va = str(getattr(p, "voice_access", None) or (p.get("voice_access") if isinstance(p, Mapping) else "") or "").strip().lower()
        is_ad = va == "full" or rel in ADULT_RESIDENT_RELATIONS
        is_ch = rel in CHILD_RESIDENT_RELATIONS
        if not (is_ad or is_ch):
            continue
        if pid in by_id:
            continue
        role = "adult" if is_ad else "child"
        disp = pid[:1].upper() + pid[1:]
        color = _MEMBER_COLORS[len(ordered) % len(_MEMBER_COLORS)]
        m = HouseholdMember(member_id=pid, role=role, display_name=disp, color=color)
        by_id[pid] = m
        ordered.append(m)
    return HouseholdConfig(members=tuple(ordered))

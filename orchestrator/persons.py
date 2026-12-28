"""Household person profiles, Polish name declensions, contact identity mapping (WhatsApp/Signal/Messenger),
and voice_access invariants (DESIGN.md 4.2)."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Literal, Mapping, Sequence

from .household import ADULT_RESIDENT_RELATIONS, get_household_config

VoiceAccess = Literal["none", "basic", "full"]
GrammaticalGender = Literal["m", "f"]
AddressForm = Literal["ty", "pan", "pani"]

# Only primary adult household owners may hold voice_access='full' (DESIGN.md 4.2)
FULL_ACCESS_OWNERS = frozenset({"przemek", "marta"})


def get_full_access_owners() -> frozenset[str]:
    """Return dynamic set of adult household owner IDs permitted to hold `voice_access='full'`."""
    return frozenset(get_household_config().adult_ids)

_BRIDGE_SUFFIX_RE = re.compile(r"\s*\((?:WA|FB|Messenger|Signal|WhatsApp)\)\s*$", re.IGNORECASE)
_PHONE_LIKE_RE = re.compile(r"(?:\+|00)?\d[\d\s\-().]{6,18}\d")
_TEXT_PHONE_TOKEN_RE = re.compile(
    r"(?:"
    r"@whatsapp_\d{9,15}(?::[a-z0-9_.-]+)?"
    r"|@?(?:\+|00)\d{1,3}(?:[\s\-\u00a0.]?\(?\d{2,4}\)?){2,5}"
    r"|(?<![0-9:\-/.])\d{3}(?:[\s\-\u00a0]?\d{3}){2}(?![0-9\-/.])"
    r"|(?<![0-9:\-/.])\d{11,15}(?![0-9\-/.])"
    r")(?:\s*\((?:WA|FB|Messenger|Signal|WhatsApp)\))?",
    re.IGNORECASE,
)
_ISO_DATE_RE = re.compile(r"^\d{4}[-/.]\d{2}[-/.]\d{2}$")
_MXID_WA_RE = re.compile(r"^@?whatsapp_(?:lid-)?([a-z0-9_.-]+)(?::.*)?$", re.IGNORECASE)
_MXID_FB_RE = re.compile(r"^@?(?:facebook|meta)_([a-z0-9_.-]+)(?::.*)?$", re.IGNORECASE)


def _fold_name(text: str) -> str:
    raw = strip_bridge_suffix(text or "").strip().lower().replace("ł", "l")
    decomposed = unicodedata.normalize("NFKD", raw)
    cleaned = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return " ".join(cleaned.split())


def strip_bridge_suffix(name: str) -> str:
    """Remove trailing `(WA)`, `(FB)`, `(Messenger)`, `(Signal)` bridge tags from display names."""
    return _BRIDGE_SUFFIX_RE.sub("", (name or "").strip()).strip()


def phone_digits(raw: str | None) -> str:
    """Extract digits only from a phone number string."""
    return re.sub(r"\D+", "", str(raw or ""))


def normalize_phone(raw: str | None, *, default_country: str = "48") -> str:
    """Normalize phone strings into canonical E.164 (`+48665763670`).

    - `+48 665-763-670` -> `+48665763670`
    - `0048 665 763 670` -> `+48665763670`
    - `665 763 670` (9 digits, Polish local) -> `+48665763670`
    - Returns `""` if input does not look like a valid phone number (<7 digits).
    """
    s = (raw or "").strip()
    if not s:
        return ""
    if s.startswith("00"):
        s = "+" + s[2:]
    digits = re.sub(r"\D+", "", s)
    if len(digits) < 7 or len(digits) > 15:
        return ""
    if s.startswith("+"):
        return f"+{digits}"
    if len(digits) == 9 and default_country:
        return f"+{default_country}{digits}"
    return f"+{digits}"


def normalize_messenger_id(raw: str | None) -> str:
    """Extract canonical Messenger/Facebook identifier (numeric ID or handle) from raw input or Matrix MXID."""
    s = (raw or "").strip()
    if not s:
        return ""
    m = _MXID_FB_RE.match(s)
    if m:
        return m.group(1).strip().lower()
    # Strip facebook.com/ or m.me/ profile URLs if user pasted a link
    s = re.sub(r"^https?://(?:www\.|m\.)?(?:facebook\.com|fb\.com|messenger\.com|m\.me)/(?:t/|messages/t/|profile\.php\?id=)?", "", s, flags=re.IGNORECASE)
    s = s.split("?", 1)[0].strip("/@ ")
    return s.lower()


def normalize_whatsapp_id(raw: str | None) -> str:
    """Normalize a WhatsApp LID/JID/MXID to bare identifier (e.g. `lid-86526696402944` or `48665763670`)."""
    s = (raw or "").strip()
    if not s:
        return ""
    low = s.lower()
    if low.startswith("@whatsapp_"):
        low = low[len("@whatsapp_") :].split(":", 1)[0]
    if "@" in low:
        low = low.split("@", 1)[0]
    return low.strip()


def _dedup_clean(items: Sequence[str] | None, normalizer=None) -> tuple[str, ...]:
    out: list[str] = []
    seen: set[str] = set()
    for raw in items or ():
        val = normalizer(raw) if normalizer is not None else str(raw or "").strip()
        if not val:
            continue
        key = val.lower()
        if key not in seen:
            seen.add(key)
            out.append(val)
    return tuple(out)


@dataclass(frozen=True)
class PersonProfile:
    """Alfred's profile & messaging identity map for a person (biometrics live exclusively in HPS)."""

    person_id: str
    display_name: str
    voice_access: VoiceAccess
    relation: str
    grammatical_gender: GrammaticalGender
    name_forms: dict[str, str]
    address_form: AddressForm = "ty"
    greet_by_name: bool = True
    notify_service: str | None = None
    phone_number: str | None = None
    phone_numbers: tuple[str, ...] = ()
    signal_id: str | None = None
    whatsapp_ids: tuple[str, ...] = ()
    messenger_ids: tuple[str, ...] = ()
    messenger_names: tuple[str, ...] = ()
    aliases: tuple[str, ...] = ()
    notes: str = ""

    def __post_init__(self) -> None:
        allowed_owners = get_full_access_owners()
        rel_low = (self.relation or "").strip().lower()
        if self.voice_access == "full" and self.person_id not in allowed_owners and rel_low not in ADULT_RESIDENT_RELATIONS:
            raise ValueError(
                f"voice_access='full' is restricted to adult household owners ({sorted(allowed_owners)}), got {self.person_id!r}"
            )
        if self.voice_access not in ("none", "basic", "full"):
            raise ValueError(f"invalid voice_access: {self.voice_access!r}")
        if self.grammatical_gender not in ("m", "f"):
            raise ValueError(f"invalid grammatical_gender: {self.grammatical_gender!r}")

        # Normalize phones & messenger/whatsapp collections cleanly
        prim_phone = normalize_phone(self.phone_number) or None
        raw_phones = ([prim_phone] if prim_phone else []) + list(self.phone_numbers or ())
        norm_phones = _dedup_clean(raw_phones, normalize_phone)
        if not prim_phone and norm_phones:
            prim_phone = norm_phones[0]
        object.__setattr__(self, "phone_number", prim_phone)
        object.__setattr__(self, "phone_numbers", norm_phones)

        sig_raw = (self.signal_id or "").strip()
        sig_norm = normalize_phone(sig_raw) if sig_raw and not re.match(r"^[0-9a-f-]{32,}$", sig_raw.lower()) else sig_raw
        object.__setattr__(self, "signal_id", sig_norm or prim_phone or None)
        object.__setattr__(self, "whatsapp_ids", _dedup_clean(self.whatsapp_ids, normalize_whatsapp_id))
        object.__setattr__(self, "messenger_ids", _dedup_clean(self.messenger_ids, normalize_messenger_id))
        object.__setattr__(self, "messenger_names", _dedup_clean(self.messenger_names, strip_bridge_suffix))
        object.__setattr__(self, "aliases", _dedup_clean(self.aliases, strip_bridge_suffix))

    def form(self, case: str) -> str:
        """Return Polish grammatical case form (D, C, B, N, Ms, W), falling back to display_name."""
        return self.name_forms.get(case, self.display_name)

    def all_phones(self) -> tuple[str, ...]:
        return self.phone_numbers

    def primary_signal_recipient(self) -> str | None:
        """Best Signal recipient address (Signal phone/UUID -> primary phone -> notify_service)."""
        if self.signal_id:
            return self.signal_id
        if self.phone_number:
            return self.phone_number
        return self.notify_service

    def to_dict(self) -> dict[str, Any]:
        return {
            "person_id": self.person_id,
            "display_name": self.display_name,
            "voice_access": self.voice_access,
            "relation": self.relation,
            "grammatical_gender": self.grammatical_gender,
            "name_forms": dict(self.name_forms),
            "address_form": self.address_form,
            "greet_by_name": self.greet_by_name,
            "notify_service": self.notify_service,
            "phone_number": self.phone_number or "",
            "phone_numbers": list(self.phone_numbers),
            "signal_id": self.signal_id or "",
            "whatsapp_ids": list(self.whatsapp_ids),
            "messenger_ids": list(self.messenger_ids),
            "messenger_names": list(self.messenger_names),
            "aliases": list(self.aliases),
            "notes": self.notes,
        }


@dataclass
class PersonRegistry:
    """In-memory directory of household & known person profiles with WhatsApp/Signal/Messenger lookup."""

    _profiles: dict[str, PersonProfile] = field(default_factory=dict)

    def add(self, profile: PersonProfile) -> None:
        self._profiles[profile.person_id] = profile

    def get(self, person_id: str) -> PersonProfile | None:
        return self._profiles.get(person_id)

    def remove(self, person_id: str) -> bool:
        return self._profiles.pop(person_id, None) is not None

    def all(self) -> list[PersonProfile]:
        return list(self._profiles.values())

    def resident_phones_map(self) -> dict[str, str]:
        """Return `{person_id: primary_phone}` for owners/residents who have a phone configured."""
        out: dict[str, str] = {}
        for p in self._profiles.values():
            if p.phone_number:
                out[p.person_id] = p.phone_number
        return out

    def resolve_by_phone(self, raw_phone: str | None) -> PersonProfile | None:
        """Resolve a person by full E.164 phone digits or unambiguous last-9-digit suffix."""
        digits = phone_digits(raw_phone)
        if len(digits) < 7:
            return None
        tail9 = digits[-9:] if len(digits) >= 9 else ""
        tail_matches: list[PersonProfile] = []
        for p in self._profiles.values():
            for ph in p.phone_numbers:
                pd = phone_digits(ph)
                if not pd:
                    continue
                if pd == digits:
                    return p
                if tail9 and len(pd) >= 9 and pd[-9:] == tail9:
                    if p not in tail_matches:
                        tail_matches.append(p)
        return tail_matches[0] if len(tail_matches) == 1 else None

    def resolve_contact(
        self,
        *,
        platform: str = "",
        sender_id: str = "",
        sender_name: str = "",
        phone: str = "",
        lid_to_phone: Mapping[str, str] | None = None,
    ) -> PersonProfile | None:
        """Resolve an incoming WhatsApp / Signal / Messenger contact to a canonical `PersonProfile`.

        Lookup order (strict, deterministic, never fuzzy-guesses ambiguous first names):
        1. Explicit local Matrix owner MXID (`@przemek:...`, `@marta:...`).
        2. Direct phone match (`phone` argument, phone embedded in `sender_id` or `sender_name`,
           or WhatsApp LID -> phone via `lid_to_phone`).
        3. Explicit platform ID match (`whatsapp_ids`, `signal_id`, `messenger_ids`).
        4. Exact case/accent-folded match against `messenger_names` (for Messenger) or unambiguous
           `display_name` / `aliases`.
        """
        plat = (platform or "").strip().lower()
        sid = (sender_id or "").strip()
        sname = strip_bridge_suffix(sender_name or "")

        # 1. Local Matrix resident MXID (`@przemek:alfred.local`, `@marta:alfred.local`)
        if sid.startswith("@") and ":" in sid:
            localpart = sid[1:].split(":", 1)[0].strip().lower()
            if localpart in self._profiles:
                return self._profiles[localpart]

        # 2. Direct phone resolution (explicit phone arg, Signal sender_id, WA MXID digits, LID map, or phone-like sender_name)
        if phone:
            hit = self.resolve_by_phone(phone)
            if hit is not None:
                return hit

        if plat == "signal" and sid:
            sid_low = sid.lower()
            for p in self._profiles.values():
                if p.signal_id and p.signal_id.lower() == sid_low:
                    return p
            hit = self.resolve_by_phone(sid)
            if hit is not None:
                return hit

        if plat in ("whatsapp", "") and sid:
            wa_norm = normalize_whatsapp_id(sid)
            wa_bare = wa_norm[4:] if wa_norm.startswith("lid-") else wa_norm
            for p in self._profiles.values():
                for wid in p.whatsapp_ids:
                    wb = wid[4:] if wid.startswith("lid-") else wid
                    if wa_norm == wid or (wa_bare and wa_bare == wb):
                        return p
            if lid_to_phone:
                mapped_pn = lid_to_phone.get(wa_norm) or lid_to_phone.get(wa_bare)
                if mapped_pn:
                    hit = self.resolve_by_phone(mapped_pn)
                    if hit is not None:
                        return hit
            # WhatsApp non-LID numeric JID/MXID (`@whatsapp_48665763670:...`)
            if wa_norm.isdigit() and 9 <= len(wa_norm) <= 15:
                hit = self.resolve_by_phone(wa_norm)
                if hit is not None:
                    return hit

        if plat in ("messenger", ""):
            if sid:
                fb_norm = normalize_messenger_id(sid)
                if fb_norm:
                    for p in self._profiles.values():
                        if fb_norm in p.messenger_ids:
                            return p
            if sname:
                folded_s = _fold_name(sname)
                fb_name_hits = [
                    p for p in self._profiles.values()
                    if any(_fold_name(mn) == folded_s for mn in p.messenger_names)
                ]
                if len(fb_name_hits) == 1:
                    return fb_name_hits[0]

        # Phone number embedded directly in sender_name (e.g. `+48665763670 (WA)` or `+48 517 459 221`)
        if sname:
            pm = _PHONE_LIKE_RE.search(sname)
            if pm:
                hit = self.resolve_by_phone(pm.group(0))
                if hit is not None:
                    return hit

        # 4. Exact unambiguous match against display_name or aliases (never fuzzy!)
        if sname:
            folded = _fold_name(sname)
            if folded and len(folded) >= 2:
                exact_hits: list[PersonProfile] = []
                for p in self._profiles.values():
                    candidates = [_fold_name(p.display_name)] + [_fold_name(a) for a in p.aliases] + [_fold_name(m) for m in p.messenger_names]
                    if folded in candidates:
                        exact_hits.append(p)
                if len(exact_hits) == 1:
                    return exact_hits[0]

        return None

    def replace_known_phones_in_text(self, text: str) -> str:
        """Replace phone numbers (and `@whatsapp_<phone>` / `<phone> (WA)`) belonging to known persons with `display_name`.

        Strictly leaves unknown phone numbers, dates, prices, and arbitrary digit runs untouched.
        """
        raw = str(text or "")
        if not raw or not any(ch.isdigit() for ch in raw):
            return raw

        def _sub(match: re.Match[str]) -> str:
            tok = match.group(0)
            core = strip_bridge_suffix(tok).strip()
            if _ISO_DATE_RE.match(core):
                return tok
            # Strip optional Matrix domain suffix before extracting digits
            no_dom = core.split(":", 1)[0]
            digits = phone_digits(no_dom)
            if len(digits) < 9 or len(digits) > 15:
                return tok
            hit = self.resolve_by_phone(digits)
            if hit is None:
                return tok
            return hit.display_name

        return _TEXT_PHONE_TOKEN_RE.sub(_sub, raw)

    def replace_known_phones_in_json(self, raw_json: str) -> str:
        """Apply `replace_known_phones_in_text` to every string leaf inside a JSON blob (preserving valid JSON)."""
        s = str(raw_json or "")
        if not s or not any(ch.isdigit() for ch in s):
            return s
        import json  # noqa: PLC0415

        try:
            obj = json.loads(s)
        except Exception:
            return self.replace_known_phones_in_text(s)

        def _walk(node: Any) -> Any:
            if isinstance(node, str):
                return self.replace_known_phones_in_text(node)
            if isinstance(node, list):
                return [_walk(x) for x in node]
            if isinstance(node, dict):
                return {k: _walk(v) for k, v in node.items()}
            return node

        updated = _walk(obj)
        return json.dumps(updated, ensure_ascii=False)

    def normalize_participant(self, raw: str, *, lid_to_phone: Mapping[str, str] | None = None) -> str:
        """Normalize a single L2 participant / speaker label using Persons Directory (phones, LIDs, WA/FB tags)."""
        s = str(raw or "").strip()
        if not s:
            return s
        hit = self.resolve_contact(sender_id=s if s.startswith("@") else "", sender_name=s, lid_to_phone=lid_to_phone)
        if hit is not None:
            return hit.display_name
        return self.replace_known_phones_in_text(s)

    def mentions_known_person(self, text: str) -> bool:
        """True if `text` mentions any registered household member by name, declension, or alias."""
        low = _fold_name(text)
        if not low:
            return False
        words = set(re.findall(r"[a-z0-9]+", low))
        if not words:
            return False
        for p in self._profiles.values():
            candidates = [p.display_name, *p.name_forms.values(), *p.aliases]
            for cand in candidates:
                fc = _fold_name(cand)
                if fc and fc in words:
                    return True
        return False

    def public_household_roster(self, *, max_entries: int = 8) -> str:
        """Compact, cloud-safe household roster (names, kinship & gender only; ZERO phones/secrets/addresses).

        Per Alfred's privacy policy, names, nicknames, and family relations are public context
        that helps both local Bocian and Gemini decline Polish names accurately (e.g. Romek -> syn,
        rodzaj męski) without leaking any sensitive identifiers.
        """
        household_rels = {"domownik", "właściciel", "żona", "mąż", "partner", "partnerka", "syn", "córka", "dziecko"}
        entries: list[str] = []
        owners = get_full_access_owners()
        ordered = sorted(
            self._profiles.values(),
            key=lambda p: (
                0 if p.person_id in owners else (1 if p.relation.lower() in household_rels else 2),
                p.display_name.lower(),
            ),
        )
        for p in ordered:
            if p.person_id not in owners and p.relation.lower() not in household_rels:
                continue
            g_lbl = "rodzaj męski" if p.grammatical_gender == "m" else "rodzaj żeński"
            rel = (p.relation or "domownik").strip()
            part = f"{p.display_name} ({rel}, {g_lbl})"
            entries.append(part)
            if len(entries) >= max_entries:
                break
        if not entries:
            return ""
        return "Domownicy: " + ", ".join(entries) + "."


def default_household_registry() -> PersonRegistry:
    """Build default household profiles dynamically from `ALFRED_HOUSEHOLD_MEMBERS`."""
    hh = get_household_config()
    reg = PersonRegistry()
    # Optional Polish declension & phone hints only applied if those IDs are configured
    known_forms: dict[str, dict[str, Any]] = {
        "przemek": {
            "gender": "m",
            "forms": {"D": "Przemka", "C": "Przemkowi", "B": "Przemka", "N": "Przemkiem", "Ms": "Przemku", "W": "Przemku"},
            "phone": "+48665763670",
        },
        "marta": {
            "gender": "f",
            "forms": {"D": "Marty", "C": "Marcie", "B": "Martę", "N": "Martą", "Ms": "Marcie", "W": "Marto"},
            "phone": "+48517459221",
        },
        "romek": {
            "gender": "m",
            "relation": "syn",
            "forms": {"D": "Romka", "C": "Romkowi", "B": "Romka", "N": "Romkiem", "Ms": "Romku", "W": "Romku"},
        },
    }
    for m in hh.members:
        hint = known_forms.get(m.member_id, {})
        gender = hint.get("gender") or ("f" if m.display_name.lower().endswith("a") else "m")
        rel = hint.get("relation") or ("domownik" if m.is_adult else "dziecko")
        phone = hint.get("phone") if m.is_adult else None
        reg.add(
            PersonProfile(
                person_id=m.member_id,
                display_name=m.display_name,
                voice_access="full" if m.is_adult else "none",
                relation=rel,
                grammatical_gender=gender,  # type: ignore[arg-type]
                name_forms=dict(hint.get("forms") or {}),
                notify_service=f"signal:{m.member_id}" if m.is_adult else None,
                phone_number=phone,
                signal_id=phone,
            )
        )
    return reg

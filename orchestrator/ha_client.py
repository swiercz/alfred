"""Home Assistant REST API client guarded by hardcoded SafetyPolicy (DESIGN.md 1.4, 4.3).

Every service call passes through `SafetyPolicy.check_ha_call` before touching the network
(defense-in-depth alongside TurnHandler). Supports dry-run mode when HA_TOKEN is unset.
"""

from __future__ import annotations

import json
import os
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable, Mapping

from .safety import DeviceState, SafetyPolicy


# Canonical Home Assistant tool schemas matching prompts/skills/house-control (267/267 on Bocian)
DEFAULT_HA_TOOLS_SCHEMA: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "ha_mcp_call",
            "description": "Wywołuje usługę Home Assistant dla urządzenia w domu.",
            "parameters": {
                "type": "object",
                "properties": {
                    "domain": {"type": "string", "enum": ["light", "media_player", "climate", "cover"]},
                    "service": {
                        "type": "string",
                        "enum": ["turn_on", "turn_off", "toggle", "set_temperature", "open_cover", "close_cover"],
                    },
                    "entity_id": {
                        "type": "string",
                        "enum": [
                            "light.salon",
                            "light.kuchnia",
                            "light.biuro",
                            "light.sypialnia",
                            "light.pokoj_romka",
                            "media_player.tv_salon",
                            "climate.salon",
                            "climate.sypialnia",
                            "cover.ekran_projekcyjny",
                        ],
                    },
                    "data": {"type": "object"},
                },
                "required": ["domain", "service", "entity_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "set_house_mode",
            "description": "Ustawia tryb domu (day, night, movie, away, holiday).",
            "parameters": {
                "type": "object",
                "properties": {"mode": {"type": "string", "enum": ["day", "night", "movie", "away", "holiday"]}},
                "required": ["mode"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "update_shopping_list",
            "description": "Zmienia listę zakupów (wspólną domową lub prywatną). Jedno wywołanie na jeden produkt.",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["add", "remove", "done", "dismiss"]},
                    "item": {"type": "string", "description": "Nazwa produktu (np. mleko, chleb, pampersy)"},
                    "quantity": {"type": "string", "description": "Opcjonalna ilość (np. 2, 500 g, 1 karton)"},
                    "store": {"type": "string", "description": "Opcjonalny sklep (np. Biedronka, Lidl, Rossmann, Apteka)"},
                    "category": {"type": "string", "description": "Opcjonalna kategoria (nabiał, pieczywo, warzywa i owoce, chemia i dom, apteka, dziecko, inne)"},
                    "priority": {"type": "string", "enum": ["normal", "urgent"]},
                    "private": {"type": "boolean"},
                },
                "required": ["action", "item"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "log_expense",
            "description": (
                "Zapisuje wydatek pojedynczy lub powtarzalny (stały rachunek / subskrypcja) w budżecie domowym lub prywatnym. "
                "Używaj, gdy domownik prosi o zanotowanie/dodanie wydatku, paragonu lub stałej opłaty."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "title": {"type": "string", "description": "Krótki opis wydatku (np. Zakupy Biedronka, Przedszkole Romka, Prąd)"},
                    "amount": {"type": ["number", "null"], "description": "Kwota wydatku (np. 145.50); dla wydatku powtarzalnego o zmiennej kwocie może być null"},
                    "currency": {"type": "string", "description": "Waluta (domyślnie PLN)"},
                    "category": {
                        "type": "string",
                        "description": "Kategoria: spożywcze, dom i rachunki, przedszkole i dziecko, zdrowie, transport i auto, rozrywka i wyjścia, ubrania, subskrypcje, inne",
                    },
                    "merchant": {"type": "string", "description": "Opcjonalny sklep / usługodawca"},
                    "paid_by": {"type": "string", "description": "Domownik który płacił (przemek lub marta)"},
                    "beneficiary": {
                        "type": "string",
                        "description": "Kogo/czego dotyczy wydatek: wspolne, dom, przemek, marta, romek (np. restauracja=wspolne, prąd=dom, przedszkole=romek)",
                    },
                    "expense_date": {"type": "string", "description": "Opcjonalna data wydatku YYYY-MM-DD (domyślnie dzisiaj)"},
                    "private": {"type": "boolean", "description": "True jeśli wydatek należy do prywatnego sejfu"},
                    "recurring": {"type": "boolean", "description": "True jeśli to wydatek powtarzalny / stały rachunek"},
                    "cadence": {"type": "string", "enum": ["daily", "weekly", "monthly", "quarterly", "yearly"]},
                    "day_of_month": {"type": "integer", "description": "Dzień miesiąca płatności (1-31) dla wydatku powtarzalnego"},
                },
                "required": ["title"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_calendar_event",
            "description": (
                "Dodaje nowe wydarzenie do podpiętego kalendarza Google (wspólnego z Martą, prywatnego lub służbowego). "
                "Używaj, gdy domownik prosi o dodanie/wpisanie/zapisanie spotkania lub wydarzenia w kalendarzu."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "title": {"type": "string", "description": "Krótki tytuł wydarzenia po polsku"},
                    "start": {
                        "type": "string",
                        "description": "Data i godzina rozpoczęcia w ISO 8601 (YYYY-MM-DDTHH:MM) lub YYYY-MM-DD dla całodniowego",
                    },
                    "end": {
                        "type": "string",
                        "description": "Opcjonalna data i godzina zakończenia w ISO 8601 (YYYY-MM-DDTHH:MM)",
                    },
                    "duration_minutes": {
                        "type": "integer",
                        "description": "Czas trwania w minutach, gdy nie podano godziny zakończenia (domyślnie 60)",
                    },
                    "calendar": {
                        "type": "string",
                        "description": "Docelowy kalendarz: 'wspolny' (z Martą/domowy), 'prywatny', 'sluzbowy' lub nazwa kalendarza",
                    },
                    "location": {"type": "string", "description": "Opcjonalne miejsce lub adres (do wyliczenia dojazdu)"},
                    "description": {"type": "string", "description": "Opcjonalne notatki / szczegóły wydarzenia"},
                    "all_day": {"type": "boolean", "description": "True dla wydarzenia całodniowego"},
                },
                "required": ["title", "start"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "ha_get_state",
            "description": (
                "Odczytuje aktualny stan czujnika lub urządzenia w Home Assistant "
                "(np. temperatura w salonie/sypialni, czy okno/drzwi balkonowe są otwarte, stan baterii, światło)."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "entity_id": {
                        "type": "string",
                        "description": "ID encji HA (np. climate.salon, climate.sypialnia, sensor.temperatura_salon, binary_sensor.drzwi_balkonowe, light.kuchnia)",
                    },
                },
                "required": ["entity_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_reminder",
            "description": (
                "Zapisuje przypomnienie proaktywne w bazie Alfreda (na konkretną datę i godzinę, opcjonalnie z miejscem do obliczenia dojazdu). "
                "Używaj, gdy domownik mówi 'przypomnij mi...', 'ustaw przypomnienie...'."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "title": {"type": "string", "description": "Treść przypomnienia po polsku"},
                    "due_at": {
                        "type": "string",
                        "description": "Data i godzina przypomnienia w ISO 8601 (YYYY-MM-DDTHH:MM)",
                    },
                    "location": {"type": "string", "description": "Opcjonalne miejsce / adres"},
                    "details": {"type": "string", "description": "Opcjonalne szczegóły"},
                    "private": {"type": "boolean", "description": "True jeśli przypomnienie dotyczy tylko prywatnego sejfu mówcy"},
                },
                "required": ["title", "due_at"],
            },
        },
    },
]


@dataclass
class HomeAssistantClient:
    """Thin REST client for Home Assistant (`/api/services/...` and `/api/states/...`)."""

    safety: SafetyPolicy
    base_url: str = ""
    token: str = ""
    timeout: int = 10
    dry_run: bool = False
    projector_entity: str = "media_player.projektor"
    balcony_sensor_entity: str = "binary_sensor.drzwi_balkonowe"
    on_house_mode: Callable[[str], None] | None = None
    on_shopping_list: Callable[[str, str, bool], dict[str, Any]] | None = None

    def __post_init__(self) -> None:
        if not self.base_url:
            self.base_url = os.environ.get("HA_URL", "http://127.0.0.1:8123").rstrip("/")
        if not self.token:
            self.token = os.environ.get("HA_TOKEN", "")
        if not self.token:
            self.dry_run = True

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.token}",
            "Content-Type": "application/json",
        }

    def get_state(self, entity_id: str) -> dict[str, Any] | None:
        if self.dry_run:
            return None
        req = urllib.request.Request(
            f"{self.base_url}/api/states/{entity_id}",
            headers=self._headers(),
            method="GET",
        )
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            return dict(json.loads(resp.read().decode("utf-8")))

    def fetch_device_state(self, *, people_home: bool = True) -> DeviceState:
        """Read live projector and balcony door state for sequence guardrails."""
        if self.dry_run:
            return DeviceState(people_home=people_home)
        projector_on = False
        projector_cooling = False
        balcony_open = False
        try:
            proj = self.get_state(self.projector_entity)
            if proj:
                st = str(proj.get("state") or "").lower()
                projector_on = st in ("on", "playing", "paused", "idle")
                projector_cooling = st == "cooling"
        except Exception:
            pass
        try:
            bal = self.get_state(self.balcony_sensor_entity)
            if bal:
                balcony_open = str(bal.get("state") or "").lower() == "on"
        except Exception:
            pass
        return DeviceState(
            projector_on=projector_on,
            projector_cooling=projector_cooling,
            balcony_door_open=balcony_open,
            people_home=people_home,
        )

    def call_service(
        self,
        domain: str,
        service: str,
        entity_id: str,
        data: Mapping[str, Any] | None = None,
        *,
        voice_access: str = "full",
        device_state: DeviceState | None = None,
    ) -> dict[str, Any]:
        """Enforce SafetyPolicy and execute POST /api/services/{domain}/{service}."""
        self.safety.check_ha_call(
            domain,
            service,
            entity_id,
            data,
            voice_access=voice_access,
            device_state=device_state,
        )
        payload = dict(data or {})
        payload["entity_id"] = entity_id

        if self.dry_run:
            return {"status": "dry_run", "domain": domain, "service": service, "payload": payload}

        req = urllib.request.Request(
            f"{self.base_url}/api/services/{domain}/{service}",
            data=json.dumps(payload).encode("utf-8"),
            headers=self._headers(),
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            raw = resp.read().decode("utf-8")
            return {"status": "ok", "http": resp.status, "response": json.loads(raw) if raw else []}

    def as_tool_executor(
        self,
        *,
        voice_access: str = "full",
        device_state_provider: Callable[[], DeviceState] | None = None,
    ) -> Callable[[str, dict[str, Any]], dict[str, Any]]:
        """Return a `tool_executor(tool_name, args)` callable ready for `TurnHandler`."""

        def _execute(tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
            if tool_name in ("ha_mcp_call", "ha_call_service"):
                dom = str(args.get("domain") or "")
                svc = str(args.get("service") or "")
                ent = str(args.get("entity_id") or "")
                data = dict(args.get("data") or {})
                ds = device_state_provider() if device_state_provider else None
                return self.call_service(dom, svc, ent, data, voice_access=voice_access, device_state=ds)
            if tool_name == "ha_get_state":
                ent = str(args.get("entity_id") or "").strip()
                if not ent:
                    return {"entity_id": "", "state": "unavailable"}
                if self.dry_run:
                    return {"entity_id": ent, "state": "dry_run", "attributes": {"friendly_name": ent}}
                st = self.get_state(ent)
                return st or {"entity_id": ent, "state": "unavailable"}
            if tool_name == "set_house_mode":
                mode = str(args.get("mode") or "")
                self.safety.check_house_mode(mode, voice_access=voice_access)
                if self.on_house_mode is not None:
                    self.on_house_mode(mode)
                return {"status": "ok", "mode": mode}
            if tool_name == "update_shopping_list":
                action = str(args.get("action") or "add")
                item = str(args.get("item") or "").strip()
                private = bool(args.get("private", False))
                if self.on_shopping_list is not None:
                    return self.on_shopping_list(action, item, private)
                return {"status": "dry_run" if self.dry_run else "ok", "action": action, "item": item, "private": private}
            raise ValueError(f"Unsupported HA tool: {tool_name}")

        return _execute

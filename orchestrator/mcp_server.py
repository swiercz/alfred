"""Alfred Memory MCP Server (Model Context Protocol — JSON-RPC 2.0 over Streamable HTTP or stdio).

Exposes Alfred's unified memory layers (KG, L3 facts, L2 threads, chat archive, agenda,
Person 360°, and contextual sentiment) as a thin, zero-duplication adapter over the live
`FastMemoryRetriever`, `HotMemoryCache`, `PostgresStore`, and `SentimentEngine`.

Security invariants:
- Server-enforced privacy boundary: external MCP clients NEVER pass `scope` or `allow_vaults`.
  By default (`allow_vaults=False`), ALL personal vaults (`PRIVATE:*`) and `SECRET` facts are
  strictly excluded and only `HOUSEHOLD` knowledge is exposed.
- Optional `read_only=True` blocks write tools (`alfred_remember_fact`).
- Constant-time Bearer token verification (`Authorization: Bearer <token>`) for HTTP transport.
- Rolling audit log of every MCP tool/resource invocation visible in the Admin UI.

Usage:
  # Embedded inside admin-ui: mounted at POST/GET /mcp (https://172.23.0.7:8444/mcp)
  # Standalone stdio MCP server:
  PYTHONDONTWRITEBYTECODE=1 python3 -m orchestrator.mcp_server --stdio
  # Standalone HTTP MCP server:
  PYTHONDONTWRITEBYTECODE=1 python3 -m orchestrator.mcp_server --http --port 8096
"""

from __future__ import annotations

import argparse
import collections
import datetime as dt
import hmac
import json
import logging
import os
import secrets
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Mapping

from .privacy import HouseMode, PrivacyState
from .temporal import resolve_l3_fact_dates

log = logging.getLogger("alfred.mcp")

MCP_PROTOCOL_VERSION = "2025-03-26"
MCP_SERVER_INFO = {"name": "alfred-memory", "version": "1.0.0"}
MCP_CONFIG_REDIS_KEY = "alfred:config:mcp"


def _parse_bool(val: Any, default: bool = False) -> bool:
    if isinstance(val, bool):
        return val
    if val is None or str(val).strip() == "":
        return default
    return str(val).strip().lower() not in ("0", "false", "off", "no", "nie")


def normalize_mcp_config(raw: Mapping[str, Any] | None = None) -> dict[str, Any]:
    src = dict(raw or {})
    enabled = _parse_bool(
        src.get("enabled") if "enabled" in src else os.environ.get("ALFRED_MCP_ENABLED"),
        default=True,
    )
    read_only = _parse_bool(
        src.get("read_only") if "read_only" in src else os.environ.get("ALFRED_MCP_READ_ONLY"),
        default=False,
    )
    allow_vaults = _parse_bool(
        src.get("allow_vaults") if "allow_vaults" in src else os.environ.get("ALFRED_MCP_ALLOW_VAULTS"),
        default=False,
    )
    token = str(src.get("token") if "token" in src else (os.environ.get("ALFRED_MCP_TOKEN") or "")).strip()
    return {
        "enabled": enabled,
        "read_only": read_only,
        "allow_vaults": allow_vaults,
        "token": token,
    }


def generate_mcp_token() -> str:
    return f"alfred_mcp_{secrets.token_urlsafe(24)}"


MCP_TOOLS_SCHEMA: list[dict[str, Any]] = [
    {
        "name": "alfred_search_memory",
        "description": (
            "Hierarchiczne przeszukiwanie pamięci Alfreda (KG → fakty L3 → wątki L2 → opcjonalnie archiwum czatów) "
            "z datami efektywnymi i pełną izolacją sejfów po stronie serwera."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Pytanie lub słowa kluczowe po polsku"},
                "top_k": {"type": "integer", "minimum": 1, "maximum": 20, "default": 8},
                "include_l2": {"type": "boolean", "default": True, "description": "Dołącz dopasowane wątki rozmów L2"},
                "include_chats": {"type": "boolean", "default": False, "description": "Dołącz pasujące wiadomości z czatów"},
                "zone": {"type": "string", "default": "biuro"},
            },
            "required": ["query"],
            "additionalProperties": False,
        },
    },
    {
        "name": "alfred_get_agenda",
        "description": "Pobiera plan dnia i najbliższe terminy: wydarzenia z kalendarzy (+czas dojazdu), przypomnienia proaktywne i aktywne zadania z czatów.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "days": {"type": "integer", "minimum": 1, "maximum": 30, "default": 7},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "alfred_kg_neighbors",
        "description": "Zwraca encję z Grafu Wiedzy (KG), jej aliasy, sąsiedztwo relacji (1 lub 2 skoki) oraz powiązane fakty L3 (opcjonalnie z filtrem zakresu dat).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "entity": {"type": "string", "description": "Nazwa encji lub alias (np. Romek, Marta, przedszkole)"},
                "depth": {"type": "integer", "minimum": 1, "maximum": 2, "default": 1},
                "date_from": {"type": "string", "description": "Opcjonalna data początkowa YYYY-MM-DD"},
                "date_to": {"type": "string", "description": "Opcjonalna data końcowa YYYY-MM-DD"},
            },
            "required": ["entity"],
            "additionalProperties": False,
        },
    },
    {
        "name": "alfred_get_person_360",
        "description": "Zwraca pełną kartę 360° osoby z Katalogu osób: profil, relację, identyfikatory komunikatorów, oś czasu, sąsiedztwo w KG i profil sentymentu.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "person": {"type": "string", "description": "person_id (np. marta) lub imię/nazwisko"},
            },
            "required": ["person"],
            "additionalProperties": False,
        },
    },
    {
        "name": "alfred_search_chats",
        "description": "Przeszukuje zarchiwizowane wiadomości WhatsApp / Messenger / Signal z zachowaniem oryginalnych dat wysłania i serwerowej ochrony sejfów.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "default": ""},
                "platform": {"type": "string", "enum": ["", "whatsapp", "messenger", "signal"], "default": ""},
                "person": {"type": "string", "default": "", "description": "Opcjonalny filtr nadawcy (imię lub person_id)"},
                "date_from": {"type": "string", "default": "", "description": "YYYY-MM-DD"},
                "date_to": {"type": "string", "default": "", "description": "YYYY-MM-DD"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 15},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "alfred_get_sentiment_summary",
        "description": "Zwraca kontekstowe podsumowanie sentymentu rozmów (wątki, indeks nastroju, dominujące emocje i opis) za wybrany okres.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "category": {
                    "type": "string",
                    "enum": ["all", "residents_dm", "home_voice", "group_chats", "other_dm"],
                    "default": "all",
                },
                "days": {"type": "integer", "minimum": 0, "maximum": 365, "default": 30},
                "speaker": {"type": "string", "default": ""},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "alfred_remember_fact",
        "description": (
            "Zapisuje nowy stały fakt w pamięci wspólnej HOUSEHOLD (L3) wraz z wektorem pgvector i datą efektywną. "
            "Zablokowane w trybie Read-Only."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "content": {"type": "string", "description": "Treść faktu do zapamiętania po polsku (min. 5 znaków)"},
                "category": {
                    "type": "string",
                    "enum": ["fact", "preferences", "health", "finance", "home", "events", "people", "work", "routine"],
                    "default": "fact",
                },
                "fact_date": {"type": "string", "description": "Opcjonalna data wydarzenia YYYY-MM-DD"},
                "flags": {
                    "type": "array",
                    "items": {"type": "string", "enum": ["PUBLIC", "RELATIVES", "CARETAKER", "HIDE_FROM_CHILDREN"]},
                    "default": [],
                },
            },
            "required": ["content"],
            "additionalProperties": False,
        },
    },
    {
        "name": "alfred_create_calendar_event",
        "description": (
            "Dodaje nowe wydarzenie do podpiętego kalendarza Google R/W (wspólny HOUSEHOLD, lub prywatny jeśli włączono sejfy). "
            "Zablokowane w trybie Read-Only."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "Tytuł wydarzenia"},
                "start": {"type": "string", "description": "Data i godzina rozpoczęcia ISO 8601 (YYYY-MM-DDTHH:MM lub YYYY-MM-DD)"},
                "end": {"type": "string", "description": "Opcjonalna data/godzina zakończenia ISO 8601"},
                "duration_minutes": {"type": "integer", "minimum": 15, "maximum": 1440, "default": 60},
                "calendar": {"type": "string", "default": "", "description": "Nazwa lub kategoria kalendarza (np. wspolny, prywatny, sluzbowy)"},
                "location": {"type": "string", "default": ""},
                "description": {"type": "string", "default": ""},
                "all_day": {"type": "boolean", "default": False},
            },
            "required": ["title", "start"],
            "additionalProperties": False,
        },
    },
    {
        "name": "alfred_shopping_list",
        "description": "Odczytuje lub aktualizuje dedykowaną listę zakupów Alfreda (akcje: list, add, check, remove).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["list", "add", "check", "remove"], "default": "list"},
                "item": {"type": "string", "default": ""},
                "quantity": {"type": "string", "default": ""},
                "store": {"type": "string", "default": ""},
                "category": {"type": "string", "default": ""},
                "priority": {"type": "string", "enum": ["normal", "urgent"], "default": "normal"},
                "notes": {"type": "string", "default": ""},
                "scope": {"type": "string", "default": "HOUSEHOLD"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "alfred_expenses",
        "description": "Odczytuje podsumowanie, listę wydatków, dokładną analitykę pozycji z paragonów (np. ile sztuk jajek / kg bananów / litrów paliwa w wybranym roku lub okresie) albo dodaje wydatek pojedynczy/powtarzalny (akcje: summary, query_items, list, add, add_recurring, list_recurring).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["summary", "query_items", "list", "add", "add_recurring", "list_recurring"], "default": "summary"},
                "month": {"type": "string", "default": "", "description": "Miesiąc YYYY-MM"},
                "year": {"type": "string", "default": "", "description": "Rok YYYY (np. 2026)"},
                "date_from": {"type": "string", "default": "", "description": "Data od YYYY-MM-DD"},
                "date_to": {"type": "string", "default": "", "description": "Data do YYYY-MM-DD"},
                "period_mode": {"type": "string", "default": "", "description": "Tryb okresu: month | year | range | all"},
                "q": {"type": "string", "default": "", "description": "Zapytanie lub nazwa produktu / sklepu (np. jajka, mleko, Lidl, paliwo)"},
                "title": {"type": "string", "default": ""},
                "amount": {"type": "number"},
                "currency": {"type": "string", "default": "PLN"},
                "category": {"type": "string", "default": ""},
                "merchant": {"type": "string", "default": ""},
                "paid_by": {"type": "string", "default": "", "description": "Płatnik (np. przemek, marta)"},
                "payer_splits": {
                    "type": "array",
                    "description": "Opcjonalny podział na 2+ płatników: [{payer, mode: 'percent'|'amount', pct, amount}]",
                    "items": {"type": "object"},
                },
                "beneficiary": {"type": "string", "default": "", "description": "Dotyczy (np. household, przemek, marta, romek)"},
                "cadence": {"type": "string", "enum": ["daily", "weekly", "monthly", "quarterly", "yearly"], "default": "monthly"},
                "day_of_month": {"type": "integer"},
                "scope": {"type": "string", "default": "HOUSEHOLD"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "alfred_memory_stats",
        "description": "Zwraca aktualne statystyki pamięci Alfreda (L1, L2, L3, Graf Wiedzy, archiwum czatów i stan kolejek).",
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "alfred_pantry_forecast",
        "description": "Zwraca prognozę zużycia produktów w spiżarni (kiedy co się skończy na podstawie paragonów i wyjazdów z kalendarza).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "only_tracked": {"type": "boolean", "default": True},
                "limit": {"type": "integer", "minimum": 1, "maximum": 200, "default": 40},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "alfred_agents_status",
        "description": "Zwraca stan wszystkich asynchronicznych agentów domenowych Alfreda, ostatnie zdarzenia Event Bus i oczekujące propozycje.",
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "alfred_run_agent",
        "description": "Uruchamia natychmiast wskazanego agenta domenowego (calendar, home_ops, pantry_shopping, finance, comms, sentiment, memory_curator). Zablokowane w trybie Read-Only.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "agent_name": {
                    "type": "string",
                    "enum": ["calendar", "home_ops", "pantry_shopping", "finance", "comms", "sentiment", "memory_curator"],
                },
            },
            "required": ["agent_name"],
            "additionalProperties": False,
        },
    },
]

MCP_RESOURCES_SCHEMA: list[dict[str, Any]] = [
    {
        "uri": "alfred://memory/stats",
        "name": "Alfred Memory Stats",
        "description": "Statystyki warstw L1, L2, L3, Grafu Wiedzy i archiwum czatów.",
        "mimeType": "application/json",
    },
    {
        "uri": "alfred://agenda/today",
        "name": "Alfred Today Agenda",
        "description": "Dzisiejsze i nadchodzące wydarzenia (7 dni), przypomnienia oraz zadania z czatów.",
        "mimeType": "application/json",
    },
    {
        "uri": "alfred://persons/directory",
        "name": "Alfred Persons Directory",
        "description": "Katalog osób Alfreda (imiona, relacje, zmapowane kanały).",
        "mimeType": "application/json",
    },
    {
        "uri": "alfred://sentiment/overview",
        "name": "Alfred Sentiment Overview (30d)",
        "description": "Zbiorczy opisowy wynik analizy sentymentu rozmów z ostatnich 30 dni.",
        "mimeType": "application/json",
    },
    {
        "uri": "alfred://shopping/list",
        "name": "Alfred Shopping List",
        "description": "Aktualna otwarta lista zakupów domowych (z ilościami, sklepami i priorytetami).",
        "mimeType": "application/json",
    },
    {
        "uri": "alfred://expenses/summary",
        "name": "Alfred Expenses Summary",
        "description": "Podsumowanie wydatków bieżącego miesiąca, płatników, rozliczenia 50/50 i rachunków stałych.",
        "mimeType": "application/json",
    },
]


class AlfredMemoryMCPServer:
    """JSON-RPC 2.0 Model Context Protocol server wrapping Alfred's live memory context."""

    def __init__(
        self,
        ctx: Any,
        *,
        config_provider: Callable[[], Mapping[str, Any]] | None = None,
    ) -> None:
        self.ctx = ctx
        self._config_provider = config_provider
        self._lock = threading.Lock()
        self._audit: collections.deque[dict[str, Any]] = collections.deque(maxlen=60)
        self._call_count = 0

    def get_config(self) -> dict[str, Any]:
        if self._config_provider is not None:
            try:
                return normalize_mcp_config(self._config_provider())
            except Exception:
                pass
        return normalize_mcp_config(None)

    def check_auth(self, headers: Mapping[str, str]) -> tuple[bool, str]:
        cfg = self.get_config()
        if not cfg["enabled"]:
            return False, "Serwer MCP pamięci jest wyłączony w konfiguracji Alfreda"
        expected = cfg["token"]
        if not expected:
            return True, "open_vpn"
        auth = ""
        for k, v in headers.items():
            kl = k.lower()
            if kl == "authorization" and str(v).strip().lower().startswith("bearer "):
                auth = str(v).strip()[7:].strip()
                break
            if kl == "x-alfred-mcp-token":
                auth = str(v).strip()
                break
        if not auth or not hmac.compare_digest(auth, expected):
            return False, "Nieprawidłowy lub brakujący token Bearer MCP (Authorization: Bearer <ALFRED_MCP_TOKEN>)"
        return True, "token_ok"

    def audit_log(self, *, limit: int = 30) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._audit)[: max(1, min(60, int(limit)))]

    def status_summary(self) -> dict[str, Any]:
        cfg = self.get_config()
        with self._lock:
            calls_total = self._call_count
            recent = list(self._audit)[:15]
        return {
            "protocol_version": MCP_PROTOCOL_VERSION,
            "server_info": dict(MCP_SERVER_INFO),
            "enabled": cfg["enabled"],
            "read_only": cfg["read_only"],
            "allow_vaults": cfg["allow_vaults"],
            "token_configured": bool(cfg["token"]),
            "tools_count": len(MCP_TOOLS_SCHEMA),
            "resources_count": len(MCP_RESOURCES_SCHEMA),
            "tools": [{"name": t["name"], "description": t["description"]} for t in MCP_TOOLS_SCHEMA],
            "resources": list(MCP_RESOURCES_SCHEMA),
            "calls_total": calls_total,
            "recent_calls": recent,
        }

    def _record_audit(self, *, method: str, target: str, ok: bool, elapsed_ms: float, client: str = "", note: str = "") -> None:
        entry = {
            "ts": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
            "method": method,
            "target": target,
            "ok": ok,
            "elapsed_ms": round(float(elapsed_ms), 1),
            "client": (client or "mcp-client")[:64],
            "note": (note or "")[:160],
        }
        with self._lock:
            self._call_count += 1
            self._audit.appendleft(entry)

    def _effective_allow_vaults(self) -> bool:
        cfg = self.get_config()
        return bool(cfg["allow_vaults"] and getattr(self.ctx, "debug_mode", False))

    # ------------------------------------------------------------------
    # Tool implementations (zero SQL/logic duplication — reuses ctx!)
    # ------------------------------------------------------------------

    def _tool_search_memory(self, args: Mapping[str, Any]) -> dict[str, Any]:
        q = str(args.get("query") or "").strip()
        if not q:
            raise ValueError("Parametr `query` nie może być pusty")
        top_k = max(1, min(20, int(args.get("top_k") or 8)))
        inc_l2 = bool(args.get("include_l2", True))
        inc_chats = bool(args.get("include_chats", False))
        zone = str(args.get("zone") or "biuro").strip() or "biuro"
        allow_v = self._effective_allow_vaults()

        privacy = PrivacyState(
            mode=HouseMode.SOLO_PRZEMEK if allow_v else HouseMode.FAMILY,
            present_ids=frozenset({"przemek"} if allow_v else {"przemek", "marta"}),
            children_present=False,
            remote_audience=False,
            private_mode=False,
        )
        channel = "private" if allow_v else "public"
        retriever = getattr(self.ctx, "retriever", None)
        if retriever is not None:
            bundle = retriever.retrieve(
                question=q,
                requester_id="przemek",
                zone=zone,
                channel=channel,
                privacy=privacy,
                cloud_available=False,
                person_registry=getattr(getattr(self.ctx, "hps", None), "registry", None),
                calendar=getattr(getattr(self.ctx, "proactive_monitor", None), "calendar", None),
            )
            facts_out = [
                {
                    "fact_id": f.fact_id,
                    "scope": f.scope,
                    "category": f.category,
                    "content": f.content,
                    "owner_id": getattr(f, "owner_id", ""),
                    "source_date": (
                        f.source_date.isoformat()
                        if hasattr(getattr(f, "source_date", None), "isoformat")
                        else getattr(f, "source_date", None)
                    ),
                }
                for f in (bundle.eff_allowed_l3 or [])[:top_k]
            ]
            kg_out = [
                {
                    "subject": r.get("subject") or r.get("subject_name"),
                    "predicate": r.get("predicate"),
                    "object": r.get("object") or r.get("object_name"),
                    "scope": r.get("scope"),
                }
                for r in (bundle.kg_relations or [])[:15]
            ]
            l2_out = (
                [
                    {
                        "session_id": x.get("session_id"),
                        "zone": x.get("zone"),
                        "topic": x.get("topic") or x.get("active_topic"),
                        "summary": str(x.get("summary") or x.get("rolling_summary") or "")[:400],
                        "updated_at": str(x.get("updated_at") or ""),
                    }
                    for x in (bundle.historical_l2 or [])[:6]
                ]
                if inc_l2
                else []
            )
            chats_out = (
                [
                    {
                        "msg_id": m.get("msg_id"),
                        "platform": m.get("platform"),
                        "chat_name": m.get("chat_name"),
                        "sender_name": m.get("sender_name"),
                        "sent_at": str(m.get("sent_at") or ""),
                        "content": str(m.get("content") or "")[:300],
                    }
                    for m in (bundle.chat_messages or [])[:10]
                ]
                if inc_chats
                else []
            )
            domain_out = [
                {
                    "kind": d.get("kind"),
                    "scope": d.get("scope"),
                    "content": str(d.get("text") or d.get("content") or "")[:1200],
                }
                for d in (getattr(bundle, "domain_context", None) or [])[:4]
            ]
            recent_l1_out = [
                {
                    "ts": str(r.get("ts") or ""),
                    "zone": r.get("zone"),
                    "speaker": r.get("speaker"),
                    "text": str(r.get("text") or "")[:300],
                }
                for r in (getattr(bundle, "recent_l1", None) or [])[:10]
            ]
            return {
                "query": q,
                "vaults_included": allow_v,
                "max_tier_reached": bundle.max_tier_reached,
                "timings_ms": bundle.timings_ms,
                "kg_relations": kg_out,
                "l3_facts": facts_out,
                "l2_threads": l2_out,
                "chat_messages": chats_out,
                "domain_context": domain_out,
                "recent_l1": recent_l1_out,
            }

        # Minimal fallback if retriever is not attached (e.g. unit test mock)
        return {
            "query": q,
            "vaults_included": allow_v,
            "kg_relations": [],
            "l3_facts": [],
            "l2_threads": [],
            "chat_messages": [],
            "domain_context": [],
            "recent_l1": [],
        }

    def _tool_get_agenda(self, args: Mapping[str, Any]) -> dict[str, Any]:
        days = max(1, min(30, int(args.get("days") or 7)))
        allow_v = self._effective_allow_vaults()
        if hasattr(self.ctx, "proactive_overview"):
            try:
                ov = self.ctx.proactive_overview(days=days, include_vaults=allow_v, include_notifications=False)
            except TypeError:
                ov = self.ctx.proactive_overview(days=days)
            return {
                "days": days,
                "vaults_included": allow_v,
                "house_mode": (ov.get("policy") or {}).get("house_mode"),
                "upcoming": ov.get("upcoming") or [],
                "digests": ov.get("action_digests") or ov.get("digests") or [],
                "urgent_shopping": ov.get("urgent_shopping") or [],
                "due_recurring": ov.get("due_recurring") or [],
            }
        return {"days": days, "vaults_included": allow_v, "upcoming": [], "digests": [], "urgent_shopping": [], "due_recurring": []}

    def _tool_kg_neighbors(self, args: Mapping[str, Any]) -> dict[str, Any]:
        entity = str(args.get("entity") or "").strip()
        if not entity:
            raise ValueError("Parametr `entity` jest wymagany")
        depth = 2 if int(args.get("depth") or 1) >= 2 else 1
        date_from = str(args.get("date_from") or "").strip()[:10]
        date_to = str(args.get("date_to") or "").strip()[:10]
        allow_v = self._effective_allow_vaults()
        g = None
        if hasattr(self.ctx.pg, "admin_kg_list"):
            g = self.ctx.pg.admin_kg_list(query="", kind="", limit=500, include_vaults=allow_v)
        elif hasattr(self.ctx.pg, "admin_kg_graph"):
            g = self.ctx.pg.admin_kg_graph(include_vaults=allow_v, limit=500)
        if not isinstance(g, dict):
            return {"entity": entity, "found": False, "nodes": [], "relations": [], "linked_facts": []}
        nodes = list(g.get("entities") or g.get("nodes") or [])
        edges = list(g.get("relations") or g.get("edges") or [])
        q_low = entity.lower()

        seed = None
        for n in nodes:
            if str(n.get("name") or "").lower() == q_low:
                seed = n
                break
        if seed is None:
            for n in nodes:
                al = [str(a).lower() for a in (n.get("aliases") or [])]
                if q_low in str(n.get("name") or "").lower() or any(q_low in a for a in al):
                    seed = n
                    break
        if seed is None:
            return {"entity": entity, "found": False, "nodes": [], "relations": [], "linked_facts": []}

        # Optional date filter on edges
        if date_from or date_to:
            filt_edges = []
            for e in edges:
                cd = str(e.get("created_at") or "")[:10]
                if date_from and cd and cd < date_from:
                    continue
                if date_to and cd and cd > date_to:
                    continue
                filt_edges.append(e)
            edges = filt_edges

        seed_name = str(seed.get("name") or "")
        frontier = {seed_name}
        visited = {seed_name}
        kept_edges: list[dict[str, Any]] = []
        seen_edge_ids: set[Any] = set()
        for _hop in range(depth):
            next_frontier: set[str] = set()
            for e in edges:
                s = str(e.get("subject_name") or e.get("source") or "")
                o = str(e.get("object_name") or e.get("target") or "")
                eid = e.get("relation_id") or (s, e.get("predicate"), o)
                if s in frontier or o in frontier:
                    if eid not in seen_edge_ids:
                        seen_edge_ids.add(eid)
                        kept_edges.append(e)
                    if s not in visited:
                        visited.add(s)
                        next_frontier.add(s)
                    if o not in visited:
                        visited.add(o)
                        next_frontier.add(o)
            frontier = next_frontier
            if not frontier:
                break

        kept_nodes = [n for n in nodes if str(n.get("name") or "") in visited]
        linked_facts: list[dict[str, Any]] = []
        if hasattr(self.ctx.pg, "admin_kg_node_context") and seed_name:
            try:
                nc = self.ctx.pg.admin_kg_node_context(name=seed_name, include_vaults=allow_v, limit=12) or {}
                linked_facts = list(nc.get("l3_facts") or [])
            except Exception:
                pass
        elif hasattr(self.ctx.pg, "admin_kg_entity_facts") and seed.get("entity_id"):
            try:
                linked_facts = list(
                    self.ctx.pg.admin_kg_entity_facts(int(seed["entity_id"]), include_vaults=allow_v, limit=12) or []
                )
            except Exception:
                pass
        return {
            "entity": seed_name,
            "found": True,
            "depth": depth,
            "seed": seed,
            "nodes_count": len(kept_nodes),
            "relations_count": len(kept_edges),
            "nodes": kept_nodes[:60],
            "relations": kept_edges[:80],
            "linked_facts": linked_facts,
        }

    def _tool_person_360(self, args: Mapping[str, Any]) -> dict[str, Any]:
        person_q = str(args.get("person") or "").strip()
        if not person_q:
            raise ValueError("Parametr `person` jest wymagany")
        if hasattr(self.ctx, "ext") and hasattr(self.ctx.ext, "get_person_360"):
            return self.ctx.ext.get_person_360(person_q, include_vaults=self._effective_allow_vaults())
        return {"found": False, "person": person_q}

    def _tool_search_chats(self, args: Mapping[str, Any]) -> dict[str, Any]:
        q = str(args.get("query") or "").strip()
        plat = str(args.get("platform") or "").strip().lower()
        person = str(args.get("person") or "").strip()
        df = str(args.get("date_from") or "").strip()[:10]
        dt_s = str(args.get("date_to") or "").strip()[:10]
        lim = max(1, min(50, int(args.get("limit") or 15)))
        allow_v = self._effective_allow_vaults()
        if not hasattr(self.ctx.pg, "_tx"):
            return {"count": 0, "messages": [], "vaults_included": allow_v}
        clauses = ["TRUE"]
        params: list[Any] = []
        if not allow_v:
            clauses.append("scope = 'HOUSEHOLD'")
        if plat in ("whatsapp", "messenger", "signal"):
            clauses.append("platform = %s")
            params.append(plat)
        if person:
            like_p = f"%{person}%"
            clauses.append("(LOWER(COALESCE(sender_person_id, '')) = LOWER(%s) OR sender_name ILIKE %s)")
            params.extend([person, like_p])
        if df:
            clauses.append("sent_at::date >= %s")
            params.append(dt.date.fromisoformat(df))
        if dt_s:
            clauses.append("sent_at::date <= %s")
            params.append(dt.date.fromisoformat(dt_s))
        if q:
            like_q = f"%{q}%"
            clauses.append("(content ILIKE %s OR chat_name ILIKE %s)")
            params.extend([like_q, like_q])
        with self.ctx.pg._tx() as cur:
            cur.execute(
                f"""
                SELECT msg_id, platform, chat_name, sender_name, sender_person_id, scope, kind, content, sent_at
                FROM messages_archive
                WHERE {' AND '.join(clauses)}
                ORDER BY sent_at DESC
                LIMIT %s
                """,
                tuple(params) + (lim,),
            )
            rows = [
                {
                    "msg_id": int(r[0]),
                    "platform": r[1],
                    "chat_name": r[2],
                    "sender_name": r[3],
                    "sender_person_id": r[4],
                    "scope": r[5],
                    "kind": r[6],
                    "content": str(r[7] or "")[:360],
                    "sent_at": r[8].isoformat() if r[8] else None,
                }
                for r in cur.fetchall()
            ]
        return {"count": len(rows), "vaults_included": allow_v, "messages": rows}

    def _tool_sentiment_summary(self, args: Mapping[str, Any]) -> dict[str, Any]:
        cat = str(args.get("category") or "all").strip().lower()
        days = max(0, min(365, int(args.get("days") if args.get("days") is not None else 30)))
        speaker = str(args.get("speaker") or "").strip()
        allow_v = self._effective_allow_vaults()
        if not allow_v and cat == "other_dm":
            cat = "all"

        # Query PostgreSQL directly with server-enforced `include_vaults=allow_v` so Admin debug_mode
        # can NEVER leak private vaults when MCP allow_vaults=False!
        if hasattr(self.ctx, "pg") and hasattr(self.ctx.pg, "query_sentiment_overview"):
            from .sentiment import build_descriptive_summary  # noqa: PLC0415

            ov = self.ctx.pg.query_sentiment_overview(
                category=cat,
                days=days,
                speaker=speaker,
                view="threads",
                include_vaults=allow_v,
                limit=15,
                include_both_views=False,
                include_samples=False,
                include_meta=False,
            )
            desc = build_descriptive_summary(
                category=ov["filters"]["category"],
                days=ov["filters"]["days"],
                summary=ov["summary"],
                by_category=ov["by_category"],
                by_speaker=ov["by_speaker"],
                by_chat=ov["by_chat"],
                timeline=ov["timeline"],
                speaker_filter_label=speaker,
            )
            return {
                "filters": ov.get("filters"),
                "summary": ov.get("summary"),
                "descriptive_summary": desc,
                "by_category": ov.get("by_category"),
                "by_speaker": (ov.get("by_speaker") or [])[:10],
                "vaults_included": allow_v,
            }

        if hasattr(self.ctx, "get_sentiment_overview"):
            ov = self.ctx.get_sentiment_overview(category=cat, days=days, speaker=speaker, view="threads", limit=15)
            return {
                "filters": ov.get("filters"),
                "summary": ov.get("summary"),
                "descriptive_summary": ov.get("descriptive_summary"),
                "by_category": ov.get("by_category"),
                "by_speaker": (ov.get("by_speaker") or [])[:10],
                "vaults_included": allow_v,
            }
        return {"summary": {}, "descriptive_summary": {}, "vaults_included": allow_v}

    def _tool_remember_fact(self, args: Mapping[str, Any]) -> dict[str, Any]:
        cfg = self.get_config()
        if cfg["read_only"]:
            raise PermissionError("Serwer MCP działa w trybie Read-Only — zapisywanie nowych faktów jest zablokowane")
        content = str(args.get("content") or "").strip()
        if len(content) < 5:
            raise ValueError("Treść faktu musi mieć co najmniej 5 znaków")
        category = str(args.get("category") or "fact").strip().lower()
        fact_date = str(args.get("fact_date") or "").strip() or None
        raw_flags = [
            str(f).strip().upper()
            for f in (args.get("flags") or [])
            if str(f).strip().upper() in ("PUBLIC", "RELATIVES", "CARETAKER", "HIDE_FROM_CHILDREN")
        ]
        # Hard server invariant: MCP writes ONLY to HOUSEHOLD (never PRIVATE:* / SECRET)
        if hasattr(self.ctx, "ext") and hasattr(self.ctx.ext, "create_permanent_l3_fact"):
            res = self.ctx.ext.create_permanent_l3_fact(
                content=content,
                category=category,
                scope="HOUSEHOLD",
                owner_id="przemek",
                flags=raw_flags,
                source="mcp_client",
                fact_date=fact_date,
            )
            return {"ok": True, "scope": "HOUSEHOLD", **res}
        eff_date, date_src, _ = resolve_l3_fact_dates(content=content, manual_fact_date=fact_date)
        return {"ok": True, "scope": "HOUSEHOLD", "content": content, "fact_date": eff_date.isoformat() if eff_date else None, "fact_date_source": date_src}

    def _tool_create_calendar_event(self, args: Mapping[str, Any]) -> dict[str, Any]:
        cfg = self.get_config()
        if cfg["read_only"]:
            raise PermissionError("Serwer MCP działa w trybie Read-Only — tworzenie wydarzeń kalendarza jest zablokowane")
        cal = getattr(getattr(self.ctx, "proactive_monitor", None), "calendar", None)
        if cal is None or not hasattr(cal, "create_event"):
            raise RuntimeError("Brak skonfigurowanego połączenia z kalendarzem Google")
        allow_v = self._effective_allow_vaults()
        scopes = ("HOUSEHOLD", "PRIVATE:przemek", "PRIVATE:marta") if allow_v else ("HOUSEHOLD",)
        created = cal.create_event(
            title=str(args.get("title") or "").strip(),
            start=str(args.get("start") or "").strip(),
            end=str(args.get("end") or "").strip() or None,
            duration_minutes=int(args.get("duration_minutes") or 60),
            location=str(args.get("location") or "").strip(),
            description=str(args.get("description") or "").strip(),
            all_day=bool(args.get("all_day", False)),
            target_calendar=str(args.get("calendar") or "").strip(),
            requester_id="przemek",
            allowed_scopes=scopes,
        )
        if getattr(self.ctx, "hot_cache", None) is not None and hasattr(self.ctx.hot_cache, "invalidate_agenda"):
            try:
                self.ctx.hot_cache.invalidate_agenda()
            except Exception:
                pass
        return created

    def _tool_shopping_list(self, args: Mapping[str, Any]) -> dict[str, Any]:
        from .household_ledger import ShoppingListManager  # noqa: PLC0415

        act = str(args.get("action") or "list").strip().lower()
        allow_v = self._effective_allow_vaults()
        mgr = ShoppingListManager(self.ctx.pg)
        if act == "list":
            return mgr.list_items(
                status="open",
                store=str(args.get("store") or ""),
                category=str(args.get("category") or ""),
                include_vaults=allow_v,
            )
        cfg = self.get_config()
        if cfg.get("read_only"):
            raise PermissionError("Serwer MCP działa w trybie Read-Only — zapis do listy zakupów zablokowany")
        sc = str(args.get("scope") or "HOUSEHOLD")
        if sc.startswith("PRIVATE:") and not allow_v:
            raise PermissionError("Brak dostępu MCP do prywatnego sejfu")
        if act == "add":
            return mgr.add_item(
                str(args.get("item") or ""),
                quantity=str(args.get("quantity") or ""),
                store=str(args.get("store") or ""),
                category=str(args.get("category") or ""),
                priority=str(args.get("priority") or "normal"),
                note=str(args.get("notes") or ""),
                scope=sc,
                source="mcp",
            )
        scopes = ["HOUSEHOLD", "PRIVATE:przemek", "PRIVATE:marta"] if allow_v else ["HOUSEHOLD"]
        return mgr.mark_by_name(str(args.get("item") or ""), action=("done" if act == "check" else "remove"), allowed_scopes=scopes)

    def _tool_expenses(self, args: Mapping[str, Any]) -> dict[str, Any]:
        from .household_ledger import ExpenseManager  # noqa: PLC0415

        act = str(args.get("action") or "summary").strip().lower()
        allow_v = self._effective_allow_vaults()
        mgr = ExpenseManager(self.ctx.pg)
        if act == "summary":
            return mgr.get_analytics(
                month=str(args.get("month") or ""),
                year=str(args.get("year") or ""),
                date_from=str(args.get("date_from") or ""),
                date_to=str(args.get("date_to") or ""),
                period_mode=str(args.get("period_mode") or ""),
                include_vaults=allow_v,
            )
        if act == "query_items":
            return mgr.query_purchase_items(
                query=str(args.get("q") or args.get("merchant") or ""),
                period_mode=str(args.get("period_mode") or ""),
                month=str(args.get("month") or ""),
                year=str(args.get("year") or ""),
                date_from=str(args.get("date_from") or ""),
                date_to=str(args.get("date_to") or ""),
                include_vaults=allow_v,
            )
        if act == "list":
            return {
                "items": mgr.list_expenses(
                    month=str(args.get("month") or ""),
                    year=str(args.get("year") or ""),
                    date_from=str(args.get("date_from") or ""),
                    date_to=str(args.get("date_to") or ""),
                    category=str(args.get("category") or ""),
                    paid_by=str(args.get("paid_by") or ""),
                    beneficiary=str(args.get("beneficiary") or ""),
                    q=str(args.get("q") or ""),
                    include_vaults=allow_v,
                    limit=100,
                )
            }
        if act == "list_recurring":
            return {"items": mgr.list_recurring(include_vaults=allow_v)}
        cfg = self.get_config()
        if cfg.get("read_only"):
            raise PermissionError("Serwer MCP działa w trybie Read-Only — zapis wydatków zablokowany")
        sc = str(args.get("scope") or "HOUSEHOLD")
        if sc.startswith("PRIVATE:") and not allow_v:
            raise PermissionError("Brak dostępu MCP do prywatnego sejfu")
        if act == "add_recurring":
            return mgr.add_recurring(
                title=str(args.get("title") or ""),
                amount=args.get("amount"),
                currency=str(args.get("currency") or "PLN"),
                category=str(args.get("category") or ""),
                merchant=str(args.get("merchant") or ""),
                paid_by=str(args.get("paid_by") or ""),
                payer_splits=args.get("payer_splits"),
                beneficiary=str(args.get("beneficiary") or ""),
                cadence=str(args.get("cadence") or "monthly"),
                day_of_month=args.get("day_of_month"),
                scope=sc,
            )
        return mgr.add_expense(
            title=str(args.get("title") or ""),
            amount=args.get("amount"),
            currency=str(args.get("currency") or "PLN"),
            category=str(args.get("category") or ""),
            merchant=str(args.get("merchant") or ""),
            paid_by=str(args.get("paid_by") or ""),
            payer_splits=args.get("payer_splits"),
            beneficiary=str(args.get("beneficiary") or ""),
            scope=sc,
            source="mcp",
        )

    def _tool_memory_stats(self, _args: Mapping[str, Any]) -> dict[str, Any]:
        allow_v = self._effective_allow_vaults()
        if hasattr(self.ctx, "pg") and hasattr(self.ctx.pg, "admin_memory_stats"):
            return self.ctx.pg.admin_memory_stats(include_vaults=allow_v)
        if hasattr(self.ctx, "memory_stats"):
            return self.ctx.memory_stats()
        return {}

    def _tool_pantry_forecast(self, args: Mapping[str, Any]) -> dict[str, Any]:
        allow_v = self._effective_allow_vaults()
        from .pantry_agent import PantryForecaster  # noqa: PLC0415

        only_tr = bool(args.get("only_tracked", True))
        lim = max(1, min(200, int(args.get("limit") or 40)))
        prods = PantryForecaster(self.ctx.pg).list_products(include_vaults=allow_v, only_tracked=only_tr, limit=lim)
        pf = {}
        if hasattr(self.ctx, "ext") and hasattr(self.ctx.ext, "get_agents_overview"):
            try:
                pf = (self.ctx.ext._domain_agents_coordinator().get_presence_forecast() or {})
            except Exception:
                pf = {}
        return {"count": len(prods), "products": prods, "presence_forecast": pf}

    def _tool_agents_status(self, _args: Mapping[str, Any]) -> dict[str, Any]:
        allow_v = self._effective_allow_vaults()
        if hasattr(self.ctx, "ext") and hasattr(self.ctx.ext, "_domain_agents_coordinator"):
            return self.ctx.ext._domain_agents_coordinator().get_overview(include_vaults=allow_v)
        from .domain_agents import DomainAgentCoordinator  # noqa: PLC0415

        return DomainAgentCoordinator(self.ctx.pg).get_overview(include_vaults=allow_v)

    def _tool_run_agent(self, args: Mapping[str, Any]) -> dict[str, Any]:
        cfg = self.get_config()
        if cfg.get("read_only"):
            raise PermissionError("Serwer MCP działa w trybie Read-Only — uruchamianie agentów zablokowane")
        aname = str(args.get("agent_name") or "").strip()
        if hasattr(self.ctx, "ext") and hasattr(self.ctx.ext, "run_domain_agent"):
            return self.ctx.ext.run_domain_agent(aname, force=True)
        from .domain_agents import DomainAgentCoordinator  # noqa: PLC0415

        return DomainAgentCoordinator(self.ctx.pg).run_agent(aname, trigger_type="manual", force=True)

    def call_tool(self, name: str, arguments: Mapping[str, Any] | None = None, *, client: str = "") -> dict[str, Any]:
        t0 = time.monotonic()
        args = dict(arguments or {})
        handlers: dict[str, Callable[[Mapping[str, Any]], dict[str, Any]]] = {
            "alfred_search_memory": self._tool_search_memory,
            "alfred_get_agenda": self._tool_get_agenda,
            "alfred_kg_neighbors": self._tool_kg_neighbors,
            "alfred_get_person_360": self._tool_person_360,
            "alfred_search_chats": self._tool_search_chats,
            "alfred_get_sentiment_summary": self._tool_sentiment_summary,
            "alfred_remember_fact": self._tool_remember_fact,
            "alfred_create_calendar_event": self._tool_create_calendar_event,
            "alfred_shopping_list": self._tool_shopping_list,
            "alfred_expenses": self._tool_expenses,
            "alfred_memory_stats": self._tool_memory_stats,
            "alfred_pantry_forecast": self._tool_pantry_forecast,
            "alfred_agents_status": self._tool_agents_status,
            "alfred_run_agent": self._tool_run_agent,
        }
        fn = handlers.get(name)
        if fn is None:
            self._record_audit(method="tools/call", target=name, ok=False, elapsed_ms=0.0, client=client, note="unknown tool")
            raise KeyError(f"Nieznane narzędzie MCP: {name!r}")
        try:
            payload = fn(args)
            el = (time.monotonic() - t0) * 1000.0
            self._record_audit(method="tools/call", target=name, ok=True, elapsed_ms=el, client=client, note=str(args)[:120])
            return {
                "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False, indent=2)}],
                "structuredContent": payload,
                "isError": False,
            }
        except Exception as exc:
            el = (time.monotonic() - t0) * 1000.0
            self._record_audit(method="tools/call", target=name, ok=False, elapsed_ms=el, client=client, note=str(exc))
            return {
                "content": [{"type": "text", "text": json.dumps({"error": str(exc)}, ensure_ascii=False)}],
                "isError": True,
            }

    def read_resource(self, uri: str, *, client: str = "") -> dict[str, Any]:
        t0 = time.monotonic()
        u = (uri or "").strip()
        try:
            if u == "alfred://memory/stats":
                data = self._tool_memory_stats({})
            elif u == "alfred://agenda/today":
                data = self._tool_get_agenda({"days": 7})
            elif u == "alfred://persons/directory":
                data = self.ctx.list_persons_overview() if hasattr(self.ctx, "list_persons_overview") else {"persons": []}
            elif u == "alfred://sentiment/overview":
                data = self._tool_sentiment_summary({"category": "all", "days": 30})
            elif u == "alfred://shopping/list":
                data = self._tool_shopping_list({"action": "list"})
            elif u == "alfred://expenses/summary":
                data = self._tool_expenses({"action": "summary"})
            else:
                raise KeyError(f"Nieznany zasób MCP: {u!r}")
            el = (time.monotonic() - t0) * 1000.0
            self._record_audit(method="resources/read", target=u, ok=True, elapsed_ms=el, client=client)
            return {
                "contents": [
                    {
                        "uri": u,
                        "mimeType": "application/json",
                        "text": json.dumps(data, ensure_ascii=False, indent=2),
                    }
                ]
            }
        except Exception as exc:
            el = (time.monotonic() - t0) * 1000.0
            self._record_audit(method="resources/read", target=u, ok=False, elapsed_ms=el, client=client, note=str(exc))
            raise

    def handle_jsonrpc(self, msg: Any, *, client: str = "") -> dict[str, Any] | None:
        """Process a single JSON-RPC 2.0 MCP message. Returns None for notifications without an id."""
        if not isinstance(msg, Mapping):
            return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}}
        req_id = msg.get("id")
        method = str(msg.get("method") or "").strip()
        params = msg.get("params") if isinstance(msg.get("params"), Mapping) else {}

        # Notifications have no id and require no JSON-RPC response
        if method.startswith("notifications/") and req_id is None:
            return None

        try:
            if method == "initialize":
                res: Any = {
                    "protocolVersion": MCP_PROTOCOL_VERSION,
                    "serverInfo": dict(MCP_SERVER_INFO),
                    "capabilities": {
                        "tools": {"listChanged": False},
                        "resources": {"subscribe": False, "listChanged": False},
                    },
                    "instructions": (
                        "Alfred Memory MCP — 100% lokalna pamięć domowa (KG, L3, L2, kalendarze, czaty, sentyment). "
                        "Sejfy osobiste PRIVATE:* są twardo chronione po stronie serwera."
                    ),
                }
            elif method == "ping":
                res = {}
            elif method == "tools/list":
                cfg = self.get_config()
                _write_only_tools = {"alfred_remember_fact", "alfred_create_calendar_event", "alfred_run_agent"}
                tools = [
                    t for t in MCP_TOOLS_SCHEMA if not (cfg["read_only"] and t["name"] in _write_only_tools)
                ]
                res = {"tools": tools}
            elif method == "tools/call":
                tname = str(params.get("name") or "").strip()
                targs = params.get("arguments") if isinstance(params.get("arguments"), Mapping) else {}
                res = self.call_tool(tname, targs, client=client)
            elif method == "resources/list":
                res = {"resources": list(MCP_RESOURCES_SCHEMA)}
            elif method == "resources/read":
                res = self.read_resource(str(params.get("uri") or ""), client=client)
            else:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32601, "message": f"Method not found: {method}"},
                }
            return {"jsonrpc": "2.0", "id": req_id, "result": res}
        except KeyError as exc:
            return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32602, "message": str(exc)}}
        except Exception as exc:
            log.warning("MCP JSON-RPC error on %s: %s", method, exc)
            return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32000, "message": str(exc)}}


def _run_stdio(server: AlfredMemoryMCPServer) -> None:
    """Run MCP server over stdin/stdout (newline-delimited JSON-RPC 2.0)."""
    for line in sys.stdin:
        s = line.strip()
        if not s:
            continue
        try:
            msg = json.loads(s)
        except json.JSONDecodeError:
            resp = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}
        else:
            resp = server.handle_jsonrpc(msg, client="stdio")
        if resp is not None:
            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()


def _run_http(server: AlfredMemoryMCPServer, host: str, port: int) -> None:
    """Run standalone Streamable HTTP MCP server (`POST /mcp`, `GET /mcp`)."""

    class _Handler(BaseHTTPRequestHandler):
        def _send(self, obj: Any, status: int = 200) -> None:
            raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            ok, reason = server.check_auth(dict(self.headers.items()))
            if not ok:
                self._send({"error": reason}, status=401)
                return
            self._send(server.status_summary())

        def do_POST(self) -> None:
            ok, reason = server.check_auth(dict(self.headers.items()))
            if not ok:
                self._send({"jsonrpc": "2.0", "id": None, "error": {"code": -32001, "message": reason}}, status=401)
                return
            length = int(self.headers.get("Content-Length") or "0")
            raw = self.rfile.read(min(length, 2 * 1024 * 1024)) if length > 0 else b"{}"
            try:
                body = json.loads(raw.decode("utf-8"))
            except json.JSONDecodeError:
                self._send({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}, status=400)
                return
            client = str(self.headers.get("User-Agent") or self.client_address[0])
            if isinstance(body, list):
                resps = [r for item in body if (r := server.handle_jsonrpc(item, client=client)) is not None]
                self._send(resps)
            else:
                resp = server.handle_jsonrpc(body, client=client)
                if resp is None:
                    self.send_response(202)
                    self.end_headers()
                else:
                    self._send(resp)

        def log_message(self, format: str, *args: Any) -> None:
            log.debug("MCP HTTP: " + format, *args)

    httpd = ThreadingHTTPServer((host, int(port)), _Handler)
    log.info("Alfred Memory MCP HTTP server listening on http://%s:%d/mcp", host, int(port))
    httpd.serve_forever()


def main() -> None:
    parser = argparse.ArgumentParser(description="Alfred Memory MCP Server (JSON-RPC 2.0)")
    parser.add_argument("--stdio", action="store_true", help="Run over stdin/stdout")
    parser.add_argument("--http", action="store_true", help="Run standalone HTTP server on /mcp")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8096)
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        stream=sys.stderr,
    )
    from .admin_server import AlfredAdminContext  # noqa: PLC0415

    ctx = AlfredAdminContext()
    srv = ctx.mcp_server
    if args.http:
        _run_http(srv, args.host, args.port)
    else:
        _run_stdio(srv)


if __name__ == "__main__":
    main()

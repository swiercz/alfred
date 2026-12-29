"""Asynchronous Event-Driven Domain Agents Architecture for Alfred.

Design guarantees for Newton VM 107 (CPU-only, Bocian on Node 1, Gemma-4-12B on Node 0):
1. ZERO multi-agent LLM loops on the live voice/chat critical path (< 2 s TTFT):
   Agents run asynchronously in the background and persist materialized snapshots in PostgreSQL + Redis.
   `TurnHandler` / `FastMemoryRetriever` reads those materialized views in milliseconds.
2. Shared Priority & Single-Flight Arbitration:
   Each agent has a strict priority (`P1` reactive > `P2` maintenance/forecasting > `P3` sentiment),
   cross-container single-flight locks (`schedule_single_flight`), and cooperative cancellation.
3. Central Proactive Gatekeeper (`ProactiveGatekeeper`):
   Domain agents NEVER message Signal or speak directly. They emit structured `agent_proposals`
   with `scope`, `recipient`, and `dedup_key`; only the central Gatekeeper / user acceptance
   executes actions or routes urgent alerts through `ProactiveBroker` (enforcing `HouseMode`,
   quiet hours, anti-spam dedup, and `PRIVATE:*` vault isolation).

Implemented Domain Agents:
- `calendar` (`CalendarAgent`, P1): syncs calendars, detects solo/family trips, computes 30-day
  household presence forecast, emits `household_presence_forecast_updated` & `trip_detected`.
- `pantry_shopping` (`PantryShoppingAgent`, P2): subscribes to `receipt_items_logged`,
  `shopping_item_bought`, `household_presence_forecast_updated`, `shopping_intent_detected`;
  recomputes trip-aware pantry runout forecasts and proposes shopping-list additions.
- `finance` (`FinanceAgent`, P2): indexes new receipts onto Event Bus, monitors recurring bills
  and category spending spikes (> +30% MoM).
- `comms` (`CommsAgent`, P1): incrementally scans recent messages for explicit shopping intents
  (respecting strict scope isolation) and emits `shopping_intent_detected`.
- `sentiment` (`SentimentAgent`, P3): wraps interruptible 15-min sentiment sweep, tracks 7-day
  mood trajectory, emits `mood_shift_detected`.
- `memory_curator` (`MemoryCuratorAgent`, P2): monitors L1->L2->L3 backlogs, missing pgvector
  embeddings, and KG duplicate candidates.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import re
import time
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Sequence

from .connectors import CalendarConnector, CalendarEvent, describe_event_timing
from .household_ledger import ExpenseManager, ShoppingListManager, format_pln, normalize_scope
from .job_tracker import BackgroundJobTracker, JobCancelledError, schedule_single_flight
from .pantry_agent import PantryForecaster, canonicalize_grocery_item

log = logging.getLogger("alfred.agents")

REDIS_PRESENCE_FORECAST_KEY = "alfred:agents:presence_forecast"
REDIS_EVENT_VER_KEY = "alfred:agents:event_ver"

# Explicit travel/absence words (may appear in title or description of an all-day / >=12h event)
_TRIP_EXPLICIT_RE = re.compile(
    r"\b(?:wyjazd\w*|delegacj\w*|urlop\w*|wakacj\w*|ferie|podroz\w*|hotel\w*|nocleg\w*|"
    r"lot\b|samolot\w*|konferencj\w*|za\s+granic)\b",
    re.IGNORECASE,
)
# Destination city/country keywords (matched ONLY on event title, never street addresses like "ul. Warszawska")
_TRIP_CITY_RE = re.compile(
    r"\b(?:warszaw[aey]|krakow\w*|gdansk\w*|gdyni\w*|sopot|wroclaw\w*|katowic\w*|lodz\w*|"
    r"szczecin\w*|zakopan\w*|karpacz\w*|mazur\w*|bieszczad\w*|baltyk\w*|tatry|"
    r"berlin\w*|londyn\w*|paryz\w*|rzym\w*|wieden\w*|praga|barcelon\w*|madryt\w*|hiszpani\w*|wloch\w*|grecj\w*|chorwacj\w*)\b",
    re.IGNORECASE,
)

# Explicit Polish shopping-intent cues in household chats (CommsAgent -> PantryShoppingAgent)
_CHAT_SHOPPING_INTENT_RE = re.compile(
    r"(?:(?:kup(?:isz|my|ic)?|dokup(?:isz|ic)?|wez|przynies|zabierz|dodaj\s+do\s+zakup\w*|"
    r"dopisz\s+do\s+listy|skonczyl[aoie]?\s+sie|brakuje(?:\s+nam)?|nie\s+ma\s+juz)\s+"
    r"(?:prosz[eę]\s+)?(?:nam\s+)?(?P<item>[a-ząćęłńóśźżA-ZĄĆĘŁŃÓŚŹŻ0-9 ,.-]{2,70}))",
    re.IGNORECASE,
)

_CHAT_SHOPPING_STOP_RE = re.compile(
    r"\b(?:wracajac|po\s+drodze|dzisiaj|jutro|w\s+lidlu|w\s+biedronce|w\s+sklepie|prosze|dzieki|bo|jak|czy|albo|ze)\b.*$",
    re.IGNORECASE,
)

# Explicit Polish calendar/appointment cues in household chats (CommsAgent -> CalendarAgent)
_CHAT_CALENDAR_INTENT_RE = re.compile(
    r"\b(?:wizyt[aeuy]|dentyst[aey]|lekarz\w*|pediatr\w*|zebrani[ae]|spotkani[ae]|urodzin[ay]|"
    r"wyjazd\w*|urlop\w*|wakacj\w*|ferie|termin\b|umowil[ae]m|zarezerwowal[ae]m)\b",
    re.IGNORECASE,
)
_CHAT_DATE_CUE_RE = re.compile(
    r"\b(?:\d{1,2}\.\d{1,2}(?:\.\d{2,4})?|\d{4}-\d{2}-\d{2}|jutro|pojutrze|"
    r"w\s+(?:poniedzialek|wtorek|srode|czwartek|piatek|sobote|niedziele)|"
    r"o\s+\d{1,2}[:.]\d{2})\b",
    re.IGNORECASE,
)


def extract_chat_calendar_cue(text: str) -> dict[str, str] | None:
    """Detect concrete unscheduled appointment/trip mentions in household chats."""
    raw = str(text or "").strip()
    if not raw or len(raw) < 12 or len(raw) > 260:
        return None
    folded = _fold_ascii(raw)
    ev_m = _CHAT_CALENDAR_INTENT_RE.search(folded)
    dt_m = _CHAT_DATE_CUE_RE.search(folded)
    if not (ev_m and dt_m):
        return None
    return {
        "keyword": ev_m.group(0),
        "date_cue": dt_m.group(0),
        "snippet": raw[:180],
    }


def evaluate_vacation_shopping_policy(
    presence_forecast: Mapping[str, Any] | None,
    *,
    today: dt.date | None = None,
) -> dict[str, Any]:
    """Cross-agent policy (CalendarAgent -> PantryShoppingAgent):
    - Whole family currently away (`factor <= 0.15` today) -> block ALL routine shopping planning!
    - Family vacation (`factor <= 0.15`, >= 2 days) starts within 0..3 days -> block perishable shopping suggestions!
    - Solo trip active/upcoming -> scale down, never block family staples.
    """
    ref_day = today or dt.date.today()
    pf = presence_forecast or {}
    daily_factors = pf.get("daily_factors") or {}
    trips = list(pf.get("trips") or [])

    today_factor = float(daily_factors.get(ref_day.isoformat(), 1.0))
    if today_factor <= 0.15:
        active_trip = next(
            (t for t in trips if str(t.get("start_date") or "")[:10] <= ref_day.isoformat() <= str(t.get("end_date") or "")[:10]),
            None,
        )
        t_name = active_trip.get("title", "Wyjazd rodzinny") if active_trip else "Wyjazd rodzinny"
        return {
            "block_all": True,
            "block_perishables": True,
            "active_vacation": active_trip,
            "upcoming_vacation": None,
            "reason": f"Rodzina jest teraz na wyjeździe („{t_name}”) — wstrzymano planowanie bieżących zakupów.",
        }

    for tr in trips:
        if float(tr.get("factor", 1.0)) > 0.15 or int(tr.get("days") or 1) < 2:
            continue
        try:
            t_start = dt.date.fromisoformat(str(tr["start_date"])[:10])
        except Exception:
            continue
        days_until = (t_start - ref_day).days
        if 0 <= days_until <= 3:
            return {
                "block_all": False,
                "block_perishables": True,
                "active_vacation": None,
                "upcoming_vacation": tr,
                "reason": (
                    f"Wyjazd rodzinny „{tr.get('title')}” za {days_until} dn. ({t_start.strftime('%d.%m')}) — "
                    "wstrzymano planowanie zakupów świeżych produktów (nabiał/pieczywo/owoce/mięso)."
                ),
            }

    return {
        "block_all": False,
        "block_perishables": False,
        "active_vacation": None,
        "upcoming_vacation": None,
        "reason": "",
    }


def _fold_ascii(text: str) -> str:
    s = (text or "").replace("ł", "l").replace("Ł", "L")
    s = unicodedata.normalize("NFKD", s)
    return "".join(ch for ch in s if not unicodedata.combining(ch)).lower()


def _parse_jsonb(val: Any, default: Any) -> Any:
    if val is None:
        return default
    if isinstance(val, (dict, list)):
        return val
    try:
        return json.loads(str(val))
    except Exception:
        return default


# ---------------------------------------------------------------------------
# Household Presence & Trip Forecaster (CalendarAgent core, 0 ms LLM)
# ---------------------------------------------------------------------------


def build_household_presence_forecast(
    events: Sequence[CalendarEvent],
    *,
    now: dt.datetime | None = None,
    baseline_residents: int = 3,
    horizon_days: int = 30,
) -> dict[str, Any]:
    """Infer upcoming solo & family trips from calendar events and build daily consumption factors.

    Examples:
    - `Przemek: Warszawa` (all-day Mon–Wed, concerns=('przemek',)) -> Przemek away -> 2/3 residents -> factor 0.67
    - `Wyjazd rodzinny / Wakacje` (concerns=('household',) or >=2 residents) -> 0/3 residents -> factor 0.0
    """
    ref = now or dt.datetime.now()
    if ref.tzinfo is not None:
        ref = ref.astimezone().replace(tzinfo=None)
    today = ref.date()
    horizon_end = today + dt.timedelta(days=max(7, int(horizon_days)))
    base_n = max(1, int(baseline_residents))

    trips: list[dict[str, Any]] = []
    # day_iso -> set of away resident ids (or "__all__")
    away_by_day: dict[str, set[str]] = {}

    for ev in events:
        st = ev.start.astimezone().replace(tzinfo=None) if ev.start.tzinfo is not None else ev.start
        en = (ev.end.astimezone().replace(tzinfo=None) if ev.end.tzinfo is not None else ev.end) if ev.end else None
        is_ad = bool(getattr(ev, "all_day", False))
        st_date = st.date()
        if is_ad:
            inc_end = (en.date() - dt.timedelta(days=1)) if (en is not None and en.date() > st_date) else st_date
        else:
            inc_end = en.date() if (en is not None and en > st) else st_date

        if inc_end < today or st_date > horizon_end:
            continue
        span_days = max(1, (inc_end - st_date).days + 1)
        dur_hours = ((en - st).total_seconds() / 3600.0) if (en is not None and en > st) else (24.0 if is_ad else 1.0)

        # Short local appointments (< 12h, e.g. 1.5h manicure or 1h car service) NEVER reduce daily grocery consumption!
        if not is_ad and dur_hours < 12.0:
            continue

        title_fold = _fold_ascii(ev.summary)
        body_fold = _fold_ascii(f"{ev.summary} {ev.description}")
        has_trip_cue = bool(_TRIP_EXPLICIT_RE.search(body_fold) or _TRIP_CITY_RE.search(title_fold))
        # Multi-day all-day events (>= 2 days) or explicit trip/city keywords qualify as absences
        if not has_trip_cue and not (is_ad and span_days >= 2):
            continue

        concerns = [str(c).lower() for c in (getattr(ev, "concerns", ()) or ()) if str(c).strip()]
        if not concerns:
            owner_s = str(getattr(ev, "owner", "household") or "household").lower()
            concerns = [owner_s] if owner_s in ("przemek", "marta", "romek") else ["household"]

        if "household" in concerns or len(set(concerns) & {"przemek", "marta", "romek"}) >= 2:
            away_list = ["przemek", "marta", "romek"]
            factor = 0.0
        else:
            away_list = [c for c in concerns if c in ("przemek", "marta", "romek")]
            if not away_list:
                away_list = ["przemek", "marta", "romek"]
                factor = 0.0
            else:
                factor = round(max(0.0, (base_n - len(away_list)) / float(base_n)), 2)

        timing = describe_event_timing(st, en, all_day=is_ad, now=ref)
        trips.append(
            {
                "uid": ev.uid,
                "title": ev.summary,
                "calendar_name": getattr(ev, "calendar_name", ""),
                "scope": ev.scope,
                "start_date": st_date.isoformat(),
                "end_date": inc_end.isoformat(),
                "days": span_days,
                "away_residents": away_list,
                "away_count": len(away_list),
                "factor": factor,
                "when_human": timing["when_human"],
                "relative_label": timing["relative_label"],
                "date_short": timing["date_short"],
            }
        )

        cur_d = max(today - dt.timedelta(days=14), st_date)
        end_d = min(horizon_end, inc_end)
        while cur_d <= end_d:
            dk = cur_d.isoformat()
            s = away_by_day.setdefault(dk, set())
            for r_id in away_list:
                s.add(r_id)
            cur_d += dt.timedelta(days=1)

    daily_factors: dict[str, float] = {}
    for dk, away_set in sorted(away_by_day.items()):
        active = max(0, base_n - len(away_set))
        daily_factors[dk] = round(active / float(base_n), 2)

    return {
        "computed_at": ref.isoformat(),
        "baseline_residents": base_n,
        "trips_count": len(trips),
        "trips": trips,
        "daily_factors": daily_factors,
    }


def extract_chat_shopping_items(text: str) -> list[str]:
    """Deterministically extract explicit shopping-list items from Polish chat messages."""
    raw = str(text or "").strip()
    if not raw or len(raw) < 6 or len(raw) > 260:
        return []
    folded = _fold_ascii(raw)
    m = _CHAT_SHOPPING_INTENT_RE.search(folded)
    if not m:
        return []
    # Slice original Polish text using 1-to-1 character offsets from folded match
    chunk = raw[m.start("item"):m.end("item")].strip(" .!?;:\"'")
    chunk_folded = _fold_ascii(chunk)
    stop_m = _CHAT_SHOPPING_STOP_RE.search(chunk_folded)
    if stop_m:
        chunk = chunk[:stop_m.start()].strip(" ,.!?;:")
    if not chunk or len(chunk) < 2:
        return []
    out: list[str] = []
    for part in re.split(r"\s*(?:,| oraz | i )\s*", chunk, flags=re.IGNORECASE):
        item = part.strip(" .!?;:-")
        if 2 <= len(item) <= 48 and not re.search(r"\b(?:to|tam|cos|nic|mnie|ciebie|sobie|go|ja)\b", _fold_ascii(item)):
            out.append(item)
    return out[:4]


# ---------------------------------------------------------------------------
# Persistent Event Bus & Central Proactive Gatekeeper
# ---------------------------------------------------------------------------


class AgentEventBus:
    """PostgreSQL-backed Event Bus with optional Redis version notification."""

    def __init__(self, pg: Any, redis_client: Any = None) -> None:
        self.pg = pg
        self.redis = redis_client

    def emit(
        self,
        event_type: str,
        *,
        source_agent: str,
        payload: Mapping[str, Any] | None = None,
        scope: str = "HOUSEHOLD",
        correlation_id: str = "",
    ) -> int:
        etype = str(event_type or "").strip()[:80]
        src = str(source_agent or "system").strip()[:64]
        eff_scope = normalize_scope(scope)
        with self.pg._tx() as cur:
            cur.execute(
                """
                INSERT INTO agent_events (event_type, source_agent, scope, payload_json, correlation_id)
                VALUES (%s, %s, %s, %s::jsonb, %s)
                RETURNING event_id
                """,
                (etype, src, eff_scope, json.dumps(dict(payload or {}), ensure_ascii=False, default=str), str(correlation_id or "")[:80]),
            )
            eid = int(cur.fetchone()[0])
        if self.redis is not None:
            try:
                self.redis.set(REDIS_EVENT_VER_KEY, str(eid))
            except Exception:
                pass
        return eid

    def fetch_unprocessed(
        self,
        agent_name: str,
        event_types: Sequence[str],
        *,
        limit: int = 30,
    ) -> list[dict[str, Any]]:
        types = [str(t) for t in event_types if t]
        if not types:
            return []
        with self.pg._tx() as cur:
            cur.execute(
                """
                SELECT event_id, event_type, source_agent, scope, payload_json, correlation_id, created_at
                FROM agent_events
                WHERE event_type = ANY(%s)
                  AND NOT (processed_by_json ? %s)
                  AND created_at >= NOW() - INTERVAL '7 days'
                ORDER BY event_id ASC
                LIMIT %s
                """,
                (types, str(agent_name), max(1, min(100, int(limit)))),
            )
            return [
                {
                    "event_id": int(r[0]),
                    "event_type": str(r[1]),
                    "source_agent": str(r[2]),
                    "scope": str(r[3]),
                    "payload": _parse_jsonb(r[4], {}),
                    "correlation_id": str(r[5] or ""),
                    "created_at": r[6].isoformat() if r[6] else None,
                }
                for r in cur.fetchall()
            ]

    def mark_processed(self, event_id: int, agent_name: str) -> None:
        with self.pg._tx() as cur:
            cur.execute(
                """
                UPDATE agent_events
                SET processed_by_json = CASE
                    WHEN processed_by_json ? %s THEN processed_by_json
                    ELSE processed_by_json || to_jsonb(%s::text)
                END
                WHERE event_id = %s
                """,
                (str(agent_name), str(agent_name), int(event_id)),
            )

    def list_recent(self, *, limit: int = 40, include_vaults: bool = False) -> list[dict[str, Any]]:
        w = "" if include_vaults else "WHERE scope = 'HOUSEHOLD'"
        with self.pg._tx() as cur:
            cur.execute(
                f"""
                SELECT event_id, event_type, source_agent, scope, payload_json,
                       correlation_id, processed_by_json, created_at
                FROM agent_events
                {w}
                ORDER BY event_id DESC
                LIMIT %s
                """,
                (max(1, min(200, int(limit))),),
            )
            return [
                {
                    "event_id": int(r[0]),
                    "event_type": str(r[1]),
                    "source_agent": str(r[2]),
                    "scope": str(r[3]),
                    "payload": _parse_jsonb(r[4], {}),
                    "correlation_id": str(r[5] or ""),
                    "processed_by": _parse_jsonb(r[6], []),
                    "created_at": r[7].isoformat() if r[7] else None,
                }
                for r in cur.fetchall()
            ]


class ProactiveGatekeeper:
    """Central Gatekeeper for all domain-agent proposals (anti-spam + vault-safe execution)."""

    def __init__(
        self,
        pg: Any,
        *,
        on_shopping_changed: Callable[[], None] | None = None,
        proactive_broker: Any = None,
    ) -> None:
        self.pg = pg
        self.on_shopping_changed = on_shopping_changed
        self.proactive_broker = proactive_broker

    def create_proposal(
        self,
        *,
        agent_name: str,
        kind: str,
        title: str,
        detail: str = "",
        scope: str = "HOUSEHOLD",
        recipient: str = "household",
        priority: int = 2,
        dedup_key: str = "",
        payload: Mapping[str, Any] | None = None,
        dedup_hours: int = 72,
    ) -> int | None:
        eff_scope = normalize_scope(scope)
        dkey = str(dedup_key or "").strip()[:160]
        with self.pg._tx() as cur:
            if dkey:
                cur.execute(
                    """
                    SELECT proposal_id FROM agent_proposals
                    WHERE dedup_key = %s
                      AND (
                          status = 'pending'
                          OR (status IN ('accepted', 'dismissed', 'dispatched') AND created_at >= NOW() - (%s || ' hours')::interval)
                      )
                    LIMIT 1
                    """,
                    (dkey, str(max(1, int(dedup_hours)))),
                )
                if cur.fetchone() is not None:
                    return None
            cur.execute(
                """
                INSERT INTO agent_proposals (
                    agent_name, kind, title, detail, scope, recipient, priority, dedup_key, payload_json
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb)
                RETURNING proposal_id
                """,
                (
                    str(agent_name)[:64],
                    str(kind)[:64],
                    str(title).strip()[:200],
                    str(detail or "").strip()[:600],
                    eff_scope,
                    str(recipient or "household")[:32],
                    max(0, min(3, int(priority))),
                    dkey,
                    json.dumps(dict(payload or {}), ensure_ascii=False, default=str),
                ),
            )
            return int(cur.fetchone()[0])

    def list_proposals(
        self,
        *,
        status: str = "pending",
        include_vaults: bool = False,
        limit: int = 40,
    ) -> list[dict[str, Any]]:
        where: list[str] = []
        params: list[Any] = []
        if status and status != "all":
            where.append("status = %s")
            params.append(status)
        if not include_vaults:
            where.append("scope = 'HOUSEHOLD'")
        w_sql = ("WHERE " + " AND ".join(where)) if where else ""
        params.append(max(1, min(200, int(limit))))
        with self.pg._tx() as cur:
            cur.execute(
                f"""
                SELECT proposal_id, agent_name, kind, title, detail, scope, recipient,
                       priority, dedup_key, payload_json, status, created_at, resolved_at, resolved_by
                FROM agent_proposals
                {w_sql}
                ORDER BY priority ASC, created_at DESC
                LIMIT %s
                """,
                tuple(params),
            )
            return [
                {
                    "proposal_id": int(r[0]),
                    "agent_name": str(r[1]),
                    "kind": str(r[2]),
                    "title": str(r[3]),
                    "detail": str(r[4] or ""),
                    "scope": str(r[5] or "HOUSEHOLD"),
                    "recipient": str(r[6] or "household"),
                    "priority": int(r[7] or 2),
                    "dedup_key": str(r[8] or ""),
                    "payload": _parse_jsonb(r[9], {}),
                    "status": str(r[10]),
                    "created_at": r[11].isoformat() if r[11] else None,
                    "resolved_at": r[12].isoformat() if r[12] else None,
                    "resolved_by": str(r[13] or ""),
                }
                for r in cur.fetchall()
            ]

    def resolve_proposal(
        self,
        proposal_id: int,
        *,
        action: str = "accept",
        resolved_by: str = "admin",
        include_vaults: bool = False,
    ) -> dict[str, Any]:
        act = str(action or "accept").strip().lower()
        if act not in ("accept", "dismiss"):
            raise ValueError("action musi być 'accept' lub 'dismiss'")
        with self.pg._tx() as cur:
            cur.execute(
                """
                SELECT proposal_id, agent_name, kind, title, detail, scope, recipient, payload_json, status
                FROM agent_proposals
                WHERE proposal_id = %s
                """,
                (int(proposal_id),),
            )
            row = cur.fetchone()
            if row is None:
                raise ValueError(f"Nie znaleziono propozycji #{proposal_id}")
            scope = str(row[5] or "HOUSEHOLD")
            if scope.startswith("PRIVATE:") and not include_vaults:
                raise PermissionError("Brak dostępu do propozycji z sejfu prywatnego")
            kind = str(row[2])
            payload = _parse_jsonb(row[7], {})

        exec_result: dict[str, Any] = {}
        if act == "accept" and kind == "shopping_suggestion":
            smgr = ShoppingListManager(self.pg, on_changed=self.on_shopping_changed)
            item_name = str(payload.get("display_name") or payload.get("item_name") or row[3]).strip()
            qty_str = str(payload.get("quantity_text") or "").strip()
            if not qty_str and payload.get("last_quantity"):
                qty_str = f"{float(payload['last_quantity']):g} {payload.get('last_unit') or ''}".strip()
            added = smgr.add_item(
                name=item_name,
                quantity=qty_str,
                category=str(payload.get("category") or ""),
                store=str(payload.get("last_store") or payload.get("store") or ""),
                priority="urgent" if int(payload.get("days_until_runout") or 1) <= 0 else "normal",
                scope=scope,
                added_by=str(row[1]),
                source="agent_pantry" if str(row[1]) == "pantry_shopping" else "agent_comms",
                note=str(payload.get("note") or row[4] or "")[:180],
            )
            exec_result = {"shopping_item": added}
        elif act == "accept" and kind == "ha_mode_suggestion":
            # Optional Home Assistant mode switch proposed by HomeOpsAgent before a family vacation
            target_mode = str(payload.get("target_mode") or "holiday").strip().lower()
            if self.proactive_broker is not None and hasattr(self.proactive_broker, "set_ha_house_mode"):
                try:
                    self.proactive_broker.set_ha_house_mode(target_mode)
                    exec_result = {"ha_mode_set": target_mode}
                except Exception as exc:
                    exec_result = {"ha_mode_error": str(exc)}

        new_status = "accepted" if act == "accept" else "dismissed"
        with self.pg._tx() as cur:
            cur.execute(
                """
                UPDATE agent_proposals
                SET status = %s, resolved_at = NOW(), resolved_by = %s
                WHERE proposal_id = %s
                """,
                (new_status, str(resolved_by or "admin")[:40], int(proposal_id)),
            )
        return {"ok": True, "proposal_id": int(proposal_id), "status": new_status, "executed": exec_result}

    def bulk_resolve_proposals(
        self,
        proposal_ids: Sequence[int],
        *,
        action: str = "accept",
        resolved_by: str = "admin",
        include_vaults: bool = False,
    ) -> dict[str, Any]:
        act = str(action or "accept").strip().lower()
        if act not in ("accept", "dismiss", "delete"):
            raise ValueError("action musi być 'accept', 'dismiss' lub 'delete'")
        clean_ids = list(dict.fromkeys(int(x) for x in (proposal_ids or []) if str(x).strip().isdigit() and int(x) > 0))
        if not clean_ids:
            return {"ok": True, "action": act, "resolved": 0, "failed": 0, "errors": []}
        if act == "delete":
            with self.pg._tx() as cur:
                if include_vaults:
                    cur.execute("DELETE FROM agent_proposals WHERE proposal_id = ANY(%s)", (clean_ids,))
                else:
                    cur.execute(
                        "DELETE FROM agent_proposals WHERE proposal_id = ANY(%s) AND scope = 'HOUSEHOLD'",
                        (clean_ids,),
                    )
                deleted = int(cur.rowcount or 0)
            return {"ok": True, "action": "delete", "resolved": deleted, "failed": 0, "errors": []}

        resolved = 0
        failed = 0
        errors: list[str] = []
        for pid in clean_ids:
            try:
                self.resolve_proposal(pid, action=act, resolved_by=resolved_by, include_vaults=include_vaults)
                resolved += 1
            except Exception as exc:
                failed += 1
                errors.append(f"#{pid}: {exc}")
        return {
            "ok": failed == 0 or resolved > 0,
            "action": act,
            "resolved": resolved,
            "failed": failed,
            "errors": errors[:10],
        }


# ---------------------------------------------------------------------------
# BaseDomainAgent & Concrete 6 Specialist Domain Agents
# ---------------------------------------------------------------------------


@dataclass
class AgentRunResult:
    summary: str
    status: str = "ok"  # 'ok' | 'preempted' | 'cancelled' | 'error'
    events_emitted: int = 0
    proposals_created: int = 0
    llm_calls: int = 0
    state_update: dict[str, Any] | None = None
    details: dict[str, Any] = field(default_factory=dict)


@dataclass
class AgentContext:
    pg: Any
    event_bus: AgentEventBus
    gatekeeper: ProactiveGatekeeper
    redis_client: Any = None
    calendar: CalendarConnector | None = None
    sentiment_engine: Any = None
    proactive_monitor: Any = None
    job_tracker: BackgroundJobTracker | None = None
    cancel_event: Any = None
    state: dict[str, Any] = field(default_factory=dict)


class BaseDomainAgent:
    """Common contract for all asynchronous background Domain Agents in Alfred."""

    name: str = "base"
    display_name: str = "Agent"
    icon: str = "🤖"
    description: str = ""
    priority: int = 2  # 1=P1 reactive, 2=P2 forecast/maintenance, 3=P3 low-prio/interruptible
    default_interval_minutes: int = 30
    uses_llm: str = "CPU (0 LLM)"
    subscribes: tuple[str, ...] = ()

    def run_periodic(self, ctx: AgentContext, *, force: bool = False) -> AgentRunResult:
        raise NotImplementedError

    def handle_event(self, ctx: AgentContext, event: Mapping[str, Any]) -> AgentRunResult:
        # Default: delegate reactive event to periodic recalculation
        return self.run_periodic(ctx, force=True)


class CalendarAgent(BaseDomainAgent):
    name = "calendar"
    display_name = "Agent Kalendarza i Wyjazdów"
    icon = "📅"
    description = "Synchronizuje kalendarze, rozpoznaje kogo dotyczą wydarzenia oraz wykrywa wyjazdy wpływające na zużycie w domu."
    priority = 1
    default_interval_minutes = 30
    uses_llm = "CPU / E5 (0 LLM)"
    subscribes = ("calendar_intent_detected",)

    def handle_event(self, ctx: AgentContext, event: Mapping[str, Any]) -> AgentRunResult:
        if str(event.get("event_type") or "") == "calendar_intent_detected":
            payload = event.get("payload") or {}
            snippet = str(payload.get("snippet") or "").strip()
            kw = str(payload.get("keyword") or "wydarzenie")
            dcue = str(payload.get("date_cue") or "")
            chat = str(payload.get("chat_name") or "czat")
            scope = str(event.get("scope") or "HOUSEHOLD")
            # Cross-check against existing 30-day calendar events to avoid duplicate suggestions
            cal = ctx.calendar or (getattr(ctx.proactive_monitor, "calendar", None) if ctx.proactive_monitor else None)
            existing_titles = []
            if cal is not None:
                try:
                    existing_titles = [_fold_ascii(e.summary) for e in cal.upcoming_events(days=30, include_vaults=True)]
                except Exception:
                    existing_titles = []
            kw_fold = _fold_ascii(kw)
            already = any(kw_fold and kw_fold in t for t in existing_titles)
            proposals = 0
            if not already and snippet:
                pid = ctx.gatekeeper.create_proposal(
                    agent_name=self.name,
                    kind="calendar_suggestion",
                    title=f"Nieplanowany termin z czatu ({chat}): {kw} ({dcue})",
                    detail=f"Wykryto na {chat}: „{snippet}”. Dodaj do kalendarza, jeśli jeszcze nie zapisano.",
                    scope=scope,
                    recipient="household" if scope == "HOUSEHOLD" else scope.split(":", 1)[-1],
                    priority=2,
                    dedup_key=f"chat_cal:{scope}:{kw_fold}:{_fold_ascii(dcue)}:{dt.date.today().isoformat()}",
                    dedup_hours=72,
                    payload=dict(payload),
                )
                if pid is not None:
                    proposals = 1
            return AgentRunResult(
                summary=f"Zweryfikowano termin z czatu ({chat}): {'już w kalendarzu' if already else f'propozycji: {proposals}'}.",
                proposals_created=proposals,
            )
        return self.run_periodic(ctx, force=True)

    def run_periodic(self, ctx: AgentContext, *, force: bool = False) -> AgentRunResult:
        cal = ctx.calendar
        if cal is None and ctx.proactive_monitor is not None:
            cal = getattr(ctx.proactive_monitor, "calendar", None)
        if cal is None:
            return AgentRunResult(summary="Brak skonfigurowanego konektora kalendarza.", status="ok")

        now = dt.datetime.now()
        events = cal.upcoming_events(days=30, now=now, include_vaults=True)
        forecast = build_household_presence_forecast(events, now=now, baseline_residents=3, horizon_days=30)

        # Persist fast materialized snapshot in Redis (TTL 2h) for TurnHandler & PantryAgent
        if ctx.redis_client is not None:
            try:
                ctx.redis_client.setex(
                    REDIS_PRESENCE_FORECAST_KEY,
                    7200,
                    json.dumps(forecast, ensure_ascii=False),
                )
            except Exception:
                pass

        prev_trips = {str(t.get("uid") or t.get("title")) for t in (ctx.state.get("trips") or [])}
        cur_trips = {str(t.get("uid") or t.get("title")) for t in forecast["trips"]}
        new_trips = [t for t in forecast["trips"] if str(t.get("uid") or t.get("title")) not in prev_trips]

        emitted = 0
        if new_trips or force or prev_trips != cur_trips:
            ctx.event_bus.emit(
                "household_presence_forecast_updated",
                source_agent=self.name,
                scope="HOUSEHOLD",
                payload={
                    "trips_count": forecast["trips_count"],
                    "trips": forecast["trips"][:10],
                    "daily_factors": forecast["daily_factors"],
                },
            )
            emitted += 1
        for tr in new_trips:
            ctx.event_bus.emit(
                "trip_detected",
                source_agent=self.name,
                scope=str(tr.get("scope") or "HOUSEHOLD"),
                payload=tr,
            )
            emitted += 1

        trip_str = (
            ", ".join(f"{t['title']} ({t['date_short']})" for t in forecast["trips"][:3])
            if forecast["trips"]
            else "brak wyjazdów w ciągu 30 dni"
        )
        return AgentRunResult(
            summary=f"Wydarzeń (30 dni): {len(events)} • wyjazdy: {forecast['trips_count']} ({trip_str}).",
            events_emitted=emitted,
            state_update={"presence_forecast": forecast, "trips": forecast["trips"], "events_30d": len(events)},
            details={"events_count": len(events), "trips_count": forecast["trips_count"]},
        )


class PantryShoppingAgent(BaseDomainAgent):
    name = "pantry_shopping"
    display_name = "Agent Zakupów i Spiżarni"
    icon = "🥫"
    description = "Śledzi historię zakupów z paragonów (ilość/waga), przewiduje kiedy produkt się skończy z uwzględnieniem wyjazdów z kalendarza i podpowiada listę zakupów."
    priority = 2
    default_interval_minutes = 60
    uses_llm = "CPU (0 LLM + cache aliasów)"
    subscribes = (
        "receipt_items_logged",
        "shopping_item_bought",
        "household_presence_forecast_updated",
        "shopping_intent_detected",
    )

    def _load_presence_forecast(self, ctx: AgentContext) -> dict[str, Any]:
        if ctx.redis_client is not None:
            try:
                raw = ctx.redis_client.get(REDIS_PRESENCE_FORECAST_KEY)
                if raw:
                    txt = raw.decode("utf-8") if isinstance(raw, (bytes, bytearray)) else str(raw)
                    data = json.loads(txt)
                    if isinstance(data, dict):
                        return data
            except Exception:
                pass
        try:
            with ctx.pg._tx() as cur:
                cur.execute("SELECT state_json FROM agent_configs WHERE agent_name = 'calendar'")
                row = cur.fetchone()
                if row and row[0]:
                    st = _parse_jsonb(row[0], {})
                    if isinstance(st.get("presence_forecast"), dict):
                        return st["presence_forecast"]
        except Exception:
            pass
        return {}

    def _open_shopping_names_folded(self, pg: Any) -> set[str]:
        try:
            items = ShoppingListManager(pg).list_items(status="open", include_vaults=True, limit=200)
            return {_fold_ascii(str(it.get("name") or "")) for it in items if it.get("name")}
        except Exception:
            return set()

    def run_periodic(self, ctx: AgentContext, *, force: bool = False) -> AgentRunResult:
        pf = self._load_presence_forecast(ctx)
        vac_pol = evaluate_vacation_shopping_policy(pf)
        forecaster = PantryForecaster(ctx.pg)
        ing = forecaster.ingest_from_expenses(include_vaults=True, limit=500, presence_forecast=pf)
        rec = forecaster.recompute_forecasts(presence_forecast=pf)
        open_names = self._open_shopping_names_folded(ctx.pg)

        proposals = 0
        suppressed_vacation = 0
        for item in rec.get("running_out_soon") or []:
            # Cross-agent Calendar -> Pantry policy: NEVER plan routine groceries during family vacation,
            # and suppress perishable replenishment within 3 days before departure!
            if vac_pol["block_all"]:
                suppressed_vacation += 1
                continue
            if vac_pol["block_perishables"] and bool(item.get("perishable", False)):
                suppressed_vacation += 1
                continue
            d_fold = _fold_ascii(item["display_name"])
            c_fold = item["canonical_name"].replace("_", " ")
            # Skip if already on open shopping list!
            if any(d_fold in nm or nm in d_fold or c_fold in nm for nm in open_names if len(nm) >= 3):
                continue
            dl = float(item.get("days_until_runout") or 0.0)
            when_txt = "kończy się dzisiaj" if dl <= 0 else ("kończy się jutro" if dl <= 1 else f"kończy się za ~{int(round(dl))} dni")
            title = f"Dopisz do zakupów: {item['display_name']} ({when_txt})"
            dedup = f"pantry_runout:{item['product_id']}:{item.get('estimated_runout_date') or dt.date.today().isoformat()}"
            pid = ctx.gatekeeper.create_proposal(
                agent_name=self.name,
                kind="shopping_suggestion",
                title=title,
                detail=str(item.get("reasoning") or ""),
                scope=str(item.get("scope") or "HOUSEHOLD"),
                recipient="household",
                priority=2,
                dedup_key=dedup,
                dedup_hours=96,
                payload={
                    "product_id": item["product_id"],
                    "display_name": item["display_name"],
                    "category": item["category"],
                    "last_quantity": item["last_quantity"],
                    "last_unit": item["last_unit"],
                    "last_store": item["last_store"],
                    "days_until_runout": item["days_until_runout"],
                    "note": item.get("trip_adjustment_note") or when_txt,
                },
            )
            if pid is not None:
                proposals += 1

        emitted = 0
        if proposals > 0 or ing["ingested_purchases"] > 0:
            ctx.event_bus.emit(
                "pantry_forecast_updated",
                source_agent=self.name,
                scope="HOUSEHOLD",
                payload={
                    "products_updated": rec["updated"],
                    "new_purchases": ing["ingested_purchases"],
                    "running_out_soon": len(rec.get("running_out_soon") or []),
                    "suppressed_by_vacation": suppressed_vacation,
                    "proposals_created": proposals,
                },
            )
            emitted = 1

        vac_note = f" • wstrzymane (wakacje/wyjazd): {suppressed_vacation}" if suppressed_vacation else ""
        return AgentRunResult(
            summary=(
                f"Produkty spiżarni: {rec['updated']} • nowe zakupy z paragonów: {ing['ingested_purchases']} "
                f"• kończy się wkrótce: {len(rec.get('running_out_soon') or [])} • nowe propozycje: {proposals}{vac_note}."
            ),
            events_emitted=emitted,
            proposals_created=proposals,
            state_update={
                "products_tracked": rec["updated"],
                "running_out_soon": len(rec.get("running_out_soon") or []),
                "trips_applied": int(pf.get("trips_count") or 0),
                "vacation_policy": vac_pol,
                "suppressed_by_vacation": suppressed_vacation,
            },
            details={**ing, "updated": rec["updated"], "running_out_soon": len(rec.get("running_out_soon") or []), "suppressed_by_vacation": suppressed_vacation},
        )

    def handle_event(self, ctx: AgentContext, event: Mapping[str, Any]) -> AgentRunResult:
        etype = str(event.get("event_type") or "")
        payload = event.get("payload") or {}
        if etype == "shopping_item_bought":
            name = str(payload.get("name") or "").strip()
            if name:
                PantryForecaster(ctx.pg).record_shopping_bought(
                    item_name=name,
                    quantity_text=str(payload.get("quantity") or ""),
                    store=str(payload.get("store") or ""),
                    scope=str(event.get("scope") or "HOUSEHOLD"),
                )
            return self.run_periodic(ctx, force=True)

        if etype == "shopping_intent_detected":
            items = list(payload.get("items") or [])
            open_names = self._open_shopping_names_folded(ctx.pg)
            proposals = 0
            sender = str(payload.get("sender_name") or "Domownik")
            chat = str(payload.get("chat_name") or "czat")
            scope = str(event.get("scope") or "HOUSEHOLD")
            for raw_item in items:
                it_s = str(raw_item or "").strip()
                if not it_s:
                    continue
                f_it = _fold_ascii(it_s)
                if any(f_it in nm or nm in f_it for nm in open_names if len(nm) >= 3):
                    continue
                canon = canonicalize_grocery_item(it_s)
                disp = canon["display_name"] if canon else it_s.capitalize()
                cat = canon["category"] if canon else ""
                pid = ctx.gatekeeper.create_proposal(
                    agent_name=self.name,
                    kind="shopping_suggestion",
                    title=f"Z czatu ({chat}): dopisz „{disp}”",
                    detail=f"{sender} napisał(a) na {chat}: „{str(payload.get('snippet') or '')[:140]}”",
                    scope=scope,
                    recipient="household" if scope == "HOUSEHOLD" else scope.split(":", 1)[-1],
                    priority=1,
                    dedup_key=f"chat_shop:{scope}:{_fold_ascii(disp)}:{dt.date.today().isoformat()}",
                    dedup_hours=24,
                    payload={"display_name": disp, "category": cat, "note": f"z czatu: {chat}"},
                )
                if pid is not None:
                    proposals += 1
            return AgentRunResult(
                summary=f"Przetworzono prośbę zakupową z czatu ({chat}): {proposals} nowych propozycji.",
                proposals_created=proposals,
            )

        return self.run_periodic(ctx, force=True)


class FinanceAgent(BaseDomainAgent):
    name = "finance"
    display_name = "Agent Wydatków i Paragonów"
    icon = "💳"
    description = "Monitoruje paragony (Lidl/Biedronka/Signal), przekazuje pozycje zakupowe do Agenta Spiżarni, pilnuje rachunków stałych i wykrywa skoki wydatków."
    priority = 2
    default_interval_minutes = 60
    uses_llm = "CPU (0 LLM)"
    subscribes = ("trip_detected", "household_presence_forecast_updated")

    def _load_trips(self, ctx: AgentContext) -> list[dict[str, Any]]:
        if ctx.redis_client is not None:
            try:
                raw = ctx.redis_client.get(REDIS_PRESENCE_FORECAST_KEY)
                if raw:
                    data = json.loads(raw.decode("utf-8") if isinstance(raw, (bytes, bytearray)) else str(raw))
                    return list(data.get("trips") or [])
            except Exception:
                pass
        try:
            with ctx.pg._tx() as cur:
                cur.execute("SELECT state_json FROM agent_configs WHERE agent_name = 'calendar'")
                row = cur.fetchone()
                if row and row[0]:
                    return list((_parse_jsonb(row[0], {}).get("presence_forecast") or {}).get("trips") or [])
        except Exception:
            pass
        return []

    def run_periodic(self, ctx: AgentContext, *, force: bool = False) -> AgentRunResult:
        emgr = ExpenseManager(ctx.pg)
        today = dt.date.today()
        cur_ym = today.strftime("%Y-%m")
        prev_first = (today.replace(day=1) - dt.timedelta(days=1)).replace(day=1)
        prev_ym = prev_first.strftime("%Y-%m")

        cur_sum = emgr.get_analytics(month=cur_ym, include_vaults=False)
        prev_sum = emgr.get_analytics(month=prev_ym, include_vaults=False)
        due_rec = [
            r for r in (cur_sum.get("upcoming_14d") or [])
            if r.get("status") == "overdue" or int(r.get("days_until") or 99) <= 3
        ]

        # Check if there are receipts in expenses not yet ingested into pantry_purchases
        emitted = 0
        try:
            with ctx.pg._tx() as cur:
                cur.execute(
                    """
                    SELECT COUNT(*) FROM expenses e
                    WHERE jsonb_typeof(e.items_json) = 'array'
                      AND jsonb_array_length(e.items_json) > 0
                      AND NOT EXISTS (SELECT 1 FROM pantry_purchases p WHERE p.expense_id = e.expense_id)
                    """
                )
                unindexed = int((cur.fetchone() or (0,))[0])
            if unindexed > 0:
                ctx.event_bus.emit(
                    "receipt_items_logged",
                    source_agent=self.name,
                    scope="HOUSEHOLD",
                    payload={"unindexed_receipts": unindexed, "month": cur_ym},
                )
                emitted += 1
        except Exception:
            unindexed = 0

        proposals = 0
        # 1. Overdue recurring bills -> Gatekeeper proposal
        for rec in due_rec:
            if rec.get("status") == "overdue":
                amt_s = format_pln(rec["amount"], rec.get("currency", "PLN")) if rec.get("amount") is not None else "kwota zmienna"
                pid = ctx.gatekeeper.create_proposal(
                    agent_name=self.name,
                    kind="finance_alert",
                    title=f"Zaległy rachunek stały: {rec['title']} ({amt_s})",
                    detail=f"Termin płatności minął {rec.get('next_due_date')} (płatnik: {rec.get('paid_by')}).",
                    scope=str(rec.get("scope") or "HOUSEHOLD"),
                    recipient="household",
                    priority=1,
                    dedup_key=f"overdue_rec:{rec['recurring_id']}:{rec.get('next_due_date')}",
                    dedup_hours=48,
                    payload={"recurring_id": rec["recurring_id"], "title": rec["title"]},
                )
                if pid is not None:
                    proposals += 1

        # 2. Month-over-month category anomaly detection (only after day 10 of month for statistical stability)
        anomalies: list[str] = []
        if today.day >= 10:
            prev_by_cat = {c["category"]: float(c.get("amount") or c.get("total") or 0.0) for c in (prev_sum.get("by_category") or [])}
            for c in cur_sum.get("by_category") or []:
                cat = str(c["category"])
                now_val = float(c.get("amount") or c.get("total") or 0.0)
                old_val = prev_by_cat.get(cat, 0.0)
                if old_val >= 200.0 and now_val >= old_val * 1.35 and (now_val - old_val) >= 150.0:
                    pct = int(round(((now_val - old_val) / old_val) * 100))
                    anomalies.append(f"{cat} (+{pct}%)")
                    pid = ctx.gatekeeper.create_proposal(
                        agent_name=self.name,
                        kind="finance_alert",
                        title=f"Wzrost wydatków w kategorii „{cat}” (+{pct}%)",
                        detail=f"W tym miesiącu ({cur_ym}): {now_val:.2f} PLN vs {old_val:.2f} PLN w {prev_ym}.",
                        scope="HOUSEHOLD",
                        recipient="household",
                        priority=2,
                        dedup_key=f"cat_spike:{cur_ym}:{cat}",
                        dedup_hours=168,
                        payload={"category": cat, "current_total": now_val, "previous_total": old_val, "pct": pct},
                    )
                    if pid is not None:
                        proposals += 1

        # 3. Cross-agent Calendar -> Finance policy: flag bills whose due date falls DURING an upcoming trip!
        trip_bills = 0
        trips = self._load_trips(ctx)
        for tr in trips:
            if int(tr.get("days") or 1) < 2:
                continue
            try:
                t_st = dt.date.fromisoformat(str(tr["start_date"])[:10])
                t_en = dt.date.fromisoformat(str(tr["end_date"])[:10])
            except Exception:
                continue
            if not (0 <= (t_st - today).days <= 10):
                continue
            for rec in cur_sum.get("upcoming_14d") or []:
                try:
                    d_due = dt.date.fromisoformat(str(rec.get("next_due_date") or "")[:10])
                except Exception:
                    continue
                if t_st <= d_due <= t_en:
                    amt_s = format_pln(rec["amount"], rec.get("currency", "PLN")) if rec.get("amount") is not None else "kwota zmienna"
                    pid = ctx.gatekeeper.create_proposal(
                        agent_name=self.name,
                        kind="finance_alert",
                        title=f"Opłać przed wyjazdem („{tr.get('title')}”): {rec['title']} ({amt_s})",
                        detail=f"Termin płatności ({d_due.isoformat()}) przypada w trakcie wyjazdu ({t_st.strftime('%d.%m')}–{t_en.strftime('%d.%m')}).",
                        scope=str(rec.get("scope") or "HOUSEHOLD"),
                        recipient="household",
                        priority=1,
                        dedup_key=f"trip_bill:{rec['recurring_id']}:{d_due.isoformat()}",
                        dedup_hours=120,
                        payload={"recurring_id": rec["recurring_id"], "trip": tr.get("title")},
                    )
                    if pid is not None:
                        proposals += 1
                        trip_bills += 1

        cur_tot = float(cur_sum.get("total_pln") or 0.0)
        return AgentRunResult(
            summary=(
                f"Wydatki {cur_ym}: {cur_tot:.2f} PLN • nadchodzące/zaległe stałe: {len(due_rec)} "
                f"• rachunki w trakcie wyjazdów: {trip_bills} • nowe paragony do spiżarni: {unindexed}"
                + (f" • skoki: {', '.join(anomalies)}" if anomalies else "")
            ),
            events_emitted=emitted,
            proposals_created=proposals,
            state_update={
                "month": cur_ym,
                "month_total_pln": cur_tot,
                "due_recurring_count": len(due_rec),
                "anomalies": anomalies,
            },
        )


class CommsAgent(BaseDomainAgent):
    name = "comms"
    display_name = "Agent Komunikatorów (WA / Messenger / Signal)"
    icon = "💬"
    description = "Monitoruje nowe wiadomości z komunikatorów, wyłapuje prośby zakupowe dla Agenta Spiżarni i pilnuje izolacji sejfów PRIVATE:*."
    priority = 1
    default_interval_minutes = 15
    uses_llm = "CPU (0 LLM)"
    subscribes = ()

    def run_periodic(self, ctx: AgentContext, *, force: bool = False) -> AgentRunResult:
        last_id = int(ctx.state.get("last_msg_id") or 0)
        with ctx.pg._tx() as cur:
            if last_id <= 0:
                # First run: look back 24h so we don't replay ancient archive history
                cur.execute(
                    """
                    SELECT msg_id, platform, chat_name, sender_name, content, scope, sent_at
                    FROM messages_archive
                    WHERE sent_at >= NOW() - INTERVAL '24 hours'
                    ORDER BY msg_id ASC
                    LIMIT 120
                    """
                )
            else:
                cur.execute(
                    """
                    SELECT msg_id, platform, chat_name, sender_name, content, scope, sent_at
                    FROM messages_archive
                    WHERE msg_id > %s
                    ORDER BY msg_id ASC
                    LIMIT 120
                    """,
                    (last_id,),
                )
            rows = cur.fetchall()

        max_seen = last_id
        emitted = 0
        intents_found = 0
        cal_intents_found = 0
        for msg_id, platform, chat_name, sender_name, content, scope, sent_at in rows:
            mid = int(msg_id)
            if mid > max_seen:
                max_seen = mid
            items = extract_chat_shopping_items(str(content or ""))
            if items:
                intents_found += len(items)
                ctx.event_bus.emit(
                    "shopping_intent_detected",
                    source_agent=self.name,
                    scope=str(scope or "HOUSEHOLD"),
                    payload={
                        "msg_id": mid,
                        "platform": str(platform or ""),
                        "chat_name": str(chat_name or ""),
                        "sender_name": str(sender_name or ""),
                        "items": items,
                        "snippet": str(content or "")[:180],
                        "sent_at": sent_at.isoformat() if sent_at else None,
                    },
                )
                emitted += 1
            cal_cue = extract_chat_calendar_cue(str(content or ""))
            if cal_cue and str(scope or "HOUSEHOLD") == "HOUSEHOLD":
                cal_intents_found += 1
                ctx.event_bus.emit(
                    "calendar_intent_detected",
                    source_agent=self.name,
                    scope="HOUSEHOLD",
                    payload={
                        "msg_id": mid,
                        "platform": str(platform or ""),
                        "chat_name": str(chat_name or ""),
                        "sender_name": str(sender_name or ""),
                        **cal_cue,
                        "sent_at": sent_at.isoformat() if sent_at else None,
                    },
                )
                emitted += 1

        return AgentRunResult(
            summary=f"Przeskanowano {len(rows)} nowych wiadomości • prośby zakupowe: {intents_found} • terminy/kalendarz: {cal_intents_found}.",
            events_emitted=emitted,
            state_update={"last_msg_id": max_seen, "last_batch_count": len(rows)},
            details={"scanned": len(rows), "intents_found": intents_found, "calendar_intents_found": cal_intents_found},
        )


class SentimentAgent(BaseDomainAgent):
    name = "sentiment"
    display_name = "Agent Sentymentu i Atmosfery"
    icon = "💚"
    description = "Analizuje kontekstowy sentyment wątków i rozmów domowych (najniższy priorytet P3, zawsze ustępuje ścieżce krytycznej i Dreamingowi)."
    priority = 3
    default_interval_minutes = 15
    uses_llm = "E5 / Gemma (przerywalne P3)"
    subscribes = ()

    def run_periodic(self, ctx: AgentContext, *, force: bool = False) -> AgentRunResult:
        scored = 0
        threads_scored = 0
        preempted_by = ""
        if ctx.sentiment_engine is not None and hasattr(ctx.sentiment_engine, "score_pending"):
            from .sentiment import release_sentiment_run_lock, try_acquire_sentiment_run_lock  # noqa: PLC0415

            owner = f"agent_sentiment:{time.time_ns()}"
            if try_acquire_sentiment_run_lock(ctx.redis_client, owner, ttl_s=600):
                try:
                    res = ctx.sentiment_engine.score_pending(
                        limit=60,
                        include_vaults=True,
                        cancel_event=ctx.cancel_event,
                    )
                    scored = int(res.get("scored") or 0)
                    threads_scored = int(res.get("threads_scored") or 0)
                    preempted_by = str(res.get("preempted_by") or "")
                finally:
                    release_sentiment_run_lock(ctx.redis_client, owner)

        quick = {}
        if hasattr(ctx.pg, "query_sentiment_quick_summary"):
            try:
                quick = ctx.pg.query_sentiment_quick_summary(days=7, include_vaults=False)
            except Exception:
                quick = {}

        emitted = 0
        td = quick.get("trend_delta")
        if td is not None and float(td) <= -0.18 and int(quick.get("threads_total") or 0) >= 3:
            ctx.event_bus.emit(
                "mood_shift_detected",
                source_agent=self.name,
                scope="HOUSEHOLD",
                payload={"days": 7, "avg_score": quick.get("avg_score"), "trend_delta": float(td)},
            )
            emitted = 1

        if preempted_by:
            return AgentRunResult(
                summary=f"Ustąpiło wyższemu priorytetowi ({preempted_by}) po {scored} wiad.",
                status="preempted",
                state_update={"quick_7d": quick},
            )
        tone = quick.get("overall_tone") or "—"
        return AgentRunResult(
            summary=f"Oceniono {threads_scored} wątków / {scored} wiad. • nastrój 7d: {tone} ({quick.get('avg_score', 0):+.2f}).",
            events_emitted=emitted,
            state_update={"quick_7d": quick},
        )


class MemoryCuratorAgent(BaseDomainAgent):
    name = "memory_curator"
    display_name = "Agent Pamięci i Grafu Wiedzy"
    icon = "🧠"
    description = "Nadzoruje kolejki L1→L2→L3, brakujące wektory pgvector, niepotwierdzone fakty oraz kandydatów do scalenia w Grafie Wiedzy."
    priority = 2
    default_interval_minutes = 60
    uses_llm = "CPU (monitoring kolejek)"
    subscribes = ()

    def run_periodic(self, ctx: AgentContext, *, force: bool = False) -> AgentRunResult:
        counts = {"unconfirmed_l3": 0, "uncompressed_chats": 0, "l2_pending_l3": 0, "missing_vec": 0}
        with ctx.pg._tx() as cur:
            try:
                cur.execute("SELECT COUNT(*) FROM memory_l3 WHERE confirmed = FALSE")
                counts["unconfirmed_l3"] = int((cur.fetchone() or (0,))[0])
            except Exception:
                pass
            try:
                cur.execute("SELECT COUNT(*) FROM messages_archive WHERE l2_session_id IS NULL")
                counts["uncompressed_chats"] = int((cur.fetchone() or (0,))[0])
            except Exception:
                pass
            try:
                cur.execute("SELECT COUNT(*) FROM memory_l2 WHERE consolidated_at IS NULL")
                counts["l2_pending_l3"] = int((cur.fetchone() or (0,))[0])
            except Exception:
                pass
            try:
                cur.execute(
                    "SELECT (SELECT COUNT(*) FROM memory_l2 WHERE embedding IS NULL) + (SELECT COUNT(*) FROM memory_l3 WHERE embedding IS NULL)"
                )
                counts["missing_vec"] = int((cur.fetchone() or (0,))[0])
            except Exception:
                pass

        proposals = 0
        # Cross-agent Sentiment -> MemoryCurator tactful guard: defer P3 housekeeping nudges when house mood dropped!
        tense_mood = False
        try:
            with ctx.pg._tx() as cur:
                cur.execute("SELECT state_json FROM agent_configs WHERE agent_name = 'sentiment'")
                srow = cur.fetchone()
                if srow and srow[0]:
                    q7 = (_parse_jsonb(srow[0], {}).get("quick_7d") or {})
                    if q7.get("trend_delta") is not None and float(q7["trend_delta"]) <= -0.18:
                        tense_mood = True
        except Exception:
            pass

        if counts["unconfirmed_l3"] >= 10 and not tense_mood:
            pid = ctx.gatekeeper.create_proposal(
                agent_name=self.name,
                kind="memory_curation",
                title=f"Skrzynka wiedzy: {counts['unconfirmed_l3']} faktów L3 czeka na zatwierdzenie",
                detail="Przejrzyj lub zatwierdź masowo w Pamięć i Dreaming → Skrzynka wiedzy.",
                scope="HOUSEHOLD",
                recipient="household",
                priority=3,
                dedup_key=f"mem_unconf:{dt.date.today().isoformat()}",
                dedup_hours=48,
                payload=counts,
            )
            if pid is not None:
                proposals += 1

        ctx.event_bus.emit(
            "memory_health_snapshot",
            source_agent=self.name,
            scope="HOUSEHOLD",
            payload=counts,
        )
        return AgentRunResult(
            summary=(
                f"L3 do zatwierdzenia: {counts['unconfirmed_l3']} • czaty na L2: {counts['uncompressed_chats']} "
                f"• L2 na L3: {counts['l2_pending_l3']} • brak wektorów: {counts['missing_vec']}"
                + (" (taktownie wstrzymano przypomnienia P3 — spadek nastroju)." if tense_mood else ".")
            ),
            events_emitted=1,
            proposals_created=proposals,
            state_update={"queues": counts, "tactful_quiet": tense_mood},
        )


class HomeOpsAgent(BaseDomainAgent):
    name = "home_ops"
    display_name = "Agent Domu, Trybów HA i Infrastruktury"
    icon = "🏠"
    description = "Nadzoruje tryby domu (HA/HPS), proponuje tryb Wakacje/Wyjście przed rodzinnym wyjazdem z kalendarza oraz pilnuje stanu mostków i stref audio."
    priority = 1
    default_interval_minutes = 30
    uses_llm = "CPU (0 LLM)"
    subscribes = ("trip_detected", "household_presence_forecast_updated")

    def run_periodic(self, ctx: AgentContext, *, force: bool = False) -> AgentRunResult:
        today = dt.date.today()
        trips: list[dict[str, Any]] = []
        if ctx.redis_client is not None:
            try:
                raw = ctx.redis_client.get(REDIS_PRESENCE_FORECAST_KEY)
                if raw:
                    trips = list(json.loads(raw.decode("utf-8") if isinstance(raw, (bytes, bytearray)) else str(raw)).get("trips") or [])
            except Exception:
                trips = []
        if not trips:
            try:
                with ctx.pg._tx() as cur:
                    cur.execute("SELECT state_json FROM agent_configs WHERE agent_name = 'calendar'")
                    row = cur.fetchone()
                    if row and row[0]:
                        trips = list((_parse_jsonb(row[0], {}).get("presence_forecast") or {}).get("trips") or [])
            except Exception:
                trips = []

        cur_ha_mode = "day"
        if ctx.proactive_monitor is not None and hasattr(ctx.proactive_monitor, "broker"):
            try:
                pol = ctx.proactive_monitor.broker.current_policy_snapshot()
                cur_ha_mode = str(pol.get("ha_house_mode") or "day").lower()
            except Exception:
                pass

        proposals = 0
        imminent_family_trips = 0
        for tr in trips:
            if float(tr.get("factor", 1.0)) > 0.15 or int(tr.get("days") or 1) < 2:
                continue
            try:
                t_start = dt.date.fromisoformat(str(tr["start_date"])[:10])
            except Exception:
                continue
            days_until = (t_start - today).days
            if 0 <= days_until <= 1:
                imminent_family_trips += 1
                if cur_ha_mode not in ("holiday", "away"):
                    pid = ctx.gatekeeper.create_proposal(
                        agent_name=self.name,
                        kind="ha_mode_suggestion",
                        title=f"Wyjazd rodzinny („{tr.get('title')}”): przełącz dom w tryb Wakacje",
                        detail=(
                            f"Wykryto wyjazd całej rodziny ({tr.get('start_date')}–{tr.get('end_date')}). "
                            f"Obecny tryb HA to „{cur_ha_mode}” — 1 kliknięcie przełączy na „holiday” (ciche powiadomienia na Signal)."
                        ),
                        scope="HOUSEHOLD",
                        recipient="household",
                        priority=1,
                        dedup_key=f"ha_vacation:{tr.get('start_date')}:{tr.get('title')}",
                        dedup_hours=48,
                        payload={"target_mode": "holiday", "trip": tr},
                    )
                    if pid is not None:
                        proposals += 1

        return AgentRunResult(
            summary=f"Tryb HA: {cur_ha_mode} • nadchodzące wyjazdy rodzinne (≤24h): {imminent_family_trips} • propozycje: {proposals}.",
            proposals_created=proposals,
            state_update={"ha_mode": cur_ha_mode, "imminent_family_trips": imminent_family_trips},
        )


DEFAULT_AGENT_CLASSES: tuple[type[BaseDomainAgent], ...] = (
    CalendarAgent,
    HomeOpsAgent,
    PantryShoppingAgent,
    FinanceAgent,
    CommsAgent,
    SentimentAgent,
    MemoryCuratorAgent,
)


# ---------------------------------------------------------------------------
# Coordinator (shared by 24/7 Scheduler + Admin UI + MCP)
# ---------------------------------------------------------------------------


class DomainAgentCoordinator:
    """Manages agent configs, Event Bus dispatch, priority ordering, single-flight locks, and UI telemetry."""

    def __init__(
        self,
        pg: Any,
        *,
        redis_client: Any = None,
        calendar: CalendarConnector | None = None,
        sentiment_engine: Any = None,
        proactive_monitor: Any = None,
        proactive_broker: Any = None,
        job_tracker: BackgroundJobTracker | None = None,
        on_shopping_changed: Callable[[], None] | None = None,
        source: str = "orchestrator",
    ) -> None:
        self.pg = pg
        self.redis = redis_client
        self.calendar = calendar
        self.sentiment_engine = sentiment_engine
        self.proactive_monitor = proactive_monitor
        self.job_tracker = job_tracker
        self.source = source
        self.event_bus = AgentEventBus(pg, redis_client=redis_client)
        self.gatekeeper = ProactiveGatekeeper(
            pg,
            on_shopping_changed=on_shopping_changed,
            proactive_broker=proactive_broker,
        )
        self.agents: dict[str, BaseDomainAgent] = {cls.name: cls() for cls in DEFAULT_AGENT_CLASSES}
        self._defaults_seeded = False

    def ensure_defaults(self) -> None:
        if self._defaults_seeded:
            return
        with self.pg._tx() as cur:
            for ag in self.agents.values():
                cur.execute(
                    """
                    INSERT INTO agent_configs (agent_name, enabled, interval_minutes, priority)
                    VALUES (%s, TRUE, %s, %s)
                    ON CONFLICT (agent_name) DO NOTHING
                    """,
                    (ag.name, int(ag.default_interval_minutes), int(ag.priority)),
                )
        self._defaults_seeded = True

    def _load_config(self, agent_name: str) -> dict[str, Any]:
        self.ensure_defaults()
        with self.pg._tx() as cur:
            cur.execute(
                """
                SELECT agent_name, enabled, interval_minutes, priority, config_json, state_json,
                       last_run_at, last_status, last_summary, last_error,
                       runs_count, events_handled, llm_calls_count
                FROM agent_configs
                WHERE agent_name = %s
                """,
                (agent_name,),
            )
            r = cur.fetchone()
            if r is None:
                ag = self.agents[agent_name]
                return {
                    "agent_name": ag.name,
                    "enabled": True,
                    "interval_minutes": ag.default_interval_minutes,
                    "priority": ag.priority,
                    "config": {},
                    "state": {},
                    "last_run_at": None,
                    "last_status": "idle",
                    "last_summary": "",
                    "last_error": "",
                    "runs_count": 0,
                    "events_handled": 0,
                    "llm_calls_count": 0,
                }
            return {
                "agent_name": str(r[0]),
                "enabled": bool(r[1]),
                "interval_minutes": int(r[2] or 30),
                "priority": int(r[3] or 2),
                "config": _parse_jsonb(r[4], {}),
                "state": _parse_jsonb(r[5], {}),
                "last_run_at": r[6],
                "last_status": str(r[7] or "idle"),
                "last_summary": str(r[8] or ""),
                "last_error": str(r[9] or ""),
                "runs_count": int(r[10] or 0),
                "events_handled": int(r[11] or 0),
                "llm_calls_count": int(r[12] or 0),
            }

    def update_config(
        self,
        agent_name: str,
        *,
        enabled: bool | None = None,
        interval_minutes: int | None = None,
    ) -> dict[str, Any]:
        if agent_name not in self.agents:
            raise ValueError(f"Nieznany agent: {agent_name}")
        self.ensure_defaults()
        sets: list[str] = ["updated_at = NOW()"]
        params: list[Any] = []
        if enabled is not None:
            sets.append("enabled = %s")
            params.append(bool(enabled))
        if interval_minutes is not None:
            sets.append("interval_minutes = %s")
            params.append(max(5, min(1440, int(interval_minutes))))
        params.append(agent_name)
        with self.pg._tx() as cur:
            cur.execute(f"UPDATE agent_configs SET {', '.join(sets)} WHERE agent_name = %s", tuple(params))
        cfg = self._load_config(agent_name)
        return {
            "ok": True,
            "agent_name": agent_name,
            "enabled": cfg["enabled"],
            "interval_minutes": cfg["interval_minutes"],
        }

    def run_agent(
        self,
        agent_name: str,
        *,
        trigger_type: str = "manual",
        event: Mapping[str, Any] | None = None,
        force: bool = False,
    ) -> dict[str, Any]:
        if agent_name not in self.agents:
            raise ValueError(f"Nieznany agent: {agent_name}")
        self.ensure_defaults()
        ag = self.agents[agent_name]
        cfg = self._load_config(agent_name)
        if not force and not cfg["enabled"]:
            return {"ok": True, "skipped": True, "reason": "disabled", "agent_name": agent_name}

        lock_key = f"agent_{agent_name}"
        owner = f"{self.source}:{lock_key}:{time.time_ns()}"
        with schedule_single_flight(self.redis, lock_key, owner, ttl_s=600) as acquired:
            if not acquired:
                return {"ok": True, "skipped": True, "reason": "already_running", "agent_name": agent_name}

            t0 = time.monotonic()
            started_at = dt.datetime.now(dt.timezone.utc)
            trig_eid = int(event["event_id"]) if event and event.get("event_id") else None

            def _execute(cancel_ev: Any = None) -> AgentRunResult:
                ctx = AgentContext(
                    pg=self.pg,
                    event_bus=self.event_bus,
                    gatekeeper=self.gatekeeper,
                    redis_client=self.redis,
                    calendar=self.calendar,
                    sentiment_engine=self.sentiment_engine,
                    proactive_monitor=self.proactive_monitor,
                    job_tracker=self.job_tracker,
                    cancel_event=cancel_ev,
                    state=dict(cfg.get("state") or {}),
                )
                if event is not None:
                    return ag.handle_event(ctx, event)
                return ag.run_periodic(ctx, force=force)

            res: AgentRunResult | None = None
            err_msg = ""
            try:
                if self.job_tracker is not None:
                    with self.job_tracker.track(
                        kind=f"agent_{ag.name}",
                        label=f"{ag.icon} {ag.display_name}",
                        detail=f"Wyzwalacz: {trigger_type}" + (f" ({event.get('event_type')})" if event else ""),
                        tab="system",
                        subtab="jobs",
                        severity="blue",
                        model=ag.uses_llm,
                        model_key="gemma" if "Gemma" in ag.uses_llm else "cpu",
                        stage=ag.display_name,
                        record_recent=(trigger_type == "manual"),
                    ) as jh:
                        res = _execute(cancel_ev=jh.as_cancel_event())
                        jh.finish_detail = res.summary
                        if res.events_emitted or res.proposals_created:
                            jh.record_recent = True
                else:
                    res = _execute()
            except JobCancelledError:
                res = AgentRunResult(summary="Zatrzymano ręcznie.", status="cancelled")
            except Exception as exc:
                log.warning("Domain agent %s failed: %s", agent_name, exc)
                err_msg = str(exc)[:400]
                res = AgentRunResult(summary=f"Błąd: {err_msg}", status="error")

            dur_ms = int(round((time.monotonic() - t0) * 1000))
            assert res is not None
            new_state = dict(cfg.get("state") or {})
            if res.state_update:
                new_state.update(res.state_update)

            with self.pg._tx() as cur:
                cur.execute(
                    """
                    UPDATE agent_configs
                    SET state_json = %s::jsonb,
                        last_run_at = NOW(),
                        last_status = %s,
                        last_summary = %s,
                        last_error = %s,
                        runs_count = runs_count + 1,
                        events_handled = events_handled + %s,
                        llm_calls_count = llm_calls_count + %s,
                        updated_at = NOW()
                    WHERE agent_name = %s
                    """,
                    (
                        json.dumps(new_state, ensure_ascii=False, default=str),
                        res.status,
                        res.summary[:400],
                        err_msg,
                        1 if event is not None else 0,
                        int(res.llm_calls),
                        agent_name,
                    ),
                )
                cur.execute(
                    """
                    INSERT INTO agent_runs (
                        agent_name, trigger_type, trigger_event_id, status, started_at,
                        finished_at, duration_ms, events_emitted, proposals_created, llm_calls, summary, error
                    )
                    VALUES (%s, %s, %s, %s, %s, NOW(), %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        agent_name,
                        trigger_type,
                        trig_eid,
                        res.status,
                        started_at,
                        dur_ms,
                        int(res.events_emitted),
                        int(res.proposals_created),
                        int(res.llm_calls),
                        res.summary[:400],
                        err_msg,
                    ),
                )

            if trig_eid is not None and res.status in ("ok", "preempted"):
                self.event_bus.mark_processed(trig_eid, agent_name)

            return {
                "ok": res.status != "error",
                "agent_name": agent_name,
                "status": res.status,
                "summary": res.summary,
                "duration_ms": dur_ms,
                "events_emitted": res.events_emitted,
                "proposals_created": res.proposals_created,
                "error": err_msg or None,
                "details": res.details,
            }

    def dispatch_pending_events(self, *, max_per_agent: int = 10) -> dict[str, int]:
        """Deliver queued Event Bus messages to subscribed enabled agents (ordered by priority)."""
        self.ensure_defaults()
        dispatched = 0
        ordered_agents = sorted(self.agents.values(), key=lambda a: (a.priority, a.name))
        for ag in ordered_agents:
            if not ag.subscribes:
                continue
            cfg = self._load_config(ag.name)
            if not cfg["enabled"]:
                continue
            pending = self.event_bus.fetch_unprocessed(ag.name, ag.subscribes, limit=max_per_agent)
            for ev in pending:
                if ev.get("source_agent") == ag.name:
                    self.event_bus.mark_processed(int(ev["event_id"]), ag.name)
                    continue
                out = self.run_agent(ag.name, trigger_type="event", event=ev, force=False)
                if not out.get("skipped"):
                    dispatched += 1
        return {"dispatched": dispatched}

    def tick(self) -> dict[str, Any]:
        """One 24/7 scheduler tick: drain reactive events first, then run any due periodic agent."""
        self.ensure_defaults()
        ev_res = self.dispatch_pending_events()
        ran: list[dict[str, Any]] = []
        now_utc = dt.datetime.now(dt.timezone.utc)
        ordered_agents = sorted(self.agents.values(), key=lambda a: (a.priority, a.name))

        for ag in ordered_agents:
            # SentimentAgent already has its own dedicated 15m loop in scheduler; let coordinator skip
            # duplicate scheduled sentiment runs unless manually triggered or stale (> 2x interval).
            cfg = self._load_config(ag.name)
            if not cfg["enabled"]:
                continue
            iv_sec = max(60, int(cfg["interval_minutes"] or ag.default_interval_minutes) * 60)
            if ag.name == "sentiment":
                iv_sec = max(iv_sec * 2, 1800)
            last_at = cfg.get("last_run_at")
            is_due = last_at is None
            if last_at is not None:
                if last_at.tzinfo is None:
                    last_at = last_at.replace(tzinfo=dt.timezone.utc)
                is_due = (now_utc - last_at).total_seconds() >= iv_sec
            if is_due:
                out = self.run_agent(ag.name, trigger_type="schedule", force=False)
                if not out.get("skipped"):
                    ran.append({"agent": ag.name, "status": out.get("status"), "summary": out.get("summary")})
        return {"events_dispatched": ev_res["dispatched"], "agents_ran": ran}

    def get_presence_forecast(self) -> dict[str, Any]:
        if self.redis is not None:
            try:
                raw = self.redis.get(REDIS_PRESENCE_FORECAST_KEY)
                if raw:
                    txt = raw.decode("utf-8") if isinstance(raw, (bytes, bytearray)) else str(raw)
                    data = json.loads(txt)
                    if isinstance(data, dict):
                        return data
            except Exception:
                pass
        try:
            cfg = self._load_config("calendar")
            pf = (cfg.get("state") or {}).get("presence_forecast")
            if isinstance(pf, dict):
                return pf
        except Exception:
            pass
        return {"baseline_residents": 3, "trips_count": 0, "trips": [], "daily_factors": {}}

    def get_overview(self, *, include_vaults: bool = False) -> dict[str, Any]:
        self.ensure_defaults()
        skills_by_agent: dict[str, list[str]] = {}
        try:
            from prompts import loader as prompt_loader  # noqa: PLC0415

            if hasattr(prompt_loader, "list_skills_by_agent"):
                skills_by_agent = prompt_loader.list_skills_by_agent()
        except Exception:
            skills_by_agent = {}

        agents_list: list[dict[str, Any]] = []
        for ag in sorted(self.agents.values(), key=lambda a: (a.priority, a.name)):
            cfg = self._load_config(ag.name)
            last_at = cfg.get("last_run_at")
            agents_list.append(
                {
                    "agent_name": ag.name,
                    "display_name": ag.display_name,
                    "icon": ag.icon,
                    "description": ag.description,
                    "priority": int(cfg["priority"]),
                    "priority_label": f"P{int(cfg['priority'])}",
                    "uses_llm": ag.uses_llm,
                    "subscribes": list(ag.subscribes),
                    "skills": list(skills_by_agent.get(ag.name) or ()),
                    "enabled": bool(cfg["enabled"]),
                    "interval_minutes": int(cfg["interval_minutes"]),
                    "last_run_at": last_at.isoformat() if last_at else None,
                    "last_status": cfg["last_status"],
                    "last_summary": cfg["last_summary"],
                    "last_error": cfg["last_error"],
                    "runs_count": int(cfg["runs_count"]),
                    "events_handled": int(cfg["events_handled"]),
                    "llm_calls_count": int(cfg["llm_calls_count"]),
                }
            )

        pf = self.get_presence_forecast()
        vac_pol = evaluate_vacation_shopping_policy(pf)
        cross_workflows = [
            {
                "id": "vacation_blocks_shopping",
                "flow": "📅 CalendarAgent → 🥫 PantryShoppingAgent",
                "title": "Blokada zakupów podczas / tuż przed wakacjami",
                "status": "active" if (vac_pol["block_all"] or vac_pol["block_perishables"]) else "armed",
                "detail": vac_pol["reason"] or "Uzbrojona — wyjazd rodzinny (0% obecności) wstrzymuje planowanie zakupów, a ≤3 dni przed wyjazdem blokuje świeże produkty.",
            },
            {
                "id": "vacation_ha_mode",
                "flow": "📅 CalendarAgent → 🏠 HomeOpsAgent",
                "title": "Tryb domu „Wakacje” przed wyjazdem rodzinnym",
                "status": "armed",
                "detail": "Gdy wyjazd całej rodziny zaczyna się w ciągu 24 h, proponuje 1 kliknięciem przełączenie HA w tryb holiday.",
            },
            {
                "id": "trip_bills_ahead",
                "flow": "📅 CalendarAgent → 💳 FinanceAgent",
                "title": "Rachunki stałe przypadające w trakcie wyjazdu",
                "status": "armed",
                "detail": "Wykrywa rachunki z terminem w oknie nadchodzącego wyjazdu (≤10 dn.) i przypomina o opłaceniu przed wyjazdem.",
            },
            {
                "id": "receipt_to_pantry",
                "flow": "💳 FinanceAgent / Paragony → 🥫 PantryShoppingAgent",
                "title": "Paragon (ilość/waga) → prognoza spiżarni → lista zakupów",
                "status": "armed",
                "detail": "Każdy nowy paragon (Lidl/Biedronka/Signal) aktualizuje tempo zużycia z korektą o wyjazdy z kalendarza.",
            },
            {
                "id": "comms_to_shopping_and_calendar",
                "flow": "💬 CommsAgent → 🥫 PantryShoppingAgent + 📅 CalendarAgent",
                "title": "Prośby zakupowe i nieplanowane terminy z czatów",
                "status": "armed",
                "detail": "Wyłapuje prośby zakupowe i nieujęte terminy w czatach bez naruszania izolacji sejfów PRIVATE:*.",
            },
            {
                "id": "sentiment_tactful_quiet",
                "flow": "💚 SentimentAgent → 🛡️ ProactiveGatekeeper + 🧠 MemoryCurator",
                "title": "Taktowna cisza przy spadku nastroju w domu",
                "status": "armed",
                "detail": "Przy wyraźnym spadku atmosfery (trend ≤ -0.18) wstrzymuje niepilne przypomnienia porządkowe P3.",
            },
        ]

        proposals = self.gatekeeper.list_proposals(status="pending", include_vaults=include_vaults, limit=150)
        events = self.event_bus.list_recent(limit=35, include_vaults=include_vaults)
        with self.pg._tx() as cur:
            cur.execute(
                """
                SELECT run_id, agent_name, trigger_type, trigger_event_id, status, started_at,
                       duration_ms, events_emitted, proposals_created, llm_calls, summary, error
                FROM agent_runs
                ORDER BY run_id DESC
                LIMIT 30
                """
            )
            runs = [
                {
                    "run_id": int(r[0]),
                    "agent_name": str(r[1]),
                    "trigger_type": str(r[2]),
                    "trigger_event_id": int(r[3]) if r[3] is not None else None,
                    "status": str(r[4]),
                    "started_at": r[5].isoformat() if r[5] else None,
                    "duration_ms": int(r[6] or 0),
                    "events_emitted": int(r[7] or 0),
                    "proposals_created": int(r[8] or 0),
                    "llm_calls": int(r[9] or 0),
                    "summary": str(r[10] or ""),
                    "error": str(r[11] or ""),
                }
                for r in cur.fetchall()
            ]

        return {
            "ok": True,
            "agents": agents_list,
            "concierge_skills": list(skills_by_agent.get("concierge") or ()),
            "skills_by_agent": skills_by_agent,
            "cross_agent_workflows": cross_workflows,
            "vacation_policy": vac_pol,
            "proposals": proposals,
            "pending_proposals_count": len(proposals),
            "events": events,
            "runs": runs,
            "presence_forecast": pf,
        }

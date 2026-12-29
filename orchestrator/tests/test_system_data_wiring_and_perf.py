"""Regression tests for full-system data wiring, privacy gates, MCP fixes, proactive checks, and perf caches.

Zero live Gemini calls, zero network calls, zero live DB mutations.
"""

from __future__ import annotations

import datetime as dt
import unittest
from contextlib import contextmanager
from typing import Any
from unittest.mock import patch

from orchestrator.calendar_service import resolve_target_write_calendar
from orchestrator.classifier import RouteDecision, RouteTarget, agenda_horizon_days, is_daily_agenda_query
from orchestrator.connectors import CalendarEvent
from orchestrator.egress import EgressGuard
from orchestrator.fast_retrieval import RetrievalBundle
from orchestrator.ha_client import DEFAULT_HA_TOOLS_SCHEMA, HomeAssistantClient
from orchestrator.household_ledger import ExpenseManager, ShoppingListManager
from orchestrator.llm_client import LocalLLMClient
from orchestrator.mcp_server import AlfredMemoryMCPServer, normalize_mcp_config
from orchestrator.message_bridges import BridgeHealthMonitor
from orchestrator.privacy import HouseMode, L3Fact, PrivacyState
from orchestrator.proactive import ProactiveMonitor, TravelTimeEstimator
from orchestrator.safety import SafetyPolicy
from orchestrator.scheduler import CronSchedule
from orchestrator.storage import _MutationTrackingCursor
from orchestrator.streaming import GeminiClient
from orchestrator.turn_handler import TurnHandler


class _FakeInnerCursor:
    def __init__(self, rowcount: int = 0) -> None:
        self.rowcount = rowcount
        self.executed: list[tuple[str, Any]] = []

    def execute(self, sql: str, params: Any = None) -> None:
        self.executed.append((sql, params))

    def executemany(self, sql: str, seq: Any) -> None:
        self.executed.append((sql, seq))


class _FakeLocalLLM(LocalLLMClient):
    def __init__(self, reply: str = "Lokalna odpowiedź.", tool_calls: list[dict[str, Any]] | None = None) -> None:
        super().__init__()
        self.reply = reply
        self.tool_calls = list(tool_calls or [])
        self.calls: list[dict[str, Any]] = []

    def run_skill(self, skill_name: str, inputs: dict[str, Any], **_kw: Any) -> dict[str, Any]:
        self.calls.append({"skill": skill_name, "inputs": inputs, "kw": _kw})
        if self.tool_calls:
            tc = self.tool_calls.pop(0)
            return {"choices": [{"message": {"content": "", "tool_calls": [tc]}}]}
        return {"choices": [{"message": {"content": self.reply, "tool_calls": []}}]}


class _FakeGemini(GeminiClient):
    def __init__(self) -> None:
        super().__init__(egress=EgressGuard(), api_key="fake-key-must-never-be-called")
        self.calls: list[Any] = []

    def stream_answer(self, *args: Any, **kwargs: Any):
        self.calls.append((args, kwargs))
        yield "CLOUD_CALLED"


class _FakeLedgerCursor:
    def __init__(self, pg: "_FakeLedgerPg") -> None:
        self.pg = pg
        self._rows: list[tuple[Any, ...]] = []
        self.rowcount = 0

    def execute(self, sql: str, params: Any = None) -> None:
        s = " ".join(sql.split())
        now = dt.datetime.now(dt.timezone.utc)
        if s.startswith("INSERT INTO memory_l3"):
            self.pg.l3_sql_inserts.append((s, params))
            self._rows = [(500 + len(self.pg.l3_sql_inserts),)]
            self.rowcount = 1
        elif s.startswith("INSERT INTO shopping_items"):
            self._rows = [
                (
                    99,
                    str(params[0]),
                    str(params[1]),
                    str(params[2]),
                    str(params[3]),
                    str(params[4]),
                    str(params[5]),
                    str(params[6]),
                    "open",
                    str(params[7]),
                    params[8],
                    str(params[9]),
                    str(params[10]),
                    str(params[11]),
                    str(params[12]),
                    None,
                    now,
                    None,
                    now,
                )
            ]
            self.rowcount = 1
        elif s.startswith("INSERT INTO expenses"):
            eff_d = params[9] if isinstance(params[9], dt.date) else dt.date.today()
            row = (
                88,
                str(params[0]),
                float(params[1]),
                str(params[2]),
                str(params[3]),
                str(params[4]),
                str(params[5]),
                str(params[6]),
                eff_d,
                str(params[10]),
                params[14],
                params[16],
                params[17],
                [],
                None,
                str(params[24] or ""),
                now,
                now,
                str(params[8] or "wspolne"),
                str(params[11] or "purchases"),
                str(params[12] or "other"),
                str(params[13] or ""),
                params[18],
                str(params[19] or ""),
                params[20],
                params[21],
                params[22],
                "",
                "",
                [],
            )
            self.pg.last_expense_row = row
            self._rows = [(88,)]
            self.rowcount = 1
        elif s.startswith("SELECT e.expense_id,") and "FROM expenses e" in s:
            last = getattr(self.pg, "last_expense_row", None)
            self._rows = [last] if last is not None else []
            self.rowcount = len(self._rows)
        else:
            self._rows = []

    def fetchall(self) -> list[tuple[Any, ...]]:
        return list(self._rows)

    def fetchone(self) -> tuple[Any, ...] | None:
        return self._rows[0] if self._rows else None


class _FakeLedgerPg:
    def __init__(self) -> None:
        self.l3_sql_inserts: list[tuple[str, Any]] = []
        self.reminders_saved: list[dict[str, Any]] = []
        self.expense_rows = [
            {
                "expense_id": 10,
                "title": "Zakupy Lidl",
                "amount": 142.50,
                "currency": "PLN",
                "category": "zakupy",
                "merchant": "Lidl",
                "paid_by": "przemek",
                "beneficiary": "household",
                "expense_date": "2026-11-15",
                "scope": "HOUSEHOLD",
                "items": [
                    {"name": "Pieluchy Pampers", "qty": 2, "unit": "opak", "price": 49.99},
                    {"name": "Banany", "qty": 1.35, "unit": "kg", "price": 9.45},
                ],
            }
        ]
        self.recurring_rows = [
            {
                "recurring_id": 5,
                "title": "Czynsz",
                "amount": 980.0,
                "is_variable_amount": False,
                "currency": "PLN",
                "category": "dom",
                "merchant": "Wspólnota",
                "paid_by": "przemek",
                "beneficiary": "household",
                "cadence": "monthly",
                "next_due_date": (dt.date.today() - dt.timedelta(days=2)).isoformat(),
                "remind_days_before": 0,
                "auto_log": False,
                "active": True,
                "scope": "HOUSEHOLD",
            },
            {
                "recurring_id": 6,
                "title": "Rachunek za prąd",
                "amount": None,
                "is_variable_amount": True,
                "currency": "PLN",
                "category": "media",
                "merchant": "Tauron",
                "paid_by": "marta",
                "beneficiary": "household",
                "cadence": "monthly",
                "next_due_date": dt.date.today().isoformat(),
                "remind_days_before": 0,
                "auto_log": False,
                "active": True,
                "scope": "HOUSEHOLD",
            },
        ]

    @contextmanager
    def _tx(self):
        yield _FakeLedgerCursor(self)

    def create_reminder(self, **kwargs: Any) -> int:
        self.reminders_saved.append(kwargs)
        return len(self.reminders_saved)

    def log_action(self, **kwargs: Any) -> None:
        pass

    def fetch_recent_uncompressed_l1(self, *, zone: str | None = None, minutes: int = 120, limit: int = 12) -> list[dict[str, Any]]:
        return [
            {
                "ts": "2026-12-28T11:50:00+01:00",
                "zone": zone or "salon",
                "speaker": "marta",
                "text": "Pamiętaj odebrać paczkę z paczkomatu przed osiemnastą.",
            }
        ]

    def search_memory_l1(self, query: str, *, zone: str | None = None, limit: int = 8) -> list[dict[str, Any]]:
        return self.fetch_recent_uncompressed_l1(zone=zone, limit=limit)


class TestSystemDataWiringAndPerf(unittest.TestCase):
    def test_calendar_write_private_hint_never_falls_back_to_household(self) -> None:
        sources = [
            {
                "calendar_id": 1,
                "name": "Wspólny",
                "source_type": "google",
                "access_mode": "read_write",
                "category": "shared",
                "scope": "HOUSEHOLD",
                "owner_id": "household",
                "enabled": True,
                "account_status": "connected",
            }
        ]
        cal = resolve_target_write_calendar(
            sources,
            target_hint="wspólny",
            requester_id="przemek",
            allowed_scopes=("HOUSEHOLD",),
        )
        self.assertEqual(cal["calendar_id"], 1)

        with self.assertRaises(PermissionError):
            resolve_target_write_calendar(
                sources,
                target_hint="prywatny",
                requester_id="przemek",
                allowed_scopes=("HOUSEHOLD",),
            )
        with self.assertRaises(PermissionError):
            resolve_target_write_calendar(
                sources,
                target_hint="służbowy",
                requester_id="przemek",
                allowed_scopes=("HOUSEHOLD", "PRIVATE:przemek"),
            )

    def test_ledger_l3_sync_uses_valid_fact_date_source_and_overdue_recurring_reminders(self) -> None:
        pg = _FakeLedgerPg()
        sm = ShoppingListManager(pg)
        sm.add_item("Masło", quantity="2 kostki", store="Lidl", scope="HOUSEHOLD", added_by="przemek")
        self.assertTrue(pg.l3_sql_inserts)
        # SQL CHECK constraint allows ONLY ('semantic','source','manual','created')
        self.assertIn("'source'", pg.l3_sql_inserts[-1][0])

        em = ExpenseManager(pg)
        em.add_expense(title="Lidl", amount=85.5, merchant="Lidl", paid_by="przemek", beneficiary="household", scope="HOUSEHOLD")
        self.assertIn("'source'", pg.l3_sql_inserts[-1][0])

        em.list_recurring = lambda **kw: list(pg.recurring_rows)  # type: ignore[method-assign]
        due = em.materialize_due_recurring()
        self.assertEqual(len(due["upcoming_reminders"]), 2)
        statuses = {r["title"]: r["status"] for r in due["upcoming_reminders"]}
        self.assertEqual(statuses["Czynsz"], "overdue")
        self.assertEqual(statuses["Rachunek za prąd"], "due_today")
        var_rem = next(r for r in due["upcoming_reminders"] if r["title"] == "Rachunek za prąd")
        self.assertTrue(var_rem["is_variable_amount"])

    def test_expense_llm_context_includes_settlement_recurring_and_receipt_items(self) -> None:
        pg = _FakeLedgerPg()
        em = ExpenseManager(pg)
        em.get_analytics = lambda **kw: {  # type: ignore[method-assign]
            "month": kw.get("month") or "2026-11",
            "total_pln": 142.5,
            "one_off_pln": 142.5,
            "recurring_actual_pln": 0.0,
            "prev_month_total_pln": 100.0,
            "expenses_count": 1,
            "recurring_active_count": 2,
            "recurring_monthly_commitment_pln": 980.0,
            "recurring_variable_count": 1,
            "by_category": [{"category": "zakupy", "amount": 142.5, "pct": 100, "count": 1}],
            "by_payer": [{"paid_by": "przemek", "label": "Przemek", "amount": 142.5, "pct": 100, "count": 1}],
            "settlement": {
                "shared_total_pln": 142.5,
                "shared_paid_przemek_pln": 142.5,
                "shared_paid_marta_pln": 0.0,
                "transfer_amount_pln": 71.25,
                "transfer_from": "Marta",
                "transfer_to": "Przemek",
            },
        }
        em.list_recurring = lambda **kw: list(pg.recurring_rows)  # type: ignore[method-assign]
        em.list_expenses = lambda **kw: list(pg.expense_rows)  # type: ignore[method-assign]

        ctx_str = em.format_for_llm_context(
            allowed_scopes=("HOUSEHOLD",),
            query="Ile wydaliśmy na pieluchy w listopadzie i ile wynosi rozliczenie?",
        )
        self.assertIn("2026-11", ctx_str)
        self.assertIn("71,25", ctx_str)
        self.assertIn("Czynsz", ctx_str)
        self.assertIn("Pieluchy Pampers", ctx_str)
        self.assertIn("49,99", ctx_str)

    def test_agenda_horizon_and_domain_context_layer0_local_privacy_gate(self) -> None:
        self.assertTrue(is_daily_agenda_query("Co mamy w przyszłym tygodniu w kalendarzu?"))
        self.assertEqual(agenda_horizon_days("Co mamy w przyszłym tygodniu?"), 14)
        self.assertEqual(agenda_horizon_days("Jakie spotkania w tym miesiącu?"), 31)

        llm = _FakeLocalLLM(reply="W listopadzie wydaliśmy 142.50 zł.")
        gem = _FakeGemini()
        handler = TurnHandler(local_llm=llm, safety=SafetyPolicy(), gemini=gem)
        privacy = PrivacyState(mode=HouseMode.SOLO_PRZEMEK, present_ids=frozenset({"przemek"}))

        captured_bodies: list[dict[str, Any]] = []

        def _fake_sse(_url: str, body: dict[str, Any], **_kw: Any):
            captured_bodies.append(body)
            yield "W listopadzie wydaliśmy 142.50 zł."

        with patch("orchestrator.turn_handler.stream_openai_sse", side_effect=_fake_sse):
            res = handler.handle_turn(
                question="Ile wydaliśmy w listopadzie?",
                requester_id="przemek",
                speaker_name="Przemek",
                zone="biuro",
                channel="public",
                privacy=privacy,
                voice_access="full",
                now_label="poniedziałek 28.12.2026 12:00",
                presence_label="Przemek (SOLO_PRZEMEK)",
                domain_context=[
                    {
                        "kind": "expenses",
                        "scope": "HOUSEHOLD",
                        "category": "finance",
                        "strict_local": True,
                        "content": "Wydatki 2026-11: 142.50 PLN\n" + ("• pozycja testowa\n" * 40),
                    }
                ],
                pre_decision=RouteDecision(RouteTarget.GEMINI_WITH_CONTEXT, "test", needs_house_context=True, allow_cloud=True),
            )
        self.assertEqual(res.route, RouteTarget.LOCAL_PRIVATE)
        self.assertEqual(res.backend, "bocian")
        self.assertEqual(len(gem.calls), 0, "Finance domain_context MUST NEVER be sent to Gemini cloud!")
        self.assertTrue(captured_bodies)
        full_prompt = " ".join(str(m.get("content") or "") for m in captured_bodies[0].get("messages") or [])
        self.assertIn('<data source="live_databases">', full_prompt)
        self.assertGreater(len(full_prompt), 600)

    def test_turn_handler_ha_get_state_create_reminder_and_private_shopping_guard(self) -> None:
        names = {t["function"]["name"] for t in DEFAULT_HA_TOOLS_SCHEMA}
        self.assertIn("ha_get_state", names)
        self.assertIn("create_reminder", names)

        pg = _FakeLedgerPg()
        llm = _FakeLocalLLM(
            reply="Ustawiłem przypomnienie.",
            tool_calls=[
                {
                    "id": "call_1",
                    "function": {
                        "name": "create_reminder",
                        "arguments": '{"title": "Odebrać leki", "due_at": "2026-12-29T10:00", "location": "Apteka"}',
                    },
                }
            ],
        )
        ha = HomeAssistantClient(safety=SafetyPolicy())
        handler = TurnHandler(
            local_llm=llm,
            safety=SafetyPolicy(),
            pg=pg,
            ha_tools_schema=DEFAULT_HA_TOOLS_SCHEMA,
            tool_executor=ha.as_tool_executor(device_state_provider=lambda eid: {"state": "21.5", "unit": "°C"}),
        )
        privacy = PrivacyState(mode=HouseMode.FAMILY, present_ids=frozenset({"przemek", "marta"}))
        handler.handle_turn(
            question="Przypomnij mi jutro o 10 odebrać leki",
            requester_id="przemek",
            speaker_name="Przemek",
            zone="salon",
            channel="public",
            privacy=privacy,
            voice_access="full",
            now_label="poniedziałek 28.12.2026 12:00",
            presence_label="Rodzina (FAMILY)",
            pre_decision=RouteDecision(RouteTarget.LOCAL_HA, "reminder", needs_house_context=False, allow_cloud=False),
        )
        self.assertEqual(len(pg.reminders_saved), 1)
        self.assertEqual(pg.reminders_saved[0]["title"], "Odebrać leki")

        # Private shopping write in FAMILY public channel MUST be blocked (never leaks into HOUSEHOLD!)
        llm2 = _FakeLocalLLM(
            reply="Nie mogę zapisać do prywatnego sejfu w trybie wspólnym.",
            tool_calls=[
                {
                    "id": "call_2",
                    "function": {
                        "name": "update_shopping_list",
                        "arguments": '{"action": "add", "item": "Prezent dla Marty", "private": true}',
                    },
                }
            ],
        )
        handler2 = TurnHandler(local_llm=llm2, safety=SafetyPolicy(), pg=pg, ha_tools_schema=DEFAULT_HA_TOOLS_SCHEMA)
        res2 = handler2.handle_turn(
            question="Dodaj prywatnie do zakupów prezent dla Marty",
            requester_id="przemek",
            speaker_name="Przemek",
            zone="salon",
            channel="public",
            privacy=privacy,
            voice_access="full",
            now_label="poniedziałek 28.12.2026 12:00",
            presence_label="Rodzina (FAMILY)",
            pre_decision=RouteDecision(RouteTarget.LOCAL_HA, "shopping", needs_house_context=False, allow_cloud=False),
        )
        self.assertEqual(res2.tool_results, [])
        self.assertIn("prywatn", res2.text.lower())

    def test_mcp_fixes_search_memory_agenda_sentiment_isolation_and_ledger_writes(self) -> None:
        pg = _FakeLedgerPg()
        seen_sentiment_vaults: list[bool] = []

        def _fake_query_sentiment_overview(**kw: Any) -> dict[str, Any]:
            seen_sentiment_vaults.append(bool(kw.get("include_vaults")))
            return {
                "filters": {"category": kw.get("category", "all"), "days": kw.get("days", 30)},
                "summary": {"total": 3, "mood_index_0_100": 72, "avg_score": 0.44},
                "by_category": [],
                "by_speaker": [],
                "by_chat": [],
                "timeline": [],
            }

        pg.query_sentiment_overview = _fake_query_sentiment_overview  # type: ignore[attr-defined]
        pg.admin_memory_stats = lambda *, include_vaults=False: {"vaults_accessible": include_vaults, "l3": {"total": 5}}  # type: ignore[attr-defined]

        class _StubRetriever:
            def retrieve(self, **kwargs: Any) -> RetrievalBundle:
                self.last_kwargs = kwargs
                return RetrievalBundle(
                    pre_decision=RouteDecision(RouteTarget.LOCAL_PRIVATE, "test", True, False),
                    allowed_scopes=["HOUSEHOLD"],
                    eff_allowed_l3=[L3Fact(fact_id=7, scope="HOUSEHOLD", content="Romek chodzi na basen", owner_id="przemek", category="events", source_date="2026-12-20")],
                    kg_relations=[{"subject": "Romek", "predicate": "chodzi_na", "object": "Basen", "scope": "HOUSEHOLD"}],
                    domain_context=[{"kind": "shopping_list", "scope": "HOUSEHOLD", "content": "Mleko owsiane"}],
                    recent_l1=[{"ts": "2026-12-28T11:50:00", "zone": "salon", "speaker": "marta", "text": "Odbierz paczkę"}],
                )

        class _Ctx:
            debug_mode = True
            retriever = _StubRetriever()

            def __init__(self, p: Any) -> None:
                self.pg = p

            def proactive_overview(self, *, days: int = 2, include_vaults: bool | None = None, include_notifications: bool = True) -> dict[str, Any]:
                return {
                    "policy": {"house_mode": "FAMILY"},
                    "upcoming": [{"kind": "calendar", "title": "Basen"}],
                    "action_digests": [{"chat_name": "Przedszkole", "summary": "Przynieść strój"}],
                    "urgent_shopping": [{"name": "Mleko owsiane"}],
                    "due_recurring": [{"title": "Czynsz", "status": "overdue"}],
                }

        ctx = _Ctx(pg)
        cfg = normalize_mcp_config({"enabled": True, "read_only": False, "allow_vaults": False, "token": ""})
        mcp = AlfredMemoryMCPServer(ctx, config_provider=lambda: cfg)

        sr = mcp.call_tool("alfred_search_memory", {"query": "basen"})
        self.assertFalse(sr["isError"], sr["content"][0]["text"])
        self.assertEqual(sr["structuredContent"]["l3_facts"][0]["source_date"], "2026-12-20")
        self.assertEqual(sr["structuredContent"]["kg_relations"][0]["subject"], "Romek")
        self.assertEqual(len(sr["structuredContent"]["domain_context"]), 1)
        self.assertEqual(len(sr["structuredContent"]["recent_l1"]), 1)

        ag = mcp.call_tool("alfred_get_agenda", {"days": 7})
        self.assertFalse(ag["isError"])
        self.assertEqual(len(ag["structuredContent"]["digests"]), 1)
        self.assertEqual(len(ag["structuredContent"]["urgent_shopping"]), 1)
        self.assertEqual(len(ag["structuredContent"]["due_recurring"]), 1)

        sent = mcp.call_tool("alfred_get_sentiment_summary", {"days": 7})
        self.assertFalse(sent["isError"])
        self.assertEqual(seen_sentiment_vaults, [False])
        self.assertFalse(sent["structuredContent"]["vaults_included"])

        ms = mcp.call_tool("alfred_memory_stats", {})
        self.assertFalse(ms["structuredContent"]["vaults_accessible"])

        sh = mcp.call_tool("alfred_shopping_list", {"action": "add", "item": "Chleb", "quantity": "1"})
        self.assertFalse(sh["isError"], sh["content"][0]["text"])
        ex = mcp.call_tool("alfred_expenses", {"action": "add", "title": "Piekarnia", "amount": 18.0, "paid_by": "marta"})
        self.assertFalse(ex["isError"], ex["content"][0]["text"])

        r_shop = mcp.read_resource("alfred://shopping/list")
        self.assertEqual(r_shop["contents"][0]["uri"], "alfred://shopping/list")
        r_exp = mcp.read_resource("alfred://expenses/summary")
        self.assertEqual(r_exp["contents"][0]["uri"], "alfred://expenses/summary")

    def test_mutation_cursor_skips_invalidation_on_noop_update(self) -> None:
        touched_noop: set[str] = set()
        noop_cur = _MutationTrackingCursor(_FakeInnerCursor(rowcount=0), touched_noop)
        noop_cur.execute("UPDATE proactive_reminders SET status = 'expired' WHERE status = 'pending' AND expires_at < NOW()")
        self.assertEqual(touched_noop, set(), "No-op UPDATE (rowcount=0) MUST NOT thrash Redis agenda cache!")

        touched_real: set[str] = set()
        real_cur = _MutationTrackingCursor(_FakeInnerCursor(rowcount=2), touched_real)
        real_cur.execute("UPDATE proactive_reminders SET status = 'expired' WHERE id = 1")
        self.assertIn("agenda", touched_real)

    def test_cron_schedule_15min_window_and_allday_calendar_midnight_skip(self) -> None:
        cs = CronSchedule(hourly_minute=5, nightly_hour=3, nightly_minute=0, weekly_weekday=6, weekly_hour=3, weekly_minute=30)
        t1 = dt.datetime(2026, 12, 28, 3, 7)
        self.assertIn("nightly", cs.due_jobs(t1))
        t2 = dt.datetime(2026, 12, 28, 3, 9)
        self.assertNotIn("nightly", cs.due_jobs(t2))

        all_day_ev = CalendarEvent(
            uid="ad-1",
            summary="Urodziny Romka",
            start=dt.datetime(2026, 12, 28, 0, 0),
            end=dt.datetime(2026, 12, 29, 0, 0),
            all_day=True,
            owner="household",
            scope="HOUSEHOLD",
        )

        class _StubCal:
            ics_urls = ("http://stub.local/cal.ics",)

            def upcoming_events(self, **kw: Any) -> list[CalendarEvent]:
                return [all_day_ev]

        dispatched_alerts: list[Any] = []

        class _FakeDispatchRes:
            deduplicated = False
            status = "dispatched"

            def to_dict(self) -> dict[str, Any]:
                return {"status": "dispatched"}

        class _StubBroker:
            def dispatch(self, alert: Any, *, now: Any = None) -> Any:
                dispatched_alerts.append(alert)
                return _FakeDispatchRes()

        mon = ProactiveMonitor(broker=_StubBroker(), calendar=_StubCal(), travel=TravelTimeEstimator())
        mon.run_once(now=dt.datetime(2026, 12, 28, 0, 0))
        self.assertEqual(len(dispatched_alerts), 0, "All-day event must NOT alert at midnight!")
        mon.run_once(now=dt.datetime(2026, 12, 28, 8, 30))
        self.assertEqual(len(dispatched_alerts), 1)
        self.assertIn("Urodziny Romka", dispatched_alerts[0].title)

    def test_bridge_health_monitor_parallel_cache_and_persist_throttle(self) -> None:
        probes: list[str] = []
        persisted: list[str] = []

        class _StubMatrix:
            def probe_health(self, path: str) -> tuple[bool, int, str]:
                probes.append(path)
                return True, 200, "OK"

        class _StubStore:
            def upsert_bridge_health(self, *, bridge_name: str, status: str, details: dict[str, Any]) -> None:
                persisted.append(bridge_name)

        bm = BridgeHealthMonitor(matrix_client=_StubMatrix(), store=_StubStore(), cache_ttl_s=20.0, persist_interval_s=120.0)
        res1 = bm.check_all()
        self.assertEqual(len(res1), 3)
        self.assertEqual(len(probes), 3)
        self.assertEqual(len(persisted), 3)

        res2 = bm.check_all()
        self.assertEqual(len(res2), 3)
        self.assertEqual(len(probes), 3)
        self.assertEqual(len(persisted), 3)

        bm.check_all(force=True)
        self.assertEqual(len(probes), 6)


if __name__ == "__main__":
    unittest.main()

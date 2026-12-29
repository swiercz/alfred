"""Unit tests for Event-Driven Domain Agents, Presence/Trip Forecasting, Pantry Forecaster, MCP & UI wiring."""

from __future__ import annotations

import datetime as dt
import unittest
from pathlib import Path
from unittest.mock import MagicMock

from orchestrator.connectors import CalendarEvent
from orchestrator.domain_agents import (
    DEFAULT_AGENT_CLASSES,
    build_household_presence_forecast,
    evaluate_vacation_shopping_policy,
    extract_chat_calendar_cue,
    extract_chat_shopping_items,
)
from orchestrator.mcp_server import AlfredMemoryMCPServer, normalize_mcp_config
from orchestrator.pantry_agent import canonicalize_grocery_item, classify_purchase_pattern, forecast_product_runout
from prompts import loader as prompt_loader


class PantryCanonicalizerAndForecasterTests(unittest.TestCase):
    def test_canonicalizes_polish_supermarket_items_and_filters_non_consumables(self) -> None:
        milk = canonicalize_grocery_item("MLEKO WYPASIONE UHT 3,2% 1L", quantity=3, unit="szt")
        self.assertIsNotNone(milk)
        assert milk is not None
        self.assertEqual(milk["canonical_name"], "mleko")
        self.assertEqual(milk["category"], "nabiał")
        self.assertTrue(milk["perishable"])
        self.assertEqual(milk["norm_quantity"], 3.0)
        self.assertEqual(milk["norm_unit"], "l")

        coffee = canonicalize_grocery_item("KAWA ZIARNISTA LAVAZZA 1KG", quantity=1, unit="szt")
        assert coffee is not None
        self.assertEqual(coffee["canonical_name"], "kawa")
        self.assertFalse(coffee["perishable"])
        self.assertEqual(coffee["norm_quantity"], 1.0)
        self.assertEqual(coffee["norm_unit"], "kg")

        diapers = canonicalize_grocery_item("PIELUCHY PAMPERS 4 52SZT", quantity=1, unit="op")
        assert diapers is not None
        self.assertEqual(diapers["canonical_name"], "pieluchy")
        self.assertEqual(diapers["category"], "dziecko")
        self.assertEqual(diapers["norm_quantity"], 52.0)

        spice = canonicalize_grocery_item("KAMIS POSYPKA TRUFLOWA 30G", quantity=1, unit="szt")
        assert spice is not None
        self.assertEqual(spice["canonical_name"], "przyprawy")
        self.assertEqual(spice["category"], "spiżarnia")
        self.assertFalse(spice["perishable"])

        # Non-consumable lines must return None
        self.assertIsNone(canonicalize_grocery_item("TORBA REKLAMÓWKA DUŻA", quantity=1))
        self.assertIsNone(canonicalize_grocery_item("RABAT LIDL PLUS -5,00", quantity=1))
        self.assertIsNone(canonicalize_grocery_item("KAUCJA BUTELKA ZWROTNA", quantity=1))

        # Learned alias lookup wins with 0 ms LLM
        alias_hit = canonicalize_grocery_item(
            "XYZ WEIRD CODE 500ML",
            quantity=2,
            unit="szt",
            alias_lookup={
                "xyz weird code 500ml": {
                    "canonical_name": "oliwa",
                    "display_name": "Oliwa / Olej",
                    "category": "spiżarnia",
                    "perishable": False,
                    "default_unit": "l",
                }
            },
        )
        assert alias_hit is not None
        self.assertEqual(alias_hit["canonical_name"], "oliwa")
        self.assertEqual(alias_hit["norm_quantity"], 1.0)  # 2 * 500ml = 1.0 l
        self.assertEqual(alias_hit["matched_by"], "alias")

    def test_quantity_weighted_runout_and_solo_vs_family_trip_adjustments(self) -> None:
        # Normal usage: 1 L milk every 3 days (0.333 L/day).
        # On Jan 10 bought 3 L -> without trips lasts 9 days (until Jan 19).
        purchases = [
            {"purchased_at": dt.date(2027, 1, 1), "quantity": 1.0},
            {"purchased_at": dt.date(2027, 1, 4), "quantity": 1.0},
            {"purchased_at": dt.date(2027, 1, 7), "quantity": 1.0},
            {"purchased_at": dt.date(2027, 1, 10), "quantity": 3.0},
        ]
        base = forecast_product_runout(
            purchases=purchases,
            perishable=True,
            presence_forecast={},
            today=dt.date(2027, 1, 10),
        )
        self.assertEqual(base["estimated_runout_date"], dt.date(2027, 1, 19))
        self.assertEqual(base["trip_adjustment_days"], 0.0)
        self.assertGreaterEqual(base["confidence"], 0.85)

        # Solo trip: Przemek away 3 days (Jan 11-13 -> factor 0.67 -> saves 1 full household-day!)
        solo_pf = {
            "baseline_residents": 3,
            "daily_factors": {"2027-01-11": 0.67, "2027-01-12": 0.67, "2027-01-13": 0.67},
            "trips": [
                {
                    "title": "Przemek: Warszawa",
                    "start_date": "2027-01-11",
                    "end_date": "2027-01-13",
                    "factor": 0.67,
                }
            ],
        }
        with_solo = forecast_product_runout(
            purchases=purchases,
            perishable=True,
            presence_forecast=solo_pf,
            today=dt.date(2027, 1, 10),
        )
        self.assertEqual(with_solo["estimated_runout_date"], dt.date(2027, 1, 20))
        self.assertEqual(with_solo["trip_adjustment_days"], 1.0)
        self.assertIn("Przemek: Warszawa", with_solo["trip_adjustment_note"])

        # Family trip: whole family away Jan 12-18 (7 days, factor 0.0) -> pushes runout by +7 days!
        fam_days = {(dt.date(2027, 1, 12) + dt.timedelta(days=i)).isoformat(): 0.0 for i in range(7)}
        fam_pf = {
            "baseline_residents": 3,
            "daily_factors": fam_days,
            "trips": [
                {
                    "title": "Ferie w górach",
                    "start_date": "2027-01-12",
                    "end_date": "2027-01-18",
                    "factor": 0.0,
                }
            ],
        }
        with_fam = forecast_product_runout(
            purchases=purchases,
            perishable=True,
            presence_forecast=fam_pf,
            today=dt.date(2027, 1, 10),
        )
        self.assertEqual(with_fam["estimated_runout_date"], dt.date(2027, 1, 26))
        self.assertEqual(with_fam["trip_adjustment_days"], 7.0)

        # Single bulk purchase of 12L milk (typical 2L / 3.5d) -> ~21 days, not 3.5 days!
        bulk_milk = forecast_product_runout(
            purchases=[{"purchased_at": dt.date(2026, 12, 28), "quantity": 12.0}],
            default_cadence_days=3.5,
            typical_purchase_qty=2.0,
            perishable=True,
            presence_forecast={},
            today=dt.date(2026, 12, 28),
        )
        self.assertEqual(bulk_milk["days_until_runout"], 21.0)

    def test_perishable_pre_trip_warning(self) -> None:
        # Bread bought Jan 8 (cadence 3d -> runs out Jan 11), family leaves Jan 12 -> warns!
        purchases = [{"purchased_at": dt.date(2027, 1, 8), "quantity": 1.0}]
        fam_pf = {
            "baseline_residents": 3,
            "daily_factors": {"2027-01-12": 0.0, "2027-01-13": 0.0, "2027-01-14": 0.0},
            "trips": [
                {
                    "title": "Wyjazd rodzinny",
                    "start_date": "2027-01-12",
                    "end_date": "2027-01-14",
                    "factor": 0.0,
                }
            ],
        }
        res = forecast_product_runout(
            purchases=purchases,
            manual_cadence_days=3.0,
            perishable=True,
            presence_forecast=fam_pf,
            today=dt.date(2027, 1, 10),
        )
        self.assertIn("Świeży produkt przed wyjazdem", res["trip_adjustment_note"])

    def test_purchase_pattern_classifies_one_off_rare_and_recurring_items(self) -> None:
        today = dt.date(2026, 12, 28)
        # 1. Toys, gifts, tools, board games -> one_off (never forecasted!)
        for item_name in ("Gra lotti karotti", "Zestaw kosmomobil", "Fabryka dlugopisow clementoni", "Lin pral raspberry", "Elektronarzed", "Parkside wiertarka"):
            fc = forecast_product_runout(
                purchases=[{"purchased_at": dt.date(2026, 12, 22), "quantity": 1.0}],
                display_name=item_name,
                is_core_staple=False,
                today=today,
            )
            self.assertEqual(fc["detected_pattern"], "one_off", msg=item_name)
            self.assertIsNone(fc["estimated_runout_date"])
            self.assertIsNone(fc["days_until_runout"])

        # 1b. Multi-store gap on perishable staple (e.g. bread bought at Lidl 88 days apart!)
        # Must NOT pretend 1 loaf lasts 88 days or demote fresh bread to 'rare'!
        fc_bread_gap = forecast_product_runout(
            purchases=[
                {"purchased_at": dt.date(2026, 10, 1), "quantity": 1.0},
                {"purchased_at": dt.date(2026, 12, 28), "quantity": 1.0},
            ],
            default_cadence_days=3.0,
            perishable=True,
            display_name="Chleb",
            is_core_staple=True,
            today=today,
        )
        self.assertEqual(fc_bread_gap["detected_pattern"], "recurring")
        self.assertEqual(fc_bread_gap["estimated_runout_date"], dt.date(2026, 12, 31))
        self.assertIn("innych sklepach", fc_bread_gap["reasoning"])

        # 2. Single purchase of non-core food (holiday duck, halibut, specialty spice, tonic) -> rare (waits for 2nd buy!)
        fc_duck = forecast_product_runout(
            purchases=[{"purchased_at": dt.date(2026, 12, 22), "quantity": 1.0}],
            display_name="Filet piersi kacz",
            is_core_staple=False,
            today=today,
        )
        self.assertEqual(fc_duck["detected_pattern"], "rare")
        self.assertIsNone(fc_duck["estimated_runout_date"])

        # 3. Buying a generic item a 2nd time 10 days later auto-promotes to recurring!
        fc_kaszka = forecast_product_runout(
            purchases=[
                {"purchased_at": dt.date(2026, 12, 18), "quantity": 1.0},
                {"purchased_at": dt.date(2026, 12, 28), "quantity": 1.0},
            ],
            display_name="High protein kaszka",
            is_core_staple=False,
            today=today,
        )
        self.assertEqual(fc_kaszka["detected_pattern"], "recurring")
        self.assertEqual(fc_kaszka["estimated_runout_date"], dt.date(2027, 1, 7))

        # 4. Very infrequent purchases (avg interval > 45 days) stay rare!
        pat_slow, _ = classify_purchase_pattern(
            display_name="Przyprawy / Posypki",
            purchases=[
                {"purchased_at": dt.date(2026, 9, 1), "quantity": 1.0},
                {"purchased_at": dt.date(2026, 11, 20), "quantity": 1.0},
            ],
            is_core_staple=False,
            today=today,
        )
        self.assertEqual(pat_slow, "rare")

        # 5. Dormant item (bought twice 7d apart, then silent for 65 days) demotes to rare!
        pat_dormant, _ = classify_purchase_pattern(
            display_name="Kaszka",
            purchases=[
                {"purchased_at": dt.date(2026, 10, 15), "quantity": 1.0},
                {"purchased_at": dt.date(2026, 10, 22), "quantity": 1.0},
            ],
            is_core_staple=False,
            today=today,
        )
        self.assertEqual(pat_dormant, "rare")

        # 6. Manual user override always takes precedence
        pat_ov, _ = classify_purchase_pattern(
            display_name="Gra lotti karotti",
            purchases=[{"purchased_at": dt.date(2026, 12, 22), "quantity": 1.0}],
            override_pattern="recurring",
            is_core_staple=False,
            today=today,
        )
        self.assertEqual(pat_ov, "recurring")

        # 7. Real Lidl receipt items canonicalization: Radamer -> ser_zolty, Worki60lFlex&Strong -> worki_na_smieci
        rad = canonicalize_grocery_item("Serenada Ser Radamer", quantity=1, unit="szt")
        assert rad is not None
        self.assertEqual(rad["canonical_name"], "ser_zolty")
        bags = canonicalize_grocery_item("Worki60lFlex&Strong", quantity=1, unit="szt")
        assert bags is not None
        self.assertEqual(bags["canonical_name"], "worki_na_smieci")


class CalendarPresenceAndCommsIntentTests(unittest.TestCase):
    def test_presence_forecast_distinguishes_solo_trip_family_trip_and_regular_meetings(self) -> None:
        now = dt.datetime(2026, 12, 28, 15, 0)
        events = [
            CalendarEvent(
                uid="e1",
                summary="Databricks Certified Data Analyst Associate",
                start=dt.datetime(2026, 12, 29, 10, 0),
                end=dt.datetime(2026, 12, 29, 11, 35),
                all_day=False,
                concerns=("przemek",),
            ),
            CalendarEvent(
                uid="e1b",
                summary="Manicure hybrydowy — NSN studio paznokci",
                start=dt.datetime(2026, 12, 29, 18, 0),
                end=dt.datetime(2026, 12, 29, 19, 30),
                all_day=False,
                location="ul. Warszawska 12, Poznań",
                concerns=("marta",),
            ),
            CalendarEvent(
                uid="e2",
                summary="Przemek: Warszawa",
                start=dt.datetime(2027, 1, 11, 0, 0),
                end=dt.datetime(2027, 1, 14, 0, 0),  # exclusive DTEND -> Jan 11-13
                all_day=True,
                concerns=("przemek",),
            ),
            CalendarEvent(
                uid="e3",
                summary="Wakacje nad morzem",
                start=dt.datetime(2027, 1, 20, 0, 0),
                end=dt.datetime(2027, 1, 23, 0, 0),  # exclusive DTEND -> Jan 20-22
                all_day=True,
                concerns=("household",),
            ),
        ]
        pf = build_household_presence_forecast(events, now=now, baseline_residents=3, horizon_days=30)
        self.assertEqual(pf["trips_count"], 2)  # Databricks meeting is NOT a trip!
        self.assertEqual(pf["daily_factors"]["2027-01-11"], 0.67)
        self.assertEqual(pf["daily_factors"]["2027-01-13"], 0.67)
        self.assertNotIn("2027-01-14", pf["daily_factors"])
        self.assertEqual(pf["daily_factors"]["2027-01-20"], 0.0)
        self.assertEqual(pf["daily_factors"]["2027-01-22"], 0.0)

    def test_comms_extracts_polish_shopping_intents(self) -> None:
        self.assertEqual(
            extract_chat_shopping_items("Kup proszę mleko i chleb wracając z pracy"),
            ["mleko", "chleb"],
        )
        self.assertEqual(
            extract_chat_shopping_items("Skończył się papier toaletowy!"),
            ["papier toaletowy"],
        )
        self.assertEqual(extract_chat_shopping_items("O której będziesz dzisiaj w domu?"), [])

    def test_vacation_shopping_policy_blocks_active_and_imminent_family_vacations(self) -> None:
        active_pf = {
            "baseline_residents": 3,
            "daily_factors": {"2027-07-10": 0.0, "2027-07-11": 0.0, "2027-07-12": 0.0},
            "trips": [
                {"title": "Wakacje w Chorwacji", "start_date": "2027-07-10", "end_date": "2027-07-17", "days": 8, "factor": 0.0}
            ],
        }
        pol_active = evaluate_vacation_shopping_policy(active_pf, today=dt.date(2027, 7, 11))
        self.assertTrue(pol_active["block_all"])
        self.assertTrue(pol_active["block_perishables"])
        self.assertIn("Chorwacji", pol_active["reason"])

        # 2 days before family vacation -> blocks perishables, keeps non-perishable dry goods allowed
        pol_pre = evaluate_vacation_shopping_policy(active_pf, today=dt.date(2027, 7, 8))
        self.assertFalse(pol_pre["block_all"])
        self.assertTrue(pol_pre["block_perishables"])
        self.assertIn("świeżych", pol_pre["reason"])

        # Solo trip never blocks family shopping
        solo_pf = {
            "baseline_residents": 3,
            "daily_factors": {"2027-07-10": 0.67, "2027-07-11": 0.67},
            "trips": [
                {"title": "Przemek: Warszawa", "start_date": "2027-07-10", "end_date": "2027-07-11", "days": 2, "factor": 0.67}
            ],
        }
        pol_solo = evaluate_vacation_shopping_policy(solo_pf, today=dt.date(2027, 7, 10))
        self.assertFalse(pol_solo["block_all"])
        self.assertFalse(pol_solo["block_perishables"])

    def test_comms_extracts_calendar_appointment_cues(self) -> None:
        cue1 = extract_chat_calendar_cue("Wizyta u dentysty jutro o 15:00 z Romkiem")
        self.assertIsNotNone(cue1)
        assert cue1 is not None
        self.assertEqual(cue1["keyword"], "wizyta")
        self.assertIn("jutro", cue1["date_cue"])
        cue2 = extract_chat_calendar_cue("Zebranie w przedszkolu 14.01 o 17:30")
        self.assertIsNotNone(cue2)
        self.assertIsNone(extract_chat_calendar_cue("Jak minął dzień w pracy?"))

    def test_prompts_skills_organized_by_agent_directory_and_backward_compatible(self) -> None:
        by_agent = prompt_loader.list_skills_by_agent()
        expected_agents = {
            "concierge",
            "home_ops",
            "calendar",
            "finance",
            "pantry_shopping",
            "comms",
            "sentiment",
            "memory_curator",
        }
        self.assertEqual(set(by_agent.keys()), expected_agents)
        all_skills = prompt_loader.list_skills()
        self.assertEqual(len(all_skills), 19)
        self.assertEqual(sum(len(v) for v in by_agent.values()), 19)

        # Both short name and agent-qualified name resolve identically
        sk_short = prompt_loader.load_skill("house-control")
        sk_full = prompt_loader.load_skill("home_ops/house-control")
        self.assertEqual(sk_short.name, "house-control")
        self.assertEqual(sk_short.agent, "home_ops")
        self.assertEqual(sk_short.path, sk_full.path)
        self.assertEqual(prompt_loader.load_skill("receipt-reading").agent, "finance")
        self.assertEqual(prompt_loader.load_skill("gemini-voice-answer").agent, "concierge")

    def test_mcp_exposes_agents_and_pantry_tools_with_readonly_guard(self) -> None:
        self.assertEqual(len(DEFAULT_AGENT_CLASSES), 7)
        ctx = MagicMock()
        ctx.debug_mode = False
        ctx.ext.run_domain_agent.return_value = {"ok": True, "agent_name": "home_ops"}
        ctx.ext._domain_agents_coordinator.return_value.get_overview.return_value = {"ok": True, "agents": []}

        cfg_ro = normalize_mcp_config({"enabled": True, "read_only": True, "allow_vaults": False, "token": "t1"})
        mcp_ro = AlfredMemoryMCPServer(ctx, config_provider=lambda: cfg_ro)
        listed_ro = [t["name"] for t in mcp_ro.handle_jsonrpc({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]["tools"]]
        self.assertIn("alfred_pantry_forecast", listed_ro)
        self.assertIn("alfred_agents_status", listed_ro)
        self.assertNotIn("alfred_run_agent", listed_ro)
        res_ro = mcp_ro.call_tool("alfred_run_agent", {"agent_name": "home_ops"})
        self.assertTrue(res_ro["isError"])

        cfg_rw = normalize_mcp_config({"enabled": True, "read_only": False, "allow_vaults": False, "token": "t1"})
        mcp_rw = AlfredMemoryMCPServer(ctx, config_provider=lambda: cfg_rw)
        res_rw = mcp_rw.call_tool("alfred_run_agent", {"agent_name": "home_ops"})
        self.assertFalse(res_rw["isError"])

    def test_admin_ui_agents_and_pantry_dom_wired(self) -> None:
        base = Path(__file__).resolve().parents[1] / "admin_static"
        html = (base / "index.html").read_text(encoding="utf-8")
        ws_js = (base / "workspace.js").read_text(encoding="utf-8")
        led_js = (base / "ledger.js").read_text(encoding="utf-8")
        app_js = (base / "app.js").read_text(encoding="utf-8")

        self.assertIn('shopping: ["list", "pantry", "analytics"]', app_js)
        self.assertIn("subpanel-shopping-analytics", html)
        self.assertIn("exp-basket-analytics-box", html)
        for dom_id in (
            "domain-agents-grid",
            "agent-cross-workflows-box",
            "agent-proposals-list",
            "agent-prop-filter-agent",
            "agent-prop-filter-kind",
            "agent-prop-filter-scope",
            "agent-events-tbody",
            "agent-runs-tbody",
            "btn-agents-refresh",
        ):
            self.assertIn(f'id="{dom_id}"', html)
            self.assertIn(f"#{dom_id}", ws_js)
        lk_js = (base / "list_kit.js").read_text(encoding="utf-8")
        self.assertIn('id: "agent-proposals-list"', lk_js)
        self.assertIn("/api/agents/proposals/bulk", lk_js)
        self.assertIn('id: "agent-events-tbody"', lk_js)
        self.assertIn('id: "agent-runs-tbody"', lk_js)
        for dom_id in (
            "subpanel-shopping-list",
            "subpanel-shopping-pantry",
            "pantry-trips-banner",
            "pantry-proposals-box",
            "pantry-products-tbody",
            "btn-pantry-recompute",
            "pantry-product-form",
            "pantry-alias-form",
        ):
            self.assertIn(f'id="{dom_id}"', html)
            if dom_id.startswith("subpanel-"):
                continue
            self.assertIn(f"#{dom_id}", led_js)

    def test_gatekeeper_bulk_resolve_proposals_accept_dismiss_and_vault_guard(self) -> None:
        from orchestrator.domain_agents import ProactiveGatekeeper

        gk = ProactiveGatekeeper(pg=MagicMock())
        called: list[tuple[int, str, bool]] = []

        def _fake_resolve(pid, *, action="accept", resolved_by="admin", include_vaults=False):
            if pid == 99 and not include_vaults:
                raise PermissionError("vault")
            called.append((int(pid), action, bool(include_vaults)))
            return {"ok": True, "proposal_id": pid, "status": "accepted" if action == "accept" else "dismissed"}

        gk.resolve_proposal = _fake_resolve  # type: ignore[method-assign]
        res = gk.bulk_resolve_proposals([10, 11, 99, 10], action="dismiss", include_vaults=False)
        self.assertEqual(res["resolved"], 2)
        self.assertEqual(res["failed"], 1)
        self.assertEqual(called, [(10, "dismiss", False), (11, "dismiss", False)])


if __name__ == "__main__":
    unittest.main()

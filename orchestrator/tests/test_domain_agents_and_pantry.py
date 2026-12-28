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
    extract_chat_shopping_items,
)
from orchestrator.mcp_server import AlfredMemoryMCPServer, normalize_mcp_config
from orchestrator.pantry_agent import canonicalize_grocery_item, forecast_product_runout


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

    def test_mcp_exposes_agents_and_pantry_tools_with_readonly_guard(self) -> None:
        self.assertEqual(len(DEFAULT_AGENT_CLASSES), 6)
        ctx = MagicMock()
        ctx.debug_mode = False
        ctx.ext.run_domain_agent.return_value = {"ok": True, "agent_name": "calendar"}
        ctx.ext._domain_agents_coordinator.return_value.get_overview.return_value = {"ok": True, "agents": []}

        cfg_ro = normalize_mcp_config({"enabled": True, "read_only": True, "allow_vaults": False, "token": "t1"})
        mcp_ro = AlfredMemoryMCPServer(ctx, config_provider=lambda: cfg_ro)
        listed_ro = [t["name"] for t in mcp_ro.handle_jsonrpc({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]["tools"]]
        self.assertIn("alfred_pantry_forecast", listed_ro)
        self.assertIn("alfred_agents_status", listed_ro)
        self.assertNotIn("alfred_run_agent", listed_ro)
        res_ro = mcp_ro.call_tool("alfred_run_agent", {"agent_name": "calendar"})
        self.assertTrue(res_ro["isError"])

        cfg_rw = normalize_mcp_config({"enabled": True, "read_only": False, "allow_vaults": False, "token": "t1"})
        mcp_rw = AlfredMemoryMCPServer(ctx, config_provider=lambda: cfg_rw)
        res_rw = mcp_rw.call_tool("alfred_run_agent", {"agent_name": "calendar"})
        self.assertFalse(res_rw["isError"])

    def test_admin_ui_agents_and_pantry_dom_wired(self) -> None:
        base = Path(__file__).resolve().parents[1] / "admin_static"
        html = (base / "index.html").read_text(encoding="utf-8")
        ws_js = (base / "workspace.js").read_text(encoding="utf-8")
        led_js = (base / "ledger.js").read_text(encoding="utf-8")
        app_js = (base / "app.js").read_text(encoding="utf-8")

        self.assertIn('shopping: ["list", "pantry"]', app_js)
        for dom_id in ("domain-agents-grid", "agent-proposals-list", "agent-events-tbody", "agent-runs-tbody", "btn-agents-refresh"):
            self.assertIn(f'id="{dom_id}"', html)
            self.assertIn(f"#{dom_id}", ws_js)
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


if __name__ == "__main__":
    unittest.main()

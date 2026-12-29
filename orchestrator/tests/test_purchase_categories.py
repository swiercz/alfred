"""Unit tests for granular Polish receipt & shopping item categorization and basket analytics."""

from __future__ import annotations

import unittest

from orchestrator.connectors import SignalConnector
from orchestrator.purchase_categories import (
    PURCHASE_ITEM_CATEGORIES,
    build_receipt_items_analytics,
    classify_purchase_item,
    summarize_single_receipt_categories,
)


class TestPurchaseCategories(unittest.TestCase):
    def test_real_polish_supermarket_pos_abbreviations(self) -> None:
        cases = [
            # Vegetables & fruits
            ("Ogórki ziel.dt.szt.", "warzywa_owoce"),
            ("Mandarynk.skrz.2.3kg", "warzywa_owoce"),
            ("Jabł Jonagold luz", "warzywa_owoce"),
            ("Pomidory kiścio. luz", "warzywa_owoce"),
            ("Banany luz", "warzywa_owoce"),
            ("Sałata lodowa szt.", "warzywa_owoce"),
            ("KapKiszona520 450g", "warzywa_owoce"),
            ("Pieczark 500g opa", "warzywa_owoce"),
            ("Cebula Żółta Luz", "warzywa_owoce"),
            ("Surówka colesław", "warzywa_owoce"),
            # Meat & cold cuts
            ("od Krajana Kabanoski", "mieso_wedliny"),
            ("FILET Z PIERSI KACZ.PEKIN MAP", "mieso_wedliny"),
            ("Sokołów Tatar wołowy", "mieso_wedliny"),
            ("Pure Filet z indyka", "mieso_wedliny"),
            ("Szynka surowa dojrz.", "mieso_wedliny"),
            ("Schab wędzony dymem", "mieso_wedliny"),
            # Fish & seafood
            ("ŁOSOŚ FILET Z/S D-TRYM", "ryby_owoce_morza"),
            ("HALIBUT FILET B/S OK.0,7-1,2KG", "ryby_owoce_morza"),
            ("Łosoś wędz. na zimno", "ryby_owoce_morza"),
            # Dairy & eggs (including Biedronka CamelCase abbreviations!)
            ("Mleko Łączka 3,2%", "nabial_jaja"),
            ("MleTwójKubek3,2 1l", "nabial_jaja"),
            ("MasłExtraMlDol200g", "nabial_jaja"),
            ("Masło Klar 500g", "nabial_jaja"),
            ("Masło Osełka", "nabial_jaja"),
            ("Jaja W Wyb L 10szt", "nabial_jaja"),
            ("Jaja k. zielononóżka", "nabial_jaja"),
            ("Bieluch Serek b/lakt", "nabial_jaja"),
            ("Piątnica Serek wiej.", "nabial_jaja"),
            ("Serenada Ser Radamer", "nabial_jaja"),
            ("Skyr owocowy 150g", "nabial_jaja"),
            ("High Protein kaszka", "nabial_jaja"),
            ("Mozzarella 220g", "nabial_jaja"),
            ("Wieluń Twarożek 450g", "nabial_jaja"),
            # Bakery
            ("Chleb drwala", "pieczywo"),
            ("ChlebPastReczZaw500g", "pieczywo"),
            ("BułkaPoznańska75g", "pieczywo"),
            ("Półbagietka110g", "pieczywo"),
            ("Bochen na zakwasie", "pieczywo"),
            # Pantry & spices
            ("KAMIS POSYPKA TRUFLOWO-SER 10G", "spizarnia_sypkie"),
            ("MąkaOrkiszoPlon1kg", "spizarnia_sypkie"),
            ("Drożdże 100g", "spizarnia_sypkie"),
            ("Kielecki Majonez", "spizarnia_sypkie"),
            ("Oliwa z oliwekChania", "spizarnia_sypkie"),
            # Sweets & snacks
            ("LIN PRAL RASPBERRY CORNET 200G", "slodycze_przekaski"),
            ("SOLID ŚLIWKA NAŁĘCZOWSKA 1KG", "slodycze_przekaski"),
            ("RogalWedel48g", "slodycze_przekaski"),
            ("Milka Św.Mikołaj 45g", "slodycze_przekaski"),
            ("Inspiracje ciastka 1", "slodycze_przekaski"),
            # Beverages
            ("Schwepp.NapójGaz.", "napoje"),
            ("OraHellCzZero1,25l", "napoje"),
            ("SokZCytrGoBio0,2L", "napoje"),
            # Household chemicals
            ("Worki60LFlex&Strong", "chemia_domowa"),
            ("Sidolux Płyn uniwer.", "chemia_domowa"),
            ("Fairy Płyn Cytrynowy", "chemia_domowa"),
            ("Spray do kuchni", "chemia_domowa"),
            ("Perwoll Płyn j. 75pr", "chemia_domowa"),
            # Toys & games
            ("GRA LOTTI KAROTTI", "zabawki_gry"),
            ("BS ZESTAW ŚW KOSMOMOBIL 112G", "zabawki_gry"),
            ("FABRYKA DŁUGOPISÓW CLEMENTONI", "zabawki_gry"),
            # Home / tools / appliances
            ("Wyrzynarka0522583", "dom_narzedzia_agd"),
            ("Elektronarzęd0522685", "dom_narzedzia_agd"),
            # Hygiene, baby, pharmacy, packaging
            ("Szampon Pantene 400ml", "higiena_kosmetyki"),
            ("Pieluchy Dada Extra Soft", "dziecko_niemowle"),
            ("Ibuprom Max 24 tabl", "apteka_zdrowie"),
            ("Kaucja PET(8774)", "kaucje_opakowania"),
            ("But Plastik kaucja", "kaucje_opakowania"),
        ]
        for raw, expected in cases:
            with self.subTest(raw=raw):
                self.assertEqual(classify_purchase_item(raw), expected)

    def test_manual_override_beats_auto_classification_and_persists_in_normalizer(self) -> None:
        self.assertEqual(classify_purchase_item("Banany luz", explicit="zabawki_gry"), "zabawki_gry")
        norm = SignalConnector.normalize_receipt_item(
            {"raw_name": "Niespodzianka", "amount": 25.0, "quantity": 1, "item_category": "zabawki_gry"}
        )
        assert norm is not None
        self.assertEqual(norm["item_category"], "zabawki_gry")
        self.assertEqual(norm["effective_category"], "zabawki_gry")
        self.assertEqual(norm["category_label"], "Zabawki i gry")
        self.assertEqual(norm["category_group"], "non_food")

    def test_build_receipt_items_analytics_food_nonfood_and_filters(self) -> None:
        expenses = [
            {
                "expense_id": 1,
                "merchant": "Lidl",
                "category": "spożywcze",
                "amount": 100.0,
                "expense_date": "2026-12-20",
                "items": [
                    {"name": "Banany luz", "amount": 10.0, "quantity": 1.5, "unit": "kg", "quantity_display": "1,5 kg"},
                    {"name": "Mleko 3,2%", "amount": 20.0, "quantity": 4, "unit": "szt.", "quantity_display": "4 szt."},
                    {"name": "Perwoll Płyn", "amount": 40.0, "quantity": 1, "unit": "szt.", "quantity_display": "1 szt."},
                    {"name": "GRA LOTTI KAROTTI", "amount": 30.0, "quantity": 1, "unit": "szt.", "quantity_display": "1 szt."},
                ],
            },
            {
                "expense_id": 2,
                "merchant": "Biedronka",
                "category": "spożywcze",
                "amount": 50.0,
                "expense_date": "2026-12-22",
                "items": [
                    {"name": "Szynka klasyczna", "amount": 50.0, "quantity": 1, "unit": "szt."},
                ],
            },
            {
                "expense_id": 3,
                "merchant": "Czynsz",
                "category": "dom i rachunki",
                "amount": 900.0,
                "expense_date": "2026-12-01",
                "items": [],
            },
        ]

        an = build_receipt_items_analytics(expenses)
        s = an["summary"]
        self.assertEqual(s["grand_items_pln"], 150.0)
        self.assertEqual(s["food_pln"], 80.0)
        self.assertEqual(s["non_food_pln"], 70.0)
        self.assertEqual(s["expenses_without_items_pln"], 900.0)
        self.assertEqual(s["receipts_with_items"], 2)
        self.assertGreaterEqual(len(PURCHASE_ITEM_CATEGORIES), 15)

        # Group filter: food only
        an_food = build_receipt_items_analytics(expenses, group_filter="food")
        self.assertEqual(an_food["summary"]["total_items_pln"], 80.0)
        self.assertTrue(all(c["group"] == "food" for c in an_food["by_category"]))

        # Merchant filter: Lidl only
        an_lidl = build_receipt_items_analytics(expenses, merchant_filter="Lidl")
        self.assertEqual(an_lidl["summary"]["grand_items_pln"], 100.0)
        self.assertEqual(an_lidl["summary"]["receipts_matched"], 1)

        # Multi-select merchant filter: Lidl,Biedronka (comma-separated)
        an_both = build_receipt_items_analytics(expenses, merchant_filter="Lidl,Biedronka")
        self.assertEqual(an_both["summary"]["grand_items_pln"], 150.0)
        self.assertEqual(an_both["summary"]["receipts_matched"], 2)

        # Multi-select group filter: food,non_food equals all groups
        an_both_grp = build_receipt_items_analytics(expenses, group_filter="food,non_food")
        self.assertEqual(an_both_grp["summary"]["total_items_pln"], 150.0)

        # Single receipt breakdown
        single = summarize_single_receipt_categories(expenses[0]["items"], merchant="Lidl")
        self.assertEqual(single[0]["id"], "chemia_domowa")
        self.assertEqual(single[0]["amount_pln"], 40.0)
        self.assertEqual(single[0]["pct"], 40.0)


if __name__ == "__main__":
    unittest.main()

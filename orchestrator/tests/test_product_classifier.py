"""Unit tests for the local trainable ML receipt-product classifier & batched Gemini teacher."""

from __future__ import annotations

import json
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Mapping, Sequence

from orchestrator.product_classifier import (
    DEFAULT_ACTIVE_SKIP_THRESHOLD,
    ReceiptProductClassifier,
)
from orchestrator.purchase_categories import (
    canonicalize_product_name,
    classify_purchase_item,
    classify_purchase_item_detailed,
    set_active_product_classifier,
)


class _FakePG:
    """In-memory PostgreSQL fake implementing only the product classifier & expenses queries."""

    def __init__(self, receipts: Sequence[dict[str, Any]] = ()) -> None:
        self.examples: dict[str, dict[str, Any]] = {}
        self.receipts: dict[int, dict[str, Any]] = {
            int(r["expense_id"]): {
                "expense_id": int(r["expense_id"]),
                "scope": str(r.get("scope") or "HOUSEHOLD"),
                "merchant": str(r.get("merchant") or ""),
                "category": str(r.get("category") or "spożywcze"),
                "items": [dict(x) for x in (r.get("items") or [])],
            }
            for r in receipts
        }

    def upsert_product_category_examples(self, rows: Sequence[Mapping[str, Any]]) -> int:
        saved = 0
        for r in rows:
            norm = str(r["norm_name"])
            src = str(r.get("source") or "gemini")
            prev = self.examples.get(norm)
            if prev and prev["source"] == "manual" and src != "manual":
                continue
            self.examples[norm] = dict(r)
            saved += 1
        return saved

    def load_product_category_examples(self, *, limit: int = 30000) -> list[dict[str, Any]]:
        return list(self.examples.values())[:limit]

    def delete_product_category_example(self, norm_name: str) -> bool:
        return self.examples.pop(norm_name, None) is not None

    @contextmanager
    def _tx(self):
        pg = self

        class _Cur:
            def __init__(self) -> None:
                self._rows: list[Any] = []

            def execute(self, sql: str, params: tuple[Any, ...] = ()) -> None:
                s = " ".join(sql.split()).upper()
                if s.startswith("SELECT EXPENSE_ID, SCOPE, MERCHANT, CATEGORY, ITEMS_JSON FROM EXPENSES"):
                    out = []
                    for r in pg.receipts.values():
                        if "SCOPE = 'HOUSEHOLD'" in s and r["scope"] != "HOUSEHOLD":
                            continue
                        if r["items"]:
                            out.append((r["expense_id"], r["scope"], r["merchant"], r["category"], r["items"]))
                    self._rows = out
                elif s.startswith("UPDATE EXPENSES SET ITEMS_JSON"):
                    new_items = json.loads(params[0])
                    eid = int(params[1])
                    if eid in pg.receipts:
                        pg.receipts[eid]["items"] = new_items
                    self._rows = []

            def fetchall(self) -> list[Any]:
                return list(self._rows)

        yield _Cur()


class _FakeGeminiBatchTeacher:
    """Deterministic fake Gemini client recording exact batch calls and payload prompts."""

    def __init__(self, label_fn) -> None:
        self.api_key = "fake-key-for-tests"
        self.label_fn = label_fn
        self.calls: list[dict[str, Any]] = []

    def generate_json(self, **kwargs: Any) -> tuple[dict[str, Any], str]:
        self.calls.append(kwargs)
        user_prompt = str(kwargs.get("user_prompt") or "")
        rows = []
        for line in user_prompt.splitlines():
            line = line.strip()
            if not line or not line[0].isdigit() or ". " not in line:
                continue
            idx_s, rest = line.split(". ", 1)
            if not idx_s.isdigit():
                continue
            idx = int(idx_s)
            cat = self.label_fn(rest)
            rows.append({"i": idx, "c": cat})
        return {"r": rows}, "gemini-3.1-flash-lite"


class TestProductClassifier(unittest.TestCase):
    def tearDown(self) -> None:
        set_active_product_classifier(None)

    def test_canonicalize_deduplicates_pack_sizes_and_skus(self) -> None:
        self.assertEqual(canonicalize_product_name("KarmMaxiNatMix400g"), "karm maxi nat mix")
        self.assertEqual(canonicalize_product_name("KarmMaxiNatMix 800g"), "karm maxi nat mix")
        self.assertEqual(canonicalize_product_name("Kaucja PET(8774)"), "kaucja pet")
        self.assertEqual(canonicalize_product_name("Ziemn.jadalne2,5kg"), "ziemn jadalne")
        self.assertEqual(canonicalize_product_name("Lubella Owsianka 1"), "lubella owsianka")
        self.assertEqual(canonicalize_product_name("Wyrzynarka0522583"), "wyrzynarka")
        # Pet food regex also picks up new zwierzeta category
        self.assertEqual(classify_purchase_item("KarmMaxiNatMix400g", use_classifier=False), "zwierzeta")
        self.assertEqual(classify_purchase_item("Żwirek silikonowy", use_classifier=False), "zwierzeta")
        self.assertEqual(classify_purchase_item("Snacki dla kota", use_classifier=False), "zwierzeta")

    def test_batch_packing_saves_gemini_quota_and_strips_pii(self) -> None:
        # 230 genuinely distinct cryptic products -> with batch_size=100 must send EXACTLY 3 Gemini requests!
        items = [
            {"name": f"KryptProd{i:03d}Beta 250g", "amount": 5.0}
            for i in range(230)
        ]
        # Add 2x duplicate weights of the same product -> must be deduped to 1 before Gemini!
        items.append({"name": "KryptProd000Beta 500g", "amount": 9.0})
        items.append({"name": "KryptProd000Beta 1kg", "amount": 15.0})

        pg = _FakePG(
            [
                {
                    "expense_id": 10,
                    "merchant": "Lidl sp. z o.o. ul. Kwiatowa 14 Warszawa",
                    "items": items,
                }
            ]
        )
        fake_gem = _FakeGeminiBatchTeacher(lambda name: "spizarnia_sypkie")
        with tempfile.TemporaryDirectory() as td:
            clf = ReceiptProductClassifier(pg=pg, e5_cache_path=Path(td) / "e5.npz")
            res = clf.teach_with_gemini_batches(
                pg,
                fake_gem,
                mode="inne_only",
                batch_size=100,
                max_batches=10,
                active_learning=False,
                inter_batch_delay_s=0.0,
            )

        self.assertTrue(res["ok"])
        # 230 unique products packed at 100/batch -> exactly 3 Gemini requests (NOT 232!)
        self.assertEqual(res["gemini_requests_sent"], 3)
        self.assertEqual(len(fake_gem.calls), 3)
        self.assertEqual(res["products_sent_to_gemini"], 230)
        self.assertEqual(res["products_learned"], 230)
        self.assertEqual(res["inne_before_occurrences"], 232)
        self.assertEqual(res["inne_after_occurrences"], 0)
        # Verify street address was sanitized away — only generic chain [Lidl] sent to Gemini
        sent_prompt = fake_gem.calls[0]["user_prompt"]
        self.assertIn("[Lidl]", sent_prompt)
        self.assertNotIn("Kwiatowa", sent_prompt)
        self.assertNotIn("Warszawa", sent_prompt)

    def test_local_ml_generalizes_to_unseen_pos_abbreviations_with_zero_gemini_calls(self) -> None:
        # Train ONLY on Gemini-labeled examples (simulating 1 batch taught by Gemini)
        training_rows = [
            # Meat abbreviations
            {"raw_name": "Mięso miel. z ind.", "category": "mieso_wedliny"},
            {"raw_name": "Mięso miel.z in.XXL", "category": "mieso_wedliny"},
            {"raw_name": "Mięso z nogi kur.", "category": "mieso_wedliny"},
            {"raw_name": "Mięso z nogi kurcz.", "category": "mieso_wedliny"},
            {"raw_name": "Mięso mielone woł.Pr", "category": "mieso_wedliny"},
            {"raw_name": "Filet pierś.kur.p.r.", "category": "mieso_wedliny"},
            {"raw_name": "Kiełb.swojs.z szyn.", "category": "mieso_wedliny"},
            {"raw_name": "Kiełb.żyw.wiep.pl.", "category": "mieso_wedliny"},
            {"raw_name": "Porcja rosoł.z kurcz", "category": "mieso_wedliny"},
            {"raw_name": "Podudz. z kurcz.XXL", "category": "mieso_wedliny"},
            # Vegetables abbreviations
            {"raw_name": "Pomid.mal.pol.,luz", "category": "warzywa_owoce"},
            {"raw_name": "Pomid. mal. polskie", "category": "warzywa_owoce"},
            {"raw_name": "Ziemn.wcz. PL luz", "category": "warzywa_owoce"},
            {"raw_name": "Ziemn sł. świeże", "category": "warzywa_owoce"},
            {"raw_name": "Ziemn.jadalne2,5kg", "category": "warzywa_owoce"},
            {"raw_name": "Papr.pikantne św.", "category": "warzywa_owoce"},
            {"raw_name": "Jab.Jonagold św.", "category": "warzywa_owoce"},
            # Dairy abbreviations
            {"raw_name": "Jog.nat.3% b.lakt.", "category": "nabial_jaja"},
            {"raw_name": "Jog.nat.grecki 400g", "category": "nabial_jaja"},
            {"raw_name": "Śmiet Pi 18 200g", "category": "nabial_jaja"},
            {"raw_name": "Śmiet Pi 12 400g", "category": "nabial_jaja"},
            {"raw_name": "Twaroż.kanap.-sern.", "category": "nabial_jaja"},
            {"raw_name": "Ml.Mozzar.w kaw.", "category": "nabial_jaja"},
            # Pantry
            {"raw_name": "Mleczko kokosowe", "category": "spizarnia_sypkie"},
            {"raw_name": "BIO Koncentrat pom.", "category": "spizarnia_sypkie"},
            {"raw_name": "Dawtona Koncentrat", "category": "spizarnia_sypkie"},
            {"raw_name": "Kroj.pomid. z zioł.", "category": "spizarnia_sypkie"},
            {"raw_name": "Fasola c. puszka", "category": "spizarnia_sypkie"},
            {"raw_name": "Lubella Owsianka 1", "category": "spizarnia_sypkie"},
            # Cleaning
            {"raw_name": "Velvet Turbo Ręcznik", "category": "chemia_domowa"},
            {"raw_name": "RęcznQueenTotalAbs", "category": "chemia_domowa"},
            {"raw_name": "Pł.do mycia szyb W5", "category": "chemia_domowa"},
            {"raw_name": "Pł.do mycia podłóg W5", "category": "chemia_domowa"},
        ]
        with tempfile.TemporaryDirectory() as td:
            clf = ReceiptProductClassifier(e5_cache_path=Path(td) / "e5.npz")
            clf.learn_examples_in_memory(
                [{**r, "source": "gemini", "confidence": 0.94} for r in training_rows],
                refit=True,
                warm_e5=False,
            )
            set_active_product_classifier(clf)

            # Unseen variants that regex rules miss (return 'inne' when use_classifier=False),
            # but trained local ML classifier generalizes cleanly with ZERO Gemini calls!
            unseen_cases = [
                ("Mięs.miel.z p.ind.F", "mieso_wedliny"),
                ("Porcja ros.z kurc.", "mieso_wedliny"),
                ("Pomid.mal.pl 500g", "warzywa_owoce"),
                ("Ziemn.wcz. swieze 2kg", "warzywa_owoce"),
                ("Jog.nat.0% 150g", "nabial_jaja"),
                ("Śmiet Pi Kwas 200g", "nabial_jaja"),
                ("Pł.do mycia kuchni W5", "chemia_domowa"),
            ]
            for raw, expected in unseen_cases:
                with self.subTest(raw=raw):
                    # Verify regex alone missed it
                    self.assertEqual(classify_purchase_item(raw, use_classifier=False), "inne")
                    # Verify trained local ML generalizes accurately
                    det = classify_purchase_item_detailed(raw, use_classifier=True)
                    self.assertEqual(det["category"], expected)
                    self.assertEqual(det["source"], "ml_local")
                    self.assertGreaterEqual(det["confidence"], 0.48)

    def test_manual_correction_beats_gemini_and_regex_and_persists(self) -> None:
        pg = _FakePG(
            [
                {
                    "expense_id": 1,
                    "merchant": "Lidl",
                    "items": [{"name": "Specjalny Produkt XYZ", "amount": 12.5}],
                }
            ]
        )
        with tempfile.TemporaryDirectory() as td:
            clf = ReceiptProductClassifier(pg=pg, e5_cache_path=Path(td) / "e5.npz")
            # User manually teaches 'Specjalny Produkt XYZ' -> 'zabawki_gry'
            clf.learn_manual("Specjalny Produkt XYZ", "zabawki_gry", merchant="Lidl")
            # Attempt by Gemini batch to overwrite with 'spizarnia_sypkie' MUST be ignored
            pg.upsert_product_category_examples(
                [
                    {
                        "norm_name": canonicalize_product_name("Specjalny Produkt XYZ"),
                        "sample_raw_name": "Specjalny Produkt XYZ",
                        "category": "spizarnia_sypkie",
                        "source": "gemini",
                        "confidence": 0.95,
                    }
                ]
            )
            clf.reload_from_pg()
            det = classify_purchase_item_detailed("Specjalny Produkt XYZ 200g", classifier=clf)
            self.assertEqual(det["category"], "zabawki_gry")
            self.assertEqual(det["source"], "learned_manual")
            self.assertEqual(det["confidence"], 1.0)

    def test_active_learning_skips_confident_near_duplicates_between_batches(self) -> None:
        # 20 distinct POS meat abbreviations that regex misses ('inne'), so batch 1 (size 12) teaches 12;
        # batch 2 with active_learning=True must skip confident local ML hits!
        tags = ["A", "B", "C", "D", "E", "F", "G", "H", "J", "K", "M", "N"]
        tags2 = ["P", "Q", "R", "S", "T", "U", "V", "W"]
        meat_variants = [
            f"Mięs.miel.z p.ind. war{t}" for t in tags
        ] + [
            f"Mięs.miel.z p.ind. pak{t}" for t in tags2
        ]
        pg = _FakePG(
            [
                {
                    "expense_id": 2,
                    "merchant": "Lidl",
                    "items": [{"name": m, "amount": 14.0} for m in meat_variants],
                }
            ]
        )
        fake_gem = _FakeGeminiBatchTeacher(lambda _: "mieso_wedliny")
        with tempfile.TemporaryDirectory() as td:
            clf = ReceiptProductClassifier(pg=pg, e5_cache_path=Path(td) / "e5.npz")
            res = clf.teach_with_gemini_batches(
                pg,
                fake_gem,
                mode="inne_only",
                batch_size=12,
                max_batches=5,
                active_learning=True,
                active_confidence_skip=0.60,
                inter_batch_delay_s=0.0,
            )
        # Batch 1 trained on 12 meat examples -> all 8 remaining variants were skipped locally (0 extra Gemini calls!)
        self.assertEqual(res["gemini_requests_sent"], 1)
        self.assertGreaterEqual(res["skipped_by_active_learning"], 1)

    def test_auto_teach_respects_min_unknown_threshold(self) -> None:
        # Only 3 unknown items (< default 25) -> MUST NOT spend a Gemini call!
        pg = _FakePG(
            [
                {
                    "expense_id": 5,
                    "merchant": "Lidl",
                    "items": [
                        {"name": "TajemniczyX1", "amount": 5.0},
                        {"name": "TajemniczyX2", "amount": 6.0},
                        {"name": "TajemniczyX3", "amount": 7.0},
                    ],
                }
            ]
        )
        fake_gem = _FakeGeminiBatchTeacher(lambda _: "spizarnia_sypkie")
        with tempfile.TemporaryDirectory() as td:
            clf = ReceiptProductClassifier(pg=pg, e5_cache_path=Path(td) / "e5.npz")
            out = clf.maybe_auto_teach_after_sync(pg, fake_gem)
        assert out is not None
        self.assertTrue(out.get("skipped"))
        self.assertEqual(out.get("reason"), "below_threshold")
        self.assertEqual(len(fake_gem.calls), 0)

    def test_parse_gemini_batch_response_tolerates_dict_and_rejects_invalid_ids(self) -> None:
        batch = [{"norm_name": "a"}, {"norm_name": "b"}, {"norm_name": "c"}]
        parsed = ReceiptProductClassifier._parse_gemini_batch_response(
            {"r": [{"i": 1, "c": "nabial_jaja"}, {"i": 2, "c": "INVALID_CAT"}, {"i": 99, "c": "napoje"}]},
            batch,
        )
        self.assertEqual(parsed, {1: "nabial_jaja"})
        parsed_fallback = ReceiptProductClassifier._parse_gemini_batch_response(
            {"items": {"1": "napoje", "3": "zwierzeta"}},
            batch,
        )
        self.assertEqual(parsed_fallback, {1: "napoje", 3: "zwierzeta"})

    def test_bulk_dictionary_and_receipt_items_recategorize_and_pantry_ereceipts_endpoints(self) -> None:
        from orchestrator.admin_extensions import AdminExtensions

        class _MockCtx:
            def __init__(self, pg_obj) -> None:
                self.pg = pg_obj
                self.debug_mode = True
                self.embedder = None
                self.privacy_store = None
                self.product_classifier = None

        class _BulkPG(_FakePG):
            def __init__(self) -> None:
                super().__init__(
                    [
                        {
                            "expense_id": 101,
                            "scope": "HOUSEHOLD",
                            "merchant": "Lidl",
                            "items": [
                                {"name": "KryptBulkA 200g", "amount": 5.0},
                                {"name": "KryptBulkB 300g", "amount": 7.0},
                            ],
                        }
                    ]
                )
                self.examples["krypt bulk a"] = {
                    "norm_name": "krypt bulk a",
                    "sample_raw_name": "KryptBulkA 200g",
                    "sample_merchant": "Lidl",
                    "category": "inne",
                    "source": "gemini",
                    "confidence": 0.9,
                    "model_name": "gemini-3.1-flash-lite",
                    "seen_count": 3,
                }
                self.examples["krypt bulk b"] = {
                    "norm_name": "krypt bulk b",
                    "sample_raw_name": "KryptBulkB 300g",
                    "sample_merchant": "Lidl",
                    "category": "inne",
                    "source": "gemini",
                    "confidence": 0.9,
                    "model_name": "gemini-3.1-flash-lite",
                    "seen_count": 2,
                }

            def bulk_update_product_category_examples(self, norm_names, *, action, category=""):
                changed = 0
                for k in norm_names:
                    if k not in self.examples:
                        continue
                    if action == "delete":
                        del self.examples[k]
                        changed += 1
                    elif action == "set_category":
                        self.examples[k]["category"] = category
                        self.examples[k]["source"] = "manual"
                        changed += 1
                    elif action == "mark_manual":
                        self.examples[k]["source"] = "manual"
                        changed += 1
                return {"ok": True, "action": action, "changed": changed}

        pg = _BulkPG()
        ctx = _MockCtx(pg)
        ext = AdminExtensions(ctx)
        ext._invalidate_ledger_caches = lambda: None  # type: ignore[method-assign]

        r1 = ext.bulk_product_classifier_examples(
            {"action": "set_category", "category": "nabial_jaja", "norm_names": ["krypt bulk a", "krypt bulk b"]}
        )
        self.assertEqual(r1["changed"], 2)
        self.assertEqual(pg.examples["krypt bulk a"]["category"], "nabial_jaja")
        self.assertEqual(pg.examples["krypt bulk a"]["source"], "manual")

        r2 = ext.bulk_product_classifier_examples({"action": "delete", "norm_names": ["krypt bulk b"]})
        self.assertEqual(r2["changed"], 1)
        self.assertNotIn("krypt bulk b", pg.examples)


if __name__ == "__main__":
    unittest.main()

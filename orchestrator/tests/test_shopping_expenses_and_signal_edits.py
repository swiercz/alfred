"""Unit tests for Dedicated Shopping List, Single & Recurring Expenses, and Signal In-Place Editing."""

from __future__ import annotations

import base64
import datetime as dt
import json
import os
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

from orchestrator.admin_extensions import AdminExtensions
from orchestrator.asset_store import LocalAssetStore
from orchestrator.connectors import (
    SignalConnector,
    load_receipt_ocr_config,
    save_receipt_ocr_config,
)
from orchestrator.egress import EgressBlockedError, EgressGuard
from orchestrator.streaming import GeminiClient, GeminiModelRouter
from orchestrator.household_ledger import (
    SIGNAL_MAX_EDITS_PER_ANCHOR,
    ExpenseManager,
    SignalHouseholdBoard,
    advance_due_date,
    format_pln,
    guess_expense_category,
    guess_shopping_category,
    monthly_equivalent,
    normalize_beneficiary,
    normalize_payer,
    parse_decimal_amount,
    parse_optional_decimal_amount,
)
from orchestrator.persons import default_household_registry
from orchestrator.privacy import HouseMode, PrivacyState
from orchestrator.proactive import NotificationBroker, ProactiveAlert
from orchestrator.signal_worker import SignalChatWorker, save_signal_chat_config
from orchestrator.storage import PostgresStore
from orchestrator.turn_handler import TurnHandler

LIVE = os.environ.get("ALFRED_LIVE_TESTS") == "1"
_TINY_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0\x00\x00\x00\x00IEND\xaeB`\x82"
)


class _FakeSignalConnector:
    def __init__(self, *, fail_edit: bool = False) -> None:
        self.dry_run = False
        self.sender_number = "+48665763670"
        self.account_aci = ""
        self.calls: list[dict[str, Any]] = []
        self._ts = 1798400000000
        self.fail_edit = fail_edit

    def ensure_sender_number(self) -> str:
        return self.sender_number

    def resolve_send_group_id(self, gid: str) -> str:
        return gid if gid.startswith("group.") else f"group.{gid}"

    def send_message(
        self,
        recipient: str,
        message: str,
        *,
        is_group: bool = False,
        quote_timestamp: int | None = None,
        quote_author: str | None = None,
        edit_timestamp: int | None = None,
    ) -> dict[str, Any]:
        if edit_timestamp is not None and self.fail_edit:
            raise RuntimeError("HTTP 400: Cannot edit deleted message")
        self._ts += 1000
        rec = {
            "recipient": recipient,
            "message": message,
            "is_group": is_group,
            "edit_timestamp": edit_timestamp,
            "returned_ts": self._ts,
        }
        self.calls.append(rec)
        return {"status": "ok", "http": 201, "recipient": recipient, "timestamp": self._ts, "edited": bool(edit_timestamp)}


class _FakeRedis:
    def __init__(self) -> None:
        self.kv: dict[str, str] = {}

    def get(self, k: str) -> str | None:
        return self.kv.get(k)

    def set(self, k: str, v: str, **kw: Any) -> bool:
        if kw.get("nx") and k in self.kv:
            return False
        self.kv[k] = str(v)
        return True

    def setex(self, k: str, _ttl: int, v: str) -> bool:
        self.kv[k] = str(v)
        return True

    def exists(self, k: str) -> int:
        return 1 if k in self.kv else 0


class TestLedgerHelpers(unittest.TestCase):
    def test_polish_auto_categorization_and_amounts(self) -> None:
        self.assertEqual(guess_shopping_category("Mleko 2%"), "nabiał")
        self.assertEqual(guess_shopping_category("Pampersy rozmiar 4"), "dziecko")
        self.assertEqual(guess_shopping_category("Ibuprom Sprint"), "apteka")
        self.assertEqual(guess_shopping_category("Coś dziwnego", "pieczywo"), "pieczywo")

        self.assertEqual(guess_expense_category("Zakupy tygodniowe", "Biedronka"), "spożywcze")
        self.assertEqual(guess_expense_category("Czesne Romka", "Maple Bear"), "przedszkole i dziecko")
        self.assertEqual(guess_expense_category("Netflix abonament", ""), "subskrypcje")

        self.assertEqual(parse_decimal_amount("145,50 zł"), Decimal("145.50"))
        self.assertEqual(parse_decimal_amount("1 250,00 PLN"), Decimal("1250.00"))
        with self.assertRaises(ValueError):
            parse_decimal_amount("-10")
        with self.assertRaises(ValueError):
            parse_decimal_amount("0")

    def test_recurring_due_date_advance_and_monthly_equivalent(self) -> None:
        # Month-end clamping: Jan 31 -> Feb 28 -> Mar 31!
        d1 = advance_due_date(dt.date(2026, 1, 31), "monthly", day_of_month=31)
        self.assertEqual(d1, dt.date(2026, 2, 28))
        d2 = advance_due_date(d1, "monthly", day_of_month=31)
        self.assertEqual(d2, dt.date(2026, 3, 31))

        self.assertEqual(advance_due_date(dt.date(2026, 12, 1), "weekly", interval_count=2), dt.date(2026, 12, 15))
        self.assertEqual(advance_due_date(dt.date(2026, 1, 15), "quarterly", day_of_month=15), dt.date(2026, 4, 15))
        self.assertEqual(advance_due_date(dt.date(2026, 5, 10), "yearly", day_of_month=10), dt.date(2027, 5, 10))

        self.assertAlmostEqual(monthly_equivalent(1200.0, "yearly"), 100.0, places=2)
        self.assertAlmostEqual(monthly_equivalent(300.0, "quarterly"), 100.0, places=2)
        self.assertIsNone(monthly_equivalent(None, "monthly"))

    def test_variable_amount_payer_beneficiary_and_receipt_ocr_normalization(self) -> None:
        self.assertIsNone(parse_optional_decimal_amount(None))
        self.assertIsNone(parse_optional_decimal_amount(""))
        self.assertIsNone(parse_optional_decimal_amount("zmienna"))
        self.assertEqual(parse_optional_decimal_amount("312,40 zł"), Decimal("312.40"))
        self.assertEqual(format_pln(None), "kwota zmienna")

        self.assertEqual(normalize_payer("Marta Świercz"), "marta")
        self.assertEqual(normalize_payer("Przemysław"), "przemek")
        self.assertEqual(normalize_beneficiary("", category="dom i rachunki"), "dom")
        self.assertEqual(normalize_beneficiary("", title="Czesne Przedszkole Romka"), "romek")
        self.assertEqual(normalize_beneficiary("", title="Kolacja w restauracji"), "wspolne")
        self.assertEqual(normalize_beneficiary("dla Marty"), "marta")
        self.assertEqual(normalize_beneficiary("", scope="PRIVATE:przemek"), "przemek")

        # Real OpenAI chat-completion wrapper from Gemma-4-12B `receipt-reading` skill
        gemma_resp = {
            "choices": [
                {
                    "message": {
                        "content": '```json\n{"merchant":"Biedronka","purchased_at":"2026-12-28T10:15","total":145.50,"payment_method":"card","items":[{"raw_name":"Mleko 2%","quantity":2,"amount":7.50},{"raw_name":"Zakupy","quantity":1,"amount":138.00}]}\n```'
                    }
                }
            ]
        }
        norm = SignalConnector.normalize_receipt_ocr(gemma_resp)
        self.assertTrue(norm["is_valid_receipt"])
        self.assertEqual(norm["merchant"], "Biedronka")
        self.assertEqual(norm["store"], "Biedronka")
        self.assertEqual(norm["date"], "2026-12-28")
        self.assertEqual(norm["total"], 145.50)
        self.assertEqual(norm["items_sum"], 145.50)
        self.assertFalse(norm["needs_review"])
        self.assertEqual(len(norm["items"]), 2)

        # Non-receipt family photo -> is_valid_receipt=False
        non_rec = SignalConnector.normalize_receipt_ocr(
            {"choices": [{"message": {"content": '{"merchant":null,"purchased_at":null,"total":null,"payment_method":null,"items":[]}'}}]}
        )
        self.assertFalse(non_rec["is_valid_receipt"])

        # Mismatched sum -> needs_review=True
        mismatch = SignalConnector.normalize_receipt_ocr(
            {"merchant": "Lidl", "total": 100.0, "items": [{"raw_name": "Chleb", "amount": 10.0}]}
        )
        self.assertTrue(mismatch["is_valid_receipt"])
        self.assertTrue(mismatch["needs_review"])


class TestSignalInPlaceEditing(unittest.TestCase):
    def test_board_edits_original_anchor_then_rotates_cleanly(self) -> None:
        sig = _FakeSignalConnector()
        redis = _FakeRedis()
        board = SignalHouseholdBoard(signal_connector=sig, pg=None, redis_client=redis)
        t0 = dt.datetime(2026, 12, 28, 10, 0, tzinfo=dt.timezone.utc)

        # 1st post -> fresh root message (no edit_timestamp)
        r1 = board.upsert_board_message(
            board_key="household:shopping",
            target_chat="group.dom",
            text="🛒 Lista: mleko",
            is_group=True,
            now=t0,
        )
        self.assertFalse(r1["edited"])
        root_ts = r1["anchor_timestamp"]
        self.assertIsNone(sig.calls[0]["edit_timestamp"])

        # 2nd and 3rd updates MUST both target `root_ts` (Signal Protocol anchor rule!)
        r2 = board.upsert_board_message(
            board_key="household:shopping",
            target_chat="group.dom",
            text="🛒 Lista: mleko, chleb",
            is_group=True,
            now=t0 + dt.timedelta(minutes=5),
        )
        r3 = board.upsert_board_message(
            board_key="household:shopping",
            target_chat="group.dom",
            text="🛒 Lista: mleko, chleb, masło",
            is_group=True,
            now=t0 + dt.timedelta(minutes=10),
        )
        self.assertTrue(r2["edited"])
        self.assertTrue(r3["edited"])
        self.assertEqual(sig.calls[1]["edit_timestamp"], root_ts)
        self.assertEqual(sig.calls[2]["edit_timestamp"], root_ts)

        # After SIGNAL_MAX_EDITS_PER_ANCHOR edits, cleanly sends a fresh anchor message
        for i in range(SIGNAL_MAX_EDITS_PER_ANCHOR - 2):
            board.upsert_board_message(
                board_key="household:shopping",
                target_chat="group.dom",
                text=f"edit {i}",
                is_group=True,
                now=t0 + dt.timedelta(minutes=20 + i),
            )
        r_rot = board.upsert_board_message(
            board_key="household:shopping",
            target_chat="group.dom",
            text="rotated fresh anchor",
            is_group=True,
            now=t0 + dt.timedelta(hours=1),
        )
        self.assertFalse(r_rot["edited"])
        self.assertIsNone(sig.calls[-1]["edit_timestamp"])
        self.assertNotEqual(r_rot["anchor_timestamp"], root_ts)

        # After 23 hours -> rotates to fresh anchor even if edit_count < max
        r_old = board.upsert_board_message(
            board_key="household:shopping",
            target_chat="group.dom",
            text="next day fresh anchor",
            is_group=True,
            now=t0 + dt.timedelta(hours=25),
        )
        self.assertFalse(r_old["edited"])
        self.assertIsNone(sig.calls[-1]["edit_timestamp"])

    def test_failed_edit_falls_back_to_new_message(self) -> None:
        sig = _FakeSignalConnector(fail_edit=True)
        board = SignalHouseholdBoard(signal_connector=sig, pg=None, redis_client=_FakeRedis())
        r1 = board.upsert_board_message(board_key="household:shopping", target_chat="group.dom", text="v1")
        self.assertFalse(r1["edited"])
        # 2nd update attempts edit -> fails -> seamlessly sends fresh message!
        r2 = board.upsert_board_message(board_key="household:shopping", target_chat="group.dom", text="v2")
        self.assertFalse(r2["edited"])
        self.assertEqual(len(sig.calls), 2)
        self.assertEqual(sig.calls[-1]["message"], "v2")

    def test_proactive_broker_edits_household_group_message_instead_of_spamming(self) -> None:
        sig = _FakeSignalConnector()
        redis = _FakeRedis()
        broker = NotificationBroker(
            pg=None,
            signal_connector=sig,
            redis_client=redis,
            privacy_provider=lambda _z=None: PrivacyState(mode=HouseMode.EMPTY, present_ids=frozenset()),
            occupied_zones_provider=lambda: {},
            household_group_provider=lambda: ("group.dom_alfred", "Dom (Alfred)", "config"),
        )
        now_t = dt.datetime(2026, 12, 28, 12, 0, tzinfo=dt.timezone.utc)
        res1 = broker.dispatch(
            ProactiveAlert(
                source="calendar",
                title="Przedszkole",
                spoken_text="Odbiór Romka o 16:00.",
                signal_text="Odbiór Romka o 16:00.",
                recipient="household",
                scope="HOUSEHOLD",
                dedup_key="evt:romek:1600",
            ),
            now=now_t,
        )
        res2 = broker.dispatch(
            ProactiveAlert(
                source="recurring_expense",
                title="Czynsz",
                spoken_text="Przypomnienie o czynszu 2500 zł.",
                signal_text="Przypomnienie o czynszu 2500 zł.",
                recipient="household",
                scope="HOUSEHOLD",
                dedup_key="rec:czynsz:2026-12",
            ),
            now=now_t + dt.timedelta(minutes=30),
        )
        self.assertTrue(res1.delivered)
        self.assertTrue(res2.delivered)
        self.assertEqual(len(sig.calls), 2)
        # 1st alert creates the daily message; 2nd alert EDITS it in-place containing BOTH entries!
        self.assertIsNone(sig.calls[0]["edit_timestamp"])
        self.assertEqual(sig.calls[1]["edit_timestamp"], sig.calls[0]["returned_ts"])
        self.assertIn("Odbiór Romka", sig.calls[1]["message"])
        self.assertIn("czynszu 2500", sig.calls[1]["message"])

    def test_signal_connector_passes_edit_timestamp_in_dry_run_and_ui_wiring(self) -> None:
        conn = SignalConnector(base_url="http://127.0.0.1:8080", sender_number="+48665763670", dry_run=True)
        out = conn.send_message("group.dom", "Updated!", is_group=True, edit_timestamp=1798400001000)
        self.assertEqual(out["status"], "dry_run")
        self.assertTrue(out["edited"])

        repo = Path(__file__).resolve().parent.parent.parent
        html = (repo / "orchestrator" / "admin_static" / "index.html").read_text(encoding="utf-8")
        ledger_js = (repo / "orchestrator" / "admin_static" / "ledger.js").read_text(encoding="utf-8")
        list_js = (repo / "orchestrator" / "admin_static" / "list_kit.js").read_text(encoding="utf-8")

        for tok in (
            "tab-shopping",
            "tab-expenses",
            "shopping-items-tbody",
            "expenses-single-tbody",
            "expenses-recurring-tbody",
            "expense-edit-modal",
            "recurring-edit-modal",
            "recurring-log-modal",
            "exp-receipt-dropzone",
            "exp-receipt-ocr-engine",
            "exp-receipt-vault-local",
            "exp-add-ben",
            "rec-add-variable",
            "sig-cfg-edit-in-place",
            "sig-cfg-sync-shopping",
            "ledger.js",
        ):
            self.assertIn(tok, html)
        for tok in ("shopping-items-tbody", "expenses-single-tbody", "expenses-recurring-tbody"):
            self.assertIn(tok, ledger_js)
            self.assertIn(tok, list_js)


class TestSignalReceiptAndAdminUpload(unittest.TestCase):
    def test_signal_receipt_in_group_and_nts_auto_adds_single_expense(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            astore = LocalAssetStore(Path(td) / "assets")
            sig = _FakeSignalConnector()
            sig.download_attachment = MagicMock(return_value=_TINY_PNG)  # type: ignore[attr-defined]
            sig.list_groups = MagicMock(  # type: ignore[attr-defined]
                return_value=[{"id": "group.dom_1", "internal_id": "dom_1", "name": "Dom (Alfred)", "members": ["+48665763670", "+48517459221"]}]
            )
            fake_r = _FakeRedis()
            save_signal_chat_config(fake_r, {"group_modes": {"group.dom_1": "mention"}})

            # Gemma returns real OpenAI chat completion JSON for receipt!
            fake_llm = MagicMock()
            fake_llm.run_skill.return_value = {
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "merchant": "Biedronka",
                                    "purchased_at": "2026-12-28T11:05",
                                    "total": 124.80,
                                    "payment_method": "card",
                                    "items": [{"raw_name": "Nabiał", "amount": 24.80}, {"raw_name": "Warzywa", "amount": 100.00}],
                                }
                            )
                        }
                    }
                ]
            }
            turn_handler = MagicMock()
            turn_handler.local_llm = fake_llm
            turn_handler.gemini = None
            turn_handler.on_expense_changed = MagicMock()

            logged_expenses: list[dict[str, Any]] = []
            fake_exp_mgr = MagicMock()

            def _add_exp(**kw: Any) -> dict[str, Any]:
                rec = {"expense_id": len(logged_expenses) + 1, "beneficiary_label": kw.get("beneficiary") or "Wspólne", **kw}
                logged_expenses.append(rec)
                return rec

            fake_exp_mgr.add_expense.side_effect = _add_exp

            pg = MagicMock()
            pg.is_chat_ignored.return_value = False
            pg.get_chat_scope_override.return_value = None
            pg.load_resident_bridge_identifiers.return_value = None

            worker = SignalChatWorker(
                signal_connector=sig,  # type: ignore[arg-type]
                turn_handler=turn_handler,
                retriever=MagicMock(),
                pg=pg,
                redis_client=fake_r,
                person_registry_provider=default_household_registry,
                asset_store=astore,
            )
            worker.expense_mgr = fake_exp_mgr
            now_ms = int(dt.datetime.now(dt.timezone.utc).timestamp() * 1000)

            # 1. Marta drops a receipt photo into `Dom (Alfred)` WITHOUT typing "paragon" or "Alfred"!
            out_grp = worker.handle_message(
                {
                    "source": "+48517459221",
                    "group_id": "dom_1",
                    "timestamp": now_ms,
                    "text": "",
                    "attachments": [{"id": "att_biedra_1", "contentType": "image/png", "filename": "img1.png"}],
                }
            )
            self.assertEqual(out_grp["action"], "replied_receipt")
            self.assertEqual(len(logged_expenses), 1)
            self.assertEqual(logged_expenses[0]["merchant"], "Biedronka")
            self.assertEqual(logged_expenses[0]["amount"], 124.80)
            self.assertEqual(logged_expenses[0]["paid_by"], "marta")
            self.assertEqual(logged_expenses[0]["scope"], "HOUSEHOLD")
            self.assertEqual(logged_expenses[0]["source"], "receipt")
            self.assertTrue(str(logged_expenses[0]["receipt_asset_uri"]).startswith("local://receipts/"))
            turn_handler.on_expense_changed.assert_called_once()

            # 2. Non-receipt photo in `Dom (Alfred)` (no caption) -> 0 expenses, 0 spam reply!
            fake_llm.run_skill.return_value = {
                "choices": [{"message": {"content": '{"merchant":null,"purchased_at":null,"total":null,"items":[]}'}}]
            }
            out_photo = worker.handle_message(
                {
                    "source": "+48517459221",
                    "group_id": "dom_1",
                    "timestamp": now_ms + 5000,
                    "text": "",
                    "attachments": [{"id": "att_romek_photo", "contentType": "image/png"}],
                }
            )
            self.assertEqual(out_photo["action"], "ignored_group_no_mention")
            self.assertEqual(len(logged_expenses), 1)

            # 3. Receipt photo with caption "paragon dla Romka" in Note-to-Self -> sets beneficiary='romek'!
            fake_llm.run_skill.return_value = {
                "choices": [{"message": {"content": '{"merchant":"Smyk","purchased_at":"2026-12-28","total":89.99,"items":[{"raw_name":"Klocki","amount":89.99}]}'}}]
            }
            out_nts = worker.handle_message(
                {
                    "source": "+48665763670",
                    "destination": "+48665763670",
                    "is_note_to_self": True,
                    "is_sync_sent": True,
                    "timestamp": now_ms + 9000,
                    "text": "Paragon dla Romka",
                    "attachments": [{"id": "att_smyk_1", "contentType": "image/png"}],
                }
            )
            self.assertEqual(out_nts["action"], "replied_receipt")
            self.assertEqual(len(logged_expenses), 2)
            self.assertEqual(logged_expenses[1]["paid_by"], "przemek")
            self.assertEqual(logged_expenses[1]["beneficiary"], "romek")
            self.assertEqual(logged_expenses[1]["scope"], "HOUSEHOLD")

    def test_admin_upload_receipt_ocr_preview_and_auto_save(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            astore = LocalAssetStore(Path(td) / "assets")
            fake_llm = MagicMock()
            fake_llm.run_skill.return_value = {
                "choices": [
                    {
                        "message": {
                            "content": '{"merchant":"Trattoria","purchased_at":"2026-12-28T19:30","total":210.00,"payment_method":"card","items":[{"raw_name":"Pizza","amount":95.00},{"raw_name":"Makaron","amount":115.00}]}'
                        }
                    }
                ]
            }
            ctx = MagicMock()
            ctx.debug_mode = True
            ctx.asset_store = astore
            ctx.llm = fake_llm
            ext = AdminExtensions(ctx)

            data_url = "data:image/png;base64," + base64.b64encode(_TINY_PNG).decode("ascii")
            res = ext.parse_uploaded_receipt(
                {
                    "image_b64": data_url,
                    "filename": "kolacja.png",
                    "paid_by": "marta",
                    "beneficiary": "wspolne",
                    "scope": "HOUSEHOLD",
                    "auto_save": False,
                }
            )
            self.assertTrue(res["ok"])
            self.assertTrue(res["ocr_ok"])
            self.assertFalse(res["saved"])
            self.assertEqual(res["suggested"]["merchant"], "Trattoria")
            self.assertEqual(res["suggested"]["amount"], 210.0)
            self.assertEqual(res["suggested"]["paid_by"], "marta")
            self.assertEqual(res["suggested"]["beneficiary"], "wspolne")
            self.assertEqual(res["suggested"]["category"], "rozrywka i wyjścia")
            self.assertTrue(res["suggested"]["receipt_asset_uri"].startswith("local://receipts/"))
            self.assertEqual(len(res["suggested"]["items"]), 2)

    def test_gemini_vision_receipt_ocr_failover_local_fallback_and_vault_guard(self) -> None:
        from unittest.mock import patch
        import io
        import urllib.error

        # 1. GeminiClient.generate_json_with_image: 429 failover + EgressGuard audit + STRICT_LOCAL block
        eg = EgressGuard()
        router = GeminiModelRouter(profiles={"research": ("gemini-3-flash-preview", "gemini-3.1-flash-lite")})
        gem = GeminiClient(egress=eg, api_key="TEST_KEY_NOT_REAL", router=router)
        b64_img = base64.b64encode(_TINY_PNG).decode("ascii")

        # STRICT_LOCAL data class must still be blocked BEFORE any network call!
        with self.assertRaises(EgressBlockedError):
            gem.generate_json_with_image(
                system_prompt="sys",
                user_prompt="usr",
                image_b64=b64_img,
                data_classes={"receipt_original"},
            )

        calls_urls: list[str] = []

        class _FakeResp:
            def __init__(self, payload: dict[str, Any]) -> None:
                self._raw = json.dumps(payload).encode("utf-8")

            def read(self) -> bytes:
                return self._raw

            def __enter__(self) -> "_FakeResp":
                return self

            def __exit__(self, *_a: Any) -> bool:
                return False

        def _fake_urlopen(req: Any, timeout: int = 25) -> _FakeResp:
            calls_urls.append(req.full_url)
            if "gemini-3-flash-preview" in req.full_url:
                raise urllib.error.HTTPError(req.full_url, 429, "Quota", {}, io.BytesIO(b'{"error":"RESOURCE_EXHAUSTED"}'))
            return _FakeResp(
                {
                    "candidates": [
                        {
                            "content": {
                                "parts": [
                                    {
                                        "text": json.dumps(
                                            {
                                                "is_receipt": True,
                                                "merchant": "Lidl",
                                                "purchased_at": "2026-12-28T11:30",
                                                "total": 162.40,
                                                "currency": "PLN",
                                                "payment_method": "card",
                                                "category": "spożywcze",
                                                "items": [{"raw_name": "Masło", "amount": 162.40}],
                                            }
                                        )
                                    }
                                ]
                            }
                        }
                    ]
                }
            )

        with patch("urllib.request.urlopen", side_effect=_fake_urlopen):
            parsed_gem = SignalConnector.parse_receipt_auto(
                image_b64=b64_img,
                mime="image/png",
                gemini_client=gem,
                local_llm=MagicMock(),
                engine="gemini_fallback_local",
                scope="HOUSEHOLD",
            )
        self.assertEqual(len(calls_urls), 2)
        self.assertEqual(parsed_gem["ocr_backend"], "gemini")
        self.assertEqual(parsed_gem["ocr_model"], "gemini-3.1-flash-lite")
        self.assertFalse(parsed_gem["ocr_fallback_used"])
        self.assertEqual(parsed_gem["merchant"], "Lidl")
        self.assertEqual(parsed_gem["total"], 162.40)
        self.assertEqual(parsed_gem["category"], "spożywcze")
        self.assertTrue(any(r.purpose == "receipt_ocr" and not r.blocked for r in eg.records))

        # 2. Gemini fails completely -> seamless fallback to local Gemma-4-12B!
        bad_gem = MagicMock()
        bad_gem.api_key = "KEY"
        bad_gem.generate_json_with_image.side_effect = RuntimeError("Gemini offline")
        good_local = MagicMock()
        good_local.run_skill.return_value = {
            "choices": [{"message": {"content": '{"merchant":"Biedronka","purchased_at":"2026-12-28","total":49.90,"items":[{"raw_name":"Chleb","amount":49.90}]}'}}]
        }
        fb = SignalConnector.parse_receipt_auto(
            image_b64=b64_img,
            mime="image/png",
            gemini_client=bad_gem,
            local_llm=good_local,
            engine="gemini_fallback_local",
            scope="HOUSEHOLD",
        )
        self.assertEqual(fb["ocr_backend"], "local_gemma")
        self.assertTrue(fb["ocr_fallback_used"])
        self.assertEqual(fb["merchant"], "Biedronka")
        self.assertEqual(fb["total"], 49.90)

        # 3. PRIVATE:* vault receipt stays strictly local on Gemma (vault_local_only=True by default -> 0 Gemini calls!)
        vault_gem = MagicMock()
        vault_gem.api_key = "KEY"
        vault_res = SignalConnector.parse_receipt_auto(
            image_b64=b64_img,
            mime="image/png",
            gemini_client=vault_gem,
            local_llm=good_local,
            engine="gemini_fallback_local",
            scope="PRIVATE:przemek",
        )
        vault_gem.generate_json_with_image.assert_not_called()
        self.assertEqual(vault_res["ocr_backend"], "local_gemma")

        # 4. Redis config persistence for global receipt OCR engine
        fake_r = _FakeRedis()
        saved_cfg = save_receipt_ocr_config(fake_r, {"engine": "local_fallback_gemini", "vault_local_only": False})
        self.assertEqual(saved_cfg["engine"], "local_fallback_gemini")
        self.assertFalse(saved_cfg["vault_local_only"])
        self.assertEqual(load_receipt_ocr_config(fake_r)["engine"], "local_fallback_gemini")


@unittest.skipUnless(LIVE, "Set ALFRED_LIVE_TESTS=1 for live PostgreSQL expenses tests")
class TestExpensesLivePostgres(unittest.TestCase):
    def test_live_full_edit_variable_recurring_payer_beneficiary_settlement_and_csv(self) -> None:
        pg = PostgresStore()
        pg.ensure_kg_links_schema()
        mgr = ExpenseManager(pg)
        tag = f"EXP_LIVE_{os.getpid()}"
        exp_ids: list[int] = []
        rec_ids: list[int] = []
        try:
            # 1. Single expense -> edit ALL fields including payer & beneficiary
            e1 = mgr.add_expense(
                title=f"Kolacja {tag}",
                amount="240,00",
                merchant="Trattoria",
                paid_by="przemek",
                beneficiary="wspolne",
                expense_date="2026-12-28",
                scope="HOUSEHOLD",
            )
            exp_ids.append(e1["expense_id"])
            self.assertEqual(e1["paid_by"], "przemek")
            self.assertEqual(e1["beneficiary"], "wspolne")

            e1_upd = mgr.update_expense(
                e1["expense_id"],
                title=f"Kolacja poprawiona {tag}",
                amount="260,50",
                currency="PLN",
                category="rozrywka i wyjścia",
                merchant="Trattoria Napoli",
                paid_by="marta",
                beneficiary="dom",
                expense_date="2026-12-27",
                notes="Zmodyfikowano wszystkie pola",
            )
            self.assertEqual(e1_upd["title"], f"Kolacja poprawiona {tag}")
            self.assertEqual(e1_upd["amount"], 260.50)
            self.assertEqual(e1_upd["paid_by"], "marta")
            self.assertEqual(e1_upd["beneficiary"], "dom")
            self.assertEqual(e1_upd["merchant"], "Trattoria Napoli")

            # 2. Variable-amount recurring expense (no fixed amount!)
            r_var = mgr.add_recurring(
                title=f"Prąd zmienny {tag}",
                amount=None,
                category="dom i rachunki",
                merchant="Enea",
                paid_by="przemek",
                beneficiary="dom",
                cadence="monthly",
                day_of_month=28,
                next_due_date="2026-12-28",
                auto_log=True,  # MUST be forced False for variable bills!
                remind_days_before=5,
            )
            rec_ids.append(r_var["recurring_id"])
            self.assertIsNone(r_var["amount"])
            self.assertTrue(r_var["is_variable_amount"])
            self.assertFalse(r_var["auto_log"])
            self.assertEqual(r_var["paid_by"], "przemek")
            self.assertEqual(r_var["beneficiary"], "dom")

            # materialize_due_recurring MUST skip auto-booking variable bill (no crash!)
            mat = mgr.materialize_due_recurring(today=dt.date(2026, 12, 28))
            self.assertFalse(any(g.get("recurring_id") == r_var["recurring_id"] for g in mat["generated"]))
            self.assertTrue(any(u["recurring_id"] == r_var["recurring_id"] and u["is_variable_amount"] for u in mat["upcoming_reminders"]))

            # log_recurring_now without amount raises ValueError; with amount logs single expense & updates stats!
            with self.assertRaises(ValueError):
                mgr.log_recurring_now(r_var["recurring_id"])
            logged = mgr.log_recurring_now(r_var["recurring_id"], amount="318,75", paid_by="przemek", beneficiary="dom")
            exp_ids.append(logged["expense"]["expense_id"])
            self.assertEqual(logged["expense"]["amount"], 318.75)
            self.assertEqual(logged["expense"]["beneficiary"], "dom")

            # Edit ALL fields of recurring rule (including switching variable -> fixed -> variable!)
            r_fix = mgr.update_recurring(
                r_var["recurring_id"],
                title=f"Prąd edytowany {tag}",
                amount="300,00",
                paid_by="marta",
                beneficiary="wspolne",
                interval_count=2,
                auto_log=True,
                end_date="2027-12-31",
                notes="Po edycji",
            )
            self.assertFalse(r_fix["is_variable_amount"])
            self.assertEqual(r_fix["amount"], 300.0)
            self.assertEqual(r_fix["paid_by"], "marta")
            self.assertEqual(r_fix["beneficiary"], "wspolne")
            self.assertEqual(r_fix["interval_count"], 2)
            self.assertEqual(r_fix["end_date"], "2027-12-31")

            r_back_var = mgr.update_recurring(r_var["recurring_id"], amount=None, end_date="")
            self.assertTrue(r_back_var["is_variable_amount"])
            self.assertIsNone(r_back_var["amount"])
            self.assertFalse(r_back_var["auto_log"])
            self.assertIsNone(r_back_var["end_date"])

            # Verify recurring list carries last_actual_amount & avg_actual_amount
            rec_loaded = next(r for r in mgr.list_recurring(include_vaults=True) if r["recurring_id"] == r_var["recurring_id"])
            self.assertEqual(rec_loaded["last_actual_amount"], 318.75)
            self.assertEqual(rec_loaded["avg_actual_amount"], 318.75)
            self.assertTrue(rec_loaded["paid_this_month"])

            # Verify analytics includes by_beneficiary, settlement, top_merchants, and variable count
            an = mgr.get_analytics(month="2026-12", include_vaults=True)
            self.assertTrue(any(b["beneficiary"] == "dom" for b in an["by_beneficiary"]))
            self.assertIn("settlement", an)
            self.assertGreaterEqual(an["variable_recurring_count"], 1)
        finally:
            if exp_ids:
                mgr.delete_expenses(exp_ids, include_vaults=True)
            if rec_ids:
                mgr.delete_recurring(rec_ids, include_vaults=True)


class TestTurnHandlerExpenseSafety(unittest.TestCase):
    def test_non_resident_blocked_from_logging_expenses(self) -> None:
        from orchestrator.apartment import build_default_safety_policy

        fake_llm = MagicMock()
        fake_llm.run_skill.return_value = {
            "choices": [
                {
                    "message": {
                        "tool_calls": [
                            {
                                "function": {
                                    "name": "log_expense",
                                    "arguments": '{"title":"Piwo","amount":50}',
                                }
                            }
                        ]
                    }
                }
            ]
        }
        th = TurnHandler(
            local_llm=fake_llm,
            safety=build_default_safety_policy(),
        )
        res = th._handle_ha_turn(
            question="Zanotuj wydatek 50 zł",
            requester_id="guest",
            speaker_name="Gość",
            channel="public",
            privacy=PrivacyState(mode=HouseMode.GUESTS, present_ids=frozenset({"guest"})),
            voice_access="guest",
            now_label="2026-12-28 10:00",
            presence_label="Gość",
            facts_text="",
            device_state=None,
            on_sentence=None,
            private_note=None,
        )
        self.assertEqual(res.backend, "policy_block")
        self.assertTrue(any("log_expense" in b for b in res.blocked_tools))

    def test_receipt_ocr_preserves_quantities_3decimal_weights_units_and_recovery(self) -> None:
        raw = {
            "merchant": "Lidl",
            "purchased_at": "2026-12-28T11:20",
            "total": 45.77,
            "payment_method": "card",
            "items": [
                # Multi-piece with discount -> integer 12 szt.
                {"raw_name": "Mleko Łączka 3,2%", "quantity": 12, "unit": "szt", "unit_price": 3.99, "discount": 24.0, "amount": 23.88},
                # 3-decimal weight must NOT be truncated to 2 decimals!
                {"raw_name": "Jabłka czerwone luz", "quantity": 0.664, "unit": None, "unit_price": 4.49, "discount": 0, "amount": 2.98},
                # String quantity with inline unit
                {"raw_name": "Banany luz", "quantity": "1,105 kg", "unit_price": 6.99, "discount": 0, "amount": 7.72},
                # Common OCR slip: quantity omitted or defaulted to 1 despite 2 * 2.09 = 4.18 -> mathematically recovered!
                {"raw_name": "Skyr owocowy 170g", "quantity": 1, "unit_price": 2.09, "discount": 0, "amount": 4.18},
                # Fuel -> infers unit 'l' for fractional quantity
                {"raw_name": "PB95 paliwo", "quantity": 1.077, "unit_price": 6.51, "discount": 0, "amount": 7.01},
            ],
        }
        norm = SignalConnector.normalize_receipt_ocr(raw)
        self.assertTrue(norm["is_valid_receipt"])
        self.assertFalse(norm["needs_review"])
        its = norm["items"]
        self.assertEqual(len(its), 5)

        # 1. 12 szt.
        self.assertEqual(its[0]["quantity"], 12)
        self.assertEqual(its[0]["unit"], "szt.")
        self.assertEqual(its[0]["quantity_display"], "12 szt.")
        self.assertEqual(SignalConnector.format_receipt_item_compact(its[0]), "Mleko Łączka 3,2% (12 szt., 23,88 zł)")

        # 2. 0.664 kg (3 decimals preserved, unit inferred as kg)
        self.assertAlmostEqual(its[1]["quantity"], 0.664, places=3)
        self.assertEqual(its[1]["unit"], "kg")
        self.assertEqual(its[1]["quantity_display"], "0,664 kg")
        self.assertEqual(SignalConnector.format_receipt_item_compact(its[1]), "Jabłka czerwone luz (0,664 kg, 2,98 zł)")

        # 3. String "1,105 kg"
        self.assertAlmostEqual(its[2]["quantity"], 1.105, places=3)
        self.assertEqual(its[2]["unit"], "kg")
        self.assertEqual(its[2]["quantity_display"], "1,105 kg")

        # 4. Recovered 2 szt. from 2 * 2.09 = 4.18
        self.assertEqual(its[3]["quantity"], 2)
        self.assertEqual(its[3]["unit"], "szt.")
        self.assertEqual(its[3]["quantity_display"], "2 szt.")

        # 5. Fuel -> 'l'
        self.assertAlmostEqual(its[4]["quantity"], 1.077, places=3)
        self.assertEqual(its[4]["unit"], "l")
        self.assertEqual(its[4]["quantity_display"], "1,077 l")


class TestExpensesOverviewFlexiblePeriodAndDecoupling(unittest.TestCase):
    def test_analytics_supports_month_year_range_and_all_periods_independently(self) -> None:
        import contextlib
        from pathlib import Path
        from unittest.mock import patch
        from orchestrator.admin_extensions import AdminExtensions

        sample_expenses = [
            {"expense_id": 1, "title": "Lidl Oct", "amount": 100.0, "currency": "PLN", "category": "spożywcze", "merchant": "Lidl", "scope": "HOUSEHOLD", "paid_by": "przemek", "beneficiary": "wspolne", "expense_date": "2026-10-05", "source": "eparagon_lidl", "receipt_asset_uri": None, "recurring_id": None, "items": [], "notes": ""},
            {"expense_id": 2, "title": "Lidl Nov", "amount": 200.0, "currency": "PLN", "category": "spożywcze", "merchant": "Lidl", "scope": "HOUSEHOLD", "paid_by": "marta", "beneficiary": "wspolne", "expense_date": "2026-11-15", "source": "eparagon_lidl", "receipt_asset_uri": None, "recurring_id": None, "items": [], "notes": ""},
            {"expense_id": 3, "title": "Lidl Dec", "amount": 300.0, "currency": "PLN", "category": "spożywcze", "merchant": "Lidl", "scope": "HOUSEHOLD", "paid_by": "przemek", "beneficiary": "wspolne", "expense_date": "2026-12-20", "source": "eparagon_lidl", "receipt_asset_uri": None, "recurring_id": None, "items": [], "notes": ""},
            {"expense_id": 4, "title": "Stary 2025", "amount": 50.0, "currency": "PLN", "category": "inne", "merchant": "Sklep", "scope": "HOUSEHOLD", "paid_by": "przemek", "beneficiary": "dom", "expense_date": "2025-11-10", "source": "manual", "receipt_asset_uri": None, "recurring_id": None, "items": [], "notes": ""},
        ]

        class _FakeCur:
            def __init__(self) -> None:
                self._rows: list[tuple] = []

            def execute(self, sql: str, params=()) -> None:
                q = " ".join(sql.split()).lower()
                if "group by ym" in q:
                    d0, d1 = params[0], params[1]
                    by_ym: dict[str, float] = {}
                    for ex in sample_expenses:
                        ed = dt.date.fromisoformat(ex["expense_date"])
                        if d0 <= ed <= d1:
                            ym = ex["expense_date"][:7]
                            by_ym[ym] = by_ym.get(ym, 0.0) + ex["amount"]
                    self._rows = list(by_ym.items())
                elif "select coalesce(sum(amount), 0) from expenses" in q:
                    d0, d1 = params[0], params[1]
                    tot = sum(ex["amount"] for ex in sample_expenses if d0 <= dt.date.fromisoformat(ex["expense_date"]) <= d1)
                    self._rows = [(tot,)]
                else:
                    self._rows = []

            def fetchall(self):
                return list(self._rows)

            def fetchone(self):
                return self._rows[0] if self._rows else None

        class _FakePg:
            @contextlib.contextmanager
            def _tx(self):
                yield _FakeCur()

        mgr = ExpenseManager(_FakePg())

        def _fake_list(**kw):
            df = str(kw.get("date_from") or "")[:10]
            dt_to = str(kw.get("date_to") or "")[:10]
            m = str(kw.get("month") or "")
            yr = str(kw.get("year") or "")
            out = []
            for ex in sample_expenses:
                ed = ex["expense_date"]
                if df and ed < df:
                    continue
                if dt_to and ed > dt_to:
                    continue
                if m and not ed.startswith(m):
                    continue
                if yr and not ed.startswith(yr):
                    continue
                out.append(ex)
            return out

        mgr.list_expenses = _fake_list  # type: ignore[method-assign]
        mgr.list_recurring = lambda **kw: []  # type: ignore[method-assign]
        today = dt.date(2026, 12, 28)

        # 1. Single month (2026-12) -> 300 PLN, prev_month=2026-11 (200 PLN, +50%)
        an_m = mgr.get_analytics(month="2026-12", period_mode="month", today_override=today)
        self.assertEqual(an_m["period_mode"], "month")
        self.assertEqual(an_m["total_pln"], 300.0)
        self.assertEqual(an_m["prev_month_total_pln"], 200.0)
        self.assertEqual(an_m["mom_delta_pct"], 50.0)
        self.assertEqual(an_m["receipts_count"], 1)
        self.assertEqual(len(an_m["trend"]), 6)

        # 2. Full year (2026) -> 600 PLN, prev=Rok 2025 (50 PLN), 12 monthly trend bars
        an_y = mgr.get_analytics(year="2026", period_mode="year", today_override=today)
        self.assertEqual(an_y["period_mode"], "year")
        self.assertEqual(an_y["period_label"], "Rok 2026")
        self.assertEqual(an_y["total_pln"], 600.0)
        self.assertEqual(an_y["prev_period_label"], "Rok 2025")
        self.assertEqual(an_y["prev_month_total_pln"], 50.0)
        self.assertEqual(len(an_y["trend"]), 12)

        # 3. Custom 90-day range (2026-09-30..2026-12-28) -> 600 PLN
        an_r = mgr.get_analytics(date_from="2026-09-30", date_to="2026-12-28", period_mode="range", today_override=today)
        self.assertEqual(an_r["period_mode"], "range")
        self.assertEqual(an_r["total_pln"], 600.0)
        self.assertEqual(an_r["days_in_period"], 90)
        self.assertEqual(an_r["receipts_count"], 3)

        # 4. All history -> 650 PLN
        an_a = mgr.get_analytics(period_mode="all", today_override=today)
        self.assertEqual(an_a["period_mode"], "all")
        self.assertEqual(an_a["period_label"], "Cała historia")
        self.assertEqual(an_a["total_pln"], 650.0)

        # 5. Decoupling in AdminExtensions.get_expenses_overview: ov_month='2026-12' MUST NOT filter single receipts!
        ctx = MagicMock()
        ctx.pg = _FakePg()
        ctx.debug_mode = True
        ctx.privacy_store = None
        ctx.gemini = None
        ext = AdminExtensions(ctx)
        ext._signal_board = MagicMock(return_value=(MagicMock(list_boards=MagicMock(return_value=[])), None))
        with patch("orchestrator.admin_extensions.ExpenseManager", return_value=mgr):
            ov = ext.get_expenses_overview(ov_mode="month", ov_month="2026-12")
        self.assertEqual(ov["analytics"]["total_pln"], 300.0)  # Overview = Dec only!
        self.assertEqual(len(ov["expenses"]), 4)  # Single receipts = ALL expenses unaffected by Overview month!

        # 6. UI DOM & JS wiring check
        base = Path(__file__).resolve().parents[1] / "admin_static"
        html = (base / "index.html").read_text(encoding="utf-8")
        led_js = (base / "ledger.js").read_text(encoding="utf-8")
        for dom_id in (
            "exp-ov-period-mode",
            "exp-ov-presets",
            "exp-year-picker",
            "exp-ov-date-from",
            "exp-ov-date-to",
            "exp-single-filter-scope",
            "exp-trend-title",
        ):
            self.assertIn(f'id="{dom_id}"', html)
            self.assertIn(f"#{dom_id}", led_js)
        self.assertIn("loadExpensesOverviewOnly", led_js)
        self.assertIn("loadSingleExpensesOnly", led_js)

    def test_multi_value_csv_filters_on_expenses_shopping_and_recurring(self) -> None:
        from contextlib import contextmanager

        from orchestrator.household_ledger import ExpenseManager, ShoppingListManager

        self.assertEqual(ShoppingListManager._csv_tokens("all"), [])
        self.assertEqual(ShoppingListManager._csv_tokens("Wszyscy"), [])
        self.assertEqual(ShoppingListManager._csv_tokens("przemek, marta, all", lower=True), ["przemek", "marta"])
        self.assertEqual(ShoppingListManager._csv_tokens("dom,wspolne,romek", lower=True), ["dom", "wspolne", "romek"])

        captured: list[tuple[str, tuple]] = []

        class _FakeCur:
            def execute(self, sql, params=()):
                captured.append((str(sql), tuple(params)))

            def fetchall(self):
                return []

            def fetchone(self):
                return (0,)

        class _FakePg:
            @contextmanager
            def _tx(self):
                yield _FakeCur()

        mgr = ExpenseManager(_FakePg())
        mgr.list_expenses(
            paid_by="przemek,marta",
            beneficiary="dom,romek",
            category="spożywcze,zdrowie",
            source="receipt,eparagon_lidl",
            include_vaults=True,
        )
        sql, params = captured[-1]
        self.assertIn("LOWER(e.paid_by) = ANY(%s)", sql)
        self.assertIn("LOWER(e.beneficiary) = ANY(%s)", sql)
        self.assertIn("LOWER(e.category) = ANY(%s)", sql)
        self.assertIn("LOWER(e.source) = ANY(%s)", sql)
        self.assertIn(["przemek", "marta"], params)
        self.assertIn(["dom", "romek"], params)
        self.assertIn(["spożywcze", "zdrowie"], params)
        self.assertIn(["receipt", "eparagon_lidl"], params)

        # Passing "all" / "Wszyscy" omits payer & beneficiary clauses completely
        captured.clear()
        mgr.list_expenses(paid_by="all", beneficiary="all", category="all", source="all", include_vaults=True)
        sql_all, _ = captured[-1]
        self.assertNotIn("paid_by", sql_all.split("FROM expenses")[1])
        self.assertNotIn("beneficiary", sql_all.split("FROM expenses")[1])

    def test_stacked_trend_one_time_bills_vehicles_and_scan_auto_categorization(self) -> None:
        from orchestrator.household_ledger import (
            classify_scanned_document,
            normalize_document_type,
            normalize_expense_section,
        )

        # 1. One-time bill cadence ('once') never distorts monthly commitment and stays at same date
        self.assertEqual(advance_due_date(dt.date(2026, 12, 29), "once"), dt.date(2026, 12, 29))
        self.assertIsNone(monthly_equivalent(450.0, "once"))

        # 2. Section & document type normalization
        self.assertEqual(normalize_expense_section("zakupy"), "purchases")
        self.assertEqual(normalize_expense_section("opłaty"), "bills")
        self.assertEqual(normalize_expense_section("samochód"), "vehicles")
        self.assertEqual(normalize_document_type("faktura"), "invoice")
        self.assertEqual(normalize_document_type("potwierdzenie przelewu"), "payment_confirmation")

        vehicles = [
            {"vehicle_id": 7, "name": "Volvo XC60", "make": "Volvo", "model": "XC60", "license_plate": "WA 12345"},
            {"vehicle_id": 8, "name": "Yamaha MT-07", "make": "Yamaha", "model": "MT-07", "license_plate": "WA 999M"},
        ]

        # 3. Fuel receipt scan -> vehicles + fuel + liters extracted
        fuel_clf = classify_scanned_document(
            {
                "merchant": "PKN ORLEN Stacja 421",
                "total": 280.50,
                "items": [{"raw_name": "VERVA ON 43,25 L", "quantity": 43.25, "unit": "l", "amount": 280.50}],
            },
            vehicles=vehicles,
        )
        self.assertEqual(fuel_clf["expense_section"], "vehicles")
        self.assertEqual(fuel_clf["vehicle_expense_type"], "fuel")
        self.assertAlmostEqual(float(fuel_clf["fuel_liters"]), 43.25, places=2)
        self.assertEqual(fuel_clf["category"], "transport i auto")

        # 4. Mechanic invoice with license plate -> matches exact vehicle + service + invoice
        srv_clf = classify_scanned_document(
            {
                "merchant": "ASO Volvo Serwis",
                "total": 1450.00,
                "document_number": "FV/2026/12/441",
                "license_plate": "WA12345",
                "odometer_km": 85200,
                "items": [{"raw_name": "Wymiana oleju i filtrów", "amount": 1450.00}],
            },
            filename="faktura_serwis.pdf",
            vehicles=vehicles,
        )
        self.assertEqual(srv_clf["expense_section"], "vehicles")
        self.assertEqual(srv_clf["vehicle_id"], 7)
        self.assertEqual(srv_clf["vehicle_name"], "Volvo XC60")
        self.assertEqual(srv_clf["vehicle_expense_type"], "service")
        self.assertEqual(srv_clf["document_type"], "invoice")
        self.assertEqual(srv_clf["odometer_km"], 85200)

        # 5. Electricity utility bill PDF -> bills + recurring hint
        bill_clf = classify_scanned_document(
            {"merchant": "PGE Obrót S.A. Energia elektryczna", "total": 312.40, "document_number": "FV/PGE/12/2026"},
            filename="rachunek_prad.pdf",
            vehicles=vehicles,
        )
        self.assertEqual(bill_clf["expense_section"], "bills")
        self.assertTrue(bill_clf["is_recurring_hint"])
        self.assertEqual(bill_clf["suggested_cadence"], "monthly")

        # 6. Bank transfer confirmation for a purchase -> purchases + payment_confirmation
        pay_clf = classify_scanned_document(
            {"merchant": "Decathlon Sp. z o.o.", "total": 249.00},
            filename="mBank_potwierdzenie_przelewu.pdf",
            vehicles=vehicles,
        )
        self.assertEqual(pay_clf["expense_section"], "purchases")
        self.assertEqual(pay_clf["document_type"], "payment_confirmation")
        self.assertEqual(pay_clf["source"], "payment_confirmation")

        # 7. AdminExtensions.parse_uploaded_receipt accepts PDF and returns classification
        with tempfile.TemporaryDirectory() as td:
            ctx = MagicMock()
            ctx.debug_mode = True
            ctx.asset_store = LocalAssetStore(Path(td) / "assets")
            ctx.privacy_store = None
            ctx.pg = None
            ctx.llm = None
            ctx.gemini = None
            ext = AdminExtensions(ctx)
            pdf_b64 = base64.b64encode(b"%PDF-1.4\n%fake\n").decode("ascii")
            res = ext.parse_uploaded_receipt(
                {
                    "image_b64": pdf_b64,
                    "filename": "faktura_orlen_paliwo.pdf",
                    "mime": "application/pdf",
                    "run_ocr": False,
                    "auto_categorize": True,
                }
            )
            self.assertTrue(res["ok"])
            self.assertTrue(res["asset"]["local_uri"].endswith(".pdf"))
            self.assertEqual(res["classification"]["expense_section"], "vehicles")
            self.assertEqual(res["classification"]["vehicle_expense_type"], "fuel")

    def test_receipt_item_query_eggs_pack_sizes_lidl_discounts_and_retrieval_triggers(self) -> None:
        from orchestrator.fast_retrieval import (
            _EXPENSE_READ_RE,
            _EXPLICIT_WRITE_VERB_RE,
            _INTERROGATIVE_PREFIX_RE,
            _LEDGER_ACTION_RE,
        )
        from orchestrator.household_ledger import ExpenseManager
        from orchestrator.pantry_agent import _extract_pack_info, canonicalize_grocery_item

        # 1. Natural Polish product / quantity / store / fuel queries trigger live expense lookup (and NOT write action!)
        read_questions = [
            "Ile sztuk jajek kupiliśmy w 2026 roku?",
            "Ile kilogramów bananów kupiliśmy w tym roku?",
            "Ile litrów paliwa zatankowaliśmy w 2026?",
            "Kiedy ostatnio kupiliśmy jajka?",
            "Ile wydaliśmy w Lidlu w 2026 roku?",
            "Czy kupiliśmy ostatnio mleko w Biedronce?",
            "Ile kupiliśmy na zakupach w grudniu?",
        ]
        for q in read_questions:
            is_interr = bool(_INTERROGATIVE_PREFIX_RE.search(q)) and not bool(_EXPLICIT_WRITE_VERB_RE.search(q))
            is_act = bool(_LEDGER_ACTION_RE.search(q)) and not is_interr
            is_exp = bool(_EXPENSE_READ_RE.search(q)) and not is_act
            self.assertFalse(is_act, f"Question misclassified as write action: {q!r}")
            self.assertTrue(is_exp, f"Question failed to trigger expense/receipt read: {q!r}")

        # Write commands still trigger ledger action
        for cmd in ("Dodaj jajka do listy zakupów", "Kupiłem chleb za 5 zł", "Zapłaciłem 120 zł za prąd"):
            is_interr = bool(_INTERROGATIVE_PREFIX_RE.search(cmd)) and not bool(_EXPLICIT_WRITE_VERB_RE.search(cmd))
            is_act = bool(_LEDGER_ACTION_RE.search(cmd)) and not is_interr
            self.assertTrue(is_act, f"Write command failed to trigger ledger action: {cmd!r}")

        # 2. Period inference from Polish query
        p_yr = ExpenseManager.infer_period_from_query("Ile sztuk jajek kupiliśmy w 2026 roku?", today_override=dt.date(2026, 12, 29))
        self.assertEqual(p_yr["period_mode"], "year")
        self.assertEqual(p_yr["year"], 2026)
        self.assertEqual(p_yr["date_from"], "2026-01-01")
        self.assertEqual(p_yr["date_to"], "2026-12-31")

        p_all = ExpenseManager.infer_period_from_query("Ile jajek kupiliśmy w ogóle?", today_override=dt.date(2026, 12, 29))
        self.assertEqual(p_all["period_mode"], "all")

        # 3. Pantry pack extraction & false-positive protection for eggs
        self.assertEqual(_extract_pack_info("Jaja wolny wybieg 20"), (20.0, "szt"))
        self.assertEqual(_extract_pack_info("Jaja W Wyb L 10szt"), (10.0, "szt"))
        self.assertEqual(canonicalize_grocery_item("Jaja wolny wybieg 20")["canonical_name"], "jajka")
        self.assertNotEqual((canonicalize_grocery_item("Lubella Makaron 5jaj") or {}).get("canonical_name"), "jajka")
        self.assertNotEqual((canonicalize_grocery_item("JajkoNiespKind20g") or {}).get("canonical_name"), "jajka")

        # 4. End-to-end query_purchase_items & priority-first format_for_llm_context
        sample_exps = [
            {
                "expense_id": 1,
                "expense_date": "2026-12-28",
                "merchant": "Lidl — ul. Hubska",
                "title": "Lidl",
                "amount": 13.99,
                "currency": "PLN",
                "category": "spożywcze",
                "items": [
                    {"name": "Jaja k. zielononóżka", "quantity": 1, "unit": "szt.", "amount": 13.99, "unit_price": 13.99, "effective_category": "nabial_jaja"},
                ],
            },
            {
                "expense_id": 2,
                "expense_date": "2026-12-12",
                "merchant": "Lidl — ul. Hubska",
                "title": "Lidl",
                "amount": 32.10,
                "currency": "PLN",
                "category": "spożywcze",
                "items": [
                    # Lidl coupon-prorated qty 0.901 (18.92 / 20.99) MUST count as 1 full 20-pack!
                    {"name": "Jaja wolny wybieg 20", "quantity": 0.901, "unit": "szt.", "amount": 18.92, "unit_price": 20.99, "effective_category": "nabial_jaja"},
                    # False positives that MUST NOT be counted as chicken eggs:
                    {"name": "Lubella Makaron 5jaj", "quantity": 1, "unit": "szt.", "amount": 4.99, "unit_price": 4.99, "effective_category": "spizarnia_sypkie"},
                    {"name": "JajkoNiespKind20g", "quantity": 4, "unit": "szt.", "amount": 11.98, "unit_price": 5.99, "effective_category": "slodycze_przekaski"},
                ],
            },
            {
                "expense_id": 3,
                "expense_date": "2026-11-10",
                "merchant": "Biedronka — ul. Św. Jerzego",
                "title": "Biedronka",
                "amount": 25.98,
                "currency": "PLN",
                "category": "spożywcze",
                "items": [
                    {"name": "Jaja W Wyb L 10szt", "quantity": 2, "unit": "opa", "amount": 25.98, "unit_price": 12.99, "effective_category": "nabial_jaja"},
                    {"name": "Banany luz", "quantity": 1.75, "unit": "kg", "amount": 8.75, "unit_price": 5.00, "effective_category": "warzywa_owoce"},
                ],
            },
            {
                "expense_id": 4,
                "expense_date": "2025-05-01",
                "merchant": "Lidl — ul. Hubska",
                "title": "Lidl",
                "amount": 12.99,
                "currency": "PLN",
                "category": "spożywcze",
                "items": [
                    {"name": "Jaja W Wyb L 10szt", "quantity": 1, "unit": "opa", "amount": 12.99, "unit_price": 12.99, "effective_category": "nabial_jaja"},
                ],
            },
        ]

        mgr = ExpenseManager(MagicMock())

        def _fake_list(**kw):
            df = kw.get("date_from") or ""
            dt_to = kw.get("date_to") or ""
            return [e for e in sample_exps if (not df or e["expense_date"] >= df) and (not dt_to or e["expense_date"] <= dt_to)]

        with unittest.mock.patch.object(mgr, "list_expenses", side_effect=_fake_list):
            res_eggs = mgr.query_purchase_items(query="Ile sztuk jajek kupiliśmy w 2026 roku?", allowed_scopes=["HOUSEHOLD"])
            self.assertTrue(res_eggs["matched"])
            self.assertEqual(res_eggs["purchases_count"], 3)  # excludes 2025!
            self.assertEqual(res_eggs["receipt_lines_count"], 3)  # excludes pasta & Kinder!
            self.assertEqual(res_eggs["total_packs"], 4.0)  # 1 + 1 (0.901 fixed!) + 2
            self.assertEqual(res_eggs["confirmed_pieces"], 40)  # 1*20 + 2*10 = 40 confirmed
            self.assertEqual(res_eggs["unlabeled_packs"], 1.0)  # Jaja k. zielononóżka
            self.assertEqual(res_eggs["estimated_unlabeled_pieces"], 10)  # 13.99 zł -> 10 est
            self.assertEqual(res_eggs["estimated_total_pieces"], 50)
            self.assertAlmostEqual(res_eggs["total_spent_pln"], 58.89, places=2)

            ctx_txt = mgr.format_for_llm_context(allowed_scopes=["HOUSEHOLD"], query="Ile sztuk jajek kupiliśmy w 2026 roku?")
            self.assertTrue(ctx_txt.startswith("DOKŁADNE ZESTAWIENIE Z PARAGONÓW — Jajka"))
            self.assertIn("40 sztuk potwierdzonych", ctx_txt)
            self.assertIn("ok. 50 sztuk", ctx_txt)
            self.assertLess(len(ctx_txt), 1800)  # Fits comfortably inside TurnHandler 2400-char budget!

            res_ban = mgr.query_purchase_items(query="Ile kilogramów bananów kupiliśmy w 2026 roku?", allowed_scopes=["HOUSEHOLD"])
            self.assertTrue(res_ban["matched"])
            self.assertAlmostEqual(res_ban["total_weight_kg"], 1.75, places=3)
            self.assertTrue(res_ban["all_weight_lines"])

    def test_split_payers_percent_amount_variable_settlement_and_sql_filtering(self) -> None:
        import contextlib
        from decimal import Decimal
        from orchestrator.household_ledger import (
            ExpenseManager,
            format_payer_splits_label,
            normalize_payer_splits,
            recompute_payer_splits_for_amount,
            resolve_expense_payer_shares,
        )

        # 1. Percent mode with exact grosz conservation (100.01 split 50/50)
        lead, splits = normalize_payer_splits(
            [{"payer": "przemek", "mode": "percent", "pct": 70}, {"payer": "marta", "mode": "percent", "pct": 30}],
            total_amount=Decimal("2000.00"),
        )
        self.assertEqual(lead, "przemek")
        self.assertEqual(len(splits), 2)
        self.assertEqual(splits[0]["amount"], 1400.0)
        self.assertEqual(splits[1]["amount"], 600.0)
        self.assertEqual(format_payer_splits_label(lead, splits), "Przemek 70% / Marta 30%")
        self.assertIn("1 400,00 zł", format_payer_splits_label(lead, splits, include_amounts=True))

        _, odd_splits = normalize_payer_splits(
            [{"payer": "przemek", "mode": "percent", "pct": 50}, {"payer": "marta", "mode": "percent", "pct": 50}],
            total_amount=Decimal("100.01"),
        )
        self.assertAlmostEqual(sum(s["amount"] for s in odd_splits), 100.01, places=2)

        # 100% / 0% collapses cleanly to single payer
        single_lead, single_splits = normalize_payer_splits(
            [{"payer": "marta", "mode": "percent", "pct": 100}, {"payer": "przemek", "mode": "percent", "pct": 0}],
            total_amount=Decimal("500.00"),
        )
        self.assertEqual(single_lead, "marta")
        self.assertEqual(single_splits, [])

        # Invalid percent sum rejected
        with self.assertRaises(ValueError):
            normalize_payer_splits(
                [{"payer": "przemek", "mode": "percent", "pct": 60}, {"payer": "marta", "mode": "percent", "pct": 25}],
                total_amount=Decimal("1000.00"),
            )

        # 2. Amount mode: exact matching + pct computation + mismatch rejection
        lead_a, splits_a = normalize_payer_splits(
            [{"payer": "przemek", "mode": "amount", "amount": "750,00"}, {"payer": "marta", "mode": "amount", "amount": "1250,00"}],
            total_amount=Decimal("2000.00"),
        )
        self.assertEqual(lead_a, "marta")
        self.assertEqual(splits_a[0]["pct"], 37.5)
        self.assertEqual(splits_a[1]["pct"], 62.5)
        self.assertIn("750,00 zł", format_payer_splits_label(lead_a, splits_a))

        with self.assertRaises(ValueError):
            normalize_payer_splits(
                [{"payer": "przemek", "mode": "amount", "amount": "700"}, {"payer": "marta", "mode": "amount", "amount": "1000"}],
                total_amount=Decimal("2000.00"),
            )

        # 3. Variable recurring bill (total_amount=None): allows %, rejects fixed amount
        lead_v, splits_v = normalize_payer_splits(
            [{"payer": "przemek", "mode": "percent", "pct": 60}, {"payer": "marta", "mode": "percent", "pct": 40}],
            total_amount=None,
        )
        self.assertEqual(lead_v, "przemek")
        self.assertIsNone(splits_v[0]["amount"])
        self.assertIsNone(splits_v[1]["amount"])
        with self.assertRaises(ValueError):
            normalize_payer_splits(
                [{"payer": "przemek", "mode": "amount", "amount": "200"}, {"payer": "marta", "mode": "amount", "amount": "100"}],
                total_amount=None,
            )

        # Recomputing variable % split onto logged actual bill amount (350.00 zł)
        _, logged_splits = recompute_payer_splits_for_amount(splits_v, new_amount=Decimal("350.00"), fallback_payer="przemek")
        self.assertEqual(logged_splits[0]["amount"], 210.0)
        self.assertEqual(logged_splits[1]["amount"], 140.0)

        # 4. Analytics by_payer & 50/50 settlement math with split payers
        sample_split_exps = [
            {
                "expense_id": 10,
                "title": "Ubezpieczenie OC/AC Volvo",
                "amount": 2000.0,
                "currency": "PLN",
                "category": "transport i auto",
                "merchant": "PZU",
                "scope": "HOUSEHOLD",
                "paid_by": "przemek",
                "payer_splits": [
                    {"payer": "przemek", "mode": "percent", "pct": 70.0, "amount": 1400.0},
                    {"payer": "marta", "mode": "percent", "pct": 30.0, "amount": 600.0},
                ],
                "beneficiary": "wspolne",
                "expense_date": "2026-12-15",
                "source": "manual",
                "expense_section": "vehicles",
                "vehicle_id": 1,
                "receipt_asset_uri": None,
                "recurring_id": None,
                "items": [],
                "notes": "",
            },
            {
                "expense_id": 11,
                "title": "Serwis 50/50",
                "amount": 1000.0,
                "currency": "PLN",
                "category": "transport i auto",
                "merchant": "Warsztat",
                "scope": "HOUSEHOLD",
                "paid_by": "przemek",
                "payer_splits": [
                    {"payer": "przemek", "mode": "amount", "pct": 50.0, "amount": 500.0},
                    {"payer": "marta", "mode": "amount", "pct": 50.0, "amount": 500.0},
                ],
                "beneficiary": "wspolne",
                "expense_date": "2026-12-16",
                "source": "manual",
                "expense_section": "vehicles",
                "vehicle_id": 1,
                "receipt_asset_uri": None,
                "recurring_id": None,
                "items": [],
                "notes": "",
            },
            {
                "expense_id": 12,
                "title": "Prezent dla Marty (składkowy)",
                "amount": 500.0,
                "currency": "PLN",
                "category": "inne",
                "merchant": "Sklep",
                "scope": "HOUSEHOLD",
                "paid_by": "przemek",
                "payer_splits": [
                    {"payer": "przemek", "mode": "amount", "pct": 60.0, "amount": 300.0},
                    {"payer": "marta", "mode": "amount", "pct": 40.0, "amount": 200.0},
                ],
                "beneficiary": "marta",
                "expense_date": "2026-12-18",
                "source": "manual",
                "expense_section": "purchases",
                "receipt_asset_uri": None,
                "recurring_id": None,
                "items": [],
                "notes": "",
            },
        ]
        self.assertEqual(resolve_expense_payer_shares(sample_split_exps[0]), [("przemek", 1400.0), ("marta", 600.0)])

        captured_sql: list[tuple[str, tuple]] = []

        class _FakeCur:
            def execute(self, sql, params=()):
                captured_sql.append((str(sql), tuple(params)))

            def fetchall(self):
                return []

            def fetchone(self):
                return (0,)

        class _FakePg:
            @contextlib.contextmanager
            def _tx(self):
                yield _FakeCur()

        mgr = ExpenseManager(_FakePg())
        # Verify SQL filtering matches split payers AND special "split" filter token
        mgr.list_expenses(paid_by="marta", include_vaults=True)
        sql_marta, params_marta = captured_sql[-1]
        self.assertIn("payer_splits_json", sql_marta)
        self.assertEqual(params_marta.count(["marta"]), 2)

        mgr.list_expenses(paid_by="split", include_vaults=True)
        sql_split, _ = captured_sql[-1]
        self.assertIn("jsonb_array_length(COALESCE(e.payer_splits_json", sql_split)

        with unittest.mock.patch.object(mgr, "list_expenses", return_value=sample_split_exps), unittest.mock.patch.object(
            mgr, "list_recurring", return_value=[]
        ):
            an = mgr.get_analytics(month="2026-12", period_mode="month", today_override=dt.date(2026, 12, 29))

        by_p = {p["paid_by"]: p["amount"] for p in an["by_payer"]}
        # Przemek: 1400 + 500 + 300 = 2200; Marta: 600 + 500 + 200 = 1300 (sum = 3500)
        self.assertAlmostEqual(by_p["przemek"], 2200.0, places=2)
        self.assertAlmostEqual(by_p["marta"], 1300.0, places=2)
        st = an["settlement"]
        # Shared total = 3000 (Przemek 1900 vs Marta 1100 -> +400 balance) + Cross Przemek->Marta 300 -> Marta owes Przemek 700
        self.assertAlmostEqual(st["shared_total_pln"], 3000.0, places=2)
        self.assertAlmostEqual(st["shared_paid_przemek_pln"], 1900.0, places=2)
        self.assertAlmostEqual(st["shared_paid_marta_pln"], 1100.0, places=2)
        self.assertAlmostEqual(st["przemek_for_marta_pln"], 300.0, places=2)
        self.assertEqual(st["transfer_from"], "marta")
        self.assertEqual(st["transfer_to"], "przemek")
        self.assertAlmostEqual(st["transfer_amount_pln"], 700.0, places=2)

    def test_category_produce_weight_luz_false_positives_and_direct_fastpath(self) -> None:
        from orchestrator.household_ledger import ExpenseManager
        from orchestrator.privacy import HouseMode, L3Fact, PrivacyState
        from orchestrator.turn_handler import TurnHandler

        # 1. Spoken Polish STT years (including misheard "Hafret" & "dwa tysiący dwadził szóstym")
        p26 = ExpenseManager.infer_period_from_query(
            "Hafret, ile kupiliśmy jajek w dwa tysiący dwadził szóstym roku?",
            today_override=dt.date(2026, 12, 29),
        )
        self.assertTrue(p26["explicit"])
        self.assertEqual(p26["year"], 2026)

        p25 = ExpenseManager.infer_period_from_query(
            "Ile bananów kupiliśmy w dwa tysiące dwudziestym piątym roku?",
            today_override=dt.date(2026, 12, 29),
        )
        self.assertTrue(p25["explicit"])
        self.assertEqual(p25["year"], 2025)

        # 2. Sample receipt items exercising all real-world edge cases from live 2026 receipts
        sample_exps = [
            {
                "expense_id": 101,
                "expense_date": "2026-12-28",
                "merchant": "Lidl — ul. Hubska",
                "title": "Lidl",
                "amount": 60.0,
                "currency": "PLN",
                "category": "spożywcze",
                "items": [
                    # Unitless loose bananas & apples (must count in kg!)
                    {"name": "Banany luz", "quantity": 1.1, "unit": "", "amount": 7.66, "unit_price": 6.99},
                    {"name": "Jabłka czerwone luz", "quantity": 0.66, "unit": "", "amount": 2.98, "unit_price": 4.49},
                    # Biedronka/Lidl loose with 'szt.' unit (must NOT round 0.645 -> 1!)
                    {"name": "Jabł Jonagold luz", "quantity": 0.645, "unit": "szt.", "amount": 1.93, "unit_price": 2.99},
                    # Abbreviated early potatoes + weighed onion + bunch onion
                    {"name": "Ziemn.wcz. PL luz", "quantity": 2.0, "unit": "kg", "amount": 6.00, "unit_price": 3.00},
                    {"name": "Cebula żółta luz", "quantity": 1.5, "unit": "kg", "amount": 4.50, "unit_price": 3.00},
                    {"name": "Cebula dymka pęczek", "quantity": 2, "unit": "szt.", "amount": 4.00, "unit_price": 2.00},
                    # Tomato with fruit-named cultivar ("malinowe" -> MUST be vegetable, NOT fruit/mixed!)
                    {"name": "Pomidory malin.PL500", "quantity": 1, "unit": "szt.", "amount": 9.99, "unit_price": 9.99},
                    # False positives that MUST NEVER count as fruit/veg/bananas/onions!
                    {"name": "MetCebulSokoł170g", "quantity": 1, "unit": "szt.", "amount": 5.19, "unit_price": 5.19},
                    {"name": "OwsiaLubBananTru100g", "quantity": 2, "unit": "szt.", "amount": 5.98, "unit_price": 2.99},
                    {"name": "Skyr owocowy 150g", "quantity": 2, "unit": "szt.", "amount": 4.98, "unit_price": 2.49},
                    {"name": "Rolki owocowe", "quantity": 1, "unit": "szt.", "amount": 3.29, "unit_price": 3.29},
                ],
            }
        ]
        mgr = ExpenseManager(MagicMock())
        with unittest.mock.patch.object(mgr, "list_expenses", return_value=sample_exps):
            # Category: "owoce i warzywa" aggregates ALL 7 real produce items (excludes Skyr, Rolki, Metka, Owsianka!)
            r_all = mgr.query_purchase_items(query="Ile kilogramów owoców i warzyw kupiliśmy w 2026 roku?", allowed_scopes=["HOUSEHOLD"])
            self.assertEqual(r_all["mode"], "category")
            self.assertEqual(r_all["receipt_lines_count"], 7)
            # Weight: 1.1 + 0.66 + 0.645 + 2.0 + 1.5 = 5.905 kg (plus 2 non-weight lines: dymka & Pomidory malin.PL500)
            self.assertAlmostEqual(r_all["total_weight_kg"], 5.905, places=3)
            self.assertEqual(r_all["non_weight_lines_count"], 2)

            # Subcategory: "samych owoców" -> bananas + 2 apples = 2.405 kg
            r_fr = mgr.query_purchase_items(query="Ile kilogramów samych owoców kupiliśmy w 2026 roku?", allowed_scopes=["HOUSEHOLD"])
            self.assertEqual(r_fr["mode"], "category")
            self.assertEqual(r_fr["receipt_lines_count"], 3)
            self.assertAlmostEqual(r_fr["total_weight_kg"], 2.405, places=3)

            # Subcategory: "warzyw" -> potatoes + 2 onions + Pomidory malin. = 4 items, 3.5 kg
            r_vg = mgr.query_purchase_items(query="Ile kilogramów warzyw kupiliśmy w 2026 roku?", allowed_scopes=["HOUSEHOLD"])
            self.assertEqual(r_vg["mode"], "category")
            self.assertEqual(r_vg["receipt_lines_count"], 4)
            self.assertAlmostEqual(r_vg["total_weight_kg"], 3.5, places=3)

            # Individual: Banany -> excludes OwsiaLubBananTru100g, counts unitless luz 1.1 kg!
            r_ban = mgr.query_purchase_items(query="Ile kilogramów bananów kupiliśmy w 2026 roku?", allowed_scopes=["HOUSEHOLD"])
            self.assertEqual(r_ban["receipt_lines_count"], 1)
            self.assertTrue(r_ban["all_weight_lines"])
            self.assertAlmostEqual(r_ban["total_weight_kg"], 1.1, places=3)

            # Individual: Cebula -> excludes MetCebulSokoł170g, separates 1.5 kg + 2 szt.!
            r_ceb = mgr.query_purchase_items(query="Ile kilogramów cebuli kupiliśmy w 2026 roku?", allowed_scopes=["HOUSEHOLD"])
            self.assertEqual(r_ceb["receipt_lines_count"], 2)
            self.assertAlmostEqual(r_ceb["total_weight_kg"], 1.5, places=3)
            self.assertEqual(r_ceb["non_weight_lines_count"], 1)

            # Individual: Ziemniaki -> picks up abbreviated "Ziemn.wcz. PL luz"!
            r_pot = mgr.query_purchase_items(query="Ile kilogramów ziemniaków kupiliśmy w 2026 roku?", allowed_scopes=["HOUSEHOLD"])
            self.assertEqual(r_pot["receipt_lines_count"], 1)
            self.assertAlmostEqual(r_pot["total_weight_kg"], 2.0, places=3)

        # 3. Direct-query eligibility & natural Polish voice rendering
        self.assertTrue(ExpenseManager.is_direct_purchase_query("Ile kilogramów owoców i warzyw kupiliśmy w 2026 roku?"))
        self.assertTrue(ExpenseManager.is_direct_purchase_query("Kiedy ostatnio kupiliśmy masło?"))
        self.assertFalse(ExpenseManager.is_direct_purchase_query("Ile wydaliśmy na pieluchy w listopadzie i ile wynosi rozliczenie?"))
        self.assertFalse(ExpenseManager.is_direct_purchase_query("Dlaczego wydaliśmy tyle na warzywa?"))

        ans = ExpenseManager.build_direct_voice_answer("Ile kilogramów owoców i warzyw kupiliśmy w 2026 roku?", r_all)
        self.assertIsNotNone(ans)
        self.assertIn("5,9 kg owoców i warzyw", ans or "")

        # 4. TurnHandler uses `ledger_direct` fast-path (ZERO Bocian calls) AND strips finance L3 bloat on LLM path!
        from orchestrator.safety import SafetyPolicy

        fake_llm = MagicMock()
        handler = TurnHandler(local_llm=fake_llm, safety=SafetyPolicy(), gemini=None, pg=None)
        priv = PrivacyState(
            mode=HouseMode.SOLO_PRZEMEK,
            present_ids=frozenset({"przemek"}),
        )
        res = handler.handle_turn(
            question="Ile kilogramów owoców i warzyw kupiliśmy w 2026 roku?",
            requester_id="przemek",
            speaker_name="Przemek",
            zone="biuro",
            channel="public",
            privacy=priv,
            domain_context=[
                {
                    "kind": "expenses_ledger",
                    "title": "Wydatki, rachunki i paragony",
                    "scope": "HOUSEHOLD",
                    "category": "finance",
                    "strict_local": True,
                    "text": "DOKŁADNE ZESTAWIENIE",
                    "direct_answer": ans,
                }
            ],
        )
        self.assertEqual(res.backend, "ledger_direct")
        self.assertIn("5,9 kg owoców i warzyw", res.text)
        fake_llm.assert_not_called()

        # Verify redundant category='finance' L3 receipt facts are stripped when expenses_ledger domain_context is present
        formatted = TurnHandler._format_facts(
            facts=[
                L3Fact(fact_id=1, scope="HOUSEHOLD", owner_id="przemek", category="finance", content="Wydatek (2026-04-11): Biedronka..."),
                L3Fact(fact_id=2, scope="HOUSEHOLD", owner_id="przemek", category="preferences", content="Przemek lubi jabłka Gala"),
            ],
            l2_summary="",
            private_note=None,
            domain_context=[{"kind": "expenses_ledger", "title": "Wydatki", "text": "Podsumowanie z bazy"}],
        )
        self.assertNotIn("Biedronka", formatted)
        self.assertIn("Przemek lubi jabłka Gala", formatted)

    def test_backfill_recurring_expenses_dry_run_idempotency_splits_and_dates(self) -> None:
        from orchestrator.household_ledger import (
            ExpenseManager,
            iter_recurring_dates_in_range,
        )

        # 1. Schedule date generator across monthly (day=31 clamping), quarterly, yearly, weekly, once
        m_dates = iter_recurring_dates_in_range(
            dt.date(2026, 12, 31),
            "monthly",
            day_of_month=31,
            date_from=dt.date(2026, 1, 1),
            date_to=dt.date(2026, 4, 30),
        )
        self.assertEqual(m_dates, [dt.date(2026, 1, 31), dt.date(2026, 2, 28), dt.date(2026, 3, 31), dt.date(2026, 4, 30)])

        q_dates = iter_recurring_dates_in_range(
            dt.date(2027, 1, 15),
            "quarterly",
            day_of_month=15,
            date_from=dt.date(2026, 1, 1),
            date_to=dt.date(2026, 12, 31),
        )
        self.assertEqual(q_dates, [dt.date(2026, 1, 15), dt.date(2026, 4, 15), dt.date(2026, 7, 15), dt.date(2026, 10, 15)])

        y_dates = iter_recurring_dates_in_range(
            dt.date(2027, 5, 10),
            "yearly",
            day_of_month=10,
            date_from=dt.date(2024, 1, 1),
            date_to=dt.date(2026, 12, 31),
        )
        self.assertEqual(y_dates, [dt.date(2024, 5, 10), dt.date(2025, 5, 10), dt.date(2026, 5, 10)])

        w_dates = iter_recurring_dates_in_range(
            dt.date(2026, 12, 21),
            "weekly",
            interval_count=2,
            date_from=dt.date(2026, 11, 1),
            date_to=dt.date(2026, 12, 10),
        )
        self.assertEqual(w_dates, [dt.date(2026, 11, 9), dt.date(2026, 11, 23), dt.date(2026, 12, 7)])

        # 2. Full ExpenseManager.backfill_recurring_expenses workflow with in-memory DB stub
        import contextlib

        stored_expenses: list[dict[str, Any]] = [
            # Manual booking for rule #1 in Oct 2026 on day 8 (different day from rule day=10 -> MUST skip Oct 2026!)
            {
                "expense_id": 1,
                "recurring_id": 1,
                "expense_date": dt.date(2026, 10, 8),
                "recurring_period_key": None,
                "amount": Decimal("2000.00"),
            }
        ]
        recurring_rules: list[dict[str, Any]] = [
            {
                "recurring_id": 1,
                "title": "Czynsz",
                "amount": 2000.0,
                "is_variable_amount": False,
                "currency": "PLN",
                "category": "dom i rachunki",
                "merchant": "Wspólnota",
                "scope": "HOUSEHOLD",
                "paid_by": "przemek",
                "payer_splits": [
                    {"payer": "przemek", "mode": "percent", "pct": 60.0, "amount": 1200.0},
                    {"payer": "marta", "mode": "percent", "pct": 40.0, "amount": 800.0},
                ],
                "beneficiary": "dom",
                "cadence": "monthly",
                "interval_count": 1,
                "day_of_month": 10,
                "start_date": "2026-11-01",
                "end_date": None,
                "next_due_date": "2027-01-10",
                "active": True,
                "vehicle_id": None,
                "vehicle_expense_type": "",
                "notes": "",
            },
            {
                "recurring_id": 2,
                "title": "Leasing Skoda",
                "amount": 1500.0,
                "is_variable_amount": False,
                "currency": "PLN",
                "category": "transport i auto",
                "merchant": "VWFS",
                "scope": "HOUSEHOLD",
                "paid_by": "przemek",
                "payer_splits": [],
                "beneficiary": "wspolne",
                "cadence": "monthly",
                "interval_count": 1,
                "day_of_month": 5,
                "start_date": "2026-09-01",
                "end_date": None,
                "next_due_date": "2027-01-05",
                "active": True,
                "vehicle_id": 7,
                "vehicle_expense_type": "leasing",
                "notes": "",
            },
            {
                "recurring_id": 3,
                "title": "Gaz (zmienna)",
                "amount": None,
                "is_variable_amount": True,
                "currency": "PLN",
                "category": "dom i rachunki",
                "merchant": "myORLEN",
                "scope": "HOUSEHOLD",
                "paid_by": "przemek",
                "payer_splits": [],
                "beneficiary": "dom",
                "cadence": "monthly",
                "interval_count": 1,
                "day_of_month": 20,
                "start_date": "2026-09-01",
                "end_date": None,
                "next_due_date": "2027-01-20",
                "active": True,
                "vehicle_id": None,
                "vehicle_expense_type": "",
                "notes": "",
            },
            {
                "recurring_id": 4,
                "title": "Podatek roczny (jednorazowy)",
                "amount": 450.0,
                "is_variable_amount": False,
                "currency": "PLN",
                "category": "dom i rachunki",
                "merchant": "UM",
                "scope": "HOUSEHOLD",
                "paid_by": "przemek",
                "payer_splits": [],
                "beneficiary": "dom",
                "cadence": "once",
                "interval_count": 1,
                "day_of_month": None,
                "start_date": "2026-10-15",
                "end_date": None,
                "next_due_date": "2026-10-15",
                "active": True,
                "vehicle_id": None,
                "vehicle_expense_type": "",
                "notes": "",
            },
        ]
        due_updates: list[tuple] = []

        class _BackfillPg:
            @contextlib.contextmanager
            def _tx(self):
                class _Cur:
                    def __init__(self) -> None:
                        self._rows: list[tuple] = []

                    def execute(self, sql: str, params=()):
                        ql = " ".join(sql.split()).lower()
                        self._rows = []
                        if "select expense_date, recurring_period_key from expenses where recurring_id = %s" in ql:
                            rid = int(params[0])
                            self._rows = [(e["expense_date"], e.get("recurring_period_key")) for e in stored_expenses if e["recurring_id"] == rid]
                        elif "update recurring_expenses set next_due_date" in ql:
                            due_updates.append(params)

                    def fetchall(self):
                        return list(self._rows)

                    def fetchone(self):
                        return self._rows[0] if self._rows else None

                yield _Cur()

        mgr = ExpenseManager(_BackfillPg())
        added_calls: list[dict[str, Any]] = []

        def _fake_add_expense(**kw: Any) -> dict[str, Any]:
            rec = {"expense_id": len(stored_expenses) + 1, **kw}
            stored_expenses.append(rec)
            added_calls.append(rec)
            return rec

        with unittest.mock.patch.object(mgr, "list_recurring", return_value=recurring_rules), unittest.mock.patch.object(
            mgr, "add_expense", side_effect=_fake_add_expense
        ):
            # A. Dry-run over Oct-Dec 2026 (respect_start_date=False -> Czynsz gets Nov & Dec [Oct skipped!], Leasing gets Oct, Nov, Dec!)
            preview = mgr.backfill_recurring_expenses(
                date_from="2026-10-01",
                date_to="2026-12-31",
                respect_start_date=False,
                dry_run=True,
            )
            self.assertTrue(preview["ok"])
            self.assertTrue(preview["dry_run"])
            self.assertEqual(preview["created_count"], 5)  # 2 Czynsz + 3 Leasing
            self.assertEqual(preview["skipped_existing_count"], 1)  # Oct Czynsz manual entry
            self.assertEqual(preview["skipped_variable_count"], 1)  # Gaz
            self.assertEqual(preview["skipped_once_count"], 1)  # Podatek
            self.assertAlmostEqual(preview["total_amount_pln"], 8500.0, places=2)
            self.assertEqual(len(added_calls), 0)  # Dry-run writes NOTHING!

            # B. Real run -> creates 5 entries with right sections & splits, does NOT pull future 2027-01-10 next_due_date backwards!
            real = mgr.backfill_recurring_expenses(
                date_from="2026-10-01",
                date_to="2026-12-31",
                respect_start_date=False,
                dry_run=False,
            )
            self.assertEqual(real["created_count"], 5)
            self.assertEqual(len(added_calls), 5)
            self.assertEqual(due_updates, [])  # 2027-01-10 > 2026-12-10 -> NOT pulled backwards!
            czynsz_added = [c for c in added_calls if c["recurring_id"] == 1]
            self.assertEqual([c["expense_date"].isoformat() for c in czynsz_added], ["2026-11-10", "2026-12-10"])
            self.assertEqual(czynsz_added[0]["expense_section"], "bills")
            self.assertEqual(len(czynsz_added[0]["payer_splits"]), 2)
            leasing_added = [c for c in added_calls if c["recurring_id"] == 2]
            self.assertEqual(len(leasing_added), 3)
            self.assertEqual(leasing_added[0]["expense_section"], "vehicles")
            self.assertEqual(leasing_added[0]["vehicle_id"], 7)

            # C. Re-running same range is 100% idempotent (0 new, 6 skipped)!
            again = mgr.backfill_recurring_expenses(
                date_from="2026-10-01",
                date_to="2026-12-31",
                respect_start_date=False,
                dry_run=False,
            )
            self.assertEqual(again["created_count"], 0)
            self.assertEqual(again["skipped_existing_count"], 6)

        # 3. Verify UI wiring for myORLEN & recurring fixed backfill modal
        repo = Path(__file__).resolve().parent.parent.parent
        html = (repo / "orchestrator" / "admin_static" / "index.html").read_text(encoding="utf-8")
        ledger_js = (repo / "orchestrator" / "admin_static" / "ledger.js").read_text(encoding="utf-8")
        for tok in ("recurring-backfill-modal", "rec-bf-from", "rec-bf-to", "er-mode-myorlen", "er-myorlen-linked-rec", "er-myorlen-mfa-box"):
            self.assertIn(tok, html)
        for tok in ("openBackfillModal", "applyRecBackfillPreset", "submitMyOrlenLogin", "/api/expenses/recurring/backfill", "/api/expenses/ereceipts/myorlen/login", "ERECEIPT_PROVIDER_MODES", "opt.disabled = !ok"):
            self.assertIn(tok, ledger_js)
        # Guard against DOMStringMap SyntaxError: dataset keys MUST NEVER embed raw hyphenated idPrefix
        self.assertNotIn("dataset[`psBound_${cfg.idPrefix}`]", ledger_js)

    def test_utilities_analytics_yoy_shadow_period_attribution_and_seasonality(self) -> None:
        from orchestrator.household_ledger import ExpenseManager

        sample_exps = [
            # 2026 Nov bill (issued Dec 2, paid Dec 10, attributed to 2026-11)
            {
                "expense_id": 1,
                "title": "Gaz — P/0014/26",
                "amount": 678.11,
                "currency": "PLN",
                "category": "dom i rachunki",
                "merchant": "myORLEN (PGNiG Gaz)",
                "scope": "HOUSEHOLD",
                "paid_by": "przemek",
                "expense_date": "2026-11-30",
                "source": "eparagon_myorlen",
                "expense_section": "bills",
                "document_type": "invoice",
                "document_number": "P/0014/26",
                "notes": "eBOK myORLEN (PPG) • okres 2026-11-01 – 2026-11-30 • zużycie: 168,0 m³ / 1948 kWh",
                "utility_meta": {
                    "utility_type": "gas",
                    "period_start": "2026-11-01",
                    "period_end": "2026-11-30",
                    "issue_date": "2026-12-02",
                    "due_date": "2026-12-16",
                    "paid_date": "2026-12-10",
                    "is_paid": True,
                    "wear_m3": 168.0,
                    "wear_kwh": 1948.0,
                },
            },
            # 2025 Nov bill (149 m3, 592.37 PLN -> YoY Nov delta = +12.8% m3, +14.5% PLN)
            {
                "expense_id": 2,
                "title": "Gaz — P/0012/25",
                "amount": 592.37,
                "currency": "PLN",
                "category": "dom i rachunki",
                "merchant": "myORLEN (PGNiG Gaz)",
                "scope": "HOUSEHOLD",
                "paid_by": "przemek",
                "expense_date": "2025-11-30",
                "source": "eparagon_myorlen",
                "expense_section": "bills",
                "document_type": "invoice",
                "document_number": "P/0012/25",
                "notes": "eBOK myORLEN (PPG) • okres 2025-11-01 – 2025-11-30 • zużycie: 149,0 m³ / 1732 kWh",
                "utility_meta": {
                    "utility_type": "gas",
                    "period_start": "2025-11-01",
                    "period_end": "2025-11-30",
                    "issue_date": "2025-12-04",
                    "paid_date": "2025-12-11",
                    "is_paid": True,
                    "wear_m3": 149.0,
                    "wear_kwh": 1732.0,
                },
            },
            # 2026 Aug bill with 1-day July 31 meter overhang -> MUST snap 100% into 2026-08!
            {
                "expense_id": 3,
                "title": "Gaz — P/0011/26",
                "amount": 133.53,
                "currency": "PLN",
                "category": "dom i rachunki",
                "merchant": "myORLEN (PGNiG Gaz)",
                "scope": "HOUSEHOLD",
                "paid_by": "przemek",
                "expense_date": "2026-08-31",
                "source": "eparagon_myorlen",
                "expense_section": "bills",
                "document_type": "invoice",
                "document_number": "P/0011/26",
                "notes": "okres 2026-07-31 – 2026-08-31 • zużycie: 16,0 m³ / 186 kWh",
                "utility_meta": {
                    "utility_type": "gas",
                    "period_start": "2026-07-31",
                    "period_end": "2026-08-31",
                    "issue_date": "2026-08-31",
                    "is_paid": True,
                    "wear_m3": 16.0,
                    "wear_kwh": 186.0,
                },
            },
            # 2025 Aug bill (18 m3 -> -11.1% YoY!)
            {
                "expense_id": 4,
                "title": "Gaz — P/0009/25",
                "amount": 98.61,
                "currency": "PLN",
                "category": "dom i rachunki",
                "merchant": "myORLEN (PGNiG Gaz)",
                "scope": "HOUSEHOLD",
                "paid_by": "przemek",
                "expense_date": "2025-08-31",
                "source": "eparagon_myorlen",
                "expense_section": "bills",
                "document_type": "invoice",
                "document_number": "P/0009/25",
                "notes": "okres 2025-08-01 – 2025-08-31 • zużycie: 18,0 m³ / 209 kWh",
                "utility_meta": {
                    "utility_type": "gas",
                    "period_start": "2025-08-01",
                    "period_end": "2025-08-31",
                    "issue_date": "2025-09-03",
                    "is_paid": True,
                    "wear_m3": 18.0,
                    "wear_kwh": 209.0,
                },
            },
            # Small interest note (excluded from default chart/unit-price, included when toggled)
            {
                "expense_id": 5,
                "title": "Gaz — NO/0004/26",
                "amount": 0.70,
                "currency": "PLN",
                "category": "dom i rachunki",
                "merchant": "myORLEN (PGNiG Gaz)",
                "scope": "HOUSEHOLD",
                "paid_by": "przemek",
                "expense_date": "2026-11-30",
                "source": "eparagon_myorlen",
                "expense_section": "bills",
                "document_type": "invoice",
                "document_number": "NO/0004/26",
                "notes": "eBOK myORLEN (Nota odsetkowa)",
                "utility_meta": {"utility_type": "gas", "is_interest_note": True, "is_paid": True},
            },
            # Vehicle LPG fillup MUST NOT contaminate household gas analytics!
            {
                "expense_id": 6,
                "title": "Tankowanie gaz LPG Orlen",
                "amount": 150.00,
                "currency": "PLN",
                "category": "transport i auto",
                "merchant": "Orlen Stacja Paliw",
                "scope": "HOUSEHOLD",
                "paid_by": "przemek",
                "expense_date": "2026-11-15",
                "source": "manual",
                "expense_section": "vehicles",
                "vehicle_id": 1,
                "notes": "",
                "utility_meta": {},
            },
        ]

        mgr = ExpenseManager(MagicMock())
        with unittest.mock.patch.object(mgr, "list_expenses", return_value=sample_exps):
            an = mgr.get_utilities_analytics(
                utility_type="gas",
                period_mode="year",
                year=2026,
                include_interest_notes=False,
                today_override=dt.date(2026, 12, 29),
            )
        self.assertTrue(an["ok"])
        self.assertEqual(len(an["months"]), 12)
        by_m = {m["month"]: m for m in an["months"]}
        # August snapped cleanly (16 m3 in Aug, 0 in Jul!) vs 18 m3 in Aug 2025 -> -11.1%
        self.assertEqual(by_m["2026-07"]["wear_m3"], 0.0)
        self.assertEqual(by_m["2026-08"]["wear_m3"], 16.0)
        self.assertEqual(by_m["2026-08"]["prev_wear_m3"], 18.0)
        self.assertAlmostEqual(by_m["2026-08"]["yoy_m3_pct"], -11.1, places=1)
        # November: 168 vs 149 m3 (+12.8%), 678.11 vs 592.37 PLN (+14.5%), LPG & interest note excluded!
        self.assertEqual(by_m["2026-11"]["wear_m3"], 168.0)
        self.assertEqual(by_m["2026-11"]["prev_wear_m3"], 149.0)
        self.assertAlmostEqual(by_m["2026-11"]["yoy_m3_pct"], 12.8, places=1)
        self.assertAlmostEqual(by_m["2026-11"]["cost_pln"], 678.11, places=2)
        # Comparable KPI deltas: 184 vs 167 m3 across 2 overlapping months
        self.assertEqual(an["kpis"]["deltas"]["comparable_months"], 2)
        self.assertAlmostEqual(an["kpis"]["current"]["wear_m3"], 184.0, places=1)
        self.assertAlmostEqual(an["kpis"]["previous_yoy"]["wear_m3"], 167.0, places=1)
        # Full invoice metadata preserved
        nov_inv = next(i for i in an["invoices"] if i["document_number"] == "P/0014/26")
        self.assertEqual(nov_inv["issue_date"], "2026-12-02")
        self.assertEqual(nov_inv["paid_date"], "2026-12-10")
        self.assertEqual(nov_inv["attributed_month"], "2026-11")

        # UI wiring check
        repo = Path(__file__).resolve().parent.parent.parent
        html = (repo / "orchestrator" / "admin_static" / "index.html").read_text(encoding="utf-8")
        ledger_js = (repo / "orchestrator" / "admin_static" / "ledger.js").read_text(encoding="utf-8")
        css = (repo / "orchestrator" / "admin_static" / "style.css").read_text(encoding="utf-8")
        for tok in ("subpanel-expenses-utilities", "util-yoy-chart-stage", "util-yoy-tooltip", "util-invoices-tbody"):
            self.assertIn(tok, html)
        for tok in ("loadUtilitiesPanel", "renderUtilitiesShadowChart", "/api/expenses/utilities/analytics"):
            self.assertIn(tok, ledger_js)
        for tok in (".util-bar-shadow", ".util-bar-cur", ".util-tooltip"):
            self.assertIn(tok, css)

    def test_fixed_recurring_amount_changes_never_mutate_booked_instances_and_resolve_by_date(self) -> None:
        from contextlib import contextmanager
        from decimal import Decimal
        from unittest.mock import patch
        from orchestrator.household_ledger import (
            ExpenseManager,
            effective_current_and_next_rate,
            normalize_amount_history,
            record_recurring_amount_change,
            resolve_recurring_amount_for_date,
        )

        # 1. Pure rate-history helpers
        h0 = record_recurring_amount_change(
            [],
            old_amount=Decimal("524.00"),
            new_amount=Decimal("580.00"),
            effective_from="2027-01-01",
            baseline_date="2025-01-04",
            note="Podwyżka czynszu 2027",
        )
        self.assertEqual(len(h0), 2)
        self.assertEqual(h0[0]["effective_from"], "2025-01-04")
        self.assertAlmostEqual(h0[0]["amount"], 524.0, places=2)
        self.assertEqual(h0[1]["effective_from"], "2027-01-01")
        self.assertAlmostEqual(h0[1]["amount"], 580.0, places=2)
        # Date resolution across historical & future boundaries
        self.assertEqual(resolve_recurring_amount_for_date(Decimal("524.00"), h0, "2025-06-04"), Decimal("524.00"))
        self.assertEqual(resolve_recurring_amount_for_date(Decimal("524.00"), h0, "2026-12-04"), Decimal("524.00"))
        self.assertEqual(resolve_recurring_amount_for_date(Decimal("524.00"), h0, "2027-01-04"), Decimal("580.00"))
        # Variable rule stays None even if history passed
        self.assertIsNone(resolve_recurring_amount_for_date(None, h0, "2027-01-04"))
        # Current vs scheduled future rate
        cur_before, nxt_before = effective_current_and_next_rate(Decimal("524.00"), h0, today=dt.date(2026, 12, 29))
        self.assertEqual(cur_before, Decimal("524.00"))
        self.assertIsNotNone(nxt_before)
        self.assertEqual(nxt_before["effective_from"], "2027-01-01")
        self.assertAlmostEqual(nxt_before["amount"], 580.0, places=2)
        cur_after, nxt_after = effective_current_and_next_rate(Decimal("524.00"), h0, today=dt.date(2027, 1, 2))
        self.assertEqual(cur_after, Decimal("580.00"))
        self.assertIsNone(nxt_after)
        self.assertEqual(len(normalize_amount_history(h0)), 2)

        # 2. In-memory DB stub verifying update_recurring NEVER executes UPDATE on `expenses`
        #    and backfill + log_recurring_now use date-resolved rates while preserving booked instances!
        booked_expenses: list[dict[str, object]] = [
            {"expense_id": 101, "recurring_id": 5, "expense_date": dt.date(2025, 11, 4), "amount": Decimal("524.00"), "recurring_period_key": "rec:5:2025-11-04"},
            {"expense_id": 102, "recurring_id": 5, "expense_date": dt.date(2025, 12, 4), "amount": Decimal("524.00"), "recurring_period_key": "rec:5:2025-12-04"},
        ]
        rec_state: dict[str, object] = {
            "recurring_id": 5,
            "title": "Czynsz i opłaty stałe",
            "amount": Decimal("524.00"),
            "currency": "PLN",
            "category": "dom i rachunki",
            "merchant": "Wspólnota",
            "scope": "HOUSEHOLD",
            "paid_by": "przemek",
            "cadence": "monthly",
            "interval_count": 1,
            "day_of_month": 4,
            "start_date": dt.date(2025, 11, 4),
            "end_date": None,
            "next_due_date": dt.date(2026, 1, 4),
            "auto_log": True,
            "remind_days_before": 3,
            "active": True,
            "notes": "",
            "last_generated_at": None,
            "created_at": None,
            "updated_at": None,
            "beneficiary": "dom",
            "vehicle_id": None,
            "vehicle_expense_type": "",
            "vehicle_name": None,
            "payer_splits_json": [],
            "amount_history_json": [],
        }
        sql_log: list[str] = []

        def _rec_tuple() -> tuple:
            s = rec_state
            return (
                s["recurring_id"], s["title"], s["amount"], s["currency"], s["category"], s["merchant"],
                s["scope"], s["paid_by"], s["cadence"], s["interval_count"], s["day_of_month"],
                s["start_date"], s["end_date"], s["next_due_date"], s["auto_log"], s["remind_days_before"],
                s["active"], s["notes"], s["last_generated_at"], s["created_at"], s["updated_at"],
                s["beneficiary"], s["vehicle_id"], s["vehicle_expense_type"], s["vehicle_name"],
                s["payer_splits_json"], s["amount_history_json"],
            )

        class _StubCur:
            def __init__(self) -> None:
                self._rows: list[tuple] = []

            def execute(self, sql: str, params=None) -> None:
                ql = " ".join(str(sql).lower().split())
                sql_log.append(ql)
                self._rows = []
                # STRICT INVARIANT: update_recurring MUST NEVER touch booked `expenses` rows!
                if ql.startswith("update expenses"):
                    raise AssertionError(f"Unexpected mutation of already-booked expenses: {ql}")
                if "from recurring_expenses r" in ql and "where r.recurring_id = %s" in ql:
                    self._rows = [_rec_tuple()]
                elif "from recurring_expenses r" in ql:
                    self._rows = [_rec_tuple()]
                elif "select count(*), min(expense_date) from expenses where recurring_id = %s" in ql:
                    dates = [e["expense_date"] for e in booked_expenses if e["recurring_id"] == int(params[0])]
                    self._rows = [(len(dates), min(dates) if dates else None)]
                elif "select expense_date, recurring_period_key from expenses where recurring_id = %s" in ql:
                    self._rows = [
                        (e["expense_date"], e["recurring_period_key"])
                        for e in booked_expenses
                        if e["recurring_id"] == int(params[0])
                    ]
                elif "from expenses where recurring_id = any" in ql:
                    amts = [float(e["amount"]) for e in booked_expenses]
                    self._rows = [(5, len(amts), sum(amts) / len(amts), False, amts[-1])]
                elif ql.startswith("update recurring_expenses set title = %s"):
                    rec_state["title"] = params[0]
                    rec_state["amount"] = params[1]
                    rec_state["currency"] = params[2]
                    rec_state["category"] = params[3]
                    rec_state["merchant"] = params[4]
                    rec_state["scope"] = params[5]
                    rec_state["paid_by"] = params[6]
                    rec_state["payer_splits_json"] = json.loads(params[7])
                    rec_state["beneficiary"] = params[8]
                    rec_state["cadence"] = params[9]
                    rec_state["interval_count"] = params[10]
                    rec_state["day_of_month"] = params[11]
                    rec_state["start_date"] = params[12]
                    rec_state["end_date"] = params[13]
                    rec_state["next_due_date"] = params[14]
                    rec_state["auto_log"] = params[15]
                    rec_state["remind_days_before"] = params[16]
                    rec_state["active"] = params[17]
                    rec_state["notes"] = params[18]
                    rec_state["vehicle_id"] = params[19]
                    rec_state["vehicle_expense_type"] = params[20]
                    rec_state["amount_history_json"] = json.loads(params[21])
                elif ql.startswith("update recurring_expenses set next_due_date = %s"):
                    rec_state["next_due_date"] = params[0]
                    rec_state["active"] = params[1]

            def fetchone(self):
                return self._rows[0] if self._rows else None

            def fetchall(self):
                return list(self._rows)

        class _StubPg:
            @contextmanager
            def _tx(self):
                yield _StubCur()

        mgr = ExpenseManager(_StubPg())

        # A. Change fixed fee from 524 -> 580 effective 2026-01-01:
        #    booked 2025-11 & 2025-12 rows MUST stay untouched at 524.00!
        updated = mgr.update_recurring(
            5,
            amount="580.00",
            amount_effective_from="2026-01-01",
            amount_change_note="Waloryzacja 2026",
            include_vaults=True,
        )
        self.assertEqual(updated["preserved_booked_count"], 2)
        self.assertEqual([e["amount"] for e in booked_expenses], [Decimal("524.00"), Decimal("524.00")])
        self.assertEqual(len(updated["amount_history"]), 2)
        self.assertEqual(updated["amount_history"][0]["effective_from"], "2025-11-04")
        self.assertAlmostEqual(updated["amount_history"][0]["amount"], 524.0, places=2)
        self.assertEqual(updated["amount_history"][1]["effective_from"], "2026-01-01")
        self.assertAlmostEqual(updated["amount_history"][1]["amount"], 580.0, places=2)

        # B. Backfill across 2025-10..2026-02:
        #    - 2025-10 (missing, before 2026-01-01) -> booked at 524.00!
        #    - 2025-11 & 2025-12 (already booked at 524.00) -> SKIPPED, UNTOUCHED!
        #    - 2026-01 & 2026-02 (missing, on/after 2026-01-01) -> booked at 580.00!
        def _fake_add_expense(**kw):
            row = {
                "expense_id": 200 + len(booked_expenses),
                "recurring_id": kw["recurring_id"],
                "expense_date": kw["expense_date"],
                "amount": Decimal(str(kw["amount"])).quantize(Decimal("0.01")),
                "recurring_period_key": kw["recurring_period_key"],
            }
            booked_expenses.append(row)
            return {**row, "duplicate": False}

        with patch.object(mgr, "add_expense", side_effect=_fake_add_expense):
            bf = mgr.backfill_recurring_expenses(
                date_from="2025-10-01",
                date_to="2026-02-28",
                recurring_ids=[5],
                dry_run=False,
            )
            self.assertEqual(bf["created_count"], 3)
            self.assertEqual(bf["skipped_existing_count"], 2)
            by_d = {e["expense_date"].isoformat(): e["amount"] for e in booked_expenses}
            self.assertEqual(by_d["2025-10-04"], Decimal("524.00"))
            self.assertEqual(by_d["2025-11-04"], Decimal("524.00"))  # untouched!
            self.assertEqual(by_d["2025-12-04"], Decimal("524.00"))  # untouched!
            self.assertEqual(by_d["2026-01-04"], Decimal("580.00"))
            self.assertEqual(by_d["2026-02-04"], Decimal("580.00"))
            self.assertEqual(bf["per_rule"][0]["amounts_used"], [524.0, 580.0])

            # C. Manual log_recurring_now with new rate 610.00 + update_rule_amount=True:
            #    books 2026-03-04 at 610.00, appends 610.00 to rule history, leaves all 5 prior booked rows intact!
            lr = mgr.log_recurring_now(
                5,
                as_of=dt.date(2026, 3, 4),
                amount="610.00",
                update_rule_amount=True,
                include_vaults=True,
            )
            self.assertTrue(lr["rule_amount_updated"])
            self.assertEqual(lr["expense"]["amount"], Decimal("610.00"))
            by_d2 = {e["expense_date"].isoformat(): e["amount"] for e in booked_expenses}
            self.assertEqual(by_d2["2025-11-04"], Decimal("524.00"))
            self.assertEqual(by_d2["2026-01-04"], Decimal("580.00"))
            self.assertEqual(by_d2["2026-03-04"], Decimal("610.00"))
            self.assertEqual(len(rec_state["amount_history_json"]), 3)

    def test_energy_combined_medium_per_utility_tooltips_and_overview_media_3way_split(self) -> None:
        """Verify `energy` (Gaz+Prąd), `all` cost-only allowed_metrics, `by_utility` breakdown, and 3-way Media/Zakupy/Opłaty split."""
        import contextlib
        from unittest.mock import patch
        from orchestrator.household_ledger import ExpenseManager

        sample_exps = [
            {
                "expense_id": 1,
                "title": "Gaz — P/2026/11",
                "merchant": "myORLEN (PGNiG)",
                "amount": 500.0,
                "currency": "PLN",
                "category": "dom i rachunki",
                "expense_section": "bills",
                "expense_date": "2026-11-30",
                "source": "eparagon_myorlen",
                "scope": "HOUSEHOLD",
                "paid_by": "przemek",
                "beneficiary": "dom",
                "recurring_id": 7,
                "receipt_asset_uri": None,
                "items": [],
                "notes": "",
                "utility_meta": {
                    "utility_type": "gas",
                    "period_start": "2026-11-01",
                    "period_end": "2026-11-30",
                    "wear_m3": 100.0,
                    "wear_kwh": 1120.0,
                    "is_paid": True,
                    "is_forecast": False,
                },
            },
            {
                "expense_id": 2,
                "title": "Prąd — TAURON Nov",
                "merchant": "TAURON",
                "amount": 350.0,
                "currency": "PLN",
                "category": "dom i rachunki",
                "expense_section": "bills",
                "expense_date": "2026-11-20",
                "source": "eparagon_tauron",
                "scope": "HOUSEHOLD",
                "paid_by": "przemek",
                "beneficiary": "dom",
                "recurring_id": 14,
                "receipt_asset_uri": None,
                "items": [],
                "notes": "",
                "utility_meta": {
                    "utility_type": "electricity",
                    "period_start": "2026-11-01",
                    "period_end": "2026-11-30",
                    "wear_kwh": 320.0,
                    "is_paid": True,
                    "is_forecast": True,
                    "billing_role": "forecast",
                },
            },
            {
                "expense_id": 3,
                "title": "Woda i ścieki MPWiK",
                "merchant": "MPWiK",
                "amount": 150.0,
                "currency": "PLN",
                "category": "dom i rachunki",
                "expense_section": "bills",
                "expense_date": "2026-11-15",
                "source": "recurring",
                "scope": "HOUSEHOLD",
                "paid_by": "marta",
                "beneficiary": "dom",
                "recurring_id": 19,
                "receipt_asset_uri": None,
                "items": [],
                "notes": "Zużycie 10 m3",
                "utility_meta": {
                    "utility_type": "water",
                    "period_start": "2026-11-01",
                    "period_end": "2026-11-30",
                    "wear_m3": 10.0,
                    "is_paid": True,
                    "is_forecast": False,
                },
            },
            {
                "expense_id": 4,
                "title": "Czynsz i opłaty stałe",
                "merchant": "Wspólnota",
                "amount": 800.0,
                "currency": "PLN",
                "category": "dom i rachunki",
                "expense_section": "bills",
                "expense_date": "2026-11-04",
                "source": "recurring",
                "scope": "HOUSEHOLD",
                "paid_by": "przemek",
                "beneficiary": "dom",
                "recurring_id": 5,
                "receipt_asset_uri": None,
                "items": [],
                "notes": "",
                "utility_meta": {},
            },
            {
                "expense_id": 5,
                "title": "Woda mineralna Żywiec 6-pak",
                "merchant": "Lidl",
                "amount": 200.0,
                "currency": "PLN",
                "category": "spożywcze",
                "expense_section": "purchases",
                "expense_date": "2026-11-18",
                "source": "eparagon_lidl",
                "scope": "HOUSEHOLD",
                "paid_by": "marta",
                "beneficiary": "wspolne",
                "recurring_id": None,
                "receipt_asset_uri": None,
                "items": [],
                "notes": "",
                "utility_meta": {},
            },
        ]

        class _Cur:
            def __init__(self) -> None:
                self._rows: list[tuple] = []

            def execute(self, sql: str, params=()) -> None:
                q = " ".join(sql.split()).lower()
                if "group by ym" in q:
                    self._rows = [("2026-11", 2000.0, 800.0, 200.0, 0.0, 1000.0)]
                elif "select coalesce(sum(amount), 0) from expenses" in q:
                    self._rows = [(0.0,)]
                else:
                    self._rows = []

            def fetchall(self):
                return list(self._rows)

            def fetchone(self):
                return self._rows[0] if self._rows else None

        class _Pg:
            @contextlib.contextmanager
            def _tx(self):
                yield _Cur()

        mgr = ExpenseManager(_Pg())
        # Retail grocery "Woda mineralna" MUST NOT be detected as water utility!
        self.assertIsNone(mgr._detect_utility_type(sample_exps[4]))

        with patch.object(mgr, "list_expenses", return_value=sample_exps), patch.object(
            mgr, "list_recurring", return_value=[]
        ):
            # 1. Combined `energy` (Gaz + Prąd): 1120 + 320 = 1440 kWh, 500 + 350 = 850 PLN
            an_en = mgr.get_utilities_analytics(
                utility_type="energy",
                period_mode="year",
                year=2026,
                today_override=dt.date(2026, 12, 29),
            )
            self.assertEqual(an_en["utility_type"], "energy")
            self.assertEqual(an_en["allowed_metrics"], ["wear_kwh", "cost_pln", "unit_price_kwh"])
            self.assertAlmostEqual(an_en["kpis"]["current"]["wear_kwh"], 1440.0, places=1)
            self.assertAlmostEqual(an_en["kpis"]["current"]["cost_pln"], 850.0, places=2)
            m11_en = next(m for m in an_en["months"] if m["month"] == "2026-11")
            self.assertIn("gas", m11_en["by_utility"])
            self.assertIn("electricity", m11_en["by_utility"])
            self.assertIn("energy", m11_en["by_utility"])
            self.assertAlmostEqual(m11_en["by_utility"]["gas"]["wear_m3"], 100.0, places=1)
            self.assertAlmostEqual(m11_en["by_utility"]["gas"]["wear_kwh"], 1120.0, places=1)
            self.assertAlmostEqual(m11_en["by_utility"]["electricity"]["wear_kwh"], 320.0, places=1)
            self.assertAlmostEqual(m11_en["by_utility"]["energy"]["wear_kwh"], 1440.0, places=1)
            self.assertAlmostEqual(m11_en["by_utility"]["energy"]["cost_pln"], 850.0, places=2)

            # 2. `all` (Wszystkie): cost-only allowed_metrics + full gas/electricity/water/energy tooltip breakdown
            an_all = mgr.get_utilities_analytics(
                utility_type="all",
                period_mode="year",
                year=2026,
                today_override=dt.date(2026, 12, 29),
            )
            self.assertEqual(an_all["allowed_metrics"], ["cost_pln"])
            self.assertAlmostEqual(an_all["kpis"]["current"]["cost_pln"], 1000.0, places=2)
            m11_all = next(m for m in an_all["months"] if m["month"] == "2026-11")
            self.assertAlmostEqual(m11_all["by_utility"]["water"]["wear_m3"], 10.0, places=1)
            self.assertAlmostEqual(m11_all["by_utility"]["water"]["cost_pln"], 150.0, places=2)
            self.assertAlmostEqual(m11_all["by_utility"]["energy"]["wear_kwh"], 1440.0, places=1)

            # 3. `water`: m3 + cost + unit_price_m3 only (NO kWh!)
            an_w = mgr.get_utilities_analytics(
                utility_type="water",
                period_mode="year",
                year=2026,
                today_override=dt.date(2026, 12, 29),
            )
            self.assertEqual(an_w["allowed_metrics"], ["wear_m3", "cost_pln", "unit_price_m3"])
            self.assertAlmostEqual(an_w["kpis"]["current"]["wear_m3"], 10.0, places=1)

            # 4. Overview 3-way split: Total 2000 == Media 1000 (Gaz 500 + Prąd 350 + Woda 150) + Opłaty 800 + Zakupy 200
            ov = mgr.get_analytics(month="2026-11", period_mode="month", today_override=dt.date(2026, 12, 29))
            self.assertAlmostEqual(ov["total_pln"], 2000.0, places=2)
            self.assertAlmostEqual(ov["media_pln"], 1000.0, places=2)
            self.assertAlmostEqual(ov["bills_pln"], 800.0, places=2)
            self.assertAlmostEqual(ov["purchases_pln"], 200.0, places=2)
            self.assertEqual(ov["media_count"], 3)
            self.assertAlmostEqual(ov["media_breakdown"]["gas"], 500.0, places=2)
            self.assertAlmostEqual(ov["media_breakdown"]["electricity"], 350.0, places=2)
            self.assertAlmostEqual(ov["media_breakdown"]["water"], 150.0, places=2)
            t11 = next(t for t in ov["trend"] if t["month"] == "2026-11")
            self.assertAlmostEqual(t11["media_pln"], 1000.0, places=2)
            self.assertAlmostEqual(t11["bills_pln"], 800.0, places=2)
            self.assertAlmostEqual(t11["purchases_pln"], 200.0, places=2)


if __name__ == "__main__":
    unittest.main()

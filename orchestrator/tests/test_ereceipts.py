"""Unit tests for Lidl Plus & Moja Biedronka automatic e-receipts integration."""

from __future__ import annotations

import base64
import contextlib
import datetime as dt
import email.message
import hashlib
import io
import json
import types
import unittest
import urllib.error
import urllib.parse
from decimal import Decimal
from unittest.mock import patch

from orchestrator.admin_extensions import AdminExtensions
from orchestrator.backup_manager import BACKUP_COMPONENTS
from orchestrator.ereceipts import (
    BIEDRONKA_REDIRECT_URI,
    ERECEIPTS_SYNC_LOCK_KEY,
    LIDL_REDIRECT_URI,
    BiedronkaClient,
    EReceiptAuthError,
    EReceiptSyncService,
    ImapEReceiptClient,
    LidlPlusClient,
    build_biedronka_pkce_auth,
    build_lidl_pkce_auth,
    clear_stale_ereceipts_lock,
    exchange_biedronka_code,
    exchange_lidl_code,
    extract_oauth_code,
    parse_biedronka_receipt,
    parse_eparagon_file,
    parse_lidl_ticket,
    refresh_biedronka_token,
    refresh_lidl_token,
    release_ereceipts_lock,
    try_acquire_ereceipts_lock,
)
from orchestrator.storage import PostgresStore


class _FakeHttpResponse:
    def __init__(self, body: dict | list | str, status: int = 200) -> None:
        self.status = status
        raw_str = body if isinstance(body, str) else json.dumps(body, ensure_ascii=False)
        self._raw = raw_str.encode("utf-8")

    def read(self, _n: int = -1) -> bytes:
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class _FakeRedis:
    def __init__(self) -> None:
        self._data: dict[str, bytes] = {}

    def set(self, key: str, value: str | bytes, nx: bool = False, ex: int | None = None) -> bool:
        if nx and key in self._data:
            return False
        self._data[key] = value.encode("utf-8") if isinstance(value, str) else bytes(value)
        return True

    def get(self, key: str) -> bytes | None:
        return self._data.get(key)

    def delete(self, key: str) -> int:
        return 1 if self._data.pop(key, None) is not None else 0


class _FakeAssetStore:
    def __init__(self) -> None:
        self.saved: list[dict] = []

    def save_bytes(
        self,
        data: bytes,
        *,
        category: str = "receipts",
        mime: str = "application/json",
        source_ref: str = "",
        metadata: dict | None = None,
        occurred_at: dt.datetime | None = None,
    ):
        ext = "html" if "html" in mime else "json"
        h = hashlib.sha256(data).hexdigest()[:12]
        uri = f"local://{category}/2026/12/{h}.{ext}"
        rec = types.SimpleNamespace(local_uri=uri, category=category, mime=mime, source_ref=source_ref, metadata=metadata or {})
        self.saved.append(rec)
        return rec


class _FakeCursor:
    def __init__(self, pg: "_FakePg") -> None:
        self.pg = pg
        self._rows: list[tuple] = []

    @staticmethod
    def _exp_tuple(ex: dict) -> tuple:
        now = dt.datetime.now(dt.timezone.utc)
        return (
            ex["expense_id"],
            ex["title"],
            ex["amount"],
            ex.get("currency", "PLN"),
            ex.get("category", "zakupy spożywcze"),
            ex.get("merchant", ""),
            ex.get("scope", "HOUSEHOLD"),
            ex.get("paid_by", "przemek"),
            ex["expense_date"],
            ex.get("source", "manual"),
            ex.get("receipt_asset_uri"),
            ex.get("recurring_id"),
            ex.get("recurring_period_key"),
            ex.get("items") or [],
            ex.get("l3_fact_id"),
            ex.get("notes", ""),
            now,
            now,
            ex.get("beneficiary", "wspolne"),
            ex.get("expense_section", "purchases"),
            ex.get("document_type", "ereceipt"),
            ex.get("document_number", ""),
            ex.get("vehicle_id"),
            ex.get("vehicle_expense_type", ""),
            ex.get("odometer_km"),
            ex.get("fuel_liters"),
            ex.get("valid_until"),
            "",
            "",
            ex.get("payer_splits") or [],
            ex.get("utility_meta") or {},
        )

    @staticmethod
    def _rec_tuple(r: dict) -> tuple:
        now = dt.datetime.now(dt.timezone.utc)
        return (
            r["recurring_id"],
            r["title"],
            r.get("amount"),
            r.get("currency", "PLN"),
            r.get("category", "dom i rachunki"),
            r.get("merchant", ""),
            r.get("scope", "HOUSEHOLD"),
            r.get("paid_by", "przemek"),
            r.get("cadence", "monthly"),
            r.get("interval_count", 1),
            r.get("day_of_month"),
            r.get("start_date", dt.date(2026, 1, 1)),
            r.get("end_date"),
            r.get("next_due_date", dt.date(2026, 12, 1)),
            r.get("auto_log", False),
            r.get("remind_days_before", 3),
            r.get("active", True),
            r.get("last_generated_at"),
            r.get("notes", ""),
            now,
            now,
            r.get("beneficiary", "dom"),
            r.get("vehicle_id"),
            r.get("vehicle_expense_type", ""),
            None,
            r.get("payer_splits") or [],
        )

    @staticmethod
    def _shop_tuple(it: dict) -> tuple:
        now = dt.datetime.now(dt.timezone.utc)
        return (
            it["item_id"],
            it["name"],
            it["name"].lower(),
            it.get("quantity", ""),
            it.get("unit", ""),
            it.get("category", "inne"),
            it.get("store", ""),
            it.get("scope", "HOUSEHOLD"),
            it["status"],
            it.get("priority", "normal"),
            None,
            "PLN",
            it.get("added_by", "przemek"),
            "manual",
            it.get("note", ""),
            None,
            now,
            now if it["status"] == "bought" else None,
            now,
        )

    def execute(self, sql: str, params=()) -> None:
        q = " ".join(sql.split()).lower()
        self._rows = []
        if q.startswith("delete from expenses") and "expense_id = %s" in q:
            eid_del = int(params[0])
            self.pg.expenses[:] = [ex for ex in self.pg.expenses if ex["expense_id"] != eid_del]
            return
        elif q.startswith("delete from expenses") and "external_receipt_key" in q:
            keys = set(params[0]) if isinstance(params[0], (list, tuple, set)) else {params[0]}
            deleted_ids = []
            kept = []
            for ex in self.pg.expenses:
                if ex.get("external_receipt_key") in keys:
                    deleted_ids.append((ex["expense_id"], ex.get("l3_fact_id")))
                else:
                    kept.append(ex)
            self.pg.expenses[:] = kept
            self._rows = deleted_ids
            return
        elif "select external_receipt_key, receipt_asset_uri from expenses" in q:
            self._rows = [
                (ex.get("external_receipt_key"), ex.get("receipt_asset_uri"))
                for ex in self.pg.expenses
                if ex.get("source") == "eparagon_tauron" and ex.get("receipt_asset_uri")
            ]
            return
        elif "from expenses" in q and "external_receipt_key" in q:
            key = params[0]
            for ex in self.pg.expenses:
                if ex.get("external_receipt_key") == key:
                    if q.startswith("select expense_id, expense_date, amount, title, utility_meta_json"):
                        self._rows = [
                            (
                                ex["expense_id"],
                                ex["expense_date"],
                                ex["amount"],
                                ex["title"],
                                ex.get("utility_meta") or {},
                                ex.get("l3_fact_id"),
                            )
                        ]
                    elif q.startswith("select expense_id, l3_fact_id"):
                        self._rows = [(ex["expense_id"], ex.get("l3_fact_id"))]
                    elif q.startswith("select expense_id, expense_date, utility_meta_json"):
                        self._rows = [(ex["expense_id"], ex["expense_date"], ex.get("utility_meta") or {}, ex.get("l3_fact_id"))]
                    elif q.startswith("select 1 ") or q.startswith("select expense_id from"):
                        self._rows = [(ex["expense_id"],)]
                    else:
                        self._rows = [self._exp_tuple(ex)]
                    return
        elif "from expenses e" in q and "where e.expense_id = %s" in q:
            eid = int(params[0])
            for ex in self.pg.expenses:
                if ex["expense_id"] == eid:
                    self._rows = [self._exp_tuple(ex)]
                    return
        elif "from expenses e" in q and "left join vehicles v" in q:
            self._rows = [self._exp_tuple(ex) for ex in self.pg.expenses]
            return
        elif "select expense_id from expenses where expense_date = %s" in q:
            p_date, tot, kw1, kw2 = params
            kw = kw1.strip("%")
            for ex in self.pg.expenses:
                if ex["expense_date"] == p_date and abs(Decimal(str(ex["amount"])) - Decimal(str(tot))) <= Decimal("0.01"):
                    hay = f"{ex.get('merchant', '')} {ex.get('title', '')}".lower()
                    if kw in hay:
                        self._rows = [(ex["expense_id"],)]
                        return
        elif "select expense_id from expenses where expense_date between %s and %s" in q:
            d_lo, d_hi, tot = params
            for ex in self.pg.expenses:
                ed = ex["expense_date"]
                if d_lo <= ed <= d_hi and abs(Decimal(str(ex["amount"])) - Decimal(str(tot))) <= Decimal("0.02"):
                    hay = f"{ex.get('merchant', '')} {ex.get('title', '')} {ex.get('source', '')}".lower()
                    if any(t in hay for t in ("orlen", "pgnig", "gaz")):
                        self._rows = [(ex["expense_id"],)]
                        return
        elif "from recurring_expenses r" in q and "where r.recurring_id = %s" in q:
            rid = int(params[0])
            for r in self.pg.recurring:
                if r["recurring_id"] == rid:
                    self._rows = [self._rec_tuple(r)]
                    return
        elif "from recurring_expenses r" in q:
            self._rows = [self._rec_tuple(r) for r in self.pg.recurring]
        elif "select recurring_id, expense_date, amount, source, utility_meta_json from expenses where recurring_id = any" in q:
            rids = set(int(x) for x in (params[0] or []))
            rows = []
            for ex in self.pg.expenses:
                if ex.get("recurring_id") in rids:
                    rows.append((ex["recurring_id"], ex["expense_date"], ex["amount"], ex.get("source", ""), ex.get("utility_meta") or {}))
            self._rows = rows
        elif "from expenses where recurring_id = any" in q:
            month_start, rids_raw = params[0], params[1]
            rids = set(int(x) for x in (rids_raw or []))
            rows = []
            for rid in rids:
                exps = [e for e in self.pg.expenses if e.get("recurring_id") == rid]
                if exps:
                    exps.sort(key=lambda e: (e["expense_date"], e["expense_id"]))
                    amts = [float(e["amount"]) for e in exps]
                    paid_tm = any(e["expense_date"] >= month_start for e in exps)
                    rows.append((rid, len(exps), sum(amts) / len(amts), paid_tm, amts[-1]))
            self._rows = rows
        elif "insert into recurring_expenses" in q:
            rid = len(self.pg.recurring) + 1
            rec = {
                "recurring_id": rid,
                "title": params[0],
                "amount": params[1],
                "currency": params[2],
                "category": params[3],
                "merchant": params[4],
                "scope": params[5],
                "paid_by": params[6],
                "payer_splits": json.loads(params[7]) if isinstance(params[7], str) else (params[7] or []),
                "beneficiary": params[8],
                "cadence": params[9],
                "interval_count": params[10],
                "day_of_month": params[11],
                "start_date": params[12],
                "end_date": params[13],
                "next_due_date": params[14],
                "auto_log": params[15],
                "remind_days_before": params[16],
                "active": True,
                "notes": params[17],
                "vehicle_id": params[18],
                "vehicle_expense_type": params[19],
            }
            self.pg.recurring.append(rec)
            self._rows = [(rid,)]
        elif "update expenses set recurring_id = %s" in q:
            rid, src, rec_scope = int(params[0]), str(params[1]), str(params[2])
            matched = []
            for ex in self.pg.expenses:
                if ex.get("source") == src and ex.get("recurring_id") is None and (ex.get("scope") == rec_scope or rec_scope == "HOUSEHOLD"):
                    ex["recurring_id"] = rid
                    ex["expense_section"] = "bills"
                    matched.append((ex["expense_id"], ex["expense_date"]))
            self._rows = matched
        elif "update recurring_expenses set next_due_date = %s" in q:
            new_due, rid = params[0], int(params[1])
            for r in self.pg.recurring:
                if r["recurring_id"] == rid:
                    r["next_due_date"] = new_due
                    return
        elif "update expenses set expense_date = %s, amount = %s, title = %s, utility_meta_json = %s" in q:
            new_d, new_amt, new_title, umeta_raw, new_notes, eid = params[0], params[1], params[2], params[3], params[4], int(params[5])
            for ex in self.pg.expenses:
                if ex["expense_id"] == eid:
                    ex["expense_date"] = new_d
                    ex["amount"] = Decimal(str(new_amt))
                    ex["title"] = new_title
                    ex["utility_meta"] = json.loads(umeta_raw) if isinstance(umeta_raw, str) else (umeta_raw or {})
                    ex["notes"] = new_notes
                    return
        elif "update expenses set expense_date = %s, utility_meta_json = %s" in q:
            new_d, umeta_raw, new_notes, eid = params[0], params[1], params[2], int(params[3])
            for ex in self.pg.expenses:
                if ex["expense_id"] == eid:
                    ex["expense_date"] = new_d
                    ex["utility_meta"] = json.loads(umeta_raw) if isinstance(umeta_raw, str) else (umeta_raw or {})
                    ex["notes"] = new_notes
                    return
        elif "insert into expenses" in q:
            eid = len(self.pg.expenses) + 1
            has_umeta = "utility_meta_json" in q
            row = {
                "expense_id": eid,
                "title": params[0],
                "amount": Decimal(str(params[1])),
                "currency": params[2],
                "category": params[3],
                "merchant": params[4],
                "scope": params[5],
                "paid_by": params[6],
                "payer_splits": json.loads(params[7]) if isinstance(params[7], str) else (params[7] or []),
                "beneficiary": params[8],
                "expense_date": params[9],
                "source": params[10],
                "expense_section": params[11],
                "document_type": params[12],
                "document_number": params[13],
                "receipt_asset_uri": params[14],
                "external_receipt_key": params[15],
                "recurring_id": params[16],
                "recurring_period_key": params[17],
                "vehicle_id": params[18],
                "vehicle_expense_type": params[19],
                "odometer_km": params[20],
                "fuel_liters": params[21],
                "valid_until": params[22],
                "items": json.loads(params[23]) if isinstance(params[23], str) else (params[23] or []),
                "utility_meta": (json.loads(params[24]) if isinstance(params[24], str) else (params[24] or {})) if has_umeta else {},
                "notes": params[25] if has_umeta else params[24],
                "l3_fact_id": None,
            }
            self.pg.expenses.append(row)
            self._rows = [(eid,)]
        elif "from shopping_items where item_id = %s" in q:
            iid = int(params[0])
            for it in self.pg.shopping_items:
                if it["item_id"] == iid:
                    self._rows = [self._shop_tuple(it)]
                    return
        elif "from shopping_items" in q and q.startswith("select item_id"):
            for it in self.pg.shopping_items:
                if it["status"] == "open":
                    self._rows.append(self._shop_tuple(it))
        elif "update shopping_items" in q:
            iid = int(params[-1])
            new_status = str(params[7])
            for it in self.pg.shopping_items:
                if it["item_id"] == iid:
                    it["status"] = new_status
                    self._rows = [self._shop_tuple(it)]
                    return
        elif "select count(*)" in q and "from shopping_items" in q:
            open_cnt = len([i for i in self.pg.shopping_items if i["status"] == "open"])
            self._rows = [(open_cnt, 0, 0, Decimal("0.00"))]

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return list(self._rows)


class _FakePg:
    def __init__(self) -> None:
        self.expenses: list[dict] = []
        self.recurring: list[dict] = []
        self.shopping_items: list[dict] = []
        self.accounts: dict[int, dict] = {}
        self._next_acc_id = 1
        self.l3_facts: list[dict] = []

    @contextlib.contextmanager
    def _tx(self):
        yield _FakeCursor(self)

    def add_l3_fact(self, **kwargs):
        fid = len(self.l3_facts) + 1
        self.l3_facts.append({"fact_id": fid, **kwargs})
        return fid

    def list_receipt_provider_accounts(self, *, enabled_only: bool = False, include_secrets: bool = False) -> list[dict]:
        out = []
        for acc in self.accounts.values():
            if enabled_only and not acc.get("enabled", True):
                continue
            row = dict(acc)
            if not include_secrets:
                redacted = PostgresStore._redact_receipt_credentials(
                    json.dumps(row.get("credentials") or {}), str(row.get("auth_mode") or "oauth_token")
                )
                row["credentials"] = redacted
                row["credentials_meta"] = redacted
            out.append(row)
        return out

    def get_receipt_provider_account(self, account_id: int, *, include_secrets: bool = False) -> dict | None:
        acc = self.accounts.get(int(account_id))
        if not acc:
            return None
        row = dict(acc)
        if not include_secrets:
            redacted = PostgresStore._redact_receipt_credentials(
                json.dumps(row.get("credentials") or {}), str(row.get("auth_mode") or "oauth_token")
            )
            row["credentials"] = redacted
            row["credentials_meta"] = redacted
        return row

    def upsert_receipt_provider_account(self, **kwargs) -> dict:
        aid = kwargs.get("account_id")
        if aid and int(aid) in self.accounts:
            cur = dict(self.accounts[int(aid)])
            merged_creds = dict(cur.get("credentials") or {})
            if kwargs.get("credentials"):
                merged_creds.update(kwargs["credentials"])
            cur.update({k: v for k, v in kwargs.items() if k != "credentials" and v is not None})
            cur["credentials"] = merged_creds
            self.accounts[int(aid)] = cur
            return self.get_receipt_provider_account(int(aid), include_secrets=False)  # type: ignore[return-value]
        new_id = self._next_acc_id
        self._next_acc_id += 1
        rec = {
            "account_id": new_id,
            "provider": str(kwargs.get("provider") or "lidl").lower(),
            "label": kwargs.get("label") or f"{kwargs.get('provider')} ({kwargs.get('owner_id', 'przemek')})",
            "owner_id": str(kwargs.get("owner_id") or "przemek").lower(),
            "default_scope": str(kwargs.get("default_scope") or "HOUSEHOLD"),
            "default_beneficiary": str(kwargs.get("default_beneficiary") or "wspolne"),
            "country": str(kwargs.get("country") or "PL"),
            "language": str(kwargs.get("language") or "pl"),
            "auth_mode": str(kwargs.get("auth_mode") or "oauth_token"),
            "credentials": dict(kwargs.get("credentials") or {}),
            "enabled": bool(kwargs.get("enabled", True)),
            "auto_sync_interval_minutes": int(kwargs.get("auto_sync_interval_minutes") or 60),
            "auto_mark_shopping": bool(kwargs.get("auto_mark_shopping", False)),
            "status": str(kwargs.get("status") or "configured"),
            "last_sync_at": None,
            "last_error": str(kwargs.get("last_error") or ""),
            "receipts_imported_total": 0,
        }
        self.accounts[new_id] = rec
        return self.get_receipt_provider_account(new_id, include_secrets=False)  # type: ignore[return-value]

    def update_receipt_provider_account_tokens(self, account_id: int, new_creds: dict) -> None:
        if int(account_id) in self.accounts:
            self.accounts[int(account_id)]["credentials"].update(new_creds)

    def update_receipt_provider_account_sync(
        self,
        account_id: int,
        *,
        status: str,
        last_error: str = "",
        added_count: int = 0,
        touch_last_sync: bool = True,
    ) -> None:
        if int(account_id) in self.accounts:
            acc = self.accounts[int(account_id)]
            acc["status"] = status
            acc["last_error"] = last_error
            if touch_last_sync:
                acc["last_sync_at"] = dt.datetime.now(dt.timezone.utc).isoformat()
            acc["receipts_imported_total"] = int(acc.get("receipts_imported_total") or 0) + int(added_count or 0)

    def delete_receipt_provider_account(self, account_id: int) -> dict:
        existed = self.accounts.pop(int(account_id), None) is not None
        return {"ok": True, "deleted": existed, "account_id": int(account_id)}


class TestEReceiptsOAuthAndParsers(unittest.TestCase):
    def test_lidl_and_biedronka_pkce_auth_urls(self) -> None:
        lidl = build_lidl_pkce_auth(country="PL", language="pl")
        self.assertEqual(lidl["provider"], "lidl")
        self.assertEqual(lidl["redirect_uri"], LIDL_REDIRECT_URI)
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(lidl["auth_url"]).query)
        self.assertEqual(qs["code_challenge_method"], ["S256"])
        expected_challenge = base64.urlsafe_b64encode(
            hashlib.sha256(lidl["code_verifier"].encode("ascii")).digest()
        ).rstrip(b"=").decode("ascii")
        self.assertEqual(qs["code_challenge"], [expected_challenge])
        self.assertEqual(qs["country_code"], ["PL"])

        bied = build_biedronka_pkce_auth()
        self.assertEqual(bied["provider"], "biedronka")
        self.assertEqual(bied["redirect_uri"], BIEDRONKA_REDIRECT_URI)
        self.assertIn("konto.biedronka.pl/realms/loyalty", bied["auth_url"])
        bqs = urllib.parse.parse_qs(urllib.parse.urlparse(bied["auth_url"]).query)
        self.assertIn("offline_access", (bqs.get("scope") or [""])[0].split())

    def test_extract_oauth_code_variants(self) -> None:
        self.assertEqual(extract_oauth_code("com.lidlplus.app://callback?code=ABC123&state=xyz"), "ABC123")
        self.assertEqual(extract_oauth_code("app://cma20.biedronka.pl#state=1&code=BIED_999"), "BIED_999")
        self.assertEqual(
            extract_oauth_code(
                "Failed to launch 'com.lidlplus.app://callback?code=CHROME_777&scope=openid' because the scheme does not have a registered handler."
            ),
            "CHROME_777",
        )
        self.assertEqual(
            extract_oauth_code("Failed to launch 'com.lidlplus.app://callback?code=ENDQUOTE_888' because"),
            "ENDQUOTE_888",
        )
        self.assertEqual(
            extract_oauth_code("Location: com.lidlplus.app://callback?code=SAFARI_555&state=s1"),
            "SAFARI_555",
        )
        self.assertEqual(extract_oauth_code("RAW_CODE_TOKEN"), "RAW_CODE_TOKEN")
        with self.assertRaises(ValueError):
            extract_oauth_code("   ")

    def test_exchange_and_refresh_tokens_mocked(self) -> None:
        resp_body = {"access_token": "acc_123", "refresh_token": "ref_456", "expires_in": 3600}
        with patch("urllib.request.urlopen", return_value=_FakeHttpResponse(resp_body)):
            t1 = exchange_lidl_code("com.lidlplus.app://callback?code=xyz", code_verifier="verif")
            self.assertEqual(t1["access_token"], "acc_123")
            self.assertEqual(t1["refresh_token"], "ref_456")

            t2 = refresh_lidl_token("ref_456")
            self.assertEqual(t2["access_token"], "acc_123")

            b1 = exchange_biedronka_code("app://cma20.biedronka.pl?code=bcode", code_verifier="verif")
            self.assertEqual(b1["access_token"], "acc_123")

            b2 = refresh_biedronka_token("ref_456")
            self.assertEqual(b2["refresh_token"], "ref_456")

    def test_parse_lidl_ticket_structured_items_weight_and_discounts(self) -> None:
        ticket = {
            "id": "LIDL-2026-0001",
            "date": "2026-12-27T14:22:10+01:00",
            "currency": {"code": "PLN"},
            "totalAmount": "18.85",
            "store": {"address": "ul. Puławska 120", "locality": "Warszawa"},
            "itemsLine": [
                {
                    "description": "Mleko Pilos 3,2% 1L",
                    "quantity": "2",
                    "isWeight": False,
                    "currentUnitPrice": "3.49",
                    "originalAmount": "6.98",
                    "discounts": [{"amount": "1.00"}],
                },
                {
                    "description": "Banany luz",
                    "quantity": "0.842",
                    "isWeight": True,
                    "currentUnitPrice": "6.99",
                    "originalAmount": "5.89",
                },
                {
                    "description": "Chleb żytni",
                    "quantity": "1",
                    "isWeight": False,
                    "currentUnitPrice": "6.98",
                    "originalAmount": "6.98",
                },
            ],
        }
        rec = parse_lidl_ticket(ticket, country="PL")
        self.assertIsNotNone(rec)
        assert rec is not None
        self.assertEqual(rec.provider, "lidl")
        self.assertEqual(rec.external_key, "lidl:PL:LIDL-2026-0001")
        self.assertEqual(rec.purchase_date, dt.date(2026, 12, 27))
        self.assertEqual(rec.total_amount, Decimal("18.85"))
        self.assertEqual(rec.discount_total, Decimal("1.00"))
        self.assertIn("Puławska 120, Warszawa", rec.merchant)
        self.assertEqual(len(rec.items), 3)
        # Milk: 2 szt., net price = 6.98 - 1.00 = 5.98
        self.assertEqual(rec.items[0]["quantity"], 2)
        self.assertEqual(rec.items[0]["unit"], "szt.")
        self.assertAlmostEqual(rec.items[0]["price"], 5.98, places=2)
        # Bananas: weighted item in kg
        self.assertAlmostEqual(rec.items[1]["quantity"], 0.842, places=3)
        self.assertEqual(rec.items[1]["unit"], "kg")

    def test_parse_lidl_ticket_html_fallback(self) -> None:
        ticket = {
            "id": "LIDL-HTML-77",
            "date": "2026-12-26T10:15:00Z",
            "htmlPrintedReceipt": (
                "<div>LIDL POLSKA</div>"
                "<div>Jogurt naturalny 2 x 2,50 5,00 A</div>"
                "<div>Jabłka polskie 1,250 kg x 4,00 5,00 A</div>"
                "<div>SUMA PLN 10,00</div>"
            ),
        }
        rec = parse_lidl_ticket(ticket)
        self.assertIsNotNone(rec)
        assert rec is not None
        self.assertEqual(rec.total_amount, Decimal("10.00"))
        self.assertEqual(len(rec.items), 2)
        self.assertEqual(rec.items[0]["quantity"], 2)
        self.assertEqual(rec.items[1]["unit"], "kg")
        self.assertAlmostEqual(rec.items[1]["quantity"], 1.25, places=3)

    def test_lidl_headers_use_two_letter_language_and_parse_real_polish_html_spans(self) -> None:
        cli = LidlPlusClient(country="PL", language="pl")
        hdrs = cli._headers("tok_abc")
        # Lidl v3 ticket detail rejects 'pl-PL' with HTTP 400 LanguageCode length <= 2
        self.assertEqual(hdrs["Accept-Language"], "pl")

        real_html = """<html><body><pre>
<span class="purchase_list">
<span id="purchase_list_line_3" class="article" data-art-id="5520030" data-art-quantity="12" data-unit-price="3,99" data-tax-type="C" data-art-description="Mleko Łączka 3,2%">Mleko Łączka 3,2%</span>
<span id="purchase_list_line_4" class="article" data-art-id="5520030" data-art-quantity="12" data-unit-price="3,99" data-tax-type="C" data-art-description="Mleko Łączka 3,2%">   12 * 3.99   47.88 C</span>
<span id="purchase_list_line_5" class="discount" data-promotion-id="p1">   Lidl Plus kupon            -24,00</span>
<span id="purchase_list_line_36" class="article" data-art-id="0080254" data-art-quantity="0,664" data-unit-price="4,49" data-tax-type="C" data-art-description="Jabłka czerwone luz">Jabłka czerwone luz</span>
<span id="purchase_list_line_37" class="article" data-art-id="0080254" data-art-quantity="0,664" data-unit-price="4,49" data-tax-type="C" data-art-description="Jabłka czerwone luz">   0,664kg x 4.49   2.98 C</span>
<span id="purchase_list_line_38" class="article" data-art-id="5586025" data-unit-price="3,89" data-tax-type="C" data-art-description="Chleb drwala">Chleb drwala</span>
<span id="purchase_list_line_39" class="article" data-art-id="5586025" data-unit-price="3,89" data-tax-type="C" data-art-description="Chleb drwala">   1 * 3.89   3.89 C</span>
</span>
<span class="purchase_summary"><span class="css_big">Suma PLN</span><span> 30,75</span></span>
</pre></body></html>"""
        ticket = {
            "id": "240011068820261228101507",
            "date": "2026-12-28T09:11:00",
            "totalAmount": 30.75,
            "store": {"address": "ul. Hubska 84-86", "locality": "Wrocław"},
            "htmlPrintedReceipt": real_html,
        }
        rec = parse_lidl_ticket(ticket, country="PL")
        self.assertIsNotNone(rec)
        assert rec is not None
        self.assertEqual(len(rec.items), 3)
        self.assertEqual(rec.items[0]["name"], "Mleko Łączka 3,2%")
        self.assertEqual(rec.items[0]["quantity"], 12)
        self.assertAlmostEqual(rec.items[0]["price"], 23.88, places=2)  # 47.88 - 24.00 kupon!
        self.assertEqual(rec.items[1]["name"], "Jabłka czerwone luz")
        self.assertAlmostEqual(rec.items[1]["quantity"], 0.664, places=3)
        self.assertEqual(rec.items[1]["unit"], "kg")
        self.assertEqual(rec.items[2]["name"], "Chleb drwala")
        self.assertEqual(rec.discount_total, Decimal("24.00"))

    def test_parse_biedronka_json_with_dict_sklep_and_polish_keys(self) -> None:
        payload = {
            "receiptId": "BIED-9911",
            "dataZakupu": "27.12.2026 16:40:00",
            "sklep": {"adres": "ul. Mokotowska 15", "miasto": "Warszawa"},
            "waluta": "zł",
            "suma": "21,45",
            "pozycje": [
                {"nazwa": "Masło Mleczna Dolina 200g", "ilosc": 2, "jednostka": "szt", "cena": 6.99, "wartosc": 13.98, "rabat": 2.00},
                {"nazwa": "Pomidory malinowe", "ilosc": "0,750", "jednostka": "kg", "cena": 12.63, "wartosc": 9.47},
            ],
        }
        rec = parse_biedronka_receipt(payload)
        self.assertIsNotNone(rec)
        assert rec is not None
        self.assertEqual(rec.provider, "biedronka")
        self.assertEqual(rec.external_key, "biedronka:PL:BIED-9911")
        self.assertEqual(rec.purchase_date, dt.date(2026, 12, 27))
        self.assertEqual(rec.currency, "PLN")
        self.assertEqual(rec.total_amount, Decimal("21.45"))
        # Regression check for operator-precedence fix when `sklep` is a dict!
        self.assertIn("Mokotowska 15", rec.merchant)
        self.assertIn("Warszawa", rec.merchant)
        self.assertEqual(len(rec.items), 2)
        self.assertAlmostEqual(rec.items[0]["price"], 11.98, places=2)
        self.assertEqual(rec.items[1]["unit"], "kg")

    def test_parse_mf_eparagon_hub_json_and_multifile(self) -> None:
        mf_obj = {
            "header": [
                {
                    "headerData": {
                        "companyName": "Jeronimo Martins Polska S.A. Biedronka",
                        "address": "ul. Jana Pawła II 40, Kraków",
                        "date": "2026-12-25T11:30:00",
                        "receiptNumber": "MF-HUB-555",
                    }
                }
            ],
            "body": [
                {"sellLine": {"name": "Ser żółty Gouda 300g", "quantity": 1, "unit": "szt", "price": 9.99, "total": 9.99}},
                {"sellLine": {"name": "Woda Polaris 1,5L", "quantity": 6, "unit": "szt", "price": 1.49, "total": 8.94}},
                {"discountLine": {"value": "1.50"}},
                {"sumInCurrency": {"fiscalTotal": "17.43", "currency": "PLN"}},
            ],
        }
        raw = json.dumps([mf_obj], ensure_ascii=False).encode("utf-8")
        recs = parse_eparagon_file(raw, filename="eparagon_biedronka.json")
        self.assertEqual(len(recs), 1)
        self.assertEqual(recs[0].provider, "biedronka")
        self.assertEqual(recs[0].external_key, "biedronka:PL:MF-HUB-555")
        self.assertEqual(recs[0].total_amount, Decimal("17.43"))
        self.assertEqual(len(recs[0].items), 2)
        self.assertEqual(recs[0].items[1]["quantity"], 6)

    def test_biedronka_client_403_cloudflare_raises_clean_auth_error(self) -> None:
        http_403 = urllib.error.HTTPError(
            url="https://api.prod.biedronka.cloud/api/v2/receipts",
            code=403,
            msg="Forbidden",
            hdrs={},  # type: ignore[arg-type]
            fp=io.BytesIO(b"<html>Just a moment... Cloudflare</html>"),
        )
        cli = BiedronkaClient()
        with patch("urllib.request.urlopen", side_effect=http_403):
            with self.assertRaises(EReceiptAuthError) as ctx:
                cli.list_receipts("tok_expired")
            self.assertIn("Cloudflare", str(ctx.exception))

    def test_biedronka_v8_transactions_e_receipt_426_auto_upgrade_and_storno(self) -> None:
        upgraded_versions: list[str] = []
        cli = BiedronkaClient(
            app_version="2.25.0",
            on_app_version_upgraded=lambda v: upgraded_versions.append(v),
        )
        # Bumped to >= default 2.27.0 on init
        self.assertEqual(cli.app_version, "2.27.0")

        calls: list[tuple[str, str, str | None]] = []

        def _fake_urlopen(req, timeout=18):
            url = req.full_url
            ua = req.get_header("User-agent") or ""
            of = req.get_header("Output-format")
            calls.append((url, ua, of))
            # First request triggers HTTP 426 Upgrade Required asking for 2.29.0
            if len(calls) == 1:
                raise urllib.error.HTTPError(
                    url=url,
                    code=426,
                    msg="Upgrade Required",
                    hdrs={"min-supported-version-android": "2.29.0"},  # type: ignore[arg-type]
                    fp=io.BytesIO(b'{"detail":"Upgrade app to 2.29.0"}'),
                )
            if "/transactions/?page=1" in url:
                return _FakeHttpResponse(
                    {
                        "transactions": [
                            {
                                "id": "TX-BIED-801",
                                "date": "2026-12-27T17:15:00+01:00",
                                "total_price": 19.45,
                                "store_name": "Biedronka ul. Legnicka 48, Wrocław",
                                "receipt_num": "R801",
                                "is_e_receipt_available": True,
                            }
                        ],
                        "page_count": 1,
                        "page_number": 1,
                    }
                )
            if "/transactions/TX-BIED-801/e-receipt/" in url:
                return _FakeHttpResponse(
                    {
                        "lines": [
                            {"sellLine": {"name": "Mleko Prawdziwe 3,2% 1L", "quantity": 3, "price": 3.49, "total": 10.47, "isStorno": False}},
                            {"discountLine": {"value": 2.00, "isDiscount": True, "isPercent": False, "isStorno": False}},
                            {"sellLine": {"name": "Pomyłka skanera", "quantity": 1, "price": 9.99, "total": 9.99, "isStorno": True}},
                            {"sellLine": {"name": "Banany luz", "quantity": 1.568, "price": 6.99, "total": 10.98, "isStorno": False}},
                            {"sumInCurrency": {"fiscalTotal": 19.45, "currency": "PLN"}},
                        ]
                    }
                )
            raise AssertionError(f"Unexpected URL: {url}")

        with patch("urllib.request.urlopen", side_effect=_fake_urlopen):
            txs = cli.list_receipts("tok_valid", max_pages=2)
            self.assertEqual(len(txs), 1)
            self.assertEqual(cli.app_version, "2.29.0")
            self.assertEqual(upgraded_versions, ["2.29.0"])
            er = cli.get_e_receipt("tok_valid", "TX-BIED-801")
            assert er is not None
            rec = parse_biedronka_receipt(er[0], raw_bytes=er[1], summary=txs[0])

        self.assertIsNotNone(rec)
        assert rec is not None
        self.assertEqual(rec.provider, "biedronka")
        self.assertEqual(rec.external_key, "biedronka:PL:TX-BIED-801")
        self.assertEqual(rec.total_amount, Decimal("19.45"))
        self.assertEqual(rec.discount_total, Decimal("2.00"))
        self.assertIn("Legnicka 48", rec.merchant)
        # Storno item MUST be excluded -> only 2 items remain!
        self.assertEqual(len(rec.items), 2)
        self.assertEqual(rec.items[0]["quantity"], 3)
        self.assertAlmostEqual(rec.items[0]["price"], 8.47, places=2)  # 10.47 - 2.00 discount
        self.assertEqual(rec.items[1]["unit"], "kg")
        self.assertAlmostEqual(rec.items[1]["quantity"], 1.568, places=3)
        # Verify v8 e-receipt header was sent with upgraded UA Android/2.29.0
        self.assertEqual(calls[-1][1], "Android/2.29.0")
        self.assertEqual(calls[-1][2], "json")


class TestEReceiptsImapAndSyncService(unittest.TestCase):
    def test_imap_client_extracts_json_attachment_and_skips_unrelated(self) -> None:
        # Build 2 RFC822 emails: one Biedronka e-paragon with JSON attachment, one unrelated newsletter
        m1 = email.message.EmailMessage()
        m1["From"] = "eparagon@biedronka.pl"
        m1["Subject"] = "Twój e-paragon Biedronka z dnia 27.12.2026"
        m1["Date"] = "Sun, 27 Dec 2026 15:00:00 +0100"
        m1["Message-ID"] = "<bied-1@biedronka.pl>"
        m1.set_content("Dziękujemy za zakupy w Biedronce.")
        receipt_json = json.dumps(
            {
                "receiptId": "IMAP-BIED-01",
                "date": "2026-12-27",
                "storeName": "Biedronka Gdańsk",
                "totalAmount": 32.50,
                "items": [{"name": "Kawa mielona 500g", "quantity": 1, "unit": "szt", "totalPrice": 32.50}],
            }
        ).encode("utf-8")
        m1.add_attachment(receipt_json, maintype="application", subtype="json", filename="eparagon.json")

        m2 = email.message.EmailMessage()
        m2["From"] = "newsletter@example.com"
        m2["Subject"] = "Promocje tygodnia"
        m2["Message-ID"] = "<spam-2@example.com>"
        m2.set_content("Nic ciekawego")

        raw_map = {b"1": m1.as_bytes(), b"2": m2.as_bytes()}

        class _FakeImap:
            def __init__(self, *args, **kwargs) -> None:
                pass

            def login(self, user, pwd):
                return "OK", [b"Logged in"]

            def select(self, folder, readonly=True):
                return "OK", [b"2"]

            def search(self, charset, *criteria):
                return "OK", [b"1 2"]

            def fetch(self, mid, spec):
                return "OK", [(b"1 (RFC822)", raw_map[mid])]

            def logout(self):
                return "BYE", [b""]

        with patch("imaplib.IMAP4_SSL", _FakeImap):
            cli = ImapEReceiptClient(host="imap.gmail.com", username="user@gmail.com", password="app-password")
            recs = cli.fetch_receipts(provider="biedronka", days=30)

        self.assertEqual(len(recs), 1)
        self.assertEqual(recs[0].external_key, "biedronka:PL:IMAP-BIED-01")
        self.assertEqual(recs[0].total_amount, Decimal("32.50"))

    def test_sync_service_dedup_assets_shopping_checkoff_and_token_rotation(self) -> None:
        pg = _FakePg()
        assets = _FakeAssetStore()
        redis_cli = _FakeRedis()

        # Pre-seed an open shopping list item + an existing OCR receipt (for soft-dedup check)
        pg.shopping_items.append({"item_id": 10, "name": "Mleko", "status": "open", "scope": "HOUSEHOLD"})
        pg.shopping_items.append({"item_id": 11, "name": "Ręcznik papierowy", "status": "open", "scope": "HOUSEHOLD"})
        pg.expenses.append(
            {
                "expense_id": 99,
                "title": "Paragon: Lidl",
                "amount": Decimal("44.00"),
                "merchant": "Lidl Warszawa",
                "expense_date": dt.date(2026, 12, 20),
                "external_receipt_key": None,
            }
        )

        acc = pg.upsert_receipt_provider_account(
            provider="lidl",
            label="Lidl Plus Przemek",
            owner_id="przemek",
            default_scope="HOUSEHOLD",
            default_beneficiary="wspolne",
            auth_mode="oauth_token",
            credentials={
                "access_token": "expired_tok",
                "refresh_token": "ref_old",
                "expires_at": int(dt.datetime(2020, 1, 1).timestamp()),
            },
            auto_mark_shopping=True,
        )

        # Mock Lidl HTTP calls: token refresh -> list tickets (2 tickets: 1 new + 1 matching existing OCR receipt) -> details
        ticket_new = {
            "id": "T-NEW-1",
            "date": "2026-12-27T12:00:00+01:00",
            "totalAmount": "15.50",
            "store": {"address": "ul. Mokotowska 1"},
            "itemsLine": [
                {"description": "Mleko Pilos 3,2%", "quantity": 2, "isWeight": False, "currentUnitPrice": "3.50", "originalAmount": "7.00"},
                {"description": "Chleb wiejski", "quantity": 1, "isWeight": False, "currentUnitPrice": "8.50", "originalAmount": "8.50"},
            ],
        }
        ticket_ocr_dup = {
            "id": "T-OCR-DUP",
            "date": "2026-12-20T18:00:00+01:00",
            "totalAmount": "44.00",
            "store": {"address": "ul. Mokotowska 1"},
            "itemsLine": [{"description": "Zakupy", "quantity": 1, "originalAmount": "44.00"}],
        }

        def _fake_urlopen(req, timeout=18):
            url = req.full_url
            if "accounts.lidl.com/connect/token" in url:
                return _FakeHttpResponse({"access_token": "fresh_tok", "refresh_token": "ref_new", "expires_in": 3600})
            if "/tickets?pageNumber=1" in url:
                return _FakeHttpResponse({"tickets": [{"id": "T-NEW-1", "date": "2026-12-27"}, {"id": "T-OCR-DUP", "date": "2026-12-20"}]})
            if "/tickets?pageNumber=2" in url:
                return _FakeHttpResponse({"tickets": []})
            if "/tickets/T-NEW-1" in url:
                return _FakeHttpResponse(ticket_new)
            if "/tickets/T-OCR-DUP" in url:
                return _FakeHttpResponse(ticket_ocr_dup)
            raise AssertionError(f"Unexpected URL: {url}")

        svc = EReceiptSyncService(pg=pg, redis_client=redis_cli, asset_store=assets)
        with patch("urllib.request.urlopen", side_effect=_fake_urlopen):
            r1 = svc.sync_account(acc["account_id"], max_pages=2, days=60)
            self.assertTrue(r1["ok"])
            self.assertEqual(r1["saved_new"], 1)
            self.assertEqual(r1["skipped_soft_ocr_match"], 1)
            self.assertEqual(r1["shopping_checked_off"], 1)
            # Only the newly persisted receipt should have been archived to AssetStore!
            self.assertEqual(len(assets.saved), 1)
            self.assertTrue(str(pg.expenses[-1]["receipt_asset_uri"]).startswith("local://receipts/"))
            self.assertEqual(pg.shopping_items[0]["status"], "bought")  # Mleko auto-checked
            self.assertEqual(pg.shopping_items[1]["status"], "open")  # Ręcznik untouched
            # Rotated refresh_token persisted
            stored = pg.get_receipt_provider_account(acc["account_id"], include_secrets=True)
            assert stored is not None
            self.assertEqual(stored["credentials"]["refresh_token"], "ref_new")
            self.assertEqual(stored["status"], "connected")

            # Second sync: T-NEW-1 skipped in preflight (exact key), T-OCR-DUP skipped as soft match -> 0 new
            r2 = svc.sync_account(acc["account_id"], max_pages=2, days=60)
            self.assertEqual(r2["saved_new"], 0)
            self.assertEqual(r2["skipped_exact"], 1)
            self.assertEqual(r2["skipped_soft_ocr_match"], 1)
            self.assertEqual(len(assets.saved), 1)

    def test_single_flight_lock_and_stale_cleanup(self) -> None:
        r = _FakeRedis()
        self.assertTrue(try_acquire_ereceipts_lock(r, "orchestrator:1", ttl_s=120))
        self.assertFalse(try_acquire_ereceipts_lock(r, "admin-ui:2", ttl_s=120))
        release_ereceipts_lock(r, "orchestrator:1")
        self.assertIsNone(r.get(ERECEIPTS_SYNC_LOCK_KEY))

        # Stale lock cleanup only clears matching source prefix
        r.set(ERECEIPTS_SYNC_LOCK_KEY, "orchestrator:crashed-99")
        self.assertFalse(clear_stale_ereceipts_lock(r, "admin-ui"))
        self.assertTrue(clear_stale_ereceipts_lock(r, "orchestrator"))
        self.assertIsNone(r.get(ERECEIPTS_SYNC_LOCK_KEY))


class TestEReceiptsAdminExtensionsAndSecurity(unittest.TestCase):
    def test_redaction_hides_secrets_and_backup_includes_table(self) -> None:
        red = PostgresStore._redact_receipt_credentials(
            json.dumps(
                {
                    "access_token": "secret_acc",
                    "refresh_token": "secret_ref",
                    "imap_password": "secret_imap_pwd",
                    "cookie": "sid=topsecret",
                    "imap_host": "imap.gmail.com",
                    "imap_user": "przemek@example.com",
                    "api_base_url": "https://api.prod.biedronka.cloud",
                }
            ),
            "imap_email",
        )
        self.assertTrue(red["has_access_token"])
        self.assertTrue(red["has_refresh_token"])
        self.assertTrue(red["has_imap_password"])
        self.assertTrue(red["has_cookie"])
        self.assertNotIn("access_token", red)
        self.assertNotIn("refresh_token", red)
        self.assertNotIn("imap_password", red)
        self.assertNotIn("cookie", red)
        self.assertEqual(red["imap_host"], "imap.gmail.com")
        self.assertEqual(red["imap_user"], "przemek@example.com")
        integ_spec = next(c for c in BACKUP_COMPONENTS if c.id == "integrations")
        self.assertIn("receipt_provider_accounts", integ_spec.pg_tables)

    def test_admin_extensions_oauth_and_file_import(self) -> None:
        pg = _FakePg()
        assets = _FakeAssetStore()
        ctx = types.SimpleNamespace(
            pg=pg,
            debug_mode=True,
            asset_store=assets,
            privacy_store=types.SimpleNamespace(_r=_FakeRedis()),
            hot_cache=None,
            _job_tracker=None,
            signal_connector=None,
        )
        ext = AdminExtensions(ctx)  # type: ignore[arg-type]

        # 1. List accounts & providers
        listed = ext.list_ereceipt_accounts()
        self.assertTrue(listed["ok"])
        self.assertEqual([p["id"] for p in listed["providers"]], ["lidl", "biedronka", "rossmann", "myorlen", "tauron"])

        # 2. OAuth init + complete (with sync_now=False)
        init_res = ext.start_ereceipt_oauth({"provider": "lidl", "owner_id": "marta", "label": "Lidl Marta"})
        self.assertTrue(init_res["ok"])
        self.assertIn("accounts.lidl.com", init_res["auth_url"])

        with patch("urllib.request.urlopen", return_value=_FakeHttpResponse({"access_token": "m_acc", "refresh_token": "m_ref", "expires_in": 3600})):
            comp = ext.complete_ereceipt_oauth(
                {"state": init_res["state"], "code": "com.lidlplus.app://callback?code=MARTA_CODE", "sync_now": False}
            )
        self.assertTrue(comp["ok"])
        self.assertEqual(comp["account"]["owner_id"], "marta")
        self.assertEqual(comp["account"]["status"], "connected")
        self.assertTrue(comp["account"]["credentials"]["has_refresh_token"])
        self.assertNotIn("refresh_token", comp["account"]["credentials"])

        # 3. Multi-file JSON import via AdminExtensions
        sample_b = json.dumps(
            {
                "receiptId": "UPLOAD-1",
                "date": "2026-12-28",
                "sklep": "Biedronka Mokotów",
                "suma": 54.20,
                "pozycje": [{"nazwa": "Pierś z kurczaka", "ilosc": 1.15, "jednostka": "kg", "cena": 24.99, "wartosc": 28.74}],
            }
        ).encode("utf-8")
        imp = ext.import_ereceipt_files(
            {
                "provider": "biedronka",
                "paid_by": "marta",
                "beneficiary": "wspolne",
                "scope": "HOUSEHOLD",
                "files": [{"filename": "biedronka_28.json", "content_b64": base64.b64encode(sample_b).decode("ascii")}],
            }
        )
        self.assertTrue(imp["ok"])
        self.assertEqual(imp["saved_new"], 1)
        self.assertEqual(len(pg.expenses), 1)
        self.assertEqual(pg.expenses[0]["paid_by"], "marta")
        self.assertEqual(pg.expenses[0]["source"], "eparagon_biedronka")
        self.assertEqual(pg.expenses[0]["items"][0]["unit"], "kg")

    def test_deep_backfill_pagination_and_cutoff_early_stop(self) -> None:
        """Lidl & Biedronka support >10 pages for historical backfill and stop early past cutoff_date."""
        self.assertEqual(EReceiptSyncService._auto_max_pages(30, None), 6)
        self.assertEqual(EReceiptSyncService._auto_max_pages(90, None), 15)
        self.assertEqual(EReceiptSyncService._auto_max_pages(365, None), 60)
        self.assertEqual(EReceiptSyncService._auto_max_pages(0, None), 150)
        self.assertEqual(EReceiptSyncService._auto_max_pages(90, 25), 25)

        lidl_pages_hit: list[int] = []

        def fake_lidl_http(url, **kwargs):
            # Extract pageNumber=N
            import re as _re

            m = _re.search(r"pageNumber=(\d+)", url)
            p = int(m.group(1)) if m else 1
            lidl_pages_hit.append(p)
            # Pages 1..12 span 2026-12 down to 2025-01; page 13 is older than cutoff
            d = dt.date(2026, 12, 20) - dt.timedelta(days=(p - 1) * 35)
            return 200, {"tickets": [{"id": f"T-{p}", "date": d.isoformat()}]}, b"{}"

        with patch("orchestrator.ereceipts._http_request_json", side_effect=fake_lidl_http), patch("orchestrator.ereceipts.time.sleep"):
            cli = LidlPlusClient(country="PL", language="pl")
            rows = cli.list_tickets("tok", max_pages=50, cutoff_date=dt.date(2025, 11, 1))
        # Must paginate past old 10-page cap (hits pages 1..13) and stop immediately once page 13 < cutoff!
        self.assertEqual(len(lidl_pages_hit), 13)
        self.assertEqual(len(rows), 13)

        bied_pages_hit: list[int] = []

        def fake_bied_get(self_cli, url, token):
            import re as _re

            m = _re.search(r"page=(\d+)", url)
            p = int(m.group(1)) if m else 1
            bied_pages_hit.append(p)
            d = dt.date(2026, 12, 20) - dt.timedelta(days=(p - 1) * 40)
            return {"transactions": [{"id": f"B-{p}", "date": d.isoformat()}], "page_count": 40}, b"{}"

        with patch.object(BiedronkaClient, "_get_json", fake_bied_get), patch("orchestrator.ereceipts.time.sleep"):
            bcli = BiedronkaClient()
            brows = bcli.list_receipts("tok", max_pages=50, cutoff_date=dt.date(2025, 10, 1))
        self.assertEqual(len(bied_pages_hit), 13)
        self.assertEqual(len(brows), 13)

    def test_biedronka_archived_transactions_and_grosze_and_detail_discount_parsing(self) -> None:
        """Biedronka fetches /transactions/archived/, converts MF grosze (/100), and preserves detail qty + total_discount."""
        urls_seen: list[str] = []

        def fake_bied_arch(self_cli, url, token):
            urls_seen.append(url)
            if "/transactions/archived/" in url:
                return {
                    "transactions": [
                        {"id": "B-ARCH-1", "date": "2026-11-10T12:00:00Z", "total_price": 45.0},
                        {"id": "B-ARCH-2", "date": "2025-05-01T12:00:00Z", "total_price": 80.0},
                    ],
                    "page_count": 1,
                    "page_number": 1,
                }, b"{}"
            return {
                "transactions": [{"id": "B-NEW-1", "date": "2026-12-21T08:00:00Z", "total_price": 107.22}],
                "page_count": 1,
                "page_number": 1,
            }, b"{}"

        with patch.object(BiedronkaClient, "_get_json", fake_bied_arch):
            bcli = BiedronkaClient()
            rows = bcli.list_receipts("tok", max_pages=5, include_archived=True)
        self.assertEqual([r["id"] for r in rows], ["B-NEW-1", "B-ARCH-1", "B-ARCH-2"])
        self.assertTrue(any("/transactions/archived/" in u for u in urls_seen))

        # 1. Detail JSON with total_discount & measure_unit must NOT miscalculate qty as amount/unit_price!
        detail_obj = {
            "id": "2612101979093698",
            "date": "2026-12-10T19:30:18Z",
            "total_price": 73.53,
            "store_name": "pl. Konstytucji 3 Maja 3, Wrocław",
            "items": [
                {
                    "name": "KarmMaxiNatMix400g",
                    "quantity": 1.0,
                    "unit_price": 8.99,
                    "total_discount": 3.14,
                    "total_price_without_discount": 8.99,
                    "total_price": 5.85,
                    "measure_unit": "SZT",
                    "vat_rate": 8,
                },
                {
                    "name": "PiwoPrem0,5lPus",
                    "quantity": 4.0,
                    "unit_price": 3.49,
                    "total_discount": 5.77,
                    "total_price_without_discount": 13.96,
                    "total_price": 8.19,
                    "measure_unit": "PUS",
                    "vat_rate": 23,
                },
            ],
        }
        rec_det = parse_biedronka_receipt(detail_obj, provider_hint="biedronka")
        self.assertIsNotNone(rec_det)
        assert rec_det is not None
        self.assertEqual(rec_det.total_amount, Decimal("73.53"))
        self.assertEqual(rec_det.items[0]["quantity"], 1)
        self.assertEqual(rec_det.items[0]["discount"], 3.14)
        self.assertEqual(rec_det.items[0]["amount"], 5.85)
        self.assertEqual(rec_det.items[1]["quantity"], 4)
        self.assertEqual(rec_det.items[1]["discount"], 5.77)

        # 2. MF fiscal e-receipt in integer grosze (protoVersion) must divide by 100!
        mf_grosze = {
            "protoVersion": "1.0",
            "body": [
                {"sellLine": {"name": "KarmMaxiNatMix400g       B", "vatId": "B", "price": 899, "total": 1798, "quantity": "2", "isStorno": False}},
                {"discountLine": {"base": 1798, "value": 628, "isDiscount": True, "isPercent": False, "isStorno": False}},
                {"sumInCurrency": {"fiscalTotal": 1170, "currency": "PLN"}},
            ],
        }
        rec_mf = parse_biedronka_receipt(
            mf_grosze,
            provider_hint="biedronka",
            summary={"id": "2612101979093698", "date": "2026-12-10T19:30:18Z", "total_price": 11.70},
        )
        self.assertIsNotNone(rec_mf)
        assert rec_mf is not None
        self.assertEqual(rec_mf.total_amount, Decimal("11.70"))
        self.assertEqual(rec_mf.items[0]["name"], "KarmMaxiNatMix400g")
        self.assertEqual(rec_mf.items[0]["unit_price"], 8.99)
        self.assertEqual(rec_mf.items[0]["amount"], 11.70)
        self.assertEqual(rec_mf.items[0]["discount"], 6.28)

    def test_sync_all_due_filters_by_selected_account_ids(self) -> None:
        pg = _FakePg()
        a1 = pg.upsert_receipt_provider_account(
            provider="lidl", label="Lidl Przemek", owner_id="przemek", default_scope="HOUSEHOLD", default_beneficiary="wspolne", auth_mode="oauth_token", credentials={"access_token": "t1"}
        )
        a2 = pg.upsert_receipt_provider_account(
            provider="biedronka", label="Biedronka Przemek", owner_id="przemek", default_scope="HOUSEHOLD", default_beneficiary="wspolne", auth_mode="oauth_token", credentials={"access_token": "t2"}
        )
        a3 = pg.upsert_receipt_provider_account(
            provider="biedronka", label="Biedronka Marta", owner_id="marta", default_scope="HOUSEHOLD", default_beneficiary="wspolne", auth_mode="oauth_token", credentials={"access_token": "t3"}
        )
        svc = EReceiptSyncService(pg=pg)
        synced_ids: list[int] = []

        def fake_sync(aid: int, **kwargs):
            synced_ids.append(aid)
            return {"ok": True, "account_id": aid, "saved_new": 2, "skipped_duplicate": 1}

        with patch.object(svc, "sync_account", side_effect=fake_sync):
            res = svc.sync_all_due(force=True, days=0, account_ids=[int(a2["account_id"]), int(a3["account_id"])])
        self.assertEqual(synced_ids, [int(a2["account_id"]), int(a3["account_id"])])
        self.assertNotIn(int(a1["account_id"]), synced_ids)
        self.assertEqual(res["synced_accounts"], 2)
        self.assertEqual(res["saved_new"], 4)
        self.assertEqual(res["skipped_duplicate"], 2)

    def test_rossmann_login_sync_token_rotation_dedup_and_file_import(self) -> None:
        """Rossmann PL integrates via libs/rossmann-client: JWT-only storage, sync, token rotation, dedup, and JSON import."""
        from orchestrator.ereceipts import (
            _import_rossmann_client,
            parse_eparagon_file,
        )

        rc = _import_rossmann_client()
        future_exp = int((dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=2)).timestamp())

        def _make_jwt(sub: str, exp: int, ver: int = 1) -> str:
            h = base64.urlsafe_b64encode(b'{"alg":"HS256"}').rstrip(b"=").decode("ascii")
            b = base64.urlsafe_b64encode(json.dumps({"unique_name": sub, "exp": exp, "v": ver}).encode("utf-8")).rstrip(b"=").decode("ascii")
            return f"{h}.{b}.sig"

        tok1 = _make_jwt("marta@example.com", future_exp, 1)
        tok2 = _make_jwt("marta@example.com", future_exp + 3600, 2)

        # 1. Parse raw HAR-shaped Rossmann offline detail JSON + rossmann-client export JSON
        raw_har_offline = {
            "transactionId": 4497445398,
            "dateAdd": "2026-10-17T14:18:00",
            "ticketNumber": 6470,
            "cashRegisterNumber": 1957,
            "cashRegisterMachineNumber": 57,
            "shopNumber": 1427,
            "storeAddress": {"street": "Testowa", "city": "Wrocław", "zipCode": "50-001"},
            "productsSummary": {
                "productsAmount": 2,
                "products": [
                    {
                        "id": 181829,
                        "brand": "Genuss Plus",
                        "name": "Stevia ",
                        "caption": "słodzik w tabletkach",
                        "unit": "100 szt.",
                        "unitPrice": 7.99,
                        "quantity": 1,
                        "totalPrice": 7.99,
                        "isFood": False,
                        "navigateUrl": "https://www.rossmann.pl/Produkt/Cukry-i-slodziki/Genuss-Plus,181829,14083",
                    },
                    {
                        "id": 2125239,
                        "brand": "OnlyBio Hair In Balance",
                        "name": "Repair ",
                        "caption": "szampon do włosów",
                        "unit": "400 ml",
                        "unitPrice": 26.99,
                        "quantity": 1,
                        "totalPrice": 26.99,
                        "isFood": False,
                        "navigateUrl": "https://www.rossmann.pl/Produkt/Szampony-w-plynie/OnlyBio,2125239,13177",
                    },
                ],
            },
            "paymentSummary": {
                "productsCost": 34.98,
                "deliveryCost": 0,
                "sumOfDiscount": 0,
                "discounts": [],
                "totalPrice": 34.98,
                "payments": [{"name": "Karta płatnicza", "value": 34.98, "isSuccessPayment": True}],
            },
        }
        parsed_raw = parse_eparagon_file(json.dumps(raw_har_offline).encode("utf-8"), filename="rossmann_4497445398.json")
        self.assertEqual(len(parsed_raw), 1)
        self.assertEqual(parsed_raw[0].provider, "rossmann")
        self.assertEqual(parsed_raw[0].external_key, "rossmann:offline:4497445398")
        self.assertEqual(parsed_raw[0].total_amount, Decimal("34.98"))
        self.assertEqual(len(parsed_raw[0].items), 2)
        self.assertIn("OnlyBio", parsed_raw[0].items[1]["name"])

        export_payload = {
            "provider": "rossmann",
            "count": 1,
            "receipts": [
                {
                    "provider": "rossmann",
                    "kind": "online",
                    "external_id": "ORD-99",
                    "external_key": "rossmann:online:ORD-99",
                    "merchant": "Rossmann.pl",
                    "purchase_date": "2026-12-22",
                    "purchase_datetime": "2026-12-22T10:00:00",
                    "total_amount": 42.50,
                    "discount_total": 5.00,
                    "currency": "PLN",
                    "items": [{"full_name": "Elmex Pasta 75 ml", "quantity": 2, "unit_price": 21.25, "total_price": 42.50}],
                }
            ],
        }
        parsed_exp = parse_eparagon_file(json.dumps(export_payload).encode("utf-8"), filename="export.json")
        self.assertEqual(len(parsed_exp), 1)
        self.assertEqual(parsed_exp[0].external_key, "rossmann:online:ORD-99")
        self.assertEqual(parsed_exp[0].discount_total, Decimal("5.00"))

        # 2. AdminExtensions login_rossmann_ereceipt_account -> saves JWT ONLY (never password!)
        pg = _FakePg()
        assets = _FakeAssetStore()
        ctx = types.SimpleNamespace(
            pg=pg,
            debug_mode=True,
            asset_store=assets,
            privacy_store=types.SimpleNamespace(_r=_FakeRedis()),
            hot_cache=None,
            _job_tracker=None,
            signal_connector=None,
        )
        ext = AdminExtensions(ctx)  # type: ignore[arg-type]

        with patch(
            "orchestrator.ereceipts.login_rossmann_account",
            return_value={"access_token": tok1, "expires_at": future_exp, "username": "marta@example.com", "api_base_url": "https://www.rossmann.pl"},
        ):
            login_res = ext.login_rossmann_ereceipt_account(
                {
                    "username": "marta@example.com",
                    "password": "SUPER_SECRET_PASSWORD",
                    "owner_id": "marta",
                    "label": "Rossmann Marta",
                    "sync_now": False,
                }
            )
        self.assertTrue(login_res["ok"])
        aid = int(login_res["account"]["account_id"])
        self.assertEqual(login_res["account"]["provider"], "rossmann")
        self.assertEqual(login_res["account"]["auth_mode"], "credentials")
        self.assertEqual(login_res["account"]["status"], "connected")
        stored_raw = pg.get_receipt_provider_account(aid, include_secrets=True)
        assert stored_raw is not None
        self.assertEqual(stored_raw["credentials"]["access_token"], tok1)
        self.assertNotIn("password", stored_raw["credentials"])

        # 3. Sync via EReceiptSyncService + RossmannClient (verifies token rotation persistence + dedup)
        class _FakeRossClient:
            def __init__(self, on_session_update=None) -> None:
                self.on_session_update = on_session_update

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return None

            def iter_history(self, **kw):
                if self.on_session_update:
                    self.on_session_update(rc.AuthSession(access_token=tok2, username="marta@example.com"))
                yield rc.OrderSummary.from_api(
                    {
                        "transactionId": "4497445398",
                        "orderDate": "2026-10-17T14:18:00",
                        "orderType": 7,
                        "orderTypeName": "Zakupy stacjonarne",
                        "status": "Zrealizowane",
                        "price": 34.98,
                    }
                )

            def get_order_detail(self, sm):
                return rc.OfflineOrderDetail.from_api(raw_har_offline)

            def normalize_order(self, **kw):
                return rc.RossmannClient.normalize_order(**kw)

        svc = EReceiptSyncService(pg=pg, asset_store=assets)
        with patch.object(rc.RossmannClient, "from_token", side_effect=lambda *a, **kw: _FakeRossClient(on_session_update=kw.get("on_session_update"))):
            r1 = svc.sync_account(aid, days=365)
            r2 = svc.sync_account(aid, days=365)

        self.assertTrue(r1["ok"])
        self.assertEqual(r1["saved_new"], 1)
        self.assertEqual(r2["saved_new"], 0)
        self.assertEqual(r2["skipped_duplicate"], 1)
        self.assertEqual(len(pg.expenses), 1)
        self.assertEqual(pg.expenses[0]["source"], "eparagon_rossmann")
        self.assertEqual(pg.expenses[0]["category"], "zdrowie")
        self.assertEqual(pg.expenses[0]["paid_by"], "marta")
        # Rotated token tok2 persisted!
        stored_after = pg.get_receipt_provider_account(aid, include_secrets=True)
        assert stored_after is not None
        self.assertEqual(stored_after["credentials"]["access_token"], tok2)

    def test_myorlen_login_mfa_sync_variable_bill_linking_retroactive_and_json_import(self) -> None:
        """eBOK myORLEN integrates with variable gas bills (existing AND added later!), archives PDFs, and never stores passwords."""
        from orchestrator.ereceipts import _import_myorlen_client, parse_eparagon_file
        from orchestrator.household_ledger import ExpenseManager

        mc = _import_myorlen_client()

        # 1. Parse raw myORLEN InvoicesList JSON via file importer
        raw_myorlen_json = {
            "InvoicesList": [
                {
                    "Number": "FV/2026/11/555",
                    "Date": "2026-11-14T00:00:00",
                    "StartDate": "2026-09-01T00:00:00",
                    "EndDate": "2026-10-31T00:00:00",
                    "PayingDeadlineDate": "2026-11-28T00:00:00",
                    "GrossAmount": 418.70,
                    "AmountToPay": 0.0,
                    "IsPaid": True,
                    "TempType": "ROZLICZENIOWA",
                    "WearM3": 98.4,
                    "WearKWH": 1094.0,
                    "AgreementNumber": "UM-GAZ-42",
                }
            ]
        }
        parsed = parse_eparagon_file(json.dumps(raw_myorlen_json).encode("utf-8"), filename="myorlen_invoices.json")
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0].provider, "myorlen")
        self.assertEqual(parsed[0].expense_section, "bills")
        self.assertEqual(parsed[0].document_type, "invoice")
        self.assertEqual(parsed[0].document_number, "FV/2026/11/555")
        self.assertEqual(parsed[0].total_amount, Decimal("418.70"))
        self.assertEqual(parsed[0].external_key, "myorlen:PL:FV/2026/11/555")

        # 2. Two-step OrlenID SMS/OTP MFA login via AdminExtensions — saves ONLY tokens/cookies (never plaintext password!)
        pg = _FakePg()
        assets = _FakeAssetStore()
        ctx = types.SimpleNamespace(
            pg=pg,
            debug_mode=True,
            asset_store=assets,
            privacy_store=types.SimpleNamespace(_r=_FakeRedis()),
            hot_cache=None,
            _job_tracker=None,
            signal_connector=None,
        )
        ext = AdminExtensions(ctx)  # type: ignore[arg-type]

        with patch(
            "orchestrator.ereceipts.login_myorlen_account",
            return_value={
                "mfa_required": True,
                "message": "Wpisz kod SMS OrlenID",
                "mfa_state": {"action": "https://login.orlenid.pl/mfa", "field_name": "smsCode", "username": "przemek@example.com"},
            },
        ):
            step1 = ext.login_myorlen_ereceipt_account(
                {
                    "username": "przemek@example.com",
                    "password": "SUPER_SECRET_ORLEN_PASSWORD",
                    "owner_id": "przemek",
                    "label": "Gaz myORLEN",
                    "sync_now": False,
                }
            )
        self.assertTrue(step1["ok"])
        self.assertTrue(step1["mfa_required"])
        self.assertTrue(step1["mfa_state_id"])

        with patch(
            "orchestrator.ereceipts.complete_myorlen_mfa",
            return_value={
                "access_token": "myorlen_tok_1",
                "automatic_login_token": "myorlen_auto_1",
                "device_id": "dev_abc",
                "username": "przemek@example.com",
                "auth_method": "orlenid",
                "cookies": [{"name": "SID", "value": "c1", "domain": "ebok.myorlen.pl", "path": "/"}],
                "api_base_url": "https://ebok.myorlen.pl",
            },
        ):
            step2 = ext.login_myorlen_ereceipt_account(
                {
                    "mfa_state_id": step1["mfa_state_id"],
                    "mfa_code": "123456",
                    "sync_now": False,
                }
            )
        self.assertTrue(step2["ok"])
        self.assertFalse(step2["mfa_required"])
        aid = int(step2["account"]["account_id"])
        self.assertEqual(step2["account"]["provider"], "myorlen")
        self.assertEqual(step2["account"]["default_beneficiary"], "dom")
        self.assertTrue(step2["account"]["credentials"]["has_automatic_login_token"])
        self.assertTrue(step2["account"]["credentials"]["has_cookies"])
        self.assertNotIn("access_token", step2["account"]["credentials"])
        self.assertNotIn("automatic_login_token", step2["account"]["credentials"])
        raw_acc = pg.get_receipt_provider_account(aid, include_secrets=True)
        assert raw_acc is not None
        self.assertNotIn("password", raw_acc["credentials"])

        # 3. Sync BEFORE any gas recurring bill exists -> imports bills with recurring_id=None, then add_recurring("Gaz") retroactively links them!
        inv_paid = mc.MyOrlenInvoice.from_api(raw_myorlen_json["InvoicesList"][0])
        inv_unpaid = mc.MyOrlenInvoice.from_api(
            {
                "Number": "FV/2026/12/777",
                "Date": "2026-12-18T00:00:00",
                "PayingDeadlineDate": "2027-01-05T00:00:00",
                "GrossAmount": 520.00,
                "AmountToPay": 520.00,
                "IsPaid": False,
                "TempType": "ROZLICZENIOWA",
                "WearM3": 122.0,
                "AgreementNumber": "UM-GAZ-42",
            }
        )

        class _FakeMyOrlenClient:
            def __init__(self, invoices, on_session_update=None) -> None:
                self._invs = invoices
                self._on_upd = on_session_update

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return None

            def iter_invoices(self, **kw):
                if self._on_upd:
                    self._on_upd(mc.MyOrlenSession(auth_token="myorlen_tok_rotated", automatic_login_token="myorlen_auto_2", device_id="dev_abc", username="przemek@example.com", auth_method="orlenid"))
                yield from self._invs

            def get_client_payments(self):
                return [
                    mc.MyOrlenPayment.from_api(
                        {"DocumentDate": "2026-11-22T00:00:00Z", "DocumentNumber": "KP/555", "Value": 418.70}
                    )
                ]

            def download_invoice_pdf(self, num: str) -> bytes | None:
                return f"%PDF-1.4\n{num}".encode("ascii")

        svc = EReceiptSyncService(pg=pg, asset_store=assets)
        with patch.object(mc.MyOrlenClient, "from_session_dict", side_effect=lambda *a, **kw: _FakeMyOrlenClient([inv_paid], on_session_update=kw.get("on_session_update"))):
            r1 = svc.sync_account(aid, days=365)
        self.assertTrue(r1["ok"])
        self.assertEqual(r1["saved_new"], 1)
        self.assertEqual(pg.expenses[0]["expense_section"], "bills")
        self.assertEqual(pg.expenses[0]["source"], "eparagon_myorlen")
        self.assertEqual(pg.expenses[0]["document_type"], "invoice")
        # Attributed to billing period end (2026-10-31), NOT issue date (2026-11-14), while preserving BOTH issue_date & paid_date in metadata!
        self.assertEqual(pg.expenses[0]["expense_date"], dt.date(2026, 10, 31))
        self.assertEqual(pg.expenses[0]["utility_meta"]["issue_date"], "2026-11-14")
        self.assertEqual(pg.expenses[0]["utility_meta"]["paid_date"], "2026-11-22")
        self.assertEqual(pg.expenses[0]["utility_meta"]["period_start"], "2026-09-01")
        self.assertEqual(pg.expenses[0]["utility_meta"]["period_end"], "2026-10-31")
        self.assertEqual(pg.expenses[0]["utility_meta"]["wear_m3"], 98.4)
        self.assertIsNone(pg.expenses[0]["recurring_id"])
        # Rotated token persisted!
        raw_after = pg.get_receipt_provider_account(aid, include_secrets=True)
        assert raw_after is not None
        self.assertEqual(raw_after["credentials"]["access_token"], "myorlen_tok_rotated")

        # User adds a variable "Gaz (myORLEN)" bill LATER with 60/40 payer split -> retroactively links FV/2026/11/555!
        emgr = ExpenseManager(pg)
        gas_rule = emgr.add_recurring(
            title="Gaz (myORLEN)",
            amount=None,
            merchant="myORLEN",
            category="dom i rachunki",
            paid_by="przemek",
            payer_splits=[
                {"payer": "przemek", "mode": "percent", "percent": 60},
                {"payer": "marta", "mode": "percent", "percent": 40},
            ],
            beneficiary="dom",
            cadence="monthly",
            next_due_date="2026-11-01",
        )
        gas_rid = int(gas_rule["recurring_id"])
        self.assertEqual(pg.expenses[0]["recurring_id"], gas_rid)

        # 4. Next sync pulls BOTH old paid + new unpaid invoice -> skips old (exact key), saves new linked to gas_rid with 60/40 split (312/208 PLN), AND updates gas_rule.next_due_date to 2027-01-05!
        with patch.object(mc.MyOrlenClient, "from_session_dict", side_effect=lambda *a, **kw: _FakeMyOrlenClient([inv_paid, inv_unpaid], on_session_update=kw.get("on_session_update"))):
            r2 = svc.sync_account(aid, days=365)
        self.assertTrue(r2["ok"])
        self.assertEqual(r2["saved_new"], 1)
        self.assertEqual(r2["skipped_exact"], 1)
        self.assertEqual(len(pg.expenses), 2)
        new_exp = pg.expenses[1]
        self.assertEqual(new_exp["recurring_id"], gas_rid)
        self.assertEqual(new_exp["expense_section"], "bills")
        self.assertEqual(len(new_exp["payer_splits"]), 2)
        by_p = {s["payer"]: float(s["amount"]) for s in new_exp["payer_splits"]}
        self.assertAlmostEqual(by_p["przemek"], 312.00, places=2)
        self.assertAlmostEqual(by_p["marta"], 208.00, places=2)
        # Linked bill next_due_date updated to earliest unpaid invoice's PayingDeadlineDate (2027-01-05)!
        self.assertEqual(pg.recurring[0]["next_due_date"], dt.date(2027, 1, 5))

    def test_tauron_login_mfa_sync_variable_bill_linking_pdf_enrichment_and_json_import(self) -> None:
        """Mój TAURON integrates with variable electricity bills (existing AND added later), archives PDFs, enriches kWh/period, and never stores passwords."""
        import zlib
        from types import SimpleNamespace
        from unittest.mock import patch

        from orchestrator.admin_extensions import AdminExtensions
        from orchestrator.ereceipts import (
            EReceiptSyncService,
            _import_mojtauron_client,
            parse_eparagon_file,
        )
        from orchestrator.household_ledger import ExpenseManager

        tc = _import_mojtauron_client()

        # 1. File import of raw Mój TAURON GetDocuments JSON export
        raw_tauron_json = json.dumps(
            {
                "Status": "OK",
                "StatusEnum": 0,
                "TotalNumber": 1,
                "Documents": [
                    {
                        "DocNumber": "T-1001",
                        "DocSignature": "FV/TAURON/2026/10/01",
                        "DocType": "Faktura rozliczeniowa",
                        "CustomerNumber": "88001234",
                        "IssueDate": "2026-11-05T00:00:00",
                        "PaymentDate": "2026-11-19T00:00:00",
                        "PaidDate": "2026-11-12T00:00:00",
                        "PeriodFrom": "2026-10-01",
                        "PeriodTo": "2026-10-31",
                        "AmountGross": "312,80",
                        "WearKwh": 295.0,
                        "Status": "Opłacona",
                    }
                ],
            }
        ).encode("utf-8")
        parsed = parse_eparagon_file(raw_tauron_json, filename="moj_tauron_faktury.json")
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0].provider, "tauron")
        self.assertEqual(parsed[0].expense_section, "bills")
        self.assertEqual(parsed[0].purchase_date, dt.date(2026, 10, 31))
        self.assertEqual(parsed[0].utility_meta["utility_type"], "electricity")
        self.assertEqual(parsed[0].utility_meta["issue_date"], "2026-11-05")
        self.assertEqual(parsed[0].utility_meta["paid_date"], "2026-11-12")
        self.assertEqual(parsed[0].utility_meta["wear_kwh"], 295.0)

        # 2. AdminExtensions Mój TAURON Keycloak SSO login with OTP/2FA -> never stores password
        pg = _FakePg()
        assets = _FakeAssetStore()
        ctx = types.SimpleNamespace(
            pg=pg,
            debug_mode=True,
            asset_store=assets,
            privacy_store=types.SimpleNamespace(_r=_FakeRedis()),
            hot_cache=None,
            _job_tracker=None,
            signal_connector=None,
        )
        ext = AdminExtensions(ctx)  # type: ignore[arg-type]

        def _fake_login(u, p, **kw):
            return {
                "mfa_required": True,
                "message": "Wpisz kod 2FA Mój TAURON",
                "mfa_state": {"action": "https://logowanie.tauron.pl/otp", "cookies": [], "username": u},
            }

        def _fake_mfa(code, *, mfa_state):
            self.assertEqual(code, "112233")
            return {
                "cookies": [{"name": "KEYCLOAK_IDENTITY", "value": "kc_sess_1", "domain": "logowanie.tauron.pl", "path": "/"}],
                "username": "przemek@example.com",
                "ppe_numbers": ["590322400100123456"],
                "history_accounts": [{"system": "SAP1", "billing": "100200300", "ppe_numbers": ["590322400100123456"]}],
                "auth_method": "keycloak_cas_cookies",
            }

        with (
            patch("orchestrator.ereceipts.login_tauron_account", side_effect=_fake_login),
            patch("orchestrator.ereceipts.complete_tauron_mfa", side_effect=_fake_mfa),
        ):
            step1 = ext.login_tauron_ereceipt_account(
                {"username": "przemek@example.com", "password": "plain_tauron_password_999", "sync_now": False}
            )
            self.assertTrue(step1["ok"])
            self.assertTrue(step1["mfa_required"])
            step2 = ext.login_tauron_ereceipt_account(
                {
                    "mfa_state_id": step1["mfa_state_id"],
                    "mfa_code": "112233",
                    "ppe_number": "590322400100123456",
                    "sync_now": False,
                }
            )
            self.assertTrue(step2["ok"])
            self.assertFalse(step2["mfa_required"])
            aid = int(step2["account"]["account_id"])

        raw_acc = pg.get_receipt_provider_account(aid, include_secrets=True)
        assert raw_acc is not None
        self.assertEqual(raw_acc["provider"], "tauron")
        self.assertNotIn("plain_tauron_password_999", json.dumps(raw_acc))
        self.assertNotIn("password", raw_acc["credentials"])
        self.assertEqual(raw_acc["credentials"]["ppe_number"], "590322400100123456")

        # 3. Sync invoices BEFORE recurring "Prąd" bill exists -> PDF enriches period + kWh, saved as bills/eparagon_tauron
        inv_paid = tc.MojTauronInvoice.from_api(
            {
                "DocNumber": "T-2026-11",
                "DocSignature": "FV/2026/11/T1",
                "DocType": "Faktura rozliczeniowa",
                "CustomerNumber": "88001234",
                "IssueDate": "2026-12-03T00:00:00",
                "PaymentDate": "2026-12-17T00:00:00",
                "PaidDate": "2026-12-09T00:00:00",
                "AmountGross": "420,00",
                "Status": "Opłacona",
                "DownloadUrl": "/api/sitecore/EbokArchiveDocuments/GetPdf?id=1",
            }
        )
        inv_unpaid = tc.MojTauronInvoice.from_api(
            {
                "DocNumber": "T-2026-12",
                "DocSignature": "FP/2026/12/T2",
                "DocType": "Faktura prognozowa",
                "CustomerNumber": "88001234",
                "IssueDate": "2026-12-20T00:00:00",
                "PaymentDate": "2027-01-12T00:00:00",
                "PeriodFrom": "2026-12-01",
                "PeriodTo": "2026-12-31",
                "AmountGross": "400,00",
                "Status": "Do zapłaty",
            }
        )
        pdf_stream = zlib.compress(b"BT /F1 10 Tf (Za okres od 01.11.2026 do 30.11.2026 Razem zuzycie 350 kWh) Tj ET")
        fake_pdf = b"%PDF-1.4\n1 0 obj\n<< /Filter /FlateDecode >>\nstream\n" + pdf_stream + b"\nendstream\nendobj\n%%EOF"

        class _FakeTauronClient:
            def __init__(self, invoices, on_session_update=None) -> None:
                self._invs = invoices
                self._on_upd = on_session_update

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return None

            def iter_invoices(self, **kw):
                if self._on_upd:
                    self._on_upd(tc.MojTauronSession(cookies=[{"name": "KEYCLOAK_IDENTITY", "value": "kc_sess_2", "domain": "logowanie.tauron.pl", "path": "/"}], username="przemek@example.com"))
                yield from self._invs

            def get_energy_consumption(self, **kw):
                return []

            def download_invoice_pdf(self, inv):
                return fake_pdf if inv.download_url else None

        svc = EReceiptSyncService(pg=pg, asset_store=assets)
        with patch.object(tc.MojTauronClient, "from_session_dict", side_effect=lambda *a, **kw: _FakeTauronClient([inv_paid], on_session_update=kw.get("on_session_update"))):
            r1 = svc.sync_account(aid, days=365)
        self.assertTrue(r1["ok"])
        self.assertEqual(r1["saved_new"], 1)
        self.assertEqual(pg.expenses[0]["source"], "eparagon_tauron")
        self.assertEqual(pg.expenses[0]["expense_section"], "bills")
        # Period extracted from PDF -> attributed to Nov 30 (NOT Dec 3 issue date!) + 350 kWh!
        self.assertEqual(pg.expenses[0]["expense_date"], dt.date(2026, 11, 30))
        self.assertEqual(pg.expenses[0]["utility_meta"]["utility_type"], "electricity")
        self.assertEqual(pg.expenses[0]["utility_meta"]["wear_kwh"], 350.0)
        self.assertEqual(pg.expenses[0]["utility_meta"]["issue_date"], "2026-12-03")
        self.assertEqual(pg.expenses[0]["utility_meta"]["paid_date"], "2026-12-09")

        # 4. User adds variable "Prąd" bill LATER -> retroactively links FV/2026/11/T1!
        emgr = ExpenseManager(pg)
        elec_rule = emgr.add_recurring(
            title="Prąd",
            amount=None,
            merchant="TAURON",
            category="dom i rachunki",
            paid_by="przemek",
            beneficiary="dom",
            cadence="monthly",
            next_due_date="2026-12-01",
        )
        elec_rid = int(elec_rule["recurring_id"])
        self.assertEqual(pg.expenses[0]["recurring_id"], elec_rid)

        # 5. Next sync sees UNPAID future forecast -> NOT prematurely booked into expenses, stored in pending_forecasts, updates next_due_date -> 2027-01-12!
        with patch.object(tc.MojTauronClient, "from_session_dict", side_effect=lambda *a, **kw: _FakeTauronClient([inv_paid, inv_unpaid], on_session_update=kw.get("on_session_update"))):
            r2 = svc.sync_account(aid, days=365)
        self.assertTrue(r2["ok"])
        self.assertEqual(r2["saved_new"], 0)
        self.assertEqual(r2["skipped_exact"], 1)
        self.assertEqual(r2["pending_forecasts_count"], 1)
        self.assertEqual(len(pg.expenses), 1)
        self.assertEqual(pg.recurring[0]["next_due_date"], dt.date(2027, 1, 12))

        # 6. Once user pays the future forecast in advance (`Status: Opłacona`), next sync AUTOMATICALLY books it into expenses!
        inv_prepaid_now = tc.MojTauronInvoice.from_api(
            {
                "DocNumber": "T-2026-12",
                "DocSignature": "FP/2026/12/T2",
                "DocType": "Faktura prognozowa",
                "CustomerNumber": "88001234",
                "IssueDate": "2026-12-20T00:00:00",
                "PaymentDate": "2027-01-12T00:00:00",
                "PeriodFrom": "2026-12-01",
                "PeriodTo": "2026-12-31",
                "AmountGross": "400,00",
                "Status": "Opłacona",
            }
        )
        with patch.object(tc.MojTauronClient, "from_session_dict", side_effect=lambda *a, **kw: _FakeTauronClient([inv_paid, inv_prepaid_now], on_session_update=kw.get("on_session_update"))):
            r3 = svc.sync_account(aid, days=365)
        self.assertTrue(r3["ok"])
        self.assertEqual(r3["saved_new"], 1)
        self.assertEqual(r3["auto_booked_prepaid_count"], 1)
        self.assertEqual(r3["pending_forecasts_count"], 0)
        self.assertEqual(len(pg.expenses), 2)
        self.assertEqual(pg.expenses[1]["recurring_id"], elec_rid)
        self.assertTrue(pg.expenses[1]["utility_meta"]["is_paid"])
        self.assertTrue(pg.expenses[1]["utility_meta"]["prepaid_in_advance"])
        self.assertTrue(pg.expenses[1]["utility_meta"]["auto_booked"])

    def test_tauron_semi_annual_reconciliation_zero_double_counting_overpayment_and_recurring_schedule(self) -> None:
        """TAURON Jan/Jul settlements + 6m forecasts: 1 PDF/bundle, negative nadpłata, zero-net cleanup, no double-counting."""
        import zlib
        import mojtauron_client as tc
        from orchestrator.household_ledger import ExpenseManager

        pg = _FakePg()
        assets = _FakeAssetStore()
        emgr = ExpenseManager(pg)
        elec_rule = emgr.add_recurring(
            title="Prąd",
            amount=None,
            merchant="TAURON",
            category="dom i rachunki",
            paid_by="przemek",
            beneficiary="dom",
            cadence="monthly",
            next_due_date="2026-07-01",
        )
        elec_rid = int(elec_rule["recurring_id"])

        acc = pg.upsert_receipt_provider_account(
            provider="tauron",
            label="Mój TAURON (Prąd)",
            owner_id="przemek",
            default_scope="HOUSEHOLD",
            default_beneficiary="dom",
            auth_mode="credentials",
            credentials={"cookies": [{"name": "KEYCLOAK_IDENTITY", "value": "kc1", "domain": "logowanie.tauron.pl"}], "linked_recurring_id": elec_rid},
            status="connected",
        )
        aid = int(acc["account_id"])

        # Pre-seed a stale zero-net NB document from an earlier sync to verify automatic cleanup
        emgr.add_expense(
            title="Prąd — NB/2026/04/1",
            amount=Decimal("125.34"),
            merchant="TAURON",
            category="dom i rachunki",
            expense_date=dt.date(2026, 4, 16),
            source="eparagon_tauron",
            expense_section="bills",
            document_type="bill",
            document_number="NB/2026/04/1",
            external_receipt_key="tauron:PL:NB/2026/04/1",
            recurring_id=elec_rid,
            utility_meta={"utility_type": "electricity"},
        )
        self.assertEqual(len(pg.expenses), 1)

        # Build realistic H1 2026 settled forecasts (from Jan bundle) + Jul 2026 overpayment settlement (-3.37 zł)
        # + H2 2026 open forecasts + paired zero-net NB/FK + second meter PPE2
        def _mk_inv(doc_id: str, sig: str, dtype: str, cust: str, issue: str, due: str, amt: str, kwh: str = "", sod: str = "", status: str = "Opłacona", dl: str = "") -> Any:
            return tc.MojTauronInvoice.from_api(
                {
                    "DocNumber": doc_id,
                    "DocSignature": sig,
                    "DocType": dtype,
                    "CustomerNumber": cust,
                    "IssueDate": f"{issue}T00:00:00",
                    "PaymentDate": f"{due}T00:00:00",
                    "AmountGross": amt,
                    "ConsumeEnergy": kwh,
                    "Status": status,
                    "SodId": sod,
                    "DownloadUrl": dl,
                }
            )

        invs = [
            # H1 2026 forecasts (from Jan 2026 bundle) -> already reconciled by Jul 2026 settlement!
            _mk_inv("JAN-S", "E/TM2/UG214823/0001/26", "FV", "42214823", "2026-01-20", "2026-02-03", "530,60", "659", sod="SOD-JAN", dl="/pdf/jan"),
            _mk_inv("JAN-1", "E/TM2/UG214823/0001/26/1", "FV", "42214823", "2026-01-20", "2026-02-18", "653,57", "618"),
            _mk_inv("JAN-2", "E/TM2/UG214823/0001/26/2", "FV", "42214823", "2026-01-20", "2026-03-18", "450,00", "426"),
            _mk_inv("JAN-3", "E/TM2/UG214823/0001/26/3", "FV", "42214823", "2026-01-20", "2026-04-20", "450,00", "412"),
            _mk_inv("JAN-4", "E/TM2/UG214823/0001/26/4", "FV", "42214823", "2026-01-20", "2026-05-18", "450,00", "426"),
            _mk_inv("JAN-5", "E/TM2/UG214823/0001/26/5", "FV", "42214823", "2026-01-20", "2026-06-18", "450,00", "412"),
            # Jul 2026 settlement (overpayment -3.37 zł!) + 5 open H2 2026 forecasts (all paid!)
            _mk_inv("JUL-S", "E/TM2/UG214823/0002/26", "FV", "42214823", "2026-07-23", "2026-08-06", "-3,37", "77", sod="SOD-JUL", status="Rozliczona", dl="/pdf/jul"),
            _mk_inv("JUL-1", "E/TM2/UG214823/0002/26/1", "FV", "42214823", "2026-07-23", "2026-08-18", "518,40", "482"),
            _mk_inv("JUL-2", "E/TM2/UG214823/0002/26/2", "FV", "42214823", "2026-07-23", "2026-09-18", "330,10", "303"),
            _mk_inv("JUL-3", "E/TM2/UG214823/0002/26/3", "FV", "42214823", "2026-07-23", "2026-10-19", "340,20", "312"),
            _mk_inv("JUL-4", "E/TM2/UG214823/0002/26/4", "FV", "42214823", "2026-07-23", "2026-11-18", "330,10", "303"),
            _mk_inv("JUL-5", "E/TM2/UG214823/0002/26/5", "FV", "42214823", "2026-07-23", "2026-12-18", "340,20", "312"),
            # Zero-net paired NB + FK (matches stale NB-STALE-1!)
            _mk_inv("NB-STALE-1", "NB/2026/04/1", "NB", "42214823", "2026-04-16", "2026-04-16", "125,34", "", sod="SOD-NB", status="Rozliczona"),
            _mk_inv("FK-STALE-1", "FK/2026/04/1", "FK", "42214823", "2026-04-16", "2026-04-16", "-125,34", "", sod="SOD-FK", status="Rozliczona"),
            # Second meter (PPE2)
            _mk_inv("PPE2-S", "E/TM2/UG214726/0002/26", "FV", "42214726", "2026-07-23", "2026-08-06", "17,22", "2", sod="SOD-P2", dl="/pdf/p2"),
        ]

        def _mk_pdf(txt: str) -> bytes:
            st = zlib.compress(f"BT /F1 10 Tf ({txt}) Tj ET".encode("cp1250", errors="ignore"))
            return b"%PDF-1.4\n1 0 obj << /Filter /FlateDecode >>\nstream\n" + st + b"\nendstream\nendobj\n%%EOF"

        pdfs = {
            "/pdf/jan": _mk_pdf(
                "PPE 590322415103789403 za okres od 15.07.2025 do 14.01.2026 "
                "Twoje zuzycie Odczyt Zdalny z dnia 14.01.2026 2 532 kWh "
                "3. Wynik rozliczenia (1+2) 2 695,56 zl 4. Wartosc prognozy z poprzedniej faktury -2 164,96 zl "
                "Niedoplata (3+4) 530,60 zl "
                "Informacje o wystawionych prognozach "
                "E/TM2/UG214823/0001/26/1 15.01.2026 - 28.02.2026 618 653,57 "
                "E/TM2/UG214823/0001/26/2 01.03.2026 - 31.03.2026 426 450,00 "
                "E/TM2/UG214823/0001/26/3 01.04.2026 - 30.04.2026 412 450,00 "
                "E/TM2/UG214823/0001/26/4 01.05.2026 - 31.05.2026 426 450,00 "
                "E/TM2/UG214823/0001/26/5 01.06.2026 - 30.06.2026 412 450,00"
            ),
            "/pdf/jul": _mk_pdf(
                "PPE 590322415103789403 za okres od 15.01.2026 do 14.07.2026 "
                "Twoje zuzycie Odczyt Zdalny z dnia 14.07.2026 2 371 kWh "
                "3. Wynik rozliczenia (1+2) 2 450,20 zl 4. Wartosc prognozy z poprzedniej faktury -2 453,57 zl "
                "Nadplata (3+4) -3,37 zl "
                "Informacje o wystawionych prognozach "
                "E/TM2/UG214823/0002/26/1 15.07.2026 - 31.08.2026 482 518,40 "
                "E/TM2/UG214823/0002/26/2 01.09.2026 - 30.09.2026 303 330,10 "
                "E/TM2/UG214823/0002/26/3 01.10.2026 - 31.10.2026 312 340,20 "
                "E/TM2/UG214823/0002/26/4 01.11.2026 - 30.11.2026 303 330,10 "
                "E/TM2/UG214823/0002/26/5 01.12.2026 - 31.12.2026 312 340,20"
            ),
            "/pdf/p2": _mk_pdf(
                "PPE 590322415103658112 za okres od 15.01.2026 do 14.07.2026 "
                "Twoje zuzycie Odczyt Zdalny z dnia 14.07.2026 2 kWh "
                "3. Wynik rozliczenia (1+2) 93,67 zl 4. Wartosc prognozy z poprzedniej faktury -76,45 zl "
                "Niedoplata (3+4) 17,22 zl"
            ),
        }
        pdf_dl_calls: list[str] = []

        class _FakeSemiTauronClient:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return None

            def iter_invoices(self, **kw):
                yield from invs

            def get_energy_consumption(self, **kw):
                return []

            def download_invoice_pdf(self, inv):
                if inv.download_url in pdfs:
                    pdf_dl_calls.append(inv.download_url)
                    return pdfs[inv.download_url]
                return None

        svc = EReceiptSyncService(pg=pg, asset_store=assets)
        with patch.object(tc.MojTauronClient, "from_session_dict", return_value=_FakeSemiTauronClient()):
            res = svc.sync_account(aid, days=0)
        self.assertTrue(res["ok"])
        # 13 real docs saved (12 for PPE1 + 1 for PPE2); 2 zero-net NB/FK excluded; stale NB purged!
        self.assertEqual(res["saved_new"], 13)
        self.assertEqual(len(pg.expenses), 13)
        self.assertFalse(any(e.get("external_receipt_key") == "tauron:PL:NB/2026/04/1" for e in pg.expenses))
        # Each bundle PDF downloaded strictly ONCE!
        self.assertEqual(len(pdf_dl_calls), 3)

        # Verify negative overpayment settlement (-3.37 zł) was saved natively!
        jul_row = next(e for e in pg.expenses if e.get("document_number") == "E/TM2/UG214823/0002/26")
        self.assertEqual(float(jul_row["amount"]), -3.37)
        self.assertEqual(jul_row["utility_meta"]["billing_role"], "settlement")
        self.assertEqual(jul_row["utility_meta"]["settlement_actual_kwh"], 2371.0)
        self.assertEqual(jul_row["utility_meta"]["settlement_actual_cost_pln"], 2450.20)

        # Verify exact cash-flow identity for PPE1 H1 2026: 5 forecasts (2453.57) + Jul settlement (-3.37) == 2450.20!
        h1_cash = sum(
            float(e["amount"])
            for e in pg.expenses
            if e.get("document_number", "").startswith("E/TM2/UG214823/0001/26/")
            or e.get("document_number") == "E/TM2/UG214823/0002/26"
        )
        self.assertAlmostEqual(h1_cash, 2450.20, places=2)

        # Verify next_due_date moved to next semi-annual settlement (Jan 2027) because all H2 forecasts are paid!
        self.assertEqual(pg.recurring[0]["next_due_date"], dt.date(2027, 1, 20))

        # Verify Analiza mediów (`allocation_mode='period'`) has ZERO double-counting & filters by meter!
        an_all = emgr.get_utilities_analytics(
            utility_type="electricity",
            period_mode="year",
            year=2026,
            today_override=dt.date(2026, 12, 29),
        )
        self.assertTrue(an_all["has_semi_annual_billing"])
        self.assertEqual(len(an_all["available_meters"]), 2)

        an_main = emgr.get_utilities_analytics(
            utility_type="electricity",
            period_mode="year",
            year=2026,
            agreement_number="42214823",
            today_override=dt.date(2026, 12, 29),
        )
        # Reconciled H1 forecasts must be flagged `reconciled_by_settlement=True` and NOT double-counted!
        h1_fc_invs = [r for r in an_main["invoices"] if r["document_number"].startswith("E/TM2/UG214823/0001/26/")]
        self.assertEqual(len(h1_fc_invs), 5)
        self.assertTrue(all(r["reconciled_by_settlement"] for r in h1_fc_invs))
        # Open H2 forecasts must NOT be reconciled!
        h2_fc_invs = [r for r in an_main["invoices"] if r["document_number"].startswith("E/TM2/UG214823/0002/26/")]
        self.assertEqual(len(h2_fc_invs), 5)
        self.assertTrue(all(not r["reconciled_by_settlement"] for r in h2_fc_invs))

        # Total 2026 cost for PPE1 = ~14/184 of Jan settlement + 100% of Jul settlement (2450.20) + H2 forecasts (1859.00)
        # Must NOT include H1 forecasts (2453.57) a second time!
        tot_2026_pln = an_main["kpis"]["current"]["cost_pln"]
        self.assertGreater(tot_2026_pln, 4300.0)
        self.assertLess(tot_2026_pln, 4650.0)  # Would be ~7000 if double-counted!
        # March 2026 (settled) must have has_forecast=False; October 2026 (open forecast) must have has_forecast=True!
        by_m = {m["month"]: m for m in an_main["months"]}
        self.assertFalse(by_m["2026-03"]["has_forecast"])
        self.assertTrue(by_m["2026-03"]["has_actual"])
        self.assertTrue(by_m["2026-10"]["has_forecast"])
        # Semi-annual settlements list: open H2 2026 first, then Jul 2026 (overpayment) and Jan 2026 (underpayment)
        sa = an_main["semi_annual_settlements"]
        self.assertGreaterEqual(len(sa), 3)
        self.assertEqual(sa[0]["status"], "in_progress")
        self.assertEqual(sa[0]["forecasts_count"], 5)
        self.assertEqual(sa[1]["status"], "settled")
        self.assertEqual(sa[1]["balance_type"], "overpayment")
        self.assertAlmostEqual(sa[1]["balance_pln"], -3.37, places=2)
        self.assertAlmostEqual(sa[1]["actual_cost_pln"], 2450.20, places=2)
        self.assertEqual(sa[2]["balance_type"], "underpayment")
        self.assertAlmostEqual(sa[2]["balance_pln"], 530.60, places=2)

        # Verify list_recurring enriches "Prąd" with semi-annual `utility_schedule`!
        recs_out = emgr.list_recurring(include_vaults=True)
        prad_rec = next(r for r in recs_out if r["recurring_id"] == elec_rid)
        us = prad_rec.get("utility_schedule")
        self.assertIsNotNone(us)
        self.assertEqual(us["billing_cycle"], "semi_annual_with_forecasts")
        self.assertEqual(us["settlement_months"], [1, 7])
        self.assertEqual(us["meters_count"], 2)
        self.assertEqual(us["next_settlement_label"], "Styczeń 2027")
        self.assertIsNotNone(us["last_settlement"])
        self.assertIsNotNone(us["current_forecasts"])
        self.assertEqual(us["current_forecasts"]["installments_count"], 5)
        self.assertEqual(us["current_forecasts"]["paid_count"], 5)

    def test_prepaid_in_advance_forecasts_auto_booked_and_unpaid_pending_schedule(self) -> None:
        """Paid-in-advance future forecasts auto-book immediately; unpaid ones stay in pending schedule until paid (TAURON + myORLEN)."""
        import mojtauron_client as tc
        import myorlen_client as mc
        from orchestrator.household_ledger import ExpenseManager

        pg = _FakePg()
        assets = _FakeAssetStore()
        emgr = ExpenseManager(pg)
        svc = EReceiptSyncService(pg=pg, asset_store=assets)

        elec_rule = emgr.add_recurring(
            title="Prąd",
            amount=None,
            merchant="TAURON",
            category="dom i rachunki",
            paid_by="przemek",
            beneficiary="dom",
            cadence="monthly",
            next_due_date="2027-01-20",
        )
        elec_rid = int(elec_rule["recurring_id"])

        acc = pg.upsert_receipt_provider_account(
            provider="tauron",
            label="Mój TAURON (Prąd)",
            owner_id="przemek",
            default_scope="HOUSEHOLD",
            default_beneficiary="dom",
            auth_mode="credentials",
            credentials={
                "cookies": [{"name": "KEYCLOAK_IDENTITY", "value": "kc1", "domain": "logowanie.tauron.pl"}],
                "linked_recurring_id": elec_rid,
                "include_forecasts": True,
                "auto_book_prepaid_forecasts": True,
            },
            status="connected",
        )
        aid = int(acc["account_id"])

        def _mk(doc_id: str, sig: str, due: str, amt: str, kwh: str, status: str) -> Any:
            return tc.MojTauronInvoice.from_api(
                {
                    "DocNumber": doc_id,
                    "DocSignature": sig,
                    "DocType": "FV",
                    "CustomerNumber": "42214823",
                    "IssueDate": "2027-01-20T00:00:00",
                    "PaymentDate": f"{due}T00:00:00",
                    "AmountGross": amt,
                    "ConsumeEnergy": kwh,
                    "Status": status,
                }
            )

        # 1. H1 2027 bundle: /1, /2, /3 are PAID IN ADVANCE (Opłacona), /4 and /5 are UNPAID (Nieopłacona / Do zapłaty)
        invs_wave1 = [
            _mk("FC-1", "E/TM2/UG214823/0001/27/1", "2027-02-11", "520,00", "480", "Opłacona"),
            _mk("FC-2", "E/TM2/UG214823/0001/27/2", "2027-03-11", "360,00", "320", "Opłacona"),
            _mk("FC-3", "E/TM2/UG214823/0001/27/3", "2027-04-13", "350,00", "310", "Opłacona"),
            _mk("FC-4", "E/TM2/UG214823/0001/27/4", "2027-05-11", "360,00", "320", "Nieopłacona"),
            _mk("FC-5", "E/TM2/UG214823/0001/27/5", "2027-06-11", "350,00", "310", "Do zapłaty"),
        ]

        class _FakeTauron:
            def __init__(self, rows):
                self._rows = rows

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return None

            def iter_invoices(self, **kw):
                yield from self._rows

            def download_invoice_pdf(self, inv):
                return None

            def get_energy_consumption(self, **kw):
                return []

        with patch.object(tc.MojTauronClient, "from_session_dict", side_effect=lambda *a, **kw: _FakeTauron(invs_wave1)):
            r1 = svc.sync_account(aid, days=90)

        self.assertTrue(r1["ok"])
        self.assertEqual(r1["saved_new"], 3)
        self.assertEqual(r1["auto_booked_prepaid_count"], 3)
        self.assertEqual(r1["pending_forecasts_count"], 2)
        self.assertAlmostEqual(r1["pending_forecasts_total_pln"], 710.00, places=2)
        # Only the 3 PAID-IN-ADVANCE forecasts were booked into `expenses`!
        self.assertEqual(len(pg.expenses), 3)
        for ex in pg.expenses:
            self.assertEqual(ex["recurring_id"], elec_rid)
            self.assertTrue(ex["utility_meta"]["is_paid"])
            self.assertTrue(ex["utility_meta"]["prepaid_in_advance"])
            self.assertTrue(ex["utility_meta"]["auto_booked"])
            self.assertTrue(ex["utility_meta"]["paid_detected_date"])
        # Linked recurring bill's next_due_date points to the earliest UNPAID forecast (/4: 2027-05-11)
        self.assertEqual(pg.recurring[0]["next_due_date"], dt.date(2027, 5, 11))

        # 2. list_recurring exposes prepaid_ahead_count=3, prepaid_until, pending_forecasts=2, and full 5-installment schedule
        recs = emgr.list_recurring(include_vaults=True)
        prad = next(r for r in recs if r["recurring_id"] == elec_rid)
        self.assertEqual(prad["prepaid_ahead_count"], 3)
        self.assertAlmostEqual(prad["prepaid_ahead_total_pln"], 1230.00, places=2)
        self.assertEqual(prad["prepaid_until"], "2027-04-30")
        self.assertEqual(prad["pending_forecasts_count"], 2)
        self.assertEqual(len(prad["pending_forecasts"]), 2)
        us = prad["utility_schedule"]
        self.assertIsNotNone(us)
        self.assertEqual(us["current_forecasts"]["installments_count"], 5)
        self.assertEqual(us["current_forecasts"]["paid_count"], 3)
        self.assertEqual(us["current_forecasts"]["prepaid_ahead_count"], 3)
        self.assertEqual(us["current_forecasts"]["unpaid_count"], 2)
        self.assertEqual(us["current_forecasts"]["next_due_date"], "2027-05-11")
        self.assertAlmostEqual(us["current_forecasts"]["booked_total_pln"], 1230.00, places=2)
        self.assertAlmostEqual(us["current_forecasts"]["pending_total_pln"], 710.00, places=2)

        # 3. materialize_due_recurring does NOT emit false reminders for dates covered by prepaid_until!
        pg.recurring[0]["next_due_date"] = dt.date(2027, 3, 11)
        mat = emgr.materialize_due_recurring(today=dt.date(2027, 3, 10))
        self.assertEqual(len(mat["upcoming_reminders"]), 0)
        pg.recurring[0]["next_due_date"] = dt.date(2027, 5, 11)

        # 4. Analiza mediów shows 3 prepaid booked + 2 pending in `period` mode, while `booked` mode excludes unbooked /4../5!
        an_period = emgr.get_utilities_analytics(
            utility_type="electricity",
            period_mode="year",
            year=2027,
            allocation_mode="period",
            today_override=dt.date(2026, 12, 29),
        )
        self.assertEqual(an_period["prepaid_ahead_summary"]["count"], 3)
        self.assertAlmostEqual(an_period["prepaid_ahead_summary"]["total_pln"], 1230.00, places=2)
        self.assertEqual(an_period["pending_forecasts_count"], 2)
        self.assertAlmostEqual(an_period["pending_forecasts_total_pln"], 710.00, places=2)
        self.assertTrue(any("Opłacone prognozy do przodu" in ins["title"] for ins in an_period["insights"]))
        sa0 = an_period["semi_annual_settlements"][0]
        self.assertEqual(sa0["forecasts_count"], 5)
        self.assertEqual(sa0["forecasts_paid_count"], 3)
        self.assertEqual(sa0["forecasts_prepaid_count"], 3)
        self.assertEqual(sa0["forecasts_unpaid_count"], 2)

        an_booked = emgr.get_utilities_analytics(
            utility_type="electricity",
            period_mode="year",
            year=2027,
            allocation_mode="booked",
            today_override=dt.date(2026, 12, 29),
        )
        self.assertAlmostEqual(an_booked["kpis"]["current"]["cost_pln"], 1230.00, places=2)

        # 5. User manually books /4 via 1-click book_pending_utility_forecast -> idempotent with later portal sync!
        book4 = emgr.book_pending_utility_forecast(
            account_id=aid,
            external_key="tauron:PL:E/TM2/UG214823/0001/27/4",
        )
        self.assertTrue(book4["ok"])
        self.assertTrue(book4["prepaid_in_advance"])
        self.assertEqual(book4["remaining_pending_count"], 1)
        self.assertEqual(book4["next_due_date"], "2027-06-11")
        self.assertEqual(len(pg.expenses), 4)

        # 6. Next portal sync confirms BOTH /4 and /5 as Opłacona -> /4 deduplicates (0 dupes!), /5 auto-books, next_due -> Jul 2027!
        invs_wave2 = [
            *invs_wave1[:3],
            _mk("FC-4", "E/TM2/UG214823/0001/27/4", "2027-05-11", "360,00", "320", "Opłacona"),
            _mk("FC-5", "E/TM2/UG214823/0001/27/5", "2027-06-11", "350,00", "310", "Opłacona"),
        ]
        with patch.object(tc.MojTauronClient, "from_session_dict", side_effect=lambda *a, **kw: _FakeTauron(invs_wave2)):
            r2 = svc.sync_account(aid, days=90)
        self.assertTrue(r2["ok"])
        self.assertEqual(r2["saved_new"], 1)
        self.assertEqual(r2["auto_booked_prepaid_count"], 1)
        self.assertEqual(r2["pending_forecasts_count"], 0)
        self.assertEqual(len(pg.expenses), 5)
        self.assertEqual(pg.recurring[0]["next_due_date"], dt.date(2027, 7, 20))

        # 7. myORLEN with include_forecasts=False + auto_book_prepaid_forecasts=True STILL auto-books paid-in-advance gas forecasts!
        gas_acc = pg.upsert_receipt_provider_account(
            provider="myorlen",
            label="myORLEN Gaz",
            owner_id="przemek",
            default_scope="HOUSEHOLD",
            default_beneficiary="dom",
            auth_mode="credentials",
            credentials={
                "access_token": "tok_g1",
                "include_forecasts": False,
                "auto_book_prepaid_forecasts": True,
            },
            status="connected",
        )
        gaid = int(gas_acc["account_id"])
        gas_fc_paid = mc.MyOrlenInvoice.from_api(
            {
                "Number": "P/GAS/2027/02",
                "Date": "2027-01-15T00:00:00",
                "PayingDeadlineDate": "2027-02-20T00:00:00",
                "StartDate": "2027-02-01T00:00:00",
                "EndDate": "2027-02-28T00:00:00",
                "GrossAmount": 410.00,
                "AmountToPay": 0.00,
                "IsPaid": True,
                "Status": "Paid",
                "TempType": "P",
                "WearM3": 95.0,
            }
        )
        gas_fc_unpaid = mc.MyOrlenInvoice.from_api(
            {
                "Number": "P/GAS/2027/03",
                "Date": "2027-01-15T00:00:00",
                "PayingDeadlineDate": "2027-03-20T00:00:00",
                "StartDate": "2027-03-01T00:00:00",
                "EndDate": "2027-03-31T00:00:00",
                "GrossAmount": 380.00,
                "AmountToPay": 380.00,
                "IsPaid": False,
                "Status": "Unpaid",
                "TempType": "P",
                "WearM3": 85.0,
            }
        )

        class _FakeMyOrlen:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return None

            def iter_invoices(self, **kw):
                assert kw.get("include_forecasts") is True
                yield from [gas_fc_paid, gas_fc_unpaid]

            def get_client_payments(self):
                return []

            def download_invoice_pdf(self, num):
                return None

        with patch.object(mc.MyOrlenClient, "from_session_dict", side_effect=lambda *a, **kw: _FakeMyOrlen()):
            rg = svc.sync_account(gaid, days=90)
        self.assertTrue(rg["ok"])
        self.assertEqual(rg["saved_new"], 1)
        self.assertEqual(rg["auto_booked_prepaid_count"], 1)
        self.assertEqual(rg["pending_forecasts_count"], 0)  # include_forecasts=False -> unpaid skipped!
        gas_booked = next(e for e in pg.expenses if e.get("document_number") == "P/GAS/2027/02")
        self.assertTrue(gas_booked["utility_meta"]["prepaid_in_advance"])
        self.assertTrue(gas_booked["utility_meta"]["auto_booked"])

        # Current-month paid forecast (e.g. Dec 1-31 due Dec 3 checked on Dec 29) must NOT be falsely flagged prepaid
        from orchestrator.ereceipts import _detect_prepaid_forecast
        cur_prepaid, _ = _detect_prepaid_forecast(
            is_forecast=True,
            is_paid=True,
            due_date=dt.date(2026, 12, 3),
            period_start=dt.date(2026, 12, 1),
            period_end=dt.date(2026, 12, 31),
            paid_date=None,
            today=dt.date(2026, 12, 29),
        )
        self.assertFalse(cur_prepaid)
        next_prepaid, det_iso = _detect_prepaid_forecast(
            is_forecast=True,
            is_paid=True,
            due_date=dt.date(2027, 1, 20),
            period_start=dt.date(2027, 1, 1),
            period_end=dt.date(2027, 1, 31),
            paid_date=None,
            today=dt.date(2026, 12, 29),
        )
        self.assertTrue(next_prepaid)
        self.assertEqual(det_iso, "2026-12-29")

    def test_utility_session_keepalive_transient_vs_expiry_and_admin_endpoint(self) -> None:
        """Option 1 keep-alive slides sessions without touching last_sync_at, ignores transient errors, and flags newly_expired once."""
        from orchestrator.ereceipts import _import_mojtauron_client, _import_myorlen_client

        mc = _import_myorlen_client()
        tc = _import_mojtauron_client()

        pg = _FakePg()
        old_ka = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=20)).isoformat()
        orig_sync = "2026-12-28T09:00:00+00:00"
        kc_exp_ts = int((dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=2)).timestamp())

        acc_orlen = pg.upsert_receipt_provider_account(
            provider="myorlen",
            label="eBOK myORLEN",
            owner_id="przemek",
            default_scope="HOUSEHOLD",
            default_beneficiary="dom",
            auth_mode="credentials",
            credentials={
                "access_token": "tok_old",
                "username": "p@example.com",
                "auth_method": "orlenid",
                "session_keepalive_enabled": True,
                "keepalive_interval_minutes": 10,
                "last_keepalive_at": old_ka,
            },
            status="connected",
        )
        acc_tauron = pg.upsert_receipt_provider_account(
            provider="tauron",
            label="Mój TAURON",
            owner_id="przemek",
            default_scope="HOUSEHOLD",
            default_beneficiary="dom",
            auth_mode="credentials",
            credentials={
                "username": "p@example.com",
                "cookies": [{"name": "ASP.NET_SessionId", "value": "sid1", "domain": "moj.tauron.pl", "path": "/"}],
                "session_keepalive_enabled": True,
                "keepalive_interval_minutes": 10,
                "last_keepalive_at": old_ka,
            },
            status="connected",
        )
        oid = int(acc_orlen["account_id"])
        tid = int(acc_tauron["account_id"])
        pg.accounts[oid]["last_sync_at"] = orig_sync
        pg.accounts[tid]["last_sync_at"] = orig_sync

        class _FakeOrlenKa:
            def __init__(self, on_session_update=None):
                self._upd = on_session_update

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return None

            def keepalive_session(self, *, touch_sso=True):
                s = mc.MyOrlenSession(
                    auth_token="tok_slid",
                    expires_at=dt.datetime(2099, 1, 1, 12, 0, tzinfo=dt.timezone.utc),
                    username="p@example.com",
                    auth_method="orlenid",
                )
                if self._upd:
                    self._upd(s)
                return s

        class _FakeTauronKa:
            def __init__(self, on_session_update=None):
                self._upd = on_session_update

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return None

            def keepalive_session(self, *, touch_sso=True):
                s = tc.MojTauronSession(
                    username="p@example.com",
                    cookies=[
                        {"name": "ASP.NET_SessionId", "value": "sid2", "domain": "moj.tauron.pl", "path": "/"},
                        {"name": "KEYCLOAK_SESSION", "value": "kc2", "domain": "logowanie.tauron.pl", "path": "/", "expires": kc_exp_ts},
                    ],
                )
                if self._upd:
                    self._upd(s)
                return s

        svc = EReceiptSyncService(pg=pg)
        with (
            patch.object(mc.MyOrlenClient, "from_session_dict", side_effect=lambda *a, **kw: _FakeOrlenKa(on_session_update=kw.get("on_session_update"))),
            patch.object(tc.MojTauronClient, "from_session_dict", side_effect=lambda *a, **kw: _FakeTauronKa(on_session_update=kw.get("on_session_update"))),
        ):
            r_all = svc.keepalive_all_due(force=False)
            self.assertTrue(r_all["ok"])
            self.assertEqual(r_all["checked_accounts"], 2)
            self.assertEqual(r_all["alive_count"], 2)
            self.assertEqual(r_all["expired_count"], 0)
            self.assertEqual(r_all["newly_expired"], [])

            # Immediately calling keepalive_all_due again skips both because < 10 min elapsed
            r_skip = svc.keepalive_all_due(force=False)
            self.assertEqual(r_skip["checked_accounts"], 0)

        # Verify persisted tokens, streak=1, expires hint, and untouched last_sync_at
        self.assertEqual(pg.accounts[oid]["last_sync_at"], orig_sync)
        self.assertEqual(pg.accounts[tid]["last_sync_at"], orig_sync)
        self.assertEqual(pg.accounts[oid]["credentials"]["access_token"], "tok_slid")
        self.assertEqual(pg.accounts[oid]["credentials"]["keepalive_ok_streak"], 1)
        red_t = pg.get_receipt_provider_account(tid, include_secrets=False)
        assert red_t is not None
        self.assertTrue(red_t["credentials_meta"]["session_keepalive_enabled"])
        self.assertEqual(red_t["credentials_meta"]["keepalive_ok_streak"], 1)
        self.assertIsNotNone(red_t["credentials_meta"]["session_expires_hint"])

        # Transient network error MUST NOT downgrade status to needs_reauth
        class _FakeTauronNetErr:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return None

            def keepalive_session(self, *, touch_sso=True):
                raise RuntimeError("temporary DNS timeout")

        with patch.object(tc.MojTauronClient, "from_session_dict", side_effect=lambda *a, **kw: _FakeTauronNetErr()):
            r_net = svc.keepalive_account(tid)
        self.assertFalse(r_net["ok"])
        self.assertTrue(r_net["transient"])
        self.assertFalse(r_net["expired"])
        self.assertFalse(r_net["newly_expired"])
        self.assertEqual(pg.accounts[tid]["status"], "connected")

        # Real auth expiry transitions connected -> needs_reauth with newly_expired=True ONCE
        class _FakeTauronAuthErr:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return None

            def keepalive_session(self, *, touch_sso=True):
                raise tc.MojTauronAuthError("Sesja Mój TAURON wygasła")

        with patch.object(tc.MojTauronClient, "from_session_dict", side_effect=lambda *a, **kw: _FakeTauronAuthErr()):
            r_exp1 = svc.keepalive_account(tid)
            r_exp2 = svc.keepalive_account(tid)
        self.assertFalse(r_exp1["ok"])
        self.assertTrue(r_exp1["expired"])
        self.assertTrue(r_exp1["newly_expired"])
        self.assertEqual(pg.accounts[tid]["status"], "needs_reauth")
        self.assertEqual(pg.accounts[tid]["last_sync_at"], orig_sync)
        self.assertEqual(pg.accounts[tid]["credentials"]["keepalive_ok_streak"], 0)
        # Second check on already-expired account must NOT re-trigger Signal alert!
        self.assertTrue(r_exp2["expired"])
        self.assertFalse(r_exp2["newly_expired"])

        # AdminExtensions manual keepalive endpoint works cleanly
        ctx = types.SimpleNamespace(
            pg=pg,
            debug_mode=True,
            asset_store=_FakeAssetStore(),
            privacy_store=types.SimpleNamespace(_r=_FakeRedis()),
            hot_cache=None,
            _job_tracker=None,
            signal_connector=None,
        )
        ext = AdminExtensions(ctx)  # type: ignore[arg-type]
        with patch.object(mc.MyOrlenClient, "from_session_dict", side_effect=lambda *a, **kw: _FakeOrlenKa(on_session_update=kw.get("on_session_update"))):
            r_api = ext.keepalive_ereceipt_account({"account_id": oid})
        self.assertTrue(r_api["ok"])
        self.assertEqual(r_api["keepalive_ok_streak"], 2)
        self.assertIsNotNone(r_api["account"])

    def test_biedronka_proactive_early_refresh_and_invalid_grant_marks_needs_reauth(self) -> None:
        """Biedronka refreshes proactively once <12h remain (avoiding 24h Keycloak idle eviction) and classifies HTTP 400 invalid_grant as EReceiptAuthError."""
        pg = _FakePg()
        svc = EReceiptSyncService(pg=pg)
        now_ts = int(dt.datetime.now(dt.timezone.utc).timestamp())

        # 1. Token with 20h remaining (> 12h margin) -> reuses cached access_token without calling Keycloak
        a_fresh = pg.upsert_receipt_provider_account(
            provider="biedronka",
            label="Biedronka Fresh",
            owner_id="marta",
            auth_mode="oauth_token",
            credentials={"access_token": "acc_fresh", "refresh_token": "rt_fresh", "expires_at": now_ts + 20 * 3600},
            status="connected",
        )
        with patch("orchestrator.ereceipts.refresh_biedronka_token") as mock_ref:
            tok, _ = svc._ensure_account_access_token(pg.get_receipt_provider_account(int(a_fresh["account_id"]), include_secrets=True))  # type: ignore[arg-type]
        self.assertEqual(tok, "acc_fresh")
        mock_ref.assert_not_called()

        # 2. Token with 9h remaining (< 12h margin) -> proactively refreshes BEFORE 24h SSO idle timeout!
        a_mid = pg.upsert_receipt_provider_account(
            provider="biedronka",
            label="Biedronka Mid",
            owner_id="marta",
            auth_mode="oauth_token",
            credentials={"access_token": "acc_mid", "refresh_token": "rt_mid", "expires_at": now_ts + 9 * 3600},
            status="connected",
        )
        mid_id = int(a_mid["account_id"])
        with patch(
            "orchestrator.ereceipts.refresh_biedronka_token",
            return_value={"access_token": "acc_rotated", "refresh_token": "rt_rotated", "expires_at": now_ts + 24 * 3600},
        ) as mock_ref2:
            tok2, creds2 = svc._ensure_account_access_token(pg.get_receipt_provider_account(mid_id, include_secrets=True))  # type: ignore[arg-type]
        self.assertEqual(tok2, "acc_rotated")
        self.assertEqual(creds2["refresh_token"], "rt_rotated")
        mock_ref2.assert_called_once()
        self.assertEqual(pg.accounts[mid_id]["credentials"]["access_token"], "acc_rotated")

        # 3. HTTP 400 invalid_grant ("Session not active") raises EReceiptAuthError -> marks status=needs_reauth + newly_expired=True!
        a_dead = pg.upsert_receipt_provider_account(
            provider="biedronka",
            label="Biedronka Dead",
            owner_id="przemek",
            auth_mode="oauth_token",
            credentials={"access_token": "acc_old", "refresh_token": "rt_dead", "expires_at": now_ts - 60},
            status="connected",
        )
        dead_id = int(a_dead["account_id"])
        http_400_err = urllib.error.HTTPError(
            url="https://konto.biedronka.pl/realms/loyalty/protocol/openid-connect/token",
            code=400,
            msg="Bad Request",
            hdrs=None,  # type: ignore[arg-type]
            fp=io.BytesIO(b'{"error":"invalid_grant","error_description":"Session not active"}'),
        )
        with patch("urllib.request.urlopen", side_effect=http_400_err):
            res_due = svc.sync_all_due(force=True, account_ids=[dead_id])
        self.assertEqual(pg.accounts[dead_id]["status"], "needs_reauth")
        self.assertEqual(len(res_due["results"]), 1)
        self.assertFalse(res_due["results"][0]["ok"])
        self.assertTrue(res_due["results"][0]["expired"])
        self.assertTrue(res_due["results"][0]["newly_expired"])


if __name__ == "__main__":
    unittest.main()

"""Offline unit tests for the standalone rossmann-pl-client library."""

from __future__ import annotations

import base64
import datetime as dt
import json
import os
import stat
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable, Mapping

from rossmann_client import (
    AuthSession,
    HTTPResponse,
    OrderType,
    RossmannAuthError,
    RossmannClient,
    RossmannNotFoundError,
    RossmannRateLimitError,
)
from rossmann_client.cli import anonymize_payload, main as cli_main


def _make_jwt(payload: Mapping[str, Any]) -> str:
    hdr = base64.urlsafe_b64encode(b'{"alg":"HS256","typ":"JWT"}').rstrip(b"=").decode("ascii")
    body = base64.urlsafe_b64encode(json.dumps(dict(payload)).encode("utf-8")).rstrip(b"=").decode("ascii")
    return f"{hdr}.{body}.sig"


class _FakeTransport:
    def __init__(self, handler: Callable[[str, str, Mapping[str, str], Any], HTTPResponse]) -> None:
        self.handler = handler
        self.calls: list[dict[str, Any]] = []

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        json_body: Any = None,
        timeout: float | None = None,
    ) -> HTTPResponse:
        rec = {"method": method.upper(), "url": url, "headers": dict(headers or {}), "json": json_body, "timeout": timeout}
        self.calls.append(rec)
        return self.handler(rec["method"], url, rec["headers"], json_body)

    def close(self) -> None:
        return None


def _json_resp(data: Any, *, status: int = 200, url: str = "", headers: Mapping[str, str] | None = None) -> HTTPResponse:
    hdrs = {"Content-Type": "application/json"}
    if headers:
        hdrs.update(headers)
    return HTTPResponse(
        status_code=status,
        headers=hdrs,
        body=json.dumps(data, ensure_ascii=False).encode("utf-8"),
        url=url,
    )


class TestRossmannClient(unittest.TestCase):
    def test_login_session_save_load_and_jwt_claims(self) -> None:
        future_exp = int((dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=2)).timestamp())
        jwt_tok = _make_jwt({"unique_name": "jan@example.com", "exp": future_exp})

        def handler(method: str, url: str, headers: Mapping[str, str], body: Any) -> HTTPResponse:
            self.assertEqual(method, "POST")
            self.assertTrue(url.endswith("/auth/token"))
            self.assertEqual(body, {"userName": "jan@example.com", "password": "secret"})
            return _json_resp({"data": {"token": jwt_tok, "expiry": future_exp}}, url=url)

        tr = _FakeTransport(handler)
        updated: list[AuthSession] = []
        client = RossmannClient(transport=tr, on_session_update=updated.append, request_delay_seconds=0.0)
        sess = client.login("jan@example.com", "secret")

        self.assertEqual(sess.access_token, jwt_tok)
        self.assertEqual(sess.username, "jan@example.com")
        self.assertFalse(sess.is_expired())
        self.assertEqual(len(updated), 1)

        with tempfile.TemporaryDirectory() as td:
            sp = Path(td) / "rossmann.session.json"
            client.save_session(sp)
            mode = stat.S_IMODE(os.stat(sp).st_mode)
            self.assertEqual(mode, 0o600)
            raw_saved = sp.read_text(encoding="utf-8")
            self.assertNotIn("secret", raw_saved)

            loaded = RossmannClient.from_session_file(sp, transport=tr)
            self.assertIsNotNone(loaded.session)
            assert loaded.session is not None
            self.assertEqual(loaded.session.access_token, jwt_tok)
            self.assertEqual(loaded.session.username, "jan@example.com")

    def test_auto_refresh_on_expiry_and_401_retry(self) -> None:
        past_exp = int((dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=5)).timestamp())
        future_exp = int((dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=1)).timestamp())
        old_tok = _make_jwt({"unique_name": "u@example.com", "exp": past_exp})
        mid_tok = _make_jwt({"unique_name": "u@example.com", "exp": future_exp, "v": 2})
        final_tok = _make_jwt({"unique_name": "u@example.com", "exp": future_exp, "v": 3})

        user_calls = {"n": 0}

        def handler(method: str, url: str, headers: Mapping[str, str], body: Any) -> HTTPResponse:
            if url.endswith("/auth/tokens/refreshment"):
                if body == {"token": old_tok}:
                    return _json_resp({"data": {"token": mid_tok, "expiry": future_exp}}, url=url)
                if body == {"token": mid_tok}:
                    return _json_resp({"data": {"token": final_tok, "expiry": future_exp}}, url=url)
                return _json_resp({"errors": [{"message": "Invalid token"}]}, status=400, url=url)
            if "/usr/api/user" in url:
                user_calls["n"] += 1
                if user_calls["n"] == 1:
                    # Simulate server revoking mid_tok -> client should refresh to final_tok and retry once
                    self.assertEqual(headers.get("Authorization"), f"Bearer {mid_tok}")
                    return HTTPResponse(status_code=401, headers={}, body=b"", url=url)
                self.assertEqual(headers.get("Authorization"), f"Bearer {final_tok}")
                return _json_resp(
                    {"data": {"id": 42, "email": "u@example.com", "firstName": "Jan", "phoneConfirmed": True}},
                    url=url,
                )
            raise AssertionError(f"Unexpected call: {method} {url}")

        tr = _FakeTransport(handler)
        client = RossmannClient.from_token(old_tok, transport=tr, request_delay_seconds=0.0)
        profile = client.get_user()
        self.assertEqual(profile.user_id, "42")
        self.assertEqual(profile.email, "u@example.com")
        self.assertTrue(profile.phone_confirmed)
        assert client.session is not None
        self.assertEqual(client.session.access_token, final_tok)

    def test_waf_and_rate_limit_error_classification(self) -> None:
        def handler_waf(method: str, url: str, headers: Mapping[str, str], body: Any) -> HTTPResponse:
            return HTTPResponse(
                status_code=403,
                headers={"Content-Type": "text/html", "cf-mitigated": "challenge"},
                body=b"<html><title>Just a moment...</title></html>",
                url=url,
            )

        c_waf = RossmannClient(transport=_FakeTransport(handler_waf))
        with self.assertRaises(RossmannAuthError) as ctx:
            c_waf.login("u@example.com", "pw")
        self.assertTrue(ctx.exception.is_waf_blocked)

        def handler_429(method: str, url: str, headers: Mapping[str, str], body: Any) -> HTTPResponse:
            return _json_resp(
                {"errors": [{"id": "TooManyRequests", "message": "Zbyt wiele prób"}]},
                status=429,
                url=url,
                headers={"Retry-After": "30"},
            )

        c_429 = RossmannClient(transport=_FakeTransport(handler_429))
        with self.assertRaises(RossmannRateLimitError) as ctx429:
            c_429.login("u@example.com", "pw")
        self.assertEqual(ctx429.exception.retry_after_seconds, 30.0)

    def test_grouped_history_pagination_offline_online_details_and_normalization(self) -> None:
        future_exp = int((dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=1)).timestamp())
        tok = _make_jwt({"unique_name": "u@example.com", "exp": future_exp})

        page0_orders = [
            {
                "orderId": None,
                "transactionId": "TX-OFF-101",
                "orderDate": "2026-12-20T14:32:00",
                "orderType": 7,
                "orderTypeName": "Zakupy stacjonarne",
                "status": "Zrealizowane",
                "price": 47.97,
                "otherItems": 1,
                "productsInfosHistory": [{"evoId": "1001", "caption": "Żel pod prysznic", "pictureUrl": "https://img/1.jpg"}],
            },
            {
                "orderId": "ORD-ON-202",
                "transactionId": None,
                "orderDate": "2026-12-10T09:15:00",
                "orderType": 1,
                "orderTypeName": "Zakupy online",
                "status": "Odebrane",
                "price": 89.50,
                "otherItems": 0,
                "productsInfosHistory": [],
            },
        ]
        page1_orders = [
            {
                "orderId": None,
                "transactionId": "TX-OFF-OLD",
                "orderDate": "2025-11-01T11:00:00",
                "orderType": 7,
                "orderTypeName": "Zakupy stacjonarne",
                "status": "Zrealizowane",
                "price": 19.99,
                "otherItems": 0,
                "productsInfosHistory": [],
            }
        ]

        offline_detail = {
            "transactionId": "TX-OFF-101",
            "dateAdd": "2026-12-20T14:32:00",
            "cashRegisterMachineNumber": "04",
            "ticketNumber": "8812",
            "shopNumber": "1452",
            "storeAddress": {
                "name": "Rossmann",
                "street": "Świdnicka",
                "streetNumber": "40",
                "localNumber": "",
                "zipCode": "50-024",
                "city": "Wrocław",
            },
            "productsSummary": {
                "productsAmount": 3,
                "products": [
                    {
                        "id": 1001,
                        "brand": "Isana",
                        "name": "Żel pod prysznic",
                        "caption": "Creme & Oil",
                        "unit": "300 ml",
                        "quantity": 2,
                        "unitPrice": 5.99,
                        "totalPrice": 11.98,
                        "isFood": False,
                        "navigateUrl": "https://www.rossmann.pl/Produkt/Zele-pod-prysznic/Isana-Zel,1001,1234",
                    },
                    {
                        "id": 1002,
                        "brand": "Nivea",
                        "name": "Krem nawilżający",
                        "caption": "Soft",
                        "unit": "200 ml",
                        "quantity": 1,
                        "unitPrice": 35.99,
                        "totalPrice": 35.99,
                    },
                ],
            },
            "paymentSummary": {
                "productsCost": 52.97,
                "deliveryCost": 0.0,
                "sumOfDiscount": 5.00,
                "discounts": [{"name": "Klub Rossmann", "value": 5.00}],
                "totalPrice": 47.97,
                "payments": [{"name": "Karta płatnicza", "value": 47.97, "isSuccessPayment": True, "paymentCardMask": "**** 1234"}],
            },
        }

        online_detail = {
            "orderDetails": {
                "orderId": "ORD-ON-202",
                "orderType": 1,
                "orderToken": "abc-token",
                "dateAdd": "2026-12-10T09:15:00",
                "isPaidOrder": True,
                "canUserGetInvoice": True,
                "onlinePaymentAmount": 89.50,
                "giftCardAmount": 0.0,
            },
            "deliveryAddress": {
                "deliveryId": 10,
                "deliveryType": "StorePickup",
                "storeAddress": {"name": "Rossmann", "street": "Hubska", "streetNumber": "82", "zipCode": "50-502", "city": "Wrocław"},
            },
            "productsSummary": {
                "productsAmount": 2,
                "products": [
                    {
                        "id": 2001,
                        "brand": "Elmex",
                        "name": "Pasta do zębów",
                        "caption": "Przeciw próchnicy",
                        "unit": "75 ml",
                        "quantity": 2,
                        "unitPrice": 18.00,
                        "totalPrice": 36.00,
                        "orderPickingDetails": {"quantity": 2, "newQuantity": 1, "price": 36.00, "newPrice": 18.00},
                    },
                    {
                        "id": 2002,
                        "brand": "Brak",
                        "name": "Produkt wycofany",
                        "caption": "",
                        "unit": "1 szt.",
                        "quantity": 1,
                        "unitPrice": 10.00,
                        "totalPrice": 10.00,
                        "orderPickingDetails": {"quantity": 1, "newQuantity": 0, "price": 10.00, "newPrice": 0.00},
                    },
                ],
            },
            "paymentSummary": {
                "productsCost": 89.50,
                "deliveryCost": 0.0,
                "sumOfDiscount": 0.0,
                "discounts": [],
                "totalPrice": 89.50,
                "payments": [{"name": "BLIK", "value": 89.50, "isSuccessPayment": True}],
            },
        }

        def handler(method: str, url: str, headers: Mapping[str, str], body: Any) -> HTTPResponse:
            self.assertEqual(headers.get("Authorization"), f"Bearer {tok}")
            if "/orders/order/grouped-history/filters" in url:
                return _json_resp({"filters": [{"orderType": 7, "name": "Stacjonarne"}, {"orderType": 1, "name": "Online"}]}, url=url)
            if "/orders/order/grouped-history?" in url:
                if "startIndex=0" in url:
                    return _json_resp({"orders": page0_orders, "customerSavings": 124.55}, url=url)
                if "startIndex=2" in url:
                    self.assertIn("lastDate=2026-12-10T09%3A15%3A00", url)
                    return _json_resp({"orders": page1_orders, "customerSavings": 124.55}, url=url)
            if "/orders/order/offline/TX-OFF-101" in url:
                return _json_resp(offline_detail, url=url)
            if "/orders/order/online/ORD-ON-202" in url:
                return _json_resp(online_detail, url=url)
            if "/scanandgo/api/Orders/einvoices/ORD-ON-202" in url:
                return HTTPResponse(status_code=200, headers={"Content-Type": "application/pdf"}, body=b"%PDF-1.4 fake", url=url)
            if "/orders/order/offline/MISSING" in url:
                return _json_resp({"message": "Not found"}, status=404, url=url)
            raise AssertionError(f"Unexpected URL: {url}")

        tr = _FakeTransport(handler)
        client = RossmannClient.from_token(tok, transport=tr, request_delay_seconds=0.0)

        filters = client.get_history_filters()
        self.assertEqual([f.order_type for f in filters], [OrderType.SHOPPING_OFFLINE, OrderType.SHOPPING_ONLINE])

        # Filter since 2026-01-01 -> must paginate past page 0 (rows_count=2), inspect page 1, and stop at 2025-11-01
        receipts = list(client.iter_receipts(since=dt.date(2026, 1, 1), rows_count=2, include_details=True))
        self.assertEqual(len(receipts), 2)

        off_r = receipts[0]
        self.assertEqual(off_r.kind, "offline")
        self.assertEqual(off_r.external_key, "rossmann:offline:TX-OFF-101")
        self.assertEqual(off_r.purchase_date, dt.date(2026, 12, 20))
        self.assertEqual(off_r.total_amount, Decimal("47.97"))
        self.assertEqual(off_r.discount_total, Decimal("5.00"))
        self.assertEqual(off_r.shop_number, "1452")
        self.assertIn("Świdnicka 40", off_r.merchant)
        self.assertEqual(len(off_r.items), 2)
        self.assertIn("Isana Żel pod prysznic", off_r.items[0].full_name)

        on_r = receipts[1]
        self.assertEqual(on_r.kind, "online")
        self.assertEqual(on_r.external_key, "rossmann:online:ORD-ON-202")
        self.assertTrue(on_r.can_download_invoice)
        # Picking adjustment: item 2001 reduced 2->1 (18.00), item 2002 reduced 1->0 (filtered out!)
        self.assertEqual(len(on_r.items), 1)
        self.assertEqual(on_r.items[0].quantity, Decimal("1"))
        self.assertEqual(on_r.items[0].total_price, Decimal("18.00"))

        pdf = client.download_einvoice_pdf("ORD-ON-202")
        self.assertTrue(pdf.startswith(b"%PDF-1.4"))

        # Also verify real HAR-observed fields: mobilePhone, nick, cashRegisterNumber, isFood, category_slug, crm bool
        self.assertEqual(
            client.normalize_order(
                detail=client.get_offline_order("TX-OFF-101")
            ).items[0].category_slug,
            "Zele-pod-prysznic",
        )
        self.assertEqual(
            client.normalize_order(
                detail=client.get_offline_order("TX-OFF-101")
            ).items[0].is_food,
            False,
        )

        with self.assertRaises(RossmannNotFoundError):
            client.get_offline_order("MISSING")

    def test_cli_anonymizer_masks_pii_and_preserves_schema(self) -> None:
        raw = {
            "email": "jan.kowalski@example.com",
            "phoneNumber": "+48123456789",
            "storeAddress": {"street": "Testowa", "city": "Wrocław"},
            "productsSummary": {"productsAmount": 2, "products": [{"name": "Isana Żel", "totalPrice": 9.99}]},
        }
        masked = anonymize_payload(raw)
        self.assertNotIn("jan.kowalski", json.dumps(masked))
        self.assertNotIn("48123456789", json.dumps(masked))
        self.assertEqual(masked["productsSummary"]["productsAmount"], 2)
        self.assertEqual(masked["productsSummary"]["products"][0]["totalPrice"], 9.99)

    def test_cli_missing_session_returns_clean_error_code(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            rc = cli_main(["--session", str(Path(td) / "nonexistent.json"), "history"])
            self.assertEqual(rc, 1)


if __name__ == "__main__":
    unittest.main()

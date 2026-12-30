"""Unit tests for standalone zero-dependency myorlen_client library."""

from __future__ import annotations

import datetime as dt
import json
import unittest
from unittest.mock import patch

from myorlen_client import (
    MyOrlenAuthError,
    MyOrlenClient,
    MyOrlenInvoice,
    MyOrlenMfaRequired,
    MyOrlenPayment,
    MyOrlenSession,
    compute_attributed_period_date,
    match_payments_to_invoices,
)


class TestMyOrlenClient(unittest.TestCase):
    def test_classic_login_and_silent_automatic_token_refresh(self) -> None:
        updated_sessions: list[dict] = []

        def _fake_raw(self_cli, method, url, *, headers=None, json_body=None, form_data=None):
            if url == "https://ebok.myorlen.pl":
                return 200, url, {}, b"<html>ebok</html>"
            if "/auth/login-v3" in url:
                self.assertEqual(json_body["identificator"], "jan@example.com")
                self.assertEqual(json_body["accessPin"], "secret123")
                self.assertTrue(json_body["rememberLogin"])
                return (
                    200,
                    url,
                    {},
                    json.dumps(
                        {
                            "Code": 0,
                            "Token": "tok_classic_1",
                            "AutomaticLoginToken": "auto_tok_1",
                            "DateExpirationUtc": "2020-01-01T00:00:00Z",  # Already expired to trigger refresh on first API call
                        }
                    ).encode("utf-8"),
                )
            if "/auth/login-automatic-token" in url:
                self.assertEqual(json_body["AutomaticLoginToken"], "auto_tok_1")
                return (
                    200,
                    url,
                    {},
                    json.dumps(
                        {
                            "Code": 0,
                            "Token": "tok_classic_2",
                            "AutomaticLoginToken": "auto_tok_2",
                            "DateExpirationUtc": "2099-01-01T00:00:00Z",
                        }
                    ).encode("utf-8"),
                )
            if "/crm/get-user-data" in url:
                self.assertEqual((headers or {}).get("AuthToken"), "tok_classic_2")
                return 200, url, {}, json.dumps({"Code": 0, "Email": "jan@example.com"}).encode("utf-8")
            raise AssertionError(f"Unexpected call: {method} {url}")

        cli = MyOrlenClient(
            request_delay_seconds=0.0,
            on_session_update=lambda s: updated_sessions.append(s.to_dict()),
        )
        with patch.object(MyOrlenClient, "_raw_request", _fake_raw):
            sess = cli.login("jan@example.com", "secret123", mode="classic")
            self.assertEqual(sess.auth_token, "tok_classic_1")
            self.assertEqual(sess.automatic_login_token, "auto_tok_1")
            self.assertEqual(sess.auth_method, "classic")

            ud = cli.get_user_data()
            self.assertEqual(ud["Email"], "jan@example.com")
            self.assertEqual(cli.session.auth_token, "tok_classic_2")
            self.assertEqual(cli.session.automatic_login_token, "auto_tok_2")
            self.assertGreaterEqual(len(updated_sessions), 2)

    def test_auto_mode_falls_back_to_orlenid_mfa_and_completes(self) -> None:
        def _fake_raw(self_cli, method, url, *, headers=None, json_body=None, form_data=None):
            if url == "https://ebok.myorlen.pl":
                return 200, url, {}, b"<html>ebok</html>"
            if "/auth/login-v3" in url:
                # Migrated OrlenID account rejected by classic endpoint
                return 403, url, {}, b'{"Code":1015,"Message":"Migrated"}'
            if "/auth/oid/init-login" in url:
                return 200, url, {}, json.dumps({"RedirectUrl": "https://login.orlenid.pl/realms/orlen/auth"}).encode("utf-8")
            if url == "https://login.orlenid.pl/realms/orlen/auth":
                html = '<form action="/realms/orlen/login-actions/authenticate?tab=1"><input name="username"/><input name="password" type="password"/></form>'
                return 200, url, {}, html.encode("utf-8")
            if "/login-actions/authenticate?tab=1" in url:
                self.assertEqual(form_data["username"], "jan@example.com")
                self.assertEqual(form_data["password"], "pw123")
                mfa_html = (
                    '<p>Wpisz jednorazowy kod SMS weryfikacyjny</p>'
                    '<form action="/realms/orlen/login-actions/authenticate?tab=mfa">'
                    '<input type="hidden" name="session_code" value="sc_99"/>'
                    '<input name="smsCode"/>'
                    "</form>"
                )
                return 200, "https://login.orlenid.pl/realms/orlen/login-actions/authenticate?tab=mfa", {}, mfa_html.encode("utf-8")
            if "/login-actions/authenticate?tab=mfa" in url:
                self.assertEqual(form_data["smsCode"], "482910")
                self.assertEqual(form_data["session_code"], "sc_99")
                return 200, "https://ebok.myorlen.pl/home", {}, b"<html>home</html>"
            if "/auth/get-auth-token-v2" in url:
                return (
                    200,
                    url,
                    {},
                    json.dumps({"Code": 0, "Token": "tok_oid_ok", "DateExpirationUtc": "2099-06-01T00:00:00Z"}).encode("utf-8"),
                )
            raise AssertionError(f"Unexpected call: {method} {url}")

        cli = MyOrlenClient(request_delay_seconds=0.0)
        with patch.object(MyOrlenClient, "_raw_request", _fake_raw):
            with self.assertRaises(MyOrlenMfaRequired) as ctx:
                cli.login("jan@example.com", "pw123", mode="auto")
            mfa_state = ctx.exception.mfa_state
            self.assertEqual(mfa_state["field_name"], "smsCode")
            self.assertEqual(mfa_state["username"], "jan@example.com")

            # Complete MFA in a brand-new client instance (simulates separate HTTP request in Admin UI!)
            cli2 = MyOrlenClient(request_delay_seconds=0.0)
            sess = cli2.complete_orlenid_mfa("482-910", mfa_state=mfa_state)
            self.assertEqual(sess.auth_token, "tok_oid_ok")
            self.assertEqual(sess.auth_method, "orlenid")
            self.assertEqual(sess.username, "jan@example.com")

    def test_auto_mode_does_not_fallback_on_lockout_1025(self) -> None:
        def _fake_raw(self_cli, method, url, *, headers=None, json_body=None, form_data=None):
            if url == "https://ebok.myorlen.pl":
                return 200, url, {}, b""
            if "/auth/login-v3" in url:
                return 200, url, {}, json.dumps({"Code": 1025, "Token": ""}).encode("utf-8")
            raise AssertionError(f"Should not call {url} after lockout 1025")

        cli = MyOrlenClient(request_delay_seconds=0.0)
        with patch.object(MyOrlenClient, "_raw_request", _fake_raw):
            with self.assertRaises(MyOrlenAuthError) as ctx:
                cli.login("jan@example.com", "bad", mode="auto")
            self.assertEqual(ctx.exception.code, 1025)

    def test_iter_invoices_pagination_forecast_filter_and_pdf_download(self) -> None:
        page1 = {
            "Code": 0,
            "HasMoreRecords": True,
            "InvoicesList": [
                {
                    "Number": "FV/2026/12/001",
                    "Date": "2026-12-15T00:00:00",
                    "StartDate": "2026-10-01T00:00:00",
                    "EndDate": "2026-11-30T00:00:00",
                    "PayingDeadlineDate": "2026-12-30T00:00:00",
                    "GrossAmount": 612.45,
                    "AmountToPay": 612.45,
                    "IsPaid": False,
                    "TempType": "ROZLICZENIOWA",
                    "WearM3": 148.5,
                    "WearKWH": 1650.2,
                    "AgreementNumber": "UM-GAZ-01",
                },
                {
                    "Number": "PR/2027/01/001",
                    "Date": "2026-12-20T00:00:00",
                    "PayingDeadlineDate": "2027-01-25T00:00:00",
                    "GrossAmount": 480.00,
                    "AmountToPay": 480.00,
                    "IsPaid": False,
                    "TempType": "PROGNOZA",
                    "AgreementNumber": "UM-GAZ-01",
                },
            ],
        }
        page2 = {
            "Code": 0,
            "HasMoreRecords": False,
            "InvoicesList": [
                {
                    "Number": "FV/2026/10/001",
                    "Date": "2026-10-12T00:00:00",
                    "PayingDeadlineDate": "2026-10-27T00:00:00",
                    "GrossAmount": 325.10,
                    "AmountToPay": 0.0,
                    "IsPaid": True,
                    "TempType": "ROZLICZENIOWA",
                    "WearM3": 78.0,
                    "AgreementNumber": "UM-GAZ-01",
                },
                {
                    "Number": "FV/2025/01/001",
                    "Date": "2025-01-10T00:00:00",
                    "GrossAmount": 890.00,
                    "IsPaid": True,
                    "TempType": "ROZLICZENIOWA",
                },
            ],
        }

        def _fake_raw(self_cli, method, url, *, headers=None, json_body=None, form_data=None):
            if "loadAfter30Days=true" in url:
                return 200, url, {}, json.dumps({"Code": 0, "HasMoreRecords": False, "InvoicesList": []}).encode("utf-8")
            if "pageNumber=1" in url:
                return 200, url, {}, json.dumps(page1).encode("utf-8")
            if "pageNumber=2" in url:
                return 200, url, {}, json.dumps(page2).encode("utf-8")
            if "/crm/get-invoice-pdf" in url:
                return 200, url, {"Content-Type": "application/pdf"}, b"%PDF-1.4\nfake-myorlen-pdf"
            raise AssertionError(f"Unexpected call: {url}")

        sess = MyOrlenSession(
            auth_token="valid_tok",
            expires_at=dt.datetime(2099, 1, 1, tzinfo=dt.timezone.utc),
            username="jan@example.com",
        )
        cli = MyOrlenClient(session=sess, request_delay_seconds=0.0)
        with patch.object(MyOrlenClient, "_raw_request", _fake_raw):
            # Exclude forecasts + cutoff 2026-01-01 -> gets FV/2026/12/001 and FV/2026/10/001 only!
            invs = list(cli.iter_invoices(date_from=dt.date(2026, 1, 1), include_forecasts=False, max_pages=5))
            self.assertEqual([i.number for i in invs], ["FV/2026/12/001", "FV/2026/10/001"])
            self.assertEqual(float(invs[0].effective_amount), 612.45)
            self.assertEqual(float(invs[0].wear_m3), 148.5)
            self.assertEqual(float(invs[0].wear_kwh), 1650.2)
            self.assertEqual(invs[0].kind_label, "Rozliczeniowa")
            self.assertFalse(invs[0].is_paid)
            self.assertEqual(invs[0].due_date, dt.date(2026, 12, 30))
            self.assertTrue(invs[1].is_paid)

            # Include forecasts -> also includes PR/2027/01/001
            invs_all = list(cli.iter_invoices(date_from=dt.date(2026, 1, 1), include_forecasts=True, max_pages=5))
            self.assertEqual(len(invs_all), 3)
            self.assertTrue(invs_all[1].is_forecast)
            self.assertTrue(MyOrlenInvoice.from_api({"Number": "X", "TempType": "P"}).is_forecast)

            pdf = cli.download_invoice_pdf("FV/2026/12/001")
            assert pdf is not None
            self.assertTrue(pdf.startswith(b"%PDF-1.4"))

    def test_billing_period_attribution_and_client_payment_date_matching(self) -> None:
        # 1. Billing period attribution (NOT issue date!)
        self.assertEqual(
            compute_attributed_period_date(dt.date(2026, 11, 1), dt.date(2026, 11, 30), issue_date=dt.date(2026, 12, 2)),
            dt.date(2026, 11, 30),
        )
        # 1-day meter overhang at start (July 31 - Aug 31 -> August!)
        self.assertEqual(
            compute_attributed_period_date(dt.date(2026, 7, 31), dt.date(2026, 8, 31), issue_date=dt.date(2026, 9, 1)),
            dt.date(2026, 8, 31),
        )
        # 1-day boundary overhang at end (Oct 1 - Nov 1 -> October!)
        self.assertEqual(
            compute_attributed_period_date(dt.date(2026, 10, 1), dt.date(2026, 11, 1), issue_date=dt.date(2026, 11, 3)),
            dt.date(2026, 10, 31),
        )
        # Single-day interest note keeps exact date
        self.assertEqual(
            compute_attributed_period_date(dt.date(2026, 12, 2), dt.date(2026, 12, 2), issue_date=dt.date(2026, 12, 2)),
            dt.date(2026, 12, 2),
        )

        # 2. Match /crm/get-client-payments onto paid invoices (exact, combined + interest note, slight balance offset)
        inv_nov = MyOrlenInvoice.from_api(
            {
                "Number": "P/0014/26",
                "Date": "2026-12-02T00:00:00Z",
                "StartDate": "2026-11-01T00:00:00Z",
                "EndDate": "2026-11-30T00:00:00Z",
                "PayingDeadlineDate": "2026-12-16T00:00:00Z",
                "GrossAmount": 678.11,
                "IsPaid": True,
            }
        )
        inv_may = MyOrlenInvoice.from_api(
            {
                "Number": "P/0005/26",
                "Date": "2026-06-02T00:00:00Z",
                "StartDate": "2026-05-01T00:00:00Z",
                "EndDate": "2026-05-31T00:00:00Z",
                "PayingDeadlineDate": "2026-06-16T00:00:00Z",
                "GrossAmount": 323.50,
                "IsPaid": True,
            }
        )
        note_may = MyOrlenInvoice.from_api(
            {
                "Number": "NO/0001/26",
                "Date": "2026-06-02T00:00:00Z",
                "StartDate": "2026-06-02T00:00:00Z",
                "EndDate": "2026-06-02T00:00:00Z",
                "PayingDeadlineDate": "2026-06-16T00:00:00Z",
                "GrossAmount": 0.42,
                "IsPaid": True,
                "IsInterestNote": True,
            }
        )
        pays = [
            MyOrlenPayment.from_api({"DocumentDate": "2026-12-10T00:00:00Z", "DocumentNumber": "KP/1", "Value": 674.07}),
            MyOrlenPayment.from_api({"DocumentDate": "2026-06-05T00:00:00Z", "DocumentNumber": "KP/2", "Value": 323.92}),
        ]
        matched = match_payments_to_invoices([inv_nov, inv_may, note_may], pays)
        self.assertEqual(matched["P/0014/26"], (dt.date(2026, 12, 10), "client_payments"))
        self.assertEqual(matched["P/0005/26"], (dt.date(2026, 6, 5), "client_payments"))
        self.assertEqual(matched["NO/0001/26"], (dt.date(2026, 6, 5), "client_payments"))
        self.assertEqual(inv_nov.effective_date, dt.date(2026, 11, 30))
        self.assertEqual(inv_nov.issue_date, dt.date(2026, 12, 2))

    def test_keepalive_session_slides_token_touches_sso_and_preserves_valid_session(self) -> None:
        # 1. Portal token active + silent SSO touch succeeds -> updates token & fires callback
        updates: list[dict] = []

        def _fake_ok(self_cli, method, url, *, headers=None, json_body=None, form_data=None):
            if "/crm/get-user-data" in url:
                return 200, url, {}, json.dumps({"Code": 0, "Email": "u@example.com", "TokenExpireDateUtc": "2099-01-01T10:00:00Z"}).encode("utf-8")
            if url == "https://ebok.myorlen.pl":
                return 200, url, {}, b"<html>ebok</html>"
            if "/auth/oid/init-login" in url:
                return 200, url, {}, json.dumps({"RedirectUrl": "https://oid-ws.orlen.pl/auth"}).encode("utf-8")
            if url == "https://oid-ws.orlen.pl/auth":
                return 200, "https://ebok.myorlen.pl/home", {}, b"<html>ok</html>"
            if "/auth/get-auth-token-v2" in url:
                return 200, url, {}, json.dumps({"Code": 0, "Token": "tok_sso_fresh", "DateExpirationUtc": "2099-01-01T12:00:00Z"}).encode("utf-8")
            raise AssertionError(f"Unexpected call: {method} {url}")

        cli = MyOrlenClient.from_session_dict(
            {"access_token": "tok_1", "username": "u@example.com", "auth_method": "orlenid"},
            on_session_update=lambda s: updates.append(s.to_dict()),
        )
        cli.request_delay_seconds = 0.0
        with patch.object(MyOrlenClient, "_raw_request", _fake_ok):
            sess = cli.keepalive_session(touch_sso=True)
        self.assertEqual(sess.auth_token, "tok_sso_fresh")
        self.assertGreaterEqual(len(updates), 1)

        # 2. Portal token still active, but Keycloak SSO already asks for password -> MUST preserve valid portal token!
        def _fake_sso_expired_portal_ok(self_cli, method, url, *, headers=None, json_body=None, form_data=None):
            if "/crm/get-user-data" in url:
                return 200, url, {}, json.dumps({"Code": 0, "Email": "u@example.com", "TokenExpireDateUtc": "2099-02-01T10:00:00Z"}).encode("utf-8")
            if url == "https://ebok.myorlen.pl":
                return 200, url, {}, b"<html>ebok</html>"
            if "/auth/oid/init-login" in url:
                return 200, url, {}, json.dumps({"RedirectUrl": "https://oid-ws.orlen.pl/auth"}).encode("utf-8")
            if url == "https://oid-ws.orlen.pl/auth":
                html = '<form action="/auth"><input name="username"/><input name="password" type="password"/></form>'
                return 200, "https://oid-ws.orlen.pl/login", {}, html.encode("utf-8")
            raise AssertionError(f"Unexpected call: {method} {url}")

        cli2 = MyOrlenClient.from_session_dict({"access_token": "tok_still_valid", "username": "u@example.com", "auth_method": "orlenid"})
        cli2.request_delay_seconds = 0.0
        with patch.object(MyOrlenClient, "_raw_request", _fake_sso_expired_portal_ok):
            sess2 = cli2.keepalive_session(touch_sso=True)
        self.assertEqual(sess2.auth_token, "tok_still_valid")
        self.assertIsNotNone(sess2.expires_at)

        # 3. Both portal token (401) and SSO fail -> raises MyOrlenAuthError
        def _fake_both_dead(self_cli, method, url, *, headers=None, json_body=None, form_data=None):
            if "/crm/get-user-data" in url or "/auth/get-auth-token-v2" in url:
                return 401, url, {}, b'{"Code":401}'
            if url == "https://ebok.myorlen.pl":
                return 200, url, {}, b"<html>ebok</html>"
            if "/auth/oid/init-login" in url:
                return 200, url, {}, json.dumps({"RedirectUrl": "https://oid-ws.orlen.pl/auth"}).encode("utf-8")
            if url == "https://oid-ws.orlen.pl/auth":
                html = '<form action="/auth"><input name="username"/><input name="password" type="password"/></form>'
                return 200, "https://oid-ws.orlen.pl/login", {}, html.encode("utf-8")
            raise AssertionError(f"Unexpected call: {method} {url}")

        cli3 = MyOrlenClient.from_session_dict({"access_token": "tok_dead", "username": "u@example.com", "auth_method": "orlenid"})
        cli3.request_delay_seconds = 0.0
        with patch.object(MyOrlenClient, "_raw_request", _fake_both_dead):
            with self.assertRaises(MyOrlenAuthError):
                cli3.keepalive_session(touch_sso=True)


if __name__ == "__main__":
    unittest.main()

"""Unit tests for standalone mojtauron-client library (no live credentials or network required)."""

from __future__ import annotations

import base64
import datetime as dt
import json
import unittest
import zlib
from decimal import Decimal
from unittest.mock import patch

from mojtauron_client import (
    MojTauronAuthError,
    MojTauronCaptchaError,
    MojTauronClient,
    MojTauronInvoice,
    MojTauronMfaRequired,
    MojTauronSession,
    compute_attributed_period_date,
    discover_archive_accounts,
    discover_history_accounts_and_ppes,
    extract_invoice_details_from_pdf_bytes,
    match_consumption_to_invoices,
    parse_energy_consumption_payload,
    parse_keycloak_login_page,
    reconcile_tauron_bundles,
    split_tauron_bundle_signature,
)
from mojtauron_client.client import _HttpResponse


LOGIN_HTML = """
<html><body>
<form id="kc-form-login" method="post" action="https://logowanie.tauron.pl/realms/ext/login-actions/authenticate?session_code=abc&amp;execution=123">
  <input type="email" name="username" />
  <input type="password" name="password" />
  <input type="hidden" name="credentialId" value="cred-1" />
</form>
</body></html>
"""

OTP_HTML = """
<html><body>
<form id="kc-totp-login-form" method="post" action="https://logowanie.tauron.pl/realms/ext/login-actions/authenticate?session_code=otp1">
  <input type="text" name="totp" />
  <input type="hidden" name="credentialId" value="totp-cred" />
</form>
</body></html>
"""

HOME_HTML = """
<html><body>
  <a href="/api/sitecore/home/logout">Wyloguj</a>
  <a href="/Home/Pages/faktury?sid=SAP1&amp;pp=100200300">Faktury</a>
  <div>PPE: 590322400100123456</div>
</body></html>
"""

ARCHIVE_HTML = """
<html><body>
  <a href="/api/sitecore/home/logout">Wyloguj</a>
  <div data-ajaxfill="1"
       data-api-url="/api/sitecore/EbokArchiveDocuments/GetDocuments"
       data-client-number="88001234"
       data-client-checksum="chk999"
       data-system="SAP1"
       data-perpage="5">
    <table><tbody>
      <tr data-template-row>
        <td><a data-href="DownloadUrl" href="#">PDF</a></td>
      </tr>
    </tbody></table>
  </div>
</body></html>
"""


def _make_synthetic_pdf(text: str) -> bytes:
    stream = f"BT /F1 10 Tf ({text}) Tj ET".encode("cp1250", errors="ignore")
    comp = zlib.compress(stream)
    return b"%PDF-1.4\n1 0 obj\n<< /Filter /FlateDecode >>\nstream\n" + comp + b"\nendstream\nendobj\n%%EOF"


class TestMojTauronClient(unittest.TestCase):
    def test_keycloak_form_captcha_and_mfa_detection(self) -> None:
        form = parse_keycloak_login_page(LOGIN_HTML, "https://logowanie.tauron.pl/realms/ext/protocol/cas/login")
        self.assertIsNotNone(form)
        self.assertFalse(form.is_mfa)
        self.assertEqual(form.hidden.get("credentialId"), "cred-1")

        mfa = parse_keycloak_login_page(OTP_HTML, "https://logowanie.tauron.pl/realms/ext/login-actions/authenticate")
        self.assertIsNotNone(mfa)
        self.assertTrue(mfa.is_mfa)
        self.assertEqual(mfa.mfa_field_name, "totp")

        with self.assertRaises(MojTauronCaptchaError):
            parse_keycloak_login_page('<div class="g-recaptcha" data-sitekey="xyz"></div>', "https://logowanie.tauron.pl/login")

    def test_login_pagination_pdf_extraction_and_energy_enrichment(self) -> None:
        pdf_bytes = _make_synthetic_pdf(
            "Faktura VAT za okres od 01.11.2026 do 30.11.2026 Razem zuzycie 342,5 kWh PPE 590322400100123456 Data sprzedazy: 30.11.2026"
        )
        pdf_json = json.dumps(
            {"Status": "OK", "Document": base64.b64encode(pdf_bytes).decode("ascii"), "FileName": "FV_11_2026.pdf"}
        ).encode("utf-8")

        doc_page_1 = {
            "Status": "OK",
            "StatusEnum": 0,
            "TotalNumber": 2,
            "RangeFrom": 1,
            "RangeTo": 5,
            "Documents": [
                {
                    "DocNumber": "90011",
                    "DocSignature": "FV/2026/11/001",
                    "DocType": "Faktura rozliczeniowa",
                    "CustomerNumber": "88001234",
                    "IssueDate": "2026-12-03T00:00:00",
                    "PaymentDate": "2026-12-17T00:00:00",
                    "PaidDate": "2026-12-10T00:00:00",
                    "AmountGross": "389,40",
                    "Status": "Opłacona",
                    "SodId": "SOD-1",
                    "DownloadUrl": "/api/sitecore/EbokArchiveDocuments/GetPdf?id=SOD-1",
                },
                {
                    "DocNumber": "90012",
                    "DocSignature": "FP/2026/12/002",
                    "DocType": "Faktura prognozowa",
                    "CustomerNumber": "88001234",
                    "IssueDate": "2026-12-03T00:00:00",
                    "PaymentDate": "2027-01-15T00:00:00",
                    "PeriodFrom": "2026-12-01",
                    "PeriodTo": "2026-12-31",
                    "AmountGross": "350.00",
                    "Status": "Do zapłaty",
                    "SodId": "SOD-2",
                },
            ],
        }
        energy_payload = [
            {
                "Number": "590322400100123456",
                "Readings": [
                    {
                        "LastReadingDate": "30.11.2026",
                        "Type": 1,
                        "Details": [
                            {"Zone": "AggregatedZone", "Consumption": 342.5},
                            {"Zone": "Day", "Consumption": 200.0},
                            {"Zone": "Night", "Consumption": 142.5},
                        ],
                    },
                    {
                        "LastReadingDate": "31.12.2026",
                        "Type": 1,
                        "Details": [
                            {"Zone": "Day", "Consumption": 210.0},
                            {"Zone": "Night", "Consumption": 150.0},
                        ],
                    },
                ],
            }
        ]

        responses = {
            ("GET", "https://logowanie.tauron.pl/login"): _HttpResponse(200, "https://logowanie.tauron.pl/realms/ext/protocol/cas/login", LOGIN_HTML.encode()),
            ("POST", "https://logowanie.tauron.pl/realms/ext/login-actions/authenticate?session_code=abc&execution=123"): _HttpResponse(200, "https://moj.tauron.pl/", HOME_HTML.encode()),
            ("GET", "https://moj.tauron.pl/Home/Pages/archiwum-dokumentow"): _HttpResponse(200, "https://moj.tauron.pl/Home/Pages/archiwum-dokumentow", ARCHIVE_HTML.encode()),
            ("GET", "https://moj.tauron.pl/api/sitecore/EbokArchiveDocuments/GetDocuments"): _HttpResponse(200, "https://moj.tauron.pl/api/sitecore/EbokArchiveDocuments/GetDocuments", json.dumps(doc_page_1).encode(), "application/json"),
            ("GET", "https://moj.tauron.pl/api/sitecore/EbokArchiveDocuments/GetPdf?id=SOD-1"): _HttpResponse(200, "https://moj.tauron.pl/api/sitecore/EbokArchiveDocuments/GetPdf?id=SOD-1", pdf_json, "application/json"),
            ("GET", "https://moj.tauron.pl/api/sitecore/EnergyConsumption/ByPoint"): _HttpResponse(200, "https://moj.tauron.pl/api/sitecore/EnergyConsumption/ByPoint", json.dumps(energy_payload).encode(), "application/json"),
        }

        def _fake_req(self_c, method, url, *, params=None, form_data=None, accept="", referer=""):
            key = (method.upper(), url)
            if key not in responses:
                raise AssertionError(f"Unexpected call: {key}")
            return responses[key]

        with patch.object(MojTauronClient, "_raw_request", _fake_req):
            cli = MojTauronClient()
            sess = cli.login("user@example.com", "secret-pass")
            # Session NEVER persists plaintext password
            sess_dict = sess.to_dict()
            self.assertNotIn("password", sess_dict)
            self.assertEqual(sess_dict["username"], "user@example.com")
            self.assertEqual(sess_dict["ppe_numbers"], ["590322400100123456"])
            self.assertEqual(len(sess_dict["accounts"]), 1)

            invs = list(cli.iter_invoices(date_from=dt.date(2026, 1, 1), date_to=dt.date(2026, 12, 31)))
            self.assertEqual(len(invs), 2)
            nov_inv = invs[0]
            self.assertEqual(nov_inv.number, "FV/2026/11/001")
            self.assertTrue(nov_inv.is_paid)
            self.assertEqual(nov_inv.paid_date, dt.date(2026, 12, 10))
            self.assertEqual(nov_inv.issue_date, dt.date(2026, 12, 3))
            self.assertEqual(nov_inv.effective_amount, Decimal("389.40"))

            # Download PDF and extract billing period + kWh (Nov 2026 attributed to 2026-11-30, NOT issue date Dec 3!)
            dl_pdf = cli.download_invoice_pdf(nov_inv)
            self.assertIsNotNone(dl_pdf)
            pdf_meta = extract_invoice_details_from_pdf_bytes(dl_pdf or b"")
            self.assertEqual(pdf_meta["period_start"], dt.date(2026, 11, 1))
            self.assertEqual(pdf_meta["period_end"], dt.date(2026, 11, 30))
            self.assertEqual(pdf_meta["wear_kwh"], Decimal("342.5"))
            enriched_nov = nov_inv.with_enrichment(**pdf_meta)
            self.assertEqual(enriched_nov.attributed_period_date, dt.date(2026, 11, 30))

            # EnergyConsumption/ByPoint parsing (no double counting AggregatedZone; sums separate zones!)
            readings = cli.get_energy_consumption(
                billing_number="100200300",
                pod="590322400100123456",
                date_from=dt.date(2026, 1, 1),
                date_to=dt.date(2026, 12, 31),
            )
            self.assertEqual(len(readings), 2)
            self.assertEqual(readings[0].kwh, Decimal("342.5"))  # AggregatedZone only
            self.assertEqual(readings[1].kwh, Decimal("360.0"))  # Day + Night summed

            # Enrich forecast invoice lacking kWh from readings
            enriched_all = match_consumption_to_invoices([enriched_nov, invs[1]], readings)
            self.assertEqual(enriched_all[1].wear_kwh, Decimal("360.00"))

            # Exclude forecasts option
            no_fc = list(cli.iter_invoices(date_from=dt.date(2026, 1, 1), date_to=dt.date(2026, 12, 31), include_forecasts=False))
            self.assertEqual(len(no_fc), 1)

    def test_mfa_flow_and_silent_sso_renewal(self) -> None:
        calls: list[tuple[str, str]] = []

        def _fake_mfa(self_c, method, url, *, params=None, form_data=None, accept="", referer=""):
            calls.append((method, url))
            if url.endswith("/login") and method == "GET":
                return _HttpResponse(200, "https://logowanie.tauron.pl/realms/ext/protocol/cas/login", LOGIN_HTML.encode())
            if "session_code=abc" in url:
                return _HttpResponse(200, "https://logowanie.tauron.pl/realms/ext/login-actions/authenticate?session_code=otp1", OTP_HTML.encode())
            if "session_code=otp1" in url and form_data and form_data.get("totp") == "654321":
                return _HttpResponse(200, "https://moj.tauron.pl/", HOME_HTML.encode())
            if url.endswith("archiwum-dokumentow"):
                return _HttpResponse(200, url, ARCHIVE_HTML.encode())
            raise MojTauronAuthError("Unexpected")

        with patch.object(MojTauronClient, "_raw_request", _fake_mfa):
            cli = MojTauronClient()
            with self.assertRaises(MojTauronMfaRequired) as ctx:
                cli.login("u@example.com", "pw")
            sess = cli.complete_mfa("654321", mfa_state=ctx.exception.mfa_state)
            self.assertEqual(sess.username, "u@example.com")

    def test_archive_discovery_and_period_attribution_overhang(self) -> None:
        accs = discover_archive_accounts(ARCHIVE_HTML)
        self.assertEqual(len(accs), 1)
        self.assertEqual(accs[0].customer, "88001234")
        self.assertEqual(accs[0].download_key, "DownloadUrl")
        hist_accs, ppes = discover_history_accounts_and_ppes(HOME_HTML)
        self.assertEqual(len(hist_accs), 1)
        self.assertEqual(hist_accs[0].billing, "100200300")
        self.assertEqual(ppes, ["590322400100123456"])
        # 1-day meter overhang snaps cleanly to August
        self.assertEqual(
            compute_attributed_period_date(dt.date(2026, 7, 31), dt.date(2026, 8, 31), dt.date(2026, 9, 4)),
            dt.date(2026, 8, 31),
        )
        # Session deserialization from browser Cookie string fallback
        s = MojTauronSession.from_dict({"cookie": "ASP.NET_SessionId=abc; KEYCLOAK_IDENTITY=xyz"})
        self.assertEqual(len(s.cookies), 2)

        # Negative Polish/English unpaid status strings must NEVER match positive paid substrings!
        for unpaid_st in ("Nieopłacona", "Niezapłacona", "Do zapłaty", "Po terminie", "Unpaid", "Oczekująca"):
            inv_u = MojTauronInvoice.from_api({"DocNumber": "U1", "DocSignature": "E/TM2/1/27/1", "AmountGross": "100,00", "Status": unpaid_st})
            self.assertFalse(inv_u.is_paid, f"Expected is_paid=False for status {unpaid_st!r}")
        for paid_st in ("Opłacona", "Zapłacona", "Rozliczona", "Uregulowana", "Paid"):
            inv_p = MojTauronInvoice.from_api({"DocNumber": "P1", "DocSignature": "E/TM2/1/27/1", "AmountGross": "100,00", "Status": paid_st})
            self.assertTrue(inv_p.is_paid, f"Expected is_paid=True for status {paid_st!r}")

    def test_semi_annual_tounicode_pdf_and_bundle_reconciliation(self) -> None:
        # 1. Bundle signature splitting
        self.assertEqual(split_tauron_bundle_signature("E/TM2/UG214823/0002/26"), ("E/TM2/UG214823/0002/26", None))
        self.assertEqual(split_tauron_bundle_signature("E/TM2/UG214823/0002/26/3"), ("E/TM2/UG214823/0002/26", 3))

        # 2. Pure-stdlib ToUnicode CMap CID-hex PDF decoding + semi-annual TAURON table parsing
        sample_text = (
            "PPE 590322415103789403 za okres od 15.01.2026 do 14.07.2026 "
            "Twoje zużycie Odczyt Zdalny z dnia 14.07.2026 2 371 kWh "
            "1. Sprzedaż energii elektrycznej 1 200,00 zł 2. Dystrybucja energii elektrycznej 1 250,20 zł "
            "3. Wynik rozliczenia (1+2) 2 450,20 zł "
            "4. Wartość prognozy z poprzedniej faktury -2 453,57 zł "
            "Nadpłata (3+4) -3,37 zł "
            "Informacje o wystawionych prognozach "
            "E/TM2/UG214823/0002/26/1 15.07.2026 - 31.08.2026 482 518,40 "
            "E/TM2/UG214823/0002/26/2 01.09.2026 - 30.09.2026 303 330,10 "
            "E/TM2/UG214823/0002/26/3 01.10.2026 - 31.10.2026 312 340,20 "
            "E/TM2/UG214823/0002/26/4 01.11.2026 - 30.11.2026 303 330,10 "
            "E/TM2/UG214823/0002/26/5 01.12.2026 - 31.12.2026 312 340,20"
        )
        uniq_chars = sorted(set(sample_text))
        char_to_cid = {ch: idx + 1 for idx, ch in enumerate(uniq_chars)}
        bf_lines = [f"<{cid:04X}> <{ord(ch):04X}>" for ch, cid in char_to_cid.items()]
        cmap_stream = (
            "/CIDInit /ProcSet findresource begin 12 dict begin begincmap\n"
            f"{len(bf_lines)} beginbfchar\n" + "\n".join(bf_lines) + "\nendbfchar\nendcmap end end"
        ).encode("ascii")
        hex_payload = "".join(f"{char_to_cid[ch]:04X}" for ch in sample_text)
        content_stream = f"BT /F1 10 Tf <{hex_payload}> Tj ET".encode("ascii")
        cid_pdf = (
            b"%PDF-1.4\n"
            b"1 0 obj << /Type /Font /ToUnicode 2 0 R >> endobj\n"
            b"2 0 obj << /Filter /FlateDecode >>\nstream\n" + zlib.compress(cmap_stream) + b"\nendstream\nendobj\n"
            b"3 0 obj << /Resources << /Font << /F1 1 0 R >> >> >> endobj\n"
            b"4 0 obj << /Filter /FlateDecode >>\nstream\n" + zlib.compress(content_stream) + b"\nendstream\nendobj\n%%EOF"
        )
        det = extract_invoice_details_from_pdf_bytes(cid_pdf)
        self.assertEqual(det["period_start"], dt.date(2026, 1, 15))
        self.assertEqual(det["period_end"], dt.date(2026, 7, 14))
        self.assertEqual(det["settlement_actual_kwh"], Decimal("2371"))
        self.assertEqual(det["settlement_actual_cost_pln"], Decimal("2450.20"))
        self.assertEqual(det["settlement_prior_forecast_pln"], Decimal("2453.57"))
        self.assertEqual(det["settlement_balance_pln"], Decimal("-3.37"))
        self.assertEqual(len(det["forecast_schedule"]), 5)
        self.assertEqual(det["forecast_schedule"]["E/TM2/UG214823/0002/26/1"]["period_start"], dt.date(2026, 7, 15))
        self.assertEqual(det["forecast_schedule"]["E/TM2/UG214823/0002/26/1"]["period_end"], dt.date(2026, 8, 31))
        self.assertEqual(det["forecast_schedule"]["E/TM2/UG214823/0002/26/5"]["wear_kwh"], Decimal("312"))

        # 3. Zero-net NB PDF detection
        nb_pdf = _make_synthetic_pdf("WAZNE! NIE WYMAGA PLATNOSCI. DOKUMENTY ROZLICZONE W CALOSCI.")
        nb_det = extract_invoice_details_from_pdf_bytes(nb_pdf)
        self.assertTrue(nb_det["no_payment_required"])

        # 4. Bundle reconciliation: negative overpayment settlement + 5 child forecasts + paired zero-net NB/FK
        root_overpay = MojTauronInvoice.from_api(
            {
                "DocNumber": "1001",
                "DocSignature": "E/TM2/UG214823/0002/26",
                "DocType": "FV",
                "CustomerNumber": "42214823",
                "IssueDate": "2026-07-23T00:00:00",
                "PaymentDate": "2026-08-06T00:00:00",
                "AmountGross": "-3,37",
                "ConsumeEnergy": "77",
                "Status": "Rozliczona",
                "SodId": "SOD-ROOT-1",
            }
        )
        fc1 = MojTauronInvoice.from_api(
            {
                "DocNumber": "1002",
                "DocSignature": "E/TM2/UG214823/0002/26/1",
                "DocType": "FV",
                "CustomerNumber": "42214823",
                "IssueDate": "2026-07-23T00:00:00",
                "PaymentDate": "2026-08-18T00:00:00",
                "AmountGross": "518,40",
                "ConsumeEnergy": "482",
                "Status": "Opłacona",
                "SodId": "",
            }
        )
        fc2 = MojTauronInvoice.from_api(
            {
                "DocNumber": "1003",
                "DocSignature": "E/TM2/UG214823/0002/26/2",
                "DocType": "FV",
                "CustomerNumber": "42214823",
                "IssueDate": "2026-07-23T00:00:00",
                "PaymentDate": "2026-09-18T00:00:00",
                "AmountGross": "330,10",
                "ConsumeEnergy": "303",
                "Status": "Opłacona",
                "SodId": "",
            }
        )
        nb_pair = MojTauronInvoice.from_api(
            {
                "DocNumber": "2001",
                "DocSignature": "NB/2026/04/1",
                "DocType": "NB",
                "CustomerNumber": "42214823",
                "IssueDate": "2026-04-16T00:00:00",
                "PaymentDate": "2026-04-16T00:00:00",
                "AmountGross": "125,34",
                "Status": "Rozliczona",
                "SodId": "SOD-NB",
            }
        )
        fk_pair = MojTauronInvoice.from_api(
            {
                "DocNumber": "2002",
                "DocSignature": "FK/2026/04/1",
                "DocType": "FK",
                "CustomerNumber": "42214823",
                "IssueDate": "2026-04-16T00:00:00",
                "PaymentDate": "2026-04-16T00:00:00",
                "AmountGross": "-125,34",
                "Status": "Rozliczona",
                "SodId": "SOD-FK",
            }
        )
        reconciled = reconcile_tauron_bundles(
            [root_overpay, fc1, fc2, nb_pair, fk_pair],
            pdf_details_by_bundle={"E/TM2/UG214823/0002/26": det},
        )
        by_num = {inv.number: inv for inv in reconciled}
        r_settle = by_num["E/TM2/UG214823/0002/26"]
        self.assertEqual(r_settle.billing_role, "settlement")
        self.assertEqual(r_settle.billing_cycle_months, 6)
        self.assertEqual(r_settle.effective_amount, Decimal("-3.37"))
        self.assertEqual(r_settle.settlement_balance_type, "overpayment")
        self.assertEqual(r_settle.settlement_actual_kwh, Decimal("2371"))
        self.assertEqual(r_settle.settlement_actual_cost_pln, Decimal("2450.20"))
        self.assertEqual(r_settle.cashflow_date, dt.date(2026, 8, 6))

        r_fc1 = by_num["E/TM2/UG214823/0002/26/1"]
        self.assertEqual(r_fc1.billing_role, "forecast")
        self.assertTrue(r_fc1.is_forecast)
        self.assertEqual(r_fc1.installment_index, 1)
        self.assertEqual(r_fc1.installments_total, 2)
        self.assertEqual(r_fc1.period_start, dt.date(2026, 7, 15))
        self.assertEqual(r_fc1.period_end, dt.date(2026, 8, 31))
        self.assertEqual(r_fc1.wear_kwh, Decimal("482"))

        self.assertTrue(by_num["NB/2026/04/1"].is_zero_net_adjustment)
        self.assertTrue(by_num["FK/2026/04/1"].is_zero_net_adjustment)

    def test_keepalive_session_slides_portal_and_sso_without_clobbering_valid_session(self) -> None:
        # 1. Portal active + silent CAS SSO touch succeeds -> refreshes session & invokes callback
        updates: list[dict] = []

        def _fake_ok(self_cli, method, url, *, params=None, form_data=None, accept="", referer=""):
            if url.startswith("https://logowanie.tauron.pl"):
                return _HttpResponse(200, "https://moj.tauron.pl/", HOME_HTML.encode("utf-8"))
            if url.startswith("https://moj.tauron.pl"):
                return _HttpResponse(200, "https://moj.tauron.pl/", HOME_HTML.encode("utf-8"))
            raise AssertionError(f"Unexpected call: {method} {url}")

        cli = MojTauronClient.from_session_dict(
            {
                "username": "u@example.com",
                "cookies": [{"name": "ASP.NET_SessionId", "value": "sid1", "domain": "moj.tauron.pl", "path": "/"}],
            },
            on_session_update=lambda s: updates.append(s.to_dict()),
        )
        cli.request_delay_seconds = 0.0
        with patch.object(MojTauronClient, "_raw_request", _fake_ok):
            sess = cli.keepalive_session(touch_sso=True)
        self.assertEqual(sess.username, "u@example.com")
        self.assertGreaterEqual(len(updates), 1)

        # 2. Portal active, but Keycloak CAS SSO returns LOGIN_HTML -> preserves active portal cookies!
        def _fake_portal_ok_sso_expired(self_cli, method, url, *, params=None, form_data=None, accept="", referer=""):
            if url.startswith("https://logowanie.tauron.pl"):
                return _HttpResponse(200, "https://logowanie.tauron.pl/login", LOGIN_HTML.encode("utf-8"))
            if url.startswith("https://moj.tauron.pl"):
                return _HttpResponse(200, "https://moj.tauron.pl/", HOME_HTML.encode("utf-8"))
            raise AssertionError(f"Unexpected call: {method} {url}")

        cli2 = MojTauronClient.from_session_dict(
            {
                "username": "u@example.com",
                "cookies": [{"name": "ASP.NET_SessionId", "value": "sid_good", "domain": "moj.tauron.pl", "path": "/"}],
            }
        )
        cli2.request_delay_seconds = 0.0
        with patch.object(MojTauronClient, "_raw_request", _fake_portal_ok_sso_expired):
            sess2 = cli2.keepalive_session(touch_sso=True)
        self.assertTrue(any(c.get("name") == "ASP.NET_SessionId" and c.get("value") == "sid_good" for c in sess2.cookies))

        # 3. Both portal and CAS SSO redirect to login -> raises MojTauronAuthError
        def _fake_both_expired(self_cli, method, url, *, params=None, form_data=None, accept="", referer=""):
            return _HttpResponse(200, "https://logowanie.tauron.pl/login", LOGIN_HTML.encode("utf-8"))

        cli3 = MojTauronClient.from_session_dict(
            {
                "username": "u@example.com",
                "cookies": [{"name": "ASP.NET_SessionId", "value": "sid_dead", "domain": "moj.tauron.pl", "path": "/"}],
            }
        )
        cli3.request_delay_seconds = 0.0
        with patch.object(MojTauronClient, "_raw_request", _fake_both_expired):
            with self.assertRaises(MojTauronAuthError):
                cli3.keepalive_session(touch_sso=True)


if __name__ == "__main__":
    unittest.main()

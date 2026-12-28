"""Tests for Dynamic Household Config (de-hardcoding) & Resident PIN Authentication + Gzip."""

from __future__ import annotations

import gzip
import http.client
import json
import os
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from orchestrator.admin_auth import AdminAuthManager, hash_pin
from orchestrator.household import (
    get_household_config,
    invalidate_household_cache,
    is_valid_scope_syntax,
    parse_household_spec,
    parse_solo_mode_owner,
)
from orchestrator.household_ledger import beneficiary_label, normalize_beneficiary, normalize_payer
from orchestrator.message_bridges import resolve_chat_scope
from orchestrator.persons import PersonProfile
from orchestrator.privacy import (
    HouseMode,
    L3Fact,
    PresentPerson,
    PrivacyState,
    allowed_scopes_for_turn,
    filter_l3_facts,
    get_visibility_presets,
    resolve_privacy_state,
)
from prompts.loader import load_skill


class TestDynamicHouseholdDeHardcoding(unittest.TestCase):
    def tearDown(self) -> None:
        invalidate_household_cache()

    def test_custom_household_works_across_privacy_persons_ledger_bridges_and_schemas(self) -> None:
        with mock.patch.dict(os.environ, {"ALFRED_HOUSEHOLD_MEMBERS": "anna:adult,tomek:adult,zosia:child"}, clear=False):
            invalidate_household_cache()
            hh = get_household_config()
            self.assertEqual(hh.adult_ids, ("anna", "tomek"))
            self.assertEqual(hh.child_ids, ("zosia",))
            self.assertEqual(hh.display_name("anna"), "Anna")
            self.assertEqual(hh.display_name("tomek"), "Tomek")
            self.assertEqual(hh.display_name("zosia"), "Zosia")
            self.assertEqual(hh.valid_scopes, ("HOUSEHOLD", "PRIVATE:anna", "PRIVATE:tomek"))
            self.assertEqual(hh.canonical_residents_dm_key("signal"), "dm:signal:anna+tomek")
            self.assertTrue(is_valid_scope_syntax("PRIVATE:anna"))
            self.assertEqual(parse_solo_mode_owner("SOLO_ANNA"), "anna")

            # 1. Persons: custom adults get full voice access; non-resident still blocked
            p_anna = PersonProfile(
                person_id="anna",
                display_name="Anna",
                voice_access="full",
                relation="domownik",
                grammatical_gender="f",
                name_forms={"W": "Anno"},
            )
            self.assertEqual(p_anna.voice_access, "full")
            with self.assertRaises(ValueError):
                PersonProfile(
                    person_id="obcy",
                    display_name="Obcy",
                    voice_access="full",
                    relation="znajomy",
                    grammatical_gender="m",
                    name_forms={},
                )

            # 2. Privacy: solo Anna unlocks PRIVATE:anna, hides PRIVATE:tomek; FAMILY hides both
            solo_anna = resolve_privacy_state([PresentPerson("anna", "resident")])
            self.assertEqual(solo_anna.mode, HouseMode.SOLO)
            self.assertEqual(solo_anna.effective_solo_owner, "anna")
            self.assertEqual(list(allowed_scopes_for_turn(solo_anna, requester_id="anna", channel="public")), ["HOUSEHOLD", "PRIVATE:anna"])

            facts = [
                L3Fact(fact_id=1, scope="HOUSEHOLD", owner_id="anna", category="fact", content="Wspólny kod do bramy"),
                L3Fact(fact_id=2, scope="PRIVATE:anna", owner_id="anna", category="fact", content="Prezent Anny dla Tomka"),
                L3Fact(fact_id=3, scope="PRIVATE:tomek", owner_id="tomek", category="fact", content="Sekret Tomka"),
            ]
            ok_solo, _ = filter_l3_facts(facts, solo_anna, requester_id="anna", channel="public")
            self.assertEqual([f.fact_id for f in ok_solo], [1, 2])

            fam = resolve_privacy_state([PresentPerson("anna", "resident"), PresentPerson("tomek", "resident")])
            self.assertEqual(fam.mode, HouseMode.FAMILY)
            ok_fam, _ = filter_l3_facts(facts, fam, requester_id="anna", channel="public")
            self.assertEqual([f.fact_id for f in ok_fam], [1])

            presets = get_visibility_presets()
            self.assertIn("private_anna", presets)
            self.assertIn("private_tomek", presets)
            self.assertNotIn("private_przemek", presets)

            # 3. Ledger: dynamic payer & beneficiary normalization
            self.assertEqual(normalize_payer("Anna"), "anna")
            self.assertEqual(normalize_payer("Tomek"), "tomek")
            self.assertEqual(normalize_beneficiary("Zosia"), "zosia")
            self.assertEqual(beneficiary_label("zosia"), "Zosia")

            # 4. Message bridges: DM between Anna and Tomek -> HOUSEHOLD; outsider -> PRIVATE:anna
            sc_pair = resolve_chat_scope(
                owner_user_id="anna",
                is_group=False,
                chat_name="Tomek",
                member_ids=["tomek", "+48600111222"],
                resident_identifiers={"anna": {"anna", "+48600000111"}, "tomek": {"tomek", "+48600111222"}},
            )
            self.assertEqual(sc_pair, "HOUSEHOLD")
            sc_ext = resolve_chat_scope(
                owner_user_id="anna",
                is_group=False,
                chat_name="Kamil Praca",
                member_ids=["+48777888999"],
                resident_identifiers={"anna": {"anna", "+48600000111"}, "tomek": {"tomek", "+48600111222"}},
            )
            self.assertEqual(sc_ext, "PRIVATE:anna")

            # 5. Dynamic JSON Schema enum injection for L3 extraction
            l3_schema = load_skill("l3-facts").schema
            self.assertIsNotNone(l3_schema)
            scope_enum = l3_schema["properties"]["facts"]["items"]["properties"]["scope"]["enum"]
            self.assertEqual(scope_enum, ["HOUSEHOLD", "PRIVATE:anna", "PRIVATE:tomek"])


class TestResidentPinAuthManager(unittest.TestCase):
    def tearDown(self) -> None:
        invalidate_household_cache()

    def test_plaintext_and_pbkdf2_pin_cookie_lifecycle_and_bruteforce_lockout(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            env_path = Path(td) / ".env"
            tomek_hash = hash_pin("9876")
            env_path.write_text(
                "\n".join(
                    [
                        "ALFRED_HOUSEHOLD_MEMBERS=anna:adult,tomek:adult,zosia:child",
                        "ALFRED_ADMIN_AUTH_ENABLED=1",
                        f"ALFRED_ADMIN_PINS=anna:1234,tomek:{tomek_hash}",
                        "ALFRED_ADMIN_SESSION_DAYS=7",
                        "ALFRED_ADMIN_SESSION_SECRET=unit-test-secret-0123456789",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            hh = parse_household_spec("anna:adult,tomek:adult,zosia:child")
            mgr = AdminAuthManager(env_file=env_path)
            self.assertTrue(mgr.is_enabled())
            self.assertEqual(mgr.session_days(), 7)

            # Valid plaintext login for Anna
            user, token, max_age = mgr.authenticate("anna", "1234", household=hh, client_ip="10.0.0.1")
            self.assertEqual(user["id"], "anna")
            self.assertEqual(user["display_name"], "Anna")
            self.assertEqual(max_age, 7 * 86400)
            cookie = mgr.build_set_cookie_header(token, max_age=max_age)
            self.assertIn("alfred_admin_session=", cookie)
            self.assertIn("HttpOnly", cookie)
            self.assertIn("Max-Age=604800", cookie)

            # Extract & verify token
            tok = mgr.extract_cookie_token(cookie.split(";", 1)[0])
            verified = mgr.verify_session_token(tok, household=hh)
            self.assertIsNotNone(verified)
            self.assertEqual(verified["id"], "anna")

            # Valid PBKDF2 login for Tomek
            user_t, _, _ = mgr.authenticate("tomek", "9876", household=hh, client_ip="10.0.0.2")
            self.assertEqual(user_t["id"], "tomek")

            # Child login must be rejected
            with self.assertRaises(PermissionError):
                mgr.authenticate("zosia", "1234", household=hh, client_ip="10.0.0.3")

            # Changing Anna's PIN in .env immediately invalidates her old session cookie!
            env_path.write_text(
                env_path.read_text(encoding="utf-8").replace("anna:1234", "anna:4321"),
                encoding="utf-8",
            )
            self.assertIsNone(mgr.verify_session_token(tok, household=hh))

            # Brute-force throttle after 5 failed attempts
            for _ in range(5):
                with self.assertRaises(PermissionError):
                    mgr.authenticate("anna", "0000", household=hh, client_ip="10.0.0.99")
            with self.assertRaises(PermissionError) as ctx_lock:
                mgr.authenticate("anna", "4321", household=hh, client_ip="10.0.0.99")
            self.assertIn("Zbyt wiele", str(ctx_lock.exception))


class TestAdminServerPinAuthAndGzipHttp(unittest.TestCase):
    def tearDown(self) -> None:
        invalidate_household_cache()

    def test_http_401_guard_pin_login_cookie_and_gzip_compression(self) -> None:
        from orchestrator.admin_server import AlfredAdminContext, make_admin_handler

        with tempfile.TemporaryDirectory() as td:
            env_path = Path(td) / ".env"
            env_path.write_text(
                "\n".join(
                    [
                        "ALFRED_HOUSEHOLD_MEMBERS=anna:adult,tomek:adult,zosia:child",
                        "ALFRED_ADMIN_AUTH_ENABLED=1",
                        "ALFRED_ADMIN_PINS=anna:2580,tomek:7410",
                        "ALFRED_ADMIN_SESSION_DAYS=7",
                        "ALFRED_ADMIN_SESSION_SECRET=http-test-secret-abcdef",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            fake_pg = mock.MagicMock()
            fake_pg.load_persons.return_value = mock.MagicMock(all=lambda: [])
            fake_docker = mock.MagicMock()
            fake_docker.available.return_value = False
            fake_docker.list_alfred_containers.return_value = []

            with mock.patch.dict(
                os.environ,
                {
                    "ALFRED_HOUSEHOLD_MEMBERS": "anna:adult,tomek:adult,zosia:child",
                    "ALFRED_ADMIN_AUTH_ENABLED": "1",
                    "ALFRED_ADMIN_PINS": "anna:2580,tomek:7410",
                    "ALFRED_ADMIN_SESSION_DAYS": "7",
                },
                clear=False,
            ):
                invalidate_household_cache()
                ctx = AlfredAdminContext(
                    pg=fake_pg,
                    docker=fake_docker,
                    env_path=env_path,
                    enable_embedder=False,
                    debug_mode=False,
                )
                srv = ThreadingHTTPServer(("127.0.0.1", 0), make_admin_handler(ctx))
                port = srv.server_address[1]
                th = threading.Thread(target=srv.serve_forever, daemon=True)
                th.start()
                try:
                    def req(method: str, path: str, body: dict | None = None, headers: dict | None = None):
                        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                        hdrs = dict(headers or {})
                        raw_b = None
                        if body is not None:
                            raw_b = json.dumps(body).encode("utf-8")
                            hdrs.setdefault("Content-Type", "application/json")
                        conn.request(method, path, body=raw_b, headers=hdrs)
                        resp = conn.getresponse()
                        data = resp.read()
                        res_hdrs = dict(resp.getheaders())
                        st = resp.status
                        conn.close()
                        return st, res_hdrs, data

                    # 1. Public auth status works without cookie
                    st, _, raw = req("GET", "/api/auth/status")
                    self.assertEqual(st, 200)
                    info = json.loads(raw.decode("utf-8"))
                    self.assertTrue(info["auth_enabled"])
                    self.assertFalse(info["authenticated"])
                    self.assertEqual([r["id"] for r in info["residents"]], ["anna", "tomek"])

                    # 2. Protected GET & POST return 401 when unauthenticated
                    st_unauth, _, raw_u = req("GET", "/api/household")
                    self.assertEqual(st_unauth, 401)
                    self.assertTrue(json.loads(raw_u.decode("utf-8")).get("auth_required"))

                    st_post_unauth, _, _ = req("POST", "/api/chat", body={"question": "hej"})
                    self.assertEqual(st_post_unauth, 401)

                    # 3. Wrong PIN returns 401
                    st_bad, _, _ = req("POST", "/api/auth/login", body={"resident_id": "anna", "pin": "0000"})
                    self.assertEqual(st_bad, 401)

                    # 4. Valid PIN login sets HttpOnly 7-day cookie
                    st_ok, hdrs_ok, raw_ok = req("POST", "/api/auth/login", body={"resident_id": "anna", "pin": "2580", "remember": True})
                    self.assertEqual(st_ok, 200)
                    set_cookie = hdrs_ok.get("Set-Cookie", "")
                    self.assertIn("alfred_admin_session=", set_cookie)
                    self.assertIn("HttpOnly", set_cookie)
                    self.assertIn("Max-Age=604800", set_cookie)
                    cookie_pair = set_cookie.split(";", 1)[0]

                    # 5. Authenticated /api/household succeeds and returns custom household
                    st_hh, hdrs_hh, raw_hh = req(
                        "GET",
                        "/api/household",
                        headers={"Cookie": cookie_pair, "Accept-Encoding": "gzip"},
                    )
                    self.assertEqual(st_hh, 200)
                    if hdrs_hh.get("Content-Encoding") == "gzip":
                        raw_hh = gzip.decompress(raw_hh)
                    hh_data = json.loads(raw_hh.decode("utf-8"))
                    self.assertEqual(hh_data["adult_ids"], ["anna", "tomek"])
                    st_me, _, raw_me = req("GET", "/api/auth/status", headers={"Cookie": cookie_pair})
                    self.assertEqual(st_me, 200)
                    me_data = json.loads(raw_me.decode("utf-8"))
                    self.assertTrue(me_data["authenticated"])
                    self.assertEqual(me_data["user"]["id"], "anna")

                    # 6. Static bundle is gzip-compressed when client accepts gzip
                    st_js, hdrs_js, raw_js = req("GET", "/static/app.js", headers={"Accept-Encoding": "gzip"})
                    self.assertEqual(st_js, 200)
                    self.assertEqual(hdrs_js.get("Content-Encoding"), "gzip")
                    plain_js = gzip.decompress(raw_js)
                    self.assertLess(len(raw_js), len(plain_js) // 2)

                    # 7. Logout clears cookie
                    st_lo, hdrs_lo, _ = req("POST", "/api/auth/logout", headers={"Cookie": cookie_pair})
                    self.assertEqual(st_lo, 200)
                    self.assertIn("Max-Age=0", hdrs_lo.get("Set-Cookie", ""))
                finally:
                    srv.shutdown()
                    srv.server_close()


if __name__ == "__main__":
    unittest.main()

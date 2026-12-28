"""Unit tests for Multi-Calendar Integrations (Google Calendar R/W + ICS + Voice/Chat/MCP tools)."""

from __future__ import annotations

import datetime as dt
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

from orchestrator.calendar_service import (
    GoogleCalendarClient,
    build_google_oauth_url,
    extract_oauth_code_from_input,
    parse_event_datetime,
    parse_google_oauth_client_json,
    parse_google_service_account_json,
    resolve_target_write_calendar,
    sign_google_service_account_jwt,
)
from orchestrator.classifier import AdaptiveQueryClassifier, RouteTarget
from orchestrator.connectors import CalendarConnector, CalendarEvent, _event_in_window, describe_event_timing, parse_ics_events
from orchestrator.memory_cache import HotMemoryCache
from orchestrator.proactive import NotificationBroker, ProactiveMonitor, TravelTimeEstimator
from orchestrator.ha_client import DEFAULT_HA_TOOLS_SCHEMA
from orchestrator.mcp_server import AlfredMemoryMCPServer, normalize_mcp_config
from orchestrator.privacy import HouseMode, PrivacyState
from orchestrator.apartment import build_default_safety_policy
from orchestrator.turn_handler import TurnHandler


class EnhancedIcsParserTests(unittest.TestCase):
    def test_parses_all_day_tzid_work_busy_and_weekly_rrule(self) -> None:
        ics = "\r\n".join(
            [
                "BEGIN:VCALENDAR",
                "VERSION:2.0",
                "BEGIN:VEVENT",
                "UID:swim-1",
                "DTSTART;TZID=Europe/Warsaw:20261228T170000",
                "DTEND;TZID=Europe/Warsaw:20261228T180000",
                "RRULE:FREQ=WEEKLY;BYDAY=MO,WE;COUNT=4",
                "SUMMARY:Basen Romka",
                "LOCATION:Termy Maltańskie",
                "END:VEVENT",
                "BEGIN:VEVENT",
                "UID:hol-1",
                "DTSTART;VALUE=DATE:20261230",
                "DTEND;VALUE=DATE:20261231",
                "SUMMARY:Urlop rodzinny",
                "END:VEVENT",
                "END:VCALENDAR",
            ]
        )
        evs = parse_ics_events(
            ics,
            owner="household",
            scope="HOUSEHOLD",
            calendar_id=5,
            calendar_name="Wspólny ICS",
            category="shared",
            window_start=dt.datetime(2026, 12, 28, 0, 0),
            window_end=dt.datetime(2027, 1, 10, 23, 59),
        )
        # 4 weekly occurrences (Mon Dec 28, Wed Dec 30, Mon Jan 4, Wed Jan 6) + 1 all-day event
        self.assertEqual(len(evs), 5)
        swim_dates = [e.start.date().isoformat() for e in evs if e.summary == "Basen Romka"]
        self.assertEqual(swim_dates, ["2026-12-28", "2026-12-30", "2027-01-04", "2027-01-06"])
        all_day = [e for e in evs if e.summary == "Urlop rodzinny"]
        self.assertEqual(len(all_day), 1)
        self.assertTrue(all_day[0].all_day)
        self.assertEqual(all_day[0].calendar_name, "Wspólny ICS")

        # Work-busy masking hides summary & location
        wb_evs = parse_ics_events(ics, owner="przemek", scope="PRIVATE:przemek", is_work_busy=True)
        self.assertTrue(all(e.summary == "Spotkanie służbowe (zajęty termin)" for e in wb_evs))
        self.assertTrue(all(e.location == "" for e in wb_evs))


class GoogleAuthAndResolverTests(unittest.TestCase):
    def test_oauth_helpers_and_code_extraction(self) -> None:
        raw_url = "http://localhost:8090/api/calendars/google/oauth/callback?state=st123&code=4%2F0AfJohX_demo&scope=https%3A%2F%2Fwww.googleapis.com%2Fauth%2Fcalendar"
        self.assertEqual(extract_oauth_code_from_input(raw_url), "4/0AfJohX_demo")
        self.assertEqual(extract_oauth_code_from_input("  plain_code_99  "), "plain_code_99")

        parsed = parse_google_oauth_client_json(
            json.dumps(
                {
                    "installed": {
                        "client_id": "123.apps.googleusercontent.com",
                        "client_secret": "GOCSPX-secret",
                        "redirect_uris": ["http://localhost:8090/api/calendars/google/oauth/callback"],
                    }
                }
            )
        )
        self.assertEqual(parsed["client_id"], "123.apps.googleusercontent.com")
        url = build_google_oauth_url(
            client_id=parsed["client_id"],
            redirect_uri=parsed["redirect_uri"],
            state="state_abc",
            read_write=True,
        )
        self.assertIn("access_type=offline", url)
        self.assertIn("calendar", url)
        self.assertIn("state=state_abc", url)

    def test_service_account_jwt_rs256_signing_with_openssl(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            key_path = Path(tmp) / "test_rsa.pem"
            proc = subprocess.run(
                ["openssl", "genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048", "-out", str(key_path)],
                capture_output=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr.decode("utf-8", errors="replace"))
            pem = key_path.read_text(encoding="utf-8")

        sa = parse_google_service_account_json(
            json.dumps(
                {
                    "type": "service_account",
                    "project_id": "alfred-home",
                    "client_email": "alfred@alfred-home.iam.gserviceaccount.com",
                    "private_key": pem,
                }
            )
        )
        jwt_tok = sign_google_service_account_jwt(
            client_email=sa["client_email"],
            private_key_pem=sa["private_key"],
        )
        parts = jwt_tok.split(".")
        self.assertEqual(len(parts), 3)
        self.assertTrue(all(len(p) > 10 for p in parts))

    def test_multi_calendar_write_resolver_respects_categories_and_vault_privacy(self) -> None:
        sources = [
            {
                "calendar_id": 1,
                "name": "Wspólny z Martą",
                "source_type": "google",
                "category": "shared",
                "owner_id": "household",
                "scope": "HOUSEHOLD",
                "access_mode": "read_write",
                "is_default_write": True,
                "enabled": True,
            },
            {
                "calendar_id": 2,
                "name": "Prywatny Przemek",
                "source_type": "google",
                "category": "private",
                "owner_id": "przemek",
                "scope": "PRIVATE:przemek",
                "access_mode": "read_write",
                "is_default_write": True,
                "enabled": True,
            },
            {
                "calendar_id": 3,
                "name": "Służbowy Przemek",
                "source_type": "google",
                "category": "work",
                "owner_id": "przemek",
                "scope": "PRIVATE:przemek",
                "access_mode": "read_write",
                "is_default_write": False,
                "enabled": True,
            },
            {
                "calendar_id": 4,
                "name": "Prywatny Marta",
                "source_type": "google",
                "category": "private",
                "owner_id": "marta",
                "scope": "PRIVATE:marta",
                "access_mode": "read_write",
                "is_default_write": True,
                "enabled": True,
            },
            {
                "calendar_id": 5,
                "name": "Przedszkole ICS",
                "source_type": "ics",
                "category": "family",
                "owner_id": "household",
                "scope": "HOUSEHOLD",
                "access_mode": "read_only",
                "is_default_write": False,
                "enabled": True,
            },
        ]

        # Default for Przemek -> shared HOUSEHOLD default
        c_def = resolve_target_write_calendar(sources, requester_id="przemek", allowed_scopes=("HOUSEHOLD", "PRIVATE:przemek"))
        self.assertEqual(c_def["calendar_id"], 1)

        # Shared hint -> Wspólny z Martą
        c_sh = resolve_target_write_calendar(sources, target_hint="wspólny z Martą", requester_id="przemek")
        self.assertEqual(c_sh["calendar_id"], 1)

        # Private hint for Przemek -> Prywatny Przemek (never Marta's!)
        c_pr = resolve_target_write_calendar(sources, target_hint="mój prywatny", requester_id="przemek")
        self.assertEqual(c_pr["calendar_id"], 2)

        # Work hint -> Służbowy
        c_wk = resolve_target_write_calendar(sources, target_hint="służbowy", requester_id="przemek")
        self.assertEqual(c_wk["calendar_id"], 3)

        # Cross-vault write attempt by Przemek into Marta's private calendar -> PermissionError!
        with self.assertRaises(PermissionError):
            resolve_target_write_calendar(
                sources,
                calendar_id=4,
                requester_id="przemek",
                allowed_scopes=("HOUSEHOLD", "PRIVATE:przemek"),
            )

        # Read-only ICS calendar cannot be written -> ValueError
        with self.assertRaises(ValueError):
            resolve_target_write_calendar(sources, calendar_id=5, requester_id="przemek")


class GoogleCalendarClientMockedTests(unittest.TestCase):
    def test_oauth_discover_create_list_delete_roundtrip(self) -> None:
        requests_seen: list[tuple[str, str, str]] = []

        def fake_http(req: Any, timeout: int) -> tuple[int, bytes]:
            url = req.full_url
            method = req.get_method()
            body = req.data.decode("utf-8") if req.data else ""
            requests_seen.append((method, url, body))
            if "oauth2.googleapis.com/token" in url:
                return 200, json.dumps({"access_token": "tok_live_1", "refresh_token": "ref_1", "expires_in": 3600}).encode()
            if "/users/me/calendarList" in url:
                return 200, json.dumps(
                    {
                        "items": [
                            {"id": "przemek@gmail.com", "summary": "Przemek", "primary": True, "accessRole": "owner", "timeZone": "Europe/Warsaw"},
                            {"id": "shared_marta@group.calendar.google.com", "summary": "Wspólny z Martą", "primary": False, "accessRole": "writer"},
                        ]
                    }
                ).encode()
            if method == "POST" and "/events" in url:
                data = json.loads(body)
                return 200, json.dumps({"id": "gev_42", "summary": data["summary"], "htmlLink": "https://calendar.google.com/ev/42", "location": data.get("location", "")}).encode()
            if method == "GET" and "/events" in url:
                return 200, json.dumps(
                    {
                        "items": [
                            {
                                "id": "gev_42",
                                "summary": "Wizyta u dentysty",
                                "location": "ul. Głogowska 12",
                                "start": {"dateTime": "2026-12-28T15:00:00+01:00"},
                                "end": {"dateTime": "2026-12-28T16:00:00+01:00"},
                                "htmlLink": "https://calendar.google.com/ev/42",
                            }
                        ]
                    }
                ).encode()
            if method == "DELETE" and "/events/gev_42" in url:
                return 204, b""
            raise AssertionError(f"Unexpected request: {method} {url}")

        pg = MagicMock()
        pg.get_calendar_account.return_value = {
            "account_id": 10,
            "auth_type": "oauth2",
            "credentials": {
                "client_id": "cid",
                "client_secret": "csec",
                "refresh_token": "ref_1",
                "access_token": "tok_live_1",
                "token_expiry": 9999999999,
            },
        }

        client = GoogleCalendarClient(http_request=fake_http)
        tok = client.exchange_oauth_code(client_id="cid", client_secret="csec", code="code_abc", redirect_uri="http://localhost")
        self.assertEqual(tok["refresh_token"], "ref_1")

        cals = client.list_remote_calendars(pg, 10)
        self.assertEqual(len(cals), 2)
        self.assertTrue(cals[1]["can_write"])

        src = {
            "calendar_id": 1,
            "name": "Wspólny z Martą",
            "source_type": "google",
            "category": "shared",
            "owner_id": "household",
            "scope": "HOUSEHOLD",
            "access_mode": "read_write",
            "is_work_busy": False,
            "account_id": 10,
            "google_calendar_id": "shared_marta@group.calendar.google.com",
            "timezone": "Europe/Warsaw",
            "color": "#10b981",
        }
        created = client.create_event(
            pg,
            src,
            title="Wizyta u dentysty",
            start="2026-12-28T15:00",
            duration_minutes=45,
            location="ul. Głogowska 12",
        )
        self.assertTrue(created["ok"])
        self.assertEqual(created["google_event_id"], "gev_42")
        self.assertEqual(created["calendar_name"], "Wspólny z Martą")

        evs = client.list_events(
            pg,
            src,
            time_min=dt.datetime(2026, 12, 28, 0, 0),
            time_max=dt.datetime(2026, 12, 30, 0, 0),
        )
        self.assertEqual(len(evs), 1)
        self.assertEqual(evs[0].summary, "Wizyta u dentysty")
        self.assertEqual(evs[0].google_event_id, "gev_42")
        self.assertEqual(evs[0].source_type, "google")

        # Work-busy mode masks Google events too
        wb_src = {**src, "is_work_busy": True, "category": "work", "scope": "PRIVATE:przemek"}
        wb_evs = client.list_events(
            pg,
            wb_src,
            time_min=dt.datetime(2026, 12, 28, 0, 0),
            time_max=dt.datetime(2026, 12, 30, 0, 0),
        )
        self.assertEqual(wb_evs[0].summary, "Spotkanie służbowe (zajęty termin)")
        self.assertEqual(wb_evs[0].location, "")

        deleted = client.delete_event(pg, src, "gev_42")
        self.assertTrue(deleted["ok"])


class TurnHandlerRouterAndMcpCalendarTests(unittest.TestCase):
    def test_classifier_routes_calendar_write_to_local_ha_and_read_to_context(self) -> None:
        clf = AdaptiveQueryClassifier(seed=True)
        d_write = clf.classify("Dodaj do wspólnego kalendarza z Martą wizytę u dentysty jutro o 15:00")
        self.assertEqual(d_write.target, RouteTarget.LOCAL_HA)

        d_priv = clf.classify("Wpisz w mój prywatny kalendarz spotkanie z prawnikiem w piątek o 10")
        self.assertEqual(d_priv.target, RouteTarget.LOCAL_HA)

        d_read = clf.classify("Co mam jutro w kalendarzu?")
        self.assertNotEqual(d_read.target, RouteTarget.LOCAL_HA)

    def test_turn_handler_creates_calendar_event_for_resident_and_blocks_guest(self) -> None:
        fake_llm = MagicMock()
        fake_llm.run_skill.return_value = {
            "choices": [
                {
                    "message": {
                        "content": "",
                        "tool_calls": [
                            {
                                "function": {
                                    "name": "create_calendar_event",
                                    "arguments": json.dumps(
                                        {
                                            "title": "Wizyta u dentysty",
                                            "start": "2026-12-28T15:00",
                                            "calendar": "wspolny",
                                            "location": "ul. Głogowska 12",
                                        }
                                    ),
                                }
                            }
                        ],
                    }
                }
            ]
        }
        fake_cal = MagicMock()
        fake_cal.create_event.return_value = {
            "ok": True,
            "google_event_id": "gev_99",
            "title": "Wizyta u dentysty",
            "start": "2026-12-28T15:00:00+01:00",
            "calendar_name": "Wspólny z Martą",
            "scope": "HOUSEHOLD",
        }
        invalidated = []
        th = TurnHandler(
            local_llm=fake_llm,
            safety=build_default_safety_policy(),
            calendar=fake_cal,
            ha_tools_schema=DEFAULT_HA_TOOLS_SCHEMA,
            on_calendar_changed=lambda: invalidated.append(True),
        )
        priv_solo = PrivacyState(mode=HouseMode.SOLO_PRZEMEK, present_ids=frozenset({"przemek"}))

        res_ok = th.handle_turn(
            question="Dodaj do wspólnego kalendarza wizytę u dentysty jutro o 15:00",
            requester_id="przemek",
            speaker_name="Przemek",
            zone="biuro",
            channel="public",
            privacy=priv_solo,
            voice_access="full",
        )
        self.assertEqual(res_ok.route, RouteTarget.LOCAL_HA)
        self.assertEqual(len(res_ok.tool_results), 1)
        self.assertIn("Wizyta u dentysty", res_ok.text)
        self.assertIn("Wspólny z Martą", res_ok.text)
        self.assertEqual(len(invalidated), 1)
        fake_cal.create_event.assert_called_once()

        # Child/guest (`voice_access='none'`) must be HARD BLOCKED from creating calendar events
        fake_cal.create_event.reset_mock()
        res_blk = th.handle_turn(
            question="Dodaj do kalendarza imprezę jutro o 18:00",
            requester_id="romek",
            speaker_name="Romek",
            zone="salon",
            channel="public",
            privacy=PrivacyState(mode=HouseMode.FAMILY, present_ids=frozenset({"romek"})),
            voice_access="none",
        )
        self.assertEqual(res_blk.backend, "policy_block")
        self.assertTrue(res_blk.blocked_tools)
        fake_cal.create_event.assert_not_called()

    def test_mcp_create_calendar_event_respects_read_only_and_household_scope(self) -> None:
        fake_cal = MagicMock()
        fake_cal.create_event.return_value = {"ok": True, "google_event_id": "m1", "title": "Test MCP", "calendar_name": "Wspólny"}
        ctx = MagicMock()
        ctx.debug_mode = False
        ctx.proactive_monitor.calendar = fake_cal
        ctx.hot_cache = MagicMock()

        cfg_rw = normalize_mcp_config({"enabled": True, "read_only": False, "allow_vaults": False, "token": "alfred_mcp_t1"})
        mcp_rw = AlfredMemoryMCPServer(ctx, config_provider=lambda: cfg_rw)
        out = mcp_rw.call_tool("alfred_create_calendar_event", {"title": "Test MCP", "start": "2026-12-28T10:00"})
        self.assertFalse(out["isError"])
        # Vaults disabled => allowed_scopes must ONLY be HOUSEHOLD!
        kwargs = fake_cal.create_event.call_args.kwargs
        self.assertEqual(kwargs["allowed_scopes"], ("HOUSEHOLD",))

        cfg_ro = normalize_mcp_config({"enabled": True, "read_only": True, "allow_vaults": False, "token": "alfred_mcp_t1"})
        mcp_ro = AlfredMemoryMCPServer(ctx, config_provider=lambda: cfg_ro)
        out_ro = mcp_ro.call_tool("alfred_create_calendar_event", {"title": "Test RO", "start": "2026-12-28T10:00"})
        self.assertTrue(out_ro["isError"])

    def test_admin_ui_kalendarze_section_under_sources_and_wired_in_js(self) -> None:
        base = Path(__file__).resolve().parents[1] / "admin_static"
        html_txt = (base / "index.html").read_text(encoding="utf-8")
        ws_js = (base / "workspace.js").read_text(encoding="utf-8")

        # Sidebar nav item is placed directly in "Źródła i Integracje"
        idx_group = html_txt.index("Źródła i Integracje")
        idx_cal_nav = html_txt.index('data-tab="calendars"')
        idx_sys_group = html_txt.index('<div class="nav-group-label">System</div>')
        self.assertTrue(idx_group < idx_cal_nav < idx_sys_group)

        for dom_id in (
            "tab-calendars",
            "cal-sources-tbody",
            "cal-src-name",
            "cal-src-type",
            "cal-src-category",
            "cal-src-scope",
            "cal-src-access-mode",
            "cal-src-ics-url",
            "btn-cal-src-save",
            "cal-accounts-list",
            "gcal-oauth-json",
            "btn-gcal-oauth-init",
            "gcal-oauth-code",
            "btn-gcal-oauth-complete",
            "gcal-sa-json",
            "btn-gcal-sa-save",
            "cal-ev-create-form",
            "cal-ev-calendar",
            "cal-ev-filter-bucket",
            "cal-events-tbody",
        ):
            self.assertIn(f'id="{dom_id}"', html_txt, f"Missing id={dom_id} in index.html")
            self.assertIn(f"#{dom_id}", ws_js, f"Missing #{dom_id} in workspace.js")

        app_js = (base / "app.js").read_text(encoding="utf-8")
        ext_js = (base / "extensions.js").read_text(encoding="utf-8")
        lk_js = (base / "list_kit.js").read_text(encoding="utf-8")
        self.assertIn('id="pro-upcoming-days"', html_txt)
        self.assertIn("#pro-upcoming-days", app_js)
        self.assertIn("describeCalendarTimingClient", app_js)
        self.assertIn("cal-day-group-row", app_js)
        self.assertIn("cal-day-group-row", ws_js)
        self.assertIn("describeCalendarTimingClient", ext_js)
        for key in ("today", "tomorrow", "this_week", "next_week", "next_30"):
            self.assertIn(f'key: "{key}"', lk_js)


class CalendarRelativeDayFormattingTests(unittest.TestCase):
    def test_describe_event_timing_all_relative_buckets_and_year_rollover(self) -> None:
        # Monday, Dec 28 2026 at 15:00
        now = dt.datetime(2026, 12, 28, 15, 0, 0)

        # 1. Today timed (upcoming)
        t_today = describe_event_timing(dt.datetime(2026, 12, 28, 18, 0), dt.datetime(2026, 12, 28, 19, 30), now=now)
        self.assertEqual(t_today["day_bucket"], "today")
        self.assertEqual(t_today["relative_label"], "Dzisiaj")
        self.assertEqual(t_today["date_short"], "pon. 28.12")
        self.assertEqual(t_today["time_label"], "18:00–19:30")

        # 2. Today ongoing timed
        t_now = describe_event_timing(dt.datetime(2026, 12, 28, 14, 30), dt.datetime(2026, 12, 28, 16, 0), now=now)
        self.assertEqual(t_now["day_bucket"], "today")
        self.assertEqual(t_now["relative_label"], "Trwa teraz")
        self.assertTrue(t_now["is_ongoing"])

        # 3. Ongoing multi-day all-day event (started Sun Dec 27, exclusive DTEND Tue Dec 29 => Sun–Mon)
        t_ong = describe_event_timing(
            dt.datetime(2026, 12, 27, 0, 0),
            dt.datetime(2026, 12, 29, 0, 0),
            all_day=True,
            now=now,
        )
        self.assertEqual(t_ong["day_bucket"], "today")
        self.assertEqual(t_ong["relative_label"], "Trwa dziś")
        self.assertEqual(t_ong["span_days"], 2)
        self.assertEqual(t_ong["end_date_inclusive"], "2026-12-28")
        self.assertTrue(t_ong["is_ongoing"])

        # 4. Tomorrow (Tue Dec 29)
        t_tom = describe_event_timing(dt.datetime(2026, 12, 29, 10, 0), dt.datetime(2026, 12, 29, 11, 35), now=now)
        self.assertEqual(t_tom["day_bucket"], "tomorrow")
        self.assertEqual(t_tom["relative_label"], "Jutro")
        self.assertEqual(t_tom["date_short"], "wt. 29.12")
        self.assertIn("Jutro (wtorek, 29.12)", t_tom["bucket_label"])

        # 5. Pojutrze (Wed Dec 30, same week)
        t_poj = describe_event_timing(dt.datetime(2026, 12, 30, 12, 0), now=now)
        self.assertEqual(t_poj["day_bucket"], "this_week")
        self.assertEqual(t_poj["relative_label"], "Pojutrze")
        self.assertEqual(t_poj["bucket_label"], "W tym tygodniu")

        # 6. Later this week (Fri Jan 1, 2027 — STILL ISO week 0 of Mon Dec 28!)
        t_wk0 = describe_event_timing(dt.datetime(2027, 1, 1, 12, 0), now=now)
        self.assertEqual(t_wk0["day_bucket"], "this_week")
        self.assertEqual(t_wk0["relative_label"], "W tym tyg.")
        self.assertEqual(t_wk0["week_diff"], 0)
        self.assertIn("2027", t_wk0["date_short"])

        # 7. Next week (Mon Jan 4, 2027 — week_diff == 1)
        t_wk1 = describe_event_timing(dt.datetime(2027, 1, 4, 9, 0), now=now)
        self.assertEqual(t_wk1["day_bucket"], "next_week")
        self.assertEqual(t_wk1["relative_label"], "Za tydzień")
        self.assertEqual(t_wk1["week_diff"], 1)
        self.assertIn("04.01–10.01", t_wk1["bucket_label"])

        # 8. In 2 weeks multi-day all-day (Mon Jan 11 -> exclusive Thu Jan 14 => Mon–Wed 11–13.01.2027, 3 dni)
        t_wk2 = describe_event_timing(
            dt.datetime(2027, 1, 11, 0, 0),
            dt.datetime(2027, 1, 14, 0, 0),
            all_day=True,
            now=now,
        )
        self.assertEqual(t_wk2["day_bucket"], "in_2_weeks")
        self.assertEqual(t_wk2["relative_label"], "Za 2 tyg.")
        self.assertEqual(t_wk2["span_days"], 3)
        self.assertEqual(t_wk2["end_date_inclusive"], "2027-01-13")
        self.assertEqual(t_wk2["date_short"], "pon.–śr. 11–13.01.2027")
        self.assertEqual(t_wk2["time_label"], "cały dzień (3 dni)")

        # 9. Sunday -> Tuesday edge case: both Pojutrze AND next ISO week
        sun_now = dt.datetime(2027, 1, 3, 14, 0)
        t_sun_tue = describe_event_timing(dt.datetime(2027, 1, 5, 10, 0), now=sun_now)
        self.assertEqual(t_sun_tue["day_bucket"], "next_week")
        self.assertEqual(t_sun_tue["relative_label"], "Pojutrze (za tydz.)")
        self.assertEqual(t_sun_tue["week_diff"], 1)

    def test_event_in_window_preserves_today_all_day_ongoing_and_last_day_evening(self) -> None:
        ref = dt.datetime(2026, 12, 28, 15, 0, 0)
        win_start = ref - dt.timedelta(hours=1)
        win_end = dt.datetime(2026, 12, 30, 23, 59, 59)

        ev_today_all_day = CalendarEvent(
            uid="a1", summary="Urlop dziś", start=dt.datetime(2026, 12, 28, 0, 0),
            end=dt.datetime(2026, 12, 29, 0, 0), all_day=True,
        )
        ev_yest_all_day = CalendarEvent(
            uid="a0", summary="Urlop wczoraj", start=dt.datetime(2026, 12, 27, 0, 0),
            end=dt.datetime(2026, 12, 28, 0, 0), all_day=True,
        )
        ev_multiday_ongoing = CalendarEvent(
            uid="a2", summary="Wyjazd", start=dt.datetime(2026, 12, 26, 0, 0),
            end=dt.datetime(2026, 12, 30, 0, 0), all_day=True,
        )
        ev_last_evening = CalendarEvent(
            uid="e1", summary="Kolacja", start=dt.datetime(2026, 12, 30, 22, 0),
            end=dt.datetime(2026, 12, 30, 23, 0), all_day=False,
        )

        self.assertTrue(_event_in_window(ev_today_all_day, ref=ref, win_start=win_start, win_end=win_end))
        self.assertFalse(_event_in_window(ev_yest_all_day, ref=ref, win_start=win_start, win_end=win_end))
        self.assertTrue(_event_in_window(ev_multiday_ongoing, ref=ref, win_start=win_start, win_end=win_end))
        self.assertTrue(_event_in_window(ev_last_evening, ref=ref, win_start=win_start, win_end=win_end))

    def test_proactive_preview_suppresses_all_day_departure_and_attaches_day_labels(self) -> None:
        now = dt.datetime(2026, 12, 28, 15, 0, 0)
        fake_cal = MagicMock()
        fake_cal.has_sources.return_value = True
        fake_cal.redis_client = None
        fake_cal.upcoming_events.return_value = [
            CalendarEvent(
                uid="ad1",
                summary="Przemek: Warszawa",
                start=dt.datetime(2027, 1, 11, 0, 0),
                end=dt.datetime(2027, 1, 14, 0, 0),
                all_day=True,
                location="Warszawa",
                scope="HOUSEHOLD",
                calendar_name="Wspólny",
            ),
            CalendarEvent(
                uid="tm1",
                summary="Databricks exam",
                start=dt.datetime(2026, 12, 29, 10, 0),
                end=dt.datetime(2026, 12, 29, 11, 35),
                all_day=False,
                location="",
                scope="HOUSEHOLD",
                calendar_name="Wspólny",
            ),
        ]
        mon = ProactiveMonitor(
            broker=MagicMock(spec=NotificationBroker),
            travel=TravelTimeEstimator(),
            calendar=fake_cal,
        )
        items = mon.preview_upcoming_schedule(now=now, include_vaults=True, days=14)
        self.assertEqual(len(items), 2)
        # Tomorrow comes before in_2_weeks
        self.assertEqual(items[0]["title"], "Databricks exam")
        self.assertEqual(items[0]["day_bucket"], "tomorrow")
        self.assertEqual(items[0]["relative_label"], "Jutro")
        self.assertEqual(items[0]["time_label"], "10:00–11:35")

        # Multi-day all-day event has no fake 23:30 departure time!
        self.assertEqual(items[1]["title"], "Przemek: Warszawa")
        self.assertEqual(items[1]["day_bucket"], "in_2_weeks")
        self.assertEqual(items[1]["relative_label"], "Za 2 tyg.")
        self.assertEqual(items[1]["leave_hhmm"], "")
        self.assertIsNone(items[1]["minutes_until_departure"])
        self.assertEqual(items[1]["span_days"], 3)

    def test_hot_memory_cache_agenda_keeps_today_all_day_and_adds_when_human(self) -> None:
        now = dt.datetime(2026, 12, 28, 15, 0, 0)
        snap = {
            "calendar": [
                {
                    "title": "Dzień wolny",
                    "due_at": "2026-12-28T00:00:00",
                    "end_at": "2026-12-29T00:00:00",
                    "all_day": True,
                    "scope": "HOUSEHOLD",
                    "calendar_name": "Wspólny",
                },
                {
                    "title": "Kolacja sylwestrowa",
                    "due_at": "2026-12-31T20:00:00",
                    "end_at": "2026-12-31T23:00:00",
                    "all_day": False,
                    "scope": "HOUSEHOLD",
                    "calendar_name": "Wspólny",
                },
            ],
            "reminders": [],
            "digests": [],
        }
        items, digests = HotMemoryCache(redis_client=None).filter_agenda_from_snapshot(
            snap,
            allowed_scopes=("HOUSEHOLD",),
            horizon_days=3,
            now=now,
        )
        self.assertEqual(len(digests), 0)
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0]["relative_label"], "Dzisiaj")
        self.assertIn("Dzisiaj", items[0]["when_human"])
        self.assertEqual(items[1]["relative_label"], "W tym tyg.")
        self.assertIn("czw. 31.12", items[1]["when_human"])


if __name__ == "__main__":
    unittest.main()

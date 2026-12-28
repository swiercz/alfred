"""Unit & Live tests for Alfred Proactive Notification Broker, Travel Time Estimator (+dojazd),
HouseMode -> Signal Fallback, Calendar/Reminder/Urgent Digest Monitor, and Admin API."""

from __future__ import annotations

import datetime as dt
import json
import os
import tempfile
import threading
import unittest
import urllib.request
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

from audio.tts import MockTTSBackend, StreamingTTSSynthesizer
from orchestrator.admin_server import AlfredAdminContext, DockerUnixClient, create_server
from orchestrator.connectors import CalendarConnector, CalendarEvent, SignalConnector, parse_calendar_feed_spec, parse_ics_events
from orchestrator.message_bridges import (
    ArchivedChatMessage,
    MatrixReadOnlyClient,
    MatrixReadOnlyIngestor,
    is_resident_1to1_chat,
    parse_deadline_date,
)
from orchestrator.persons import PersonProfile, PersonRegistry
from orchestrator.privacy import HouseMode, PrivacyState
from orchestrator.proactive import (
    HOUSEHOLD_GROUP_TARGET,
    NotificationBroker,
    ProactiveAlert,
    ProactiveMonitor,
    TravelTimeEstimator,
    evaluate_voice_channel,
    is_household_or_child_topic,
    is_in_quiet_hours,
)
from orchestrator.signal_worker import (
    SignalChatWorker,
    load_signal_chat_config,
    resolve_household_signal_group,
    save_signal_chat_config,
)
from orchestrator.storage import PostgresStore

LIVE = os.environ.get("ALFRED_LIVE_TESTS") == "1"


class _FakeSignal:
    dry_run = False

    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []

    def send_message(self, recipient: str, message: str) -> dict[str, Any]:
        self.sent.append((recipient, message))
        return {"status": "ok", "http": 201}


class _FakeProactivePG:
    def __init__(self) -> None:
        self.notifications: list[dict[str, Any]] = []
        self.reminders: list[dict[str, Any]] = []
        self.urgent_digests: list[dict[str, Any]] = []
        self.bridge_health: list[dict[str, Any]] = []
        self._dedup: set[str] = set()

    def load_router_examples(self) -> list[tuple[str, str, str]]:
        return []

    def log_egress(self, _rec: Any) -> None:
        pass

    def notification_exists_dedup(self, dedup_key: str, *, within_hours: int = 24) -> bool:
        return dedup_key in self._dedup

    def log_notification(self, **kwargs: Any) -> int:
        nid = len(self.notifications) + 1
        row = {"id": nid, "ts": dt.datetime.now().isoformat(), **kwargs, "recipient": kwargs.get("recipient_person_id")}
        self.notifications.append(row)
        if kwargs.get("dedup_key") and kwargs.get("status") in ("sent", "dry_run", "suppressed"):
            self._dedup.add(str(kwargs["dedup_key"]))
        return nid

    def list_notifications(self, *, limit: int = 50, include_vaults: bool = False, source: str | None = None) -> list[dict[str, Any]]:
        out = []
        for n in reversed(self.notifications):
            if source and n.get("source") != source:
                continue
            sc = str(n.get("scope") or "HOUSEHOLD")
            red = sc.startswith("PRIVATE:") and not include_vaults
            out.append({
                **n,
                "title": "[Prywatne powiadomienie z sejfu]" if red else n.get("title"),
                "message": "[Ukryte]" if red else n.get("message"),
                "redacted": red,
            })
        return out[:limit]

    def create_reminder(self, **kwargs: Any) -> dict[str, Any]:
        rid = len(self.reminders) + 1
        rec = {
            "id": rid,
            "title": kwargs["title"],
            "details": kwargs.get("details", ""),
            "due_at": kwargs["due_at"].isoformat() if isinstance(kwargs["due_at"], dt.datetime) else kwargs["due_at"],
            "due_dt": kwargs["due_at"],
            "location": kwargs.get("location", ""),
            "travel_minutes": kwargs.get("travel_minutes"),
            "lead_minutes": kwargs.get("lead_minutes", 15),
            "recipient": kwargs.get("recipient_person_id", "household"),
            "scope": kwargs.get("scope", "HOUSEHOLD"),
            "flags": list(kwargs.get("flags") or []),
            "severity": kwargs.get("severity", "urgent"),
            "source": kwargs.get("source", "manual"),
            "status": "pending",
        }
        self.reminders.append(rec)
        return {k: v for k, v in rec.items() if k != "due_dt"}

    def list_reminders(self, *, include_done: bool = False, include_vaults: bool = False, limit: int = 80) -> list[dict[str, Any]]:
        out = []
        for r in self.reminders:
            if not include_done and r["status"] in ("done", "dismissed"):
                continue
            if not include_vaults and r["scope"] != "HOUSEHOLD":
                continue
            out.append({k: v for k, v in r.items() if k != "due_dt"})
        return out[:limit]

    def fetch_pending_reminders(self, *, horizon_hours: int = 24) -> list[dict[str, Any]]:
        return [
            {**r, "due_at": r["due_dt"]}
            for r in self.reminders
            if r["status"] in ("pending", "prep_sent")
        ]

    def update_reminder_status(self, reminder_id: int, status: str) -> bool:
        for r in self.reminders:
            if r["id"] == reminder_id:
                r["status"] = status
                return True
        return False

    def delete_reminder(self, reminder_id: int) -> bool:
        before = len(self.reminders)
        self.reminders = [r for r in self.reminders if r["id"] != reminder_id]
        return len(self.reminders) < before

    def recent_urgent_digests_all_scopes(self, *, hours: int = 6, limit: int = 20) -> list[dict[str, Any]]:
        return list(self.urgent_digests)[:limit]

    def admin_recent_audit(self, **_kw: Any) -> dict[str, list[dict[str, Any]]]:
        return {"bridge_health": list(self.bridge_health)}


class _FakeRedisSimple:
    def __init__(self) -> None:
        self.kv: dict[str, str] = {}
        self.sets: dict[str, set[str]] = {}

    def get(self, k: str) -> str | None:
        return self.kv.get(k)

    def set(self, k: str, v: str, **_kw: Any) -> None:
        self.kv[k] = v

    def sadd(self, k: str, v: str) -> None:
        self.sets.setdefault(k, set()).add(v)

    def srem(self, k: str, v: str) -> None:
        self.sets.setdefault(k, set()).discard(v)

    def smembers(self, k: str) -> set[str]:
        return set(self.sets.get(k, set()))


class TestProactiveUnit(unittest.TestCase):
    def test_quiet_hours_overnight_and_same_day(self) -> None:
        self.assertTrue(is_in_quiet_hours(dt.datetime(2026, 12, 26, 23, 15), "22:00-07:00"))
        self.assertTrue(is_in_quiet_hours(dt.datetime(2026, 12, 26, 6, 45), "22:00-07:00"))
        self.assertFalse(is_in_quiet_hours(dt.datetime(2026, 12, 26, 14, 0), "22:00-07:00"))
        self.assertFalse(is_in_quiet_hours(dt.datetime(2026, 12, 26, 23, 30), "off"))
        self.assertTrue(is_in_quiet_hours(dt.datetime(2026, 12, 26, 14, 0), "13:00-15:00"))

    def test_voice_vs_signal_channel_policy_matrix(self) -> None:
        day_time = dt.datetime(2026, 12, 26, 14, 0)
        night_time = dt.datetime(2026, 12, 26, 23, 30)
        zones = {"biuro": {"przemek"}, "salon": {"marta"}}

        # 1. FAMILY + day + HOUSEHOLD -> Voice only (no redundant Signal spam)
        d_fam = evaluate_voice_channel(
            PrivacyState(mode=HouseMode.FAMILY, present_ids=frozenset({"przemek", "marta"})),
            ha_house_mode="day", quiet_hours="22:00-07:00", now=day_time,
            recipient="household", scope="HOUSEHOLD", occupied_zones=zones,
        )
        self.assertTrue(d_fam.allow_voice)
        self.assertEqual(d_fam.chosen_channel, "voice")
        self.assertEqual(d_fam.signal_recipients, ())

        # 2. SOLO_PRZEMEK + HOUSEHOLD -> Voice for Przemek in biuro + SINGLE Signal message to household group!
        d_solo_hh = evaluate_voice_channel(
            PrivacyState(mode=HouseMode.SOLO_PRZEMEK, present_ids=frozenset({"przemek"})),
            ha_house_mode="day", quiet_hours="22:00-07:00", now=day_time,
            recipient="household", scope="HOUSEHOLD", occupied_zones={"biuro": {"przemek"}},
        )
        self.assertTrue(d_solo_hh.allow_voice)
        self.assertEqual(d_solo_hh.target_zone, "biuro")
        self.assertEqual(d_solo_hh.chosen_channel, "voice+signal")
        self.assertEqual(d_solo_hh.signal_recipients, (HOUSEHOLD_GROUP_TARGET,))

        # 3. Vault PRIVATE:przemek in FAMILY -> NEVER voice! Strictly Signal to Przemek only!
        d_vault_block = evaluate_voice_channel(
            PrivacyState(mode=HouseMode.FAMILY, present_ids=frozenset({"przemek", "marta"})),
            ha_house_mode="day", quiet_hours="22:00-07:00", now=day_time,
            recipient="przemek", scope="PRIVATE:przemek",
        )
        self.assertFalse(d_vault_block.allow_voice)
        self.assertEqual(d_vault_block.fallback_reason, "vault_scope_mismatch")
        self.assertEqual(d_vault_block.signal_recipients, ("przemek",))

        # 4. Vault PRIVATE:przemek in SOLO_PRZEMEK -> Voice allowed!
        d_vault_ok = evaluate_voice_channel(
            PrivacyState(mode=HouseMode.SOLO_PRZEMEK, present_ids=frozenset({"przemek"})),
            ha_house_mode="day", quiet_hours="22:00-07:00", now=day_time,
            recipient="przemek", scope="PRIVATE:przemek", occupied_zones={"biuro": {"przemek"}},
        )
        self.assertTrue(d_vault_ok.allow_voice)
        self.assertEqual(d_vault_ok.target_zone, "biuro")
        self.assertEqual(d_vault_ok.signal_recipients, ())

        # 5. GUESTS -> Signal fallback to SINGLE household group (NEVER duplicated to 2 individual 1:1 chats!)
        d_guests = evaluate_voice_channel(
            PrivacyState(mode=HouseMode.GUESTS, present_ids=frozenset({"przemek", "marta", "guest_1"})),
            ha_house_mode="day", quiet_hours="22:00-07:00", now=day_time,
            recipient="household", scope="HOUSEHOLD",
        )
        self.assertFalse(d_guests.allow_voice)
        self.assertEqual(d_guests.fallback_reason, "guests_present")
        self.assertEqual(d_guests.signal_recipients, (HOUSEHOLD_GROUP_TARGET,))

        d_guests_pub = evaluate_voice_channel(
            PrivacyState(mode=HouseMode.GUESTS, present_ids=frozenset({"przemek", "marta", "guest_1"})),
            ha_house_mode="day", quiet_hours="22:00-07:00", now=day_time,
            recipient="household", scope="HOUSEHOLD", flags=("PUBLIC",),
        )
        self.assertTrue(d_guests_pub.allow_voice)

        # 6. REMOTE_AUDIENCE (call in progress) -> ALWAYS Signal!
        d_call = evaluate_voice_channel(
            PrivacyState(mode=HouseMode.SOLO_PRZEMEK, present_ids=frozenset({"przemek"}), remote_audience=True),
            ha_house_mode="day", quiet_hours="22:00-07:00", now=day_time,
            recipient="przemek", scope="HOUSEHOLD",
        )
        self.assertFalse(d_call.allow_voice)
        self.assertEqual(d_call.fallback_reason, "remote_audience")

        # 7. Private mode -> ALWAYS Signal!
        d_priv = evaluate_voice_channel(
            PrivacyState(mode=HouseMode.SOLO_PRZEMEK, present_ids=frozenset({"przemek"}), private_mode=True),
            ha_house_mode="day", quiet_hours="22:00-07:00", now=day_time,
            recipient="przemek", scope="HOUSEHOLD",
        )
        self.assertFalse(d_priv.allow_voice)
        self.assertEqual(d_priv.fallback_reason, "private_mode")

        # 8. HA movie / night mode & quiet hours -> Signal (critical bypasses quiet/movie!)
        d_movie = evaluate_voice_channel(
            PrivacyState(mode=HouseMode.FAMILY, present_ids=frozenset({"przemek", "marta"})),
            ha_house_mode="movie", quiet_hours="22:00-07:00", now=day_time,
            recipient="household", scope="HOUSEHOLD",
        )
        self.assertFalse(d_movie.allow_voice)
        self.assertEqual(d_movie.fallback_reason, "ha_house_mode:movie")

        d_qh = evaluate_voice_channel(
            PrivacyState(mode=HouseMode.FAMILY, present_ids=frozenset({"przemek", "marta"})),
            ha_house_mode="day", quiet_hours="22:00-07:00", now=night_time,
            recipient="household", scope="HOUSEHOLD",
        )
        self.assertFalse(d_qh.allow_voice)
        self.assertEqual(d_qh.fallback_reason, "quiet_hours")

        d_crit = evaluate_voice_channel(
            PrivacyState(mode=HouseMode.FAMILY, present_ids=frozenset({"przemek", "marta"})),
            ha_house_mode="night", quiet_hours="22:00-07:00", now=night_time,
            recipient="household", scope="HOUSEHOLD", severity="critical",
        )
        self.assertTrue(d_crit.allow_voice)

        # 9. EMPTY & STRANGERS & CHILDREN_PRESENT + HIDE_FROM_CHILDREN -> Signal
        d_empty = evaluate_voice_channel(
            PrivacyState(mode=HouseMode.EMPTY, present_ids=frozenset()),
            ha_house_mode="day", quiet_hours="off", now=day_time,
        )
        self.assertEqual(d_empty.fallback_reason, "house_empty")

        d_child = evaluate_voice_channel(
            PrivacyState(mode=HouseMode.FAMILY, present_ids=frozenset({"przemek", "marta", "romek"}), children_present=True),
            ha_house_mode="day", quiet_hours="off", now=day_time,
            flags=("HIDE_FROM_CHILDREN",),
        )
        self.assertEqual(d_child.fallback_reason, "children_present")

    def test_travel_time_estimator_online_known_fallback_and_osrm(self) -> None:
        est_engine = TravelTimeEstimator(
            home_location="52.4064,16.9252",
            known_places={"przedszkole": 10, "przedszkole maple bear": 12, "dworzec": 22},
            default_travel_minutes=20,
            departure_buffer_minutes=10,
            provider="static",
        )
        # Online / empty
        self.assertTrue(est_engine.estimate("").is_online)
        self.assertTrue(est_engine.estimate("https://meet.google.com/xyz").is_online)
        self.assertTrue(est_engine.estimate("Zoom call").is_online)
        self.assertEqual(est_engine.estimate("Online").total_lead_minutes, 0)

        # Known place match (longest key 'przedszkole maple bear' beats 'przedszkole')
        kp = est_engine.estimate("Przedszkole Maple Bear Poznań")
        self.assertEqual(kp.source, "known_place")
        self.assertEqual(kp.minutes, 12)
        self.assertEqual(kp.total_lead_minutes, 22)

        # Manual override
        man = est_engine.estimate("ul. Nieznana 5", manual_minutes=35)
        self.assertEqual(man.source, "manual")
        self.assertEqual(man.minutes, 35)
        self.assertEqual(man.total_lead_minutes, 45)

        # Fallback estimate
        fb = est_engine.estimate("ul. Głogowska 12, Poznań")
        self.assertEqual(fb.source, "estimated")
        self.assertEqual(fb.minutes, 20)

        # OSRM live route mocked & cached
        osrm_engine = TravelTimeEstimator(
            home_location="52.4064,16.9252",
            known_places={},
            default_travel_minutes=20,
            departure_buffer_minutes=10,
            provider="osrm",
        )
        with patch.object(osrm_engine, "_query_osrm_minutes", return_value=27) as mock_osrm:
            r1 = osrm_engine.estimate("ul. Święty Marcin 80, Poznań")
            r2 = osrm_engine.estimate("ul. Święty Marcin 80, Poznań")
            self.assertEqual(r1.source, "osrm")
            self.assertEqual(r1.minutes, 27)
            self.assertEqual(r2.minutes, 27)
            self.assertEqual(mock_osrm.call_count, 1)  # cached!

    def test_broker_voice_delivery_failsafe_signal_fallback_and_dedup(self) -> None:
        pg = _FakeProactivePG()
        sig = _FakeSignal()
        voiced: list[tuple[str, str]] = []
        tts = StreamingTTSSynthesizer(MockTTSBackend())

        broker = NotificationBroker(
            pg=pg,
            signal_connector=sig,  # type: ignore[arg-type]
            tts=tts,
            on_voice=lambda z, res: voiced.append((z, res.text)),
            privacy_provider=lambda _z=None: PrivacyState(mode=HouseMode.FAMILY, present_ids=frozenset({"przemek", "marta"})),
            occupied_zones_provider=lambda: {"salon": {"przemek", "marta"}},
            ha_house_mode_provider=lambda: "day",
            resident_phones_provider=lambda: {"przemek": "+48665763670", "marta": "+48517459221"},
            quiet_hours_provider=lambda: "22:00-07:00",
        )
        day_dt = dt.datetime(2026, 12, 26, 15, 0)
        alert = ProactiveAlert(
            source="calendar",
            title="Dentysta (16:00)",
            spoken_text="Pora wyjść do dentysty o 16:00.",
            signal_text="🚗 Pora wyjść: Dentysta (16:00)",
            dedup_key="cal:dent1:leave_now",
        )
        r1 = broker.dispatch(alert, now=day_dt)
        self.assertTrue(r1.delivered)
        self.assertEqual(r1.channel, "voice")
        self.assertEqual(len(voiced), 1)
        self.assertEqual(len(sig.sent), 0)

        # Duplicate dedup_key MUST NOT fire again!
        r_dup = broker.dispatch(alert, now=day_dt)
        self.assertTrue(r_dup.deduplicated)
        self.assertEqual(len(voiced), 1)

        # Fail-safe: when voice output raises an exception, broker MUST fall back to Signal!
        def _broken_voice(_z: str, _res: Any) -> None:
            raise OSError("Wyse audio offline")

        broker.on_voice = _broken_voice
        alert2 = ProactiveAlert(
            source="reminder",
            title="Odbiór paczki",
            spoken_text="Odbierz paczkę.",
            signal_text="📦 Odbierz paczkę przed 18:00.",
            recipient="przemek",
            dedup_key="rem:paczka:1",
        )
        r_fb = broker.dispatch(alert2, now=day_dt)
        self.assertTrue(r_fb.delivered)
        self.assertEqual(r_fb.channel, "signal")
        self.assertEqual(r_fb.fallback_reason, "voice_delivery_failed")
        self.assertEqual(sig.sent, [("+48665763670", "📦 Odbierz paczkę przed 18:00.")])

    def test_proactive_monitor_calendar_travel_work_busy_reminders_and_urgent_digest(self) -> None:
        pg = _FakeProactivePG()
        sig = _FakeSignal()
        voiced: list[tuple[str, str]] = []
        now = dt.datetime(2026, 12, 26, 14, 30)

        # Mocked events:
        # 1) Dentist in 30 min (15:00), physical location (20m travel + 10m buffer -> leave NOW at 14:30!)
        # 2) Work busy in 10 min (14:40), must NEVER expose title/location!
        ics_hh = (
            "BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nUID:dent-1\r\n"
            "DTSTART:20261226T150000\r\nSUMMARY:Dentysta\r\nLOCATION:ul. Głogowska 12\r\n"
            "END:VEVENT\r\nEND:VCALENDAR\r\n"
        )
        ics_work = (
            "BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nUID:work-1\r\n"
            "DTSTART:20261226T144000\r\nSUMMARY:CONFIDENTIAL BOARD REVIEW\r\nLOCATION:Secret HQ\r\n"
            "END:VEVENT\r\nEND:VCALENDAR\r\n"
        )
        evs_hh = parse_ics_events(ics_hh, owner="household", scope="HOUSEHOLD", is_work_busy=False)
        evs_wb = parse_ics_events(ics_work, owner="przemek", scope="PRIVATE:przemek", is_work_busy=True)
        self.assertNotIn("CONFIDENTIAL", evs_wb[0].summary)
        self.assertEqual(evs_wb[0].location, "")
        self.assertEqual(parse_calendar_feed_spec("work_busy:https://cal.test/w.ics")[3], True)

        fake_cal = MagicMock(spec=CalendarConnector)
        fake_cal.ics_urls = ("https://cal.test/hh.ics", "work_busy:https://cal.test/w.ics")
        fake_cal.upcoming_events.return_value = evs_hh + evs_wb

        # Add a pending reminder due in 25 min at Przedszkole (known place = 10 min + 10 min buffer -> leave in 5 min -> prep!)
        pg.create_reminder(
            title="Odbiór Romka",
            due_at=now + dt.timedelta(minutes=30),  # 15:00, travel 10+10=20 -> leave 14:40 (in 10 min -> prep!)
            location="Przedszkole Maple Bear",
            recipient_person_id="household",
            scope="HOUSEHOLD",
        )
        # Add an urgent PRIVATE:przemek chat digest while house is in FAMILY mode -> MUST go to Przemek's Signal ONLY!
        pg.urgent_digests.append({
            "digest_id": 55,
            "platform": "whatsapp",
            "chat_name": "Szef",
            "owner": "przemek",
            "scope": "PRIVATE:przemek",
            "summary": "Wyślij raport do 16:00.",
            "deadline": "16:00",
        })

        broker = NotificationBroker(
            pg=pg,
            signal_connector=sig,  # type: ignore[arg-type]
            tts=StreamingTTSSynthesizer(MockTTSBackend()),
            on_voice=lambda z, res: voiced.append((z, res.text)),
            privacy_provider=lambda _z=None: PrivacyState(mode=HouseMode.FAMILY, present_ids=frozenset({"przemek", "marta"})),
            occupied_zones_provider=lambda: {"salon": {"przemek", "marta"}},
            ha_house_mode_provider=lambda: "day",
            resident_phones_provider=lambda: {"przemek": "+48665763670", "marta": "+48517459221"},
            quiet_hours_provider=lambda: "22:00-07:00",
        )
        travel = TravelTimeEstimator(
            known_places={"przedszkole": 10},
            default_travel_minutes=20,
            departure_buffer_minutes=10,
            provider="static",
        )
        mon = ProactiveMonitor(broker=broker, calendar=fake_cal, travel=travel, pg=pg)
        out = mon.run_once(now=now, force_refresh_calendar=True)
        self.assertEqual(out["dispatched_count"], 4)

        # Dentist (HOUSEHOLD, FAMILY) & Reminder (HOUSEHOLD, FAMILY) -> spoken aloud!
        spoken_all = " | ".join(t for _z, t in voiced)
        self.assertIn("Dentysta", spoken_all)
        self.assertIn("20 minut", spoken_all)
        self.assertIn("Odbiór Romka", spoken_all)
        self.assertIn("10 minut", spoken_all)
        # Private work_busy & PRIVATE:przemek urgent digest -> NEVER spoken in FAMILY mode, sent ONLY to Przemek's Signal!
        self.assertNotIn("służbowe", spoken_all)
        self.assertNotIn("Szef", spoken_all)
        self.assertEqual(len(sig.sent), 2)
        for phone, msg in sig.sent:
            self.assertEqual(phone, "+48665763670")
            self.assertNotIn("CONFIDENTIAL", msg)
        # Re-running immediately produces 0 duplicates!
        out2 = mon.run_once(now=now)
        self.assertEqual(out2["dispatched_count"], 0)

    def test_admin_http_proactive_endpoints_and_simulator(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            env_p = Path(td) / ".env"
            env_p.write_text(
                f"ALFRED_RESIDENT_PHONES=przemek:+48665763670,marta:+48517459221\nALFRED_VOICEPRINTS_FILE={Path(td) / 'voiceprints' / 'profiles.json'}\n",
                encoding="utf-8",
            )
            fake_pg = _FakeProactivePG()
            fake_r = _FakeRedisSimple()

            ctx = AlfredAdminContext(
                pg=fake_pg,  # type: ignore[arg-type]
                env_path=env_p,
                docker=DockerUnixClient("/nonexistent/docker.sock"),
                tts_backend=MockTTSBackend(),
                enable_embedder=False,
                debug_mode=False,
            )
            ctx.privacy_store._r = fake_r
            ctx.proactive_broker.signal_connector = _FakeSignal()  # type: ignore[assignment]

            srv = create_server(ctx, host="127.0.0.1", port=0)
            port = srv.server_address[1]
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            base = f"http://127.0.0.1:{port}"
            try:
                def get_json(path: str) -> dict[str, Any]:
                    with urllib.request.urlopen(base + path, timeout=5) as r:
                        return json.loads(r.read().decode("utf-8"))

                def post_json(path: str, body: dict[str, Any]) -> dict[str, Any]:
                    req = urllib.request.Request(
                        base + path,
                        data=json.dumps(body).encode("utf-8"),
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    with urllib.request.urlopen(req, timeout=10) as r:
                        return json.loads(r.read().decode("utf-8"))

                # 1. Flip HA house mode to 'movie' -> overview policy switches to Signal fallback!
                hm = post_json("/api/proactive/house-mode", {"mode": "movie"})
                self.assertEqual(hm["ha_house_mode"], "movie")
                self.assertFalse(hm["policy"]["allow_voice"])
                self.assertEqual(hm["policy"]["fallback_reason"], "ha_house_mode:movie")

                # 2. Create reminder & verify in overview
                due_iso = (dt.datetime.now() + dt.timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M")
                rem = post_json("/api/proactive/reminders", {
                    "title": "Szczepienie Romka",
                    "due_at": due_iso,
                    "location": "Przychodnia ul. Polna 10",
                    "travel_minutes": 18,
                    "recipient": "household",
                    "scope": "HOUSEHOLD",
                })
                self.assertEqual(rem["reminder"]["title"], "Szczepienie Romka")
                ov = get_json("/api/proactive/overview")
                self.assertEqual(len(ov["upcoming"]), 1)
                self.assertEqual(ov["upcoming"][0]["travel_minutes"], 18)

                # 3. Simulator: GUESTS mode -> Signal fallback; FAMILY + day -> Voice + audio_wav_b64!
                sim_guests = post_json("/api/proactive/test", {
                    "title": "Wizyta u dentysty",
                    "location": "ul. Głogowska 12",
                    "house_mode": "GUESTS",
                    "ha_house_mode": "day",
                    "dry_run": True,
                })
                self.assertEqual(sim_guests["delivery"]["channel"], "signal")
                if is_in_quiet_hours(dt.datetime.now()):
                    self.assertIn(sim_guests["delivery"]["fallback_reason"], ("guests_present", "quiet_hours"))
                else:
                    self.assertEqual(sim_guests["delivery"]["fallback_reason"], "guests_present")
                self.assertEqual(sim_guests["travel"]["minutes"], 20)

                sim_voice = post_json("/api/proactive/test", {
                    "title": "Wizyta u dentysty",
                    "location": "ul. Głogowska 12",
                    "house_mode": "FAMILY",
                    "ha_house_mode": "day",
                    "dry_run": True,
                })
                # Note: at night local clock quiet_hours might trigger; pass severity=critical or check channel!
                if not is_in_quiet_hours(dt.datetime.now()):
                    self.assertEqual(sim_voice["delivery"]["channel"], "voice")
                    self.assertIn("audio_wav_b64", sim_voice)

        # 4. Delete reminder
                del_res = post_json("/api/proactive/reminders/status", {"id": rem["reminder"]["id"], "action": "delete"})
                self.assertTrue(del_res["deleted"])
            finally:
                srv.shutdown()
                srv.server_close()

    def test_backfill_temporal_guards_prevent_stale_action_today(self) -> None:
        self.assertEqual(parse_deadline_date("2026-12-27"), dt.date(2026, 12, 27))
        self.assertEqual(parse_deadline_date("27.12.2026"), dt.date(2026, 12, 27))
        self.assertIsNone(parse_deadline_date("brak"))

        saved: list[dict[str, Any]] = []
        urgent_fired: list[dict[str, Any]] = []

        class _Store:
            def save_message_digest(self, **kw: Any) -> int:
                saved.append(kw)
                return len(saved)

        llm_calls: list[tuple[str, dict[str, Any]]] = []

        class _FakeLLM:
            def run_skill(self, name: str, inputs: dict[str, Any], **_kw: Any) -> dict[str, Any]:
                llm_calls.append((name, dict(inputs)))
                if name == "needs-action-today":
                    return {"choices": [{"message": {"content": "TAK"}}]}
                if "2026-12-03" in str(inputs.get("messages", "")):
                    return {"choices": [{"message": {"content": json.dumps({"summary": "Stara faktura", "due": "2026-12-03"})}}]}
                return {"choices": [{"message": {"content": json.dumps({"summary": "Spotkanie jutro", "due": "2026-12-27"})}}]}

        ing = MatrixReadOnlyIngestor(
            client=MatrixReadOnlyClient("http://ro.local"),
            accounts=[("przemek", "tok")],
            store=_Store(),  # type: ignore[arg-type]
            llm=_FakeLLM(),  # type: ignore[arg-type]
            on_urgent_digest=urgent_fired.append,
        )
        now = dt.datetime(2026, 12, 26, 15, 0, tzinfo=dt.timezone.utc)

        # Case 1: Old historical message from 2025-05-13 -> MUST NOT run needs-action-today & MUST NOT be action_today!
        old_msg = ArchivedChatMessage(
            platform="whatsapp", external_event_id="$old1", chat_id="!c1", chat_name="Stary czat",
            is_group=False, sender_name="Kolega", owner_user_id="przemek", kind="text",
            content="Spotkajmy się jutro o 15:00", sent_at=dt.datetime(2025, 5, 13, 17, 30, tzinfo=dt.timezone.utc),
            scope="PRIVATE:przemek",
        )
        ing._triage_and_digest_room_batch(owner="przemek", batch=[(1, old_msg)], now=now)
        self.assertFalse(any(name == "needs-action-today" for name, _ in llm_calls))
        self.assertIn("[2025-05-13", llm_calls[-1][1]["messages"])  # full date included!
        self.assertFalse(saved[-1]["action_today"])
        self.assertEqual(urgent_fired, [])

        # Case 2: Fresh sync timestamp, but extracted deadline is in the past (2026-12-03) -> forced expired & action_today=False!
        llm_calls.clear()
        past_due_msg = ArchivedChatMessage(
            platform="whatsapp", external_event_id="$past2", chat_id="!c2", chat_name="Faktura",
            is_group=False, sender_name="Biuro", owner_user_id="przemek", kind="text",
            content="Termin płatności 2026-12-03", sent_at=now - dt.timedelta(minutes=5),
            scope="HOUSEHOLD",
        )
        ing._triage_and_digest_room_batch(owner="przemek", batch=[(2, past_due_msg)], now=now)
        self.assertFalse(saved[-1]["action_today"])
        self.assertEqual(saved[-1]["status"], "expired")
        self.assertEqual(urgent_fired, [])

        # Case 3: Truly fresh urgent message with future/tomorrow deadline -> active & fires urgent alert!
        fresh_msg = ArchivedChatMessage(
            platform="whatsapp", external_event_id="$fresh3", chat_id="!c3", chat_name="Przedszkole",
            is_group=True, sender_name="Pani Ania", owner_user_id="przemek", kind="text",
            content="Prosimy o zgodę na wycieczkę do jutra", sent_at=now - dt.timedelta(minutes=2),
            scope="HOUSEHOLD",
        )
        ing._triage_and_digest_room_batch(owner="przemek", batch=[(3, fresh_msg)], now=now)
        self.assertTrue(saved[-1]["action_today"])
        self.assertEqual(saved[-1]["status"], "active")
        self.assertIsNotNone(saved[-1]["expires_at"])
        self.assertEqual(len(urgent_fired), 1)

    def test_signal_single_chat_routing_household_romek_vs_1to1_and_antilop(self) -> None:
        """Alfred must NEVER send the same Signal message to multiple chats:
        - Household / Romek / both residents -> SINGLE household group ('Dom (Alfred)')
        - Individual / personal vault -> SINGLE resident 1:1 chat
        - Anti-loop Redis echo prevents SignalChatWorker from replying to its own proactive alerts.
        """
        hh_gid = "group.cE00aTRROTcxd3ZaK1JLWWRqUEZIZFJHYVVzSG5OellvUVlOV0JteGlkTT0="
        friends_gid = "group.czloVlh2TXNrZDluV0JiKzdwaEVtUzFDRGkrRFBpaDdsOGdpZkNCR2U5WT0="

        class _FakeRedisEcho(_FakeRedisSimple):
            def setex(self, k: str, _ttl: int, v: str) -> None:
                self.kv[k] = v

            def exists(self, k: str) -> int:
                return 1 if k in self.kv else 0

        class _GroupAwareSignal:
            dry_run = False
            sender_number = "+48665763670"
            account_aci = ""

            def __init__(self, groups: list[dict[str, Any]]) -> None:
                self._groups = groups
                self.sent: list[tuple[str, str, bool]] = []
                self._ts = 1798300000000

            def list_groups(self, force_refresh: bool = False) -> list[dict[str, Any]]:
                return list(self._groups)

            def resolve_send_group_id(self, raw_gid: str) -> str:
                return raw_gid

            def send_message(self, recipient: str, message: str, *, is_group: bool = False) -> dict[str, Any]:
                self._ts += 1000
                self.sent.append((recipient, message, bool(is_group)))
                return {"status": "ok", "http": 201, "recipient": recipient, "timestamp": self._ts}

        fake_r = _FakeRedisEcho()
        save_signal_chat_config(
            fake_r,
            {
                "group_modes": {
                    hh_gid: "always",
                    friends_gid: "archive_only",
                }
            },
        )
        all_groups = [
            {
                "id": friends_gid,
                "internal_id": "friends_internal",
                "name": "Piwero",
                "members": ["+48665763670", "+48695510019", "+48501368631"],
                "blocked": False,
                "member": True,
            },
            {
                "id": hh_gid,
                "internal_id": "dom_internal",
                "name": "Dom (Alfred)",
                "members": ["+48665763670", "+48517459221"],
                "blocked": False,
                "member": True,
            },
        ]
        sig = _GroupAwareSignal(all_groups)

        # 1. Auto-detection MUST pick residents-only 'Dom (Alfred)', NEVER external group 'Piwero'!
        resolved = resolve_household_signal_group(
            sig,
            redis_client=fake_r,
            resident_phones={"przemek": "+48665763670", "marta": "+48517459221"},
        )
        self.assertEqual(resolved, (hh_gid, "Dom (Alfred)", "auto"))

        # External-only groups must return None (never leak household alerts to friends!)
        sig_friends_only = _GroupAwareSignal([all_groups[0]])
        self.assertIsNone(
            resolve_household_signal_group(
                sig_friends_only,
                redis_client=fake_r,
                resident_phones={"przemek": "+48665763670", "marta": "+48517459221"},
            )
        )

        pg = _FakeProactivePG()
        broker = NotificationBroker(
            pg=pg,
            signal_connector=sig,  # type: ignore[arg-type]
            redis_client=fake_r,
            tts=StreamingTTSSynthesizer(MockTTSBackend()),
            on_voice=lambda _z, _res: None,
            privacy_provider=lambda _z=None: PrivacyState(mode=HouseMode.FAMILY, present_ids=frozenset({"przemek", "marta"})),
            occupied_zones_provider=lambda: {"salon": {"przemek", "marta"}},
            ha_house_mode_provider=lambda: "night",  # Forces Signal delivery
            resident_phones_provider=lambda: {"przemek": "+48665763670", "marta": "+48517459221"},
            quiet_hours_provider=lambda: "22:00-07:00",
        )
        day_dt = dt.datetime(2026, 12, 27, 14, 0)

        # 2. Shared HOUSEHOLD alert (Maple Bear PreK) -> EXACTLY 1 message to Dom (Alfred) group!
        sig.sent.clear()
        r_hh = broker.dispatch(
            ProactiveAlert(
                source="message_digest",
                title="Pilna wiadomość — Whatsapp (Maple Bear - PreK)",
                spoken_text="Pilna wiadomość z przedszkola.",
                signal_text="💬 Pilne (Whatsapp Maple Bear - PreK): Zgoda na wycieczkę.",
                recipient="household",
                scope="HOUSEHOLD",
                dedup_key="test:hh:1",
            ),
            now=day_dt,
        )
        self.assertTrue(r_hh.delivered)
        self.assertEqual(len(sig.sent), 1)
        self.assertEqual(sig.sent[0][0], hh_gid)
        self.assertTrue(sig.sent[0][2])  # is_group=True

        # 3. Anti-loop check: SignalChatWorker MUST recognize our proactive group message as own echo!
        worker = SignalChatWorker(
            signal_connector=sig,  # type: ignore[arg-type]
            turn_handler=MagicMock(),
            retriever=MagicMock(),
            pg=pg,
            redis_client=fake_r,
        )
        self.assertTrue(worker._is_own_bot_echo(hh_gid, sig.sent[0][1], sig._ts))

        # 4. Alert with recipient="romek" -> EXACTLY 1 message to Dom (Alfred)!
        sig.sent.clear()
        broker.dispatch(
            ProactiveAlert(
                source="reminder",
                title="Szczepienie",
                spoken_text="Wizyta u pediatry.",
                signal_text="⏰ Szczepienie o 15:00",
                recipient="romek",
                scope="HOUSEHOLD",
                dedup_key="test:romek:1",
            ),
            now=day_dt,
        )
        self.assertEqual(len(sig.sent), 1)
        self.assertEqual(sig.sent[0][0], hh_gid)
        self.assertTrue(sig.sent[0][2])

        # 5. Non-vault HOUSEHOLD alert addressed to przemek, but mentioning Romek -> Dom (Alfred)!
        sig.sent.clear()
        broker.dispatch(
            ProactiveAlert(
                source="reminder",
                title="Odbiór Romka",
                spoken_text="Pora odebrać Romka.",
                signal_text="🚗 Pora odebrać Romka o 16:00",
                recipient="przemek",
                scope="HOUSEHOLD",
                dedup_key="test:romek:2",
            ),
            now=day_dt,
        )
        self.assertEqual(len(sig.sent), 1)
        self.assertEqual(sig.sent[0][0], hh_gid)
        self.assertTrue(sig.sent[0][2])

        # 6. Non-vault HOUSEHOLD alert mentioning BOTH Przemek and Marta -> Dom (Alfred)!
        self.assertTrue(
            is_household_or_child_topic(
                "przemek",
                "HOUSEHOLD",
                topic_text="Notariusz: spotkanie dla Przemka i Marty o 11:00",
            )
        )

        # 7. Vault PRIVATE:przemek mentioning Romek & Marta -> STRICTLY 1:1 Przemek (NEVER household group!)
        sig.sent.clear()
        broker.dispatch(
            ProactiveAlert(
                source="reminder",
                title="Tajny prezent dla Romka i Marty",
                spoken_text="Kup prezent.",
                signal_text="🔐 Odbierz tajny prezent dla Romka i Marty",
                recipient="przemek",
                scope="PRIVATE:przemek",
                dedup_key="test:vault:1",
            ),
            now=day_dt,
        )
        self.assertEqual(len(sig.sent), 1)
        self.assertEqual(sig.sent[0][0], "+48665763670")
        self.assertFalse(sig.sent[0][2])  # is_group=False

        # 8. Individual non-vault alert for Marta only -> STRICTLY 1:1 Marta (NEVER household group!)
        sig.sent.clear()
        broker.dispatch(
            ProactiveAlert(
                source="reminder",
                title="Odbiór paczki z paczkomatu",
                spoken_text="Odbierz paczkę.",
                signal_text="📦 Odbierz paczkę z paczkomatu przed 18:00",
                recipient="marta",
                scope="HOUSEHOLD",
                dedup_key="test:marta:1",
            ),
            now=day_dt,
        )
        self.assertEqual(len(sig.sent), 1)
        self.assertEqual(sig.sent[0][0], "+48517459221")
        self.assertFalse(sig.sent[0][2])

        # 9. No household group available at all -> SINGLE 1:1 fallback (NEVER 2 chats simultaneously!)
        sig_friends_only.sent.clear()
        broker_no_grp = NotificationBroker(
            pg=pg,
            signal_connector=sig_friends_only,  # type: ignore[arg-type]
            redis_client=fake_r,
            ha_house_mode_provider=lambda: "night",
            resident_phones_provider=lambda: {"przemek": "+48665763670", "marta": "+48517459221"},
        )
        broker_no_grp.dispatch(
            ProactiveAlert(
                source="calendar",
                title="Wspólne spotkanie",
                spoken_text="Start za 10 min.",
                signal_text="⏰ Wspólne spotkanie o 15:00",
                recipient="household",
                scope="HOUSEHOLD",
                dedup_key="test:nogrp:1",
            ),
            now=day_dt,
        )
        self.assertEqual(len(sig_friends_only.sent), 1)
        self.assertNotEqual(sig_friends_only.sent[0][0], friends_gid)
        self.assertFalse(sig_friends_only.sent[0][2])

        # 10. Explicit household_group_id persisted in Signal chat config
        save_signal_chat_config(fake_r, {"household_group_id": hh_gid})
        self.assertEqual(load_signal_chat_config(fake_r)["household_group_id"], hh_gid)
        resolved_cfg = resolve_household_signal_group(
            sig,
            redis_client=fake_r,
            resident_phones={"przemek": "+48665763670", "marta": "+48517459221"},
        )
        self.assertEqual(resolved_cfg, (hh_gid, "Dom (Alfred)", "config"))

    def test_is_resident_1to1_chat_classification_matrix(self) -> None:
        reg = PersonRegistry()
        for prof in (
            PersonProfile(
                person_id="przemek",
                display_name="Przemek",
                voice_access="full",
                relation="resident",
                grammatical_gender="m",
                name_forms={"nom": "Przemek", "voc": "Przemku"},
                phone_number="+48665763670",
                messenger_ids=("100000111478409",),
            ),
            PersonProfile(
                person_id="marta",
                display_name="Marta",
                voice_access="full",
                relation="resident",
                grammatical_gender="f",
                name_forms={"nom": "Marta", "voc": "Marto"},
                phone_number="+48517459221",
                messenger_ids=("100000133249006",),
            ),
            PersonProfile(
                person_id="niania",
                display_name="Niania Kasia",
                voice_access="basic",
                relation="caretaker",
                grammatical_gender="f",
                name_forms={"nom": "Kasia", "voc": "Kasiu"},
                phone_number="+48500111222",
            ),
        ):
            reg.add(prof)
        phones = {"przemek": "+48665763670", "marta": "+48517459221"}

        # Positive cases: 1:1 chats between household residents (Przemek <-> Marta)
        self.assertTrue(
            is_resident_1to1_chat(
                chat_id="dm:messenger:marta+przemek",
                chat_name="Marta",
                owner_user_id="przemek",
                scope="HOUSEHOLD",
                is_group=False,
                person_registry=reg,
                resident_phones=phones,
            )
        )
        self.assertTrue(
            is_resident_1to1_chat(
                chat_id="dm:whatsapp:marta+przemek",
                chat_name="Żona",
                owner_user_id="przemek",
                scope="HOUSEHOLD",
                is_group=False,
                person_registry=reg,
                resident_phones=phones,
            )
        )
        self.assertTrue(
            is_resident_1to1_chat(
                chat_id="dm:signal:marta+przemek",
                chat_name="Signal: Marta",
                owner_user_id="przemek",
                scope="HOUSEHOLD",
                is_group=False,
                person_registry=reg,
                resident_phones=phones,
            )
        )
        # Pre-canonicalized Messenger DM with Marta's Messenger ID even when scope was PRIVATE:przemek
        self.assertTrue(
            is_resident_1to1_chat(
                chat_id="!EmzW85s8At2E0unUOQr7KBL0HPD3NM9xT54yg7xPdUw",
                canonical_chat_id="dm:messenger:przemek:100000133249006",
                chat_name="Marta",
                owner_user_id="przemek",
                scope="PRIVATE:przemek",
                is_group=False,
                person_registry=reg,
                resident_phones=phones,
            )
        )
        # Pre-canonicalized Signal DM with Marta's phone tail9
        self.assertTrue(
            is_resident_1to1_chat(
                chat_id="dm:signal:przemek:517459221",
                chat_name="Signal: Marta",
                owner_user_id="przemek",
                scope="HOUSEHOLD",
                is_group=False,
                person_registry=reg,
                resident_phones=phones,
            )
        )
        # Legacy payload without canonical_chat_id / is_group but HOUSEHOLD + Marta
        self.assertTrue(
            is_resident_1to1_chat(
                chat_name="Marta",
                owner_user_id="przemek",
                scope="HOUSEHOLD",
                person_registry=reg,
                resident_phones=phones,
            )
        )

        # Negative cases: MUST still notify normally!
        # 1) Household group chat (preschool)
        self.assertFalse(
            is_resident_1to1_chat(
                chat_id="whatsapp:group:120363411312965399@g.us",
                chat_name="Maple Bear - PreK",
                owner_user_id="przemek",
                scope="HOUSEHOLD",
                is_group=True,
                person_registry=reg,
                resident_phones=phones,
            )
        )
        # 2) Unnamed Messenger group whose display name happens to be a resident's name
        self.assertFalse(
            is_resident_1to1_chat(
                chat_id="messenger:group:23944352588530502",
                chat_name="Przemysław Świercz",
                owner_user_id="przemek",
                scope="PRIVATE:przemek",
                is_group=True,
                person_registry=reg,
                resident_phones=phones,
            )
        )
        # 3) External 1:1 DM with ANOTHER person named "Marta" (different phone, PRIVATE:przemek)
        self.assertFalse(
            is_resident_1to1_chat(
                chat_id="dm:whatsapp:przemek:48783900612",
                chat_name="Marta (WA)",
                owner_user_id="przemek",
                scope="PRIVATE:przemek",
                is_group=False,
                person_registry=reg,
                resident_phones=phones,
            )
        )
        # 4) External 1:1 DM with boss/courier
        self.assertFalse(
            is_resident_1to1_chat(
                chat_id="dm:whatsapp:przemek:48600111222",
                chat_name="Szef",
                owner_user_id="przemek",
                scope="PRIVATE:przemek",
                is_group=False,
                person_registry=reg,
                resident_phones=phones,
            )
        )
        # 5) External 1:1 DM with caretaker manually overridden to HOUSEHOLD
        self.assertFalse(
            is_resident_1to1_chat(
                chat_id="dm:whatsapp:przemek:48500111222",
                chat_name="Niania Kasia",
                owner_user_id="przemek",
                scope="HOUSEHOLD",
                is_group=False,
                person_registry=reg,
                resident_phones=phones,
            )
        )
        # 6) Note-to-Self
        self.assertFalse(
            is_resident_1to1_chat(
                chat_id="note_to_self:przemek",
                canonical_chat_id="dm:signal:przemek:self",
                chat_name="Signal: Notatka dla siebie (przemek)",
                owner_user_id="przemek",
                scope="PRIVATE:przemek",
                is_group=False,
                person_registry=reg,
                resident_phones=phones,
            )
        )

    def test_resident_1to1_chat_arrangements_never_sent_to_signal_or_chat(self) -> None:
        pg = _FakeProactivePG()
        hh_gid = "group.cE00aTRROTcxHOUSEHOLD=="

        class _SigWithGroup:
            dry_run = False

            def __init__(self) -> None:
                self.sent: list[tuple[str, str, bool]] = []

            def list_groups(self) -> list[dict[str, Any]]:
                return [{"id": hh_gid, "internal_id": "HH_INT", "name": "Dom (Alfred)", "members": ["+48665763670", "+48517459221"]}]

            def resolve_send_group_id(self, gid: str) -> str:
                return gid

            def send_message(self, recipient: str, message: str, *, is_group: bool = False, **_kw: Any) -> dict[str, Any]:
                self.sent.append((recipient, message, is_group))
                return {"status": "ok", "http": 201, "timestamp": 1798300000000 + len(self.sent)}

        sig = _SigWithGroup()
        voiced: list[tuple[str, str]] = []
        now = dt.datetime(2026, 12, 28, 9, 0)

        # 1. EMPTY + HA:night (exact scenario from production) -> resident 1:1 DM MUST produce ZERO Signal pushes!
        pg.urgent_digests.extend(
            [
                {
                    "digest_id": 141,
                    "platform": "messenger",
                    "chat_id": "dm:messenger:marta+przemek",
                    "canonical_chat_id": "dm:messenger:marta+przemek",
                    "chat_name": "Marta",
                    "is_group": False,
                    "owner": "przemek",
                    "scope": "HOUSEHOLD",
                    "summary": "Marta sugeruje nadanie dostępu do swoich kont.",
                    "deadline": None,
                },
                {
                    "digest_id": 142,
                    "platform": "whatsapp",
                    "chat_id": "whatsapp:group:120363411312965399@g.us",
                    "canonical_chat_id": "whatsapp:group:120363411312965399@g.us",
                    "chat_name": "Maple Bear - PreK",
                    "is_group": True,
                    "owner": "przemek",
                    "scope": "HOUSEHOLD",
                    "summary": "Jutro łączone grupy w przedszkolu.",
                    "deadline": "2026-12-29",
                },
                {
                    "digest_id": 143,
                    "platform": "whatsapp",
                    "chat_id": "dm:whatsapp:przemek:48600111222",
                    "canonical_chat_id": "dm:whatsapp:przemek:48600111222",
                    "chat_name": "Kurier DPD",
                    "is_group": False,
                    "owner": "przemek",
                    "scope": "PRIVATE:przemek",
                    "summary": "Paczka będzie za 15 minut.",
                    "deadline": "2026-12-28",
                },
            ]
        )

        broker_night = NotificationBroker(
            pg=pg,
            signal_connector=sig,  # type: ignore[arg-type]
            tts=StreamingTTSSynthesizer(MockTTSBackend()),
            on_voice=lambda z, res: voiced.append((z, res.text)),
            privacy_provider=lambda _z=None: PrivacyState(mode=HouseMode.EMPTY, present_ids=frozenset()),
            ha_house_mode_provider=lambda: "night",
            resident_phones_provider=lambda: {"przemek": "+48665763670", "marta": "+48517459221"},
            household_group_provider=lambda: (hh_gid, "Dom (Alfred)", "config"),
        )
        mon_night = ProactiveMonitor(broker=broker_night, pg=pg)
        out1 = mon_night.run_once(now=now)
        # Only group chat (Maple Bear) + external 1:1 (Kurier DPD) are dispatched; Marta 1:1 is suppressed!
        self.assertEqual(out1["dispatched_count"], 2)
        self.assertEqual(len(sig.sent), 2)
        all_sig_txt = " | ".join(m for _r, m, _g in sig.sent)
        self.assertNotIn("nadanie dostępu", all_sig_txt)
        self.assertNotIn("Messenger (Marta)", all_sig_txt)
        self.assertIn("Maple Bear - PreK", all_sig_txt)
        self.assertIn("Kurier DPD", all_sig_txt)
        self.assertEqual(broker_night.stats["suppressed"], 1)
        self.assertEqual(broker_night.stats["errors"], 0)

        # Suppressed entry was recorded in notifications with status='suppressed' & deduped on next run_once()
        sup_rows = [n for n in pg.notifications if n.get("dedup_key") == "digest:141"]
        self.assertEqual(len(sup_rows), 1)
        self.assertEqual(sup_rows[0]["status"], "suppressed")
        self.assertEqual(sup_rows[0]["channel"], "suppressed")
        self.assertEqual(sup_rows[0]["fallback_reason"], "resident_1to1_no_chat_push")
        out2 = mon_night.run_once(now=now)
        self.assertEqual(out2["dispatched_count"], 0)
        self.assertEqual(len(sig.sent), 2)

        # 2. SOLO_PRZEMEK daytime (normally HOUSEHOLD does voice+signal!): resident 1:1 MUST NOT touch Signal!
        sig.sent.clear()
        voiced.clear()
        broker_solo = NotificationBroker(
            pg=_FakeProactivePG(),
            signal_connector=sig,  # type: ignore[arg-type]
            tts=StreamingTTSSynthesizer(MockTTSBackend()),
            on_voice=lambda z, res: voiced.append((z, res.text)),
            privacy_provider=lambda _z=None: PrivacyState(mode=HouseMode.SOLO_PRZEMEK, present_ids=frozenset({"przemek"})),
            occupied_zones_provider=lambda: {"biuro": {"przemek"}},
            ha_house_mode_provider=lambda: "day",
            resident_phones_provider=lambda: {"przemek": "+48665763670", "marta": "+48517459221"},
            household_group_provider=lambda: (hh_gid, "Dom (Alfred)", "config"),
        )
        mon_solo = ProactiveMonitor(broker=broker_solo, pg=broker_solo.pg)
        r_solo = mon_solo.notify_urgent_digest(
            {
                "digest_id": 201,
                "platform": "messenger",
                "chat_id": "dm:messenger:marta+przemek",
                "chat_name": "Marta",
                "is_group": False,
                "owner": "przemek",
                "scope": "HOUSEHOLD",
                "summary": "Kup mleko i masło.",
            },
            now=dt.datetime(2026, 12, 28, 12, 0),
        )
        self.assertEqual(sig.sent, [])
        self.assertEqual(r_solo.signal_sent_to, [])
        self.assertEqual(r_solo.channel, "voice")

        # 3. Voice failure on resident 1:1 MUST NOT fall back to Signal!
        broker_broken_voice = NotificationBroker(
            pg=_FakeProactivePG(),
            signal_connector=sig,  # type: ignore[arg-type]
            tts=StreamingTTSSynthesizer(MockTTSBackend()),
            on_voice=None,  # triggers voice_sink_or_tts_unavailable
            privacy_provider=lambda _z=None: PrivacyState(mode=HouseMode.FAMILY, present_ids=frozenset({"przemek", "marta"})),
            ha_house_mode_provider=lambda: "day",
            resident_phones_provider=lambda: {"przemek": "+48665763670", "marta": "+48517459221"},
            household_group_provider=lambda: (hh_gid, "Dom (Alfred)", "config"),
        )
        mon_broken = ProactiveMonitor(broker=broker_broken_voice, pg=broker_broken_voice.pg)
        r_bv = mon_broken.notify_urgent_digest(
            {
                "digest_id": 202,
                "platform": "whatsapp",
                "chat_id": "dm:whatsapp:marta+przemek",
                "chat_name": "Marta",
                "is_group": False,
                "owner": "przemek",
                "scope": "HOUSEHOLD",
                "summary": "Zamówmy pizzę wieczorem?",
            },
            now=dt.datetime(2026, 12, 28, 12, 0),
        )
        self.assertEqual(sig.sent, [])
        self.assertFalse(r_bv.delivered)
        self.assertEqual(r_bv.channel, "suppressed")
        self.assertEqual(r_bv.status, "suppressed")
        self.assertEqual(r_bv.fallback_reason, "resident_1to1_no_chat_push")

        # 4. Direct dispatch with desired_channel="signal" for resident 1:1 digest -> STILL blocked!
        r_direct = broker_night.dispatch(
            ProactiveAlert(
                source="message_digest",
                title="Pilna wiadomość — Messenger (Marta)",
                spoken_text="Marta proponuje wyjście.",
                signal_text="💬 Pilne (Messenger (Marta)): Marta proponuje wyjście.",
                recipient="household",
                scope="HOUSEHOLD",
                desired_channel="signal",
                dedup_key="digest:203",
                metadata={"chat_id": "dm:messenger:marta+przemek", "chat_name": "Marta", "is_group": False},
            ),
            now=now,
        )
        self.assertEqual(sig.sent, [])
        self.assertEqual(r_direct.status, "suppressed")
        self.assertEqual(r_direct.channel, "suppressed")

        # 5. End-to-end MatrixReadOnlyIngestor -> digest STILL saved in DB, ZERO Signal notifications sent!
        saved_digests: list[dict[str, Any]] = []

        class _MemStore:
            def save_message_digest(self, **kw: Any) -> int:
                saved_digests.append(kw)
                return 300 + len(saved_digests)

        class _UrgentLLM:
            def run_skill(self, name: str, _inputs: dict[str, Any], **_kw: Any) -> dict[str, Any]:
                if name == "needs-action-today":
                    return {"choices": [{"message": {"content": "TAK"}}]}
                return {"choices": [{"message": {"content": json.dumps({"summary": "Marta proponuje kino wieczorem.", "due": "2026-12-28"})}}]}

        ing = MatrixReadOnlyIngestor(
            client=MatrixReadOnlyClient("http://ro.local"),
            accounts=[("przemek", "tok")],
            store=_MemStore(),  # type: ignore[arg-type]
            llm=_UrgentLLM(),  # type: ignore[arg-type]
            on_urgent_digest=mon_night.notify_urgent_digest,
        )
        dm_msg = ArchivedChatMessage(
            platform="messenger",
            external_event_id="$dm_marta_1",
            chat_id="!room_marta_dm",
            canonical_chat_id="dm:messenger:marta+przemek",
            chat_name="Marta",
            is_group=False,
            sender_name="Marta",
            owner_user_id="przemek",
            kind="text",
            content="Idziemy dziś wieczorem do kina?",
            sent_at=dt.datetime(2026, 12, 28, 8, 55, tzinfo=dt.timezone.utc),
            scope="HOUSEHOLD",
        )
        ing._triage_and_digest_room_batch(
            owner="przemek",
            batch=[(999, dm_msg)],
            now=dt.datetime(2026, 12, 28, 9, 0, tzinfo=dt.timezone.utc),
        )
        self.assertEqual(len(saved_digests), 1)
        self.assertTrue(saved_digests[0]["action_today"])
        self.assertIs(saved_digests[0]["is_group"], False)
        self.assertEqual(sig.sent, [])

    def test_concurrent_dispatch_same_dedup_key_sends_only_once(self) -> None:
        pg = _FakeProactivePG()
        barrier = threading.Barrier(2)

        class _SlowSignal:
            dry_run = False

            def __init__(self) -> None:
                self.sent: list[tuple[str, str]] = []
                self._lock = threading.Lock()

            def send_message(self, recipient: str, message: str, **_kw: Any) -> dict[str, Any]:
                import time as _t

                _t.sleep(0.05)
                with self._lock:
                    self.sent.append((recipient, message))
                return {"status": "ok", "http": 201}

        sig = _SlowSignal()
        broker = NotificationBroker(
            pg=pg,
            signal_connector=sig,  # type: ignore[arg-type]
            ha_house_mode_provider=lambda: "night",
            resident_phones_provider=lambda: {"przemek": "+48665763670", "marta": "+48517459221"},
        )
        alert = ProactiveAlert(
            source="message_digest",
            title="Pilne — Kurier",
            spoken_text="Kurier jedzie.",
            signal_text="📦 Kurier jedzie.",
            recipient="przemek",
            scope="PRIVATE:przemek",
            dedup_key="digest:race-1",
            metadata={"chat_id": "dm:whatsapp:przemek:48600999888", "chat_name": "Kurier", "is_group": False},
        )
        results: list[Any] = []

        def _worker() -> None:
            barrier.wait()
            results.append(broker.dispatch(alert, now=dt.datetime(2026, 12, 28, 9, 0)))

        t1 = threading.Thread(target=_worker)
        t2 = threading.Thread(target=_worker)
        t1.start()
        t2.start()
        t1.join(timeout=5)
        t2.join(timeout=5)

        self.assertEqual(len(results), 2)
        self.assertEqual(len(sig.sent), 1)
        self.assertEqual(sum(1 for r in results if r.delivered), 1)
        self.assertEqual(sum(1 for r in results if r.deduplicated), 1)


@unittest.skipUnless(LIVE, "Set ALFRED_LIVE_TESTS=1 for live PostgreSQL proactive tests")
class TestProactiveLivePostgres(unittest.TestCase):
    def test_live_notifications_and_reminders_vault_redaction_and_dedup(self) -> None:
        pg = PostgresStore()
        rem_id = None
        pub_nid = None
        priv_nid = None
        tag = f"PRO_LIVE_{os.getpid()}"
        try:
            rem = pg.create_reminder(
                title=f"Spotkanie testowe {tag}",
                due_at=dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=1),
                location="ul. Testowa 1",
                travel_minutes=15,
                recipient_person_id="household",
                scope="HOUSEHOLD",
            )
            rem_id = rem["id"]
            self.assertTrue(any(r["id"] == rem_id for r in pg.list_reminders(include_vaults=False)))
            self.assertTrue(pg.update_reminder_status(rem_id, "notified"))

            dkey = f"test:dedup:{tag}"
            self.assertFalse(pg.notification_exists_dedup(dkey))
            pub_nid = pg.log_notification(
                source="calendar",
                severity="urgent",
                title=f"Jawny alert {tag}",
                message="Pora wyjść na spotkanie.",
                recipient_person_id="household",
                scope="HOUSEHOLD",
                channel="voice",
                dedup_key=dkey,
                status="sent",
            )
            self.assertTrue(pg.notification_exists_dedup(dkey))

            priv_nid = pg.log_notification(
                source="message_digest",
                severity="urgent",
                title=f"TAJNY ALERT {tag}",
                message="Ściśle tajna treść z sejfu Przemka",
                recipient_person_id="przemek",
                scope="PRIVATE:przemek",
                channel="signal",
                fallback_reason="vault_scope_mismatch",
                status="sent",
            )
            # Without debug/vaults, private notification content MUST be redacted!
            norm = {n["id"]: n for n in pg.list_notifications(limit=20, include_vaults=False)}
            self.assertTrue(norm[priv_nid]["redacted"])
            self.assertNotIn("TAJNY", norm[priv_nid]["title"])
            self.assertNotIn("Ściśle tajna", norm[priv_nid]["message"])
            # With debug/vaults, full title/message visible
            dbg = {n["id"]: n for n in pg.list_notifications(limit=20, include_vaults=True)}
            self.assertFalse(dbg[priv_nid]["redacted"])
            self.assertIn("TAJNY", dbg[priv_nid]["title"])
        finally:
            with pg._tx() as cur:
                if rem_id is not None:
                    cur.execute("DELETE FROM proactive_reminders WHERE reminder_id = %s", (rem_id,))
                nids = [x for x in (pub_nid, priv_nid) if x is not None]
                if nids:
                    cur.execute("DELETE FROM notifications WHERE notification_id = ANY(%s)", (nids,))

    def test_live_task_expiration_recurrence_and_memory_item_edit_delete(self) -> None:
        pg = PostgresStore()
        tag = f"EDDECAY_{os.getpid()}"
        l1_id = None
        sid = f"l2:test:{tag}"
        l3_id = None
        msg_id = None
        dig_id = None
        rem_once_id = None
        rem_rec_id = None
        try:
            # 1. Create L1, L2, L3, message, digest -> test Edit & Delete APIs
            l1_id = pg.save_l1_utterance(zone="biuro", speaker="przemek", text=f"Stary tekst L1 {tag}")
            pg.upsert_l2_state(
                session_id=sid, zone="biuro",
                state={"participants": ["przemek"], "topic": f"Temat {tag}", "decisions": ["A"], "tasks": [], "open_questions": [], "positions": []},
            )
            l3_id = pg.save_l3_fact_candidate(
                scope="HOUSEHOLD", owner_id="przemek", category="other",
                content=f"Stary fakt L3 {tag}", source="test", confirmed=False,
            )
            msg_id = pg.save_archived_message(
                platform="whatsapp", external_event_id=f"ev_{tag}", chat_id=f"!c_{tag}",
                chat_name=f"Czat {tag}", is_group=False, sender_name="Jan",
                owner_user_id="przemek", scope="HOUSEHOLD", content=f"Wiadomość {tag}",
            )
            dig_id = pg.save_message_digest(
                platform="whatsapp", chat_id=f"!c_{tag}", chat_name=f"Czat {tag}",
                owner_user_id="przemek", scope="HOUSEHOLD", summary=f"Stare zadanie {tag}",
                action_today=True, urgency="high", deadline="2025-01-10",
                source_latest_at=dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=10),
                expires_at=dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=9),
            )

            # Edit each layer
            self.assertTrue(pg.admin_update_memory_item(layer="l1", item_id=l1_id, updates={"text": f"Nowy tekst L1 {tag}"}, allow_vaults=True)["updated"])
            self.assertTrue(pg.admin_update_memory_item(layer="l2", item_id=sid, updates={"topic": f"Nowy temat {tag}", "summary": "Nowe streszczenie"}, allow_vaults=True)["updated"])
            self.assertTrue(pg.admin_update_memory_item(layer="l3", item_id=l3_id, updates={"content": f"Nowy fakt L3 {tag}", "confirmed": True}, allow_vaults=True)["updated"])
            self.assertTrue(pg.admin_update_memory_item(layer="messages", item_id=msg_id, updates={"content": f"Nowa wiad {tag}"}, allow_vaults=True)["updated"])
            self.assertTrue(pg.admin_update_memory_item(layer="digests", item_id=dig_id, updates={"summary": f"Nowe zadanie {tag}"}, allow_vaults=True)["updated"])

            # 2. Task expiration & recurrence lifecycle
            rem_once = pg.create_reminder(
                title=f"Jednorazowe przeterminowane {tag}",
                due_at=dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=10),
                recurrence="none",
            )
            rem_once_id = rem_once["id"]
            rem_rec = pg.create_reminder(
                title=f"Cykliczne śmieci {tag}",
                due_at=dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=2),
                recurrence="weekly",
            )
            rem_rec_id = rem_rec["id"]

            exp = pg.expire_stale_tasks()
            self.assertGreaterEqual(exp["digests_expired"], 1)
            self.assertGreaterEqual(exp["reminders_expired"], 1)
            self.assertGreaterEqual(exp["reminders_advanced"], 1)

            with pg._tx() as cur:
                cur.execute("SELECT status, action_today FROM message_digests WHERE digest_id = %s", (dig_id,))
                d_st, d_act = cur.fetchone()
                self.assertEqual(d_st, "expired")
                self.assertFalse(d_act)
                cur.execute("SELECT status FROM proactive_reminders WHERE reminder_id = %s", (rem_once_id,))
                self.assertEqual(cur.fetchone()[0], "expired")
                cur.execute("SELECT status, due_at > NOW() FROM proactive_reminders WHERE reminder_id = %s", (rem_rec_id,))
                r_st, r_future = cur.fetchone()
                self.assertEqual(r_st, "pending")
                self.assertTrue(r_future)

            # 3. Selective wipe preview (dry-run only — never touches live user data!)
            sel_prev = pg.admin_selective_wipe(categories=["l1", "l2", "digests", "proactive"], dry_run=True)
            self.assertTrue(sel_prev["dry_run"])
            self.assertGreaterEqual(sel_prev["counts"]["l1"], 1)

            # 4. Per-item delete cleans up cleanly
            self.assertEqual(pg.admin_delete_memory_items(layer="l1", item_ids=[l1_id], allow_vaults=True)["deleted"], 1)
            l1_id = None
            self.assertEqual(pg.admin_delete_memory_items(layer="l2", item_ids=[sid], allow_vaults=True)["deleted"], 1)
            self.assertEqual(pg.admin_delete_memory_items(layer="l3", item_ids=[l3_id], allow_vaults=True)["deleted"], 1)
            l3_id = None
            self.assertEqual(pg.admin_delete_memory_items(layer="messages", item_ids=[msg_id], allow_vaults=True)["deleted"], 1)
            msg_id = None
            self.assertEqual(pg.admin_delete_memory_items(layer="digests", item_ids=[dig_id], allow_vaults=True)["deleted"], 1)
            dig_id = None
        finally:
            with pg._tx() as cur:
                if l1_id is not None:
                    cur.execute("DELETE FROM memory_l1 WHERE utterance_id = %s", (l1_id,))
                cur.execute("DELETE FROM memory_l2 WHERE session_id = %s", (sid,))
                if l3_id is not None:
                    cur.execute("DELETE FROM memory_l3 WHERE fact_id = %s", (l3_id,))
                if msg_id is not None:
                    cur.execute("DELETE FROM messages_archive WHERE msg_id = %s", (msg_id,))
                if dig_id is not None:
                    cur.execute("DELETE FROM message_digests WHERE digest_id = %s", (dig_id,))
                rids = [x for x in (rem_once_id, rem_rec_id) if x is not None]
                if rids:
                    cur.execute("DELETE FROM proactive_reminders WHERE reminder_id = ANY(%s)", (rids,))


if __name__ == "__main__":
    unittest.main()

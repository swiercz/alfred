"""Tests for configurable 15-min non-overlapping auto-sentiment & semantic calendar event subject estimation."""

from __future__ import annotations

import datetime as dt
import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from orchestrator.admin_extensions import AdminExtensions
from orchestrator.calendar_subjects import (
    enrich_calendar_events_subjects,
    infer_calendar_event_subject,
)
from orchestrator.connectors import CalendarConnector, CalendarEvent, parse_ics_events
from orchestrator.proactive import NotificationBroker, ProactiveMonitor, TravelTimeEstimator
from orchestrator.sentiment import (
    DEFAULT_SENTIMENT_INTERVAL_MINUTES,
    SENTIMENT_RUN_LOCK_REDIS_KEY,
    clear_stale_sentiment_run_lock,
    normalize_sentiment_model_config,
    release_sentiment_run_lock,
    try_acquire_sentiment_run_lock,
)
from orchestrator.turn_handler import TurnHandler


class _FakeRedis:
    def __init__(self) -> None:
        self.data: dict[str, bytes] = {}
        self.ttls: dict[str, int] = {}

    def set(self, key: str, value: str, nx: bool = False, ex: int | None = None):
        if nx and key in self.data:
            return False
        self.data[key] = value.encode("utf-8") if isinstance(value, str) else value
        if ex is not None:
            self.ttls[key] = int(ex)
        return True

    def get(self, key: str):
        return self.data.get(key)

    def delete(self, key: str):
        self.data.pop(key, None)

    def expire(self, key: str, ttl: int):
        if key in self.data:
            self.ttls[key] = int(ttl)
            return True
        return False


class _ToyEmbedder:
    """Deterministic unit-vector embedder for testing E5 dynamic calendar exemplar matching."""

    def embed_passage(self, text: str) -> list[float]:
        low = text.lower()
        # 4 orthogonal semantic dimensions: [cert_ai_data, child_preschool, beauty_spa, home_service]
        v = [0.1, 0.1, 0.1, 0.1]
        if any(k in low for k in ("certified", "databricks", "claude", "architect", "analyst", "ccar")):
            v[0] = 0.99
        if any(k in low for k in ("przedszkol", "dzieck", "pediatr", "basen")):
            v[1] = 0.99
        if any(k in low for k in ("manicur", "paznokc", "kosmetycz", "hybryd")):
            v[2] = 0.99
        if any(k in low for k in ("piec", "kominiarz", "hydraulik", "kurier")):
            v[3] = 0.99
        return v


class TestAutoSentimentScheduleAndLock(unittest.TestCase):
    def test_default_interval_is_15_min_and_configurable(self) -> None:
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("ALFRED_SENTIMENT_INTERVAL_MINUTES", None)
            os.environ.pop("ALFRED_SENTIMENT_AUTO_ENABLED", None)
            cfg = normalize_sentiment_model_config({})
            self.assertEqual(DEFAULT_SENTIMENT_INTERVAL_MINUTES, 15)
            self.assertTrue(cfg["auto_enabled"])
            self.assertEqual(cfg["auto_interval_minutes"], 15)

        cfg_30 = normalize_sentiment_model_config({"auto_interval_minutes": 30, "auto_enabled": True})
        self.assertEqual(cfg_30["auto_interval_minutes"], 30)
        self.assertTrue(cfg_30["auto_enabled"])

        cfg_zero = normalize_sentiment_model_config({"auto_interval_minutes": 0})
        self.assertFalse(cfg_zero["auto_enabled"])

        cfg_cap = normalize_sentiment_model_config({"auto_interval_minutes": 9999})
        self.assertEqual(cfg_cap["auto_interval_minutes"], 1440)

    def test_non_overlapping_lock_prevents_concurrent_runs_and_clears_stale(self) -> None:
        r = _FakeRedis()
        owner1 = "orchestrator:live:1"
        owner2 = "admin-ui:manual-live:2"
        self.assertTrue(try_acquire_sentiment_run_lock(r, owner1, ttl_s=900))
        try:
            # Second caller must be rejected immediately while owner1 holds lock
            self.assertFalse(try_acquire_sentiment_run_lock(r, owner2, ttl_s=900))
            # Wrong owner cannot release owner1's lock
            release_sentiment_run_lock(r, owner2)
            self.assertEqual(r.get(SENTIMENT_RUN_LOCK_REDIS_KEY), owner1.encode("utf-8"))
        finally:
            release_sentiment_run_lock(r, owner1)
        self.assertIsNone(r.get(SENTIMENT_RUN_LOCK_REDIS_KEY))

        # Stale lock left in Redis by a crashed orchestrator container is cleared only for matching source prefix
        r.set(SENTIMENT_RUN_LOCK_REDIS_KEY, "orchestrator:live:crashed")
        self.assertFalse(clear_stale_sentiment_run_lock(r, "admin-ui"))
        self.assertTrue(clear_stale_sentiment_run_lock(r, "orchestrator"))
        self.assertIsNone(r.get(SENTIMENT_RUN_LOCK_REDIS_KEY))

    def test_trigger_scheduled_job_skips_when_sentiment_already_running(self) -> None:
        r = _FakeRedis()
        r.set(SENTIMENT_RUN_LOCK_REDIS_KEY, "orchestrator:live:active")
        scored_called = {"n": 0}
        ctx = SimpleNamespace(
            privacy_store=SimpleNamespace(_r=r),
            sentiment=SimpleNamespace(score_pending=lambda **kw: scored_called.__setitem__("n", 1)),
            debug_mode=False,
        )
        ext = AdminExtensions(ctx)
        res = ext.trigger_scheduled_job("sentiment_live")
        self.assertFalse(res["ok"])
        self.assertTrue(res["skipped"])
        self.assertEqual(res["reason"], "already_running")
        self.assertEqual(scored_called["n"], 0)


class TestCalendarSubjectEstimation(unittest.TestCase):
    def test_prefix_parsing_including_leading_space_and_double_colon(self) -> None:
        g1 = infer_calendar_event_subject(summary="Marta: Rada Rodziców")
        self.assertEqual(g1.concerns, ("marta",))
        self.assertEqual(g1.concerns_label, "Marta")
        self.assertEqual(g1.method, "prefix")
        self.assertEqual(g1.clean_summary, "Rada Rodziców")

        g2 = infer_calendar_event_subject(summary=" Marta: CCAR-F: Claude Certified Architect - Foundations")
        self.assertEqual(g2.concerns, ("marta",))
        self.assertEqual(g2.method, "prefix")
        self.assertEqual(g2.clean_summary, "CCAR-F: Claude Certified Architect - Foundations")

        g3 = infer_calendar_event_subject(summary="Przemek: Warszawa")
        self.assertEqual(g3.concerns, ("przemek",))
        self.assertEqual(g3.clean_summary, "Warszawa")

        g4 = infer_calendar_event_subject(summary="[Romek] Basen i pływanie")
        self.assertEqual(g4.concerns, ("romek",))
        self.assertEqual(g4.method, "prefix")

        g5 = infer_calendar_event_subject(summary="Przemek i Marta: Kolacja")
        self.assertEqual(g5.concerns, ("przemek", "marta"))
        self.assertEqual(g5.concerns_label, "Przemek i Marta")

        g6 = infer_calendar_event_subject(summary="Wszyscy: Wyjazd w góry")
        self.assertEqual(g6.concerns, ("przemek", "marta", "romek"))
        self.assertEqual(g6.concerns_label, "Cała rodzina")

    def test_non_person_colon_does_not_false_match_prefix(self) -> None:
        g = infer_calendar_event_subject(summary="CCAR-F: Exam Review")
        self.assertNotEqual(g.method, "prefix")
        self.assertEqual(g.concerns, ("household",))

    def test_inflected_mentions_and_attendees(self) -> None:
        g_m = infer_calendar_event_subject(summary="Wizyta u alergologa", description="Kontrola z Romkiem")
        self.assertEqual(g_m.concerns, ("romek",))
        self.assertEqual(g_m.method, "mention")

        g_att = infer_calendar_event_subject(
            summary="Konsultacja",
            attendees=("Marta Kowalska marta@example.com",),
            organizer="admin@terminka.com",
        )
        self.assertEqual(g_att.concerns, ("marta",))
        self.assertEqual(g_att.method, "attendee")

    def test_semantic_estimation_without_prefix(self) -> None:
        g_manicure = infer_calendar_event_subject(
            summary="Manicure hybrydowy — NSN studio paznokci",
            location="Armii Krajowej 4b, Wrocław",
            description="Personel: Svetlanka",
        )
        self.assertEqual(g_manicure.concerns, ("marta",))
        self.assertEqual(g_manicure.method, "semantic")

        g_preschool = infer_calendar_event_subject(summary="Zebranie w przedszkolu Maple Bear")
        self.assertEqual(g_preschool.concerns, ("romek",))
        self.assertEqual(g_preschool.method, "semantic")

        g_barber = infer_calendar_event_subject(summary="Barber strzyżenie")
        self.assertEqual(g_barber.concerns, ("przemek",))
        self.assertEqual(g_barber.method, "semantic")

        g_home = infer_calendar_event_subject(summary="Przegląd pieca gazowego i kominiarz")
        self.assertEqual(g_home.concerns, ("household",))
        self.assertEqual(g_home.method, "semantic")

        g_vac = infer_calendar_event_subject(summary="Wakacje nad morzem")
        self.assertEqual(g_vac.concerns, ("przemek", "marta", "romek"))
        self.assertEqual(g_vac.concerns_label, "Cała rodzina")

    def test_e5_dynamic_same_calendar_exemplar_matching(self) -> None:
        now = dt.datetime(2026, 12, 29, 10, 0)
        evs = [
            CalendarEvent(start=now, end=None, summary="Marta: CCAR-F: Claude Certified Architect - Foundations"),
            CalendarEvent(start=now, end=None, summary="Databricks Certified Data Analyst Associate"),
            CalendarEvent(start=now, end=None, summary="Spotkanie ogólne"),
        ]
        enriched = enrich_calendar_events_subjects(evs, embedder=_ToyEmbedder())
        self.assertEqual(enriched[0].concerns, ("marta",))
        self.assertEqual(enriched[0].concerns_method, "prefix")
        # Learned semantically from same-calendar Marta certification exemplar!
        self.assertEqual(enriched[1].concerns, ("marta",))
        self.assertEqual(enriched[1].concerns_method, "semantic")
        # Ambiguous event remains safely household
        self.assertEqual(enriched[2].concerns, ("household",))
        self.assertEqual(enriched[2].concerns_method, "shared_default")

    def test_ics_parser_preserves_multiple_attendees_and_proactive_routes_recipient(self) -> None:
        ics = """BEGIN:VCALENDAR
VERSION:2.0
BEGIN:VEVENT
UID:ev-1
DTSTART:20261229T180000
DTEND:20261229T193000
ORGANIZER;CN=admin@terminka.com:mailto:admin@terminka.com
ATTENDEE;CN=Marta:mailto:marta@example.com
ATTENDEE;CN=Studio:mailto:studio@example.com
SUMMARY:Manicure hybrydowy — NSN studio paznokci
LOCATION:Armii Krajowej 4b
END:VEVENT
END:VCALENDAR
"""
        parsed = parse_ics_events(ics)
        self.assertEqual(len(parsed), 1)
        self.assertEqual(len(parsed[0].attendees), 2)
        enriched = enrich_calendar_events_subjects(parsed)
        self.assertEqual(enriched[0].concerns, ("marta",))

        # ProactiveMonitor preview uses inferred solo adult as recipient on shared calendar
        fake_cal = SimpleNamespace(
            ics_urls=("http://x",),
            has_sources=lambda: True,
            upcoming_events=lambda **kw: enriched,
        )
        mon = ProactiveMonitor(
            broker=NotificationBroker(pg=None),
            calendar=fake_cal,
            travel=TravelTimeEstimator(),
            pg=None,
        )
        items = mon.preview_upcoming_schedule(now=dt.datetime(2026, 12, 29, 10, 0), days=2)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["recipient"], "marta")
        self.assertEqual(items[0]["concerns_label"], "Marta")

        # TurnHandler prompt injects `dotyczy: Marta`
        prompt_ctx = TurnHandler._format_facts(
            [],
            "",
            None,
            agenda_items=[
                {
                    "kind": "calendar",
                    "title": "Manicure hybrydowy — NSN studio paznokci",
                    "when": "2026-12-29 18:00",
                    "location": "Armii Krajowej 4b",
                    "calendar_name": "Wspólny",
                    "concerns_label": "Marta",
                }
            ],
        )
        self.assertIn("dotyczy: Marta", prompt_ctx)


if __name__ == "__main__":
    unittest.main()

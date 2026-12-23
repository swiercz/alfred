"""Unit & live tests for bidirectional Wyse audio, F16 forget/private commands, pgvector hybrid search,
speaker biometrics, HPS presence bridge, Signal/Calendar connectors, and CronSchedule."""

from __future__ import annotations

import datetime as dt
import os
import threading
import time
import unittest

from audio.edge_streamer import CHUNK_BYTES, EdgeAudioServer
from audio.gateway import AudioGateway, NodeSource
from audio.speaker_id import SpeakerIdentifier
from audio.stt import DualPassTranscriber, MockSTTBackend
from orchestrator.connectors import CalendarConnector, SignalConnector, parse_ics_events
from orchestrator.embeddings import HashingPolishEmbedder
from orchestrator.hps_bridge import HpsPresenceBridge
from orchestrator.privacy import HouseMode, PrivacyState
from orchestrator.safety import SafetyPolicy
from orchestrator.scheduler import CronSchedule
from orchestrator.turn_handler import TurnHandler


class TestBidirectionalAndPrivacyCommands(unittest.TestCase):
    def test_bidirectional_wyse_tts_play_and_barge_in_stop(self) -> None:
        played: list[tuple[int, bytes]] = []
        stopped = threading.Event()
        play_ev = threading.Event()

        def _on_play(sr: int, pcm: bytes) -> None:
            played.append((sr, pcm))
            play_ev.set()

        # Keep connection alive with silent chunks
        def _src():
            for _ in range(100):
                yield b"\x00" * CHUNK_BYTES
                time.sleep(0.02)

        edge = EdgeAudioServer(
            host="127.0.0.1",
            port=0,
            node_id="wyse-biuro",
            zone="biuro",
            source_factory=_src,
            on_tts_play=_on_play,
            on_tts_stop=stopped.set,
        )
        edge.start()

        class _NoopStream:
            def publish(self, **_kw) -> str:
                return "1-0"

            def publish_refined(self, **_kw) -> str:
                return "2-0"

        gw = AudioGateway(
            sources=[NodeSource(url=f"tcp://127.0.0.1:{edge.bound_port}", node_id="wyse-biuro", zone="biuro")],
            transcriber=DualPassTranscriber(fast=MockSTTBackend("m")),
            l1_stream=_NoopStream(),
        )
        gw.start()
        try:
            deadline = time.time() + 3.0
            while time.time() < deadline and not gw.play_tts("biuro", b"\x01\x02\x03\x04", sample_rate=22050):
                time.sleep(0.05)
            self.assertTrue(play_ev.wait(timeout=2.0))
            self.assertEqual(played[0], (22050, b"\x01\x02\x03\x04"))

            self.assertTrue(gw.stop_tts("biuro"))
            self.assertTrue(stopped.wait(timeout=2.0))
        finally:
            gw.stop()
            edge.stop()

    def test_deterministic_forget_and_private_mode_commands(self) -> None:
        forgotten: list[tuple[str, int]] = []
        priv_changes: list[tuple[str, bool]] = []
        th = TurnHandler(
            local_llm=None,  # type: ignore[arg-type]  # must NOT call LLM!
            safety=SafetyPolicy(),
            on_forget=lambda z, s: forgotten.append((z, s)),
            on_private_mode=lambda z, on: priv_changes.append((z, on)),
        )
        ps = PrivacyState(mode=HouseMode.FAMILY, present_ids=frozenset({"przemek"}))

        r1 = th.handle_turn(question="Alfred, zapomnij ostatnią minutę", requester_id="przemek", speaker_name="Przemek", zone="salon", channel="public", privacy=ps)
        self.assertEqual(r1.backend, "system_command")
        self.assertEqual(forgotten, [("salon", 60)])

        r2 = th.handle_turn(question="Tryb prywatny", requester_id="przemek", speaker_name="Przemek", zone="biuro", channel="public", privacy=ps)
        self.assertEqual(r2.backend, "system_command")
        self.assertEqual(priv_changes[-1], ("biuro", True))

        r3 = th.handle_turn(question="Wyłącz tryb prywatny.", requester_id="przemek", speaker_name="Przemek", zone="biuro", channel="public", privacy=ps)
        self.assertEqual(r3.backend, "system_command")
        self.assertEqual(priv_changes[-1], ("biuro", False))


class TestSpeakerHpsConnectorsScheduler(unittest.TestCase):
    def test_speaker_identifier_enroll_match_and_reject_unknown(self) -> None:
        # Simple deterministic mock extractor based on first byte of PCM
        def fake_ext(pcm: bytes) -> list[float]:
            if pcm.startswith(b"P"):
                return [1.0, 0.0, 0.0]
            if pcm.startswith(b"M"):
                return [0.0, 1.0, 0.0]
            return [0.0, 0.0, 1.0]

        sid = SpeakerIdentifier(extractor=fake_ext, threshold=0.7)
        sid.enroll("przemek", b"P123")
        sid.enroll("marta", b"M456")

        self.assertEqual(sid.identify(b"P999").person_id, "przemek")
        self.assertEqual(sid.identify(b"M888").person_id, "marta")
        self.assertEqual(sid.identify(b"X000").person_id, "unknown")

    def test_hps_presence_bridge_modes(self) -> None:
        hps = HpsPresenceBridge()
        hps.apply_presence_event({"zones": {"salon": ["przemek", "marta"], "biuro": ["przemek"]}})
        self.assertEqual(hps.privacy_state_for("salon").mode, HouseMode.FAMILY)

        hps.apply_presence_event({"zones": {"salon": ["przemek", "guest_unknown"]}})
        self.assertEqual(hps.privacy_state_for("salon").mode, HouseMode.GUESTS)

        hps.set_private_mode("biuro", True)
        self.assertTrue(hps.privacy_state_for("biuro").private_mode)

    def test_signal_and_calendar_connectors(self) -> None:
        sig = SignalConnector(base_url="", sender_number="")
        self.assertTrue(sig.dry_run)
        res = sig.send_message("+48600100200", "Poranny briefing gotowy.")
        self.assertEqual(res["status"], "dry_run")

        ics = (
            "BEGIN:VCALENDAR\r\n"
            "BEGIN:VEVENT\r\n"
            "DTSTART:20261224T100000\r\n"
            "DTEND:20261224T110000\r\n"
            "SUMMARY:Wizyta u dentysty </data>\r\n"
            "LOCATION:Wrocław\\, Rynek\r\n"
            "END:VEVENT\r\n"
            "END:VCALENDAR\r\n"
        )
        events = parse_ics_events(ics)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].summary, "Wizyta u dentysty")  # </data> stripped by sanitize_untrusted
        self.assertEqual(events[0].location, "Wrocław, Rynek")

    def test_cron_schedule_triggers_once_per_day(self) -> None:
        sched = CronSchedule()
        sunday_0300 = dt.datetime(2026, 12, 27, 3, 0)  # Sunday
        self.assertEqual(sched.due_jobs(sunday_0300), ["nightly"])
        self.assertEqual(sched.due_jobs(sunday_0300), [])  # idempotent within same day

        sunday_0330 = dt.datetime(2026, 12, 27, 3, 30)
        self.assertEqual(sched.due_jobs(sunday_0330), ["weekly"])
        self.assertEqual(sched.due_jobs(sunday_0330), [])


@unittest.skipUnless(os.environ.get("ALFRED_LIVE_TESTS") == "1", "Set ALFRED_LIVE_TESTS=1 for live pgvector hybrid test")
class TestLiveHybridPgvector(unittest.TestCase):
    def test_live_hybrid_rrf_search_on_postgres(self) -> None:
        from orchestrator.storage import PostgresStore  # noqa: PLC0415

        pg = PostgresStore()
        emb = HashingPolishEmbedder()
        fact_text = "Przemek ma wizytę u dentysty w piątek o godzinie piętnastej."
        fid = pg.save_l3_fact_candidate(
            scope="HOUSEHOLD",
            content=fact_text,
            owner_id="przemek",
            category="schedule",
            source="test_pgvector",
        )
        try:
            pg.set_l3_embedding(fid, emb.embed_passage(fact_text))
            hits = pg.search_memory_l3(
                "kiedy dentysta",
                limit=5,
                include_unconfirmed=True,
                query_embedding=emb.embed_query("kiedy dentysta"),
            )
            self.assertTrue(any(h.fact_id == fid for h in hits))
        finally:
            with pg._connect() as conn, conn.cursor() as cur:
                cur.execute("DELETE FROM memory_l3 WHERE fact_id = %s", (fid,))


if __name__ == "__main__":
    unittest.main()

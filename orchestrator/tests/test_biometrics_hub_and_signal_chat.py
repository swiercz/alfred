"""Unit tests for:
1. Dedicated Voice Biometrics Hub (sample label edit, sample move/reassign, profile merge/reassign,
   STRICT_LOCAL post-factum clip inbox, L1 retroactive speaker attribution, and Cleanup Center integration).
2. Two-way Signal 1:1 (Note-to-Self & Dedicated SIM) and Signal Group Chat (`SignalConnector` + `SignalChatWorker`
   + Admin Signal group/config API), 100% mocked with ZERO live Gemini calls.
"""

from __future__ import annotations

import base64
import datetime as dt
import io
import json
import math
import struct
import tempfile
import threading
import unittest
import urllib.request
import wave
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any

from types import SimpleNamespace
from audio.speaker_id import SpeakerIdentifier
from orchestrator.admin_server import AlfredAdminContext, make_admin_handler
from orchestrator.connectors import (
    SignalConnector,
    encode_signal_api_group_id,
    normalize_signal_accounts_list,
    parse_signal_envelope,
)
from orchestrator.fast_retrieval import RetrievalBundle
from orchestrator.persons import PersonProfile, PersonRegistry
from orchestrator.privacy import HouseMode
from orchestrator.router import RouteDecision, RouteTarget
from orchestrator.signal_worker import (
    SignalChatWorker,
    load_signal_chat_config,
    save_signal_chat_config,
    strip_signal_mention,
)
from orchestrator.turn_handler import TurnResult


def _make_tone_wav(freq_hz: float, duration_s: float = 1.1, sr: int = 16000, amp: float = 0.45) -> bytes:
    n = int(sr * duration_s)
    samples = [int(32767 * amp * math.sin(2.0 * math.pi * freq_hz * i / sr)) for i in range(n)]
    pcm = struct.pack(f"<{n}h", *samples)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm)
    return buf.getvalue()


def _tone_extractor(pcm16: bytes) -> list[float]:
    """Deterministic toy speaker embedding based on zero-crossing rate (separates low vs high tones)."""
    if len(pcm16) < 640:
        return []
    n = len(pcm16) // 2
    vals = struct.unpack(f"<{n}h", pcm16[: n * 2])
    zcr = sum(1 for i in range(1, n) if (vals[i - 1] < 0) != (vals[i] < 0)) / max(1, n - 1)
    # 180 Hz -> zcr ~0.0225; 520 Hz -> zcr ~0.065; map cleanly to orthogonal-ish 4D vectors
    if zcr < 0.04:
        return [0.98, 0.15, 0.05, 0.0]
    return [0.05, 0.15, 0.98, 0.0]


class _FakeRedis:
    def __init__(self) -> None:
        self.kv: dict[str, str] = {}

    def get(self, k: str) -> str | None:
        return self.kv.get(k)

    def set(self, k: str, v: Any, nx: bool = False, ex: int | None = None) -> bool:
        if nx and k in self.kv:
            return False
        self.kv[k] = str(v)
        return True

    def setex(self, k: str, ttl: int, v: Any) -> bool:
        self.kv[k] = str(v)
        return True

    def exists(self, k: str) -> int:
        return 1 if k in self.kv else 0

    def incr(self, k: str) -> int:
        cur = int(self.kv.get(k, "0")) + 1
        self.kv[k] = str(cur)
        return cur

    def delete(self, *keys: str) -> int:
        cnt = 0
        for k in keys:
            if k in self.kv:
                del self.kv[k]
                cnt += 1
        return cnt

    def dbsize(self) -> int:
        return len(self.kv)

    def flushdb(self) -> None:
        self.kv.clear()

    def flushall(self) -> None:
        self.kv.clear()

    def keys(self, pattern: str = "*") -> list[str]:
        return list(self.kv.keys())

    def smembers(self, k: str) -> set[str]:
        return set()

    def xlen(self, k: str) -> int:
        return 0

    def xtrim(self, k: str, maxlen: int = 0) -> int:
        return 0

    def info(self, section: str = "") -> dict[str, Any]:
        return {"used_memory_human": "1M"}


class _FakePG:
    def __init__(self) -> None:
        self.l1_rows: list[dict[str, Any]] = []
        self.archived_msgs: list[dict[str, Any]] = []
        self._next_l1 = 100
        profs = [
            PersonProfile("przemek", "Przemek", "full", "domownik", "m", {}, phone_number="+48665763670", signal_id="+48665763670"),
            PersonProfile("marta", "Marta", "full", "domownik", "f", {}, phone_number="+48517459221", signal_id="+48517459221"),
            PersonProfile("romek", "Romek", "none", "dziecko", "m", {}),
            PersonProfile("babcia", "Babcia Krysia", "none", "rodzina", "f", {}, phone_number="+48600111222"),
        ]
        self.registry = PersonRegistry({p.person_id: p for p in profs})

    def load_persons(self) -> PersonRegistry:
        return self.registry

    def load_router_examples(self) -> list[tuple[str, str, str]]:
        return []

    def log_egress(self, *args: Any, **kwargs: Any) -> None:
        pass

    def save_l1_utterance(self, *, zone: str, speaker: str, text: str, **kwargs: Any) -> int:
        uid = self._next_l1
        self._next_l1 += 1
        self.l1_rows.append(
            {
                "utterance_id": uid,
                "external_utterance_id": kwargs.get("external_utterance_id"),
                "zone": zone,
                "speaker": speaker,
                "text": text,
                "text_refined": None,
                "stt_model_refined": None,
                "ts": dt.datetime.now(dt.timezone.utc).isoformat(),
                "session_id": None,
                "scope": "HOUSEHOLD",
            }
        )
        return uid

    def apply_l1_refinement(
        self,
        *,
        external_utterance_id: str,
        text_refined: str,
        stt_model_refined: str,
        confidence: float | None = None,
    ) -> bool:
        for r in self.l1_rows:
            if r.get("external_utterance_id") == external_utterance_id:
                r["text_refined"] = text_refined
                r["stt_model_refined"] = stt_model_refined
                return True
        return False

    def admin_list_l1_for_speaker_attribution(
        self,
        *,
        speaker_filter: str = "unknown",
        query: str = "",
        date_from: str = "",
        date_to: str = "",
        limit: int = 60,
        include_vaults: bool = False,
        **_kw: Any,
    ) -> list[dict[str, Any]]:
        out = []
        for r in self.l1_rows:
            sp_l = r["speaker"].lower()
            if speaker_filter == "unknown" and not (sp_l in ("unknown", "guest", "gosc") or sp_l.startswith("speaker_")):
                continue
            if speaker_filter == "clusters" and not sp_l.startswith("speaker_"):
                continue
            if speaker_filter not in ("unknown", "clusters", "all") and sp_l != speaker_filter.lower():
                continue
            if query and query.lower() not in r["text"].lower():
                continue
            out.append(dict(r))
        return out[:limit]

    def admin_reassign_l1_speaker(
        self,
        utterance_ids: list[Any],
        person_id: str,
        *,
        allow_vaults: bool = False,
    ) -> dict[str, Any]:
        id_set = {int(x) for x in utterance_ids}
        updated = []
        for r in self.l1_rows:
            if r["utterance_id"] in id_set:
                r["speaker"] = person_id
                updated.append(r["utterance_id"])
        return {"ok": True, "person_id": person_id, "updated": len(updated), "utterance_ids": updated, "l2_marked_recompress": 0}

    def admin_selective_wipe(self, *, categories: list[str], dry_run: bool = True, include_vaults: bool = False) -> dict[str, Any]:
        counts = {c: 0 for c in categories}
        counts["total"] = 0
        return {"dry_run": dry_run, "categories": list(categories), "counts": counts}

    def admin_wipe_all_memory(self, *, dry_run: bool = True, include_vaults: bool = False) -> dict[str, Any]:
        return {"dry_run": dry_run, "counts": {"l1": len(self.l1_rows), "total": len(self.l1_rows)}}

    def admin_all_databases_overview(self, *, include_vaults: bool = False) -> dict[str, Any]:
        return {"alfred": {"available": True, "size_bytes": 1024, "total_rows": 0, "counts": {}}}

    def admin_wipe_alfred_database_complete(self, *, reset_persons: bool = False) -> dict[str, Any]:
        self.l1_rows.clear()
        return {"tables_count": 18, "persons_reset_to_defaults": reset_persons}

    def admin_memory_stats(self, *, include_vaults: bool = False) -> dict[str, Any]:
        return {"l1": {"total": len(self.l1_rows)}, "l2": {"total": 0}, "l3": {"total": 0}, "kg": {"entities": 0, "relations": 0}, "chat_apps": {}}

    def save_archived_message(self, **kwargs: Any) -> int:
        self.archived_msgs.append(dict(kwargs))
        return len(self.archived_msgs)


class _StubSTT:
    model_name = "mock-stt"

    def __init__(self, text: str = "Hej, sprawdzamy transkrypcję.") -> None:
        self.text = text

    def transcribe(self, pcm16: bytes, language: str = "pl") -> Any:
        return SimpleNamespace(text=self.text, confidence=0.95, language="pl", model=self.model_name, is_hallucination=False)


class _FakeBridges:
    def __init__(self) -> None:
        self.signal_api_url = "http://fake-signal:8080"

    def signal_status(self) -> dict[str, Any]:
        return {
            "ok": True,
            "url": self.signal_api_url,
            "accounts": ["+48665763670"],
            "accounts_detail": [{"number": "+48665763670", "aci": "39bd6e09-9f1b-4db4-b9cc-599f3aeca5cc"}],
            "about": {"mode": "json-rpc", "version": "0.102"},
        }

    def purge_chat_logins(self, **kwargs: Any) -> dict[str, Any]:
        return {"results": {"signal": {"status": "cleared"}}}


class _FakeDocker:
    def available(self) -> bool:
        return False

    def restart_service(self, svc: str) -> dict[str, Any]:
        return {"restarted": False}


class _FakeLLM:
    urls = {"continuous": "http://mock-bocian", "night": "http://mock-gemma"}

    def run_skill(self, name: str, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return {"store": "Biedronka", "total": "42.50", "currency": "PLN", "items": [{"name": "Mleko", "price": "4.50"}]}


class _FakeGemini:
    api_key = ""


class BiometricsHubAndCleanupTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.vp_path = Path(self.tmp.name) / "voiceprints.json"
        self.env_path = Path(self.tmp.name) / ".env"
        self.env_path.write_text("ALFRED_RESIDENT_PHONES=przemek:+48665763670,marta:+48517459221\n", encoding="utf-8")

        self.sid = SpeakerIdentifier(
            extractor=_tone_extractor,
            threshold=0.70,
            min_margin=0.05,
            model_name="mock-cam++",
            profiles_path=self.vp_path,
        )
        self.pg = _FakePG()
        self.fake_redis = _FakeRedis()
        self.fake_redis_l1 = _FakeRedis()
        self.ctx = AlfredAdminContext(
            pg=self.pg,  # type: ignore[arg-type]
            env_path=self.env_path,
            docker=_FakeDocker(),  # type: ignore[arg-type]
            llm=_FakeLLM(),  # type: ignore[arg-type]
            gemini=_FakeGemini(),  # type: ignore[arg-type]
            bridges=_FakeBridges(),  # type: ignore[arg-type]
            stt_backend=_StubSTT("Kupiliśmy chleb i masło."),
            speaker_identifier=self.sid,
            enable_embedder=False,
            debug_mode=True,
        )
        self.ctx.privacy_store._r = self.fake_redis
        self.ctx.redis_l1._r = self.fake_redis_l1
        self.ctx.l1_stream._r = self.fake_redis
        self.ctx.hps.registry = self.pg.registry

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), make_admin_handler(self.ctx))
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()

    def _req(self, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        url = f"http://127.0.0.1:{self.port}{path}"
        if body is None:
            with urllib.request.urlopen(url, timeout=5) as r:
                return json.loads(r.read().decode("utf-8"))
        req = urllib.request.Request(
            url,
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=5) as r:
            return json.loads(r.read().decode("utf-8"))

    def test_sample_label_edit_sample_reassign_and_profile_reassign(self) -> None:
        wav_low = base64.b64encode(_make_tone_wav(180.0)).decode("ascii")
        wav_high = base64.b64encode(_make_tone_wav(520.0)).decode("ascii")

        e1 = self._req("/api/audio/biometrics/enroll", {"person_id": "przemek", "audio_b64": wav_low, "label": "Stara etykieta"})
        sid1 = e1["sample"]["sample_id"]
        e2 = self._req("/api/audio/biometrics/enroll", {"person_id": "przemek", "audio_b64": wav_high, "label": "Pomyłkowy głos Marty"})
        sid2 = e2["sample"]["sample_id"]

        # 1. Edit label
        upd = self._req("/api/audio/biometrics/sample/update", {"person_id": "przemek", "sample_id": sid1, "label": "Głos Przemka biuro"})
        self.assertEqual(upd["label"], "Głos Przemka biuro")
        p_samples = upd["biometrics"]["profiles_by_id"]["przemek"]["samples"]
        self.assertTrue(any(s["sample_id"] == sid1 and s["label"] == "Głos Przemka biuro" for s in p_samples))

        # 2. Move/reassign misattributed WAV sample from przemek -> marta (rebuilds BOTH centroids!)
        mv = self._req("/api/audio/biometrics/sample/reassign", {"from_person_id": "przemek", "sample_id": sid2, "to_person_id": "marta"})
        self.assertTrue(mv["ok"])
        profs = mv["biometrics"]["profiles_by_id"]
        self.assertEqual(profs["przemek"]["samples_count"], 1)
        self.assertEqual(profs["marta"]["samples_count"], 1)

        # Verify centroids now accurately separate low (przemek) vs high (marta) tones!
        v_low = self._req("/api/audio/biometrics/verify", {"audio_b64": wav_low})
        v_high = self._req("/api/audio/biometrics/verify", {"audio_b64": wav_high})
        self.assertEqual(v_low["detected_speaker"], "przemek")
        self.assertEqual(v_high["detected_speaker"], "marta")

        # 3. Profile reassign (move entire marta profile -> babcia)
        pmv = self._req("/api/audio/biometrics/profile/reassign", {"from_person_id": "marta", "to_person_id": "babcia"})
        self.assertEqual(pmv["moved_samples"], 1)
        self.assertNotIn("marta", pmv["biometrics"]["profiles_by_id"])
        self.assertIn("babcia", pmv["biometrics"]["profiles_by_id"])

    def test_post_factum_inbox_capture_assign_and_retroactive_l1_update(self) -> None:
        wav_high = base64.b64encode(_make_tone_wav(520.0)).decode("ascii")
        # Speak in continuous mode with speaker="auto", no enrolled voices yet, save_to_memory=True
        listen_res = self._req(
            "/api/audio/listen",
            {
                "audio_b64": wav_high,
                "speaker": "auto",
                "zone": "kuchnia",
                "house_mode": "FAMILY",
                "save_to_memory": True,
            },
        )
        self.assertEqual(listen_res["speaker"], "speaker_1")
        self.assertEqual(listen_res["speaker_name"], "Osoba#1")
        self.assertTrue(listen_res["biometrics"]["is_unknown_cluster"])
        self.assertTrue(listen_res["saved_to_memory"])
        clip_id = listen_res["inbox_clip_id"]
        l1_uid = listen_res["memory_save"]["utterance_id"]
        self.assertIsNotNone(clip_id)
        self.assertIsNotNone(l1_uid)

        # Inbox lists the clip & serves its playable WAV
        inbox = self._req("/api/audio/biometrics/inbox?only_unassigned=1")
        self.assertEqual(len(inbox["clips"]), 1)
        self.assertEqual(inbox["clips"][0]["clip_id"], clip_id)
        self.assertEqual(inbox["clips"][0]["l1_utterance_id"], l1_uid)

        with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/api/audio/biometrics/inbox/audio?clip_id={clip_id}") as r:
            self.assertEqual(r.headers.get("Content-Type"), "audio/wav")
            self.assertTrue(r.read(4) == b"RIFF")

        # Unattributed L1 endpoint lists the unknown utterance
        unattr = self._req("/api/audio/biometrics/unattributed-l1?speaker=unknown")
        self.assertEqual([x["utterance_id"] for x in unattr["rows"]], [l1_uid])

        # Assign clip post-factum to Marta (enrolls voiceprint + retroactively fixes memory_l1.speaker!)
        asgn = self._req(
            "/api/audio/biometrics/inbox/assign",
            {"clip_id": clip_id, "person_id": "marta", "enroll_sample": True, "update_l1": True},
        )
        self.assertTrue(asgn["ok"])
        self.assertTrue(asgn["enrolled"])
        self.assertEqual(asgn["l1_updated"]["updated"], 1)
        self.assertIn("marta", asgn["biometrics"]["profiles_by_id"])
        self.assertEqual(self.pg.l1_rows[0]["speaker"], "marta")

        # Now unattributed unknown L1 list is empty AND only_unassigned inbox hides the assigned clip!
        unattr_after = self._req("/api/audio/biometrics/unattributed-l1?speaker=unknown")
        self.assertEqual(unattr_after["rows"], [])
        inbox_un_after = self._req("/api/audio/biometrics/inbox?only_unassigned=1")
        self.assertEqual(inbox_un_after["clips"], [])
        # Confidently recognized Marta speaking next MUST also be hidden from only_unassigned inbox!
        listen_conf = self._req(
            "/api/audio/listen",
            {
                "audio_b64": wav_high,
                "speaker": "auto",
                "zone": "kuchnia",
                "house_mode": "FAMILY",
                "save_to_memory": False,
            },
        )
        self.assertEqual(listen_conf["speaker"], "marta")
        self.assertTrue(listen_conf["biometrics"]["confident"])
        inbox_un_conf = self._req("/api/audio/biometrics/inbox?only_unassigned=1")
        self.assertEqual(inbox_un_conf["clips"], [])
        self.assertEqual(self._req("/api/audio/biometrics")["storage_summary"]["unassigned_inbox_clips"], 0)
        # Independent 2-checkbox inbox filters: include_recognized vs include_assigned!
        only_rec = self._req("/api/audio/biometrics/inbox?include_recognized=1&include_assigned=0")["clips"]
        self.assertEqual(len(only_rec), 1)
        self.assertTrue(only_rec[0]["confident"])
        self.assertIsNone(only_rec[0]["assigned_person_id"])
        only_asg = self._req("/api/audio/biometrics/inbox?include_recognized=0&include_assigned=1")["clips"]
        self.assertEqual(len(only_asg), 1)
        self.assertEqual(only_asg[0]["assigned_person_id"], "marta")
        both = self._req("/api/audio/biometrics/inbox?include_recognized=1&include_assigned=1")["clips"]
        self.assertEqual(len(both), 2)

    def test_cleanup_center_includes_biometrics_selective_wipe_and_factory_reset(self) -> None:
        wav_low = base64.b64encode(_make_tone_wav(180.0)).decode("ascii")
        self._req("/api/audio/biometrics/enroll", {"person_id": "przemek", "audio_b64": wav_low, "label": "Próbka 1"})
        self._req("/api/audio/stt", {"audio_b64": wav_low})  # creates 1 inbox clip

        # /api/memory/stats exposes biometrics counts
        stats = self._req("/api/memory/stats")
        self.assertEqual(stats["biometrics"]["profiles"], 1)
        self.assertEqual(stats["biometrics"]["wav_samples"], 1)
        self.assertGreaterEqual(stats["biometrics"]["inbox_clips"], 1)

        # Selective wipe preview for biometrics ONLY
        prev = self._req("/api/memory/selective-wipe/preview", {"categories": ["biometrics"]})
        self.assertEqual(prev["counts"]["biometrics_profiles"], 1)
        self.assertEqual(prev["counts"]["biometrics_samples"], 1)
        self.assertGreaterEqual(prev["counts"]["biometrics_inbox"], 1)

        # Execute selective wipe of biometrics
        ex = self._req("/api/memory/selective-wipe", {"categories": ["biometrics"], "confirm": True})
        self.assertEqual(ex["biometrics_wiped"]["profiles_deleted"], 1)
        self.assertEqual(ex["biometrics_wiped"]["wav_samples_deleted"], 1)
        self.assertEqual(self.ctx.biometrics_storage_summary()["total_items"], 0)

        # Re-enroll and verify wipe_all_databases with wipe_biometrics=True wipes biometrics too!
        self._req("/api/audio/biometrics/enroll", {"person_id": "marta", "audio_b64": wav_low})
        nuke_prev = self._req(
            "/api/system/wipe-all-databases/preview",
            {"wipe_alfred_db": False, "wipe_bridges_db": False, "wipe_redis": False, "wipe_signal": False, "wipe_biometrics": True},
        )
        self.assertEqual(nuke_prev["biometrics"]["profiles"], 1)
        nuke_exec = self._req(
            "/api/system/wipe-all-databases",
            {
                "wipe_alfred_db": False,
                "wipe_bridges_db": False,
                "wipe_redis": False,
                "wipe_signal": False,
                "wipe_biometrics": True,
                "confirm": True,
                "confirm_phrase": "USUN WSZYSTKO",
            },
        )
        self.assertTrue(nuke_exec["ok"])
        self.assertEqual(nuke_exec["biometrics"]["profiles_deleted"], 1)
        self.assertEqual(self.ctx.biometrics_storage_summary()["profiles"], 0)

    def test_signal_chat_config_admin_endpoints(self) -> None:
        ov = self._req("/api/bridges/signal/chat-config")
        self.assertTrue(ov["ok"])
        self.assertEqual(ov["account"], "+48665763670")
        self.assertEqual(ov["topology"], "linked_device")
        self.assertEqual(ov["owner_person_id"], "przemek")

        upd = self._req(
            "/api/bridges/signal/chat-config",
            {"enabled": True, "note_to_self_enabled": True, "group_modes": {"group.TEST123": "always"}},
        )
        self.assertTrue(upd["ok"])
        self.assertEqual(upd["config"]["group_modes"]["group.TEST123"], "always")

        # Multi-resident summary exposes BOTH Przemek (paired) and Marta (unpaired, ready to pair QR) on Signal
        self.ctx.pg.admin_chat_apps_stats = lambda include_vaults=False: {"whatsapp": {}, "messenger": {}, "signal": {}}  # type: ignore[attr-defined]
        self.ctx.pg.admin_bridge_paired_accounts = lambda: {"whatsapp": [], "messenger": []}  # type: ignore[attr-defined]
        accs = self._req("/api/bridges/accounts")
        sig_res = {r["owner"]: r for r in accs["signal"]["residents"]}
        self.assertIn("przemek", sig_res)
        self.assertIn("marta", sig_res)
        self.assertTrue(sig_res["przemek"]["connected"])
        self.assertEqual(sig_res["przemek"]["number"], "+48665763670")
        self.assertFalse(sig_res["marta"]["connected"])
        self.assertTrue(sig_res["marta"]["expected_phone"])

        # Pairing QR supports resident-specific owner & device_name, and remove endpoint unlinks single account cleanly
        qr_calls: list[str] = []
        rem_calls: list[str] = []
        self.ctx.bridges.signal_qr_data_url = lambda device_name="alfred": (qr_calls.append(device_name) or {"qr_data_url": "data:image/png;base64,AA==", "device_name": device_name})  # type: ignore[method-assign]
        self.ctx.bridges.signal_remove_account = lambda number: (rem_calls.append(number) or {"account": number, "status": "removed", "http": 204})  # type: ignore[method-assign]
        qr_marta = self._req("/api/bridges/signal/qr?owner=marta")
        self.assertEqual(qr_marta["owner"], "marta")
        self.assertEqual(qr_calls[-1], "alfred-marta")
        rem_res = self._req("/api/bridges/signal/remove", {"number": "+48517459221"})
        self.assertEqual(rem_res["status"], "removed")
        self.assertEqual(rem_calls, ["+48517459221"])

    def test_dual_pass_background_stt_refines_transcript_l1_and_inbox(self) -> None:
        # Attach a deterministic 2nd-pass accurate STT mock that corrects the fast draft
        self.ctx._stt_accurate_override = _StubSTT("Kupiliśmy chleb żytni i masło z Biedronki.")
        self.ctx._stt_accurate_override.model_name = "faster-whisper:large-v3-turbo"
        wav = base64.b64encode(_make_tone_wav(180.0, duration_s=1.2)).decode("ascii")

        listen_res = self._req(
            "/api/audio/listen",
            {
                "audio_b64": wav,
                "speaker": "przemek",
                "zone": "kuchnia",
                "house_mode": "SOLO_PRZEMEK",
                "save_to_memory": True,
            },
        )
        self.assertEqual(listen_res["text"], "Kupiliśmy chleb i masło.")
        self.assertTrue(listen_res["refine_pending"])
        jid = listen_res["refine_job_id"]
        self.assertIsNotNone(jid)

        # Wait briefly for background accurate worker thread to finish
        self.ctx._stt_refine_q.join()
        ref = self._req(f"/api/audio/stt/refinements?ids={jid}")
        job = ref["jobs"][jid]
        self.assertEqual(job["status"], "done")
        self.assertTrue(job["changed"])
        self.assertEqual(job["text_refined"], "Kupiliśmy chleb żytni i masło z Biedronki.")
        self.assertEqual(job["model"], "faster-whisper:large-v3-turbo")
        self.assertTrue(job["l1_applied"])

        # Both memory_l1 AND post-factum inbox clip were updated with the refined text!
        self.assertEqual(self.pg.l1_rows[-1]["text_refined"], "Kupiliśmy chleb żytni i masło z Biedronki.")
        inbox = self._req("/api/audio/biometrics/inbox")
        clip = next(c for c in inbox["clips"] if c["clip_id"] == listen_res["inbox_clip_id"])
        self.assertEqual(clip["text"], "Kupiliśmy chleb żytni i masło z Biedronki.")
        self.assertEqual(clip["stt_model_refined"], "faster-whisper:large-v3-turbo")


class _StubSignalConnector(SignalConnector):
    def __init__(self, *, sender_number: str, aci: str = "", groups: list[dict[str, Any]] | None = None) -> None:
        super().__init__(base_url="http://mock-signal:8080", sender_number=sender_number, auto_discover=False)
        self._discovered_aci = aci
        self.dry_run = False
        self._mock_groups = list(groups or [])
        self.sent: list[dict[str, Any]] = []
        self._next_ts = 1798315000000

    def ensure_sender_number(self, *, force: bool = False) -> str:
        return self.sender_number

    def list_groups(self, *, force_refresh: bool = False) -> list[dict[str, Any]]:
        return list(self._mock_groups)

    def send_message(
        self,
        recipient: str,
        message: str,
        *,
        is_group: bool = False,
        quote_timestamp: int | None = None,
        quote_author: str | None = None,
    ) -> dict[str, Any]:
        target = self.resolve_send_group_id(recipient) if is_group else recipient
        self._next_ts += 100
        rec = {"recipient": target, "message": message, "is_group": is_group, "timestamp": self._next_ts}
        self.sent.append(rec)
        return {"status": "ok", "http": 201, **rec}


class _StubRetriever:
    def __init__(self, *, vault_withheld_on_public: bool = False) -> None:
        self.vault_withheld_on_public = vault_withheld_on_public
        self.calls: list[dict[str, Any]] = []

    def retrieve(self, **kwargs: Any) -> RetrievalBundle:
        self.calls.append(kwargs)
        ch = kwargs.get("channel", "public")
        return RetrievalBundle(
            query_embedding=None,
            pre_decision=RouteDecision(RouteTarget.LOCAL_PRIVATE, 0.9, "mock"),
            allowed_scopes=["HOUSEHOLD"] if ch == "public" else ["HOUSEHOLD", f"PRIVATE:{kwargs.get('requester_id')}"],
            vault_withheld=bool(self.vault_withheld_on_public and ch == "public"),
        )


class _StubTurnHandler:
    def __init__(self, reply_text: str = "Wszystko gotowe.", signal_details: str | None = None) -> None:
        self.reply_text = reply_text
        self.signal_details = signal_details
        self.gemini = _FakeGemini()
        self.local_llm = _FakeLLM()
        self.calls: list[dict[str, Any]] = []

    def handle_turn(self, **kwargs: Any) -> TurnResult:
        self.calls.append(kwargs)
        txt = self.reply_text
        if kwargs.get("channel") == "private":
            txt = f"[SEJF:{kwargs.get('requester_id')}] {txt}"
        return TurnResult(
            route=RouteTarget.LOCAL_PRIVATE,
            sentences=[txt],
            backend="bocian",
            signal_details=self.signal_details,
        )


class SignalChat1to1AndGroupsTests(unittest.TestCase):
    def test_account_normalization_group_id_encoding_and_envelope_parsing(self) -> None:
        norm = normalize_signal_accounts_list([{"number": "+48665763670", "aci": "aci-1"}, "+48517459221"])
        self.assertEqual(norm, [{"number": "+48665763670", "aci": "aci-1"}, {"number": "+48517459221", "aci": ""}])

        # Exact match against live signal-cli-rest-api v0.102 encoding
        self.assertEqual(
            encode_signal_api_group_id("Re8g2B6MO+G0KzH3Ak/PxrI+ZrA5O+rqSiv9jldMjLw="),
            "group.UmU4ZzJCNk1PK0cwS3pIM0FrL1B4ckkrWnJBNU8rcnFTaXY5amxkTWpMdz0=",
        )

        # Linked Device Note-to-Self syncMessage
        nts_env = {
            "envelope": {
                "sourceNumber": "+48665763670",
                "sourceUuid": "aci-1",
                "syncMessage": {
                    "sentMessage": {
                        "destinationNumber": "+48665763670",
                        "destinationUuid": "aci-1",
                        "timestamp": 1798315000000,
                        "message": "Co mam dzisiaj w planach?",
                    }
                },
            }
        }
        parsed = parse_signal_envelope(nts_env, own_number="+48665763670", own_aci="aci-1")
        assert parsed is not None
        self.assertTrue(parsed["is_note_to_self"])
        self.assertTrue(parsed["is_sync_sent"])
        self.assertEqual(parsed["group_id"], "")

        # Mention stripping
        ok, cmd = strip_signal_mention("Alfred, przypomnij o mleku")
        self.assertTrue(ok)
        self.assertEqual(cmd, "przypomnij o mleku")
        ok2, cmd2 = strip_signal_mention("@Alfred jak pogoda?")
        self.assertTrue(ok2)
        self.assertEqual(cmd2, "jak pogoda?")
        ok3, _ = strip_signal_mention("zwykła rozmowa bez wywołania")
        self.assertFalse(ok3)

    def test_linked_device_note_to_self_1to1_vault_and_antiloop(self) -> None:
        redis = _FakeRedis()
        pg = _FakePG()
        sig = _StubSignalConnector(sender_number="+48665763670", aci="aci-przemek")
        th = _StubTurnHandler(reply_text="Masz dentystę o 15:00.", signal_details="ul. Głogowska 12")
        ret = _StubRetriever()
        worker = SignalChatWorker(
            signal_connector=sig,
            turn_handler=th,  # type: ignore[arg-type]
            retriever=ret,  # type: ignore[arg-type]
            pg=pg,
            redis_client=redis,
            person_registry_provider=pg.load_persons,
        )
        now_ms = int(dt.datetime.now(dt.timezone.utc).timestamp() * 1000)

        out = worker.handle_message(
            {
                "source": "+48665763670",
                "source_uuid": "aci-przemek",
                "destination": "+48665763670",
                "timestamp": now_ms,
                "text": "Co mam dzisiaj prywatnego?",
                "is_sync_sent": True,
                "is_note_to_self": True,
                "group_id": "",
            }
        )
        self.assertEqual(out["action"], "replied")
        self.assertEqual(out["channel"], "private")
        self.assertEqual(out["requester"], "przemek")
        self.assertEqual(len(sig.sent), 1)
        self.assertEqual(sig.sent[0]["recipient"], "+48665763670")
        self.assertIn("🤖 Alfred:", sig.sent[0]["message"])
        self.assertIn("[SEJF:przemek]", sig.sent[0]["message"])
        self.assertIn("ul. Głogowska 12", sig.sent[0]["message"])

        # Simulate Signal echoing Alfred's own sent reply back via syncMessage -> MUST BE IGNORED (0 infinite loop!)
        echo_out = worker.handle_message(
            {
                "source": "+48665763670",
                "source_uuid": "aci-przemek",
                "destination": "+48665763670",
                "timestamp": sig.sent[0]["timestamp"],
                "text": sig.sent[0]["message"],
                "is_sync_sent": True,
                "is_note_to_self": True,
                "group_id": "",
            }
        )
        self.assertEqual(echo_out["action"], "ignored_self_echo")
        self.assertEqual(len(sig.sent), 1)

    def test_signal_group_modes_vault_isolation_and_private_redirect(self) -> None:
        redis = _FakeRedis()
        pg = _FakePG()
        dom_internal = "DomAlfredInternalId=="
        dom_api = encode_signal_api_group_id(dom_internal)
        friends_internal = "PiweroFriendsId=="
        friends_api = encode_signal_api_group_id(friends_internal)

        sig = _StubSignalConnector(
            sender_number="+48665763670",
            aci="aci-przemek",
            groups=[
                {"id": dom_api, "internal_id": dom_internal, "name": "Dom (Alfred)", "members": ["+48665763670", "+48517459221"]},
                {"id": friends_api, "internal_id": friends_internal, "name": "Piwero", "members": ["+48665763670", "+48600999888"]},
            ],
        )
        # Enable ONLY "Dom (Alfred)" in 'always' mode; leave "Piwero" unconfigured (defaults to 'off'!)
        save_signal_chat_config(redis, {"group_modes": {dom_api: "always"}})

        th = _StubTurnHandler(reply_text="Oto odpowiedź.")
        ret = _StubRetriever(vault_withheld_on_public=False)
        worker = SignalChatWorker(
            signal_connector=sig,
            turn_handler=th,  # type: ignore[arg-type]
            retriever=ret,  # type: ignore[arg-type]
            pg=pg,
            redis_client=redis,
            person_registry_provider=pg.load_persons,
        )
        now_ms = int(dt.datetime.now(dt.timezone.utc).timestamp() * 1000)

        # 1. External group 'Piwero' -> strictly ignored (0 spam to friends!)
        r_ext = worker.handle_message(
            {
                "source": "+48665763670",
                "timestamp": now_ms,
                "text": "Alfred, kiedy idziemy na piwo?",
                "group_id": friends_internal,
                "is_sync_sent": True,
                "is_note_to_self": False,
            }
        )
        self.assertEqual(r_ext["action"], "ignored_group_off")
        self.assertEqual(len(sig.sent), 0)

        # 2. Dedicated 'Dom (Alfred)' group: Marta asks without wake word -> replies in group in FAMILY/public mode!
        r_marta = worker.handle_message(
            {
                "source": "+48517459221",
                "timestamp": now_ms + 10,
                "text": "Co mamy jutro na obiad?",
                "group_id": dom_internal,
                "is_sync_sent": False,
                "is_note_to_self": False,
            }
        )
        self.assertEqual(r_marta["action"], "replied")
        self.assertEqual(r_marta["channel"], "public")
        self.assertEqual(r_marta["requester"], "marta")
        self.assertEqual(th.calls[-1]["privacy"].mode, HouseMode.FAMILY)
        self.assertEqual(sig.sent[-1]["recipient"], dom_api)
        self.assertTrue(sig.sent[-1]["is_group"])
        self.assertNotIn("[SEJF:", sig.sent[-1]["message"])

        # 3. Vault protection in group: if vault_withheld=True, group gets safe notice and Marta gets private 1:1 DM!
        ret.vault_withheld_on_public = True
        r_vault = worker.handle_message(
            {
                "source": "+48517459221",
                "timestamp": now_ms + 20,
                "text": "Jaki mam mój tajny kod z sejfu?",
                "group_id": dom_internal,
                "is_sync_sent": False,
                "is_note_to_self": False,
            }
        )
        self.assertTrue(r_vault["private_redirect_sent"])
        # Second-to-last sent message = private DM to Marta (+48517459221), last = safe notice to group
        priv_dm = sig.sent[-2]
        grp_notice = sig.sent[-1]
        self.assertEqual(priv_dm["recipient"], "+48517459221")
        self.assertFalse(priv_dm["is_group"])
        self.assertIn("[SEJF:marta]", priv_dm["message"])
        self.assertEqual(grp_notice["recipient"], dom_api)
        self.assertIn("prywatnie 1:1", grp_notice["message"])
        self.assertNotIn("[SEJF:", grp_notice["message"])

        # 4. Mention mode in group ignores chatter without "Alfred,"
        save_signal_chat_config(redis, {"group_modes": {dom_api: "mention"}})
        r_no_m = worker.handle_message(
            {
                "source": "+48517459221",
                "timestamp": now_ms + 30,
                "text": "Kup proszę pomidory wracając.",
                "group_id": dom_internal,
                "is_sync_sent": False,
                "is_note_to_self": False,
            }
        )
        self.assertEqual(r_no_m["action"], "ignored_group_no_mention")

        # 5. External non-resident member in a group -> forces HouseMode.GUESTS!
        save_signal_chat_config(redis, {"group_modes": {friends_api: "mention"}})
        ret.vault_withheld_on_public = False
        r_guest_grp = worker.handle_message(
            {
                "source": "+48665763670",
                "timestamp": now_ms + 40,
                "text": "Alfred, jaka jest pogoda?",
                "group_id": friends_internal,
                "is_sync_sent": True,
                "is_note_to_self": False,
            }
        )
        self.assertEqual(r_guest_grp["action"], "replied")
        self.assertEqual(th.calls[-1]["privacy"].mode, HouseMode.GUESTS)

        # 6. Non-resident sender in a group -> strictly ignored!
        r_stranger = worker.handle_message(
            {
                "source": "+48600999888",
                "timestamp": now_ms + 50,
                "text": "Alfred, otwórz drzwi!",
                "group_id": friends_internal,
                "is_sync_sent": False,
                "is_note_to_self": False,
            }
        )
        self.assertEqual(r_stranger["action"], "ignored_non_resident_in_group")

    def test_multi_account_resident_signal_dedup_nts_and_private_redirect(self) -> None:
        dom_internal = "DOM_MULTI_INTERNAL"
        dom_api = encode_signal_api_group_id(dom_internal)
        groups = [{"id": dom_api, "internal_id": dom_internal, "name": "Dom (Alfred)", "members": ["+48665763670", "+48517459221"]}]
        sig_przemek = _StubSignalConnector(sender_number="+48665763670", aci="aci-przemek", groups=groups)
        sig_marta = _StubSignalConnector(sender_number="+48517459221", aci="aci-marta", groups=groups)
        th = _StubTurnHandler(reply_text="Oto odpowiedź.")
        ret = _StubRetriever(vault_withheld_on_public=False)
        pg = _FakePG()
        redis = _FakeRedis()
        save_signal_chat_config(
            redis,
            {"enabled": True, "note_to_self_enabled": True, "edit_in_place_enabled": False, "group_modes": {dom_api: "always"}},
        )
        worker = SignalChatWorker(
            signal_connector=sig_przemek,
            turn_handler=th,  # type: ignore[arg-type]
            retriever=ret,  # type: ignore[arg-type]
            pg=pg,
            redis_client=redis,
            person_registry_provider=pg.load_persons,
        )
        # Register Marta's second linked Signal account alongside Przemek's
        worker._connectors["+48517459221"] = sig_marta
        now_ms = int(dt.datetime.now(dt.timezone.utc).timestamp() * 1000)

        # 1. Both linked accounts receive the SAME group message -> ONLY ONE replies (0 duplicates!)
        msg_przemek_view = {
            "source": "+48517459221",
            "timestamp": now_ms,
            "text": "Która godzina wizyty Romka?",
            "group_id": dom_internal,
            "is_sync_sent": False,
            "is_note_to_self": False,
        }
        msg_marta_view = {
            "source": "+48517459221",
            "timestamp": now_ms,
            "text": "Która godzina wizyty Romka?",
            "group_id": dom_internal,
            "is_sync_sent": True,
            "is_note_to_self": False,
        }
        r1 = worker.handle_message(msg_przemek_view, signal_connector=sig_przemek)
        r2 = worker.handle_message(msg_marta_view, signal_connector=sig_marta)
        self.assertEqual(r1["action"], "replied")
        self.assertEqual(r2["action"], "ignored_duplicate")
        self.assertEqual(len(sig_przemek.sent) + len(sig_marta.sent), 1)

        # 2. Marta writes in HER OWN Note-to-Self -> SOLO_MARTA private vault, replied via Marta's connector!
        r_marta_nts = worker.handle_message(
            {
                "source": "+48517459221",
                "destination": "+48517459221",
                "timestamp": now_ms + 100,
                "text": "Pokaż moje prywatne notatki",
                "group_id": "",
                "is_sync_sent": True,
                "is_note_to_self": True,
            },
            signal_connector=sig_marta,
        )
        self.assertEqual(r_marta_nts["action"], "replied")
        self.assertEqual(r_marta_nts["requester"], "marta")
        self.assertEqual(r_marta_nts["channel"], "private")
        self.assertEqual(th.calls[-1]["privacy"].mode, HouseMode.SOLO_MARTA)
        self.assertEqual(len(sig_marta.sent), 1)
        self.assertEqual(sig_marta.sent[-1]["recipient"], "+48517459221")
        self.assertIn("[SEJF:marta]", sig_marta.sent[-1]["message"])

        # 3. Private vault redirect from group for Marta -> routed straight to Marta's own linked Note-to-Self!
        ret.vault_withheld_on_public = True
        r_redir = worker.handle_message(
            {
                "source": "+48517459221",
                "timestamp": now_ms + 200,
                "text": "Jaki jest mój prywatny PIN?",
                "group_id": dom_internal,
                "is_sync_sent": False,
                "is_note_to_self": False,
            },
            signal_connector=sig_przemek,
        )
        self.assertTrue(r_redir["private_redirect_sent"])
        # Private answer went through sig_marta (Marta's own Note-to-Self, NOT Przemek's DM!)
        self.assertEqual(len(sig_marta.sent), 2)
        self.assertEqual(sig_marta.sent[-1]["recipient"], "+48517459221")
        self.assertIn("[SEJF:marta]", sig_marta.sent[-1]["message"])


if __name__ == "__main__":
    unittest.main()

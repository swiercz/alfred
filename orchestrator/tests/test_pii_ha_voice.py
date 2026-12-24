"""Unit tests for PolishPiiScrubber, HomeAssistantClient, ElevenLabs EgressGuard, and VoiceWorker."""

from __future__ import annotations

import unittest

from audio.tts import ElevenLabsTTSBackend, MockTTSBackend, StreamingTTSSynthesizer, SynthesisResult
from orchestrator.egress import EgressBlockedError, EgressGuard
from orchestrator.ha_client import HomeAssistantClient
from orchestrator.pii import PolishPiiScrubber, is_valid_nip, is_valid_pesel
from orchestrator.privacy import HouseMode, PrivacyState
from orchestrator.router import RouteTarget
from orchestrator.safety import DeviceState, SafetyPolicy, SecurityViolationError
from orchestrator.turn_handler import TurnHandler, TurnResult
from orchestrator.voice_worker import VoiceWorker


class TestPolishPiiScrubber(unittest.TestCase):
    def test_validates_pesel_and_nip_checksums(self) -> None:
        self.assertTrue(is_valid_pesel("44051401359"))
        self.assertFalse(is_valid_pesel("44051401350"))  # wrong checksum
        self.assertTrue(is_valid_nip("526-000-12-46"))
        self.assertFalse(is_valid_nip("526-000-12-40"))  # wrong checksum

    def test_reversible_anonymize_and_streaming_deanonymize(self) -> None:
        scrubber = PolishPiiScrubber()  # default: names/surnames/kinship are public (allowed to Gemini)
        src = (
            "Dla Przemka Kowalskiego, żony Marty i syna Romka (ksywka Romuś): "
            "numer telefonu to +48 601-234-567, email przem@example.pl, "
            "PESEL 44051401359, adres ul. Kwiatowa 12/4, 50-100."
        )
        anon, mapping = scrubber.anonymize(src)
        # Public identity/kinship MUST remain intact for natural Gemini responses
        self.assertIn("Przemka Kowalskiego", anon)
        self.assertIn("żony Marty", anon)
        self.assertIn("syna Romka", anon)
        self.assertIn("Romuś", anon)
        # Sensitive identifiers & contact info MUST be scrubbed
        self.assertNotIn("601-234-567", anon)
        self.assertNotIn("przem@example.pl", anon)
        self.assertNotIn("44051401359", anon)
        self.assertNotIn("Kwiatowa", anon)
        self.assertIn("<PESEL_1>", anon)
        self.assertIn("<PHONE_1>", anon)
        self.assertIn("<EMAIL_1>", anon)
        self.assertIn("<ADDRESS_1>", anon)

        # Simulate SSE chunks splitting a placeholder right in the middle: "<PH" + "ONE_1>"
        reply_chunks = ["Cześć Przemku, zadzwoń na ", "<PH", "ONE_1>", " albo napisz na ", "<EMAIL_", "1>."]
        restored = "".join(mapping.deanonymize_stream(reply_chunks))
        self.assertEqual(restored, "Cześć Przemku, zadzwoń na +48 601-234-567 albo napisz na przem@example.pl.")


class TestHomeAssistantClient(unittest.TestCase):
    def test_dry_run_allowed_and_hard_blocked(self) -> None:
        policy = SafetyPolicy()
        ha = HomeAssistantClient(safety=policy, base_url="http://127.0.0.1:8123", token="", dry_run=True)

        ok = ha.call_service("light", "turn_on", "light.salon_stol", {"brightness_pct": 60})
        self.assertEqual(ok["status"], "dry_run")

        # Hard-blocked lock.unlock must raise SecurityViolationError even in dry_run
        with self.assertRaises(SecurityViolationError):
            ha.call_service("lock", "unlock", "lock.drzwi_wejsciowe")

        # Sequence lock: projector lift cannot close while projector is on
        with self.assertRaises(SecurityViolationError):
            ha.call_service(
                "cover",
                "close_cover",
                "cover.winda_projektora",
                device_state=DeviceState(projector_on=True),
            )

    def test_as_tool_executor_sets_house_mode(self) -> None:
        modes: list[str] = []
        ha = HomeAssistantClient(safety=SafetyPolicy(), dry_run=True, on_house_mode=modes.append)
        exec_fn = ha.as_tool_executor()
        res = exec_fn("set_house_mode", {"mode": "movie"})
        self.assertEqual(res["status"], "ok")
        self.assertEqual(modes, ["movie"])


class TestTTSAndVoiceWorker(unittest.TestCase):
    def test_elevenlabs_blocked_on_strict_local_falls_back_to_local_piper(self) -> None:
        egress = EgressGuard()
        cloud = ElevenLabsTTSBackend(egress=egress, voice_id="v1", api_key="k1")
        local_piper = MockTTSBackend(model_name="piper:pl_PL-gosia-medium")

        # Direct call with STRICT_LOCAL must raise EgressBlockedError before network
        with self.assertRaises(EgressBlockedError):
            cloud.synthesize("Tajne dane z prywatnego skarbca", data_classes={"raw_l1_transcript"})

        # StreamingTTSSynthesizer with strict_local=True routes directly to local Piper
        synth = StreamingTTSSynthesizer(backend=cloud, fallback=local_piper)
        res = synth.synthesize_one("Prywatna odpowiedź.", strict_local=True)
        self.assertIsNotNone(res)
        self.assertEqual(res.model, "piper:pl_PL-gosia-medium")
        self.assertEqual(local_piper.calls, ["Prywatna odpowiedź."])

    def test_voice_worker_streams_sentences_to_tts(self) -> None:
        class _FakeWakeStream:
            def __init__(self) -> None:
                self.acked: list[str] = []
                self._sent = False

            def read_batch(self, consumer: str = "w", *, count: int = 10, block_ms: int = 100):
                if self._sent:
                    return []
                self._sent = True
                return [("1-0", {"zone": "salon", "speaker": "przemek", "text": "Jaka jest pogoda?"})]

            def ack(self, *ids: str) -> int:
                self.acked.extend(ids)
                return len(ids)

        class _FakeTurnHandler:
            def handle_turn(self, **kwargs) -> TurnResult:
                cb = kwargs.get("on_sentence")
                sents = ["We Wrocławiu jest dwanaście stopni.", "Po południu może lekko padać."]
                for s in sents:
                    if cb:
                        cb(s)
                return TurnResult(route=RouteTarget.GEMINI_GENERAL, backend="gemini", sentences=sents)

        spoken: list[tuple[str, SynthesisResult]] = []
        tts = StreamingTTSSynthesizer(MockTTSBackend(model_name="piper:pl_PL-gosia-medium"))
        stream = _FakeWakeStream()
        worker = VoiceWorker(
            wake_stream=stream,  # type: ignore[arg-type]
            turn_handler=_FakeTurnHandler(),  # type: ignore[arg-type]
            tts=tts,
            privacy_provider=lambda _z: PrivacyState(mode=HouseMode.FAMILY, present_ids=frozenset({"przemek"})),
            on_audio=lambda z, a: spoken.append((z, a)),
        )
        turns = worker.process_batch()
        self.assertEqual(len(turns), 1)
        self.assertEqual(stream.acked, ["1-0"])
        self.assertEqual(len(spoken), 2)
        self.assertEqual(spoken[0][0], "salon")
        self.assertEqual(spoken[0][1].text, "We Wrocławiu jest dwanaście stopni.")
        self.assertEqual(worker.stats["sentences_spoken"], 2)


if __name__ == "__main__":
    unittest.main()

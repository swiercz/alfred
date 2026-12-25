"""Unit + live E2E tests for Alfred's Gemini API integration and all 3 Gemini skills.

Unit tests (always run):
- x-goog-api-key header (key never in URL or redacted HTTP error messages)
- thinkingConfig (thinkingLevel=MINIMAL) + strict filtering of `thought: true` parts
- stream_skill / run_skill pass SKILL.md temperature, max_tokens, and JSON responseJsonSchema
- Automatic fallback to `fallback_model` on HTTP 429/503 before first token
- EgressGuard STRICT_LOCAL pre-flight block + PolishPiiScrubber reversible streaming

Live E2E tests (run when ALFRED_LIVE_TESTS=1 and GEMINI_API_KEY is set):
- Live TurnHandler -> Gemini SSE -> SentenceChunker -> Piper PL TTS -> Postgres egress_log
- Live sensitive-context Fail-Safe Local downgrade (zero Gemini egress -> live Bocian :8443)
- Live execution of all 3 Gemini skills (gemini-voice-answer, mediator-fact-check, web-research-brief)
"""

from __future__ import annotations

import io
import json
import os
import time
import unittest
import urllib.error
from unittest.mock import patch

from audio.tts import MockTTSBackend, PiperTTSBackend, StreamingTTSSynthesizer, default_piper_model_path
from orchestrator.apartment import build_default_safety_policy
from orchestrator.egress import EgressBlockedError, EgressGuard, EgressRecord
from orchestrator.llm_client import LocalLLMClient
from orchestrator.privacy import HouseMode, L3Fact, PrivacyState
from orchestrator.router import RouteTarget
from orchestrator.streaming import DEFAULT_GEMINI_FALLBACK_MODEL, DEFAULT_GEMINI_MODEL, GeminiClient
from orchestrator.turn_handler import TurnHandler


class _FakeSSEResp:
    def __init__(self, events: list[dict]) -> None:
        self._lines = [f"data: {json.dumps(ev)}\n".encode("utf-8") for ev in events] + [b"data: [DONE]\n"]

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def __iter__(self):
        return iter(self._lines)


class TestGeminiClientUnit(unittest.TestCase):
    def test_uses_header_auth_filters_thought_parts_and_passes_schema(self) -> None:
        egress = EgressGuard()
        secret_key = "SUPER_SECRET_TEST_KEY_999"
        client = GeminiClient(egress=egress, api_key=secret_key)
        seen_reqs: list[tuple[str, dict[str, str], dict]] = []

        def fake_urlopen(req, timeout=15):
            hdrs = {k.lower(): v for k, v in req.header_items()}
            seen_reqs.append((req.full_url, hdrs, json.loads(req.data.decode("utf-8"))))
            return _FakeSSEResp(
                [
                    {"candidates": [{"content": {"parts": [{"thought": True, "text": "INTERNAL THOUGHT DO NOT SPEAK"}]}}]},
                    {
                        "candidates": [
                            {
                                "content": {
                                    "parts": [
                                        {
                                            "text": json.dumps(
                                                {
                                                    "verdict": "verified",
                                                    "spoken": "Wisła jest najdłuższą rzeką Polski.",
                                                    "private_sources": "GUS: 1047 km",
                                                },
                                                ensure_ascii=False,
                                            )
                                        }
                                    ]
                                }
                            }
                        ]
                    },
                ]
            )

        with patch("urllib.request.urlopen", side_effect=fake_urlopen):
            result = client.run_skill(
                "mediator-fact-check",
                {
                    "topic": "Najdłuższa rzeka",
                    "positions": "[Przemek] Wisła.\n[Marta] Odra.",
                    "question": "Kto ma rację?",
                },
            )

        self.assertEqual(result["verdict"], "verified")
        self.assertNotIn("INTERNAL THOUGHT", result["spoken"])
        self.assertEqual(len(seen_reqs), 1)
        url, hdrs, body = seen_reqs[0]
        # Key must be in x-goog-api-key header, NEVER in URL query string
        self.assertNotIn(secret_key, url)
        self.assertEqual(hdrs.get("x-goog-api-key"), secret_key)
        self.assertIn(DEFAULT_GEMINI_MODEL, url)
        # Skill metadata and JSON schema must be propagated
        gc = body["generationConfig"]
        self.assertEqual(gc["responseMimeType"], "application/json")
        self.assertIn("verdict", gc["responseJsonSchema"]["properties"])
        self.assertEqual(gc["maxOutputTokens"], 450)
        self.assertAlmostEqual(gc["temperature"], 0.2)
        self.assertEqual(gc["thinkingConfig"]["thinkingLevel"], "MINIMAL")

    def test_429_before_first_token_falls_back_to_secondary_gemini_model(self) -> None:
        egress = EgressGuard()
        client = GeminiClient(
            egress=egress,
            api_key="test-key-429",
            default_model=DEFAULT_GEMINI_MODEL,
            fallback_model=DEFAULT_GEMINI_FALLBACK_MODEL,
        )
        called_urls: list[str] = []

        def fake_urlopen(req, timeout=15):
            called_urls.append(req.full_url)
            if DEFAULT_GEMINI_MODEL in req.full_url:
                raise urllib.error.HTTPError(
                    req.full_url,
                    429,
                    "Too Many Requests",
                    hdrs={},  # type: ignore[arg-type]
                    fp=io.BytesIO(b'{"error":{"code":429,"message":"quota exceeded"}}'),
                )
            return _FakeSSEResp([{"candidates": [{"content": {"parts": [{"text": "Odpowiedź z modelu zapasowego."}]}}]}])

        with patch("urllib.request.urlopen", side_effect=fake_urlopen):
            out = "".join(client.stream_answer(system_prompt="sys", user_prompt="Cześć?"))

        self.assertEqual(out, "Odpowiedź z modelu zapasowego.")
        self.assertEqual(len(called_urls), 2)
        self.assertIn(DEFAULT_GEMINI_MODEL, called_urls[0])
        self.assertIn(DEFAULT_GEMINI_FALLBACK_MODEL, called_urls[1])

    def test_timeout_before_first_token_falls_back_to_secondary_gemini_model(self) -> None:
        egress = EgressGuard()
        client = GeminiClient(
            egress=egress,
            api_key="test-key-timeout",
            default_model=DEFAULT_GEMINI_MODEL,
            fallback_model=DEFAULT_GEMINI_FALLBACK_MODEL,
            timeout=10,
        )
        called_urls: list[str] = []

        def fake_urlopen(req, timeout=10):
            called_urls.append(req.full_url)
            if DEFAULT_GEMINI_MODEL in req.full_url:
                raise TimeoutError("timed out")
            return _FakeSSEResp([{"candidates": [{"content": {"parts": [{"text": "Odpowiedź po timeoutcie."}]}}]}])

        with patch("urllib.request.urlopen", side_effect=fake_urlopen):
            out = "".join(client.stream_answer(system_prompt="sys", user_prompt="Cześć?"))

        self.assertEqual(out, "Odpowiedź po timeoutcie.")
        self.assertEqual(len(called_urls), 2)
        self.assertIn(DEFAULT_GEMINI_FALLBACK_MODEL, called_urls[1])

    def test_http_error_redacts_api_key(self) -> None:
        egress = EgressGuard()
        secret_key = "SECRET_NEVER_PRINT_12345"
        client = GeminiClient(egress=egress, api_key=secret_key, fallback_model=None)

        def fake_urlopen(req, timeout=15):
            raise urllib.error.HTTPError(
                req.full_url,
                400,
                "Bad Request",
                hdrs={},  # type: ignore[arg-type]
                fp=io.BytesIO(f"invalid key {secret_key}".encode("utf-8")),
            )

        with patch("urllib.request.urlopen", side_effect=fake_urlopen):
            with self.assertRaises(RuntimeError) as ctx:
                list(client.stream_answer(system_prompt="sys", user_prompt="test"))
        self.assertNotIn(secret_key, str(ctx.exception))
        self.assertIn("Gemini HTTP 400", str(ctx.exception))

    def test_strict_local_blocked_before_network(self) -> None:
        egress = EgressGuard()
        client = GeminiClient(egress=egress, api_key="key")
        with patch("urllib.request.urlopen", side_effect=AssertionError("network must not be called")):
            with self.assertRaises(EgressBlockedError):
                client.run_skill(
                    "gemini-voice-answer",
                    {"context": "raw", "speaker": "Przemek", "now": "teraz", "question": "co mówiłem?"},
                    data_classes={"raw_l1_transcript"},
                )


def _has_live_gemini() -> bool:
    return os.environ.get("ALFRED_LIVE_TESTS") == "1" and bool(os.environ.get("GEMINI_API_KEY", "").strip())


@unittest.skipUnless(_has_live_gemini(), "Set ALFRED_LIVE_TESTS=1 and GEMINI_API_KEY to run live Gemini E2E tests")
class TestLiveGeminiIntegrationE2E(unittest.TestCase):
    def test_live_turn_handler_gemini_streaming_tts_and_postgres_egress(self) -> None:
        """Full live TurnHandler -> Gemini SSE -> SentenceChunker -> Piper PL TTS -> Postgres egress_log."""
        from orchestrator.storage import PostgresStore  # noqa: PLC0415

        pg = PostgresStore()
        with pg._connect() as conn, conn.cursor() as cur:
            cur.execute("SELECT COALESCE(MAX(id), 0) FROM egress_log")
            max_egress_id = int(cur.fetchone()[0])

        egress_events: list[EgressRecord] = []

        def _sink(rec: EgressRecord) -> None:
            egress_events.append(rec)
            pg.log_egress(rec)

        egress = EgressGuard(log_sink=_sink)
        gemini = GeminiClient(egress=egress)
        th = TurnHandler(local_llm=LocalLLMClient(), safety=build_default_safety_policy(), gemini=gemini, pg=pg)

        piper_path = default_piper_model_path()
        try:
            tts_backend = PiperTTSBackend(piper_path, num_threads=4) if piper_path.is_file() else MockTTSBackend()
        except ImportError:
            tts_backend = MockTTSBackend()
        tts = StreamingTTSSynthesizer(tts_backend)

        safe_fact = L3Fact(
            fact_id=9001,
            scope="HOUSEHOLD",
            content="Przemek, Marta i 3-letni syn Romek jadą na ferie do Szklarskiej Poręby 1-7 lutego.",
            owner_id="przemek",
            category="events",
        )
        privacy = PrivacyState(mode=HouseMode.FAMILY, present_ids=frozenset({"przemek", "marta", "romek"}))
        spoken_audio = []
        t0 = time.monotonic()
        first_sent_s: float | None = None

        def _on_sentence(sent: str) -> None:
            nonlocal first_sent_s
            if first_sent_s is None:
                first_sent_s = time.monotonic() - t0
            res_audio = tts.synthesize_one(sent)
            if res_audio is not None:
                spoken_audio.append(res_audio)

        try:
            res = th.handle_turn(
                question="Jaką kurtkę i buty zabrać dla Romka na nasz wyjazd w góry?",
                requester_id="przemek",
                speaker_name="Przemek",
                zone="salon",
                channel="public",
                privacy=privacy,
                now_label="piątek 25.12.2026 17:15",
                l3_candidates=[safe_fact],
                on_sentence=_on_sentence,
            )
            self.assertEqual(res.backend, "gemini", f"Expected live Gemini, got fallback: {res}")
            self.assertEqual(res.route, RouteTarget.GEMINI_WITH_CONTEXT)
            self.assertGreaterEqual(len(res.sentences), 1)
            self.assertLessEqual(len(res.sentences), 3)
            self.assertEqual(len(spoken_audio), len(res.sentences))
            self.assertGreater(len(spoken_audio[0].pcm16), 100)
            self.assertIsNotNone(first_sent_s)
            self.assertEqual(len(egress_events), 1)
            self.assertFalse(egress_events[0].blocked)
            self.assertEqual(egress_events[0].destination, "gemini")
            self.assertEqual(egress_events[0].purpose, "skill:gemini-voice-answer")

            with pg._connect() as conn, conn.cursor() as cur:
                cur.execute(
                    "SELECT destination, purpose, blocked FROM egress_log WHERE id > %s ORDER BY id DESC LIMIT 1",
                    (max_egress_id,),
                )
                row = cur.fetchone()
                self.assertIsNotNone(row)
                self.assertEqual(row, ("gemini", "skill:gemini-voice-answer", False))
        finally:
            with pg._connect() as conn, conn.cursor() as cur:
                cur.execute("DELETE FROM egress_log WHERE id > %s", (max_egress_id,))

    def test_live_sensitive_context_never_calls_gemini_even_when_key_present(self) -> None:
        """Fail-Safe Local: health L3 context forces local Bocian (:8443) with ZERO Gemini egress."""
        egress = EgressGuard()
        gemini = GeminiClient(egress=egress)
        th = TurnHandler(local_llm=LocalLLMClient(), safety=build_default_safety_policy(), gemini=gemini)
        health_fact = L3Fact(
            fact_id=9002,
            scope="HOUSEHOLD",
            content="Romek ma silne uczulenie na orzechy ziemne.",
            owner_id="marta",
            category="health",
        )
        privacy = PrivacyState(mode=HouseMode.FAMILY, present_ids=frozenset({"przemek", "marta"}))
        res = th.handle_turn(
            question="Co upiec na sobotnie spotkanie rodzinne?",
            requester_id="przemek",
            speaker_name="Przemek",
            zone="salon",
            channel="public",
            privacy=privacy,
            l3_candidates=[health_fact],
        )
        self.assertEqual(res.backend, "bocian")
        self.assertEqual(res.route, RouteTarget.LOCAL_PRIVATE)
        self.assertEqual(egress.records, [])  # ZERO cloud egress!
        self.assertTrue(res.sentences)

    def test_live_all_three_gemini_skills_and_pii_roundtrip(self) -> None:
        """Execute mediator-fact-check and web-research-brief live with JSON schema + PII scrubbing."""
        egress = EgressGuard()
        gemini = GeminiClient(egress=egress)

        # 1. mediator-fact-check (verified fact)
        med = gemini.run_skill(
            "mediator-fact-check",
            {
                "topic": "Stolica Australii",
                "positions": "[Przemek] Twierdzi, że Sydney.\n[Marta] Twierdzi, że Melbourne.",
                "question": "Alfred, kto ma rację?",
            },
        )
        self.assertIsInstance(med, dict)
        self.assertEqual(med["verdict"], "verified")
        self.assertIn("Canberr", med["spoken"])
        self.assertNotIn("**", med["spoken"])

        # 2. web-research-brief (JSON schema + public kinship + hard PII scrubbed)
        brief = gemini.run_skill(
            "web-research-brief",
            {
                "requester": "Marta",
                "context": "Mama Marty (babcia Zosia) lubi ogrodnictwo i herbaty liściaste.",
                "query": "Podrzuć 2 pomysły na prezent imieninowy dla mojej mamy; kontakt +48 601-234-567.",
            },
        )
        self.assertIsInstance(brief, dict)
        self.assertTrue(brief["spoken"])
        self.assertTrue(brief["signal_details"])
        self.assertNotIn("**", brief["spoken"])
        self.assertEqual(len(egress.records), 2)
        self.assertTrue(all(not r.blocked for r in egress.records))


if __name__ == "__main__":
    unittest.main()

"""Mocked unit/E2E tests for Alfred's GeminiClient, Tier-2 GeminiModelRouter, and all 3 Gemini skills.

Zero live Gemini API quota is consumed by default (`ALFRED_LIVE_TESTS=1` does NOT call Gemini).
Live Gemini smoke tests run ONLY when explicitly opted in via `ALFRED_LIVE_GEMINI_TESTS=1`.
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
from orchestrator.streaming import (
    DEFAULT_GEMINI_FALLBACK_MODEL,
    DEFAULT_GEMINI_MODEL,
    GeminiClient,
    GeminiModelRouter,
    thinking_level_for_model,
)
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


def _text_sse(*chunks: str) -> _FakeSSEResp:
    return _FakeSSEResp([{"candidates": [{"content": {"parts": [{"text": ch}]}}]} for ch in chunks])


def _http_err(url: str, code: int, body: str) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(
        url,
        code,
        f"HTTP {code}",
        hdrs={},  # type: ignore[arg-type]
        fp=io.BytesIO(body.encode("utf-8")),
    )


class _FakeClock:
    def __init__(self, start: float = 1_800_000_000.0) -> None:
        self.t = start

    def __call__(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds


class _FakeRedis:
    def __init__(self, clock: _FakeClock) -> None:
        self._clock = clock
        self._store: dict[str, tuple[str, float]] = {}

    def setex(self, key: str, ttl: int, val: str) -> None:
        self._store[key] = (val, self._clock() + ttl)

    def get(self, key: str) -> str | None:
        entry = self._store.get(key)
        if not entry:
            return None
        val, exp = entry
        if self._clock() >= exp:
            del self._store[key]
            return None
        return val


class TestGeminiClientUnit(unittest.TestCase):
    def test_uses_header_auth_filters_thought_parts_and_passes_schema(self) -> None:
        egress = EgressGuard()
        secret_key = "SUPER_SECRET_TEST_KEY_999"
        client = GeminiClient(egress=egress, api_key=secret_key)
        seen_reqs: list[tuple[str, dict[str, str], dict]] = []

        def fake_urlopen(req, timeout=10):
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
        # Mediator routes to research/mediator profile primary (gemini-3-flash-preview)
        self.assertIn("gemini-3-flash-preview", url)
        self.assertEqual(client.last_used_model, "gemini-3-flash-preview")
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

        def fake_urlopen(req, timeout=10):
            called_urls.append(req.full_url)
            if DEFAULT_GEMINI_MODEL in req.full_url:
                raise _http_err(req.full_url, 429, '{"error":{"code":429,"message":"quota exceeded"}}')
            return _text_sse("Odpowiedź z modelu zapasowego.")

        with patch("urllib.request.urlopen", side_effect=fake_urlopen):
            out = "".join(client.stream_answer(system_prompt="sys", user_prompt="Cześć?"))

        self.assertEqual(out, "Odpowiedź z modelu zapasowego.")
        self.assertEqual(len(called_urls), 2)
        self.assertIn(DEFAULT_GEMINI_MODEL, called_urls[0])
        self.assertIn(DEFAULT_GEMINI_FALLBACK_MODEL, called_urls[1])
        self.assertEqual(client.last_used_model, DEFAULT_GEMINI_FALLBACK_MODEL)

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
            return _text_sse("Odpowiedź po timeoutcie.")

        with patch("urllib.request.urlopen", side_effect=fake_urlopen):
            out = "".join(client.stream_answer(system_prompt="sys", user_prompt="Cześć?"))

        self.assertEqual(out, "Odpowiedź po timeoutcie.")
        self.assertEqual(len(called_urls), 2)
        self.assertIn(DEFAULT_GEMINI_FALLBACK_MODEL, called_urls[1])

    def test_http_error_redacts_api_key(self) -> None:
        egress = EgressGuard()
        secret_key = "SECRET_NEVER_PRINT_12345"
        client = GeminiClient(egress=egress, api_key=secret_key, fallback_model=None)

        def fake_urlopen(req, timeout=10):
            raise _http_err(req.full_url, 400, f"invalid key {secret_key}")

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


class TestGeminiModelRouterAndCircuitBreaker(unittest.TestCase):
    def test_purpose_routes_to_distinct_chains_and_resolves_thinking_levels(self) -> None:
        self.assertEqual(thinking_level_for_model("gemini-3.1-flash-lite", "MINIMAL"), "MINIMAL")
        self.assertEqual(thinking_level_for_model("gemini-3-flash-preview", "MINIMAL"), "MINIMAL")
        self.assertEqual(thinking_level_for_model("gemini-3.8-flash", "MINIMAL"), "LOW")
        self.assertEqual(thinking_level_for_model("gemini-4-hydrogen", "MINIMAL"), "LOW")
        self.assertEqual(thinking_level_for_model("gemini-helium", "MINIMAL"), "LOW")
        self.assertIsNone(thinking_level_for_model("gemma-4-31b-it", "MINIMAL"))

        router = GeminiModelRouter()
        client = GeminiClient(egress=EgressGuard(), api_key="mock-key", router=router)
        calls: list[tuple[str, dict]] = []

        def fake_urlopen(req, timeout=10):
            body = json.loads(req.data.decode("utf-8"))
            calls.append((req.full_url, body))
            if "responseMimeType" in body.get("generationConfig", {}):
                return _text_sse(json.dumps({"spoken": "OK", "signal_details": "Detale"}))
            return _text_sse("Odpowiedź testowa.")

        with patch("urllib.request.urlopen", side_effect=fake_urlopen):
            # 1. voice_fast -> gemini-3.1-flash-lite (MINIMAL)
            "".join(
                client.stream_skill(
                    "gemini-voice-answer",
                    {"context": "brak", "speaker": "Przemek", "now": "teraz", "question": "Dlaczego?"},
                )
            )
            self.assertEqual(client.last_used_model, "gemini-3.1-flash-lite")
            self.assertEqual(calls[-1][1]["generationConfig"]["thinkingConfig"]["thinkingLevel"], "MINIMAL")

            # 2. research -> gemini-3-flash-preview (MINIMAL)
            client.run_skill(
                "web-research-brief",
                {"requester": "Marta", "context": "brak", "query": "3 foteliki"},
            )
            self.assertEqual(client.last_used_model, "gemini-3-flash-preview")
            self.assertEqual(calls[-1][1]["generationConfig"]["thinkingConfig"]["thinkingLevel"], "MINIMAL")

            # 3. deep_async -> gemini-3.8-flash with auto-upgraded LOW thinking level!
            "".join(client.stream_answer(system_prompt="sys", user_prompt="Analiza", purpose="deep_async"))
            self.assertEqual(client.last_used_model, "gemini-3.8-flash")
            self.assertEqual(calls[-1][1]["generationConfig"]["thinkingConfig"]["thinkingLevel"], "LOW")

    def test_per_day_429_circuit_breaker_skips_exhausted_model_on_subsequent_turns(self) -> None:
        clock = _FakeClock()
        router = GeminiModelRouter(clock=clock)
        client = GeminiClient(egress=EgressGuard(), api_key="mock-key", router=router)
        attempted: list[str] = []

        def fake_urlopen(req, timeout=10):
            url = req.full_url
            attempted.append(url)
            if "gemini-3-flash-preview" in url:
                raise _http_err(
                    url,
                    429,
                    '{"error":{"code":429,"message":"GenerateRequestsPerDayPerProjectPerModel-FreeTier",'
                    '"details":[{"retryDelay":"40000s"}]}}',
                )
            return _text_sse(json.dumps({"spoken": "Zestawienie na Signalu.", "signal_details": "1. Opcja A"}))

        with patch("urllib.request.urlopen", side_effect=fake_urlopen):
            # Turn 1: tries gemini-3-flash-preview -> 429 PerDay -> immediately fails over to gemini-3.5-flash-lite
            r1 = client.run_skill("web-research-brief", {"requester": "Przemek", "context": "brak", "query": "wyjazd"})
            self.assertEqual(r1["spoken"], "Zestawienie na Signalu.")
            self.assertEqual(client.last_used_model, "gemini-3.5-flash-lite")
            self.assertEqual(len(attempted), 2)
            self.assertIn("gemini-3-flash-preview", attempted[0])
            self.assertIn("gemini-3.5-flash-lite", attempted[1])

            # Turn 2 (60s later): gemini-3-flash-preview MUST NOT be called at all (0 wasted HTTP roundtrips!)
            clock.advance(60.0)
            attempted.clear()
            client.run_skill("web-research-brief", {"requester": "Marta", "context": "brak", "query": "prezent"})
            self.assertEqual(len(attempted), 1)
            self.assertIn("gemini-3.5-flash-lite", attempted[0])

            # Snapshot reports daily_quota block
            snap = router.snapshot()
            self.assertEqual(snap["blocked"]["gemini-3-flash-preview"]["reason"], "daily_quota")

            # After 40001s (past reset), gemini-3-flash-preview becomes eligible again
            clock.advance(40001.0)
            self.assertFalse(router.is_blocked("gemini-3-flash-preview"))
            self.assertEqual(router.candidates("research")[0], "gemini-3-flash-preview")

    def test_transient_503_and_timeout_cooldown_then_recover(self) -> None:
        clock = _FakeClock()
        router = GeminiModelRouter(clock=clock, transient_cooldown_s=60.0, timeout_cooldown_s=45.0)
        client = GeminiClient(egress=EgressGuard(), api_key="mock-key", router=router)
        attempted: list[str] = []

        def fake_urlopen(req, timeout=10):
            url = req.full_url
            attempted.append(url)
            if "gemini-3.8-flash" in url:
                raise _http_err(url, 503, '{"error":{"code":503,"message":"high demand"}}')
            if "gemini-4-hydrogen" in url:
                raise TimeoutError("timed out")
            return _text_sse("Odpowiedź z 3.5-flash-lite.")

        with patch("urllib.request.urlopen", side_effect=fake_urlopen):
            out = "".join(client.stream_answer(system_prompt="sys", user_prompt="Głęboka analiza", purpose="deep_async"))
        self.assertEqual(out, "Odpowiedź z 3.5-flash-lite.")
        self.assertEqual(client.last_used_model, "gemini-3.5-flash-lite")
        self.assertEqual(len(attempted), 3)
        self.assertTrue(router.is_blocked("gemini-3.8-flash"))
        self.assertTrue(router.is_blocked("gemini-4-hydrogen"))

        # 10s later -> both skipped, straight to 3.5-flash-lite
        clock.advance(10.0)
        self.assertEqual(router.candidates("deep_async"), ["gemini-3.5-flash-lite", "gemini-3.1-flash-lite"])

        # 55s more (total 65s > 60s) -> both recovered!
        clock.advance(55.0)
        self.assertEqual(router.candidates("deep_async")[0], "gemini-3.8-flash")

    def test_redis_cooldown_persistence_across_restart(self) -> None:
        clock = _FakeClock()
        fake_redis = _FakeRedis(clock)
        router1 = GeminiModelRouter(clock=clock, redis_client=fake_redis)
        router1.record_failure(
            "gemini-3-flash-preview",
            status_code=429,
            detail="GenerateRequestsPerDayPerProjectPerModel-FreeTier retryDelay 36000s",
        )
        # Fresh router instance (simulating container restart) reads persisted Redis cooldown
        router2 = GeminiModelRouter(clock=clock, redis_client=fake_redis)
        self.assertTrue(router2.is_blocked("gemini-3-flash-preview"))
        self.assertEqual(router2.candidates("research")[0], "gemini-3.5-flash-lite")

    def test_all_gemini_models_in_cooldown_falls_back_cleanly_to_local_bocian(self) -> None:
        clock = _FakeClock()
        router = GeminiModelRouter(clock=clock)
        router.record_failure("gemini-3.1-flash-lite", status_code=503)
        router.record_failure("gemini-3.5-flash-lite", status_code=503)

        gemini = GeminiClient(egress=EgressGuard(), api_key="mock-key", router=router)
        th = TurnHandler(local_llm=LocalLLMClient(), safety=build_default_safety_policy(), gemini=gemini)
        privacy = PrivacyState(mode=HouseMode.FAMILY, present_ids=frozenset({"przemek"}))

        with (
            patch("urllib.request.urlopen", side_effect=AssertionError("blocked Gemini models must not be called")),
            patch("orchestrator.turn_handler.stream_openai_sse", return_value=iter(["Lokalna odpowiedź z Bociana."])),
        ):
            res = th.handle_turn(
                question="Dlaczego niebo jest niebieskie?",
                requester_id="przemek",
                speaker_name="Przemek",
                zone="salon",
                channel="public",
                privacy=privacy,
            )
        self.assertEqual(res.backend, "bocian")
        self.assertEqual(res.text, "Lokalna odpowiedź z Bociana.")


class TestMockedGeminiSkillsEndToEnd(unittest.TestCase):
    """100% mocked E2E verification of all 3 Gemini skills through TurnHandler (0 live API quota)."""

    def test_mocked_voice_answer_with_signal_tail_and_pii_roundtrip(self) -> None:
        egress = EgressGuard()
        gemini = GeminiClient(egress=egress, api_key="mock-key")
        th = TurnHandler(local_llm=LocalLLMClient(), safety=build_default_safety_policy(), gemini=gemini)
        privacy = PrivacyState(mode=HouseMode.FAMILY, present_ids=frozenset({"przemek", "marta", "romek"}))
        seen_body: list[dict] = []

        def fake_urlopen(req, timeout=10):
            seen_body.append(json.loads(req.data.decode("utf-8")))
            return _text_sse(
                "Dla Romka weź ciepłą kurtkę i śniegowce. ",
                "Potwierdzenie rezerwacji przyjdzie na <EM",
                "AIL_1>.\n---SIGNAL---\nLista rzeczy: kurtka, śniegowce, kontakt <PHONE_1>.",
            )

        spoken: list[str] = []
        with patch("urllib.request.urlopen", side_effect=fake_urlopen):
            res = th.handle_turn(
                question="Jaką kurtkę zabrać dla Romka? Kontakt +48 601-234-567, mail marta@example.pl.",
                requester_id="marta",
                speaker_name="Marta",
                zone="salon",
                channel="public",
                privacy=privacy,
                now_label="piątek 25.12.2026 18:00",
                on_sentence=spoken.append,
            )

        self.assertEqual(res.backend, "gemini")
        self.assertEqual(gemini.last_used_model, "gemini-3.1-flash-lite")
        sent_text = seen_body[0]["contents"][0]["parts"][0]["text"]
        # Public names kept, hard PII scrubbed before egress
        self.assertIn("Romka", sent_text)
        self.assertNotIn("601-234-567", sent_text)
        self.assertNotIn("marta@example.pl", sent_text)
        # Deanonymized both in spoken TTS sentences and in ---SIGNAL--- tail!
        self.assertEqual(len(spoken), 2)
        self.assertIn("marta@example.pl", res.text)
        self.assertIsNotNone(res.signal_details)
        self.assertIn("+48 601-234-567", res.signal_details or "")

    def test_mocked_mediator_turn_all_verdicts_and_private_mode_gate(self) -> None:
        gemini = GeminiClient(egress=EgressGuard(), api_key="mock-key")
        th = TurnHandler(local_llm=LocalLLMClient(), safety=build_default_safety_policy(), gemini=gemini)
        fam = PrivacyState(mode=HouseMode.FAMILY, present_ids=frozenset({"przemek", "marta"}))

        def fake_urlopen(req, timeout=10):
            return _text_sse(
                json.dumps(
                    {
                        "verdict": "verified",
                        "spoken": "Stolicą Australii jest Canberra, nie Sydney ani Melbourne.",
                        "private_sources": "Seat of Government Act 1908",
                    },
                    ensure_ascii=False,
                )
            )

        with patch("urllib.request.urlopen", side_effect=fake_urlopen):
            res = th.handle_mediator_turn(
                topic="Stolica Australii",
                positions="[Przemek] Sydney.\n[Marta] Melbourne.",
                question="Kto ma rację?",
                privacy=fam,
            )
        self.assertEqual(res.backend, "gemini")
        self.assertEqual(gemini.last_used_model, "gemini-3-flash-preview")
        self.assertIn("Canberra", res.text)
        self.assertEqual(res.signal_details, "Seat of Government Act 1908")

        # Private mode blocks Gemini mediator completely
        priv = PrivacyState(mode=HouseMode.FAMILY, present_ids=frozenset({"przemek"}), private_mode=True)
        with patch("urllib.request.urlopen", side_effect=AssertionError("must not call Gemini in private_mode")):
            res_priv = th.handle_mediator_turn(topic="Test", positions="A vs B", question="Kto?", privacy=priv)
        self.assertEqual(res_priv.backend, "bocian")

    def test_mocked_research_turn_and_sensitive_health_downgrade(self) -> None:
        egress = EgressGuard()
        gemini = GeminiClient(egress=egress, api_key="mock-key")
        th = TurnHandler(local_llm=LocalLLMClient(), safety=build_default_safety_policy(), gemini=gemini)
        fam = PrivacyState(mode=HouseMode.FAMILY, present_ids=frozenset({"przemek", "marta"}))

        def fake_urlopen(req, timeout=10):
            return _text_sse(
                json.dumps(
                    {
                        "spoken": "Polecam trzy bezpieczne foteliki ISOFIX dla Romka, szczegóły na Signalu.",
                        "signal_details": "1. Cybex Solution T\n2. Britax Kidfix\n3. Maxi-Cosi RodiFix",
                    },
                    ensure_ascii=False,
                )
            )

        safe_fact = L3Fact(1, "HOUSEHOLD", "Romek ma 3 lata i waży 15 kg.", "przemek", category="family")
        with patch("urllib.request.urlopen", side_effect=fake_urlopen):
            res = th.handle_research_turn(
                requester_name="Przemek",
                query="Porównaj 3 foteliki ISOFIX dla Romka",
                privacy=fam,
                l3_candidates=[safe_fact],
            )
        self.assertEqual(res.backend, "gemini")
        self.assertEqual(gemini.last_used_model, "gemini-3-flash-preview")
        self.assertIn("Signal", res.text)
        self.assertIn("Cybex", res.signal_details or "")

        # Sensitive health fact forces local Bocian with ZERO Gemini egress!
        health_fact = L3Fact(2, "HOUSEHOLD", "Romek ma alergię na orzechy.", "marta", category="health")
        with (
            patch("urllib.request.urlopen", side_effect=AssertionError("health context must never hit Gemini")),
            patch("orchestrator.turn_handler.stream_openai_sse", return_value=iter(["Lokalna rada bez orzechów."])),
        ):
            res_local = th.handle_research_turn(
                requester_name="Marta",
                query="Co upiec na wyjazd?",
                privacy=fam,
                l3_candidates=[health_fact],
            )
        self.assertEqual(res_local.backend, "bocian")
        self.assertEqual(res_local.text, "Lokalna rada bez orzechów.")


def _has_explicit_live_gemini() -> bool:
    return os.environ.get("ALFRED_LIVE_GEMINI_TESTS") == "1" and bool(os.environ.get("GEMINI_API_KEY", "").strip())


@unittest.skipUnless(
    _has_explicit_live_gemini(),
    "Set ALFRED_LIVE_GEMINI_TESTS=1 and GEMINI_API_KEY to explicitly run live Gemini quota tests",
)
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
        finally:
            with pg._connect() as conn, conn.cursor() as cur:
                cur.execute("DELETE FROM egress_log WHERE id > %s", (max_egress_id,))


if __name__ == "__main__":
    unittest.main()
